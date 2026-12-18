#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务栏监控条的启动/停止/重启。

tray_app、launcher、配置接口都走这一份，避免三处路径或进程判断不一致。
优先 shell\\JmStrip.exe（WPF 版），没有 exe 才退回 jm_taskbar.py。
enabled:false 也照常启动：exe 读配置后自己隐藏，等用户再打开时不用重启。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

HOME = Path(__file__).resolve().parent
STRIP_EXE = HOME / "shell" / "JmStrip.exe"
STRIP_PY = HOME / "jm_taskbar.py"
PYW = HOME / "python" / "pythonw.exe"
CFG_FILE = HOME / ".taskbar.json"
MODE_FILE = HOME / ".jm_strip_mode"
CMD_FILE = HOME / ".jm_strip_cmd"

_DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def _strip_pids():
    """当前项目监控条进程 PID（只认本项目 exe 路径或 jm_taskbar.py 命令行）。
    【20261121】先按进程名过滤，只对 jmstrip/python 读 exe/cmdline；
    原来给每个进程都取 exe+cmdline，实测一次 1.1 秒，启动自检热启动都会被拖慢。
    """
    try:
        import psutil
    except Exception:
        return []
    me = os.getpid()
    exe_want = str(STRIP_EXE).lower()
    out = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            pid = p.info["pid"]
            if pid == me:
                continue
            name = (p.info.get("name") or "").lower()
            if name == "jmstrip.exe":
                try:
                    exe = (p.exe() or "").lower()
                except Exception:
                    exe = ""
                if (not exe) or exe == exe_want:
                    out.append(pid)
            elif name in ("python.exe", "pythonw.exe"):
                argv = p.cmdline() or []
                if any(str(a).lower().endswith("jm_taskbar.py") for a in argv):
                    out.append(pid)
        except Exception:
            continue
    return out


def strip_running():
    return bool(_strip_pids())


def strip_mode():
    """当前监控条模式：lite / full。没有标记文件时按 full 处理。"""
    try:
        if MODE_FILE.is_file():
            return (MODE_FILE.read_text(encoding="utf-8", errors="ignore") or "").strip().lower()
    except Exception:
        pass
    return "full"


def start_strip():
    """已经有条就什么都不做；轻量条在完整工具箱启动时升级成完整条。"""
    if strip_running():
        if strip_mode() == "lite":
            # 开机只跑轻量条，用户后来打开了完整工具箱：换成支持任务栏编辑的完整条。
            stop_strip()
        else:
            return False
    if not CFG_FILE.is_file():
        # 没配置时 exe 自己会用默认值，仍然启动
        pass
    try:
        if STRIP_EXE.is_file():
            subprocess.Popen(
                [str(STRIP_EXE)],
                cwd=str(HOME),
                creationflags=_DETACHED,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
    except Exception:
        pass
    try:
        pyw = PYW if PYW.is_file() else Path(sys.executable)
        subprocess.Popen(
            [str(pyw), str(STRIP_PY)],
            cwd=str(HOME),
            creationflags=_DETACHED,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


def stop_strip(timeout=4.0):
    """结束监控条并等它真的退出，避免新进程撞上旧实例的互斥锁。"""
    pids = _strip_pids()
    if not pids:
        return []
    for pid in pids:
        try:
            import psutil
            psutil.Process(pid).kill()
        except Exception:
            try:
                subprocess.run(["taskkill", "/f", "/t", "/pid", str(pid)],
                               capture_output=True, timeout=3,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            except Exception:
                pass
    deadline = time.time() + max(0.5, float(timeout))
    while time.time() < deadline:
        if not _strip_pids():
            break
        time.sleep(0.1)
    return pids


def restart_strip():
    """改完配置用：先彻底停掉，再按当前 .taskbar.json 拉起来。"""
    stop_strip()
    return start_strip()


def write_strip_cmd(command):
    """原子写一条监控条命令（JmStrip 的 guard 定时检查并消费）。"""
    path = CMD_FILE
    tmp = path.with_name(path.name + ".tmp")
    payload = "%s\n%d\n" % (str(command or "").strip(), int(time.time() * 1000))
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(payload)
    os.replace(tmp, path)


def request_open_settings():
    """请求 JmStrip 打开“当前模式”的右键设置窗口；没在运行就先拉起完整监控条。"""
    try:
        if not STRIP_EXE.is_file():
            return False, "当前没有 JmStrip.exe，无法打开硬件监控设置"
        started = False
        try:
            started = bool(start_strip())
        except Exception:
            started = False
        # start_strip 在“本来就在运行”时返回 False；刚 Popen 时进程列表可能还没刷出来。
        # 只要 Popen 成功(started=True) 或旧进程还在，就写命令文件；新进程 guard 会消费它。
        if not started and not strip_running():
            for _ in range(12):
                time.sleep(0.1)
                if strip_running():
                    break
        if not started and not strip_running():
            return False, "监控条没有在运行，也没能启动"
        write_strip_cmd("open-settings")
        # 等 JmStrip 的 guard 消费并删除命令文件，确认真的收到（防止旧 exe 不认命令却返回“已打开”）
        deadline = time.time() + 2.5
        while time.time() < deadline:
            if not CMD_FILE.exists():
                return True, "已打开硬件监控设置"
            time.sleep(0.08)
        try:
            CMD_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        return False, "监控条没有响应，请确认 JmStrip 已更新并重启"
    except Exception as exc:
        return False, "打开硬件监控设置失败：%s" % exc
