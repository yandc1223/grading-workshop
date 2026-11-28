"""数据模型。坐标统一使用归一化值（0~1），相对页面宽高，便于跨页复用。"""
from __future__ import annotations

import time
import uuid
from typing import Any, Literal, NamedTuple
from typing import Annotated

from pydantic import BaseModel, Field


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def now_ts() -> float:
    return time.time()


class Region(BaseModel):
    page: int = 0
    x: float = 0.05
    y: float = 0.05
    w: float = 0.9
    h: float = 0.6
    label: str = ""
    corners: list[tuple[float, float]] | None = None


class Anchor(BaseModel):
    """锚点样本：一篇教师亲标过的答案，用于 few-shot 校准。"""

    text: str = ""
    score: float = 0.0
    note: str = ""


class SubScore(NamedTuple):
    position: int
    score: float
    full: float | None


PageDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Question(BaseModel):
    id: str = Field(default_factory=lambda: new_id("q"))
    index: int = 1
    title: str = ""
    question_type: str = ""
    sub_count: int = 1
    full_score: float = 10.0
    step: float = 1.0
    prompt: str = ""          # 原题干
    prompt_pages: list[PageDigest] = Field(default_factory=list)
    drawing_required: bool = False
    reference: str = ""       # 参考答案
    rubric: str = ""          # 评分规则
    extra: str = ""           # 补充规则
    regions: list[Region] = Field(default_factory=list)
    page_regions: dict[int, Region] = Field(default_factory=dict)
    template_page: int | None = None
    anchors: list[Anchor] = Field(default_factory=list)
    mode: Literal["subjective", "objective"] = "subjective"
    bubble: dict[str, Any] = Field(default_factory=dict)


class ProjectMeta(BaseModel):
    confirmed_sheet_keys: list[list[str]] = Field(default_factory=list)
    id: str
    name: str
    grade: str = "高三"
    subject: str = "语文"
    question_type: str = "作文题"
    pages_per_student: int = 1
    paper_file: str | None = None
    page_count: int = 0
    auto_layout: bool = False
    created: float = Field(default_factory=now_ts)
    questions: list[Question] = Field(default_factory=list)
    deleted_question_ids: list[str] = Field(default_factory=list)


class ResultItem(BaseModel):
    id: str = Field(default_factory=lambda: new_id("r"))
    student: str = ""
    exam_number: str = ""
    identity_review: bool = False
    student_index: int = 0
    question_id: str = ""
    question_index: int = 1
    page: int = 0
    region: Region | None = None
    regions: list[Region] = Field(default_factory=list)
    score: float = 0.0
    transcript: str = ""
    dimensions: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    deductions: list[str] = Field(default_factory=list)
    comment: str = ""
    confidence: float = 0.0
    needs_review: bool = False
    manual: bool = False
    error: str = ""
    elapsed: float = 0.0
    raw: dict[str, Any] = Field(default_factory=dict)


class JobState(BaseModel):
    running: bool = False
    total: int = 0
    done: int = 0
    failed: int = 0
    message: str = ""
    started: float = 0.0
    finished: float = 0.0
    current: str = ""
