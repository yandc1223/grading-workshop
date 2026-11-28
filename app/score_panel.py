"""Find compact floating control panels and index their visible rectangular controls."""
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re
from subprocess import SubprocessError
from unicodedata import normalize

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .printed_card import printed_lines


def trim_answer_margin(image, bounds):
    """Remove a uniform web canvas beyond a clearly visible paper edge."""
    left, top, right, bottom = (round(value) for value in bounds)
    width, height = right-left, bottom-top
    if width < .32*image.width or height < .42*image.height:
        return bounds
    inset = round(.22*height)
    band = np.asarray(image.crop((left, top+inset, right, bottom-inset)).convert("RGB"))[::3]
    paper = (band.min(axis=2) >= 253).mean(axis=0) >= .82
    paper_columns = np.flatnonzero(paper)
    if len(paper_columns) < .12*image.width or paper_columns[0] > .05*image.width:
        return bounds
    edge = int(paper_columns[-1])+1
    if width-edge < .07*image.width or paper[:edge].mean() < .88:
        return bounds
    # Require a visible vertical border and a large, nearly uniform background past it.
    gap = max(5, round(.006*image.width))
    border = band[:, edge:min(edge+gap,width)].min(axis=2)
    outside = band[:, edge+gap:]
    if outside.size == 0 or (border.min(axis=1) < 224).mean() < .74:
        return bounds
    background = np.median(outside.reshape(-1, 3), axis=0)
    if background.min() >= 253 or (np.abs(outside-background).max(axis=2) <= 3).mean() < .96:
        return bounds
    return bounds[0], bounds[1], left+edge+gap, bounds[3]


def visible_submit_buttons(image):
    """Read exact submit labels from compact, solid-color button faces."""
    rgb = np.asarray(image.convert("RGB"))
    chroma = np.uint8((np.ptp(rgb, axis=2) >= 64) & (rgb.max(axis=2) >= 105))*255
    shapes, _ = cv2.findContours(chroma, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    buttons = []
    for shape in shapes:
        x, y, width, height = cv2.boundingRect(shape)
        if (height < 14 or height > .13*image.height or width > .42*image.width
                or not 1.45 <= width/height <= 13 or cv2.contourArea(shape) < .76*width*height):
            continue
        inset = max(2, round(height*.12))
        tile = rgb[y+inset:y+height-inset, x+inset:x+width-inset]
        # Text has much lower saturation than its solid background.
        text = np.uint8(np.ptp(tile, axis=2) < 47)
        if not .015 <= text.mean() <= .31:
            continue
        gray = cv2.cvtColor(rgb[y:y+height, x:x+width], cv2.COLOR_RGB2GRAY)
        buttons.extend(((x, y, x+width, y+height), patch) for patch in (gray, cv2.bitwise_not(gray)))
    if not buttons or len(buttons) > 40:
        return []
    row_height = 96
    montage = np.full((row_height*len(buttons), 540), 255, np.uint8)
    for i, (_, tile) in enumerate(buttons):
        scale = min(2, 500/tile.shape[1], 72/tile.shape[0])
        patch = cv2.resize(tile, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        y = i*row_height + (row_height-patch.shape[0])//2
        montage[y:y+patch.shape[0], 15:15+patch.shape[1]] = patch
    labels = {"提交", "提交分数", "提交评分", "提交得分", "提交评阅", "保存并换卷", "保存并下一份",
              "submitscore", "submitgrade"}
    recognized = set()
    try:
        for line in printed_lines(montage):
            if not line:
                continue
            rows = {int((word[2]+word[4]/2)//row_height) for word in line}
            label = normalize("NFKC", "".join(word[0] for word in line)).replace(" ", "").lower()
            if len(rows) == 1 and label in labels:
                i = rows.pop()
                if 0 <= i < len(buttons):
                    recognized.add(buttons[i][0])
    except (SubprocessError, OSError, RuntimeError, ValueError):
        return []
    return sorted(recognized)


def has_step_buttons(image, bounds):
    """Identify repeated +N/-N labels on a visually located scoring keypad."""
    tile = np.asarray(image.crop(tuple(round(value) for value in bounds)).convert("L"))
    if tile.shape[0] < 35 or tile.shape[1] < 105:
        return False
    try:
        labeled = set()
        for line in printed_lines(tile):
            label = normalize("NFKC", " ".join(word[0] for word in line))
            label = re.sub(r"\s+", "", label)
            if match := re.fullmatch(r"[+−–一-]([0-9]{1,2})(?:[.,][05])?", label):
                labeled.add(int(match[1]))
    except (SubprocessError, OSError, RuntimeError, ValueError):
        return False
    return len(labeled) >= 2


def _glyph_vector(mask):
    x, y, w, h = cv2.boundingRect(mask)
    if h < 5 or not 1.2 <= w/h <= 3.2:
        return None
    glyph = cv2.resize(mask[y:y+h, x:x+w], (48, 24), interpolation=cv2.INTER_AREA).astype(np.float32)
    glyph -= glyph.mean()
    return glyph.ravel() / max(float(np.linalg.norm(glyph)), 1.)


@lru_cache(maxsize=1)
def _button_labels():
    labels = {name: [] for name in ("满分", "零分", "提交")}
    for face in ("msyh.ttc", "simsun.ttc"):
        for size in (12, 14, 16, 20):
            try:
                font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / face), size)
            except OSError:
                continue
            for name, samples in labels.items():
                tile = Image.new("L", (90, 40))
                ImageDraw.Draw(tile).text((2, 2), name, font=font, fill=255)
                vector = _glyph_vector(np.uint8(np.asarray(tile)>90)*255)
                if vector is not None:
                    samples.append(vector)
    return labels


@dataclass
class ScorePanel:
    bounds: tuple
    controls: list

    def labeled_total(self, image):
        """Require all three button labels and an unambiguous editable row between them."""
        matches = {}
        for number, (x, y, w, h, colored) in enumerate(self.controls, 1):
            if not colored or w < 1.4*h:
                continue
            inset = max(2, round(.11*h))
            tile = np.asarray(image.crop((x+inset,y+inset,x+w-inset,y+h-inset)).convert("RGB"))
            light = tile.min(axis=2)
            vector = _glyph_vector(np.uint8(light > np.median(light)+47)*255)
            if vector is None:
                continue
            scores = sorted(((max((float(vector @ sample) for sample in samples), default=0), label)
                             for label, samples in _button_labels().items()), reverse=True)
            score, label = scores[0]
            if score >= .48 and score-scores[1][0] >= .14:
                if label in matches:
                    return None
                matches[label] = (number, y, h)
        if len(matches) != 3:
            return None
        _, fy, fh = matches["满分"]
        _, zy, zh = matches["零分"]
        submit_id, sy, _ = matches["提交"]
        if abs(fy-zy) > .35*max(fh,zh):
            return None
        fields = [i for i, (_, y, w, h, color) in enumerate(self.controls, 1)
                  if not color and w >= 1.22*h and max(fy+fh,zy+zh) < y and y+h < sy]
        if len(fields) != 1:
            return None
        x, y, w, h, _ = self.controls[fields[0]-1]
        adjacent = [1 for bx, by, bw, bh, color in self.controls if not color and
                    x+w <= bx <= x+w+4*h and abs(by+bh/2-y-h/2) <= .25*h and
                    .75*h <= bh <= 1.45*h and .8 <= bw/bh <= 1.2]
        return (fields[0], submit_id) if len(adjacent)==2 else None

    def detail(self, image):
        crop = image.crop(self.bounds).convert("RGB")
        scale = min(4, 640 / crop.width, 850 / crop.height)
        size = (round(crop.width * scale), round(crop.height * scale))
        original = crop.resize(size, Image.Resampling.LANCZOS)
        row_height = 54
        view = Image.new("RGB", (size[0]+340, max(size[1], row_height*len(self.controls))), "#eef2f8")
        view.paste(original)
        draw = ImageDraw.Draw(view)
        font = ImageFont.load_default(size=24)
        for number, (x, y, w, h, _) in enumerate(self.controls, 1):
            tile = image.crop((x, y, x+w, y+h))
            ratio = min(245/w, 46/h)
            tile = tile.resize((round(w*ratio), round(h*ratio)), Image.Resampling.LANCZOS)
            top = (number-1)*row_height
            draw.text((size[0]+10, top+12), f"C{number}", fill="#102442", font=font)
            view.paste(tile, (size[0]+86, top+(row_height-tile.height)//2))
        return view

    def position(self, index, size, *, field=False):
        if isinstance(index, str):
            label = index.strip().upper().removeprefix("C")
            index = int(label) if label.isascii() and label.isdecimal() and len(label)<=2 else None
        if type(index) is not int or not 1 <= index <= len(self.controls):
            raise ValueError("评分面板内未能确认得分框或提交按钮，请手动框选")
        x, y, w, h, colored = self.controls[index-1]
        if field and (colored or w < 1.22*h):
            raise ValueError("候选位置更像快捷按钮，请手动核对得分框")
        return [1000*x/size[0], 1000*y/size[1], 1000*(x+w)/size[0], 1000*(y+h)/size[1]]


def floating_panel(image):
    rgb = np.asarray(image.convert("RGB"))
    white = cv2.inRange(rgb, (242, 242, 242), (255, 255, 255))
    panels = []
    for contour in cv2.findContours(white, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if not (100 <= w <= image.width*.48 and 75 <= h <= image.height*.85
                and .38 <= w/h <= 4 and cv2.contourArea(contour) > .88*w*h):
            continue
        crop = rgb[y:y+h, x:x+w]
        gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
        edges = cv2.Canny(gray, 20, 60)
        controls = []
        for border in cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
            u, v, cw, ch = cv2.boundingRect(border)
            if not (14 <= ch <= h*.36 and ch*.9 <= cw < w*.98 and
                    cv2.contourArea(border) > .85*cw*ch):
                continue
            if any(abs(x+u-a)<=3 and abs(y+v-b)<=3 and abs(cw-c)<=5 and abs(ch-d)<=5
                   for a,b,c,d,_ in controls):
                continue
            interior = crop[v+2:v+ch-2, u+2:u+cw-2]
            colored = np.mean(np.ptp(interior, axis=2)>50) > .48
            if colored or np.mean(np.min(interior, axis=2)>223) > .65:
                controls.append((x+u, y+v, cw, ch, colored))
        if (3 <= len(controls) <= 32 and sum(c[4] for c in controls)>=2
                and any(not color and cw >= 1.22*ch for _, _, cw, ch, color in controls)):
            panels.append(ScorePanel((x,y,x+w,y+h), sorted(controls, key=lambda c:(c[1], c[0]))))
    return panels[0] if len(panels)==1 else None

def control_outline(image, estimate):
    """Snap a local estimate to a full visible rectangular border."""
    gray = np.asarray(image.convert("L"))
    edges = cv2.Canny(gray, 16, 55)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    x1, y1, x2, y2 = estimate
    width, height = x2 - x1, y2 - y1
    candidates = []
    for contour in cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if not (.60 * width <= w <= 1.6 * width and .60 * height <= h <= 1.6 * height):
            continue
        if cv2.contourArea(contour) < .80 * w * h:
            continue
        if x < 1 or y < 1 or x + w >= image.width or y + h >= image.height:
            continue
        overlap = max(0, min(x+w, x2)-max(x, x1)) * max(0, min(y+h, y2)-max(y, y1))
        similarity = overlap / (w*h + width*height - overlap)
        if similarity >= .58:
            candidates.append((similarity, (x, y, x+w, y+h)))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    best, box = candidates[0]
    for similarity, other in candidates[1:]:
        if best - similarity > .08:
            break
        offsets = [abs(a-b) for a, b in zip(box, other)]
        if max(offsets[0::2]) > .16 * width or max(offsets[1::2]) > .16 * height:
            return None
    return box


def expand_keyboard(image, estimate):
    """Recover complete aligned keys around a proposed keyboard on a flat background."""
    left, top, right, bottom = estimate
    ref_width, ref_height = right-left, bottom-top
    if not (ref_width >= 36 and ref_height >= 18):
        return None
    x0, y0 = max(0, round(left-.45*ref_width)), max(0, round(top-.55*ref_height))
    x1 = min(image.width, round(right+.45*ref_width))
    y1 = min(image.height, round(bottom+.65*ref_height))
    gray = np.asarray(image.crop((x0,y0,x1,y1)).convert("L"))
    # Color and strong luminance thresholds miss thin gray borders common in light panels.
    high = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, np.ones((5,5), np.uint8))
    strokes = np.uint8(high >= 7)*255
    keys = []
    for contour in cv2.findContours(strokes, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if not (12 <= h <= .52*ref_height and 15 <= w <= .57*ref_width and .65 <= w/h <= 2.7
                and cv2.contourArea(contour) >= .78*w*h):
            continue
        key = (x+x0, y+y0, w, h)
        if not any(abs(key[0]-a)<4 and abs(key[1]-b)<4 for a,b,_,_ in keys):
            keys.append(key)
    if len(keys) < 6 or len(keys) > 160:
        return None
    proposals = set()
    for width, height in sorted(set((w,h) for _,_,w,h in keys)):
        rows = []
        for key in sorted((key for key in keys if abs(key[2]-width)<=max(3,.10*width)
                           and abs(key[3]-height)<=max(3,.10*height)), key=lambda k:k[1]):
            if not rows or abs(rows[-1][0][1]-key[1]) > .18*height:
                rows.append([])
            rows[-1].append(key)
        # Use the row with the most keys inside the proposal to find its columns.
        anchored = [[key for key in row if left <= key[0]+key[2]/2 <= right
                     and top <= key[1]+key[3]/2 <= bottom] for row in rows]
        reference = max(anchored, key=len, default=[])
        if len(reference) < 3:
            continue
        columns = sorted(k[0] for k in reference)
        pitch = float(np.median(np.diff(columns)))
        if not .95*width <= pitch <= 1.68*width or any(abs(b-a-pitch)>.16*pitch for a,b in zip(columns,columns[1:])):
            continue
        anchor_y = reference[0][1]
        neighbors = [row for row in rows if abs(row[0][1]-anchor_y) <= 1.65*height or
                     any(abs(row[0][1]-other[0][1]) <= 1.65*height for other in anchored if other)]
        aligned = []
        for row in neighbors:
            match = [key for key in row if abs((key[0]-columns[0])/pitch-round((key[0]-columns[0])/pitch)) <= .14
                     and columns[0]-1.2*pitch <= key[0] <= columns[-1]+1.2*pitch]
            if match:
                aligned.append(match)
        if sum(len(row)>=3 for row in aligned) < 2:
            continue
        gaps = [after[0][1]-before[0][1] for before,after in zip(aligned,aligned[1:])]
        if any(not .80*height <= gap <= 1.65*height for gap in gaps):
            continue
        group = [key for row in aligned for key in row]
        box = (min(k[0] for k in group), min(k[1] for k in group),
               max(k[0]+k[2] for k in group), max(k[1]+k[3] for k in group))
        if box[2]-box[0] >= .90*ref_width and box[3]-box[1] >= .85*ref_height:
            proposals.add(box)
    if not proposals:
        return None
    # Minor contour differences are expected. Larger disagreements indicate more
    # than one plausible grid and require the existing manual preview instead.
    if any(max(box[i] for box in proposals)-min(box[i] for box in proposals)>4 for i in range(4)):
        return None
    return (max(0,min(left, *(b[0]-2 for b in proposals))), max(0,min(top, *(b[1]-2 for b in proposals))),
            min(image.width,max(right, *(b[2]+2 for b in proposals))),
            min(image.height,max(bottom, *(b[3]+2 for b in proposals))))

def score_button_groups(buttons):
    """Group adjacent numbered controls into rows, then join a wrapped score sequence."""
    rows = []
    for value, (left, top, right, bottom) in sorted(buttons, key=lambda item: (item[1][1], item[1][0])):
        height = bottom - top
        center = (top + bottom) / 2
        row = next((row for row in reversed(rows)
                    if abs(center - row[0]) <= .45 * min(height, row[1])), None)
        if row is None:
            row = (center, height, [])
            rows.append(row)
        row[2].append((value, (left, top, right, bottom)))

    sequences = []
    for _, row_height, row in rows:
        current = []
        for value, bounds in sorted(row, key=lambda item: item[1][0]):
            if current and (value <= current[-1][0] or bounds[0] - current[-1][1][2] > 2 * row_height):
                sequences.append(current)
                current = []
            current.append((value, bounds))
        if current:
            sequences.append(current)

    joined = []
    for sequence in sequences:
        value, (left, top, _, bottom) = sequence[0]
        nearby = []
        for previous in joined:
            last_value = previous[-1][0]
            tail = max(box[3] for _, box in previous)
            # A leading full-score shortcut can shift only the first numeric row.
            first = previous[0][1]
            pitch = first[2] - first[0]
            if len(previous) > 1 and previous[1][1][1] == first[1]:
                pitch = previous[1][1][0] - first[0]
            offset = first[0] - left
            shifted = (previous[0][0] == 0 and len(previous) >= 2
                       and abs(offset-pitch) <= .24*(bottom-top)
                       and value-last_value == previous[1][0]-previous[0][0])
            if (last_value < value and 0 <= top - tail <= .9 * (bottom - top)
                    and (abs(offset) <= .6 * (bottom - top) or shifted)):
                nearby.append(previous)
        if len(nearby) == 1:
            nearby[0].extend(sequence)
        elif len(sequence) >= 2 or value == 0:
            joined.append(sequence)

    groups = []
    for sequence in joined:
        if len(sequence) < 2 or sequence[0][0] != 0:
            continue
        x1, y1 = (min(b[axis] for _, b in sequence) for axis in (0, 1))
        x2, y2 = (max(b[axis] for _, b in sequence) for axis in (2, 3))
        members = set(sequence)
        # Never create a rectangle that would capture another row's scoring control.
        if any((v, b) not in members and x1 <= (b[0]+b[2])/2 < x2 and y1 <= (b[1]+b[3])/2 < y2
               for v, b in buttons):
            continue
        groups.append(((x1, y1, x2, y2), sequence[-1][0]))
    return groups

def keyboard_grids(image):
    """Locate repeated key outlines inside compact light panels, including short last rows."""
    rgb = np.asarray(image.convert("RGB"))
    white = cv2.inRange(rgb, (240, 240, 240), (255, 255, 255))
    grids = []
    for contour in cv2.findContours(white, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if not (85 <= w <= image.width * .60 and 60 <= h <= image.height * .85
                and cv2.contourArea(contour) >= .85*w*h):
            continue
        panel = rgb[y:y+h, x:x+w]
        # Thin low-contrast outlines remain visible even around white keys.
        gray = cv2.cvtColor(panel, cv2.COLOR_RGB2GRAY)
        ink = np.uint8((gray < 251) & (np.ptp(panel, axis=2) < 48))*255
        proposals = []
        for gap in (2, max(4, min(12, round(w/52)))):
            horizontal = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((1,gap), np.uint8))
            length = max(8, min(19, round(w/18)))
            horizontal = cv2.morphologyEx(horizontal, cv2.MORPH_OPEN, np.ones((1,length), np.uint8))
            # A selection outline can cut every edge of a key. Pair its top and
            # bottom strokes independently of whether its four corners connect.
            strokes = []
            for line in cv2.findContours(horizontal, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
                u, v, lw, lh = cv2.boundingRect(line)
                if length <= lw <= .49*w and lh <= max(5,h*.022):
                    strokes.append((u,v,lw,lh))
            keys = []
            for u,v,lw,lh in strokes:
                matches = [(b,a,bw,bh) for a,b,bw,bh in strokes if abs(a-u)<=max(4,.14*lw)
                           and abs(bw-lw)<=max(4,.17*lw) and max(10,lw*.35)<=b-v<=lw*1.4]
                if matches:
                    b,a,bw,bh = min(matches)
                    keys.append((min(a,u),v,max(a+bw,u+lw)-min(a,u),b+bh-v))
            for _, _, cw, ch in keys:
                similar = [k for k in keys if abs(k[2]-cw)<=max(3,cw*.12) and abs(k[3]-ch)<=max(3,ch*.12)]
                if len(similar) < 5:
                    continue
                rows = []
                for k in sorted(similar, key=lambda k:(k[1],k[0])):
                    if not rows or abs(k[1]-rows[-1][0][1]) > .24*ch:
                        rows.append([])
                    rows[-1].append(k)
                if len(rows) < 2:
                    continue
                anchor = max(rows, key=len)
                columns = sorted(k[0] for k in anchor)
                if len(columns)<3 or any(not .82*cw <= b-a <= 1.85*cw for a,b in zip(columns,columns[1:])):
                    continue
                if any(any(min(abs(k[0]-c) for c in columns) > .18*cw for k in row) for row in rows):
                    continue
                if any(not .83*ch <= b[0][1]-a[0][1] <= 1.85*ch for a,b in zip(rows,rows[1:])):
                    continue
                bounds = (x+min(k[0] for k in similar)-1, y+min(k[1] for k in similar)-1,
                          x+max(k[0]+k[2] for k in similar)+1, y+max(k[1]+k[3] for k in similar)+1)
                proposals.append(bounds)
                break
        if proposals:
            # Both passes must describe the same cluster before combining their edges.
            if len(proposals)==2 and any(proposals[0][i] >= proposals[1][i+2] or
                                         proposals[1][i] >= proposals[0][i+2] for i in (0,1)):
                continue
            grids.append((max(x,min(b[0] for b in proposals)-3), max(y,min(b[1] for b in proposals)-3),
                          min(x+w,max(b[2] for b in proposals)+3), min(y+h,max(b[3] for b in proposals)+3)))
    return sorted(grids, key=lambda b:(b[1],b[0]))
