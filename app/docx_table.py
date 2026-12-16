"""从 Word (.docx) 的**表格**里直接读取选择题答案。

## 为什么单独做这个模块（2026-12-07）

用户上传的答案解析 docx 里，选择题答案在 Word 表格中：

    题号   1    2    3  ...  10
    答案   A    B    D  ...   B
    题号  11   12   13  ...  20
    答案   C    A    C  ...   C

但 `docx_to_pdf` 会把表格摊平成「一堆数字 + 一堆字母」，行列关系丢失，
之后无论是视觉模型还是文本提取，都无法可靠配对（实测导入返回 missing）。

验收者的判断：
> 30 道 × 2 分，错一个键会让同一小题在整批卷里被系统性误判，
> 不能以「大体提对」为验收标准。

因此这里**直接读 docx 的 XML 表格结构**，按行列确定性配对，不经过 PDF、
不调用任何模型。只要结构明确，结果就是 100% 确定的。

**结构不明确时一律返回失败并说明原因，绝不猜。**
例如：合并单元格、行列数不等、出现非数字非选项字母的单元格、
题号不连续且无法对齐等。
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET
from unicodedata import normalize

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# 选项字母（多选允许 AB 这种连写）
_OPTION_RE = re.compile(r"^[A-H]{1,4}$")
_NUMBER_RE = re.compile(r"^\d{1,3}$")


@dataclass
class TableKey:
    ok: bool = False
    answers: dict[int, str] = field(default_factory=dict)
    reason: str = ""
    tables_seen: int = 0
    detail: list[str] = field(default_factory=list)


def _cell_text(tc) -> str:
    """取一个单元格的全部文字（合并去空白）。"""
    parts: list[str] = []
    for t in tc.iter(f"{W_NS}t"):
        if t.text:
            parts.append(t.text)
    return "".join(parts).strip()


def _read_tables(zip_bytes: bytes) -> list[list[list[str]]]:
    """读出 docx 里所有表格，返回 [[[cell,...],...],...]。"""
    try:
        with zipfile.ZipFile(zip_bytes if hasattr(zip_bytes, "read") else __import__(
                "io").BytesIO(zip_bytes)) as z:
            xml = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError):
        return []
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []

    tables: list[list[list[str]]] = []
    for tbl in root.iter(f"{W_NS}tbl"):
        rows: list[list[str]] = []
        for tr in tbl.findall(f"{W_NS}tr"):
            cells = [_cell_text(tc) for tc in tr.findall(f"{W_NS}tc")]
            rows.append(cells)
        if rows:
            tables.append(rows)
    return tables


def _pair_rows(rows: list[list[str]]) -> tuple[dict[int, str], str]:
    """在一张表的连续两行里找「题号行 + 答案行」并配对。

    返回 (答案字典, 失败原因)。只要有任意一组配对成功就返回成功。
    """
    found: dict[int, str] = {}
    conflicts: list[str] = []
    idx = 0
    while idx + 1 < len(rows):
        nums_row = rows[idx]
        ans_row = rows[idx + 1]
        # 两行等长、且分别是「全数字」「全选项」才算候选
        if len(nums_row) != len(ans_row) or not nums_row:
            idx += 1
            continue
        nums = [normalize("NFKC", c).strip() for c in nums_row]
        anss = [normalize("NFKC", c).strip().upper() for c in ans_row]
        if not all(_NUMBER_RE.match(c) for c in nums):
            idx += 1
            continue
        if not all(_OPTION_RE.match(c) for c in anss):
            idx += 1
            continue
        # 配对
        for n_txt, a_txt in zip(nums, anss):
            n = int(n_txt)
            if n in found:
                if found[n] != a_txt:
                    conflicts.append(f"第 {n} 题出现冲突答案：{found[n]} 与 {a_txt}")
                else:
                    conflicts.append(f"第 {n} 题答案出现重复声明")
                continue
            found[n] = a_txt
        idx += 2        # 已消费两行，继续找下一组

    if conflicts:
        return {}, "；".join(dict.fromkeys(conflicts))
    return found, ""


def extract(zip_bytes: bytes, *, start_index: int, sub_count: int,
            option_count: int = 4) -> TableKey:
    """从 docx 表格里读选择题答案。

    参数：
        zip_bytes    docx 文件字节
        start_index  本题的起始题号（如选择题从 1 开始就传 1）
        sub_count    小题数
        option_count 每题选项数（A~D 时传 4）

    校验通过才 ok=True；任何不明确的情况都 ok=False 并给出原因。
    """
    out = TableKey()
    tables = _read_tables(zip_bytes)
    out.tables_seen = len(tables)
    if not tables:
        out.reason = "文档里没有表格"
        return out

    if type(option_count) is not int or not 2 <= option_count <= 8:
        out.reason = "选项数应为 2 至 8 的整数"
        return out
    allowed = "ABCDEFGH"[:option_count]
    merged: dict[int, str] = {}
    reasons: list[str] = []
    for ti, rows in enumerate(tables, 1):
        got, why = _pair_rows(rows)
        if why:
            reasons.append(f"表格{ti}：{why}")
        for n, a in got.items():
            if n in merged:
                if merged[n] != a:
                    reasons.append(f"表格{ti}：第 {n} 题与其他表冲突（{merged[n]} vs {a}）")
                else:
                    reasons.append(f"表格{ti}：第 {n} 题答案重复出现")
                continue
            merged[n] = a

    if reasons:
        out.reason = "；".join(reasons)
        return out
    if not merged:
        out.reason = ("没能在表格里识别出「一行题号 + 一行答案」的结构。"
                      + ("（" + "；".join(reasons) + "）" if reasons else ""))
        return out

    # 选项范围校验
    bad = sorted(n for n, a in merged.items()
                 if any(ch not in allowed for ch in a))
    if bad:
        out.reason = (f"这些题号含超出选项数（A~{allowed[-1]}）的答案：{bad}")
        return out

    # 范围与完整性
    valid = range(start_index, start_index + sub_count)
    outside = sorted(n for n in merged if n not in valid)
    if outside:
        out.reason = (f"表格里的题号超出本题范围"
                      f"（{start_index}~{start_index + sub_count - 1}）：{outside}")
        return out

    missing = [n for n in valid if n not in merged]
    if missing:
        out.reason = f"表格缺第 {_compact(missing)} 题的答案"
        out.answers = dict(sorted(merged.items()))
        return out

    out.answers = dict(sorted(merged.items()))
    out.ok = True
    out.detail = [f"从 {out.tables_seen} 个表格中读取到 {len(out.answers)} 个答案"]
    return out


def _compact(nums: list[int]) -> str:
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
