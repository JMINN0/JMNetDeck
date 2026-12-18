# -*- coding: utf-8 -*-
# plates/server_panel.py
# 服务器板块 — 把 JM服务器面板 的能力并进 JM 网络工具箱
#
# 设计约束（JMINNO 2026-10-21）:
#   * SSH 通道继续用 paramiko，连接、命令、SFTP 的逻辑从旧面板迁移
#   * 鉴权复用 plates.transfer._is_trusted / _guard 的做法；危险动作再要求
#     一个 X-JM-Panel 请求头，挡住别的站点借浏览器 cookie 发请求
#   * servers.json 落在工具箱自己的 data/server_panel 目录，密码只存不回显
#   * 原面板的 venv 同时被记事本使用，这里不引用、不复制、不修改它
import io
import json
import asyncio
import base64
import ctypes
import functools
import hashlib
import os
import re
import shlex
import stat
import subprocess
import threading
import time
import traceback
import urllib.request
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import PlateInfo, PlateRegistry
from . import transfer as _transfer

# 【20261121】paramiko 改为用到时才导入：顶层导入要 ~0.2 秒，拖慢 launcher 启动；
# 没装时行为不变，Conn._ensure() 仍然抛原来的提示，/api/meta 仍然报 paramiko=false。
_PARAMIKO = None
_PARAMIKO_TRIED = False


def _paramiko():
    global _PARAMIKO, _PARAMIKO_TRIED
    if not _PARAMIKO_TRIED:
        _PARAMIKO_TRIED = True
        try:
            import paramiko as _m
            _PARAMIKO = _m
        except Exception:  # 工具箱的 python 里没装 paramiko 时，页面仍然能打开，接口给出提示
            _PARAMIKO = None
    return _PARAMIKO


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "server_panel"
# 【20261211】导入的私钥统一放这里；导出只允许这个目录内的文件。
KEYS_DIR = DATA_DIR / "keys"
SERVERS_FILE = DATA_DIR / "servers.json"
LOG_FILE = DATA_DIR / "panel.log"
STATIC_DIR = BASE_DIR / "static"
STATS_LOCAL = Path(__file__).resolve().parent / "assets" / "jm-panel-stats.sh"
STATS_REMOTE = "/usr/local/bin/jm-panel-stats"
SUB_STATUS_LOCAL = Path(__file__).resolve().parent / "assets" / "jm-sub-status.py"
SUB_STATUS_REMOTE = "/usr/local/bin/jm-sub-status"
SUB_CRON_REMOTE = "/etc/cron.d/jm-stats"

# 第一次运行时从原面板复制一份服务器清单，之后两边各用各的，不互相覆盖。
SEED_SERVERS = Path(os.environ.get("JM_PANEL_SEED", str(DATA_DIR / "servers.seed.json")))

VERSION = "v1.1 (2026-10-29)"

KNOWN_PATHS = [
    ("sing-box 主配置", "/etc/sing-box/config.json"),
    ("订阅页 nginx 配置", "/etc/nginx/conf.d/jm-sub.conf"),
    ("fail2ban 默认策略", "/etc/fail2ban/jail.local"),
    ("fail2ban sshd", "/etc/fail2ban/jail.d/sshd.local"),
    ("fail2ban 复犯监狱", "/etc/fail2ban/jail.d/recidive.local"),
    ("sshd 配置", "/etc/ssh/sshd_config"),
    ("定时任务 jm-backup", "/etc/cron.d/jm-backup"),
    ("定时任务 jm-stats", "/etc/cron.d/jm-stats"),
    ("定时任务 jm-health", "/etc/cron.d/jm-health"),
]
KNOWN_DIRS = ["/root/backups", "/var/www/sub", "/etc/sing-box", "/etc/nginx/conf.d",
              "/etc/fail2ban/jail.d", "/var/log/nginx"]

LOGSRC = {
    "sing-box": ("journal", "sing-box"),
    "nginx": ("journal", "nginx"),
    "fail2ban": ("journal", "fail2ban"),
    "sshd": ("journal", "ssh"),
    "订阅访问": ("file", "/var/log/nginx/jm_sub_access.log"),
    "fail2ban 日志": ("file", "/var/log/fail2ban.log"),
}

SVC_OK = {"sing-box", "nginx", "fail2ban", "ssh", "sshd", "subweb"}
ACT_OK = {"start", "stop", "restart", "reload", "status", "enable", "disable"}
JAIL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
IP_RE = re.compile(r"^[0-9a-fA-F.:]{2,64}$")


# ---------------- 目录、日志 ----------------
def _ensure_data():
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def _redact(text):
    """把命令里的密码、token 之类替换成 ***。

    【20261209 新增】审计日志会记录命令前 300 字符
    （server_panel.py 的 _audit 和 api_exec）。如果用户执行
    `mysql -p密码` 或 `curl -H "Authorization: Bearer xxx"`，
    密码和 token 会明文落进 panel.log 长期保留。
    这里在写日志前统一做一次替换。
    """
    s = str(text or "")
    if not s:
        return s
    import re as _re
    patterns = [
        # --password / --pwd / --passphrase / --token 等长选项，
        # 值可能带引号，先整体替换，避免只吃掉前缀。
        (r'(?i)((?:--password|--passwd|--pwd|--passphrase|--token|--secret|--jwt|'
         r'--access[_-]?key|--client[_-]?secret)\s*[= ]\s*)'
         r'(\'[^\']*\'|"[^"]*"|[^\s&]+)', r'\1***'),
        # -p密码（不能误吃 --passphrase 的 -p）
        (r'(?<!-)-p([^\s]+)', r'-p***'),
        # password=xxx password: xxx
        (r'(?i)(password\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        (r'(?i)(passwd\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        (r'(?i)(pwd\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        (r'(?i)(passphrase\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        # token=xxx
        (r'(?i)(token\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        (r'(?i)(secret\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        (r'(?i)(jwt\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        (r'(?i)(session\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        (r'(?i)(access[_-]?key\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        (r'(?i)(client[_-]?secret\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        # curl -u user:pass / --user user:pass
        (r'(?i)((?:-u|--user)\s+)([^\s:]+):([^\s]+)', r'\1***:***'),
        # Bearer xxx
        (r'(?i)(bearer\s+)([A-Za-z0-9._\-]{8,})', r'\1***'),
        # Authorization: xxx
        (r'(?i)(authorization\s*[=:]\s*)([^\r\n]+)', r'\1***'),
        # X-JM-MCP-Key / X-MCP-Key
        (r'(?i)(x-(?:jm-)?mcp-key\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        # X-Api-Key / Api-Key / api_key
        (r'(?i)(x-api-key\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        (r'(?i)(api[_-]?key\s*[=:]\s*)([^\s&"\']+)', r'\1***'),
        # Cookie / Set-Cookie
        (r'(?i)(set-cookie\s*[=:]\s*)([^\r\n]+)', r'\1***'),
        (r'(?i)(cookie\s*[=:]\s*)([^\r\n]+)', r'\1***'),
        # 私钥块
        (r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----',
         '-----BEGIN PRIVATE KEY-----***-----END PRIVATE KEY-----'),
    ]
    for pat, rep in patterns:
        try:
            s = _re.sub(pat, rep, s)
        except Exception:
            pass
    return s


def log(message):
    try:
        _ensure_data()
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2 * 1024 * 1024:
            try:
                os.replace(str(LOG_FILE), str(LOG_FILE) + ".1")
            except Exception:
                pass
        with io.open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + _redact(message) + "\n")
    except Exception:
        pass


def _audit(ip, action, detail=""):
    log("[%s] %s %s" % (ip or "-", action, str(detail)[:300]))
    # 【20261213】服务器面板操作也进统一总日志，首页和卡片日志都能看到。
    try:
        from . import transfer as _tr
        _src = "mcp" if str(action).startswith("MCP ") else "server"
        _cat = "mcp" if _src == "mcp" else "server"
        _tr.add_log(action, _redact(str(detail or "")), ip or "系统", source=_src, category=_cat,
                    role=("host" if _tr.is_localhost(str(ip or "")) else "admin"))
    except Exception:
        pass


# ---------------- 服务器清单 ----------------
SERVERS_LOCK = threading.RLock()


# ---------------- 密码加密（Windows DPAPI） ----------------
# 【20261210】原来 servers.json 里密码是明文。任何能读到这个文件的程序
# （同步盘、备份、恶意软件）都能直接拿到服务器密码。
# 现在写盘前用 Windows 自带的 DPAPI 加密，只有当前 Windows 账户能解开。
# 密文格式：dpapi:<base64>。读出来仍是明文，上层代码不用改。
PW_PREFIX = "dpapi:"
_BAK_SCRUBBED = False


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob_in(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi_encrypt(text):
    """用 DPAPI 加密一段文本，返回 dpapi:<base64>；失败返回 None。"""
    if os.name != "nt" or not text:
        return None
    try:
        data = str(text).encode("utf-8")
        blob_in, _buf = _blob_in(data)
        blob_out = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None, 0,
            ctypes.byref(blob_out))
        if not ok:
            return None
        try:
            raw = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
        return PW_PREFIX + base64.b64encode(raw).decode("ascii")
    except Exception as e:
        log("DPAPI 加密失败：%r" % (e,))
        return None


def _dpapi_decrypt(value):
    """解开 dpapi:<base64>；失败返回 None。"""
    if os.name != "nt" or not isinstance(value, str) or not value.startswith(PW_PREFIX):
        return None
    try:
        raw = base64.b64decode(value[len(PW_PREFIX):])
        blob_in, _buf = _blob_in(raw)
        blob_out = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0,
            ctypes.byref(blob_out))
        if not ok:
            return None
        try:
            plain = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
        return plain.decode("utf-8")
    except Exception as e:
        log("DPAPI 解密失败：%r" % (e,))
        return None


def _encrypt_server_passwords(d):
    """返回一份副本，密码字段全部加密；已是密文的保持不变。"""
    import copy as _copy
    out = _copy.deepcopy(d)
    try:
        for s in (out.get("servers") or []):
            if not isinstance(s, dict):
                continue
            pw = s.get("password")
            if not isinstance(pw, str) or not pw or pw.startswith(PW_PREFIX):
                continue
            enc = _dpapi_encrypt(pw)
            if enc:
                s["password"] = enc
            # 加密失败就保留原文：宁可文件里有明文，也不能把密码弄丢
    except Exception as e:
        log("加密服务器密码失败：%r" % (e,))
    return out


def _scrub_plaintext_backups():
    """把 .bak-* 备份里的明文密码也加密，避免备份成为新的泄露点。"""
    try:
        import glob as _glob
        for path in _glob.glob(str(SERVERS_FILE) + ".bak-*"):
            try:
                with io.open(path, encoding="utf-8") as f:
                    b = json.load(f)
                changed = False
                for s in (b.get("servers") or []):
                    if not isinstance(s, dict):
                        continue
                    pw = s.get("password")
                    if isinstance(pw, str) and pw and not pw.startswith(PW_PREFIX):
                        enc = _dpapi_encrypt(pw)
                        if enc:
                            s["password"] = enc
                            changed = True
                if changed:
                    tmp = path + ".tmp"
                    with io.open(tmp, "w", encoding="utf-8") as f:
                        f.write(json.dumps(b, ensure_ascii=False, indent=1))
                    os.replace(tmp, path)
            except Exception:
                pass
    except Exception:
        pass


def _write_servers(d):
    _ensure_data()
    if SERVERS_FILE.exists():
        bak = str(SERVERS_FILE) + ".bak-" + time.strftime("%Y%m%d%H%M%S")
        try:
            with open(SERVERS_FILE, "rb") as src, open(bak, "wb") as dst:
                dst.write(src.read())
        except Exception:
            pass
        # 【20261209 新增】只保留最近 5 份备份。
        # 原来每保存一次就生成一份 .bak-时间戳，只增不减，
        # 而且每份都含明文密码 —— 备份越多，泄露面越大。
        try:
            import glob as _glob
            baks = sorted(_glob.glob(str(SERVERS_FILE) + ".bak-*"))
            for old in baks[:-5]:
                try:
                    os.remove(old)
                except Exception:
                    pass
        except Exception:
            pass
    tmp = str(SERVERS_FILE) + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(_encrypt_server_passwords(d), ensure_ascii=False, indent=1))
    os.replace(tmp, SERVERS_FILE)


def load_servers():
    with SERVERS_LOCK:
        _ensure_data()
        if not SERVERS_FILE.exists():
            if SEED_SERVERS.exists():
                try:
                    with open(SEED_SERVERS, "rb") as src, open(SERVERS_FILE, "wb") as dst:
                        dst.write(src.read())
                    log("已从原面板复制服务器清单：%s" % SEED_SERVERS)
                except Exception as e:
                    log("复制服务器清单失败：%r" % (e,))
            if not SERVERS_FILE.exists():
                _write_servers({"servers": []})
        try:
            with io.open(SERVERS_FILE, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                return {"servers": []}
            d.setdefault("servers", [])
            # 【20261210】密码解密：文件里是 dpapi: 开头的密文，内存里还原成明文，
            # 上层代码（Conn、save_server）不用改。
            # 读到老格式的明文时，顺手改写一次文件，完成迁移。
            migrated = False
            for s in d.get("servers", []):
                if not isinstance(s, dict):
                    continue
                pw = s.get("password")
                if isinstance(pw, str) and pw.startswith(PW_PREFIX):
                    plain = _dpapi_decrypt(pw)
                    s["password"] = plain if plain is not None else ""
                elif isinstance(pw, str) and pw:
                    migrated = True
            if migrated:
                try:
                    _write_servers(d)
                    _scrub_plaintext_backups()
                    log("已把服务器密码从明文迁移为 DPAPI 加密")
                except Exception as e:
                    log("密码迁移失败：%r" % (e,))
            # 老备份里可能还有明文，每个进程启动后清一次。
            global _BAK_SCRUBBED
            if not _BAK_SCRUBBED:
                _BAK_SCRUBBED = True
                try:
                    _scrub_plaintext_backups()
                except Exception:
                    pass
            return d
        except Exception as e:
            log("读取 servers.json 失败：%r" % (e,))
            return {"servers": []}


def save_servers(d):
    with SERVERS_LOCK:
        _write_servers(d)


def find_server(sid):
    for s in load_servers().get("servers", []):
        if s.get("id") == sid:
            return s
    return None


def public_server(s):
    """给前端的版本：永远不带 password 和 key_path。"""
    kp = str(s.get("key_path") or "")
    managed = False
    if s.get("key_managed") and kp:
        try:
            Path(kp).resolve(strict=False).relative_to(KEYS_DIR.resolve())
            managed = True
        except Exception:
            managed = False
    return {"id": s.get("id"), "name": s.get("name"), "host": s.get("host"),
            "host6": s.get("host6") or "", "port": s.get("port"), "user": s.get("user"),
            "auth": s.get("auth"),
            # 【20261211】不再回传本机路径；只告诉前端有没有密钥、是不是导入的
            "has_key": bool(kp),
            "key_managed": managed,
            "key_name": (os.path.basename(kp) if managed else ""),
            "key_fingerprint": (str(s.get("key_fingerprint") or "") if managed else ""),
            # 【20261209】给前端一个布尔值表示「有没有记录指纹」，不暴露指纹本身
            "has_fingerprint": bool(str(s.get("host_fingerprint") or "").strip()),
            "has_password": bool(s.get("password")), "note": s.get("note")}


# ---------------- SSH 连接池 ----------------
def _make_pin_policy(pk, cfg, on_new_fp=None):
    """主机密钥固定策略：第一次记录指纹，以后每次必须一致。

    【20261209 新增】原来用的是 pk.AutoAddPolicy()：
    第一次连服务器不检查对方身份，以后也不再核对。
    这中间如果有中间人（公共 WiFi、被劫持的路由器、本机恶意软件），
    可以冒充服务器，拿到 root 密钥和密码。

    现在的规则：
      - cfg 里没有 host_fingerprint：记录当前指纹并信任（首次信任）
      - 有指纹且一致：放行
      - 有指纹但不一致：抛 BadHostKeyException，前端会提示新旧指纹

    指纹格式用 sha256 的 base64（和 ssh-keygen -lf 的输出对得上）。
    """

    class _PinPolicy(pk.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            try:
                fp = "%s %s" % (key.get_name(), key.get_base64())
            except Exception:
                fp = ""
            saved = str((cfg or {}).get("host_fingerprint") or "").strip()
            if not saved:
                # 首次信任
                if fp:
                    try:
                        cfg["host_fingerprint"] = fp
                    except Exception:
                        pass
                    if on_new_fp:
                        try:
                            on_new_fp(fp)
                        except Exception:
                            pass
                return
            if saved != fp:
                raise pk.BadHostKeyException(
                    hostname,
                    key,
                    None,
                )

    return _PinPolicy()


def _persist_fingerprint(sid, fp):
    """把主机指纹写回 servers.json。

    【20261209 新增】指纹固定策略在 Conn 里记录，但那只改了内存里的 cfg。
    这里负责落盘，只在「第一次见到这台服务器」时调用一次。
    """
    if not sid or not fp:
        return
    try:
        with SERVERS_LOCK:
            d = load_servers()
            changed = False
            for s in (d.get("servers") or []):
                if str(s.get("id") or "") == str(sid):
                    if not str(s.get("host_fingerprint") or "").strip():
                        s["host_fingerprint"] = fp
                        changed = True
                    break
            if changed:
                _write_servers(d)
                log("[SSH] 已记录 %s 的主机指纹 %s" % (sid, fp[:40]))
    except Exception as e:
        try:
            log("[SSH] 保存主机指纹失败: %r" % (e,))
        except Exception:
            pass


def candidate_hosts(cfg):
    """返回 [(family, host)]，host6 配了就先 IPv6，再 IPv4。

    【20261209 新增】用户要求「IPv4 被墙时 IPv6 还能连」。
    配置里早就有 host6 字段，但探测和 SSH 一直只读 host，所以 IPv4 不通
    就整个判离线，哪怕 IPv6 是好的。
    """
    out = []
    for fam, key in (("v6", "host6"), ("v4", "host")):
        h = str((cfg or {}).get(key) or "").strip()
        if h:
            out.append((fam, h))
    return out


class Conn:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cli = None
        self.lock = threading.RLock()
        # 【20261124】连不上时冷却 30 秒，避免前端每 1.2 秒轮询一次就阻塞一次 SSH 连接
        self._down_until = 0.0
        # 【20261209】记录最近一次成功的地址族，10 分钟内优先用它，
        # 避免每次重连都先等 2 秒 IPv6 超时。
        self._good_family = None
        self._good_at = 0.0

    def _ensure(self):
        pk = _paramiko()
        if pk is None:
            raise RuntimeError("工具箱的 Python 没有安装 paramiko，请在工具箱目录执行 "
                               "python\\python.exe -m pip install paramiko")
        # 【20261124】失败冷却：30 秒内直接拒绝，不再发起阻塞连接
        if time.time() < self._down_until:
            raise RuntimeError("服务器暂时不可达，%d 秒后自动重试" %
                               max(1, int(self._down_until - time.time())))
        if self.cli is not None:
            try:
                t = self.cli.get_transport()
                if t is not None and t.is_active():
                    return self.cli
            except Exception:
                pass
        try:
            if self.cli:
                self.cli.close()
        except Exception:
            pass
        self.cli = None

        port = int(self.cfg.get("port") or 22)
        user = self.cfg.get("user") or "root"

        # 【20261209】地址候选：host6 在前，host 在后。
        # 最近成功的地址族优先，减少重复等待。
        cands = candidate_hosts(self.cfg)
        if not cands:
            raise RuntimeError("服务器没有配置地址")
        if self._good_family and (time.time() - self._good_at) < 600:
            cands.sort(key=lambda x: 0 if x[0] == self._good_family else 1)

        last_err = None
        total = len(cands)
        for idx, (fam, host) in enumerate(cands):
            c = pk.SSHClient()
            # 【20261209】从 AutoAddPolicy 改成指纹固定策略
            c.set_missing_host_key_policy(_make_pin_policy(pk, self.cfg))
            # IPv6 给短超时，IPv4 保持 5 秒；总预算不至于拖到十秒
            tmo = 2 if fam == "v6" else 5
            kw = dict(port=port, username=user,
                      timeout=tmo, banner_timeout=(3 if fam == "v6" else 5),
                      auth_timeout=5,
                      allow_agent=False, look_for_keys=False)
            if self.cfg.get("auth") == "key":
                # 【20261209 修】密钥认证但没配路径时直接报错。
                # 原来会落到 else 分支，拿空字符串当密码去试，
                # 连续失败可能触发服务器上的 fail2ban。
                kp = str(self.cfg.get("key_path") or "").strip()
                if not kp:
                    raise RuntimeError("这台服务器配置成密钥认证，但没有填密钥路径")
                kw["key_filename"] = kp
                if self.cfg.get("password"):
                    kw["password"] = self.cfg["password"]
            else:
                kw["password"] = self.cfg.get("password") or ""
            try:
                c.connect(host, **kw)
            except Exception as e:
                try:
                    c.close()
                except Exception:
                    pass
                last_err = e
                # 【20261209】只对网络类错误回退；认证失败、主机密钥错误直接抛，
                # 否则会对同一台服务器连做两次失败认证，可能触发 fail2ban。
                _ename = type(e).__name__
                _is_auth = "Authentication" in _ename or "BadHostKey" in _ename
                if _is_auth:
                    raise
                if idx + 1 < total:
                    log("[SSH] %s 不通（%s），改用下一个地址" % (host, _ename))
                continue
            # 连上了
            self._good_family = fam
            self._good_at = time.time()
            log("[SSH] 已连接 %s@%s:%s（%s）" %
                (user, host, port, "IPv6" if fam == "v6" else "IPv4"))
            self.used_host = host
            self.used_family = fam
            # 【20261209】首次记录的指纹落盘（只做一次）
            try:
                _fp = str(self.cfg.get("host_fingerprint") or "").strip()
                if _fp and not getattr(self, "_fp_saved", False):
                    self._fp_saved = True
                    _persist_fingerprint(self.cfg.get("id"), _fp)
            except Exception:
                pass
            tr = c.get_transport()
            if tr:
                tr.set_keepalive(20)
            self.cli = c
            # 【20261124】SSH 真连上了，比 TCP 探测更可信：立刻退出退化/掉线状态
            try:
                _health().note_ssh_ok(self.cfg.get("id"))
            except Exception:
                pass
            return c

        # 所有地址都失败：冷却 30 秒
        self._down_until = time.time() + 30
        if last_err:
            raise last_err
        raise RuntimeError("服务器不可达")

    def run(self, cmd, timeout=30):
        with self.lock:
            c = self._ensure()
            _si, so, se = c.exec_command(cmd, timeout=timeout)
            chan = so.channel
            chan.setblocking(0)
            outb, errb = b"", b""
            t0 = time.time()
            timed_out = False
            while True:
                got = False
                if chan.recv_ready():
                    outb += chan.recv(65536)
                    got = True
                if chan.recv_stderr_ready():
                    errb += chan.recv_stderr(65536)
                    got = True
                if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                    break
                if time.time() - t0 > timeout:
                    timed_out = True
                    break
                if not got:
                    time.sleep(0.02)
            if timed_out:
                try:
                    chan.close()
                except Exception:
                    pass
                rc = -1
            else:
                try:
                    rc = chan.recv_exit_status()
                except Exception:
                    rc = -1
            if not timed_out and rc >= 0:
                # 命令跑通了也是 SSH 正常的证据，清掉心跳的退化/掉线状态
                try:
                    _health().note_ssh_ok(self.cfg.get("id"))
                except Exception:
                    pass
            return rc, outb.decode("utf-8", "replace"), errb.decode("utf-8", "replace")

    def sftp(self):
        """返回 (client, sftp)；调用方负责 close"""
        with self.lock:
            c = self._ensure()
            sf = c.open_sftp()
            try:
                _health().note_ssh_ok(self.cfg.get("id"))
            except Exception:
                pass
            return c, sf

    def close(self):
        try:
            if self.cli:
                self.cli.close()
        except Exception:
            pass
        self.cli = None


CONNS = {}
CONNS_LOCK = threading.Lock()
_STATS_READY = {}
_STATS_READY_LOCK = threading.Lock()


def _conn_key(s):
    """连接池的键。

    【20261210】原来只有 host/user/auth/key_path，两台服务器用同一个
    IPv4、不同端口或不同 IPv6 时会共用同一条 SSH 连接。
    """
    return (s.get("host") or "", s.get("host6") or "",
            str(s.get("port") or ""), s.get("user"),
            s.get("auth"), s.get("key_path") or "")


def get_conn(sid):
    if not sid:
        raise RuntimeError("没有指定服务器 id")
    s = find_server(sid)
    if not s:
        raise RuntimeError("没有这台服务器: %s" % sid)
    with CONNS_LOCK:
        key = _conn_key(s)
        if key not in CONNS:
            CONNS[key] = Conn(s)
        c = CONNS[key]
    c.cfg = s  # 清单可能刚被编辑过
    return c


def close_all():
    for c in list(CONNS.values()):
        c.close()


# ---------------- 单飞：同一台服务器同一时刻只跑一个探测 ----------------
# 10 个并发请求一起进来时，只有第一个拿到锁去连 SSH；其余立即返回 busy，
# 不再排队等 4–6 秒。心跳探测和 HTTP 探测共用同一把锁。
PROBE_LOCKS = {}
PROBE_LOCKS_LOCK = threading.Lock()


def _probe_lock(sid):
    key = str(sid or "")
    with PROBE_LOCKS_LOCK:
        if key not in PROBE_LOCKS:
            # RLock：api_selfcheck 内部会调用 api_stats/api_f2b，同一线程要能重入
            PROBE_LOCKS[key] = threading.RLock()
        return PROBE_LOCKS[key]


def acquire_probe(sid, wait=0.0):
    """拿不到锁返回 None；wait=0 表示不等待。"""
    lock = _probe_lock(sid)
    try:
        if wait and float(wait) > 0:
            ok = lock.acquire(timeout=float(wait))
        else:
            ok = lock.acquire(blocking=False)
    except Exception:
        return None
    return lock if ok else None


def release_probe(lock):
    try:
        if lock is not None:
            lock.release()
    except Exception:
        pass


def _busy(sid):
    return {"ok": False, "busy": True, "id": sid, "error": "正在检测中，请稍候"}


def probe_guard(fn):
    """给会发起 SSH/TCP 探测的同步接口加单飞锁。"""
    @functools.wraps(fn)
    def wrapper(sid, *args, **kwargs):
        if not sid:
            return {"ok": False, "error": "没有指定服务器 id"}
        lock = acquire_probe(sid)
        if lock is None:
            return _busy(sid)
        try:
            return fn(sid, *args, **kwargs)
        finally:
            release_probe(lock)
    return wrapper


def _remote_has(conn, path):
    try:
        rc, out, _ = conn.run("test -e %s && echo YES || echo NO" % shlex.quote(str(path)), timeout=15)
        return "YES" in (out or "")
    except Exception:
        return False


def _upload_text(conn, path, data, mode=0o644):
    _c, sf = conn.sftp()
    try:
        f = sf.open(path, "wb")
        f.write(data)
        f.close()
        sf.chmod(path, mode)
    finally:
        sf.close()


def deploy_stats(conn):
    host = str(conn.cfg.get("id") or conn.cfg.get("host") or "")
    with _STATS_READY_LOCK:
        if host and _STATS_READY.get(host) and time.time() - _STATS_READY[host] < 600:
            return
    need_stats = not _remote_has(conn, STATS_REMOTE)
    need_sub = not _remote_has(conn, SUB_STATUS_REMOTE)
    need_cron = not _remote_has(conn, SUB_CRON_REMOTE)
    if not (need_stats or need_sub or need_cron):
        with _STATS_READY_LOCK:
            _STATS_READY[host] = time.time()
        return
    if need_stats:
        if not STATS_LOCAL.exists():
            raise RuntimeError("缺少统计脚本 %s" % STATS_LOCAL)
        data = io.open(STATS_LOCAL, "rb").read().replace(b"\r\n", b"\n")
        _upload_text(conn, STATS_REMOTE, data, 0o755)
        log("已部署统计脚本到 %s" % host)
    if need_sub:
        if not SUB_STATUS_LOCAL.exists():
            raise RuntimeError("缺少订阅状态脚本 %s" % SUB_STATUS_LOCAL)
        data = io.open(SUB_STATUS_LOCAL, "rb").read().replace(b"\r\n", b"\n")
        _upload_text(conn, SUB_STATUS_REMOTE, data, 0o755)
        log("已部署订阅状态脚本到 %s" % host)
        try:
            rc, out, _ = conn.run(
                "python3 -c 'import geoip2' >/dev/null 2>&1 && "
                "test -f /usr/share/GeoIP/dbip-city-lite.mmdb && echo READY || echo MISSING",
                timeout=20)
            if "READY" not in (out or ""):
                log("订阅状态依赖缺失（%s）：请安装 python3-geoip2 mmdb-bin conntrack，"
                    "并放置 /usr/share/GeoIP/dbip-city-lite.mmdb" % host)
        except Exception:
            pass
    if need_cron:
        cron = (
            "# 订阅状态：流量、连接数、在线客户端\n"
            "SHELL=/bin/bash\n"
            "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
            "*/2 * * * * root /usr/local/bin/jm-sub-status >/dev/null 2>&1\n"
        ).encode("utf-8")
        _upload_text(conn, SUB_CRON_REMOTE, cron, 0o644)
        log("已部署订阅状态定时任务到 %s" % host)
    with _STATS_READY_LOCK:
        _STATS_READY[host] = time.time()


# ---------------- 只读采集 ----------------
@probe_guard
def api_stats(sid, force=False):
    blocked = _ssh_block(sid, force)
    if blocked:
        return blocked
    conn = get_conn(sid)
    deploy_stats(conn)
    rc, out, err = conn.run(STATS_REMOTE, timeout=25)
    if not out.strip():
        with _STATS_READY_LOCK:
            _STATS_READY.pop(str(conn.cfg.get("id") or conn.cfg.get("host") or ""), None)
        return {"ok": False, "error": "统计脚本无输出 rc=%s err=%s" % (rc, err[:300])}
    try:
        d = json.loads(out.strip().splitlines()[-1])
    except Exception as e:
        return {"ok": False, "error": "解析失败 %r: %s" % (e, out[:300])}
    d["ok"] = True
    return d


@probe_guard
def api_f2b(sid, force=False):
    blocked = _ssh_block(sid, force)
    if blocked:
        return blocked
    conn = get_conn(sid)
    _rc, out, _ = conn.run("fail2ban-client status", timeout=25)
    jails = []
    for ln in out.splitlines():
        if "Jail list:" in ln:
            jails = [x.strip() for x in ln.split(":", 1)[1].split(",") if x.strip()]
    res = {}
    for j in jails:
        if not JAIL_RE.match(j):
            continue
        _rc2, o2, _ = conn.run("fail2ban-client status " + j, timeout=25)
        d = {"failed": 0, "total_failed": 0, "banned": 0, "total_banned": 0, "ips": []}
        for ln in o2.splitlines():
            s = ln.strip().lstrip("|-`").strip()
            if s.startswith("Currently failed:"):
                d["failed"] = int(re.sub(r"\D", "", s.split(":", 1)[1]) or 0)
            elif s.startswith("Total failed:"):
                d["total_failed"] = int(re.sub(r"\D", "", s.split(":", 1)[1]) or 0)
            elif s.startswith("Currently banned:"):
                d["banned"] = int(re.sub(r"\D", "", s.split(":", 1)[1]) or 0)
            elif s.startswith("Total banned:"):
                d["total_banned"] = int(re.sub(r"\D", "", s.split(":", 1)[1]) or 0)
            elif s.startswith("Banned IP list:"):
                d["ips"] = s.split(":", 1)[1].split()
        res[j] = d
    return {"ok": True, "jails": res}


@probe_guard
def api_logs(sid, src, lines=200, force=False):
    if src not in LOGSRC:
        return {"ok": False, "error": "未知日志源"}
    blocked = _ssh_block(sid, force)
    if blocked:
        return blocked
    kind, target = LOGSRC[src]
    conn = get_conn(sid)
    try:
        n = max(10, min(2000, int(lines or 200)))
    except Exception:
        n = 200
    if kind == "journal":
        _rc, out, err = conn.run("journalctl -u %s -n %d --no-pager 2>&1" % (target, n), timeout=40)
    else:
        _rc, out, err = conn.run("tail -n %d %s 2>&1" % (n, target), timeout=40)
    return {"ok": True, "text": out, "err": err}


@probe_guard
def api_file_read(sid, path, max_bytes=262144, force=False):
    if not path or not path.startswith("/"):
        return {"ok": False, "error": "必须是绝对路径"}
    blocked = _ssh_block(sid, force)
    if blocked:
        return blocked
    conn = get_conn(sid)
    _c, sf = conn.sftp()
    try:
        try:
            st = sf.stat(path)
        except IOError:
            return {"ok": False, "error": "文件不存在: " + path}
        if stat.S_ISDIR(st.st_mode):
            return {"ok": False, "error": "这是目录"}
        if st.st_size > max_bytes:
            return {"ok": False, "error": "文件 %d 字节，超过面板 256KB 上限" % st.st_size}
        f = sf.open(path, "rb")
        data = f.read()
        f.close()
        return {"ok": True, "path": path, "size": st.st_size,
                "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                "content": data.decode("utf-8", "replace")}
    finally:
        sf.close()


@probe_guard
def api_file_list(sid, d, force=False):
    if not d or not d.startswith("/"):
        return {"ok": False, "error": "必须是绝对路径"}
    blocked = _ssh_block(sid, force)
    if blocked:
        return blocked
    conn = get_conn(sid)
    _rc, out, err = conn.run("ls -lA --time-style='+%%Y-%%m-%%d %%H:%%M' %s 2>&1" % shlex.quote(d), timeout=30)
    items = []
    for ln in out.splitlines():
        parts = ln.split(None, 8)
        if len(parts) < 9 or parts[0][0] not in "-dl":
            continue
        items.append({"type": "dir" if parts[0][0] == "d" else "file",
                      "size": int(parts[4]) if parts[4].isdigit() else 0,
                      "time": parts[5] + " " + parts[6], "name": parts[8]})
    items.sort(key=lambda x: (x["type"] != "dir", x["name"]))
    return {"ok": True, "dir": d, "items": items,
            "raw": (out + err) if not items else None}


@probe_guard
def api_subinfo(sid, force=False):
    blocked = _ssh_block(sid, force)
    if blocked:
        return blocked
    conn = get_conn(sid)
    _rc, out, _ = conn.run(
        "grep -hoE '/[0-9a-f]{16,}/' /etc/nginx/sites-available/jm-sub /etc/nginx/conf.d/jm-sub.conf 2>/dev/null | sort -u | head -1",
        timeout=25)
    token = out.strip().strip("/")
    s = find_server(sid) or {}
    # 2096 只监听回环，公网已经关掉。状态文件改走 SSH 读，订阅地址只在本地隧道里有效。
    base = "http://127.0.0.1:2096/%s" % token
    info = {"ok": True, "token": token, "clash": base + "/clash.yaml", "v2ray": base + "/v2ray.txt",
            "status": base + "/status.json", "status_data": None,
            "note": "2096 只监听回环，取订阅先用 ssh -L 2096:127.0.0.1:2096 -p %s %s@%s" % (
                s.get("port"), s.get("user"), s.get("host"))}
    try:
        if not token:
            info["status_error"] = "没找到订阅 token"
            return info
        _rc, o, e = conn.run("cat /var/www/sub/%s/status.json 2>/dev/null" % token, timeout=15)
        if o.strip():
            info["status_data"] = json.loads(o.strip())
        else:
            info["status_error"] = "status.json 读取为空：%s" % ((e.strip() or "rc=%s" % _rc)[:200])
    except Exception as e:
        info["status_error"] = repr(e)
    return info


@probe_guard
def api_selfcheck(sid, force=False):
    blocked = _ssh_block(sid, force)
    if blocked:
        return blocked
    s = find_server(sid) or {}
    out = []

    def add(item, ok_, detail=""):
        out.append({"item": item, "ok": bool(ok_), "detail": str(detail)[:400]})

    if s.get("auth") == "key":
        kp = s.get("key_path") or ""
        add("本地密钥文件", os.path.exists(kp), kp or "未配置")
    add("服务器配置", bool(s.get("host")), "%s:%s" % (s.get("host"), s.get("port")))
    try:
        conn = get_conn(sid)
        rc, o, e = conn.run("hostname; uptime -p", timeout=20)
        add("SSH 连接", rc == 0 and bool(o.strip()), o.strip().replace("\n", " / ") or e.strip())
    except Exception as ex:
        add("SSH 连接", False, repr(ex))
        return {"ok": True, "items": out}
    _rc, o, _ = conn.run(
        "for x in sing-box nginx fail2ban ssh; do printf '%s: ' $x; systemctl is-active $x; done",
        timeout=30)
    for ln in o.splitlines():
        if ":" in ln:
            n, v = ln.split(":", 1)
            add("服务 " + n.strip(), v.strip() == "active", v.strip())
    st = api_stats(sid)
    if st.get("ok"):
        add("磁盘使用", st["disk"]["pct"] < 85, "%s%% 已用" % st["disk"]["pct"])
        add("内存", st["mem"]["avail_mb"] > 80,
            "可用 %s MB / 共 %s MB" % (st["mem"]["avail_mb"], st["mem"]["total_mb"]))
        add("负载", float(st["load"].split()[0]) < st.get("cpu_count", 1) * 2, st["load"])
        tot = sum(int(v.get("banned", 0)) for v in api_f2b(sid).get("jails", {}).values())
        add("fail2ban 封禁", True, "当前共封 %d 个 IP" % tot)
        add("监听端口", st.get("listeners") == "22,443,2096" or "443" in (st.get("listeners") or ""),
            st.get("listeners"))
    else:
        add("状态采集", False, st.get("error"))
    try:
        si = api_subinfo(sid)
        add("订阅页", si.get("status_data") is not None, si.get("status_error") or "status.json 正常")
    except Exception as ex:
        add("订阅页", False, repr(ex))
    return {"ok": True, "items": out}


@probe_guard
def api_servers_test(sid, force=False):
    blocked = _ssh_block(sid, force)
    if blocked:
        return blocked
    conn = get_conn(sid)
    rc, out, err = conn.run(
        "hostname; . /etc/os-release 2>/dev/null; echo $PRETTY_NAME; uptime -p", timeout=20)
    return {"ok": rc == 0, "out": out.strip(), "err": err.strip()}


# ---------------- 有副作用的操作 ----------------
def api_service(sid, name, action):
    if name not in SVC_OK or action not in ACT_OK:
        return {"ok": False, "error": "不允许的服务或动作"}
    blocked = _ssh_block(sid)
    if blocked:
        return blocked
    conn = get_conn(sid)
    rc, out, err = conn.run(
        "systemctl %s %s 2>&1; sleep 0.3; systemctl is-active %s" % (action, name, name), timeout=40)
    return {"ok": rc == 0 or "active" in out, "rc": rc, "out": out.strip(), "err": err.strip()}


def api_exec(sid, cmd, timeout=60):
    cmd = (cmd or "").strip()
    if not cmd:
        return {"ok": False, "error": "命令为空"}
    if len(cmd) > 8192:
        return {"ok": False, "error": "命令太长，超过 8KB"}
    try:
        timeout = int(timeout or 60)
    except Exception:
        timeout = 60
    blocked = _ssh_block(sid)
    if blocked:
        return blocked
    conn = get_conn(sid)
    rc, out, err = conn.run(cmd, timeout=max(5, min(600, timeout)))
    return {"ok": True, "rc": rc, "out": out, "err": err}


def api_file_save(sid, path, content):
    path = (path or "").strip()
    if not path.startswith("/") or "\x00" in path or "\n" in path:
        return {"ok": False, "error": "必须是绝对路径"}
    blocked = _ssh_block(sid)
    if blocked:
        return blocked
    conn = get_conn(sid)
    ts = time.strftime("%Y%m%d%H%M%S")
    bak = path + ".bak-" + ts
    _rc, out, err = conn.run("cp -a -- %s %s 2>&1 && echo BAK_OK"
                             % (shlex.quote(path), shlex.quote(bak)), timeout=30)
    _c, sf = conn.sftp()
    try:
        f = sf.open(path, "wb")
        f.write((content or "").encode("utf-8"))
        f.close()
    finally:
        sf.close()
    ok_bak = "BAK_OK" in out
    return {"ok": True, "backup": bak if ok_bak
            else "(原文件不存在或备份失败: %s)" % ((out + err).strip())[:200]}


def api_f2b_action(sid, jail, ip, action):
    jail = (jail or "sshd").strip()
    ip = (ip or "").strip()
    if not JAIL_RE.match(jail):
        return {"ok": False, "error": "监狱名不合法"}
    if not IP_RE.match(ip):
        return {"ok": False, "error": "IP 格式不对"}
    blocked = _ssh_block(sid)
    if blocked:
        return blocked
    conn = get_conn(sid)
    rc, out, err = conn.run("fail2ban-client set %s %s %s 2>&1" % (jail, action, ip), timeout=30)
    return {"ok": rc == 0, "out": out.strip(), "err": err.strip()}


def api_servers_save(body):
    host = str(body.get("host") or "").strip()
    if not host:
        return {"ok": False, "error": "地址必填"}
    if not re.match(r"^[A-Za-z0-9_.:-]{1,255}$", host):
        return {"ok": False, "error": "地址只能是 IP 或域名"}
    host6 = str(body.get("host6") or "").strip()
    if host6 and not re.match(r"^[A-Za-z0-9_.:-]{1,255}$", host6):
        return {"ok": False, "error": "IPv6 地址只能是 IP 或域名"}
    try:
        port = int(body.get("port") or 22)
    except Exception:
        return {"ok": False, "error": "端口必须是数字"}
    if not 1 <= port <= 65535:
        return {"ok": False, "error": "端口超出范围"}
    d = load_servers()
    sid = body.get("id") or None
    old = None
    if sid:
        for s in d.get("servers", []):
            if s.get("id") == sid:
                old = s
                break
    if old is None:
        used = {s.get("id") for s in d.get("servers", [])}
        n = int(time.time() * 1000) % 100000000
        while ("s%d" % n) in used:
            n += 1
        sid = "s%d" % n
    item = {"id": sid, "name": str(body.get("name") or host), "host": host,
            "host6": host6, "port": port,
            "user": str(body.get("user") or "root"), "auth": body.get("auth") or "password",
            "key_path": str((old or {}).get("key_path") or ""), "note": str(body.get("note") or "")}
    # 【20261211】key_path 只能由导入接口修改；保存接口一律保留原值。
    # 防止管理员伪造 key_path 指向外部文件再导出。
    item["key_path"] = str((old or {}).get("key_path") or "")
    item["key_managed"] = bool((old or {}).get("key_managed"))
    item["key_fingerprint"] = str((old or {}).get("key_fingerprint") or "")
    pw = body.get("password")
    item["password"] = pw if pw not in (None, "") else ((old or {}).get("password") or "")
    # 【20261209】保留主机指纹。用户改名称、端口之类时不能把指纹丢掉，
    # 否则下次连接又会重新信任一次，等于绕过了校验。
    # 但如果用户改了地址（host/host6），旧指纹就不适用了，要清掉重记。
    _old_fp = str((old or {}).get("host_fingerprint") or "").strip()
    if _old_fp and old:
        _addr_changed = (str(old.get("host") or "") != host or
                         str(old.get("host6") or "") != host6)
        if not _addr_changed:
            item["host_fingerprint"] = _old_fp
        else:
            log("[SSH] %s 的地址变了，清掉旧指纹重新记录" % sid)
    elif _old_fp:
        item["host_fingerprint"] = _old_fp
    replaced = False
    for i, s in enumerate(d.get("servers", [])):
        if s.get("id") == sid:
            d["servers"][i] = item
            replaced = True
            break
    if not replaced:
        d.setdefault("servers", []).append(item)
    save_servers(d)
    # 连接池里的旧配置要跟着换
    with CONNS_LOCK:
        for k, c in list(CONNS.items()):
            if c.cfg.get("id") == sid:
                c.cfg = item
    try:
        _health().note_server_saved(sid)
    except Exception:
        pass
    return {"ok": True, "id": sid}


def api_servers_delete(sid):
    if not sid:
        return {"ok": False, "error": "缺少 id"}
    d = load_servers()
    _old = _find_sid(d, sid)
    _drop_keys = bool(_old and _old.get("key_managed"))
    d["servers"] = [s for s in d.get("servers", []) if s.get("id") != sid]
    save_servers(d)
    # 【20261211】删除服务器时清掉它导入的密钥副本；只清 keys/<sid>，拒绝链接目录
    if _drop_keys and _remove_keys_dir(sid):
        log("[密钥] 删除服务器时已清理密钥目录 sid=%s" % sid)
    with CONNS_LOCK:
        for k, c in list(CONNS.items()):
            if c.cfg.get("id") == sid:
                c.close()
                CONNS.pop(k, None)
    try:
        _health().forget_server(sid)
    except Exception:
        pass
    return {"ok": True}


# ---------------- 鉴权 ----------------
DANGER_HEADER = "x-jm-panel"


def _mcp_full_key(req: Request) -> bool:
    """允许 full MCP 钥匙以 Bearer/头方式调用服务器面板 API；不混用网页 cookie。"""
    auth = (req.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    else:
        token = (req.headers.get("x-jm-mcp-key") or "").strip()
    if not token:
        return False
    try:
        from . import mcp_panel as _mcp
        key, _err = _mcp._resolve_key({"authorization": "Bearer " + token}, "")
        return bool(key and key.get("perm") == "full")
    except Exception:
        return False


def _norm_netloc(s):
    """Host/Origin 的 netloc 归一化：小写、去默认端口。"""
    s = (s or "").strip().lower().rstrip(".")
    if s.endswith(":80"):
        s = s[:-3]
    elif s.endswith(":443"):
        s = s[:-4]
    return s


def _guard(req: Request, danger=False):
    ip = req.client.host if getattr(req, "client", None) else ""
    if _transfer.is_blacklisted(ip):
        return JSONResponse({"ok": False, "msg": "已被拉黑"}, status_code=403), ip
    full_key = _mcp_full_key(req)
    if not full_key and not _transfer._is_trusted(req):
        return JSONResponse({"ok": False, "msg": "需要密码验证", "code": "auth_required"},
                            status_code=401), ip
    # 服务器面板和 MCP 管理默认只给管理员；full MCP 钥匙是独立的 Bearer 授权，可调用面板 API。
    # 【20261207】把 req 传下去，让「输过密码的外网设备」也能用服务器面板。
    role = _transfer.get_user_role(ip, getattr(req, "scope", None), req)
    if role not in ("host", "admin") and not full_key:
        return JSONResponse({"ok": False, "msg": "只有管理员或 full MCP 钥匙才能使用服务器面板和 MCP 管理",
                             "code": "admin_required"}, status_code=403), ip
    if danger:
        if req.headers.get(DANGER_HEADER, "") != "1":
            return JSONResponse({"ok": False, "msg": "缺少 X-JM-Panel 请求头", "code": "bad_header"},
                                status_code=403), ip
        # 【20261211】危险接口补 Origin / Sec-Fetch-Site，挡跨站和点击劫持
        origin = (req.headers.get("origin") or "").strip()
        if origin:
            try:
                from urllib.parse import urlsplit
                _on = urlsplit(origin).netloc
                _h = (req.headers.get("host") or "")
                if not (_norm_netloc(_on) == _norm_netloc(_h)
                        or _transfer._our_host_ok(_on)):
                    return JSONResponse({"ok": False, "msg": "跨站请求被拒绝", "code": "bad_origin"},
                                        status_code=403), ip
            except Exception:
                return JSONResponse({"ok": False, "msg": "跨站请求被拒绝", "code": "bad_origin"},
                                    status_code=403), ip
        sfs = (req.headers.get("sec-fetch-site") or "").strip().lower()
        if sfs and sfs not in ("same-origin", "none"):
            return JSONResponse({"ok": False, "msg": "跨站请求被拒绝", "code": "bad_fetch_site"},
                                status_code=403), ip
    return None, ip


def _fail(e):
    log(traceback.format_exc())
    msg = str(e) or repr(e)
    if "paramiko" in msg and _paramiko() is None:
        msg = "工具箱的 Python 没有安装 paramiko，请执行：python\\python.exe -m pip install paramiko"
    return JSONResponse({"ok": False, "error": msg}, status_code=200)


async def _json(req: Request):
    try:
        d = await req.json()
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _health():
    """【20261124】心跳模块懒导入：server_health 反过来要用本模块的 load_servers，
    顶层互相 import 会成环。"""
    from . import server_health
    return server_health


def _conn_cooldown(sid):
    """上一次 SSH 连接失败后的 30 秒冷却还剩几秒。"""
    try:
        s = find_server(sid)
        if not s:
            return 0
        key = _conn_key(s)
        with CONNS_LOCK:
            c = CONNS.get(key)
        if c is None:
            return 0
        return max(0, int(getattr(c, "_down_until", 0) - time.time()))
    except Exception:
        return 0


def _clear_conn_cooldown(sid):
    """force 手动检测时把 30 秒失败冷却清掉，否则 paramiko 根本不会发起连接。"""
    try:
        s = find_server(sid)
        if not s:
            return
        key = _conn_key(s)
        with CONNS_LOCK:
            c = CONNS.get(key)
            if c is not None:
                c._down_until = 0
    except Exception:
        pass


def _force(req):
    """手动「一键诊断 / 测试连接」传 force=1；普通轮询永远不带。"""
    try:
        v = str(req.query_params.get("force") or "").strip().lower()
        return v in ("1", "true", "yes", "on")
    except Exception:
        return False


def _ssh_block(sid, force=False):
    """【20261124】SSH 闸门：失败 1 次后进入 60 秒退化窗口，只回缓存。

    返回 None 表示可以连。force=True 给手动「一键诊断/重新检测」用，
    跳过退化和冷却，真发起一次连接（TCP 超时 5 秒）。
    这个函数只读写内存和 health.json，不做网络请求，毫秒级返回。
    """
    try:
        g = _health().gate(sid, force=bool(force))
    except Exception:
        return None
    if force:
        # 手动检测：越过 30 秒连接冷却和退化窗口
        _clear_conn_cooldown(sid)
        return None
    cd = _conn_cooldown(sid)
    if g.get("allowed") and cd <= 0:
        if g.get("reason") == "degraded_retry":
            try:
                log("[SSH] 退化窗口到期，放行一次：%s" % sid)
            except Exception:
                pass
        return None
    last = int(g.get("last_check") or 0)
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(last)) if last else "从未检测"
    if g.get("blocked"):
        err = "服务器退化中（%d 秒后再试；上次检测：%s）" % (g.get("degraded_left") or 0, when)
    elif cd > 0:
        err = "服务器连接冷却中（%d 秒后自动重试）" % cd
    else:
        err = "服务器不可达（上次检测：%s）" % when
    return {"ok": False, "cached": True, "down": bool(g.get("down")),
            "degraded": bool(g.get("fail_count")), "retry_after": int(g.get("degraded_left") or 0),
            "error": err, "health": g, "cooldown": cd}


# ---------------- 路由 ----------------
router = APIRouter()


@router.get("")
@router.get("/")
async def page(req: Request = None):
    # 【20261211】访客不能打开服务器面板页面，后端 API 另有 _guard
    ip = req.client.host if req and req.client else ""
    role = _transfer.get_user_role(ip, getattr(req, "scope", None), req)
    if role not in ("host", "admin"):
        return JSONResponse({"ok": False, "msg": "需要管理员权限"}, status_code=403)
    return FileResponse(STATIC_DIR / "server.html", media_type="text/html",
                        headers={"X-Frame-Options": "SAMEORIGIN",
                                 "Content-Security-Policy": "frame-ancestors 'self'"})


@router.get("/api/meta")
def ep_meta(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    pk = _paramiko()
    return {"ok": True, "version": VERSION, "known_paths": KNOWN_PATHS,
            "known_dirs": KNOWN_DIRS, "log_sources": list(LOGSRC.keys()),
            "paramiko": pk is not None,
            "paramiko_version": getattr(pk, "__version__", "") if pk else ""}


@router.get("/api/servers")
def ep_servers(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        return {"ok": True, "servers": [public_server(s) for s in load_servers().get("servers", [])]}
    except Exception as e:
        return _fail(e)


@router.post("/api/servers/save")
async def ep_servers_save(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    try:
        body = await _json(req)
        r = api_servers_save(body)
        _audit(ip, "保存服务器", body.get("host"))
        return r
    except Exception as e:
        return _fail(e)


@router.post("/api/servers/delete")
async def ep_servers_delete(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    try:
        body = await _json(req)
        _audit(ip, "删除服务器", body.get("id"))
        return await asyncio.to_thread(lambda: api_servers_delete(body.get("id")))
    except Exception as e:
        return _fail(e)


@router.post("/api/servers/test")
async def ep_servers_test(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        body = await _json(req)
        force = _force(req) or str(body.get("force") or "").strip().lower() in ("1", "true", "yes", "on")
        return await asyncio.to_thread(lambda: api_servers_test(body.get("id"), force))
    except Exception as e:
        return _fail(e)


# ---------------- 私钥导入/导出（20261211） ----------------
MAX_KEY_BYTES = 16 * 1024


def _safe_sid(sid):
    sid = str(sid or "").strip()
    return sid if re.match(r"^[A-Za-z0-9_-]{1,64}$", sid) else ""


def _tighten_acl(path, directory=False):
    """把权限收紧到当前用户；返回是否成功。失败时调用方要回滚。

    目录必须带 (OI)(CI) 继承标志，否则改父目录会把已有子目录的权限清空。
    """
    if os.name != "nt":
        return True
    user = os.environ.get("USERNAME") or ""
    if not user:
        return False
    suffix = ":(OI)(CI)F" if directory else ":F"
    try:
        r = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r",
             user + suffix, "*S-1-5-18" + suffix, "*S-1-5-32-544" + suffix],
            capture_output=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return r.returncode == 0
    except Exception:
        return False


def _is_link(path):
    """symlink 或 Windows junction 都算链接。"""
    try:
        if path.is_symlink():
            return True
        if hasattr(path, "is_junction") and path.is_junction():
            return True
    except Exception:
        pass
    return False


def _ensure_keys_dir(sid):
    """准备 keys/<sid>，拒绝链接目录，并把目录权限收紧。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if _is_link(DATA_DIR) or not DATA_DIR.is_dir():
        raise RuntimeError("数据目录是链接或不是目录，拒绝使用")
    KEYS_DIR.mkdir(parents=True, exist_ok=True)
    if _is_link(KEYS_DIR) or not KEYS_DIR.is_dir():
        raise RuntimeError("keys 目录是链接或不是目录，拒绝使用")
    if not _tighten_acl(KEYS_DIR, True):
        raise RuntimeError("keys 目录权限收紧失败")
    dest_dir = KEYS_DIR / sid
    dest_dir.mkdir(parents=True, exist_ok=True)
    if _is_link(dest_dir) or not dest_dir.is_dir():
        raise RuntimeError("服务器密钥目录是链接或不是目录，拒绝使用")
    if not _tighten_acl(dest_dir, True):
        raise RuntimeError("服务器密钥目录权限收紧失败")
    return dest_dir


def _managed_file(path):
    """只认 keys/ 里的普通文件；链接、目录、外部路径一律返回 None。"""
    try:
        p = Path(str(path or ""))
        base = KEYS_DIR.resolve()
        rp = p.resolve(strict=True)
        rp.relative_to(base)
        if _is_link(p):
            return None
        if not stat.S_ISREG(rp.stat().st_mode):
            return None
        return rp
    except Exception:
        return None


def _safe_unlink_managed(path):
    """删除一个 keys/ 内的普通文件；不满足条件就不动。"""
    rp = _managed_file(path)
    if rp is None:
        return False
    try:
        rp.unlink()
        return True
    except Exception:
        return False


def _remove_keys_dir(sid):
    """清空并删除 keys/<sid>；拒绝链接目录，不碰目录外的东西。"""
    d = KEYS_DIR / sid
    if _is_link(d) or not d.is_dir():
        return False
    try:
        for f in d.iterdir():
            if f.is_file() and not _is_link(f):
                try:
                    f.unlink()
                except Exception:
                    pass
        d.rmdir()
        return True
    except Exception:
        return False


def _validate_private_key(data):
    """只接受能被 paramiko 解析的未加密私钥。"""
    pk = _paramiko()
    if pk is None:
        raise RuntimeError("工具箱的 Python 没有安装 paramiko")
    try:
        text = data.decode("utf-8")
    except Exception:
        raise ValueError("密钥文件不是 UTF-8 文本")
    text = text.lstrip("\ufeff")
    # paramiko 5.x 的 PKey.from_private_key 不能直接在基类上实例化，
    # 按密钥类型逐个试。
    last_err = None
    for cls in (pk.Ed25519Key, pk.ECDSAKey, pk.RSAKey):
        try:
            cls.from_private_key(io.StringIO(text))
            return
        except pk.PasswordRequiredException:
            raise ValueError("这个私钥有密码保护，请先解密再导入")
        except Exception as e:
            last_err = e
    raise ValueError("不是可识别的私钥文件：%s" % str(last_err)[:120])


async def _require_password(req, password):
    """每次导入/导出都要重新输入开服密码。"""
    ip = req.client.host if getattr(req, "client", None) else ""
    ok, err = await _transfer.verify_password_async(str(password or ""), ip)
    if not ok:
        return JSONResponse({"ok": False, "msg": err or "密码错误"}, status_code=403)
    return None


def _key_transport_ok(req, ip):
    """非本机的密钥操作必须走 HTTPS；本地反向代理可用 X-Forwarded-Proto。"""
    if _transfer.is_localhost(ip):
        return True
    if req.url.scheme == "https":
        return True
    xfp = (req.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return xfp == "https"


def _find_sid(d, sid):
    for s in d.get("servers", []):
        if str(s.get("id") or "") == sid:
            return s
    return None


@router.post("/api/keys/import")
async def ep_key_import(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    # 【20261211】非本机的密钥操作必须走 HTTPS，防止局域网明文嗅探
    if not _key_transport_ok(req, ip):
        return JSONResponse({"ok": False, "msg": "密钥操作只能走 HTTPS"}, status_code=403)
    # 先看 Content-Length，挡住超大 multipart 把磁盘撑爆
    try:
        _cl = int(req.headers.get("content-length") or 0)
    except Exception:
        _cl = 0
    if _cl > MAX_KEY_BYTES + 64 * 1024:
        return JSONResponse({"ok": False, "msg": "上传内容太大"}, status_code=413)
    try:
        form = await req.form()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求格式不对"}, status_code=400)
    sid = _safe_sid(form.get("sid"))
    if not sid:
        return JSONResponse({"ok": False, "msg": "缺少服务器 id"}, status_code=400)
    denied2 = await _require_password(req, form.get("password"))
    if denied2:
        return denied2
    upload = form.get("file")
    if not upload or not getattr(upload, "read", None):
        return JSONResponse({"ok": False, "msg": "没有选择密钥文件"}, status_code=400)
    data = await upload.read(MAX_KEY_BYTES + 1)
    if len(data) > MAX_KEY_BYTES:
        return JSONResponse({"ok": False, "msg": "密钥文件超过 16KB"}, status_code=400)
    if not data:
        return JSONResponse({"ok": False, "msg": "密钥文件是空的"}, status_code=400)
    try:
        _validate_private_key(data)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=400)

    fp = hashlib.sha256(data).hexdigest()
    dest = None
    key_id = ""
    old_path = ""
    old_managed = False
    with SERVERS_LOCK:
        d = load_servers()
        s = _find_sid(d, sid)
        if not s:
            return JSONResponse({"ok": False, "msg": "没有这台服务器"}, status_code=404)
        old_path = str(s.get("key_path") or "")
        old_managed = bool(s.get("key_managed"))
        try:
            dest_dir = _ensure_keys_dir(sid)
            key_id = os.urandom(16).hex()
            dest = dest_dir / key_id
            with open(dest, "xb") as f:
                f.write(data)
            if not _tighten_acl(dest):
                raise RuntimeError("密钥文件权限收紧失败")
            s["key_path"] = str(dest)
            s["key_managed"] = True
            s["key_fingerprint"] = fp[:32]
            _write_servers(d)
        except Exception as e:
            try:
                if dest is not None and dest.exists():
                    dest.unlink()
            except Exception:
                pass
            log("[密钥] 导入失败 sid=%s: %r" % (sid, e))
            return JSONResponse({"ok": False, "msg": "保存密钥失败"}, status_code=500)
        # 保存成功后删掉旧的“自管”密钥；外部路径不动
        if old_managed and old_path and old_path != str(dest):
            _safe_unlink_managed(old_path)

    with CONNS_LOCK:
        for _k, c in list(CONNS.items()):
            if c.cfg.get("id") == sid:
                c.cfg = s
    _audit(ip, "导入密钥", "%s · %s" % (sid, fp[:16]))
    log("[密钥] 已导入 sid=%s 文件=%s 大小=%d" % (sid, os.path.basename(str(dest)), len(data)))
    return {"ok": True, "key_id": key_id, "size": len(data), "fingerprint": fp[:32]}


@router.post("/api/keys/export")
async def ep_key_export(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    if not _transfer.is_localhost(ip) and req.url.scheme != "https":
        return JSONResponse({"ok": False, "msg": "密钥操作只能走 HTTPS"}, status_code=403)
    body = await _json(req)
    sid = _safe_sid(body.get("sid"))
    if not sid:
        return JSONResponse({"ok": False, "msg": "缺少服务器 id"}, status_code=400)
    denied2 = await _require_password(req, body.get("password"))
    if denied2:
        return denied2
    d = load_servers()
    s = _find_sid(d, sid)
    if not s:
        return JSONResponse({"ok": False, "msg": "没有这台服务器"}, status_code=404)
    if not s.get("key_managed"):
        return JSONResponse(
            {"ok": False, "msg": "这是外部密钥，不能导出；请用导入功能复制一份"},
            status_code=403)
    kp = Path(str(s.get("key_path") or ""))
    try:
        base = KEYS_DIR.resolve()
        resolved = kp.resolve(strict=True)
        resolved.relative_to(base)          # 解析后必须还在 keys/ 里
        before = resolved.stat()
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("not a regular file")
        if before.st_size > MAX_KEY_BYTES:
            raise ValueError("too large")
        # 【20261211】用文件句柄读，按句柄再核一次大小和文件身份，
        # 避免 resolve 之后文件被换掉（TOCTOU）
        fd = os.open(str(resolved), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("not a regular file")
            if (st.st_ino, st.st_dev) != (before.st_ino, before.st_dev):
                raise ValueError("file changed")
            if st.st_size > MAX_KEY_BYTES:
                raise ValueError("too large")
            chunks = []
            total = 0
            while total <= MAX_KEY_BYTES:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            data = b"".join(chunks)
            if len(data) > MAX_KEY_BYTES:
                raise ValueError("too large")
        finally:
            os.close(fd)
    except Exception:
        _audit(ip, "导出密钥失败", sid)
        log("[密钥] 导出失败 sid=%s（路径不可读或越界）" % sid)
        return JSONResponse({"ok": False, "msg": "密钥文件不可读"}, status_code=404)

    name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(s.get("name") or sid))[:40] or sid
    fp = hashlib.sha256(data).hexdigest()
    _audit(ip, "导出密钥", "%s · %s" % (sid, fp[:16]))
    log("[密钥] 已导出 sid=%s 大小=%d" % (sid, len(data)))
    return Response(content=data, media_type="application/octet-stream",
                    headers={
                        "Content-Disposition": 'attachment; filename="%s.key"' % name,
                        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                        "Pragma": "no-cache",
                        "X-Content-Type-Options": "nosniff",
                        "X-JM-Key-Fingerprint": fp[:32],
                    })


@router.get("/api/stats")
def ep_stats(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        return api_stats(req.query_params.get("id"), _force(req))
    except Exception as e:
        return _fail(e)


@router.get("/api/f2b")
def ep_f2b(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        return api_f2b(req.query_params.get("id"), _force(req))
    except Exception as e:
        return _fail(e)


@router.post("/api/f2b/ban")
async def ep_ban(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    try:
        body = await _json(req)
        _audit(ip, "封禁 IP", "%s %s" % (body.get("jail"), body.get("ip")))
        return await asyncio.to_thread(lambda: api_f2b_action(body.get("id"), body.get("jail"), body.get("ip"), "banip"))
    except Exception as e:
        return _fail(e)


@router.post("/api/f2b/unban")
async def ep_unban(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    try:
        body = await _json(req)
        _audit(ip, "解封 IP", "%s %s" % (body.get("jail"), body.get("ip")))
        return await asyncio.to_thread(lambda: api_f2b_action(body.get("id"), body.get("jail"), body.get("ip"), "unbanip"))
    except Exception as e:
        return _fail(e)


@router.get("/api/logs")
def ep_logs(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        return api_logs(req.query_params.get("id"), req.query_params.get("src"),
                        req.query_params.get("lines", "200"), force=_force(req))
    except Exception as e:
        return _fail(e)


@router.get("/api/file")
def ep_file(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        return api_file_read(req.query_params.get("id"), req.query_params.get("path"), force=_force(req))
    except Exception as e:
        return _fail(e)


@router.get("/api/filelist")
def ep_filelist(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        return api_file_list(req.query_params.get("id"), req.query_params.get("dir", "/root"), _force(req))
    except Exception as e:
        return _fail(e)


@router.post("/api/file/save")
async def ep_file_save(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    try:
        body = await _json(req)
        _audit(ip, "保存远程配置", body.get("path"))
        return await asyncio.to_thread(lambda: api_file_save(body.get("id"), body.get("path"), body.get("content")))
    except Exception as e:
        return _fail(e)


@router.get("/api/subinfo")
def ep_subinfo(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        return api_subinfo(req.query_params.get("id"), _force(req))
    except Exception as e:
        return _fail(e)


@router.get("/api/selfcheck")
def ep_selfcheck(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        return api_selfcheck(req.query_params.get("id"), _force(req))
    except Exception as e:
        return _fail(e)


@router.post("/api/service")
async def ep_service(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    try:
        body = await _json(req)
        _audit(ip, "服务操作", "%s %s" % (body.get("name"), body.get("action")))
        return await asyncio.to_thread(lambda: api_service(body.get("id"), body.get("name") or "", body.get("action") or ""))
    except Exception as e:
        return _fail(e)


@router.post("/api/exec")
async def ep_exec(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    try:
        body = await _json(req)
        _audit(ip, "执行命令", (body.get("cmd") or "")[:200])
        return await asyncio.to_thread(lambda: api_exec(body.get("id"), body.get("cmd"), body.get("timeout") or 60))
    except Exception as e:
        return _fail(e)


@router.post("/api/health/settings")
async def ep_health_settings(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    try:
        body = await _json(req)
        _audit(ip, "修改心跳参数", json.dumps(body, ensure_ascii=False)[:200])
        return await asyncio.to_thread(lambda: _health().update_settings(body))
    except Exception as e:
        return _fail(e)


@router.post("/api/health/ack")
async def ep_health_ack(req: Request):
    denied, ip = _guard(req, danger=True)
    if denied:
        return denied
    try:
        body = await _json(req)
        _audit(ip, "心跳确认", "%s %s %s" % (body.get("id"), body.get("action"), body.get("minutes") or ""))
        return await asyncio.to_thread(lambda: _health().ack(body))
    except Exception as e:
        return _fail(e)


@router.post("/api/health/check")
async def ep_health_check(req: Request):
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        body = await _json(req)
        return await asyncio.to_thread(lambda: _health().request_check(body.get("id")))
    except Exception as e:
        return _fail(e)


@router.get("/api/health")
def ep_health(req: Request):
    """只读内存状态，不碰网络；VPS 全挂时这里也要毫秒级返回。"""
    denied, _ip = _guard(req)
    if denied:
        return denied
    try:
        return _health().get_state()
    except Exception as e:
        return _fail(e)


# 【20261124】VPS 一键诊断路由：独立模块，挂到同一个 /apps/server 前缀下。
# server_diag 只在调用时反向 import 本模块，顶层没有循环依赖。
try:
    from . import server_diag as _server_diag
    router.include_router(_server_diag.router)
except Exception:
    log("挂载诊断路由失败：%s" % traceback.format_exc())

# 【20261124】用户流量只读路由：独立模块，同样挂在 /apps/server 下。
try:
    from . import server_users as _server_users
    router.include_router(_server_users.router)
except Exception:
    log("挂载用户流量路由失败：%s" % traceback.format_exc())


PlateRegistry.register(PlateInfo(
    name="server",
    display_name="远程服务器",
    description="SSH 概览、服务控制、日志、配置、封禁与订阅",
    icon="fa-server",
    route_prefix="/apps/server",
    color="#f59e0b",
    status="active",
    module="server_panel",
), router)
