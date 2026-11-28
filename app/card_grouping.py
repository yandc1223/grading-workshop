"""Determine page positions and group shuffled answer sheets using independent evidence."""

from __future__ import annotations

import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from unicodedata import normalize

import cv2
import numpy as np
import pymupdf
from PIL import Image

from .card_alignment import CardAlignment, homography
from .card_layout import identity


@dataclass
class PageReading:
    page: int
    side: str = "unknown"
    name: str = ""
    number: str = ""
    reliable: bool = False
    glyphs: set[str] = field(default_factory=set)
    crops: list[Image.Image] = field(default_factory=list)
    position: int | None = None
    position_source: str = ""
    owner_source: str = ""
    questions: set[int] = field(default_factory=set)
    digest: str = ""
    conflict: str = ""

    def label(self) -> dict:
        return {"page": self.page, "side": self.side, "name": self.name, "exam_number": self.number,
                "position": self.position, "position_source": self.position_source,
                "conflict": self.conflict}


@dataclass
class SheetGroup:
    anchor: int
    pages: list[int | None]
    evidence: list[str] = field(default_factory=list)
    review: bool = False

    def label(self) -> dict:
        return {"anchor": self.anchor, "pages": self.pages, "reasons": list(dict.fromkeys(self.evidence)),
                "review": self.review}


def key(value: str) -> str:
    return "".join(normalize("NFKC", value).split()).casefold()


def compatible(a: PageReading, b: PageReading) -> bool:
    if a.conflict or b.conflict:
        return False
    if not (a.reliable and b.reliable):
        return True
    return all(not left or not right or key(left) == key(right)
               for left, right in ((a.number, b.number), (a.name, b.name)))


def printed_marks(text: str) -> list[tuple[int, int | None]]:
    text = normalize("NFKC", text)
    marks = []
    for pattern in (
        r"第\s*(\d{1,3})\s*页(?:\s*(?:[/，,·-]\s*)?共\s*(\d{1,3})\s*页)?",
        r"\bpage\s+(\d{1,3})(?:\s+of\s+(\d{1,3}))?\b",
    ):
        marks.extend((int(page), int(total) if total else None) for page, total in re.findall(pattern, text, re.I))
    return marks


def printed_positions(text: str, size: int) -> set[int]:
    return {page for page, total in printed_marks(text)
            if 1 <= page <= size and total in (None, size)}


def question_numbers(text: str) -> set[int]:
    return {int(number) for number in re.findall(r"(?m)^\s*(\d{1,3})[.、．]\s*\S", text)
            if 0 < int(number) <= 300}


def _qr_fields(png: bytes) -> tuple[set[str], list[tuple[int, int | None]]]:
    with Image.open(io.BytesIO(png)) as image:
        gray = np.asarray(image.convert("L"))
    try:
        found, decoded, _, _ = cv2.QRCodeDetector().detectAndDecodeMulti(gray)
    except (cv2.error, UnicodeDecodeError):
        return set(), []
    numbers, marks = set(), []
    for value in decoded if found else ():
        if not value or len(value) > 2000:
            continue
        try:
            fields = json.loads(value)
        except ValueError:
            fields = dict(re.findall(r"(?:^|[&;\n])\s*(exam_number|candidate_id|准考证号|page|total)\s*[:=：]\s*([\w-]+)", value))
        if not isinstance(fields, dict):
            continue
        for field in ("exam_number", "candidate_id", "准考证号"):
            number = identity({"exam_number": fields.get(field)})["exam_number"]
            if number:
                numbers.add(number)
        page, total = str(fields.get("page", "")), str(fields.get("total", ""))
        if re.fullmatch(r"\d{1,3}", page) and (not total or re.fullmatch(r"\d{1,3}", total)):
            marks.append((int(page), int(total) if total else None))
    return numbers, marks


def local_reading(paper: Path, index: int, image: bytes, size: int) -> PageReading:
    with pymupdf.open(paper) as doc:
        page = doc[index]
        body = page.get_text()
        edge = "\n".join(page.get_text(clip=clip) for clip in (
            page.rect & pymupdf.Rect(0, 0, page.rect.width, .24 * page.rect.height),
            page.rect & pymupdf.Rect(0, .82 * page.rect.height, page.rect.width, page.rect.height),
        ))
    edge = normalize("NFKC", edge)
    numbers, qr_marks = _qr_fields(image)
    qr_number = bool(numbers)
    numbers.update(re.findall(r"(?:准考证号|考生编号|candidate\s*id|exam\s*number)\s*[:：]\s*([A-Za-z0-9-]{3,32})\b",
                              edge, re.I))
    marks = [*qr_marks, *printed_marks(edge)]
    positions = {page for page, total in marks if 1 <= page <= size and total in (None, size)}
    mismatched = sorted({total for page, total in marks if total is not None and 1 <= page <= total and size != total})
    numbers = {key(number): number for number in sorted(numbers)}
    reading = PageReading(index, questions=question_numbers(body), digest=hashlib.sha256(image).hexdigest())
    if mismatched:
        declared = "、".join(map(str, mismatched))
        reading.conflict = f"原页标注每份 {declared} 页，与设置的 {size} 页不符"
        return reading
    if len(numbers) > 1 or len(positions) > 1:
        reading.conflict = "本页的编号或页码线索冲突，请核对"
        return reading
    if numbers:
        reading.number = next(iter(numbers.values()))
        reading.reliable = True
        reading.owner_source = "二维码考生编号" if qr_number else "PDF 准考证号"
    if positions:
        reading.position = next(iter(positions))
        reading.position_source = ("二维码页码" if any(page == reading.position for page, _ in qr_marks)
                                   else "PDF 印刷页码")
    return reading


def infer_positions(readings: list[PageReading], paper: Path, size: int) -> None:
    """Use anchored printed question patterns and layout to recover pages without a readable page number."""
    profiles = defaultdict(list)
    for page in readings:
        if len(page.questions) >= 2 and not page.conflict:
            profiles[frozenset(page.questions)].append(page)
    ordered = sorted(profiles, key=min)
    if (len(ordered) == size and all(max(left) < min(right) for left, right in zip(ordered, ordered[1:]))
            and any(page.position == 1 for page in profiles[ordered[0]])
            and all(page.position in (None, slot) for slot, pattern in enumerate(ordered, 1)
                    for page in profiles[pattern])):
        for slot, pattern in enumerate(ordered, 1):
            for page in profiles[pattern]:
                if page.position is None:
                    page.position, page.position_source = slot, "印刷题号顺序"
    references = defaultdict(list)
    for page in readings:
        if page.position and not page.conflict:
            references[page.position].append(page)
    signatures = defaultdict(set)
    for slot, examples in references.items():
        for page in examples:
            signatures[slot].update(page.questions)
    known = Counter(question for signature in signatures.values() for question in signature)
    alignment = CardAlignment(str(paper))
    for page in readings:
        if page.position is not None or page.conflict:
            continue
        matched = [slot for slot, signature in signatures.items()
                   if len({q for q in page.questions & signature if known[q] == 1}) >= 2
                   and not any(q in other for q in page.questions - signature
                               for position, other in signatures.items() if position != slot)]
        if len(matched) == 1:
            page.position, page.position_source = matched[0], "印刷题号"
        elif len(references) == size and len(matched) == 0:
            try:
                target = alignment.features(page.page)
                matched = [slot for slot, examples in references.items()
                           if any(homography(alignment.template(source.page), target, min_inliers=44,
                                             min_coverage=.24, min_ratio=.60) is not None for source in examples[:2])]
            except (OSError, RuntimeError, ValueError, cv2.error):
                continue
            if len(matched) == 1:
                page.position, page.position_source = matched[0], "答题区版式"


def identity_groups(readings: list[PageReading], size: int) -> list[SheetGroup]:
    digests = Counter(page.digest for page in readings if page.digest)
    for page in readings:
        if page.digest and digests[page.digest] > 1:
            page.conflict = "疑似重复扫描，请核对原页"
    eligible = [page for page in readings if not page.conflict]
    numbered = defaultdict(list)
    first_names = Counter(key(page.name) for page in eligible
                          if page.position == 1 and page.reliable and page.name)
    for page in eligible:
        if page.reliable and page.number:
            numbered[key(page.number)].append(page)

    groups = []
    used = set()
    for pages in numbered.values():
        names = {key(page.name) for page in pages if page.name}
        slots = Counter(page.position for page in pages if page.position)
        duplicate_slots = {slot for slot, count in slots.items() if count > 1}
        if len(names) > 1:
            for page in pages:
                page.conflict = "考生编号相同，但姓名冲突"
            continue
        members = [None] * size
        unnumbered_slots = []
        safe_pages = []
        for page in pages:
            if page.position in duplicate_slots:
                page.conflict = "同一考生有多张相同页码，请核对"
                continue
            safe_pages.append(page)
            if page.position:
                members[page.position - 1] = page.page
                used.add(page.page)
            else:
                unnumbered_slots.append(page)
        if not safe_pages:
            continue
        incomplete = [i for i, item in enumerate(members) if item is None]
        reason = [next((page.owner_source for page in safe_pages if page.owner_source), "准考证号一致")]
        review = any(page.position and page.position_source not in ("PDF 印刷页码", "二维码页码")
                     for page in safe_pages if page.position_source)
        if len(incomplete) == len(unnumbered_slots) == 1 and not duplicate_slots:
            page = unnumbered_slots[0]
            members[incomplete[0]] = page.page
            used.add(page.page)
            reason.append("同一考生仅剩一页")
            review = True
        if any(item is not None for item in members):
            anchor = next(item for item in members if item is not None)
            groups.append(SheetGroup(anchor, members, reason, review))

    for page in eligible:
        if page.position == 1 and not page.conflict and page.page not in used:
            groups.append(SheetGroup(page.page, [page.page, *([None] * (size - 1))]))
            used.add(page.page)
    # Names alone are useful only when there is one reliable first-page anchor for that name.
    by_page = {page.page: page for page in readings}
    named = {key(by_page[group.anchor].name): group for group in groups
             if by_page[group.anchor].reliable and by_page[group.anchor].position == 1
             and first_names[key(by_page[group.anchor].name)] == 1}
    by_slot = defaultdict(list)
    for page in eligible:
        group = named.get(key(page.name)) if page.name and page.reliable else None
        if (group is not None and not page.conflict and page.page not in used and page.position
                and group.pages[page.position - 1] is None and compatible(page, by_page[group.anchor])):
            by_slot[(group.anchor, page.position)].append(page)
    for group in groups:
        for slot in range(1, size + 1):
            candidates = by_slot.get((group.anchor, slot), [])
            if len(candidates) == 1:
                group.pages[slot - 1] = candidates[0].page
                group.evidence.append("姓名与页码一致")
                group.review = True
    return sorted(groups, key=lambda group: group.anchor)


def style_groups(groups: list[SheetGroup], links: list[dict], readings: list[PageReading], size: int) -> list[dict]:
    """Compare a loose page with every available anchor and fill unique mutual choices."""
    by_page = {page.page: page for page in readings}
    grouped = {page: group for group in groups for page in group.pages if page is not None}
    scored = defaultdict(list)
    for link in links:
        group = grouped.get(link["front"])
        page = by_page[link["back"]]
        slot = page.position or (2 if size == 2 else None)
        if (group and page.page not in grouped and slot and group.pages[slot - 1] is None
                and all(compatible(page, by_page[member]) for member in group.pages if member is not None)):
            scored[(group.anchor, slot, page.page)].append(link)
    candidates = []
    for (anchor, slot, page), evidence in scored.items():
        best = max(evidence, key=lambda link: link["similarity"])
        support = sum(link["similarity"] >= 70 for link in evidence)
        score = min(100, best["similarity"] + (5 if support >= 2 else 0))
        reason = best["reason"]
        if support >= 2:
            reason = "同一组有多页字迹支持 · " + reason
        disagreement = best["similarity"] >= 50 and any(link["similarity"] < 40 for link in evidence)
        if disagreement:
            score = min(score, 64)
            reason = "对照页之间的字迹结果不一致 · " + reason
        candidates.append({"anchor": anchor, "slot": slot, "page": page, "similarity": score,
                           "reason": reason, "conflict": disagreement})
    by_anchor = {group.anchor: group for group in groups}
    pool = [candidate for candidate in candidates if candidate["similarity"] >= 50 and not candidate["conflict"]]
    # Weaker but distinct matches are useful as reviewable suggestions.
    for threshold, margin in ((85, 8), (65, 7), (50, 6)):
        while pool:
            by_slot, by_loose = defaultdict(list), defaultdict(list)
            for item in pool:
                by_slot[item["anchor"], item["slot"]].append(item)
                by_loose[item["page"]].append(item)
            chosen = [item for item in pool if item["similarity"] >= threshold
                      and all(other is item or item["similarity"] - other["similarity"] >= margin
                              for pool_group in (by_slot[item["anchor"], item["slot"]], by_loose[item["page"]])
                              for other in pool_group)]
            if not chosen:
                break
            for item in chosen:
                group = by_anchor[item["anchor"]]
                group.pages[item["slot"] - 1] = item["page"]
                if item["similarity"] < 65:
                    group.evidence.append(f"第 {item['slot']} 页相似度偏低，请重点核对")
                group.review = True
            slots = {(item["anchor"], item["slot"]) for item in chosen}
            selected = {item["page"] for item in chosen}
            pool = [item for item in pool if item["page"] not in selected
                    and (item["anchor"], item["slot"]) not in slots]
    return sorted(candidates, key=lambda item: -item["similarity"])
