"""选择题答案键的**确定性解析与校验**。

## 为什么单独做这个模块（2026-12-07，验收者 verifier31 建议）

实测问题：用户上传的答案解析 docx 里，选择题答案在 Word 表格中：
    题号  1   2   3 ...  10
    答案  A   B   D ...   B

`docx_to_pdf` 会把表格摊平成「一堆数字 + 一堆字母」，行列关系丢失，
模型无法稳定配对（实测导入返回 missing，答案键为空）。

验收者的判断：
> 30 道 × 2 分，错一个键会让同一小题在整批卷里被系统性误判，
> 不能以「大体提对」为验收标准。

因此选择题答案**不交给 AI 提取**，改为：
  · 用户手工录入或粘贴（支持区间格式）
  · 本模块做**确定性解析**，不猜、不补
  · 结果必须经用户复核确认后才生效
  · 缺项、重复、越界、非法选项一律明确报出
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from unicodedata import normalize

# 合法选项字母范围（最终是否合法还要看 option_count）
VALID_LETTERS = "ABCDEFGH"


class AnswerKeyError(ValueError):
    """答案键格式或内容有误。"""


@dataclass
class ParsedKey:
    answers: dict[int, str] = field(default_factory=dict)   # 小题号 -> 选项字母
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


# 区间格式：`1-10: ABDBABDACB` / `1-10 ABCD...` / `1~10：ABDB`
# 字母放宽到 A-Z，**由后续校验判断是否超出选项数**，
# 否则 `1-10: ABDBAZDACB` 里的 Z 会被正则拒掉、整段静默丢失。
_RANGE_RE = re.compile(
    r"(\d{1,3})\s*[-~—到至]\s*(\d{1,3})\s*[:：]?\s*([A-Za-z][A-Za-z\s,]*)"
)
# 逐题格式：`1:A` / `1.A` / `1 A`
# 同样放宽到 A-Z，非法选项交给校验报错，不要静默跳过。
_SINGLE_RE = re.compile(
    r"(?:^|(?<=[\s,;；、]))(\d{1,5})\s*[:：.．=]\s*([A-Za-z]+)(?=$|[\s,;；、])",
    re.M,
)
_SEQUENCE_SEPARATOR_RE = re.compile(r"\s*[,，;；、]\s*")
_SEQUENCE_RE = re.compile(r"[A-Za-z]+(?:\s*[,，;；、]\s*[A-Za-z]+)*")


def parse(text: str, *, start_index: int = 1, sub_count: int,
          option_count: int = 4) -> ParsedKey:
    """Accept numbering from 1 or from start_index; always return start_index keys."""
    first = _parse_numbered(text, start_index=1, sub_count=sub_count, option_count=option_count)
    if first.ok:
        if start_index == 1:
            return first
        return ParsedKey(answers={start_index + i: value for i, value in enumerate(first.answers.values())},
                         warnings=first.warnings)
    if start_index == 1:
        return first
    # A single question numbered 5 may be pasted as `5:A 6:B`, or as `1:A 2:B` / `A, B`.
    return _parse_numbered(text, start_index=start_index, sub_count=sub_count, option_count=option_count)


def canonical(text: str, *, start_index: int = 1, sub_count: int,
              option_count: int = 4) -> str:
    """One validated answer format for storage and all grading/import/chat callers."""
    parsed = parse(text, start_index=start_index, sub_count=sub_count, option_count=option_count)
    if not parsed.ok:
        raise AnswerKeyError("；".join(parsed.errors))
    return ", ".join(parsed.answers[start_index + i] for i in range(sub_count))


def _parse_numbered(text: str, *, start_index: int = 1, sub_count: int,
                    option_count: int = 4) -> ParsedKey:
    """解析用户录入的选择题答案。

    支持三种写法，带题号的两种可混用：
      顺序：`A, CD, B`            （每题一组，逗号分隔）
      区间：`1-10: ABDBABDACB`    （题号连续，字母按顺序对应）
      逐题：`1:A 2:CD 3:B`        （显式题号）

    == 非法输入绝不能被静默忽略（2026-12-07 修复）==
    #
    # 实测漏洞（verifier32 抓到）：完整 30 个答案后面再附 `10:Z`，
    # 旧实现因为正则只收 A-H，Z 那一段直接匹配不上、被丢弃，
    # 而 30 个答案已齐，于是 ok=true 并允许写入。
    # 结果：用户以为录了 31 处、实际静默少了 1 处，且没有任何提示。
    #
    # 现在：
    #   1) 正则放宽到 A-Z，让非法字母**进入**解析流程而不是被跳过
    #   2) 逐个字母对 option_count 校验，超出范围明确报错
    #   3) 解析结束后检查「有没有残留的、看起来像答案却没被识别的片段」，
    #      有就报错，不放过任何无法理解的内容
    """
    out = ParsedKey()
    raw = normalize("NFKC", text or "").strip()
    if not raw:
        out.errors.append("答案为空")
        return out
    if _SEQUENCE_RE.fullmatch(raw):
        raw = " ".join(f"{idx}:{value}" for idx, value in enumerate(
            _SEQUENCE_SEPARATOR_RE.split(raw), start_index))
    if type(option_count) is not int or not 2 <= option_count <= len(VALID_LETTERS):
        out.errors.append("选项数应为 2 至 8 的整数")
        return out

    # 选项上限：option_count=4 -> 合法字母为 A~D
    allowed = VALID_LETTERS[:max(1, min(int(option_count or 4), len(VALID_LETTERS)))]

    def check_letter(idx: int, ch: str) -> str | None:
        """返回错误说明；合法则返回 None。"""
        up = ch.upper()
        if up in allowed:
            return None
        if up in VALID_LETTERS:
            return f"第 {idx} 题答案 {up} 超出本题选项数（选项为 A~{allowed[-1]}）"
        return f"第 {idx} 题答案 {up} 不是合法选项（选项为 A~{allowed[-1]}）"

    got: dict[int, str] = {}
    conflicts: list[str] = []
    bad_letters: list[str] = []

    # ---- 先解析区间写法 ----
    consumed: list[tuple[int, int]] = []
    for m in _RANGE_RE.finditer(raw):
        try:
            lo, hi = int(m.group(1)), int(m.group(2))
        except ValueError:
            continue
        letters = re.sub(r"[\s,]", "", m.group(3)).upper()
        if hi < lo:
            out.errors.append(f"区间 {lo}-{hi} 起止颠倒")
            continue
        span = hi - lo + 1
        if len(letters) != span:
            out.errors.append(
                f"区间 {lo}-{hi} 应有 {span} 个答案，实际给了 {len(letters)} 个（{letters}）")
            continue
        # 逐字校验，任何一个非法都整段拒绝，不部分采纳
        seg_errors = []
        for offset, ch in enumerate(letters):
            err = check_letter(lo + offset, ch)
            if err:
                seg_errors.append(err)
        if seg_errors:
            bad_letters.extend(seg_errors)
            continue
        for offset, ch in enumerate(letters):
            idx = lo + offset
            if idx in got:
                if got[idx] != ch:
                    conflicts.append(f"第 {idx} 题出现冲突答案：{got[idx]} 与 {ch}")
                else:
                    out.errors.append(f"第 {idx} 题的答案重复出现")
                continue
            got[idx] = ch
        consumed.append((m.start(), m.end()))

    # ---- 再解析逐题写法（跳过区间已占用的部分）----
    def in_consumed(pos: int) -> bool:
        return any(a <= pos < b for a, b in consumed)

    for m in _SINGLE_RE.finditer(raw):
        if in_consumed(m.start()):
            continue
        try:
            idx = int(m.group(1))
        except ValueError:
            continue
        choices = m.group(2).upper()
        errors = [err for ch in choices if (err := check_letter(idx, ch))]
        if errors:
            bad_letters.extend(errors)
            continue
        if len(set(choices)) != len(choices):
            bad_letters.append(f"第 {idx} 题答案 {choices} 中有重复选项")
            continue
        value = "".join(sorted(choices))
        if idx in got:
            if got[idx] != value:
                conflicts.append(f"第 {idx} 题出现冲突答案：{got[idx]} 与 {value}")
            else:
                out.errors.append(f"第 {idx} 题的答案重复出现")
            continue
        got[idx] = value
        consumed.append((m.start(), m.end()))

    if bad_letters:
        out.errors.extend(dict.fromkeys(bad_letters))   # 去重但保持顺序
    if conflicts:
        out.errors.extend(dict.fromkeys(conflicts))

    # ---- 残留内容检查：不允许「看起来是答案但没被识别」的片段 ----
    #
    # 注意：被上面判为「非法选项」而拒绝的片段，已经计入了 consumed 之外的残留。
    # 但那些片段已经有明确错误说明了，再报一次「无法理解」会让用户困惑，
    # 所以只有当错误列表为空（即所有片段都成功解析）时，才检查残留。
    if not out.errors:
        residue = _strip_consumed(raw, consumed)
        leftovers = _looks_like_answer(residue)
        if leftovers:
            out.errors.append(
                f"这些内容无法理解，已拒绝保存（避免静默丢失）：{leftovers}")

    if not got and not out.errors:
        out.errors.append(
            "没能解析出任何答案。示例：「A, CD, B」「1:A 2:CD 3:B」或「1-10: ABDBABDACB」。")
        return out

    # ---- 范围与完整性校验 ----
    valid_range = range(start_index, start_index + sub_count)
    outside = sorted(i for i in got if i not in valid_range)
    if outside:
        out.errors.append(
            f"这些题号超出本题范围（应为 {start_index}~{start_index + sub_count - 1}）："
            f"{outside}")
        for i in outside:
            got.pop(i, None)

    missing = [i for i in valid_range if i not in got]
    if missing:
        out.errors.append(
            f"缺少第 {_compact_ranges(missing)} 题的答案。"
            "答案键不完整时不能用于批阅。")

    out.answers = dict(sorted(got.items()))
    return out


def _strip_consumed(raw: str, consumed: list[tuple[int, int]]) -> str:
    """把已成功识别的片段挖掉，返回剩下的内容。"""
    if not consumed:
        return raw
    parts: list[str] = []
    last = 0
    for a, b in sorted(consumed):
        if a > last:
            parts.append(raw[last:a])
        last = max(last, b)
    if last < len(raw):
        parts.append(raw[last:])
    return " ".join(parts)


def _looks_like_answer(residue: str) -> str:
    """判断残留内容里是否还有「像答案」的东西。

    纯分隔符（空白、逗号、分号、破折号、冒号）不算；
    出现【数字+字母】【孤立字母】就认为有未识别内容。
    """
    if not residue:
        return ""
    # 去掉纯分隔符
    cleaned = re.sub(r"[\s,;；、\-~—到至:：.．=]+", " ", residue).strip()
    if not cleaned:
        return ""
    # 夹在分隔符之间的任何字母或数字，都视为未识别
    tokens = re.findall(r"[^\s,;；、\-~—到至:：.．=]+", cleaned)
    return " ".join(tokens[:8]) if tokens else ""


def _compact_ranges(nums: list[int]) -> str:
    """把 [3,4,5,9] 压成 '3-5、9'，便于阅读。"""
    if not nums:
        return ""
    parts: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        parts.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = n
    parts.append(str(start) if start == prev else f"{start}-{prev}")
    return "、".join(parts)


def _compact_ranges(nums: list[int]) -> str:
    """把 [3,4,5,9] 压成 '3-5、9'，便于阅读。"""
    if not nums:
        return ""
    parts: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        parts.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = n
    parts.append(str(start) if start == prev else f"{start}-{prev}")
    return "、".join(parts)


def diff(old: dict[int, str], new: dict[int, str]) -> list[str]:
    """列出新旧答案键的差异，供复核界面显示。"""
    changes: list[str] = []
    for idx in sorted(set(old) | set(new)):
        a, b = old.get(idx), new.get(idx)
        if a == b:
            continue
        if a is None:
            changes.append(f"第 {idx} 题：新增 {b}")
        elif b is None:
            changes.append(f"第 {idx} 题：删除 {a}")
        else:
            changes.append(f"第 {idx} 题：{a} → {b}")
    return changes
