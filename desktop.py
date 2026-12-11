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


def _descendants(pid: int) -> set[int]:
    """pid 及其全部子进程。Edge/Chrome 的窗口未必挂在 CreateProcess 返回的那一个进程上。"""
    pids = {pid}
    with suppress(Exception):
        for child in psutil.Process(pid).children(recursive=True):
            pids.add(child.pid)
    return pids


def _wait_for_window(process, pid: int) -> int | None:
    """等待浏览器主窗口出现，直到超时。

    不能因为 launcher 进程退出就判定失败：以 --app 启动 Edge/Chrome 时，
    CreateProcess 拿到的那一个进程往往只是引导进程，它会很快退出，而真正的
    窗口属于另一个（新派生的）进程。过去在这里直接 return None，会让程序在
    服务刚起来时就自行收尾退出。

    认领顺序：先认本进程树内的窗口，再退到「类名 + 标题前缀」匹配。标题由
    app/main.py 的 main_page() 写成 APP_WINDOW_TITLE，足够独特；重复启动已由
    main() 里的 Local\\<AppUserModelId>.<version>.<port> 事件拦住。
    """
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        owned: list[int] = []
        titled: list[int] = []
        family = _descendants(pid)

        def find(hwnd, _):
            with suppress(win32gui.error):
                if win32gui.GetClassName(hwnd) != "Chrome_WidgetWin_1":
                    return
                if not win32gui.GetWindowText(hwnd).startswith(APP_WINDOW_TITLE):
                    return
                titled.append(hwnd)
                if win32process.GetWindowThreadProcessId(hwnd)[1] in family:
                    owned.append(hwnd)

        win32gui.EnumWindows(find, None)
        if owned:
            return owned[0]
        if titled:
            return titled[0]
        time.sleep(.05)
    return None


def _show_error(message: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, message, "阅卷工坊", 0x30)


def _dir_in_use(path: Path) -> bool:
    """【已废弃，不要使用】判断某个 _MEI 解压目录是否仍被别的进程占用。

    == 2026-12-10 废弃（验收者 vf-255 原生复现）==
    #
    # 这个方法用「零共享打开前若干个 DLL」推断目录是否被占用。
    # 实测证明它不可靠：真正持锁的 DLL 可能排在很后面的位置
    # （验收者隔离复现里是第 8 个），抽样覆盖不到就误判为「空闲」，
    # 进而 rmtree 掉正在运行实例的资源，让对方的网页变成 404/500。
    #
    # 保留函数体仅供追溯，**任何地方都不应再调用它**。
    # 跨会话清理已整体禁用（见 _cleanup_stale_runtime）。
    """
    import ctypes
    from ctypes import wintypes

    GENERIC_READ = 0x80000000
    OPEN_EXISTING = 3
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    ERROR_SHARING_VIOLATION = 32
    ERROR_LOCK_VIOLATION = 33

    probes = list(path.glob("*.dll")) + list(path.glob("*.pyd"))
    if not probes:
        # 没有任何 DLL，说明解包没完成或已被清空，属于真残留。
        return False

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    for probe in probes[:4]:
        handle = kernel32.CreateFileW(str(probe), GENERIC_READ, 0, None,
                                      OPEN_EXISTING, 0, None)
        if handle == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            if err in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION):
                return True
            # 其它错误（权限、路径）不作为“占用”证据，继续看下一个。
            continue
        kernel32.CloseHandle(handle)
    return False


def _cleanup_stale_runtime() -> None:
    """不再做任何跨会话的解压目录清理。

    == 2026-12-10 完全禁用（验收者 vf-255 原生复现）==
    #
    # 这里曾经用「逐 DLL 零共享探测」判断某个 _MEI 目录是否仍被占用：
    #     probes = list(path.glob("*.dll")) + list(path.glob("*.pyd"))
    #     for probe in probes[:4]:      # 只抽前 4 个
    #         CreateFileW(..., share=0)
    #
    # 验收者实测出的后果（原生产重回归）：启动第二个实例（不同端口、不同数据）后，
    # 仍运行的 8765 实例的解压目录被删 ——
    #   · /api/health 仍 200（代码已在内存）
    #   · /、/ui/<ver>/ 变 500（读不到 index.html）
    #   · /app.js、/style.css 变 404
    #   · 真实试批报 [Errno 2] No such file or directory
    # 它在隔离目录里直接调用本函数复现：**真正持锁的 DLL 排第 8 个**，
    # 前 4 个探针恰好都能零共享打开，于是判定「未被占用」并 rmtree。
    #
    # 结论：「抽样探测」在原理上给不出「所有者已退出」的证明 ——
    # 目录里可能没有任何会被锁的文件，而实例仍在运行。
    # 年龄、逐 DLL 扫描、rename 探测都不是证明（rename 还会在成功时
    # 短暂改变运行中实例的路径，二次改回失败就永久破坏）。
    #
    # 因此这里什么都不做。代价是异常退出会留下解压残留（占磁盘），
    # 但绝不会破坏正在运行的实例。需要清理时请让用户手动删除。
    """
    return


def _log_stale_runtime_notice() -> None:
    """只在日志里提示「有其它运行时目录」，不自动删除。

    == 2026-12-10 措辞修正（验收者 vf-256）==
    #
    # 原来把这些目录一律叫 "stale"，但它们里面可能有**正在运行**的其它实例
    # （不同端口的多开）。叫 stale 会误导排查方向 ——
    # 排查者会以为可以安全删除，实际删了就会破坏那个实例。
    #
    # 现在只说「未自动清理的其它运行时目录」，不暗示它们可以删。
    """
    with suppress(Exception):
        meipass = getattr(sys, "_MEIPASS", "")
        if not meipass:
            return
        parent = Path(meipass).parent
        current = Path(meipass).name
        others = [e.name for e in parent.glob("_MEI*")
                  if e.is_dir() and e.name != current]
        if others:
            _log(f"note: {len(others)} other runtime dir(s) under the same parent; "
                 f"NOT removed automatically because one of them may be a running "
                 f"instance: {others[:5]}")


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


def _existing_instance_alive() -> bool:
    """判断「已经运行的实例」是否**还有窗口**。

    == 2026-12-11 新增（用户实测：双击一直打不开）==
    #
    # 用户症状：双击 EXE 毫无反应；而 8765 端口的服务实际是正常的，
    # 进程也在跑，但 MainWindowHandle = 0（没有任何窗口）。
    #
    # 根因是这里的单实例逻辑：
    #   已有实例在跑 -> 只 SetEvent 唤醒它 -> 新实例直接 return
    # 但如果旧实例的**窗口已经被关掉**（进程还在、窗口没了），
    # 那个 SetEvent 会发到一个没有窗口的进程，什么都不会发生。
    # 于是用户反复双击，每次都「唤醒」一个空壳，永远开不出窗口。
    #
    # 这里补一个判断：唤醒之后再看有没有窗口出现。
    # 没有就说明旧实例是个废壳，新实例应该**接管**（自己起服务 + 开窗口）。
    """
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                if proc.pid == os.getpid():
                    continue
                name = proc.info.get("name") or ""
                if "阅卷工坊" not in name:
                    continue
                # 有可见窗口才算「活的」
                if proc.num_threads() > 0 and _process_has_window(proc.pid):
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception:
        pass
    return False


def _process_has_window(pid: int) -> bool:
    """该进程是否拥有可见的顶层窗口。"""
    found = {"yes": False}

    def callback(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            _, owner_pid = win32process.GetWindowThreadProcessId(hwnd)
            if owner_pid == pid and win32gui.GetWindowText(hwnd).strip():
                found["yes"] = True
                return False
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(callback, None)
    except Exception:
        pass
    return found["yes"]


def _kill_windowless_instances() -> int:
    """结束「没有窗口的」阅卷工坊进程，返回结束的个数。

    == 2026-12-11 新增（用户实测：双击一直打不开）==
    #
    # 场景：旧实例的窗口被关掉了，但进程还在、还占着 8765。
    # 此时新实例双击进来：
    #   · 单实例检测 -> 走「唤醒旧实例」-> 旧实例没窗口，白唤醒
    #   · 端口检测   -> 8765 被旧进程占着 -> 报「端口被占用」退出
    # 两条路都堵死，用户无论双击多少次都开不出来。
    #
    # 这里在接管前把废壳清掉。**只杀没有窗口的**：
    # 有窗口的正常实例绝不能动，那是用户正在用的。
    """
    killed = 0
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                if proc.pid == os.getpid():
                    continue
                name = proc.info.get("name") or ""
                if "阅卷工坊" not in name:
                    continue
                if _process_has_window(proc.pid):
                    continue          # 有窗口 = 正在用，不动
                _log(f"清理无窗口的旧实例 PID {proc.pid}")
                proc.kill()
                killed += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if killed:
            # 给系统一点时间释放端口
            for _ in range(20):
                time.sleep(0.25)
                if not _port_busy():
                    break
    except Exception:
        pass
    return killed


def main() -> None:
    _cleanup_stale_runtime()      # 已改为不做任何删除，只保留语义位
    _log_stale_runtime_notice()   # 残留目录只记日志，提示用户手动清理
    wake = win32event.CreateEvent(None, False, False, f"Local\\{APP_USER_MODEL_ID}.{APP_VERSION}.{PORT}")
    already_running = win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS
    server_thread = None
    try:
        if already_running:
            # == 2026-12-11 修复（用户实测：双击一直打不开）==
            #
            # 原来这里无条件 SetEvent + return。
            # 问题是：如果旧实例的窗口已经关掉（进程还在），
            # SetEvent 发给一个没有窗口的进程，什么都不会发生，
            # 用户看到的就是「双击没反应」，而且**再怎么双击都没用**。
            #
            # 现在：唤醒之后等一小会儿看有没有窗口起来；
            # 没起来说明旧实例是废壳，继续往下走，由本进程接管。
            win32event.SetEvent(wake)
            for _ in range(12):          # 最多等 3 秒（12 × 0.25s）
                time.sleep(0.25)
                if _existing_instance_alive():
                    _log("已唤醒运行中的实例，本进程退出")
                    return
            _log("已有实例无窗口（废壳），本进程接管启动")
            # 接管前必须清掉旧的废壳进程 —— 否则它占着 8765，
            # 下面 _port_busy() 会判「端口被占用」直接退出，还是打不开。
            _kill_windowless_instances()

        if _port_busy():
            # 到这里端口还被占用，说明占用者不是阅卷工坊
            # （本程序自己的废壳已在上面清掉）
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
