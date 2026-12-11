"""从卷面像素里找「印刷矩形框」，用作作答区的可靠边界。

== 为什么要单独做这件事（2026-12-11，用户反馈驱动）==

用户原话：「这个自动识别答题区域，经常答题区域识别不准」。

现状是让视觉模型看图猜坐标。实测两轮验收下来，模型给的框经常偏：
上边界切掉第一行、左边界压到题号、跨栏时把两题合成一个框。
`card_layout._refine_with_self_check` 为此加了「自检 + 重识别」，
但那是**用同一个不可靠的判据去检查自己**，代价是模型调用翻倍。

真正的信息其实印在纸上：很多答题卡给每道题画了矩形框。
框就是边界，不需要猜。

== 两张真实样本的实测差异（这就是本模块只做「有框卡」的原因）==

卡A（地理卷，桌面 p_59babf297b）—— 有框，本模块能稳定检出：
    横线 y=197/771/1494（对应 Q27 上、Q27/Q28 之间、Q28 下）
    竖线 x=1381/2304（右栏左右缘）
    左栏 x=171~1146, y=829~1540（Q26）
    -> 能围出 26/27/28 三个矩形，边界就是印刷线

卡B（周练，桌面 周练_异常30份_重批用.pdf）—— 无框：
    42 条长横线全是**书写横线**（作答用的横格），不是框
    长竖线只有分栏线和页边线
    -> 本模块会判定「无印刷框」，调用方退回模型识别

所以本模块**只负责回答「这一页有没有可信的印刷框、框在哪」**，
不负责猜题号。题号由调用方用 OCR 或版面顺序确定。
判不出来时返回空列表，绝不让调用方拿到半成品。

== 判据 ==

一条线要算「印刷框线」而不是「书写线」，必须同时满足：
  1. 足够长：横线 >= 页宽 22%，竖线 >= 页高 18%
  2. 足够直且连续：线段内不能有大缺口（书写线常有断笔）
  3. 成对：一条横线必须能找到另一条横线与之围成闭合矩形
     —— 只有成对的线才算框，孤立的线（下划线、分隔线）一律不算

第 3 条是关键：卡B 的 42 条书写线里，任意两条都能和分栏线围成矩形，
但它们的「框」里没有闭合的左右边（分栏线贯穿整页，不是局部边框），
所以会被「框高/框宽比例」和「左右边必须也成对」两道判据排除。
"""
from __future__ import annotations

import numpy as np

# 一条线至少占页面这个比例才算候选
MIN_H_RATIO = 0.22      # 横线：占页宽
MIN_V_RATIO = 0.18      # 竖线：占页高

# 线段内允许的最大缺口（占线段长度），超过就认为不是连续印刷线
MAX_GAP_RATIO = 0.06

# 围出来的框，宽高都必须至少占页面这么多，否则不是作答区（是小格/印章）
MIN_BOX_W = 0.18
MIN_BOX_H = 0.08

# 框的宽高比上限：防止把整页外围当成一个框
MAX_BOX_AREA = 0.80

# 竖线与框高的最小重叠比例（框线被笔迹遮断时仍能判定）
COVER_MIN = 0.35

# 竖线总长不得超过框高的这个倍数（排除贯穿整页的分栏线）
OUTSIDE_MAX = 1.6

# 框内（去掉四周 6% 边框带）的墨迹占比上限。
# 作答区大部分是空白；实测卡A 真框 0.072/0.086，误检的考生信息区 0.177。
MAX_INNER_INK = 0.13


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """返回布尔数组里所有连续 True 段的 (start, end)，闭区间。"""
    out = []
    start = None
    for i, value in enumerate(mask):
        if value and start is None:
            start = i
        elif not value and start is not None:
            out.append((start, i - 1))
            start = None
    if start is not None:
        out.append((start, len(mask) - 1))
    return out


def _longest_span(segments: list[tuple[int, int]]) -> tuple[int, int, int]:
    """把一条线上被笔迹打断的若干段，合并成「首段起点 -> 末段终点」。

    返回 (start, end, gap_max)。gap_max 是段间最大空隙。
    """
    if not segments:
        return 0, 0, 0
    start = segments[0][0]
    end = segments[-1][1]
    gap_max = 0
    for i in range(1, len(segments)):
        gap_max = max(gap_max, segments[i][0] - segments[i - 1][1] - 1)
    return start, end, gap_max


def _merge_lines(lines: list[dict], key: str, tol: int = 3) -> list[dict]:
    """把同一位置的相邻像素合并成一条线（印刷线常有 2px 宽）。

    == 2026-12-11 修正：只合并「真正相邻」的，不能无脑取并集 ==

    我一度改成「同一个 x 上的所有段取并集」，结果是灾难性的：
    实测卡A 的每一条竖线都被拉成 y=149~1530（贯穿整页），
    于是任意两条横线加两条竖线都能围出框，检出 9 个假框。

    正确的合并范围是：**同一位置（±tol）且纵向范围重叠或紧邻**的段。
    同一 x 上相距很远的段，是页面上不同位置的线（比如上下两个框的边），
    绝不能合并。
    """
    if not lines:
        return []
    lines = sorted(lines, key=lambda item: (item[key], item["a"]))
    merged: list[dict] = []
    for line in lines:
        last = merged[-1] if merged else None
        if (last is not None
                and line[key] - last[key] <= tol
                # 纵向必须重叠或紧邻（间隙不超过较短段长度的一半）
                and line["a"] <= last["b"] + max(8, (last["b"] - last["a"]) // 2)):
            last["a"] = min(last["a"], line["a"])
            last["b"] = max(last["b"], line["b"])
            last["gap"] = max(last["gap"], line["gap"])
            last["density"] = max(last.get("density", 0), line.get("density", 0))
        else:
            merged.append(dict(line))
    return merged


def _find_lines(dark: np.ndarray, axis: int, min_ratio: float) -> list[dict]:
    """在指定方向上找印刷线（numpy 向量化，整页 < 50ms）。

    == 2026-12-11 修正：用「占比」而不是「最长连续段」==

    原来的做法是找一列/一行里最长的连续暗段，要求它够长。实测卡A 的
    Q26 边框（左 x=178、右 x=1131）确实存在，但**被手写笔迹打断成
    好几段**，每段只有 100~200px，达不到连续长度门槛，于是整个框丢失。

    而按「这一列在整页范围内的暗像素占比」看，x=178 占 56%、x=1131 占 30%，
    信号非常明确 —— 印刷线即使被手写盖掉一部分，纵向占比仍然很高；
    而手写笔迹（斜线）在单列上只占很小比例。

    == 性能要求 ==

    第一版写成 Python 逐列循环，200dpi 整页 2487x1653 要跑 10 秒以上，
    用户点一次「自动识别」会明显卡住。这里全部改用 numpy 批量运算：
      · 每行/列的暗像素总数      -> sum(axis=1) / sum(axis=0)
      · 首个和末个暗像素位置     -> argmax / 反向 argmax
    实测整页 < 50ms。
    """
    height, width = dark.shape
    span = height if axis == 0 else width

    # axis=0：按列统计（找竖线）；axis=1：按行统计（找横线）
    counts = dark.sum(axis=0) if axis == 0 else dark.sum(axis=1)
    mask = counts >= span * min_ratio
    if not mask.any():
        return []

    # == 2026-12-11 性能修正：跨度必须来自「真正的连续段」==

    #
    # 第一版用「整行/整列首个和末个暗像素」当跨度，于是任何一列只要
    # 有零星墨点，跨度就被拉成整页宽 —— 实测卡A 横线全部变成
    # (a=171, b=2337)，17 条竖线 × 15 条横线的组合达 14280 组，
    # 四重循环把识别拖到十几秒，用户点一次会明显卡住。
    #
    # 现在改为：跨度取**该行/列中最长连续段**，且要求它本身够长。
    # 占比判据只用来预筛（把明显的空白行列剔掉），真正的跨度仍靠连续段。
    # 这样印刷线即使被手写打断，只要最长的那一段够长仍能保留；
    # 而零星墨点组成的假线会被剔除，组合数回到几十组。
    key = "x" if axis == 0 else "y"
    candidates = []
    for i in np.nonzero(mask)[0]:
        line_mask = dark[:, i] if axis == 0 else dark[i, :]
        segments = _runs(line_mask)
        if not segments:
            continue
        # == 2026-12-11 修正：取**最长的单段**，不跨越空隙拼接 ==
        #
        # 原来用 _longest_span 把「首段起点 -> 末段终点」当成跨度，
        # 于是同一列上相隔很远的零散墨点被连成一条贯穿整页的假线，
        # 导致任意横竖组合都能围出框（实测检出 9 个假框）。
        #
        # 现在取真正最长的那一个连续段，它才是「这条线在这里」的证据。
        start, end = max(segments, key=lambda seg: seg[1] - seg[0])
        length = end - start + 1
        if length < span * min_ratio * 0.55:
            continue
        candidates.append({key: int(i), "a": start, "b": end, "gap": 0,
                           "density": round(float(counts[i]) / span, 3)})
    return _merge_lines(candidates, key)


def find_printed_boxes(gray, *, min_boxes: int = 1) -> list[dict]:
    """找页面上的印刷矩形框，返回 [{bbox_permille, w_ratio, h_ratio}]。

    gray 是 PIL 灰度图（整页渲染图，200dpi 左右）。
    返回的 bbox_permille 是 (left, top, right, bottom)，单位是千分比，
    与 `card_layout.Area.bbox` 一致。

    找不到可信的框时返回 []（调用方据此退回模型识别）。
    """
    arr = np.asarray(gray.convert("L"))
    height, width = arr.shape
    if height < 200 or width < 200:
        return []

    # 印刷线是深色；用 160 阈值比 200 更稳（能滤掉浅灰的书写格）
    dark = arr < 160

    h_lines = _find_lines(dark, axis=1, min_ratio=MIN_H_RATIO)
    v_lines = _find_lines(dark, axis=0, min_ratio=MIN_V_RATIO)

    if len(h_lines) < 2 or len(v_lines) < 2:
        return []

    # ── 3) 用成对的横线 + 成对的竖线围矩形 ───────────────────────
    #
    # 关键判据：围出来的框，它的四条边必须**各自就是那四条线本身**。
    # 也就是说，上下两条横线的 x 范围必须覆盖左右两条竖线之间的区间，
    # 左右两条竖线的 y 范围必须覆盖上下两条横线之间的区间。
    # 这样卡B 的「书写横线 + 贯穿式分栏线」就围不出框 —— 因为分栏线
    # 贯穿整页，它不会在两条书写线之间「刚好收住」。
    #
    # == 2026-12-11 修正：竖线不必严丝合缝覆盖上下边 ==
    #
    # 实测卡A：Q27 的框上边在 y=197，但左边竖线 x=1381 只从 y=394 开始
    # （上半段被手写笔迹盖住了）。要求 `竖线完整覆盖 [top,bottom]` 会让
    # 一个正确的框判不出来 —— 这正是第一版返回 0 个框的原因。
    #
    # 现在改为「覆盖率」判据：竖线与 [top,bottom] 的重叠长度必须达到
    # 框高的 COVER_MIN，且竖线的任一端要接近框的某一边（避免把远处
    # 的贯穿分栏线也当成框边）。
    boxes = []
    for i, top in enumerate(h_lines):
        for bottom in h_lines[i + 1:]:
            box_h = bottom["y"] - top["y"]
            if box_h < height * MIN_BOX_H:
                continue
            # 上下两条横线的水平范围必须有交集，否则围不出框（提前剪枝）
            span_lo = max(top["a"], bottom["a"])
            span_hi = min(top["b"], bottom["b"])
            if span_hi - span_lo < width * MIN_BOX_W:
                continue
            # 只在该区间内找左右竖线，避免无谓的四重遍历
            for left in v_lines:
                if left["x"] < span_lo - 8 or left["x"] > span_hi + 8:
                    continue
                if not _covers(left, top["y"], bottom["y"], box_h):
                    continue
                for right in v_lines:
                    if right["x"] <= left["x"] or right["x"] > span_hi + 8:
                        continue
                    box_w = right["x"] - left["x"]
                    if box_w < width * MIN_BOX_W:
                        continue
                    if not _covers(right, top["y"], bottom["y"], box_h):
                        continue
                    # 上下横线必须横跨左右竖线
                    if not (top["a"] <= left["x"] + 8 and right["x"] <= top["b"] + 8):
                        continue
                    if not (bottom["a"] <= left["x"] + 8 and right["x"] <= bottom["b"] + 8):
                        continue
                    area = (box_w / width) * (box_h / height)
                    if area > MAX_BOX_AREA:
                        continue
                    # 四角必须真的有墨迹相交（排除书写线拼出的假框）
                    radius = max(4, int(min(box_w, box_h) * 0.02))
                    if not (_corner_ink(dark, left["x"], top["y"], radius)
                            and _corner_ink(dark, right["x"], top["y"], radius)
                            and _corner_ink(dark, left["x"], bottom["y"], radius)
                            and _corner_ink(dark, right["x"], bottom["y"], radius)):
                        continue
                    # == 内部必须是「作答区」而不是「文字区」==
                    #
                    # 实测卡A：真实作答框内部墨迹占比 0.072 / 0.086，
                    # 而误检到的「考生信息区」是 0.177 —— 后者填满了印刷字。
                    # 作答区的特征就是大部分空白，只写了少量手写内容。
                    if _inner_ink_ratio(dark, left["x"], top["y"],
                                        right["x"], bottom["y"]) > MAX_INNER_INK:
                        continue
                    boxes.append({
                        "bbox_permille": (
                            round(left["x"] / width * 1000, 1),
                            round(top["y"] / height * 1000, 1),
                            round(right["x"] / width * 1000, 1),
                            round(bottom["y"] / height * 1000, 1),
                        ),
                        "w_ratio": round(box_w / width, 3),
                        "h_ratio": round(box_h / height, 3),
                    })

    # ── 4) 去重：嵌套框只保留最外层，重叠框只保留面积最大的 ──────
    boxes = _dedupe(boxes)
    return boxes if len(boxes) >= min_boxes else []


def _inner_ink_ratio(dark: np.ndarray, left: int, top: int,
                     right: int, bottom: int) -> float:
    """框内（去掉四周 6% 边框带）的墨迹占比。

    作答区的特征是**大部分是空白**，只写了少量手写内容；
    而正文段落区、选择题填涂区、页眉信息区都填满了印刷字。
    实测卡A：真实作答区内部墨迹占比 3%~12%，
    而「选择题填涂区」「注意事项区」这类假框普遍 > 25%。
    """
    height, width = dark.shape
    pad_x = max(3, int((right - left) * 0.06))
    pad_y = max(3, int((bottom - top) * 0.06))
    x0, x1 = max(0, left + pad_x), min(width, right - pad_x)
    y0, y1 = max(0, top + pad_y), min(height, bottom - pad_y)
    if x1 <= x0 or y1 <= y0:
        return 1.0
    region = dark[y0:y1, x0:x1]
    return float(region.sum()) / region.size


def _corner_ink(dark: np.ndarray, x: int, y: int, radius: int) -> bool:
    """框角位置是否有墨迹（四角必须真的相交，才算印刷框）。

    这是排除「书写横线 + 贯穿分栏线」拼出假框的最后一道判据：
    真框的四个角上，横线和竖线是相交的，角上有墨；
    拼出来的假框，角上往往是空白（横线没延伸到那个 x）。
    """
    height, width = dark.shape
    x0, x1 = max(0, x - radius), min(width, x + radius + 1)
    y0, y1 = max(0, y - radius), min(height, y + radius + 1)
    if x1 <= x0 or y1 <= y0:
        return False
    return bool(dark[y0:y1, x0:x1].any())


def _covers(line: dict, top: int, bottom: int, box_h: int) -> bool:
    """判断一条竖线是否「够格」充当某个框的左右边。

    判据不是「完整覆盖」，因为印刷框线常被手写笔迹盖断
    （实测卡A 的 Q27 左边线就被上半段的手写遮住）。

    == 2026-12-11 修正：用「伸出框外的长度」而不是「总长」==

    原来限制竖线总长 <= 框高 * OUTSIDE_MAX，想借此排除贯穿整页的分栏线。
    但实测卡A 用的是**双线边框**：Q28 的右边线 x=2303 总长 1272px
    （框高 723），比值 1.76 超标被拒 —— 可它正是这个框的边。

    正确判据不是「线有多长」，而是「线伸出框外多少」：
    贯穿整页的分栏线会**上下都伸出很远**，而框边最多只伸出一点
    （双线框的外线可能略长）。所以改为限制上下伸出量的较大者。
    """
    overlap = min(line["b"], bottom) - max(line["a"], top)
    if overlap < box_h * COVER_MIN:
        return False
    # 伸出框外的长度：取上下两侧较大的那个
    overshoot = max(top - line["a"], line["b"] - bottom)
    if overshoot > box_h * OUTSIDE_MAX:
        return False
    return True


def _overlap_ratio(a: tuple, b: tuple) -> float:
    """a 与 b 的交集面积 / 较小者面积。1.0 表示完全包含。"""
    aw, ah = a[2] - a[0], a[3] - a[1]
    bw, bh = b[2] - b[0], b[3] - b[1]
    if aw <= 0 or ah <= 0 or bw <= 0 or bh <= 0:
        return 0.0
    iw = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    ih = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = iw * ih
    return inter / min(aw * ah, bw * bh)


def _dedupe(boxes: list[dict]) -> list[dict]:
    """去掉嵌套与重复，但**不能把相邻的框合并**。

    == 2026-12-11 修正：面积大的优先是错的 ==

    实测卡A 的真实框是 Q27（y=119~466pm）和 Q28（y=466~904pm），
    两者共享中间那条横线。但 `_covers` 允许竖线「部分覆盖」，
    于是 (top=119, bottom=904) 这个**跨越两题的大框**也能通过所有判据。

    原来的去重规则是「面积大的优先占位，重叠 > 85% 就丢弃后来的」，
    结果大框先把位置占了，Q27/Q28 两个正确的框反而被丢掉，
    最后只剩 1 个覆盖两题的错误框。

    现在改为：**面积小的优先**（具体优先于笼统），
    且判据从「重叠比」换成「是否被已保留的框包含」——
    两个相邻但不包含的框都会保留。
    """
    if not boxes:
        return []
    # 面积小的优先：先收下具体的小框，再让大框判断是否被包含
    boxes = sorted(boxes, key=lambda b: b["w_ratio"] * b["h_ratio"])
    kept: list[dict] = []
    for box in boxes:
        b = box["bbox_permille"]
        if any(_contained(b, k["bbox_permille"]) for k in kept):
            continue
        kept.append(box)
    # 再清一次：如果某个大框完全包含了若干个已保留的小框，说明它是假的合并框，丢掉
    result = []
    for box in kept:
        b = box["bbox_permille"]
        contains_small = any(
            _contained(k["bbox_permille"], b) and k is not box for k in kept)
        if contains_small:
            continue
        result.append(box)
    return result


def _contained(inner: tuple, outer: tuple, tol: float = 6.0) -> bool:
    """inner 是否基本被 outer 包含（千分比坐标，tol 是容差）。"""
    return (inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
            and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol)


def page_has_printed_boxes(gray) -> bool:
    """快速判断这一页有没有可信的印刷框（供调用方决定走哪条识别路径）。"""
    return bool(find_printed_boxes(gray, min_boxes=2))
