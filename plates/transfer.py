# plates/transfer.py
# 网络工具箱板块
import asyncio
import os
import shutil
import time
import json
import socket
import ipaddress
import logging
import subprocess
import secrets
import string
import threading  # 物理注入：内存读写锁
import hashlib
import hmac
from collections import OrderedDict
import bz2
import codecs
import gzip
import io
import lzma
import re
import struct
import tarfile
import zipfile
from urllib.parse import quote
from pathlib import Path
from datetime import datetime
from fastapi import APIRouter, WebSocket, UploadFile, File, Request, Form
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, RedirectResponse, Response, StreamingResponse

from . import PlateInfo, PlateRegistry

CONFIG_FILE = Path(__file__).parent.parent / "config.json"
BLACKLIST_FILE = Path(__file__).parent.parent / "blacklist.json"
LOG_FILE = Path(__file__).parent.parent / "operation_log.json"

def load_json(file_path, default):
    if file_path.exists():
        try:
            # utf-8-sig: 容忍 BOM(如被记事本/脚本写入), 避免整份 JSON 被判损坏
            with open(file_path, 'r', encoding='utf-8-sig') as f:
                return json.load(f)
        except: pass
    return default

def save_json(file_path, data):
    # 【20260925 稳定】原子写: 先写临时文件再替换, 防断电/崩溃导致 JSON 半写损坏
    tmp = str(file_path) + ".tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    import os as _os
    _os.replace(tmp, file_path)

def is_localhost(ip: str) -> bool:
    """检查是否为本地回环地址（IPv4 和 IPv6）"""
    if not ip:
        return False
    # IPv4 回环
    if ip == "127.0.0.1" or ip.startswith("127."):
        return True
    # IPv6 回环（各种格式）
    if ip == "::1" or ip == "0:0:0:0:0:0:0:1" or ip.startswith("::ffff:127."):
        return True
    return False


def _forward_part_is_local(s: str) -> bool:
    """转发头里的一个地址是不是本机。空值当成本机忽略。"""
    s = str(s or "").strip().strip('"')
    if not s:
        return True
    if s.lower().startswith("for="):
        s = s[4:].strip()
    if s.startswith("["):
        end = s.find("]")
        if end > 0:
            s = s[1:end]
    elif s.count(":") == 1 and "." in s:
        s = s.rsplit(":", 1)[0]
    if s.lower() in ("localhost",):
        return True
    return is_localhost(s)


def _has_remote_forward(req) -> bool:
    """请求头里是否带了非回环的转发地址。

    本机反向代理/隧道把远端请求转成 127.0.0.1 时，X-Forwarded-For 或
    X-Real-IP 会带远端地址。常见的代理头都看一遍，解析全部跳，
    只要有一个不是回环就按远端处理；解析失败也按远端处理，宁可拒绝。
    """
    if req is None:
        return False
    try:
        parts = []
        xff = req.headers.get("x-forwarded-for") or ""
        parts.extend(str(xff).split(","))
        for h in ("x-real-ip", "cf-connecting-ip", "true-client-ip", "x-client-ip",
                  "x-originating-ip", "x-remote-ip", "x-remote-addr", "x-forwarded-host"):
            v = req.headers.get(h) or ""
            if v:
                parts.extend(str(v).split(","))
        fwd = req.headers.get("forwarded") or ""
        if fwd:
            for chunk in str(fwd).split(","):
                for kv in chunk.split(";"):
                    if kv.strip().lower().startswith("for="):
                        parts.append(kv.split("=", 1)[1])
        for part in parts:
            if not _forward_part_is_local(part):
                return True
        return False
    except Exception:
        return True

def norm_ip(ip: str) -> str:
    """归一化 IP 身份键: 去 zone id, IPv4-mapped 还原成 v4, v6 用压缩形式"""
    if not ip:
        return ""
    s = str(ip).strip()
    if "%" in s:
        s = s.split("%", 1)[0]
    try:
        a = ipaddress.ip_address(s)
        if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
            return str(a.ipv4_mapped)
        return str(a)
    except ValueError:
        return s

def _pretty_ip(ip: str) -> str:
    """显示用: IPv4-mapped IPv6 还原成 IPv4; 仅限展示文本, 身份匹配禁用"""
    s = str(ip or "")
    if s.lower().startswith("::ffff:"):
        v4 = s[7:]
        parts = v4.split(".")
        if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
            return v4
    if s.lower() == "::1":
        return "127.0.0.1"
    return s


# ===== 会话密码系统（PBKDF2 哈希持久化，服务器重启后仍有效）=====
AUTH_PASSWORD_FILE = Path(__file__).parent.parent / "data" / "auth_password.json"
_WEAK_PASSWORDS = {"12345678", "123456789", "password", "password1", "11111111",
                   "00000000", "88888888", "qwertyui", "abc12345", "admin123"}
# 【20261214】本次进程的启动标识：前端用它清掉上一次服务器留下的未读计数。
BOOT_ID = "%d-%s" % (int(time.time() * 1000), secrets.token_hex(4))


class SessionPassword:
    """访问密码管理器：只保存 salt + PBKDF2 哈希，不保存明文。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._failed_attempts = {}
        # 【20261207】_verified_ips 从 set 改成 dict：{ip: 最后验证时间戳}。
        # 原来只加不删、永久有效，现在 30 分钟滑动过期。
        self._verified_ips = {}
        # 【20261207 信任模型改造】_tokens 的结构从 {token: ip} 改为
        # {token: {"dev": 设备标识, "ip": 签发时IP, "at": 时间戳}}。
        #
        # 为什么不再绑 IP：
        #   原来 check_token 要求 令牌+IP 都对上。家里公网 IP 是动态的，
        #   IPv4/IPv6 也都可能变，IP 一变 7 天有效的 cookie 立刻失效，
        #   用户就得重新输密码 —— 这正是用户抱怨的那件事。
        #
        #   现在绑一个随机的设备标识 jm_dev（独立 cookie，HttpOnly）。
        #   只要浏览器还带着这个 cookie，IP 怎么变都认它。
        #   而 jm_dev 是 HttpOnly + SameSite=Strict，JS 读不到，
        #   跨站请求也不会带，DNS rebinding 拿不到。
        self._tokens = {}
        self._salt = ""
        self._digest = ""
        self._iterations = 200000
        self._load()

    def _load(self):
        try:
            if not AUTH_PASSWORD_FILE.exists():
                return
            data = json.loads(AUTH_PASSWORD_FILE.read_text(encoding="utf-8"))
            salt = str(data.get("salt") or "")
            digest = str(data.get("digest") or "")
            iterations = int(data.get("iterations") or 200000)
            if salt and digest and iterations >= 50000:
                self._salt = salt
                self._digest = digest
                self._iterations = iterations
        except Exception:
            self._salt = ""
            self._digest = ""

    def _save(self):
        AUTH_PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = {"salt": self._salt, "digest": self._digest, "iterations": self._iterations}
        tmp = str(AUTH_PASSWORD_FILE) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, AUTH_PASSWORD_FILE)

    @staticmethod
    def _make_digest(password, salt, iterations):
        return hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                                   bytes.fromhex(salt), iterations).hex()

    def is_set(self) -> bool:
        return bool(self._digest)

    def set_password(self, new_password: str) -> bool:
        with self._lock:
            if self.is_set():
                return False
            self._salt = secrets.token_hex(16)
            self._iterations = 200000
            self._digest = self._make_digest(new_password, self._salt, self._iterations)
            self._save()
            self._tokens.clear()
            self._verified_ips.clear()
            return True

    def change_password(self, old_password: str, new_password: str) -> tuple:
        with self._lock:
            if not self.is_set():
                return False, "密码尚未设置"
            old_digest = self._make_digest(old_password, self._salt, self._iterations)
            if not hmac.compare_digest(old_digest, self._digest):
                return False, "原密码错误"
            self._salt = secrets.token_hex(16)
            self._digest = self._make_digest(new_password, self._salt, self._iterations)
            self._save()
            self._tokens.clear()
            self._verified_ips.clear()
            return True, None

    def verify(self, password: str, ip: str = "") -> tuple:
        with self._lock:
            if not self.is_set():
                return False, "密码尚未设置，请等待房主初始化"
            digest = self._make_digest(password, self._salt, self._iterations)
            if hmac.compare_digest(digest, self._digest):
                k = norm_ip(ip)
                self._failed_attempts.pop(k, None)
                if ip:
                    self._verified_ips[k] = time.time()
                return True, None
            k = norm_ip(ip)
            self._failed_attempts[k] = self._failed_attempts.get(k, 0) + 1
            self._verified_ips.pop(k, None)
            return False, "密码错误"

    def get_failed_count(self, ip: str) -> int:
        return self._failed_attempts.get(norm_ip(ip), 0)

    def reset_failed(self, ip: str):
        self._failed_attempts.pop(norm_ip(ip), None)

    def is_verified(self, ip: str) -> bool:
        """这个 IP 是否在短时间内验证过。

        【20261207 信任模型改造】原来这几行是「永久有效、只看 IP」：
            self._verified_ips.add(norm_ip(ip))
            return norm_ip(ip) in self._verified_ips

        问题有两层：
            1. 集合只加不减，clear_verified 全项目没有调用点。
            2. 按 IP 授权。走 CGNAT（100.64.0.0/10）时，
               同一栋楼共用一个出口 IP，一个人登录 = 全楼有权限。
               配了 public_hosts 之后，同一个公网 IP 后面的所有设备同理。

        现在改成 30 分钟固定窗口，只在 mark_verified（真正输对密码）时更新。
        展示代码读到的是「还能用到什么时候」，不会延长它。

        【20261207 再修】原来读取时也续期，导致：
            在线列表、WS 广播、password_status 这些展示代码
            每刷一次就给这个 IP 续 30 分钟，只要页面开着就永不过期。
        所以去掉读取续期。

        改动后依然不绑设备，所以它不能当授权依据 —— _auth_ok 里
        它和 is_localhost 是并列的两条，两条都已经加了 Host 校验。
        """
        k = norm_ip(ip)
        with self._lock:
            at = self._verified_ips.get(k)
            if not at:
                return False
            if (time.time() - at) > 1800:      # 30 分钟
                self._verified_ips.pop(k, None)
                return False
            return True

    def mark_verified(self, ip: str):
        with self._lock:
            self._verified_ips[norm_ip(ip)] = time.time()

    def issue_token(self, ip: str, dev: str = "") -> str:
        """签发访问令牌。

        【20261207】新增 dev 参数：设备标识。
        绑定设备而不是绑定 IP，这样家里 IP 变了也不会掉登录。
        dev 为空时退化成只绑 IP 的旧行为（保持向后兼容）。
        """
        with self._lock:
            if len(self._tokens) >= 200:
                self._tokens.pop(next(iter(self._tokens)), None)
            tok = secrets.token_urlsafe(32)
            self._tokens[tok] = {
                "dev": str(dev or ""),
                "ip": norm_ip(ip),
                "at": time.time(),
                # 【20261211】提权用：角色和到期时间
                "role": "guest",
                "host_until": 0,
            }
            return tok

    def check_token(self, token: str, ip: str = "", dev: str = "") -> bool:
        """校验访问令牌。

        【20261207】判定顺序：
            1. 令牌存在
            2. 令牌绑了设备标识 → 设备标识必须一致（IP 不参与判定）
            3. 令牌没绑设备标识 → 退化成比对 IP（旧行为）

        ip 参数保留是为了兼容旧调用点；有新逻辑时它不再是主要判据。
        """
        if not token:
            return False
        with self._lock:
            rec = self._tokens.get(token)
            if rec is None:
                return False
            if not isinstance(rec, dict):
                # 兼容极端情况：万一还是旧的 {token: ip} 结构
                return bool(ip) and rec == norm_ip(ip)
            # 【20261207 新增】服务端 7 天过期。
            # 原来只有 cookie 的 max_age（客户端过期），服务端记录永不过期，
            # 被偷的 token+dev 一直有效，直到被 200 次新登录挤掉。
            at = float(rec.get("at") or 0)
            if at and (time.time() - at) > 604800:      # 7 天
                self._tokens.pop(token, None)
                return False
            bound_dev = rec.get("dev") or ""
            if bound_dev:
                return bool(dev) and hmac.compare_digest(bound_dev, str(dev))
            return bool(ip) and rec.get("ip") == norm_ip(ip)

    # ---- 限时管理员授权（20261211）----
    def token_info(self, token: str, dev: str = "") -> dict:
        """返回 token 的有效记录；不存在/过期/设备不符返回空 dict。"""
        if not token:
            return {}
        with self._lock:
            rec = self._tokens.get(token)
            if not isinstance(rec, dict):
                return {}
            at = float(rec.get("at") or 0)
            if at and (time.time() - at) > 604800:
                self._tokens.pop(token, None)
                return {}
            bound_dev = rec.get("dev") or ""
            if bound_dev:
                if not dev or not hmac.compare_digest(bound_dev, str(dev)):
                    return {}
            return dict(rec)

    def role_for_token(self, token: str, dev: str = "") -> str:
        rec = self.token_info(token, dev)
        if not rec:
            return "guest"
        if rec.get("role") == "admin":
            until = float(rec.get("host_until") or 0)
            if until > time.time():
                return "admin"
            # 到期自动降权
            with self._lock:
                cur = self._tokens.get(token)
                if isinstance(cur, dict):
                    cur["role"] = "guest"
                    cur["host_until"] = 0
        return "guest"

    def find_dev_by_uid(self, uid: str) -> str:
        """按对外展示的 uid 找回真实 dev（不要求设备正在聊天）。"""
        uid = str(uid or "")
        if not uid:
            return ""
        with self._lock:
            for rec in self._tokens.values():
                if not isinstance(rec, dict):
                    continue
                d = str(rec.get("dev") or "")
                if not d:
                    continue
                if hmac.compare_digest(hashlib.sha256(d.encode("utf-8")).hexdigest()[:16], uid):
                    return d
        return ""

    def grant_admin(self, dev: str, minutes: int = 60) -> tuple:
        """把某台设备（按 dev）提升为限时管理员。返回 (ok, error)。"""
        dev = str(dev or "")
        if not dev:
            return False, "没有设备标识"
        now = time.time()
        limit = max(1, min(int(minutes or 60), 240))
        with self._lock:
            found = False
            for rec in self._tokens.values():
                if not isinstance(rec, dict):
                    continue
                if hmac.compare_digest(str(rec.get("dev") or ""), dev):
                    rec["role"] = "admin"
                    rec["host_until"] = now + limit * 60
                    found = True
            if not found:
                return False, "这台设备没有有效登录"
            return True, ""

    def admin_until(self, dev: str) -> float:
        """这台设备的管理员到期时间；不是管理员返回 0。"""
        if not dev:
            return 0
        now = time.time()
        until = 0.0
        with self._lock:
            for rec in self._tokens.values():
                if not isinstance(rec, dict) or rec.get("role") != "admin":
                    continue
                if not hmac.compare_digest(str(rec.get("dev") or ""), str(dev)):
                    continue
                u = float(rec.get("host_until") or 0)
                if u > now:
                    until = max(until, u)
        return until

    def revoke_admin(self, dev: str = "") -> int:
        """撤销限时管理员；dev 为空时撤销全部。"""
        n = 0
        with self._lock:
            for rec in self._tokens.values():
                if not isinstance(rec, dict) or rec.get("role") != "admin":
                    continue
                if dev and not hmac.compare_digest(str(rec.get("dev") or ""), str(dev)):
                    continue
                rec["role"] = "guest"
                rec["host_until"] = 0
                n += 1
        return n

    def new_device_id(self) -> str:
        """生成一个新的设备标识。"""
        return secrets.token_urlsafe(24)

    def clear_verified(self, ip: str):
        self._verified_ips.pop(norm_ip(ip), None)

    def clear_password(self):
        """清空访问密码和所有已验证会话；服务器重启/关闭时使用。"""
        with self._lock:
            self._salt = ""
            self._digest = ""
            self._tokens.clear()
            self._verified_ips.clear()
            self._failed_attempts.clear()
        try:
            AUTH_PASSWORD_FILE.unlink(missing_ok=True)
        except Exception:
            pass

    def revoke_ip(self, ip: str):
        """撤销某个 IP 的所有已验证状态和令牌。

        【20261207】_tokens 的值已经改成 dict，不能再拿它和 IP 直接比。
        现在取 rec["ip"] 来匹配；同时，因为令牌现在绑设备，
        光撤销某个 IP 已经不能完全收回权限 —— 真正要收回要走
        clear_password() 或删掉那个设备标识。
        """
        k = norm_ip(ip)
        with self._lock:
            self._verified_ips.pop(k, None)
            for tok, rec in list(self._tokens.items()):
                bound_ip = rec.get("ip") if isinstance(rec, dict) else rec
                if bound_ip == k:
                    self._tokens.pop(tok, None)


session_password = SessionPassword()

# ===== 【V80g 安全加固】数据接口信任判定 =====
# 本地回环(房主) 或 已通过密码验证的IP 才允许读取; 未验证的局域网访客一律 401
def _is_trusted(req) -> bool:
    ip = req.client.host if req and getattr(req, "client", None) else ""
    if is_blacklisted(ip):
        return False
    # 【20261207 修】原来用 _our_host_ok，但它接受 public_hosts，
    # 等于把「回环来源 + 外网域名」这种 rebinding 形态放行了。
    # 这里必须用 _host_ok_for_req（默认排除 public host），
    # 和 launcher._auth_ok 的口径保持一致。
    #
    # 【20261208 修】但 token 分支不能也用这个口径，否则外网用户全被挡。
    #
    # 三类身份，Host 要求不同：
    #   1. is_localhost / is_verified —— 靠「从哪来」判断，必须排除 public 域名
    #   2. token + dev               —— 靠「证明过是谁」，必须允许 public 域名
    #
    # 实测（20261208，修复前）：
    #   外网域名 + 有效 token → _is_trusted = False（应 True）
    #   → 后果：外网登录成功后 /transfer/net /disk /files 全 401，
    #     能进主页但用不了。这是上一轮我引入的功能回归。
    host_ok = _host_ok_for_req(req) if req else False
    if host_ok and (is_localhost(ip) or session_password.is_verified(ip)):
        return True
    tok = ""
    dev = ""
    try:
        tok = req.cookies.get("jm_token", "") if req else ""
        dev = req.cookies.get("jm_dev", "") if req else ""
    except Exception:
        tok = ""
        dev = ""
    # 【20261208 修】原来这里会 mark_verified(ip)，把 IP 加进 30 分钟白名单。
    # 令牌已经是身份证明，不需要再给 IP 发通行证。
    # 副作用：共享出口 IP 后面的其他设备会蹭到（Savant 报的那一条）。
    if tok and session_password.check_token(tok, ip, dev) \
            and _host_ok_for_req(req, allow_public=True):
        # 【20261208 补】即使有有效 token，也要拒绝「回环来源 + 外网域名」。
        #
        # 理论上 rebinding 拿不到这个 cookie（HttpOnly + SameSite=Strict），
        # 但纵深防御不该依赖「理论上」。这个组合本身就不可能是正常访问：
        # 正常本机访问的 Host 不会是外网域名，正常外网访问的来源不是回环。
        if is_localhost(ip) and req is not None and _req_is_public_host(req):
            return False
        return True
    return False

def ws_trusted(ws) -> bool:
    """WS 信任判定: 本机 / 已验证IP / 有效令牌 cookie

    【20261207 修】is_localhost 不再单独构成信任，
    且 Host 必须排除 public_hosts（挡 rebinding）。

    WS 不走 auth_gate（Starlette 的 BaseHTTPMiddleware 对非 http 直接透传），
    所以这里是 WS 的唯一关口，口径必须和 launcher._auth_ok 完全一致。
    """
    ip = ws.client.host if getattr(ws, "client", None) else ""
    if is_blacklisted(ip):
        return False
    # 本机 / 已验证 IP：两条都要求 Host 过关（排除 public_hosts）
    host_ok = _host_ok_for_req(ws)
    if host_ok and (is_localhost(ip) or session_password.is_verified(ip)):
        return True
    tok = ""
    dev = ""
    try:
        tok = ws.cookies.get("jm_token", "")
        dev = ws.cookies.get("jm_dev", "")
    except Exception:
        tok = ""
        dev = ""
    # 【20261208 修】同 _is_trusted，令牌校验通过后不再 mark_verified(ip)。
    if tok and session_password.check_token(tok, ip, dev):
        return True
    return False

def _our_host_ok(host) -> bool:
    """Host 头是不是我们自己的地址。

    【20261207 安全修复】原来 ws_origin_ok 只比较 Origin 的 netloc 与 Host
    是否相等。两边都由请求方控制，DNS rebinding 下都是 evil.com:2357，
    比较必然通过，等于没有校验。

    这里复用 launcher 的白名单判定（本机回环 + 本机各网卡 IP + 计算机名 + 端口范围）。

    必须延时导入：launcher.py 顶层会 import plates，模块级导入会形成循环。
    launcher.py:292 已有 if __name__ == "__main__" 保护，导入不会重跑端口检测。
    先例见 self_update.py:241。
    实测（20261207）：
        host_is_ours("127.0.0.1:2357") → True
        host_is_ours("evil.com:2357")  → False
    """
    if not host:
        return False
    try:
        from launcher import _host_is_ours
        return bool(_host_is_ours(host))
    except Exception:
        # 导入或判定失败一律判不通过。安全判定不能 fail-open。
        return False


def _req_is_public_host(req) -> bool:
    """这个请求的 Host 是不是 config.json 里 public_hosts 配的外网域名。

    【20261208 新增】launcher._is_public_host 在另一个模块里，
    transfer.py 不能顶层导入（会循环）。这里做一份等价的本地实现。

    WS 路径需要它：ws_origin_ok 允许 public 域名（外网要用），
    但必须拒绝「回环来源 + public 域名」这个 rebinding 组合。
    """
    try:
        raw = config.get("public_hosts") or []
        if isinstance(raw, str):
            raw = [raw]
        hosts = set()
        for item in raw:
            s = str(item or "").strip().lower()
            if not s:
                continue
            if s.startswith("["):
                end = s.find("]")
                s = s[1:end] if end > 0 else s
            elif s.count(":") == 1:
                s = s.rsplit(":", 1)[0]
            hosts.add(s)
        if not hosts:
            return False
        host = (req.headers.get("host") or "").strip().lower()
        if not host:
            return False
        name = host
        if name.startswith("["):
            end = name.find("]")
            name = name[1:end] if end > 0 else name
        elif ":" in name:
            name = name.rsplit(":", 1)[0]
        return name in hosts
    except Exception:
        return False


def ws_origin_ok(ws) -> bool:
    """WS 跨站校验：Host 和 Origin 都必须是本机认识的地址。

    【20261207 安全修复】原实现有三个洞：

        1. 比的是 urlsplit(origin).netloc == host，两边都由请求方控制。
           DNS rebinding 下 Host 和 Origin 都是 evil.com:2357，相等 → 放行。

        2. 没有 Origin 时直接 return True。非浏览器客户端可随便省略。

        3. except 里 return True。异常本来该判拒绝。

    为什么这一层对 WS 格外重要：
        auth_gate 是 @app.middleware("http")，走 Starlette 的 BaseHTTPMiddleware。
        那个中间件第一句是 if scope["type"] != "http": 直接透传
        （site-packages/starlette/middleware/base.py:24-27）。
        所以 WebSocket 完全不经过 auth_gate 的 Host 白名单，
        这里是 WS 唯一的 Host 关口。

    实测（20261207，修复前）：
        Host: evil.com:2357 + Origin: http://evil.com:2357 → 101 连接成功
        Host: totally-unknown.example:2357 + 同源 Origin → 101 连接成功
    """
    try:
        host = ws.headers.get("host", "")
        # 【20261208 修】这里原来只允许非 public 的 Host，导致外网用户
        # 的 WebSocket 永远连不上（聊天 / 通知 / 诊断 / 影院全受影响）。
        #
        # 正确做法是镜像 auth_gate 的全局规则：
        #   允许 public 域名（外网要用）
        #   但显式拒绝「回环来源 + public 域名」（那是 DNS rebinding）
        #
        # 实测（20261208，修复前）：
        #   外网域名 + 外网来源 → ws_origin_ok = False（应 True）
        #   回环来源 + 外网域名 → ws_origin_ok = False（应 False，正确）
        if not _host_ok_for_req(ws, allow_public=True):
            return False
        ip = ws.client.host if getattr(ws, "client", None) else ""
        if is_localhost(ip) and _req_is_public_host(ws):
            return False
        origin = ws.headers.get("origin", "")
        if origin:
            from urllib.parse import urlsplit
            netloc = urlsplit(origin).netloc
            # Origin: null 或畸形值时 netloc 为空，一律判拒绝。
            if not netloc or not _our_host_ok(netloc):
                return False
        return True
    except Exception:
        return False

def _deny_untrusted(req):
    if _is_trusted(req):
        return None
    return JSONResponse({"ok": False, "msg": "需要密码验证", "code": "auth_required"}, status_code=401)

# ===== 聊天历史系统 =====
class ChatHistory:
    """聊天历史管理器 - 内存存储最近200条"""
    def __init__(self):
        self._messages = []  # [{ip, msg, time, proto}]
    
    def add_message(self, ip: str, msg: str, proto: str = "IPv4", role: str = "guest"):
        """添加聊天消息"""
        self._messages.append({
            "ip": ip,
            "msg": msg,
            "time": int(time.time() * 1000),
            "proto": proto,
            "role": role
        })
        # 保留最近200条
        if len(self._messages) > 200:
            self._messages = self._messages[-200:]
    
    def get_messages(self, limit: int = 200):
        """获取聊天历史"""
        return self._messages[-limit:]

chat_history = ChatHistory()


# 【20261211】聊天消息托盘通知：8 秒最多一次，连续消息合并成“N 条新消息”
_CHAT_NOTIFY_LOCK = threading.Lock()
_CHAT_NOTIFY_LAST = 0.0
_CHAT_NOTIFY_PENDING = 0


def _chat_notify(ip, text):
    global _CHAT_NOTIFY_LAST, _CHAT_NOTIFY_PENDING
    try:
        if is_localhost(ip):
            return
        now = time.time()
        with _CHAT_NOTIFY_LOCK:
            _CHAT_NOTIFY_PENDING += 1
            if now - _CHAT_NOTIFY_LAST < 8:
                return
            _CHAT_NOTIFY_LAST = now
            n = _CHAT_NOTIFY_PENDING
            _CHAT_NOTIFY_PENDING = 0
        if n > 1:
            msg = "%d 条新消息" % n
        else:
            msg = "%s：%s" % (ip, str(text)[:60])
        from . import server_health
        server_health.enqueue_notify("chat", "工具箱消息", msg)
    except Exception:
        pass


# ===== 访客追踪器 =====
class VisitorTracker:
    """页面访客追踪器（[20260917 JMINNO] 按实际地址形态展示：双栈各形态分别列出 + MAC 访问留痕）"""
    _mac_cache = {}

    @staticmethod
    def _mac_for(ip: str) -> str:
        """访问留痕：对端 MAC（带 120s 缓存）。环回→本机物理网卡 MAC；局域网→邻居表；查不到→空"""
        import re as _re2
        key = _pretty_ip(ip).lower()
        now = time.time()
        hit = VisitorTracker._mac_cache.get(key)
        if hit and (now - hit[0]) < 120:
            return hit[1]
        mac = ""
        try:
            s = _pretty_ip(ip)
            if s.startswith("127.") or s.lower() == "localhost":
                r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                    "(Get-NetAdapter | Where-Object {$_.Status -eq 'Up' -and $_.HardwareInterface} | Select-Object -First 1 -ExpandProperty MacAddress)"],
                                   capture_output=True, timeout=8)
                mac = (r.stdout or b"").decode("utf-8", "ignore").strip()
            else:
                r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                    f"(Get-NetNeighbor -IPAddress '{s}' -ErrorAction SilentlyContinue | Where-Object {{$_.State -ne 'Unreachable'}} | Select-Object -First 1 -ExpandProperty LinkLayerAddress)"],
                                   capture_output=True, timeout=8)
                mac = (r.stdout or b"").decode("utf-8", "ignore").strip()
            if mac and not _re2.match(r'^([0-9a-fA-F]{2}[-:]){5}[0-9a-fA-F]{2}$', mac):
                mac = ""
        except Exception:
            mac = ""
        VisitorTracker._mac_cache[key] = (now, mac)
        return mac

    def __init__(self):
        self.visitors = {}  # {raw_ip: {"last_seen": ts, "proto": "IPv4/IPv6", "latency": 0}}

    def ping(self, ip: str, latency: int = 0):
        """更新访客活跃时间"""
        proto = "IPv6" if ":" in ip and not ip.startswith("::ffff:") else "IPv4"
        # 保留之前的延迟，如果有新延迟则更新
        old_latency = self.visitors.get(ip, {}).get("latency", 0)
        self.visitors[ip] = {
            "last_seen": time.time(),
            "proto": proto,
            "latency": latency if latency > 0 else old_latency
        }
        # 清理超过30秒未活跃的访客
        cutoff = time.time() - 30
        self.visitors = {k: v for k, v in self.visitors.items() if v["last_seen"] > cutoff}

    def get_count(self):
        return len(self.visitors)

    def mac_for(self, ip: str) -> str:
        return self._mac_for(ip)

    def get_list(self):
        out = []
        for ip, v in self.visitors.items():
            disp = ("[" + ip + "]") if (":" in ip and "." not in ip) else ip
            out.append({"ip": ip, "disp": disp, "proto": v["proto"], "latency": v["latency"], "mac": self._mac_for(ip)})
        return out

visitor_tracker = VisitorTracker()

# ===== 用户身份系统 =====
USER_ROLES_FILE = Path(__file__).parent.parent / "user_roles.json"

def load_user_roles():
    return load_json(USER_ROLES_FILE, {"roles": {}})  # {ip: "admin"|"guest"}

def save_user_roles(data):
    save_json(USER_ROLES_FILE, data)


def _migrate_old_roles():
    """旧 user_roles.json 废弃：里面的 admin/host 一律降为访客。

    【20261211】新的 admin 是 token 里的限时标记，不再按 IP 写文件。
    旧文件留着只会让人误以为某个 IP 还是管理员。
    """
    try:
        d = load_user_roles()
        roles = d.get("roles") or {}
        if roles:
            # 先落盘，再记日志：logger 万一还没初始化，也不能让迁移跳过
            save_user_roles({"roles": {}})
            try:
                logger.info("[权限] 旧角色文件已废弃，全部降为访客：%s", roles)
            except Exception:
                pass
    except Exception:
        pass


_migrate_old_roles()


def get_user_role(ip: str, scope=None, req=None) -> str:
    """获取用户角色：host（服主）/ admin（限时管理员）/ guest（访客）。

    【20261211 权限模型】
        密码只证明「能进门」，不再等于服主。
        host 只认本机回环 + Host 校验。
        远程设备要变成 admin，只能由服主在聊天里授权，
        授权记录在 token 上（role=admin + host_until），到期自动降权。
        旧 user_roles.json 里的 admin/host 一律不再生效。
    """
    # ① 本机回环。必须 Host 也对得上：
    #    DNS rebinding 时 client.host 就是 127.0.0.1，只有 Host 能区分。
    if is_localhost(ip) and _host_ok_for_req(req) and not _has_remote_forward(req):
        return "host"

    # ② 有效令牌：角色看 token 记录（guest / admin）。
    #    这一条放开 allow_public=True：外网域名访问时 Host 就是这个域名，
    #    安全靠 token+dev（HttpOnly + SameSite=Strict），不靠 IP。
    if req is not None:
        try:
            tok = req.cookies.get("jm_token", "")
            dev = req.cookies.get("jm_dev", "")
            if tok and _host_ok_for_req(req, allow_public=True):
                # 纵深防御：回环来源 + 外网域名不可能是正常访问
                if is_localhost(ip) and _req_is_public_host(req):
                    return "guest"
                role = session_password.role_for_token(tok, dev)
                return "admin" if role == "admin" else "guest"
        except Exception:
            pass

    # ③ 验证过的 IP：只证明「进过门」，角色仍然是访客。
    if session_password.is_verified(ip) and _host_ok_for_req(req):
        return "guest"

    # ④ 旧 user_roles.json 已废弃：里面配置的 admin/host 不再生效。
    return "guest"


def is_host_request(req) -> bool:
    """只有服主（本机回环 + Host）为真。管理员不算。"""
    ip = req.client.host if req and getattr(req, "client", None) else ""
    if not is_localhost(ip):
        return False
    # 本机反向代理转发时，只要带远端 X-Forwarded-For/X-Real-IP，就不算本机。
    if _has_remote_forward(req):
        return False
    return get_user_role(ip, getattr(req, "scope", None), req) == "host"


def _host_ok_for_req(req, allow_public=False) -> bool:
    """这个请求的 Host 是不是可信的。

    req 为 None 时返回 True（保持旧调用点 get_user_role(ip) 的行为不变）。

    allow_public 的作用很关键，分两种场合：

        allow_public=False（默认，用于 is_localhost / is_verified 这两条）
            要求 Host 必须是本机认识的地址，且不能是配置的外网域名。
            这是挡 DNS rebinding 的关键：重绑定后 Host 会是那个外网域名，
            此时来源虽然是回环，也不能当成本机。

        allow_public=True（用于「带有效 token + dev」那条）
            允许 Host 是配置的外网域名。
            因为这时身份已经不靠 IP 或 Host 了 —— 靠的是密码换来的
            设备令牌，而 rebinding 拿不到那个 cookie（HttpOnly + SameSite=Strict）。
            不放开这一条，外网域名访问就永远是 guest，等于白配。
    """
    if req is None:
        # 【20261207】req=None 是不安全的兼容模式，只允许展示用途。
        # 凡是判断「请求者本人有没有权限」的地方，都必须传 req。
        # 传 None 时这里返回 True 只是为了不破坏旧调用点；
        # 真正需要安全的调用点已经全部改成传 req。
        return True
    try:
        host = req.headers.get("host", "")
    except Exception:
        # 【20261207 修】原来是 return True（fail-open），
        # 和 _our_host_ok 的 fail-closed 相反。安全判定不能默认放行。
        return False
    if not host:
        return False
    try:
        from launcher import _host_is_ours, _is_public_host
    except Exception:
        return False
    if not _host_is_ours(host):
        return False
    if not allow_public:
        try:
            if _is_public_host(req):
                return False
        except Exception:
            # 【20261208 修】原来是 pass（等于「不是 public host」，放行）。
            # 和本函数自己的文档「安全判定不能 fail-open」相反。
            return False
    return True


def _mcp_full_token(req) -> bool:
    """检查请求头里是否带 full MCP 钥匙；full 钥匙可以远程操作。"""
    try:
        auth = (req.headers.get("authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        else:
            token = (req.headers.get("x-jm-mcp-key") or "").strip()
        if not token:
            return False
        from . import mcp_panel as _mcp
        key, _ = _mcp._resolve_key({"authorization": "Bearer " + token}, "")
        return bool(key and key.get("perm") == "full")
    except Exception:
        return False


def is_admin_request(req) -> bool:
    """本机、host/admin 角色，或 full MCP 钥匙。"""
    ip = req.client.host if req and getattr(req, "client", None) else ""
    # 【20261207】不能单独靠 is_localhost：DNS rebinding 时它就是 127.0.0.1。
    # 交给 get_user_role 统一判定，那里要求 Host 也过关。
    if get_user_role(ip, getattr(req, "scope", None), req) in ("host", "admin"):
        return True
    return _mcp_full_token(req)


def deny_non_admin(req):
    """访客不能改系统设置、不能读管理日志和配置。"""
    ip = req.client.host if req and getattr(req, "client", None) else ""
    if is_blacklisted(ip):
        return JSONResponse({"ok": False, "msg": "来源 IP 已被封禁", "code": "blacklisted"},
                            status_code=403)
    if is_admin_request(req):
        return None
    return JSONResponse({"ok": False, "msg": "访客没有这个权限，需要管理员或 full MCP 钥匙",
                         "code": "admin_required"}, status_code=403)


def set_user_role(ip: str, role: str):
    """设置用户角色"""
    if role not in ["admin", "guest"]:
        return False
    roles = load_user_roles()
    roles["roles"][ip] = role
    save_user_roles(roles)
    return True

# ===== 操作日志 =====
_SOURCE_NAMES = {
    "transfer": "文件传输", "chat": "聊天", "download": "下载器",
    "server": "远程服务器", "mcp": "MCP", "net": "网络诊断",
    "hw": "硬件监控", "security": "安全与权限", "system": "系统", "legacy": "旧日志",
    "cinema": "影院",
}

_ACTION_CATEGORY = {
    "上传": "file", "下载": "file", "删除": "file", "改路径": "file",
    "下载器取回": "download",
    "登录": "people", "登出": "people", "登录成功": "security",
    "登录失败": "security", "提升管理员": "security", "撤销管理员": "security",
    "提权失败": "security", "加入黑名单": "security", "移除黑名单": "security",
    "自动封禁": "security", "越权拉黑": "security",
    "初始化密码": "security", "改密码": "security", "日志上限": "system",
    "外部访问": "system", "网络设置": "network",
    "MCP 连接": "mcp", "MCP 调用": "mcp", "MCP 申请钥匙": "mcp",
    "MCP 创建钥匙": "mcp", "MCP 钥匙开关": "mcp",
}


def _log_category(action: str) -> str:
    return _ACTION_CATEGORY.get(str(action or ""), "operation")


def load_logs():
    return load_json(LOG_FILE, {"logs": [], "max_logs": 1000})

def save_logs(data):
    save_json(LOG_FILE, data)

def add_log(action, detail, ip="系统", start=None, end=None,
            source="transfer", category=None, role="", name="", status="done"):
    """添加操作日志。start/end 是 Unix 时间戳；瞬时操作两者相同。

    长操作可以在结束时传入开始时间，页面会显示“起始 → 结束”；
    还没有结束时传 end=0，页面显示“起始 → 目前”。

    source 是来源卡片（transfer/chat/download/server/mcp/net/hw/security），
    category 是分类；不传就按 action 自动归类。
    """
    logs_data = load_logs()
    now = time.time()
    try:
        start_ts = float(start) if start else now
    except Exception:
        start_ts = now
    try:
        end_ts = float(end) if end is not None else now
    except Exception:
        end_ts = now
    if end_ts and end_ts < start_ts:
        start_ts, end_ts = end_ts, start_ts
    if not role:
        _ip = str(ip or "")
        role = "system" if _ip == "系统" else ("host" if is_localhost(_ip) else "guest")
    log_entry = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "start": start_ts,
        "end": end_ts,
        "started_at": start_ts,
        "ended_at": end_ts,
        "action": action,
        "detail": detail,
        "ip": ip,
        "source": source,
        "source_name": _SOURCE_NAMES.get(source, source),
        "category": category or _log_category(action),
        "role": role,
        "name": name,
        "status": status,
    }
    logs_data["logs"].insert(0, log_entry)
    try:
        max_logs = int(config.get("log_limit", logs_data.get("max_logs", 1000)) or 1000)
    except Exception:
        max_logs = 1000
    max_logs = max(100, min(100000, max_logs))
    logs_data["max_logs"] = max_logs
    if len(logs_data["logs"]) > max_logs:
        logs_data["logs"] = logs_data["logs"][:max_logs]
    save_logs(logs_data)
    logger.info(f"[日志] {action}: {detail} ({ip})")

config = load_json(CONFIG_FILE, {"port": 2356, "upload_dir": "uploads"})
if "allow_external" not in config:
    config["allow_external"] = True
blacklist = load_json(BLACKLIST_FILE, {"ips": []})


def external_access_allowed() -> bool:
    return bool(config.get("allow_external", True))

def is_blacklisted(ip: str) -> bool:
    """黑名单判定: 兼容原始串与归一化串两种存量格式; 本机回环永不封禁(硬免疫)

    【20261208 新增】同时检查内存里的自动封禁（_auto_blocked）。
    自动封禁不落盘，重启即清；手工黑名单仍然持久。
    """
    if is_localhost(str(ip)):
        return False
    if _auto_blocked(ip):
        return True
    bl = blacklist.get("ips", [])
    return ip in bl or norm_ip(ip) in bl

# ===== 设备IP关联表 =====
# 格式: {device_id: [ip1, ip2, ...]}
# 用于封禁时同时封禁IPv4和IPv6
device_ip_map = {}  # 设备ID -> IP列表
ip_device_map = {}  # IP -> 设备ID

def get_device_id(ip: str) -> str:
    """根据IP获取设备ID（简单版本：用IP前缀）"""
    # IPv4: 用前3段作为设备标识（如192.168.10）
    # IPv6: 用前4段作为设备标识
    if ":" in ip:
        # IPv6
        parts = ip.split(":")[:4]
        return "dev_" + "_".join(parts)
    else:
        # IPv4
        parts = ip.split(".")[:3]
        return "dev_" + "_".join(parts)

def link_ips(ip1: str, ip2: str):
    """关联两个IP地址到同一设备"""
    # 【20260925 安全】映射上限, 防未登录心跳刷大量随机地址造成内存膨胀
    if len(device_ip_map) > 2000 or len(ip_device_map) > 4000:
        return ""
    # 【20260926 审计修复】per-key 上限(IPv6 /64 键低位可变, 防单键无界增长)
    # 【20260925 安全】仅允许 v4↔v6 跨族关联, 阻断伪造同族链接(借刀封禁他人IP)
    if ip1 and ip2 and ((":" in str(ip1)) == (":" in str(ip2))):
        return ""
    dev1 = get_device_id(ip1)
    dev2 = get_device_id(ip2)
    
    # 合并设备ID
    merged_dev = dev1 if dev1 == dev2 else f"{dev1}_{dev2}"
    
    # 更新映射表
    if merged_dev not in device_ip_map:
        device_ip_map[merged_dev] = []
    if len(device_ip_map[merged_dev]) >= 64:
        return merged_dev  # 【20260926 审计修复】per-key 上限
    
    if ip1 not in device_ip_map[merged_dev]:
        device_ip_map[merged_dev].append(ip1)
    if ip2 not in device_ip_map[merged_dev]:
        device_ip_map[merged_dev].append(ip2)
    
    ip_device_map[ip1] = merged_dev
    ip_device_map[ip2] = merged_dev
    
    return merged_dev

def get_all_device_ips(ip: str) -> list:
    """获取同一设备的所有IP地址"""
    dev_id = ip_device_map.get(ip)
    if dev_id:
        return device_ip_map.get(dev_id, [ip])
    return [ip]



PORT = config.get("port", 2356)

upload_dir_cfg = config.get("upload_dir", "uploads")
if Path(upload_dir_cfg).is_absolute():
    UPLOAD_DIR = Path(upload_dir_cfg)
else:
    UPLOAD_DIR = Path(__file__).parent.parent / upload_dir_cfg
# 【20261129 修复】上传目录不可写时不能让整个板块导入失败(否则整个后端起不来)。
# 配置的路径可能指向已拔出的移动盘、别人的共享目录、或者没有权限的位置，
# 这些情况下退回项目内 uploads/ 继续服务，只记一条警告，不影响其他板块。
try:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
except OSError as exc:
    _fallback_upload = Path(__file__).parent.parent / "uploads"
    try:
        _fallback_upload.mkdir(parents=True, exist_ok=True)
        UPLOAD_DIR = _fallback_upload
        logging.getLogger(__name__).warning(
            "[上传目录] %s 无法创建(%s)，已退回 %s", upload_dir_cfg, exc, _fallback_upload)
    except OSError:
        pass  # 两个位置都建不了，保留原值，上传时再报错

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# 验证密码的辅助函数
# ===== 【20261208 新增】密码尝试全局限速 =====
#
# 解决什么问题：
#   原来只按 IP 计数（3 次拉黑）。攻击者换个源地址就重置计数。
#   IPv6 一个 /64 里有 2^64 个地址可以轮换，等于没限速。
#
# 为什么必须用「全局限速」而不是「按 IP 限速」：
#   攻击者的成本上限应该由服务端的总吞吐决定，而不是由他有多少地址决定。
#   全局令牌桶做到这一点：不管换多少个 IP，全服务每秒只允许 0.5 次尝试。
#
# 按 IPv6 /64 归并的原因：
#   一个 /64 是同一条宽带。把 /64 内的地址算作同一个键，
#   才能挡住「在 /64 内轮换地址」这种最常见的绕法。
#
# 状态有上限：
#   _ATTEMPT["by_key"] 最多 2048 个键，超了淘汰最旧的。
#   _AUTO_BLOCK 最多 512 个。这样攻击者无法用随机地址把内存撑爆。
#
# 自动封禁只在内存里，不写 blacklist.json：
#   写文件是同步 I/O，会卡事件循环，而且文件会无限增长。
#   手工黑名单仍然落盘（那是用户主动操作的）。
_ATTEMPT_LOCK = threading.Lock()
_ATTEMPT = {"tokens": 3.0, "ts": time.monotonic(), "by_key": {}}
_ATTEMPT_RATE = 0.5        # 全局每秒 0.5 次 = 每 2 秒允许 1 次
_ATTEMPT_BURST = 3.0      # 允许连续 3 次（正常用户手滑够用）
_ATTEMPT_MAX_KEYS = 2048
_AUTO_BLOCK = {}          # ip -> 解封时间戳（只放内存，重启即清）
_AUTO_MAX = 512


def _attempt_key(ip: str) -> str:
    """尝试计数的键。IPv6 归到 /64，IPv4 用原地址。

    为什么 IPv6 要归 /64：
    一个 /64 是同一条宽带，攻击者在这个范围内换地址是免费的。
    按 /64 计数才能挡住这种绕法。
    """
    s = norm_ip(ip)
    try:
        a = ipaddress.ip_address(s)
    except ValueError:
        return s or "?"
    if a.version == 6:
        try:
            return str(ipaddress.ip_network("%s/64" % a, strict=False))
        except ValueError:
            return s
    return s


def _attempt_reserve(ip: str) -> float:
    """先扣一个全局令牌，返回需要等待的秒数（0 = 立刻可试）。

    宁可让攻击者排队等，也不要直接拒绝 —— 因为直接拒绝会让
    合法用户在同一次攻击中也被挡在门外（他们分不清）。
    """
    now = time.monotonic()
    with _ATTEMPT_LOCK:
        st = _ATTEMPT
        st["tokens"] = min(_ATTEMPT_BURST,
                           st["tokens"] + (now - st["ts"]) * _ATTEMPT_RATE)
        st["ts"] = now
        rec = st["by_key"].get(_attempt_key(ip))
        wait = max(0.0, rec[1] - now) if rec else 0.0
        st["tokens"] -= 1.0
        if st["tokens"] < 0:
            wait = max(wait, -st["tokens"] / _ATTEMPT_RATE)
        return wait


def _attempt_result(ip: str, ok: bool):
    """记录一次尝试的结果。成功则清掉该键的退避，失败则退避。

    【20261208 调】退避曲线原来是指数 2^n（1,2,4,8,16,32,60），
    实测第 4 次就要等 8 秒、第 7 次 60 秒 —— 正常用户手滑几次
    就会被罚到一分钟，体验太差。

    现在改成线性：3,6,9,12... 最多 30 秒。
    真正的主力防线是全局令牌桶（每秒 0.5 次），
    这一层只是给单条宽带加一道「别一直试」的提示。
    """
    now = time.monotonic()
    k = _attempt_key(ip)
    with _ATTEMPT_LOCK:
        if ok:
            _ATTEMPT["by_key"].pop(k, None)
            return
        prev = _ATTEMPT["by_key"].get(k)
        n = (prev[0] if prev else 0) + 1
        backoff = min(30.0, 3.0 * n)
        _ATTEMPT["by_key"][k] = (n, now + backoff, now)
        if len(_ATTEMPT["by_key"]) > _ATTEMPT_MAX_KEYS:
            order = sorted(_ATTEMPT["by_key"].items(), key=lambda kv: kv[1][2])
            for kk, _ in order[: _ATTEMPT_MAX_KEYS // 4]:
                _ATTEMPT["by_key"].pop(kk, None)


def _auto_blocked(ip: str) -> bool:
    """这个 IP 是否在自动封禁期内。"""
    now = time.time()
    with _ATTEMPT_LOCK:
        until = _AUTO_BLOCK.get(norm_ip(ip))
        if until and until > now:
            return True
        _AUTO_BLOCK.pop(norm_ip(ip), None)
        return False


def _auto_block(ip: str):
    """自动封禁一小时（只放内存）。"""
    now = time.time()
    with _ATTEMPT_LOCK:
        if len(_AUTO_BLOCK) >= _AUTO_MAX:
            dead = [k for k, t in _AUTO_BLOCK.items() if t <= now]
            for k in dead[: _AUTO_MAX // 4]:
                _AUTO_BLOCK.pop(k, None)
        _AUTO_BLOCK[norm_ip(ip)] = now + 3600


def clear_auto_block(ip: str) -> bool:
    """解除某个 IP 的内存临时封禁（服主在封禁名单里移除时用）。"""
    k = norm_ip(ip)
    with _ATTEMPT_LOCK:
        return _AUTO_BLOCK.pop(k, None) is not None


def get_auto_blocked_list() -> list:
    """当前仍生效的内存临时封禁；一并展示给服主，不能再让手机端自己知道被封而桌面看不到。"""
    now = time.time()
    out = []
    with _ATTEMPT_LOCK:
        for k, until in list(_AUTO_BLOCK.items()):
            if until and until > now:
                out.append({"ip": k, "until": until,
                            "remaining": max(0, int(until - now))})
            else:
                _AUTO_BLOCK.pop(k, None)
    out.sort(key=lambda x: x["ip"])
    return out


def blacklist_payload() -> dict:
    """封禁名单统一返回：ips=持久黑名单，auto_ips=临时自动封禁。"""
    return {"ips": list(blacklist.get("ips", [])),
            "auto_ips": get_auto_blocked_list()}


def _persistent_blacklist_has(ip: str) -> bool:
    bl = blacklist.get("ips", [])
    nk = norm_ip(ip)
    return ip in bl or any(norm_ip(str(x)) == nk for x in bl)


def _valid_ip_text(ip: str) -> bool:
    """手工/自动加入黑名单前确认是合法 IP（去 zone、IPv4-mapped 归一化后仍须是 IP）。"""
    s = str(ip or "").strip()
    if not s:
        return False
    try:
        ipaddress.ip_address(norm_ip(s))
        return True
    except ValueError:
        return False


def _conn_is_staff(c) -> bool:
    """WebSocket 连接是否服主/管理员（只有他们需要收到完整封禁名单）。"""
    try:
        ip = str(c.get("ip") or "")
        if is_localhost(ip):
            return True
        dev = str(c.get("dev") or "")
        if dev and session_password.admin_until(dev) > time.time():
            return True
    except Exception:
        pass
    return False


async def _broadcast_blacklist_update():
    """封禁名单更新：服主/管理员收完整 ips+auto_ips，普通访客只收“有更新”信号。

    旧实现用 manager.send 把完整名单广播给所有连接，会把被临时封禁的 IP 和剩余时间
    泄露给其他访客。这里逐连接按角色发送最小必要内容。
    """
    try:
        full = {"type": "blacklist_update", **blacklist_payload()}
        minimal = {"type": "blacklist_update"}
        for c in list(manager.conns):
            try:
                await c["ws"].send_json(full if _conn_is_staff(c) else minimal)
            except Exception:
                pass
    except Exception as e:
        logger.warning("[系统异常捕获] 封禁广播失败: %s", e)


async def _notify_auto_block(ip: str):
    """自动封禁发生在 to_thread 工作线程里，广播和踢线必须回到事件循环执行。"""
    try:
        await _broadcast_blacklist_update()
        key = norm_ip(ip)
        for c in list(manager.conns):
            if norm_ip(c.get("ip")) == key:
                try:
                    # 事件循环里调用，异步关闭即可，不阻塞“已临时封禁”响应
                    asyncio.create_task(c["ws"].close(code=1008))
                except Exception:
                    pass
    except Exception as e:
        logger.warning("[系统异常捕获] 封禁广播失败: %s", e)


async def verify_password_async(password: str, ip: str = "") -> tuple:
    """带全局限速的密码校验。所有 HTTP/WS 入口都应该用这个。

    流程：限速 → 校验 → 记账
    等待超过 10 秒就直接拒绝（说明攻击正在进行，让攻击者等没意义）。
    """
    if _auto_blocked(ip):
        return False, "尝试过于频繁，请稍后再试"
    wait = _attempt_reserve(ip)
    if wait > 10:
        return False, "尝试过于频繁，请稍后再试"
    if wait > 0:
        await asyncio.sleep(wait)
    # PBKDF2 是 CPU 密集操作，丢到线程池，别卡住事件循环
    ok, err = await asyncio.to_thread(verify_password, password, ip)
    _attempt_result(ip, ok)
    if not ok and _auto_blocked(ip):
        # 刚触发第 3 次失败自动封禁：在主事件循环里广播给服主并踢掉该 IP 的 WS
        await _notify_auto_block(ip)
    return ok, err


def verify_password(password: str, ip: str = "") -> tuple:
    """验证密码，返回 (success, error_msg)"""
    # 【主权保护】本地回环地址物理免疫，绝对不准拉黑
    if is_localhost(ip):
        # localhost 只验证密码，不计入失败次数，不拉黑
        success, error = session_password.verify(password, ip)
        return success, error
    
    success, error = session_password.verify(password, ip)
    if success:
        return True, None

    # 检查失败次数，3 次自动封禁（非 localhost 用户）
    #
    # 【20261208 改】不再写 blacklist.json，改成内存自动封禁。
    #
    # 原来这里会：
    #   1. 把 IP 追加到 blacklist["ips"] 并整文件重写 —— 同步 I/O，卡事件循环
    #   2. 文件只增不减 —— 攻击者用随机地址就能让它无限增长
    #   3. 按 IP 计数，换地址就重置
    #
    # 现在：
    #   - 自动封禁只放内存（_AUTO_BLOCK），重启即清
    #   - 手工黑名单仍然落盘（那是用户主动操作的，需要持久）
    #   - 真正的限速由 verify_password_async 的全局限速负责
    #   - 这里的 3 次封禁只是给单条宽带加一道快速止损
    if session_password.get_failed_count(ip) >= 3:
        _auto_block(ip)
        # 不要把同出口 IP 的已登录设备一起踢掉：攻击者故意输错三次
        # 就能把同 NAT 下所有人的 token 清空。自动封禁只拦新请求。
        session_password.reset_failed(ip)
        add_log("自动封禁", "IP %s 因连续3次密码错误被临时封禁1小时" % ip, "系统", source="security")
        # 广播和踢线由 verify_password_async 在事件循环里调用 _notify_auto_block 完成；
        # 这里是线程池工作线程，没有当前事件循环，不能直接 asyncio.create_task。
        return False, "密码错误次数过多，已临时封禁"

    return False, error

# IP 检测函数
def get_local_ips():
    ips = {"v4": [], "v6": []}
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None):
            ip = info[4][0]
            if info[0] == socket.AF_INET and ip not in ips["v4"]:
                ips["v4"].append(ip)
            elif info[0] == socket.AF_INET6:
                ip = info[4][0].split("%")[0]
                if ip.startswith(("fe80", "fc", "fd")) or ip == "::1" or ip.startswith("::ffff:"):
                    continue
                if ip not in ips["v6"]:
                    ips["v6"].append(ip)
    except Exception as e: logger.warning(f"[系统异常捕获] IP检测失败: {e}")
    return ips


# 虚拟网卡名字里常见的关键词，这些网卡上的地址不能给手机用
_VIRTUAL_IF_HINTS = (
    "vethernet", "wsl", "hyper-v", "vmware", "virtualbox", "docker",
    "tap", "tailscale", "zerotier", "radmin", "npcap", "loopback", "bluetooth",
)


def _usable_lan_v4(ip):
    """这个 IPv4 地址能不能给同一局域网的设备用。"""
    if not ip or ":" in ip:
        return False
    try:
        import ipaddress
        addr = ipaddress.ip_address(ip)
    except Exception:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    # 运营商级 NAT 段和测速保留段，都不是真实局域网地址
    if addr in ipaddress.ip_network("100.64.0.0/10") or addr in ipaddress.ip_network("198.18.0.0/15"):
        return False
    return addr.is_private


def _preferred_lan_v4():
    """默认路由走哪块网卡，就取它的源地址当首选局域网地址。

    这个办法不用猜网卡名字，能绕开 WSL、Hyper-V 这些虚拟网卡。
    拿不到默认路由时才退回按网卡名和网段打分。
    """
    # 第一步：问系统默认路由的源地址
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("223.5.5.5", 53))
            ip = sock.getsockname()[0]
        finally:
            sock.close()
        if _usable_lan_v4(ip):
            return ip
    except Exception:
        pass

    # 第二步：排除虚拟网卡后按网段打分
    scored = []
    try:
        import psutil
        for name, addrs in psutil.net_if_addrs().items():
            low = (name or "").lower()
            if any(hint in low for hint in _VIRTUAL_IF_HINTS):
                continue
            for item in addrs:
                if item.family != socket.AF_INET or not item.address:
                    continue
                ip = item.address
                if not _usable_lan_v4(ip):
                    continue
                if ip.startswith("192.168."):
                    score = 100
                elif ip.startswith("10."):
                    score = 90
                elif ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31:
                    score = 80
                else:
                    score = 60
                scored.append((score, ip))
    except Exception:
        pass
    if scored:
        scored.sort(reverse=True)
        return scored[0][1]

    # 第三步：什么都不成立就用原来的第一个地址
    ips = get_local_ips().get("v4") or []
    for ip in ips:
        if _usable_lan_v4(ip):
            return ip
    return ""


def _tcp_probe(host, port=53, timeout=3):
    """单次 TCP 握手探测, 返回 {ok, ms, target}"""
    try:
        fam = socket.AF_INET6 if ":" in host else socket.AF_INET
        t0 = time.perf_counter()
        s = socket.socket(fam, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect((host, port))
        ms = int((time.perf_counter() - t0) * 1000)
        s.close()
        return {"ok": True, "ms": ms, "target": f"{host}:{port}"}
    except Exception:
        return {"ok": False, "ms": None, "target": f"{host}:{port}"}

def check_ipv4_internet():
    return _tcp_probe("223.5.5.5")["ok"]

def check_ipv6_internet():
    return _tcp_probe("2400:3200::1")["ok"]

# WebSocket 连接管理器
class ConnManager:
    def __init__(self):
        self.conns = []
        self.msgs = []
    def add(self, ws, ip, dev="", ua="", kind="chat"):
        # 【20261211】记录设备标识和 UA：在线列表要显示"谁在用电脑"，
        # 提权也要按 dev 定位到具体设备，不能只看 IP。
        self.conns.append({
            "ws": ws, "ip": ip, "latency": 0,
            "dev": str(dev or ""), "ua": str(ua or "")[:200],
            "at": time.time(), "kind": kind,
        })
    def remove(self, ws):
        self.conns = [c for c in self.conns if c["ws"] != ws]
    def update_latency(self, ws, latency):
        for c in self.conns:
            if c["ws"] == ws:
                c["latency"] = latency
    async def send(self, msg):
        self.msgs.append(msg)
        # === 物理截断 - 阻断内存无限增殖 ===
        self.msgs = self.msgs[-100:]  # 限制最多100条消息
        for c in self.conns:
            try: await c["ws"].send_json(msg)
            except Exception as e: logger.warning(f"[系统异常捕获] WebSocket发送失败: {e}")
    
    async def broadcast(self, msg):
        """广播消息到所有连接（与send相同逻辑）"""
        self.msgs.append(msg)
        self.msgs = self.msgs[-100:]  # 限制最多100条消息
        for c in self.conns:
            try: await c["ws"].send_json(msg)
            except Exception as e: logger.warning(f"[系统异常捕获] WebSocket广播失败: {e}")
    
    def users(self):
        return [{"ip": c["ip"], "latency": c["latency"],
                 "dev": c.get("dev") or "", "ua": c.get("ua") or "",
                 "since": c.get("at") or 0, "kind": c.get("kind") or "chat"}
                for c in self.conns]

manager = ConnManager()


def _ws_dev(ws):
    """从 WebSocket 握手的 cookie 里取设备标识。"""
    try:
        return str(ws.cookies.get("jm_dev", "") or "")
    except Exception:
        return ""


def _ws_ua(ws):
    """从 WebSocket 握手头里取 User-Agent（最多 200 字）。"""
    try:
        return str(ws.headers.get("user-agent", "") or "")[:200]
    except Exception:
        return ""


def _role_for_ws(ws, ip) -> str:
    """聊天消息里的身份：服主 / 管理员 / 访客。"""
    if is_localhost(str(ip or "")):
        return "host"
    try:
        dev = _ws_dev(ws)
        if dev and session_password.admin_until(dev) > time.time():
            return "admin"
    except Exception:
        pass
    return "guest"


def _dev_uid(dev: str) -> str:
    """对外展示的设备编号：dev 的哈希，不能反推原值。"""
    if not dev:
        return ""
    return hashlib.sha256(str(dev).encode("utf-8")).hexdigest()[:16]


# 【20261211】越权拉黑：永久写入 blacklist.json，只能手动解封
_ABUSE_LOCK = threading.Lock()
_ABUSE = {}
_ABUSE_WINDOW = 600.0
_ABUSE_GAP = 30.0
_ABUSE_LIMIT = 3


def _blacklist_ip_permanent(ip, reason=""):
    """把 IP（含同设备关联 IP）永久写入黑名单，并踢掉现有会话。"""
    try:
        # 【20261212 修】只封发起请求的那个 IP，不关联设备表里的其他 IP，
        # 避免把同一 NAT 下的无辜设备一起封掉。
        targets = set()
        _raw_ip = str(ip or "").strip()
        if _raw_ip and (not is_localhost(_raw_ip)) and _valid_ip_text(_raw_ip):
            targets.add(_raw_ip)
        added = []
        for x in targets:
            if not _persistent_blacklist_has(x):
                blacklist.setdefault("ips", []).append(x)
                added.append(x)
            clear_auto_block(x)
        if added:
            save_json(BLACKLIST_FILE, blacklist)
        for x in targets:
            session_password.revoke_ip(x)
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(_broadcast_blacklist_update())
                revoked = {norm_ip(x) for x in targets}
                for c in list(manager.conns):
                    if norm_ip(c.get("ip")) in revoked:
                        try:
                            asyncio.create_task(c["ws"].close(code=1008))
                        except Exception:
                            pass
        except Exception:
            pass
        add_log("越权拉黑", "%s %s" % (",".join(added) or ip, reason), "系统", source="security")
        return True
    except Exception:
        return False


def note_abuse(ip, dev, path):
    """记录一次越权访问；达到阈值就永久拉黑。返回是否触发拉黑。"""
    ip = str(ip or "")
    if not ip or is_localhost(ip):
        return False
    now = time.time()
    key = ("dev:" + _dev_uid(dev)) if dev else ("ip:" + norm_ip(ip))
    with _ABUSE_LOCK:
        arr = [t for t in _ABUSE.get(key, []) if now - t <= _ABUSE_WINDOW]
        if arr and now - arr[-1] < _ABUSE_GAP:
            return False
        arr.append(now)
        if len(_ABUSE) > 512:
            for k in list(_ABUSE.keys())[:64]:
                vals = _ABUSE.get(k)
                if not vals or now - vals[-1] > _ABUSE_WINDOW:
                    _ABUSE.pop(k, None)
        _ABUSE[key] = arr
        if len(arr) < _ABUSE_LIMIT:
            return False
    _blacklist_ip_permanent(ip, str(path)[:80])
    return True


def _find_dev_by_uid(uid: str) -> str:
    """按对外展示的 uid 找回真实 dev。"""
    uid = str(uid or "")
    if not uid:
        return ""
    for c in manager.conns:
        d = c.get("dev") or ""
        if d and hmac.compare_digest(_dev_uid(d), uid):
            return d
    # 设备登录了但还没开聊天 WebSocket 时，manager.conns 里没有它；
    # 从有效 token 里再找一次，避免服主在在线列表里提权时 404。
    return session_password.find_dev_by_uid(uid)


def _panel_header_ok(req) -> bool:
    """危险操作的确认头，挡跨站表单和简单 CSRF。"""
    try:
        return (req.headers.get("x-jm-panel") or "").strip() == "1"
    except Exception:
        return False


# 创建路由器
transfer_app = APIRouter()

# ===== 公开 API（无需密码）=====

# 密码状态检查
@transfer_app.get("/password_status")
async def password_status(req: Request = None):
    """Check if password is set + 本请求是否已被信任(本机/已验证/有效令牌)"""
    verified = False
    ip = req.client.host if req and req.client else ""
    if is_localhost(ip) or session_password.is_verified(ip):
        verified = True
    else:
        tok = ""
        dev = ""
        try:
            tok = req.cookies.get("jm_token", "") if req else ""
            dev = req.cookies.get("jm_dev", "") if req else ""
        except Exception:
            tok = ""
            dev = ""
        # 【20261208 修】删掉了这里的 mark_verified(ip)。
        #
        # 这是 _auth_ok 里已经删掉的那个副作用，这里漏了。
        # 后果：任意一个持有 token 的设备请求一次 /transfer/password_status，
        # 就把它的出口 IP 写进 30 分钟白名单；
        # 同一出口 IP（CGNAT / 公司 NAT / 共享公网 IP）的其他设备
        # 不带任何 cookie 也会被判房主。
        #
        # 令牌本身就是身份证明，不需要再给 IP 发通行证。
        if tok and session_password.check_token(tok, ip, dev):
            verified = True
    role = get_user_role(ip, getattr(req, "scope", None), req)
    return {"password_set": session_password.is_set(), "verified": verified,
            "role": role, "boot_id": BOOT_ID}

# Debug: 检查 WebSocket 连接状态
@transfer_app.get("/admin/ws_status")
async def ws_status(req: Request):
    """Check WebSocket connection status (localhost only)"""
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "Localhost only"}, status_code=403)
    return {"manager_conns": len(manager.conns), "ips": [c["ip"] for c in manager.conns]}

# 通知所有客户端即将重启
@transfer_app.post("/admin/notify_restart")
async def notify_restart(req: Request):
    """Notify all clients that server is about to restart (localhost only)"""
    # Check host
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "Localhost only"}, status_code=403)
    
    # Broadcast restart notification to all WebSocket clients
    await manager.send({"type": "server_restart", "msg": "Server is restarting..."})
    
    return {"ok": True, "msg": "Restart notification sent"}

# 服务器启动广播（通知非服主用户重新验证密码）
@transfer_app.post("/admin/broadcast_lock")
async def broadcast_lock(req: Request):
    """Broadcast password_required to all non-localhost clients"""
    # Check host
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "Localhost only"}, status_code=403)
    
    # Broadcast to all WebSocket clients
    # 前端会根据 isLocalhost 判断是否需要锁定
    await manager.send({"type": "password_required", "msg": "Server started, password required"})
    
    return {"ok": True, "msg": "Broadcast sent"}

# Initialize password - localhost only
@transfer_app.post("/admin/init_password")
async def init_password(password: str = Form(...), req: Request = None):
    """初始化密码（仅本地环回地址可调用，且仅在密码未设置时有效）"""
    ip = req.client.host if req and req.client else ""
    
    # 检查是否为本地环回地址
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限服主本机操作"}, status_code=403)
    if not _panel_header_ok(req):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)

    # 检查密码是否已设置
    if session_password.is_set():
        return JSONResponse({"ok": False, "msg": "密码已设置，无法重复初始化"}, status_code=400)
    
    # 验证密码格式
    #
    # 【20261208 改】最小长度从 4 提到 8。
    #
    # 为什么：4 位纯数字只有 1 万种组合。
    # 原来只有「按 IP 三次拉黑」，换地址就能绕过；
    # 现在加了全局限速（0.5 次/秒），4 位密码大约几小时就能爆完。
    # 8 位把空间提到 10^8 量级，配合限速实际上不可行。
    #
    # 另外拒绝一批最常见的弱口令，避免用户设成 12345678。
    if len(password) < 8:
        return JSONResponse({"ok": False, "msg": "密码长度至少8位"}, status_code=400)
    _weak = _WEAK_PASSWORDS
    if password.lower() in _weak:
        return JSONResponse({"ok": False, "msg": "这个密码太常见，请换一个"}, status_code=400)
    
    # 设置密码
    session_password.set_password(password)
    add_log("初始化密码", "会话密码已设置", ip, source="security")
    
    return {"ok": True, "msg": "密码初始化成功"}

@transfer_app.get("/net")
async def net_info(req: Request = None):
    denied = _deny_untrusted(req)
    if denied:
        return denied
    # 【20261212 修】网络诊断只给服主/管理员，访客只保留聊天/文件传输/P2P。
    try:
        _role = get_user_role(req.client.host if req and getattr(req, "client", None) else "",
                              getattr(req, "scope", None), req)
    except Exception:
        _role = "guest"
    if _role not in ("host", "admin"):
        return JSONResponse({"ok": False, "msg": "访客没有这个权限", "code": "forbidden"},
                            status_code=403)
    ips = get_local_ips()
    subnets = []
    try:
        import socket as _sock
        import psutil
        import ipaddress
        for _name, _addrs in psutil.net_if_addrs().items():
            for _a in _addrs:
                if _a.family == _sock.AF_INET and _a.address and _a.netmask:
                    try:
                        _netw = ipaddress.ip_network(f"{_a.address}/{_a.netmask}", strict=False)
                        if _netw.is_loopback or _netw.is_link_local:
                            continue
                        subnets.append(str(_netw))
                    except Exception:
                        pass
    except Exception:
        pass
    now2 = time.time()
    do_lat = now2 - _net_lat_cache["ts"] > 10
    do_conn = now2 - _conn_cache["ts"] > 10
    if do_lat or do_conn:
        jobs = []
        if do_lat:
            jobs.append(asyncio.to_thread(_probe_latency_sync))
        if do_conn:
            jobs.append(asyncio.to_thread(_tcp_probe, "223.5.5.5", 53, 1.5))
            jobs.append(asyncio.to_thread(_tcp_probe, "2400:3200::1", 53, 1.5))
        results = await asyncio.gather(*jobs, return_exceptions=True)
        idx = 0
        if do_lat:
            r = results[idx]; idx += 1
            if isinstance(r, Exception):
                _net_lat_cache.update({"ts": now2, "ms": None, "target": "223.5.5.5"})
            else:
                _net_lat_cache.update({"ts": now2, "ms": r[0], "target": r[1]})
        if do_conn:
            r4 = results[idx]; idx += 1
            r6 = results[idx]
            if not isinstance(r4, Exception):
                _conn_cache["v4"] = r4
            if not isinstance(r6, Exception):
                _conn_cache["v6"] = r6
            _conn_cache["ts"] = now2
    if now2 - _net_env_cache["ts"] > 60:
        try:
            env = await asyncio.to_thread(_collect_net_env_sync)
        except Exception:
            env = {"gw": [], "dns": [], "v6best": ""}
        _net_env_cache.update({"ts": now2, "gw": env["gw"], "dns": env["dns"], "v6best": env["v6best"]})
    return {
        "v4": ips["v4"], 
        "v4_preferred": _preferred_lan_v4(),
        "v6": ips["v6"], 
        "v4_subnets": subnets,
        "port": PORT,
        "v4_online": _conn_cache["v4"]["ok"],
        "v6_online": _conn_cache["v6"]["ok"],
        "v4_test": _conn_cache["v4"],
        "v6_test": _conn_cache["v6"],
        "latency_ms": _net_lat_cache["ms"],
        "latency_target": _net_lat_cache["target"],
        "gateways": _net_env_cache["gw"],
        "dns": _net_env_cache["dns"],
        "v6_best": _net_env_cache["v6best"],
        "proxy": _get_proxy_info()
    }

@transfer_app.get("/disk")
async def disk_info(req: Request = None):
    denied = _deny_untrusted(req)
    if denied:
        return denied
    total, used, free = shutil.disk_usage(UPLOAD_DIR)
    return {"max": total, "used": used, "free": free}

# ===== 公网出口 IP（https 多源, 60s 缓存, 失败 fail-open）=====
_wan_cache = {"ts": 0.0, "ip": "", "isp": "", "country": ""}
_WAN_CACHE_TTL = 60
_net_lat_cache = {"ts": 0.0, "ms": None, "target": ""}
_net_env_cache = {"ts": 0.0, "gw": [], "dns": [], "v6best": ""}
_conn_cache = {"ts": 0.0,
               "v4": {"ok": False, "ms": None, "target": "223.5.5.5:53"},
               "v6": {"ok": False, "ms": None, "target": "2400:3200::1:53"}}

def _collect_net_env_sync():
    """默认网关、DNS 与首选全局 IPv6（60s 缓存）"""
    script = ("$o=[ordered]@{};"
              "$o.gw=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Select-Object -ExpandProperty NextHop -Unique);"
              "$o.dns=@(Get-DnsClientServerAddress -ErrorAction SilentlyContinue | ForEach-Object { $_.ServerAddresses } | Where-Object { $_ -and $_ -notlike 'fec0:*' } | Select-Object -Unique);"
              "$o.v6best=(Get-NetIPAddress -AddressFamily IPv6 -ErrorAction SilentlyContinue | Where-Object { $_.AddressState -eq 'Preferred' -and $_.IPAddress -notlike 'fe80*' -and $_.IPAddress -ne '::1' -and $_.IPAddress -notlike 'fc*' -and $_.IPAddress -notlike 'fd*' } | Sort-Object SkipAsSource | Select-Object -First 1 -ExpandProperty IPAddress);"
              "$o | ConvertTo-Json -Compress -Depth 3")
    raw = _ps_json(script, timeout=15)
    o = raw[0] if raw else {}
    return {"gw": o.get("gw") or [], "dns": o.get("dns") or [], "v6best": o.get("v6best") or ""}

def _get_proxy_info():
    info = {"enabled": False, "server": "", "pac": ""}
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        try:
            v, _ = winreg.QueryValueEx(k, "ProxyEnable")
            info["enabled"] = bool(v)
        except Exception:
            pass
        try:
            v, _ = winreg.QueryValueEx(k, "ProxyServer")
            info["server"] = str(v or "")
        except Exception:
            pass
        try:
            v, _ = winreg.QueryValueEx(k, "AutoConfigURL")
            info["pac"] = str(v or "")
        except Exception:
            pass
        winreg.CloseKey(k)
    except Exception:
        pass
    return info

def _probe_latency_sync():
    """单次 TCP 握手测外网延迟（10s 缓存, 返回 (ms, 目标), 逐主机 1s 超时）"""
    import socket as _sock
    for host in ("223.5.5.5", "119.29.29.29"):
        try:
            t0 = time.perf_counter()
            s = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
            s.settimeout(1.0)
            s.connect((host, 53))
            ms = int((time.perf_counter() - t0) * 1000)
            s.close()
            return ms, host
        except Exception:
            continue
    return None, "223.5.5.5"

def _fetch_wan_sync():
    import urllib.request
    def parse_ifconfig(d):
        return {"ip": d.get("ip", ""), "isp": d.get("asn_org", ""), "country": d.get("country", "")}
    def parse_ipify(d):
        return {"ip": d.get("ip", ""), "isp": "", "country": ""}
    def parse_ipapi(d):
        if isinstance(d, dict) and d.get("status") == "success":
            return {"ip": d.get("query", ""), "isp": d.get("isp", ""), "country": d.get("country", "")}
        return None
    sources = (
        ("https://v4.ifconfig.co/json", parse_ifconfig),
        ("https://api.ipify.org?format=json", parse_ipify),
        ("http://ip-api.com/json/?fields=status,query,isp,country", parse_ipapi),
    )
    for url, parser in sources:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "JMNetToolbox/1.0"})
            with urllib.request.urlopen(req, timeout=4) as r:
                d = json.loads(r.read().decode("utf-8", "ignore"))
            out = parser(d)
            if out and out.get("ip"):
                if not out.get("isp"):
                    out["isp"] = out.get("country", "")
                return out
        except Exception as e:
            logger.info(f"[公网出口] {url} 失败: {e}")
            continue
    return None

@transfer_app.get("/wan")
async def wan_info(req: Request = None):
    denied = deny_non_admin(req)
    if denied:
        return denied
    now = time.time()
    if _wan_cache["ip"] and (now - _wan_cache["ts"] < _WAN_CACHE_TTL):
        return {"ip": _wan_cache["ip"], "isp": _wan_cache["isp"], "country": _wan_cache["country"]}
    try:
        d = await asyncio.to_thread(_fetch_wan_sync)
    except Exception as e:
        logger.warning(f"[公网出口] 查询失败: {e}")
        d = None
    if d:
        _wan_cache.update({"ts": now, "ip": d["ip"], "isp": d["isp"], "country": d["country"]})
        return d
    return {"ip": _wan_cache.get("ip", ""), "isp": _wan_cache.get("isp", ""), "country": _wan_cache.get("country", "")}

# ===== 电脑硬件信息（网卡为重点, 带命名伪造交叉校验; 结果缓存 5 分钟）=====
_hw_cache = {"ts": 0.0, "data": None}
_HW_CACHE_TTL = 300

_PCI_VENDORS = {
    "8086": "Intel", "10ec": "Realtek", "14e4": "Broadcom", "1969": "Qualcomm/Atheros",
    "168c": "Qualcomm/Atheros", "10de": "NVIDIA", "1002": "AMD", "1022": "AMD",
    "1d6a": "Aquantia/Marvell", "1b21": "ASMedia", "14c3": "MediaTek", "15b8": "SMSC",
}
_USB_VENDORS = {
    "0bda": "Realtek", "0b95": "ASIX", "0955": "NVIDIA", "0e8d": "MediaTek",
    "148f": "Ralink/MediaTek", "04e8": "Samsung",
}
_VENDOR_KEYWORDS = {
    "Intel": ["intel"], "Realtek": ["realtek"], "Broadcom": ["broadcom"],
    "Qualcomm/Atheros": ["qualcomm", "atheros", "qca", "killer"],
    "NVIDIA": ["nvidia", "geforce"], "AMD": ["amd", "radeon", "advanced micro"],
    "MediaTek": ["mediatek", "ralink"], "ASIX": ["asix"],
    "Aquantia/Marvell": ["aquantia", "marvell"], "ASMedia": ["asmedia"], "SMSC": ["smsc"],
}
_VIRTUAL_HINTS = (
    "virtual", "vmware", "virtualbox", "hyper-v", "vethernet", "tap-", "tap adapter", "wintun",
    "openvpn", "radmin", "tailscale", "zerotier", "npcap", "loopback", "bluetooth",
    "wi-fi direct", "vpn", "wan miniport", "teredo", "isatap", "tunnel",
    "oray", "gameviewer", "idriver", "sunlogin", "kaspersky", "wireguard",
)
_OEM_PLACEHOLDERS = (
    "to be filled by o.e.m.", "default string", "oem", "system product name",
    "system manufacturer", "not specified", "not available", "none", "unknown", "invalid",
)

def _run_ps(cmd: str, timeout: int = 15) -> str:
    """执行 PowerShell 并强制按 UTF-8 解码输出"""
    if os.name != "nt":
        return ""
    try:
        full = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + cmd
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", full],
                           capture_output=True, timeout=timeout)
        return r.stdout.decode("utf-8", errors="ignore").strip()
    except Exception as e:
        logger.warning(f"[硬件] PowerShell 执行失败: {e}")
        return ""

def _ps_json(cmd: str, timeout: int = 15):
    txt = _run_ps(cmd, timeout)
    if not txt:
        return []
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, list) else [obj]
    except Exception:
        return []

def _norm_mac(mac: str) -> str:
    return (mac or "").replace("-", ":").replace(".", ":").upper().strip()

def _placeholder(text: str) -> bool:
    t = (text or "").strip().lower()
    return (not t) or any(x in t for x in _OEM_PLACEHOLDERS)

def _mac_note(mac: str) -> str:
    """MAC 合法性/可疑性检查, 返回说明(空串=正常)"""
    m = _norm_mac(mac)
    parts = m.split(":")
    if not (len(parts) == 6 and all(len(p) == 2 and all(c in "0123456789ABCDEF" for c in p) for p in parts)):
        return "MAC 格式异常"
    if m == "00:00:00:00:00:00":
        return "全零 MAC"
    first = int(parts[0], 16)
    if first & 1:
        return "组播位异常(伪造特征)"
    if first & 2:
        return "本地管理位已置位(虚拟网卡或软件改址常见)"
    return ""

def _pnp_vendor(pnp: str) -> tuple:
    """从 PNPDeviceID 解析 (总线, 厂商名)"""
    p = (pnp or "").upper()
    if p.startswith("PCI\\VEN_"):
        return "PCI", _PCI_VENDORS.get(p[8:12].lower(), "")
    if p.startswith("USB\\VID_"):
        return "USB", _USB_VENDORS.get(p[8:12].lower(), "")
    return "", ""

def _collect_hardware() -> dict:
    data = {"os": {}, "cpu": {}, "mem": {}, "board": {}, "bios": {}, "gpu": [],
            "disks": [], "nics": [], "flags": []}
    stats, addrs = {}, {}
    try:
        import psutil
        vm = psutil.virtual_memory()
        data["mem"] = {"total": vm.total, "used": vm.used, "percent": vm.percent}
        data["cpu"]["usage"] = psutil.cpu_percent(interval=None)
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
    except Exception as e:
        logger.warning(f"[硬件] psutil 读取失败: {e}")

    script = (
        "$o=[ordered]@{};"
        "$o.os=Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber,OSArchitecture;"
        "$o.cpu=Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed;"
        "$o.sticks=Get-CimInstance Win32_PhysicalMemory | Select-Object DeviceLocator,Capacity,Speed,Manufacturer,PartNumber;"
        "$o.board=Get-CimInstance Win32_BaseBoard | Select-Object Manufacturer,Product,SerialNumber;"
        "$o.bios=Get-CimInstance Win32_BIOS | Select-Object Manufacturer,SMBIOSBIOSVersion;"
        "$o.gpu=Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,PnpDeviceID;"
        "$o.disks=Get-CimInstance Win32_DiskDrive | Select-Object Model,Size,InterfaceType,SerialNumber;"
        "$o.nics=Get-CimInstance Win32_NetworkAdapter -Filter \"PhysicalAdapter=True\" | Select-Object Name,NetConnectionID,InterfaceDescription,MACAddress,PnpDeviceID,Speed,NetEnabled;"
        "$o | ConvertTo-Json -Depth 4 -Compress"
    )
    raw = _ps_json(script, timeout=25)
    o = raw[0] if raw else {}
    if not o:
        data["flags"].append("系统信息读取失败(WMI/CIM 无返回)")

    def one(v):
        return v[0] if isinstance(v, list) and v else (v if isinstance(v, dict) else {})

    def many(v):
        # 【20261129 修复】PowerShell 的 ConvertTo-Json 在只有一条记录时输出对象而不是数组，
        # 直接 for 循环会拿到字符串/字典的键，或者 .get 报 'str' object has no attribute 'get'，
        # 整个硬件页抛 500。这里统一成列表：数组原样过滤，单条字典包成一条，其他当空。
        if isinstance(v, list):
            return [x for x in v if isinstance(x, dict)]
        if isinstance(v, dict):
            return [v]
        return []

    osinfo, cpu = one(o.get("os")), one(o.get("cpu"))
    board, bios = one(o.get("board")), one(o.get("bios"))
    data["os"] = {"caption": osinfo.get("Caption", ""), "version": osinfo.get("Version", ""),
                  "build": str(osinfo.get("BuildNumber", "")), "arch": osinfo.get("OSArchitecture", "")}
    data["cpu"].update({"name": (cpu.get("Name") or "").strip(),
                        "mhz": cpu.get("MaxClockSpeed"),
                        "cores": cpu.get("NumberOfCores") or data["cpu"].get("cores"),
                        "threads": cpu.get("NumberOfLogicalProcessors") or data["cpu"].get("threads")})
    sticks = []
    for s in many(o.get("sticks")):
        sticks.append({"loc": s.get("DeviceLocator", ""), "size": s.get("Capacity", 0),
                       "speed": s.get("Speed", 0), "mfr": s.get("Manufacturer", ""),
                       "pn": (s.get("PartNumber") or "").strip()})
    data["mem"]["sticks"] = sticks
    data["board"] = {"mfr": board.get("Manufacturer", ""), "product": board.get("Product", ""),
                     "serial": board.get("SerialNumber", ""),
                     "serial_ok": not _placeholder(board.get("SerialNumber", ""))}
    data["bios"] = {"mfr": bios.get("Manufacturer", ""), "version": bios.get("SMBIOSBIOSVersion", "")}
    for g in many(o.get("gpu")):
        gname = g.get("Name", "")
        gpnp = (g.get("PnpDeviceID") or "").upper()
        ghint = any(h in gname.lower() for h in _VIRTUAL_HINTS)
        if gpnp.startswith("ROOT\\"):
            gvirt, gnote = True, "ROOT 虚拟显示设备"
        elif gpnp.startswith("USB\\"):
            gvirt, gnote = False, "USB 接口显示适配器"
        elif gpnp.startswith("PCI\\"):
            gvirt, gnote = ghint, ("名称含虚拟显示关键词" if ghint else "")
        else:
            gvirt, gnote = ghint, ("名称含虚拟显示关键词" if ghint else "")
        data["gpu"].append({"name": gname, "driver": g.get("DriverVersion", ""),
                            "virtual": gvirt, "note": gnote})
    for dsk in many(o.get("disks")):
        data["disks"].append({"model": dsk.get("Model", ""), "size": dsk.get("Size", 0),
                              "bus": dsk.get("InterfaceType", ""),
                              "serial": (dsk.get("SerialNumber") or "").strip()})

    seen_macs = {}
    for n in many(o.get("nics")):
        name = (n.get("Name") or "").strip()
        conn = (n.get("NetConnectionID") or "").strip()
        desc = (n.get("InterfaceDescription") or "").strip()
        mac = _norm_mac(n.get("MACAddress"))
        pnp = n.get("PnpDeviceID") or ""
        text = (name + " " + desc + " " + conn).lower()
        flags = []
        hints = [h for h in _VIRTUAL_HINTS if h in text]
        if hints:
            flags.append("虚拟/隧道特征: " + ", ".join(hints[:3]))
        bus, vendor = _pnp_vendor(pnp)
        if vendor:
            kws = _VENDOR_KEYWORDS.get(vendor, [])
            if kws and not any(k in text for k in kws):
                flags.append(f"名称与厂商ID不符: ID 显示 {vendor}, 名称无对应字样")
        elif bus in ("PCI", "USB"):
            flags.append(f"厂商ID未收录({bus}), 未交叉验证")
        elif pnp.upper().startswith("ROOT\\"):
            flags.append("ROOT 虚拟设备(非物理插槽)")
        note = _mac_note(mac)
        if note:
            flags.append(note)
        if mac and mac != "00:00:00:00:00:00":
            if mac in seen_macs:
                flags.append("MAC 与 " + seen_macs[mac] + " 重复")
            else:
                seen_macs[mac] = name or conn
        key = conn if conn in stats else (name if name in stats else None)
        if key:
            st = stats[key]
            up, speed = st.isup, (st.speed * 1000000 if st.speed else (n.get("Speed") or 0))
        else:
            up, speed = bool(n.get("NetEnabled")), (n.get("Speed") or 0)
        ips = []
        for a in (addrs.get(key) or []):
            try:
                if a.family.name in ("AF_INET", "AF_INET6"):
                    ips.append(a.address.split("%")[0])
            except Exception:
                pass
        data["nics"].append({"name": name, "conn": conn, "desc": desc, "mac": mac,
                             "pnp": pnp, "vendor": vendor, "speed": speed, "up": up,
                             "ips": ips[:4], "flags": flags})

    if not data["board"]["serial_ok"]:
        data["flags"].append("主板序列号是 OEM 占位符/空值(白牌板、虚拟机或已被篡改的常见特征)")
    if not data["board"].get("mfr"):
        data["flags"].append("主板厂商字段为空")
    return data

@transfer_app.get("/hardware")
async def hardware_info(req: Request = None):
    denied = deny_non_admin(req)
    if denied:
        return denied
    now = time.time()
    if _hw_cache["data"] and (now - _hw_cache["ts"] < _HW_CACHE_TTL):
        return _hw_cache["data"]
    data = await asyncio.to_thread(_collect_hardware)
    _hw_cache["data"] = data
    _hw_cache["ts"] = now
    return data

@transfer_app.get("/online")
async def online(req: Request = None):
    denied = _deny_untrusted(req)
    if denied:
        return denied
    users = get_online_users_list()
    return {"count": len(users), "u": users}

@transfer_app.get("/myrole")
async def my_role(req: Request):
    """获取当前用户的角色（必须带 req，否则永远判访客）。"""
    ip = req.client.host if req and req.client else "unknown"
    role = get_user_role(ip, getattr(req, "scope", None), req)
    dev = ""
    try:
        dev = req.cookies.get("jm_dev", "") or ""
    except Exception:
        pass
    until = session_password.admin_until(dev) if role == "admin" else 0
    return {"ip": ip, "role": role, "admin_until": until, "uid": _dev_uid(dev)}

@transfer_app.post("/admin/grant")
async def grant_admin(req: Request):
    """服主把某台设备提升为限时管理员。

    【20261211】只有本机服主 + 访问密码确认才能调用。
    目标按 uid（dev 的哈希）定位，不做设备预登记。
    """
    client_ip = req.client.host if req and req.client else ""
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "只有服主能提升管理员"}, status_code=403)
    if not _panel_header_ok(req):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)
    try:
        data = await req.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求格式不对"}, status_code=400)
    uid = str(data.get("uid") or "")
    pwd = str(data.get("password") or "")
    try:
        minutes = int(data.get("minutes") or 60)
    except Exception:
        minutes = 60
    minutes = max(1, min(minutes, 240))
    dev = _find_dev_by_uid(uid)
    if not dev:
        return JSONResponse({"ok": False, "msg": "找不到这台设备，请刷新在线列表"}, status_code=404)
    if not session_password.is_set():
        return JSONResponse({"ok": False, "msg": "密码尚未设置"}, status_code=400)
    ok, err = await verify_password_async(pwd, client_ip)
    if not ok:
        add_log("提权失败", f"目标 {uid} · 密码错误", client_ip, source="security")
        return JSONResponse({"ok": False, "msg": "密码错误"}, status_code=403)
    ok2, err2 = session_password.grant_admin(dev, minutes)
    if not ok2:
        return JSONResponse({"ok": False, "msg": err2}, status_code=400)
    until = session_password.admin_until(dev)
    add_log("提升管理员", f"{uid} · {minutes} 分钟", client_ip, source="security", role="host")
    await manager.send({"type": "role_update", "uid": uid, "role": "admin"})
    return {"ok": True, "uid": uid, "minutes": minutes, "until": until}


@transfer_app.post("/admin/revoke")
async def revoke_admin(req: Request):
    """服主撤销限时管理员。"""
    client_ip = req.client.host if req and req.client else ""
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "只有服主能撤销管理员"}, status_code=403)
    if not _panel_header_ok(req):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)
    try:
        data = await req.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求格式不对"}, status_code=400)
    uid = str(data.get("uid") or "")
    dev = _find_dev_by_uid(uid)
    if not dev:
        return JSONResponse({"ok": False, "msg": "找不到这台设备，请刷新在线列表"}, status_code=404)
    n = session_password.revoke_admin(dev)
    add_log("撤销管理员", uid, client_ip, source="security", role="host")
    await manager.send({"type": "role_update", "uid": uid, "role": "guest"})
    return {"ok": True, "n": n}

@transfer_app.post("/heartbeat")
async def heartbeat(req: Request, latency: int = Form(0), ipv4: str = Form(""), ipv6: str = Form("")):
    """页面访客心跳（接收IPv4+IPv6用于关联）"""
    ip = req.client.host if req and req.client else "unknown"

    # 【20260925 安全】声明地址净化: 仅接受合法私网/回环/链路本地, 阻止伪造公网地址与映射膨胀
    import ipaddress as _ipm
    def _declared_ok(x: str) -> str:
        try:
            a = _ipm.ip_address((x or "").strip())
        except ValueError:
            return ""
        if a.is_unspecified or a.is_multicast or a.is_reserved or a.is_loopback:
            return ""
        # 【20260926 审计修复】100.64/10(CGNAT)=运营商级, 显式放行
        try:
            if a.version == 4 and a in _ipm.ip_network("100.64.0.0/10"):
                return norm_ip(str(a))
        except Exception:
            pass
        if a.is_private or a.is_link_local:
            return norm_ip(str(a))  # 【审计修复】归一化返回, 避免双身份键
        return ""
    ipv4 = _declared_ok(ipv4)
    ipv6 = _declared_ok(ipv6)

    # 【20260926 审计修复】心跳轻量限速(每IP 1.5s), 防高频刷映射
    try:
        _nowt = time.time()
        _hb = globals().setdefault("_hb_last", {})
        if _nowt - _hb.get(ip, 0) < 1.5:
            return {"ok": True, "throttled": True}
        _hb[ip] = _nowt
        if len(_hb) > 2000:
            for _k in list(_hb.keys())[:1000]:
                del _hb[_k]
    except Exception:
        pass
    
    # 关联IPv4和IPv6到同一设备
    if ipv4 and ipv6:
        link_ips(ipv4, ipv6)
    elif ipv4:
        link_ips(ip, ipv4)
    elif ipv6:
        link_ips(ip, ipv6)
    
    # 检查黑名单（检查该设备的所有IP）
    all_ips = get_all_device_ips(ip)
    for check_ip in all_ips:
        if is_blacklisted(check_ip):
            return {"ok": False, "msg": "已被封禁", "blacklisted": True, "all_ips": all_ips}
    
    visitor_tracker.ping(ip, latency)
    return {"ok": True}

# ===== 文件预览（2026-12-18）=====
# 只读预览：不记“下载”日志、不落盘、不解压压缩包。媒体走 Range；视频雪碧图只缓存在内存。
_PREVIEW_TEXT_LIMIT = 256 * 1024
_PREVIEW_ARCHIVE_MAX_ENTRIES = 4000
_PREVIEW_ARCHIVE_MAX_DEPTH = 64
_PREVIEW_TAR_MAX_BYTES = 512 * 1024 * 1024
_PREVIEW_TAR_MAX_UNCOMPRESSED = 16 * 1024 * 1024 * 1024
_PREVIEW_TAR_MAX_DECOMPRESSED = 256 * 1024 * 1024
_PREVIEW_TAR_READ_SECONDS = 5.0
_PREVIEW_ZIP_MAX_ENTRIES_HARD = 50000
_PREVIEW_STORY_MAX = 64
_PREVIEW_STORY_CACHE = OrderedDict()
_PREVIEW_STORY_LOCK = threading.Lock()
_PREVIEW_STORY_SEM = threading.Semaphore(1)
_PREVIEW_ARCHIVE_SEM = threading.Semaphore(2)
_PREVIEW_ARCHIVE_TAR_SUFFIX = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz", ".tbz2", ".tar.xz", ".txz")
_PREVIEW_ARCHIVE_UNSUPPORTED = (".7z", ".rar")
_PREVIEW_MIME_MAP = {
    "mp4": "video/mp4", "m4v": "video/mp4", "webm": "video/webm", "mov": "video/quicktime",
    "avi": "video/x-msvideo", "mkv": "video/x-matroska", "3gp": "video/3gpp",
    "mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg", "flac": "audio/flac",
    "aac": "audio/aac", "m4a": "audio/mp4", "wma": "audio/x-ms-wma",
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
    "bmp": "image/bmp", "webp": "image/webp", "svg": "image/svg+xml", "ico": "image/x-icon",
    "pdf": "application/pdf",
}


class _PreviewBusy(Exception):
    """预览并发闸门繁忙：快速失败，不占满线程池。"""


class _PreviewReadLimit(Exception):
    """压缩 tar 流式读取超过解压字节上限或时间上限。"""

    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


def _upload_file_for_preview(fid):
    """把 fid 收敛到上传目录内的真实文件，返回 (Path, 原始显示文件名)。"""
    try:
        fid_safe = os.path.basename(str(fid).replace("\\", "/"))
        if not fid_safe:
            return None, ""
        root = UPLOAD_DIR.resolve()
        p = (UPLOAD_DIR / fid_safe).resolve()
        if root not in p.parents or not p.is_file():
            return None, ""
        name = fid_safe.split("_", 1)[-1] if "_" in fid_safe else fid_safe
        return p, name
    except Exception:
        return None, ""


def _preview_media_type(name):
    """只对白名单预览类型返回真实 MIME；未知扩展名（如 html/xhtml）一律 octet-stream，避免同源内联执行。"""
    low = str(name or "").lower()
    ext = low.rsplit(".", 1)[-1] if "." in low else ""
    return _PREVIEW_MIME_MAP.get(ext, "application/octet-stream")


def _parse_range_header(header, size):
    """解析单个 bytes Range；返回 None=无 Range，'invalid'=无效，(start,end)=有效。"""
    if not header:
        return None
    h = str(header).strip()
    if not h.lower().startswith("bytes="):
        return "invalid"
    spec = h[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return "invalid"
    a, b = spec.split("-", 1)
    try:
        if a == "":
            if b == "":
                return "invalid"
            n = int(b)
            if n <= 0 or size <= 0:
                return "invalid"
            start = max(0, size - n)
            end = size - 1
        else:
            start = int(a)
            end = int(b) if b != "" else size - 1
    except (TypeError, ValueError):
        return "invalid"
    if size <= 0 or start < 0 or start >= size or end < start:
        return "invalid"
    return start, min(end, size - 1)


def _iter_file_range(path, start, length):
    with open(path, "rb") as f:
        if start:
            f.seek(start)
        left = int(length)
        while left > 0:
            chunk = f.read(65536 if left > 65536 else left)
            if not chunk:
                break
            left -= len(chunk)
            yield chunk


def _ffmpeg_path():
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    try:
        return shutil.which("ffmpeg") or ""
    except Exception:
        return ""


def _video_duration(ffmpeg, path):
    try:
        p = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=8, creationflags=0x08000000,
        )
        text = p.stderr.decode("utf-8", "ignore")
    except Exception:
        return 0.0
    if "Video:" not in text:
        return 0.0
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not m:
        return 0.0
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    if dur <= 0 or dur > 7 * 24 * 3600:
        return 0.0
    return dur


def _story_fallback(ffmpeg, path, times):
    """xstack 失败时的慢路径：逐帧 ffmpeg + Pillow 拼图。"""
    try:
        from PIL import Image
    except Exception:
        return b""
    w, h, n = 192, 108, 10
    sheet = Image.new("RGB", (w * 5, h * 2), (0, 0, 0))
    any_ok = False
    deadline = time.monotonic() + 12.0
    for idx, t in enumerate(times[:n]):
        if time.monotonic() > deadline:
            break
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
            "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1",
            "-q:v", "6", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ]
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=4, creationflags=0x08000000)
            if r.stdout:
                im = Image.open(io.BytesIO(r.stdout)).convert("RGB").resize((w, h))
                sheet.paste(im, ((idx % 5) * w, (idx // 5) * h))
                any_ok = True
        except Exception:
            continue
    if not any_ok:
        return b""
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=78)
    return out.getvalue()


def _storyboard_bytes(path):
    """按 10%~100% 共 10 个进度截帧，单次 ffmpeg（10 个 -ss 输入 + xstack）压成 960×216 雪碧图。"""
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _PREVIEW_STORY_LOCK:
        hit = _PREVIEW_STORY_CACHE.get(key)
        if hit is not None:
            _PREVIEW_STORY_CACHE.move_to_end(key)
            return hit
    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError("ffmpeg 不可用")
    # 非阻塞抢闸门：忙就立刻返回 429，不让大量悬停请求把默认线程池占满
    if not _PREVIEW_STORY_SEM.acquire(blocking=False):
        raise _PreviewBusy("正在生成其他视频的进度画面，请稍后再试")
    try:
        with _PREVIEW_STORY_LOCK:
            hit = _PREVIEW_STORY_CACHE.get(key)
            if hit is not None:
                _PREVIEW_STORY_CACHE.move_to_end(key)
                return hit
        dur = _video_duration(ffmpeg, path)
        if dur <= 0:
            raise RuntimeError("无法读取视频时长")
        n, w, h = 10, 192, 108
        last = max(0.0, dur - 0.12) if dur > 0.2 else 0.0
        times = [max(0.0, min(last, dur * (i / 10.0))) for i in range(1, n + 1)]
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"]
        for t in times:
            cmd += ["-ss", f"{t:.3f}", "-i", str(path)]
        fc = []
        for i in range(n):
            fc.append(
                f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1[v{i}]"
            )
        layout = "|".join(f"{(i % 5) * w}_{(i // 5) * h}" for i in range(n))
        fc.append("".join(f"[v{i}]" for i in range(n)) + f"xstack=inputs={n}:layout={layout}[out]")
        cmd += ["-filter_complex", ";".join(fc), "-map", "[out]",
                "-frames:v", "1", "-q:v", "6", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"]
        data = b""
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=20, creationflags=0x08000000)
            if r.returncode == 0 and r.stdout[:2] == b"\xff\xd8":
                data = r.stdout
        except Exception:
            data = b""
        if not data:
            data = _story_fallback(ffmpeg, path, times)
        if not data:
            raise RuntimeError("视频抽帧失败")
        with _PREVIEW_STORY_LOCK:
            _PREVIEW_STORY_CACHE[key] = data
            _PREVIEW_STORY_CACHE.move_to_end(key)
            while len(_PREVIEW_STORY_CACHE) > _PREVIEW_STORY_MAX:
                _PREVIEW_STORY_CACHE.popitem(last=False)
        return data
    finally:
        _PREVIEW_STORY_SEM.release()


def _clean_archive_parts(raw):
    """把压缩包内路径拆成安全的虚拟目录分量；去掉盘符/绝对路径，.. 不逃出根。"""
    s = str(raw or "").replace("\\", "/").lstrip("/")
    if len(s) >= 2 and s[1] == ":":
        s = s[2:]
    parts = []
    for part in s.split("/"):
        p = "".join(ch for ch in part.strip() if ord(ch) >= 32)
        if not p or p == ".":
            continue
        if p == "..":
            if parts:
                parts.pop()
            continue
        parts.append(p)
        if len(parts) >= _PREVIEW_ARCHIVE_MAX_DEPTH:
            break
    return parts


def _tree_new(name, is_dir):
    return {"name": name, "type": "dir" if is_dir else "file", "size": 0, "files": 0, "children": {}}


def _tree_add(root, parts, size, is_dir):
    if not parts:
        return
    cur = root
    limit = len(parts) if is_dir else len(parts) - 1
    for idx in range(limit):
        name = parts[idx]
        child = cur["children"].get(name)
        if child is None:
            child = _tree_new(name, True)
            cur["children"][name] = child
        elif child.get("type") != "dir":
            child["type"] = "dir"
            child["children"] = {}
            child["size"] = 0
            child["files"] = 0
        cur = child
    if not is_dir:
        name = parts[-1]
        node = cur["children"].get(name)
        if node is None or node.get("type") != "file":
            node = _tree_new(name, False)
            cur["children"][name] = node
        try:
            node["size"] = max(int(node.get("size") or 0), max(0, int(size or 0)))
        except Exception:
            pass


def _tree_finalize(node):
    if node.get("type") == "file":
        node["files"] = 1
        node["children"] = []
        return 1, int(node.get("size") or 0)
    children = []
    total_files = 0
    total_size = 0
    src = node.get("children") or {}
    for name in sorted(src.keys(), key=lambda s: (s.lower(), s)):
        ch = src[name]
        f, s = _tree_finalize(ch)
        children.append(ch)
        total_files += f
        total_size += s
    node["children"] = children
    node["files"] = total_files
    node["size"] = total_size
    return total_files, total_size


def _tree_count_dirs(node):
    if node.get("type") != "dir":
        return 0
    n = 0
    for ch in node.get("children") or []:
        if ch.get("type") == "dir":
            n += 1 + _tree_count_dirs(ch)
    return n


def _zip_entry_count_hint(path):
    """不解析整个中央目录，先从 EOCD（及 ZIP64 EOCD）读总条目数。返回 int 或 None。"""
    try:
        size = path.stat().st_size
        if size < 22:
            return 0
        with open(path, "rb") as f:
            tail_len = min(size, 66000)
            f.seek(size - tail_len)
            tail = f.read(tail_len)
        idx = tail.rfind(b"PK\x05\x06")
        if idx < 0 or idx + 22 > len(tail):
            return None
        total16 = struct.unpack_from("<H", tail, idx + 10)[0]
        if total16 != 0xFFFF:
            return int(total16)
        loc = idx - 20
        if loc >= 0 and tail[loc:loc + 4] == b"PK\x06\x07":
            off = struct.unpack_from("<Q", tail, loc + 8)[0]
            with open(path, "rb") as f:
                f.seek(off)
                z = f.read(56)
            if len(z) >= 56 and z[:4] == b"PK\x06\x06":
                return int(struct.unpack_from("<Q", z, 32)[0])
    except Exception:
        return None
    return None


class _LimitedPreviewReader(io.RawIOBase):
    """给压缩 tar 流加硬上限：解压读取超过字节数或时间就立刻抛错，不依赖 tarfile 内部 skip。"""

    def __init__(self, f, limit, deadline):
        self._f = f
        self._left = int(limit)
        self._deadline = deadline
        self._eof = False

    def readable(self):
        return True

    def read(self, n=-1):
        if time.monotonic() > self._deadline:
            raise _PreviewReadLimit("timeout", "压缩包目录读取超时，请下载后查看")
        if self._eof:
            return b""
        if n is None or n < 0:
            n = 65536
        if self._left <= 0:
            raise _PreviewReadLimit("too_large", "压缩包解压内容超过 256 MB，暂不预览目录")
        data = self._f.read(min(n, self._left))
        if not data:
            self._eof = True
            return b""
        self._left -= len(data)
        if self._left <= 0:
            extra = self._f.read(1)
            if extra:
                raise _PreviewReadLimit("too_large", "压缩包解压内容超过 256 MB，暂不预览目录")
            self._eof = True
        return data

    def close(self):
        try:
            self._f.close()
        except Exception:
            pass
        try:
            super().close()
        except Exception:
            pass


def _archive_error(code, msg):
    return {"ok": False, "code": code, "msg": msg}


def _zip_aes_meta(info):
    extra = info.extra or b""
    i = 0
    while i + 4 <= len(extra):
        try:
            hid, sz = struct.unpack_from("<HH", extra, i)
        except Exception:
            return None
        i += 4
        data = extra[i:i + sz]
        i += sz
        if hid == 0x9901 and len(data) >= 7:
            try:
                ver, vendor, strength, method = struct.unpack_from("<H2sBH", data, 0)
            except Exception:
                return None
            return {"ver": ver, "vendor": vendor, "strength": strength, "method": method}
    return None


def _zip_password_candidates(password):
    vals = []
    try:
        vals.append(password.encode("utf-8"))
    except Exception:
        pass
    try:
        b = password.encode("gbk")
        if b not in vals:
            vals.append(b)
    except Exception:
        pass
    return vals


def _verify_zip_aes(path, info, password):
    """WinZip AES：校验本地头后的 salt + 2 字节明文密码校验值（PBKDF2-HMAC-SHA1, 1000 轮）。"""
    meta = _zip_aes_meta(info)
    if not meta or meta.get("vendor") != b"AE":
        return False
    keylen = {1: 16, 2: 24, 3: 32}.get(meta.get("strength"))
    if not keylen:
        return False
    salt_len = keylen // 2
    try:
        with open(path, "rb") as f:
            f.seek(info.header_offset)
            lh = f.read(30)
            if len(lh) < 30:
                return False
            sig, _ver, _flags, _method, _mt, _md, _crc, _csize, _usize, fnlen, exlen = struct.unpack("<IHHHHHIIIHH", lh)
            if sig != 0x04034B50:
                return False
            f.seek(info.header_offset + 30 + fnlen + exlen)
            head = f.read(salt_len + 2)
    except Exception:
        return False
    if len(head) < salt_len + 2:
        return False
    salt = head[:salt_len]
    stored = head[salt_len:salt_len + 2]
    for pw in _zip_password_candidates(password):
        try:
            derived = hashlib.pbkdf2_hmac("sha1", pw, salt, 1000, 2 * keylen + 2)
        except Exception:
            continue
        if hmac.compare_digest(derived[-2:], stored):
            return True
    return False


def _verify_zipcrypto(zf, info, password):
    """返回 True=密码对，False=密码错，None=该条目的压缩算法本身不受支持。"""
    for pw in _zip_password_candidates(password):
        try:
            with zf.open(info, pwd=pw) as fh:
                # 小文件读完整并让 zipfile 校验 CRC，避免 ZipCrypto 仅 1 字节 check 的 1/256 误放行
                if int(getattr(info, "file_size", 0) or 0) <= 2 * 1024 * 1024:
                    while fh.read(65536):
                        pass
                else:
                    fh.read(1)
            return True
        except NotImplementedError:
            return None
        except Exception:
            continue
    return False


def _zip_display_name(info):
    """未设 UTF-8 标志(0x800)的旧 ZIP 按 cp437 解出的文件名，尝试还原 GBK/UTF-8 中文。"""
    name = str(info.filename or "")
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except Exception:
        return name
    if not any(b >= 0x80 for b in raw):
        return name
    for enc in ("utf-8", "gbk"):
        try:
            dec = raw.decode(enc)
            if dec:
                return dec
        except Exception:
            continue
    return name


def _archive_tree_sync(path, filename, password=""):
    low = filename.lower()
    if low.endswith(_PREVIEW_ARCHIVE_UNSUPPORTED):
        return _archive_error("unsupported_archive", "当前仅支持 ZIP / TAR 系列压缩包预览，7z、RAR 请下载后查看")
    if low.endswith(".zip"):
        _hint = _zip_entry_count_hint(path)
        if _hint is not None and _hint > _PREVIEW_ZIP_MAX_ENTRIES_HARD:
            return _archive_error("too_many_entries", "压缩包条目超过 50000 项，暂不预览目录")
        try:
            zf = zipfile.ZipFile(path)
        except Exception:
            return _archive_error("bad_archive", "压缩包损坏或格式无法识别")
        try:
            infos = zf.infolist()
        except Exception:
            try:
                zf.close()
            except Exception:
                pass
            return _archive_error("bad_archive", "压缩包目录读取失败")
        with zf:
            total = len(infos)
            truncated = total > _PREVIEW_ARCHIVE_MAX_ENTRIES
            # 加密判断必须在截断前对全部条目做：否则第 4000 条之后的加密条目会被漏掉
            enc_infos = [zi for zi in infos if (zi.flag_bits & 0x1)]
            if truncated:
                infos = infos[:_PREVIEW_ARCHIVE_MAX_ENTRIES]
            encrypted = bool(enc_infos)
            if encrypted:
                if not password:
                    # 有密码时连目录/统计也不返回，必须先输入密码
                    return {"ok": True, "kind": "archive", "format": "zip", "encrypted": True,
                            "needs_password": True, "name": filename,
                            "msg": "此压缩包有密码，请输入密码后预览目录"}
                first = next((zi for zi in enc_infos if not zi.is_dir()), enc_infos[0])
                if first.compress_type == 99:
                    ok = _verify_zip_aes(path, first, password)
                    why = "密码错误，或该 ZIP 使用了不支持的 AES 加密参数"
                else:
                    ok = _verify_zipcrypto(zf, first, password)
                    why = "密码错误，无法查看压缩包目录"
                    if ok is None:
                        return _archive_error("unsupported_archive", "该 ZIP 的加密压缩算法暂不支持预览，请下载后查看")
                if not ok:
                    return _archive_error("bad_password", why)
            root = _tree_new(filename, True)
            for zi in infos:
                disp_name = _zip_display_name(zi)
                parts = _clean_archive_parts(disp_name)
                if not parts:
                    continue
                is_dir = bool(zi.is_dir()) or disp_name.endswith(("/", "\\"))
                _tree_add(root, parts, 0 if is_dir else int(getattr(zi, "file_size", 0) or 0), is_dir)
        files, total_size = _tree_finalize(root)
        dirs = _tree_count_dirs(root)
        return {"ok": True, "kind": "archive", "format": "zip", "encrypted": encrypted,
                "needs_password": False, "root": root,
                "stats": {"files": files, "dirs": dirs, "size": total_size},
                "truncated": truncated, "entry_limit": _PREVIEW_ARCHIVE_MAX_ENTRIES, "name": filename}
    if low.endswith(_PREVIEW_ARCHIVE_TAR_SUFFIX):
        compressed = low.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tbz", ".tbz2", ".tar.xz", ".txz"))
        if compressed:
            try:
                if path.stat().st_size > _PREVIEW_TAR_MAX_BYTES:
                    return _archive_error("too_large", "压缩包超过 512 MB，暂不预览目录")
            except Exception:
                pass
        root = _tree_new(filename, True)
        count = 0
        truncated = False
        total_declared = 0
        reader = None
        try:
            if compressed:
                if low.endswith((".tar.gz", ".tgz")):
                    raw = gzip.open(path, "rb")
                elif low.endswith((".tar.bz2", ".tbz", ".tbz2")):
                    raw = bz2.open(path, "rb")
                else:
                    raw = lzma.open(path, "rb")
                reader = _LimitedPreviewReader(raw, _PREVIEW_TAR_MAX_DECOMPRESSED,
                                               time.monotonic() + _PREVIEW_TAR_READ_SECONDS)
                tf = tarfile.open(fileobj=reader, mode="r|")
            else:
                tf = tarfile.open(path, mode="r:*")
            with tf:
                for m in tf:
                    if count >= _PREVIEW_ARCHIVE_MAX_ENTRIES:
                        truncated = True
                        break
                    count += 1
                    try:
                        total_declared += max(0, int(m.size or 0))
                    except Exception:
                        pass
                    if compressed and total_declared > _PREVIEW_TAR_MAX_UNCOMPRESSED:
                        return _archive_error("too_large", "压缩包解压后超过 16 GB，暂不预览目录")
                    parts = _clean_archive_parts(m.name)
                    if not parts:
                        continue
                    is_dir = bool(m.isdir())
                    _tree_add(root, parts, 0 if is_dir else int(m.size or 0), is_dir)
        except _PreviewReadLimit as exc:
            return _archive_error(exc.code, exc.msg)
        except Exception:
            return _archive_error("bad_archive", "压缩包损坏或格式无法识别")
        finally:
            if reader is not None:
                try:
                    reader.close()
                except Exception:
                    pass
        files, total_size = _tree_finalize(root)
        dirs = _tree_count_dirs(root)
        fmt = "tar.gz" if (low.endswith(".tgz") or low.endswith(".tar.gz")) else (
            "tar.bz2" if (low.endswith(".tbz") or low.endswith(".tbz2") or low.endswith(".tar.bz2")) else (
                "tar.xz" if (low.endswith(".txz") or low.endswith(".tar.xz")) else "tar"))
        return {"ok": True, "kind": "archive", "format": fmt, "encrypted": False,
                "needs_password": False, "root": root,
                "stats": {"files": files, "dirs": dirs, "size": total_size},
                "truncated": truncated, "entry_limit": _PREVIEW_ARCHIVE_MAX_ENTRIES, "name": filename}
    return _archive_error("unsupported_archive", "当前仅支持 ZIP / TAR 系列压缩包预览，7z、RAR 请下载后查看")


@transfer_app.api_route("/preview/media/{fid}", methods=["GET", "HEAD"])
async def preview_media(fid: str, req: Request = None):
    denied = _deny_untrusted(req)
    if denied:
        return denied
    p, name = _upload_file_for_preview(fid)
    if not p:
        return JSONResponse({"ok": False, "msg": "文件不存在"}, status_code=404)
    try:
        size = p.stat().st_size
    except OSError:
        return JSONResponse({"ok": False, "msg": "文件不存在"}, status_code=404)
    mime = _preview_media_type(name)
    ext = str(name or "").lower().rsplit(".", 1)[-1] if "." in str(name or "") else ""
    inline_ok = ext in _PREVIEW_MIME_MAP
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
        # 资源若被直接导航打开（例如 SVG/PDF），沙箱 + 禁止外部资源，防止同源脚本执行
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        "Content-Disposition": ("inline; filename*=UTF-8''" if inline_ok else "attachment; filename*=UTF-8''") + quote(name, safe=""),
    }
    is_head = bool(req is not None and req.method.upper() == "HEAD")
    rng = _parse_range_header(req.headers.get("range") if req is not None else "", size)
    if rng == "invalid":
        return Response(status_code=416, headers={
            "Content-Range": f"bytes */{size}",
            "Accept-Ranges": "bytes",
        })
    if rng is None:
        if size <= 0:
            return Response(content=b"", media_type=mime, headers=headers)
        headers["Content-Length"] = str(size)
        if is_head:
            return Response(content=b"", media_type=mime, headers=headers)
        return StreamingResponse(_iter_file_range(p, 0, size), media_type=mime, headers=headers)
    start, end = rng
    length = end - start + 1
    headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(length)
    if is_head:
        return Response(status_code=206, media_type=mime, headers=headers)
    return StreamingResponse(_iter_file_range(p, start, length), status_code=206, media_type=mime, headers=headers)


def _text_common_score(s):
    """粗评分：常见汉字/ASCII/中文标点加分，假名/韩文/扩展区生僻字等扣分。"""
    good = 0
    bad = 0
    for ch in str(s or "")[:4096]:
        o = ord(ch)
        if ch in "\r\n\t" or 32 <= o < 127:
            good += 1
        elif 0x4E00 <= o <= 0x9FFF:
            good += 2
        elif 0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFFEF:
            good += 1
        elif o < 32 or o == 0xFFFD:
            bad += 3
        else:
            bad += 2
    return good - bad


def _decode_preview_text(raw, truncated):
    """返回 (text, encoding)。支持 UTF-8/UTF-16 BOM、中文截断尾字节、GB18030 与 Big5 区分。"""
    final = not truncated
    suffix = "(truncated)" if truncated else ""

    def _dec(enc):
        try:
            d = codecs.getincrementaldecoder(enc)("strict")
            return d.decode(raw, final=final)
        except Exception:
            return None

    if raw.startswith(codecs.BOM_UTF8):
        t = _dec("utf-8-sig")
        if t is not None:
            return t, "utf-8-sig" + suffix
    if raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        t = _dec("utf-16")
        if t is not None:
            return t, "utf-16" + suffix
    if b"\x00" in raw[:8192]:
        return None, None
    t = _dec("utf-8-sig")
    if t is not None:
        return t, "utf-8" + suffix
    # 无 BOM 且不是 UTF-8：GB18030 几乎能解码任意双字节序列，不能“先成功就停”，
    # 两种都试，按常见字符分布选更可信的；平手默认 GB18030。
    g = _dec("gb18030")
    b = _dec("big5")
    if g is not None and b is not None:
        if _text_common_score(b) > _text_common_score(g) + 2:
            return b, "big5" + suffix
        return g, "gb18030" + suffix
    if g is not None:
        return g, "gb18030" + suffix
    if b is not None:
        return b, "big5" + suffix
    return raw.decode("utf-8", "replace"), "utf-8(replace)"


@transfer_app.get("/preview/text/{fid}")
async def preview_text(fid: str, req: Request = None):
    denied = _deny_untrusted(req)
    if denied:
        return denied
    p, name = _upload_file_for_preview(fid)
    if not p:
        return JSONResponse({"ok": False, "msg": "文件不存在"}, status_code=404)

    def _read():
        try:
            size = p.stat().st_size
            with open(p, "rb") as f:
                raw = f.read(_PREVIEW_TEXT_LIMIT + 1)
        except OSError:
            return {"ok": False, "code": "not_found", "msg": "文件不存在"}
        truncated = len(raw) > _PREVIEW_TEXT_LIMIT
        if truncated:
            raw = raw[:_PREVIEW_TEXT_LIMIT]
        text, enc = _decode_preview_text(raw, truncated)
        if text is None:
            return {"ok": False, "code": "binary", "msg": "这个文件不是可预览的文本"}
        return {"ok": True, "name": name, "size": size, "truncated": truncated,
                "limit": _PREVIEW_TEXT_LIMIT, "encoding": enc, "text": text}

    return await asyncio.to_thread(_read)


@transfer_app.get("/preview/storyboard/{fid}")
async def preview_storyboard(fid: str, req: Request = None):
    denied = _deny_untrusted(req)
    if denied:
        return denied
    p, _name = _upload_file_for_preview(fid)
    if not p:
        return JSONResponse({"ok": False, "msg": "文件不存在"}, status_code=404)
    try:
        data = await asyncio.to_thread(_storyboard_bytes, p)
    except _PreviewBusy as exc:
        return JSONResponse({"ok": False, "code": "busy", "msg": str(exc)}, status_code=429)
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": str(exc)[:160] or "视频抽帧失败"}, status_code=422)
    return Response(content=data, media_type="image/jpeg", headers={
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
    })


@transfer_app.post("/preview/archive/{fid}")
async def preview_archive(fid: str, req: Request = None):
    denied = _deny_untrusted(req)
    if denied:
        return denied
    p, name = _upload_file_for_preview(fid)
    if not p:
        return JSONResponse({"ok": False, "msg": "文件不存在"}, status_code=404)
    password = ""
    try:
        if req is not None:
            # 最多读 4KB 请求体，防止超大 JSON/表单占内存
            chunks = []
            total = 0
            async for chunk in req.stream():
                total += len(chunk)
                if total > 4096:
                    return JSONResponse({"ok": False, "code": "bad_password", "msg": "请求太大"}, status_code=413)
                chunks.append(chunk)
            raw_body = b"".join(chunks)
        else:
            raw_body = b""
        if raw_body:
            data = json.loads(raw_body.decode("utf-8"))
            if isinstance(data, dict):
                password = str(data.get("password") or "")
    except Exception:
        password = ""
    if len(password) > 256:
        return {"ok": False, "code": "bad_password", "msg": "密码太长"}
    # 非阻塞并发闸门：最多 2 个压缩包同时解析，忙时快速返回 429，不占满默认线程池
    if not _PREVIEW_ARCHIVE_SEM.acquire(blocking=False):
        return JSONResponse({"ok": False, "code": "busy", "msg": "正在处理其他压缩包预览，请稍后再试"}, status_code=429)
    try:
        return await asyncio.to_thread(_archive_tree_sync, p, name, password)
    finally:
        _PREVIEW_ARCHIVE_SEM.release()


@transfer_app.get("/files")
async def list_files(req: Request = None):
    """文件列表(需要验证; 下载另有密码校验)

    【20261130 修复】原来是 async 函数里直接 glob + stat。
    扫目录和逐个 stat 都是阻塞调用，放在 async 里会卡住整个事件循环，
    上传目录文件多的时候（比如几百个）其他请求全部排队。
    实测这个接口 17.2ms，比其他接口（4ms）慢 4 倍。

    现在把扫目录扔到线程池，事件循环不被占用。
    返回结构一字未改，前端不受影响。
    """
    denied = _deny_untrusted(req)
    if denied:
        return denied

    def _scan():
        out = []
        for p in UPLOAD_DIR.glob("*"):
            try:
                if not p.is_file():
                    continue
                out.append({"id": p.name,
                            "name": p.name.split("_", 1)[-1],
                            "size": p.stat().st_size})
            except OSError:
                # 文件刚好被删了/没权限，跳过这一条，不要让整个列表 500
                continue
        return out

    return await asyncio.to_thread(_scan)

@transfer_app.get("/admin/logs")
async def get_logs(req: Request = None, source: str = "", scope: str = "",
                   category: str = "", limit: int = 200, before: float = 0):
    """获取统一日志（仅管理员/full MCP）。

    source: 卡片来源；空=全部
    scope: all=全部；others=除 source 外的其他卡片
    category: 分类过滤
    before: 只要这个时间之前的（分页游标）
    """
    denied = deny_non_admin(req)
    if denied:
        return denied

    try:
        limit = max(20, min(int(limit or 200), 2000))
    except Exception:
        limit = 200

    def _norm(x):
        if not isinstance(x, dict):
            return None
        action = str(x.get("action") or x.get("tool") or "")
        src = str(x.get("source") or "legacy")
        start = x.get("started_at")
        if start is None:
            start = x.get("start")
        end = x.get("ended_at")
        if end is None:
            end = x.get("end")
        try:
            start = float(start or 0)
        except Exception:
            start = 0
        try:
            end = float(end or 0)
        except Exception:
            end = 0
        ip = str(x.get("ip") or "")
        role = str(x.get("role") or "")
        if not role:
            role = "system" if ip == "系统" else ("host" if is_localhost(ip) else "guest")
        cat = str(x.get("category") or _log_category(action))
        return {
            "id": x.get("id") or ("%s:%.3f:%s" % (src, start, action)),
            "time": x.get("time") or datetime.fromtimestamp(start).strftime("%Y-%m-%d %H:%M:%S") if start else x.get("time") or "",
            "started_at": start, "ended_at": end,
            "start": start, "end": end,
            "action": action,
            "detail": x.get("detail") or "",
            "ip": ip,
            "source": src,
            "source_name": _SOURCE_NAMES.get(src) or x.get("source_name") or src,
            "category": cat,
            "role": role,
            "name": x.get("name") or x.get("key_name") or "",
            "status": x.get("status") or ("running" if start and not end else "done"),
        }

    def _mcp_logs(cat_filter="", before_ts=0):
        try:
            from . import mcp_panel
            sql = "SELECT * FROM logs"
            wheres = []
            params = []
            if cat_filter:
                wheres.append("category=?")
                params.append(cat_filter)
            if before_ts:
                wheres.append("COALESCE(started_at, ts) < ?")
                params.append(float(before_ts))
            if wheres:
                sql += " WHERE " + " AND ".join(wheres)
            sql += " ORDER BY id DESC LIMIT ?"
            params.append(limit)
            with mcp_panel._db() as con:
                rows = con.execute(sql, params).fetchall()
            out = []
            for row in rows:
                d = mcp_panel._log_dict(row)
                start = float(d.get("started_at") or d.get("ts") or 0)
                end = float(d.get("ended_at") or 0)
                kind = d.get("kind") or "operation"
                action = d.get("tool") or ("MCP 连接" if kind == "connection" else "MCP 调用")
                out.append({
                    "id": "mcp:%s" % d.get("id"),
                    "time": datetime.fromtimestamp(start).strftime("%Y-%m-%d %H:%M:%S") if start else "",
                    "started_at": start, "ended_at": end,
                    "start": start, "end": end,
                    "action": action,
                    "detail": d.get("detail") or "",
                    "ip": d.get("ip") or "",
                    "source": "mcp", "source_name": "MCP",
                    "category": d.get("category") or ("connection" if kind == "connection" else "mcp"),
                    "role": "ai",
                    "name": d.get("key_name") or "",
                    "status": d.get("status") or "done",
                })
            return out
        except Exception:
            return []

    data = load_logs()
    logs = [y for y in (_norm(x) for x in (data.get("logs") or [])) if y]

    want_mcp = (not source) or source == "mcp" or scope in ("all", "others")
    if want_mcp:
        logs.extend(_mcp_logs(category, before))

    if source and scope != "all":
        if scope == "others":
            logs = [x for x in logs if x["source"] != source]
        else:
            logs = [x for x in logs if x["source"] == source]
    if category:
        logs = [x for x in logs if x["category"] == category]
    if before:
        logs = [x for x in logs if (x["started_at"] or 0) < before]

    logs.sort(key=lambda x: x.get("started_at") or 0, reverse=True)
    logs = logs[:limit]
    sources = sorted({x["source"] for x in logs})
    categories = sorted({x["category"] for x in logs})
    return {"logs": logs, "max_logs": data.get("max_logs", 1000),
            "sources": sources, "categories": categories}

@transfer_app.get("/admin/blacklist")
async def get_blacklist(req: Request = None):
    denied = deny_non_admin(req)
    if denied:
        return denied
    return blacklist_payload()

@transfer_app.get("/admin/config")
async def get_config(req: Request = None):
    denied = deny_non_admin(req)
    if denied:
        return denied
    return {"upload_dir": str(UPLOAD_DIR)}

@transfer_app.get("/admin/external_access")
async def get_external_access(req: Request = None):
    denied = deny_non_admin(req)
    if denied:
        return denied
    return {"ok": True, "enabled": external_access_allowed(),
            "port": int(config.get("external_port") or 2356),
            "current_port": int(config.get("port") or 2356)}

@transfer_app.post("/admin/external_access")
async def set_external_access(req: Request = None):
    denied = deny_non_admin(req)
    if denied:
        return denied
    if not _panel_header_ok(req):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)
    try:
        body = await req.json()
    except Exception:
        body = {}
    enabled = bool(body.get("enabled", True))
    port_raw = body.get("port", config.get("external_port") or 2356)
    try:
        port = int(port_raw)
        if not (1 <= port <= 65535):
            raise ValueError
    except Exception:
        return JSONResponse({"ok": False, "msg": "端口要在 1 到 65535 之间"}, status_code=400)
    config["allow_external"] = enabled
    config["external_port"] = port
    save_json(CONFIG_FILE, config)
    if not enabled:
        # 关闭外部访问时，主动关闭已经连进来的聊天和诊断 WebSocket
        for c in list(manager.conns):
            try:
                if not is_localhost(str(c.get("ip") or "")):
                    await c["ws"].close(code=1008)
            except Exception:
                pass
        try:
            from . import net_diag as _nd
            for ws in list(getattr(_nd, "ws_clients", [])):
                try:
                    ip = ws.client.host if getattr(ws, "client", None) else ""
                    if not is_localhost(str(ip or "")):
                        await ws.close(code=1008)
                except Exception:
                    pass
        except Exception:
            pass
    add_log("外部访问", "开启" if enabled else "关闭", req.client.host if req and req.client else "系统", source="system",
            role=get_user_role(req.client.host if req and req.client else "", getattr(req, "scope", None), req) if req else "host")
    return {"ok": True, "enabled": enabled, "port": port,
            "restart_required": port != int(config.get("port") or 2356)}

@transfer_app.get("/admin/paths")
async def get_common_paths(req: Request = None):
    """获取常用路径列表"""
    ip = req.client.host if req and req.client else ""
    
    # 检查是否为本地环回地址
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限服主本机操作"}, status_code=403)
    
    paths = []
    
    # 系统常用路径
    home = Path.home()
    desktop = home / "Desktop"
    documents = home / "Documents"
    downloads = home / "Downloads"
    
    if desktop.exists():
        paths.append({"name": "桌面", "path": str(desktop)})
    if documents.exists():
        paths.append({"name": "文档", "path": str(documents)})
    if downloads.exists():
        paths.append({"name": "下载", "path": str(downloads)})
    
    # 当前上传路径
    paths.append({"name": "当前路径", "path": str(UPLOAD_DIR)})
    
    # 历史路径（从配置读取）
    history = config.get("upload_dir_history", [])
    for p in history:
        if p and Path(p).exists() and p not in [x["path"] for x in paths]:
            paths.append({"name": p.split("\\")[-1] or p, "path": p})
    
    return {"paths": paths}

# ===== 目录浏览功能（仅本地） =====
@transfer_app.get("/admin/browse_dirs")
async def browse_dirs(path: str = "", req: Request = None):
    """浏览目录结构 - 用于路径选择"""
    import string
    ip = req.client.host if req and req.client else ""
    
    # 仅本地环回地址可用
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限本地操作"}, status_code=403)
    
    # 空路径 -> 返回所有盘符
    if not path:
        drives = []
        for letter in string.ascii_uppercase:
            drive_path = f"{letter}:\\"
            if os.path.exists(drive_path):
                # 获取盘符名称
                try:
                    import ctypes
                    volume_name = ctypes.windll.kernel32.GetVolumeInformationW(drive_path, None, 0, None, None, None, None, 0)
                    # 简化显示
                    drives.append({"name": f"{letter}盘", "path": drive_path})
                except:
                    drives.append({"name": f"{letter}盘", "path": drive_path})
        return {"ok": True, "dirs": drives}
    
    # 有路径 -> 返回子目录
    target = Path(path)
    if not target.exists() or not target.is_dir():
        return {"ok": False, "msg": "路径不存在或不是目录"}
    
    dirs = []
    try:
        for entry in os.scandir(target):
            if entry.name.startswith('.'):
                continue
            if entry.is_dir():
                dirs.append({"name": entry.name, "path": entry.path})
    except PermissionError:
        return {"ok": False, "msg": "无权限访问"}
    
    dirs.sort(key=lambda x: x["name"])
    return {"ok": True, "dirs": dirs}

# ===== 需要密码的功能 =====

# 验证密码 API
@transfer_app.post("/verify")
async def verify_pwd(password: str = Form(...), next: str = Form(default=""), req: Request = None):
    """校验密码"""
    ip = req.client.host if req and req.client else ""

    # localhost 访问自动通过验证
    if is_localhost(ip):
        return {"ok": True, "msg": "验证成功", "role": "host"}

    # 检查黑名单
    if is_blacklisted(ip):
        return JSONResponse({"ok": False, "msg": "已被拉黑"}, status_code=403)

    # 检查是否已经验证，避免重复广播
    already_verified = session_password.is_verified(ip)

    success, error = await verify_password_async(password, ip)
    if success:
        add_log("登录成功", "IP %s" % ip, ip, source="security")
    else:
        add_log("登录失败", "IP %s 第%d次：%s" % (ip, session_password.get_failed_count(ip), error), ip, source="security")
    if success:
        # 只在首次验证成功时广播
        if not already_verified:
            await manager.broadcast({
                "type": "user_verified",
                "ip": ip,
                "role": get_user_role(ip),
                "users": get_online_users_list()
            })
        # 【20261207 信任模型改造】令牌绑设备，不绑 IP。
        #
        # 客户端如果已经带 jm_dev 就复用，没有就新发一个。
        # 这样同一个浏览器换网络（公网 IP 变了）也不会掉登录。
        dev = ""
        try:
            dev = (req.cookies.get("jm_dev") or "").strip()
        except Exception:
            dev = ""
        if not dev:
            dev = session_password.new_device_id()
        token = session_password.issue_token(ip, dev)
        nxt = str(next or "").strip()
        if nxt and nxt.startswith("/") and not nxt.startswith("//"):
            resp = RedirectResponse(nxt, status_code=303)
        else:
            resp = JSONResponse({"ok": True, "msg": "验证成功"})
        # secure 恒为 True 的理由：
        #   本机 2357 是明文 http，但那份流量只走回环，不出网卡。
        #   挂了隧道/反代之后 req.url.scheme 可能仍是 http，
        #   那时如果这里按 scheme 判断，cookie 就没有 Secure 标志。
        #   所以统一给 True：HTTPS 路径照常生效，http 回环路径浏览器会忽略。
        resp.set_cookie("jm_token", token, max_age=604800,
                        httponly=True, secure=True,
                        samesite="strict", path="/")
        resp.set_cookie("jm_dev", dev, max_age=604800,
                        httponly=True, secure=True,
                        samesite="strict", path="/")
        return resp
    await asyncio.sleep(0.6)
    return JSONResponse({"ok": False, "msg": error})


# 上传 - 需要密码
@transfer_app.post("/upload")
async def upload(password: str = Form(default=""), file: UploadFile = File(...), req: Request = None):
    ip = req.client.host if req and req.client else ""
    
    # localhost（服主）跳过密码验证
    if not is_localhost(ip):
        # 检查黑名单
        if is_blacklisted(ip):
            return JSONResponse({"ok": False, "msg": "已被封禁"}, status_code=403)
        
        # 检查是否已验证（验证过的 IP 或带有效设备令牌的会话都算；30 分钟 IP 缓存过期不应再要密码）
        if not session_password.is_verified(ip) and not (req is not None and _is_trusted(req)):
            # 未验证，需要密码
            if not password:
                return JSONResponse({"ok": False, "msg": "需要密码验证"}, status_code=401)
            success, error = await verify_password_async(password, ip)
            if not success:
                return JSONResponse({"ok": False, "msg": error}, status_code=403)

    UPLOAD_DIR.mkdir(exist_ok=True)
    # 【V80h 安全】文件名净化: 取 basename + 拒绝分隔符, 防写穿越
    import os as _os
    _raw = file.filename or "upload.bin"
    _safe = _os.path.basename(str(_raw).replace("\\", "/"))
    if not _safe or _safe in (".", "..") or any(s in _safe for s in ("/", "\\")):
        return JSONResponse({"ok": False, "msg": "非法文件名"}, status_code=400)
    if any(c in _safe for c in ("\"", "'", "<", ">", "`")) or any(ord(c) < 32 for c in _safe):
        return JSONResponse({"ok": False, "msg": "文件名不能包含引号、尖括号或控制字符"}, status_code=400)
    path = (UPLOAD_DIR / f"{int(time.time()*1000)}_{_safe}").resolve()
    try:
        if UPLOAD_DIR.resolve() not in path.parents:
            return JSONResponse({"ok": False, "msg": "非法路径"}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "msg": "非法路径"}, status_code=400)
    size = 0
    with open(path, "wb") as f:
        while chunk := await file.read(8192):
            f.write(chunk)
            size += len(chunk)
    
    add_log("上传", f"{_safe} ({size//1024}KB)", ip,
            role=get_user_role(ip, getattr(req, "scope", None), req) if req else "")
    return {"ok": True, "name": _safe, "size": size}

# 下载 - 需要密码
@transfer_app.api_route("/dl/{fid}", methods=["GET", "HEAD"])
async def download(fid: str, password: str = "", req: Request = None):
    ip = req.client.host if req and req.client else ""
    
    # localhost（服主）跳过密码验证
    if not is_localhost(ip):
        # 检查黑名单
        if is_blacklisted(ip):
            return JSONResponse({"ok": False, "msg": "已被封禁"}, status_code=403)
        
        # 检查是否已验证（验证过的 IP 或带有效设备令牌的会话都算；30 分钟 IP 缓存过期不应再要密码）
        if not session_password.is_verified(ip) and not (req is not None and _is_trusted(req)):
            # 未验证，需要密码
            if not password:
                return JSONResponse({"ok": False, "msg": "需要密码验证"}, status_code=401)
            success, error = await verify_password_async(password, ip)
            if not success:
                return JSONResponse({"ok": False, "msg": error}, status_code=403)

    # 【V80h 安全】fid 净化 + realpath 前缀断言
    import os as _os
    fid_safe = _os.path.basename(str(fid).replace("\\", "/"))
    p = (UPLOAD_DIR / fid_safe).resolve()
    try:
        if UPLOAD_DIR.resolve() not in p.parents or not p.is_file():
            return JSONResponse({"error": "文件不存在"}, status_code=404)
    except Exception:
        return JSONResponse({"error": "文件不存在"}, status_code=404)
    
    add_log("下载", fid_safe.split("_",1)[-1], ip,
            role=get_user_role(ip, getattr(req, "scope", None), req) if req else "")
    return FileResponse(path=p, filename=fid_safe.split("_",1)[-1])

# 删除文件 - 仅本地环回地址
@transfer_app.api_route("/del/{fid}", methods=["DELETE", "POST"])
async def delete_file(fid: str, password: str = "", req: Request = None):
    ip = req.client.host if req and req.client else ""
    
    # 检查是否为本地环回地址
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限服主本机操作"}, status_code=403)
    
    # localhost 不需要密码验证
    
    # 【V80h 安全】fid 净化 + realpath 前缀断言
    import os as _os
    fid_safe = _os.path.basename(str(fid).replace("\\", "/"))
    filename = fid_safe.split("_", 1)[-1] if "_" in fid_safe else fid_safe
    p = (UPLOAD_DIR / fid_safe).resolve()
    try:
        if UPLOAD_DIR.resolve() not in p.parents or not p.is_file():
            return JSONResponse({"ok": False, "msg": "文件不存在"})
    except Exception:
        return JSONResponse({"ok": False, "msg": "文件不存在"})
    p.unlink()
    add_log("删除", filename, ip,
            role=get_user_role(ip, getattr(req, "scope", None), req) if req else "")
    return {"ok": True}

# 修改上传目录 - 仅本地环回地址
@transfer_app.post("/admin/config/upload_dir")
async def set_upload_dir(new_dir: str, password: str = "", req: Request = None):
    ip = req.client.host if req and req.client else ""
    
    # 检查是否为本地环回地址
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限服主本机操作"}, status_code=403)
    if not _panel_header_ok(req):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)
    
    # 【物理校验】路径必须存在，且必须是文件夹（Gemini 极客原则）
    try:
        test_path = Path(new_dir)
        if not test_path.exists():
            return JSONResponse({"ok": False, "msg": f"物理路径不存在: {new_dir}"}, status_code=400)
        if not test_path.is_dir():
            return JSONResponse({"ok": False, "msg": "该路径不是一个合法的文件夹"}, status_code=400)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": f"路径无效: {str(e)}"}, status_code=400)
    
    global config, UPLOAD_DIR, upload_dir
    config["upload_dir"] = new_dir
    save_json(CONFIG_FILE, config)
    
    if Path(new_dir).is_absolute():
        UPLOAD_DIR = Path(new_dir)
    else:
        UPLOAD_DIR = Path(__file__).parent / new_dir
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    upload_dir = new_dir
    
    add_log("改路径", new_dir, ip,
            role=get_user_role(ip, getattr(req, "scope", None), req) if req else "")
    return {"ok": True, "dir": str(UPLOAD_DIR)}

# 改密 - 仅服主本机
@transfer_app.post("/admin/pwd")
async def set_pwd(old: str = Form(...), new: str = Form(...), req: Request = None):
    ip = req.client.host if req and req.client else ""
    
    # 检查是否为本地环回地址
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限服主本机操作"}, status_code=403)
    if not _panel_header_ok(req):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)
    
    # 检查密码是否已设置
    if not session_password.is_set():
        return JSONResponse({"ok": False, "msg": "密码尚未设置，请先初始化"}, status_code=400)

    # 新密码长度和弱口令校验，和初始化保持一致
    if len(new) < 8:
        return JSONResponse({"ok": False, "msg": "密码长度至少8位"}, status_code=400)
    if new.lower() in _WEAK_PASSWORDS:
        return JSONResponse({"ok": False, "msg": "这个密码太常见，请换一个"}, status_code=400)
    
    # 修改密码
    success, error = session_password.change_password(old, new)
    if not success:
        return JSONResponse({"ok": False, "msg": error}, status_code=403)
    
    add_log("改密码", "密码已修改", ip, source="security")
    return {"ok": True}


# 【20261212】操作日志保留条数（仅服主）
@transfer_app.post("/admin/log_limit")
async def set_log_limit(req: Request):
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "只有服主能改"}, status_code=403)
    if (req.headers.get("x-jm-panel") or "") != "1":
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求格式不对"}, status_code=400)
    try:
        n = int(body.get("limit") or 1000)
    except Exception:
        return JSONResponse({"ok": False, "msg": "必须是数字"}, status_code=400)
    n = max(100, min(100000, n))
    config["log_limit"] = n
    save_json(CONFIG_FILE, config)
    ip = req.client.host if req and req.client else "本机"
    add_log("日志上限", "改为 %d 条" % n, ip, source="system")
    return {"ok": True, "limit": n}

# 添加黑名单 - 仅本地环回地址
@transfer_app.post("/admin/blacklist/add")
async def add_blacklist(ip: str = "", password: str = "", req: Request = None):
    client_ip = req.client.host if req and req.client else ""
    
    # 检查是否为本地环回地址
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限服主本机操作"}, status_code=403)
    if not _panel_header_ok(req):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)

    # 【20261217】黑名单只接收合法 IP，避免任意字符串（含引号/HTML）落盘
    ip = str(ip or "").strip()
    if ip and not _valid_ip_text(ip):
        return JSONResponse({"ok": False, "msg": "IP 格式不对"}, status_code=400)

    # 【20260925 安全】本机回环地址不可封禁(硬保护)
    if ip and is_localhost(ip):
        return JSONResponse({"ok": False, "msg": "本机回环地址不可封禁"}, status_code=400)

    # 获取该设备的所有IP地址
    all_ips = get_all_device_ips(ip)
    added_ips = []
    cleared_auto = False

    for target_ip in all_ips:
        target_ip = str(target_ip or "").strip()
        if (not target_ip) or is_localhost(target_ip) or (not _valid_ip_text(target_ip)):
            continue  # 关联链中若混入回环/非法地址一律跳过
        if clear_auto_block(target_ip):
            cleared_auto = True
        # 持久黑名单单独判断：目标如果只是被自动临时封禁，手工封禁要接管它，
        # 不能因为 is_blacklisted() 已为真就报“IP已在黑名单中”。
        if not _persistent_blacklist_has(target_ip):
            blacklist["ips"].append(target_ip)
            added_ips.append(target_ip)

    if added_ips:
        save_json(BLACKLIST_FILE, blacklist)
        # 封禁后立刻撤销该设备的已验证状态和旧令牌，不能只写黑名单文件
        revoked = {norm_ip(x) for x in added_ips}
        for target_ip in added_ips:
            session_password.revoke_ip(target_ip)
        for c in list(manager.conns):
            try:
                if norm_ip(c.get("ip")) in revoked:
                    await c["ws"].close(code=1008)
            except Exception:
                pass
        add_log("加入黑名单", f"封禁设备({ip}): {','.join(added_ips)}", client_ip, source="security", role="host")
        # 广播黑名单更新
        await _broadcast_blacklist_update()
        return {"ok": True, "added": added_ips, "msg": f"已封禁{len(added_ips)}个IP地址"}
    if cleared_auto:
        await _broadcast_blacklist_update()
    return {"ok": False, "msg": "IP已在黑名单中"}

# 移除黑名单 - 仅本地环回地址
@transfer_app.post("/admin/blacklist/remove")
async def remove_blacklist(ip: str = "", password: str = "", req: Request = None):
    client_ip = req.client.host if req and req.client else ""
    
    # 检查是否为本地环回地址
    if not is_host_request(req):
        return JSONResponse({"ok": False, "msg": "仅限服主本机操作"}, status_code=403)
    if not _panel_header_ok(req):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)
    
    # localhost 不需要密码验证

    if ip:
        changed = False
        bl = blacklist.get("ips", [])
        nk = norm_ip(ip)
        keep = [x for x in bl if x != ip and norm_ip(str(x)) != nk]
        if len(keep) != len(bl):
            blacklist["ips"] = keep
            save_json(BLACKLIST_FILE, blacklist)
            changed = True
        cleared = clear_auto_block(ip)
        session_password.reset_failed(ip)  # 同步清零失败计数, 避免"移出后一错即再拉黑"
        if changed or cleared:
            add_log("移除黑名单", ip, client_ip, source="security", role="host")
            # 广播黑名单更新
            await _broadcast_blacklist_update()
            return {"ok": True, "cleared_auto": cleared}
        # 未在黑名单也允许清零失败计数
        return {"ok": True}
    return {"ok": False, "msg": "IP不在黑名单中"}

def get_online_users_list():
    """在线设备列表：IP、MAC、UA、角色、到期时间、延迟、连接时间。

    【20261211】从 WebSocket 连接池生成，一台设备一行（按 dev 去重）。
    这样提权时能按 dev 精确找到设备，不会在 NAT 下提错人。
    """
    now = time.time()
    seen = set()
    out = []
    for c in manager.conns:
        ip = c.get("ip") or ""
        dev = c.get("dev") or ""
        key = dev or ("ip:" + ip)
        if key in seen:
            continue
        seen.add(key)
        role = "host" if is_localhost(ip) else "guest"
        until = session_password.admin_until(dev) if dev else 0
        if until > now:
            role = "admin"
        out.append({
            "ip": ip,
            "disp": ("[" + ip + "]") if (":" in ip and "." not in ip) else ip,
            "proto": "IPv6" if (":" in ip and not ip.startswith("::ffff:")) else "IPv4",
            "latency": c.get("latency") or 0,
            "mac": visitor_tracker.mac_for(ip) if ip else "",
            "uid": _dev_uid(dev),
            "ua": c.get("ua") or "",
            "since": c.get("at") or 0,
            "role": role,
            "verified": bool(dev) or session_password.is_verified(ip),
            "admin_until": until if role == "admin" else 0,
        })
    # 没有 WebSocket 的页面访客也列出来（没有 dev，只能看 IP/MAC）
    for v in visitor_tracker.get_list():
        ip = v.get("ip") or ""
        if any(u["ip"] == ip for u in out):
            continue
        out.append({
            "ip": ip, "disp": v.get("disp") or ip, "proto": v.get("proto") or "",
            "latency": v.get("latency") or 0, "mac": v.get("mac") or "",
            "uid": "", "ua": "", "since": 0, "role": "guest",
            "verified": session_password.is_verified(ip), "admin_until": 0,        })
    return out

# WebSocket 实时通知（【V80h 安全】仅本机或已验证IP, 它会广播在线名单）
@transfer_app.websocket("/notify")
async def notify_ws(ws: WebSocket):
    """实时通知 WebSocket，用于推送用户状态变化"""
    ip = ws.client.host if ws.client else "?"
    # 【20260913 修复】必须先 accept: Starlette 在 accept 前 close 会拒绝握手,
    if not ws_origin_ok(ws):
        await ws.close(code=4403)
        return
    # 浏览器收到 1006 而非 4401, 前端把 1006 当服务器死亡, 触发复活探针+reload 死循环
    await ws.accept()
    if not ws_trusted(ws):
        await ws.close(code=4401)
        return
    
    # 黑名单检查
    if is_blacklisted(ip):
        await ws.send_json({"type": "blacklisted", "msg": "已被封禁"})
        await ws.close()
        return
    
    # 添加到通知连接池
    _dev = _ws_dev(ws)
    _seen = False
    # 只和 notify 连接比：聊天连接不算“页面已在线”，
    # 否则刚进页面时聊天先连上，会把第一次“加入”广播吞掉。
    for _c in manager.conns:
        if _c.get("kind") != "notify":
            continue
        if _dev and _c.get("dev") and _c.get("dev") == _dev:
            _seen = True
            break
        if not _dev and _c.get("ip") == ip:
            _seen = True
            break
    manager.add(ws, ip, _dev, _ws_ua(ws), "notify")
    visitor_tracker.ping(ip)  # 记录访客
    
    # 同一设备的多标签/重连不再重复广播“加入”，避免未读点被刷高
    if _seen:
        await ws.send_json({"type": "user_verified", "users": get_online_users_list()})
    else:
        # 广播用户进入（通知所有用户，携带完整列表）
        await manager.broadcast({
            "type": "user_join",
            "ip": ip,
            "role": get_user_role(ip),
            "verified": session_password.is_verified(ip),
            "users": get_online_users_list()  # 完整用户列表
        })
    
    try:
        while True:
            data = await ws.receive_text()
            if data == "ping":
                await ws.send_json({"type": "pong"})
                visitor_tracker.ping(ip)  # 更新活跃时间
    except:
        pass
    
    # 用户离开：同一设备还有别的通知连接（其他标签/重连）时不广播离开
    manager.remove(ws)
    _still = False
    for _c in manager.conns:
        if _c.get("kind") != "notify":
            continue
        if _dev and _c.get("dev") and _c.get("dev") == _dev:
            _still = True
            break
        if not _dev and _c.get("ip") == ip:
            _still = True
            break
    if not _still:
        visitor_tracker.visitors.pop(ip, None)  # 立刻移除访客
        await manager.broadcast({
            "type": "user_leave", 
            "ip": ip,
            "users": get_online_users_list()  # 完整用户列表
        })

# WebSocket 聊天
@transfer_app.websocket("/ws")
async def websocket(ws: WebSocket):
    ip = ws.client.host if ws.client else "?"
    # 【V80h 安全】本机或已验证IP才放行; 【20260913 修复】先 accept 再 close(4401),
    if not ws_origin_ok(ws):
        await ws.close(code=4403)
        return
    # 保证浏览器拿到 4401 关闭码 (accept 前 close 会被降级成 1006, 触发前端死循环)
    await ws.accept()
    if not ws_trusted(ws):
        await ws.close(code=4401)
        return
    
    # 黑名单检查 - 返回blacklisted标记让前端显示封禁弹窗
    if is_blacklisted(ip):
        await ws.send_json({"type": "blacklisted", "msg": "你已被封禁，无法访问本服务器", "permanent": True})
        await ws.close()
        return
    
    # 检查密码是否已设置
    if not session_password.is_set():
        await ws.send_json({"type": "error", "msg": "密码尚未设置，请等待房主初始化"})
        await ws.close()
        return
    
    # 【20261217 修复】ws_trusted(ws) 已经校验过本机 / 已验证 IP / 有效设备令牌。
    # 设备令牌（jm_token + jm_dev，7 天）本身就代表已通过密码验证，不能因为
    # 30 分钟的 is_verified 缓存到期就再次向聊天 WebSocket 索要密码。
    # 旧逻辑配合前端“连上就自动发登录 JSON”的空密码，重连几次就累计 3 次密码错误，
    # 手机刷新后被内存自动封禁；桌面封禁名单又只读 blacklist.json，看不到它。
    # 现在只要 ws_trusted 放行，就直接按设备令牌里的角色进入聊天。
    
    # 【20261016 修复】聊天历史回放对所有已放行的客户端统一发送（含服主本机/环回，以及刚输完密码的新设备）。
    # 原来回放只写在"已验证"分支里，环回（跳过密码）和首次验证的设备刷新后都看不到历史。
    for msg in chat_history.get_messages():
        await ws.send_json({"type": "chat", "ip": msg["ip"], "msg": msg["msg"], "proto": msg["proto"], "role": msg.get("role") or "guest", "time": msg.get("time", 0) / 1000.0, "history": True})

    # 【20260917 JMINNO】聊天不再播报进出与人数；人员变动只进操作日志（带 MAC 留痕）
    _mac = visitor_tracker.mac_for(ip)
    add_log("登录", f"用户加入聊天 · MAC {_mac or '-'}", ip, source="chat", role=_role_for_ws(ws, ip))
    manager.add(ws, ip, _ws_dev(ws), _ws_ua(ws), "chat")
    await ws.send_json({"type": "system", "msg": "已加入聊天（人员变动见操作日志）", "time": time.time()})
    
    ping_time = time.time()
    try:
        while True:
            data = await ws.receive_text()
            if data == "ping":
                # 旧格式：仅回 pong（不再用服务端本地耗时当延迟）
                await ws.send_json({"type": "pong", "latency": 0})
            elif data.startswith("ping:"):
                # 【20260917 JMINNO】只回显时间戳；真实延迟改由客户端 RTT 测量后经 rtt: 回报（旧算法受两端时钟差污染，本地也会虚高）
                try:
                    client_ts = float(data.split(":", 1)[1]) / 1000
                    await ws.send_json({"type": "pong", "ts": client_ts})
                except:
                    await ws.send_json({"type": "pong"})
            elif data.startswith("rtt:"):
                try:
                    rtt = int(float(data.split(":", 1)[1]))
                    if rtt < 0: rtt = 0
                    if rtt > 60000: rtt = 60000
                    manager.update_latency(ws, rtt)
                except:
                    pass
            elif data.startswith("chat:"):
                msg_text = data[5:]
                proto = "IPv6" if ":" in ip and not ip.startswith("::ffff:") else "IPv4"
                # 存储到聊天历史
                _role = _role_for_ws(ws, ip)
                chat_history.add_message(ip, msg_text, proto, _role)
                await manager.send({"type": "chat", "ip": ip, "msg": msg_text, "proto": proto, "role": _role, "time": time.time(), "live": True})
                _chat_notify(ip, msg_text)
            elif data == "get_msgs":
                await ws.send_json({"type": "history", "msgs": manager.msgs[-20:]})
            ping_time = time.time()
    except:
        pass
    
    manager.remove(ws)
    add_log("登出", f"用户离开聊天 · MAC {visitor_tracker.mac_for(ip) or '-'}", ip, source="chat", role=_role_for_ws(ws, ip))
    # 【20260917 JMINNO】离开不再广播系统消息（操作日志已有记录）

# 注册板块
plate_info = PlateInfo(
    name="transfer",
    display_name="网络工具箱",
    description="局域网文件传输、即时消息、网络诊断与在线管理",
    icon="fa-network-wired",
    route_prefix="/transfer",
    color="#3a86ff",
    status="active",
    module="transfer"
)
PlateRegistry.register(plate_info, transfer_app)