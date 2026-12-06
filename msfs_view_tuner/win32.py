"""Small Win32 helpers: DPI, elevation, monitors, top-level windows, hotkeys, overlay styles."""
from __future__ import annotations

import sys
import threading

IS_WINDOWS = sys.platform == "win32"

# ----------------------------------------------------------------------------- hotkey parsing (portable)
MOD = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
VK = {
    **{f"num{i}": 0x60 + i for i in range(10)},
    "num*": 0x6A, "num+": 0x6B, "num-": 0x6D, "num.": 0x6E, "num/": 0x6F,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(i): 0x30 + i for i in range(10)},
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24, "insert": 0x2D, "delete": 0x2E,
    "space": 0x20, "tab": 0x09, ",": 0xBC, ".": 0xBE, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE,
}


def parse_hotkey(text: str):
    """'ctrl+alt+num4' -> (mods, vk). Raises ValueError on bad input."""
    parts = [p.strip().lower() for p in text.replace(" ", "").split("+") if p.strip()]
    # "num+" splits into "num" and "" -> handle a trailing '+'
    if text.strip().endswith("++") or text.strip().lower().endswith("num+"):
        parts = [p for p in parts if p != "num"] + ["num+"]
    mods, vk = 0, None
    for p in parts:
        if p in MOD:
            mods |= MOD[p]
        elif p in VK:
            vk = VK[p]
        else:
            raise ValueError(f"Unknown key '{p}' in hotkey '{text}'")
    if vk is None:
        raise ValueError(f"Hotkey '{text}' has no main key")
    return mods, vk


if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    GWL_STYLE, GWL_EXSTYLE = -16, -20
    WS_CAPTION, WS_THICKFRAME, WS_POPUP = 0x00C00000, 0x00040000, 0x80000000
    WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST = \
        0x80000, 0x20, 0x80, 0x08000000, 0x8
    SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x4, 0x10, 0x20
    WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

    LONG_PTR = ctypes.c_ssize_t
    user32.GetWindowLongPtrW.restype = LONG_PTR
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongPtrW.restype = LONG_PTR
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", ctypes.c_wchar * 32)]

    MonitorEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                         ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.c_void_p, MonitorEnumProc, wintypes.LPARAM]
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
    user32.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    shell32.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                      wintypes.LPCWSTR, ctypes.c_int]


def set_dpi_aware():
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def set_app_id(app_id: str):
    """Group our windows under our own taskbar entry and icon."""
    if not IS_WINDOWS:
        return
    try:
        shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id))
    except Exception:
        pass


def is_admin() -> bool:
    if not IS_WINDOWS:
        return True
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin() -> bool:
    if not IS_WINDOWS:
        return False
    import subprocess
    if getattr(sys, "frozen", False):
        exe, args = sys.executable, sys.argv[1:]
    else:
        exe, args = sys.executable, ["-m", "msfs_view_tuner"] + sys.argv[1:]
    import os
    params = subprocess.list2cmdline(args)
    workdir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # so "-m msfs_view_tuner" resolves
    rc = shell32.ShellExecuteW(None, "runas", exe, params, workdir, 1)
    return (rc or 0) > 32


def monitors():
    """[{name, x, y, w, h, primary}] in physical pixels (call set_dpi_aware first)."""
    if not IS_WINDOWS:
        return [{"name": "Display", "x": 0, "y": 0, "w": 1920, "h": 1080, "primary": True, "enum": 0}]
    out = []

    def cb(hmon, hdc, lprc, data):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        r = mi.rcMonitor
        out.append({"name": mi.szDevice.replace("\\\\.\\", ""), "x": r.left, "y": r.top, "enum": len(out),
                    "w": r.right - r.left, "h": r.bottom - r.top, "primary": bool(mi.dwFlags & 1)})
        return True

    user32.EnumDisplayMonitors(None, None, MonitorEnumProc(cb), 0)
    out.sort(key=lambda m: (m["x"], m["y"]))
    return out


def monitor_at(x, y, mons=None):
    for m in mons or monitors():
        if m["x"] <= x < m["x"] + m["w"] and m["y"] <= y < m["y"] + m["h"]:
            return m
    return None


def process_windows(pid):
    """Visible top-level windows of a process: [{hwnd, title, x, y, w, h}]."""
    if not IS_WINDOWS or not pid:
        return []
    out = []

    def cb(hwnd, _):
        p = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            if r.right - r.left > 50 and r.bottom - r.top > 50:
                out.append({"hwnd": hwnd, "title": buf.value, "x": r.left, "y": r.top,
                            "w": r.right - r.left, "h": r.bottom - r.top})
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out


def move_window(hwnd, x, y, w, h, borderless=False):
    if not IS_WINDOWS:
        return False
    flags = SWP_NOZORDER | SWP_NOACTIVATE
    if borderless:
        style = user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
        user32.SetWindowLongPtrW(hwnd, GWL_STYLE, style & ~(WS_CAPTION | WS_THICKFRAME))
        flags |= SWP_FRAMECHANGED
    return bool(user32.SetWindowPos(hwnd, None, int(x), int(y), int(w), int(h), flags))


def make_click_through(hwnd, noactivate=True):
    """Overlay windows: never take mouse clicks or focus away from the sim."""
    if not IS_WINDOWS:
        return
    ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    ex |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
    if noactivate:
        ex |= WS_EX_NOACTIVATE
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex)


def foreground():
    return user32.GetForegroundWindow() if IS_WINDOWS else None


def restore_foreground(hwnd):
    if IS_WINDOWS and hwnd:
        user32.SetForegroundWindow(hwnd)


class HotkeyThread(threading.Thread):
    """Registers global hotkeys (they work while the sim has focus) and calls back on each press.

    Holding a key auto-repeats, so holding Ctrl+Alt+Num6 sweeps the view smoothly.
    """

    def __init__(self, bindings, callback):
        super().__init__(daemon=True)
        self.bindings = bindings  # {action: "ctrl+alt+num4"}
        self.callback = callback
        self.failed = []          # [(action, text, reason)]
        self.registered = []
        self.tid = None
        self.ready = threading.Event()

    def run(self):
        if not IS_WINDOWS:
            self.ready.set()
            return
        self.tid = kernel32.GetCurrentThreadId()
        actions = {}
        for i, (action, text) in enumerate(self.bindings.items(), start=1):
            if not text:
                continue
            try:
                mods, vk = parse_hotkey(text)
            except ValueError as e:
                self.failed.append((action, text, str(e)))
                continue
            if user32.RegisterHotKey(None, i, mods, vk):
                actions[i] = action
                self.registered.append((action, text))
            else:
                self.failed.append((action, text, "already used by another program"))
        self.ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in actions:
                try:
                    self.callback(actions[msg.wParam])
                except Exception:
                    pass
        for i in actions:
            user32.UnregisterHotKey(None, i)

    def stop(self):
        if IS_WINDOWS and self.tid:
            user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)
