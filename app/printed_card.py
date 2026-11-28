"""Find printed answer panels on a previously unseen sheet, in page coordinates."""
import base64
import json
import math
import os
import re
import subprocess
from pathlib import Path
from statistics import median
from unicodedata import normalize

import cv2
import numpy as np
import pymupdf

from .bubble import QUESTION_TYPE
from .booklet import find_numbered_page

TABLE_TITLES = ("词形转换", "词形变化", "词性转换", "词形变换")
WORD_TITLES = ("单词默写", "单词拼写", "词汇默写")
TRANSLATION_TITLES = ("句子翻译", "汉译英", "英译汉")
WORKSHEET_TITLES = (WORD_TITLES, TABLE_TITLES, TRANSLATION_TITLES)


def page_image(path, page):
    with pymupdf.open(path) as doc:
        sheet = doc[page]
        scale = 2100 / max(sheet.rect.width, sheet.rect.height)
        pix = sheet.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)


def printed_lines(image):
    script = Path(__file__).with_name("card_ocr.ps1").read_text(encoding="utf-8")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    ok, png = cv2.imencode(".png", image)
    if not ok:
        return []
    proc = subprocess.run([str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                          input=base64.b64encode(png), capture_output=True, timeout=20,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:
        return []
    return json.loads(proc.stdout.decode("utf-8"))


def words_in_image(image):
    height, width = image.shape
    result = []
    for words in printed_lines(image):
        if not words:
            continue
        text = normalize("NFKC", "".join(word[0] for word in words)).replace(" ", "")
        result.append((min(word[1] for word in words) / width,
                       min(word[2] for word in words) / height, text))
    return result


def printed_score(text):
    match = re.search(r"\((?:共|满分|本题)?(\d{1,4}(?:\.\d+)?)分\)|(?:共|满分)(\d{1,4}(?:\.\d+)?)分", text)
    return float(match[1] or match[2]) if match else None


def sub_numbers(lines, bounds):
    left, top, right, bottom = bounds
    return sorted({int(match[1]) for x, y, text in lines
                   if left - .008 <= x <= left + .23 * (right - left) and top <= y < bottom
                   if (match := re.match(r"^\((\d{1,2})\)", text)) and int(match[1]) > 0})


def margin_numbers(image, bounds, index, existing, first=1):
    """Read the printed label column separately from handwriting and diagrams."""
    l, t, r, b = bounds
    h, w = image.shape
    strip = image[int(t*h):int(b*h), int(l*w):int((l + .14*(r-l))*w)]
    if min(strip.shape) < 8:
        return sorted(set(existing))
    found = set(existing)
    pattern = re.compile(rf"^(?:{index}[.,、·:])?[（(〈〔]([0-9]{{1,2}}|[Iil])[)）〕〉]")
    for x, y, text in words_in_image(cv2.resize(strip, None, fx=2, fy=2)):
        match = pattern.match(text)
        if x > .72 or not match or text[match.end():].startswith("分"):
            continue
        value = match[1]
        number = int(value) if value.isdecimal() else 1
        if number >= first:
            found.add(number)
    # A new high number needs consecutive support, preventing an isolated OCR spike.
    accepted = set(existing)
    ceiling = max([first - 1, *existing])
    for number in sorted(found):
        if number <= ceiling + 1:
            accepted.add(number)
            ceiling = max(ceiling, number)
    return sorted(accepted)


def printed_sub_points(lines, bounds, numbers):
    left, top, right, bottom = bounds
    points = {}
    for x, y, text in lines:
        if not (left - .008 <= x <= left + .23 * (right - left) and top <= y < bottom):
            continue
        match = re.match(r"^(?:(?:第\d{1,3}题|\d{1,3}[.、:,，])\s*)?\((\d{1,2})\)", text)
        if match and int(match[1]) in numbers and (score := printed_score(text[match.end():])) is not None:
            points[int(match[1])] = score
    return points


def question_heading(text):
    return re.match(r"^(?:第(\d{1,3})题|(\d{1,3})(?:[.、:,，](?!\d)|(?=[^\d]{0,2}\())|"
                    r"(\d{1,3})题)", text)


def section_scan(image, lines, panels, previous):
    """Find separate boxes on a continuation sheet with a numbered next question."""
    if not previous or previous["question_type"] == QUESTION_TYPE or not previous.get("sub_numbers"):
        return []
    last = max(previous["sub_numbers"])
    ordered = sorted(panels, key=lambda b: (b[1], b[3]))
    areas = []
    for box in ordered:
        l, t, r, b = box
        if r - l < .45 or b - t > .45 or b - t < .06:
            continue
        if any(abs(item["bbox"][1] / 1000 - t) < .012 for item in areas):
            continue
        inside = [(x, y, text) for x, y, text in lines if l <= x <= r and t <= y < b + .005]
        header = [text for x, y, text in inside if x < l + .17 * (r - l) and y < t + .065]
        anchors = [int(match[1] or match[2] or match[3]) for text in header if (match := question_heading(text))]
        subs = sub_numbers(lines, box)
        h, w = image.shape
        if not anchors and not (t < .23 and subs and subs[0] == last + 1):
            crop = image[int(t*h):int((t + .078)*h), int(l*w):int((l + .28*(r-l))*w)]
            zoomed = words_in_image(cv2.resize(crop, None, fx=2, fy=2))
            header.extend(text for x, y, text in zoomed if x < .65 and y < .80)
            anchors = [int(match[1] or match[2] or match[3]) for text in header if (match := question_heading(text))]
            if not anchors:
                # Faded punctuation may disappear from a small printed heading.
                anchors = [int(match[1]) for x, y, text in zoomed if x < .42 and y < .53
                           if (match := re.match(r"^(\d{2,3})(?!\d).{0,3}\([1Iil]\)", text))]
        if not anchors:
            near = subjective_rows(image, box, inside)
            anchors = [number for _, number in near[:1]]
        # Some scans read the top "(3)" as "3." rather than a large question number.
        continuation = bool(t < .23 and subs and subs[0] == last + 1
                            and not any(number >= previous["index"] for number in anchors))
        index = previous["index"] if continuation else (anchors[0] if anchors else 0)
        if index < previous["index"] or (index == previous["index"] and not continuation):
            continue
        if any(item["index"] == index for item in areas):
            continue
        crop = image[int(t*h):int(b*h), int(l*w):int((l + .19*(r-l))*w)]
        extra = sub_numbers(words_in_image(cv2.resize(crop, None, fx=2, fy=2)), (0, 0, 5, 1))
        limit = max(subs, default=last if continuation else 3) + 1
        subs = sorted(set(subs) | {n for n in extra if (last if continuation else 0) < n <= limit})
        subs = margin_numbers(image, box, index, subs, last + 1 if continuation else 1)
        score = next((value for text in header if (marker := question_heading(text))
                      and index == int(marker[1] or marker[2] or marker[3])
                      if (value := printed_score(text)) is not None), None)
        areas.append(dict(index=index, title=f"第{index}题", question_type="解答题",
                          sub_count=max(subs, default=None), sub_numbers=subs,
                          sub_points=printed_sub_points(inside, box, subs),
                          continuation=bool(continuation), full_score=score, confidence=.8,
                          bbox=[v * 1000 for v in box]))
    return areas


def panel_bounds(mask):
    height, width = mask.shape
    panels = []
    for contour in cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if w < .22 * width or h < .035 * height or cv2.contourArea(contour) < .85 * w * h:
            continue
        if len(cv2.approxPolyDP(contour, .015 * cv2.arcLength(contour, True), True)) == 4:
            panels.append((x / width, y / height, (x + w) / width, (y + h) / height))
    return panels


def section_table_bounds(image, lines, title):
    """Locate a ruled table under an independently recognized section title."""
    name = normalize("NFKC", title).split("、")[-1].strip()
    if name not in TABLE_TITLES:
        return None
    headings = [(x, y) for x, y, text in lines if name in text and len(text) <= 42]
    if len(headings) != 1:
        return None
    x, y = headings[0]
    following = [yy for xx, yy, text in lines if yy > y + .06 and abs(x - xx) < .13
                 and (re.match(r"^[一二三四五六七八九十]+[、.]", text) or "句子翻译" in text)]
    next_top = min(following, default=1.)
    mask = cv2.adaptiveThreshold(image, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                 cv2.THRESH_BINARY_INV, 41, 11)
    def candidates_in(outline):
        return [box for box in panel_bounds(outline)
                if box[2] - box[0] >= .40 and box[3] - box[1] >= .085
                and box[0] - .085 <= x <= box[0] + .16
                and -.004 <= box[1] - y <= .085 and box[3] <= next_top + .008]

    candidates = candidates_in(mask)
    if not candidates:
        candidates = candidates_in(cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)))
    if not candidates:
        return None
    left, top, right, bottom = max(candidates, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
    return (max(0, left - .007), max(0, top - .007),
            min(1, right + .007), min(next_top - .003, bottom + .006))


def section_table_count(image, lines, bounds):
    """Count numbered data rows in a located word-form table."""
    height, width = image.shape
    left, top, right, bottom = bounds
    x, y = round(left * width), round(top * height)
    crop = image[y:round(bottom * height), x:round(right * width)]
    rows, columns = crop.shape
    if rows < 60 or columns < 100:
        return None
    ink = cv2.adaptiveThreshold(crop, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                cv2.THRESH_BINARY_INV, 31, 9)
    segments = cv2.HoughLinesP(ink, 1, np.pi / 720, 45, minLineLength=round(.25 * columns), maxLineGap=25)
    if segments is None:
        return None
    slopes = [(y2 - y1) / (x2 - x1) for x1, y1, x2, y2 in segments.reshape(-1, 4)
              if abs(y2 - y1) < .14 * abs(x2 - x1)]
    if not slopes:
        return None
    slope = median(slopes)
    transform = np.float32([[1, 0, 0], [-slope, 1, slope * columns / 2]])
    straight = cv2.warpAffine(ink, transform, (columns, rows))
    bands = cv2.dilate(straight, np.ones((5, 1), np.uint8))
    rules = cv2.morphologyEx(bands, cv2.MORPH_OPEN, np.ones((1, round(columns * .16)), np.uint8))
    coverage = (rules > 0).mean(axis=1)
    active = np.flatnonzero(coverage >= .35)
    bands = np.split(active, np.flatnonzero(np.diff(active) > max(4, rows * .014)) + 1)
    borders = [float(np.average(band, weights=coverage[band])) for band in bands if band.size]
    if not 4 <= len(borders) <= 102:
        return None
    gaps = np.diff(borders)
    spacing = float(np.median(gaps))
    if (spacing < 13 or gaps.min() < spacing * .67 or gaps.max() > spacing * 1.38
            or borders[0] > spacing * 1.15 or rows - borders[-1] > spacing * 1.15):
        return None

    # A single header row precedes the data. Validate it against where printed
    # identifiers fall so that other sets of parallel lines cannot supply a count.
    count = len(borders) - 2
    labels = []
    for xx, yy, text in lines:
        if not (left <= xx <= left + .13 * (right - left) and top <= yy < bottom):
            continue
        label_y = yy * height - y - slope * (xx * width - x - columns / 2)
        labels.append((label_y, text))
    if table_numbers_agree(labels, borders, spacing):
        return count

    # Whole-page OCR may skip labels near handwriting. Re-read only the
    # numbering column at a larger size, after removing the page skew.
    grey = cv2.warpAffine(crop, transform, (columns, rows), borderValue=255)
    strip = grey[:, :round(columns * .13)]
    zoomed = cv2.resize(strip, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    labels += [(yy * rows, text) for _, yy, text in words_in_image(zoomed)]
    return count if table_numbers_agree(labels, borders, spacing) else None


def table_numbers_agree(labels, borders, spacing):
    count = len(borders) - 2
    matches = set()
    conflicts = set()
    for yy, text in labels:
        match = re.match(r"^(?:\((\d{1,3})\)|(\d{1,3})[.,、:](?!\d))", text)
        if not match:
            continue
        number = int(match[1] or match[2])
        row = int(np.searchsorted(borders, yy + .20 * spacing, side="right")) - 1
        if not 1 <= row <= count:
            continue
        (matches if number == row else conflicts).add(row)
    return len(matches) >= min(count, max(2, math.ceil(count / 3))) and len(matches) > len(conflicts)


def translation_bottom(image, lines, heading, end, count):
    """Locate the final ruled answer line using the left-hand question numbers."""
    x, y = heading
    h, w = image.shape
    left = max(0, round((x + .025) * w))
    right = min(w, round((x + .81) * w))
    top = round((y + .025) * h)
    search_end = min(end, y + .09 + .061 * count)
    crop = image[top:round(search_end * h), left:right]
    if crop.shape[0] < 40 or crop.shape[1] < 80:
        return None
    mask = cv2.adaptiveThreshold(crop, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 41, 12)
    segments = cv2.HoughLinesP(mask, 1, np.pi / 360, 65, minLineLength=int(w * .22), maxLineGap=28)
    if segments is None:
        return None
    rules = [(a, b, c, d) for a, b, c, d in segments.reshape(-1, 4)
             if abs(c-a) >= .22*w and abs(d-b) <= .04*h]
    if not rules:
        return None
    numbers = {}
    for xx, yy, text in sorted(lines, key=lambda row: row[1]):
        hit = re.match(r"^(\d{1,2})[.,、:](?!\d)", text)
        if hit and x - .075 <= xx <= x + .04 and y < yy < search_end and 1 <= int(hit[1]) <= count:
            numbers.setdefault(int(hit[1]), yy)
    spacings = [(b - a) / (j - i) for i, a in numbers.items() for j, b in numbers.items()
                if i < j and .026 <= (b - a) / (j - i) <= .066]
    step = median(spacings) if spacings else .042
    expected = median([pos + (count - n) * step for n, pos in numbers.items()]) if numbers else y + .044 + (count - 1) * step
    if not y < expected < search_end:
        return None
    candidates = [(max(b,d) + top) / h for a,b,c,d in rules
                  if expected + .006 <= (b+d+2*top)/(2*h) <= expected + .035]
    if not candidates:
        return None
    # Allow for handwritten descenders and a short continuation below the rule.
    return min(end, max(candidates) + max(.023, step * .67))


def worksheet_regions(image, lines, questions):
    """Refine worksheets whose named sections print their own answer spaces."""
    headings = []
    for names in WORKSHEET_TITLES:
        matches = [(x, y, name, text) for x, y, text in lines for name in names
                   if x < .28 and re.match(rf"^[一二三四五六七八九十、.,`·:()]*{name}(?:[(:〈《【]|$)", text)]
        if len(matches) == 1:
            headings.extend(matches)
    complete = (len(headings) == 3 and all(b[1] - a[1] > .08 for a, b in zip(headings, headings[1:])))
    results = {}
    chinese_indexes = {"一":1, "二":2, "三":3, "四":4, "五":5, "六":6, "七":7, "八":8, "九":9, "十":10}
    for slot, (x, y, name, text) in enumerate(headings, 1):
        candidates = {q.index: q for q in reversed(questions) if name in q.title and q.question_type != QUESTION_TYPE}
        ordinal = chinese_indexes.get(text[0]) or (slot if complete else None)
        question = next(iter(candidates.values())) if len(candidates) == 1 else (
            next((q for q in questions if q.index == ordinal and q.question_type != QUESTION_TYPE), None)
            if complete else None)
        index = question.index if question else ordinal
        if not index or (not complete and not question) or any(q.index == index and q.question_type == QUESTION_TYPE for q in questions):
            continue
        following = [yy for xx, yy, _, _ in headings if yy > y + .07 and abs(x - xx) < .13]
        following.extend(yy for xx, yy, t in lines if yy > y + .07 and abs(x - xx) < .10 and
                         re.match(r"^[一二三四五六七八九十]+[、.]",t))
        end = min(following, default=1) - .003
        count_hit = re.search(r"共(\d{1,3})(?:道|小)?题", text)
        count = int(count_hit[1]) if count_hit and 1 <= int(count_hit[1]) <= 100 else None
        if name in TABLE_TITLES:
            box = section_table_bounds(image, lines, name)
            if box and count is None:
                count = section_table_count(image, lines, box)
        elif name in WORD_TITLES and following:
            box = (max(0, x-.055), y+.012, min(1, x+.76), end)
        elif name in TRANSLATION_TITLES and (hint := count or (question.sub_count if question else None)) and hint <= 8:
            bottom = translation_bottom(image, lines, (x,y), end, hint)
            box = (max(0, x-.055), y+.012, min(1, x+.89), bottom) if bottom else None
        else:
            box = None
        if box and .04 < box[3] - box[1] < .5:
            results[index] = (box, count, name)
    return results


def bottom_clipped_panel(mask, x, y):
    # A phone photo can cut off the bottom border. Require a top rule and both
    # sides reaching the edge before using the visible portion as a candidate.
    h, w = mask.shape
    lines = cv2.HoughLinesP(mask, 1, np.pi / 720, 90, minLineLength=int(.16 * w), maxLineGap=14)
    if lines is None:
        return None
    horizontal, sides = [], []
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        x1, x2, y1, y2 = x1 / w, x2 / w, y1 / h, y2 / h
        if abs(y1 - y2) < .025 and abs(x2 - x1) > .35:
            if min(x1, x2) <= x <= max(x1, x2) and -.003 <= min(y1, y2) - y <= .045:
                horizontal.append((min(x1, x2), min(y1, y2), max(x1, x2)))
        if abs(x1 - x2) < .04 and max(y1, y2) > .97:
            sides.append((min(x1, x2), max(x1, x2), min(y1, y2)))
    for left, top, right in sorted(horizontal, key=lambda v: v[0] - v[2]):
        if all(any(a - .015 <= edge <= b + .015 and start < top + .055
                   for a, b, start in sides) for edge in (left, right)):
            return (max(0, left - .008), top, min(1, right + .008), 1.)
    return None


def choice_group(lines):
    numbered = []
    for x, y, text in lines:
        match = re.match(r"^(\d{1,3})(?!\d)", text)
        if match:
            numbered.append((x, y, int(match[1])))
    if len(numbered) < 4:
        return None
    # Read ends in physical order. A stray digit in a mark is not a question
    # number unless other rows in the same column support the sequence.
    anchors = [(x, y, n) for x, y, n in numbered if n > 0 and
               any(abs(x - xx) < .035 and 0 < abs(y - yy) < .11 and
                   1 <= abs(n - nn) <= 5 and (n - nn) * (y - yy) > 0
                   for xx, yy, nn in numbered)]
    if not anchors:
        return None
    first = min(anchors, key=lambda a: a[0] + a[1])
    last = max(anchors, key=lambda a: a[2])
    if not 3 <= last[2] - first[2] + 1 <= 100:
        return None
    return first[2], last[2] - first[2] + 1


def subjective_rows(image, bounds, lines):
    left, top, right, bottom = bounds
    def anchors(rows):
        found = []
        for x, y, text in rows:
            number = question_heading(text)
            if number and left <= x < left + .13 * (right - left):
                index = int(number[1] or number[2] or number[3])
                if index > 0:
                    found.append((y, index))
        return sorted(found)

    starts = anchors(lines)
    if not starts or starts[0][0] > top + .055:
        h, w = image.shape
        x0, x1 = int((left+.014*(right-left))*w), int((left + .50*(right-left))*w)
        y0, y1 = int(top*h), int(min(bottom, top+.12)*h)
        crop = image[y0:y1, x0:x1]
        for sample in (crop, cv2.adaptiveThreshold(crop, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                                   cv2.THRESH_BINARY, 41, 13)):
            near = anchors([((x0+x*(x1-x0))/w, (y0+y*(y1-y0))/h, text)
                            for x, y, text in words_in_image(sample)])
            if near and near[0][0] <= top + .055:
                starts = near[:1] + [row for row in starts if row[1] != near[0][1]]
                break
    if not starts or starts[0][0] > top + .055:
        return []
    return starts


def ruled_subjective_boxes(image, mask, panels, heading, lines):
    """Find stacked answer boxes separated by rules that reach both side borders."""
    x, y = heading
    nearby = [box for box in panels if box[0] <= x <= box[2] and box[2] - box[0] >= .4
              and -.004 <= box[1] - y <= .045]
    if not nearby:
        return []
    left, start, right, bottom = min(nearby, key=lambda box: abs(box[1] - y))
    outer_bottom = min((b for l, t, r, b in panels if l <= left and r >= right and t < start
                       and b >= bottom + .06), default=1.)
    h, w = image.shape
    pad = .02 * (right - left)
    x0 = max(0, round((left - pad) * w))
    x1 = min(w, round((right + pad) * w))
    y0 = max(0, round((start - .005) * h))
    y1 = min(h, round(outer_bottom * h))
    width = (right - left) * w
    segments = cv2.HoughLinesP(mask[y0:y1, x0:x1], 1, np.pi / 720, 55,
                              minLineLength=round(width * .95), maxLineGap=round(width * .02))
    if segments is None:
        return []
    edges = [edge for l, t, r, b in panels
             if abs(l-left) < pad and abs(r-right) < pad and start-.006 <= t < b <= outer_bottom
             for edge in (t, b)]
    for ax, ay, bx, by in segments.reshape(-1, 4):
        if (abs(ay - by) > .025 * width or abs(min(ax, bx) + x0 - left * w) > .027 * width
                or abs(max(ax, bx) + x0 - right * w) > .027 * width):
            continue
        edges.append((ay + by + 2*y0) / (2*h))
    rules = []
    for edge in sorted(edges):
        if not rules or edge - rules[-1][0] > .007:
            rules.append([])
        rules[-1].append(edge)
    rules = [median(group) for group in rules]
    if len(rules) < 3 or abs(rules[0] - start) > .015:
        return []

    areas = []
    for top, end in zip(rules, rules[1:]):
        if end - top < .037:
            break
        inside = [(xx, yy, text) for xx, yy, text in lines if left <= xx < right and top <= yy < end]
        span = right - left
        header = [text for xx, yy, text in inside if xx <= left + .18 * span and yy < top + .037]
        marker = scored_heading(header)
        if marker is None:
            for crop_height in (.037, .042):
                crop = image[round((top + .003)*h):round(min(end, top + crop_height)*h),
                             round((left + .014*span)*w):round((left + .264*span)*w)]
                tile = cv2.copyMakeBorder(crop, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
                marker = scored_heading([text for xx, yy, text in words_in_image(tile) if xx < .56 and yy < .81])
                if marker:
                    break
        if marker is None or (areas and marker[0] <= areas[-1]["index"]):
            break
        index, score = marker
        if any(left <= xx <= left + .18 * span and yy >= top + .037 and scored_heading([text])
               for xx, yy, text in inside):
            # A readable second heading inside the same interval means a border
            # was missed. Do not treat both questions as a single printed box.
            return []
        bounds = (float(left), float(top), float(right), float(end))
        subs = margin_numbers(image, bounds, index, sub_numbers(inside, bounds))
        areas.append(dict(index=index, title=f"第{index}题", question_type="解答题",
                          sub_count=max(subs, default=1), sub_numbers=subs,
                          sub_points=printed_sub_points(inside, bounds, subs), full_score=score,
                          bbox=[v*1000 for v in bounds], confidence=.95, printed_box=True))
    return areas if len(areas) >= 2 else []


def scored_heading(lines):
    for text in lines:
        # The score annotation directly after the main question number keeps
        # answer-list numbers inside the writing area from becoming headings.
        hit = re.match(r"^(?:第)?([1-9]\d{0,2})(?:题|[.、:,·])?\((\d{1,3}(?:\.\d+)?)分[)〉]", text)
        if hit and 0 < float(hit[2]) <= 1000:
            return int(hit[1]), float(hit[2])
    return None


def find_booklet_area(path, page, previous=None):
    image = page_image(path, page)
    mask = cv2.adaptiveThreshold(image, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                 cv2.THRESH_BINARY_INV, 41, 11)
    return booklet_area(mask, panel_bounds(mask), previous)


def booklet_area(mask, panels, previous):
    numbered = find_numbered_page(mask, panels)
    if numbered:
        number, box = numbered
        continuation = bool(previous and previous.get("booklet_page") and number == previous["index"])
        return [dict(index=number, title=f"第{number}题", question_type="解答题", confidence=.98,
                     bbox=[v*1000 for v in box], continuation=continuation,
                     booklet_page=True, printed_box=True)]
    return []


def find_printed_areas(path, page, previous=None):
    image = page_image(path, page)
    mask = cv2.adaptiveThreshold(image, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                 cv2.THRESH_BINARY_INV, 41, 11)
    panels = panel_bounds(mask)
    numbered = booklet_area(mask, panels, previous)
    if numbered:
        return numbered
    lines = words_in_image(image)
    areas = []
    for x, y, heading in lines:
        kind = re.search(r"客观|主观|选择题|非选择题", heading)
        if not kind or len(heading) > 24:
            continue
        if kind[0] in ("主观", "非选择题"):
            boxes = ruled_subjective_boxes(image, mask, panels, (x, y), lines)
            if boxes:
                areas.extend(boxes)
                continue
        nearby = [b for b in panels if b[0] <= x < b[0]+.2*(b[2]-b[0])
                  and -.004 <= b[1]-y <= .045]
        bounds = min(nearby, key=lambda b: abs(b[1]-y)) if nearby else bottom_clipped_panel(mask, x, y)
        if bounds is None:
            continue
        l, t, r, b = bounds
        inside = [(xx, yy, text) for xx, yy, text in lines if l <= xx < r and t <= yy < b]
        if kind[0] in ("客观", "选择题"):
            group = choice_group(inside)
            if not group:
                continue
            score = printed_score(heading)
            if score is None:
                h, w = image.shape
                header = image[max(0, int((y-.009)*h)):min(h, int((t+.004)*h)),
                               max(0, int((l-.01)*w)):min(w, int((l+.45)*w))]
                if header.shape[0] >= 12 and header.shape[1] >= 20:
                    score = next((value for _, _, text in words_in_image(cv2.resize(header, None, fx=2, fy=2))
                                  if re.search("客观|选择", text)
                                  if (value := printed_score(text)) is not None), None)
            sections = [(group[0], t, b, QUESTION_TYPE, group[1], score, [])]
        else:
            starts = subjective_rows(image, bounds, inside)
            sections = []
            for i, (yy, index) in enumerate(starts):
                end = starts[i+1][0] - .002 if i+1 < len(starts) else b
                start = t if i == 0 else yy-.002
                subs = sub_numbers(inside, (l, start, r, end))
                for _, sy, text in inside:
                    if yy - .008 <= sy <= yy + .008:
                        subs.extend(int(m[1]) for m in re.finditer(r"\((\d{1,2})\)", text) if int(m[1]) <= 25
                                    and not (m.end() < len(text) and text[m.end()] == "分"))
                subs = margin_numbers(image, (l, start, r, end), index, subs)
                score = next((value for _, sy, text in inside if abs(sy - yy) < .012
                              and re.match(rf"^(?:第{index}题|{index}[.、:])", text)
                              if (value := printed_score(text)) is not None), None)
                sections.append((index, start, end, "解答题", max(subs, default=None), score, subs))
        for index, top, bottom, qtype, count, score, subs in sections:
            areas.append(dict(index=index, title=f"第{index}题", question_type=qtype,
                              sub_count=count, sub_numbers=subs, full_score=score, confidence=.85,
                              sub_points=printed_sub_points(inside, (l, top, r, bottom), subs),
                              bbox=[v*1000 for v in (l, top, r, bottom)]))
    # Some sheets omit section headings but label each writing box explicitly.
    # Only accept a question label at the beginning of a bordered answer panel.
    for x, y, text in lines:
        label = re.match(r"^第(\d{1,3})题", text)
        if not label or int(label[1]) == 0:
            continue
        if any(a["bbox"][0] <= x*1000 <= a["bbox"][2] and a["bbox"][1] <= y*1000 <= a["bbox"][3]
               for a in areas):
            continue
        candidates = [box for box in panels if box[0] <= x <= box[0]+.10
                      and box[1]-.025 <= y <= box[1]+.035]
        if not candidates:
            continue
        box = min(candidates, key=lambda s: (s[2]-s[0])*(s[3]-s[1]))
        if any(re.match(r"^第\d{1,3}题", other) and (xx, yy) != (x, y)
               and box[0] <= xx < box[2] and box[1] <= yy < box[3] for xx, yy, other in lines):
            continue
        index = int(label[1])
        if any(a["index"] == index for a in areas):
            continue
        areas.append(dict(index=index, title=f"第{index}题", question_type="", sub_count=None,
                          full_score=None, confidence=.8, bbox=[v*1000 for v in box]))
    known = {item["index"] for item in areas}
    areas.extend(item for item in section_scan(image, lines, panels, previous) if item["index"] not in known)
    return sorted(areas, key=lambda area: area["bbox"][1])
