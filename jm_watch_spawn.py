"""看门狗：记录新出现的控制台类进程，用来抓「疯狂弹窗」的源头。

每 2 秒扫一次进程表，发现新的 cmd / powershell / pwsh / conhost / WindowsTerminal /
python / node 之类，就把「进程名 + PID + 父进程名 + 命令行前 120 字 + 有没有窗口」
写进 spawn.log。只记录，不杀任何东西。

单独运行：pythonw jm_watch_spawn.py
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import psutil
except Exception:
    psutil = None

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "spawn.log")
INTERESTING = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe", "windowsterminal.exe",
    "python.exe", "pythonw.exe", "node.exe", "jmstrip.exe", "wscript.exe", "cscript.exe",
}
MAX_LINES = 5000


def has_window(pid: int) -> bool:
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        found = [False]

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def cb(hwnd, _):
            pid_ref = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_ref))
            if pid_ref.value == pid and user32.IsWindowVisible(hwnd):
                found[0] = True
                return False
            return True

        user32.EnumWindows(cb, 0)
        return found[0]
    except Exception:
        return False


def trim_log():
    try:
        if os.path.getsize(LOG) > 2 * 1024 * 1024:
            with open(LOG, encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()[-MAX_LINES:]
            with open(LOG, "w", encoding="utf-8", newline="\n") as f:
                f.writelines(lines)
    except Exception:
        pass


def main():
    if psutil is None:
        print("缺少 psutil")
        return 1
    seen = set()
    for p in psutil.process_iter(["pid"]):
        seen.add(p.info["pid"])
    with open(LOG, "a", encoding="utf-8", newline="\n") as f:
        f.write("\n=== 看门狗启动 %s ===\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
    while True:
        try:
            now = time.strftime("%H:%M:%S")
            for p in psutil.process_iter(["pid", "name", "cmdline", "ppid"]):
                pid = p.info["pid"]
                if pid in seen:
                    continue
                seen.add(pid)
                name = (p.info.get("name") or "").lower()
                if name not in INTERESTING:
                    continue
                try:
                    parent = psutil.Process(p.info.get("ppid") or 0).name()
                except Exception:
                    parent = "?"
                cmd = " ".join(p.info.get("cmdline") or [])[:120]
                line = "%s  pid=%s  %s  parent=%s  win=%s  %s\n" % (
                    now, pid, name, parent, "Y" if has_window(pid) else "n", cmd)
                with open(LOG, "a", encoding="utf-8", newline="\n") as f:
                    f.write(line)
            # 清掉已经退出的 pid，避免集合无限增长
            alive = {p.pid for p in psutil.process_iter(["pid"])}
            seen &= alive
            trim_log()
        except Exception:
            pass
        time.sleep(2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
