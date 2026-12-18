"""重启工具箱的服务进程。

由 `/app/update/restart` 以「分离进程」的方式拉起，不是服务的子进程，
所以服务被杀掉时它不受影响。

顺序：等一小会儿让 HTTP 响应先发出去 → 只杀指定 PID（不带 /t，避免连带杀掉自己
和别的子进程）→ 等端口真正释放 → 用固定端口重新启动 launcher.py → 等新版本起来
→ 写结果文件。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HOME = Path(__file__).resolve().parent
LOCK = HOME / ".update.lock"
RESULT = HOME / ".update-result.json"


def write_result(payload: dict) -> None:
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix=".update-result-", suffix=".tmp", dir=str(HOME))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, RESULT)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


_LOCK_OWNED = False


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        import psutil
        return bool(psutil.pid_exists(pid))
    except Exception:
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return False
            code = ctypes.c_ulong(0)
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok and code.value == 259)
        except Exception:
            return False


def release_own_lock() -> None:
    global _LOCK_OWNED
    if not _LOCK_OWNED:
        return
    try:
        with open(LOCK, encoding="utf-8") as f:
            info = json.load(f)
        if int(info.get("pid") or 0) == os.getpid():
            LOCK.unlink(missing_ok=True)
    except Exception:
        pass
    _LOCK_OWNED = False


def acquire_lock(target_pid: int, port: int) -> bool:
    """用 O_CREAT|O_EXCL 抢锁。已有活的 agent 就不重复启动。"""
    global _LOCK_OWNED
    if LOCK.exists():
        try:
            with open(LOCK, encoding="utf-8") as f:
                info = json.load(f)
            other = int(info.get("pid") or 0)
            if other and other != os.getpid() and _pid_alive(other):
                return False
        except Exception:
            pass
        try:
            LOCK.unlink()
        except Exception:
            pass
    try:
        fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "target": target_pid, "port": port,
                       "at": int(time.time() * 1000)}, f)
        _LOCK_OWNED = True
        return True
    except FileExistsError:
        return False
    except Exception:
        return True


def port_free(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _base_url(port: int) -> str:
    """主端口有证书就是 HTTPS，没有就是 HTTP。不要猜。"""
    cert = HOME / "data" / "tls" / "jm-server.crt"
    key = HOME / "data" / "tls" / "jm-server.key"
    if cert.is_file() and key.is_file():
        return f"https://127.0.0.1:{port}"
    return f"http://127.0.0.1:{port}"


def fetch_version(port: int, timeout: float = 2.0):
    """只探目标端口。返回 /app/version 的字典，失败返回 None。"""
    import ssl
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    url = _base_url(port) + "/app/version"
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=ctx) as r:
            if r.status != 200:
                return None
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def api_ok(port: int, started_at_ms: int, timeout: float = 2.0) -> bool:
    """服务回来了，而且是一个新进程（started_at 不早于本次重启开始时间）。"""
    data = fetch_version(port, timeout)
    if not data:
        return False
    try:
        return int(data.get("started_at") or 0) >= started_at_ms - 500
    except Exception:
        return False


def main() -> int:
    pid = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 2356
    started = int(time.time() * 1000)

    write_result({"state": "running", "pid": pid, "port": port, "at": started})
    if not acquire_lock(pid, port):
        write_result({"state": "skipped", "reason": "another-agent-running",
                      "at": int(time.time() * 1000)})
        return 4
    time.sleep(1.5)

    # 只杀传进来的那一个 PID，不做任何全局扫描。
    # 之前按「命令行里含 launcher.py」扫，会误杀编辑器、测试、甚至调用方的 shell。
    if pid:
        subprocess.run(
            ["taskkill", "/f", "/pid", str(pid)],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    deadline = time.time() + 20
    while time.time() < deadline and not port_free(port):
        time.sleep(0.4)

    if not port_free(port):
        write_result({"state": "failed", "reason": "port-busy", "port": port,
                      "at": int(time.time() * 1000)})
        return 2

    env = os.environ.copy()
    env["JM_PORT"] = str(port)
    py = HOME / "python" / "python.exe"
    if not py.is_file():
        py = Path(sys.executable)
    log = open(HOME / "update_restart.log", "a", encoding="utf-8")
    subprocess.Popen(
        [str(py), str(HOME / "launcher.py")],
        cwd=str(HOME),
        env=env,
        stdout=log,
        stderr=log,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        close_fds=True,
    )

    deadline = time.time() + 60
    while time.time() < deadline:
        if api_ok(port, started, 2.0):
            write_result({"state": "ok", "port": port, "started": started,
                          "at": int(time.time() * 1000)})
            return 0
        time.sleep(1.0)

    write_result({"state": "failed", "reason": "not-responding", "port": port,
                  "at": int(time.time() * 1000)})
    return 3


if __name__ == "__main__":
    try:
        code = main()
    finally:
        release_own_lock()
    sys.exit(code)
