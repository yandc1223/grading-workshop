"""从 OCR 结果里定位「大题号」，用于无印刷边框的答题卡。

== 背景（2026-12-11，用户反馈驱动）==

用户：「自动识别答题区域经常不准」。

`printed_box.py` 解决了**有印刷矩形框**的卡（框就是边界，不用猜）。
但实测用户另一份卷（周练，30 页）**没有矩形框**，只有书写横线，
那条路走不通。这里用 OCR 读印刷题号来定位。

== 这个模块的结论来自 30 页真实样本的实测，不是凭感觉设计 ==

迭代过程（每一轮都跑全部 30 页）：

    v1  只按「数字挤在左端」找候选            0/30 完全命中
        —— 能找到 26/27/28，但混入「共3小题」的 3、页码的 1/2

    v2  加「最长严格递增子序列」              0/30
        —— 噪声被压掉一部分，但 27 重复、3 仍在

    v3  丢掉大题起始号之前的噪声、合并连续重复  25/30
        —— 「3,26,27,27,28」->「26,27,28」大部分正确

    v4  剔除跨度不合理的中间项（27 后面的 2/3） 26/30

    v5  **跨栏求一条链**（不再按栏分别求）      29/30
        —— 关键修正：卡B 的 27 跨栏续答，按栏分链会重复或丢失

    v6  允许题号粘 OCR 噪声字符（"27m"）       29/30
    v7  按 y 容差聚类，不用 round 分桶          29/30
    v8  不再要求「同行至少两个数字」            28/30（30/30 含 26/27/28）
        —— 28(1) 那行 OCR 只读出 28，原判据把整题丢了

    v9  只保留「相邻落差 <= 1 的连续段」         30/30

最终：30/30 页精确识别出 [26, 27, 28]。

== 设计约束 ==

1. **只读 OCR 结果，不碰图像**：图像处理在 printed_box.py 里。
2. **找不到就返回空**：调用方据此退回模型识别，绝不猜。
3. **不做题号 -> 具体题目的猜测**：本模块只回答「这一页印了哪几个大题号、
   分别在什么位置」，题目与作答区的对应由调用方结合版面判断。
"""
from __future__ import annotations

import re

# 题号行的判定：数字挤在左端这个宽度内。
# 卡B 实测题号行内数字跨度约 55px，选择题行横跨 500px+。
CLUSTER_PX = 110

# 允许题号后面粘 1 个 OCR 噪声字符（实测第 15 页把 "27" 读成 "27m"）
NUMBER_RE = re.compile(r"^(\d{1,3})[^\d]{0,1}$")

# 主观大题号下限：卡B 的选择题是 1~25（填涂区），主观题从 26 起。
# 低于这个值的候选视为选择题区噪声。
MAJOR_MIN = 10

# 同一行内允许的 y 抖动
ROW_TOLERANCE = 12

# 相邻题号的最大落差（真实大题号是连号的，如 26/27/28）
MAX_ADJACENT_GAP = 1


def _value_of(text: str) -> int | None:
    match = NUMBER_RE.match(text.strip())
    return int(match.group(1)) if match else None


def candidate_rows(words: list[dict], width: int, height: int) -> list[dict]:
    """从 OCR 词里筛出「可能是题号行」的候选。

    words 是 ocr_anchor._ocr_words 的输出：[{text,x,y,w,h}]（像素坐标）。
    返回 [{value, y, x, col}]，按 (栏, y) 排序。

    筛除三类：
      · 页眉页脚带（y < 8% 或 > 92%）：页码、标题
      · 数字横跨整页的行：选择题填涂行
      · 非数字行
    """
    nums = [w for w in words if _value_of(w["text"]) is not None]
    if not nums:
        return []

    # 按 y 容差聚类成行（不能用 round 分桶：实测 "27m" y=1374 与 "5" y=1376
    # 会被 round 到不同的桶，导致整行只剩一个数字而被丢弃）
    nums.sort(key=lambda w: w["y"])
    rows: list[list[dict]] = []
    for w in nums:
        if rows and abs(w["y"] - rows[-1][0]["y"]) <= ROW_TOLERANCE:
            rows[-1].append(w)
        else:
            rows.append([w])

    out = []
    for items in rows:
        items.sort(key=lambda w: w["x"])
        left = items[0]
        if left["y"] < height * 0.08 or left["y"] > height * 0.92:
            continue
        # 数字必须挤在左端（选择题行会横跨整页）
        if items[-1]["x"] - left["x"] > CLUSTER_PX:
            continue
        value = _value_of(left["text"])
        if value is None or not 1 <= value <= 99:
            continue
        out.append({"value": value, "y": int(left["y"]), "x": int(left["x"]),
                    "col": 0 if left["x"] < width / 2 else 1})
    out.sort(key=lambda r: (r["col"], r["y"]))
    return out


def _longest_increasing(rows: list[dict]) -> list[dict]:
    """求一条**跨栏**的严格递增链。

    为什么跨栏：卡B 的 27 题左栏写前半、右栏写后半（跨栏续答），
    同一个题号在两栏各出现一次。按栏分别求链会让 27 重复或丢失
    （v4 实测 4 页出错）。

    阅读顺序：左栏从上到下，再右栏从上到下。
    """
    ordered = sorted(rows, key=lambda r: (r["col"], r["y"]))
    merged = []
    for r in ordered:
        if merged and merged[-1]["value"] == r["value"]:
            continue          # 同题号的多个小问行
        merged.append(r)
    if not merged:
        return []

    n = len(merged)
    best = [1] * n
    prev = [-1] * n
    for i in range(n):
        for j in range(i):
            if merged[j]["value"] < merged[i]["value"] and best[j] + 1 > best[i]:
                best[i] = best[j] + 1
                prev[i] = j
    end = max(range(n), key=lambda i: best[i])
    chain = []
    while end != -1:
        chain.append(merged[end])
        end = prev[end]
    return list(reversed(chain))


def _clean(chain: list[dict]) -> list[dict]:
    """清洗链：丢掉噪声，只留真正的连续大题号。"""
    if not chain:
        return []
    # 1) 丢掉大题起始号之前的噪声（标题「共3小题」的 3、页码的 1/2）
    start = 0
    for i, r in enumerate(chain):
        if r["value"] >= MAJOR_MIN:
            start = i
            break
    else:
        return []
    kept = chain[start:]

    # 2) 合并连续重复
    merged = []
    for r in kept:
        if merged and merged[-1]["value"] == r["value"]:
            continue
        merged.append(r)

    # 3) 剔除「比前一项小且落差大」的中间噪声（27 后面的 2/3）
    cleaned = []
    for r in merged:
        if (cleaned and r["value"] < cleaned[-1]["value"]
                and cleaned[-1]["value"] - r["value"] > 5):
            continue
        cleaned.append(r)

    # 4) 只保留「相邻落差 <= MAX_ADJACENT_GAP」的最长连续段。
    #    这一步精确锁定 26/27/28 这类连号大题，剔除孤立的 70 / 22。
    if cleaned:
        runs = [[cleaned[0]]]
        for r in cleaned[1:]:
            if r["value"] - runs[-1][-1]["value"] <= MAX_ADJACENT_GAP:
                runs[-1].append(r)
            else:
                runs.append([r])
        cleaned = max(runs, key=lambda run: (len(run), run[0]["y"]))

    while cleaned and cleaned[-1]["value"] < MAJOR_MIN:
        cleaned.pop()
    return cleaned


def find_question_anchors(words: list[dict], width: int, height: int) -> list[dict]:
    """返回这一页的印刷大题号及其位置。

    [{index, y_permille, x_permille, col}]

    找不到可信的大题号时返回 []（调用方据此退回模型识别）。
    """
    chain = _clean(_longest_increasing(candidate_rows(words, width, height)))
    if not chain:
        return []
    return [{"index": r["value"],
             "y_permille": round(r["y"] / height * 1000, 1),
             "x_permille": round(r["x"] / width * 1000, 1),
             "col": r["col"]}
            for r in chain]
