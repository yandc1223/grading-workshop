"""在主屏幕显示原尺寸截屏和网阅标记工具。"""

from __future__ import annotations

import ctypes
import math
import threading
import time
from uuid import uuid4
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass

import win32api
import win32con as con
import win32gui as gui
from PIL import Image, ImageChops, ImageStat, ImageWin

from . import rpa


TITLE = "阅卷工坊 · 桌面框选"
MODES = ("answer", "identity", "score", "submit")
LABELS = ("答案区", "换卷标识", "得分框", "提交框")
TOOLBAR = (*LABELS, "完成", "退出")
HINTS = ("拖动框出学生作答区域", "建议框住每份唯一的卷号或答卷编号，用于填分和换卷核对",
         "单击实际输入分数的位置", "单击提交按钮的位置")
COLORS = [(37, 83, 189), (119, 56, 184), (17, 109, 131), (12, 126, 87)]
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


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
    for position in (marks.answer, marks.identity, *marks.score_points, marks.score, marks.submit):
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


class Picker:
    def __init__(self, image: Image.Image, material: bool = False, part_count: int = 0,
                 buttons: bool = False, *, initial: rpa.Marks | None = None,
                 target: rpa.Window | None = None) -> None:
        self.material = material
        self.target = target
        self.button_output = buttons
        self.score_label = "打分按钮区" if buttons else "得分框"
        self.labels = (*LABELS[:2], self.score_label, LABELS[3])
        self.toolbar = ("使用选区", "退出") if material else (*self.labels, "完成", "退出")
        self.part_count = part_count
        self.score_points = list(initial.score_points) if initial else []
        if part_count:
            self.toolbar = (*self.toolbar, "撤销上个标记")
        self.width, self.height = image.size
        self.dib = ImageWin.Dib(image)
        self.hwnd = 0
        self.buttons = []
        self.label = 0
        self.mode = 0
        self.marks: dict[str, rpa.Box | rpa.Point] = {}
        if initial:
            self.marks.update((key, getattr(initial, key)) for key in MODES if getattr(initial, key) is not None)
        self.adjustment: Adjustment | None = None
        self.start: tuple[int, int] | None = None
        self.end: tuple[int, int] | None = None
        self.result: rpa.Marks | None = None
        self.scale = max(1, min(1.6, self.width / 1750))
        self.unit = min(int(96 * self.scale), max(52, (self.width - 32) // len(self.toolbar)))
        self.row = round(36 * self.scale)
        self.font = None

    def run(self, cancel: threading.Event) -> rpa.Marks | None:
        cls = gui.WNDCLASS()
        cls.hInstance = win32api.GetModuleHandle(None)
        cls.lpszClassName = "GraderPicker" + uuid4().hex
        cls.hCursor = gui.LoadCursor(0, con.IDC_CROSS)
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
            if self.font:
                gui.DeleteObject(self.font)
            gui.UnregisterClass(cls.lpszClassName, cls.hInstance)

    def _toolbar(self, instance: int) -> None:
        font = gui.LOGFONT()
        font.lfFaceName = "Microsoft YaHei UI"
        font.lfHeight = -round(15 * self.scale)
        self.font = gui.CreateFontIndirect(font)
        style = con.WS_CHILD | con.WS_VISIBLE
        total = self.unit * len(self.toolbar)
        # == 工具栏必须画在鼠标所在的那块显示器上 ==
        #
        # 实测（2026-12-07）：用户有两块屏，虚拟屏幕 6400x2549，
        # 主屏 (0,0)-(2560,1440)。原来 x 是按整个虚拟屏幕居中算的
        #     x = (custom 6400 - total) // 2 ≈ 2817
        # 结果工具栏被画到了副屏最上方，用户在主屏上看不到「完成」按钮。
        #
        # 现在改为：取鼠标所在的显示器，在**那块显示器内**居中。
        monitor_left, monitor_top, monitor_w = self._current_monitor()
        # 覆盖窗口本身铺满整个虚拟屏幕，子控件坐标要减去窗口原点
        win_left, win_top = self._window_origin()
        x = (monitor_left - win_left) + max(0, (monitor_w - total) // 2)
        y = (monitor_top - win_top) + 12
        for i, text in enumerate(self.toolbar, 1):
            button = gui.CreateWindow("BUTTON", text, style | con.BS_PUSHBUTTON,
                                      x + (i - 1) * self.unit, y, self.unit, self.row,
                                      self.hwnd, i, instance, None)
            gui.SendMessage(button, con.WM_SETFONT, self.font, 1)
            self.buttons.append(button)
        label_w = max(total, 310)
        self.label = gui.CreateWindow("STATIC", "", style | con.SS_CENTER,
                                      (monitor_left - win_left) + max(0, (monitor_w - label_w) // 2),
                                      y + self.row, label_w, self.row,
                                      self.hwnd, 100, instance, None)
        gui.SendMessage(self.label, con.WM_SETFONT, self.font, 1)
        self._hint()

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

        注意：MonitorFromPoint / GetMonitorInfo 在 win32api 里，
        win32gui 没有这两个函数（实测 AttributeError）。
        """
        try:
            point = gui.GetCursorPos()
            handle = win32api.MonitorFromPoint(point, con.MONITOR_DEFAULTTONEAREST)
            info = win32api.GetMonitorInfo(handle)
            left, top, right, _ = info["Monitor"]
            return left, top, right - left
        except Exception:
            return 0, 0, self.width

    def _hint(self, error: str = "") -> None:
        if self.material:
            gui.SetWindowText(self.label, error or "框住题目或参考答案，再点「使用选区」")
            return
        for i, key in enumerate(MODES):
            gui.SetWindowText(self.buttons[i], self.labels[i] + (" ✓" if key in self.marks else ""))
        hint = "拖框圈住同一题的所有分值按钮" if self.button_output and self.mode == 2 else HINTS[self.mode]
        text = error or f"当前：{self.labels[self.mode]} · {hint} · Esc 退出"
        if self.part_count:
            count = len(self.score_points)
            gui.SetWindowText(self.buttons[2], f"{self.score_label} {count}/{self.part_count}")
            if not error and self.mode == 2:
                verb = "框选" if self.button_output else "点击"
                text = (f"请{verb}第 {count + 1} 小题的{self.score_label}" if count < self.part_count
                        else "小题已标齐，可标记提交框或点「完成」")
        if self.target and not error:
            text = "框内拖动 · 边角缩放 · 十字微调 · 完成保存"
        gui.SetWindowText(self.label, text)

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

    def _command(self, command: int) -> None:
        if self.material:
            if command == 1 and "answer" not in self.marks:
                self._hint("请先拖动鼠标框出题目或答案")
                return
            command += len(MODES)
        if self.part_count and command == 7:
            if self.score_points:
                self.score_points.pop()
            self.mode = 2
        elif 1 <= command <= len(MODES):
            self.mode = command - 1
        elif command == len(MODES) + 1:
            if "answer" not in self.marks:
                self._hint("请先选择答案区，然后点「完成」")
                return
            try:
                if len(self.score_points) != self.part_count or (self.button_output and not self.part_count and "score" not in self.marks):
                    self.mode = 2
                    self._hint(f"请标齐{self.score_label}后再完成")
                    return
                result = rpa.Marks(**self.marks, score_points=self.score_points)
                if self.target:
                    self.target.ensure_available()
                    _validate_positions(self.target, result)
                self.result = result
            except rpa.StopGrading as exc:
                self._hint(str(exc))
                return
            except ValueError as exc:
                self._hint(exc.errors()[0]["msg"].removeprefix("Value error, "))
                return
            gui.DestroyWindow(self.hwnd)
            return
        elif command == len(MODES) + 2:
            gui.DestroyWindow(self.hwnd)
            return
        self._hint()
        gui.InvalidateRect(self.hwnd, None, False)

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
            dashed = gui.CreatePen(con.PS_DASH, 1, color)
            stack.callback(gui.DeleteObject, dashed)
            corners = gui.CreatePen(con.PS_SOLID, 3, color)
            stack.callback(gui.DeleteObject, corners)
            stack.callback(gui.SelectObject, dc, gui.SelectObject(dc, dashed))
            gui.SetBkMode(dc, con.TRANSPARENT)
            gui.Rectangle(dc, *rect)
            gui.SelectObject(dc, corners)
            arm = min(round(15 * self.scale), width // 2, height // 2)
            for x, dx in ((left, arm), (right - 1, -arm)):
                for y, dy in ((top, arm), (bottom - 1, -arm)):
                    gui.Polyline(dc, [(x + dx, y), (x, y), (x, y + dy)])
            text = "题目材料" if self.material else "作答区域"
            gui.SelectObject(dc, self.font)
            tw, th = gui.GetTextExtentPoint32(dc, text)
            x = min(left, self.width - tw - 12)
            y = top - th - 4 if top >= th + 4 else top
            tag = (x, y, x + tw + 12, y + th + 4)
            brush = gui.CreateSolidBrush(color)
            try:
                gui.FillRect(dc, tag, brush)
            finally:
                gui.DeleteObject(brush)
            gui.SetTextColor(dc, win32api.RGB(255, 255, 255))
            gui.DrawText(dc, text, -1, tag, con.DT_CENTER | con.DT_VCENTER | con.DT_SINGLELINE)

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
                if left-radius <= x <= right+radius and top-radius <= y <= bottom+radius:
                    edge_x = -1 if abs(x-left) <= radius else 1 if abs(x-right) <= radius else 0
                    edge_y = -1 if abs(y-top) <= radius else 1 if abs(y-bottom) <= radius else 0
                    return Adjustment(mark.key, mark.slot, shape, edge_x, edge_y)
            elif abs(x-left) <= radius and abs(y-top) <= radius:
                return mark
        return None

    def _adjusted(self, mark: Adjustment, end: tuple[int, int]) -> rpa.Box | rpa.Point:
        dx, dy = end[0] - self.start[0], end[1] - self.start[1]
        shape = mark.shape
        if dx == dy == 0:
            return shape
        left, top = round(shape.x * self.width), round(shape.y * self.height)
        if not isinstance(shape, rpa.Box):
            return rpa.Point(x=max(0, min(left+dx, self.width-1)) / self.width,
                             y=max(0, min(top+dy, self.height-1)) / self.height)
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
            left, top, right, bottom = left+dx, top+dy, right+dx, bottom+dy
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
                    self._shape(dc, 2, point)
                    x, y = round(point.x * self.width), round(point.y * self.height)
                    gui.SetBkColor(dc, win32api.RGB(*COLORS[2]))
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
        elif msg == con.WM_COMMAND:
            self._command(win32api.LOWORD(wparam))
        elif msg == con.WM_CLOSE:
            gui.DestroyWindow(hwnd)
        elif msg == con.WM_LBUTTONDOWN:
            x, y = self._position(lparam)
            self.adjustment = self._mark_at(x, y) if self.target else None
            if self.adjustment or self.mode < 2 or (self.mode == 2 and self.button_output):
                self.start = self.end = (x, y)
                gui.SetCapture(hwnd)
            else:
                point = rpa.Point(x=x / self.width, y=y / self.height)
                if self.mode == 2 and self.part_count:
                    if len(self.score_points) >= self.part_count:
                        self._hint("得分框已齐，点「撤销上个分框」可重新标记")
                        return 0
                    if any(abs(p.x * self.width - x) < 4 and abs(p.y * self.height - y) < 4 for p in self.score_points):
                        self._hint("这个位置已经标记，请点击下一个小题的得分框")
                        return 0
                    self.score_points.append(point)
                else:
                    self.marks[MODES[self.mode]] = point
                self._hint()
                gui.InvalidateRect(hwnd, None, False)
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
                gui.InvalidateRect(hwnd, None, False)
                return 0
            try:
                box = self._box(start, end)
                if self.mode == 2 and self.part_count:
                    if len(self.score_points) >= self.part_count:
                        self._hint("已标齐，请先撤销上个标记")
                        return 0
                    self.score_points.append(box)
                else:
                    self.marks[MODES[self.mode]] = box
                if self.mode == 0 and (self.part_count or self.button_output):
                    self.mode = 2
                self._hint()
            except ValueError:
                self._hint("拖动区域太小，请重新框选")
            gui.InvalidateRect(hwnd, None, False)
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
