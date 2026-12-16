"""网阅试运行、限量批阅和提交后的换卷确认。"""

from __future__ import annotations

import asyncio
import base64
import math
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import cached_property
from secrets import token_urlsafe
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from PIL import Image
from pydantic import BaseModel, Field, model_validator

from . import bubble, drawing_grade, grading, region_detection, rpa, rpa_reports, screen_picker, store
from .bubble import BubbleOptions
from .config import load_settings, save_settings
from .llm import ModelClient, ModelError, ModelJSONError
from .schemas import PageDigest, ProjectMeta, Question, SubScore

router = APIRouter(prefix="/api/rpa")
NEXT_TIMEOUT = 10
MODEL_RETRY_DELAYS = (2, 5)
SESSION_SECONDS = 20 * 60
DUPLICATE_ANSWER_OVERLAP = .80
DUPLICATE_WAIT_MESSAGE = "当前答卷与已提交过的答卷相同，已暂停阅卷。等待新答题卡后自动继续。"
# == 2026-12-11 新增（用户实测：空白卷被误判成「答卷相同」）==
#
# 用户原话：「网阅模式中，批量阅卷遇到空白卷，会提示答卷相同，
#           取消空白卷的重复提示」。
#
# 根因：重复判定比较的是「墨迹重叠比例」：
#     common >= 0.8 * union
# 而空白卷的墨迹量是 0，于是 common = 0、union = 0，
#     0 >= 0.8 * 0  ->  恒成立
# 结果**任何两份空白卷都被判成「相同」**，批阅停在那里等「新答题卡」，
# 但老师面对的就是一摞空白卷，永远等不来。
#
# 修法：墨迹量低于这个阈值时，**不参与重复判定**。
# 理由是空虚的：空白卷之间本来就"相同"（都是空白），这不是重复提交，
# 是纸张上真的没写字。真正要防的「同一份卷子被拍了两次」在空白卷上
# 没有意义 —— 反正都是 0 分，重复批也不会出错分。
MIN_INK_FOR_DUPLICATE = 40
# == 2026-12-11 新增（验收者 vf-274 实测 + 用户选择）==
#
# 换卷确认里还有一条判重路径用的是
#     next_sheet.matches(current, identity_only=True, ...)
# 它和 SubmittedSheets.__contains__ 是**两条独立的路**。
# 2.7.3 只修了 __contains__，漏了这条，所以「连续两张全白、都没卷号」时
# 仍然会报「当前答卷与已提交过的答卷相同，已暂停阅卷」。
#
# 用户对这件事的选择是：
#   「继续批阅，但提示『疑似未换卷』让自己判断」
#
# 所以：低墨量（几乎全白）且没有卷号可比时，**不判重复、不暂停**，
# 只在 job.message 上留一句提示。老师能看到，也不会被卡住。
#
# 为什么可以放行：两张空白卷都是 0 分，重复批不会出错分。
# 真正要防的「同一张卷子被拍两次」在空白卷上没有意义。
NEAR_BLANK_MESSAGE = "提示：这一份几乎全空白，且没有卷号可比对，已按新答卷继续批阅。若平台其实没换卷，请核对。"
SubmitMode = Literal["enter", "double_enter", "", "button_enter", "auto"]
ReviewKind = Literal["unreadable", "diagram"]


class SheetMismatch(rpa.StopGrading):
    """A different sheet was observed before any score input."""


class OnlineQuestion(BaseModel):
    grade: str = Field(default="高一", min_length=1, max_length=30)
    subject: str = Field(default="语文", min_length=1, max_length=30)
    question_type: str = Field(default="填空题", min_length=1, max_length=30)
    sub_count: int = Field(default=1, ge=1, le=100)
    full_score: float = Field(default=5, ge=0.01, le=1000)
    step: float = Field(default=1, ge=0.01, le=1000)
    prompt: str = Field(default="", max_length=20000)
    prompt_pages: list[PageDigest] = Field(default_factory=list, max_length=3)
    drawing_required: bool = False
    reference: str = Field(default="", max_length=20000)
    rubric: str = Field(default="", max_length=30000)
    extra: str = Field(default="", max_length=10000)
    bubble: BubbleOptions = Field(default_factory=BubbleOptions)

    @model_validator(mode="after")
    def valid_step(self):
        if self.step > self.full_score:
            raise ValueError("分度值不能超过满分")
        return self

    def grading_context(self) -> tuple[ProjectMeta, Question]:
        q = Question(id="online", title="当前网阅题目", **self.model_dump(exclude={"grade", "subject"}))
        p = ProjectMeta(id="online", name="网阅", grade=self.grade, subject=self.subject,
                        question_type=self.question_type, questions=[q])
        return p, q


class BatchOptions(BaseModel):
    score_mode: Literal["total", "parts"] = "total"
    output_method: Literal["field", "buttons"] = "field"
    limit_enabled: bool = False
    limit: int = Field(default=5, ge=1)
    wait_seconds: int = Field(default=1, ge=0, le=30)
    key: SubmitMode = "enter"
    double_pass: bool = False
    speed: Literal["standard", "fast"] = "standard"
    confidence_threshold: int = Field(default=0, ge=0, le=100)
    ai_takeover: bool = False


class RubricRequest(BaseModel):
    action: Literal["draft", "optimize"]
    question: OnlineQuestion


class Layout(rpa.Marks):
    project_id: str | None = None
    question_id: str | None = None
    capture_id: str
    key: SubmitMode = "enter"

    @property
    def button_output(self) -> bool:
        return isinstance(self.score or next(iter(self.score_points), None), rpa.Box)


class CaptureRequest(BaseModel):
    marker: str = Field(pattern=r"^阅卷工坊框选-[0-9a-f]{32}$")
    material: bool = False
    capture_id: str | None = None
    sub_count: int = Field(default=1, ge=1, le=100)

class Start(BaseModel):
    token: str
    limit: int | None = Field(default=None, ge=1)
    batch: bool = False
    wait_seconds: int = Field(default=1, ge=0, le=30)
    operator_marker: str | None = Field(default=None, pattern=r"^阅卷工坊提交-[0-9a-f]{32}$")


class ReviewDecision(BaseModel):
    token: str
    score: float = Field(ge=0, allow_inf_nan=False)
    part_scores: list[float] | None = Field(default=None, max_length=100)


class PauseRequest(BaseModel):
    report_id: int
    paused: bool


@dataclass
class Capture:
    token: str
    window: rpa.Window
    expires: float
    marks: rpa.Marks | None = None


@dataclass
class Sheet:
    answer: Image.Image
    identity: Image.Image | None
    answer_comparison: Image.Image | None = None

    @cached_property
    def key(self) -> tuple[bytes, bytes | None]:
        identity = rpa.signature(self.identity) if self.identity is not None else None
        return rpa.signature(self.answer), identity

    @cached_property
    def comparison_key(self) -> bytes:
        return rpa.signature(self.answer_comparison) if self.answer_comparison is not None else self.key[0]

    @property
    def identifier(self) -> bytes:
        return self.key[1] or self.comparison_key

    @cached_property
    def answer_ink(self) -> tuple[tuple[int, int], int, int]:
        # Compare ink instead of counting the shared white background as a match.
        ink = (self.answer_comparison or self.answer).convert("L")
        ink.thumbnail((640, 640), Image.Resampling.LANCZOS)
        background = 255
        light_pixels = 0
        for level, count in reversed(list(enumerate(ink.histogram()))):
            light_pixels += count
            if light_pixels >= ink.width * ink.height * .2:
                background = level
                break
        cutoff = min(192, background - 24)
        pixels = ink.point(lambda value: 255 if value < cutoff else 0, mode="1")
        mask = int.from_bytes(pixels.tobytes(), "big")
        return ink.size, mask, mask.bit_count()

    def matches(self, other: Sheet, *, identity_only: bool = False, allow_interface_changes: bool = False) -> bool:
        """判断「这两次截取是不是同一份卷子的同一个画面」。

        这是**视觉同一性**判断，用于：
          · 写分前的稳定性校验（_verify_before_write）
          · 确认当前截图与评分时的截图一致
          · submit_sheet 内的 verify_sheet

        == 2026-12-11 修正（验收者 vf-272 实测指出）==
        #
        # 我上一版把「空白卷不判重」的豁免写进了 same_answer，
        # 而 matches 又调用 same_answer —— 于是**同一份空白卷永远被判成「变了」**，
        # _verify_before_write 六次都抛 SheetMismatch，空白卷根本写不进分。
        #
        # 这是「修一处坏一处」：为了解决判重误报，把稳定性校验也搞坏了。
        #
        # 现在彻底分开：
        #   · matches / same_answer  -> 纯视觉同一性，**不加任何豁免**
        #   · SubmittedSheets.__contains__ -> 负责「是否重复提交」，那里才排除低墨量
        #
        # 两者语义不同，不能共用一套判据。
        """
        if self.identity is None or other.identity is None:
            if self.identity is not other.identity:
                return False
        else:
            if (self.key[1] != other.key[1]
                    and not rpa.same_screen_image(self.identity, other.identity)
                    and not rpa.same_shifted_ink(self.identity, other.identity)):
                return False
            if identity_only:
                return True
        return self.same_answer(other, allow_interface_changes=allow_interface_changes)

    def same_answer(self, other: Sheet, *, allow_interface_changes: bool = False) -> bool:
        """纯视觉判断：两张作答图是不是同一个画面。

        == 2026-12-11 修正（验收者 vf-272）==
        #
        # 这里**不再**做「空白卷不判重」的豁免。原因见 matches 的说明：
        # 这个函数承担的是视觉同一性，空白卷和空白卷**本来就是同一画面**
        # （都是白纸），必须返回 True，否则写分前的稳定性校验永远过不了。
        #
        # 「空白卷不算重复提交」这件事由 SubmittedSheets.__contains__ 负责，
        # 那里才是判重语义。
        """
        if self.key[0] == other.key[0] or rpa.same_screen_image(
            self.answer, other.answer, ignore_light_background=allow_interface_changes
        ):
            return True
        if not allow_interface_changes:
            return False
        first = self.answer_comparison or self.answer
        second = other.answer_comparison or other.answer
        return (self.comparison_key == other.comparison_key
                or rpa.same_screen_image(first, second, ignore_light_background=True)
                or rpa.same_shifted_ink(first, second))


class SubmittedSheets:
    def __init__(self) -> None:
        self.identifiers: set[bytes] = set()
        self.ink_by_size: dict[tuple[int, int], dict[int, int]] = {}

    def add(self, sheet: Sheet) -> None:
        # == 2026-12-11：空白卷不进比对池 ==
        #
        # 空白卷的 identifier（图片签名）在所有空白卷之间完全相同。
        # 如果把它加进 identifiers 集合，下一份空白卷一查就命中，
        # 直接被判成「重复」—— 这正是用户遇到的现象。
        #
        # 空白卷没有比对价值：它没有内容，判不出「是不是同一份」，
        # 也不存在「重复批会错分」的风险（都是 0 分）。
        if sheet.answer_ink[2] < MIN_INK_FOR_DUPLICATE:
            return
        self.identifiers.add(sheet.identifier)
        if sheet.identity is None:
            size, mask, ink_count = sheet.answer_ink
            self.ink_by_size.setdefault(size, {})[mask] = ink_count

    def __contains__(self, sheet: Sheet) -> bool:
        # == 2026-12-11 修复（用户实测：空白卷被误判「答卷相同」）==
        #
        # 当前的空白卷直接不算重复（见上方 add 与 same_answer 的说明）。
        if sheet.answer_ink[2] < MIN_INK_FOR_DUPLICATE:
            return False
        if sheet.identifier in self.identifiers:
            return True
        # A different marked paper number distinguishes otherwise similar answers.
        if sheet.identity is not None or not self.ink_by_size:
            return False
        size, mask, ink_count = sheet.answer_ink
        # == 2026-12-11 修复（用户实测：空白卷被误判「答卷相同」）==
        #
        # 空白卷的墨迹量是 0，而下面的判据 common >= 0.8 * union
        # 在 common=0、union=0 时恒成立 —— 于是任意两份空白卷都被判重复。
        #
        # 现在：当前卷或比对对象墨迹太少时，**直接不算重复**。
        # 空白卷之间本来就一模一样（都没写字），那不是「重复提交」。
        if ink_count < MIN_INK_FOR_DUPLICATE:
            return False
        for prior, prior_count in self.ink_by_size.get(size, {}).items():
            if prior_count < MIN_INK_FOR_DUPLICATE:
                continue          # 已提交的那份是空白卷，不做基准
            if min(ink_count, prior_count) < DUPLICATE_ANSWER_OVERLAP * max(ink_count, prior_count):
                continue
            common = (mask & prior).bit_count()
            union = ink_count + prior_count - common
            # union 为 0 时（理论上已被上面的阈值拦住）再兜一层，避免除零式误判
            if union <= 0:
                continue
            if common >= DUPLICATE_ANSWER_OVERLAP * union:
                return True
        return False


@dataclass
class Trial:
    token: str
    layout: Layout
    window: rpa.Window
    project: ProjectMeta
    question: Question
    client: ModelClient
    expires: float
    double_pass: bool
    last_submission: tuple[Sheet, float] | None = None
    speed: Literal["standard", "fast"] = "standard"
    operator: rpa.Window | None = None


class BatchPreview(BaseModel):
    number: int
    score: float
    full: float
    transcript: str
    comment: str
    blank: bool
    review: bool = False
    reviewed: bool = False
    confidence: float = 0
    elapsed: float = 0
    parts: list[dict]


class ConfidenceReview(BaseModel):
    token: str
    threshold: int
    diagram: bool = False
    unreadable: bool = False


class EndPrompt(BaseModel):
    token: str
    seconds: float = NEXT_TIMEOUT


class FinishDecision(BaseModel):
    token: str
    end: bool


class Job(BaseModel):
    running: bool = False
    limit: int | None = None
    submitted: int = 0
    confirmed: int = 0
    trial_state: Literal["", "submitted", "confirmed"] = ""
    score: float | None = None
    pending: bool = False
    message: str = ""
    capture_id: str | None = None
    batch_token: str | None = None
    preview: BatchPreview | None = None
    review: ConfidenceReview | None = None
    retry_token: str | None = None
    pause_state: Literal["", "requested", "paused"] = ""
    operator_wait: bool = False
    duplicate_wait: bool = False
    report_id: int | None = None
    # 最后一次提交已落盘但还没有检测到下一次换卷。超时后的收尾确认只在这个阶段出现。
    end_prompt: EndPrompt | None = None
    manual_end: bool = False
    finishing: bool = False
    # == 2026-12-11 新增（验收者 vf-275 实测指出：空白提示会被瞬间覆盖）==
    #
    # NEAR_BLANK_MESSAGE 是在 _next_sheet 里写的（rpa_batch.py 换卷判定处），
    # 但 _run 紧接着就 `job.message = f"正在批阅第 {number} 份"`，
    # 而 Web 每 550ms 才轮询一次 —— 提示存活时间远短于一个轮询周期，
    # **老师根本看不到**。
    #
    # 这正是「检测通过但功能没有实际效果」。
    #
    # 所以加一个独立字段承载它：它不属于 message（会被状态更新覆盖），
    # 而是随 Job 一起返回给前端，由前端持续显示到本轮结束或下一次出现。
    note: str = ""


_capture: Capture | None = None
_trial: Trial | None = None
_job = Job()
_busy = False
_task: asyncio.Task | None = None
_stop = asyncio.Event()
_review_score: asyncio.Future[float] | None = None
_finish_choice: asyncio.Future[bool] | None = None


def _local(request: Request) -> None:
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "请在运行阅卷工坊的电脑上使用网阅模式")


def _available() -> None:
    if _busy or _job.running:
        raise HTTPException(409, "已有网阅操作正在进行")


def _changeable_while_paused() -> bool:
    """暂停中是否允许改题目设置。

    == 2026-12-11 新增（验收者 vf-277 实测）==

    「疑似错答其他题目」暂停后的提示是：
      「请先切换并核对本题的题干、答案与评分规则，然后点『继续』。」

    但原来 `_available()` 在 `_job.running` 为真时直接 409，
    而暂停期间 `running` 一直是 True —— **提示让老师去改，
    系统却不让改**。老师照着提示操作只会得到「已有网阅操作正在进行」，
    不知所措；继续下去还因为仍用旧题目，模型又报错题 -> **又暂停，循环**。

    所以暂停状态下必须放行题目设置类接口。
    只放行这一个（/questions/change），其余写操作仍然拦住，
    避免暂停中被别的操作打乱状态。
    """
    return _job.running and _job.pause_state == "paused"


def _question(layout: Layout) -> tuple[ProjectMeta, Question]:
    if layout.project_id is None:
        return _online_question().grading_context()
    try:
        project = store.load_project(layout.project_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "考试项目不存在") from exc
    question = next((q for q in project.questions if q.id == layout.question_id), None)
    if not question:
        raise HTTPException(404, "题目不存在")
    return project, question


def _online_question() -> OnlineQuestion:
    return OnlineQuestion.model_validate(load_settings()["rpa"].get("question", {}))


def _batch_options() -> BatchOptions:
    values = load_settings()["rpa"].get("batch", {})
    if values.get("key") in ("space", "tab"):
        values = {**values, "key": "enter"}
    # Older versions exposed a confidence slider. Do not leave its value active after upgrade.
    return BatchOptions.model_validate({**values, "confidence_threshold": 0})


@router.get("/config")
async def config(request: Request):
    _local(request)
    return {**_question_menu(), "batch": _batch_options()}


def _question_menu():
    settings = load_settings()["rpa"]
    current = settings.get("current_question", "1")
    questions = dict(settings.get("other_questions", {}))
    question = _online_question()
    questions[current] = question.model_dump()
    return {"question": question, "current": current, "questions": [
        {"id": key, "label": f'题目 {key} · {item["subject"]} · {item["prompt"].strip()[:24] or item["question_type"]}'}
        for key, item in sorted(questions.items(), key=lambda pair: int(pair[0]))
    ]}


class QuestionChange(BaseModel):
    action: Literal["new", "switch", "delete"]
    current: str
    target: str = ""
    question: OnlineQuestion | None = None


@router.post("/questions/change")
async def change_question(request: Request, change: QuestionChange):
    _local(request)
    # 暂停中允许改题目：暂停提示要求老师「切换并核对本题的题干、答案与评分规则」，
    # 不放行就等于让老师照着提示做却撞 409。其它写操作仍然拦住。
    if not _changeable_while_paused():
        _available()
    settings = load_settings()["rpa"]
    current = settings.get("current_question", "1")
    if current != change.current:
        raise HTTPException(409, "当前题目已变化，请刷新题目列表")
    bank = dict(settings.get("other_questions", {}))
    question = change.question or _online_question()
    bank[current] = question.model_dump()
    next_id = str(max(int(settings.get("last_question", 1)), *map(int, bank)) + 1)
    if change.action != "new" and change.target not in bank:
        raise HTTPException(404, "题目已删除")
    if change.action == "delete":
        del bank[change.target]
        if change.target == current:
            current = next(iter(sorted(bank, key=int)), next_id)
    elif change.action == "switch":
        current = change.target
    else:
        current = next_id
    selected = bank.pop(current, None) or OnlineQuestion(grade=question.grade, subject=question.subject,
        question_type=question.question_type).model_dump()
    # Store the archive as a list so settings' recursive dict merge cannot revive deleted entries.
    save_settings({"rpa": {"current_question": current, "other_questions": list(bank.items()),
                           "last_question": max(int(settings.get("last_question", 1)), int(current)),
                           "question": selected}})
    return _question_menu()


@router.put("/question")
async def save_question(request: Request, question: OnlineQuestion, current: str | None = None):
    _local(request)
    # == 2026-12-11 修正（验收者 vf-279 用真实浏览器实测指出）==
    #
    # 换题暂停的提示是「请先切换并核对本题的题干、答案与评分规则」。
    # 我上一版只放开了 POST /questions/change（切题），但老师**编辑**题干/
    # 答案/评分规则走的是这个 PUT /question —— 它仍然无条件 _available()，
    # 暂停时 running=True 直接 409。
    #
    # 验收者的实测：切题成功（POST 200），但三次保存全部 409，
    # GET 回来还是旧内容。老师能切题、却改不了内容，提示要求的事只完成一半。
    #
    # 这已经是同一个模式的第三次：只放行了自己想到的那个接口。
    # 所以这次把「暂停中允许的写操作」明确列在一处，逐个确认：
    #   · PUT /question      —— 题干/答案/评分规则  ← 本次补
    #   · POST /questions/change —— 切题
    # 其它写操作（capture / options / rubric / trial / start）仍然拦住。
    if not _changeable_while_paused():
        _available()
    if current is not None and current != load_settings()["rpa"].get("current_question", "1"):
        raise HTTPException(409, "当前题目已切换")
    save_settings({"rpa": {"question": question.model_dump()}})
    return question


@router.put("/options")
async def save_options(request: Request, options: BatchOptions):
    _local(request)
    _available()
    options.confidence_threshold = 0
    save_settings({"rpa": {"batch": options.model_dump()}})
    return options


@router.post("/rubric")
async def rubric(request: Request, payload: RubricRequest):
    _local(request)
    _available()
    question = payload.question
    if ModelClient().mock:
        raise HTTPException(400, "请先连接模型，再起草或优化评分规则。")
    p, q = question.grading_context()
    if payload.action == "draft" and not (q.reference.strip() or q.prompt.strip()):
        raise HTTPException(400, "请先提供题干或参考答案")
    if payload.action == "optimize" and not q.rubric.strip():
        raise HTTPException(400, "请先填写评分规则")
    try:
        if payload.action == "draft":
            result = await grading.draft_rubric(p, q, q.extra)
        else:
            result = await grading.optimize_rubric(p, q, q.rubric)
        return {"rubric": result}
    except Exception as exc:
        raise HTTPException(502, f"评分规则生成失败：{exc}") from exc


def _read_sheet(image: Image.Image, layout: Layout) -> Sheet:
    marker = rpa.crop(image, layout.identity) if layout.identity else None
    identity = marker if marker is not None and rpa.has_content(marker) else None
    answer = rpa.crop(image, layout.answer)
    return Sheet(answer, identity, rpa.answer_without_controls(answer, layout, image.size))


def _capture_sheet(window: rpa.Window, layout: Layout) -> Sheet:
    window.ensure_available()
    window.ensure_box(layout.answer)
    if layout.identity:
        window.ensure_box(layout.identity)
    image = rpa.grab_screen()
    window.ensure_available()
    if image.size != window.screen:
        raise rpa.StopGrading("截屏尺寸已变化，请重新框选")
    return _read_sheet(image, layout)


def _valid_score(result: dict, question: Question) -> float:
    score = result.get("score")
    if type(score) not in (int, float) or not 0 <= score <= question.full_score or not math.isfinite(score):
        raise ModelError("模型未返回有效分数")
    return score


def _wrong_question_evidence(result: dict) -> str:
    """模型是否报告「这段作答根本属于另一道题」。

    == 2026-12-11 新增（用户实测：平台换题后仍按上一题批）==

    用户原话：「时网阅系统自动进行下一题，但阅卷系统还在上一题的」。

    网阅平台批完一题会自动跳下一题，画面上作答内容整体换掉。
    本系统原来只把「画面变了」当成「换了一份卷子」，
    继续用上一题的题干/答案/规则判，整道题判 0 分。

    grading.grade_crop 里已让模型显式报告 wrong_question +
    wrong_question_evidence（且要求必须给依据，防止随口填 true）。
    这里取出依据，非空即表示「该暂停」。

    返回 "" 表示没有疑似。
    """
    if result.get("suspected_wrong_question") is not True:
        return ""
    return str(result.get("wrong_question_evidence") or "").strip()


def _recognition_review(result: dict, project: ProjectMeta, question: Question) -> ReviewKind | None:
    if drawing_grade.uses_diagram(project, question) and result.get("needs_review"):
        return "diagram"
    if (result.get("answer_status") == "unreadable"
            or any(mark in result.get("transcript", "") for mark in ("〔?〕", "〔？〕"))
            or None in result.get("raw", {}).get("choices", [])):
        return "unreadable"
    return None


def _output_parts(result: dict, question: Question, buttons: bool = False) -> list[dict]:
    score = _valid_score(result, question)
    parts = result.get("sub_scores") or []
    if question.sub_count == 1:
        parts = [SubScore(1, score, question.full_score)]
    elif result.get("blank") and score == 0:
        parts = [SubScore(i, 0, None) for i in range(1, question.sub_count + 1)]
    if (len(parts) != question.sub_count
            or any(p.position != i or not 0 <= p.score <= (p.full if p.full is not None else question.full_score)
                   for i, p in enumerate(parts, 1))
            or not math.isclose(math.fsum(p.score for p in parts), score, abs_tol=0.0001, rel_tol=0)):
        raise rpa.StopGrading("小题得分缺失或合计与总分不符。请核对小题数和逐题给分规则，再试运行。")
    unit = "组按钮" if buttons else "框"
    return [{"position": p.position, "name": f"第 {p.position} 小题 → 第 {p.position} {unit}",
             "score": p.score, "max": p.full} for p in parts]


async def _score(client: ModelClient, sheet: Sheet, project: ProjectMeta, question: Question,
                 *, double_pass: bool = False, speed: Literal["standard", "fast"] = "standard",
                 split: bool = False, compact_response: bool = False, line_response: bool = False) -> dict:
    started = time.monotonic()
    png = rpa.png_bytes(sheet.answer)
    model_options = {"reasoning_effort": "none"} if speed == "fast" else {}
    if compact_response:
        model_options["compact_response"] = True
    if line_response:
        model_options["line_response"] = True
    first = await grading.grade_crop(client, png, project, question, require_score=True, **model_options)
    if split and question.sub_count > 1 and not (first.get("sub_scores") or first.get("blank")):
        raise ModelJSONError("模型未提供分框写入所需的小题得分")
    first_score = _valid_score(first, question)
    first["elapsed"] = round(time.monotonic() - started, 2)
    if not double_pass or client.mock:
        return first

    second = await grading.grade_crop(client, png, project, question, require_score=True, **model_options)
    if split and question.sub_count > 1 and not (second.get("sub_scores") or second.get("blank")):
        raise ModelJSONError("模型未提供分框写入所需的小题得分")
    second_score = _valid_score(second, question)
    elapsed = round(time.monotonic() - started, 2)
    first["elapsed"] = elapsed
    second["elapsed"] = elapsed
    changed_marks = first.get("raw", {}).get("choices") != second.get("raw", {}).get("choices")
    changed_blank = first.get("blank") != second.get("blank")
    changed_parts = split and first.get("sub_scores") != second.get("sub_scores")
    disagree = changed_parts or changed_marks or changed_blank or not math.isclose(first_score, second_score, abs_tol=1e-6)
    diagram_review = drawing_grade.uses_diagram(project, question) and (
        first.get("needs_review") or second.get("needs_review") or disagree)
    if not disagree:
        if diagram_review:
            if not first.get("needs_review"):
                first["comment"] = second["comment"]
            first["needs_review"] = True
        result = first
    else:
        chosen = second if second.get("confidence", 0) > first.get("confidence", 0) else first
        result = {**chosen, "needs_review": bool(diagram_review or chosen.get("needs_review")),
                  "comment": (f"{chosen['comment']}（双评结果为 {first_score:g} / {second_score:g} 分，"
                              f"自动采用 {chosen['score']:g} 分。）")}
    # Retain recognition flags from both reads without changing the chosen score.
    if not _recognition_review(result, project, question):
        for read in (first, second):
            if kind := _recognition_review(read, project, question):
                result["other_read_review"] = kind
                result["comment"] += f" 另一次评分提示需核对。{read['comment']}"
                break
    return result


async def _pick_regions(request: Request, picker, marker: str, *args):
    cancelled = threading.Event()
    worker = asyncio.create_task(asyncio.to_thread(picker, marker, cancelled, *args))
    try:
        while not worker.done():
            if await request.is_disconnected():
                return None
            await asyncio.wait({worker}, timeout=0.1)
        return worker.result()
    finally:
        cancelled.set()
        if not worker.done():
            await asyncio.shield(asyncio.gather(worker, return_exceptions=True))


@router.post("/capture")
async def capture(request: Request, payload: CaptureRequest):
    _local(request)
    _available()
    global _capture, _trial, _busy
    options = _batch_options()
    part_count = payload.sub_count if not payload.material and options.score_mode == "parts" else 0
    buttons = not payload.material and options.output_method == "buttons"
    previous = None
    if payload.capture_id and not payload.material:
        previous = _capture
        if not previous or previous.token != payload.capture_id or previous.expires < time.monotonic():
            raise HTTPException(409, "已选区域已过期，请重新框选")
    _busy = True
    try:
        if previous and previous.marks:
            picked = await _pick_regions(request, screen_picker.adjust, payload.marker,
                                         previous.window, previous.marks, part_count, buttons)
        else:
            picked = await _pick_regions(request, screen_picker.pick, payload.marker,
                                         payload.material, part_count, buttons)
        if picked is None:
            return {"cancelled": True}
        window, image, marks = picked
        if payload.material:
            region = rpa.crop(image, marks.answer)
            region.thumbnail((2400, 2400))
            return {"image": "data:image/png;base64," + base64.b64encode(rpa.png_bytes(region)).decode("ascii")}
        snapshot = Capture(token_urlsafe(18), window, time.monotonic() + SESSION_SECONDS, marks)
        _capture = snapshot
        _trial = None
        return {"id": snapshot.token, "title": window.title, "marks": marks}
    except Exception as exc:
        raise HTTPException(400, f"框选失败：{exc}") from exc
    finally:
        _busy = False


@router.post("/capture/auto")
async def auto_capture(request: Request, payload: CaptureRequest):
    _local(request)
    _available()
    global _capture, _trial, _busy
    client = ModelClient()
    if client.mock:
        raise HTTPException(409, "请先连接支持图片的模型，再自动识别区域")
    options = _batch_options()
    parts = payload.sub_count if options.score_mode == "parts" else 0
    _busy = True
    try:
        window, image, rect = await asyncio.to_thread(screen_picker.sample_target, payload.marker)
        buttons = options.output_method == "buttons"
        controls = await asyncio.to_thread(rpa.locate_total_controls, window, rect) if not parts and not buttons else None
        button_scan = await asyncio.to_thread(rpa.scan_score_controls, window, rect) if buttons else None
        marks = await region_detection.detect(
            client, image.crop(rect), rect, window.screen, parts=parts, buttons=buttons,
            submit=options.key in ("", "button_enter"), controls=controls,
            button_scan=button_scan, full_score=_online_question().full_score,
        )
        window.ensure_available()
        if await request.is_disconnected():
            return {"cancelled": True}
        picked = await _pick_regions(request, screen_picker.adjust, payload.marker,
                                     window, marks, parts, buttons, image)
        if picked is None:
            return {"cancelled": True}
        window, _, marks = picked
        snapshot = Capture(token_urlsafe(18), window, time.monotonic() + SESSION_SECONDS, marks)
        _capture, _trial = snapshot, None
        return {"id": snapshot.token, "title": window.title, "marks": marks}
    except ModelJSONError as exc:
        raise HTTPException(502, f"定位模型未给出完整的区域数据：{exc}。可重新识别或手动框选。") from exc
    except ModelError as exc:
        raise HTTPException(502, "模型未能定位区域，请检查视觉模型或手动框选") from exc
    except (ValueError, rpa.StopGrading) as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        _busy = False


@router.delete("/capture/{capture_id}", status_code=204)
async def clear_capture(request: Request, capture_id: str):
    _local(request)
    _available()
    global _capture, _trial
    if _capture and _capture.token == capture_id:
        _capture = _trial = None


@router.post("/trial")
async def trial(request: Request, layout: Layout):
    _local(request)
    _available()
    global _trial, _busy
    _trial = None
    snapshot = _capture
    if not snapshot or snapshot.token != layout.capture_id or snapshot.expires < time.monotonic():
        raise HTTPException(409, "框选已过期，请重新选择答案区域")
    if snapshot.marks and any(
        getattr(layout, field) != getattr(snapshot.marks, field)
        for field in ("answer", "identity", "score", "score_points", "submit")
    ):
        raise HTTPException(409, "标记已变化，请重新框选")
    project, question = _question(layout)
    try:
        answer_sheet = bubble.configured(project, question)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if layout.project_id is None and not answer_sheet and (not question.rubric.strip() or "【待填写" in question.rubric):
        raise HTTPException(400, "请先填写实际答案和分值，并保存本题评分规则")
    client = ModelClient()
    options = _batch_options()
    split = layout.project_id is None and options.score_mode == "parts"
    buttons = layout.project_id is None and options.output_method == "buttons"
    targets = layout.score_points or ([layout.score] if layout.score else [])
    if (buttons and not targets) or any(isinstance(t, rpa.Box) != buttons for t in targets):
        raise HTTPException(409, "请按当前分数输出方式重新框选打分位置")
    if len(layout.score_points) != (question.sub_count if split else 0):
        raise HTTPException(409, "得分框数量与当前分数输出方式不一致，请按小题顺序重新标记得分框")
    double_pass = layout.project_id is None and options.double_pass
    speed = options.speed
    _busy = True
    try:
        sheet = await asyncio.to_thread(_capture_sheet, snapshot.window, layout)
        if layout.identity and sheet.identity is None:
            raise HTTPException(400, "换卷标识区是空白的，请框住稳定可见的卷号或答卷编号")
        try:
            result = await _score(client, sheet, project, question, double_pass=double_pass, speed=speed, split=split)
        except ModelJSONError:
            result = await _score(client, sheet, project, question, double_pass=double_pass, speed=speed, split=split,
                                  line_response=True)
        parts = _output_parts(result, question, buttons) if split else (result.get("dimensions", []) if answer_sheet else [])
        labels = []
        if buttons:
            scores = [p["score"] for p in parts] if split else [result["score"]]
            for region, score in zip(targets, scores, strict=True):
                found = await asyncio.to_thread(rpa.score_buttons, snapshot.window, region)
                rpa.matching_button(found, score)
                labels.append([float(value) for value in sorted(found)])
        token = None
        if not client.mock:
            token = token_urlsafe(18)
            _trial = Trial(token, layout, snapshot.window, project, question, client,
                           snapshot.expires, double_pass, speed=speed)
        review = _recognition_review(result, project, question) or result.get("other_read_review")
        return {"score": result["score"], "full": question.full_score,
                "transcript": result["transcript"], "comment": result["comment"],
                "review": review == "diagram",
                "unreadable_review": review == "unreadable",
                "blank": result.get("blank", False), "elapsed": result.get("elapsed", 0),
                "confidence": result.get("confidence", 0),
                "mock": client.mock, "mode": client.mode, "token": token,
                "double_pass": double_pass, "speed": speed,
                "parts": parts, "button_labels": labels}
    except rpa.StopGrading as exc:
        raise HTTPException(409, str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"试运行失败：{exc}") from exc
    finally:
        _busy = False


@router.post("/start")
async def start(request: Request, payload: Start):
    _local(request)
    _available()
    global _job, _trial, _task, _busy
    checked = _trial
    if not checked or checked.token != payload.token or checked.expires < time.monotonic():
        raise HTTPException(409, "请重新试运行并核对评分")
    layout = checked.layout
    project, question = _question(layout)
    options = _batch_options()
    if (question != checked.question or project.grade != checked.project.grade
            or project.subject != checked.project.subject or project.question_type != checked.project.question_type
            or vars(ModelClient()) != vars(checked.client)
            or (layout.project_id is None and options.double_pass != checked.double_pass)
            or (layout.project_id is None and (options.score_mode == "parts") != bool(layout.score_points))
            or (layout.project_id is None and (options.output_method == "buttons") != layout.button_output)
            or options.speed != checked.speed):
        raise HTTPException(409, "题目、评分规则或阅卷设置已变化，请重新试运行")
    if not (layout.score or layout.score_points) or (layout.key in ("", "button_enter") and not layout.submit):
        raise HTTPException(400, "先标记填分框，并设置提交方式，再试运行")
    if not payload.batch and payload.limit != 1:
        raise HTTPException(400, "单份提交的数量必须为 1")
    if not payload.batch and checked.last_submission is not None:
        raise HTTPException(409, "单份提交前请先试运行当前答卷")

    operator = None
    if payload.operator_marker:
        _busy = True
        try:
            operator = await asyncio.to_thread(rpa.operator_window, payload.operator_marker)
        finally:
            _busy = False
    try:
        report_id = rpa_reports.begin(project, question, payload.limit) if payload.batch else None
    except sqlite3.Error as exc:
        raise HTTPException(500, "无法创建网阅统计记录，请检查数据目录是否可写。") from exc
    _trial = None
    _stop.clear()
    _job = Job(running=True, limit=payload.limit, capture_id=layout.capture_id, report_id=report_id,
               message="正在读取当前答卷（F8 停止）")
    _task = asyncio.create_task(_run(replace(checked, operator=operator), _job, payload.batch, payload.wait_seconds,
                                     confidence_threshold=options.confidence_threshold,
                                     ai_takeover=options.ai_takeover))
    return _job


@router.get("/job")
async def status(request: Request):
    _local(request)
    return _job


def _report_state(run: dict) -> dict:
    if run["state"] == "running":
        if not _job.running or run["id"] != _job.report_id:
            run["state"] = "interrupted"
        elif _job.review or _job.retry_token or _job.operator_wait or _job.duplicate_wait or _job.pause_state == "paused":
            run["state"] = "review"
    return run


@router.get("/reports")
async def reports(request: Request):
    _local(request)
    return [_report_state(run) for run in await asyncio.to_thread(rpa_reports.list_runs)]


@router.get("/reports/{run_id}")
async def report_detail(request: Request, run_id: int, page: int = Query(1, ge=1)):
    _local(request)
    report = await asyncio.to_thread(rpa_reports.detail, run_id, page)
    if report is None:
        raise HTTPException(404, "没有找到这轮网阅统计")
    _report_state(report["run"])
    return report


@router.get("/reports/{run_id}/recognition/{number}")
async def report_recognition(request: Request, run_id: int, number: int):
    _local(request)
    saved = await asyncio.to_thread(rpa_reports.read_recognition, run_id, number)
    if saved is None:
        raise HTTPException(404, "这份答卷没有保存的识别结果")
    return BatchPreview.model_validate_json(saved)


@router.post("/review")
async def confirm_review(request: Request, decision: ReviewDecision):
    _local(request)
    review, preview, score = _job.review, _job.preview, _review_score
    if (not _job.running or _stop.is_set() or review is None or review.token != decision.token
            or preview is None or score is None or score.done()):
        raise HTTPException(409, "这份答卷已不在待复核状态")
    if decision.score > preview.full:
        raise HTTPException(400, f"分数不能超过 {preview.full:g} 分")
    if preview.parts and "position" in preview.parts[0]:
        values = decision.part_scores or []
        if (len(values) != len(preview.parts)
                or any(not 0 <= v <= (p["max"] if p["max"] is not None else preview.full)
                       for p, v in zip(preview.parts, values))
                or not math.isclose(math.fsum(values), decision.score, abs_tol=0.0001, rel_tol=0)):
            raise HTTPException(400, "请逐题核对得分及合计")
        preview.parts = [dict(p, score=v) for p, v in zip(preview.parts, values)]
    _job.review = None
    _job.message = "已确认分数，正在核对答卷画面"
    score.set_result(decision.score)
    return _job


@router.post("/retry/{token}")
async def retry_current(request: Request, token: str):
    _local(request)
    if not _job.running or _stop.is_set() or _job.retry_token != token:
        raise HTTPException(409, "这份答卷已不在等待重新识别状态")
    _job.retry_token = None
    _job.message = "正在核对当前答卷"
    return _job


@router.post("/pause")
async def pause(request: Request, payload: PauseRequest):
    _local(request)
    job = _job
    if (not job.running or _stop.is_set() or job.report_id != payload.report_id
            or job.review or job.retry_token or job.duplicate_wait):
        raise HTTPException(409, "阅卷状态已变化，请查看当前进度")
    if payload.paused:
        if not job.pause_state:
            job.pause_state = "requested"
    elif job.pause_state == "paused":
        job.pause_state = ""
    elif job.pause_state:
        raise HTTPException(409, "正在等待当前操作完成，请稍后继续")
    return job


@router.post("/stop")
async def stop(request: Request):
    _local(request)
    if _job.running:
        _stop.set()
        _job.message = "正在停止"
    return _job


@router.post("/finish")
async def finish(request: Request, decision: FinishDecision):
    """回答最后一次提交后的收尾提示。真正的核对和落盘仍在阅卷任务里完成。"""
    _local(request)
    job = _job
    prompt, choice = job.end_prompt, _finish_choice
    if (not job.running or _stop.is_set() or prompt is None or prompt.token != decision.token
            or choice is None or choice.done()):
        raise HTTPException(409, "这次收尾确认已失效，请查看当前阅卷状态")
    choice.set_result(decision.end)
    job.end_prompt = None
    job.finishing = bool(decision.end and job.pending)
    job.message = "正在核对答卷并结束本次批阅…" if decision.end else "继续等待新答卷…"
    return job


async def stop_for_shutdown() -> None:
    if _task is not None and not _task.done():
        _stop.set()
        _task.cancel()
        await asyncio.gather(_task, return_exceptions=True)


def _check_stop() -> None:
    if _stop.is_set() or rpa.stop_pressed():
        raise rpa.StopGrading("已停止网阅")


async def _wait_if_paused(job: Job) -> None:
    if job.pause_state:
        job.pause_state = "paused"
        while job.pause_state:
            _check_stop()
            await asyncio.sleep(.15)
    _check_stop()


def _current(trial: Trial, *, writing: bool = False) -> Sheet:
    _check_stop()
    before = rpa.check_operator(trial.operator, trial.window, trial.layout, writing=writing)
    sheet = _capture_sheet(trial.window, trial.layout)
    _check_stop()
    after = rpa.check_operator(trial.operator, trial.window, trial.layout, writing=writing)
    if before != after:
        raise rpa.OperatorBlocked("正在移动阅卷工坊，已暂停。松开窗口后自动继续。")
    return sheet


async def _read_current(trial: Trial, job: Job, *, writing: bool = False) -> tuple[Sheet, float]:
    waiting_since = None
    previous_message = job.message
    try:
        while True:
            try:
                current = await asyncio.to_thread(_current, trial, writing=writing)
            except rpa.OperatorBlocked as exc:
                trial.window.ensure_available()
                if waiting_since is None:
                    waiting_since = time.monotonic()
                job.operator_wait = True
                job.message = str(exc)
                await asyncio.sleep(.15)
            else:
                if waiting_since is not None:
                    job.message = previous_message
                return current, 0 if waiting_since is None else time.monotonic() - waiting_since
    finally:
        job.operator_wait = False


async def _verify_before_write(trial: Trial, job: Job, scored: Sheet, message: str,
                               *, writing: bool = False) -> Sheet:
    """Accept a pristine capture immediately. After a redraw require two matching observations."""
    consecutive = 0
    for attempt in range(6):
        if attempt:
            await asyncio.sleep(.18)
        current, waited = await _read_current(trial, job, writing=writing)
        if waited:
            consecutive = 0
        if trial.layout.identity and (current.identity is None or scored.identity is None):
            consecutive = 0
            continue
        if attempt == 0 and current.matches(scored):
            return current
        if current.matches(scored, allow_interface_changes=True):
            consecutive += 1
            if consecutive == 2:
                return current
        else:
            consecutive = 0
    raise SheetMismatch(message)


async def _recapture_current(trial: Trial, job: Job, number: int, submitted: SubmittedSheets) -> Sheet:
    refreshing = f"答卷画面已变化，正在重新截图并评分第 {number} 份。"
    job.message = refreshing
    prior = None
    stable_since = 0.0
    while True:
        if job.pause_state:
            prior = None
        await _wait_if_paused(job)
        sheet, waited = await _read_current(trial, job)
        if waited:
            prior = None
        if trial.layout.identity and sheet.identity is None:
            job.message = "当前卷号暂未显示，等待答卷加载后继续。"
            prior = None
        elif sheet in submitted:
            job.duplicate_wait = True
            job.message = DUPLICATE_WAIT_MESSAGE
            prior = None
        else:
            if not job.duplicate_wait:
                job.message = refreshing
            if prior is None or not sheet.matches(prior):
                prior = sheet
                stable_since = time.monotonic()
            elif time.monotonic() - stable_since >= 0.66:
                job.duplicate_wait = False
                job.message = refreshing
                return sheet
        await asyncio.sleep(.22)


async def _wait_for_review(job: Job, threshold: int, kind: ReviewKind | None) -> float:
    global _review_score
    score = asyncio.get_running_loop().create_future()
    _review_score = score
    job.pause_state = ""
    job.review = ConfidenceReview(token=token_urlsafe(18), threshold=threshold, diagram=kind == "diagram",
                                  unreadable=kind == "unreadable")
    job.message = {
        "diagram": "画图题待复核，请检查关键画法和得分。",
        "unreadable": "作答有无法确认的内容，请核对原卷和得分。",
        None: "置信度低于阈值，已暂停。请核对当前答卷和得分。",
    }[kind]
    try:
        while not score.done():
            _check_stop()
            await asyncio.wait({score}, timeout=0.15)
        _check_stop()
        return score.result()
    finally:
        score.cancel()
        _review_score = None
        job.review = None


async def _grade_next(trial: Trial, sheet: Sheet, pending: asyncio.Task | None = None,
                      *, compact_response: bool = False, line_response: bool = False) -> dict:
    if pending is None:
        pending = asyncio.create_task(_score(trial.client, sheet, trial.project, trial.question,
                                             double_pass=trial.double_pass, speed=trial.speed,
                                             split=bool(trial.layout.score_points), compact_response=compact_response,
                                             line_response=line_response))
    try:
        while not pending.done():
            _check_stop()
            trial.window.ensure_available()
            await asyncio.wait({pending}, timeout=0.15)
        return pending.result()
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


async def _grade_with_retries(trial: Trial, job: Job, current: Sheet, number: int,
                              pending: asyncio.Task | None, *, allow_retry_pause: bool) -> dict | None:
    compact_response = False
    for attempt in range(len(MODEL_RETRY_DELAYS) + 1):
        try:
            return await _grade_next(
                trial, current, pending, compact_response=compact_response,
                line_response=compact_response and attempt == len(MODEL_RETRY_DELAYS),
            )
        except ModelError as exc:
            if isinstance(exc, ModelJSONError):
                reason = str(exc)
                compact_response = True
            elif str(exc).startswith(("HTTP 502:", "HTTP 503:", "HTTP 504:")):
                reason = "模型账号池暂无可用账号" if "无可用账号" in str(exc) else "模型服务暂不可用"
            else:
                raise
            if attempt == len(MODEL_RETRY_DELAYS):
                if allow_retry_pause and isinstance(exc, ModelJSONError):
                    job.pause_state = ""
                    job.retry_token = token_urlsafe(18)
                    job.message = f"{reason}。第 {number} 份尚未提交，已确认 {job.confirmed} 份。"
                    while job.retry_token:
                        _check_stop()
                        await asyncio.sleep(.15)
                    await _verify_before_write(trial, job, current, "等待重试期间答卷已变化，本份未提交。")
                    return None
                raise rpa.StopGrading(
                    f"{reason}。第 {number} 份经 {attempt} 次重试仍未提交，"
                    f"已确认 {job.confirmed} 份。请从当前答卷重新试运行。"
                ) from exc
            delay = MODEL_RETRY_DELAYS[attempt]
            job.message = f"{reason}，{delay} 秒后重试第 {number} 份评分（{attempt+1}/{len(MODEL_RETRY_DELAYS)}）"
            pending = None
            until = time.monotonic() + delay
            while time.monotonic() < until:
                await _wait_if_paused(job)
                await asyncio.sleep(min(.15, max(0, until-time.monotonic())))
            await _verify_before_write(trial, job, current, "等待重试期间答卷已变化，本份未提交。请重新试运行。")
            await _wait_if_paused(job)
            job.message = f"正在重新评分第 {number} 份（第 {attempt+1} 次重试）"


async def _next_sheet(trial: Trial, job: Job, current: Sheet, seen: SubmittedSheets, *,
                      minimum_wait: float = 0,
                      on_candidate: Callable[[Sheet | None], Awaitable[None]] | None = None,
                      offer_finish: bool = True) -> Sheet | None:
    """返回确认的新答卷；操作者确认没有下一份时返回 None。"""
    global _finish_choice
    entered = time.monotonic()
    earliest = entered + max(0, minimum_wait)
    # 从提交后开始等待算起，最多等 10 秒；若平台本身配置了更长的等待秒数，则按配置。
    deadline = max(earliest, entered + NEXT_TIMEOUT)
    previous = None
    stable_since = 0.0
    duplicate_since = None
    prefetched = False
    choice: asyncio.Future[bool] | None = None
    finish_since: float | None = None

    def clear_prompt() -> None:
        global _finish_choice
        nonlocal choice
        if choice is not None:
            if not choice.done():
                choice.cancel()
            elif not choice.cancelled():
                # 取出结果，避免已答复但尚未被任务消费的 Future 产生“未取回异常”告警。
                choice.result()
        if _finish_choice is choice:
            _finish_choice = None
        choice = None
        job.end_prompt = None

    def show_prompt() -> None:
        nonlocal choice
        global _finish_choice
        choice = asyncio.get_running_loop().create_future()
        _finish_choice = choice
        waited = max(NEXT_TIMEOUT, minimum_wait)
        job.end_prompt = EndPrompt(token=token_urlsafe(18), seconds=waited)
        job.message = f"已等待超过 {waited:g} 秒，未检测到新答卷。请确认是否结束本次批阅。"

    try:
        # 重复答卷或暂时拿不到卷号时仍持续观察。原先这里无限等待，永远不会
        # 触发超时；现在只询问操作者，绝不把“没看到下一份”当作已完成。
        while True:
            await asyncio.sleep(.22)
            _check_stop()
            next_sheet, waited = await _read_current(trial, job)
            if waited:
                deadline += waited
                previous = None
                duplicate_since = None
            now = time.monotonic()
            has_identity = not trial.layout.identity or next_sheet.identity is not None
            # 判重有两个独立来源：
            #   a) next_sheet in seen  -> 真的已经提交过这一份（__contains__ 内部
            #      已经对空白卷返回 False，这里不用再管）
            #   b) matches(current, identity_only=True) -> 与「上一份」画面相同
            #      「连续两张全白 + 都没卷号」卡在这里，2.7.3 漏了这条路径。
            already_submitted = has_identity and (next_sheet in seen)
            looks_same_as_previous = has_identity and next_sheet.matches(
                current, identity_only=True, allow_interface_changes=True,
            )
            # 两张纸都几乎没有墨迹、且都拿不到卷号 -> 视觉上无法区分是否换卷。
            # 沿用用户选择：继续批阅但留下提示；这里仍不把空白卷当作重复提交。
            if looks_same_as_previous and not already_submitted:
                if (next_sheet.answer_ink[2] < MIN_INK_FOR_DUPLICATE
                        and current.answer_ink[2] < MIN_INK_FOR_DUPLICATE):
                    looks_same_as_previous = False
                    job.note = NEAR_BLANK_MESSAGE
            duplicate = already_submitted or looks_same_as_previous
            waiting_without_new = duplicate or not has_identity

            if waiting_without_new:
                if prefetched and on_candidate:
                    await on_candidate(None)
                    prefetched = False
                previous = None
                if not duplicate:
                    duplicate_since = None
                elif duplicate_since is None:
                    duplicate_since = now
                elif now - duplicate_since >= .66 and now >= earliest:
                    job.duplicate_wait = True
                    if choice is None and finish_since is None:
                        job.message = DUPLICATE_WAIT_MESSAGE
            else:
                duplicate_since = None
                if previous is None or not next_sheet.matches(previous, allow_interface_changes=True):
                    if prefetched and on_candidate:
                        await on_candidate(None)
                        prefetched = False
                    previous = next_sheet
                    stable_since = now
                    if choice is not None:
                        # 弹窗期间看到了新的作答：自动撤回询问，恢复阅卷。
                        clear_prompt()
                        job.finishing = False
                        deadline = now + NEXT_TIMEOUT
                        job.message = "检测到画面变化，正在确认新答卷"
                    if finish_since is not None:
                        # 点击结束后的短暂核对里看到了新答卷，不能把它漏掉。
                        finish_since = None
                        job.finishing = False
                        deadline = now + NEXT_TIMEOUT
                        job.message = "检测到新答卷，继续阅卷"
                else:
                    # Start one read-only model request while the remaining settle time runs.
                    if not prefetched and on_candidate and not job.duplicate_wait:
                        await on_candidate(next_sheet)
                        prefetched = True
                    if now - stable_since >= .66 and now >= earliest:
                        job.duplicate_wait = False
                        job.finishing = False
                        return next_sheet

            # 结束前再核验当前画面，避免刚好正在换卷或加载时误收尾。
            if finish_since is not None:
                if not waiting_without_new:
                    finish_since = None
                    job.finishing = False
                    deadline = now + NEXT_TIMEOUT
                elif now - finish_since >= .66:
                    return None

            if choice is not None and choice.done():
                answered = choice
                try:
                    decision = answered.result()
                except asyncio.CancelledError:
                    clear_prompt()
                    continue
                choice = None
                if _finish_choice is answered:
                    _finish_choice = None
                job.end_prompt = None
                if decision:
                    if waiting_without_new:
                        finish_since = now
                        job.finishing = True
                        job.message = "正在核对答卷并结束本次批阅…"
                    else:
                        finish_since = None
                        job.finishing = False
                        deadline = now + NEXT_TIMEOUT
                        job.message = "检测到新答卷，正在确认画面"
                else:
                    job.finishing = False
                    deadline = now + NEXT_TIMEOUT
                    job.message = DUPLICATE_WAIT_MESSAGE if job.duplicate_wait else "正在等待新答卷…"

            if not offer_finish and not job.duplicate_wait and now >= deadline:
                message = "超时未确认换卷，可能已到末卷或平台要求额外操作"
                if not trial.layout.identity:
                    message += "。相同作答可标记卷号来区分"
                raise rpa.StopGrading(message)
            if (offer_finish and finish_since is None and choice is None
                    and job.end_prompt is None and now >= deadline):
                # Even a candidate that never settles counts as “not confirmed”
                # after the deadline; answer “end” will re-check it before closing.
                show_prompt()
    finally:
        clear_prompt()


async def _run(trial: Trial, job: Job, batch: bool, wait_seconds: int, *,
               confidence_threshold: int = 0, ai_takeover: bool = False) -> None:
    global _trial
    layout = trial.layout
    reached_submit = False
    submitted = SubmittedSheets()
    prepared_sheet: Sheet | None = None
    prepared_task: asyncio.Task | None = None
    outcome = "stopped"

    async def prepare_grade(sheet: Sheet | None) -> None:
        nonlocal prepared_sheet, prepared_task
        if prepared_task is not None:
            prepared_task.cancel()
            await asyncio.gather(prepared_task, return_exceptions=True)
        prepared_sheet = sheet
        prepared_task = None
        if sheet is not None and not job.pause_state:
            prepared_task = asyncio.create_task(_score(
                trial.client, sheet, trial.project, trial.question,
                double_pass=trial.double_pass, speed=trial.speed, split=bool(layout.score_points)
            ))

    def submit_sheet(score: float, label: str, result: dict, current: Sheet) -> None:
        nonlocal reached_submit
        rpa.check_operator(trial.operator, trial.window, layout, writing=True)
        job.score = score
        job.message = f"正在写入{label}（{score:g} 分）"
        job.pending = True
        reached_submit = False
        input_started = False
        guard_during_input = layout.score_points or layout.key == "auto" or layout.button_output

        def verify_sheet() -> None:
            nonlocal input_started
            if not input_started:
                visible = _current(trial, writing=True)
                if visible in submitted or not visible.matches(current, allow_interface_changes=True):
                    raise SheetMismatch(f"写分前答卷已变化，{label}未提交。")
                input_started = True
            elif guard_during_input:
                if not _current(trial).matches(current, identity_only=True, allow_interface_changes=True):
                    raise rpa.StopGrading("填分期间答卷发生变化，请核对平台记录")

        def on_submit() -> None:
            nonlocal reached_submit
            _check_stop()
            rpa.check_operator(trial.operator, trial.window, layout, writing=True)
            reached_submit = True

        prior = job.preview if job.report_id is not None else None
        if prior is not None:
            # Write ahead of the external action so an interrupted submission stays visible.
            parts = result.get("sub_scores") or []
            if layout.score_points:
                parts = [SubScore(p["position"], p["score"], p["max"]) for p in job.preview.parts]
            elif score != result["score"]:
                parts = []
            elif not parts and prior.blank and score == 0 and trial.question.sub_count > 1:
                parts = [SubScore(i, 0, None) for i in range(1, trial.question.sub_count + 1)]
            rpa_reports.record_submission(job.report_id, prior.number, score, prior.confidence,
                                          prior.blank, prior.reviewed, parts)
        try:
            _check_stop()
            submit = layout.submit if layout.key in ("", "button_enter") else None
            first_key = {"double_enter": "enter", "button_enter": ""}.get(layout.key, layout.key)
            if guard_during_input:
                fields = ([(point, part["score"]) for point, part in zip(layout.score_points, job.preview.parts, strict=True)]
                          if layout.score_points else [(layout.score, score)])
                rpa.fill_scores(trial.window, fields, submit, first_key, on_submit, verify_sheet)
            else:
                rpa.fill_score(trial.window, score, layout.score, submit, first_key, on_submit, verify_sheet)
            if layout.key in ("double_enter", "button_enter"):
                rpa.confirm_with_enter(
                    trial.window, _check_stop,
                    lambda: _current(trial).matches(current, identity_only=True, allow_interface_changes=True),
                )
        except Exception as exc:
            if prior is not None and not reached_submit:
                rpa_reports.discard_unsubmitted(job.report_id, prior.number)
            if not input_started and isinstance(exc, (SheetMismatch, rpa.OperatorBlocked)):
                job.pending = False
                raise
            # An interruption after write input must not replay the same transaction.
            if isinstance(exc, rpa.OperatorBlocked):
                raise rpa.StopGrading("写分期间移动了阅卷工坊，请核对当前答卷和填分位置。") from exc
            raise

    async def wait_for_next(sheet: Sheet, delay: float, label: str, *, prepare: bool = True) -> Sheet | None:
        job.message = f"正在确认{label}换卷"
        return await _next_sheet(trial, job, sheet, submitted, minimum_wait=delay,
                                 on_candidate=prepare_grade if prepare else None)

    async def publish_preview(preview: BatchPreview) -> None:
        if job.report_id is not None:
            try:
                await asyncio.to_thread(
                    rpa_reports.save_recognition, job.report_id, preview.number, preview.model_dump_json(),
                )
            except sqlite3.Error as exc:
                raise rpa.StopGrading(f"第 {preview.number} 份识别结果保存失败，本份未提交。") from exc
        job.preview = preview

    async def show_preview(result: dict, number: int) -> BatchPreview:
        preview = BatchPreview(
            number=number, score=result["score"], full=trial.question.full_score,
            transcript=result.get("transcript", ""), comment=result.get("comment", ""),
            blank=result.get("blank", False), confidence=result.get("confidence", 0),
            elapsed=result.get("elapsed", 0),
            parts=(_output_parts(result, trial.question, layout.button_output) if layout.score_points else
                   result.get("dimensions", []) if "choices" in result.get("raw", {}) else []),
        )
        await publish_preview(preview)
        return preview

    async def reviewed_score(preview: BatchPreview, result: dict) -> float:
        kind = _recognition_review(result, trial.project, trial.question) or result.get("other_read_review")
        if ai_takeover or (kind is None and (not batch or preview.blank or preview.confidence >= confidence_threshold / 100)):
            return preview.score
        score = await _wait_for_review(job, confidence_threshold, kind)
        await publish_preview(preview.model_copy(update={"score": score, "reviewed": True}))
        return score

    try:
        with rpa.keep_operator_visible(trial.operator, trial.window):
            if trial.last_submission is None:
                current, _ = await _read_current(trial, job)
                if layout.identity and current.identity is None:
                    raise rpa.StopGrading("当前答卷的换卷标识区为空，请核对卷号位置。本份未提交。")
            else:
                submitted_sheet, submitted_at = trial.last_submission
                submitted.add(submitted_sheet)
                job.trial_state = "submitted"
                remaining = submitted_at + wait_seconds - time.monotonic()
                current = await _next_sheet(trial, job, submitted_sheet, submitted, minimum_wait=remaining,
                                            on_candidate=prepare_grade, offer_finish=False)
                job.trial_state = "confirmed"

            job.pending = False
            while job.limit is None or job.confirmed < job.limit:
                number = job.confirmed + 1
                job.message = f"正在批阅第 {number} 份"
                scored = current
                try:
                    if prepared_sheet is not None and not current.matches(prepared_sheet):
                        await prepare_grade(None)
                    await _wait_if_paused(job)
                    pending, prepared_task = prepared_task, None
                    prepared_sheet = None
                    result = await _grade_with_retries(trial, job, current, number, pending, allow_retry_pause=batch)
                    if result is None:
                        continue  # User requested a fresh read of this verified sheet in the same run.
                    # == 2026-12-11 新增（用户实测：平台换题后仍按上一题批，全是 0 分）==
                    #
                    # 用户原话：「时网阅系统自动进行下一题，但阅卷系统还在上一题的」。
                    #
                    # 网阅平台批完一题会自动跳到下一题，作答内容整体换掉。
                    # 本系统原来只把「画面变了」当成「换了一份卷子」，
                    # 继续用上一题的题干/答案/规则判 -> 整题 0 分。
                    #
                    # grade_crop 已让模型报告「这段作答是否根本属于另一道题」
                    # （必须给依据才采信，防止模型随口填 true）。
                    # 这里一旦拿到依据就**暂停批阅**，绝不写分。
                    #
                    # 为什么必须现在停：
                    #   继续写下去，整批都会是 0 分，老师事后要逐条翻。
                    #   停下来让老师换题目设置，比事后补救成本低得多。
                    _wrong = _wrong_question_evidence(result)
                    if _wrong:
                        # == 2026-12-11 修正（验收者 vf-272 实测指出）==
                        #
                        # 我上一版写了 `job.review = True`，但：
                        #   · Job.review 的类型是 `ConfidenceReview | None`，
                        #     赋 True 会触发 Pydantic 类型错误；
                        #   · /pause 在 job.review 为真时直接返回 409
                        #     （它以为正在人工复核队列，不让暂停）；
                        #   · /review 又假设 review 是对象、要读 review.token
                        #     -> AttributeError / 500。
                        #
                        # 结果：暂停之后**没有任何办法恢复**，老师只能停掉重来。
                        # 我承诺的「核对后再继续」是做不到的。
                        #
                        # 现在改用 Job 里本来就有的 paused 状态：
                        #   pause_state = "paused" 是给「老师主动暂停」用的状态位，
                        #   /pause 与恢复路径都认它，不需要伪造 ConfidenceReview。
                        #
                        # 同时把原因写进 message，老师知道该做什么。
                        job.pause_state = "paused"
                        job.message = (
                            f"已暂停：第 {number} 份的作答内容疑似属于另一道题"
                            f"（{_wrong}）。网阅平台可能已自动跳到下一题，"
                            f"请先切换并核对本题的题干、答案与评分规则，然后点「继续」。")
                        await _wait_if_paused(job)
                        # 老师核对完继续后，当前这份**不能用旧规则的结果**，
                        # 必须重新读数并重新评分
                        #
                        # == 2026-12-11 修正（验收者 vf-273 实测指出）==
                        #
                        # 这里原先写成 `current = await _read_current(trial, job)[0]`。
                        # Python 里 `[]` 的优先级**高于** `await`，所以实际执行顺序是：
                        #   1. 先调 _read_current(...) 拿到 coroutine 对象
                        #   2. 对 coroutine 取下标 [0]  -> TypeError: 'coroutine'
                        #      object is not subscriptable
                        #   3. await 根本轮不到执行
                        #
                        # 这个异常被 _run 的 except Exception 捕获，老师点「继续」
                        # 之后批阅会直接停止（job.message = "网阅已停止：..."），
                        # 而且 _read_current 从未被 await，还会抛
                        # "coroutine was never awaited" 警告。
                        #
                        # 也就是说：我修完「暂停后无法恢复」，**又引入了一个
                        # 恢复链上的新崩溃** —— 暂停能进、点继续就死。
                        # 必须拆成两步：先 await，再取下标。
                        #
                        # == 2026-12-11 再修（验收者 vf-277 实测指出）==
                        #
                        # 老师按提示改完题目设置再点「继续」后，`trial.question`
                        # 仍然是**旧题目**。于是下一轮还是用旧题干/答案/规则去评，
                        # 模型依然报「这段作答不属于本题」-> 又暂停 -> **无限循环**。
                        #
                        # 提示让他去改，改完却不生效，等于没改。
                        # 所以恢复后要把题目重新读一遍。
                        #
                        # == 2026-12-11 再修（自查发现的回归）==
                        #
                        # 只捕获 HTTPException 是不够的：layout 上若缺 project_id
                        # 之类会抛 AttributeError，恢复链当场崩掉 —— 我刚修好的
                        # 「暂停后能继续」又被自己弄坏了。
                        #
                        # 重读题目是**尽力而为**的优化：读不到就沿用它原来的设置，
                        # 绝不能因为这一步失败而让整批停下。所以这里捕获 Exception。
                        try:
                            _new_project, _new_question = _question(trial.layout)
                        except Exception:
                            pass
                        else:
                            if _new_question is not trial.question:
                                trial = replace(trial, project=_new_project,
                                                question=_new_question)
                                job.note = "已按新的题目设置继续批阅。"
                        current, waited = await _read_current(trial, job)
                        if waited:
                            await _wait_if_paused(job)
                        continue
                    preview = await show_preview(result, number if batch else 0)
                    score = await reviewed_score(preview, result)
                    while True:
                        await _wait_if_paused(job)
                        current = await _verify_before_write(
                            trial, job, current,
                            f"第 {number} 份作答或卷号与评分截图持续不符，本份未提交。请核对当前答卷后重新试运行。",
                            writing=True)
                        if job.pause_state:
                            continue
                        try:
                            await asyncio.to_thread(submit_sheet, score, f"第 {number} 份", result, current)
                        except rpa.OperatorBlocked:
                            continue  # The worker was blocked before writing any score.
                        break
                except SheetMismatch:
                    if not batch:
                        raise
                    current = await _recapture_current(trial, job, number, submitted)
                    continue
                submitted.add(scored)
                submitted.add(current)
                job.submitted += 1
                if not batch:
                    job.pending = False
                    job.message = "已发出单份提交"
                    submitted_at = time.monotonic()
                    if submitted_at < trial.expires:
                        token = token_urlsafe(18)
                        _trial = replace(trial, token=token, last_submission=(current, submitted_at))
                        job.batch_token = token
                        job.message += "，可以接着批量阅卷"
                    return
                more = job.limit is None or job.confirmed + 1 < job.limit
                current = await wait_for_next(current, wait_seconds, "当前答卷", prepare=more)
                if current is None:
                    _check_stop()
                    # 操作者明确回答“结束本次批阅”。本轮最后一份已成功提交，
                    # 将它记为人工确认收尾并纳入统计，与中途停止的待核对分开。
                    if job.report_id is not None:
                        rpa_reports.confirm_submission(job.report_id, number, manual=True)
                    job.confirmed += 1
                    job.pending = False
                    job.manual_end = True
                    break
                if job.report_id is not None:
                    rpa_reports.confirm_submission(job.report_id, number)
                job.confirmed += 1
                job.pending = False
            outcome = "completed"
            if job.manual_end:
                job.message = f"已结束本次批阅，共纳入统计 {job.confirmed} 份。最后一份为人工确认收尾。"
            else:
                job.message = f"已达到本轮上限，确认换卷 {job.confirmed} 份"
    except asyncio.CancelledError:
        outcome = "interrupted"
        raise
    except Exception as exc:
        job.message = str(exc) if isinstance(exc, rpa.StopGrading) else f"网阅已停止：{exc}"
        if job.pending:
            if reached_submit:
                job.message += "。请核对最后一份是否已填分或提交"
            else:
                job.message += "。未执行这份的提交，请核对得分框"
    finally:
        try:
            await prepare_grade(None)
            if job.report_id is not None:
                rpa_reports.finish(job.report_id, outcome)
        except sqlite3.Error:
            job.message += "。统计报告的结束状态保存失败"
        finally:
            job.retry_token = None
            job.pause_state = ""
            job.duplicate_wait = False
            job.end_prompt = None
            job.finishing = False
            job.running = False
            # 空白卷提示只在本轮有效，结束后清掉，避免挂在「已停止」上面误导
            job.note = ""
