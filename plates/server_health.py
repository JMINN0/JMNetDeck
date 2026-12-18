# -*- coding: utf-8 -*-
# plates/server_health.py
# VPS 心跳检测（2026-11-24）
#
# 设计约束：
#   * 启动路径上不做任何网络请求：线程先睡 60 秒，第一次检测在 60 秒后
#   * 调度线程每 30 秒只做内存判断，真正检测丢给自己实现的守护线程池(2 个)，不等结果
#   * TCP connect 5 秒；第 2 次连续失败才做深度检测（ping/常见端口/SSH banner）
#   * 第 3 次连续失败才判定掉线，通知只发一次；恢复后清零
#   * 只要失败过 1 次就进入 60 秒退化窗口：SSH 接口先返回缓存，窗口过后才允许试一次
#   * state 写在 data/server_panel/health.json，临时文件 + os.replace
#   * Windows 系统通知由 tray_app.py 轮询 .notify.json 弹出，后端不直接弹窗
import io
import json
import os
import queue
import socket
import subprocess
import threading
import time
import traceback
from pathlib import Path

from . import server_panel as _panel

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "server_panel"
HEALTH_FILE = DATA_DIR / "health.json"
NOTIFY_FILE = DATA_DIR / ".notify.json"
# 【20261211】通知队列：聊天消息和 VPS 告警各写一条，避免单文件互相覆盖
NOTIFY_DIR = DATA_DIR / ".notify"

DEFAULT_SETTINGS = {
    "interval_ok": 3600,
    "interval_fail": 600,
    "fail_threshold": 3,
    "timeout_ms": 5000,
}

# 允许范围。测试要把 interval_ok 压到 10 秒，所以下限放到 5 秒。
_LIMITS = {
    "interval_ok": (5, 604800),
    "interval_fail": (5, 604800),
    "fail_threshold": (1, 20),
    "timeout_ms": (500, 30000),
}

_LOCK = threading.RLock()
_STATE = None                  # {"settings": {...}, "servers": {id: rec}}
_INFLIGHT = set()
_WORK_Q = queue.Queue()
_WORKERS = []
_STARTED = False
_STOP = threading.Event()
_TICK_SECONDS = 30
_FIRST_DELAY_SECONDS = 60
_DEGRADE_SECONDS = 60          # 失败 1 次后，SSH 接口的退化窗口


def _log(msg):
    try:
        _panel.log("[心跳] " + str(msg))
    except Exception:
        pass


def _blank_rec():
    return {
        "fail_count": 0,
        "last_check": 0,
        "last_ok": 0,
        "next_check": 0,
        "down": False,
        "muted": False,
        "note": "",
        "deep": "",
        "degraded_until": 0,
        # 【20261209】记录最近一次连通用的地址族和地址，前端显示「IPv6 直连」
        "used_host": "",
        "used_family": "",
    }


def _clean_settings(raw):
    """把外部传进来的设置压回允许范围，非法项用默认值，不让坏值写进文件。"""
    out = dict(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return out
    for key, (lo, hi) in _LIMITS.items():
        try:
            v = int(raw.get(key))
        except Exception:
            continue
        out[key] = max(lo, min(hi, v))
    return out


def _load_locked():
    """Lazy 载入 health.json。调用方必须持锁。只在第一次读盘。"""
    global _STATE
    if _STATE is not None:
        return _STATE
    settings = dict(DEFAULT_SETTINGS)
    servers = {}
    try:
        if HEALTH_FILE.exists():
            with io.open(HEALTH_FILE, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                settings = _clean_settings(d.get("settings"))
                raw = d.get("servers")
                if isinstance(raw, dict):
                    for sid, rec in raw.items():
                        if not isinstance(rec, dict):
                            continue
                        item = _blank_rec()
                        for k in item:
                            if k in rec:
                                item[k] = rec[k]
                        item["fail_count"] = int(item.get("fail_count") or 0)
                        item["down"] = bool(item.get("down"))
                        item["muted"] = bool(item.get("muted"))
                        for k in ("last_check", "last_ok", "next_check", "degraded_until"):
                            try:
                                item[k] = int(item.get(k) or 0)
                            except Exception:
                                item[k] = 0
                        item["note"] = str(item.get("note") or "")
                        item["deep"] = str(item.get("deep") or "")
                        servers[str(sid)] = item
    except Exception as e:
        _log("读取 health.json 失败，按默认值重来：%r" % (e,))
        settings = dict(DEFAULT_SETTINGS)
        servers = {}
    _STATE = {"settings": settings, "servers": servers}
    return _STATE


def _save_locked():
    """原子写 health.json。调用方必须持锁。"""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        st = _load_locked()
        tmp = str(HEALTH_FILE) + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(st, ensure_ascii=False, indent=1))
        os.replace(tmp, HEALTH_FILE)
    except Exception as e:
        _log("写 health.json 失败：%r" % (e,))


def enqueue_notify(key, title, msg):
    """把一条通知写进队列目录；托盘按顺序弹，避免单文件互相覆盖。"""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        NOTIFY_DIR.mkdir(parents=True, exist_ok=True)
        d = {"key": str(key or ""), "title": str(title or "工具箱消息"),
             "msg": str(msg or ""), "ts": time.time()}
        name = "%s-%s.json" % (time.strftime("%Y%m%d%H%M%S"), os.urandom(4).hex())
        tmp = str(NOTIFY_DIR / (name + ".tmp"))
        with io.open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False))
        os.replace(tmp, NOTIFY_DIR / name)
    except Exception as e:
        _log("写通知队列失败：%r" % (e,))


def clear_notify_key(key):
    """删掉队列里属于这个 key 的通知。"""
    try:
        if not NOTIFY_DIR.exists():
            return
        for p in NOTIFY_DIR.glob("*.json"):
            try:
                with io.open(p, encoding="utf-8") as f:
                    d = json.load(f)
                if str(d.get("key")) == str(key):
                    p.unlink()
            except Exception:
                pass
    except Exception:
        pass


def _write_notify(sid, cfg, fail_count):
    """写一条待弹的 Windows 通知；托盘 5 秒轮询后删掉。"""
    try:
        name = str(cfg.get("name") or cfg.get("host") or sid)
        host = str(cfg.get("host") or "")
        port = cfg.get("port") or 22
        enqueue_notify(sid, "管理面不可达",
                       "%s (%s:%s) 连续 %d 次无法连接（管理面）" % (name, host, port, int(fail_count)))
    except Exception as e:
        _log("写通知文件失败：%r" % (e,))


def _clear_notify(sid):
    """只删属于这台服务器的通知，避免误删别的服务器的待弹通知。"""
    clear_notify_key(sid)
    try:
        if not NOTIFY_FILE.exists():
            return
        with io.open(NOTIFY_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or str(d.get("id")) == str(sid):
            os.remove(NOTIFY_FILE)
    except Exception:
        pass


# ---------------- 检测 ----------------
def _tcp_probe(host, port, timeout_s):
    """返回 (ok, note)。异常类型只用来看原因，不往外抛。"""
    try:
        s = socket.create_connection((str(host), int(port)), timeout=timeout_s)
        try:
            s.close()
        except Exception:
            pass
        return True, "连接正常"
    except socket.timeout:
        return False, "TCP 超时"
    except ConnectionRefusedError:
        return False, "连接被拒绝"
    except socket.gaierror:
        return False, "域名解析失败"
    except OSError as e:
        return False, "TCP 连接失败：%s" % (str(e)[:80] or e.__class__.__name__)


def _ping_once(host):
    """Windows 自带 ping，一次，1 秒超时。失败了不抛异常。"""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(
            ["ping", "-n", "1", "-w", "1000", str(host)],
            capture_output=True, timeout=3, creationflags=flags,
        )
        return r.returncode == 0
    except Exception:
        return False


def _probe_alive(host, port):
    """深度检测：ping / 22 / 443 / 80 / SSH banner，任何一项通就算主机活。"""
    alive = []
    if _ping_once(host):
        alive.append("icmp")
    for p in (22, 443, 80):
        if int(p) == int(port):
            continue
        try:
            s = socket.create_connection((str(host), int(p)), timeout=1)
            s.close()
            alive.append("tcp%d" % p)
        except Exception:
            pass
    try:
        s = socket.create_connection((str(host), int(port)), timeout=3)
        try:
            s.settimeout(3)
            data = s.recv(128)
            if data:
                alive.append("banner")
        finally:
            s.close()
    except Exception:
        pass
    if alive:
        return "host_alive_port_closed", alive
    return "host_dead", []


def _job(sid, cfg, settings):
    """在 worker 线程里跑一次检测，结果写内存 + 落盘。"""
    probe_lock = _panel.acquire_probe(sid, 0)
    if probe_lock is None:
        # 同一台服务器已经有探测在跑：本次心跳跳过，3 秒后再试，不计失败
        with _LOCK:
            st = _load_locked()
            rec = st["servers"].get(sid)
            if rec is not None:
                rec["next_check"] = int(time.time() + 3)
                _save_locked()
        _log("%s 另一个探测在跑，心跳本次跳过" % sid)
        with _LOCK:
            _INFLIGHT.discard(sid)
        return
    try:
        host = str(cfg.get("host") or "")
        port = int(cfg.get("port") or 22)
        timeout_s = max(0.5, float(settings.get("timeout_ms") or 5000) / 1000.0)
        # 【20261209】先试 host6 再试 host，两边都失败才算离线。
        # 总预算仍然是 timeout_ms，IPv6 分摊 2 秒、IPv4 拿剩下的。
        _cands = _panel.candidate_hosts(cfg) or [("v4", host)]
        ok, note, used_fam, used_host = False, "", None, None
        _budget = timeout_s
        for _i, (_fam, _h) in enumerate(_cands):
            _t = 2.0 if _fam == "v6" else max(1.0, _budget)
            _t = min(_t, _budget)
            ok, note = _tcp_probe(_h, port, _t)
            if ok:
                used_fam, used_host = _fam, _h
                break
            _budget = max(0.5, _budget - _t)
            if _budget <= 0.5:
                break
        now = time.time()
        with _LOCK:
            st = _load_locked()
            rec = st["servers"].get(sid)
            if rec is None:
                rec = _blank_rec()
                st["servers"][sid] = rec
            if ok:
                was_down = bool(rec.get("down"))
                rec["fail_count"] = 0
                rec["last_check"] = int(now)
                rec["last_ok"] = int(now)
                rec["next_check"] = int(now + settings["interval_ok"])
                rec["down"] = False
                rec["note"] = "连接正常"
                rec["deep"] = ""
                rec["degraded_until"] = 0
                # 【20261209】记录这次用的地址，前端可以显示「IPv6 直连」
                try:
                    rec["used_host"] = used_host or ""
                    rec["used_family"] = used_fam or ""
                except Exception:
                    pass
                if was_down:
                    _clear_notify(sid)
                    _log("%s 已恢复（%s）" % (sid, used_fam or "-"))
            else:
                rec["fail_count"] = int(rec.get("fail_count") or 0) + 1
                rec["last_check"] = int(now)
                rec["note"] = note
                # 失败 1 次就进入 60 秒退化窗口；SSH 接口在这段时间只回缓存
                rec["degraded_until"] = int(now + _DEGRADE_SECONDS)
                # 第 2 次连续失败才做深度检测，避免每次都多花最多 7 秒
                if rec["fail_count"] >= 2 and not rec.get("deep"):
                    deep, alive = _probe_alive(host, port)
                    rec["deep"] = deep
                    if deep == "host_alive_port_closed":
                        _log("%s 深度检测：主机在线（%s），%s 端口不通" %
                             (sid, ",".join(alive) or "-", port))
                    else:
                        _log("%s 深度检测：ping/常见端口/banner 都不通" % sid)
                threshold = int(settings["fail_threshold"])
                if rec["fail_count"] >= threshold and not rec.get("down"):
                    rec["down"] = True
                    if not rec.get("muted"):
                        _write_notify(sid, cfg, rec["fail_count"])
                        _log("%s 判定管理面不可达，已写系统通知" % sid)
                rec["next_check"] = int(now + settings["interval_fail"])
            _save_locked()
    except Exception:
        _log("检测 %s 出错：%s" % (sid, traceback.format_exc()))
    finally:
        _panel.release_probe(probe_lock)
        with _LOCK:
            _INFLIGHT.discard(sid)


def _worker_loop():
    """守护线程：只从队列取任务，退出时不会拖住解释器。"""
    while True:
        item = _WORK_Q.get()
        try:
            if item is None:
                return
            fn, args = item
            try:
                fn(*args)
            except Exception:
                _log("worker 执行出错：%s" % traceback.format_exc())
        finally:
            _WORK_Q.task_done()


def _ensure_workers():
    """第一次提交任务时才起 2 个守护线程，启动路径上不建线程。"""
    with _LOCK:
        if _WORKERS:
            return
        for i in range(2):
            t = threading.Thread(target=_worker_loop, name="jm-health-%d" % i, daemon=True)
            t.start()
            _WORKERS.append(t)
    _log("检测 worker 已启动：%d 个守护线程（daemon=%s）" %
         (len(_WORKERS), ",".join(str(t.daemon) for t in _WORKERS)))


def _submit(sid, cfg, settings):
    with _LOCK:
        if sid in _INFLIGHT:
            return False
        _INFLIGHT.add(sid)
    try:
        _ensure_workers()
        _WORK_Q.put((_job, (sid, dict(cfg), dict(settings))))
        return True
    except Exception:
        with _LOCK:
            _INFLIGHT.discard(sid)
        _log("提交检测任务失败：%s" % sid)
        return False


def _reconcile():
    """把内存状态和 servers.json 对齐：新服务器初始化，删掉的清掉。"""
    try:
        servers = _panel.load_servers().get("servers", [])
    except Exception:
        servers = []
    known = {str(s.get("id")) for s in servers if s.get("id")}
    now = time.time()
    dirty = False
    with _LOCK:
        st = _load_locked()
        for sid in list(st["servers"].keys()):
            if sid not in known:
                st["servers"].pop(sid, None)
                dirty = True
                _log("服务器 %s 已删除，清掉健康状态" % sid)
        for s in servers:
            sid = str(s.get("id") or "")
            if not sid:
                continue
            if sid not in st["servers"]:
                st["servers"][sid] = _blank_rec()
                st["servers"][sid]["next_check"] = int(now)
                dirty = True
        if dirty:
            _save_locked()
        return list(servers), dict(st["settings"])


def _tick():
    servers, settings = _reconcile()
    now = time.time()
    for s in servers:
        sid = str(s.get("id") or "")
        if not sid:
            continue
        with _LOCK:
            rec = _load_locked()["servers"].get(sid)
            if rec is None:
                continue
            due = int(rec.get("next_check") or 0) <= now
            if not due:
                continue
            # 静音只压通知，不停检测：恢复后能自动撤卡片
        _submit(sid, s, settings)


def _loop():
    # 不在启动路径上做网络请求：先睡 60 秒，再开始第一次检测
    if _STOP.wait(_FIRST_DELAY_SECONDS):
        return
    _log("心跳线程开始工作 tid=%s（首次检测延迟 %d 秒，调度 %d 秒）" %
         (threading.get_ident(), _FIRST_DELAY_SECONDS, _TICK_SECONDS))
    while not _STOP.is_set():
        try:
            _tick()
        except Exception:
            _log("调度出错：%s" % traceback.format_exc())
        _STOP.wait(_TICK_SECONDS)


def start():
    """由 launcher.__main__ 调用：只起调度线程，不做检测、不读大文件、不联网。"""
    global _STARTED
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True
    t = threading.Thread(target=_loop, name="jm-health-scheduler", daemon=True)
    t.start()


# ---------------- 给接口用 ----------------
def gate(sid, force=False):
    """SSH 接口的前置判断。

    * 没失败过：放行
    * 失败过 1 次以上：60 秒退化窗口内只回缓存；窗口过了放行一次并续 60 秒
    * force=True：跳过窗口，仍然续 60 秒（手动「一键诊断」用）
    只读写内存和 health.json，不联网。
    """
    sid = str(sid or "")
    now = time.time()
    with _LOCK:
        st = _load_locked()
        rec = st["servers"].get(sid)
        if rec is None:
            rec = _blank_rec()
            st["servers"][sid] = rec
        fc = int(rec.get("fail_count") or 0)
        du = int(rec.get("degraded_until") or 0)
        allowed = True
        reason = "ok"
        if fc > 0:
            if force:
                allowed = True
                reason = "force"
            elif now >= du:
                allowed = True
                reason = "degraded_retry"
            else:
                allowed = False
                reason = "degraded"
        if allowed and fc > 0:
            rec["degraded_until"] = int(now + _DEGRADE_SECONDS)
            _save_locked()
            du = rec["degraded_until"]
        info = {
            "id": sid,
            "down": bool(rec.get("down")),
            "muted": bool(rec.get("muted")),
            "fail_count": fc,
            "last_check": int(rec.get("last_check") or 0),
            "last_ok": int(rec.get("last_ok") or 0),
            "next_check": int(rec.get("next_check") or 0),
            "note": rec.get("note") or "",
            "deep": rec.get("deep") or "",
            "degraded_until": du,
            "degraded_left": max(0, int(du - now)),
            "allowed": bool(allowed),
            "reason": reason,
            "blocked": not allowed,
        }
    return info


def note_ssh_ok(sid):
    """SSH 真连上了：比 TCP 探测更可信，立刻退出退化/掉线状态。"""
    sid = str(sid or "")
    if not sid:
        return
    now = time.time()
    with _LOCK:
        st = _load_locked()
        rec = st["servers"].get(sid)
        if rec is None:
            return
        # 已经正常就不用每次命令成功都重写 health.json
        if not rec.get("fail_count") and not rec.get("down") and not rec.get("degraded_until"):
            return
        was_down = bool(rec.get("down"))
        settings = st["settings"]
        rec["fail_count"] = 0
        rec["last_ok"] = int(now)
        rec["next_check"] = int(now + settings["interval_ok"])
        rec["down"] = False
        rec["note"] = "连接正常"
        rec["deep"] = ""
        rec["degraded_until"] = 0
        _save_locked()
    if was_down:
        _clear_notify(sid)
        _log("%s SSH 连接成功，已恢复正常" % sid)


def get_state():
    """返回所有服务器健康状态；只读内存，坏了就用默认值，不抛。"""
    with _LOCK:
        st = _load_locked()
        settings = dict(st["settings"])
        recs = {k: dict(v) for k, v in st["servers"].items()}
    try:
        servers = _panel.load_servers().get("servers", [])
    except Exception:
        servers = []
    rows = []
    now = int(time.time())
    for s in servers:
        sid = str(s.get("id") or "")
        rec = dict(_blank_rec())
        rec.update(recs.get(sid) or {})
        du = int(rec.get("degraded_until") or 0)
        rows.append({
            "id": sid,
            "name": s.get("name") or s.get("host") or sid,
            "host": s.get("host") or "",
            # 【20261209】补 host6 和实际使用的地址，前端可以显示「IPv6 直连」
            "host6": s.get("host6") or "",
            "used_host": rec.get("used_host") or "",
            "used_family": rec.get("used_family") or "",
            "port": s.get("port") or 22,
            "fail_count": int(rec.get("fail_count") or 0),
            "last_check": int(rec.get("last_check") or 0),
            "last_ok": int(rec.get("last_ok") or 0),
            "next_check": int(rec.get("next_check") or 0),
            "down": bool(rec.get("down")),
            "muted": bool(rec.get("muted")),
            "note": rec.get("note") or "",
            "deep": rec.get("deep") or "",
            "degraded_until": du,
            "degraded_left": max(0, int(du - now)),
        })
    return {"ok": True, "now": now, "settings": settings, "servers": rows}


def update_settings(body):
    """改检测参数；改完把下次检测提前到 2 秒后，新节奏立刻生效。"""
    with _LOCK:
        st = _load_locked()
        st["settings"] = _clean_settings(body or {})
        now = time.time()
        for rec in st["servers"].values():
            rec["next_check"] = int(now + 2)
        _save_locked()
        settings = dict(st["settings"])
    _log("检测参数已更新：%s" % json.dumps(settings, ensure_ascii=False))
    return {"ok": True, "settings": settings}


def ack(body):
    """mute / unmute / next。返回值给前端立即更新卡片。"""
    body = body if isinstance(body, dict) else {}
    sid = str(body.get("id") or "")
    action = str(body.get("action") or "")
    if not sid:
        return {"ok": False, "error": "缺少 id"}
    if action not in ("mute", "unmute", "next"):
        return {"ok": False, "error": "action 只能是 mute / unmute / next"}
    cfg = _panel.find_server(sid)
    if cfg is None:
        return {"ok": False, "error": "没有这台服务器：%s" % sid}
    minutes = 0
    if action == "next":
        try:
            minutes = int(body.get("minutes"))
        except Exception:
            return {"ok": False, "error": "minutes 必须是数字"}
        if not 30 <= minutes <= 14400:
            return {"ok": False, "error": "minutes 范围是 30–14400"}
    with _LOCK:
        st = _load_locked()
        rec = st["servers"].get(sid)
        if rec is None:
            rec = _blank_rec()
            st["servers"][sid] = rec
        if action == "mute":
            rec["muted"] = True
            _clear_notify(sid)
        elif action == "unmute":
            rec["muted"] = False
            if rec.get("down"):
                _write_notify(sid, cfg, rec.get("fail_count") or 0)
        else:
            rec["next_check"] = int(time.time() + minutes * 60)
        _save_locked()
        out = dict(rec)
    _log("ack %s %s%s" % (sid, action, (" %d 分钟" % minutes) if minutes else ""))
    return {"ok": True, "id": sid, "state": out}


def request_check(sid):
    """手动检测：只投递任务，立刻返回，不等 SSH/TCP。"""
    sid = str(sid or "")
    cfg = _panel.find_server(sid)
    if cfg is None:
        return {"ok": False, "error": "没有这台服务器：%s" % sid}
    with _LOCK:
        st = _load_locked()
        rec = st["servers"].get(sid)
        if rec is None:
            rec = _blank_rec()
            st["servers"][sid] = rec
        rec["next_check"] = 0
        _save_locked()
        settings = dict(st["settings"])
        busy = sid in _INFLIGHT
    queued = False if busy else _submit(sid, cfg, settings)
    return {"ok": True, "id": sid, "queued": bool(queued), "busy": bool(busy)}


# ---------------- 给 server_panel 的钩子 ----------------
def forget_server(sid):
    """删除服务器时把对应健康状态一起清掉。"""
    sid = str(sid or "")
    with _LOCK:
        st = _load_locked()
        if sid in st["servers"]:
            st["servers"].pop(sid, None)
            _save_locked()
    _clear_notify(sid)


def note_server_saved(sid):
    """保存服务器后确保状态里有这一项，并尽快检测一次。"""
    sid = str(sid or "")
    if not sid:
        return
    with _LOCK:
        st = _load_locked()
        if sid not in st["servers"]:
            st["servers"][sid] = _blank_rec()
            _save_locked()
