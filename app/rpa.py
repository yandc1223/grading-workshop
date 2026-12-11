"""网阅模式的屏幕取样与受控写分。"""

from __future__ import annotations

import hashlib
import io
import time
import ctypes
import subprocess
from collections.abc import Callable
from contextlib import contextmanager, nullcontext, suppress
from ctypes import wintypes
from dataclasses import dataclass
from decimal import Decimal

from .window_pixels import enable_process_dpi_awareness, window_dpi

enable_process_dpi_awareness()

import pyautogui
import pythoncom
import win32api
import win32clipboard
import win32con
import win32gui
import win32process
from win32com.shell import shell
from PIL import Image, ImageChops, ImageGrab, ImageStat
from pydantic import BaseModel, Field, model_validator
from .config import APP_ROOT, FROZEN

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.08
MAX_W = 1600


class StopGrading(RuntimeError):
    pass


class OperatorBlocked(StopGrading):
    """The operator window is moving or covering a region needed for grading."""


class Point(BaseModel):
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)


class Box(Point):
    w: float = Field(ge=0.004, le=1)
    h: float = Field(ge=0.004, le=1)

    @model_validator(mode="after")
    def inside_screen(self):
        if self.x + self.w > 1.00000001 or self.y + self.h > 1.00000001:
            raise ValueError("框选区域超出屏幕")
        return self

    def overlaps(self, other: Box) -> bool:
        return (self.x < other.x + other.w and other.x < self.x + self.w
                and self.y < other.y + other.h and other.y < self.y + self.h)


class Marks(BaseModel):
    answer: Box
    identity: Box | None = None
    score: Box | Point | None = None
    score_points: list[Box | Point] = Field(default_factory=list, max_length=100)
    submit: Point | None = None

    @model_validator(mode="after")
    def distinct_areas(self):
        if self.identity and self.identity.overlaps(self.answer):
            raise ValueError("换卷标识区与答案区不能重叠")
        if self.score_points and self.score is not None:
            raise ValueError("总分框和小题得分框只能使用一种")
        positions = [p for p in (*self.score_points, self.score, self.submit) if p is not None]
        for i, region in enumerate(positions):
            if isinstance(region, Box):
                others = [self.answer, self.identity, *positions[:i]]
                if any(isinstance(b, Box) and region.overlaps(b) for b in others):
                    raise ValueError("打分按钮区不能与作答、卷号或其他按钮区重叠")
                if self.submit and region.x <= self.submit.x < region.x + region.w and region.y <= self.submit.y < region.y + region.h:
                    raise ValueError("提交按钮不能位于打分按钮区内")
        if len({(p.x, p.y) for p in positions}) != len(positions):
            raise ValueError("各得分框和提交按钮必须标在不同的位置")
        for point in positions:
            if point and any(
                box and box.x <= point.x < box.x + box.w and box.y <= point.y < box.y + box.h
                for box in (self.answer, self.identity)
            ):
                raise ValueError("写分或提交位置不能落在答案区和换卷标识区内")
        return self


@dataclass(frozen=True)
class Window:
    hwnd: int
    title: str
    bounds: tuple[int, int, int, int]
    screen: tuple[int, int]
    owner: tuple[int, int]
    dpi: int = 96

    def ensure_available(self) -> None:
        if (not win32gui.IsWindow(self.hwnd) or not win32gui.IsWindowVisible(self.hwnd)
                or win32gui.IsIconic(self.hwnd)):
            raise StopGrading("网阅窗口已关闭、隐藏或最小化，请恢复窗口后再试")
        if win32process.GetWindowThreadProcessId(self.hwnd) != self.owner:
            raise StopGrading("网阅窗口已更换，请重新框选")
        if (win32gui.GetWindowRect(self.hwnd) != self.bounds or screen_size() != self.screen
                or window_dpi(self.hwnd) != self.dpi):
            raise StopGrading("网阅窗口位置、尺寸或屏幕分辨率已变化，请重新框选")

    def ensure_foreground(self) -> None:
        self.ensure_available()
        if win32gui.GetForegroundWindow() != self.hwnd:
            raise StopGrading("得分框所在窗口未接收输入，请检查网阅窗口和得分框是否可点击")

    def ensure_point(self, point: Point, *, clickable: bool = True) -> None:
        xy = self.coords(point)
        left, top, right, bottom = self.bounds
        if not (left <= xy[0] < right and top <= xy[1] < bottom):
            raise StopGrading("标记位置超出网阅窗口，请重新框选")
        if not clickable:
            return
        hit = win32gui.WindowFromPoint(xy)
        if not hit or win32gui.GetAncestor(hit, 2) != self.hwnd:  # GA_ROOT
            raise StopGrading("得分或提交位置当前无法点击，请露出对应控件后重试")

    def ensure_box(self, box: Box) -> None:
        right = min(0.999999, box.x + box.w - 1 / self.screen[0])
        bottom = min(0.999999, box.y + box.h - 1 / self.screen[1])
        self.ensure_point(box, clickable=False)
        self.ensure_point(Point(x=right, y=bottom), clickable=False)

    def coords(self, point: Point) -> tuple[int, int]:
        return int(point.x * self.screen[0]), int(point.y * self.screen[1])


def marked_window(marker: str, *, foreground_only: bool = True) -> int | None:
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        hwnd = win32gui.GetForegroundWindow()
        if hwnd and marker in win32gui.GetWindowText(hwnd):
            return hwnd
        if not foreground_only:
            matches = []
            def collect(handle, _):
                if (win32gui.IsWindowVisible(handle) and not win32gui.IsIconic(handle)
                        and marker in win32gui.GetWindowText(handle)):
                    matches.append(handle)
            win32gui.EnumWindows(collect, None)
            if len(matches) == 1:
                return matches[0]
        time.sleep(0.025)
    return None


def window_for_handle(hwnd: int) -> Window:
    return Window(hwnd, win32gui.GetWindowText(hwnd), win32gui.GetWindowRect(hwnd),
                  screen_size(), win32process.GetWindowThreadProcessId(hwnd), window_dpi(hwnd))


def operator_window(marker: str) -> Window | None:
    with suppress(win32gui.error):
        hwnd = marked_window(marker, foreground_only=False)
        if hwnd:
            return window_for_handle(hwnd)
    return None


class _GUIThreadInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("active", wintypes.HWND), ("focus", wintypes.HWND), ("capture", wintypes.HWND),
                ("menu_owner", wintypes.HWND), ("move_size", wintypes.HWND),
                ("caret", wintypes.HWND), ("caret_rect", wintypes.RECT)]


def _moving_window(thread: int) -> int | None:
    info = _GUIThreadInfo(size=ctypes.sizeof(_GUIThreadInfo))
    if ctypes.windll.user32.GetGUIThreadInfo(thread, ctypes.byref(info)):
        return info.move_size
    return None


def check_operator(operator: Window | None, target: Window, marks: Marks, *, writing: bool = False):
    if operator is None or operator.hwnd == target.hwnd:
        return None
    hwnd = operator.hwnd
    try:
        if (not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd)
                or win32process.GetWindowThreadProcessId(hwnd) != operator.owner):
            return None
        if _moving_window(operator.owner[0]) == hwnd:
            raise OperatorBlocked("正在移动阅卷工坊，已暂停。松开窗口后自动继续。")
        rect = win32gui.GetWindowRect(hwnd)
        regions = [marks.answer, marks.identity]
        if writing:
            regions.extend([marks.score, *marks.score_points, marks.submit])
        left, top, right, bottom = rect
        for region in regions:
            if region is None:
                continue
            x, y = target.coords(region)
            w = round(region.w * target.screen[0]) if isinstance(region, Box) else 1
            h = round(region.h * target.screen[1]) if isinstance(region, Box) else 1
            if x < right and left < x + w and y < bottom and top < y + h:
                # The operator can be behind the grading window if topmost could not be applied.
                higher = win32gui.GetWindow(target.hwnd, win32con.GW_HWNDPREV)
                while higher:
                    if higher == hwnd:
                        place = "作答区或卷号" if region in (marks.answer, marks.identity) else "得分框或提交按钮"
                        raise OperatorBlocked(f"阅卷工坊盖住了{place}，移开后自动继续。")
                    higher = win32gui.GetWindow(higher, win32con.GW_HWNDPREV)
                break
        return rect
    except win32gui.error:
        return None


@contextmanager
def keep_operator_visible(operator: Window | None, target: Window):
    if operator is None or operator.hwnd == target.hwnd:
        yield
        return

    hwnd = operator.hwnd
    flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
    pinned = False
    try:
        with suppress(win32gui.error, StopGrading):
            operator.ensure_available()
            style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if not style & win32con.WS_EX_TOPMOST:
                win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
                pinned = True
        yield
    finally:
        with suppress(win32gui.error):
            if win32gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd) == operator.owner:
                if win32gui.GetForegroundWindow() == target.hwnd and not win32gui.IsIconic(hwnd):
                    with suppress(win32gui.error):
                        win32gui.SetForegroundWindow(hwnd)
                if pinned:
                    win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)


def screen_origin() -> tuple[int, int]:
    """虚拟屏幕的左上角在系统坐标系里的位置。

    多显示器时副屏可能位于主屏左侧或上方，此时虚拟屏幕起点是负数。
    截图拿到的是「虚拟屏幕的图像」，坐标换算必须加上这个起点。
    """
    return (win32api.GetSystemMetrics(76),      # SM_XVIRTUALSCREEN
            win32api.GetSystemMetrics(77))      # SM_YVIRTUALSCREEN


def screen_size() -> tuple[int, int]:
    """虚拟屏幕（所有显示器合起来）的尺寸。"""
    return (win32api.GetSystemMetrics(78),      # SM_CXVIRTUALSCREEN
            win32api.GetSystemMetrics(79))      # SM_CYVIRTUALSCREEN


def grab_screen() -> Image.Image:
    """截取**整个虚拟屏幕**（所有显示器），而不是只截主屏。

    == 2026-12-07 修复多显示器 + 缩放导致框选错位 ==
    #
    # 旧实现是 pyautogui.screenshot()，它只截**主显示器**。
    # 实测这台机器有两块屏：
    #     主屏 (0,0)-(2560,1440)        2560x1440
    #     副屏 (2560,149)-(6400,2549)   3840x2400（150% 缩放）
    #     虚拟屏幕 6400x2549
    #
    # 窗口一旦位于副屏，截图里根本没有它，而框选坐标又是相对整个虚拟屏幕的，
    # 两者完全对不上 —— 表现为「自动识别区域不准/框到别的地方」。
    #
    # ImageGrab.grab(all_screens=True) 拿到的是完整虚拟屏幕（实测 6400x2549，
    # 耗时约 0.15s），与 GetWindowRect 等 API 使用同一套物理像素坐标系。
    """
    try:
        shot = ImageGrab.grab(all_screens=True)
    except Exception:
        # 极旧环境没有 all_screens 参数，退回主屏（行为与旧版一致）
        return pyautogui.screenshot().convert("RGB")
    return shot.convert("RGB")


def grab_window(window: Window) -> Image.Image | None:
    """Try the native window surface without changing focus or placement."""
    window.ensure_available()
    helper = APP_ROOT / ("ScoreButtons.exe" if FROZEN else "build/ScoreButtons.exe")
    left, top, right, bottom = window.bounds
    width, height = right - left, bottom - top
    try:
        capture = subprocess.run(
            [str(helper), "capture-window", str(window.hwnd), str(width), str(height)],
            capture_output=True, check=True, timeout=2, creationflags=subprocess.CREATE_NO_WINDOW)
        with Image.open(io.BytesIO(capture.stdout)) as image:
            if image.size != (width, height):
                return None
            frame = image.convert("RGB")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    window.ensure_available()
    return frame if has_content(frame) else None


def png_bytes(image: Image.Image) -> bytes:
    if image.width > MAX_W:
        ratio = MAX_W / image.width
        image = image.resize((MAX_W, max(1, round(image.height * ratio))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def crop(image: Image.Image, box: Box) -> Image.Image:
    return image.crop((int(box.x * image.width), int(box.y * image.height),
                       round((box.x + box.w) * image.width), round((box.y + box.h) * image.height)))


def answer_without_controls(answer: Image.Image, marks: Marks, screen: tuple[int, int]) -> Image.Image | None:
    width, height = screen
    left, top = int(marks.answer.x * width), int(marks.answer.y * height)
    scale = min(2.0, max(1.0, width / 1600))
    margin_x, margin_y = round(48 * scale), round(24 * scale)
    regions = []
    for point in (*marks.score_points, marks.score, marks.submit):
        if point is None:
            continue
        x, y = int(point.x * width) - left, int(point.y * height) - top
        x0, y0 = max(0, x - margin_x), max(0, y - margin_y)
        x1, y1 = min(answer.width, x + margin_x), min(answer.height, y + margin_y)
        if x0 < x1 and y0 < y1:
            regions.append((x0, y0, x1, y1))
    # Ignore only small overlaps at marked controls, never most of the answer.
    if not regions or sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in regions) > answer.width * answer.height * 0.15:
        return None
    comparison = answer.copy()
    for region in regions:
        comparison.paste("white", region)
    return comparison


def signature(image: Image.Image) -> bytes:
    return hashlib.sha256(image.tobytes()).digest()


def same_screen_image(first: Image.Image, second: Image.Image, *, ignore_light_background: bool = False) -> bool:
    if first.size != second.size:
        return False
    difference = ImageChops.difference(first, second)
    if all(high <= 8 for _, high in difference.getextrema()):
        return True
    if not ignore_light_background:
        return False
    # A light pixel is background only if it stays light in both captures.
    red, green, blue = ImageChops.darker(first, second).convert("RGB").split()
    darkest = ImageChops.darker(ImageChops.darker(red, green), blue)
    foreground = darkest.point(lambda value: 255 if value < 232 else 0)
    return all(ImageChops.multiply(channel, foreground).getextrema()[1] <= 8
               for channel in difference.split())


def same_shifted_ink(first: Image.Image, second: Image.Image) -> bool:
    # Compare complete ink shapes without their position on the light background.
    shapes = []
    for image in (first, second):
        ink = image.convert("L").point(lambda value: 255 if value < 192 else 0)
        bounds = ink.getbbox()
        if bounds is None:
            return False
        left, top, right, bottom = bounds
        if left == 0 or top == 0 or right == ink.width or bottom == ink.height:
            return False
        shapes.append(ink.crop(bounds))
    first_ink, second_ink = shapes
    return (first_ink.size == second_ink.size
            and ImageChops.difference(first_ink, second_ink).getbbox() is None)


def has_content(image: Image.Image) -> bool:
    return ImageStat.Stat(image.convert("L")).stddev[0] >= 5


def stop_pressed() -> bool:
    return bool(win32api.GetAsyncKeyState(0x77) & 0x8000) or tuple(pyautogui.position()) == (0, 0)


def locate_total_controls(window: Window, rect: tuple[int, int, int, int]) -> dict | None:
    """Read an unambiguous score input and submit button from the visible document."""
    window.ensure_available()
    helper = APP_ROOT / ("ScoreButtons.exe" if FROZEN else "build/ScoreButtons.exe")
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    try:
        process = subprocess.run([str(helper), str(window.hwnd), str(left), str(top), str(width), str(height),
                                  "locate-total"], capture_output=True, text=True, check=True, timeout=3,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        rows = [tuple(map(int, line.split())) for line in process.stdout.splitlines()]
        field, submit = rows
        for x1, y1, x2, y2 in rows:
            if not (left <= x1 < x2 <= right and top <= y1 < y2 <= bottom):
                return None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    window.ensure_available()

    def normalized(bounds):
        x1, y1, x2, y2 = bounds
        return [1000 * (x1 - left) / width, 1000 * (y1 - top) / height,
                1000 * (x2 - left) / width, 1000 * (y2 - top) / height]

    return {"scores": [normalized(field)], "submit": normalized(submit), "confidence": 1}


def scan_score_controls(window: Window, rect: tuple[int, int, int, int]) -> tuple[list, list]:
    """Read visible button names and physical bounding rectangles without clicking."""
    left, top, right, bottom = rect
    helper = APP_ROOT / ("ScoreButtons.exe" if FROZEN else "build/ScoreButtons.exe")
    try:
        for attempt in range(2):
            window.ensure_available()
            process = subprocess.run(
                [str(helper), str(window.hwnd), str(left), str(top), str(right-left), str(bottom-top), "locate-buttons"],
                capture_output=True, text=True, check=True, timeout=3, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if process.stdout.strip() or attempt:
                break
            time.sleep(.2)
        buttons, submits = [], []
        for row in process.stdout.splitlines():
            label, *coords = row.split()
            x1, y1, x2, y2 = map(int, coords)
            if not (left <= x1 < x2 <= right and top <= y1 < y2 <= bottom):
                continue
            bounds = (x1, y1, x2, y2)
            if label == "submit":
                submits.append(bounds)
            else:
                buttons.append((Decimal(label), bounds))
    except (OSError, subprocess.SubprocessError, ValueError, ArithmeticError):
        return [], []
    window.ensure_available()
    return buttons, submits


def score_buttons(window: Window, region: Box) -> dict[Decimal, Point]:
    window.ensure_available()
    window.ensure_box(region)
    width, height = window.screen
    left, top = window.coords(region)
    helper = APP_ROOT / ("ScoreButtons.exe" if FROZEN else "build/ScoreButtons.exe")
    args = [str(window.hwnd), str(left), str(top), str(round(region.w * width)), str(round(region.h * height))]
    # Chromium may expose the window chrome before the page's accessibility tree.
    for attempt in range(3):
        if attempt:
            time.sleep(0.2)
            window.ensure_available()
            window.ensure_box(region)
        try:
            found = subprocess.run([str(helper), *args], capture_output=True, text=True, timeout=8,
                                   check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as exc:
            raise StopGrading("无法读取网阅窗口的打分按钮，请确认按钮可见后重试") from exc
        if found.stdout.strip():
            break
    buttons = {}
    for row in found.stdout.splitlines():
        label, x, y = row.split("\t")
        value = Decimal(label)
        if value in buttons:
            raise StopGrading(f"按钮区出现重复的 {label} 分，请只框选同一题的一组按钮")
        buttons[value] = Point(x=(int(x) + 0.5) / width, y=(int(y) + 0.5) / height)
    if not buttons:
        raise StopGrading("未识别到带数字的可用打分按钮，请重新框选按钮区")
    return buttons


def matching_button(buttons: dict[Decimal, Point], score: float) -> Point:
    value = Decimal(str(score))
    if value not in buttons:
        raise StopGrading(f"没有识别到 {score:g} 分按钮，请核对分值和按钮区")
    return buttons[value]


def fill_score(window: Window, score: float, score_pos: Point, submit_pos: Point | None,
               submit_key: str, on_submit: Callable[[], None],
               check_sheet: Callable[[], None] | None = None) -> None:
    fill_scores(window, [(score_pos, score)], submit_pos, submit_key, on_submit, check_sheet)


def confirm_with_enter(window: Window, check_stop: Callable[[], None], same_sheet: Callable[[], bool]) -> None:
    # Give the first action time to open its confirmation or advance the paper.
    time.sleep(0.35)
    check_stop()
    window.ensure_available()
    foreground = win32gui.GetForegroundWindow()
    if foreground == window.hwnd:
        if not same_sheet():
            return
    elif not (foreground and win32gui.GetClassName(foreground) == "#32770"
              and win32gui.GetAncestor(foreground, win32con.GA_ROOTOWNER) == window.hwnd
              and win32process.GetWindowThreadProcessId(foreground)[1] == window.owner[1]
              and not win32gui.IsWindowEnabled(window.hwnd)):
        raise StopGrading("确认窗口失去焦点，请核对当前答卷")
    check_stop()
    if win32gui.GetForegroundWindow() != foreground:
        raise StopGrading("确认窗口已变化，请核对当前答卷")
    pyautogui.press("enter")


@contextmanager
def _clipboard_score(value: str):
    """Stage a complete numeric value for one paste and restore the previous clipboard."""
    pythoncom.OleInitialize()
    try:
        sequence = win32clipboard.GetClipboardSequenceNumber()
        backup = None
        if win32clipboard.CountClipboardFormats():
            source = pythoncom.OleGetClipboard()
            backup = shell.SHCreateDataObject([], [], None)
            for fmt in source.EnumFormatEtc(pythoncom.DATADIR_GET):
                backup.SetData(fmt, source.GetData(fmt), True)
        data = shell.SHCreateDataObject([], [], None)
        medium = pythoncom.STGMEDIUM()
        medium.set(pythoncom.TYMED_HGLOBAL, (value + "\0").encode("utf-16-le"))
        data.SetData((win32con.CF_UNICODETEXT, None, pythoncom.DVASPECT_CONTENT, -1,
                      pythoncom.TYMED_HGLOBAL), medium, True)
        if win32clipboard.GetClipboardSequenceNumber() != sequence:
            raise StopGrading("剪贴板已变化，请重试")
        pythoncom.OleSetClipboard(data)
        pasted_sequence = win32clipboard.GetClipboardSequenceNumber()
        try:
            pythoncom.OleFlushClipboard()
            pasted_sequence = win32clipboard.GetClipboardSequenceNumber()
            yield
        finally:
            if win32clipboard.GetClipboardSequenceNumber() == pasted_sequence:
                pythoncom.OleSetClipboard(backup)
                if backup is not None:
                    pythoncom.OleFlushClipboard()
    finally:
        ctypes.windll.ole32.OleUninitialize()


def fill_scores(window: Window, fields: list[tuple[Point, float]], submit_pos: Point | None,
                submit_key: str, on_submit: Callable[[], None],
                check_sheet: Callable[[], None] | None = None) -> None:
    window.ensure_available()
    for point, score in fields:
        if isinstance(point, Box):
            if len(fields) > 1:
                matching_button(score_buttons(window, point), score)
        else:
            window.ensure_point(point)
    automatic = submit_key == "auto"
    if submit_pos and not automatic:
        window.ensure_point(submit_pos)
    for point, score in fields:
        if isinstance(point, Box):
            target = matching_button(score_buttons(window, point), score)
            if check_sheet:
                check_sheet()
            window.ensure_point(target)
            if automatic:
                on_submit()
            pyautogui.click(*window.coords(target))
            continue
        if check_sheet:
            check_sheet()
        window.ensure_point(point)
        pyautogui.click(*window.coords(point))
        window.ensure_foreground()
        pyautogui.hotkey("ctrl", "a")
        window.ensure_foreground()
        value = format(Decimal(str(score)), "f")
        value = value.rstrip("0").rstrip(".") if "." in value else value
        # In automatic mode a single input event can submit, including on an early field.
        paste = automatic and len(value) > 1
        with _clipboard_score(value) if paste else nullcontext():
            if automatic:
                if check_sheet:
                    check_sheet()
                window.ensure_foreground()
                on_submit()
            if paste:
                pyautogui.hotkey("ctrl", "v")
            else:
                pyautogui.write(value, interval=0.02)
    if automatic:
        return
    if check_sheet:
        check_sheet()
    window.ensure_foreground()
    if submit_pos:
        window.ensure_point(submit_pos)
    on_submit()
    if submit_pos:
        pyautogui.click(*window.coords(submit_pos))
    else:
        pyautogui.press(submit_key)

