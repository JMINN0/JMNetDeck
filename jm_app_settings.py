#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工具箱启动设置（开机自启动 / 启动时跳转网页）。

设置写在项目根目录 app_settings.json，和 config.json 放在一起。
开机自启动另外落到 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run，
值名 JMToolbox；读设置时以注册表实际状态为准，避免文件说开着、系统里没有。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

HOME = Path(__file__).resolve().parent
SETTINGS_FILE = HOME / "app_settings.json"

# 【20261202 目录改造】开机自启该用哪个 exe
#
# 目录结构：
#   <项目根>\JMNetDeck.exe          ← 发布结构的门面，开机自启该用这个
#   <项目根>\app\shell\JMNetDeck.exe ← 外壳副本（开发结构遗留）
#
# 两份都能启动，但走的路径不同：
#   根目录那份  ResolveHome 先查 <根>\app\ 有 启动服务器.bat → 命中发布结构
#   shell 那份  ResolveHome 先查 <app>\shell\app\ 不存在 → 往上层找到 <app>
#
# 实测日志差别：
#   ResolveHome: 检查 ...\app\shell\app -> False
#   ResolveHome: 命中上级目录 -> ...\app
#
# 优先用根目录那份，语义更清楚，也少一次失败查找。
_PROJECT_ROOT = HOME.parent
_APP_EXE_CANDIDATES = [
    _PROJECT_ROOT / "JMNetDeck.exe",      # 发布结构（优先）
    HOME / "shell" / "JMNetDeck.exe",     # 开发结构
]
APP_EXE = next((p for p in _APP_EXE_CANDIDATES if p.is_file()),
               _APP_EXE_CANDIDATES[0])
START_BAT = HOME / "启动服务器.bat"

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "JMToolbox"

DEFAULTS = {
    "autostart": False,
    "open_browser_on_start": False,
    "startup_mode": "full",   # full=硬件监控+网络工具箱；strip=只启动硬件监控（轻量）
}


def _as_bool(value, fallback=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    try:
        return bool(int(value))
    except Exception:
        return fallback


def _read_file():
    data = dict(DEFAULTS)
    try:
        if SETTINGS_FILE.is_file():
            raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                for key, default in DEFAULTS.items():
                    if key not in raw:
                        continue
                    if key == "startup_mode":
                        mode = str(raw[key] or "").strip().lower()
                        data[key] = "strip" if mode == "strip" else "full"
                    else:
                        data[key] = _as_bool(raw[key], default)
    except Exception:
        pass
    return data


def _write_file(data):
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".jm-settings-", suffix=".tmp", dir=str(HOME))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SETTINGS_FILE)
        return True
    except Exception:
        if tmp:
            try:
                os.unlink(tmp)
            except Exception:
                pass
        return False


def autostart_registered():
    """注册表里有没有 JMToolbox 这一项。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            try:
                winreg.QueryValueEx(key, RUN_VALUE)
                return True
            except FileNotFoundError:
                return False
    except Exception:
        return False


def autostart_command():
    """按启动模式返回注册表命令：full=桌面 app，strip=JmStrip --standalone。"""
    mode = _read_file().get("startup_mode", "full")
    strip_exe = HOME / "shell" / "JmStrip.exe"
    if mode == "strip" and strip_exe.is_file():
        return '"' + str(strip_exe) + '" --standalone'
    if APP_EXE.is_file():
        return '"' + str(APP_EXE) + '"'
    if START_BAT.is_file():
        return 'cmd /c "' + str(START_BAT) + '"'
    return ""


def set_autostart(enabled):
    """写/删 HKCU Run。返回 (ok, message, command)。"""
    try:
        import winreg
    except Exception as exc:  # pragma: no cover - 非 Windows
        return False, "当前系统没有 winreg：%s" % exc, ""

    if enabled:
        command = autostart_command()
        if not command:
            return False, "找不到 shell\\JMNetDeck.exe 或 启动服务器.bat", ""
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
            return True, "已写入开机自启动", command
        except Exception as exc:
            return False, "写注册表失败：%s" % exc, command

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, RUN_VALUE)
        return True, "已取消开机自启动", ""
    except FileNotFoundError:
        return True, "本来就没有开机自启动", ""
    except Exception as exc:
        return False, "删除注册表值失败：%s" % exc, ""


def load():
    """返回给前端/启动流程用的设置；autostart 以注册表为准。"""
    data = _read_file()
    data["autostart"] = autostart_registered()
    return data


def save(autostart=None, open_browser_on_start=None, startup_mode=None):
    """保存设置。autostart 同时写注册表；启动模式变了也要重写注册表命令。"""
    data = _read_file()
    message = ""

    if startup_mode is not None:
        mode = str(startup_mode).strip().lower()
        data["startup_mode"] = "strip" if mode == "strip" else "full"

    if open_browser_on_start is not None:
        data["open_browser_on_start"] = _as_bool(open_browser_on_start, False)

    # 先写文件，autostart_command() 才会读到新的 startup_mode。
    if not _write_file(data):
        return False, "写 app_settings.json 失败", load()

    if autostart is not None:
        want = _as_bool(autostart, False)
        ok, message, _command = set_autostart(want)
        if not ok:
            return False, message, load()
    elif startup_mode is not None and autostart_registered():
        # 自启动已开、只改模式：把 Run 里的命令重写成当前模式。
        ok, message, _command = set_autostart(True)
        if not ok:
            return False, message, load()

    if not message:
        message = "设置已保存"
    return True, message, load()


def open_browser_on_start():
    """启动流程是否要自动打开浏览器；默认关闭。"""
    return bool(_read_file().get("open_browser_on_start", False))
