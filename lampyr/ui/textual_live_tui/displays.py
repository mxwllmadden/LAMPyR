"""Windows monitor selection, before OpenCV can take foreground focus."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass


@dataclass(frozen=True)
class LiveDisplays:
    terminal_hwnd: int
    tui_bounds: tuple[int, int, int, int]
    preview_bounds: tuple[int, int, int, int] | None

    def focus_tui(self):
        user32 = ctypes.windll.user32
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow(self.terminal_hwnd)


def find_live_displays():
    """Use the launch terminal's monitor, not ConPTY's hidden console window.

    Bounds are (left, top, width, height) in virtual-desktop coordinates. Capture
    the foreground window before creating any preview windows. Placement is fixed
    for this launch; move the terminal to its intended monitor before launching.
    """
    user32 = ctypes.windll.user32
    # Keep Win32 bounds in physical pixels, including mixed-DPI/negative origins.
    user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    terminal = user32.GetForegroundWindow()
    if not terminal:
        raise RuntimeError('Cannot identify the launch terminal; launch from a focused Windows Terminal')
    terminal_monitor = user32.MonitorFromWindow(terminal, 2)  # MONITOR_DEFAULTTONEAREST

    class MONITORINFO(ctypes.Structure):
        _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT),
                    ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD)]

    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM,
    )
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                          callback_type, wintypes.LPARAM]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL
    monitors = []
    errors = []

    @callback_type
    def collect(monitor, hdc, rect, data):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            errors.append('Cannot read monitor bounds')
            return False
        r = info.rcMonitor
        monitors.append((monitor, (r.left, r.top, r.right - r.left, r.bottom - r.top),
                         bool(info.dwFlags & 1)))  # MONITORINFOF_PRIMARY
        return True

    if not user32.EnumDisplayMonitors(None, None, collect, 0) or errors:
        raise RuntimeError('Cannot enumerate live-mode monitors')
    tui = next((bounds for handle, bounds, primary in monitors if handle == terminal_monitor), None)
    if tui is None:
        raise RuntimeError('Cannot identify the launch terminal monitor')
    others = [(not primary, bounds) for handle, bounds, primary in monitors
              if handle != terminal_monitor]
    # With more than two monitors prefer the primary display, then desktop order.
    preview = min(others)[1] if others else None
    return LiveDisplays(terminal, tui, preview)
