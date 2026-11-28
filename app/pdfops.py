"""PDF 相关操作：渲染预览、按归一化区域裁剪答案、把分数与批改痕迹写回 PDF。"""
from __future__ import annotations

import io
from pathlib import Path

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image, ImageOps

RED = (0.85, 0.16, 0.16)
GRAY = (0.35, 0.35, 0.35)


def photos_to_pdf(files, path: Path) -> None:
    """按上传顺序将答题卡照片合成 PDF，每张图片一页。"""
    if not files:
        raise ValueError("没有可导入的照片")
    with fitz.open() as doc:
        for file in files:
            with Image.open(file, formats=["JPEG", "PNG", "WEBP"]) as photo:
                image = ImageOps.exif_transpose(photo)
                image.thumbnail((2800, 2800), Image.Resampling.LANCZOS)
                rgb = Image.new("RGB", image.size, "white")
                rgba = image.convert("RGBA")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
                data = io.BytesIO()
                rgb.save(data, format="JPEG", quality=90)
                width, height = rgb.size
                scale = 595 / min(width, height)
                page = doc.new_page(width=width * scale, height=height * scale)
                page.insert_image(page.rect, stream=data.getvalue())
        doc.save(str(path), deflate=True)


def page_count(path: str | Path) -> int:
    with fitz.open(str(path)) as doc:
        return doc.page_count


def reorder_pages(source: str | Path, target: Path, order: list[int]) -> None:
    with fitz.open(str(source)) as doc:
        doc.select(order)
        doc.save(str(target), deflate=True)


def _rect(page: fitz.Page, x: float, y: float, w: float, h: float) -> fitz.Rect:
    r = page.rect
    return fitz.Rect(
        r.x0 + x * r.width,
        r.y0 + y * r.height,
        r.x0 + (x + w) * r.width,
        r.y0 + (y + h) * r.height,
    )


def render_page_png(path: str | Path, index: int, dpi: int = 110) -> bytes:
    with fitz.open(str(path)) as doc:
        if index < 0 or index >= doc.page_count:
            raise IndexError(index)
        page = doc[index]
        pm = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), alpha=False)
        return pm.tobytes("png")


def crop_region_png(path: str | Path, index: int, region: dict, dpi: int = 200) -> bytes:
    """按归一化区域裁剪答案，直接以目标分辨率渲染，避免先整页再裁的浪费。"""
    with fitz.open(str(path)) as doc:
        if index < 0 or index >= doc.page_count:
            raise IndexError(index)
        page = doc[index]
        clip = _rect(page, region["x"], region["y"], region["w"], region["h"])
        scale = dpi / 72
        pm = page.get_pixmap(clip=clip, matrix=fitz.Matrix(scale, scale), alpha=False)
        if region.get("corners"):
            corners = np.float32(region["corners"]) * (page.rect.width, page.rect.height)
            corners = (corners + (page.rect.x0, page.rect.y0)) * scale - (pm.x, pm.y)
            tl, tr, br, bl = corners
            width = max(2, round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))))
            height = max(2, round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))))
            dest = np.float32([(0, 0), (width - 1, 0), (width - 1, height - 1), (0, height - 1)])
            transform = cv2.getPerspectiveTransform(corners.astype(np.float32), dest)
            im = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3)
            straight = cv2.warpPerspective(im, transform, (width, height), borderValue=(255, 255, 255))
            buffer = io.BytesIO()
            Image.fromarray(straight).save(buffer, format="PNG")
            return buffer.getvalue()
        return pm.tobytes("png")


def split_pages(path: str | Path, out_dir: Path, per_student: int = 1) -> list[list[int]]:
    """把整份 PDF 按「每人几页」拆成学生分组。"""
    n = page_count(path)
    per = max(1, per_student)
    groups: list[list[int]] = []
    for start in range(0, n, per):
        groups.append(list(range(start, min(start + per, n))))
    return groups


def export_annotated(src: str | Path, out: str | Path, marks: list[dict], per_student: int = 1) -> Path:
    """把「学生 + 题目」的得分与批改痕迹叠加到原 PDF 上。

    marks 元素：{student_index, page, region:{x,y,w,h}, score, full_score, comment}
    """
    out = Path(out)
    doc = fitz.open(str(src))
    for m in marks:
        try:
            page_idx = m["student_index"] * max(1, per_student) + int(m.get("page", 0))
            if page_idx >= doc.page_count:
                continue
            page = doc[page_idx]
            r = m.get("region") or {}
            rect = _rect(page, r.get("x", 0.05), r.get("y", 0.05), r.get("w", 0.9), r.get("h", 0.5))

            page.draw_rect(rect, color=RED, width=0.6, dashes="[3 2] 0")

            score = m.get("score", 0)
            if score is None:
                continue
            full = m.get("full_score", 0)
            label = f"{_fmt(score)} / {_fmt(full)}" if full else _fmt(score)
            fs = 13
            ty = rect.y0 - 9
            if ty < 18:
                ty = rect.y0 + 17
            tw = fitz.get_text_length(label, fontname="helv", fontsize=fs)
            page.insert_text((max(rect.x1 - tw, 4), ty), label,
                             fontsize=fs, fontname="helv", color=RED)

            marker = fitz.Point(rect.x0 + 4, ty - 9)
            if score <= 0:
                page.draw_line(marker, marker + (8, 8), color=RED, width=1.4)
                page.draw_line(marker + (0, 8), marker + (8, 0), color=RED, width=1.4)
            elif score >= full:
                _draw_check(page, marker, 6.0)
        except Exception:
            continue
    doc.save(str(out), garbage=3, deflate=True)
    doc.close()
    return out


def _fmt(v: float) -> str:
    v = float(v or 0)
    return str(int(v)) if abs(v - round(v)) < 1e-6 else f"{v:g}"


def _draw_check(page: fitz.Page, p: fitz.Point, size: float = 7.0) -> None:
    a = fitz.Point(p.x, p.y + size * 0.55)
    b = fitz.Point(p.x + size * 0.45, p.y + size)
    c = fitz.Point(p.x + size * 1.25, p.y + size * 0.1)
    page.draw_polyline([a, b, c], color=RED, width=1.4)


def png_size(data: bytes) -> tuple[int, int]:
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        return im.size
