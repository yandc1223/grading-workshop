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


# == 2026-12-11 按用户指令删除：declared_fill_total() ==
#
# 这个函数原来从评分规则文本里用正则抓「第N空（X分）」并累加，
# 用来推断「规则声明的总分」，然后由 main.py 拿它和题目满分比对、
# 不符就拒绝批阅。
#
# 用户明确要求：**系统不再解析规则文本、不再强制分值**，
# 让模型按规则正常判分。这套解析器是同一类问题的源头
# （和判分侧那套一样，靠黑名单对抗自然语言，永远补不完），
# 所以整个函数删除，不保留"以后可能用得上"的余地。
#
# 规则文本的语义现在完全交给模型理解；题目满分由老师自己设定。



def repair_flags(dimensions: list[dict]) -> dict[int, str]:
    """从 dimensions 里读出每个小题分的「来源」，供报表区分模型给分与系统补值。

    == 2026-12-10 新增（验收者 vf-250 要求）==
    #
    # 它指出：模型漏给小题分时，系统会按总分补齐，但 report.compute 和
    # export_xlsx 只调用 reconcile() 拿 dict[int, float]，**reason 字段完全丢弃**，
    # 于是「猜测值」和「可信值」在 summary 和 Excel 里长得一模一样。
    #
    # 修法不是让 reconcile 改返回结构（那会影响所有调用方），
    # 而是单独提供这个函数，由报表在需要时读取标记。
    #
    # 返回 {小题号: "ok" | "filled" | "cap"}：
    #   ok     模型原始给分
    #   filled 系统按总分补的（非模型判断）
    #   cap    该小题得分超过自己声明的 max
    """
    out: dict[int, str] = {}
    for part in dimensions or []:
        if not isinstance(part, dict):
            continue
        number = part.get("number")
        if type(number) is not int:
            continue
        score = part.get("score")
        cap = part.get("max")
        # cap 冲突优先级最高：它说明模型自相矛盾
        if type(score) in (int, float) and type(cap) in (int, float) and score > cap + 1e-6:
            out[number] = "cap"
            continue
        # 2026-12-10：优先读结构化字段 source（新格式），
        # 兼容旧的 reason 文本判断（历史数据里没有 source）
        src = str(part.get("source") or "")
        if src == "filled":
            out[number] = "filled"
        elif src == "model":
            out[number] = "ok"
        else:
            reason = str(part.get("reason") or "")
            out[number] = "filled" if ("补全" in reason or "非模型判断" in reason) else "ok"
    return out


def reconcile_rows(question: Question, total: float,
                   dimensions: list[dict]) -> tuple[list[dict], str]:
    """对账：返回每个小题的 {number, score, max, source}，供 summary / XLSX 共用。

    == 2026-12-11 新增（验收者 vf-2522 建议）==
    #
    # 它的原话：
    #   「最好 reconcile 返回编号、得分、满分、来源的**同一对账结果**供 summary/XLSX，
    #     而非两边仍以正规化列表分别聚合/查号。」
    #
    # 为什么需要这个：
    #   `reconcile` 只返回 `{number: score}`，**丢掉了 max**。
    #   于是 report.py 只能自己再从 `r.dimensions` 里查一遍编号对 max ——
    #   而我写的查号逻辑只认 int 类型编号，历史数据里是字符串 "1"/"2"，
    #   整条被跳过，导出的「小题满分」列全空。
    #
    #   根因不是「少写了一个 isinstance」，而是**同一份数据被两处各自解释**。
    #   现在统一由这里产出，两处都消费同一结果，不可能再不一致。
    #
    # 返回 [] + 原因字符串 表示对账失败（与 reconcile 的语义一致）。
    """
    parts, note = reconcile(question, total, dimensions)
    if not parts:
        return [], note

    # 复用 reconcile 已经做过的编号归一化（含字符串 "1" -> 1）
    caps: dict[int, float | None] = {}
    sources: dict[int, str] = {}
    for part in dimensions:
        number = part.get("number")
        if isinstance(number, str) and re.fullmatch(r"[0-9]{1,4}", number.strip()):
            number = int(number)
        if number is None:
            name = normalize("NFKC", str(part.get("name") or "")).strip()
            match = NUMBER_LABEL.match(name)
            number = int(next(g for g in match.groups() if g is not None)) if match else 0
        if type(number) is not int or not 1 <= number <= question.sub_count:
            continue
        cap = part.get("max")
        if type(cap) is str:
            try:
                cap = float(cap)
            except ValueError:
                cap = None
        if type(cap) in (int, float) and not isinstance(cap, bool):
            caps[number] = float(cap)
        else:
            caps.setdefault(number, None)
        src = part.get("source")
        if isinstance(src, str) and src:
            sources[number] = src

    rows = []
    for number in sorted(parts):
        rows.append({"number": number, "score": parts[number],
                     "max": caps.get(number), "source": sources.get(number, "")})
    return rows, ""


def reconcile(question: Question, total: float, dimensions: list[dict]) -> tuple[dict[int, float], str]:
    count = question.sub_count
    if count == 1:
        return {1: total}, ""
    if not dimensions:
        return {}, "未记录小题分"
    if any(type(part.get("score")) not in (int, float) or not 0 <= part["score"] <= question.full_score
           for part in dimensions):
        return {}, "小题分格式无效"
    # == 2026-12-10 修正（验收者 vf-2510）：cap=0 也必须当约束 ==
    #
    # vf-257 让我加了单项 max 校验，但我写成了 `cap > 0` ——
    # 于是 `max=0` 的项被跳过，历史数据 `6/0 + 2/2` 照样统计出 6 分。
    # vf-2510 实测确认：新批阅这边留空了，但**迁移过来的历史成绩**仍导出 6、2。
    #
    # 现在只要 max 是数字就校验，cap=0 时上界就是 0，任何正分都算超限。
    # 这是报表/导出的**第二层兜底**：即使库里已有坏数据，也不让它进统计。
    for part in dimensions:
        cap = part.get("max")
        if type(cap) in (int, float) and not isinstance(cap, bool):
            if part["score"] > cap + 1e-6:
                return {}, f"小题分超过该小题满分（{part['score']:g}/{cap:g}）"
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
