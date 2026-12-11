"""从试卷 PDF 的**文本层**精确提取题干、小题分值与参考答案。

## 为什么要有这个模块（2026-12-07）

用户实测「③ AI生成答案」功能反复出错：
  · 第 28 题没有题干（实为读了答题卡）
  · Q28 分值写成 4/4/8/4，原卷是 4/4/6/6
  · Q26 两套互相冲突的规则被拼在一起
  · Q27 reference 同时保存了错误的「约10%」和原卷答案 13.3%

根因是让视觉模型「看图抄录 + 凭空推导答案」。图片上没有的信息（如表格里
的具体数值）抄不出来，没给的答案只能编。

但实测发现：**这份试卷 PDF 自带完整文本层**——
    第 3 页：26/27/28 题的题干与材料
    第 4 页：第 28 题表格（俄罗斯 49.1 / 38.2% 等真实数值）
    第 5 页：地理试题参考答案（官方的 26/27/28 答案）

也就是说，题干、分值、参考答案**都不需要 AI**，直接提取即可精确得到。
Word 文件也会先经 docx_import 转成由 PyMuPDF 绘制的 PDF，同样带文本层。

本模块只做「精确提取」，不调用任何模型。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import pymupdf


@dataclass
class ExtractedQuestion:
    """从文本层提取到的一道题。"""
    index: int
    stem: str = ""                      # 题干（材料 + 设问 + 表格）
    sub_points: dict[int, float] = field(default_factory=dict)  # 小题号 -> 分值
    full_score: float | None = None     # 题干标注的总分
    reference: str = ""                 # 官方参考答案
    source_pages: list[int] = field(default_factory=list)

    @property
    def sub_count(self) -> int:
        return len(self.sub_points)

    @property
    def points_total(self) -> float:
        return round(sum(self.sub_points.values()), 4)


@dataclass
class ExtractResult:
    ok: bool = False
    reason: str = ""
    questions: dict[int, ExtractedQuestion] = field(default_factory=dict)
    has_text_layer: bool = False
    text_pages: int = 0
    total_pages: int = 0


# 题干里的总分标注，如「（20分）」「(12分)」
_TOTAL_RE = re.compile(r"[（(]\s*(\d{1,3}(?:\.\d+)?)\s*分\s*[）)]")
# 小题标注，如「（1）……（4分）」。注意句子里可能有换行，用小跨度匹配
_SUB_RE = re.compile(
    r"[（(]\s*(\d{1,2})\s*[）)]\s*([^\n（(]{0,200}?)[（(]\s*(\d{1,3}(?:\.\d+)?)\s*分\s*[）)]",
    re.S,
)
# 大题起始，如「28．」「26.」——**必须是行首 + 1~2 位数字 + 题号点**
# 不能用 3 位数字，否则表格里的「49.1」「32.6」会被当成第 49、32 题。
_QSTART_RE = re.compile(r"(?m)^\s*(\d{1,2})\s*[．.]\s*(?![\d])")


def _read_text(path: str) -> tuple[str, int, int]:
    """读整份 PDF 的文本；返回 (全文, 有文本的页数, 总页数)。"""
    parts: list[str] = []
    text_pages = 0
    with pymupdf.open(path) as doc:
        total = doc.page_count
        for i in range(total):
            t = doc[i].get_text()
            if t.strip():
                text_pages += 1
            parts.append(t)
    return "\n".join(parts), text_pages, total


def _split_answer_section(full: str) -> tuple[str, str]:
    """把全文切成「试题部分」与「参考答案部分」。

    参考答案通常以「参考答案」或「地理试题参考答案」开头。
    找不到就认为整份都是试题（没有官方答案）。
    """
    m = re.search(r"(?m)^.*?参考答案.*$", full)
    if not m:
        return full, ""
    idx = m.start()
    return full[:idx], full[idx:]


def _extract_blocks(body: str) -> list[tuple[int, str]]:
    """按「28．」这类大题号切块，返回 [(题号, 该块文本)]。

    == 题号识别必须严格 ==
    # 实测：试卷表格里写着「俄罗斯 49.1 38.2」「白俄罗斯 32.6 25.4」，
    # 若允许 3 位数字或允许数字后紧跟小数，这些会被当成第 49、32 题，
    # 从而把第 28 题的题干腰斩（实测只剩 349 字，设问全丢）。
    # 因此：行首 + 1~2 位数字 + 点 + **点后不能紧跟数字**。
    """
    matches = list(_QSTART_RE.finditer(body))
    if not matches:
        return []
    out: list[tuple[int, str]] = []
    for i, m in enumerate(matches):
        try:
            idx = int(m.group(1))
        except (TypeError, ValueError):
            continue
        # 只认 1..99 的题号
        if not 1 <= idx <= 99:
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        block = body[m.start():end]
        # 空白块或极短块（如只有一个数字）视为噪声，不是题干
        if len(block.strip()) < 12:
            continue
        out.append((idx, block))
    return out


def _clean(text: str) -> str:
    """压掉转换 PDF 产生的大量换行，但保留段落感。"""
    text = text.replace("\r\n", "\n")
    # 「俄罗斯\n49．1\n38．2」这种表格逐格换行，压成一行更好读
    lines = [ln.strip() for ln in text.split("\n")]
    merged: list[str] = []
    for ln in lines:
        if not ln:
            continue
        merged.append(ln)
    return "\n".join(merged).strip()


def extract(path: str) -> ExtractResult:
    """从试卷提取题干、分值与参考答案。"""
    res = ExtractResult()
    try:
        full, text_pages, total = _read_text(path)
    except Exception as exc:
        res.reason = f"无法读取试卷文本：{exc}"
        return res

    res.text_pages = text_pages
    res.total_pages = total
    res.has_text_layer = text_pages > 0

    if not full.strip():
        res.reason = ("这份试卷没有文本层（可能是扫描件），无法精确提取题干与分值。"
                      "请提供可复制文字的 PDF 或 Word 文件；"
                      "若只能提供扫描件，AI 读数会不可靠，需逐项人工核对。")
        return res

    body, answers = _split_answer_section(full)
    blocks = _extract_blocks(body)
    if not blocks:
        res.reason = "没能在试卷里识别出大题号（如「26．」「28．」）"
        return res

    # 参考答案按题号切块
    ans_blocks: dict[int, str] = {}
    if answers:
        for idx, txt in _extract_blocks(answers):
            ans_blocks[idx] = txt

    for idx, raw in blocks:
        stem = _clean(raw)
        q = ExtractedQuestion(index=idx, stem=stem)

        # 总分：取题干里第一个「（N分）」
        m = _TOTAL_RE.search(raw)
        if m:
            try:
                q.full_score = float(m.group(1))
            except ValueError:
                pass

        # 小题分值：逐个小问匹配「（n）……（X分）」
        #
        # == 必须先合并 PDF 换行再匹配 ==
        # 实测第 27 题第（3）问被换行拆成两行：
        #     [8] （3）……试从水循环角
        #     [9] 度分析原因。（6分）
        # 按行匹配会漏掉这一问（实测 Q27 只抓到 1:4、2:3，合计 7 ≠ 13）。
        # 因此把块内换行压平成一个空格再匹配，但保留「（n）」作为分隔依据。
        flat = raw.replace("\r\n", "\n")
        flat = re.sub(r"\n(?=[^\n])", "", flat)   # 去掉换行但保留段落连续
        for sm in _SUB_RE.finditer(flat):
            try:
                num = int(sm.group(1))
                pts = float(sm.group(3))
            except (ValueError, IndexError):
                continue
            if 1 <= num <= 20 and 0 < pts <= 100:
                q.sub_points.setdefault(num, pts)

        if idx in ans_blocks:
            q.reference = _clean(ans_blocks[idx])

        if stem:
            res.questions[idx] = q

    res.ok = bool(res.questions)
    if not res.ok:
        res.reason = "提取到了文本，但没能切出任何一道题"
    return res
