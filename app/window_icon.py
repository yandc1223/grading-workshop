"""Give the Chromium app window the same Windows identity and icon as the EXE."""
from contextlib import suppress
from functools import lru_cache
import subprocess
import sys

import pythoncom
import win32api
import win32con as con
import win32gui as gui
from win32com.propsys import propsys, pscon

from .config import APP_ROOT, APP_USER_MODEL_ID, APP_WINDOW_TITLE, FROZEN, WEB_DIR
from .window_pixels import window_dpi

ICON_FILE = WEB_DIR / "favicon.ico"


@lru_cache(maxsize=None)
def _icon(size: int) -> int:
    return gui.LoadImage(0, str(ICON_FILE), con.IMAGE_ICON, size, size, con.LR_LOADFROMFILE)


def _taskbar_identity(hwnd: int) -> None:
    pythoncom.CoInitialize()
    try:
        store = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
        if store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue() == APP_USER_MODEL_ID:
            return
        command = [sys.executable] if FROZEN else [sys.executable, str(APP_ROOT / "desktop.py")]
        resource = sys.executable if FROZEN else str(ICON_FILE)
        for key, value in (
            (pscon.PKEY_AppUserModel_RelaunchCommand, subprocess.list2cmdline(command)),
            (pscon.PKEY_AppUserModel_RelaunchDisplayNameResource, "阅卷工坊"),
            (pscon.PKEY_AppUserModel_RelaunchIconResource, f"{resource},0"),
            (pscon.PKEY_AppUserModel_ID, APP_USER_MODEL_ID),
        ):
            store.SetValue(key, propsys.PROPVARIANTType(value, pythoncom.VT_LPWSTR))
    finally:
        pythoncom.CoUninitialize()


def apply_window_icon(hwnd: int, marker: str | None = None) -> None:
    title = gui.GetWindowText(hwnd)
    expected = title.startswith(f"{APP_WINDOW_TITLE} · {marker}") if marker else title.startswith(APP_WINDOW_TITLE)
    if gui.GetClassName(hwnd) != "Chrome_WidgetWin_1" or not expected:
        return
    with suppress(pythoncom.com_error):
        _taskbar_identity(hwnd)
    dpi = window_dpi(hwnd)
    for kind, nominal in ((con.ICON_SMALL, 16), (con.ICON_BIG, 32)):
        with suppress(win32api.error):
            icon = _icon(round(nominal * dpi / 96))
            if gui.SendMessageTimeout(hwnd, con.WM_GETICON, kind, 0, con.SMTO_ABORTIFHUNG, 100)[1] != icon:
                gui.SendMessageTimeout(hwnd, con.WM_SETICON, kind, icon, con.SMTO_ABORTIFHUNG, 100)
