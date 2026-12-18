"""填涂识别与确定性计分。视觉模型只读取作答选项。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from string import ascii_uppercase
from typing import Literal
from unicodedata import normalize

from pydantic import BaseModel, Field

from . import answer_key as answer_keys
from .llm import ModelClient, ModelError, ModelJSONError, object_schema
from .schemas import ProjectMeta, Question

QUESTION_TYPE = "选择题（填涂型）"
Policy = Literal[
    "half", "half_up", "half_down", "ratio", "ratio_up", "ratio_down", "zero",
    "ignore_extra_ratio", "ignore_extra_half",
    "fixed_1", "fixed_2", "fixed_3", "fixed_4", "fixed_5",
]


class BubbleOptions(BaseModel):
    option_count: int = Field(default=4, ge=2, le=8)
    style: Literal["brackets", "closed"] = "brackets"
    layout: Literal["horizontal", "vertical"] = "horizontal"
    group_size: int = Field(default=5, ge=1, le=100)
    policy: Policy = "fixed_2"
    answer_key: str = Field(default="", max_length=2000)
    weights: str = Field(default="", max_length=2000)


@dataclass(frozen=True)
class AnswerSheet:
    options: BubbleOptions
    key: list[str]
    points: list[Decimal]


def _items(text: str) -> list[str]:
    return re.findall(r"[^,、;\s]+", normalize("NFKC", text).upper())


def _choice(text: str, alphabet: str) -> str | None:
    value = normalize("NFKC", text).strip().upper()
    if len(set(value)) != len(value) or any(letter not in alphabet for letter in value):
        return None
    return "".join(sorted(value))


def _answer_items(text: str) -> list[str]:
    rows = [tokens for line in text.splitlines() if (tokens := _items(line))]
    if not any(token.isdecimal() for row in rows for token in row):
        return [token for row in rows for token in row]

    answers = []
    for index in range(0, len(rows), 2):
        numbers = rows[index]
        if numbers[0] == "题号":
            numbers = numbers[1:]
        first = len(answers) + 1
        expected = [str(n) for n in range(first, first + len(numbers))]
        if not numbers or numbers != expected:
            raise ValueError(f"标准答案表的题号应从 {first} 开始连续排列，请检查漏号、重号或行顺序")
        values = rows[index + 1] if index + 1 < len(rows) else []
        if values and values[0] in ("答案", "标准答案"):
            values = values[1:]
        if len(values) != len(numbers):
            raise ValueError(f"第 {first}–{expected[-1]} 题应有 {len(numbers)} 个答案，实际有 {len(values)} 个，请核对这一行")
        answers.extend(values)
    return answers


def _parse_legacy_key(text: str, count: int, option_count: int) -> list[str]:
    key = _answer_items(text)
    if len(key) != count:
        raise ValueError(f"标准答案有 {len(key)} 项，小题数为 {count}，请核对")
    alphabet = ascii_uppercase[:option_count]
    for i, value in enumerate(key):
        choice = _choice(value, alphabet)
        if not choice:
            raise ValueError(f"第 {i + 1} 小题标准答案无效，请使用 {alphabet} 内的字母且每个选项只写一次")
        key[i] = choice
    return key


def parse_key(text: str, count: int, option_count: int, *, start_index: int = 1) -> list[str]:
    """Use the same parser for manual entry, document/image imports and grading."""
    if type(count) is not int or not 1 <= count <= 100:
        raise ValueError("填涂题的小题数必须在 1–100 之间")
    if type(option_count) is not int or not 2 <= option_count <= 8:
        raise ValueError("填涂题选项数需为 2 至 8")
    # Legacy line/table replies sometimes have bare letter runs without separators.
    # Only try that permissive form when the strict parser accepted nothing.
    parsed = answer_keys.parse(text, start_index=start_index, sub_count=count, option_count=option_count)
    if parsed.ok:
        return [parsed.answers[start_index + i] for i in range(count)]
    if not any(marker in text for marker in (":", "：", "=", "-", "—", "~", "到", "至")):
        return _parse_legacy_key(text, count, option_count)
    raise ValueError("；".join(parsed.errors))


def configured(project: ProjectMeta, q: Question) -> AnswerSheet | None:
    """旧版留空答案表时仍使用该题的文字评分规则。"""
    if (q.question_type or project.question_type) != QUESTION_TYPE:
        return None
    options = BubbleOptions.model_validate(q.bubble)
    if not options.answer_key.strip():
        if not options.weights.strip() and q.rubric.strip() and "【待填写" not in q.rubric:
            return None
        raise ValueError("填涂题需要按顺序填写标准答案，例如 A, B, AB, CD")
    if not 1 <= q.sub_count <= 100:
        raise ValueError("填涂题的小题数必须在 1–100 之间")
    key = parse_key(options.answer_key, q.sub_count, options.option_count, start_index=q.index)
    full = Decimal(str(q.full_score))
    if not full.is_finite() or full <= 0:
        raise ValueError("填涂题满分必须大于 0")
    weights = _items(options.weights)
    if not weights:
        return AnswerSheet(options, key, [full / len(key)] * len(key))
    if len(weights) != len(key) or any(not re.fullmatch(r"\d+(?:\.\d{1,4})?", value) for value in weights):
        raise ValueError("每题分值请填写与小题数相同的数字，例如 1, 1, 2, 2")
    points = [Decimal(value) for value in weights]
    if any(value <= 0 for value in points) or sum(points) != full:
        raise ValueError("每题分值须大于 0，且合计等于满分")
    return AnswerSheet(options, key, points)


_POLICY_RULES = {
    "zero": "错选、多选、少选均得 0 分",
    "half": "少选且无错选、无多选，得该小题满分的一半",
    "half_up": "少选且无错选、无多选，得该小题满分的一半（向上取整）",
    "half_down": "少选且无错选、无多选，得该小题满分的一半（向下取整）",
    "ratio": "少选且无错选、无多选，按选对选项数占标准答案项数的比例得分",
    "ratio_up": "少选且无错选、无多选，按比例得分（向上取整）",
    "ratio_down": "少选且无错选、无多选，按比例得分（向下取整）",
    "ignore_extra_ratio": "多选标准答案之外的选项不扣分；少选且无错选，按选对选项数占标准答案项数的比例得分",
    "ignore_extra_half": "多选标准答案之外的选项不扣分；少选且无错选，得该小题满分的一半",
}
for _n in range(1, 6):
    _POLICY_RULES[f"fixed_{_n}"] = f"错选或多选得 0 分，少选得 {_n} 分"


def rule_text(question: Question, sheet: AnswerSheet) -> str:
    """填涂题的评分规则文本：小题分值、多选计分方式和标准答案。"""
    def number(value: Decimal) -> str:
        return f"{round(float(value), 4):g}"

    points = sheet.points
    total = number(Decimal(str(question.full_score)))
    if all(point == points[0] for point in points):
        header = f"共 {question.sub_count} 小题，每小题 {number(points[0])} 分，满分 {total} 分。"
    else:
        header = (f"共 {question.sub_count} 小题，满分 {total} 分；"
                  f"各小题分值依次为：{'、'.join(number(point) for point in points)} 分。")
    if any(len(value) > 1 for value in sheet.key):
        scoring = ("每小题全部选对得该小题满分；"
                   + _POLICY_RULES[sheet.options.policy] + "；未作答得 0 分。")
    else:
        scoring = "每小题答对得该小题满分；答错或未作答得 0 分。"
    key = "　".join(f"{question.index + i}. {value}" for i, value in enumerate(sheet.key))
    return header + "\n" + scoring + "\n标准答案：" + key


def _points(selected: str, expected: str, full: Decimal, policy: Policy) -> Decimal:
    if selected == expected:
        return full
    if not selected or len(expected) == 1 or policy == "zero":
        return Decimal(0)
    found = set(selected) & set(expected)
    if not found or (not policy.startswith("ignore_extra") and len(found) != len(selected)):
        return Decimal(0)
    if len(found) == len(expected):
        return full
    if policy.startswith("fixed_"):
        return min(Decimal(policy.removeprefix("fixed_")), full)
    value = full / 2 if "half" in policy else full * len(found) / len(expected)
    if policy.endswith("_up"):
        value = value.to_integral_value(rounding=ROUND_CEILING)
    elif policy.endswith("_down"):
        value = value.to_integral_value(rounding=ROUND_FLOOR)
    return min(value, full)


def score_marks(sheet: AnswerSheet, response: dict) -> dict:
    marks = response.get("answers") if isinstance(response, dict) else None
    if not isinstance(marks, list) or len(marks) != len(sheet.key):
        raise ModelError(f"未能识别出 {len(sheet.key)} 小题，请核对截图范围、小题数和排列方式")
    alphabet = ascii_uppercase[:sheet.options.option_count]
    try:
        confidence = float(response.get("confidence", 0))
        if not 0 <= confidence <= 1 or isinstance(response.get("confidence"), bool):
            confidence = 0.0
    except (TypeError, ValueError, OverflowError):
        confidence = 0.0
    subtotal = Decimal(0)
    parts = []
    choices = []
    rounded = []
    for i, (mark, key, full) in enumerate(zip(marks, sheet.key, sheet.points), 1):
        choice = _choice(mark, alphabet) if isinstance(mark, str) else None
        points = _points(choice, key, full, sheet.options.policy) if choice is not None else Decimal(0)
        subtotal += points
        rounded.append(round(points, 4))
    # Each part keeps its own rounded value. Grading allows the aggregate
    # display-rounding tail (up to 0.00005 per part); no part is adjusted.
    transcript = []
    for i, (mark, key, full) in enumerate(zip(marks, sheet.key, sheet.points), 1):
        choice = _choice(mark, alphabet) if isinstance(mark, str) else None
        choices.append(choice)
        label = "无法确认" if choice is None else choice or "空白"
        transcript.append(f"{i}. {label}")
        parts.append({"name": f"第 {i} 小题", "score": float(rounded[i - 1]), "max": float(round(full, 4)),
                      "reason": f"识别为 {label}，标准答案 {key}"})
    # Display rounding can make the last part exceed its rounded max by 0.0001
    # (e.g. 10/3). It is still the exact same award, never a bonus. Allow that
    # bounded tail when validating; do not change the individual part values.
    parts[-1]["max"] = max(float(round(sheet.points[-1], 4)), float(rounded[-1]))
    review = None in choices or confidence < 0.65 or bool(response.get("needs_review"))
    return {
        "score": min(float(sum(sheet.points)), float(round(subtotal, 4))), "transcript": "\n".join(transcript),
        "dimensions": parts, "confidence": confidence, "legibility": confidence, "needs_review": review,
        "comment": "存在无法确认的填涂或识别置信度偏低，请核对逐题结果。" if review else "已按答案表和多选计分规则逐题计分。",
        "raw": {"choices": choices},
    }


async def read_marks(client: ModelClient, png: bytes, sheet: AnswerSheet,
                     *, reasoning_effort: str | None = None, structured: bool = False,
                     compact_response: bool = False, line_response: bool = False) -> dict:
    options = sheet.options
    style = "方括号 [A] 这种开放轮廓" if options.style == "brackets" else "圆圈或方框等封闭轮廓"
    layout = "同一题选项从左到右横排" if options.layout == "horizontal" else "同一题选项从上到下竖排"
    alphabet = "、".join(ascii_uppercase[:options.option_count])
    prompt = f"""读取答题卡实际填涂的选项。共 {len(sheet.key)} 小题，每组最多 {options.group_size} 题。
填涂框样式是 {style}；{layout}；选项从 {alphabet} 中选择。
按印刷题号顺序逐题读取，多组时避免把相邻题的选项算到同一题里。每小题对应数组中的一个位置。
用大写字母串表示实际填涂（例如 "A" 或 "AC"）；明确空白写 ""；看不清、涂改有歧义或缺失写 null。
只读实际笔迹，不解题，不猜测选项，不把题卡的印刷轮廓或字母当作笔迹。
只返回 JSON，字段为 answers（恰好 {len(sheet.key)} 项的数组）、confidence（0 到 1）和 needs_review（布尔值）。"""
    model_options = {"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {}
    if line_response:
        prompt = prompt.split("用大写字母串", 1)[0] + (
            "只读实际填涂，禁止猜测。严格返回四行：第一行 answers 后按题号给出各题字母串，"
            "用空格分隔，空白用 -，不清用 ?。第二行 confidence 后填 0 到 1 的数字。"
            "第三行 review 后填 yes 或 no。第四行只写 END。")
        text = await client.vision_text(png, prompt, system="你负责识别客观题的实际填涂。", **model_options)
        record = re.fullmatch(r"answers ([A-Z? -]+)\nconfidence ([0-9]+(?:\.[0-9]+)?)\nreview (yes|no)\nEND",
                              text.strip().replace("\r\n", "\n"))
        if not record:
            raise ModelJSONError("备用格式的填涂识别记录不完整")
        values, confidence, review = record.groups()
        marks = values.split()
        if (len(marks) != len(sheet.key) or not 0 <= float(confidence) <= 1 or
                any(mark not in ("?", "-") and _choice(mark, ascii_uppercase[:options.option_count]) is None
                    for mark in marks)):
            raise ModelJSONError("备用格式的选项、题数或置信度无效")
        return score_marks(sheet, {"answers": [None if m == "?" else "" if m == "-" else m for m in marks],
                                   "confidence": float(confidence), "needs_review": review == "yes"})
    if structured:
        model_options["json_schema"] = object_schema({
            "answers": {"type": "array", "items": {"type": ["string", "null"]}},
            "confidence": {"type": "number"},
            "needs_review": {"type": "boolean"},
        })
    if compact_response:
        prompt += "\n再核对数组长度与题数一致，只回复一个完整的紧凑 JSON 对象，省去解释和 Markdown。"
    response = await client.vision(png, prompt, system="你负责识别客观题答题卡的填涂，只输出 JSON。",
                                   **model_options)
    if structured and (not isinstance(response, dict) or not isinstance(response.get("answers"), list)
                       or len(response["answers"]) != len(sheet.key)):
        raise ModelJSONError("模型回复中的填涂答案数量与小题数不符")
    return score_marks(sheet, response)
