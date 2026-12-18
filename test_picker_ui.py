"""Regression + real Win32 message interaction test for the redesigned screen picker.

Runs entirely in an isolated temp data dir; creates a real topmost picker window over a
synthetic screenshot, drives it with Win32 messages (no physical mouse movement), and
verifies the returned marks.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import win32api
import win32con as con
import win32gui as gui
from PIL import Image, ImageDraw

from app import rpa, screen_picker


def make_image(width=1440, height=900):
    image = Image.new("RGB", (width, height), "#eef1f7")
    d = ImageDraw.Draw(image)
    d.rectangle((0, 0, width, 62), fill="#ffffff")
    d.rounded_rectangle((80, 110, 920, 840), 14, fill="#ffffff", outline="#dfe4f0", width=2)
    d.rounded_rectangle((1000, 720, 1340, 840), 14, fill="#ffffff", outline="#dfe4f0", width=2)
    return image


def children(hwnd):
    found = []
    gui.EnumChildWindows(hwnd, lambda child, _: found.append(child), None)
    return found


def text_of(hwnd):
    return gui.GetWindowText(hwnd)


def click_child(control):
    """Press/release an owner-draw button through real button messages."""
    gui.PostMessage(control, con.WM_LBUTTONDOWN, con.MK_LBUTTON, win32api.MAKELONG(4, 4))
    gui.PostMessage(control, con.WM_LBUTTONUP, 0, win32api.MAKELONG(4, 4))


def lparam(x, y):
    return win32api.MAKELONG(x, y)


def drag(main, start, end, steps=4):
    gui.PostMessage(main, con.WM_LBUTTONDOWN, con.MK_LBUTTON, lparam(*start))
    for i in range(1, steps + 1):
        x = start[0] + (end[0] - start[0]) * i // steps
        y = start[1] + (end[1] - start[1]) * i // steps
        gui.PostMessage(main, con.WM_MOUSEMOVE, con.MK_LBUTTON, lparam(x, y))
    gui.PostMessage(main, con.WM_LBUTTONUP, 0, lparam(*end))


def click_point(main, point):
    gui.PostMessage(main, con.WM_LBUTTONDOWN, con.MK_LBUTTON, lparam(*point))
    gui.PostMessage(main, con.WM_LBUTTONUP, 0, lparam(*point))


def wait_for(predicate, timeout=3.0):
    until = time.time() + timeout
    while time.time() < until:
        gui.PumpWaitingMessages()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def pump(seconds=0.25):
    until = time.time() + seconds
    while time.time() < until:
        gui.PumpWaitingMessages()
        time.sleep(0.02)


def start_picker(image, **kwargs):
    picker = screen_picker.Picker(image, **kwargs)
    box = {}

    def work():
        box["result"] = picker.run(threading.Event())

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    assert wait_for(lambda: bool(picker.hwnd and picker.controls), 4), "picker did not open"
    pump(0.3)
    return picker, thread, box


def finish(picker, thread, box, timeout=3.0):
    if gui.IsWindow(picker.hwnd):
        gui.PostMessage(picker.hwnd, con.WM_CLOSE, 0, 0)
    thread.join(timeout)
    assert not thread.is_alive(), "picker thread did not stop"
    return box.get("result")


def test_toolbar_layout():
    image = make_image()
    picker, thread, box = start_picker(image, part_count=0)
    try:
        assert text_of(picker.hwnd) == screen_picker.TITLE
        controls = children(picker.hwnd)
        labels = [text_of(c) for c in controls]
        assert labels == ["答案区", "得分框", "提交框", "完成", "退出"], labels
        assert all("换卷" not in label and "卷号" not in label for label in labels), labels
        assert all(gui.GetClassName(c) == "Button" for c in controls)
        left, top, right, bottom = picker._card
        assert 0 <= left < right <= image.width and 0 < top < bottom < image.height
        # every control sits inside the card and the card is on the cursor monitor
        for control in controls:
            l, t, r, b = gui.GetWindowRect(control)
            assert left <= l < r <= right and top <= t < b <= bottom, (text_of(control), (l, t, r, b), picker._card)
        print("PASS: picker toolbar has 3 region buttons + 完成/退出, no 换卷标识", flush=True)
    finally:
        finish(picker, thread, box)


def test_marks_and_completion():
    image = make_image()
    picker, thread, box = start_picker(image, part_count=0)
    try:
        controls = {text_of(c): c for c in children(picker.hwnd)}
        click_child(controls["答案区"])
        pump(0.2)
        drag(picker.hwnd, (80, 110), (920, 840))
        assert wait_for(lambda: "answer" in picker.marks, 2), picker.marks
        ans = picker.marks["answer"]
        assert abs(ans.x * 1440 - 80) < 2 and abs(ans.y * 900 - 110) < 2, ans
        assert abs(ans.w * 1440 - 840) < 2 and abs(ans.h * 900 - 730) < 2, ans
        click_child(controls["得分框"])
        pump(0.15)
        assert picker.mode == 1
        click_point(picker.hwnd, (1100, 760))
        assert wait_for(lambda: "score" in picker.marks, 2), picker.marks
        click_child(controls["提交框"])
        pump(0.15)
        assert picker.mode == 2
        click_point(picker.hwnd, (1250, 780))
        assert wait_for(lambda: "submit" in picker.marks, 2), picker.marks
        # Re-click a marked region button must be allowed; selecting never drops marks.
        click_child(controls["答案区"])
        pump(0.15)
        assert picker.mode == 0 and "answer" in picker.marks
        click_child(controls["完成"])
        assert wait_for(lambda: not gui.IsWindow(picker.hwnd) or picker.result is not None, 2), (
            picker.marks, picker._error, picker._hint_text, picker.mode, picker.part_count)
        thread.join(2)
        assert not thread.is_alive(), "picker thread did not stop after 完成"
        result = box.get("result")
        assert result is not None, (picker.marks, picker._error, picker._hint_text, picker.mode, box)
        dumped = result.model_dump(exclude_none=True)
        assert set(dumped) == {"answer", "score", "submit", "score_points"}, dumped
        assert dumped["score_points"] == []
        assert "identity" not in dumped
        assert abs(result.score.x * 1440 - 1100) <= 1 and abs(result.submit.x * 1440 - 1250) <= 1
        print("PASS: dragging answer box, clicking score/submit points and 完成 returns marks", flush=True)
    finally:
        finish(picker, thread, box)


def test_validation_and_escape():
    image = make_image()
    picker, thread, box = start_picker(image, part_count=0)
    try:
        controls = {text_of(c): c for c in children(picker.hwnd)}
        click_child(controls["完成"])
        pump(0.3)
        assert picker.result is None and gui.IsWindow(picker.hwnd)
        assert "请先选择答案区" in picker._hint_text, picker._hint_text
        # Esc closes without result.
        gui.PostMessage(picker.hwnd, con.WM_KEYDOWN, con.VK_ESCAPE, 0)
        thread.join(3)
        assert box.get("result") is None and not thread.is_alive()
        print("PASS: completion without answer is rejected with hint; Esc cancels", flush=True)
    finally:
        finish(picker, thread, box)


def test_parts_undo():
    image = make_image()
    picker, thread, box = start_picker(image, part_count=2)
    try:
        controls = {text_of(c): c for c in children(picker.hwnd)}
        labels = [text_of(c) for c in children(picker.hwnd)]
        assert labels == ["答案区", "得分框 0/2", "提交框", "完成", "退出", "撤销上个标记"], labels
        click_child(controls["答案区"])
        pump(0.15)
        drag(picker.hwnd, (80, 110), (920, 840))
        assert wait_for(lambda: "answer" in picker.marks, 2)
        # After drawing the answer box, multi-part mode switches to score mode automatically.
        assert picker.mode == 1, picker.mode
        click_point(picker.hwnd, (1000, 300))
        click_point(picker.hwnd, (1000, 400))
        assert wait_for(lambda: len(picker.score_points) == 2, 2), picker.score_points
        labels = [text_of(c) for c in children(picker.hwnd)]
        assert "得分框 2/2" in labels, labels
        click_child(controls["撤销上个标记"])
        assert wait_for(lambda: len(picker.score_points) == 1, 2)
        labels = [text_of(c) for c in children(picker.hwnd)]
        assert "得分框 1/2" in labels, labels
        print("PASS: multi-part score points, counter text and 撤销上个标记", flush=True)
    finally:
        finish(picker, thread, box)


def test_material_mode():
    image = make_image()
    picker, thread, box = start_picker(image, material=True)
    try:
        labels = [text_of(c) for c in children(picker.hwnd)]
        assert labels == ["使用选区", "退出"], labels
        controls = {text_of(c): c for c in children(picker.hwnd)}
        click_child(controls["使用选区"])
        pump(0.2)
        assert picker.result is None and gui.IsWindow(picker.hwnd)
        assert "请先拖动鼠标框出题目或答案" in picker._hint_text
        drag(picker.hwnd, (80, 110), (920, 840))
        assert wait_for(lambda: "answer" in picker.marks, 2)
        click_child(controls["使用选区"])
        assert wait_for(lambda: box.get("result") is not None, 2)
        assert box["result"].answer is not None
        print("PASS: material selection keeps 使用选区/退出 and validates the selection", flush=True)
    finally:
        finish(picker, thread, box)


def test_hint_style_contract():
    """No identity field anywhere in the picker/region contract."""
    assert screen_picker.MODES == ("answer", "score", "submit")
    assert "identity" not in rpa.Marks.model_fields
    assert "换卷" not in " ".join(screen_picker.LABELS)
    marks = rpa.Marks(answer=rpa.Box(x=0, y=0, w=.2, h=.2), score=rpa.Point(x=.5, y=.5))
    dumped = marks.model_dump(exclude_none=True)
    assert set(dumped) == {"answer", "score", "score_points"} and dumped["score_points"] == [], dumped
    assert "identity" not in dumped
    print("PASS: marks model and picker labels contain no identity region", flush=True)


if __name__ == "__main__":
    os.environ.setdefault("GRADER_DATA_DIR", tempfile.mkdtemp(prefix="picker-test-"))
    test_toolbar_layout()
    test_marks_and_completion()
    test_validation_and_escape()
    test_parts_undo()
    test_material_mode()
    test_hint_style_contract()
    print("ALL PICKER TESTS PASSED", flush=True)
