"""Read local grading dimensions and reconcile them with the recorded question score."""

from __future__ import annotations

import math
import re
from unicodedata import normalize

from .schemas import Question

TOLERANCE = .0051
NUMBER_LABEL = re.compile(
    r"^(?:第\s*(\d+)\s*(?:小题|小问|题|空|问|句)|(?:第\s*)?\(\s*(\d+)\s*\)(?:\s*题)?"
    r"|(\d+)\s*[.、:](?!\d))"
)


def same_score(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=0, abs_tol=TOLERANCE)


def declared_fill_total(question: Question) -> float | None:
    """Only infer a rubric total from a complete series of explicit blank weights."""
    rubric = normalize("NFKC", question.rubric)
    if question.sub_count < 2 or question.question_type not in ("", "填空题"):
        return None
    if re.search(r"封顶|上限|任选|附加|不累计|整体", rubric):
        return None
    blank = re.compile(r"(?m)^[ \t]*第\s*(\d{1,3})\s*空\s*\(\s*(\d+(?:\.\d+)?)\s*分\s*\)")
    groups = list(re.finditer(r"(?m)^[ \t]*第\s*(\d{1,3})\s*(?:小题|题)(?![\d空])", rubric))
    if groups:
        if [int(match[1]) for match in groups] != list(range(1, question.sub_count + 1)):
            return None
        sections = [blank.findall(rubric[match.end():groups[i + 1].start() if i + 1 < len(groups) else len(rubric)])
                    for i, match in enumerate(groups)]
        if not all(parts and [int(n) for n, _ in parts] == list(range(1, len(parts) + 1))
                   for parts in sections):
            return None
        weights = [points for parts in sections for _, points in parts]
    else:
        parts = blank.findall(rubric)
        if [int(n) for n, _ in parts] != list(range(1, question.sub_count + 1)):
            return None
        weights = [points for _, points in parts]
    return math.fsum(map(float, weights))


def reconcile(question: Question, total: float, dimensions: list[dict]) -> tuple[dict[int, float], str]:
    count = question.sub_count
    if count == 1:
        return {1: total}, ""
    if not dimensions:
        return {}, "未记录小题分"
    if any(type(part.get("score")) not in (int, float) or not 0 <= part["score"] <= question.full_score
           for part in dimensions):
        return {}, "小题分格式无效"
    scores = [part["score"] for part in dimensions]
    if not same_score(math.fsum(scores), total):
        return {}, "明细合计与本题总分不一致"

    points: dict[int, list[float]] = {}
    for part in dimensions:
        number = part.get("number")
        if isinstance(number, str) and re.fullmatch(r"[0-9]{1,4}", number.strip()):
            number = int(number)
        if number is None:
            name = normalize("NFKC", str(part.get("name") or "")).strip()
            match = NUMBER_LABEL.match(name)
            number = int(next(group for group in match.groups() if group is not None)) if match else 0
        if type(number) is not int or not 1 <= number <= count:
            if part.get("number") is not None or number != 0:
                return {}, "小题编号缺失或明细不完整"
            continue
        points.setdefault(number, []).append(part["score"])
    if len(points) == count and sum(len(parts) for parts in points.values()) == len(dimensions):
        return {number: round(math.fsum(parts), 4) for number, parts in sorted(points.items())}, ""

    # An unlabeled, complete uniform breakdown is unambiguous even if rows were reordered.
    if not points and len(scores) == count and all(score == scores[0] for score in scores):
        maxima = [part.get("max") for part in dimensions]
        if (all(type(full) in (int, float) and 0 < full <= question.full_score for full in maxima)
                and all(full == maxima[0] for full in maxima)
                and same_score(math.fsum(maxima), question.full_score)):
            return dict.fromkeys(range(1, count + 1), scores[0]), ""
    return {}, "小题编号缺失或明细不完整"
