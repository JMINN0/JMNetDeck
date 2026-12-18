# -*- coding: utf-8 -*-
# plates/mcp_panel.py
# MCP 接入板块 —— 让 AI 客户端用一把钥匙读工具箱状态、按权限做受限操作。
#
# 设计约束（JMINNO 2026-10-22）:
#   * 钥匙只在数据库里存 SHA256，明文 secret 只在创建成功的那一次返回
#   * 数据落在工具箱自己的 data/mcp.db（标准库 sqlite3，WAL + busy_timeout），
#     每次操作新建连接，不引入新依赖
#   * 三档权限: read 只读 / write 读 + 受限写 / full 读 + 写 + 执行命令与控服务
#   * 服务器、线路池、下载器的能力一律调用现有板块的公开函数，不复制、不改写
#   * MCP 端点由 PlateRegistry 挂载，和页面开不开没有关系
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import sqlite3
import sys
import threading
import time
import requests
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import PlateInfo, PlateRegistry
from . import server_panel as _panel

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_FILE = Path(os.environ.get("JM_MCP_DB") or (DATA_DIR / "mcp.db"))
LOG_FILE = DATA_DIR / "mcp.log"
STATIC_DIR = BASE_DIR / "static"

VERSION = "20261024-1620"
MCP_SERVER_VERSION = "20261022"
MCP_SERVER_NAME = "jm-toolbox"
PROTOCOL_VERSION = "2024-11-05"

PERM_RANK = {"read": 1, "write": 2, "full": 3}
PERM_TXT = {"read": "只读", "write": "可写", "full": "完全"}
PERM_HELP = {
    "read": "只能读服务器、线路池、日志和下载任务的状态。",
    "write": "能读，另外可以切换线路、重启服务。",
    "full": "能读能写，还能启停服务、在服务器上执行命令。",
}

# 日志源别名：面板的 LOGSRC 里没有名叫 journal 的源，
# 这里把常用叫法落到真实条目上，避免默认参数直接报错。
SRC_ALIAS = {"journal": "sing-box", "ssh": "sshd", "nginx日志": "nginx"}
MAX_LOG_DETAIL = 500
MAX_CMD_LEN = 2000

# 【20261212】正在进行的 MCP 操作：主页面据此显示“正在被密钥操作”
ACTIVE_LOCK = threading.Lock()
ACTIVE = {}
_ACTIVE_SEQ = 0

# 各类日志的默认上限；full 是高危操作，留得更多
LOG_LIMIT_DEFAULTS = {"read": 1000, "write": 1000, "full": 5000,
                      "denied": 1000, "connection": 1000, "operation": 1000}

logger = logging.getLogger("jm.mcp")
logger.setLevel(logging.INFO)
if not logger.handlers:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        from logging.handlers import RotatingFileHandler

        _h = RotatingFileHandler(str(LOG_FILE), maxBytes=1024 * 1024,
                                 backupCount=2, encoding="utf-8")
        _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(_h)
    except Exception:
        pass


# ---------------- 数据库 ----------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (
    id TEXT PRIMARY KEY,
    name TEXT,
    secret_hash TEXT,
    perm TEXT,
    enabled INTEGER,
    max_calls INTEGER,
    max_minutes INTEGER,
    used INTEGER,
    created_at REAL,
    last_at REAL,
    expires_at REAL,
    last_ip TEXT DEFAULT '',
    last_mac TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key_id TEXT,
    key_name TEXT,
    tool TEXT,
    ok INTEGER,
    ms INTEGER,
    detail TEXT,
    ts REAL,
    ip TEXT DEFAULT '',
    kind TEXT DEFAULT 'operation',
    started_at REAL DEFAULT 0,
    ended_at REAL DEFAULT 0,
    category TEXT DEFAULT '',
    status TEXT DEFAULT 'done'
);
CREATE TABLE IF NOT EXISTS settings (
    k TEXT PRIMARY KEY,
    v TEXT
);
CREATE INDEX IF NOT EXISTS idx_mcp_logs_key ON logs(key_id, id);
CREATE INDEX IF NOT EXISTS idx_mcp_logs_ts ON logs(ts);
CREATE INDEX IF NOT EXISTS idx_mcp_keys_hash ON keys(secret_hash);
CREATE TABLE IF NOT EXISTS ai_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id TEXT UNIQUE,
    toolbox TEXT,
    sender TEXT,
    sender_key TEXT,
    target TEXT,
    kind TEXT,
    body TEXT,
    wake INTEGER DEFAULT 0,
    wake_status TEXT DEFAULT '',
    peer TEXT DEFAULT '',
    origin TEXT DEFAULT 'local',
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_ai_messages_target ON ai_messages(target, id);
CREATE TABLE IF NOT EXISTS ai_reads (
    key_id TEXT,
    msg_id INTEGER,
    ts REAL,
    PRIMARY KEY (key_id, msg_id)
);
CREATE TABLE IF NOT EXISTS ai_peers (
    name TEXT PRIMARY KEY,
    url TEXT,
    secret TEXT,
    created_at REAL,
    last_at REAL,
    last_status TEXT
);
CREATE TABLE IF NOT EXISTS ai_agents (
    key_id TEXT PRIMARY KEY,
    wake_url TEXT,
    updated_at REAL
);
"""

_DB_READY = False
_DB_LOCK = threading.Lock()


def _connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    Path(DB_FILE).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_FILE), timeout=10.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def _ensure_db():
    global _DB_READY
    if _DB_READY:
        return
    with _DB_LOCK:
        if _DB_READY:
            return
        con = _connect()
        try:
            con.executescript(SCHEMA)
            # 兼容旧数据库：后来才加的客户端来源字段
            for col in ("last_ip", "last_mac"):
                try:
                    con.execute("ALTER TABLE keys ADD COLUMN %s TEXT DEFAULT ''" % col)
                except Exception:
                    pass
            # 日志也要记来源 IP 和类别：connection=连接，operation=调用工具
            for col, ddl in (
                ("ip", "ALTER TABLE logs ADD COLUMN ip TEXT DEFAULT ''"),
                ("kind", "ALTER TABLE logs ADD COLUMN kind TEXT DEFAULT 'operation'"),
                ("started_at", "ALTER TABLE logs ADD COLUMN started_at REAL DEFAULT 0"),
                ("ended_at", "ALTER TABLE logs ADD COLUMN ended_at REAL DEFAULT 0"),
                ("category", "ALTER TABLE logs ADD COLUMN category TEXT DEFAULT ''"),
                ("status", "ALTER TABLE logs ADD COLUMN status TEXT DEFAULT 'done'"),
            ):
                try:
                    con.execute(ddl)
                except Exception:
                    pass
            # 上次进程崩溃留下的 running 记录，标成 interrupted，避免一直显示“目前”
            try:
                con.execute(
                    "UPDATE logs SET status='interrupted', "
                    "ended_at=COALESCE(NULLIF(started_at,0), ts) WHERE status='running'")
            except Exception:
                pass
            # 旧日志 category 为空：归到 operation，并加分类索引
            try:
                con.execute("CREATE INDEX IF NOT EXISTS idx_mcp_logs_cat ON logs(category, id)")
            except Exception:
                pass
            try:
                con.execute("UPDATE logs SET category='operation' "
                            "WHERE category IS NULL OR category=''")
            except Exception:
                pass
            try:
                for _cat in ("read", "write", "full", "denied", "connection", "operation"):
                    _prune_logs(con, _cat)
            except Exception:
                pass
            con.commit()
        finally:
            con.close()
        _DB_READY = True


@contextmanager
def _db():
    _ensure_db()
    con = _connect()
    try:
        yield con
        con.commit()
    finally:
        con.close()


def _get_setting(con, k, default=""):
    row = con.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
    return row["v"] if row else default


def _set_setting(con, k, v):
    con.execute("INSERT INTO settings (k, v) VALUES (?, ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


# ---------------- 钥匙 ----------------
def _to_int(value, default=0, low=0, high=100000000):
    try:
        n = int(float(value))
    except Exception:
        return default
    return max(low, min(high, n))


def _mask_secret():
    # 数据库里只留哈希，谁也还原不出明文，所以管理页统一显示这个掩码。
    return "mcp_" + "•" * 8


def _key_dict(row):
    now = time.time()
    max_calls = int(row["max_calls"] or 0)
    used = int(row["used"] or 0)
    expires_at = float(row["expires_at"] or 0)
    minutes_left = None
    if expires_at > 0:
        minutes_left = max(0, int((expires_at - now) // 60))
    perm = row["perm"] or "read"
    return {
        "id": row["id"],
        "name": row["name"] or "",
        "perm": perm,
        "perm_text": PERM_TXT.get(perm, perm),
        "enabled": bool(row["enabled"]),
        "max_calls": max_calls,
        "max_minutes": int(row["max_minutes"] or 0),
        "used": used,
        "calls_left": max(0, max_calls - used) if max_calls > 0 else None,
        "created_at": float(row["created_at"] or 0),
        "last_at": float(row["last_at"] or 0),
        "expires_at": expires_at,
        "minutes_left": minutes_left,
        "expired": bool(expires_at > 0 and now >= expires_at),
        "last_ip": row["last_ip"] if "last_ip" in row.keys() else "",
        "last_mac": row["last_mac"] if "last_mac" in row.keys() else "",
        "secret": _mask_secret(),
        "secret_masked": True,
    }


def _touch_key_client(key, ip):
    """记录最近一次 MCP 客户端来源；局域网内尝试补 MAC，公网留空。"""
    if not key or not key.get("id"):
        return
    ip = str(ip or "").strip()
    if not ip:
        return
    try:
        with _db() as con:
            row = con.execute("SELECT last_ip, last_mac FROM keys WHERE id=?",
                              (key["id"],)).fetchone()
            if row and row["last_ip"] == ip:
                return
    except Exception:
        pass
    mac = ""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
        if addr.is_private and not addr.is_loopback:
            from . import net_diag as _nd
            mac = _nd.get_mac_for_ip(ip) or ""
    except Exception:
        mac = ""
    try:
        with _db() as con:
            row = con.execute("SELECT last_ip, last_mac FROM keys WHERE id=?",
                              (key["id"],)).fetchone()
            if row and row["last_ip"] == ip and row["last_mac"] == mac:
                return
            con.execute("UPDATE keys SET last_ip=?, last_mac=? WHERE id=?",
                        (ip, mac, key["id"]))
    except Exception:
        pass


def create_key(name="", perm="read", max_calls=0, max_minutes=0, enabled=False):
    perm = str(perm or "read").strip().lower()
    if perm not in PERM_RANK:
        return {"ok": False, "error": "权限只能是 read、write 或 full"}
    name = (str(name or "").strip() or "AI 钥匙")[:40]
    mc = _to_int(max_calls, 0, 0, 100000000)
    mm = _to_int(max_minutes, 0, 0, 525600)
    kid = secrets.token_hex(6)                      # 12 位十六进制
    secret = "mcp_" + secrets.token_urlsafe(24)     # 32 位 urlsafe 字符
    secret_hash = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    now = time.time()
    expires_at = now + mm * 60 if mm > 0 else 0.0
    with _db() as con:
        con.execute(
            "INSERT INTO keys (id, name, secret_hash, perm, enabled, max_calls, "
            "max_minutes, used, created_at, last_at, expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (kid, name, secret_hash, perm, 1 if enabled else 0, mc, mm, 0, now, 0.0, expires_at))
        row = con.execute("SELECT * FROM keys WHERE id=?", (kid,)).fetchone()
    logger.info("创建钥匙 %s 权限=%s 次数上限=%s 时长上限=%s 分钟 启用=%s",
                kid, perm, mc, mm, bool(enabled))
    return {"ok": True, "id": kid, "secret": secret, "secret_once": True,
            "enabled": bool(enabled), "key": _key_dict(row)}


def update_key(kid, patch):
    kid = str(kid or "").strip()
    if not kid:
        return {"ok": False, "error": "缺少钥匙 id"}
    with _db() as con:
        row = con.execute("SELECT * FROM keys WHERE id=?", (kid,)).fetchone()
        if not row:
            return {"ok": False, "error": "没有这把钥匙"}
        name = str(patch.get("name", row["name"]) or "").strip() or "AI 钥匙"
        name = name[:40]
        perm = str(patch.get("perm", row["perm"]) or "read").strip().lower()
        if perm not in PERM_RANK:
            return {"ok": False, "error": "权限只能是 read、write 或 full"}
        mc = _to_int(patch.get("max_calls", row["max_calls"]), 0, 0, 100000000)
        mm = _to_int(patch.get("max_minutes", row["max_minutes"]), 0, 0, 525600)
        enabled = row["enabled"]
        if "enabled" in patch:
            enabled = 1 if patch.get("enabled") else 0
        created_at = float(row["created_at"] or time.time())
        expires_at = created_at + mm * 60 if mm > 0 else 0.0
        con.execute(
            "UPDATE keys SET name=?, perm=?, max_calls=?, max_minutes=?, "
            "enabled=?, expires_at=? WHERE id=?",
            (name, perm, mc, mm, enabled, expires_at, kid))
        row = con.execute("SELECT * FROM keys WHERE id=?", (kid,)).fetchone()
    logger.info("更新钥匙 %s 权限=%s 次数上限=%s 时长上限=%s 启用=%s",
                kid, perm, mc, mm, enabled)
    return {"ok": True, "key": _key_dict(row)}


def toggle_key(kid, enabled):
    kid = str(kid or "").strip()
    if not kid:
        return {"ok": False, "error": "缺少钥匙 id"}
    val = 1 if enabled else 0
    with _db() as con:
        cur = con.execute("UPDATE keys SET enabled=? WHERE id=?", (val, kid))
        if cur.rowcount == 0:
            return {"ok": False, "error": "没有这把钥匙"}
    logger.info("钥匙 %s 启用=%s", kid, val)
    return {"ok": True, "id": kid, "enabled": bool(val)}


def delete_key(kid):
    kid = str(kid or "").strip()
    if not kid:
        return {"ok": False, "error": "缺少钥匙 id"}
    with _db() as con:
        cur = con.execute("DELETE FROM keys WHERE id=?", (kid,))
        if cur.rowcount == 0:
            return {"ok": False, "error": "没有这把钥匙"}
    logger.info("删除钥匙 %s", kid)
    return {"ok": True, "id": kid}


def reset_usage(kid):
    kid = str(kid or "").strip()
    if not kid:
        return {"ok": False, "error": "缺少钥匙 id"}
    with _db() as con:
        cur = con.execute("UPDATE keys SET used=0 WHERE id=?", (kid,))
        if cur.rowcount == 0:
            return {"ok": False, "error": "没有这把钥匙"}
    logger.info("重置钥匙 %s 的已用次数", kid)
    return {"ok": True, "id": kid, "used": 0,
            "note": "只把已用次数清零，时长仍然从创建时算起。"}


def stop_all():
    with _db() as con:
        cur = con.execute("UPDATE keys SET enabled=0")
        _set_setting(con, "global_stop_at", time.time())
        count = cur.rowcount
    logger.info("全局停用，影响 %s 把钥匙", count)
    return {"ok": True, "stopped": count}


def clear_all_keys():
    """服务器启动/关闭时清空 MCP 钥匙，避免旧钥匙跨重启继续有效。"""
    with _db() as con:
        cur = con.execute("DELETE FROM keys")
        try:
            con.execute("DELETE FROM ai_agents")
        except Exception:
            pass
        count = cur.rowcount
    logger.info("服务器重启/关闭：清除 MCP 钥匙 %s 把", count)
    return {"ok": True, "deleted": count}


def clear_logs():
    with _db() as con:
        cur = con.execute("DELETE FROM logs")
        count = cur.rowcount
    logger.info("清空 MCP 日志，删除 %s 条", count)
    return {"ok": True, "deleted": count}


def _log_limit(con, category):
    key = "log_limit_" + (category or "denied")
    default = LOG_LIMIT_DEFAULTS.get(category, 1000)
    try:
        return max(100, min(100000, int(_get_setting(con, key, default))))
    except Exception:
        return default


_SENSITIVE_PARTS = ("password", "passwd", "pwd", "passphrase", "token", "secret",
                    "api_key", "apikey", "api-key", "authorization", "auth_token",
                    "private_key", "private-key", "ssh_key", "ssh-key", "cookie",
                    "credential", "jwt", "session", "access_key", "access-key",
                    "client_secret")


def _redact_obj(obj, depth=0):
    """按字段名递归脱敏 JSON 里的密码/token。"""
    if depth > 6:
        return "…"
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            _kl = str(k).lower()
            if any(x in _kl for x in _SENSITIVE_PARTS):
                out[k] = "***"
            else:
                out[k] = _redact_obj(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [_redact_obj(v, depth + 1) for v in obj[:200]]
    if isinstance(obj, str):
        try:
            return _panel._redact(obj)
        except Exception:
            return obj
    return obj


def _safe_detail(text):
    """日志 detail 可能是 JSON：先按字段名脱敏，再做命令行脱敏。"""
    s = str(text or "")
    try:
        obj = json.loads(s)
        return json.dumps(_redact_obj(obj), ensure_ascii=False, default=str)
    except Exception:
        try:
            return _panel._redact(s)
        except Exception:
            return s


def _prune_logs(con, category):
    """按类别裁剪：保留最近 N 条，默认 1000，full 默认 5000。"""
    try:
        keep = _log_limit(con, category)
        rows = con.execute(
            "SELECT id FROM logs WHERE category=? ORDER BY id DESC LIMIT -1 OFFSET ?",
            (category, keep)).fetchall()
        if rows:
            con.executemany("DELETE FROM logs WHERE id=?", [(r["id"],) for r in rows])
    except Exception:
        pass


def _log_dict(row):
    return {
        "id": row["id"],
        "key_id": row["key_id"],
        "key_name": row["key_name"],
        "tool": row["tool"],
        "ok": bool(row["ok"]),
        "ms": int(row["ms"] or 0),
        "detail": row["detail"] or "",
        "ts": float(row["ts"] or 0),
        "ip": (row["ip"] if "ip" in row.keys() else "") or "",
        "kind": (row["kind"] if "kind" in row.keys() else "operation") or "operation",
        "started_at": float((row["started_at"] if "started_at" in row.keys() else 0) or row["ts"] or 0),
        "ended_at": float((row["ended_at"] if "ended_at" in row.keys() else 0) or 0),
        "category": (row["category"] if "category" in row.keys() else "") or "",
        "status": (row["status"] if "status" in row.keys() else "done") or "done",
    }


def _write_log(key_id, key_name, tool, ok, ms, detail, ip="", kind="operation"):
    """写一条已完成的日志（拒绝、连接等）。工具调用用 _log_start/_log_end。"""
    text = _safe_detail(detail if detail is not None else "")
    if len(text) > MAX_LOG_DETAIL:
        text = text[:MAX_LOG_DETAIL - 1] + "…"
    now = time.time()
    cat = "connection" if kind == "connection" else "denied"
    try:
        with _db() as con:
            con.execute(
                "INSERT INTO logs (key_id, key_name, tool, ok, ms, detail, ts, ip, kind, "
                "started_at, ended_at, category, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key_id, key_name, tool, 1 if ok else 0, int(ms or 0), text, now, ip or "",
                 kind or "operation", now, now, cat, "done"))
            _prune_logs(con, cat)
    except Exception:
        logger.exception("写 MCP 日志失败")


def _log_start(key, tool, category, ip, started, args=None):
    """工具开始执行：先插一条 running 记录，UI 显示“起始时间 → 目前”。"""
    text = ""
    try:
        if args:
            text = json.dumps(args, ensure_ascii=False, default=str)
            text = _safe_detail(text)
            if len(text) > MAX_LOG_DETAIL:
                text = text[:MAX_LOG_DETAIL - 1] + "…"
    except Exception:
        text = ""
    try:
        with _db() as con:
            _now = time.time()
            # 超过 1 小时还在 running 的，视为中断，避免一直显示“目前”
            con.execute(
                "UPDATE logs SET status='interrupted', ended_at=? "
                "WHERE status='running' AND started_at < ?",
                (_now, _now - 3600))
            cur = con.execute(
                "INSERT INTO logs (key_id, key_name, tool, ok, ms, detail, ts, ip, kind, "
                "started_at, ended_at, category, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key["id"], key["name"], tool, 0, 0, text, started, ip or "",
                 "operation", started, 0, category, "running"))
            return int(cur.lastrowid or 0)
    except Exception:
        logger.exception("写 MCP 开始日志失败")
        return 0


def _log_end(log_id, ok, ms, detail, category):
    text = _safe_detail(detail if detail is not None else "")
    if len(text) > MAX_LOG_DETAIL:
        text = text[:MAX_LOG_DETAIL - 1] + "…"
    try:
        with _db() as con:
            if log_id:
                con.execute(
                    "UPDATE logs SET ok=?, ms=?, detail=?, ended_at=?, status='done' "
                    "WHERE id=?",
                    (1 if ok else 0, int(ms or 0), text, time.time(), log_id))
            _prune_logs(con, category)
    except Exception:
        logger.exception("写 MCP 结束日志失败")


# ---------------- 权限与工具 ----------------
class InvalidParams(Exception):
    """参数本身不合法，按 JSON-RPC -32602 返回，并且不算一次调用。"""


def _arg_str(args, key, maxlen=200, required=True, default=""):
    v = args.get(key, None)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise InvalidParams("缺少参数 %s" % key)
        return default
    if not isinstance(v, str):
        raise InvalidParams("参数 %s 必须是字符串" % key)
    v = v.strip()
    if len(v) > maxlen:
        raise InvalidParams("参数 %s 太长，最多 %s 个字符" % (key, maxlen))
    return v


def _arg_int(args, key, default, low, high):
    v = args.get(key, None)
    if v is None or v == "":
        return default
    try:
        n = int(float(v))
    except Exception:
        raise InvalidParams("参数 %s 必须是数字" % key)
    if n < low or n > high:
        raise InvalidParams("参数 %s 超出范围（%s 到 %s）" % (key, low, high))
    return n


def _loaded(mod_name):
    return sys.modules.get("plates." + mod_name) or sys.modules.get(mod_name)


def _load_module(mod_name):
    import importlib
    return importlib.import_module("plates." + mod_name)


def _read_json_file(path, default):
    try:
        p = Path(path)
        if p.exists():
            with open(p, "r", encoding="utf-8-sig") as f:
                return json.load(f)
    except Exception as e:
        logger.warning("读取 %s 失败: %s", path, e)
    return default


def _check_none(args):
    return None


def _check_sid_only(args):
    _arg_str(args, "sid", 80, required=False, default="")


def _check_logs_tail(args):
    _arg_str(args, "sid", 80)
    src = _arg_str(args, "src", 40, required=False, default="journal")
    if SRC_ALIAS.get(src, src) not in _panel.LOGSRC:
        raise InvalidParams("未知日志源 %s，可用: %s"
                            % (src, "、".join(list(_panel.LOGSRC.keys()) + list(SRC_ALIAS.keys()))))
    _arg_int(args, "lines", 80, 1, 300)


def _check_proxy_switch(args):
    _arg_str(args, "id", 40)


def _check_service_restart(args):
    _arg_str(args, "sid", 80)
    _arg_str(args, "name", 40)


def _check_service_control(args):
    _arg_str(args, "sid", 80)
    _arg_str(args, "name", 40)
    action = _arg_str(args, "action", 20)
    if action not in ("start", "stop", "restart"):
        raise InvalidParams("action 只能是 start、stop 或 restart")


def _check_run_command(args):
    _arg_str(args, "sid", 80)
    _arg_str(args, "cmd", MAX_CMD_LEN)


def _server_view(s):
    """给 AI 看的服务器字段：不返回 IP、端口、登录用户名、认证方式或是否有密码。"""
    return {
        "id": s.get("id"),
        "name": s.get("name"),
    }


def _tool_toolbox_status(args):
    servers = _panel.load_servers().get("servers", [])
    line = {"id": "", "name": "", "checked": False}
    proxy_total = 0
    pp = _loaded("proxy_pool")
    if pp is not None:
        try:
            with pp._lock:
                active = pp.POOL.get("active") or ""
                proxy_total = len(pp.POOL.get("proxies") or [])
                status = dict(pp._status.get(active) or {})
                name = ""
                for p in pp.POOL.get("proxies") or []:
                    if p.get("id") == active:
                        name = p.get("name") or ""
                        break
            line = {
                "id": active,
                "name": name,
                "checked": bool(status),
                "ok": status.get("ok"),
                "latency": status.get("latency"),
                "country": status.get("country"),
                "exit_ip": status.get("exit_ip"),
                "last_at": status.get("last"),
            }
        except Exception as e:
            line = {"id": "", "name": "", "checked": False, "error": str(e)}
    else:
        pool = _read_json_file(DATA_DIR / "proxy_pool" / "pool.json", {})
        active = str(pool.get("active") or "")
        proxy_total = len(pool.get("proxies") or [])
        name = ""
        for p in pool.get("proxies") or []:
            if p.get("id") == active:
                name = p.get("name") or ""
                break
        line = {"id": active, "name": name,
                "checked": False,
                "note": "线路池模块这次没有加载，只从 pool.json 读了当前线路。"}

    dl = _loaded("downloader")
    if dl is not None and hasattr(dl, "manager"):
        m = dl.manager
        with m.lock:
            stats = m.stats()
            total = len(m.tasks)
        downloads = {"count": total, "downloading": stats["downloading"],
                     "queued": stats["queued"], "completed": stats["completed"],
                     "error": stats["error"], "source": "memory"}
    else:
        tasks = _read_json_file(DATA_DIR / "downloader" / "tasks.json", [])
        if not isinstance(tasks, list):
            tasks = []
        downloads = {
            "count": len(tasks),
            "downloading": sum(1 for t in tasks if t.get("status") in ("downloading", "pausing")),
            "queued": sum(1 for t in tasks if t.get("status") == "queued"),
            "completed": sum(1 for t in tasks if t.get("status") == "completed"),
            "error": sum(1 for t in tasks if t.get("status") == "error"),
            "source": "tasks.json",
        }
    return {
        "ok": True,
        "mcp_version": MCP_SERVER_VERSION,
        "panel_version": VERSION,
        "server_count": len(servers),
        "servers": [s.get("name") or s.get("host") or "" for s in servers],
        "line": line,
        "proxy_count": proxy_total,
        "downloads": downloads,
        "server_time": time.time(),
    }


def _tool_server_status(args):
    sid = _arg_str(args, "sid", 80, required=False, default="")
    servers = _panel.load_servers().get("servers", [])
    if not sid:
        return {"ok": True, "count": len(servers),
                "servers": [_server_view(s) for s in servers]}
    s = _panel.find_server(sid)
    if not s:
        return {"ok": False, "error": "没有这台服务器: %s" % sid}
    out = {"ok": True, "server": _server_view(s)}
    try:
        stats = _panel.api_stats(sid)
        out["stats"] = stats
        out["ok"] = bool(stats.get("ok"))
        if not out["ok"]:
            out["error"] = stats.get("error") or "统计脚本没有返回数据"
    except Exception as e:
        out["ok"] = False
        out["error"] = "读取状态失败: %s" % (str(e) or repr(e))
        logger.exception("server_status 读取 %s 失败", sid)
    return out


def _tool_logs_tail(args):
    sid = _arg_str(args, "sid", 80)
    src = _arg_str(args, "src", 40, required=False, default="journal")
    src = SRC_ALIAS.get(src, src)
    lines = _arg_int(args, "lines", 80, 1, 300)
    res = _panel.api_logs(sid, src, lines)
    res = dict(res or {})
    res["sid"] = sid
    res["src"] = src
    res["lines"] = lines
    return res


def _tool_proxy_status(args):
    pp = _loaded("proxy_pool")
    if pp is None:
        pool = _read_json_file(DATA_DIR / "proxy_pool" / "pool.json", {})
        rows = []
        for p in pool.get("proxies") or []:
            rows.append({"id": p.get("id"), "name": p.get("name"),
                         "type": p.get("type"), "host": p.get("host"),
                         "port": p.get("port"),
                         "enabled": bool(p.get("enabled", True)),
                         "check": None})
        return {"ok": True, "active": str(pool.get("active") or ""),
                "auto": bool(pool.get("auto")),
                "interval": int(pool.get("interval") or 0),
                "proxies": rows, "checked": False,
                "note": "线路池模块这次没有加载，只从 pool.json 读了配置。"}
    with pp._lock:
        rows = []
        for p in pp.POOL.get("proxies") or []:
            st = dict(pp._status.get(p.get("id")) or {})
            rows.append({
                "id": p.get("id"),
                "name": p.get("name"),
                "type": p.get("type"),
                "host": p.get("host"),
                "port": p.get("port"),
                "enabled": bool(p.get("enabled", True)),
                "check": ({"ok": st.get("ok"), "slow": st.get("slow"),
                           "timeout": st.get("timeout"), "latency": st.get("latency"),
                           "google": st.get("google"), "studio": st.get("studio"),
                           "exit_ip": st.get("exit_ip"), "country": st.get("country"),
                           "city": st.get("city"), "error": st.get("error")}
                          if st else None),
                "checked_at": st.get("last") or 0,
            })
        return {"ok": True, "active": pp.POOL.get("active") or "",
                "auto": bool(pp.POOL.get("auto")),
                "interval": int(pp.POOL.get("interval") or 0),
                "proxies": rows, "checked": True,
                "note": "这里是上一次检测留下的结果，这次调用没有触发新的检测。"}


def _tool_download_list(args):
    limit = _arg_int(args, "limit", 30, 1, 200)
    dl = _loaded("downloader")
    if dl is not None and hasattr(dl, "manager"):
        m = dl.manager
        with m.lock:
            tasks = [m.public(t) for t in m.tasks]
            stats = m.stats()
        source = "memory"
    else:
        raw = _read_json_file(DATA_DIR / "downloader" / "tasks.json", [])
        tasks = []
        for t in raw if isinstance(raw, list) else []:
            if not isinstance(t, dict):
                continue
            total = int(t.get("total") or 0)
            done = int(t.get("downloaded") or 0)
            tasks.append({
                "id": t.get("id"), "url": t.get("url"),
                "filename": t.get("filename"), "save_dir": t.get("save_dir"),
                "path": t.get("path"), "total": total, "downloaded": done,
                "percent": round(done * 100.0 / total, 2) if total > 0 else 0,
                "speed": 0, "status": t.get("status"),
                "error": t.get("error") or "",
                "created_at": t.get("created_at", 0),
                "finished_at": t.get("finished_at", 0),
            })
        stats = {
            "downloading": sum(1 for t in tasks if t.get("status") in ("downloading", "pausing")),
            "queued": sum(1 for t in tasks if t.get("status") == "queued"),
            "completed": sum(1 for t in tasks if t.get("status") == "completed"),
            "error": sum(1 for t in tasks if t.get("status") == "error"),
        }
        source = "tasks.json"
    tasks.sort(key=lambda t: t.get("created_at") or 0, reverse=True)
    keep = tasks[:limit]
    return {"ok": True, "source": source, "count": len(tasks),
            "stats": stats, "tasks": keep}


def _tool_proxy_switch(args):
    pid = _arg_str(args, "id", 40)
    pp = _load_module("proxy_pool")
    ok, err = pp.apply_proxy(pid)
    return {"ok": bool(ok), "id": pid,
            "error": "" if ok else (err or "切换失败"),
            "active": pp.POOL.get("active") or ""}


def _tool_service_restart(args):
    sid = _arg_str(args, "sid", 80)
    name = _arg_str(args, "name", 40)
    res = _panel.api_service(sid, name, "restart")
    res = dict(res or {})
    res["sid"] = sid
    res["name"] = name
    res["action"] = "restart"
    return res


def _tool_service_control(args):
    sid = _arg_str(args, "sid", 80)
    name = _arg_str(args, "name", 40)
    action = _arg_str(args, "action", 20)
    res = _panel.api_service(sid, name, action)
    res = dict(res or {})
    res["sid"] = sid
    res["name"] = name
    res["action"] = action
    return res


def _tool_run_command(args):
    sid = _arg_str(args, "sid", 80)
    cmd = _arg_str(args, "cmd", MAX_CMD_LEN)
    res = _panel.api_exec(sid, cmd, timeout=60)
    res = dict(res or {})
    if res.get("ok") is False and "rc" not in res:
        return res
    return {
        "ok": True if res.get("ok") else False,
        "sid": sid,
        "cmd": cmd,
        "exit_code": res.get("rc"),
        "stdout": res.get("out", ""),
        "stderr": res.get("err", ""),
        "error": res.get("error", ""),
    }


# ---------------- AI 互聊 / 跨工具箱 ----------------
AI_MAX_BODY = 4000
AI_KINDS = ("message", "task", "result", "status")
_AI_COND = threading.Condition()
_AI_GEN = 0
_AI_NAME_CHAR = re.compile(r"[A-Za-z0-9_\-]")
_AI_BEFORE_BAD = re.compile(r"[A-Za-z0-9._%+\-]")


def _ai_mention_at(body, name):
    low = (body or "").lower()
    needle = "@" + (name or "").lower()
    if not name:
        return False
    start = 0
    while True:
        i = low.find(needle, start)
        if i < 0:
            return False
        before = low[i - 1] if i > 0 else ""
        after = low[i + len(needle):i + len(needle) + 1]
        before_ok = (not before) or (not _AI_BEFORE_BAD.match(before))
        after_ok = (not after) or (not _AI_NAME_CHAR.match(after))
        if before_ok and after_ok:
            return True
        start = i + 1


def _ai_all_mention(body):
    return any(_ai_mention_at(body, n) for n in ("all", "everyone", "所有人", "全体", "全体成员"))


def _ai_notify():
    global _AI_GEN
    with _AI_COND:
        _AI_GEN += 1
        _AI_COND.notify_all()


def _toolbox_id():
    name = (os.environ.get("JM_TOOLBOX_NAME") or "").strip()
    if name:
        return name[:80]
    try:
        return (socket.gethostname() or "jm-toolbox")[:80]
    except Exception:
        return "jm-toolbox"


def _ai_target(value):
    t = (str(value or "").strip() or "*")[:80]
    if t.lower() in ("all", "*", "所有人", "全部"):
        return "*"
    return t


def _ai_key_name(key):
    return (str(key.get("name") or "").strip() or key.get("id") or "AI")[:80]


def _ai_msg_dict(row):
    sender_ip = ""
    sender_mac = ""
    try:
        with _db() as con:
            k = con.execute("SELECT last_ip, last_mac FROM keys WHERE id=? OR name=? LIMIT 1",
                            (row["sender_key"] or "", row["sender"] or "")).fetchone()
            if k:
                sender_ip = k["last_ip"] or ""
                sender_mac = k["last_mac"] or ""
    except Exception:
        pass
    return {
        "id": row["id"],
        "msg_id": row["msg_id"],
        "toolbox": row["toolbox"] or "",
        "sender": row["sender"] or "",
        "sender_ip": sender_ip,
        "sender_mac": sender_mac,
        "target": row["target"] or "*",
        "kind": row["kind"] or "message",
        "body": row["body"] or "",
        "wake": bool(row["wake"]),
        "wake_status": row["wake_status"] or "",
        "peer": row["peer"] or "",
        "origin": row["origin"] or "local",
        "created_at": float(row["created_at"] or 0),
        "read": bool(row["is_read"]) if "is_read" in row.keys() else False,
    }


def _ai_mentions(target, body):
    if target != "*":
        return [target] if _ai_mention_at(body, target) else []
    if _ai_all_mention(body):
        return ["*"]
    with _db() as con:
        rows = con.execute("SELECT name FROM keys WHERE enabled=1").fetchall()
    return [r["name"] for r in rows if r["name"] and _ai_mention_at(body, r["name"])]


def _ai_dispatch_wake(msg_id, target, payload):
    with _db() as con:
        if target == "*":
            rows = con.execute(
                "SELECT k.id, a.wake_url FROM keys k "
                "JOIN ai_agents a ON a.key_id=k.id "
                "WHERE k.enabled=1 AND a.wake_url IS NOT NULL AND a.wake_url<>''").fetchall()
        else:
            rows = con.execute(
                "SELECT k.id, a.wake_url FROM keys k "
                "LEFT JOIN ai_agents a ON a.key_id=k.id "
                "WHERE (k.name=? OR k.id=?) AND k.enabled=1", (target, target)).fetchall()
    urls = [(r["id"], r["wake_url"]) for r in rows if (r["wake_url"] or "").strip()]
    if not urls:
        with _db() as con:
            con.execute("UPDATE ai_messages SET wake_status=? WHERE id=?", ("stored", msg_id))
        return

    def worker():
        results = []
        for _kid, url in urls:
            try:
                r = requests.post(url, json=payload, timeout=6)
                if 200 <= r.status_code < 300:
                    results.append("sent")
                else:
                    results.append("http %s" % r.status_code)
            except Exception as e:
                results.append("failed: " + str(e)[:60])
        status = ",".join(results)[:200] or "stored"
        try:
            with _db() as con:
                con.execute("UPDATE ai_messages SET wake_status=? WHERE id=?", (status, msg_id))
        except Exception:
            pass

    threading.Thread(target=worker, daemon=True).start()


def _ai_store(key, args, origin="local"):
    body = _arg_str(args, "body", AI_MAX_BODY)
    target = _ai_target(args.get("target") or args.get("to") or "*")
    kind = str(args.get("kind") or "message").strip().lower()
    if kind not in AI_KINDS:
        raise InvalidParams("kind 只能是 message、task、result、status")
    if target != "*" and _ai_all_mention(body):
        return {"ok": False, "error": "@all 只能配合“所有 AI”目标使用；要广播请把目标改成所有 AI。"}
    mention_targets = _ai_mentions(target, body)
    wake = bool(mention_targets)
    peer_name = str(args.get("peer") or "").strip()[:80]
    if not peer_name and target != "*":
        with _db() as con:
            exists = con.execute("SELECT 1 FROM keys WHERE (name=? OR id=?) AND enabled=1",
                                 (target, target)).fetchone()
        if not exists:
            return {"ok": False, "error": "没有这个 AI：%s" % target}
    msg_id = secrets.token_hex(8)
    toolbox = _toolbox_id()
    payload = {"msg_id": msg_id, "toolbox": toolbox, "sender": _ai_key_name(key),
               "target": target, "kind": kind, "body": body, "wake": wake,
               "wake_targets": mention_targets, "origin": "peer"}
    forward_error = ""
    wake_status = "pending" if (wake and not peer_name) else "stored"
    if peer_name:
        with _db() as con:
            peer = con.execute("SELECT * FROM ai_peers WHERE name=?", (peer_name,)).fetchone()
        if not peer:
            return {"ok": False, "error": "没有这个对端：%s" % peer_name}
        try:
            r = requests.post(_peer_base(peer["url"]) + "/apps/mcp/api/ai/ingest",
                              headers={"Authorization": "Bearer " + (peer["secret"] or "")},
                              json=payload, timeout=8)
            data = {}
            try:
                data = r.json() if r.content else {}
            except Exception:
                data = {}
            body_error = ""
            if isinstance(data, dict):
                body_error = str(data.get("error") or "")
                if data.get("ok") is False and not body_error:
                    body_error = "对端返回 ok=false"
            if 200 <= r.status_code < 300 and not body_error:
                wake_status = "forwarded"
            else:
                forward_error = body_error or ("对端返回 HTTP %s" % r.status_code)
                wake_status = "forward failed"
        except Exception as e:
            forward_error = str(e)[:160]
            wake_status = "forward failed"
    with _db() as con:
        old = con.execute("SELECT * FROM ai_messages WHERE msg_id=?", (msg_id,)).fetchone()
        if old:
            row = old
        else:
            cur = con.execute(
                "INSERT INTO ai_messages (msg_id, toolbox, sender, sender_key, target, kind, "
                "body, wake, wake_status, peer, origin, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (msg_id, toolbox, _ai_key_name(key), key.get("id") or "", target, kind,
                 body, 1 if wake else 0, wake_status, peer_name, origin, time.time()))
            row_id = cur.lastrowid
            row = con.execute("SELECT * FROM ai_messages WHERE id=?", (row_id,)).fetchone()
        row_id = row["id"]
    _ai_notify()
    if wake and not peer_name:
        for wt in mention_targets:
            _ai_dispatch_wake(row_id, wt, payload)
    return {"ok": True, "message": _ai_msg_dict(row), "forwarded": not bool(forward_error),
            "forward_error": forward_error, "wake_status": wake_status,
            "wake_targets": mention_targets}


def _ai_inbox(key, since=0, limit=50, unread_only=False):
    name = _ai_key_name(key)
    kid = key.get("id") or ""
    since = _to_int(since, 0, 0, 10 ** 12)
    limit = _to_int(limit, 50, 1, 200)
    sql = ("SELECT m.*, CASE WHEN r.msg_id IS NULL THEN 0 ELSE 1 END AS is_read "
           "FROM ai_messages m LEFT JOIN ai_reads r "
           "ON r.msg_id=m.id AND r.key_id=? "
           "WHERE (m.target='*' OR m.target=? OR m.target=?) AND m.id>?")
    params = [kid, name, kid, since]
    if unread_only:
        sql += " AND r.msg_id IS NULL"
    sql += " ORDER BY m.id DESC LIMIT ?"
    params.append(limit)
    with _db() as con:
        rows = con.execute(sql, params).fetchall()
    return [_ai_msg_dict(r) for r in rows]


def _ai_ack(key, ids):
    kid = key.get("id") or ""
    now = time.time()
    count = 0
    with _db() as con:
        for mid in (ids or []):
            mid = _to_int(mid, 0, 1, 10 ** 12)
            if not mid:
                continue
            con.execute("INSERT OR IGNORE INTO ai_reads (key_id, msg_id, ts) VALUES (?,?,?)",
                        (kid, mid, now))
            count += 1
    return {"ok": True, "acked": count}


def _ai_peer_public(row):
    return {"name": row["name"], "url": row["url"] or "",
            "last_at": float(row["last_at"] or 0),
            "last_status": row["last_status"] or ""}


def _ai_peers():
    with _db() as con:
        rows = con.execute("SELECT * FROM ai_peers ORDER BY name").fetchall()
    return [_ai_peer_public(r) for r in rows]


def _ai_state(key):
    messages = _ai_inbox(key, 0, 80, False)
    with _db() as con:
        keys = con.execute("SELECT name FROM keys WHERE enabled=1 ORDER BY name").fetchall()
        peers = con.execute("SELECT * FROM ai_peers ORDER BY name").fetchall()
        agent = con.execute("SELECT * FROM ai_agents WHERE key_id=?", (key.get("id"),)).fetchone()
        unread = con.execute(
            "SELECT COUNT(*) AS n FROM ai_messages m LEFT JOIN ai_reads r "
            "ON r.msg_id=m.id AND r.key_id=? "
            "WHERE (m.target='*' OR m.target=? OR m.target=?) AND r.msg_id IS NULL",
            (key.get("id"), _ai_key_name(key), key.get("id"))).fetchone()["n"]
    targets = ["*"] + [r["name"] for r in keys if r["name"]]
    return {"ok": True, "toolbox": _toolbox_id(), "me": _ai_key_name(key),
            "perm": key.get("perm") or "read", "targets": targets,
            "peers": [_ai_peer_public(r) for r in peers],
            "messages": messages, "unread": int(unread or 0),
            "wake_url": (agent["wake_url"] if agent else "") or ""}


def _ai_peer_add(key, args):
    if PERM_RANK.get(key.get("perm") or "read", 1) < 3:
        return {"ok": False, "error": "添加对端需要完全权限的钥匙"}
    name = _arg_str(args, "name", 40)
    url = _arg_str(args, "url", 500)
    secret = str(args.get("secret") or "").strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        return {"ok": False, "error": "对端地址必须以 http:// 或 https:// 开头"}
    url = _peer_base(url)
    now = time.time()
    with _db() as con:
        old = con.execute("SELECT * FROM ai_peers WHERE name=?", (name,)).fetchone()
        if not secret and old:
            secret = old["secret"] or ""
        if not secret:
            return {"ok": False, "error": "缺少对端 MCP 密钥"}
        con.execute(
            "INSERT INTO ai_peers (name, url, secret, created_at, last_at, last_status) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
            "url=excluded.url, secret=excluded.secret",
            (name, url, secret, now, 0.0, ""))
        row = con.execute("SELECT * FROM ai_peers WHERE name=?", (name,)).fetchone()
    return {"ok": True, "peer": _ai_peer_public(row)}


def _ai_peer_delete(name):
    with _db() as con:
        cur = con.execute("DELETE FROM ai_peers WHERE name=?", (str(name or "").strip(),))
    return {"ok": bool(cur.rowcount), "deleted": cur.rowcount}


def _peer_base(url):
    u = (url or "").strip().rstrip("/")
    for suffix in ("/apps/mcp/mcp", "/mcp"):
        if u.endswith(suffix):
            u = u[:-len(suffix)].rstrip("/")
            break
    return u


def _ai_peer_test(name):
    with _db() as con:
        row = con.execute("SELECT * FROM ai_peers WHERE name=?", (str(name or "").strip(),)).fetchone()
    if not row:
        return {"ok": False, "error": "没有这个对端"}
    try:
        r = requests.get(_peer_base(row["url"]) + "/apps/mcp/api/ai/state",
                         headers={"Authorization": "Bearer " + (row["secret"] or "")}, timeout=8)
        ok = 200 <= r.status_code < 300
        status = "ok" if ok else "HTTP %s" % r.status_code
        data = r.json() if ok else {}
    except Exception as e:
        ok = False
        status = str(e)[:120]
        data = {}
    with _db() as con:
        con.execute("UPDATE ai_peers SET last_at=?, last_status=? WHERE name=?",
                    (time.time(), status, row["name"]))
    return {"ok": ok, "status": status,
            "toolbox": data.get("toolbox", ""), "me": data.get("me", "")}


def _ai_set_wake(key, url):
    url = str(url or "").strip()[:500]
    if url and not (url.startswith("http://") or url.startswith("https://")):
        return {"ok": False, "error": "唤醒地址必须以 http:// 或 https:// 开头"}
    with _db() as con:
        con.execute("INSERT INTO ai_agents (key_id, wake_url, updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(key_id) DO UPDATE SET wake_url=excluded.wake_url, updated_at=excluded.updated_at",
                    (key.get("id") or "", url, time.time()))
    return {"ok": True, "wake_url": url}


def _tool_ai_send(args, key):
    return _ai_store(key, args)


def _tool_ai_wake(args, key):
    a = dict(args)
    target = _ai_target(a.get("target") or a.get("to") or "*")
    body = str(a.get("body") or "")
    if not _ai_mentions(target, body):
        return {"ok": False, "error": "正文里要写 @目标名字（例如 @AI-B）才会唤醒；没有 @ 就只存收件箱。"}
    a["wake"] = True
    if not a.get("kind"):
        a["kind"] = "task"
    return _ai_store(key, a)


def _tool_ai_inbox(args, key):
    return {"ok": True, "messages": _ai_inbox(
        key, args.get("since", 0), args.get("limit", 50), bool(args.get("unread_only")))}


def _tool_ai_ack(args, key):
    return _ai_ack(key, args.get("ids") or [])


def _tool_ai_peers(args, key):
    return {"ok": True, "peers": _ai_peers()}


def _tool_ai_peer_add(args, key):
    return _ai_peer_add(key, args)


def _tool_ai_peer_delete(args, key):
    if PERM_RANK.get(key.get("perm") or "read", 1) < 3:
        return {"ok": False, "error": "删除对端需要完全权限的钥匙"}
    return _ai_peer_delete(args.get("name"))


def _tool_ai_peer_call(args, key):
    if PERM_RANK.get(key.get("perm") or "read", 1) < 3:
        return {"ok": False, "error": "调用对端工具需要完全权限的钥匙"}
    name = _arg_str(args, "peer", 40)
    tool = _arg_str(args, "tool", 80)
    arguments = args.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise InvalidParams("arguments 必须是一个对象")
    with _db() as con:
        peer = con.execute("SELECT * FROM ai_peers WHERE name=?", (name,)).fetchone()
    if not peer:
        return {"ok": False, "error": "没有这个对端：%s" % name}
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": tool, "arguments": arguments}}
    try:
        r = requests.post(_peer_base(peer["url"]) + "/apps/mcp/mcp",
                          headers={"Authorization": "Bearer " + (peer["secret"] or "")},
                          json=payload, timeout=60)
        data = r.json() if r.content else {}
        remote_ok = 200 <= r.status_code < 300
        if isinstance(data, dict):
            if data.get("error"):
                remote_ok = False
            inner = data.get("result")
            if isinstance(inner, dict) and inner.get("isError"):
                remote_ok = False
        return {"ok": remote_ok, "peer": name, "tool": tool,
                "status": r.status_code, "result": data}
    except Exception as e:
        return {"ok": False, "peer": name, "tool": tool, "error": str(e)[:200]}


def _tool_ai_set_wake(args, key):
    return _ai_set_wake(key, args.get("wake_url"))


def _tool_ai_wait(args, key):
    timeout = _to_int(args.get("timeout"), 20, 1, 25)
    since = _to_int(args.get("since"), 0, 0, 10 ** 12)
    deadline = time.time() + timeout
    while True:
        rows = _ai_inbox(key, since, 50, False)
        if rows:
            return {"ok": True, "messages": rows, "timeout": False}
        remaining = deadline - time.time()
        if remaining <= 0:
            return {"ok": True, "messages": [], "timeout": True}
        with _AI_COND:
            gen = _AI_GEN
            _AI_COND.wait_for(lambda: _AI_GEN != gen, timeout=remaining)


TOOLS = [
    {
        "name": "toolbox_status", "perm": "read", "fn": _tool_toolbox_status,
        "check": _check_none, "readonly": True,
        "description": "返回工具箱总览：服务器数量、当前线路、下载任务数量和 MCP 版本。不需要参数。",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "server_status", "perm": "read", "fn": _tool_server_status,
        "check": _check_sid_only, "readonly": True,
        "description": "不带 sid 时列出所有服务器的公开信息；带 sid 时再读这一台的 CPU、内存、磁盘和服务状态。",
        "schema": {"type": "object",
                   "properties": {"sid": {"type": "string", "description": "服务器 id，留空表示只看清单"}},
                   "additionalProperties": False},
    },
    {
        "name": "logs_tail", "perm": "read", "fn": _tool_logs_tail,
        "check": _check_logs_tail, "readonly": True,
        "description": "读一台服务器的日志尾部。src 默认 journal（落到 sing-box 的 journal），也可以填 nginx、fail2ban、sshd、订阅访问；lines 默认 80，最多 300。",
        "schema": {"type": "object",
                   "properties": {
                       "sid": {"type": "string", "description": "服务器 id"},
                       "src": {"type": "string", "description": "日志源，默认 journal"},
                       "lines": {"type": "integer", "minimum": 1, "maximum": 300, "default": 80},
                   },
                   "required": ["sid"], "additionalProperties": False},
    },
    {
        "name": "proxy_status", "perm": "read", "fn": _tool_proxy_status,
        "check": _check_none, "readonly": True,
        "description": "返回线路池的当前线路和每条线路上一次检测的结果。不会触发新的检测。",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "download_list", "perm": "read", "fn": _tool_download_list,
        "check": _check_none, "readonly": True,
        "description": "返回下载任务摘要，按创建时间从新到旧。只读，不会启动或暂停任何任务。",
        "schema": {"type": "object",
                   "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 30}},
                   "additionalProperties": False},
    },
    {
        "name": "proxy_switch", "perm": "write", "fn": _tool_proxy_switch,
        "check": _check_proxy_switch, "readonly": False,
        "description": "把线路池切到指定线路，会改写 Clash 的 PUBLIC-US 出站并重载配置。",
        "schema": {"type": "object",
                   "properties": {"id": {"type": "string", "description": "线路 id，例如 p1"}},
                   "required": ["id"], "additionalProperties": False},
    },
    {
        "name": "service_restart", "perm": "write", "fn": _tool_service_restart,
        "check": _check_service_restart, "readonly": False,
        "description": "重启一台服务器上的服务。这个工具只能重启，要停或启动请用 service_control（需要完全权限）。",
        "schema": {"type": "object",
                   "properties": {
                       "sid": {"type": "string", "description": "服务器 id"},
                       "name": {"type": "string", "description": "服务名，例如 sing-box、nginx"},
                   },
                   "required": ["sid", "name"], "additionalProperties": False},
    },
    {
        "name": "service_control", "perm": "full", "fn": _tool_service_control,
        "check": _check_service_control, "readonly": False,
        "description": "启停或重启一台服务器上的服务。action 只能是 start、stop、restart。",
        "schema": {"type": "object",
                   "properties": {
                       "sid": {"type": "string", "description": "服务器 id"},
                       "name": {"type": "string", "description": "服务名"},
                       "action": {"type": "string", "enum": ["start", "stop", "restart"]},
                   },
                   "required": ["sid", "name", "action"], "additionalProperties": False},
    },
    {
        "name": "run_command", "perm": "full", "fn": _tool_run_command,
        "check": _check_run_command, "readonly": False,
        "description": "在一台服务器上执行一条命令，最长 2000 个字符，超时 60 秒。返回 stdout、stderr 和退出码。",
        "schema": {"type": "object",
                   "properties": {
                       "sid": {"type": "string", "description": "服务器 id"},
                       "cmd": {"type": "string", "maxLength": MAX_CMD_LEN, "description": "要执行的命令"},
                   },
                   "required": ["sid", "cmd"], "additionalProperties": False},
    },
    {
        "name": "ai_chat_send", "perm": "write", "fn": _tool_ai_send,
        "needs_key": True, "readonly": False,
        "description": "给另一个 AI 或所有 AI 发一条消息。target 填钥匙名字或 *；只有正文里写 @目标名字 才会唤醒；peer 填已连接的其他工具箱名字，会转发过去。",
        "schema": {"type": "object",
                   "properties": {
                       "target": {"type": "string", "description": "目标 AI 钥匙名字，* 表示所有 AI"},
                       "body": {"type": "string", "maxLength": AI_MAX_BODY, "description": "消息内容"},
                       "kind": {"type": "string", "enum": list(AI_KINDS), "default": "message"},
                       "wake": {"type": "boolean", "default": False, "description": "兼容字段，不生效；只有正文里 @目标名字 才会唤醒"},
                       "peer": {"type": "string", "description": "对端工具箱名字，可空"},
                   },
                   "required": ["body"], "additionalProperties": False},
    },
    {
        "name": "ai_wake", "perm": "write", "fn": _tool_ai_wake,
        "needs_key": True, "readonly": False,
        "description": "给目标 AI 发一条任务并唤醒它。正文必须写 @目标名字，kind 默认 task；对方登记了唤醒回调就会收到 POST。",
        "schema": {"type": "object",
                   "properties": {
                       "target": {"type": "string", "description": "目标 AI 钥匙名字，* 表示所有 AI"},
                       "body": {"type": "string", "maxLength": AI_MAX_BODY, "description": "任务内容"},
                       "peer": {"type": "string", "description": "对端工具箱名字，可空"},
                   },
                   "required": ["body"], "additionalProperties": False},
    },
    {
        "name": "ai_chat_inbox", "perm": "read", "fn": _tool_ai_inbox,
        "needs_key": True, "readonly": True,
        "description": "读取发给自己或所有 AI 的消息。since 用上一条的 id，limit 默认 50，unread_only 只看未读。",
        "schema": {"type": "object",
                   "properties": {
                       "since": {"type": "integer", "minimum": 0, "default": 0},
                       "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                       "unread_only": {"type": "boolean", "default": False},
                   },
                   "additionalProperties": False},
    },
    {
        "name": "ai_chat_ack", "perm": "read", "fn": _tool_ai_ack,
        "needs_key": True, "readonly": False,
        "description": "把若干条消息标成已读，ids 是 ai_chat_inbox 返回的 id 数组。",
        "schema": {"type": "object",
                   "properties": {"ids": {"type": "array", "items": {"type": "integer"}, "maxItems": 200}},
                   "required": ["ids"], "additionalProperties": False},
    },
    {
        "name": "ai_wait", "perm": "read", "fn": _tool_ai_wait,
        "needs_key": True, "readonly": True,
        "description": "长轮询等新消息，最多等 25 秒。AI 可以用它挂在后台，收到消息就醒过来处理。",
        "schema": {"type": "object",
                   "properties": {
                       "since": {"type": "integer", "minimum": 0, "default": 0},
                       "timeout": {"type": "integer", "minimum": 1, "maximum": 25, "default": 20},
                   },
                   "additionalProperties": False},
    },
    {
        "name": "ai_peers", "perm": "read", "fn": _tool_ai_peers,
        "needs_key": True, "readonly": True,
        "description": "列出已经连接的其他网络工具箱。",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "ai_peer_add", "perm": "full", "fn": _tool_ai_peer_add,
        "needs_key": True, "readonly": False,
        "description": "连接另一个网络工具箱，需要完全权限。url 填对方工具箱根地址，secret 填对方的 MCP 钥匙。",
        "schema": {"type": "object",
                   "properties": {
                       "name": {"type": "string", "maxLength": 40},
                       "url": {"type": "string", "maxLength": 500},
                       "secret": {"type": "string", "maxLength": 200},
                   },
                   "required": ["name", "url", "secret"], "additionalProperties": False},
    },
    {
        "name": "ai_peer_delete", "perm": "full", "fn": _tool_ai_peer_delete,
        "needs_key": True, "readonly": False,
        "description": "断开一个已经连接的其他网络工具箱，需要完全权限。",
        "schema": {"type": "object",
                   "properties": {"name": {"type": "string", "maxLength": 40}},
                   "required": ["name"], "additionalProperties": False},
    },
    {
        "name": "ai_peer_call", "perm": "full", "fn": _tool_ai_peer_call,
        "needs_key": True, "readonly": False,
        "description": "通过已连接的其他工具箱调用它的一个 MCP 工具，用来交叉排查网络。需要完全权限；对方钥匙的权限仍然生效。",
        "schema": {"type": "object",
                   "properties": {
                       "peer": {"type": "string", "maxLength": 40},
                       "tool": {"type": "string", "maxLength": 80},
                       "arguments": {"type": "object"},
                   },
                   "required": ["peer", "tool"], "additionalProperties": False},
    },
    {
        "name": "ai_set_wake", "perm": "write", "fn": _tool_ai_set_wake,
        "needs_key": True, "readonly": False,
        "description": "给当前这把钥匙登记一个唤醒回调地址。别的 AI 用 wake=true 发消息时，工具箱会 POST 到这个地址。",
        "schema": {"type": "object",
                   "properties": {"wake_url": {"type": "string", "maxLength": 500}},
                   "required": ["wake_url"], "additionalProperties": False},
    },
]

TOOL_MAP = {t["name"]: t for t in TOOLS}


def _public_tool(t):
    out = {"name": t["name"], "description": t["description"], "inputSchema": t["schema"]}
    out["annotations"] = {"readOnlyHint": bool(t.get("readonly"))}
    return out


# ---------------- JSON-RPC ----------------
def _err(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _ok(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _resolve_key(headers, query_key):
    secret = ""
    auth = (headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        secret = auth[7:].strip()
    if not secret:
        secret = (headers.get("x-mcp-key") or "").strip()
    if not secret:
        return None, "缺少钥匙。请用 Authorization: Bearer <secret> 或 X-MCP-Key 传进来，不要把钥匙放进网址。"
    digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    with _db() as con:
        row = con.execute("SELECT * FROM keys WHERE secret_hash=?", (digest,)).fetchone()
    if not row:
        return None, "钥匙不正确。"
    if not int(row["enabled"] or 0):
        return None, "这把钥匙已经停用。"
    key = dict(row)
    reason = _time_left_error(key, time.time())
    if reason:
        return None, reason
    return key, ""


def _time_left_error(key, now):
    expires_at = float(key.get("expires_at") or 0)
    if expires_at > 0 and now >= expires_at:
        return ("这把钥匙的时长已经用完（上限 %s 分钟，从创建时算起）。"
                % int(key.get("max_minutes") or 0))
    max_calls = int(key.get("max_calls") or 0)
    used = int(key.get("used") or 0)
    if max_calls > 0 and used >= max_calls:
        return "这把钥匙的调用次数已经用完（上限 %s 次）。" % max_calls
    return ""


def _call_tool(key, params, rid, ip=""):
    name = params.get("name")
    args = params.get("arguments")
    if args is None:
        args = {}
    if not isinstance(name, str) or not name.strip():
        return _err(rid, -32602, "缺少工具名 name。")
    name = name.strip()
    spec = TOOL_MAP.get(name)
    if spec is None:
        return _err(rid, -32602, "未知工具: %s" % name)
    if not isinstance(args, dict):
        return _err(rid, -32602, "arguments 必须是一个对象。")

    rank = PERM_RANK.get(key.get("perm") or "read", 1)
    need = PERM_RANK[spec["perm"]]
    if rank < need:
        msg = ("这把钥匙是「%s」权限，不能调用 %s，它需要「%s」权限。"
               % (PERM_TXT.get(key.get("perm"), key.get("perm")),
                  name, PERM_TXT[spec["perm"]]))
        _write_log(key["id"], key["name"], name, False, 0, "拒绝: " + msg, ip, "operation")
        return _err(rid, -32003, msg)

    now = time.time()
    reason = _time_left_error(key, now)
    if reason:
        _write_log(key["id"], key["name"], name, False, 0, "拒绝: " + reason, ip, "operation")
        return _err(rid, -32001, reason)

    try:
        if spec.get("check"):
            spec["check"](args)
    except InvalidParams as e:
        _write_log(key["id"], key["name"], name, False, 0, "参数不合法: " + str(e), ip, "operation")
        return _err(rid, -32602, str(e))

    # 原子地占一次调用名额，避免两个请求同时把次数用超。
    with _db() as con:
        cur = con.execute(
            "UPDATE keys SET used=used+1, last_at=? "
            "WHERE id=? AND (max_calls=0 OR used<max_calls)",
            (now, key["id"]))
        if cur.rowcount == 0:
            row = con.execute("SELECT used, max_calls FROM keys WHERE id=?",
                              (key["id"],)).fetchone()
            used = int(row["used"] or 0) if row else 0
            max_calls = int(row["max_calls"] or 0) if row else 0
            msg = "这把钥匙的调用次数已经用完（上限 %s 次）。" % max_calls
            _write_log(key["id"], key["name"], name, False, 0, "拒绝: " + msg, ip, "operation")
            return _err(rid, -32001, msg)

    t0 = time.time()
    global _ACTIVE_SEQ
    with ACTIVE_LOCK:
        _ACTIVE_SEQ += 1
        _aid = _ACTIVE_SEQ
        ACTIVE[_aid] = {
            "id": _aid, "key_id": key["id"], "key_name": key["name"],
            "perm": key.get("perm") or "read", "tool": name,
            "started_at": t0, "ip": ip,
        }
    category = spec["perm"]
    log_id = _log_start(key, name, category, ip, t0, args)
    ok = False
    try:
        result = spec["fn"](args, key) if spec.get("needs_key") else spec["fn"](args)
        if not isinstance(result, dict):
            result = {"ok": True, "data": result}
        ok = bool(result.get("ok", True))
        text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
        detail = json.dumps({"args": args, "result": result},
                            ensure_ascii=False, default=str)
        payload = {"content": [{"type": "text", "text": text}],
                   "isError": not ok}
    except InvalidParams as e:
        ok = False
        detail = json.dumps({"args": args, "error": str(e)},
                            ensure_ascii=False, default=str)
        return _err(rid, -32602, str(e))
    except Exception as e:
        ok = False
        msg = str(e) or repr(e)
        logger.exception("工具 %s 执行失败", name)
        detail = json.dumps({"args": args, "error": msg},
                            ensure_ascii=False, default=str)
        payload = {"content": [{"type": "text", "text": "工具执行失败: " + msg}],
                   "isError": True}
    finally:
        ms = int((time.time() - t0) * 1000)
        _log_end(log_id, ok, ms, detail, category)
        with ACTIVE_LOCK:
            ACTIVE.pop(_aid, None)
    return _ok(rid, payload)


def rpc_entry(raw, headers, query_key, ip=""):
    key, auth_error = _resolve_key(headers, query_key)
    if key is None:
        return 401, {"jsonrpc": "2.0", "id": None,
                     "error": {"code": -32002, "message": auth_error}}
    try:
        text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
        payload = json.loads(text) if text.strip() else None
    except Exception:
        return 400, {"jsonrpc": "2.0", "id": None,
                     "error": {"code": -32700, "message": "请求体不是合法的 JSON。"}}
    if not isinstance(payload, dict):
        return 400, {"jsonrpc": "2.0", "id": None,
                     "error": {"code": -32600, "message": "只接受单个 JSON-RPC 对象，不支持批量请求。"}}

    rid = payload.get("id")
    if not (rid is None or isinstance(rid, (str, int, float))):
        rid = None
    method = payload.get("method")
    if not isinstance(method, str) or not method.strip():
        return 200, _err(rid, -32600, "请求里没有 method。")
    method = method.strip()

    if method.startswith("notifications/"):
        return 204, None

    if method == "initialize":
        try:
            params = payload.get("params") or {}
            _write_log(
                key["id"], key["name"], "MCP 连接", True, 0,
                json.dumps({
                    "clientInfo": params.get("clientInfo") or {},
                    "protocolVersion": params.get("protocolVersion") or "",
                }, ensure_ascii=False, default=str),
                ip, "connection")
        except Exception:
            pass
        return 200, _ok(rid, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": MCP_SERVER_NAME, "version": MCP_SERVER_VERSION},
        })
    if method == "ping":
        return 200, _ok(rid, {})
    if method == "tools/list":
        rank = PERM_RANK.get(key.get("perm") or "read", 1)
        tools = [_public_tool(t) for t in TOOLS if rank >= PERM_RANK[t["perm"]]]
        return 200, _ok(rid, {"tools": tools})
    if method == "tools/call":
        params = payload.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return 200, _err(rid, -32602, "params 必须是一个对象。")
        return 200, _call_tool(key, params, rid, ip)
    return 200, _err(rid, -32601, "不支持的方法: %s" % method)


# ---------------- 管理接口 ----------------
def _is_loopback(ip):
    s = (ip or "").strip()
    if not s:
        return False
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    s = s.split("%", 1)[0]
    if s.lower() in ("localhost", "testclient"):
        return True
    try:
        addr = ipaddress.ip_address(s)
        if addr.is_loopback:
            return True
        mapped = getattr(addr, "ipv4_mapped", None)
        return bool(mapped and mapped.is_loopback)
    except ValueError:
        return False


def _local_only(req):
    """钥匙的新增、修改、删除和启停只能从本机回环地址操作。"""
    ip = req.client.host if getattr(req, "client", None) else ""
    host = (req.headers.get("host") or "").strip().lower()
    hostname = host
    if hostname.startswith("["):
        end = hostname.find("]")
        hostname = hostname[1:end] if end > 0 else hostname
    elif ":" in hostname:
        hostname = hostname.rsplit(":", 1)[0]
    host_ok = hostname in ("127.0.0.1", "localhost", "::1")
    if _is_loopback(ip) and host_ok:
        # 【20261212 修】本机反代/隧道把远端请求转成 127.0.0.1 时，
        # X-Forwarded-For / X-Real-IP 会带远端地址；解析全部跳，任一非回环就不算本机。
        try:
            if _panel._transfer._has_remote_forward(req):
                return JSONResponse(
                    {"ok": False, "msg": "MCP 钥匙只能在本机 127.0.0.1 或 ::1 上管理，不能从局域网地址管理",
                     "code": "local_only"}, status_code=403), ip
        except Exception:
            pass
        return None, ip
    return JSONResponse(
        {"ok": False, "msg": "MCP 钥匙只能在本机 127.0.0.1 或 ::1 上管理，不能从局域网地址管理",
         "code": "local_only"},
        status_code=403), ip


def _guard(req):
    ip = req.client.host if getattr(req, "client", None) else ""
    if os.environ.get("JM_MCP_ALLOW_LOCAL") == "1" and ip in (
            "127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost", "testclient"):
        return None, ip
    return _panel._guard(req)


async def _json(req):
    try:
        d = await req.json()
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _local_ipv4_candidates():
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.append(info[4][0])
    except Exception:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.append(ip)
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.settimeout(0.3)
            s.connect(("223.5.5.5", 80))
            ips.append(s.getsockname()[0])
        finally:
            s.close()
    except Exception:
        pass
    out = []
    for ip in ips:
        if not ip or ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0":
            continue
        if ip not in out:
            out.append(ip)
    return out


_LAN_CACHE = {"ts": 0.0, "ip": ""}


def _pick_lan_ip():
    """优先挑家里的局域网地址；代理软件的虚拟网卡（例如 192.18.x）排在后面。"""
    now = time.time()
    if _LAN_CACHE["ip"] and now - _LAN_CACHE["ts"] < 60:
        return _LAN_CACHE["ip"]
    cands = _local_ipv4_candidates()
    if not cands:
        return ""

    def score(ip):
        parts = ip.split(".")
        if ip.startswith("192.168."):
            return 0
        if ip.startswith("10."):
            return 1
        if len(parts) == 4 and parts[0] == "172" and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
            return 2
        return 3

    cands.sort(key=score)
    _LAN_CACHE["ip"] = cands[0]
    _LAN_CACHE["ts"] = now
    return cands[0]


def _lan_base(base):
    ip = _pick_lan_ip()
    if not ip:
        return ""
    parts = urlsplit(base)
    if not parts.hostname:
        return ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    netloc = "%s:%s" % (ip, port)
    return urlunsplit((parts.scheme, netloc, parts.path.rstrip("/"), "", ""))


router = APIRouter()


@router.get("")
@router.get("/")
async def page(req: Request = None):
    # 【20261211】访客不能打开 MCP 页面
    ip = req.client.host if req and req.client else ""
    role = _panel._transfer.get_user_role(ip, getattr(req, "scope", None), req)
    if role not in ("host", "admin"):
        return JSONResponse({"ok": False, "msg": "需要管理员权限"}, status_code=403)
    return FileResponse(STATIC_DIR / "mcp.html", media_type="text/html")


@router.post("/mcp")
async def ep_mcp(req: Request):
    ip = req.client.host if req.client else ""
    if _panel._transfer.is_blacklisted(ip):
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32003, "message": "来源 IP 已被封禁"}},
                            status_code=403)
    raw = await req.body()
    headers = {k.lower(): v for k, v in req.headers.items()}
    query_key = req.query_params.get("key") or ""
    try:
        _k, _ = _resolve_key(headers, query_key)
        _touch_key_client(_k, ip)
    except Exception:
        pass
    try:
        status, payload = await run_in_threadpool(rpc_entry, raw, headers, query_key, ip)
    except Exception:
        logger.exception("MCP 请求处理失败")
        status, payload = 500, {"jsonrpc": "2.0", "id": None,
                                "error": {"code": -32603, "message": "MCP 服务内部错误。"}}
    if status == 204 or payload is None:
        return Response(status_code=204)
    return Response(content=json.dumps(payload, ensure_ascii=False, default=str),
                    media_type="application/json", status_code=status)


@router.get("/api/active")
async def ep_active(req: Request):
    """正在进行的 MCP 操作；只给本机/管理员看，返回内容去掉 IP 和 key_id。"""
    denied, _ip = _guard(req)
    if denied:
        return denied
    with ACTIVE_LOCK:
        items = [{k: v for k, v in x.items() if k not in ("ip", "key_id")}
                 for x in sorted(ACTIVE.values(), key=lambda x: x.get("started_at") or 0)]
    return {"ok": True, "count": len(items), "active": items}


@router.get("/api/state")
async def ep_state(req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    try:
        base = str(req.base_url).rstrip("/")
        with _db() as con:
            rows = con.execute("SELECT * FROM keys ORDER BY created_at DESC").fetchall()
            keys = []
            for row in rows:
                item = _key_dict(row)
                item["logs"] = [_log_dict(r) for r in con.execute(
                    "SELECT * FROM logs WHERE key_id=? ORDER BY id DESC LIMIT 50",
                    (row["id"],)).fetchall()]
                keys.append(item)
            logs = [_log_dict(r) for r in con.execute(
                "SELECT * FROM logs ORDER BY id DESC LIMIT 1000").fetchall()]
            limits = {c: _log_limit(con, c) for c in ("read", "write", "full")}
            calls_total = con.execute(
                "SELECT COALESCE(SUM(used), 0) AS n FROM keys").fetchone()["n"]
            stopped_at = _get_setting(con, "global_stop_at", "0")
        lan = _lan_base(base)
        return {
            "ok": True,
            "version": VERSION,
            "local": bool(_panel._transfer.is_host_request(req)),
            "mcp_version": MCP_SERVER_VERSION,
            "protocol_version": PROTOCOL_VERSION,
            "endpoint": base + "/apps/mcp/mcp",
            "endpoint_lan": (lan + "/apps/mcp/mcp") if lan else "",
            "page": base + "/apps/mcp/",
            "transport": "http",
            "auth_header": "Authorization: Bearer <secret>",
            "db": str(DB_FILE),
            "global": {
                "stopped_at": float(stopped_at or 0),
                "key_count": len(keys),
                "enabled_count": sum(1 for k in keys if k["enabled"]),
                "calls_total": int(calls_total or 0),
            },
            "perm_text": PERM_TXT,
            "perm_help": PERM_HELP,
            "tools": [{"name": t["name"], "perm": t["perm"],
                       "perm_text": PERM_TXT[t["perm"]],
                       "description": t["description"]} for t in TOOLS],
            "keys": keys,
            "logs": logs,
            "log_limits": limits,
        }
    except Exception as e:
        logger.exception("读取 MCP 状态失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.post("/api/keys/create")
async def ep_key_create(req: Request):
    # 【20261212】管理员也能创建；full 钥匙先禁用，等房主在本机启用
    denied, ip = _guard(req)
    if denied:
        return denied
    body = await _json(req)
    # 【20261212 修】只认“本机服主”为 local；反向代理/隧道转成 127.0.0.1 不算
    local = _panel._transfer.is_host_request(req)
    perm = str(body.get("perm") or "read").strip().lower()
    enabled = local
    try:
        res = create_key(body.get("name"), body.get("perm"),
                         body.get("max_calls"), body.get("max_minutes"),
                         enabled=enabled)
    except Exception as e:
        logger.exception("创建钥匙失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    if res.get("ok"):
        if enabled:
            _panel._audit(ip, "MCP 创建钥匙", "%s %s" % (res.get("id"), body.get("perm")))
        else:
            res["pending_approval"] = True
            _panel._audit(ip, "MCP 申请钥匙", "%s %s" % (res.get("id"), body.get("perm")))
            try:
                from . import server_health
                server_health.enqueue_notify(
                    "mcp-key", "MCP 钥匙待批准",
                    "管理员申请钥匙：%s（请在本机启用）" % (body.get("name") or "AI 钥匙"))
            except Exception:
                pass
    return res


@router.post("/api/keys/update")
async def ep_key_update(req: Request):
    denied, ip = _local_only(req)
    if denied:
        return denied
    denied, ip = _guard(req)
    if denied:
        return denied
    body = await _json(req)
    try:
        res = update_key(body.get("id"), body)
    except Exception as e:
        logger.exception("更新钥匙失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    if res.get("ok"):
        _panel._audit(ip, "MCP 更新钥匙", str(body.get("id")))
    return res


@router.post("/api/keys/delete")
async def ep_key_delete(req: Request):
    denied, ip = _local_only(req)
    if denied:
        return denied
    denied, ip = _guard(req)
    if denied:
        return denied
    body = await _json(req)
    try:
        res = delete_key(body.get("id"))
    except Exception as e:
        logger.exception("删除钥匙失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    if res.get("ok"):
        _panel._audit(ip, "MCP 删除钥匙", str(body.get("id")))
    return res


@router.post("/api/keys/toggle")
async def ep_key_toggle(req: Request):
    denied, ip = _local_only(req)
    if denied:
        return denied
    denied, ip = _guard(req)
    if denied:
        return denied
    body = await _json(req)
    try:
        res = toggle_key(body.get("id"), bool(body.get("enabled")))
    except Exception as e:
        logger.exception("切换钥匙状态失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    if res.get("ok"):
        _panel._audit(ip, "MCP 钥匙开关", "%s %s" % (body.get("id"), body.get("enabled")))
    return res


@router.post("/api/global/stop")
async def ep_global_stop(req: Request):
    denied, ip = _local_only(req)
    if denied:
        return denied
    denied, ip = _guard(req)
    if denied:
        return denied
    try:
        res = stop_all()
    except Exception as e:
        logger.exception("全局停用失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    _panel._audit(ip, "MCP 全部停用", "影响 %s 把钥匙" % res.get("stopped"))
    return res


@router.post("/api/logs/limits")
async def ep_logs_limits(req: Request):
    """日志上限：read/write/full 三类，默认 1000/1000/5000，仅本机可改。"""
    denied, ip = _local_only(req)
    if denied:
        return denied
    denied, ip = _guard(req)
    if denied:
        return denied
    body = await _json(req)
    with _db() as con:
        for c in ("read", "write", "full"):
            if c in body:
                n = _to_int(body.get(c), LOG_LIMIT_DEFAULTS.get(c, 1000), 100, 100000)
                _set_setting(con, "log_limit_" + c, n)
        limits = {c: _log_limit(con, c) for c in ("read", "write", "full")}
    _panel._audit(ip, "MCP 日志上限", str(limits))
    return {"ok": True, "limits": limits}


@router.post("/api/logs/clear")
async def ep_logs_clear(req: Request):
    denied, ip = _local_only(req)
    if denied:
        return denied
    denied, ip = _guard(req)
    if denied:
        return denied
    try:
        res = clear_logs()
    except Exception as e:
        logger.exception("清空日志失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    _panel._audit(ip, "MCP 清空日志", "删除 %s 条" % res.get("deleted"))
    return res


@router.post("/api/usage/reset")
async def ep_usage_reset(req: Request):
    denied, ip = _local_only(req)
    if denied:
        return denied
    denied, ip = _guard(req)
    if denied:
        return denied
    body = await _json(req)
    try:
        res = reset_usage(body.get("id"))
    except Exception as e:
        logger.exception("重置次数失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    if res.get("ok"):
        _panel._audit(ip, "MCP 重置次数", str(body.get("id")))
    return res


# ---------------- AI 互聊 HTTP 接口（用 MCP 钥匙认证） ----------------
def _ai_req_key(req):
    ip = req.client.host if req.client else ""
    if _panel._transfer.is_blacklisted(ip):
        return None, JSONResponse({"ok": False, "error": "来源 IP 已被封禁"},
                                  status_code=403)
    key, err = _resolve_key(req.headers, req.query_params.get("key") or "")
    if key is None:
        return None, JSONResponse({"ok": False, "error": err},
                                  status_code=401)
    try:
        _touch_key_client(key, ip)
    except Exception:
        pass
    return key, None


def _ai_need_perm(key, need):
    if PERM_RANK.get(key.get("perm") or "read", 1) < PERM_RANK[need]:
        return JSONResponse({"ok": False, "error": "这把钥匙权限不够，需要%s权限"
                             % PERM_TXT[need]}, status_code=403)
    return None


@router.get("/api/ai/state")
async def ep_ai_state(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    try:
        return _ai_state(key)
    except Exception as e:
        logger.exception("AI 互聊状态读取失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.post("/api/ai/send")
async def ep_ai_send(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    need = _ai_need_perm(key, "write")
    if need:
        return need
    body = await _json(req)
    try:
        return await run_in_threadpool(_ai_store, key, body)
    except InvalidParams as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except Exception as e:
        logger.exception("AI 互聊发送失败")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.get("/api/ai/messages")
async def ep_ai_messages(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    since = req.query_params.get("since") or 0
    limit = req.query_params.get("limit") or 50
    unread = str(req.query_params.get("unread_only") or "").lower() in ("1", "true", "yes")
    try:
        return {"ok": True, "messages": _ai_inbox(key, since, limit, unread)}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.get("/api/ai/wait")
async def ep_ai_wait_http(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    args = {"since": req.query_params.get("since") or 0,
            "timeout": req.query_params.get("timeout") or 20}
    return await run_in_threadpool(_tool_ai_wait, args, key)


@router.post("/api/ai/ack")
async def ep_ai_ack(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    body = await _json(req)
    return _ai_ack(key, body.get("ids") or [])


@router.post("/api/ai/agent")
async def ep_ai_agent(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    need = _ai_need_perm(key, "write")
    if need:
        return need
    body = await _json(req)
    return _ai_set_wake(key, body.get("wake_url"))


@router.get("/api/ai/peers")
async def ep_ai_peers(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    return {"ok": True, "peers": _ai_peers()}


@router.post("/api/ai/peers/save")
async def ep_ai_peers_save(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    body = await _json(req)
    try:
        return _ai_peer_add(key, body)
    except InvalidParams as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


@router.post("/api/ai/peers/delete")
async def ep_ai_peers_delete(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    need = _ai_need_perm(key, "full")
    if need:
        return need
    body = await _json(req)
    return _ai_peer_delete(body.get("name"))


@router.post("/api/ai/peers/test")
async def ep_ai_peers_test(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    need = _ai_need_perm(key, "full")
    if need:
        return need
    body = await _json(req)
    return await run_in_threadpool(_ai_peer_test, body.get("name"))


@router.post("/api/ai/ingest")
async def ep_ai_ingest(req: Request):
    key, denied = _ai_req_key(req)
    if denied:
        return denied
    need = _ai_need_perm(key, "write")
    if need:
        return need
    body = await _json(req)
    msg_id = str(body.get("msg_id") or "").strip()[:80]
    if not msg_id:
        return JSONResponse({"ok": False, "error": "缺少 msg_id"}, status_code=400)
    target = _ai_target(body.get("target") or "*")
    sender = str(body.get("sender") or "AI")[:80]
    kind = str(body.get("kind") or "message")[:20]
    text = str(body.get("body") or "")[:AI_MAX_BODY]
    if target != "*" and _ai_all_mention(text):
        return JSONResponse({"ok": False, "error": "@all 只能配合“所有 AI”目标使用；要广播请把目标改成所有 AI。"},
                            status_code=400)
    if target != "*":
        with _db() as con:
            exists = con.execute("SELECT 1 FROM keys WHERE (name=? OR id=?) AND enabled=1",
                                 (target, target)).fetchone()
        if not exists:
            return JSONResponse({"ok": False, "error": "目标 AI 不存在"}, status_code=404)
    raw_targets = body.get("wake_targets")
    if isinstance(raw_targets, list):
        wake_targets = [str(x)[:80] for x in raw_targets if str(x).strip()]
    else:
        wake_targets = _ai_mentions(target, text)
    wake = bool(wake_targets)
    with _db() as con:
        old = con.execute("SELECT id FROM ai_messages WHERE msg_id=?", (msg_id,)).fetchone()
        if old:
            return {"ok": True, "duplicate": True, "id": old["id"]}
        cur = con.execute(
            "INSERT INTO ai_messages (msg_id, toolbox, sender, sender_key, target, kind, "
            "body, wake, wake_status, peer, origin, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (msg_id, str(body.get("toolbox") or "")[:80], sender, "", target, kind,
             text, 1 if wake else 0, "pending" if wake else "stored", _toolbox_id(), "peer", time.time()))
        row_id = cur.lastrowid
    _ai_notify()
    if wake:
        payload = {"msg_id": msg_id, "toolbox": _toolbox_id(), "sender": sender,
                   "target": target, "kind": kind, "body": text, "wake": True,
                   "wake_targets": wake_targets}
        for wt in wake_targets:
            _ai_dispatch_wake(row_id, wt, payload)
    return {"ok": True, "id": row_id, "wake_targets": wake_targets}


PlateRegistry.register(PlateInfo(
    name="mcp",
    display_name="AI 接入（MCP）",
    description="AI 客户端用钥匙读状态、按权限执行受限操作",
    icon="fa-robot",
    route_prefix="/apps/mcp",
    color="#1d9bf0",
    status="active",
    module="mcp_panel",
), router)
