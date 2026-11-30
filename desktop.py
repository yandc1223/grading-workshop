"""桌面入口：以原生窗口形态启动阅卷工坊。

启动本地服务和专用 Edge/Chrome 窗口。关闭主窗口后退出服务和专用浏览器。
打包成 exe 后双击即用；日志写在 exe 同级 data/boot.log。
"""
from __future__ import annotations

import ctypes
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
from contextlib import suppress
from pathlib import Path

import psutil
import win32api
import win32con
import win32event
import win32gui
import win32job
import win32process
import winerror

from app.window_pixels import enable_process_dpi_awareness

enable_process_dpi_awareness()

from app.config import APP_USER_MODEL_ID, APP_VERSION, APP_WINDOW_TITLE, COMPACT_WINDOW, DATA_DIR

HOST = os.environ.get("GRADER_HOST", "127.0.0.1")
PORT = int(os.environ.get("GRADER_PORT", "8765"))
URL = f"http://{HOST}:{PORT}"

SERVER = None


def _log(msg: str) -> None:
    try:
        root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
        (root / "data").mkdir(parents=True, exist_ok=True)
        with open(root / "data" / "boot.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _port_busy() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((HOST, PORT)) == 0


def _start_server() -> None:
    try:
        _serve()
    except Exception:
        _log("server failed\n" + traceback.format_exc())


def _serve() -> None:
    global SERVER
    import uvicorn
    from app.main import app
    app.state.desktop_mode = True
    # windowed 打包没有标准输出，Uvicorn 的默认日志格式器会访问 isatty。
    cfg = uvicorn.Config(app, host=HOST, port=PORT, log_config=None, access_log=False,
                         loop="asyncio", http="h11", timeout_graceful_shutdown=3)
    SERVER = uvicorn.Server(cfg)
    SERVER.run()


def _find_browser() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    ]
    for p in candidates:
        if p and os.path.exists(p):
            return p
    return None


def _launch_browser(browser: str, job):
    page = f"{URL}/ui/{APP_VERSION}/?desktop=1"
    width, height = COMPACT_WINDOW
    profile = DATA_DIR / "browser" / "desktop" / f"{Path(browser).stem}-{PORT}"
    args = [browser, f"--user-data-dir={profile}", f"--app={page}",
            f"--window-size={width},{height}", "--no-first-run",
            "--no-default-browser-check", "--disable-background-mode", "--disable-extensions"]
    # Attach the browser before its children can start. This job owns only the app profile.
    process, thread, pid, _ = win32process.CreateProcess(
        browser, subprocess.list2cmdline(args), None, None, False,
        win32con.CREATE_SUSPENDED, None, None, win32process.STARTUPINFO(),
    )
    try:
        win32job.AssignProcessToJobObject(job, process)
        win32process.ResumeThread(thread)
    except Exception:
        win32process.TerminateProcess(process, 1)
        process.Close()
        raise
    finally:
        thread.Close()
    return process, pid


def _wait_for_window(process, pid: int) -> int | None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if win32event.WaitForSingleObject(process, 0) == win32event.WAIT_OBJECT_0:
            return None
        windows = []

        def find(hwnd, _):
            with suppress(win32gui.error):
                if (win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                        and win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_1"
                        and win32gui.GetWindowText(hwnd).startswith(APP_WINDOW_TITLE)):
                    windows.append(hwnd)

        win32gui.EnumWindows(find, None)
        if windows:
            return windows[0]
        time.sleep(.05)
    return None


def _show_error(message: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, message, "阅卷工坊", 0x30)


def _cleanup_stale_runtime() -> None:
    """清理 onefile 上次异常退出留下的解压残留。

    bootloader 在进入 Python 前就完成解压，所以这里只能清理「其它」残留，
    为下一次启动腾出空间；当前这次运行用的是它自己建的那个目录。
    """
    with suppress(Exception):
        meipass = getattr(sys, "_MEIPASS", "")
        if not meipass:
            return
        parent = Path(meipass).parent
        if parent.name != "rt" and parent.name != "Temp":
            return
        current = Path(meipass).name
        for entry in parent.glob("_MEI*"):
            if entry.name == current or not entry.is_dir():
                continue
            with suppress(Exception):
                shutil.rmtree(entry, ignore_errors=True)


def _run_window(browser: str, wake) -> None:
    from app.window_icon import apply_window_icon

    job = win32job.CreateJobObject(None, "")
    process = None
    try:
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        process, pid = _launch_browser(browser, job)
        hwnd = _wait_for_window(process, pid)
        if not hwnd:
            _log("desktop window did not finish opening")
            return
        started = time.monotonic()
        next_icon_check = started
        while win32gui.IsWindow(hwnd):
            now = time.monotonic()
            # Chromium can replace the taskbar identity while its profile finishes loading.
            if now >= next_icon_check and now - started < 4:
                with suppress(win32gui.error):
                    apply_window_icon(hwnd)
                next_icon_check = now + .5
            if win32event.WaitForSingleObject(wake, 100) == win32event.WAIT_OBJECT_0:
                with suppress(win32gui.error):
                    if win32gui.IsIconic(hwnd):
                        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                    win32gui.SetForegroundWindow(hwnd)
    finally:
        if SERVER is not None:
            SERVER.should_exit = True
        job.Close()
        if process is not None:
            win32event.WaitForSingleObject(process, 2000)
            process.Close()


def main() -> None:
    _cleanup_stale_runtime()
    wake = win32event.CreateEvent(None, False, False, f"Local\\{APP_USER_MODEL_ID}.{APP_VERSION}.{PORT}")
    already_running = win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS
    server_thread = None
    try:
        if already_running:
            win32event.SetEvent(wake)
            return
        if _port_busy():
            _show_error("阅卷工坊的本地端口已被占用，请先退出占用该端口的程序。")
            return
        browser = _find_browser()
        if not browser:
            _show_error("需要 Microsoft Edge 或 Google Chrome 以打开阅卷工坊窗口。")
            return
        _log("starting server thread")
        server_thread = threading.Thread(target=_start_server, daemon=True)
        server_thread.start()
        for _ in range(80):
            if _port_busy():
                break
            if not server_thread.is_alive():
                break
            time.sleep(0.25)
        if not _port_busy():
            _log("server not up yet")
            _show_error("本地服务启动失败，请查看 data/boot.log。")
            return
        _log("server up")
        _run_window(browser, wake)
    except Exception as exc:
        _log("FATAL\n" + traceback.format_exc())
        _show_error(f"阅卷工坊启动失败。{exc}")
    finally:
        if not already_running and SERVER is not None:
            SERVER.should_exit = True
            server_thread.join(timeout=6)
            # An interrupted OCR request may still have a helper running after
            # the browser and server start closing.
            remaining = psutil.Process().children(recursive=True)
            for child in reversed(remaining):
                with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                    child.terminate()
            psutil.wait_procs(remaining, timeout=1)
            _log("desktop closed")
        wake.Close()


if __name__ == "__main__":
    main()
