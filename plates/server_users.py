# -*- coding: utf-8 -*-
# plates/server_users.py
# 远程服务器页「用户流量」只读接口（2026-11-24）
#
# 约束：
#   * 只读：sing-box config.json、/var/lib/jm-traffic/traffic.db（mode=ro）、
#     /var/www/sub/*/status.json；不写服务器配置，不增删用户。
#   * 用户名单只取 sing-box config.json 的 users[].name；不返回 UUID/token/客户端配置。
#   * 月份在服务器上按 Asia/Taipei 计算；month 参数只接受 YYYY-MM。
#   * 60 秒缓存；同一台服务器共用 server_panel 的单飞锁。
import io
import json
import re
import shlex
import threading
import time
import traceback
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "server_panel"
CACHE_FILE = DATA_DIR / "users.json"
CACHE_SECONDS = 60

_CACHE_LOCK = threading.RLock()
_CACHE = None
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

# 固定只读脚本。month 通过 argv 传入，不拼进脚本内容。
_REMOTE_PY = r'''
import datetime, glob, json, re, sqlite3, sys

TOKEN_RE = re.compile(r"/var/www/sub/[0-9a-fA-F]{8,}/")


def mask_path(s):
    """把订阅 token 目录打码，异常文本里也不能带出来。"""
    return TOKEN_RE.sub("/var/www/sub/<token>/", str(s))


def taipei_now():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))

def add_month(m, delta):
    y = int(m[:4]); mo = int(m[5:7])
    mo += delta
    while mo < 1:
        mo += 12; y -= 1
    while mo > 12:
        mo -= 12; y += 1
    return "%04d-%02d" % (y, mo)

now = taipei_now()
server_month = now.strftime("%Y-%m")
arg_month = sys.argv[1].strip() if len(sys.argv) > 1 else ""
month = arg_month or server_month

errors = {}
names = []
try:
    with open("/etc/sing-box/config.json", "r", encoding="utf-8") as f:
        cfg = json.load(f)
    inbounds = cfg.get("inbounds") or []
    chosen = inbounds[0] if inbounds else {}
    users = chosen.get("users") or []
    if not users:
        for ib in inbounds:
            if ib.get("users"):
                users = ib.get("users") or []
                break
    for u in users:
        n = str((u or {}).get("name") or "").strip()
        if n and n not in names:
            names.append(n)
except Exception as e:
    errors["config"] = "%s: %s" % (e.__class__.__name__, e)

rows = {}
try:
    conn = sqlite3.connect("file:/var/lib/jm-traffic/traffic.db?mode=ro", uri=True, timeout=3)
    try:
        for r in conn.execute("SELECT user, uplink, downlink FROM monthly WHERE month=?", (month,)):
            rows[str(r[0])] = (int(r[1] or 0), int(r[2] or 0))
    finally:
        conn.close()
except Exception as e:
    errors["db"] = "%s: %s" % (e.__class__.__name__, e)

# config 读不到时，用 DB 里有的用户名兜底；正常路径仍以 config 为准
if not names and rows:
    names = sorted(rows.keys())

out_users = []
for n in names:
    if n in rows:
        up, down = rows[n]
        out_users.append({"name": n, "uplink": up, "downlink": down, "total": up + down})
    else:
        out_users.append({"name": n, "uplink": 0, "downlink": 0, "total": 0, "no_data": True})
out_users.sort(key=lambda x: (-x["total"], x["name"]))

plan = None
online = None
try:
    paths = sorted(glob.glob("/var/www/sub/*/status.json"))
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8") as f:
                s = json.load(f)
            total = int(s.get("total") or 0)
            used = int(s.get("used") or 0)
            try:
                remaining = int(s.get("remaining"))
            except Exception:
                remaining = max(0, total - used)
            plan = {"total": total, "used": used, "remaining": remaining,
                    "expire": str(s.get("expire") or "")}
            online = {"conns": int(s.get("conns") or 0),
                      "ip_count": int(s.get("ip_count") or 0)}
            break
        except Exception as e:
            errors["status"] = "%s: %s" % (mask_path(p), mask_path(e))
except Exception as e:
    errors["status"] = "%s: %s" % (e.__class__.__name__, mask_path(e))

out = {
    "month": month,
    "server_month": server_month,
    "prev_month": add_month(server_month, -1),
    "generated": now.strftime("%Y-%m-%d %H:%M:%S"),
    "users": out_users,
    "plan": plan,
    "online": online,
}
if errors:
    out["errors"] = errors
print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
'''


def _panel():
    from . import server_panel
    return server_panel


def _load_cache_locked():
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    _CACHE = {"updated": 0, "entries": {}}
    try:
        if CACHE_FILE.exists():
            with io.open(CACHE_FILE, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                _CACHE["updated"] = int(d.get("updated") or 0)
                if isinstance(d.get("entries"), dict):
                    _CACHE["entries"] = d["entries"]
    except Exception:
        _CACHE = {"updated": 0, "entries": {}}
    return _CACHE


def _save_cache_locked():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        c = _load_cache_locked()
        c["updated"] = int(time.time())
        tmp = str(CACHE_FILE) + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(c, ensure_ascii=False, indent=1))
        import os
        os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


def _cache_key(sid, month):
    return "%s|%s" % (str(sid or ""), str(month or "current"))


def _get_cached(sid, month, force):
    if force:
        return None
    now = time.time()
    with _CACHE_LOCK:
        rec = (_load_cache_locked().get("entries") or {}).get(_cache_key(sid, month))
        if not isinstance(rec, dict):
            return None
        try:
            ts = int(rec.get("ts") or 0)
        except Exception:
            ts = 0
        if now - ts > CACHE_SECONDS:
            return None
        return rec


def run_users(sid, month="", force=False):
    p = _panel()
    if not sid:
        return {"ok": False, "error": "没有指定服务器 id"}
    month = str(month or "").strip()
    if month and not _MONTH_RE.match(month):
        return {"ok": False, "error": "month 必须是 YYYY-MM"}
    s = p.find_server(sid)
    if not s:
        return {"ok": False, "error": "没有这台服务器: %s" % sid}

    cached = _get_cached(sid, month, force)
    if cached:
        return {"ok": True, "cached": True, "ts": cached.get("ts"),
                "result": cached.get("result")}

    lock = p.acquire_probe(sid, 0)
    if lock is None:
        return {"ok": False, "busy": True, "id": sid, "error": "正在检测中，请稍候"}
    try:
        cached = _get_cached(sid, month, force)
        if cached:
            return {"ok": True, "cached": True, "ts": cached.get("ts"),
                    "result": cached.get("result")}
        blocked = p._ssh_block(sid, force)
        if blocked:
            return blocked
        conn = p.get_conn(sid)
        arg = (" " + shlex.quote(month)) if month else ""
        cmd = ("LC_ALL=C.UTF-8 PYTHONIOENCODING=utf-8 python3 -%s <<'PY'\n%s\nPY"
               % (arg, _REMOTE_PY))
        rc, out, err = conn.run(cmd, timeout=20)
        if rc != 0:
            msg = (err or out or "").strip()[-500:]
            return {"ok": False, "error": "远程读取失败 rc=%s %s" % (rc, msg)}
        lines = [ln for ln in (out or "").splitlines() if ln.strip().startswith("{")]
        if not lines:
            return {"ok": False, "error": "远程没有返回 JSON：%s" % ((out or err or "")[-300:])}
        data = json.loads(lines[-1])
        users = []
        for u in data.get("users") or []:
            if not isinstance(u, dict):
                continue
            name = str(u.get("name") or "").strip()
            if not name:
                continue
            up = int(u.get("uplink") or 0)
            down = int(u.get("downlink") or 0)
            item = {"name": name, "uplink": up, "downlink": down,
                    "total": int(u.get("total") if u.get("total") is not None else up + down)}
            if u.get("no_data"):
                item["no_data"] = True
            users.append(item)
        users.sort(key=lambda x: (-x["total"], x["name"]))
        result = {
            "month": str(data.get("month") or month),
            "server_month": str(data.get("server_month") or data.get("month") or month),
            "prev_month": str(data.get("prev_month") or ""),
            "generated": str(data.get("generated") or ""),
            "users": users,
            "plan": data.get("plan") if isinstance(data.get("plan"), dict) else None,
            "online": data.get("online") if isinstance(data.get("online"), dict) else None,
        }
        if isinstance(data.get("errors"), dict) and data["errors"]:
            result["errors"] = data["errors"]
        with _CACHE_LOCK:
            c = _load_cache_locked()
            c.setdefault("entries", {})[_cache_key(sid, month)] = {
                "ts": int(time.time()), "result": result}
            _save_cache_locked()
        return {"ok": True, "cached": False, "ts": int(time.time()), "result": result}
    except Exception as e:
        p.log("[用户流量] %s" % traceback.format_exc())
        return {"ok": False, "error": "%s: %s" % (e.__class__.__name__, str(e)[:300])}
    finally:
        p.release_probe(lock)


router = APIRouter()


@router.get("/api/users")
def ep_users(req: Request):
    p = _panel()
    denied, _ip = p._guard(req)
    if denied:
        return denied
    sid = req.query_params.get("id")
    month = req.query_params.get("month") or ""
    force = str(req.query_params.get("force") or "").strip().lower() in ("1", "true", "yes", "on")
    try:
        return run_users(sid, month, force)
    except Exception as e:
        p.log("[用户流量] 接口异常：%s" % traceback.format_exc())
        return JSONResponse({"ok": False, "error": str(e) or e.__class__.__name__}, status_code=200)
