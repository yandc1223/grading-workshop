"""Keep screenshots, UI Automation, overlay and mouse input in physical pixels."""
import ctypes
from ctypes import wintypes

_user32 = ctypes.WinDLL("user32", use_last_error=True)


def enable_process_dpi_awareness() -> None:
    setter = getattr(_user32, "SetProcessDpiAwarenessContext", None)
    if setter is not None:
        # Per Monitor v2, then v1 on older Windows 10.
        for context in (-4, -3):
            if setter(ctypes.c_void_p(context)):
                return
            if ctypes.get_last_error() == 5:  # The process or manifest already set it.
                return
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except (OSError, AttributeError):
        _user32.SetProcessDPIAware()


def window_dpi(hwnd: int) -> int:
    getter = getattr(_user32, "GetDpiForWindow", None)
    return (getter(wintypes.HWND(hwnd)) or 96) if getter else 96
