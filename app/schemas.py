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
    # 是否在阅卷时读取考生姓名/准考证号。与 auto_layout 解耦：
    # auto_layout 管「逐份定位作答区」，这个管「识别考生信息」，两者可以独立开关。
    # 默认 True——用户希望识别考生信息默认打开。
    identify_student: bool = True
    # 答案来源标记。用户规则：一旦上传过答案解析文档（按钮 2），
    # 就不再允许用「AI 从试卷推导答案」（按钮 3），避免两个来源互相覆盖。
    #   ""         = 尚未确定来源
    #   "document" = 来自上传的答案解析文档（权威）
    #   "ai"       = 由 AI 读试卷推导（需人工核对）
    answer_source: Literal["", "document", "ai"] = ""
    # 试卷文件路径。按钮 1「上传试卷」写入；按钮 3 用它推导答案。
    exam_file: str | None = None
    # == 2026-12-10：项目级阻断标记 ==
    #
    # 用于「配对/身份写入失败且回滚也失败」这种极端情况：
    # 磁盘上已经出现半改状态（PDF 是新顺序、身份是旧值之类），
    # 继续批阅或导出会把成绩导给错误的考生。
    # 有值时批阅与导出直接拒绝，并提示用户重新核对。
    blocked_reason: str = ""
    # == 2026-12-10 新增（验收者 vf-258）：卷代次与分组版本 ==
    #
    # 它指出我把两件事混成了一件：
    #   · `confirmed_sheet_keys` 本来是「下次配对时如果指纹一致就复用上次分组」的
    #     **便利性缓存**，不该承担安全职责
    #   · 但我拿它当「卷身份凭证」，于是换卷不清它 -> 缓存陈旧却能通过确认，
    #     缓存为空时又直接跳过校验 -> 保护默认不存在
    #
    # 现在拆开：
    #   paper_generation —— 换卷时递增。任何带旧代次的请求都视为陈旧。
    #   group_version    —— 每次配对成功递增。确认请求要带它当时看到的值。
    #
    # 确认凭证 = (paper_generation, group_version)，**缺失一律拒绝**（428），
    # 不匹配返回 409。不再有「缓存为空就跳过」这条路径。
    paper_generation: int = 0
    group_version: int = 0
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
    # == 2026-12-09：身份是否经过人工确认（与改分/改评语的 manual 严格分开）==
    #
    # 验收者指出的问题：原来人工确认身份和人工改分数共用 `manual=True`，
    # 于是「只改过一次分数」的卷子会被批阅流程误认为「身份已确认」，
    # 下次重批就不再识别姓名，导出的可能是模型当初读错的名字。
    #
    # 现在单独用 identity_confirmed 标记，只有走
    # PUT /api/projects/{pid}/identity/{student_index} 才会置位。
    identity_confirmed: bool = False
    error: str = ""
    elapsed: float = 0.0
    # == 2026-12-11 新增（用户实测反馈）==
    #
    # 用户截图：第 123 份卷子里，第 37(1) 题识别出来的作答内容
    # 与本题（气压带风带、气候类型）完全不符，模型在评语里明确写了
    # 「疑为错答其他题目，各小题均未得分」，但系统**照样继续批下去**，
    # 一直到 123 份全部批完。
    #
    # 用户要求：「增加疑似其他题目时暂停阅卷」。
    #
    # 这里增加一个标记字段：模型自己判断「作答内容与本题完全不符」时置 True，
    # 由批阅循环据此**暂停整个批次**，等老师确认后再继续。
    #
    # 为什么用「模型自述」而不是系统推断：
    #   系统无法判断「这段手写内容属于哪道题」——那需要读题干和作答的语义。
    #   但模型在批阅时本来就看了题干 + 参考答案 + 这份作答，
    #   它的评语里已经明确表达了「完全不符」这个判断，只是之前被丢掉了。
    #   现在把这个判断结构化出来，作为暂停信号。
    suspected_wrong_question: bool = False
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
