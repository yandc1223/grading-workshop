"""把 .docx 转成 PDF，供识别流程使用。

为什么需要：
用户手里常是 Word 版试卷/答案，而识别链路只吃 PDF / 图片。
本机没有 Word 也没有 LibreOffice，无法调用现成转换器，
所以这里自己排版：提取 document.xml 的文字段落，用 PyMuPDF 逐页绘制，
再把 docx 内嵌的图片按原顺序附到后面的页面上。

限制（够用即可，不追求打印级还原）：
- 保留段落顺序与换行，不保留字体、字号、缩进、表格网格
- 表格会被摊平成逐行文字
- 图片单独成页、等比缩放，不还原其在文中的位置
偶尔识别模型只需要「读到题干」，这个精度足够。
"""
from __future__ import annotations

import io
import zipfile
from xml.etree import ElementTree as ET

import pymupdf

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CJK_FONT = "china-s"     # PyMuPDF 内置简体中文字体
LATIN_FONT = "helv"

PAGE_W, PAGE_H = 595, 842      # A4 纵向
MARGIN = 46
FONT_SIZE = 9.5
LINE_H = 14
MAX_PAGES = 40


class DocxError(ValueError):
    """docx 无法解析时抛出。"""


def _paragraphs(xml_bytes: bytes) -> list[str]:
    root = ET.fromstring(xml_bytes)
    out = []
    for para in root.iter(W_NS + "p"):
        texts = [t.text or "" for t in para.iter(W_NS + "t")]
        line = "".join(texts).strip()
        if line:
            out.append(line)
    return out


def _wrap(text: str, width_units: int) -> list[str]:
    """按视觉宽度折行：中日韩字符算 2 个单位，其余算 1。"""
    lines, cur, width = [], "", 0
    for ch in text:
        unit = 2 if ord(ch) > 0x2E80 else 1
        if width + unit > width_units:
            lines.append(cur)
            cur, width = ch, unit
        else:
            cur += ch
            width += unit
    if cur:
        lines.append(cur)
    return lines


def _draw_line(page, x: float, y: float, text: str) -> None:
    """优先用中文字体；遇到不支持的字符退回 ASCII。"""
    try:
        page.insert_text((x, y), text, fontname=CJK_FONT, fontsize=FONT_SIZE)
    except Exception:
        safe = "".join(ch if ord(ch) < 128 else "?" for ch in text)
        page.insert_text((x, y), safe, fontname=LATIN_FONT, fontsize=FONT_SIZE)


def docx_to_pdf(data: bytes) -> bytes:
    """把 docx 字节转成 PDF 字节。失败抛 DocxError。"""
    # 先判断是不是旧版 .doc：它开头是 OLE 复合文档魔数 D0 CF 11 E0，
    # 不是 ZIP（PK\x03\x04）。这种情况要给准确提示，不能说「文件损坏」。
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise DocxError(LEGACY_DOC_HINT)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if "word/document.xml" not in z.namelist():
                raise DocxError("这不是有效的 .docx 文件（缺少 document.xml）")
            xml = z.read("word/document.xml")
            media = [n for n in sorted(z.namelist())
                     if n.startswith("word/media/") and n.lower().endswith(
                         (".png", ".jpg", ".jpeg"))]
            images = [z.read(n) for n in media]
    except zipfile.BadZipFile as exc:
        # 走到这里说明不是 .docx 的 ZIP 结构，也不是上面识别出的 .doc。
        # 可能是 .rtf/.wps/.pages，或被改过扩展名的文件。
        raise DocxError(
            "这个文件不是有效的 .docx（它内部不是 ZIP 结构）。"
            "请确认扩展名确实是 .docx；若是 Word 旧版 .doc 或 WPS 格式，"
            "请用 Word 另存为 .docx 或 .pdf 后再上传。"
        ) from exc

    try:
        paras = _paragraphs(xml)
    except ET.ParseError as exc:
        raise DocxError("文档结构异常，无法解析") from exc
    if not paras and not images:
        raise DocxError("文档里没有可提取的文字或图片")

    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    y = MARGIN
    usable = PAGE_W - MARGIN * 2
    width_units = int(usable / (FONT_SIZE * 0.5))

    for para in paras:
        for line in _wrap(para, width_units):
            if y + LINE_H > PAGE_H - MARGIN:
                if doc.page_count >= MAX_PAGES:
                    break
                page = doc.new_page(width=PAGE_W, height=PAGE_H)
                y = MARGIN
            _draw_line(page, MARGIN, y, line)
            y += LINE_H

    # 图片单独成页
    for raw in images:
        if doc.page_count >= MAX_PAGES:
            break
        try:
            probe = pymupdf.open(stream=raw, filetype="png")
        except Exception:
            try:
                probe = pymupdf.open(stream=raw, filetype="jpeg")
            except Exception:
                continue
        rect = probe[0].rect
        probe.close()
        if rect.width <= 0 or rect.height <= 0:
            continue
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        scale = min(usable / rect.width, (PAGE_H - MARGIN * 2) / rect.height)
        w, h = rect.width * scale, rect.height * scale
        x0 = (PAGE_W - w) / 2
        page.insert_image(pymupdf.Rect(x0, MARGIN, x0 + w, MARGIN + h), stream=raw)

    buffer = io.BytesIO()
    doc.save(buffer, garbage=4, deflate=True)
    doc.close()
    return buffer.getvalue()


def is_docx(filename: str) -> bool:
    """是否为可处理的 Word 文件。

    == round53：.doc 与 .docx 必须区分 ==
    # 实测用户上传「…调查卷.doc」时报「文件损坏，无法作为 .docx 读取」，
    # 这句话是误导——文件没坏，是格式不支持：
    #   .docx 是 ZIP 包，可解包读 document.xml
    #   .doc  是 Word 97-2003 二进制格式，根本不是 ZIP，解包必然失败
    # 因此这里只把 .docx 当作可处理，.doc 交给上层给明确提示。
    """
    return (filename or "").lower().endswith(".docx")


def looks_like_legacy_doc(filename: str) -> bool:
    """是否为旧版 .doc（无法直接解析，需用户另存）。"""
    return (filename or "").lower().endswith(".doc")


LEGACY_DOC_HINT = (
    "不支持 .doc 旧版 Word 格式（它和 .docx 是两种完全不同的文件结构）。"
    "请用 Word 打开后「另存为」.docx 或 .pdf，再重新上传。"
)
