# plates/downloader.py
# 下载器板块 — 多线程分段下载引擎 + 页面与接口
#
# 设计约束（JMINNO 2026-10-20）:
#   * 复用工具箱已有的会话密码体系（transfer.session_password），不新开免密口子
#   * 任务状态落在工具箱自己的 data/downloader 目录，重启后能接着下
#   * 队列顺序执行，同一时刻只跑一个任务
#   * 只实现我们自己的下载逻辑，不读取、不修改 IDM 的任何文件
import asyncio
import ctypes
import ctypes.wintypes as _wt
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from . import PlateInfo, PlateRegistry
from . import transfer as _transfer

# 【20261121】requests 只在真正探测/下载时才导入（顶层导入约 0.12 秒，拖慢 launcher 启动）。
_requests_mod = None


def _req():
    global _requests_mod
    if _requests_mod is None:
        import requests as _r
        _requests_mod = _r
    return _requests_mod

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "downloader"
PROGRESS_DIR = DATA_DIR / "progress"
TASKS_FILE = DATA_DIR / "tasks.json"
CONFIG_FILE = DATA_DIR / "config.json"
LOG_FILE = DATA_DIR / "downloader.log"
STATIC_DIR = BASE_DIR / "static"

DEFAULT_CONFIG = {
    "default_dir": r"D:\Downloads\JM下载器",
    "connections": 4,
    "speed_limit_kb": 0,
    "timeout": 20,
    "retries": 3,
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 JM-Downloader/1.0")
CHUNK = 64 * 1024

logger = logging.getLogger("jm.downloader")
logger.setLevel(logging.INFO)
if not logger.handlers:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _h = RotatingFileHandler(str(LOG_FILE), maxBytes=2 * 1024 * 1024,
                                 backupCount=2, encoding="utf-8")
        _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(_h)
    except Exception:
        pass


class DownloadError(Exception):
    pass


def _load_json(path, default):
    try:
        if Path(path).exists():
            with open(path, "r", encoding="utf-8-sig") as f:
                return json.load(f)
    except Exception as e:
        logger.warning("读取 %s 失败: %s", path, e)
    return default


def _save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _safe_name(name, fallback="download.bin"):
    """把服务器给的文件名收敛成 Windows 可用的单层文件名。"""
    name = urllib.parse.unquote(str(name or ""))
    name = os.path.basename(name.replace("\\", "/"))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if not name:
        name = fallback
    if len(name) > 180:
        stem, ext = os.path.splitext(name)
        name = stem[:180 - len(ext)] + ext
    return name


def _name_from_url(url):
    try:
        path = urllib.parse.urlparse(url).path
        base = os.path.basename(path)
        base = _safe_name(base, "")
        if base and base not in (".", ".."):
            return base
    except Exception:
        pass
    return "download.bin"


def _name_from_headers(headers, url):
    cd = headers.get("Content-Disposition", "") or ""
    m = re.search(r"filename\*\s*=\s*([^;]+)", cd, re.I)
    if m:
        val = m.group(1).strip().strip('"')
        if "''" in val:
            val = val.split("''", 1)[1]
        name = _safe_name(val, "")
        if name:
            return name
    m = re.search(r'filename\s*=\s*"([^"]+)"', cd, re.I)
    if not m:
        m = re.search(r"filename\s*=\s*([^;]+)", cd, re.I)
    if m:
        name = _safe_name(m.group(1).strip().strip('"'), "")
        if name:
            return name
    return _name_from_url(url)


def _unique_path(directory, filename, reserved=None):
    directory = Path(directory)
    reserved = reserved or set()

    def taken(p):
        if os.path.normcase(str(p)) in reserved:
            return True
        if os.path.normcase(str(p) + ".part") in reserved:
            return True
        return p.exists() or Path(str(p) + ".part").exists()

    target = directory / filename
    if not taken(target):
        return target
    stem, ext = os.path.splitext(filename)
    for i in range(1, 10000):
        cand = directory / f"{stem} ({i}){ext}"
        if not taken(cand):
            return cand
    return directory / f"{stem} ({int(time.time())}){ext}"


def _human_join(url):
    """只用于日志，避免把带签名的完整查询串写进去。"""
    try:
        p = urllib.parse.urlparse(url)
        return f"{p.scheme}://{p.netloc}{p.path}"
    except Exception:
        return url[:120]


class RateLimiter:
    """按任务共享的限速器；用预约时间的方式串行分配字节配额，0 表示不限速。"""

    def __init__(self, bytes_per_sec):
        self.rate = max(0, int(bytes_per_sec or 0))
        self.next_time = time.monotonic()
        self.lock = threading.Lock()

    def consume(self, n, stop=None):
        if self.rate <= 0 or n <= 0:
            return
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next_time)
            self.next_time = start + n / float(self.rate)
            target = self.next_time
        while True:
            remain = target - time.monotonic()
            if remain <= 0:
                return
            if stop is not None:
                if stop.wait(min(remain, 0.2)):
                    return
            else:
                time.sleep(min(remain, 0.2))


def _probe(url, timeout, referer=""):
    """用 Range: bytes=0-0 探测总大小、是否支持分段、文件名。"""
    headers = {"User-Agent": UA, "Accept-Encoding": "identity", "Range": "bytes=0-0"}
    if referer:
        headers["Referer"] = referer
    r = _req().get(url, headers=headers, stream=True,
                   timeout=(10, max(5, int(timeout))), allow_redirects=True)
    try:
        total = 0
        range_ok = False
        if r.status_code == 206:
            m = re.search(r"/(\d+)", r.headers.get("Content-Range", ""))
            if m:
                total = int(m.group(1))
            else:
                total = int(r.headers.get("Content-Length") or 0)
            range_ok = total > 0
        elif r.status_code == 200:
            total = int(r.headers.get("Content-Length") or 0)
            range_ok = False
        else:
            raise DownloadError(f"HTTP {r.status_code}")
        return {
            "total": total,
            "range_ok": range_ok,
            "filename": _name_from_headers(r.headers, url),
            "etag": (r.headers.get("ETag") or "").strip('"'),
            "last_modified": r.headers.get("Last-Modified") or "",
            "final_url": r.url,
        }
    finally:
        try:
            r.close()
        except Exception:
            pass


def _is_private_host(host):
    host = (host or "").strip().lower()
    if host in ("localhost", "localhost.localdomain"):
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local:
                return True
        except Exception:
            continue
    return False


class DownloadManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.config = dict(DEFAULT_CONFIG)
        self.tasks = []
        self._threads = {}
        self._stops = {}
        self._dirty = True
        self._last_save = 0.0
        self._last_sample = time.time()
        self._started = False
        # 【20261130】队列循环改成自适应间隔后，空闲时睡 2 秒。
        # 新任务加进来时必须立刻叫醒它，否则用户点了下载要等最多 2 秒才开始。
        # 这个 Event 就是那个「叫人起床的闹钟」：
        #   - 加任务 / 恢复任务时 set()
        #   - 循环里 wait(timeout) 代替 sleep，被叫醒就立刻进入下一轮
        self._wake = threading.Event()

    # ---------- 生命周期 ----------
    def start(self):
        with self.lock:
            if self._started:
                return
            self._started = True
            cfg = _load_json(CONFIG_FILE, {})
            if isinstance(cfg, dict):
                for k, v in DEFAULT_CONFIG.items():
                    self.config[k] = cfg.get(k, v)
            self._normalize_config()
            try:
                Path(self.config["default_dir"]).mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
            loaded = _load_json(TASKS_FILE, [])
            if isinstance(loaded, list):
                for t in loaded:
                    if not isinstance(t, dict) or not t.get("id") or not t.get("url"):
                        continue
                    if t.get("status") in ("downloading", "pausing"):
                        # 上次进程被关掉/杀掉：重新排队，由下面的循环接着跑
                        t["status"] = "queued"
                    t["speed"] = 0
                    t.pop("_last_dl", None)
                    self.tasks.append(t)
                logger.info("恢复任务 %d 条", len(self.tasks))
        t = threading.Thread(target=self._loop, name="dl-manager", daemon=True)
        t.start()

    def _normalize_config(self):
        try:
            self.config["connections"] = max(1, min(16, int(self.config.get("connections", 4))))
        except Exception:
            self.config["connections"] = 4
        try:
            self.config["speed_limit_kb"] = max(0, min(102400, int(self.config.get("speed_limit_kb", 0))))
        except Exception:
            self.config["speed_limit_kb"] = 0
        try:
            self.config["timeout"] = max(5, min(120, int(self.config.get("timeout", 20))))
        except Exception:
            self.config["timeout"] = 20
        try:
            self.config["retries"] = max(0, min(10, int(self.config.get("retries", 3))))
        except Exception:
            self.config["retries"] = 3
        d = str(self.config.get("default_dir") or DEFAULT_CONFIG["default_dir"])
        self.config["default_dir"] = d

    def save_config(self, patch):
        with self.lock:
            for k in ("default_dir", "connections", "speed_limit_kb", "timeout", "retries"):
                if k in patch and patch[k] is not None:
                    self.config[k] = patch[k]
            self._normalize_config()
            d = Path(self.config["default_dir"])
            d.mkdir(parents=True, exist_ok=True)
            _save_json(CONFIG_FILE, self.config)
            logger.info("配置已更新: %s", self.config)
            return dict(self.config)

    # ---------- 队列循环 ----------
    def _loop(self):
        """队列循环。

        【20261130 优化】原来是固定 time.sleep(0.2)，也就是每秒醒 5 次。
        实测这个线程在完全空闲时仍持续消耗 CPU：它是 launcher 进程里
        最主要的空转来源（每秒多出几十次设备/管道查询）。

        问题在于：没有任务的时候，每一轮还是在拿锁、遍历任务表、
        判断线程存活。空转时这些全是白做。

        现在改成自适应：
          * 没有任何任务，也没有排队的 → 睡 2 秒（没有活要干，慢一点没关系）
          * 有任务在下载/暂停中 → 睡 0.2 秒（要频繁刷新速度数字）
          * 有排队任务但线程都空着 → 睡 0.05 秒（要尽快启动）

        速度采样和写盘的触发条件（0.8 秒 / 0.5 秒）完全没动，
        所以 UI 上的速度数字、进度保存频率都和以前一样。
        """
        while True:
            sleep_for = 2.0  # 默认：没事干，慢慢转
            try:
                to_start = None
                with self.lock:
                    alive = {tid for tid, th in self._threads.items() if th.is_alive()}
                    for tid in list(self._threads):
                        if tid not in alive:
                            self._threads.pop(tid, None)
                            self._stops.pop(tid, None)
                    if not alive:
                        for t in sorted(self.tasks, key=lambda x: x.get("created_at", 0)):
                            if t.get("status") == "queued":
                                to_start = t["id"]
                                break
                    if to_start:
                        self._start_locked(to_start)

                    now = time.time()
                    dt = now - self._last_sample
                    if dt >= 0.8:
                        for t in self.tasks:
                            if t.get("status") == "downloading":
                                dl = int(t.get("downloaded") or 0)
                                prev = t.get("_last_dl", dl)
                                sp = max(0.0, (dl - prev) / dt)
                                # 轻量平滑，避免 UI 数字抖动
                                old = float(t.get("speed") or 0)
                                t["speed"] = int(sp if old <= 0 else old * 0.55 + sp * 0.45)
                                t["_last_dl"] = dl
                            else:
                                t["speed"] = 0
                                t["_last_dl"] = int(t.get("downloaded") or 0)
                        self._last_sample = now

                    active = any(t.get("status") in ("downloading", "pausing") for t in self.tasks)
                    if active or self._dirty:
                        if now - self._last_save >= 0.5 or self._dirty:
                            self._persist_locked()
                            self._dirty = False

                    # 根据当前状态决定下一次多久醒来
                    if active:
                        sleep_for = 0.2          # 有下载在跑，要刷新速度
                    elif to_start or any(t.get("status") == "queued" for t in self.tasks):
                        sleep_for = 0.05         # 有任务排队，尽快启动
                    else:
                        sleep_for = 2.0          # 完全空闲，慢慢转
            except Exception as e:
                logger.exception("队列循环异常: %s", e)
                sleep_for = 2.0
            # 用 wait 代替 sleep：有新任务进来时 set() 会立刻叫醒，
            # 没任务时最多睡 sleep_for 秒。这样既不空转，也不让用户等。
            self._wake.wait(timeout=sleep_for)
            self._wake.clear()

    def _persist_locked(self):
        self._last_save = time.time()
        clean = []
        for t in self.tasks:
            clean.append({k: v for k, v in t.items() if not str(k).startswith("_")})
        try:
            _save_json(TASKS_FILE, clean)
        except Exception as e:
            logger.warning("写任务索引失败: %s", e)
        # 每个任务再留一份进度快照，方便排错和断电后人工核对
        for t in self.tasks:
            if t.get("segments") and t.get("status") in ("downloading", "pausing", "paused", "error", "queued"):
                try:
                    snap = {k: v for k, v in t.items() if not str(k).startswith("_")}
                    _save_json(PROGRESS_DIR / f"{t['id']}.json", snap)
                except Exception:
                    pass

    def _get(self, tid):
        for t in self.tasks:
            if t.get("id") == tid:
                return t
        return None

    def _start_locked(self, tid):
        t = self._get(tid)
        if not t or t.get("status") not in ("queued",):
            return
        stop = threading.Event()
        self._stops[tid] = stop
        t["status"] = "downloading"
        t["error"] = ""
        t["speed"] = 0
        t["_last_dl"] = int(t.get("downloaded") or 0)
        th = threading.Thread(target=self._run, args=(tid, stop),
                              name=f"dl-{tid}", daemon=True)
        self._threads[tid] = th
        self._dirty = True
        th.start()

    # ---------- 对外操作 ----------
    def add_task(self, url, save_dir, connections=None, speed_limit_kb=None, referer=None):
        cfg = self.config
        try:
            conn = int(connections if connections not in (None, "") else cfg["connections"])
        except Exception:
            conn = cfg["connections"]
        conn = max(1, min(16, conn))
        try:
            limit = int(speed_limit_kb if speed_limit_kb not in (None, "") else cfg["speed_limit_kb"])
        except Exception:
            limit = cfg["speed_limit_kb"]
        limit = max(0, min(102400, limit))

        info = {}
        # 添加请求里不做网络探测：慢站或 429 会把这个请求卡十几秒。
        # 文件名先用 URL 推断，下载线程在 _prepare 里探测后再按 Content-Disposition 修正。

        filename = _name_from_url(url)
        tid = "dl_" + time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        with self.lock:
            reserved = set()
            for t in self.tasks:
                for k in ("path", "part_path"):
                    v = t.get(k)
                    if v:
                        reserved.add(os.path.normcase(str(v)))
            target = _unique_path(save_dir, filename, reserved)
            task = {
                "id": tid,
                "url": url,
                "filename": target.name,
                "save_dir": str(save_dir),
                "path": str(target),
                "part_path": str(target) + ".part",
                "total": int(info.get("total") or 0),
                "downloaded": 0,
                "status": "queued",
                "error": "",
                "connections": conn,
                "speed_limit_kb": limit,
                "referer": str(referer or ""),
                "speed": 0,
                "etag": info.get("etag", ""),
                "last_modified": info.get("last_modified", ""),
                "range_ok": info.get("range_ok", None),
                "segments": [],
                "retries_used": 0,
                "created_at": time.time(),
                "started_at": 0,
                "finished_at": 0,
                "updated_at": time.time(),
            }
            self.tasks.append(task)
            self._dirty = True
            self._persist_locked()
        # 【20261130】叫醒队列循环，让它立刻把新任务拉起来。
        # 不加这一行，用户点了下载要等最多 2 秒（空闲间隔）才开始。
        self._wake.set()
        logger.info("新任务 %s %s -> %s (%s 连接, 限速 %s KB/s)",
                    tid, _human_join(url), target, conn, limit or "不限")
        return self.public(task)

    def pause(self, tid):
        with self.lock:
            t = self._get(tid)
            if not t:
                return False, "任务不存在"
            if t["status"] in ("downloading", "pausing"):
                t["status"] = "pausing"
                ev = self._stops.get(tid)
                if ev:
                    ev.set()
            elif t["status"] in ("queued", "error"):
                t["status"] = "paused"
            else:
                return False, "当前状态不能暂停"
            self._dirty = True
            self._persist_locked()
            return True, "已暂停"

    def resume(self, tid):
        with self.lock:
            t = self._get(tid)
            if not t:
                return False, "任务不存在"
            if t["status"] not in ("paused", "error"):
                return False, "当前状态不能继续"
            t["status"] = "queued"
            t["error"] = ""
            self._dirty = True
            self._persist_locked()
        # 叫醒队列循环，立刻开始（和 add_task 同理，不让用户等）
        self._wake.set()
        return True, "已加入队列"

    def delete(self, tid, delete_file=False):
        with self.lock:
            t = self._get(tid)
            if not t:
                return False, "任务不存在"
            ev = self._stops.get(tid)
            if ev:
                ev.set()
            th = self._threads.get(tid)
            was_completed = t.get("status") == "completed"
            path = t.get("path")
            part = t.get("part_path")
            # 先摘出队列，防止管理线程把它当成排队任务再次拉起
            self.tasks = [x for x in self.tasks if x.get("id") != tid]
            self._dirty = True
            self._persist_locked()
        # 不在持锁状态下 join：分片线程可能在等这把锁，持锁等它会互相卡住
        if th and th.is_alive():
            th.join(timeout=8)
        still_alive = bool(th and th.is_alive())
        if still_alive:
            logger.warning("任务 %s 的下载线程未在 8 秒内退出，分片文件先保留", tid)
        if not still_alive:
            try:
                if part and os.path.exists(part):
                    os.remove(part)
            except Exception as e:
                logger.warning("删除分片失败 %s: %s", part, e)
        if delete_file and was_completed and path:
            try:
                os.remove(path)
            except Exception as e:
                logger.warning("删除成品失败 %s: %s", path, e)
        try:
            pf = PROGRESS_DIR / f"{tid}.json"
            if pf.exists():
                pf.unlink()
        except Exception:
            pass
        logger.info("删除任务 %s", tid)
        return True, "已删除"

    def public(self, t):
        total = int(t.get("total") or 0)
        done = int(t.get("downloaded") or 0)
        pct = round(done * 100.0 / total, 2) if total > 0 else 0
        speed = int(t.get("speed") or 0)
        eta = int((total - done) / speed) if (speed > 0 and total > done) else 0
        return {
            "id": t.get("id"),
            "url": t.get("url"),
            "filename": t.get("filename"),
            "save_dir": t.get("save_dir"),
            "path": t.get("path"),
            "total": total,
            "downloaded": done,
            "percent": pct,
            "speed": speed,
            "eta": eta,
            "status": t.get("status"),
            "error": t.get("error") or "",
            "connections": t.get("connections"),
            "speed_limit_kb": t.get("speed_limit_kb"),
            "retries_used": t.get("retries_used", 0),
            "segments": len(t.get("segments") or []),
            "created_at": t.get("created_at", 0),
            "finished_at": t.get("finished_at", 0),
        }

    def stats(self):
        with self.lock:
            tasks = [self.public(t) for t in self.tasks]
        return {
            "downloading": sum(1 for t in tasks if t["status"] in ("downloading", "pausing")),
            "queued": sum(1 for t in tasks if t["status"] == "queued"),
            "completed": sum(1 for t in tasks if t["status"] == "completed"),
            "error": sum(1 for t in tasks if t["status"] == "error"),
            "total_speed": sum(t["speed"] for t in tasks if t["status"] == "downloading"),
        }

    # ---------- 下载实现 ----------
    def _run(self, tid, stop):
        t = None
        try:
            with self.lock:
                t = self._get(tid)
                if not t:
                    return
                t["started_at"] = t.get("started_at") or time.time()
                t["status"] = "downloading"
                t["error"] = ""
            self._prepare_with_retry(t, stop)
            if stop.is_set():
                self._mark_paused(t)
                return
            ok, err = self._run_workers(t, stop)
            if stop.is_set():
                self._mark_paused(t)
                return
            if not ok:
                raise DownloadError(err or "下载失败")
            self._finish(t)
        except Exception as e:
            with self.lock:
                if t:
                    t["status"] = "paused" if stop.is_set() else "error"
                    t["error"] = str(e)[:500]
                    t["speed"] = 0
                    t["updated_at"] = time.time()
                    self._dirty = True
                    self._persist_locked()
            if stop.is_set():
                logger.info("任务 %s 已暂停: %s", tid, e)
            else:
                logger.warning("任务 %s 失败: %s", tid, e)

    def _mark_paused(self, t):
        with self.lock:
            t["status"] = "paused"
            t["speed"] = 0
            t["updated_at"] = time.time()
            self._dirty = True
            self._persist_locked()
        logger.info("任务 %s 已暂停于 %s/%s", t.get("id"), t.get("downloaded"), t.get("total"))

    def _prepare_with_retry(self, t, stop):
        retries = int(self.config.get("retries", 3))
        attempt = 0
        while not stop.is_set():
            try:
                self._prepare(t, stop)
                return
            except Exception as e:
                attempt += 1
                with self.lock:
                    t["retries_used"] = int(t.get("retries_used") or 0) + 1
                    t["error"] = f"准备连接失败（第 {attempt} 次）: {e}"
                    self._dirty = True
                    self._persist_locked()
                if attempt > retries:
                    raise
                delay = min(30, 2 ** (attempt - 1))
                logger.info("任务 %s 准备失败，%s 秒后重试: %s", t.get("id"), delay, e)
                stop.wait(delay)

    def _prepare(self, t, stop):
        timeout = int(self.config.get("timeout", 20))
        info = None
        try:
            info = _probe(t["url"], timeout, t.get("referer", ""))
        except Exception as e:
            # 已有进度时，探测失败不直接判死，交给分片线程重试
            if not t.get("segments") or int(t.get("downloaded") or 0) <= 0:
                raise
            logger.info("任务 %s 续传探测失败，沿用旧元数据: %s", t.get("id"), e)

        if info:
            old_total = int(t.get("total") or 0)
            new_total = int(info.get("total") or 0)
            changed = False
            if old_total and new_total and old_total != new_total:
                changed = True
            if t.get("etag") and info.get("etag") and t.get("etag") != info.get("etag"):
                changed = True
            if changed:
                logger.info("任务 %s 远端文件已变化，放弃旧分片重新下载", t.get("id"))
                self._reset_progress(t)
            t["total"] = new_total or old_total
            t["range_ok"] = info.get("range_ok")
            t["etag"] = info.get("etag") or t.get("etag", "")
            t["last_modified"] = info.get("last_modified") or t.get("last_modified", "")
            if (not t.get("downloaded")) and info.get("filename"):
                new_name = info["filename"]
                if new_name != t.get("filename"):
                    t["filename"] = new_name
                    target = _unique_path(Path(t["save_dir"]), new_name)
                    t["filename"] = target.name
                    t["path"] = str(target)
                    t["part_path"] = str(target) + ".part"

        if not t.get("save_dir"):
            raise DownloadError("缺少保存目录")
        Path(t["save_dir"]).mkdir(parents=True, exist_ok=True)
        if not t.get("path"):
            target = _unique_path(Path(t["save_dir"]), t.get("filename") or _name_from_url(t["url"]))
            t["path"] = str(target)
            t["part_path"] = str(target) + ".part"
        Path(t["path"]).parent.mkdir(parents=True, exist_ok=True)

        total = int(t.get("total") or 0)
        range_ok = bool(t.get("range_ok"))
        if not t.get("segments"):
            conn = max(1, min(16, int(t.get("connections") or 1)))
            if range_ok and total > 0:
                n = max(1, min(conn, total))
                chunk = total // n
                segs = []
                for i in range(n):
                    start = i * chunk
                    end = total - 1 if i == n - 1 else (i + 1) * chunk - 1
                    segs.append({"start": start, "end": end, "pos": start})
                t["segments"] = segs
                logger.info("任务 %s 分段: %s 段, 总大小 %s", t.get("id"), n, total)
            else:
                t["segments"] = [{"start": 0, "end": total - 1 if total > 0 else -1, "pos": 0}]
                logger.info("任务 %s 单连接下载（服务器未提供 Range）", t.get("id"))

        part = t["part_path"]
        if range_ok and total > 0:
            need = total
            cur = os.path.getsize(part) if os.path.exists(part) else -1
            if cur != need:
                with open(part, "wb") as f:
                    f.truncate(need)
        else:
            # 服务器不支持 Range 时不能按偏移续传；旧分片作废，从头下
            with self.lock:
                t["segments"] = [{"start": 0, "end": total - 1 if total > 0 else -1, "pos": 0}]
                t["downloaded"] = 0
            with open(part, "wb"):
                pass

        with self.lock:
            t["downloaded"] = self._recount(t)
            t["updated_at"] = time.time()
            self._dirty = True
            self._persist_locked()

    def _reset_progress(self, t):
        t["segments"] = []
        t["downloaded"] = 0
        try:
            if t.get("part_path") and os.path.exists(t["part_path"]):
                os.remove(t["part_path"])
        except Exception:
            pass

    def _recount(self, t):
        n = 0
        for s in t.get("segments") or []:
            n += max(0, int(s.get("pos", 0)) - int(s.get("start", 0)))
        return n

    def _run_workers(self, t, stop):
        segs = t.get("segments") or []
        if not segs:
            return False, "没有可下载的分片"
        timeout = int(self.config.get("timeout", 20))
        retries = int(self.config.get("retries", 3))
        limit = RateLimiter(int(t.get("speed_limit_kb") or 0) * 1024)
        errors = []
        threads = []

        def work(idx):
            try:
                self._segment_worker(t, idx, stop, timeout, retries, limit)
            except Exception as e:
                errors.append(f"分片 {idx + 1}: {e}")

        for i in range(len(segs)):
            th = threading.Thread(target=work, args=(i,), daemon=True,
                                  name=f"dl-{t['id']}-{i}")
            threads.append(th)
            th.start()
        for th in threads:
            th.join()

        if stop.is_set():
            return False, "已停止"
        if errors:
            return False, "; ".join(errors)[:400]
        return True, ""

    def _segment_worker(self, t, idx, stop, timeout, retries, limiter):
        seg = t["segments"][idx]
        start = int(seg.get("start", 0))
        end = int(seg.get("end", -1))
        pos = int(seg.get("pos", start))
        attempt = 0
        part = t["part_path"]
        url = t["url"]
        while not stop.is_set():
            if end >= 0 and pos > end:
                return
            attempt += 1
            try:
                headers = {"User-Agent": UA, "Accept-Encoding": "identity"}
                if t.get("referer"):
                    headers["Referer"] = t.get("referer")
                if end >= 0:
                    headers["Range"] = f"bytes={pos}-{end}"
                elif pos > 0:
                    headers["Range"] = f"bytes={pos}-"
                with _req().get(url, headers=headers, stream=True,
                                timeout=(10, timeout), allow_redirects=True) as r:
                    if r.status_code == 416 and end >= 0 and pos >= end + 1:
                        return
                    if r.status_code not in (200, 206):
                        raise DownloadError(f"HTTP {r.status_code}")
                    if r.status_code == 200 and pos > start:
                        raise DownloadError("服务器返回 200，不支持断点续传")
                    with self.lock:
                        if t.get("error"):
                            t["error"] = ""
                    with open(part, "r+b") as f:
                        f.seek(pos)
                        for chunk in r.iter_content(CHUNK):
                            if stop.is_set():
                                return
                            if not chunk:
                                continue
                            if end >= 0:
                                remain = end - pos + 1
                                if len(chunk) > remain:
                                    chunk = chunk[:remain]
                            f.write(chunk)
                            f.flush()
                            pos += len(chunk)
                            seg["pos"] = pos
                            with self.lock:
                                t["downloaded"] = self._recount(t)
                                t["updated_at"] = time.time()
                            limiter.consume(len(chunk), stop)
                            if end >= 0 and pos > end:
                                break
                    if end < 0:
                        # 没有 Content-Length 的单连接流：读到 EOF 即完成
                        with self.lock:
                            t["total"] = pos
                            t["downloaded"] = pos
                        return
                    if pos > end:
                        return
                    raise DownloadError("连接提前结束")
            except Exception as e:
                if stop.is_set():
                    return
                if attempt > retries:
                    raise DownloadError(str(e))
                with self.lock:
                    t["retries_used"] = int(t.get("retries_used") or 0) + 1
                    t["error"] = f"第 {idx + 1} 段重试 {attempt}/{retries}: {e}"
                    self._dirty = True
                delay = min(30, 2 ** (attempt - 1))
                logger.info("任务 %s 分片 %s 第 %s 次失败，%s 秒后重试: %s",
                            t.get("id"), idx + 1, attempt, delay, e)
                stop.wait(delay)

    def _finish(self, t):
        total = int(t.get("total") or 0)
        part = t["part_path"]
        final = t["path"]
        if not os.path.exists(part):
            raise DownloadError("分片文件不存在")
        size = os.path.getsize(part)
        if total > 0 and size != total:
            raise DownloadError(f"文件大小不一致: 分片 {size} / 预期 {total}")
        if total <= 0:
            total = size
        if os.path.exists(final):
            final = str(_unique_path(Path(t["save_dir"]), t["filename"]))
            t["filename"] = os.path.basename(final)
        os.replace(part, final)
        with self.lock:
            t["path"] = final
            t["total"] = total
            t["downloaded"] = total
            t["status"] = "completed"
            t["percent"] = 100
            t["finished_at"] = time.time()
            t["updated_at"] = time.time()
            t["speed"] = 0
            t["error"] = ""
            self._dirty = True
            self._persist_locked()
        try:
            pf = PROGRESS_DIR / f"{t.get('id')}.json"
            if pf.exists():
                pf.unlink()
        except Exception:
            pass
        logger.info("任务 %s 完成: %s (%s 字节)", t.get("id"), final, total)


manager = DownloadManager()
manager.start()


# ---------- 鉴权与路径校验 ----------
def _guard(req: Request):
    ip = req.client.host if getattr(req, "client", None) else ""
    if _transfer.is_blacklisted(ip):
        return JSONResponse({"ok": False, "msg": "已被封禁"}, status_code=403), ip
    if _transfer._is_trusted(req):
        return None, ip
    return JSONResponse({"ok": False, "msg": "需要密码验证", "code": "auth_required"},
                        status_code=401), ip


def _check_save_dir(path, is_local):
    if not path:
        return None, "保存目录不能为空"
    try:
        p = Path(path)
        if not p.is_absolute():
            return None, "保存目录必须是绝对路径"
        # 先做归属校验再创建目录：局域网用户不能在默认目录之外新建文件夹
        if not is_local:
            root = Path(manager.config["default_dir"]).resolve()
            try:
                p.resolve().relative_to(root)
            except Exception:
                return None, f"局域网用户只能保存到 {root}"
        if not p.exists():
            p.mkdir(parents=True, exist_ok=True)
        if not p.is_dir():
            return None, "保存目录不是文件夹"
        return p, None
    except Exception as e:
        return None, f"目录不可用: {e}"


def _validate_url(url, is_local):
    try:
        p = urllib.parse.urlparse(url)
    except Exception:
        return "URL 格式不正确"
    if p.scheme not in ("http", "https"):
        return "只支持 http/https 地址"
    if not p.netloc:
        return "URL 缺少主机名"
    if not is_local and _is_private_host(p.hostname):
        return "局域网用户不能下载内网/本机地址"
    return None


downloader_app = APIRouter()


@downloader_app.get("/")
async def page(req: Request = None):
    # 【20261211】访客不能打开下载器页面
    ip = req.client.host if req and req.client else ""
    role = _transfer.get_user_role(ip, getattr(req, "scope", None), req)
    if role not in ("host", "admin"):
        return JSONResponse({"ok": False, "msg": "需要管理员权限"}, status_code=403)
    return FileResponse(STATIC_DIR / "download.html", media_type="text/html")


@downloader_app.get("/api/state")
async def api_state(req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    _admin_denied = _transfer.deny_non_admin(req)
    if _admin_denied:
        return _admin_denied
    is_admin = _transfer.is_admin_request(req)
    is_local = _transfer.is_host_request(req)
    return {
        "ok": True,
        "is_local": is_local,
        "password_set": _transfer.session_password.is_set(),
        "config": dict(manager.config) if is_admin else {},
        "tasks": [
            manager.public(t) if is_admin else
            {k: v for k, v in manager.public(t).items() if k not in ("url", "path", "save_dir")}
            for t in manager.tasks
        ],
        "stats": manager.stats(),
        "server_time": time.time(),
    }


@downloader_app.post("/api/tasks")
async def api_add(req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    _admin_denied = _transfer.deny_non_admin(req)
    if _admin_denied:
        return _admin_denied
    is_local = _transfer.is_host_request(req)
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求体不是 JSON"}, status_code=400)
    url = str(body.get("url") or "").strip()
    if len(url) > 4096:
        return JSONResponse({"ok": False, "msg": "URL 过长"}, status_code=400)
    err = _validate_url(url, is_local)
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    save_dir = str(body.get("save_dir") or manager.config["default_dir"])
    p, err = _check_save_dir(save_dir, is_local)
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    try:
        task = manager.add_task(url, p, body.get("connections"), body.get("speed_limit_kb"))
    except Exception as e:
        logger.exception("添加任务失败")
        return JSONResponse({"ok": False, "msg": f"添加失败: {e}"}, status_code=500)
    try:
        _transfer.add_log("下载任务", "新建 %s" % (task.get("name") or url[:80]), ip,
                          source="download", category="download",
                          role=_transfer.get_user_role(ip, getattr(req, "scope", None), req))
    except Exception:
        pass
    return {"ok": True, "task": task}


@downloader_app.post("/api/tasks/{tid}/{action}")
async def api_action(tid: str, action: str, req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    _admin_denied = _transfer.deny_non_admin(req)
    if _admin_denied:
        return _admin_denied
    body = {}
    try:
        body = await req.json()
    except Exception:
        pass
    if action == "pause":
        ok, msg = manager.pause(tid)
    elif action == "resume":
        ok, msg = manager.resume(tid)
    elif action == "retry":
        ok, msg = manager.resume(tid)
    elif action in ("delete", "cancel"):
        ok, msg = manager.delete(tid, bool(body.get("delete_file")))
    else:
        return JSONResponse({"ok": False, "msg": "未知操作"}, status_code=400)
    if ok:
        try:
            _transfer.add_log("下载任务", "%s %s" % (action, tid), ip,
                              source="download", category="download",
                              role=_transfer.get_user_role(ip, getattr(req, "scope", None), req))
        except Exception:
            pass
    return {"ok": ok, "msg": msg}


@downloader_app.post("/api/config")
async def api_config(req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    if not _transfer.is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限本机修改下载器设置"}, status_code=403)
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求体不是 JSON"}, status_code=400)
    try:
        cfg = manager.save_config(body)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": f"保存失败: {e}"}, status_code=400)
    return {"ok": True, "config": cfg}


def _pick_probe_sync(url, referer, timeout=8):
    headers = {"User-Agent": UA, "Accept-Encoding": "identity", "Range": "bytes=0-0"}
    if referer:
        headers["Referer"] = referer
    r = _req().get(url, headers=headers, stream=True,
                   timeout=(6, max(4, int(timeout))), allow_redirects=True)
    try:
        size = 0
        cr = r.headers.get("Content-Range") or ""
        m = re.search(r"/(\d+)", cr)
        if m:
            size = int(m.group(1))
        if not size:
            size = int(r.headers.get("Content-Length") or 0)
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
        name = _name_from_headers(r.headers, url)
        return {"ok": True, "size": size, "type": ctype, "filename": name,
                "status": r.status_code}
    finally:
        try:
            r.close()
        except Exception:
            pass


@downloader_app.post("/api/pick/probe")
async def api_pick_probe(req: Request):
    """只探测一个 URL 的大小/类型；单线程，带 UA/Referer。"""
    denied, ip = _guard(req)
    if denied:
        return denied
    _admin_denied = _transfer.deny_non_admin(req)
    if _admin_denied:
        return _admin_denied
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求体不是 JSON"}, status_code=400)
    url = str(body.get("url") or "").strip()
    referer = str(body.get("referer") or "").strip()[:2048]
    is_local = _transfer.is_host_request(req)
    err = _validate_url(url, is_local)
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    try:
        res = await asyncio.to_thread(_pick_probe_sync, url, referer)
        return res
    except Exception as e:
        return JSONResponse({"ok": False, "msg": f"探测失败: {e}"}, status_code=200)


# ===== 猫抓式桌面窗口拾取（全局鼠标钩子 + UIA） =====
_PICK_LOCK = threading.Lock()
_PICK_STATE = {"id": 0, "state": "idle", "x": 0, "y": 0, "window": {}, "items": [], "error": ""}
_PICK_HOOK = {"proc": None, "hook": None}
_WH_MOUSE_LL = 14
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN = 0x0201
_WM_QUIT = 0x0012


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", _wt.POINT), ("mouseData", _wt.DWORD), ("flags", _wt.DWORD),
                ("time", _wt.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


def _user32():
    return ctypes.WinDLL("user32", use_last_error=True)


def _setup_u(u):
    u.FindWindowW.restype = ctypes.c_void_p
    u.WindowFromPoint.restype = ctypes.c_void_p
    u.WindowFromPoint.argtypes = [_wt.POINT]
    u.GetAncestor.restype = ctypes.c_void_p
    u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_wt.RECT)]
    u.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    u.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    u.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(_wt.DWORD)]
    u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, _wt.WPARAM, _wt.LPARAM]
    u.CallNextHookEx.restype = ctypes.c_ssize_t
    u.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    u.GetMessageW.argtypes = [ctypes.POINTER(_wt.MSG), ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
    u.TranslateMessage.argtypes = [ctypes.POINTER(_wt.MSG)]
    u.DispatchMessageW.argtypes = [ctypes.POINTER(_wt.MSG)]
    u.PostThreadMessageW.argtypes = [_wt.DWORD, ctypes.c_uint, _wt.WPARAM, _wt.LPARAM]
    u.PostQuitMessage.argtypes = [ctypes.c_int]


def _shell_hwnd():
    try:
        u = _user32()
        _setup_u(u)
        return u.FindWindowW(None, "JM NetDeck")
    except Exception:
        return 0


def _window_info_at(x, y):
    try:
        u = _user32()
        _setup_u(u)
        hwnd = u.WindowFromPoint(_wt.POINT(int(x), int(y)))
        if not hwnd:
            return {}
        root = u.GetAncestor(hwnd, 2) or hwnd
        r = _wt.RECT()
        u.GetWindowRect(root, ctypes.byref(r))
        n = u.GetWindowTextLengthW(root)
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(root, buf, n + 1)
        c = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(root, c, 256)
        pid = _wt.DWORD()
        u.GetWindowThreadProcessId(root, ctypes.byref(pid))
        return {"hwnd": int(root), "title": buf.value, "class": c.value,
                "pid": int(pid.value), "rect": [r.left, r.top, r.right, r.bottom],
                "w": r.right - r.left, "h": r.bottom - r.top}
    except Exception as e:
        return {"error": str(e)}


def _pick_uia_script():
    p = DATA_DIR / "pick_uia.ps1"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    script = r'''param([int]$X,[int]$Y,[long]$H=0)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName WindowsBase
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
try {
  if ($H -gt 0) {
    $top = [System.Windows.Automation.AutomationElement]::FromHandle([System.IntPtr]$H)
  } else {
    $pt = New-Object -TypeName System.Windows.Point -ArgumentList @([double]$X,[double]$Y)
    $el = [System.Windows.Automation.AutomationElement]::FromPoint($pt)
    if ($el -eq $null) { Write-Output '{"ok":false,"msg":"光标下没有 UIA 元素"}'; exit }
    $top = $el
    while ($top.Current.ControlType.ProgrammaticName -ne 'ControlType.Window' -and $top.Current.Parent) { $top = $top.Current.Parent }
  }
  $items = @()
  $all = $top.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  foreach ($e in $all) {
    $ct = $e.Current.ControlType.ProgrammaticName
    $r = $e.Current.BoundingRectangle
    if ($ct -eq 'ControlType.Hyperlink') {
      $url = ''
      try { $vp = $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern); $url = $vp.Current.Value } catch {}
      $items += [pscustomobject]@{type='link'; name=$e.Current.Name; url=$url; w=[int]$r.Width; h=[int]$r.Height}
    } elseif ($ct -eq 'ControlType.Image') {
      $items += [pscustomobject]@{type='image'; name=$e.Current.Name; url=''; w=[int]$r.Width; h=[int]$r.Height}
    } elseif ($ct -eq 'ControlType.Document') {
      $items += [pscustomobject]@{type='document'; name=$e.Current.Name; url=''; w=[int]$r.Width; h=[int]$r.Height}
    }
    if ($items.Count -ge 80) { break }
  }
  $win = [pscustomobject]@{title=$top.Current.Name; class=$top.Current.ClassName; pid=$top.Current.ProcessId}
  [pscustomobject]@{ok=$true; window=$win; items=$items} | ConvertTo-Json -Depth 5 -Compress
} catch {
  [pscustomobject]@{ok=$false; msg=$_.Exception.Message} | ConvertTo-Json -Compress
}
'''
    p.write_text(script, encoding="utf-8")
    return p


def _run_uia(x, y, hwnd=0):
    try:
        ps = _pick_uia_script()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(ps), "-X", str(int(x)), "-Y", str(int(y)), "-H", str(int(hwnd or 0))],
                           capture_output=True, timeout=20, creationflags=flags)
        out = (r.stdout or b"").decode("utf-8", errors="ignore").strip()
        if not out:
            out = (r.stdout or b"").decode("gbk", errors="ignore").strip()
        return json.loads(out) if out else {"ok": False, "msg": "UIA 没有输出"}
    except Exception as e:
        return {"ok": False, "msg": str(e)}


def _desktop_pick_thread(sid):
    u = _user32()
    _setup_u(u)
    shell = _shell_hwnd()
    try:
        if shell:
            u.ShowWindow(shell, 6)  # SW_MINIMIZE
        with _PICK_LOCK:
            _PICK_STATE.update({"state": "picking", "error": "", "window": {}, "items": []})
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        _setup_u(user32)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, _wt.WPARAM, _wt.LPARAM)

        def hook_proc(n_code, w_param, l_param):
            if n_code == 0:
                try:
                    data = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                    with _PICK_LOCK:
                        _PICK_STATE["x"] = data.pt.x
                        _PICK_STATE["y"] = data.pt.y
                    if w_param == _WM_LBUTTONDOWN:
                        with _PICK_LOCK:
                            _PICK_STATE["state"] = "capturing"
                        user32.PostQuitMessage(0)
                        return 1
                except Exception:
                    pass
            return user32.CallNextHookEx(0, n_code, w_param, l_param)

        proc = HOOKPROC(hook_proc)
        _PICK_HOOK["proc"] = proc
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, _wt.DWORD]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        hook = user32.SetWindowsHookExW(_WH_MOUSE_LL, proc, kernel32.GetModuleHandleW(None), 0)
        _PICK_HOOK["hook"] = hook
        if not hook:
            raise RuntimeError("SetWindowsHookEx failed: %s" % ctypes.get_last_error())
        tid = kernel32.GetCurrentThreadId()

        def timeout():
            time.sleep(45)
            with _PICK_LOCK:
                if _PICK_STATE.get("state") in ("picking", "capturing"):
                    user32.PostThreadMessageW(tid, _WM_QUIT, 0, 0)
        threading.Thread(target=timeout, daemon=True).start()
        msg = _wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        try:
            user32.UnhookWindowsHookEx(hook)
        except Exception:
            pass
        with _PICK_LOCK:
            state = _PICK_STATE.get("state")
            x, y = _PICK_STATE.get("x", 0), _PICK_STATE.get("y", 0)
        if state != "capturing":
            with _PICK_LOCK:
                _PICK_STATE.update({"state": "timeout", "error": "没有在 45 秒内点选窗口"})
            return
        win = _window_info_at(x, y)
        uia = _run_uia(x, y, (win or {}).get("hwnd", 0))
        items = (uia or {}).get("items") or []
        if win and not win.get("title"):
            win["title"] = ((uia or {}).get("window") or {}).get("title") or ""
        with _PICK_LOCK:
            _PICK_STATE.update({"state": "done", "window": win, "items": items,
                                "error": "" if uia.get("ok") else (uia.get("msg") or "")})
    except Exception as e:
        with _PICK_LOCK:
            _PICK_STATE.update({"state": "error", "error": str(e)})
    finally:
        try:
            if shell:
                _user32().ShowWindow(shell, 9)  # SW_RESTORE
        except Exception:
            pass


@downloader_app.post("/api/pick/desktop/start")
async def api_pick_desktop_start(req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    _admin_denied = _transfer.deny_non_admin(req)
    if _admin_denied:
        return _admin_denied
    with _PICK_LOCK:
        if _PICK_STATE.get("state") in ("picking", "capturing"):
            return {"ok": True, "id": _PICK_STATE.get("id"), "already": True}
        sid = int(time.time() * 1000)
        _PICK_STATE.update({"id": sid, "state": "starting", "x": 0, "y": 0,
                            "window": {}, "items": [], "error": ""})
    threading.Thread(target=_desktop_pick_thread, args=(sid,), daemon=True).start()
    return {"ok": True, "id": sid, "note": "窗口已最小化；把鼠标移到目标窗口并左键点击"}


@downloader_app.get("/api/pick/desktop/state")
async def api_pick_desktop_state(req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    with _PICK_LOCK:
        return dict(_PICK_STATE)


@downloader_app.post("/api/pick/add")
async def api_pick_add(req: Request):
    """猫抓式拾取后添加下载：单线程 + 限速 + 同 UA + Referer。"""
    denied, ip = _guard(req)
    if denied:
        return denied
    _admin_denied = _transfer.deny_non_admin(req)
    if _admin_denied:
        return _admin_denied
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求体不是 JSON"}, status_code=400)
    url = str(body.get("url") or "").strip()
    referer = str(body.get("referer") or "").strip()[:2048]
    if not url or len(url) > 4096:
        return JSONResponse({"ok": False, "msg": "URL 为空或过长"}, status_code=400)
    if url.startswith(("blob:", "data:")):
        return JSONResponse({"ok": False, "msg": "blob:/data: 链接是页面临时数据，服务端拿不到；请在页面里直接另存"}, status_code=400)
    low = url.lower().split("?")[0]
    if low.endswith((".m3u8", ".m3u", ".mpd")):
        return JSONResponse({"ok": False, "msg": "视频流（m3u8/mpd）接口已预留，当前版本先不合并下载"}, status_code=400)
    is_local = _transfer.is_host_request(req)
    err = _validate_url(url, is_local)
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    save_dir = str(body.get("save_dir") or manager.config["default_dir"])
    p, err = _check_save_dir(save_dir, is_local)
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    limit = int(manager.config.get("speed_limit_kb") or 0)
    if limit <= 0 or limit > 512:
        limit = 512
    try:
        task = manager.add_task(url, p, connections=1, speed_limit_kb=limit, referer=referer)
    except Exception as e:
        logger.exception("拾取下载添加失败")
        return JSONResponse({"ok": False, "msg": f"添加失败: {e}"}, status_code=500)
    return {"ok": True, "task": task, "note": "单线程 512KB/s；只能降低被识别概率，不能保证不触发风控"}


@downloader_app.get("/api/browse")
async def api_browse(req: Request, path: str = ""):
    denied, ip = _guard(req)
    if denied:
        return denied
    _admin_denied = _transfer.deny_non_admin(req)
    if _admin_denied:
        return _admin_denied
    is_local = _transfer.is_host_request(req)
    root = Path(manager.config["default_dir"])
    if is_local:
        cur = Path(path) if path else root
    else:
        cur = Path(path) if path else root
        try:
            cur.resolve().relative_to(root.resolve())
        except Exception:
            cur = root
    result = {"ok": True, "path": "", "parent": "", "dirs": [], "drives": [], "is_local": is_local}
    try:
        cur = cur.resolve()
        if not cur.is_dir():
            cur = root
        result["path"] = str(cur)
        result["parent"] = "" if cur.parent == cur else str(cur.parent)
        try:
            for entry in sorted(os.scandir(cur), key=lambda e: e.name.lower()):
                if entry.is_dir() and not entry.name.startswith("$"):
                    result["dirs"].append({"name": entry.name, "path": entry.path})
        except PermissionError:
            result["dirs"] = []
        if is_local:
            drives = []
            for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
                d = Path(f"{letter}:\\")
                if d.exists():
                    drives.append({"name": f"{letter}:", "path": str(d)})
            result["drives"] = drives
    except Exception as e:
        return JSONResponse({"ok": False, "msg": f"无法读取目录: {e}"}, status_code=400)
    return result


@downloader_app.get("/api/file/{tid}")
async def api_file(tid: str, req: Request, password: str = ""):
    _admin_denied = _transfer.deny_non_admin(req)
    if _admin_denied:
        return _admin_denied
    ip = req.client.host if getattr(req, "client", None) else ""
    if _transfer.is_blacklisted(ip):
        return JSONResponse({"ok": False, "msg": "已被封禁"}, status_code=403)
    trusted = _transfer._is_trusted(req)
    if not trusted and password:
        ok, _err = await _transfer.verify_password_async(password, ip)
        trusted = ok
    if not trusted:
        return JSONResponse({"ok": False, "msg": "需要密码验证", "code": "auth_required"},
                            status_code=401)
    with manager.lock:
        task = manager._get(tid)
        if not task:
            return JSONResponse({"ok": False, "msg": "任务不存在"}, status_code=404)
        name = task.get("filename") or "download.bin"
        path = task.get("path")
        completed = task.get("status") == "completed"
    if not completed or not path or not os.path.isfile(path):
        return JSONResponse({"ok": False, "msg": "文件还没下载完成"}, status_code=409)
    try:
        _transfer.add_log("下载器取回", name, ip, source="download")
    except Exception:
        pass
    return FileResponse(path=path, filename=name, media_type="application/octet-stream")


@downloader_app.post("/api/open/{tid}")
async def api_open(tid: str, req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    if not _transfer.is_host_request(req):
        return JSONResponse({"ok": False, "msg": "只有本机能打开服务器上的文件夹"}, status_code=403)
    with manager.lock:
        task = manager._get(tid)
        if not task:
            return JSONResponse({"ok": False, "msg": "任务不存在"}, status_code=404)
        path = task.get("path") or task.get("save_dir")
    try:
        if path and os.path.isfile(path):
            subprocess.Popen(f'explorer /select,"{path}"')
        elif path and os.path.isdir(path):
            os.startfile(path)
        else:
            return JSONResponse({"ok": False, "msg": "文件不存在"}, status_code=404)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": f"打开失败: {e}"}, status_code=500)
    return {"ok": True}


@downloader_app.get("/api/log")
async def api_log(req: Request, tail: int = 200):
    denied, ip = _guard(req)
    if denied:
        return denied
    if not _transfer.is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限本机"}, status_code=403)
    try:
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        return {"ok": True, "lines": lines[-max(1, min(2000, int(tail))):]}
    except Exception as e:
        return {"ok": False, "lines": [], "msg": str(e)}


PlateRegistry.register(PlateInfo(
    name="downloader",
    display_name="下载器",
    description="多线程分段下载、断点续传、队列顺序执行",
    icon="fa-download",
    route_prefix="/apps/download",
    color="#22c55e",
    status="active",
    module="downloader",
), downloader_app)
