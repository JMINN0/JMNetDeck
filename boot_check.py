#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
JMNetDeck - 前台检修与进程握手 v2（体检+自动修补+计时）
Gemini方案：importlib.metadata直读法（毫秒级依赖检查）
红队 [78] 约束：离线检查优先；修补总预算25s；日志UTF-8覆盖写；before/after记录；
               自带python缺失时只提示不向系统python装包；venv失效改名隔离不删除。
"""
import os
import sys

os.environ['PYTHONNOUSERSITE'] = '1'
os.environ['PYTHONDONTWRITEBYTECODE'] = '0'

# 【20260920】嵌入版 python 的 sys.path 不含脚本目录, 显式加入以便 import tray_app（进程清理用）
_base_dir = os.path.dirname(os.path.abspath(__file__))
if _base_dir not in sys.path:
    sys.path.insert(0, _base_dir)

import time
import json
import shutil
import subprocess
import socket
import re
import threading
from pathlib import Path

os.system("")  # 激活ANSI引擎

COLOR_GREEN = "\033[92m"
COLOR_YELLOW = "\033[93m"
COLOR_RED = "\033[91m"
COLOR_CYAN = "\033[96m"
COLOR_RESET = "\033[0m"

base_dir = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(base_dir, "python", "python.exe")
PYW = os.path.join(base_dir, "python", "pythonw.exe")
BUNDLED_PY_OK = os.path.exists(PY)
if not BUNDLED_PY_OK:
    PY = sys.executable
if not os.path.exists(PYW):
    PYW = PY.replace("python.exe", "pythonw.exe")

PORT_FILE = Path(base_dir) / ".jm_port"
STATE_FILE = Path(base_dir) / ".jm_state.json"
TLS_CERT = Path(base_dir) / "data" / "tls" / "jm-server.crt"
LOCAL_HTTP_PORT = 2357
LOG_FILE = Path(base_dir) / "启动自检.log"               # 最近一次（覆盖写，直接发这个）
LOG_HISTORY = Path(base_dir) / "启动自检_历史.log"        # 最近 10 次摘要
LOG_PROBLEMS = Path(base_dir) / "启动自检_问题.log"       # 出问题才追加，永久保留（可手动删）
DEFAULT_PORT = 2356
CREATE_NO_WINDOW = 0x08000000
REPAIR_BUDGET_SEC = 25.0          # [78] 自动修补总时长封顶
SKIP_AUTO_OPEN = False            # 【20260917】复用已有服务时不再自动开浏览器（避免多开标签页产生重复“在线”痕迹）
FRESH_MODE = False                # 【20261121】--fresh 或 JM_FRESH=1 时强制清理重启，忽略复用
HEALTH_BUDGET_SEC = 0.8           # 【20261121】热启动复用判定：/app/version 必须在此预算内返回 200
BOOT_VERSION = "2.4"              # 【20261121】端口为本项目服务且健康检查通过时直接复用，不再杀掉重开
BOOT_LOCK = Path(base_dir) / ".jm_boot_check.lock"
BOOT_LOCK_STALE_SEC = 60
BOOT_WAIT_SEC = 20
# 【79】导入名映射：requirements 包名 → 实际 import 名（缺省同名）
IMPORT_NAME_MAP = {
    "pillow": "PIL",
    "imageio-ffmpeg": "imageio_ffmpeg",
    "python-multipart": "multipart",
    "pystray": "pystray",
    "websockets": "websockets",
    "aiofiles": "aiofiles",
    "setuptools": None,  # 无运行时导入价值，跳过抽检
}


def _critical_imports_from_requirements():
    """【79】从 requirements.txt 推导关键包导入清单（带映射），解析失败回退硬编码"""
    fallback = ["fastapi", "uvicorn", "psutil", "PIL", "requests", "websockets"]
    try:
        req = os.path.join(base_dir, "requirements.txt")
        if not os.path.exists(req):
            return fallback
        names = []
        for line in open(req, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pkg = re.split(r'[=<>\[~]', line)[0].strip().lower()
            if not pkg:
                continue
            imp = IMPORT_NAME_MAP.get(pkg, pkg.replace("-", "_"))
            if imp and imp not in names:
                names.append(imp)
        return names or fallback
    except Exception:
        return fallback

RESULTS = []                      # (phase, task, status, detail, ms)
FIXES = []                        # before/after 修补记录
REPAIR_LOG = []


def record(task, status, detail="", ms=None, phase="offline"):
    RESULTS.append({"phase": phase, "task": task, "status": status, "detail": detail, "ms": ms})
    color = {"OK": COLOR_GREEN, "FIXED": COLOR_GREEN, "WARN": COLOR_YELLOW, "FAIL": COLOR_RED, "CHECKING": COLOR_YELLOW}.get(status, COLOR_RESET)
    t = ("[%4dms] " % ms) if isinstance(ms, (int, float)) else ""
    print(f"[{color}{status}{COLOR_RESET}] {t}{task}" + (f" — {detail}" if detail else ""))
    sys.stdout.flush()


def record_fix(before, after, task):
    FIXES.append({"task": task, "before": before, "after": after})
    print(f"        {COLOR_CYAN}[修补]{COLOR_RESET} {task}: {before} -> {after}")
    sys.stdout.flush()


def print_header():
    print(f"{COLOR_CYAN}========================================")
    print(f"     JMNetDeck 启动检测 v2（自动修补）")
    print(f"========================================{COLOR_RESET}\n")


# ---------------- 离线检查（不做网络动作） ----------------

def check_python(repair_allowed):
    t0 = time.time()
    if BUNDLED_PY_OK:
        record("自带 Python", "OK", os.path.relpath(PY, base_dir), int((time.time() - t0) * 1000))
        return True
    record("自带 Python", "WARN", "缺少 python 目录（文件夹可能不完整）。已回退到系统 Python 启动；不会自动向系统环境安装依赖。建议重新解压完整包。", int((time.time() - t0) * 1000))
    return False


def check_writable():
    t0 = time.time()
    probe = os.path.join(base_dir, ".jm_writetest.tmp")
    try:
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
        record("目录可写", "OK", "", int((time.time() - t0) * 1000))
        return True
    except Exception as e:
        record("目录可写", "FAIL", f"无法写入程序目录（{e}）。请把工具箱移到可写目录（如 D:\\工具箱）或以管理员运行。", int((time.time() - t0) * 1000))
        return False


def check_disk():
    t0 = time.time()
    try:
        free = shutil.disk_usage(base_dir).free
        if free < 500 * 1024 * 1024:
            record("磁盘空间", "WARN", f"剩余 {free / 1048576:.0f} MB，空间偏低可能影响录像/缓存", int((time.time() - t0) * 1000))
        else:
            record("磁盘空间", "OK", f"剩余 {free / 1073741824:.1f} GB", int((time.time() - t0) * 1000))
    except Exception as e:
        record("磁盘空间", "WARN", str(e)[:60], int((time.time() - t0) * 1000))


def check_path_len():
    t0 = time.time()
    n = len(base_dir)
    if n > 180:
        record("路径长度", "WARN", f"程序路径较长（{n} 字符），过深可能导致个别组件异常，建议放在浅目录", int((time.time() - t0) * 1000))
    else:
        record("路径长度", "OK", "", int((time.time() - t0) * 1000))


def read_port_file():
    try:
        if PORT_FILE.exists():
            return int(PORT_FILE.read_text().strip())
    except Exception:
        pass
    return None


def _probe_is_jm_service(port):
    """标识探测：请求公开接口 password_status，能返回 password_set 字段=本项目服务"""
    try:
        # 【20261219 提速】等待启动的轮询里，端口还没监听时不做注定失败的 HTTP 请求，
        # 避免每轮被连接超时拖慢；服务一监听就能立刻探测成功。
        if not (_probe_tcp("127.0.0.1", LOCAL_HTTP_PORT) or _probe_tcp("::1", LOCAL_HTTP_PORT) or _probe_tcp("127.0.0.1", port)):
            return False
        import urllib.request as _ur
        with _ur.urlopen(f"{local_http_base(port)}/transfer/password_status", timeout=0.8) as r:
            body = r.read(400).decode("utf-8", "ignore")
            return ('"password_set"' in body)
    except Exception:
        return False


def _health_ok(port, budget=HEALTH_BUDGET_SEC):
    """【20261121】复用前的健康检查：/app/version 在预算内返回 200。
    先打 TLS 模式下后开的本机 HTTP 端口 2357，再退回服务端口本身。
    返回 (ok, detail)。"""
    import urllib.request as _ur
    t0 = time.time()
    urls = [local_http_base(LOCAL_HTTP_PORT) + "/app/version"]
    if port != LOCAL_HTTP_PORT:
        urls.append(local_http_base(port) + "/app/version")
    last = "未发出请求"
    for u in urls:
        left = budget - (time.time() - t0)
        if left <= 0.05:
            break
        try:
            with _ur.urlopen(_ur.Request(u, headers={"Cache-Control": "no-store"}), timeout=left) as r:
                if r.status == 200:
                    return True, f"{u} 200"
                last = f"{u} HTTP {r.status}"
        except Exception as e:
            last = f"{u} {str(e)[:60]}"
    return False, last


def check_port_occupancy():
    """【81】端口快检三分法：本项目服务=OK复用；其它程序=明确提示备用端口；并优先读 .jm_port
    返回 'free' | 'ours' | 'other'"""
    t0 = time.time()
    port_file = read_port_file()
    target = port_file or DEFAULT_PORT
    # 【20261219 提速】Windows 上对未监听的本地端口 connect_ex 会等满超时（实测 300ms）。
    # 直接尝试 bind 目标端口：能绑上就是空闲（约 1ms），失败再走原来的识别逻辑。
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    free_now = False
    try:
        s.bind(("127.0.0.1", target))
        free_now = True
    except OSError:
        free_now = False
    finally:
        try:
            s.close()
        except Exception:
            pass
    if free_now:
        record("端口检查", "OK", f"{target} 空闲", int((time.time() - t0) * 1000))
        return "free"
    if _probe_is_jm_service(target):
        record("端口检查", "OK", f"{target} 已有本工具箱服务在运行（本次复用，无需重启）", int((time.time() - t0) * 1000))
        return "ours"
    time.sleep(0.5)
    if _probe_is_jm_service(target):
        record("端口检查", "OK", f"{target} 已有本工具箱服务在运行（本次复用，无需重启）", int((time.time() - t0) * 1000))
        return "ours"
    alt = DEFAULT_PORT + 1
    record("端口检查", "WARN", f"{target} 被占用（未能识别为本工具箱，可能是其它程序或工具箱正在启动），启动时以结尾 URL 为准（若自动切换则为 {alt}，请不要照旧地址访问）", int((time.time() - t0) * 1000))
    return "other"


def check_venv_health(base):
    """返回 (status, reason)  status: none|ok|dead"""
    vd = os.path.join(base, ".venv")
    if not os.path.isdir(vd):
        return ("none", None)
    py = os.path.join(vd, "Scripts", "python.exe")
    if not os.path.exists(py):
        return ("dead", "缺少 .venv\\Scripts\\python.exe")
    cfg = os.path.join(vd, "pyvenv.cfg")
    if not os.path.exists(cfg):
        return ("dead", "缺少 pyvenv.cfg")
    home = None
    try:
        for line in open(cfg, encoding="utf-8", errors="ignore"):
            if line.strip().lower().startswith("home"):
                home = line.split("=", 1)[1].strip()
                break
    except Exception:
        return ("dead", "pyvenv.cfg 读取失败")
    if home and not os.path.isdir(home):
        return ("dead", f"指向的 Python 目录不存在: {home}")
    return ("ok", None)


def check_venv():
    t0 = time.time()
    status, reason = check_venv_health(base_dir)
    ms = int((time.time() - t0) * 1000)
    if status == "none":
        record("开发环境(.venv)", "OK", "无 .venv（使用自带 Python，正常）", ms)
        return
    if status == "ok":
        record("开发环境(.venv)", "OK", "", ms)
        return
    # dead → 改名隔离（不删除；失败不中断启动）
    stamp = time.strftime("%Y%m%d_%H%M%S")
    dst = os.path.join(base_dir, f".venv.dead_{stamp}")
    idx = 1
    while os.path.exists(dst):
        idx += 1
        dst = os.path.join(base_dir, f".venv.dead_{stamp}_{idx}")
    try:
        os.rename(os.path.join(base_dir, ".venv"), dst)
        record_fix(f".venv 失效（{reason}）", f"已改名为 {os.path.basename(dst)}（不影响使用；如需开发环境请在工具箱目录执行：python\\python.exe -m venv .venv）", "隔离失效 .venv")
        record("开发环境(.venv)", "FIXED", "失效的 .venv 已隔离改名，运行不受影响", ms)
    except Exception as e:
        record("开发环境(.venv)", "WARN", f"检测到失效 .venv（{reason}），改名失败：{e}。不影响使用。", ms)


def _ffmpeg_known_paths(base):
    cands = [
        os.path.join(base, "libs", "ffmpeg.exe"),
        os.path.join(base, "python", "libs", "ffmpeg.exe"),
        os.path.join(base, "ffmpeg.exe"),
    ]
    for c in cands:
        if os.path.exists(c):
            return c
    # imageio-ffmpeg 自带 binaries（离线毫秒命中）
    import glob as _glob
    hits = _glob.glob(os.path.join(base, "python", "Lib", "site-packages", "imageio_ffmpeg", "binaries", "ffmpeg*.exe"))
    if hits:
        return hits[0]
    # 缓存路径（必须回查有效性 [78]）
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        p = st.get("ffmpeg_path")
        if p and os.path.exists(p):
            return p
    except Exception:
        pass
    w = shutil.which("ffmpeg")
    if w:
        return w
    return None


# ---------------- 网络阶段（可能耗时，预算受控） ----------------

def check_deps_online():
    """依赖快检(metadata + 关键包可导入) 与修补; 返回 (ok, detail)"""
    import importlib.metadata  # 【20261121】只在网络阶段用到，顶层导入要 ~90ms
    t0 = time.time()
    missing = []
    req_file = os.path.join(base_dir, "requirements.txt")
    if not os.path.exists(req_file):
        return True, "无 requirements.txt，跳过", int((time.time() - t0) * 1000)

    # 【20261121】导入抽检缓存。冷启动时起一个 Python 子进程逐个 import 关键包要 ~2s，
    # 依赖文件和 Python 没变时没必要每次都做。12 小时内直接复用上次结果。
    probe_cache = os.path.join(base_dir, "data", ".deps_probe")
    probe_sig = ""
    try:
        st = os.stat(req_file)
        probe_sig = "%d-%d-%s" % (int(st.st_mtime_ns), st.st_size, PY)
        try:
            ps = os.stat(PY)
            probe_sig += "-%d-%d" % (int(ps.st_mtime_ns), ps.st_size)
        except Exception:
            pass
        with open(probe_cache, encoding="utf-8") as f:
            parts = f.read().strip().split("\n")
        if len(parts) >= 2 and parts[1] == probe_sig:
            # 【20261219 提速】签名已包含 requirements 与自带 Python 的 mtime/size，
            # 依赖没变就无需每 12 小时重跑 1.5 秒的导入子进程；延长到 7 天。
            if time.time() - float(parts[0]) < 7 * 24 * 3600:
                return True, "全部就绪（7 天内已验证，跳过导入抽检）", int((time.time() - t0) * 1000)
    except Exception:
        pass
    try:
        for line in open(req_file, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pkg = re.split(r'[=<>\[~]', line)[0].strip()
            if 'imageio-ffmpeg' in pkg.lower():
                try:
                    import imageio_ffmpeg  # noqa
                    continue
                except ImportError:
                    missing.append(pkg)
                    continue
            try:
                importlib.metadata.version(pkg)
            except importlib.metadata.PackageNotFoundError:
                missing.append(pkg)
    except Exception as e:
        return False, f"检查异常: {e}", int((time.time() - t0) * 1000)

    # 可导入性抽检（[78]：元数据在≠能用；[79] 超时 6s、失败先修补、修补后复检一次、仍失败带告警继续）
    def _import_probe():
        try:
            code = "import " + ",".join(_critical_imports_from_requirements())
            r = subprocess.run([PY, "-c", code], capture_output=True, timeout=6, creationflags=CREATE_NO_WINDOW)
            if r.returncode != 0:
                err = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
                return [err[-1][:120] if err else "import 失败"]
        except Exception as e:
            return [str(e)[:80]]
        return []

    import_bad = _import_probe() if (not missing and BUNDLED_PY_OK) else []

    if not missing and not import_bad:
        try:
            os.makedirs(os.path.dirname(probe_cache), exist_ok=True)
            with open(probe_cache, "w", encoding="utf-8") as f:
                f.write("%d\n%s\n" % (int(time.time()), probe_sig))
        except Exception:
            pass
        return True, f"全部就绪（含关键包导入抽检）", int((time.time() - t0) * 1000)
    if not BUNDLED_PY_OK:
        return False, "缺失/异常但自带 Python 不存在，按[78]策略不向系统环境安装依赖；请重新解压完整包", int((time.time() - t0) * 1000)

    # 修补：pip 安装
    why = ("缺失: " + ", ".join(missing)) if missing else ("导入异常: " + "; ".join(import_bad))
    try:
        cmd = [PY, "-m", "pip", "install", "-r", req_file,
               "-i", "https://pypi.tuna.tsinghua.edu.cn/simple",
               "--quiet", "--no-warn-script-location", "--disable-pip-version-check"]
        r = subprocess.run(cmd, capture_output=True, timeout=max(30, int((REPAIR_BUDGET_SEC - (time.time() - t0)))), creationflags=CREATE_NO_WINDOW)
        if r.returncode == 0:
            record_fix(why, "pip 安装完成", "依赖修补")
            # 【79】修补后复检一次
            bad2 = _import_probe()
            if not bad2:
                return True, "已自动补齐依赖（复检通过）", int((time.time() - t0) * 1000)
            return False, "依赖异常，已尝试修复，复检仍有问题：" + "; ".join(bad2) + "（可能部分功能不可用；不影响启动）", int((time.time() - t0) * 1000)
        return False, f"pip 安装失败（{why}），将继续启动（可能部分功能不可用）", int((time.time() - t0) * 1000)
    except Exception as e:
        return False, f"依赖修补异常: {e}（将继续启动）", int((time.time() - t0) * 1000)


def check_ffmpeg_online():
    """FFmpeg：文件优先(已在离线阶段完成)，网络阶段负责 imageio/pip 获取"""
    t0 = time.time()
    p = _ffmpeg_known_paths(base_dir)
    if p:
        try:
            STATE_FILE.write_text(json.dumps({"ffmpeg_path": p, "ts": time.time()}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return True, f"已就绪（{os.path.basename(p) if p != 'ffmpeg' else '系统 PATH'}）", int((time.time() - t0) * 1000)
    if not BUNDLED_PY_OK:
        return False, "FFmpeg 缺失且自带 Python 不存在，无法自动获取", int((time.time() - t0) * 1000)
    # 触发 imageio-ffmpeg 获取（如未装则先装）
    try:
        subprocess.run([PY, "-m", "pip", "install", "imageio-ffmpeg",
                        "-i", "https://pypi.tuna.tsinghua.edu.cn/simple", "--quiet",
                        "--disable-pip-version-check"], capture_output=True, timeout=60, creationflags=CREATE_NO_WINDOW)
        r = subprocess.run([PY, "-c", "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())"],
                           capture_output=True, timeout=90, creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or b"").decode("utf-8", "ignore").strip().splitlines()
        exe = out[-1] if out else ""
        if exe and os.path.exists(exe):
            try:
                STATE_FILE.write_text(json.dumps({"ffmpeg_path": exe, "ts": time.time()}, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            record_fix("FFmpeg 缺失", f"已通过 imageio-ffmpeg 获取（{os.path.basename(exe)}）", "FFmpeg 修补")
            return True, "已自动获取 FFmpeg", int((time.time() - t0) * 1000)
    except Exception:
        pass

    # 【20260916 兜底】GitHub 直连失败时的国内路径: 强制从清华镜像重装 wheel(自带 binaries)
    # 【79】锁 requirements 中的版本 + 日志记录安装版本, 修补动作可复现
    pin = ""
    try:
        for line in open(os.path.join(base_dir, "requirements.txt"), encoding="utf-8"):
            if line.strip().lower().startswith("imageio-ffmpeg"):
                pin = line.strip().split("==")[-1].strip() if "==" in line else ""
                break
    except Exception:
        pass
    pkg_spec = ("imageio-ffmpeg==" + pin) if pin else "imageio-ffmpeg"
    try:
        subprocess.run([PY, "-m", "pip", "install", "--force-reinstall", "--no-deps", pkg_spec,
                        "-i", "https://pypi.tuna.tsinghua.edu.cn/simple", "--quiet",
                        "--disable-pip-version-check"], capture_output=True, timeout=150, creationflags=CREATE_NO_WINDOW)
        import glob as _glob2
        hits = _glob2.glob(os.path.join(base_dir, "python", "Lib", "site-packages", "imageio_ffmpeg", "binaries", "ffmpeg*.exe"))
        if hits:
            try:
                STATE_FILE.write_text(json.dumps({"ffmpeg_path": hits[0], "ts": time.time()}, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            record_fix("FFmpeg 缺失（直连失败）", f"已从清华镜像重装获取（{os.path.basename(hits[0])}，版本 {pin or '镜像最新'}）", "FFmpeg 修补")
            return True, f"已从国内镜像获取 FFmpeg（{pin or '最新'}）", int((time.time() - t0) * 1000)
    except Exception as e:
        return False, f"FFmpeg 获取异常: {e}", int((time.time() - t0) * 1000)
    return False, "FFmpeg 获取失败（电影功能可能不可用，其余功能不受影响）", int((time.time() - t0) * 1000)


# ---------------- 启动/等待 ----------------

def start_backend():
    print(f"{COLOR_CYAN}========================================{COLOR_RESET}")
    record("启动底层引擎", "CHECKING", "")
    if PORT_FILE.exists():
        try:
            PORT_FILE.unlink()
        except Exception:
            pass
    env = dict(os.environ)
    env["JM_BOOT_WATCH"] = "1"   # 告知托盘：本次由自检窗口负责开浏览器，托盘不要重复开
    # 【20261219 提速】boot_check 已确认服务没在健康运行；托盘不用再花 ~0.8s 探活失败，
    # 直接进入拉起 launcher 的流程。
    env["JM_SKIP_SERVER_PROBE"] = "1"
    subprocess.Popen([PYW, os.path.join(base_dir, "tray_app.py")],
                     creationflags=CREATE_NO_WINDOW, cwd=base_dir, env=env)
    print(f"[{COLOR_YELLOW}STARTING{COLOR_RESET}] 正在启动底层引擎...")


def ipv6_available():
    """本机能不能用 IPv6 回环。能绑上 ::1 就说明系统有 IPv6 栈。"""
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            s.bind(("::1", 0))
            return True
        finally:
            s.close()
    except Exception:
        return False


def browse_url(port):
    """给浏览器用的地址：有证书走 https，有 IPv6 走 [::1]。"""
    scheme = "https" if TLS_CERT.exists() else "http"
    host = "[::1]" if ipv6_available() else "127.0.0.1"
    return f"{scheme}://{host}:{port}/"


def local_http_base(port):
    """本机脚本自己调接口：优先 127.0.0.1:2357，失败退 [::1]:2357。"""
    if TLS_CERT.exists():
        if _probe_tcp("127.0.0.1", LOCAL_HTTP_PORT):
            return f"http://127.0.0.1:{LOCAL_HTTP_PORT}"
        if _probe_tcp("::1", LOCAL_HTTP_PORT):
            return f"http://[::1]:{LOCAL_HTTP_PORT}"
        return f"http://127.0.0.1:{LOCAL_HTTP_PORT}"
    return f"http://127.0.0.1:{port}"


def _probe_tcp(host, port, timeout=0.3):
    """判断 host:port 是否已有监听。用 bind 探测：监听中的端口绑定会立刻失败，
    空闲端口能绑上；比 connect_ex 在 Windows 闭端口上白等 300ms 快两个数量级。"""
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM)
    try:
        s.bind((host, port))
        return False
    except OSError as e:
        # 只有“地址已被占用”才算监听；IPv6 被禁用等其它错误按未监听处理
        return getattr(e, "winerror", None) == 10048 or getattr(e, "errno", None) in (48, 98, 10048)
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def wait_for_server(timeout=20.0):
    print(f"{COLOR_CYAN}系统正在启动底层引擎，请稍候...{COLOR_RESET}")
    start = time.time()
    port = read_port_file() or DEFAULT_PORT   # 【81】优先沿用上次实际端口
    last_tick = 0
    while time.time() - start < timeout:
        time.sleep(0.05)
        if PORT_FILE.exists():
            try:
                port = int(PORT_FILE.read_text().strip())
            except Exception:
                pass
        # 【20261202 修复】不能只做 TCP connect 就判定就绪。
        #
        # 原来这里只有 s.connect(("127.0.0.1", port))，连上就算成功。
        # 问题：只要那个端口上有任何程序在监听 —— 哪怕是别的程序，
        # 哪怕它根本不响应 HTTP —— connect 都会成功。
        #
        # 实测：我在 2356 上开一个只 listen 不响应的 socket，
        # boot_check 在 0.1 秒就报「服务已在 0.1 秒内成功就绪」，
        # 然后打印「系统全速运行 URL: https://[::1]:2356/」，
        # 但那个 2356 是我的测试 socket，真正的服务根本没起来，
        # .jm_port 从头到尾没生成。
        #
        # 现在改成：必须 /app/version 真的返回 200 才算就绪。
        # 这一步多花几十毫秒，但能杜绝「报告成功其实没起来」。
        if _probe_is_jm_service(port):
            elapsed = time.time() - start
            print(f"\n{COLOR_GREEN}[OK] 服务已在 {elapsed:.1f} 秒内成功就绪！{COLOR_RESET}")
            if not SKIP_AUTO_OPEN:
                _want_open = True
                try:
                    import jm_app_settings
                    _want_open = jm_app_settings.open_browser_on_start()
                except Exception:
                    pass
                if _want_open:
                    print(f"{COLOR_GREEN}正在打开控制面板...{COLOR_RESET}")
                    subprocess.Popen(["cmd", "/c", "start", "", browse_url(port)], creationflags=CREATE_NO_WINDOW)
                else:
                    print(f"{COLOR_GREEN}（启动时跳转网页已关闭，本次只拉起后台和托盘）{COLOR_RESET}")
            else:
                print(f"{COLOR_GREEN}（已在运行的页面可直接使用，本次不重复打开）{COLOR_RESET}")
            return True, port, elapsed
        sec = int(time.time() - start)
        if sec != last_tick:
            last_tick = sec
            print(f"\r{COLOR_YELLOW}[启动中] 等待服务器响应... ({sec}s){COLOR_RESET}", end="")
    print(f"\n{COLOR_YELLOW}[!] 等待超时。多数情况是第一次启动慢（新电脑首次要 20 到 60 秒）：请再双击一次“启动服务器.bat”，第二次通常会秒开。若仍不行请看“启动自检.log”。{COLOR_RESET}")
    return False, DEFAULT_PORT, time.time() - start


def write_selftest_log(total_ok, total_sec, port, reused=False):
    """[JMINNO 20260916] 三级留档:
    1) 启动自检.log —— 最近一次完整记录（覆盖写，排查直接发这个）
    2) 启动自检_历史.log —— 最近 10 次摘要（滚动）
    3) 启动自检_问题.log —— 仅当出现 WARN/FAIL/修补时追加完整记录（永久，可手动删）
    【20261121】reused=True 时标记本次为热启动复用，不写“引擎就绪”误导。
    """
    problems = [r for r in RESULTS if r["status"] in ("WARN", "FAIL")]
    has_problem = bool(problems or FIXES)
    try:
        lines = []
        lines.append("JMNetDeck 启动自检日志")
        lines.append("时间: " + time.strftime("%Y-%m-%d %H:%M:%S"))
        lines.append("结果: " + ("全部通过" if not has_problem else ("存在问题（%d 项告警/异常，%d 项修补）" % (len(problems), len(FIXES)))))
        lines.append("")
        for r in RESULTS:
            ms = ("%dms" % r["ms"]) if isinstance(r["ms"], (int, float)) else "-"
            lines.append(f"[{r['status']}] {r['task']} ({ms})" + ((" — " + r["detail"]) if r["detail"] else ""))
        if FIXES:
            lines.append("")
            lines.append("已执行的自动修补:")
            for f in FIXES:
                lines.append(f"- {f['task']}: {f['before']} -> {f['after']}")
        lines.append("")
        lines.append(f"引擎就绪: {total_sec:.1f}s | 端口: {port}" if not reused
                     else f"引擎就绪: 复用现有服务（未重启，{total_sec:.1f}s 完成检查）| 端口: {port}")
        lines.append("本日志可直接发给开发者（不包含任何密码/凭据）。")
        body = "\n".join(lines)
        LOG_FILE.write_text(body, encoding="utf-8")

        # 2) 历史摘要（最近 10 次）
        try:
            hist = []
            if LOG_HISTORY.exists():
                hist = [l for l in LOG_HISTORY.read_text(encoding="utf-8").splitlines() if l.strip()]
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            if reused:
                summary = f"[{stamp}] {'OK' if not has_problem else 'PROBLEM'} · 复用 {total_sec:.1f}s · 未重启 · 端口 {port}"
            else:
                summary = f"[{stamp}] {'OK' if not has_problem else 'PROBLEM'} · 总耗时 {total_sec:.1f}s · 引擎 {('已就绪' if total_ok else '超时')} · 端口 {port}"
            if problems:
                summary += " · 告警: " + "; ".join(p["task"] for p in problems[:3])
            hist.append(summary)
            if len(hist) > 10:
                hist = hist[-10:]
            LOG_HISTORY.write_text("\n".join(hist), encoding="utf-8")
        except Exception:
            pass

        # 3) 问题永久留档
        if has_problem:
            try:
                with open(LOG_PROBLEMS, "a", encoding="utf-8") as f:
                    f.write("\n" + "=" * 52 + "\n")
                    f.write(body + "\n")
            except Exception:
                pass
    except Exception as e:
        print(f"{COLOR_YELLOW}[WARN] 写日志失败: {e}{COLOR_RESET}")


def _boot_pid_alive(pid):
    try:
        import psutil
        return pid > 0 and psutil.pid_exists(pid)
    except Exception:
        return True


def acquire_boot_lock():
    """原子创建锁文件；第二个实例返回 False，不清理、不启动。"""
    for _ in range(4):
        try:
            fd = os.open(str(BOOT_LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, ("%d\n%.3f\n" % (os.getpid(), time.time())).encode("ascii"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            pid = 0
            ts = 0.0
            empty = False
            try:
                parts = BOOT_LOCK.read_text().split()
                if len(parts) >= 2:
                    pid = int(parts[0])
                    ts = float(parts[1])
                else:
                    empty = True
            except Exception:
                empty = True
            if empty:
                try:
                    ts = BOOT_LOCK.stat().st_mtime
                except Exception:
                    ts = 0.0
                if time.time() - ts > BOOT_LOCK_STALE_SEC:
                    try:
                        BOOT_LOCK.unlink()
                    except Exception:
                        pass
                    continue
                return False
            if time.time() - ts > BOOT_LOCK_STALE_SEC or not _boot_pid_alive(pid):
                try:
                    BOOT_LOCK.unlink()
                except Exception:
                    pass
                continue
            return False
        except Exception:
            return False
    return False


def release_boot_lock():
    try:
        parts = BOOT_LOCK.read_text().split()
        if parts and int(parts[0]) == os.getpid():
            BOOT_LOCK.unlink()
    except Exception:
        pass


def wait_existing_boot():
    print("已有启动流程在跑，等待它就绪")
    deadline = time.time() + BOOT_WAIT_SEC
    while time.time() < deadline:
        try:
            port = read_port_file() or DEFAULT_PORT
            if _health_ok(port):
                print("已有启动流程已就绪，结束本次启动")
                return True
        except Exception:
            pass
        time.sleep(0.5)
    print(f"等待已有启动流程超时（{BOOT_WAIT_SEC} 秒）")
    return False


def main():
    if not acquire_boot_lock():
        ok = wait_existing_boot()
        sys.exit(0 if ok else 1)
    try:
        _main_locked()
    finally:
        release_boot_lock()


def _main_locked():
    global SKIP_AUTO_OPEN, FRESH_MODE
    t_all = time.time()
    FRESH_MODE = ("--fresh" in sys.argv[1:]) or (os.environ.get("JM_FRESH", "").strip() == "1")
    print_header()
    if FRESH_MODE:
        print(f"{COLOR_YELLOW}[!] 已指定 --fresh / JM_FRESH=1：跳过复用，执行全新启动{COLOR_RESET}")

    # 【20261104】监控条不依赖后端就绪：先拉起来，自己会轮询；服务重启后不用用户再点应用。
    # 【20261121】_strip_pids 改成先按进程名过滤，实测 1.1 秒降到 ~0.05 秒，热启动也能保留这一步。
    try:
        import jm_strip_control
        jm_strip_control.start_strip()
    except Exception:
        pass

    # ---- 离线阶段（不联网） ----
    bundled_ok = check_python(repair_allowed=True)
    check_writable()
    check_disk()
    check_path_len()
    check_venv()

    # 端口快检（【81】三分法 + .jm_port 优先）
    _port_state = check_port_occupancy()
    _port_now = read_port_file() or DEFAULT_PORT
    if _port_state == "ours":
        SKIP_AUTO_OPEN = True
        record("自动打开页面", "OK", "检测到已有页面在运行，重启后老页面会自动刷新，本次不重复开标签", 0)

    # 【20261121】热启动：端口确认是本项目服务，且 /app/version 在 800ms 内返回 200，
    # 说明服务是活的，直接复用，不再杀掉重开。--fresh / JM_FRESH=1 时不走这里。
    if _port_state == "ours" and not FRESH_MODE:
        _h_t0 = time.time()
        _healthy, _h_why = _health_ok(_port_now)
        _h_ms = int((time.time() - _h_t0) * 1000)
        if _healthy:
            record("复用现有服务", "OK", f"健康检查通过（{_h_ms}ms），本次不清理、不重启", _h_ms)
            total = time.time() - t_all
            print(f"{COLOR_GREEN}复用现有服务：后台已经在运行，本次只做检查，没有重启。{COLOR_RESET}")
            print(f"{COLOR_CYAN}本次检查总耗时: {total:.2f}s{COLOR_RESET}")
            write_selftest_log(True, total, _port_now, reused=True)
            print(f"{COLOR_CYAN}自检日志已写入: 启动自检.log（可直接发给开发者）{COLOR_RESET}")
            print_status_done(_port_now)
            sys.exit(0)
        record("复用现有服务", "WARN", f"健康检查失败（{_h_why}），转入清理重启", _h_ms)
    elif _port_state == "ours":
        record("复用现有服务", "OK", "已指定 --fresh，跳过复用，执行全新启动", 0)

    # 【20260920 JMINNO】无论双击启动还是再次启动：先关闭本项目全部相关进程，再拉起全新服务
    _kill_t0 = time.time()
    try:
        import tray_app as _tray
        _killed = _tray.kill_all_jm(wait=1.0)
        record("旧实例清理", "OK", (f"已关闭旧进程: {_killed}" if _killed else "无旧进程"), int((time.time() - _kill_t0) * 1000))
    except Exception as _e:
        record("旧实例清理", "WARN", f"清理跳过: {_e}", int((time.time() - _kill_t0) * 1000))

    # ---- 网络/修补阶段（依赖 & FFmpeg 并行，各自收集、串行打印 [78]） ----
    print()
    repair_t0 = time.time()
    box = {}

    def _run_deps():
        box["deps"] = check_deps_online()

    def _run_ff():
        box["ff"] = check_ffmpeg_online()

    th1 = threading.Thread(target=_run_deps, daemon=True)
    th2 = threading.Thread(target=_run_ff, daemon=True)
    th1.start()
    th2.start()
    th1.join(timeout=REPAIR_BUDGET_SEC + 30)
    th2.join(timeout=REPAIR_BUDGET_SEC + 30)

    deps_ok, deps_detail, deps_ms = box.get("deps", (False, "未完成（超时）", None))
    record("依赖库检测", "OK" if deps_ok else "WARN", deps_detail, deps_ms, phase="online")
    ff_ok, ff_detail, ff_ms = box.get("ff", (False, "未完成（超时）", None))
    record("FFmpeg 组件", "OK" if ff_ok else "WARN", ff_detail, ff_ms, phase="online")

    if time.time() - repair_t0 > REPAIR_BUDGET_SEC:
        record("修补预算", "WARN", f"自动修补超过 {REPAIR_BUDGET_SEC:.0f}s 预算，已转入启动（未完成项可下次再修）", int((time.time() - repair_t0) * 1000))

    # ---- 启动（【20260920 JMINNO】旧进程已在前面清理，这里一律拉起全新服务） ----
    print()
    start_backend()
    # 【2026-10-11 修复】首次启动（新电脑/冷缓存）可能要 20 到 60 秒，20 秒太短会误报失败
    up, port, sec = wait_for_server(timeout=60.0)
    if not up:
        print(f"{COLOR_YELLOW}[!] 再给 30 秒最后机会（首次启动较慢属正常）...{COLOR_RESET}")
        up, port, sec2 = wait_for_server(timeout=30.0)
        sec = sec + sec2
    if up:
        record("引擎就绪", "SUCCESS", f"{sec:.1f}s", int(sec * 1000))
    else:
        record("引擎就绪", "FAIL", "启动超时", int(sec * 1000))
    total = time.time() - t_all
    print(f"{COLOR_CYAN}本次启动总耗时: {total:.1f}s（自检+修补+引擎）{COLOR_RESET}")
    write_selftest_log(up, total, port)
    print(f"{COLOR_CYAN}自检日志已写入: 启动自检.log（可直接发给开发者）{COLOR_RESET}")

    if up:
        print_status_done(port)
        sys.exit(0)
    # 有控制台时才等回车（用户能看见提示、能按键）。
    # 托盘和桌面外壳会以隐藏窗口拉起这个脚本，那种情况下没有 stdin 可以读，
    # input() 会永久阻塞，同时一直占着 .jm_boot_check.lock，
    # 之后每次双击都被锁挡住，看起来就是「双击没反应」。
    if sys.stdin is not None and sys.stdin.isatty():
        input("按回车键退出...")
    else:
        time.sleep(3)
    sys.exit(1)


def print_status_done(port):
    print(f"\n{COLOR_GREEN}========================================")
    print(f"  系统全速运行")
    print(f"  URL: {browse_url(port)}")
    print(f"========================================{COLOR_RESET}")


if __name__ == "__main__":
    main()
