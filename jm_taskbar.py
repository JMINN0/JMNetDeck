"""任务栏内嵌监控条。

顶层无边框窗口（WS_POPUP + TOPMOST + TOOLWINDOW + NOACTIVATE），普通 GDI 绘制，
直接盖在任务栏右侧。子窗口和分层窗口两种做法都试过，在这台 Win10 上都会被任务栏
自己的 ReBar 盖住，只有顶层窗口能稳定显示。

配置读 `.taskbar.json`，改完不用重启，下一次重绘自动生效。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import jm_sysmon
except Exception:
    jm_sysmon = None

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WM_PAINT = 0x000F
WM_TIMER = 0x0113
WM_ERASEBKGND = 0x0014
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
DT_LEFT = 0x0000
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
DT_NOPREFIX = 0x0800
TRANSPARENT = 1
FW_NORMAL = 400
DEFAULT_CHARSET = 1
CLEARTYPE_QUALITY = 5

CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".taskbar.json")

DEFAULT_CFG = {
    "enabled": True,
    "opacity": 100,
    "bg": "#1e1a16",
    "fg": "#e8eaed",
    "font_size": 14,
    "height": 30,
    "width": 440,
    "offset_right": 300,
    "items": ["cpu", "mem", "gpu", "gpu_temp", "net"],
}

ITEM_LABELS = {
    "cpu": "CPU", "cpu_freq": "CPU 频率", "mem": "内存",
    "gpu": "GPU", "gpu_temp": "GPU 温度", "gpu_clock": "GPU 频率",
    "net": "上下行", "disk": "磁盘",
}


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wt.HDC), ("fErase", wt.BOOL), ("rcPaint", RECT),
        ("fRestore", wt.BOOL), ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wt.HDC
user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(RECT), wt.UINT]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID]
user32.InvalidateRect.argtypes = [wt.HWND, ctypes.c_void_p, wt.BOOL]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wt.UINT]
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowW.restype = wt.HWND
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(RECT)]
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(RECT), wt.HBRUSH]
gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.CreateFontW.restype = wt.HFONT
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]


def parse_color(text, fallback=(30, 26, 22)):
    try:
        s = str(text).strip().lstrip("#")
        if len(s) == 3:
            s = "".join(c * 2 for c in s)
        return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    except Exception:
        return fallback


def rgb(r, g, b):
    return r | (g << 8) | (b << 16)


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        with open(CONFIG, encoding="utf-8") as f:
            user = json.load(f)
        if isinstance(user, dict):
            cfg.update(user)
    except Exception:
        pass
    return cfg


def blend(c1, c2, ratio):
    """ratio 1 = c1 全不透明，0 = 完全等于 c2（和任务栏融为一体）。"""
    return tuple(int(round(c1[i] * ratio + c2[i] * (1 - ratio))) for i in range(3))


def build_text(d, cfg):
    parts = []
    for key in cfg.get("items") or []:
        if key == "cpu" and d.get("cpu") is not None:
            parts.append("CPU %.0f%%" % d["cpu"])
        elif key == "cpu_freq" and d.get("cpu_freq"):
            parts.append("%.1fGHz" % (d["cpu_freq"] / 1000.0))
        elif key == "mem" and d.get("mem") is not None:
            parts.append("内存 %.0f%%" % d["mem"])
        elif key == "gpu" and d.get("gpu") is not None:
            parts.append("GPU %d%%" % d["gpu"])
        elif key == "gpu_temp" and d.get("gpu_temp") is not None:
            parts.append("%d°C" % d["gpu_temp"])
        elif key == "gpu_clock" and d.get("gpu_clock"):
            parts.append("%dMHz" % d["gpu_clock"])
        elif key == "net":
            parts.append("↓" + (jm_sysmon.fmt_speed(d.get("net_down")) if jm_sysmon else "-"))
            parts.append("↑" + (jm_sysmon.fmt_speed(d.get("net_up")) if jm_sysmon else "-"))
    return "   ".join(parts) if parts else "JM 工具箱"


class TaskbarStrip:
    def __init__(self):
        self.hwnd = None
        self.text = "JM 工具箱"
        self.cfg = load_cfg()
        self._cfg_mtime = 0
        self.font = None
        self.brush = None
        self._proc = WNDPROC(self._wndproc)

    def _cfg_changed(self):
        try:
            m = os.path.getmtime(CONFIG)
        except Exception:
            return False
        if m != self._cfg_mtime:
            self._cfg_mtime = m
            self.cfg = load_cfg()
            self._apply_style()
            return True
        return False

    def _apply_style(self):
        try:
            if self.font:
                gdi32.DeleteObject(self.font)
            if self.brush:
                gdi32.DeleteObject(self.brush)
            bg = parse_color(self.cfg.get("bg"), (30, 26, 22))
            taskbar = parse_color(self.cfg.get("taskbar_bg", "#1f1f1f"), (31, 31, 31))
            ratio = max(0.0, min(1.0, float(self.cfg.get("opacity", 100)) / 100.0))
            shown = blend(bg, taskbar, ratio)
            self.brush = gdi32.CreateSolidBrush(rgb(*shown))
            self.font = gdi32.CreateFontW(
                -int(self.cfg.get("font_size", 14)), 0, 0, 0, FW_NORMAL, 0, 0, 0,
                DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, "Microsoft YaHei UI")
            self._resize()
        except Exception:
            pass

    def _resize(self):
        try:
            tray = user32.FindWindowW("Shell_TrayWnd", None)
            if not tray or not self.hwnd:
                return
            r = RECT()
            user32.GetWindowRect(tray, ctypes.byref(r))
            h = min(max(int(self.cfg.get("height", 30)), 18), max(r.bottom - r.top, 18))
            w = int(self.cfg.get("width", 440))
            x = max(r.right - w - int(self.cfg.get("offset_right", 300)), 0)
            y = r.top + max((r.bottom - r.top - h) // 2, 0)
            user32.SetWindowPos(self.hwnd, 0, x, y, w, h, 0x0014 | 0x0010)  # NOSIZE? 用 SIZE
            user32.SetWindowPos(self.hwnd, 0, x, y, w, h, 0x0004 | 0x0010)  # NOZORDER|NOACTIVATE
        except Exception:
            pass

    def create(self):
        tray = user32.FindWindowW("Shell_TrayWnd", None)
        if not tray:
            raise RuntimeError("找不到任务栏")
        hinst = kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._proc
        cls.hInstance = hinst
        cls.lpszClassName = "JmTaskbarStrip"
        user32.RegisterClassW(ctypes.byref(cls))

        r = RECT()
        user32.GetWindowRect(tray, ctypes.byref(r))
        h = min(max(int(self.cfg.get("height", 30)), 18), max(r.bottom - r.top, 18))
        w = int(self.cfg.get("width", 440))
        x = max(r.right - w - int(self.cfg.get("offset_right", 300)), 0)
        y = r.top + max((r.bottom - r.top - h) // 2, 0)

        WS_EX_TOPMOST = 0x00000008
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000
        self.hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, "JmTaskbarStrip", "JM 监控",
            WS_POPUP | WS_VISIBLE, x, y, w, h, None, None, hinst, None)
        if not self.hwnd:
            raise RuntimeError("创建窗口失败 %s" % ctypes.get_last_error())
        self._apply_style()
        user32.SetTimer(self.hwnd, 1, 1000, None)
        user32.InvalidateRect(self.hwnd, None, True)
        return self

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            rc = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            local = RECT(0, 0, rc.right - rc.left, rc.bottom - rc.top)
            if self.brush:
                user32.FillRect(hdc, ctypes.byref(local), self.brush)
            gdi32.SetBkMode(hdc, TRANSPARENT)
            fg = parse_color(self.cfg.get("fg"), (232, 234, 237))
            gdi32.SetTextColor(hdc, rgb(*fg))
            if self.font:
                gdi32.SelectObject(hdc, self.font)
            text_rc = RECT(8, 0, local.right - 4, local.bottom)
            user32.DrawTextW(hdc, self.text, -1, ctypes.byref(text_rc),
                             DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_TIMER:
            self._cfg_changed()
            try:
                if jm_sysmon is not None:
                    self.text = build_text(jm_sysmon.sample(), self.cfg)
            except Exception:
                pass
            user32.InvalidateRect(hwnd, None, True)
            return 0
        if msg == WM_CLOSE:
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def run(self):
        if jm_sysmon is not None:
            try:
                self.text = build_text(jm_sysmon.sample(), self.cfg)
            except Exception:
                pass
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


def _wpf_strip_running():
    """C# 版 JmStrip.exe 在跑时，这份 Python 版直接让位，避免两条重叠。"""
    try:
        import psutil
        for p in psutil.process_iter(["name"]):
            if (p.info.get("name") or "").lower() == "jmstrip.exe":
                return True
    except Exception:
        pass
    return False


def main():
    cfg = load_cfg()
    if not cfg.get("enabled", True):
        return 0
    if _wpf_strip_running():
        return 0
    try:
        strip = TaskbarStrip().create()
    except Exception as exc:
        print("任务栏监控启动失败:", exc)
        return 1
    strip.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
