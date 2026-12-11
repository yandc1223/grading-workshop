"""桌面模式下随网阅或本地阅卷切换窗口尺寸。"""

from __future__ import annotations

import asyncio
import ctypes
import time
from ctypes import wintypes
from typing import Literal

import win32api
import win32con as con
import win32gui as gui
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .config import COMPACT_VIEWPORT, COMPACT_WINDOW
from .rpa import Box, Point, marked_window
from .window_icon import apply_window_icon

router = APIRouter(prefix="/api/desktop")
WIDE_WINDOW = (1280, 860)
WINDOW_MARKER = r"^阅卷工坊窗口-[0-9a-f]{32}$"


class Viewport(BaseModel):
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    scale: float = Field(ge=0.2, le=10)


class LayoutRequest(BaseModel):
    marker: str = Field(pattern=WINDOW_MARKER)
    view: Literal["compact", "wide", "paper"]
    animate: bool = False
    paper_ratio: float = Field(default=.70, gt=0, le=30)
    viewport: Viewport | None = None


def _bounds(work: tuple[int, int, int, int], origin: tuple[int, int],
            size: tuple[int, int], dpi: int) -> tuple[int, int, int, int]:
    left, top, right, bottom = work
    width = min(right - left, round(size[0] * dpi / 96))
    height = min(bottom - top, round(size[1] * dpi / 96))
    x = max(left, min(origin[0], right - width))
    y = max(top, min(origin[1], bottom - height))
    return x, y, width, height


def _compact_size(outer: tuple[int, int], viewport: Viewport | None, dpi: int) -> tuple[int, int]:
    if viewport is None:
        return tuple(round(size * dpi / 96) for size in COMPACT_WINDOW)
    # CSS pixels describe the layout. Keep the actual Chromium frame and title bar
    # when converting the requested content size back to native screen pixels.
    width, height = COMPACT_VIEWPORT
    return (outer[0] + round((width - viewport.width) * viewport.scale),
            outer[1] + round((height - viewport.height) * viewport.scale))


def resize(marker: str, view: str, animate: bool = False, viewport: Viewport | None = None, paper_ratio: float = .70) -> bool:
    hwnd = marked_window(marker, foreground_only=False)
    if not hwnd or gui.IsIconic(hwnd) or marker not in gui.GetWindowText(hwnd):
        return False
    apply_window_icon(hwnd, marker)
    placement = gui.GetWindowPlacement(hwnd)
    if placement[1] == con.SW_SHOWMAXIMIZED:
        viewport = None  # The reported content was measured before restoring the frame.
        gui.SetWindowPlacement(hwnd, (placement[0], con.SW_SHOWNOACTIVATE, *placement[2:]))
    monitor = win32api.MonitorFromWindow(hwnd, con.MONITOR_DEFAULTTONEAREST)
    work = win32api.GetMonitorInfo(monitor)["Work"]
    rect = gui.GetWindowRect(hwnd)
    left, top, right, bottom = rect
    get_dpi = getattr(ctypes.windll.user32, "GetDpiForWindow", None)
    dpi = get_dpi(wintypes.HWND(hwnd)) if get_dpi else 96
    start = (left, top, right - left, bottom - top)
    if view == "compact":
        size = _compact_size(start[2:], viewport, dpi or 96)
        target = _bounds(work, (left, top), size, 96)
    elif view == "paper":
        scale = (dpi or 96) / 96
        available_h = (work[3] - work[1]) / scale
        height = min(1010, round(available_h * .95))
        width = min(1600, max(1010, round(680 + max(200, height - 205) * paper_ratio)))
        target = _bounds(work, (left, top), (width, height), dpi or 96)
    else:
        target = _bounds(work, (left, top), WIDE_WINDOW, dpi or 96)
    return _apply_bounds(hwnd, marker, start, target, animate)


def _apply_bounds(hwnd, marker, start, target, animate):
    if start == target:
        return True

    flags = con.SWP_NOZORDER | con.SWP_NOACTIVATE
    if not animate:
        gui.SetWindowPos(hwnd, 0, *target, flags)
        return True

    started = time.monotonic()
    last = start
    while True:
        if gui.IsIconic(hwnd) or marker not in gui.GetWindowText(hwnd):
            return False
        progress = min(1.0, (time.monotonic() - started) / 0.2)
        eased = 1 - (1 - progress) ** 3
        bounds = tuple(round(a + (b - a) * eased) for a, b in zip(start, target))
        if bounds != last:
            gui.SetWindowPos(hwnd, 0, *bounds, flags)
            last = bounds
        if progress == 1.0:
            return True
        time.sleep(1 / 60)


@router.post("/layout")
async def desktop_layout(request: Request, payload: LayoutRequest):
    if (not getattr(request.app.state, "desktop_mode", False)
            or not request.client or request.client.host not in {"127.0.0.1", "::1"}):
        raise HTTPException(404)
    try:
        return {"resized": await asyncio.to_thread(resize, payload.marker, payload.view, payload.animate, payload.viewport, payload.paper_ratio)}
    except gui.error as exc:
        raise HTTPException(409, "桌面窗口已变化") from exc


class ResultSpaceRequest(BaseModel):
    marker: str = Field(pattern=WINDOW_MARKER)
    animate: bool = False
    # The HWND heights before and after a change let us honor manual resizing.
    restore: tuple[int, int] | None = None
    monitor_height: int | None = Field(default=None, ge=100, le=16384)
    avoid: list[Box | Point] = Field(default_factory=list, max_length=104)


def _result_bottom(rect, work_bottom, regions, screen, dpi):
    left, _, right, bottom = rect
    width, height = screen
    margin = round(12 * dpi / 96)
    edge = min(work_bottom, bottom + round(238 * dpi / 96))
    for region in regions:
        left_mark = region.x * width
        top_mark = region.y * height
        right_mark = (region.x + getattr(region, "w", 0)) * width
        bottom_mark = (region.y + getattr(region, "h", 0)) * height
        if right_mark + margin > left and left_mark - margin < right and bottom_mark + margin > bottom:
            edge = min(edge, int(top_mark) - margin)
    return edge if edge - bottom >= round(144 * dpi / 96) else bottom


@router.post("/result-space")
def desktop_result_space(request: Request, payload: ResultSpaceRequest):
    if (not getattr(request.app.state, "desktop_mode", False)
            or not request.client or request.client.host not in {"127.0.0.1", "::1"}):
        raise HTTPException(404)
    try:
        hwnd = marked_window(payload.marker, foreground_only=False)
        if (not hwnd or gui.IsIconic(hwnd) or gui.GetWindowPlacement(hwnd)[1] == con.SW_SHOWMAXIMIZED
                or payload.marker not in gui.GetWindowText(hwnd)):
            return {"heights": None}
        rect = gui.GetWindowRect(hwnd)
        left, top, right, bottom = rect
        current_height = bottom - top
        monitor = win32api.MonitorFromWindow(hwnd, con.MONITOR_DEFAULTTONEAREST)
        _, work_top, _, work_bottom = win32api.GetMonitorInfo(monitor)["Work"]
        if payload.restore is not None:
            previous_height, applied_height = payload.restore
            if applied_height == current_height and 0 < previous_height != current_height:
                height = min(previous_height, work_bottom - work_top)
                y = max(work_top, min(top, work_bottom - height)) if height > current_height else top
                _apply_bounds(hwnd, payload.marker, (left, top, right-left, current_height),
                              (left, y, right-left, height), payload.animate)
            return {"heights": None}

        dpi = ctypes.windll.user32.GetDpiForWindow(wintypes.HWND(hwnd)) or 96
        if payload.monitor_height is not None:
            target_height = min(work_bottom - work_top, round(payload.monitor_height * dpi / 96))
            if payload.avoid:
                screen = (win32api.GetSystemMetrics(78), win32api.GetSystemMetrics(79))  # 虚拟屏幕，与框选坐标一致
                safe_bottom = _result_bottom(rect, work_bottom, payload.avoid, screen, dpi)
                target_height = min(target_height, safe_bottom - top)
            if target_height != current_height:
                y = max(work_top, min(top, work_bottom - target_height))
                _apply_bounds(hwnd, payload.marker, (left, top, right-left, current_height),
                              (left, y, right-left, target_height), payload.animate)
                return {"heights": [current_height, gui.GetWindowRect(hwnd)[3] - gui.GetWindowRect(hwnd)[1]]}
        else:
            screen = (win32api.GetSystemMetrics(78), win32api.GetSystemMetrics(79))  # 虚拟屏幕，与框选坐标一致
            target_height = _result_bottom(rect, work_bottom, payload.avoid, screen, dpi) - top
        if target_height == current_height:
            return {"heights": None}
        _apply_bounds(hwnd, payload.marker, (left, top, right-left, current_height),
                      (left, top, right-left, target_height), payload.animate)
        return {"heights": [current_height, target_height]}
    except gui.error as exc:
        raise HTTPException(409, "桌面窗口已变化") from exc
