# plates/proxy_pool.py
# 线路池：管理多个美国代理，定时检测 Google 连通性，失效时自动切换到可用线路。
# 只读写 Clash Verge 的 PUBLIC-US 出站；规则和 AI-US 分组保持不动。
import ctypes
import ctypes.wintypes as wt
import glob
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from . import PlateInfo, PlateRegistry
from . import transfer as _transfer

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "proxy_pool"
POOL_FILE = DATA_DIR / "pool.json"
LOG_FILE = DATA_DIR / "proxy.log"
STATIC_DIR = BASE_DIR / "static"
APPDATA = Path(os.environ.get("APPDATA", ""))
PROFILE_GLOB = str(APPDATA / "io.github.clash-verge-rev.clash-verge-rev" / "profiles" / "*.yaml")
APP_CFG = APPDATA / "io.github.clash-verge-rev.clash-verge-rev" / "clash-verge.yaml"
RUNTIME_GLOB = r"C:\ProgramData\clash-verge-service\users\*\runtime\config.yaml"

DATA_DIR.mkdir(parents=True, exist_ok=True)
logger = logging.getLogger("jm.proxypool")
logger.setLevel(logging.INFO)
if not logger.handlers:
    try:
        h = logging.FileHandler(str(LOG_FILE), encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(h)
    except Exception:
        pass

DEFAULT_POOL = {
    "auto": True,
    "interval": 180,
    "active": "p1",
    "proxies": [
        {"id": "p1", "name": "示例线路 01", "type": "http", "host": "203.0.113.10", "port": 8080,
         "user": "", "pass": "", "enabled": True},
        {"id": "p2", "name": "示例线路 02", "type": "http", "host": "203.0.113.11", "port": 8080,
         "user": "", "pass": "", "enabled": True},
    ],
}

_lock = threading.RLock()
_status = {}
_fails = {}
_wake = threading.Event()
_stop = False


def _load():
    if POOL_FILE.exists():
        try:
            d = json.loads(POOL_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("proxies"), list):
                d.setdefault("auto", True)
                d.setdefault("interval", 180)
                d.setdefault("active", "")
                return d
        except Exception as e:
            logger.warning("读取线路池失败: %s", e)
    return json.loads(json.dumps(DEFAULT_POOL, ensure_ascii=False))


def _save(d):
    POOL_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = POOL_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, POOL_FILE)


POOL = _load()


def _profile_path():
    cands = [p for p in glob.glob(PROFILE_GLOB) if not p.endswith(".bak") and ".bak_" not in p]
    for p in cands:
        try:
            t = Path(p).read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if "PUBLIC-US" in t and "AI-US" in t:
            return Path(p)
    return Path(cands[0]) if cands else None


def _runtime_path():
    best = None
    for p in glob.glob(RUNTIME_GLOB):
        try:
            t = Path(p).read_text(encoding="utf-8", errors="ignore")
            if "PUBLIC-US" in t or "AI-US" in t:
                if best is None or os.path.getmtime(p) > os.path.getmtime(best):
                    best = p
        except Exception:
            continue
    return Path(best) if best else None


def _pipe_name():
    try:
        names = os.listdir(r"\\.\pipe\\")
    except Exception:
        names = []
    for n in names:
        if n.startswith("verge-mihomo-production-"):
            return "\\\\.\\pipe\\" + n
    for n in names:
        if n.startswith("verge-mihomo-sidecar-"):
            return "\\\\.\\pipe\\" + n
    return ""


def _pipe_http(method, path, body=None, timeout=6):
    pipe = _pipe_name()
    if not pipe:
        return 0, b"", "找不到 Clash 的命名管道"
    GENERIC_READ, GENERIC_WRITE, OPEN_EXISTING = 0x80000000, 0x40000000, 3
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wt.HANDLE
    h = k32.CreateFileW(pipe, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
    if not h or h == ctypes.c_void_p(-1).value:
        return 0, b"", "打不开 Clash 命名管道"
    try:
        data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        req = ("%s %s HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
               "Content-Length: %d\r\nConnection: close\r\n\r\n" % (method, path, len(data))).encode() + data
        n = wt.DWORD(0)
        if not k32.WriteFile(h, req, len(req), ctypes.byref(n), None):
            return 0, b"", "写管道失败"
        buf = ctypes.create_string_buffer(65536)
        out = b""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not k32.ReadFile(h, buf, len(buf), ctypes.byref(n), None):
                break
            if n.value == 0:
                break
            out += buf.raw[:n.value]
        if not out:
            return 0, b"", "管道没有返回"
        head, _, rest = out.partition(b"\r\n\r\n")
        try:
            code = int(head.split(b" ")[1])
        except Exception:
            code = 0
        return code, rest, ""
    finally:
        k32.CloseHandle(h)


def _replace_public(text, p):
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.strip() == "- name: PUBLIC-US":
            start = i
            break
    if start is None:
        return text, "配置里没有 PUBLIC-US"
    item_indent = None
    pi = None
    for i, ln in enumerate(lines):
        if ln.strip() == "proxies:":
            pi = i
            break
    if pi is not None:
        for j in range(pi + 1, len(lines)):
            m = re.match(r"^(\s*)- name:", lines[j])
            if m:
                item_indent = len(m.group(1))
                break
    if item_indent is None:
        item_indent = len(lines[start]) - len(lines[start].lstrip())
    ind = " " * item_indent
    kind = " " * (item_indent + 2)
    end = len(lines)
    for j in range(start + 1, len(lines)):
        s = lines[j]
        if re.match(r"^\s*- name:", s) or s.strip() == "proxy-groups:":
            end = j
            break
    block = [
        ind + "- name: PUBLIC-US",
        kind + "type: " + ("socks5" if p.get("type") == "socks5" else "http"),
        kind + "server: " + str(p.get("host") or ""),
        kind + "port: " + str(int(p.get("port") or 0)),
        kind + "udp: false",
        kind + "dialer-proxy: JMINNO",
    ]
    if p.get("user"):
        block.append(kind + "username: " + str(p.get("user")))
    if p.get("pass"):
        block.append(kind + "password: " + str(p.get("pass")))
    new = lines[:start] + block + lines[end:]
    return "\n".join(new) + "\n", ""


def _find_proxy(pid):
    for p in POOL["proxies"]:
        if p.get("id") == pid:
            return p
    return None


def apply_proxy(pid):
    p = _find_proxy(pid)
    if not p:
        return False, "没有这条线路"
    if not p.get("host") or not p.get("port"):
        return False, "地址或端口为空"
    prof = _profile_path()
    rt = _runtime_path()
    if not prof or not prof.exists():
        return False, "找不到 Clash profile"
    if not rt or not rt.exists():
        return False, "找不到 Clash 运行配置"
    try:
        old = prof.read_text(encoding="utf-8")
        new, err = _replace_public(old, p)
        if err:
            return False, err
        bak = prof.with_suffix(prof.suffix + ".bak_proxy")
        if not bak.exists():
            bak.write_text(old, encoding="utf-8")
        tmp = prof.with_suffix(".tmp")
        tmp.write_text(new, encoding="utf-8")
        os.replace(tmp, prof)
        oldr = rt.read_text(encoding="utf-8")
        newr, err = _replace_public(oldr, p)
        if err:
            return False, err
        tmpr = rt.with_suffix(".tmp")
        tmpr.write_text(newr, encoding="utf-8")
        os.replace(tmpr, rt)
        # 同步生成的配置，避免界面重新激活时被旧值覆盖
        if APP_CFG.exists():
            try:
                olda = APP_CFG.read_text(encoding="utf-8")
                newa, _ = _replace_public(olda, p)
                APP_CFG.write_text(newa, encoding="utf-8")
            except Exception:
                pass
        code, body, err = _pipe_http("PUT", "/configs?force=true", {"path": str(rt)})
        if code not in (200, 204):
            return False, "Clash 重载失败 HTTP %s %s" % (code, (body or b"").decode("utf-8", "replace")[:160])
        POOL["active"] = pid
        _save(POOL)
        logger.info("切换到线路 %s %s:%s", p.get("name"), p.get("host"), p.get("port"))
        return True, ""
    except Exception as e:
        logger.exception("切换线路失败")
        return False, str(e)


def _proxy_url(p):
    scheme = "socks5h" if p.get("type") == "socks5" else "http"
    auth = ""
    if p.get("user"):
        auth = requests.utils.quote(str(p.get("user"))) + ":" + requests.utils.quote(str(p.get("pass") or "")) + "@"
    return "%s://%s%s:%s" % (scheme, auth, p.get("host"), p.get("port"))


def check_one(p):
    out = {"id": p.get("id"), "ok": False, "slow": False, "timeout": False,
           "latency": 0, "studio_ms": 0, "google": 0, "studio": 0,
           "exit_ip": "", "country": "", "city": "", "error": "", "last": time.time()}
    if not p.get("enabled", True):
        out["error"] = "已停用"
        return out
    try:
        u = _proxy_url(p)
        px = {"http": u, "https": u}
        t0 = time.time()
        r = requests.get("https://www.google.com/generate_204", proxies=px, timeout=10, allow_redirects=False)
        out["latency"] = int((time.time() - t0) * 1000)
        out["google"] = r.status_code
        t1 = time.time()
        try:
            r2 = requests.get("https://aistudio.google.com/", proxies=px, timeout=7, allow_redirects=False)
            out["studio"] = r2.status_code
            out["studio_ms"] = int((time.time() - t1) * 1000)
        except Exception as e:
            out["studio"] = 0
            out["studio_ms"] = int((time.time() - t1) * 1000)
            out["error"] = "AI Studio: " + str(e)[:80]
        try:
            r3 = requests.get("https://ipinfo.io/json", proxies=px, timeout=3)
            j = r3.json()
            out["exit_ip"] = j.get("ip") or ""
            out["country"] = j.get("country") or ""
            out["city"] = j.get("city") or ""
        except Exception:
            pass
        out["ok"] = out["google"] in (200, 204)
        out["slow"] = bool(out["ok"] and (out["studio"] == 0 or out["latency"] > 5000))
        if not out["ok"] and not out["error"]:
            out["error"] = "Google %s / AI Studio %s" % (out["google"], out["studio"])
    except Exception as e:
        msg = str(e)
        low = msg.lower()
        out["timeout"] = ("timed out" in low) or ("timeout" in low)
        out["slow"] = out["timeout"]
        out["error"] = msg[:120]
    return out


def run_checks():
    global _status, _fails
    started = time.time()
    proxies = POOL.get("proxies", [])
    results = []
    if proxies:
        with ThreadPoolExecutor(max_workers=min(6, len(proxies))) as ex:
            results = list(ex.map(check_one, proxies))
    with _lock:
        for r in results:
            _status[r["id"]] = r
            if r["ok"]:
                _fails[r["id"]] = 0
            else:
                _fails[r["id"]] = _fails.get(r["id"], 0) + 1
        logger.info("检测完成 %.1fs: %s", time.time() - started,
                    ", ".join("%s=%s" % (r["id"], "ok" if r["ok"] else "fail") for r in results))
        if POOL.get("auto"):
            active = POOL.get("active")
            need = (not active) or (_fails.get(active, 0) >= 2) or not _status.get(active, {}).get("ok")
            if need:
                cands = [p for p in POOL.get("proxies", [])
                         if p.get("enabled", True) and _status.get(p["id"], {}).get("ok")]
                cands.sort(key=lambda p: (0 if _status.get(p["id"], {}).get("country") == "US" else 1,
                                          _status.get(p["id"], {}).get("studio_ms") or 999999,
                                          _status.get(p["id"], {}).get("latency", 99999)))
                if cands:
                    pick = cands[0]
                    if pick["id"] != active:
                        ok, err = apply_proxy(pick["id"])
                        if not ok:
                            logger.warning("自动切换失败: %s", err)


def _loop():
    time.sleep(2)
    while not _stop:
        try:
            run_checks()
        except Exception:
            logger.exception("检测线程异常")
        _wake.wait(POOL.get("interval", 180))
        _wake.clear()


threading.Thread(target=_loop, daemon=True, name="jm-proxy-pool").start()


def _guard(req):
    ip = req.client.host if getattr(req, "client", None) else ""
    if _transfer.is_blacklisted(ip):
        return JSONResponse({"ok": False, "msg": "已被封禁"}, status_code=403), ip
    if _transfer._is_trusted(req):
        return None, ip
    return JSONResponse({"ok": False, "msg": "需要密码验证", "code": "auth_required"},
                        status_code=401), ip


proxy_app = APIRouter()


@proxy_app.get("/")
async def page():
    return FileResponse(STATIC_DIR / "proxy.html", media_type="text/html")


@proxy_app.get("/api/state")
async def api_state(req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    is_admin = _transfer.is_admin_request(req)
    with _lock:
        rows = []
        for p in POOL.get("proxies", []):
            row = dict(p)
            row.update(_status.get(p["id"], {}))
            if not is_admin:
                row.pop("user", None)
                row.pop("pass", None)
            rows.append(row)
        return {
            "ok": True,
            "auto": bool(POOL.get("auto")),
            "interval": int(POOL.get("interval", 180)),
            "active": POOL.get("active", ""),
            "proxies": rows,
            "runtime": str(_runtime_path() or "") if is_admin else "",
            "pipe": _pipe_name() if is_admin else "",
            "server_time": time.time(),
        }


@proxy_app.post("/api/check")
async def api_check(req: Request):
    denied, ip = _guard(req)
    if denied:
        return denied
    threading.Thread(target=run_checks, daemon=True).start()
    return {"ok": True}


@proxy_app.post("/api/save")
async def api_save(req: Request):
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
    if "auto" in body:
        POOL["auto"] = bool(body["auto"])
    if "interval" in body:
        try:
            POOL["interval"] = max(60, min(3600, int(body["interval"])))
        except Exception:
            pass
    _save(POOL)
    _wake.set()
    return {"ok": True, "auto": POOL["auto"], "interval": POOL["interval"]}


@proxy_app.post("/api/active")
async def api_active(req: Request):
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
    ok, err = apply_proxy(str(body.get("id") or ""))
    if not ok:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    return {"ok": True, "active": POOL.get("active")}


@proxy_app.post("/api/add")
async def api_add(req: Request):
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
    host = str(body.get("host") or "").strip()
    name = str(body.get("name") or "").strip() or host
    typ = str(body.get("type") or "http").lower()
    if typ not in ("http", "socks5"):
        return JSONResponse({"ok": False, "msg": "只支持 http / socks5"}, status_code=400)
    if not re.match(r"^[A-Za-z0-9_.\-]+$", host):
        return JSONResponse({"ok": False, "msg": "地址格式不对"}, status_code=400)
    try:
        port = int(body.get("port") or 0)
        if not (1 <= port <= 65535):
            raise ValueError
    except Exception:
        return JSONResponse({"ok": False, "msg": "端口不对"}, status_code=400)
    pid = "p" + str(int(time.time()))
    POOL["proxies"].append({"id": pid, "name": name[:60], "type": typ, "host": host, "port": port,
                            "user": str(body.get("user") or ""), "pass": str(body.get("pass") or ""),
                            "enabled": True})
    _save(POOL)
    return {"ok": True, "id": pid}


@proxy_app.post("/api/delete")
async def api_delete(req: Request):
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
    pid = str(body.get("id") or "")
    POOL["proxies"] = [p for p in POOL.get("proxies", []) if p.get("id") != pid]
    if POOL.get("active") == pid:
        POOL["active"] = ""
    _save(POOL)
    return {"ok": True}


@proxy_app.post("/api/toggle")
async def api_toggle(req: Request):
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
    p = _find_proxy(str(body.get("id") or ""))
    if not p:
        return JSONResponse({"ok": False, "msg": "没有这条线路"}, status_code=404)
    p["enabled"] = not p.get("enabled", True)
    _save(POOL)
    return {"ok": True, "enabled": p["enabled"]}


PlateRegistry.register(PlateInfo(
    name="proxy",
    display_name="线路池",
    description="多个美国代理、定时检测 Google、失效自动切换",
    icon="fa-route",
    route_prefix="/apps/proxy",
    color="#f59e0b",
    status="active",
    module="proxy_pool",
), proxy_app)
