#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
JM 网络工具箱入口 — v36 自愈版
- 启动前自动杀掉占用目标端口的旧 python 进程
- 端口冲突自动尝试下一个
- 仅杀 python 进程，不影响其他程序
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import asyncio
import socket
import threading
import time
import logging
import subprocess
from pathlib import Path

# 【20261121】启动计时：写 data/jm_boot_timing.log，用于定位启动慢在哪一段。
# 只记毫秒时间戳和阶段名，不记路径以外的东西；文件超过 64KB 自动截断。
_BOOT_MARK_T0 = time.time()


def _boot_mark(name):
    try:
        p = Path(__file__).resolve().parent / "data" / "jm_boot_timing.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            if p.stat().st_size > 64 * 1024:
                p.write_text("", encoding="utf-8")
        except Exception:
            pass
        with open(p, "a", encoding="utf-8") as f:
            f.write("%d\t%s\tpid=%d\telapsed=%.0fms\n" % (
                int(time.time() * 1000), name, os.getpid(),
                (time.time() - _BOOT_MARK_T0) * 1000))
    except Exception:
        pass


_boot_mark("stdlib_imported")

# 【20261103】外部命令一律隐藏控制台窗口，避免常驻服务每隔几秒闪一次黑窗/蓝窗
try:
    import jm_hidewin  # noqa: F401
except Exception:
    pass

TLS_DIR = Path(__file__).resolve().parent / "data" / "tls"
TLS_CERT = TLS_DIR / "jm-server.crt"
TLS_KEY = TLS_DIR / "jm-server.key"
LOCAL_HTTP_PORT = 2357

# 【20261103 自更新】先把上一次暂存的后端文件落地，再 import plates。
# jm_apply_pending.py 不在更新白名单里，所以这段逻辑不会被更新自己换掉。
try:
    from jm_apply_pending import apply_pending_if_any as _jm_apply_pending
    _jm_pending_result = _jm_apply_pending()
    if _jm_pending_result.get("applied"):
        logging.getLogger(__name__).warning("[自更新] 启动时已应用后端更新: %s", _jm_pending_result)
except Exception:  # noqa: BLE001
    logging.getLogger(__name__).exception("[自更新] 启动应用待更新文件失败，按原样继续")

# 【20261103 单实例】同一个工具箱只允许一个服务进程。再次启动时先把旧的清理掉，
# 避免端口被占、托盘和服务各拉一份、诊断提示音重复响。
def _kill_other_launchers():
    # 指定端口启动（测试副本）时不动正式实例
    if os.environ.get("JM_PORT"):
        return
    try:
        import os as _os
        import psutil
    except Exception:
        return
    me = _os.getpid()
    home = Path(__file__).resolve().parent
    killed = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = proc.info["pid"]
            if pid == me:
                continue
            if (proc.info.get("name") or "").lower() not in ("python.exe", "pythonw.exe"):
                continue
            argv = proc.info.get("cmdline") or []
            hit = False
            for a in argv:
                try:
                    p = Path(str(a))
                    if not p.is_absolute():
                        p = Path(proc.info.get("cwd") or ".") / p
                    p = p.resolve()
                except Exception:
                    continue
                # 必须是本项目目录下、名字正好是 launcher.py
                if p.name.lower() == "launcher.py" and p.parent == home:
                    hit = True
                    break
            if not hit:
                continue
            proc.kill()
            killed.append(pid)
        except Exception:
            continue
    if killed:
        logging.getLogger(__name__).warning("[单实例] 已结束旧的服务进程: %s", killed)
        time.sleep(1.2)


# 只在真正以脚本方式启动时才清旧进程。
# 被 import 时（测试、工具、子代理复核）不能动线上服务。
if __name__ == "__main__":
    _kill_other_launchers()

import plates
from plates import get_plates, PlateRegistry
from plates import transfer  # noqa: F401
from plates import cinema  # noqa: F401
from plates import streamer_api  # noqa: F401
from plates import net_diag  # noqa: F401
from plates import downloader  # noqa: F401
from plates import proxy_pool  # noqa: F401
from plates import server_panel  # noqa: F401
from plates import mcp_panel  # noqa: F401
from plates import self_update  # noqa: F401

_boot_mark("plates_imported")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

PORT = 2356
try:
    PORT = int(transfer.config.get("external_port") or transfer.config.get("port") or 2356)
    if not (1 <= PORT <= 65535):
        PORT = 2356
except Exception:
    PORT = 2356


def _is_our_port_owner(pid):
    """只认本项目目录下、脚本为 launcher/tray/boot 的 python 进程。"""
    try:
        import psutil
        p = psutil.Process(int(pid))
        name = (p.name() or "").lower()
        if name not in ("python.exe", "pythonw.exe"):
            return False
        cmd = " ".join(p.cmdline() or []).lower()
        base = str(Path(__file__).resolve().parent).lower()
        if base not in cmd:
            return False
        return any(s in cmd for s in ("launcher.py", "tray_app.py", "boot_check.py"))
    except Exception:
        return False


def kill_port_owner(port):
    """杀掉占用指定端口的本项目进程；不是本项目的进程绝不碰。"""
    killed = []
    try:
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True, timeout=5
        )
        lines = result.stdout.decode('gbk', errors='ignore').split('\n')
        for line in lines:
            if f':{port}' in line and 'LISTEN' in line:
                parts = line.split()
                if len(parts) >= 5:
                    pid = parts[-1]
                    if pid.isdigit() and pid != str(os.getpid()):
                        if not _is_our_port_owner(pid):
                            print(f"[JM工具箱] 端口{port}被其他程序 PID={pid} 占用，不杀")
                            logger.warning("[端口] %s 被其他程序 PID=%s 占用，不杀", port, pid)
                            continue
                        try:
                            print(f"[JM工具箱] 端口{port}被本项目PID={pid}占用，正在释放...")
                            subprocess.run(
                                ["taskkill", "/f", "/t", "/pid", pid],
                                capture_output=True, timeout=3
                            )
                            logger.info(f"杀掉占用端口{port}的本项目进程树 PID={pid}")
                            killed.append(pid)
                        except:
                            pass
    except:
        pass
    if killed:
        time.sleep(1.5)
    return len(killed) > 0


def is_port_free(port=2356):
    """IPv6 + IPv4 都试绑定；只看 IPv6 会漏掉只占 IPv4 的程序。"""
    for family, host in ((socket.AF_INET6, '::'), (socket.AF_INET, '0.0.0.0')):
        s = socket.socket(family, socket.SOCK_STREAM)
        try:
            s.bind((host, port))
        except OSError:
            return False
        finally:
            try:
                s.close()
            except Exception:
                pass
    return True


def port_has_listener(port):
    try:
        import psutil
        for c in psutil.net_connections(kind='inet'):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port:
                return True
    except Exception:
        pass
    return False


def find_port(start=2356):
    """找可用端口——仅端口被占用时才杀本项目旧进程；2357 是本地 HTTP 保留口，跳过。"""
    if start == 2356:
        if not is_port_free(start) or port_has_listener(start):
            kill_port_owner(start)
            time.sleep(0.5)
            if not is_port_free(start) or port_has_listener(start):
                # 杀了也有残留，找下一个端口
                start = 2357
    for p in range(start, start + 100):
        if p == LOCAL_HTTP_PORT:
            continue
        if is_port_free(p) and not port_has_listener(p):
            if p != 2356:
                print(f"[JM工具箱] 2356 被其他程序占用，改用 {p}")
                logger.info(f"[端口] 2356 被其他程序占用，改用 {p}")
            return p
    return start

def _bind_exclusive(s):
    """Windows 回环/服务端口用 SO_EXCLUSIVEADDRUSE，避免两个进程 SO_REUSEADDR 抢同一端口。"""
    if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


def _connect_ok(host, port, timeout=0.5):
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _write_portcheck(ipv4_ok, ipv6_ok, retry):
    try:
        p = Path(__file__).parent / "data" / "jm_boot_timing.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        line = ("PORTCHECK %s port=%s ipv4=%s ipv6=%s retry=%s" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), LOCAL_HTTP_PORT,
            "ok" if ipv4_ok else "fail", "ok" if ipv6_ok else "fail", retry))
        with open(p, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        logger.info(line)
    except Exception as e:
        logger.warning("[PORTCHECK] 写日志失败: %s", e)


# 【v184 下载器】允许用 JM_PORT 指定固定端口。
# 指定端口时不执行清场杀进程，避免测试副本误杀正在使用的 2356 服务。
#
# 【20261202 修 bug】这一段必须只在「直接运行」时执行。
#
# 原来没有 __main__ 判断，后果是：
#   self_update.py 的鉴权里有 `from launcher import _host_is_ours`，
#   每来一个请求，launcher.py 就被当成模块重新执行一遍模块级代码，
#   端口检测重跑 —— 此时 2356 已经被自己占着，find_port 跳过 2356/2357/2358，
#   选中 2359 并覆盖 .jm_port。
#   实测：18:16:08 写 2356，18:16:09 同一个 pid 又写 2359，
#   而服务实际监听 2356 → 外壳读 .jm_port 去连 2359 → 白屏 ERR_CONNECTION_REFUSED。
if __name__ == "__main__":
    _env_port = os.environ.get("JM_PORT", "").strip()
    if _env_port:
        try:
            PORT = int(_env_port)
        except ValueError:
            raise SystemExit(f"JM_PORT 不是有效端口: {_env_port}")
        if not is_port_free(PORT):
            raise SystemExit(f"JM_PORT={PORT} 已被占用；指定端口模式不会去杀占用进程")
    else:
        PORT = find_port(PORT)

    PORT_FILE = Path(__file__).parent / ".jm_port"
    with open(PORT_FILE, "w") as f:
        f.write(str(PORT))

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, FileResponse, Response, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path

app = FastAPI(title="JM NetDeck", docs_url=None, redoc_url=None, openapi_url=None)

# 【20261130 传输优化】开 gzip。
#
# 之前这行没有，首页 transfer.html 245KB、app.js 605KB 都是原样发出去。
# 这两个文件压缩率都在 75%-80%，手机上走 WiFi 差别是秒级的。
#
# 阈值 1024 字节：太小的响应（比如 38 字节的 password_status）压缩后反而更大，
# 不值得。API 的 JSON 一般也就几 KB，压不压都行，但静态资源收益很大。
#
# 顺带：加了 gzip 以后服务端要花一点 CPU 压缩，但压的是纯文本，
# 而且只在客户端带 Accept-Encoding: gzip 时才压，代价远小于传输收益。
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402
app.add_middleware(GZipMiddleware, minimum_size=1024)

@app.on_event("startup")
async def _clear_mcp_keys_on_startup():
    try:
        mcp_panel.clear_all_keys()
    except Exception as e:
        logger.warning("[安全] 启动清空 MCP 钥匙失败: %s", e)
    # 【20261211】用户要求：重启后访问密码失效，必须重新设置。
    # 单独 try，避免 clear_all_keys 抛错时把这一步跳过。
    try:
        transfer.session_password.clear_password()
    except Exception as e:
        logger.warning("[安全] 启动清空密码失败: %s", e)
    # 【20261202】把监控条的旧颜色迁移到「按硬件统一」规则。
    # 必须写回文件：JmStrip 直接读 .taskbar.json，不经过 Python 的颜色函数。
    # 迁移幂等，第二次启动不会改任何东西。
    try:
        from plates import self_update as _su
        _su._migrate_taskbar_file_once()
    except Exception as e:
        logger.warning("[监控条] 颜色迁移调用失败（不影响启动）: %s", e)

@app.on_event("shutdown")
async def _clear_mcp_keys_on_shutdown():
    try:
        mcp_panel.clear_all_keys()
    except Exception as e:
        logger.warning("[安全] 关闭清空 MCP 钥匙失败: %s", e)
    try:
        transfer.session_password.clear_password()
    except Exception as e:
        logger.warning("[安全] 关闭清空密码失败: %s", e)

# Gemini方案：全局禁用缓存（捕获所有响应）
@app.middleware("http")
async def add_cache_headers(request, call_next):
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp

# ===== 【V80g 安全加固】全局鉴权闸门 =====
# 放行: 登录页/静态资源/登录与心跳/初始化与重启通知; 其余 HTTP 接口一律要求 本机 或 已验证IP
# 【20260926 审计修复】端点改为精确匹配(防 /transfer/verifyX 等被 startswith 静默放行), 仅静态资源用前缀
_AUTH_PUBLIC_EXACT = {
    "/", "/favicon.ico", "/openapi.json",
    # 下载器页面外壳本身不含数据；数据接口仍走全局鉴权 + 板块二次校验
    "/apps/download", "/apps/download/",
    # 服务器页面外壳同样只放行 HTML；所有 /apps/server/api/* 仍要鉴权
    "/apps/server", "/apps/server/",
    "/transfer/verify",
    "/transfer/admin/init_password",
    "/transfer/admin/notify_restart",
    # MCP 端点的身份校验用钥匙，不依赖网页登录；管理接口仍然要登录
    "/apps/mcp/mcp",
}
_AUTH_PUBLIC_PREFIX = (
    "/static/",
)

LOGIN_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>JM NetDeck · 验证</title>
<style>
html,body{height:100%;margin:0;background:#0b0e11;color:#e8eaed;font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
body{display:flex;align-items:center;justify-content:center;padding:24px;box-sizing:border-box}
.box{width:min(420px,100%);background:#12161b;border:1px solid #252b33;border-radius:12px;padding:24px}
h1{font-size:20px;margin:0 0 4px}p{font-size:12px;color:#8b95a1;margin:0 0 18px;line-height:1.6}
input{width:100%;box-sizing:border-box;background:#0b0e11;border:1px solid #343b45;color:#fff;border-radius:8px;padding:12px;font-size:16px;outline:none}
input:focus{border-color:#22c55e}
button{width:100%;margin-top:12px;background:#22c55e;color:#07110a;border:0;border-radius:8px;padding:12px;font-size:15px;font-weight:600;cursor:pointer}
button:disabled{opacity:.45;cursor:wait}
#msg{min-height:20px;margin-top:10px;font-size:12px;color:#f0a35e;line-height:1.5}
</style></head><body>
<div class="box"><h1>JM NetDeck</h1>
<p>请先输入访问密码。验证成功后，密码只在服务器会话里使用，不再放进网址。</p>
<form id="f"><input id="p" type="password" autocomplete="current-password" placeholder="访问密码" autofocus>
<button id="b" type="submit">进入工具箱</button><div id="msg"></div></form></div>
<script>
const f=document.getElementById('f'),p=document.getElementById('p'),b=document.getElementById('b'),m=document.getElementById('msg');
f.addEventListener('submit',async e=>{e.preventDefault();m.textContent='';b.disabled=true;
try{const body=new URLSearchParams();body.set('password',p.value);
const r=await fetch('/transfer/verify',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:body.toString(),credentials:'same-origin'});
const d=await r.json().catch(()=>({}));
if(r.ok&&d.ok){location.replace('/');return}
m.textContent=d.msg||d.error||'验证失败';b.disabled=false;p.focus();
}catch(err){m.textContent='连接失败，请确认电脑端工具箱还在运行';b.disabled=false}});
</script></body></html>"""


BANNED_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>JM NetDeck · 已封禁</title>
<style>
html,body{height:100%;margin:0;background:#0b0e11;color:#e8eaed;font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
body{display:flex;align-items:center;justify-content:center;padding:24px;box-sizing:border-box}
.box{width:min(420px,100%);background:#12161b;border:1px solid #3a2424;border-radius:12px;padding:26px 24px;text-align:center}
.ico{width:56px;height:56px;margin:0 auto 14px;border-radius:50%;background:#3a2424;color:#e06c6c;display:flex;align-items:center;justify-content:center;font-size:26px}
h1{font-size:20px;margin:0 0 8px}p{font-size:13px;color:#9ba3ad;margin:6px 0;line-height:1.6}
</style></head><body>
<div class="box"><div class="ico">&#128683;</div><h1>已封禁</h1>
<p>你已被服务器管理员封禁，无法访问本服务器的任何功能。</p>
<p>如有疑问请联系服主。</p></div></body></html>"""


def _auth_ok(request: Request) -> bool:
    ip = request.client.host if request.client else ""
    if transfer.is_blacklisted(ip):
        return False

    # 【20261207 信任模型改造】本机身份有两条来源，优先级从强到弱：
    #
    #   1. scope["jm_local"]     —— 从 2357 进来的。那个套接字只绑回环，
    #                               连不进来就到不了这里，所以这是最强的证据。
    #   2. is_localhost(ip)      —— 从 2356 进来的回环来源。
    #                               外壳（JmShell）用 https://127.0.0.1:<port>/
    #                               打开页面，走的正是这条路，必须保留。
    #
    # 但第 2 条有一个必须堵的口子：
    #
    #   一旦 config.json 里配了 public_hosts（外网域名），
    #   DNS rebinding 就能把它利用起来 ——
    #   攻击者的域名先解析到自己的服务器、TTL 到期后重绑定到 127.0.0.1，
    #   于是请求同时满足「来源是回环」和「Host 是我们认识的域名」，
    #   等于外网网页拿到了房主权限。
    #
    #   所以：回环来源还必须要求 Host 不是外网域名。
    #   反过来说，从公网域名进来的请求永远不能被当成本机。
    # 【20261207 收掉 jm_local 捷径】
    #
    # 上一版这里写的是：
    #     if request.scope.get("jm_local") and _host_is_ours(_hlocal):
    #         return True
    #
    # 那是个回归。原因：
    #   _LoopbackMark 在套接字层给 2357 的所有请求打标记，不看来源。
    #   如果机器上跑着本地反向代理（Clash / frp / Cloudflare Tunnel），
    #   外部请求经代理转发到 2357，同时代理带了 X-Forwarded-For，
    #   uvicorn 默认信任来自 127.0.0.1 的 XFF 并改写 client.host，
    #   于是弹出「client.host 是外部 IP，但 scope 有 jm_local」的组合。
    #
    #   实测（20261207）：
    #     client.host=203.0.113.99 + jm_local=True
    #       只判 is_localhost → False（要输密码，安全）
    #       判 jm_local       → True（直接房主，回归）
    #
    # 而且 jm_local 本来就是多余的：
    #   从 2357 进来，client.host 一定是 127.0.0.1，
    #   is_localhost 已经能认出来。唯一多做的事就是在代理场景下误判。
    #
    # 所以这里不再单独用 jm_local 判房主。
    # 保留 scope 上的标记，只是因为别处可能想用它做诊断。

    # 【20261207 纵深防御】is_localhost 单独不足以授予房主权限。
    #
    # auth_gate 在前面已经查过 Host 白名单，正常请求到不了不该来的地方。
    # 但 _auth_ok 是一个独立的判定函数，被多处调用（含 WebSocket 路径）。
    # 如果哪天有人新增一条路由、或者中间件的顺序变了，
    # 只靠 IP 判房主就会变成提权通道。
    #
    # 所以这里自己也查一遍 Host：
    #   Host 不是我们认识的 → 不授予房主（哪怕来源是回环）
    #   Host 是 public_hosts 里的外网域名 → 也不授予房主（挡 rebinding）
    host_ok = _host_is_ours(request.headers.get("host", ""))
    if transfer.is_localhost(ip) and host_ok and not _is_public_host(request):
        return True
    # is_verified 是「这个 IP 刚才输过密码」的短时缓存。
    # 它和 is_localhost 一样必须排除外网域名，否则 rebinding 能蹭到。
    # 但注意：外网域名 + 已登录 的情况由下面的 token 分支负责，
    # 那条不依赖 IP，所以不会漏。
    if transfer.session_password.is_verified(ip) and host_ok \
            and not _is_public_host(request):
        return True
    if transfer._mcp_full_token(request):
        return True
    tok = request.cookies.get("jm_token", "")
    if tok and transfer.session_password.check_token(
            tok, ip, request.cookies.get("jm_dev", "")):
        # 【20261208 修】原来这里会 mark_verified(ip)，把这个 IP 加进白名单。
        #
        # 那是个副作用漏洞：
        #   1. 设备令牌本来绑的是设备，不需要 IP 白名单
        #   2. mark_verified 之后，同一个出口 IP 后面的其他设备
        #      在 30 分钟内不需要任何 cookie 就能过
        #   3. 而且会让测试和使用状态互相污染（实测过：一次 token 校验后，
        #      后续「无 cookie」的用例也被放行）
        #
        # 令牌本身就是身份证明，不需要再给 IP 发一张通行证。
        return True
    return False


def _public_hosts():
    """config.json 里 public_hosts 配置的外网域名集合（小写，不含端口）。

    【20261207 新增】家里 IPv4 / IPv6 都是动态的，没法把 IP 枚举进白名单。
    正确做法是让进来的名字固定：配一个 DDNS 域名，
    IP 怎么变都只认这个名字。

    注意：返回的集合里的值都已经 .lower()。
    调用方如果要自己比对，记得也 lower()；_is_public_host 内部已经处理了。
    """
    try:
        raw = transfer.config.get("public_hosts") or []
        if isinstance(raw, str):
            raw = [raw]
        out = set()
        for item in raw:
            s = str(item or "").strip().lower()
            if not s:
                continue
            # 允许用户写成 "example.com:2356" 或 "example.com"
            if s.startswith("["):          # [::1]:2356
                end = s.find("]")
                s = s[1:end] if end > 0 else s
            elif s.count(":") == 1:
                s = s.rsplit(":", 1)[0]
            out.add(s)
        return out
    except Exception:
        return set()


def _is_public_host(request):
    """这个请求的 Host 是不是配在 public_hosts 里的外网域名。"""
    ph = _public_hosts()
    if not ph:
        return False
    host = (request.headers.get("host") or "").strip().lower()
    if not host:
        return False
    name = host
    if name.startswith("["):
        end = name.find("]")
        name = name[1:end] if end > 0 else name
    elif ":" in name:
        name = name.rsplit(":", 1)[0]
    return name in ph


# 本机地址白名单缓存。
#
# 【20261207 改】原来是永久缓存：第一次请求算一次，之后永不更新。
# 原注释承认「IP 变了要重启才生效」。但既然要接外网访问，
# 家里 DHCP 续约、换网段、切 Wi-Fi 都是常事，重启一次代价太大。
# 现在改成 60 秒过期，代价是每分钟左右重算一次 getaddrinfo，
# 这个成本可以忽略，换来的是换网络不用重启。
_OUR_HOSTS = None
_OUR_HOSTS_AT = 0.0
_OUR_HOSTS_TTL = 60.0


def _our_hosts():
    """收集「本机认识的主机名」，用于挡 DNS rebinding。

    包含：
        localhost / 127.0.0.1 / ::1 / [::1]
        本机所有网卡的 IP
        本机计算机名（Windows 上局域网常用 http://计算机名:2356）
    带端口和不带端口都放进来。
    """
    global _OUR_HOSTS, _OUR_HOSTS_AT
    if _OUR_HOSTS is not None and (time.time() - _OUR_HOSTS_AT) < _OUR_HOSTS_TTL:
        return _OUR_HOSTS

    # 【20261207 安全修复】原来这里有 "0.0.0.0"。
    #
    # 为什么删掉：
    #   Chromium 历史上把 http://0.0.0.0 当成本地地址处理（2024 年的 "0.0.0.0 Day"）。
    #   它在白名单里，等于给这个地址开了 Host 白名单的旁路。
    #
    # 实测（20261207，删除前，对一个不存在的路径发请求）：
    #   Host: 0.0.0.0:2356  Origin: null             → 404（穿过鉴权，打到路由层）
    #   Host: 0.0.0.0:2356  Origin: http://evil.com  → 404（连 evil.com 都放行）
    #   Host: evil.com:2356 Origin: http://evil.com  → 403（正常挡住）
    #
    # 没人会真的从 0.0.0.0 这个地址访问工具箱，删掉不影响任何正常用法。
    base = {"localhost", "127.0.0.1", "::1", "[::1]"}
    try:
        import socket as _socket
        name = _socket.gethostname()
        if name:
            base.add(name.lower())
            base.add((name + ".local").lower())
        # 所有本机地址
        for info in _socket.getaddrinfo(name, None):
            addr = info[4][0]
            if addr:
                base.add(addr.lower())
    except Exception:
        pass
    try:
        import psutil
        for _n, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.address:
                    base.add(a.address.lower())
    except Exception:
        pass

    # 生成「带端口」的版本。
    #
    # 【20261202 修复】原来写死 {"2356", "2357", "2358"}。
    #
    # 但 launcher 的 find_port 会从 2356 一路搜到 2455（range(start, start+100)），
    # 2356/2357/2358 全被占用时服务会跑到 2359 甚至更高。
    # 那时外壳（JmShell 现在跟着 .jm_port 走）会打开 https://127.0.0.1:2359，
    # 而这里的白名单不认这个端口 → _host_is_ours 返回 False →
    # 整个页面 403 {"code":"bad_host"}，用户看到的是错误页。
    #
    # 实测：
    #   Host: 127.0.0.1:2358 → 200
    #   Host: 127.0.0.1:2359 → 403
    #
    # 现在改成和 find_port 的搜索区间一致。注意这只放宽了「端口」，
    # 主机名仍然必须在 base 里（本机回环 + 本机各网卡地址），
    # 所以 evil.com:2356 这类 DNS rebinding 依然会被挡住。
    #
    # 【20261207 新增】把 config.json 里 public_hosts 配的外网域名也加进来。
    #
    # 为什么需要它：家里 IPv4 / IPv6 都是动态的，IP 枚举不完。
    # 正确做法不是把更多 IP 塞进白名单，而是让进来的名字固定：
    # 配一个 DDNS 域名，路由器端口映射不变，IP 怎么变都只认这个名字。
    #
    #   config.json:
    #       "public_hosts": ["jminno.duckdns.org"]
    #
    # 安全上不冲突：这些域名进了 Host 白名单，但 _auth_ok 里
    # 明确写了「回环来源 + 外网域名 ≠ 房主」（见 _is_public_host），
    # 所以 rebinding 拿不到房主权限。
    base |= _public_hosts()

    _port_lo, _port_hi = 2356, 2455
    ports = {str(p) for p in range(_port_lo, _port_hi + 1)}
    out = set(base)
    for h in base:
        for p in ports:
            out.add("%s:%s" % (h, p))
        # IPv6 要带方括号
        if ":" in h and not h.startswith("["):
            out.add("[%s]" % h)
            for p in ports:
                out.add("[%s]:%s" % (h, p))
    _OUR_HOSTS = out
    _OUR_HOSTS_AT = time.time()
    return out


def _host_is_ours(host):
    """Host 头或 Origin 的 netloc 是不是我们自己的地址。

    这一条是挡住 DNS rebinding 的关键：
    攻击者把 evil.com 重绑定到 127.0.0.1 后，浏览器发来的 Host 是 evil.com，
    不在白名单里，直接拒绝。
    """
    if not host:
        return False
    h = host.strip().lower()
    # 去掉可能的用户名信息（理论上不会有，防御性处理）
    if "@" in h:
        h = h.rsplit("@", 1)[-1]
    return h in _our_hosts()


_SENSITIVE_PREFIXES = (
    "/transfer/admin/",
    "/apps/server/api/keys/",
    "/apps/server/api/servers/save",
    "/apps/server/api/servers/delete",
    "/apps/mcp/api/keys/",
)


def _sensitive_path(p):
    return any(str(p).startswith(x) for x in _SENSITIVE_PREFIXES)


@app.middleware("http")
async def auth_gate(request: Request, call_next):
    path = request.url.path
    _ip = request.client.host if request.client else ""
    # 【20261211】黑名单（含临时越权封禁）在入口处直接拦，所有路径生效
    if _ip and not transfer.is_localhost(_ip) and transfer.is_blacklisted(_ip):
        # 手机浏览器直接刷新首页时给一个明确的封禁页，不要甩原始 JSON
        _accept = (request.headers.get("accept") or "").lower()
        if request.method == "GET" and path in ("/", "/index.html") and "text/html" in _accept:
            return HTMLResponse(BANNED_HTML, status_code=403, headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache", "Expires": "0",
            })
        return JSONResponse({"ok": False, "msg": "已被封禁", "code": "blacklisted"},
                            status_code=403)
    # 关闭“允许他人访问”时，非本机请求全部拒绝，局域网和桥接也一起断
    if not transfer.external_access_allowed():
        if not transfer.is_localhost(_ip):
            return JSONResponse({"ok": False, "msg": "外部访问已关闭",
                                 "code": "external_access_disabled"}, status_code=403)
    # 【20261130 安全修复】Host 头和 CSRF 校验。
    #
    # 原来的逻辑是：
    #     if origin and host:
    #         if urlsplit(origin).netloc != host: 拒绝
    #
    # 两个漏洞：
    #   1. Origin 缺失时直接放行（curl、某些 fetch 场景不带 Origin）
    #   2. Host 是攻击者控制的，可以随便伪造
    #
    # 攻击方式（DNS rebinding）：
    #   用户浏览器访问 evil.com，这个域名的 DNS 先解析到攻击者服务器，
    #   然后 TTL 到期重解析到 127.0.0.1。此时页面在 evil.com:2357 上，
    #   它 fetch('/app/pawnio/install') 时 Origin 和 Host 都是 evil.com:2357，
    #   上面两个检查全过，等于任意网页能触发本机的提权安装。
    #   实测过：curl -H "Host: attacker.example" 能拿到 200。
    #
    # 修法：不再信任 Host 头，改成「Host 必须是我们自己认识的名字」。
    #   认识的名字 = localhost / 127.0.0.1 / [::1] / 本机的实际 IP
    #   带端口和不带端口都接受。
    host_header = request.headers.get("host", "")
    if host_header:
        if not _host_is_ours(host_header):
            return JSONResponse(
                {"ok": False, "msg": "请求的地址不是本机地址", "code": "bad_host"},
                status_code=403)

    # 【20261207 全局规则】回环来源 + 外网域名 = DNS rebinding，一律拒绝。
    #
    # 为什么放在这里，而不是逐个端点里查：
    #
    #   这是整套访问控制里唯一真正危险的条件组合。它同时满足两个前提：
    #     1. client.host 是回环 —— 浏览器真的连到了本机
    #     2. Host 是 public_hosts 里配的外网域名 —— 页面来自外网
    #
    #   正常的本机访问不会有第 2 条（Host 是 127.0.0.1 / localhost / 局域网 IP）。
    #   正常的外网访问不会有第 1 条（client.host 是公网 IP）。
    #   只有 DNS rebinding 才会两者同时成立。
    #
    #   放在中间件里，一次覆盖所有 HTTP 路径 ——
    #   包括 _AUTH_PUBLIC_EXACT 里那些绕过 _auth_ok 的公开路径
    #   （/transfer/verify、/transfer/admin/init_password 等），
    #   也包括所有板块内部第二层 is_localhost 判断。
    #
    #   如果逐个端点改，要改 26 处，而且每一处都得判断
    #   「这个 is_localhost 说的是请求者还是目标」，改错一处就是新 bug。
    #
    #   实测（20261207）：
    #     Host: 127.0.0.1:2356  + 来源 127.0.0.1        → 放行（正常）
    #     Host: myhome.duckdns.org + 来源 203.0.113.9   → 放行（正常外网）
    #     Host: myhome.duckdns.org + 来源 127.0.0.1     → 拒绝（rebinding）
    # 【20261208 修】原来整段套在 try/except 里且 except 什么都不做（fail-open）。
    # 现在把取值移出 try，异常只影响这一条规则，并且写日志。
    _ip = request.client.host if request.client else ""
    try:
        _is_rebind = bool(transfer.is_localhost(_ip) and _is_public_host(request))
    except Exception as _e:
        logger.warning("[鉴权] rebinding 规则执行失败: %s", _e)
        _is_rebind = False
    if _is_rebind:
        return JSONResponse(
            {"ok": False, "msg": "检测到跨站请求，已拒绝",
             "code": "rebind_blocked"}, status_code=403)

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin", "")
        # 有 Origin 时必须和我们认识的地址一致；
        # 没有 Origin 的（curl、本机脚本）只看上面的 Host 检查就够了。
        #
        # 【20261207 安全修复】这一句原来是：
        #     if o.netloc and not _host_is_ours(o.netloc):
        #
        # o.netloc 为假时整条判断被短路。而 urlsplit("null").netloc == ""，
        # 所以 Origin: null 直接被放行。
        #
        # Origin: null 是攻击者能稳定制造的：<iframe sandbox> 不带
        # allow-same-origin 时、data: URL 页面、file:// 页面，浏览器都会发
        # 字面量 null。攻击者页面里放一个沙箱 iframe，就可以对本机发起
        # 不带 Origin 身份的 POST。
        #
        # 现在的写法：netloc 为空一律判拒绝（Origin: null 和畸形值都算）。
        # 实测（20261207，修复前，对不存在的路径发请求）：
        #     Host: 127.0.0.1:2356  Origin: null → 404（穿过鉴权）
        #     Host: 127.0.0.1:2356  Origin: 无   → 404（本来就应该过）
        if origin:
            from urllib.parse import urlsplit
            o = urlsplit(origin)
            if not o.netloc or not _host_is_ours(o.netloc):
                return JSONResponse({"ok": False, "msg": "跨站请求被拒绝",
                                     "code": "csrf_origin"}, status_code=403)

        # 【20261208 新增】Sec-Fetch-Site 检查。
        #
        # 为什么需要它：Origin 检查有一个绕不过的盲区 ——
        # 浏览器在某些情况下不发 Origin（老浏览器、部分表单场景），
        # 而非浏览器客户端可以随意省略。实测（20261208）：
        #   不带 Origin 的 POST 打 /transfer/admin/pwd → 200 改密码成功。
        #
        # Sec-Fetch-Site 是浏览器强制注入、JS 改不了的请求头（Fetch Metadata）。
        # 只要它存在且是 cross-site / same-site，就一定是别的站点发起的。
        #
        # 注意方向：这个头不存在时不能拒绝，因为 curl、本机脚本、
        # OpenCode/MCP 工具都不会带。所以策略是「存在就必查」，
        # 和 Origin 检查互补：现代浏览器两条都会命中。
        #
        # 实测（20261207，真实浏览器跨源 POST）：
        #   fetch no-cors      → Origin 有，Sec-Fetch-Site: cross-site
        #   no-referrer        → Origin 有，Sec-Fetch-Site: cross-site
        # 两条都在，任一条都能拦住。
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch_site in ("cross-site", "same-site"):
            return JSONResponse({"ok": False, "msg": "跨站请求被拒绝",
                                 "code": "csrf_fetch_metadata"}, status_code=403)

    # 【20261211】访客越权访问敏感写接口：记一次，3 次临时封 1 小时
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and _sensitive_path(path):
        if not transfer.is_admin_request(request):
            # 【20261212 修】只对已通过密码/令牌认证的访客计数，
            # 未登录的扫描请求直接 403，不拉黑，避免误封。
            if transfer._is_trusted(request):
                _dev = request.cookies.get("jm_dev", "") if request.cookies else ""
                transfer.note_abuse(_ip, _dev, path)
            return JSONResponse({"ok": False, "msg": "没有权限", "code": "forbidden"},
                                status_code=403)

    if path.startswith("/static/"):
        if not _auth_ok(request):
            return JSONResponse({"ok": False, "msg": "需要密码验证", "code": "auth_required"}, status_code=401)
        return await call_next(request)
    if path in _AUTH_PUBLIC_EXACT:
        return await call_next(request)
    # MCP 钥匙管理默认只限本机；只有“创建”允许远程管理员，
    # 创建出来的钥匙是停用状态，由房主在本机启用。
    if path.startswith("/apps/mcp/api/keys/") and not path.rstrip("/").endswith("/keys/create"):
        denied, _ip = mcp_panel._local_only(request)
        if denied:
            return denied
    if path.rstrip("/") == "/apps/mcp/mcp":
        return await call_next(request)
    # AI 互聊接口用 MCP 钥匙自己做身份校验，远端设备只带钥匙也能接入
    if path.startswith("/apps/mcp/api/ai/"):
        return await call_next(request)
    if _auth_ok(request):
        return await call_next(request)
    return JSONResponse({"ok": False, "msg": "需要密码验证", "code": "auth_required"}, status_code=401)

# 挂载静态文件
STATIC_DIR = Path(__file__).parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# 根路径：未验证只返回最小登录页，验证后才返回工具箱页面
@app.get("/")
async def root(request: Request):
    if not _auth_ok(request):
        return HTMLResponse(LOGIN_HTML, headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        })
    html_path = Path(__file__).parent / "static" / "transfer.html"
    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }
    # 【20261217】在服务端就把真实角色写进 <body>，首帧 CSS 直接生效：
    # 访客不会先看到管理员卡片/主机信息再等 JS 收敛；服主/管理员也照常显示全部。
    try:
        import re
        _ip = request.client.host if request.client else ""
        _role = transfer.get_user_role(_ip, getattr(request, "scope", None), request)
        if _role == "host":
            _body_cls = "jm-role-host"
        elif _role == "admin":
            _body_cls = "jm-role-admin"
        else:
            _body_cls = "jm-guest jm-role-guest"
        html = html_path.read_text(encoding="utf-8")
        # 只在 </head> 之后找第一个真正的 <body ...> 标签，避免误改 <style> 注释里的示例字样；
        # 已有 class 则合并，没有则补上。
        _head_end = html.lower().find("</head>")
        _start_at = _head_end + 7 if _head_end >= 0 else 0
        m = re.search(r'<body\b([^>]*)>', html[_start_at:], flags=re.I)
        if not m:
            raise ValueError("missing <body> tag")
        _m_start = _start_at + m.start()
        _m_end = _start_at + m.end()
        attrs = m.group(1) or ""
        cm = re.search(r'class\s*=\s*(["\'])(.*?)\1', attrs, flags=re.I)
        if cm:
            new_attrs = attrs[:cm.start(2)] + _body_cls + " " + cm.group(2) + attrs[cm.end(2):]
        else:
            new_attrs = attrs + ' class="%s"' % _body_cls
        html = html[:_m_start] + "<body" + new_attrs + ">" + html[_m_end:]
        return HTMLResponse(content=html, headers=headers)
    except Exception as e:
        logger.warning("[首页] 注入角色外壳失败，退回静态页（默认门禁仍会先隐藏管理卡）: %s", e)
        return FileResponse(
            path=html_path,
            media_type="text/html",
            headers=headers,
        )

# 挂载所有已注册板块
for plate in get_plates():
    router = PlateRegistry.get_router(plate.module)
    if router:
        app.include_router(router, prefix=plate.route_prefix, tags=[plate.name])
        logger.info(f"Plate mounted: {plate.route_prefix}/ -> {plate.module}")

logger.info(f"JM NetDeck 启动于端口 {PORT}")

# 首次启动后由房主在页面初始化框设置访问密码；服务端不预置默认口令。

# 【20260925 安全自愈】黑名单剔除本机回环条目, 保证本地地址永不被封
try:
    _bl = transfer.blacklist.get("ips", [])
    _clean = [i for i in _bl if not transfer.is_localhost(str(i))]
    if len(_clean) != len(_bl):
        transfer.blacklist["ips"] = _clean
        transfer.save_json(transfer.BLACKLIST_FILE, transfer.blacklist)
        logger.info(f"[鉴权] 启动自愈: 已剔除黑名单中的本机回环条目 {len(_bl) - len(_clean)} 个")
except Exception as e:
    logger.warning(f"[鉴权] 黑名单自愈失败: {e}")

# === 单实例双栈绑定 ===
# 通过 IPV6_V6ONLY=0 在 Windows 上用单个 uvicorn 同时监听 IPv4 + IPv6
if __name__ == "__main__":
    _boot_mark("main_enter")
    import uvicorn
    use_tls = TLS_CERT.exists() and TLS_KEY.exists()
    # 优先双栈；系统关掉 IPv6 时退回 IPv4，避免整个服务起不来
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        _bind_exclusive(sock)
        sock.bind(("::", PORT))
        logger.info("[监听] 双栈 ::%s", PORT)
    except OSError as e:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        _bind_exclusive(sock)
        sock.bind(("0.0.0.0", PORT))
        logger.warning("[监听] IPv6 不可用，退回 IPv4 0.0.0.0:%s（%s）", PORT, e)

    _boot_mark("listen_bound")

    # 局域网走 HTTPS；本机回环另开一个 HTTP 端口，保证 OpenCode/MCP/本地脚本不受自签证书影响。
    if use_tls:
        try:
            http_socks = []
            s4 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            _bind_exclusive(s4)
            s4.bind(("127.0.0.1", LOCAL_HTTP_PORT))
            s4.listen(2048)
            http_socks.append(s4)
            try:
                s6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
                s6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                _bind_exclusive(s6)
                s6.bind(("::1", LOCAL_HTTP_PORT))
                s6.listen(2048)
                http_socks.append(s6)
            except OSError as e:
                logger.warning("[TLS] IPv6 回环 HTTP 端口不可用，只监听 IPv4（%s）", e)
            ipv4_ok = _connect_ok("127.0.0.1", LOCAL_HTTP_PORT)
            ipv6_ok = _connect_ok("::1", LOCAL_HTTP_PORT)
            retry = "no"
            if not ipv4_ok:
                try:
                    http_socks.remove(s4)
                except ValueError:
                    pass
                try:
                    s4.close()
                except Exception:
                    pass
                try:
                    s4 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    _bind_exclusive(s4)
                    s4.bind(("127.0.0.1", LOCAL_HTTP_PORT))
                    s4.listen(2048)
                    http_socks.append(s4)
                    ipv4_ok = _connect_ok("127.0.0.1", LOCAL_HTTP_PORT)
                    retry = "ok" if ipv4_ok else "fail"
                except OSError as e:
                    retry = "fail:" + str(e)[:60]
                    logger.warning("[PORTCHECK] IPv4 重试绑定失败: %s", e)
            _write_portcheck(ipv4_ok, ipv6_ok, retry)

            # 【20261207 信任模型改造】给本机 HTTP 实例打个"这是回环套接字"的标记。
            #
            # 为什么要这样做
            # --------------------------------------------------------------------
            # 现在判断"是不是房主"用的是 request.client.host。
            # 但 DNS rebinding 之后浏览器真的连到 127.0.0.1，
            # 服务端看到的 client.host 就是 127.0.0.1 —— 和真本机无法区分。
            #
            # 这两个端口在物理上是分开的：
            #   2356  双栈 ::/0.0.0.0，局域网和外网都能连
            #   2357  只绑 127.0.0.1 和 ::1，只有本机进程连得上
            #
            # 所以"从 2357 进来"这件事本身就是证据，比对端 IP 更难伪造。
            # 这个标记让 _auth_ok 能区分两条路径，而不是只看 IP。
            #
            # 注意：2356 上来自回环的请求仍然算本机（外壳就是用
            # https://127.0.0.1:<port>/ 打开的）。那条路径的安全性靠
            # auth_gate 的 Host 白名单，rebinding 会在那里被挡掉。
            class _LoopbackMark:
                """给经过这个实例的 scope 打上 jm_local 标记。"""

                def __init__(self, inner):
                    self.inner = inner

                async def __call__(self, scope, receive, send):
                    if scope.get("type") in ("http", "websocket"):
                        scope["jm_local"] = True
                    await self.inner(scope, receive, send)

            http_cfg = uvicorn.Config(_LoopbackMark(app), log_level="error")
            http_cfg.server_header = False
            http_cfg.date_header = False
            http_server = uvicorn.Server(http_cfg)
            http_server.install_signal_handlers = lambda: None
            threading.Thread(target=http_server.run, kwargs={"sockets": http_socks},
                             daemon=True, name="jm-local-http").start()
            logger.info("[TLS] 局域网 HTTPS: %s；本机 HTTP: http://127.0.0.1:%s 和 http://[::1]:%s",
                        PORT, LOCAL_HTTP_PORT, LOCAL_HTTP_PORT)
        except Exception as e:
            logger.warning("[TLS] 本机 HTTP 端口 %s 没起来: %s", LOCAL_HTTP_PORT, e)

    # 【20260926 稳定性】无论以何种方式启动本服务, 都确保右下角出现完整版托盘图标
    def _ensure_tray_icon():
        import time as _t
        _deadline = _t.time() + 30
        while _t.time() < _deadline:
            _t.sleep(0.5)
            try:
                _s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                _s.settimeout(0.2)
                _r = _s.connect_ex(("127.0.0.1", PORT))
                _s.close()
                if _r == 0:
                    break
            except Exception:
                pass
        try:
            if os.environ.get("JM_MANAGED_BY_TRAY") == "1":
                # 由托盘拉起的本体：图标已在，但监控条可能被用户关掉/上次没起来，补一次
                try:
                    import jm_strip_control
                    jm_strip_control.start_strip()
                except Exception:
                    pass
                return  # 由托盘拉起的本体：图标已在
            import psutil
            try:
                import jm_strip_control
            except Exception:
                jm_strip_control = None
            base = str(Path(__file__).parent.resolve()).lower()
            for p in psutil.process_iter(['name', 'cmdline']):
                try:
                    nm = (p.info['name'] or '').lower()
                    cmd = ' '.join(p.info['cmdline'] or []).lower()
                    if nm in ('python.exe', 'pythonw.exe') and base in cmd and 'tray_app.py' in cmd:
                        if jm_strip_control:
                            jm_strip_control.start_strip()
                        return  # 托盘已在运行
                except Exception:
                    continue
            import subprocess as _sp
            _pyw = Path(__file__).parent / "python" / "pythonw.exe"
            _pyw = str(_pyw) if _pyw.exists() else sys.executable
            _env = dict(os.environ)
            _env["JM_MANAGED_BY_TRAY"] = "1"
            _env["JM_SERVER_ALREADY_RUNNING"] = "1"
            _sp.Popen([_pyw, str(Path(__file__).parent / "tray_app.py")],
                      creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0x08000000),
                      cwd=str(Path(__file__).parent), env=_env,
                      stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, stdin=_sp.DEVNULL)
            if jm_strip_control:
                jm_strip_control.start_strip()
            logger.info("[托盘] 已自动拉起托盘图标(完整版)")
        except Exception as e:
            logger.warning(f"[托盘] 自动拉起失败: {e}")
    try:
        import threading as _th
        _th.Thread(target=_ensure_tray_icon, daemon=True).start()
    except Exception:
        pass

    config = uvicorn.Config(
        app, log_level="error",
        ssl_certfile=str(TLS_CERT) if use_tls else None,
        ssl_keyfile=str(TLS_KEY) if use_tls else None,
    )
    config.server_header = False  # 【20260925 反侦察】不暴露 Server: uvicorn
    config.date_header = False
    # 【20261124】VPS 心跳：只起一个睡 60 秒的守护线程，启动路径上不联网、不读大文件
    try:
        from plates import server_health as _server_health
        _server_health.start()
        _boot_mark("health_thread_started")
    except Exception as _e:
        logger.warning("[心跳] 启动失败（不影响主服务）：%s", _e)
    server = uvicorn.Server(config)
    _boot_mark("uvicorn_run")
    server.run(sockets=[sock])