"""Map sample answer boxes onto a photo using matching printed features."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from collections.abc import Iterable

import cv2
import numpy as np
import pymupdf

from .schemas import ProjectMeta, Question, Region


@dataclass
class Features:
    points: np.ndarray
    descriptors: np.ndarray | None
    width: int
    height: int


class CardAlignment:
    def __init__(self, paper_file: str):
        self.paper_file = paper_file
        self.template = lru_cache(maxsize=32)(self.features)

    def features(self, index: int) -> Features:
        with pymupdf.open(self.paper_file) as doc:
            page = doc[index]
            scale = 1500 / max(page.rect.width, page.rect.height)
            photo = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY)
        image = np.frombuffer(photo.samples, dtype=np.uint8).reshape(photo.height, photo.width)
        keys, descriptors = cv2.SIFT_create(nfeatures=3000).detectAndCompute(image, None)
        points = np.float32([key.pt for key in keys])
        return Features(points, descriptors, photo.width, photo.height)

    def regions(self, project: ProjectMeta, page: int, questions: list[Question]) -> dict[int, Region]:
        sources: dict[int, list[Question]] = {}
        for question in questions:
            if page in question.page_regions:
                continue
            source = template_page(project, question, page % project.pages_per_student)
            if source is not None:
                sources.setdefault(source, []).append(question)

        if not sources:
            return {}
        target = self.features(page)
        located = {}
        for source, items in sources.items():
            reference = self.template(source)
            matrix = homography(reference, target)
            if matrix is None:
                continue
            for question in items:
                original = next(r for r in question.regions if r.page == page % project.pages_per_student)
                region = project_region(original, reference, target, matrix)
                if region:
                    located[question.index] = region
        return located


def template_page(project: ProjectMeta, question: Question, relative: int | None = None) -> int | None:
    if not question.regions:
        return None
    reference = question.regions[0] if relative is None else next((r for r in question.regions if r.page == relative), None)
    if reference is None:
        return None
    sources = [question.template_page, *(i for i, region in question.page_regions.items()
                                        if region.model_dump(exclude={"label"}) == reference.model_dump(exclude={"label"}))]
    return next((i for i in sources if i is not None and 0 <= i < project.page_count and
                 i % project.pages_per_student == reference.page), None)


def match_exam_page(target: Features, candidates: Iterable[ProjectMeta], relative: int
                    ) -> list[tuple[Question, Region]]:
    for candidate in candidates:
        if not candidate.paper_file:
            continue
        pages: dict[int, list[Question]] = {}
        for question in candidate.questions:
            source = template_page(candidate, question, relative)
            if source is not None:
                pages.setdefault(source, []).append(question)
        alignment = CardAlignment(candidate.paper_file)
        for page, questions in pages.items():
            if len({question.index for question in questions}) != len(questions):
                continue
            try:
                reference = alignment.template(page)
                matrix = homography(reference, target, min_inliers=75, min_coverage=.30, min_ratio=.50)
                if matrix is None:
                    continue
                projected = [project_region(next(r for r in question.regions if r.page == relative),
                                            reference, target, matrix) for question in questions]
            except (OSError, RuntimeError, ValueError, cv2.error):
                continue
            if all(projected):
                return [(question, region.model_copy(update={"page": relative}))
                        for question, region in zip(questions, projected)]
    return []


def homography(source: Features, target: Features, *, min_inliers: int = 18,
               min_coverage: float = .12, min_ratio: float = .45) -> np.ndarray | None:
    if source.descriptors is None or target.descriptors is None or len(target.descriptors) < 2:
        return None
    pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(source.descriptors, target.descriptors, k=2)
    matches = [pair[0] for pair in pairs if len(pair) == 2 and pair[0].distance < .74 * pair[1].distance]
    if len(matches) < 20:
        return None
    before = source.points[[match.queryIdx for match in matches]]
    after = target.points[[match.trainIdx for match in matches]]
    matrix, mask = cv2.findHomography(before, after, cv2.RANSAC, 4)
    if matrix is None or mask is None or not np.isfinite(matrix).all():
        return None
    inliers = before[mask.ravel().astype(bool)]
    if len(inliers) < max(min_inliers, len(matches) * min_ratio):
        return None
    if cv2.contourArea(cv2.convexHull(inliers)) < source.width * source.height * min_coverage:
        return None
    return matrix


def project_region(region: Region, source: Features, target: Features, matrix: np.ndarray) -> Region | None:
    x, y, w, h = region.x, region.y, region.w, region.h
    corners = np.float32(region.corners or [(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
    corners *= (source.width, source.height)
    outline = cv2.perspectiveTransform(corners[None, :, :], matrix)[0]
    outline /= (target.width, target.height)
    if (not np.isfinite(outline).all() or outline.min() < -.012 or outline.max() > 1.012
            or not cv2.isContourConvex(outline)
            or not .25 * w * h <= cv2.contourArea(outline, oriented=True) <= 4 * w * h):
        return None
    outline = np.clip(outline, 0, 1)
    left, top = outline.min(axis=0)
    right, bottom = outline.max(axis=0)
    return Region(page=region.page, x=float(left), y=float(top), w=float(right - left),
                  h=float(bottom - top), corners=outline.tolist())
