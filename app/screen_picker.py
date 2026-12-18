"""在主屏幕显示原尺寸截屏和网阅标记工具。"""

from __future__ import annotations

import ctypes
import math
import os
import threading
import time
from ctypes import wintypes
from uuid import uuid4
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass

import win32api
import win32con as con
import win32gui as gui
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat, ImageWin

from . import rpa


TITLE = "阅卷工坊 · 桌面框选"
MODES = ("answer", "score", "submit")
LABELS = ("答案区", "得分框", "提交框")
TOOLBAR = (*LABELS, "完成", "退出")
HINTS = ("拖动框出学生作答区域", "单击实际输入分数的位置", "单击提交按钮的位置")
# 与 qml/State.qml、Btn.qml 的浅色主题一致：主色靛蓝、完成色青绿、提交色琥珀。
COLORS = [(81, 85, 217), (8, 123, 105), (178, 94, 9)]
SCORE_MODE = MODES.index("score")
CMD_DONE, CMD_EXIT, CMD_UNDO = len(MODES) + 1, len(MODES) + 2, len(MODES) + 3
# 面板配色（浅色主题）。与 QML 共用一套语义色，不跟随深色模式，
# 因为框选浮层直接盖在平台截图上，始终使用亮色卡片才清楚。
CARD_BG = "#ffffff"
INK = "#19243f"
MUTED = "#62708b"
LINE = "#dfe4f0"
ACCENT = "#5155d9"
SOFT = "#edefff"
GOOD = "#087b69"
BAD = "#bd374a"
PRIMARY = "#5559db"
PRIMARY_HOVER = "#4545bd"
PRIMARY_PRESS = "#3b3eaa"
SS = 4  # 工具栏用 4 倍超采样绘制后再缩小，保证圆角与文字平滑
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


class _DrawItem(ctypes.Structure):
    _fields_ = [("CtlType", wintypes.UINT), ("CtlID", wintypes.UINT), ("itemID", wintypes.UINT),
                ("itemAction", wintypes.UINT), ("itemState", wintypes.UINT), ("hwndItem", wintypes.HWND),
                ("hDC", wintypes.HDC), ("rcItem", wintypes.RECT), ("itemData", ctypes.c_size_t)]


class _TrackMouse(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("hwndTrack", wintypes.HWND), ("dwHoverTime", wintypes.DWORD)]


_SUBCLASSPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                   wintypes.LPARAM, ctypes.c_size_t, ctypes.c_size_t)
_comctl32 = ctypes.WinDLL("comctl32")
_comctl32.SetWindowSubclass.argtypes = [wintypes.HWND, _SUBCLASSPROC, ctypes.c_size_t, ctypes.c_size_t]
_comctl32.SetWindowSubclass.restype = wintypes.BOOL
_comctl32.RemoveWindowSubclass.argtypes = [wintypes.HWND, _SUBCLASSPROC, ctypes.c_size_t]
_comctl32.RemoveWindowSubclass.restype = wintypes.BOOL
_comctl32.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_comctl32.DefSubclassProc.restype = ctypes.c_ssize_t
_user32 = ctypes.WinDLL("user32")
_user32.TrackMouseEvent.argtypes = [ctypes.POINTER(_TrackMouse)]
_user32.TrackMouseEvent.restype = wintypes.BOOL


_font_cache: dict[tuple[bool, int], ImageFont.FreeTypeFont] = {}


def _load_font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    """加载微软雅黑 UI；取不到时退回黑体。所有字体对象按大小缓存。"""
    key = (bold, size)
    cached = _font_cache.get(key)
    if cached is not None:
        return cached
    fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    candidates = ([(os.path.join(fonts_dir, "msyhbd.ttc"), 1)] if bold else []) + [
        (os.path.join(fonts_dir, "msyh.ttc"), 1), (os.path.join(fonts_dir, "simhei.ttf"), 0)]
    for path, index in candidates:
        try:
            font = ImageFont.truetype(path, size, index=index)
            _font_cache[key] = font
            return font
        except OSError:
            continue
    font = ImageFont.load_default(size)
    _font_cache[key] = font
    return font


def _operator_window(marker: str, *, foreground_only: bool = True) -> int:
    hwnd = rpa.marked_window(marker, foreground_only=foreground_only)
    if not hwnd:
        raise rpa.StopGrading("请在阅卷工坊的「区域选择」中点击框选按钮")
    return hwnd


def _target_at(marks: rpa.Marks, screen: tuple[int, int], excluded: int) -> rpa.Window:
    x = int((marks.answer.x + marks.answer.w / 2) * screen[0])
    y = int((marks.answer.y + marks.answer.h / 2) * screen[1])
    hit = gui.WindowFromPoint((x, y))
    hwnd = gui.GetAncestor(hit, 2) if hit else 0
    if not hwnd or hwnd == excluded or gui.GetClassName(hwnd) in SHELL_CLASSES:
        raise rpa.StopGrading("答案区没有对准网阅窗口，请先打开答卷页并将它放在主屏幕")
    window = rpa.window_for_handle(hwnd)
    if window.screen != screen:
        raise rpa.StopGrading("屏幕尺寸已变化，请重新框选")
    _validate_positions(window, marks)
    return window


def _validate_positions(window: rpa.Window, marks: rpa.Marks) -> None:
    for position in (marks.answer, *marks.score_points, marks.score, marks.submit):
        if isinstance(position, rpa.Box):
            window.ensure_box(position)
        elif position is not None:
            window.ensure_point(position, clickable=False)


@dataclass(frozen=True)
class Adjustment:
    key: str
    slot: int | None
    shape: rpa.Point | rpa.Box
    edge_x: int = 0
    edge_y: int = 0


def _mix(a: str, b: str, t: float) -> str:
    """在 sRGB 两色之间线性插值。"""
    ar, ag, ab = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
    br, bg, bb = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
    return "#%02x%02x%02x" % (round(ar + (br - ar) * t), round(ag + (bg - ag) * t), round(ab + (bb - ab) * t))


def _button_colors(kind: str, state: str) -> tuple[str, str, str]:
    """与 qml/Btn.qml 对应的填充、描边、文字色。"""
    if kind == "primary":
        if state == "pressed":
            return PRIMARY_PRESS, PRIMARY_PRESS, "#ffffff"
        if state == "hover":
            return PRIMARY_HOVER, PRIMARY_HOVER, "#ffffff"
        return PRIMARY, PRIMARY_HOVER, "#ffffff"
    if kind == "soft":
        fill = "#dde0ff" if state == "hover" else SOFT
        return fill, "#8f93e8", ACCENT
    fill = "#f7f8fc" if state == "hover" else CARD_BG
    border = "#9da6c2" if state == "hover" else LINE
    return fill, border, ACCENT if state == "hover" else INK


class Picker:
    """全屏截图上叠加自定义绘制的「阅卷工坊」风格框选面板。"""

    def __init__(self, image: Image.Image, material: bool = False, part_count: int = 0,
                 buttons: bool = False, *, initial: rpa.Marks | None = None,
                 target: rpa.Window | None = None) -> None:
        self.material = material
        self.target = target
        self.button_output = buttons
        self.score_label = "打分按钮区" if buttons else "得分框"
        self.labels = (LABELS[0], self.score_label, LABELS[2])
        self.part_count = part_count
        self.score_points = list(initial.score_points) if initial else []
        self.width, self.height = image.size
        self._base = image.convert("RGBA")
        self.dib = ImageWin.Dib(image.convert("RGB"))
        self.hwnd = 0
        self.controls: dict[int, int] = {}
        self._control_ids: dict[int, int] = {}
        self._specs: list[tuple[int, str, str, bool]] = []
        self._sizes: dict[int, tuple[int, int]] = {}
        self._instance = 0
        self._card = (0, 0, 0, 0)
        self._hint_row = (0, 0, 0, 0, 0, 0, 0, False)
        self._hint_text = ""
        self._error = ""
        self._hover = 0
        self._pressed = 0
        self._font_px = 14
        self._hint_px = 12
        self._patch_cache: dict[tuple, Image.Image] = {}
        self._subclass = _SUBCLASSPROC(self._subclass_message)
        self._hand_cursor = gui.LoadCursor(0, con.IDC_HAND)
        self._arrow_cursor = gui.LoadCursor(0, con.IDC_ARROW)
        self._cross_cursor = gui.LoadCursor(0, con.IDC_CROSS)
        self.mode = 0
        self.marks: dict[str, rpa.Box | rpa.Point] = {}
        if initial:
            self.marks.update((key, getattr(initial, key)) for key in MODES if getattr(initial, key) is not None)
        self.adjustment: Adjustment | None = None
        self.start: tuple[int, int] | None = None
        self.end: tuple[int, int] | None = None
        self.result: rpa.Marks | None = None
        # 与 QML 一致：大屏等比例放大，但不过度放大，避免面板占满画面。
        self.scale = max(1.0, min(1.3, self.width / 1750))
        self.font = None

    # ------------------------------------------------------------------ 窗口生命周期

    def run(self, cancel: threading.Event) -> rpa.Marks | None:
        cls = gui.WNDCLASS()
        cls.hInstance = win32api.GetModuleHandle(None)
        cls.lpszClassName = "GraderPicker" + uuid4().hex
        cls.hCursor = self._cross_cursor
        cls.lpfnWndProc = self.message
        atom = gui.RegisterClass(cls)
        try:
            self.hwnd = gui.CreateWindowEx(
                con.WS_EX_TOPMOST | con.WS_EX_APPWINDOW, atom, TITLE,
                con.WS_POPUP | con.WS_CLIPCHILDREN,
                0, 0, self.width, self.height, 0, 0, cls.hInstance, None)
            self._toolbar(cls.hInstance)
            gui.ShowWindow(self.hwnd, con.SW_SHOW)
            gui.UpdateWindow(self.hwnd)
            try:
                gui.SetForegroundWindow(self.hwnd)
            except gui.error:
                pass
            while gui.IsWindow(self.hwnd):
                if cancel.is_set():
                    gui.DestroyWindow(self.hwnd)
                    break
                available, message = gui.PeekMessage(None, 0, 0, con.PM_REMOVE)
                if not available:
                    time.sleep(0.012)
                    continue
                receiver, code, key, *_ = message
                escape = (code == con.WM_KEYDOWN and key == con.VK_ESCAPE
                          and (receiver == self.hwnd or gui.IsChild(self.hwnd, receiver)))
                if escape or code == con.WM_QUIT:
                    gui.DestroyWindow(self.hwnd)
                else:
                    gui.TranslateMessage(message)
                    gui.DispatchMessage(message)
            return self.result
        finally:
            if self.hwnd and gui.IsWindow(self.hwnd):
                gui.DestroyWindow(self.hwnd)
            for control in list(self.controls.values()):
                if gui.IsWindow(control):
                    _comctl32.RemoveWindowSubclass(control, self._subclass, 1)
            self.controls.clear()
            self._control_ids.clear()
            if self.font:
                gui.DeleteObject(self.font)
            gui.UnregisterClass(cls.lpszClassName, cls.hInstance)

    def _toolbar(self, instance: int) -> None:
        self._instance = instance
        font = gui.LOGFONT()
        font.lfFaceName = "Microsoft YaHei UI"
        font.lfHeight = -round(14 * self.scale)
        font.lfQuality = con.CLEARTYPE_QUALITY
        self.font = gui.CreateFontIndirect(font)
        self._refresh()

    def _window_origin(self) -> tuple[int, int]:
        """覆盖窗口自身的左上角在系统坐标里的位置。"""
        try:
            left, top, _, _ = gui.GetWindowRect(self.hwnd)
            return left, top
        except Exception:
            return 0, 0

    def _current_monitor(self) -> tuple[int, int, int]:
        """返回鼠标所在显示器的 (left, top, width)。

        多显示器且缩放不同时，工具栏必须落在用户正在看的那块屏幕上，
        否则会跑到另一块屏去（实测会导致「完成」按钮完全看不到）。
        取不到时退回整个虚拟屏幕，行为与旧版一致。
        """
        try:
            point = gui.GetCursorPos()
            handle = win32api.MonitorFromPoint(point, con.MONITOR_DEFAULTTONEAREST)
            info = win32api.GetMonitorInfo(handle)
            left, top, right, _ = info["Monitor"]
            return left, top, right - left
        except Exception:
            return 0, 0, self.width

    # ------------------------------------------------------------------ 面板状态与布局

    def _specs_for_state(self) -> list[tuple[int, str, str, bool]]:
        """返回 [(命令号, 文案, 样式, 是否可带完成勾选标记)]。"""
        if self.material:
            return [(1, "使用选区", "primary", False), (CMD_EXIT, "退出", "normal", False)]
        specs: list[tuple[int, str, str, bool]] = []
        for i, label in enumerate(self.labels):
            text = label
            if i == SCORE_MODE and self.part_count:
                text = f"{self.score_label} {len(self.score_points)}/{self.part_count}"
            specs.append((i + 1, text, "soft" if i == self.mode else "normal", True))
        specs.append((CMD_DONE, "完成", "primary", False))
        specs.append((CMD_EXIT, "退出", "normal", False))
        if self.part_count:
            specs.append((CMD_UNDO, "撤销上个标记", "normal", False))
        return specs

    def _hint_for_state(self) -> tuple[str, bool]:
        if self._error:
            return self._error, True
        if self.material:
            return "框住题目或参考答案，再点「使用选区」", False
        if self.target:
            return "框内拖动 · 边角缩放 · 十字微调 · 完成保存", False
        hint = "拖框圈住同一题的所有分值按钮" if self.button_output and self.mode == SCORE_MODE else HINTS[self.mode]
        text = f"当前：{self.labels[self.mode]} · {hint} · Esc 退出"
        if self.part_count:
            count = len(self.score_points)
            if self.mode == SCORE_MODE:
                verb = "框选" if self.button_output else "点击"
                if count < self.part_count:
                    text = f"{self.score_label} {count}/{self.part_count} · 请{verb}第 {count + 1} 小题的{self.score_label} · Esc 退出"
                else:
                    text = f"{self.score_label} {count}/{self.part_count} · 小题已标齐，可标记提交框或点「完成」"
        return text, False

    def _marked_commands(self) -> set[int]:
        out: set[int] = set()
        for i, key in enumerate(MODES):
            if key in self.marks or (key == "score" and self.score_points):
                out.add(i + 1)
        return out

    def _hint(self, error: str = "") -> None:
        self._error = error
        self._refresh()

    def _refresh(self) -> None:
        """根据当前状态重排按钮、重绘卡片底图。只在状态变化时调用。"""
        self._specs = self._specs_for_state()
        s = self.scale
        pad = round(12 * s)
        gap = round(6 * s)
        btn_h = round(34 * s)
        self._font_px = max(11, round(14 * s))
        self._hint_px = max(10, round(12 * s))
        widths: dict[int, int] = {}
        for cmd, text, kind, can_mark in self._specs:
            bold = kind in ("primary", "soft")
            text_w = _load_font(bold, self._font_px).getlength(text)
            extra = round(15 * s) if can_mark else 0
            pad_x = round(15 * s) if kind == "primary" else round(12 * s)
            min_w = round(66 * s) if kind == "primary" else round(58 * s)
            widths[cmd] = max(min_w, round(text_w) + 2 * pad_x + extra)
        self._sizes = {cmd: (widths[cmd], btn_h) for cmd, _, _, _ in self._specs}
        total = sum(widths.values()) + gap * (len(self._specs) - 1)
        hint_text, is_error = self._hint_for_state()
        self._hint_text = hint_text
        hint_w = _load_font(False, self._hint_px).getlength(hint_text)
        dot = round(8 * s)
        dot_gap = round(7 * s)
        card_w = max(total + 2 * pad, round(hint_w) + 2 * pad + dot + dot_gap, round(360 * s))
        hint_h = round(self._hint_px * 1.6)
        card_h = pad + btn_h + round(7 * s) + hint_h + pad
        monitor_left, monitor_top, monitor_w = self._current_monitor()
        win_left, win_top = self._window_origin()
        left = (monitor_left - win_left) + max(0, (monitor_w - card_w) // 2)
        top = (monitor_top - win_top) + round(12 * s)
        self._card = (left, top, left + card_w, top + card_h)
        self._hint_row = (left + pad, top + pad + btn_h + round(7 * s), card_w, hint_h,
                          dot, dot_gap, self._hint_px, is_error)

        x = left + pad + (card_w - 2 * pad - total) // 2
        for cmd, text, kind, can_mark in self._specs:
            w, h = self._sizes[cmd]
            control = self.controls.get(cmd)
            if not control:
                control = gui.CreateWindow(
                    "BUTTON", text, con.WS_CHILD | con.WS_VISIBLE | con.WS_TABSTOP | con.BS_OWNERDRAW,
                    x, top + pad, w, h, self.hwnd, cmd, self._instance, None)
                self.controls[cmd] = control
                self._control_ids[control] = cmd
                _comctl32.SetWindowSubclass(control, self._subclass, 1, 0)
            else:
                gui.SetWindowText(control, text)
                gui.MoveWindow(control, x, top + pad, w, h, True)
                gui.InvalidateRect(control, None, True)
            x += w + gap
        self._hover = 0
        self._pressed = 0
        self._compose()
        gui.InvalidateRect(self.hwnd, None, True)

    def _compose(self) -> None:
        """把截图与白色圆角面板合成底图；按钮本身由 WM_DRAWITEM 自绘。"""
        base = self._base.copy()
        left, top, right, bottom = self._card
        s = self.scale
        W, H = base.size
        radius = round(14 * s)
        # 轻柔投影：与 QML 卡片浮在浅色背景上的层次一致。
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            (left, top + round(3 * s), right, bottom + round(3 * s)), radius=radius, fill=95)
        mask = mask.filter(ImageFilter.GaussianBlur(round(8 * s)))
        shadow = Image.new("RGBA", (W, H), (25, 36, 63, 0))
        shadow.putalpha(mask)
        base.alpha_composite(shadow)
        # 卡片：4 倍超采样后缩小，得到平滑圆角。
        cw, ch = right - left, bottom - top
        k = SS
        card = Image.new("RGBA", (cw * k, ch * k), (0, 0, 0, 0))
        ImageDraw.Draw(card).rounded_rectangle(
            (0, 0, cw * k - 1, ch * k - 1), radius=radius * k,
            fill=CARD_BG, outline=LINE, width=max(1, round(k)))
        card = card.resize((cw, ch), Image.LANCZOS)
        base.alpha_composite(card, (left, top))
        # 提示行：左侧小圆点 + 次级文字；出错时整行变红。
        draw = ImageDraw.Draw(base)
        hx, hy, _, hint_h, dot, dot_gap, px, is_error = self._hint_row
        cy = hy + hint_h / 2
        color = BAD if is_error else MUTED
        draw.ellipse((hx, cy - dot / 2, hx + dot, cy + dot / 2), fill=(BAD if is_error else ACCENT))
        draw.text((hx + dot + dot_gap, cy), self._hint_text, font=_load_font(False, px),
                  fill=color, anchor="lm")
        self.dib = ImageWin.Dib(base.convert("RGB"))

    # ------------------------------------------------------------------ 自绘按钮

    def _patch_button(self, text: str, kind: str, marked: bool, state: str, w: int, h: int,
                      focus: bool, can_mark: bool) -> Image.Image:
        key = (text, kind, marked, state, w, h, focus, can_mark)
        cached = self._patch_cache.get(key)
        if cached is not None:
            return cached
        s = self.scale
        k = SS
        img = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        fill, border, ink = _button_colors(kind, state)
        radius = round(10 * s)
        d.rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=radius * k, fill=fill,
                            outline=border, width=max(1, round(k)))
        font = _load_font(kind in ("primary", "soft"), max(10, round(self._font_px * k)))
        badge = round(15 * s) if can_mark else 0
        d.text(((w - badge) * k / 2, h * k / 2), text, font=font, fill=ink, anchor="mm")
        if can_mark and marked:
            r = 6.0 * s * k
            bx, by = (w - badge / 2 - 1) * k, h * k / 2
            d.ellipse((bx - r, by - r, bx + r, by + r), fill=GOOD if state != "disabled" else _mix(GOOD, "#ffffff", .52))
            d.line([(bx - 2.7 * s * k, by + 0.1 * s * k), (bx - 0.7 * s * k, by + 2.1 * s * k),
                    (bx + 3.0 * s * k, by - 2.2 * s * k)], fill="#ffffff",
                   width=max(1, round(1.8 * s * k)), joint="curve")
        if focus:
            d.rounded_rectangle((k, k, w * k - 1 - k, h * k - 1 - k), radius=max(1, radius - 1) * k,
                                outline=ACCENT, width=max(1, round(2 * s * k)))
        img = img.resize((w, h), Image.LANCZOS)
        out = Image.new("RGB", (w, h), CARD_BG)
        out.paste(img, (0, 0), img)
        self._patch_cache[key] = out
        return out

    def _draw_item(self, lparam: int) -> int:
        dis = _DrawItem.from_address(lparam)
        cmd = int(dis.CtlID)
        spec = next((item for item in self._specs if item[0] == cmd), None)
        if spec is None:
            return 0
        _, text, kind, can_mark = spec
        w, h = self._sizes[cmd]
        state = "normal"
        if dis.itemState & con.ODS_DISABLED:
            state = "disabled"
        elif self._pressed == cmd or dis.itemState & con.ODS_SELECTED:
            state = "pressed"
        elif self._hover == cmd:
            state = "hover"
        focus = bool(dis.itemState & con.ODS_FOCUS)
        marked = cmd in self._marked_commands() if can_mark else False
        patch = self._patch_button(text, kind, marked, state, w, h, focus, can_mark)
        ImageWin.Dib(patch).draw(int(dis.hDC), (0, 0, w, h))
        return 1

    def _subclass_message(self, hwnd, msg, wparam, lparam, uid, ref):
        cmd = self._control_ids.get(hwnd, 0)
        if msg == con.WM_MOUSEMOVE:
            if self._hover != cmd:
                self._hover = cmd
                gui.InvalidateRect(hwnd, None, True)
            track = _TrackMouse()
            track.cbSize = ctypes.sizeof(_TrackMouse)
            track.dwFlags = 0x00000002  # TME_LEAVE
            track.hwndTrack = hwnd
            track.dwHoverTime = 0
            _user32.TrackMouseEvent(ctypes.byref(track))
            return _comctl32.DefSubclassProc(hwnd, msg, wparam, lparam)
        if msg == con.WM_MOUSELEAVE:
            if self._hover == cmd:
                self._hover = 0
                gui.InvalidateRect(hwnd, None, True)
        elif msg == con.WM_LBUTTONDOWN:
            self._pressed = cmd
            gui.InvalidateRect(hwnd, None, True)
        elif msg == con.WM_LBUTTONUP:
            if self._pressed == cmd:
                self._pressed = 0
                gui.InvalidateRect(hwnd, None, True)
        elif msg == con.WM_CAPTURECHANGED:
            if self._pressed == cmd:
                self._pressed = 0
                gui.InvalidateRect(hwnd, None, True)
        elif msg == con.WM_SETCURSOR:
            if win32api.LOWORD(lparam) == con.HTCLIENT:
                gui.SetCursor(self._hand_cursor)
                return 1
        elif msg == con.WM_ERASEBKGND:
            return 1
        return _comctl32.DefSubclassProc(hwnd, msg, wparam, lparam)

    # ------------------------------------------------------------------ 交互逻辑

    def _position(self, lparam: int) -> tuple[int, int]:
        x = win32api.LOWORD(lparam)
        y = win32api.HIWORD(lparam)
        x = x - 65536 if x >= 32768 else x
        y = y - 65536 if y >= 32768 else y
        return max(0, min(x, self.width - 1)), max(0, min(y, self.height - 1))

    def _box(self, first: tuple[int, int], second: tuple[int, int]) -> rpa.Box:
        x, y = first
        ex, ey = second
        return rpa.Box(x=min(x, ex) / self.width, y=min(y, ey) / self.height,
                       w=abs(ex - x) / self.width, h=abs(ey - y) / self.height)

    def _in_card(self, x: int, y: int) -> bool:
        left, top, right, bottom = self._card
        return left <= x < right and top <= y < bottom

    def _finish(self) -> bool:
        if "answer" not in self.marks:
            self._hint("请先选择答案区，然后点「完成」")
            return False
        try:
            if len(self.score_points) != self.part_count or (
                    self.button_output and not self.part_count and "score" not in self.marks):
                self.mode = SCORE_MODE
                self._hint(f"请标齐{self.score_label}后再完成")
                return False
            result = rpa.Marks(**self.marks, score_points=self.score_points)
            if self.target:
                self.target.ensure_available()
                _validate_positions(self.target, result)
            self.result = result
        except rpa.StopGrading as exc:
            self._hint(str(exc))
            return False
        except ValueError as exc:
            self._hint(exc.errors()[0]["msg"].removeprefix("Value error, "))
            return False
        gui.DestroyWindow(self.hwnd)
        return True

    def _command(self, command: int) -> None:
        if command == CMD_EXIT:
            gui.DestroyWindow(self.hwnd)
            return
        if self.material:
            if command == 1:
                if "answer" not in self.marks:
                    self._hint("请先拖动鼠标框出题目或答案")
                else:
                    self._finish()
            return
        if command == CMD_DONE:
            self._finish()
            return
        if command == CMD_UNDO:
            if self.part_count:
                if self.score_points:
                    self.score_points.pop()
                self.mode = SCORE_MODE
                self._hint()
            return
        if 1 <= command <= len(MODES):
            self.mode = command - 1
            self._hint()
            return
        gui.DestroyWindow(self.hwnd)

    # ------------------------------------------------------------------ 画面与鼠标

    def _answer_box(self, dc, rect: tuple[int, int, int, int]) -> None:
        left, top, right, bottom = rect
        width, height = right - left, bottom - top
        color = win32api.RGB(*COLORS[0])
        with ExitStack() as stack:
            stack.callback(gui.RestoreDC, dc, gui.SaveDC(dc))
            source = gui.CreateCompatibleDC(dc)
            stack.callback(gui.DeleteDC, source)
            pixel = gui.CreateCompatibleBitmap(dc, 1, 1)
            stack.callback(gui.DeleteObject, pixel)
            stack.callback(gui.SelectObject, source, gui.SelectObject(source, pixel))
            gui.SetPixel(source, 0, 0, color)
            # Only blend a flat color onto the existing screen pixels.
            gui.AlphaBlend(dc, left, top, width, height, source, 0, 0, 1, 1, (0, 0, 36, 0))
            corners = gui.CreatePen(con.PS_SOLID, 2, color)
            stack.callback(gui.DeleteObject, corners)
            stack.callback(gui.SelectObject, dc, gui.SelectObject(dc, corners))
            gui.SetBkMode(dc, con.TRANSPARENT)
            gui.Rectangle(dc, *rect)
            # 与 QML 卡片一致的细描边 + 四角强调角标（原来的虚线框偏系统默认风格）。
            arm = min(round(16 * self.scale), width // 2, height // 2)
            thick = gui.CreatePen(con.PS_SOLID, 3, color)
            stack.callback(gui.DeleteObject, thick)
            gui.SelectObject(dc, thick)
            for x, dx in ((left, arm), (right - 1, -arm)):
                for y, dy in ((top, arm), (bottom - 1, -arm)):
                    gui.Polyline(dc, [(x + dx, y), (x, y), (x, y + dy)])
            text = "题目材料" if self.material else "作答区域"
            px = max(10, round(12 * self.scale))
            font = _load_font(True, px)
            tw = round(font.getlength(text)) + round(16 * self.scale)
            th = round(px * 1.65)
            x = min(max(0, left), max(0, self.width - tw))
            y = top - th - round(3 * self.scale)
            if y < 0:
                y = top + round(3 * self.scale)
            # 4 倍超采样圆角标签，再与截图底图合成，避免锯齿边。
            k = SS
            tag = Image.new("RGBA", (tw * k, th * k), (0, 0, 0, 0))
            td = ImageDraw.Draw(tag)
            td.rounded_rectangle((0, 0, tw * k - 1, th * k - 1), radius=round(6 * self.scale) * k,
                                 fill=ACCENT + "f2")
            td.text((tw * k / 2, th * k / 2), text, font=_load_font(True, px * k),
                    fill="#ffffff", anchor="mm")
            tag = tag.resize((tw, th), Image.LANCZOS)
            under = self._base.crop((x, y, x + tw, y + th)).convert("RGBA")
            under.alpha_composite(tag)
            ImageWin.Dib(under.convert("RGB")).draw(dc, (x, y, x + tw, y + th), (0, 0, tw, th))

    def _shape(self, dc, index: int, shape: rpa.Point | rpa.Box) -> None:
        x, y = round(shape.x * self.width), round(shape.y * self.height)
        if isinstance(shape, rpa.Box) and index == 0:
            self._answer_box(dc, (x, y, x + round(shape.w * self.width), y + round(shape.h * self.height)))
            return
        pen = gui.CreatePen(con.PS_SOLID, 3, win32api.RGB(*COLORS[index]))
        old_pen = gui.SelectObject(dc, pen)
        try:
            if isinstance(shape, rpa.Box):
                rect = (x, y, x + round(shape.w * self.width), y + round(shape.h * self.height))
                gui.Rectangle(dc, *rect)
            else:
                for dx, dy in ((12, 0), (0, 12)):
                    gui.MoveToEx(dc, x - dx, y - dy)
                    gui.LineTo(dc, x + dx, y + dy)
        finally:
            gui.SelectObject(dc, old_pen)
            gui.DeleteObject(pen)

    def _mark_at(self, x: int, y: int) -> Adjustment | None:
        marks = [Adjustment("score", i, shape) for i, shape in enumerate(self.score_points)]
        marks += [Adjustment(key, None, shape) for key, shape in reversed(self.marks.items())]
        radius = round(9 * self.scale)
        for mark in marks:
            shape = mark.shape
            left, top = round(shape.x * self.width), round(shape.y * self.height)
            if isinstance(shape, rpa.Box):
                right = round((shape.x + shape.w) * self.width)
                bottom = round((shape.y + shape.h) * self.height)
                if left - radius <= x <= right + radius and top - radius <= y <= bottom + radius:
                    edge_x = -1 if abs(x - left) <= radius else 1 if abs(x - right) <= radius else 0
                    edge_y = -1 if abs(y - top) <= radius else 1 if abs(y - bottom) <= radius else 0
                    return Adjustment(mark.key, mark.slot, shape, edge_x, edge_y)
            elif abs(x - left) <= radius and abs(y - top) <= radius:
                return mark
        return None

    def _adjusted(self, mark: Adjustment, end: tuple[int, int]) -> rpa.Box | rpa.Point:
        dx, dy = end[0] - self.start[0], end[1] - self.start[1]
        shape = mark.shape
        if dx == dy == 0:
            return shape
        left, top = round(shape.x * self.width), round(shape.y * self.height)
        if not isinstance(shape, rpa.Box):
            return rpa.Point(x=max(0, min(left + dx, self.width - 1)) / self.width,
                             y=max(0, min(top + dy, self.height - 1)) / self.height)
        right = round((shape.x + shape.w) * self.width)
        bottom = round((shape.y + shape.h) * self.height)
        if mark.edge_x or mark.edge_y:
            minimum_width = math.ceil(.004 * self.width)
            minimum_height = math.ceil(.004 * self.height)
            if mark.edge_x < 0:
                left = max(0, min(right - minimum_width, left + dx))
            elif mark.edge_x > 0:
                right = min(self.width, max(left + minimum_width, right + dx))
            if mark.edge_y < 0:
                top = max(0, min(bottom - minimum_height, top + dy))
            elif mark.edge_y > 0:
                bottom = min(self.height, max(top + minimum_height, bottom + dy))
        else:
            dx = max(-left, min(dx, self.width - right))
            dy = max(-top, min(dy, self.height - bottom))
            left, top, right, bottom = left + dx, top + dy, right + dx, bottom + dy
        return self._box((left, top), (right, bottom))

    def _paint(self, hwnd: int) -> None:
        dc, paint = gui.BeginPaint(hwnd)
        try:
            self.dib.expose(ImageWin.HDC(dc))
            brush = gui.SelectObject(dc, gui.GetStockObject(con.NULL_BRUSH))
            try:
                marks = self.marks
                points = self.score_points
                if self.adjustment and self.end:
                    mark = self.adjustment
                    adjusted = self._adjusted(mark, self.end)
                    if mark.slot is None:
                        marks = {**marks, mark.key: adjusted}
                    else:
                        points = list(points)
                        points[mark.slot] = adjusted
                for i, key in enumerate(MODES):
                    drawing = self.start is not None and not self.adjustment and i == self.mode
                    if key in marks and not drawing:
                        self._shape(dc, i, marks[key])
                for number, point in enumerate(points, 1):
                    self._shape(dc, SCORE_MODE, point)
                    x, y = round(point.x * self.width), round(point.y * self.height)
                    gui.SetBkColor(dc, win32api.RGB(*COLORS[SCORE_MODE]))
                    gui.SetTextColor(dc, win32api.RGB(255, 255, 255))
                    gui.SetBkMode(dc, con.OPAQUE)
                    gui.DrawText(dc, str(number), -1, (max(0, min(x + 4, self.width - 32)),
                                 max(0, y - 18), self.width, self.height), con.DT_SINGLELINE)
                if self.start and self.end and not self.adjustment:
                    try:
                        box = self._box(self.start, self.end)
                    except ValueError:
                        return
                    self._shape(dc, self.mode, box)
            finally:
                gui.SelectObject(dc, brush)
        finally:
            gui.EndPaint(hwnd, paint)

    def message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == con.WM_PAINT:
            self._paint(hwnd)
        elif msg == con.WM_ERASEBKGND:
            return 1
        elif msg == con.WM_DRAWITEM:
            return self._draw_item(lparam)
        elif msg == con.WM_COMMAND:
            self._command(win32api.LOWORD(wparam))
        elif msg == con.WM_SETCURSOR:
            if win32api.LOWORD(lparam) == con.HTCLIENT:
                px, py = gui.GetCursorPos()
                ox, oy = self._window_origin()
                gui.SetCursor(self._arrow_cursor if self._in_card(px - ox, py - oy) else self._cross_cursor)
                return 1
            return gui.DefWindowProc(hwnd, msg, wparam, lparam)
        elif msg == con.WM_CLOSE:
            gui.DestroyWindow(hwnd)
        elif msg == con.WM_LBUTTONDOWN:
            x, y = self._position(lparam)
            if self._in_card(x, y):
                return 0
            self.adjustment = self._mark_at(x, y) if self.target else None
            if self.adjustment or self.mode == 0 or (self.mode == SCORE_MODE and self.button_output):
                self.start = self.end = (x, y)
                gui.SetCapture(hwnd)
            else:
                point = rpa.Point(x=x / self.width, y=y / self.height)
                if self.mode == SCORE_MODE and self.part_count:
                    if len(self.score_points) >= self.part_count:
                        self._hint("得分框已齐，点「撤销上个标记」可重新标记")
                        return 0
                    if any(abs(p.x * self.width - x) < 4 and abs(p.y * self.height - y) < 4 for p in self.score_points):
                        self._hint("这个位置已经标记，请点击下一个小题的得分框")
                        return 0
                    self.score_points.append(point)
                else:
                    self.marks[MODES[self.mode]] = point
                self._hint()
        elif msg == con.WM_MOUSEMOVE and self.start is not None:
            self.end = self._position(lparam)
            gui.InvalidateRect(hwnd, None, False)
        elif msg == con.WM_LBUTTONUP and self.start is not None:
            start = self.start
            end = self._position(lparam)
            mark = self.adjustment
            if mark:
                shape = self._adjusted(mark, end)
                if mark.slot is None:
                    self.marks[mark.key] = shape
                else:
                    self.score_points[mark.slot] = shape
            self.start = self.end = self.adjustment = None
            if gui.GetCapture() == hwnd:
                gui.ReleaseCapture()
            if mark:
                self._hint()
                return 0
            try:
                box = self._box(start, end)
                if self.mode == SCORE_MODE and self.part_count:
                    if len(self.score_points) >= self.part_count:
                        self._hint("已标齐，请先撤销上个标记")
                        return 0
                    self.score_points.append(box)
                else:
                    self.marks[MODES[self.mode]] = box
                if self.mode == 0 and (self.part_count or self.button_output):
                    self.mode = SCORE_MODE
                self._hint()
            except ValueError:
                self._hint("拖动区域太小，请重新框选")
        elif msg == con.WM_CAPTURECHANGED:
            self.start = self.end = self.adjustment = None
            gui.InvalidateRect(hwnd, None, False)
        else:
            return gui.DefWindowProc(hwnd, msg, wparam, lparam)
        return 0


@contextmanager
def _hidden_operator(operator: int):
    placement = gui.GetWindowPlacement(operator)
    gui.ShowWindow(operator, con.SW_HIDE)
    try:
        if gui.IsWindowVisible(operator):
            raise rpa.StopGrading("无法收起阅卷工坊窗口")
        # 等桌面合成完成，避免把正在收起的窗口拍进截图。
        ctypes.windll.dwmapi.DwmFlush()
        yield operator
    finally:
        if gui.IsWindow(operator):
            gui.ShowWindow(operator, con.SW_SHOW)
            gui.SetWindowPlacement(operator, placement)
            try:
                gui.SetForegroundWindow(operator)
            except gui.error:
                pass


def pick(marker: str, cancel: threading.Event, material: bool = False, part_count: int = 0,
         buttons: bool = False) -> tuple[rpa.Window | None, Image.Image, rpa.Marks] | None:
    with _hidden_operator(_operator_window(marker)) as operator:
        if cancel.wait(0.2):
            return None
        image = rpa.grab_screen()
        marks = Picker(image, material, part_count, buttons).run(cancel)
        if marks is None:
            return None
        window = None if material else _target_at(marks, image.size, operator)
        return window, image, marks


def _eligible_target(hwnd: int, operator: int) -> bool:
    if (not hwnd or hwnd == operator or not gui.IsWindowVisible(hwnd)
            or gui.IsIconic(hwnd) or gui.GetClassName(hwnd) in SHELL_CLASSES):
        return False
    title = gui.GetWindowText(hwnd)
    rect = gui.GetWindowRect(hwnd)
    return bool(title and "阅卷工坊" not in title and rect[2] - rect[0] >= 300 and rect[3] - rect[1] >= 200)


def _uncover_target(window: rpa.Window, screen: Image.Image, rect: tuple[int, int, int, int],
                    covered: tuple[int, int, int, int]) -> bool:
    frame = rpa.grab_window(window)
    if frame is None:
        return False
    x1, y1, x2, y2 = rect
    left, top, right, bottom = covered
    # Compare an exposed strip before trusting the captured window surface.
    strips = [(x1,y1,x2,top), (x1,bottom,x2,y2), (x1,top,left,bottom), (right,top,x2,bottom)]
    origin_x, origin_y = window.bounds[:2]
    for x0, y0, x_end, y_end in strips:
        if x_end - x0 < 24 or y_end - y0 < 24:
            continue
        hit = gui.WindowFromPoint(((x0+x_end)//2, (y0+y_end)//2))
        if not hit or gui.GetAncestor(hit, con.GA_ROOT) != window.hwnd:
            continue
        sample = screen.crop((x0,y0,x_end,y_end))
        rendered = frame.crop((x0-origin_x,y0-origin_y,x_end-origin_x,y_end-origin_y))
        if rpa.has_content(sample) and max(ImageStat.Stat(ImageChops.difference(sample, rendered)).mean) <= 3:
            screen.paste(frame.crop((x1-origin_x,y1-origin_y,x2-origin_x,y2-origin_y)), (x1,y1))
            return True
    return False


def sample_target(marker: str) -> tuple[rpa.Window, Image.Image, tuple[int, int, int, int]]:
    operator = _operator_window(marker, foreground_only=False)
    hwnd = gui.GetForegroundWindow()
    if not _eligible_target(hwnd, operator):
        hwnd = gui.GetWindow(operator, con.GW_HWNDNEXT)
        while hwnd and not _eligible_target(hwnd, operator):
            hwnd = gui.GetWindow(hwnd, con.GW_HWNDNEXT)
    if not hwnd:
        raise rpa.StopGrading("请先在主屏幕打开网阅答卷窗口")
    window = rpa.window_for_handle(hwnd)
    window.ensure_available()
    screen = rpa.grab_screen()
    if screen.size != window.screen:
        raise rpa.StopGrading("屏幕尺寸已变化，请重试")
    _, _, width, height = gui.GetClientRect(hwnd)
    left, top = gui.ClientToScreen(hwnd, (0, 0))
    right, bottom = gui.ClientToScreen(hwnd, (width, height))
    x1, y1 = max(0, left), max(0, top)
    x2, y2 = min(screen.width, right), min(screen.height, bottom)
    rect = (x1, y1, x2, y2)
    if x2 - x1 < 300 or y2 - y1 < 200:
        raise rpa.StopGrading("请在主屏幕完整显示网阅答卷窗口")
    window.ensure_box(rpa.Box(x=(x1+.5)/screen.width, y=(y1+.5)/screen.height,
                              w=(x2-x1-1)/screen.width, h=(y2-y1-1)/screen.height))
    ox1, oy1, ox2, oy2 = gui.GetWindowRect(operator)
    covered = (max(x1, ox1), max(y1, oy1), min(x2, ox2), min(y2, oy2))
    if covered[0] < covered[2] and covered[1] < covered[3] and not _uncover_target(window, screen, rect, covered):
        # Keep the operator visible. Only send pixels belonging to the grading window.
        frame = rpa.grab_window(window)
        if frame is None:
            raise rpa.StopGrading("无法读取被遮挡的答卷，请将阅卷工坊移到答卷窗口旁再识别")
        wx, wy = window.bounds[:2]
        screen.paste(frame.crop((x1-wx, y1-wy, x2-wx, y2-wy)), (x1, y1))
    window.ensure_available()
    return window, screen, rect


def adjust(marker: str, cancel: threading.Event, window: rpa.Window, marks: rpa.Marks,
           part_count: int, buttons: bool, snapshot: Image.Image | None = None) -> tuple[rpa.Window, Image.Image, rpa.Marks] | None:
    operator = _operator_window(marker, foreground_only=False)
    with _hidden_operator(operator) if snapshot is None else nullcontext():
        if snapshot is None and cancel.wait(0.2):
            return None
        window.ensure_available()
        image = rpa.grab_screen() if snapshot is None else snapshot
        if image.size != window.screen:
            raise rpa.StopGrading("屏幕尺寸已变化，请重新框选")
        edited = Picker(image, part_count=part_count, buttons=buttons, initial=marks, target=window).run(cancel)
        return (window, image, edited) if edited is not None else None
