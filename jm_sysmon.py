"""本机监控采样：CPU、内存、网速、显卡。

给托盘提示用，也可以给网页端读。只依赖 psutil，显卡部分调 nvidia-smi，
没有 NVIDIA 显卡就自动跳过，不报错。
"""

from __future__ import annotations

import shutil
import subprocess
import threading
import time

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None

_LOCK = threading.Lock()
_LAST = {"ts": 0.0, "sent": 0, "recv": 0}
_GPU_CACHE = {"ts": 0.0, "value": None}
_GPU_TTL = 2.0

# 第一次 cpu_percent 只是打点，会返回 0。模块导入时先打一次，
# 这样接口和托盘的第一次采样就是有意义的数字。
if psutil is not None:
    try:
        psutil.cpu_percent(interval=None)
    except Exception:
        pass


def _read_gpu():
    """用 nvidia-smi 读显卡。没有就返回 None。"""
    now = time.time()
    with _LOCK:
        if now - _GPU_CACHE["ts"] < _GPU_TTL and _GPU_CACHE["value"] is not None:
            return _GPU_CACHE["value"]
    exe = shutil.which("nvidia-smi") or "nvidia-smi"
    try:
        # Windows 上不加 CREATE_NO_WINDOW，每次调用都会闪一个黑色控制台窗口
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        info = None
        if flags:
            info = subprocess.STARTUPINFO()
            info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            info.wShowWindow = 0
        out = subprocess.run(
            [exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,clocks.gr",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3,
            creationflags=flags, startupinfo=info,
        )
        line = (out.stdout or "").strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        value = {
            "name": parts[0],
            "util": int(float(parts[1])),
            "mem_used": int(float(parts[2])),
            "mem_total": int(float(parts[3])),
            "temp": int(float(parts[4])),
            "clock": int(float(parts[5])),
        }
    except Exception:
        value = None
    with _LOCK:
        _GPU_CACHE["ts"] = now
        _GPU_CACHE["value"] = value
    return value


def sample() -> dict:
    data = {
        "cpu": None, "mem": None, "mem_used": None, "mem_total": None,
        "cpu_freq": None, "net_up": None, "net_down": None,
        "gpu": None, "gpu_mem": None, "gpu_mem_total": None,
        "gpu_temp": None, "gpu_clock": None, "ts": int(time.time() * 1000),
    }
    if psutil is None:
        return data

    try:
        data["cpu"] = round(psutil.cpu_percent(interval=None), 1)
    except Exception:
        pass
    try:
        vm = psutil.virtual_memory()
        data["mem"] = round(vm.percent, 1)
        data["mem_used"] = int(vm.used // (1024 * 1024))
        data["mem_total"] = int(vm.total // (1024 * 1024))
    except Exception:
        pass
    try:
        freq = psutil.cpu_freq()
        if freq and freq.current:
            data["cpu_freq"] = int(freq.current)
    except Exception:
        pass

    try:
        io = psutil.net_io_counters()
        now = time.time()
        with _LOCK:
            last_ts = _LAST["ts"]
            last_sent = _LAST["sent"]
            last_recv = _LAST["recv"]
            _LAST.update({"ts": now, "sent": io.bytes_sent, "recv": io.bytes_recv})
        if last_ts > 0:
            span = max(now - last_ts, 0.001)
            data["net_up"] = max(int((io.bytes_sent - last_sent) / span), 0)
            data["net_down"] = max(int((io.bytes_recv - last_recv) / span), 0)
        else:
            data["net_up"] = 0
            data["net_down"] = 0
    except Exception:
        pass

    gpu = _read_gpu()
    if gpu:
        data["gpu"] = gpu["util"]
        data["gpu_mem"] = gpu["mem_used"]
        data["gpu_mem_total"] = gpu["mem_total"]
        data["gpu_temp"] = gpu["temp"]
        data["gpu_clock"] = gpu["clock"]
        data["gpu_name"] = gpu["name"]
    return data


def fmt_speed(value) -> str:
    if value is None:
        return "-"
    v = float(value)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if v < 1024 or unit == "GB/s":
            return f"{v:.0f} {unit}" if unit == "B/s" else f"{v:.1f} {unit}"
        v /= 1024
    return "-"


def tooltip(data: dict, limit: int = 120) -> str:
    parts = ["JM工具箱"]
    if data.get("cpu") is not None:
        parts.append(f"CPU {data['cpu']:.0f}%")
    if data.get("mem") is not None:
        parts.append(f"内存 {data['mem']:.0f}%")
    if data.get("gpu") is not None:
        parts.append(f"GPU {data['gpu']}%")
    if data.get("gpu_temp") is not None:
        parts.append(f"{data['gpu_temp']}°C")
    if data.get("net_down") is not None:
        parts.append(f"↓{fmt_speed(data['net_down'])}")
    if data.get("net_up") is not None:
        parts.append(f"↑{fmt_speed(data['net_up'])}")
    text = " | ".join(parts)
    return text[:limit]


def start_tray_updater(get_icon, interval: float = 2.0):
    """起一个后台线程，定期把监控数据写进托盘提示。返回线程对象。"""
    def loop():
        # 第一次调用 cpu_percent 只是打点，先跑一次丢掉
        try:
            if psutil is not None:
                psutil.cpu_percent(interval=None)
        except Exception:
            pass
        while True:
            try:
                icon = get_icon()
                if icon is not None:
                    data = sample()
                    try:
                        icon.title = tooltip(data)
                    except Exception:
                        pass
            except Exception:
                pass
            time.sleep(interval)

    th = threading.Thread(target=loop, name="jm-sysmon", daemon=True)
    th.start()
    return th
