# -*- coding: utf-8 -*-
"""MCP 板块接口测试。

运行方式（在工具箱目录下）:
    python\\python.exe tests\\test_mcp_panel.py

说明:
  * 在 127.0.0.1:2361 起一个只挂 MCP 路由的临时实例，不碰 2356 上的线上服务。
  * 数据库写到临时目录（JM_MCP_DB），不动 data/mcp.db 里真实的钥匙。
  * 线路池用一个替身模块，测试里不会去连真实代理，也不会改写 Clash 配置。
  * 需要 JM_MCP_ALLOW_LOCAL=1 跳过管理接口的登录校验（客户端是 127.0.0.1）。
"""
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

# Windows 控制台默认 GBK，打印中文和掩码里的圆点会抛 UnicodeEncodeError。
# 这里把测试脚本自己的输出固定成 UTF-8，不影响被测试的后端。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 【20261202 目录改造】plates/ 在 app/ 下。
BASE_DIR = Path(__file__).resolve().parent.parent / 'app'
sys.path.insert(0, str(BASE_DIR))

TMP_DIR = tempfile.mkdtemp(prefix="jm_mcp_test_")
DB_PATH = os.path.join(TMP_DIR, "mcp.db")
os.environ["JM_MCP_DB"] = DB_PATH
os.environ["JM_MCP_ALLOW_LOCAL"] = "1"

PORT = int(os.environ.get("JM_PORT") or 2361)
BASE = "http://127.0.0.1:%d" % PORT
ADMIN = BASE + "/apps/mcp/api"
MCP = BASE + "/apps/mcp/mcp"

RESULTS = []
PROXY_CALLS = []


def check(name, cond, detail=""):
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:300]})
    print(("[PASS] " if cond else "[FAIL] ") + name + (("  -> " + str(detail)[:300]) if detail else ""))
    return bool(cond)


def port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


# ---------- 线路池替身 ----------
def install_proxy_stub():
    stub = types.ModuleType("plates.proxy_pool")
    stub.POOL = {
        "auto": True,
        "interval": 180,
        "active": "p1",
        "proxies": [
            {"id": "p1", "name": "测试线路 01", "type": "http", "host": "192.0.2.1",
             "port": 8888, "user": "", "pass": "", "enabled": True},
            {"id": "p2", "name": "测试线路 02", "type": "http", "host": "192.0.2.2",
             "port": 8888, "user": "", "pass": "", "enabled": False},
        ],
    }
    stub._status = {"p1": {"ok": True, "latency": 120, "google": 204, "studio": 200,
                           "country": "US", "city": "Los Angeles",
                           "exit_ip": "192.0.2.1", "last": time.time()}}
    stub._lock = threading.RLock()

    def apply_proxy(pid):
        PROXY_CALLS.append(pid)
        if pid not in ("p1", "p2"):
            return False, "没有这条线路"
        stub.POOL["active"] = pid
        return True, ""

    stub.apply_proxy = apply_proxy
    sys.modules["plates.proxy_pool"] = stub
    return stub


def build_app():
    from fastapi import FastAPI
    from plates import get_plates, PlateRegistry
    import plates.mcp_panel  # noqa: F401

    app = FastAPI()
    mounted = []
    for plate in get_plates():
        router = PlateRegistry.get_router(plate.module)
        if router:
            app.include_router(router, prefix=plate.route_prefix, tags=[plate.name])
            mounted.append(plate.route_prefix)
    return app, mounted


class QuietServer:
    pass


def start_server(app):
    import uvicorn

    config = uvicorn.Config(app, host="127.0.0.1", port=PORT,
                            log_level="error", access_log=False)
    server = uvicorn.Server(config)
    th = threading.Thread(target=server.run, name="mcp-test-server", daemon=True)
    th.start()
    return server, th


def wait_ready(session, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = session.get(ADMIN + "/state", timeout=2)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


def rpc(session, secret, method, params=None, rid=1, extra_headers=None):
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["Authorization"] = "Bearer " + secret
    if extra_headers:
        headers.update(extra_headers)
    body = {"jsonrpc": "2.0", "method": method}
    if rid is not None:
        body["id"] = rid
    if params is not None:
        body["params"] = params
    return session.post(MCP, json=body, headers=headers, timeout=40)


def create_key(session, name, perm, max_calls=0, max_minutes=0):
    r = session.post(ADMIN + "/keys/create", json={
        "name": name, "perm": perm,
        "max_calls": max_calls, "max_minutes": max_minutes,
    }, timeout=20)
    return r.json()


def state(session):
    return session.get(ADMIN + "/state", timeout=20).json()


def find_key(st, kid):
    for k in st.get("keys", []):
        if k.get("id") == kid:
            return k
    return None


def main():
    if not port_free(PORT):
        print("端口 %d 已经被占用。这个测试不会去杀进程，请换一个端口：" % PORT)
        print("    set JM_PORT=2362 && python\\python.exe tests\\test_mcp_panel.py")
        return 2

    install_proxy_stub()
    app, mounted = build_app()
    check("板块已经注册到 PlateRegistry", "/apps/mcp" in mounted, ", ".join(mounted))

    server, th = start_server(app)
    session = __import__("requests").Session()
    session.trust_env = False

    try:
        if not wait_ready(session):
            print("测试实例没有在 20 秒内就绪，端口 %d。" % PORT)
            return 2

        # ---------- 1. 创建钥匙 / state 打码 ----------
        res = create_key(session, "只读测试", "read")
        check("创建只读钥匙成功", res.get("ok") is True, res)
        secret_read = res.get("secret") or ""
        kid_read = res.get("id") or ""
        check("id 是 12 位十六进制", bool(re.fullmatch(r"[0-9a-f]{12}", kid_read)), kid_read)
        check("secret 是 mcp_ 加 32 位字符",
              secret_read.startswith("mcp_") and len(secret_read) == 36,
              "长度 %d" % len(secret_read))

        raw_state = session.get(ADMIN + "/state", timeout=20)
        st = raw_state.json()
        k = find_key(st, kid_read) or {}
        check("state 里 secret 已经打码",
              k.get("secret") not in (None, "", secret_read) and k.get("secret_masked") is True,
              k.get("secret"))
        check("state 的响应正文里没有明文 secret", secret_read not in raw_state.text)
        check("state 带上端点地址", st.get("endpoint", "").endswith("/apps/mcp/mcp"), st.get("endpoint"))

        # ---------- 2. initialize / notifications / ping / tools/list ----------
        r = rpc(session, secret_read, "initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "jm-test", "version": "1.0"}})
        j = r.json()
        info = j.get("result", {})
        check("initialize 返回协议版本 2024-11-05",
              info.get("protocolVersion") == "2024-11-05", info.get("protocolVersion"))
        check("initialize 返回 serverInfo",
              info.get("serverInfo", {}).get("name") == "jm-toolbox"
              and info.get("serverInfo", {}).get("version") == "20261022",
              info.get("serverInfo"))
        check("initialize 声明 tools 能力", "tools" in info.get("capabilities", {}))

        r = rpc(session, secret_read, "notifications/initialized", rid=None)
        check("notifications/initialized 返回 204", r.status_code == 204, r.status_code)

        r = rpc(session, secret_read, "ping", rid=9)
        check("ping 返回空对象", r.json().get("result") == {}, r.text[:200])

        r = rpc(session, secret_read, "tools/list", rid=2)
        tools = [t["name"] for t in r.json().get("result", {}).get("tools", [])]
        read_only = {"toolbox_status", "server_status", "logs_tail", "proxy_status", "download_list",
                     "ai_chat_inbox", "ai_chat_ack", "ai_wait", "ai_peers"}
        check("只读钥匙的 tools/list 只返回 9 个只读工具",
              set(tools) == read_only, tools)
        check("只读钥匙看不到 run_command", "run_command" not in tools)

        # ---------- 3. tools/call toolbox_status + 写日志 ----------
        r = rpc(session, secret_read, "tools/call",
                {"name": "toolbox_status", "arguments": {}}, rid=3)
        j = r.json()
        result = j.get("result") or {}
        check("toolbox_status 调用成功", result.get("isError") is False, j.get("error"))
        text = (result.get("content") or [{}])[0].get("text", "{}")
        try:
            payload = json.loads(text)
        except Exception:
            payload = {}
        check("toolbox_status 里有 MCP 版本和服务器数量",
              payload.get("mcp_version") == "20261022" and isinstance(payload.get("server_count"), int),
              {k: payload.get(k) for k in ("mcp_version", "server_count")})
        check("toolbox_status 里有当前线路", "line" in payload, payload.get("line"))

        st = state(session)
        logs = st.get("logs") or []
        hit = [l for l in logs if l.get("tool") == "toolbox_status" and l.get("key_id") == kid_read]
        check("调用以后日志里出现 toolbox_status", bool(hit), len(logs))
        check("日志 detail 不超过 500 字", all(len(l.get("detail") or "") <= 500 for l in logs))
        st_key = find_key(st, kid_read) or {}
        check("调用以后已用次数变成 1", st_key.get("used") == 1, st_key.get("used"))

        r = rpc(session, secret_read, "tools/call",
                {"name": "server_status", "arguments": {}}, rid=31)
        j = r.json()
        text = ((j.get("result") or {}).get("content") or [{}])[0].get("text", "{}")
        try:
            servers = json.loads(text).get("servers") or []
        except Exception:
            servers = []
        leaked = [s for s in servers if "password" in s or "key_path" in s]
        check("server_status 不带服务器密码和本地密钥路径", not leaked,
              servers[0] if servers else "没有服务器")

        r = rpc(session, secret_read, "tools/call",
                {"name": "logs_tail", "arguments": {"sid": "s1", "src": "没有这个源"}}, rid=32)
        j = r.json()
        check("logs_tail 的未知日志源按参数错误拒绝",
              j.get("error", {}).get("code") == -32602, j.get("error"))
        check("日志源的错误里列出了可用源",
              "可用" in str(j.get("error", {}).get("message", "")),
              j.get("error", {}).get("message"))

        r = rpc(session, secret_read, "tools/call",
                {"name": "run_command", "arguments": {"sid": "s1", "cmd": "x" * 2001}}, rid=33)
        j = r.json()
        check("只读钥匙调用 run_command 先被权限拦下",
              j.get("error", {}).get("code") == -32003, j.get("error"))

        res_f = create_key(session, "完全测试", "full")
        secret_full = res_f.get("secret") or ""
        r = rpc(session, secret_full, "tools/list", rid=34)
        tools_f = [t["name"] for t in r.json().get("result", {}).get("tools", [])]
        check("完全权限能看到全部 19 个工具", len(tools_f) == 19, tools_f)
        r = rpc(session, secret_full, "tools/call",
                {"name": "run_command", "arguments": {"sid": "s1", "cmd": "x" * 2001}}, rid=35)
        j = r.json()
        check("run_command 超过 2000 字按参数错误拒绝",
              j.get("error", {}).get("code") == -32602, j.get("error"))

        # ---------- 4. 写权限 ----------
        res_w = create_key(session, "可写测试", "write")
        secret_write = res_w.get("secret") or ""
        kid_write = res_w.get("id") or ""
        check("创建可写钥匙成功", res_w.get("ok") is True)

        r = rpc(session, secret_write, "tools/list", rid=4)
        tools_w = [t["name"] for t in r.json().get("result", {}).get("tools", [])]
        check("可写钥匙能看到 proxy_switch", "proxy_switch" in tools_w, tools_w)
        check("可写钥匙看不到 full 工具",
              "run_command" not in tools_w and "service_control" not in tools_w, tools_w)

        r = rpc(session, secret_write, "tools/call",
                {"name": "proxy_switch", "arguments": {"id": "p1"}}, rid=5)
        j = r.json()
        check("可写钥匙调用 proxy_switch 通过权限检查",
              "error" not in j and j.get("result", {}).get("isError") is False, j)
        check("proxy_switch 确实调用了线路池的 apply_proxy",
              PROXY_CALLS == ["p1"], PROXY_CALLS)

        r = rpc(session, secret_read, "tools/call",
                {"name": "proxy_switch", "arguments": {"id": "p1"}}, rid=6)
        j = r.json()
        check("只读钥匙调用 proxy_switch 被拒绝",
              j.get("error", {}).get("code") == -32003,
              j.get("error"))

        # ---------- 5. 次数上限 ----------
        res_lim = create_key(session, "一次钥匙", "read", max_calls=1)
        secret_lim = res_lim.get("secret") or ""
        r = rpc(session, secret_lim, "tools/call",
                {"name": "toolbox_status", "arguments": {}}, rid=7)
        check("次数钥匙第一次调用成功", "result" in r.json(), r.text[:200])
        r = rpc(session, secret_lim, "tools/call",
                {"name": "toolbox_status", "arguments": {}}, rid=8)
        j = r.json()
        check("次数用完第二次返回 -32001",
              j.get("error", {}).get("code") == -32001, j.get("error"))
        check("次数错误的说明里写了次数",
              "次数" in str(j.get("error", {}).get("message", "")),
              j.get("error", {}).get("message"))

        # ---------- 5b. 时长上限（直接把到期时间改到过去） ----------
        res_t = create_key(session, "短时钥匙", "read", max_minutes=5)
        secret_t = res_t.get("secret") or ""
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            con.execute("UPDATE keys SET expires_at=? WHERE id=?",
                        (time.time() - 10, res_t.get("id")))
            con.commit()
        finally:
            con.close()
        r = rpc(session, secret_t, "tools/call",
                {"name": "toolbox_status", "arguments": {}}, rid=10)
        j = r.json()
        check("时长用完返回 -32001", j.get("error", {}).get("code") == -32001, j.get("error"))
        check("时长错误的说明里写了时长",
              "时长" in str(j.get("error", {}).get("message", "")),
              j.get("error", {}).get("message"))

        # ---------- 6. 错误 secret ----------
        r = rpc(session, "mcp_this_is_not_a_real_key_000000", "ping", rid=11)
        check("错误 secret 返回 401", r.status_code == 401, r.status_code)
        r = session.post(MCP, json={"jsonrpc": "2.0", "id": 12, "method": "ping"},
                         headers={"Content-Type": "application/json"}, timeout=20)
        check("完全不带 secret 返回 401", r.status_code == 401, r.status_code)
        r = session.get(MCP + "?key=" + secret_write, timeout=20)
        check("GET 不带 JSON-RPC 请求体不会被当成工具调用", r.status_code in (405, 422, 400), r.status_code)

        # ---------- 7. 全局停用 ----------
        r = session.post(ADMIN + "/global/stop", json={}, timeout=20)
        j = r.json()
        check("全局停用成功", j.get("ok") is True, j)
        r = rpc(session, secret_write, "tools/call",
                {"name": "toolbox_status", "arguments": {}}, rid=13)
        check("全局停用后旧钥匙调用被拒绝", r.status_code == 401, r.status_code)
        check("拒绝原因写明已经停用", "停用" in r.text, r.text[:160])
        r = rpc(session, secret_read, "tools/list", rid=14)
        check("全局停用后 tools/list 也返回 401", r.status_code == 401, r.status_code)

        st = state(session)
        check("全局停用后 state 里在用钥匙为 0",
              st.get("global", {}).get("enabled_count") == 0,
              st.get("global"))

        # ---------- 8. 管理接口的其余动作 ----------
        res_x = create_key(session, "管理测试", "read")
        kid_x = res_x.get("id")
        r = session.post(ADMIN + "/keys/update", json={
            "id": kid_x, "name": "改过名字", "perm": "write",
            "max_calls": 5, "max_minutes": 30}, timeout=20).json()
        check("更新钥匙成功", r.get("ok") is True and r.get("key", {}).get("name") == "改过名字", r)
        r = session.post(ADMIN + "/keys/toggle", json={"id": kid_x, "enabled": True}, timeout=20).json()
        check("单独启用钥匙成功", r.get("ok") is True and r.get("enabled") is True, r)
        r = session.post(ADMIN + "/usage/reset", json={"id": kid_x}, timeout=20).json()
        check("重置次数成功", r.get("ok") is True, r)
        r = session.post(ADMIN + "/keys/delete", json={"id": kid_x}, timeout=20).json()
        check("删除钥匙成功", r.get("ok") is True, r)

    finally:
        try:
            session.close()
        except Exception:
            pass
        try:
            server.should_exit = True
            th.join(timeout=8)
        except Exception:
            pass
        try:
            shutil.rmtree(TMP_DIR, ignore_errors=True)
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    print("\n===== 结果: %d / %d 通过 =====" % (passed, total))
    if passed != total:
        print("失败项:")
        for r in RESULTS:
            if not r["ok"]:
                print("  - %s  %s" % (r["name"], r["detail"]))
        return 1
    print("全部通过。测试数据库是临时文件，已经删掉，没有碰 data/mcp.db。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
