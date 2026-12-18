# -*- coding: utf-8 -*-
# plates/server_diag.py
# VPS 一键诊断（2026-11-24）
#
# 设计约束（来自 review_vps/ADV.md）：
#   * 只做本地探测：不接 Globalping / RIPE / RDAP / ping.pe 等第三方
#   * 所有网络调用都在工作线程里跑；接口用 asyncio.to_thread，事件循环不阻塞
#   * 整体 25 秒硬上限，每一步单独超时；任何一步失败都记录，不中断别的步骤
#   * 只做本机单线路观测时，不输出方向性归因；最重只到 unreachable + low
#   * SSH 自检只在 ssh=1 时手动跑，命令白名单写死在代码里，不拼接用户输入
#   * 结果写 data/server_panel/diag.json，同一台 60 秒内重复请求返回缓存
#   * 复制给 AI 的文本由后端统一脱敏：UUID、私钥、密码、token、本机 IP
from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import traceback
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "server_panel"
DIAG_FILE = DATA_DIR / "diag.json"

TOTAL_BUDGET = 25.0          # 接口整体上限
CACHE_SECONDS = 60           # 同一台 60 秒内返回缓存
TCP_TIMEOUT = 3.0
ICMP_WAIT_MS = 1000
ROUTE_MAX_HOPS = 15
ROUTE_HOP_WAIT_MS = 700
SSH_CMD_TIMEOUT = 5

# Windows 隐藏控制台窗口；和 net_diag.py 的做法一致
_CNW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0)
_SI = None
if hasattr(subprocess, "STARTUPINFO"):
    _SI = subprocess.STARTUPINFO()
    _SI.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)

# SSH 只读命令白名单。这里只放固定字符串，永远不拼接用户输入。
SSH_COMMANDS = [
    ("uname", "LC_ALL=C uname -a"),
    ("uptime", "LC_ALL=C uptime"),
    ("free", "LC_ALL=C free -m"),
    ("disk", "LC_ALL=C df -h /"),
    ("failed", "LC_ALL=C systemctl --failed --no-pager 2>&1"),
    ("listen", "LC_ALL=C ss -lntp 2>&1"),
    ("time", "LC_ALL=C timedatectl 2>&1"),
]
SINGBOX_FILE = "/etc/sing-box/config.json"

PROXY_KEYS = ("clash", "mihomo", "verge", "meta")
TUN_KEYS = ("meta", "tun", "tap")
TUN_EXCLUDE = ("teredo", "isatap", "6to4", "pseudo-interface", "wan miniport", "loopback")

_CACHE_LOCK = threading.RLock()
_CACHE = None                # {"updated": int, "servers": {sid: record}}
_RUNNING = set()             # 正在诊断的 sid
_RUNNING_LOCK = threading.RLock()
_SID_LOCKS = {}              # sid -> threading.Lock，同一台串行
_SID_LOCKS_LOCK = threading.RLock()


# ---------------- 基础工具 ----------------
def _panel():
    """server_panel 在文件末尾反过来 import 本模块，这里必须懒加载。"""
    from . import server_panel
    return server_panel


def _log(msg):
    try:
        _panel().log("[诊断] " + str(msg))
    except Exception:
        pass


def _decode(data):
    if isinstance(data, str):
        return data
    if not data:
        return ""
    for enc in ("utf-8", "mbcs", "gbk"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", "replace")


def _run(cmd, timeout):
    """带隐藏窗口和硬超时的 subprocess；返回 (rc, stdout, stderr, timed_out)。"""
    try:
        kw = dict(capture_output=True, timeout=max(0.2, float(timeout)))
        if _CNW:
            kw["creationflags"] = _CNW
        if _SI is not None:
            kw["startupinfo"] = _SI
        r = subprocess.run(cmd, **kw)
        return r.returncode, _decode(r.stdout), _decode(r.stderr), False
    except subprocess.TimeoutExpired as e:
        return -1, _decode(e.stdout or b""), _decode(e.stderr or b""), True
    except Exception as e:
        return -1, "", "%s: %s" % (e.__class__.__name__, e), False


def _ms(t0):
    return int(round((time.monotonic() - t0) * 1000))


def _left(deadline):
    return max(0.0, float(deadline) - time.monotonic())


def _parallel(fns, deadline):
    """在守护线程里并发跑一组函数，最多等到 deadline；返回同长度结果。

    超时的槽位保持 None。线程是 daemon，不会拖住解释器；每个 io 自己也有超时，
    所以最坏情况下只会多活几秒，不会无限堆积。
    """
    results = [None] * len(fns)

    def _wrap(i, fn):
        try:
            results[i] = fn()
        except Exception as e:
            results[i] = {"ok": False, "error": "%s: %s" % (e.__class__.__name__, e)}

    threads = []
    for i, fn in enumerate(fns):
        t = threading.Thread(target=_wrap, args=(i, fn), daemon=True)
        t.start()
        threads.append(t)
    end = float(deadline)
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    return results


def _is_ip(host):
    try:
        ipaddress.ip_address(str(host).strip().strip("[]"))
        return True
    except Exception:
        return False


def _is_v4(host):
    try:
        return ipaddress.ip_address(str(host).strip("[]")).version == 4
    except Exception:
        return False


def _is_v6(host):
    try:
        return ipaddress.ip_address(str(host).strip("[]")).version == 6
    except Exception:
        return False


# ---------------- 本地 ----------------
def _read_sysproxy():
    """HKCU Internet Settings：ProxyEnable / ProxyServer / AutoConfigURL。"""
    out = {"enabled": False, "server": "", "pac": ""}
    try:
        import winreg
        key = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            try:
                v, _ = winreg.QueryValueEx(k, "ProxyEnable")
                out["enabled"] = bool(v)
            except OSError:
                pass
            try:
                v, _ = winreg.QueryValueEx(k, "ProxyServer")
                out["server"] = str(v or "")
            except OSError:
                pass
            try:
                v, _ = winreg.QueryValueEx(k, "AutoConfigURL")
                out["pac"] = str(v or "")
            except OSError:
                pass
    except Exception as e:
        out["error"] = "%s: %s" % (e.__class__.__name__, e)
    return out


def _local_ips():
    ips = []
    try:
        import psutil
        for _name, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                try:
                    fam = a.family.name
                except Exception:
                    fam = ""
                if fam not in ("AF_INET", "AF_INET6"):
                    continue
                ip = str(a.address or "").split("%")[0]
                if not ip or ip.startswith("127.") or ip == "::1":
                    continue
                if ip.lower().startswith("fe80:"):
                    continue
                ips.append(ip)
    except Exception:
        pass
    return sorted(set(ips))


def _adapter_snapshot(timeout):
    """一次 PowerShell 同时取网卡和 DNS，减少进程启动次数。"""
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "$o=[ordered]@{};"
        "$o.adapters=@(Get-NetAdapter | Select-Object Name,InterfaceDescription,Status);"
        "$o.dns=@(Get-DnsClientServerAddress | Where-Object {$_.ServerAddresses.Count -gt 0} | "
        "Select-Object InterfaceAlias,AddressFamily,ServerAddresses);"
        "$o | ConvertTo-Json -Depth 4 -Compress"
    )
    rc, out, err, timed = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout)
    data = {"adapters": [], "dns": [], "error": ""}
    if timed:
        data["error"] = "PowerShell 超时"
        return data
    txt = (out or "").strip()
    if txt.startswith("{"):
        try:
            j = json.loads(txt)
            data["adapters"] = j.get("adapters") or []
            data["dns"] = j.get("dns") or []
        except Exception as e:
            data["error"] = "解析失败: %s" % e
    else:
        data["error"] = (err or out or "PowerShell 无输出").strip()[:200]
    return data


def _proxy_processes():
    procs = []
    try:
        import psutil
        for p in psutil.process_iter(["pid", "name"]):
            try:
                nm = str((p.info or {}).get("name") or "")
            except Exception:
                continue
            low = nm.lower()
            if any(k in low for k in PROXY_KEYS):
                procs.append({"pid": p.pid, "name": nm})
    except Exception as e:
        return [], "%s: %s" % (e.__class__.__name__, e)
    return procs[:8], ""


def _parse_ps_hashtable(text):
    """把 PowerShell 的 '@{pid=1; name=x}' 字符串拆回字典；不是这种格式返回 None。

    PowerShell 5.1 在某些管道/编码组合下会把对象直接格式化成
    '@{pid=18812; name=clash-verge-service.exe}'，不再是 JSON。
    这里只做兜底解析，正常路径仍然是 ConvertTo-Json 的字典。
    """
    s = str(text or "").strip()
    if not (s.startswith("@{") and s.endswith("}")):
        return None
    inner = s[2:-1]
    out = {}
    for part in re.split(r";\s*", inner):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip().lower()
        v = v.strip().strip("'\"")
        if v.lower() in ("", "none", "$null"):
            v = ""
        out[k] = v
    return out


def _as_int(v):
    try:
        return int(str(v).strip())
    except Exception:
        return v


def _norm_proxy_processes(items):
    """统一成 [{'pid': int, 'name': str}]，兼容字典和 '@{...}' 字符串。"""
    out = []
    for it in items or []:
        if isinstance(it, dict):
            d = it
        elif isinstance(it, str):
            d = _parse_ps_hashtable(it)
            if not d:
                name = it.strip()
                if name:
                    out.append({"pid": "", "name": name})
                continue
        else:
            continue
        name = str(d.get("name") or d.get("process") or "").strip()
        pid = _as_int(d.get("pid") if "pid" in d else "")
        if name:
            out.append({"pid": pid, "name": name})
    seen, res = set(), []
    for p in out:
        key = (str(p["pid"]), p["name"].lower())
        if key in seen:
            continue
        seen.add(key)
        res.append(p)
    return res[:8]


def _norm_tun_adapters(items):
    """统一成 [{'name': str, 'desc': str, 'status': str}]，兼容 '@{...}' 字符串。"""
    out = []
    for it in items or []:
        if isinstance(it, dict):
            d = it
        elif isinstance(it, str):
            d = _parse_ps_hashtable(it)
            if not d:
                name = it.strip()
                if name:
                    out.append({"name": name, "desc": "", "status": ""})
                continue
        else:
            continue
        name = str(d.get("name") or d.get("Name") or d.get("interfacealias") or d.get("InterfaceAlias") or "").strip()
        desc = str(d.get("desc") or d.get("Desc") or d.get("interfacedescription") or
                   d.get("InterfaceDescription") or d.get("description") or d.get("Description") or "").strip()
        status = str(d.get("status") or d.get("Status") or "").strip()
        if name or desc:
            out.append({"name": name or desc, "desc": desc, "status": status})
    seen, res = set(), []
    for a in out:
        key = (a["name"].lower(), a["desc"].lower(), a["status"].lower())
        if key in seen:
            continue
        seen.add(key)
        res.append(a)
    return res[:8]


def _normalize_local_result(result):
    """把缓存里可能存在的旧 '@{...}' 字符串统一成结构化字段。"""
    if not isinstance(result, dict):
        return result
    loc = result.get("local")
    if isinstance(loc, dict):
        loc["proxy_processes"] = _norm_proxy_processes(loc.get("proxy_processes"))
        loc["tun_adapters"] = _norm_tun_adapters(loc.get("tun_adapters"))
    return result


def _fmt_proc(p):
    if not isinstance(p, dict):
        p = _parse_ps_hashtable(p) or {"name": str(p)}
    name = str(p.get("name") or "").strip() or "?"
    pid = p.get("pid")
    if pid not in (None, "", 0):
        return "%s (PID %s)" % (name, pid)
    return name


def _fmt_tun(a):
    if not isinstance(a, dict):
        a = _parse_ps_hashtable(a) or {"name": str(a)}
    desc = str(a.get("desc") or "").strip()
    name = str(a.get("name") or "").strip()
    status = str(a.get("status") or "").strip()
    label = desc or name or "?"
    if status:
        return "%s（%s）" % (label, status)
    return label


def _ping(host, family, count, wait_ms, timeout):
    cmd = ["ping", "-%d" % int(family), "-n", str(int(count)), "-w", str(int(wait_ms)), str(host)]
    rc, out, err, timed = _run(cmd, timeout)
    text = out + (("\n[stderr] " + err) if err else "")
    rtts = [int(x) for x in re.findall(r"(?:时间|time)\s*[=<]\s*(\d+)\s*ms", text, re.I)]
    if not rtts:
        rtts = [int(x) for x in re.findall(r"[=<]\s*(\d+)\s*ms", text, re.I)]
    # IPv4 回复行带 TTL，IPv6 回复行没有 TTL；两样都算，避免把 v6 判成丢包
    ttl_hits = len(re.findall(r"\bTTL[=\s]*\d+", text, re.I))
    replies = max(len(rtts), ttl_hits)
    loss = 100
    m = re.search(r"\((\d+)%\s*(?:丢失|loss)", text, re.I)
    if m:
        loss = int(m.group(1))
    elif replies:
        loss = int(round((1.0 - float(replies) / max(1, count)) * 100))
    ok = (not timed) and replies > 0
    return {
        "ok": bool(ok),
        "sent": int(count),
        "received": int(replies),
        "loss_pct": int(loss),
        "rtt_ms": (min(rtts) if rtts else None),
        "timed_out": bool(timed),
        "raw": text.strip()[-400:],
    }


def _collect_local(deadline):
    t0 = time.monotonic()
    procs, proc_err = _proxy_processes()
    # 网卡 / DNS 与两个国内对照 ping 并行，省掉 1–2 秒
    fns = [
        lambda: _adapter_snapshot(max(0.8, min(5.0, _left(deadline)))),
        lambda: _ping("223.5.5.5", 4, 1, ICMP_WAIT_MS, max(1.0, min(3.0, _left(deadline)))),
        lambda: _ping("2400:3200::1", 6, 1, ICMP_WAIT_MS, max(1.0, min(3.0, _left(deadline)))),
    ]
    res = _parallel(fns, min(deadline, time.monotonic() + 6.0))
    snap = res[0] if isinstance(res[0], dict) and "adapters" in res[0] else {"adapters": [], "dns": [], "error": "网卡读取失败"}
    p4 = res[1] if isinstance(res[1], dict) and "received" in res[1] else {"ok": False, "error": "ping 未完成"}
    p6 = res[2] if isinstance(res[2], dict) and "received" in res[2] else {"ok": False, "error": "ping 未完成"}

    tun = []
    tun_up = False
    up_names = set()
    for a in snap.get("adapters") or []:
        if not isinstance(a, dict):
            continue
        name = str(a.get("Name") or "")
        status = str(a.get("Status") or "")
        if status.lower() == "up":
            up_names.add(name)
        desc = str(a.get("InterfaceDescription") or "")
        low = (name + " " + desc).lower()
        if any(x in low for x in TUN_EXCLUDE):
            continue
        if any(k in low for k in TUN_KEYS):
            tun.append({"name": name, "desc": desc, "status": status})
            if status.lower() == "up":
                tun_up = True

    dns4, dns6 = [], []
    for d in snap.get("dns") or []:
        if not isinstance(d, dict):
            continue
        alias = str(d.get("InterfaceAlias") or "")
        # 只取活动网卡的 DNS；断开的 TAP/Teredo 会塞 fec0: 假地址，不能当当前 DNS
        if up_names and alias and alias not in up_names:
            continue
        servers = d.get("ServerAddresses") or []
        if not isinstance(servers, list):
            servers = [servers]
        fam = d.get("AddressFamily")
        # Windows AddressFamily：2 = IPv4，23 = IPv6
        target = dns4 if str(fam) in ("2", "IPv4") else dns6
        for s in servers:
            s = str(s or "")
            if s and s not in target:
                target.append(s)

    procs = _norm_proxy_processes(procs)
    tun = _norm_tun_adapters(tun)

    out = {
        "proxy_processes": procs,
        "proxy_process_error": proc_err,
        "tun_adapters": tun,
        "tun_up": bool(tun_up),
        "sysproxy": _read_sysproxy(),
        "dns": {"v4": dns4, "v6": dns6},
        "adapters_error": snap.get("error") or "",
        "ips": _local_ips(),
        "ping_v4": p4,
        "ping_v6": p6,
        "elapsed_ms": _ms(t0),
    }
    return out


# ---------------- 目标 ----------------
def _resolve(host, deadline):
    t0 = time.monotonic()
    out = {"v4": [], "v6": [], "source": "literal", "error": "", "elapsed_ms": 0}
    if _is_ip(host):
        ip = str(host).strip("[]")
        out["v4" if _is_v4(ip) else "v6"] = [ip]
        return out
    out["source"] = "dns"
    box = {}

    def _do():
        try:
            infos = socket.getaddrinfo(str(host), None, proto=socket.IPPROTO_TCP)
            v4, v6 = [], []
            for info in infos:
                ip = str(info[4][0]).split("%")[0]
                if _is_v4(ip) and ip not in v4:
                    v4.append(ip)
                elif _is_v6(ip) and ip not in v6:
                    v6.append(ip)
            box["v4"] = v4
            box["v6"] = v6
        except Exception as e:
            box["error"] = "%s: %s" % (e.__class__.__name__, e)

    t = threading.Thread(target=_do, daemon=True)
    t.start()
    t.join(max(0.1, min(2.0, _left(deadline))))
    if t.is_alive():
        out["error"] = "解析超时（2 秒）"
    elif box.get("error"):
        out["error"] = box["error"]
    else:
        out["v4"] = box.get("v4") or []
        out["v6"] = box.get("v6") or []
    out["elapsed_ms"] = _ms(t0)
    return out


def _tcp(addr, port, timeout):
    t0 = time.monotonic()
    fam = socket.AF_INET6 if _is_v6(addr) else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM)
    s.settimeout(max(0.3, float(timeout)))
    try:
        s.connect((str(addr), int(port)))
        return {"ok": True, "ms": _ms(t0), "error": ""}
    except socket.timeout:
        return {"ok": False, "ms": _ms(t0), "error": "超时"}
    except ConnectionRefusedError:
        return {"ok": False, "ms": _ms(t0), "error": "拒绝"}
    except OSError as e:
        code = getattr(e, "winerror", None)
        if code in (10051, 10065, 10049):
            msg = "不可达"
        elif code in (10054,):
            msg = "重置"
        elif code in (10060,):
            msg = "超时"
        else:
            msg = str(e)[:60] or e.__class__.__name__
        return {"ok": False, "ms": _ms(t0), "error": msg}
    finally:
        try:
            s.close()
        except Exception:
            pass


def _decode_cert(der):
    """用标准库把 DER 证书转成 subject/issuer/有效期。"""
    info = {"subject": "", "issuer": "", "not_before": "", "not_after": "", "days_left": None}
    if not der:
        return info
    path = ""
    try:
        fd, path = tempfile.mkstemp(prefix="jm-diag-", suffix=".pem")
        with os.fdopen(fd, "wb") as f:
            f.write(ssl.DER_cert_to_PEM_cert(der).encode("ascii"))
        d = ssl._ssl._test_decode_cert(path)  # noqa: SLF001  标准库稳定的私用入口
        def _name(seq):
            parts = []
            for rdn in seq or []:
                for k, v in rdn:
                    if k in ("commonName", "organizationName"):
                        parts.append("%s=%s" % (k, v))
            return ", ".join(parts)
        info["subject"] = _name(d.get("subject"))
        info["issuer"] = _name(d.get("issuer"))
        info["not_before"] = d.get("notBefore") or ""
        info["not_after"] = d.get("notAfter") or ""
        try:
            end = ssl.cert_time_to_seconds(d.get("notAfter") or "")
            info["days_left"] = int((end - time.time()) // 86400)
        except Exception:
            pass
    except Exception as e:
        info["error"] = "%s: %s" % (e.__class__.__name__, e)
    finally:
        if path:
            try:
                os.unlink(path)
            except Exception:
                pass
    return info


def _tls(addr, port, sni, timeout):
    t0 = time.monotonic()
    s = None
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        fam = socket.AF_INET6 if _is_v6(addr) else socket.AF_INET
        raw = socket.socket(fam, socket.SOCK_STREAM)
        raw.settimeout(max(0.5, float(timeout)))
        raw.connect((str(addr), int(port)))
        s = ctx.wrap_socket(raw, server_hostname=(sni or None))
        info = _decode_cert(s.getpeercert(binary_form=True))
        try:
            cipher = s.cipher()
            info["protocol"] = s.version() or ""
            info["cipher"] = (cipher[0] if cipher else "")
        except Exception:
            pass
        info.update({"ok": True, "ms": _ms(t0), "port": int(port), "error": ""})
        return info
    except socket.timeout:
        return {"ok": False, "ms": _ms(t0), "port": int(port), "error": "握手超时"}
    except ssl.SSLError as e:
        return {"ok": False, "ms": _ms(t0), "port": int(port), "error": "TLS: %s" % (str(e)[:80])}
    except OSError as e:
        return {"ok": False, "ms": _ms(t0), "port": int(port),
                "error": str(e)[:80] or e.__class__.__name__}
    finally:
        try:
            if s is not None:
                s.close()
        except Exception:
            pass


_IPV4_RE = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}")
_IPV6_RE = re.compile(r"(?:[0-9a-fA-F]{1,4}:){2,}[0-9a-fA-F:]*")


def _parse_tracert(text, family):
    hops = []
    for line in (text or "").splitlines():
        m = re.match(r"^\s*(\d+)\s+(.+)$", line)
        if not m:
            continue
        n = int(m.group(1))
        rest = m.group(2)
        ips = _IPV6_RE.findall(rest) if family == 6 else _IPV4_RE.findall(rest)
        ip = ips[0].rstrip(":") if ips else ""
        rtts = [int(x) for x in re.findall(r"(\d+)\s*(?:ms|毫秒)", rest, re.I)]
        if ip:
            hops.append({"n": n, "ip": ip, "rtt_ms": (min(rtts) if rtts else None)})
        elif "*" in rest:
            hops.append({"n": n, "ip": "", "rtt_ms": None})
    return hops


def _same_ip(a, b):
    try:
        return ipaddress.ip_address(str(a).strip("[]")) == ipaddress.ip_address(str(b).strip("[]"))
    except Exception:
        return str(a).lower() == str(b).lower()


def _tracert(target, family, deadline):
    t0 = time.monotonic()
    timeout = max(2.0, min(15.0, _left(deadline)))
    cmd = ["tracert", "-%d" % int(family), "-d", "-h", str(ROUTE_MAX_HOPS),
           "-w", str(ROUTE_HOP_WAIT_MS), str(target)]
    rc, out, err, timed = _run(cmd, timeout)
    text = out + (("\n[stderr] " + err) if err else "")
    hops = _parse_tracert(text, family)
    responding = [h for h in hops if h.get("ip")]
    last = responding[-1]["ip"] if responding else ""
    reached = bool(last) and _same_ip(last, target)
    return {
        "target": str(target),
        "family": int(family),
        "hops": hops,
        "responding": len(responding),
        "last_ip": last,
        "reached": reached,
        "total_hops": (max([h["n"] for h in hops]) if hops else 0),
        "timed_out": bool(timed),
        "rc": int(rc),
        "elapsed_ms": _ms(t0),
        "raw_tail": text.strip()[-500:],
    }


def _collect_target(host, port, resolved, deadline, host6=None):
    t0 = time.monotonic()
    v4 = (resolved.get("v4") or [None])[0]
    v6 = (resolved.get("v6") or [None])[0]
    ports = []
    for p in (port, 22, 443, 80):
        try:
            p = int(p)
        except Exception:
            continue
        if 0 < p <= 65535 and p not in ports:
            ports.append(p)

    jobs = []          # (kind, key, fn)
    timeout_common = max(0.5, min(TCP_TIMEOUT, _left(deadline) - 0.3))

    for fam, addr in (("v4", v4), ("v6", v6)):
        if not addr:
            continue
        jobs.append(("icmp", fam, lambda a=addr: _ping(a, 4 if _is_v4(a) else 6, 2,
                                                      ICMP_WAIT_MS, max(1.0, min(4.0, _left(deadline))))))
        for p in ports:
            jobs.append(("tcp", "%s:%s" % (fam, p),
                         lambda a=addr, pp=p: _tcp(a, pp, timeout_common)))

    # TLS：优先配置端口（443/2356），否则测 443；v4 / v6 分开握手。
    tls_port = int(port) if int(port) in (443, 2356) else 443
    tls = {"tested": False, "port": tls_port, "reason": "", "v4": None, "v6": None}
    if tls_port:
        sni4 = None if _is_ip(host) else str(host)
        sni6 = None if _is_ip(host6 or host) else str(host6 or host)
        tls_keys, tls_fns = [], []
        for fam, addr, sni in (("v4", v4, sni4), ("v6", v6, sni6)):
            if not addr:
                tls[fam] = {"ok": False, "skipped": "无 %s 地址" % fam.upper(), "port": tls_port}
                continue
            tls_keys.append(fam)
            tls_fns.append(lambda a=addr, pp=tls_port, s=sni: _tls(
                a, pp, s, max(0.8, min(3.0, _left(deadline)))))
        if tls_fns:
            vals = _parallel(tls_fns, min(deadline, time.monotonic() + 4.0))
            for fam, val in zip(tls_keys, vals):
                tls[fam] = val if isinstance(val, dict) else {
                    "ok": False, "error": "未完成", "port": tls_port}
            tls["tested"] = True
            primary = tls.get("v4") if v4 else tls.get("v6")
            if isinstance(primary, dict):
                for k in ("ok", "ms", "subject", "issuer", "not_before", "not_after",
                          "days_left", "protocol", "cipher", "error"):
                    if k in primary:
                        tls[k] = primary[k]
                tls["family"] = "v4" if v4 else "v6"
        else:
            tls["reason"] = "没有可用的目标地址"

    fns = [j[2] for j in jobs]
    results = _parallel(fns, min(deadline, time.monotonic() + 5.0))

    icmp = {"v4": {"ok": False, "skipped": "无 IPv4 地址"},
            "v6": {"ok": False, "skipped": "无 IPv6 地址"}}
    tcp = {"v4": {}, "v6": {}}
    for (kind, key, _fn), val in zip(jobs, results):
        if kind == "icmp":
            icmp[key] = val if isinstance(val, dict) else {"ok": False, "error": "未完成"}
        elif kind == "tcp":
            fam, p = key.split(":", 1)
            tcp[fam][p] = val if isinstance(val, dict) else {"ok": False, "error": "未完成"}
    for fam, addr in (("v4", v4), ("v6", v6)):
        if not addr:
            for p in ports:
                tcp[fam][str(p)] = {"ok": False, "skipped": "无 %s 地址" % fam.upper()}

    return {
        "port": int(port),
        "ports": ports,
        "resolved": resolved,
        "icmp": icmp,
        "tcp": tcp,
        "tls": tls,
        "elapsed_ms": _ms(t0),
    }


# ---------------- SSH 自检 ----------------
def _clip(text, limit=8192, max_lines=200):
    text = str(text or "")
    lines = text.splitlines()
    truncated = len(lines) > max_lines
    text = "\n".join(lines[:max_lines])
    if len(text) > limit:
        text = text[:limit]
        truncated = True
    if truncated:
        text += "\n…（输出已截断：最多 %d 行 / %d 字节）" % (max_lines, limit)
    return text


def _collect_ssh(sid, deadline):
    t0 = time.monotonic()
    out = {"ran": True, "ok": False, "error": "", "error_type": "", "commands": [], "elapsed_ms": 0}
    rem = _left(deadline)
    if rem < 1.5:
        out["ran"] = False
        out["skipped"] = "剩余时间不足，未运行 SSH 自检"
        return out
    p = _panel()
    try:
        p._clear_conn_cooldown(sid)
        conn = p.get_conn(sid)
    except Exception as e:
        out["error"] = "%s: %s" % (e.__class__.__name__, str(e)[:300])
        out["error_type"] = e.__class__.__name__
        out["elapsed_ms"] = _ms(t0)
        return out

    connected = False
    for label, cmd in SSH_COMMANDS:
        rem = _left(deadline)
        if rem < 0.8:
            out["commands"].append({"label": label, "cmd": cmd, "ok": False,
                                    "skipped": "时间用尽", "elapsed_ms": 0})
            continue
        ct0 = time.monotonic()
        try:
            rc, so, se = conn.run(cmd, timeout=int(max(1, min(SSH_CMD_TIMEOUT, rem))))
        except Exception as e:
            out["commands"].append({"label": label, "cmd": cmd, "ok": False,
                                    "error": "%s: %s" % (e.__class__.__name__, str(e)[:300]),
                                    "elapsed_ms": _ms(ct0)})
            if not out["error"]:
                out["error"] = "%s: %s" % (e.__class__.__name__, str(e)[:300])
                out["error_type"] = e.__class__.__name__
            break
        connected = True
        item = {"label": label, "cmd": cmd, "ok": rc == 0, "rc": int(rc),
                "elapsed_ms": _ms(ct0),
                "stdout": _clip(so), "stderr": _clip(se)}
        out["commands"].append(item)
        if label == "uname" and rc == 0:
            out["ok"] = True

    # sing-box 配置检查：只有文件存在才跑，仍然是固定命令
    rem = _left(deadline)
    if connected and rem >= 1.0:
        ct0 = time.monotonic()
        try:
            rc, so, se = conn.run("test -f %s && echo YES || echo NO" % SINGBOX_FILE,
                                  timeout=int(max(1, min(SSH_CMD_TIMEOUT, rem))))
            exists = "YES" in (so or "")
            out["commands"].append({"label": "singbox_file", "cmd": "test -f %s" % SINGBOX_FILE,
                                    "ok": rc == 0, "rc": int(rc),
                                    "stdout": _clip(so), "stderr": _clip(se),
                                    "elapsed_ms": _ms(ct0)})
            rem = _left(deadline)
            if exists and rem >= 1.0:
                ct0 = time.monotonic()
                cmd = "LC_ALL=C sing-box check -c %s 2>&1" % SINGBOX_FILE
                rc, so, se = conn.run(cmd, timeout=int(max(1, min(SSH_CMD_TIMEOUT, rem))))
                out["commands"].append({"label": "singbox_check", "cmd": cmd,
                                        "ok": rc == 0, "rc": int(rc),
                                        "stdout": _clip(so), "stderr": _clip(se),
                                        "elapsed_ms": _ms(ct0)})
        except Exception as e:
            out["commands"].append({"label": "singbox", "cmd": "sing-box 检查",
                                    "ok": False,
                                    "error": "%s: %s" % (e.__class__.__name__, str(e)[:200]),
                                    "elapsed_ms": _ms(ct0)})

    if out["ok"]:
        out["error"] = ""
        out["error_type"] = ""
    out["elapsed_ms"] = _ms(t0)
    return out


# ---------------- 结论引擎 ----------------
def _down(conf):
    return {"high": "medium", "medium": "low", "low": "low"}.get(conf, "low")


def _fmt_ms(v):
    return "—" if v is None else ("%d ms" % int(v))


def _family_label(fam):
    return "IPv4" if fam == "v4" else "IPv6"


def _port_text(tcp, ports):
    ok = []
    bad = []
    for p in ports:
        v = tcp.get(str(p)) or {}
        if v.get("ok"):
            ok.append("%s（%s）" % (p, _fmt_ms(v.get("ms"))))
        elif v.get("skipped"):
            continue
        else:
            bad.append("%s %s" % (p, v.get("error") or "失败"))
    parts = []
    if ok:
        parts.append("可达 " + "、".join(ok))
    if bad:
        parts.append("失败 " + "、".join(bad))
    return "；".join(parts) if parts else "无结果"


def _judge(d):
    loc = d.get("local") or {}
    tgt = d.get("target") or {}
    rt = d.get("route") or {}
    ss = d.get("ssh") or {}
    tcp4 = (tgt.get("tcp") or {}).get("v4") or {}
    tcp6 = (tgt.get("tcp") or {}).get("v6") or {}
    ports = tgt.get("ports") or []
    cfg = str(tgt.get("port") or "")
    i4 = bool(((tgt.get("icmp") or {}).get("v4") or {}).get("ok"))
    i6 = bool(((tgt.get("icmp") or {}).get("v6") or {}).get("ok"))
    l4 = bool((loc.get("ping_v4") or {}).get("ok"))
    l6 = bool((loc.get("ping_v6") or {}).get("ok"))
    ok4 = [p for p in ports if (tcp4.get(str(p)) or {}).get("ok")]
    ok6 = [p for p in ports if (tcp6.get(str(p)) or {}).get("ok")]
    ssh_ok = bool(ss.get("ok"))
    ssh_ran = bool(ss.get("ran"))
    ssh_port_ok = bool((tcp4.get(cfg) or {}).get("ok") or (tcp6.get(cfg) or {}).get("ok"))
    resolved = tgt.get("resolved") or {}
    families = []
    if resolved.get("v4"):
        families.append("ipv4")
    if resolved.get("v6"):
        families.append("ipv6")

    ev, sug, unk, contra = [], [], [], []
    conf = "medium"
    scope = list(families)
    verdict = "unreachable"

    # ---- 证据 ----
    ev.append("本机 IPv4 → 223.5.5.5：%s（%s）" % (
        "通" if l4 else "不通", _fmt_ms((loc.get("ping_v4") or {}).get("rtt_ms"))))
    ev.append("本机 IPv6 → 2400:3200::1：%s（%s）" % (
        "通" if l6 else "不通", _fmt_ms((loc.get("ping_v6") or {}).get("rtt_ms"))))
    if resolved.get("v4"):
        ev.append("目标 IPv4 ICMP：%s（%s/%s 回包，%s）" % (
            "通" if i4 else "不通",
            ((tgt.get("icmp") or {}).get("v4") or {}).get("received", 0),
            ((tgt.get("icmp") or {}).get("v4") or {}).get("sent", 2),
            _fmt_ms(((tgt.get("icmp") or {}).get("v4") or {}).get("rtt_ms"))))
    if resolved.get("v6"):
        ev.append("目标 IPv6 ICMP：%s（%s/%s 回包，%s）" % (
            "通" if i6 else "不通",
            ((tgt.get("icmp") or {}).get("v6") or {}).get("received", 0),
            ((tgt.get("icmp") or {}).get("v6") or {}).get("sent", 2),
            _fmt_ms(((tgt.get("icmp") or {}).get("v6") or {}).get("rtt_ms"))))
    if resolved.get("v4"):
        ev.append("目标 IPv4 TCP：%s" % _port_text(tcp4, ports))
    if resolved.get("v6"):
        ev.append("目标 IPv6 TCP：%s" % _port_text(tcp6, ports))
    for fam in ("v4", "v6"):
        r = rt.get(fam) or {}
        if r:
            if r.get("last_ip"):
                ev.append("%s 路由最后响应：%s（第 %s 跳）%s" % (
                    _family_label(fam), r.get("last_ip"),
                    next((h["n"] for h in reversed(r.get("hops") or []) if h.get("ip")), "?"),
                    "，已到达目标" if r.get("reached") else "，未到达目标"))
            else:
                ev.append("%s 路由：没有收到任何中间跳的响应%s" % (
                    _family_label(fam), "（探测超时）" if r.get("timed_out") else ""))
    if ssh_ran:
        if ssh_ok:
            uname = ""
            for c in ss.get("commands") or []:
                if c.get("label") == "uname" and c.get("stdout"):
                    uname = c["stdout"].strip().splitlines()[0]
                    break
            ev.append("SSH 自检成功%s" % (("：" + uname[:160]) if uname else ""))
        else:
            ev.append("SSH 自检失败：%s" % (ss.get("error") or "未取得有效输出"))
    else:
        ev.append("SSH 自检未运行")
    if loc.get("proxy_processes"):
        ev.append("本机代理进程：%s" % "、".join(
            _fmt_proc(p) for p in loc["proxy_processes"]))
    sp = loc.get("sysproxy") or {}
    if sp.get("enabled"):
        ev.append("系统代理已开启：%s" % (sp.get("server") or "已启用"))
    if sp.get("pac"):
        ev.append("PAC 仍配置：%s" % sp.get("pac"))
    if loc.get("tun_adapters"):
        ev.append("TUN 网卡：%s" % "、".join(
            _fmt_tun(a) for a in loc["tun_adapters"]))

    # ---- 判定 ----
    target_any = i4 or i6 or bool(ok4) or bool(ok6) or ssh_ok
    local_dead = (not l4) and (not l6)

    if local_dead and not target_any:
        verdict = "local_issue"
        conf = "high"
        scope = ["local"]
    elif ssh_port_ok and not ssh_ok and ssh_ran:
        # 管理端口能建立 TCP，说明主机在线；认证/自检失败是独立问题
        verdict = "port_filtered"
        conf = "high" if (ok4 or ok6) else "medium"
        scope = ["ssh"] + (["port"] if not (ok4 or ok6) else [])
    elif ssh_port_ok and not ssh_ok and not ssh_ran:
        # 配置端口（管理口）可达，但没有跑 SSH 自检
        service_ok = [p for p in (ok4 + ok6) if str(p) != cfg and p in (443, 80)]
        if service_ok:
            verdict = "ok"
            conf = "high"
            scope = []
        else:
            verdict = "port_filtered"
            conf = "medium"
            scope = ["port"]
    elif ssh_ok:
        svc_ok = [p for p in (ok4 + ok6) if str(p) != cfg and p in (443, 80)]
        if svc_ok:
            verdict = "ok"
            conf = "high"
            scope = []
        else:
            refused = any(
                (tcp4.get(str(p)) or {}).get("error") == "拒绝" or
                (tcp6.get(str(p)) or {}).get("error") == "拒绝"
                for p in ports if str(p) != cfg)
            verdict = "port_filtered"
            conf = "high" if refused else "medium"
            scope = ["port"]
    elif target_any:
        verdict = "port_filtered"
        conf = "medium"
        scope = list(families) + ["port"]
        if (not i4) and resolved.get("v4"):
            scope = list(dict.fromkeys(scope + ["ipv4"]))
    else:
        r4 = rt.get("v4") or {}
        r6 = rt.get("v6") or {}
        broke4 = bool(r4.get("last_ip")) and not r4.get("reached")
        broke6 = bool(r6.get("last_ip")) and not r6.get("reached")
        if broke4 or broke6:
            verdict = "server_down"
            conf = "medium"
            scope = list(families)
        else:
            verdict = "unreachable"
            conf = "low"
            scope = list(families) + ["port"]

    # ---- 矛盾证据 ----
    if i4 and not l4:
        contra.append("本机 IPv4 国内对照不通，但目标 IPv4 有 ICMP 回应；说明本机 IPv4 并非完全不可用")
    if i6 and not l6:
        contra.append("本机 IPv6 国内对照不通，但目标 IPv6 有 ICMP 回应；说明本机 IPv6 并非完全不可用")
    r4 = rt.get("v4") or {}
    r6 = rt.get("v6") or {}
    if r4.get("reached") and not i4:
        contra.append("IPv4 路由最后一跳到达目标，但 ICMP 无响应；可能目标过滤 ICMP，不能据此判定主机宕机")
    if r6.get("reached") and not i6:
        contra.append("IPv6 路由最后一跳到达目标，但 ICMP 无响应；可能目标过滤 ICMP")
    if ssh_port_ok and not ssh_ok and ssh_ran:
        unk.append("SSH 端口可以建立 TCP，但自检没有成功；管理面在线，问题在认证/命令/超时")
    if (not i4) and l4 and r4.get("last_ip") and not r4.get("reached") and (ok4 or ok6):
        contra.append("IPv4 ICMP 不通但 TCP 有端口可达；ICMP 被过滤或限速")
    for c in contra:
        unk.append("矛盾证据：" + c)
    for _c in contra:
        conf = _down(conf)

    # ---- 未测 / 不知道 ----
    tcp_all = []
    for fam in ("v4", "v6"):
        for p, v in ((tgt.get("tcp") or {}).get(fam) or {}).items():
            if isinstance(v, dict) and not v.get("skipped"):
                tcp_all.append(v)
    tcp_vals = [v for v in tcp_all if not v.get("ok")]
    tcp_all_failed = bool(tcp_all) and len(tcp_vals) == len(tcp_all)
    tcp_word = "全部超时" if tcp_vals and all(v.get("error") == "超时" for v in tcp_vals) else "全部失败"
    if verdict != "ok":
        unk.append("缺少第二线路，无法判断是否为方向性不可达；只有本机一条线路，无法区分方向不可达和服务器故障")
    if not ssh_ok:
        unk.append("没有取得服务器内部状态（SSH 未运行或失败），无法确认进程、监听端口和防火墙")
    if tcp_all_failed and (i4 or i6):
        unk.append("ICMP 有响应但 TCP 全部失败：可能是目标防火墙/上游 ACL 过滤，也可能是服务没起；未登录服务器无法区分")
    if not (tgt.get("tls") or {}).get("tested"):
        unk.append((tgt.get("tls") or {}).get("reason") or "未做 TLS 测试")
    if loc.get("tun_up"):
        unk.append("本机存在活动 TUN 网卡，TCP 探测可能经代理转发，不能完全代表物理线路直连")
    if (loc.get("sysproxy") or {}).get("enabled"):
        unk.append("系统代理已开启；本次 TCP 探测绕过 WinINET/PAC，但浏览器路径可能不同")
    if verdict in ("unreachable", "server_down") and not ssh_ran:
        unk.append("未运行深度诊断（ssh=1），SSH 不可用本身也是独立状态：管理面不可达不等于服务器宕机")

    # ---- 摘要 ----
    icmp4 = (tgt.get("icmp") or {}).get("v4") or {}
    icmp6 = (tgt.get("icmp") or {}).get("v6") or {}
    if l4 and l6:
        local_txt = "本机线路正常"
    else:
        local_txt = "本机国内对照异常（IPv4 %s，IPv6 %s）" % (
            "通" if l4 else "不通", "通" if l6 else "不通")
    if verdict == "local_issue":
        summary = "本机网络异常：IPv4 和 IPv6 国内对照目标都不通，先修本机网络再看服务器。"
    elif verdict == "ok":
        if ssh_ok:
            summary = "服务器正常：SSH 可用，业务端口 %s 可达。" % "、".join(
                str(p) for p in sorted(set(ok4 + ok6) - {tgt.get("port")}))
        else:
            summary = "服务器正常：管理端口 %s 可达，业务端口 %s 可达；未运行 SSH 自检。" % (
                cfg, "、".join(str(p) for p in sorted(set(ok4 + ok6) - {tgt.get("port")})))
    elif ssh_ok:
        bad = [str(p) for p in ports if str(p) != cfg]
        summary = "管理面正常（SSH 可用），但业务端口 %s 不可达；服务器本身在线。" % "/".join(bad)
    elif ssh_port_ok and not ssh_ok and not ssh_ran:
        bad = [str(p) for p in ports if str(p) != cfg and p not in (ok4 + ok6)]
        summary = "服务器在线：管理端口 %s 能建立 TCP；未运行 SSH 自检；业务端口 %s 不可达。" % (
            cfg, "/".join(bad) if bad else "全部可达")
    elif ssh_port_ok and not ssh_ok:
        summary = "服务器在线：管理端口 %s 能建立 TCP，但 SSH 自检失败（%s）。" % (
            cfg, (ss.get("error_type") or ss.get("error") or "未知原因")[:60])
    elif target_any:
        if i4 and not (ok4 or ok6):
            summary = "管理面不可达：IPv4 ICMP 有回应（%s），但 TCP %s %s；%s。" % (
                _fmt_ms(icmp4.get("rtt_ms")), "/".join(str(p) for p in ports), tcp_word, local_txt)
        elif i6 and not (ok4 or ok6):
            summary = "管理面不可达：IPv6 ICMP 有回应，但 TCP 全部失败；%s。" % local_txt
        elif ok4 or ok6:
            summary = "部分端口不可达：可达 %s，失败 %s；服务器在线但不完整；%s。" % (
                "、".join(str(p) for p in sorted(set(ok4 + ok6))),
                "、".join(str(p) for p in ports if p not in set(ok4 + ok6)), local_txt)
        else:
            summary = "目标有响应，但 TCP 端口%s；%s。" % (tcp_word, local_txt)
    elif verdict == "server_down":
        last = (r4.get("last_ip") or r6.get("last_ip") or "")
        summary = "服务器疑似离线：ICMP 无响应、TCP %s，路由在到达前中断（最后响应 %s）；%s。" % (tcp_word, last, local_txt)
    else:
        v6txt = "IPv6 不可达" if resolved.get("v6") and not i6 else "IPv6 无地址/未测"
        summary = "目标无响应：IPv4 ICMP %s、TCP %s，%s；%s，无法判断是服务器还是路径。" % (
            "有回应" if i4 else "不通", tcp_word, v6txt, local_txt)

    # ---- 建议 ----
    if verdict == "local_issue":
        sug += [
            "先确认本机能打开国内网站；重启网卡/路由器后再测一次。",
            "检查本机 DNS、Clash/TUN、系统代理和 PAC，再重新诊断。",
            "换手机热点（最好另一家运营商）跑一次，确认是否本机出口问题。",
        ]
    elif verdict == "ok":
        sug.append("无需处理；需要看服务细节时再运行深度诊断。")
    else:
        if verdict in ("unreachable", "server_down"):
            sug += [
                "打开商家控制台/VNC，确认电源、系统状态和是否欠费/维护。",
                "用手机热点（最好另一家运营商）再跑一次诊断，区分本机出口和服务器侧问题。",
            ]
        if verdict == "port_filtered":
            sug += [
                "能进 SSH 时检查 `ss -lntp`、`systemctl status sing-box nginx` 和防火墙规则，确认端口在监听。",
                "从服务器本机执行 `curl -k https://127.0.0.1:端口`，区分服务没起和上游 ACL。",
            ]
        if ssh_ran and not ssh_ok:
            sug.append("检查 SSH 密钥/用户/端口和 known_hosts；认证失败不要自动重试，避免触发 fail2ban。")
        if loc.get("tun_up") or (loc.get("sysproxy") or {}).get("enabled"):
            sug.append("临时关闭 Clash TUN/系统代理后再测一次，区分代理链路和物理线路。")
        sug.append("需要服务器侧证据时，在详情页点「深度诊断」运行只读 SSH 自检。")

    # 去重并限长
    def _dedup(seq, n):
        out = []
        for x in seq:
            x = str(x).strip()
            if x and x not in out:
                out.append(x)
        return out[:n]

    level = "ok" if verdict == "ok" else ("warn" if verdict in ("port_filtered", "local_issue") else "err")
    return {
        "summary": summary,
        "confidence": conf,
        "scope": list(dict.fromkeys([s for s in scope if s])),
        "verdict": verdict,
        "level": level,
        "evidence": _dedup(ev, 20),
        "suggestions": _dedup(sug, 6),
        "unknown": _dedup(unk, 14),
    }


# ---------------- 缓存 ----------------
def _load_cache_locked():
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    _CACHE = {"updated": 0, "servers": {}}
    try:
        if DIAG_FILE.exists():
            with io.open(DIAG_FILE, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                _CACHE["updated"] = int(d.get("updated") or 0)
                if isinstance(d.get("servers"), dict):
                    _CACHE["servers"] = d["servers"]
                    for rec in _CACHE["servers"].values():
                        if isinstance(rec, dict):
                            _normalize_local_result(rec.get("result"))
    except Exception as e:
        _log("读取 diag.json 失败，按空缓存重来：%r" % (e,))
    return _CACHE


def _save_cache_locked():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        c = _load_cache_locked()
        c["updated"] = int(time.time())
        tmp = str(DIAG_FILE) + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(c, ensure_ascii=False, indent=1))
        os.replace(tmp, DIAG_FILE)
    except Exception as e:
        _log("写 diag.json 失败：%r" % (e,))


def _get_cached(sid, ssh, force=False):
    if force:
        return None
    now = time.time()
    with _CACHE_LOCK:
        c = _load_cache_locked()
        rec = (c.get("servers") or {}).get(str(sid))
        if not isinstance(rec, dict):
            return None
        try:
            ts = int(rec.get("ts") or 0)
        except Exception:
            ts = 0
        if now - ts > CACHE_SECONDS:
            return None
        if int(rec.get("ssh") or 0) < int(ssh or 0):
            return None
        return rec


def _sid_lock(sid):
    key = str(sid)
    with _SID_LOCKS_LOCK:
        if key not in _SID_LOCKS:
            _SID_LOCKS[key] = threading.Lock()
        return _SID_LOCKS[key]


# ---------------- 主流程 ----------------
def run_diag(sid, ssh=0, force=False):
    """同步执行；调用方用 asyncio.to_thread，事件循环不被阻塞。"""
    p = _panel()
    s = p.find_server(sid)
    if not s:
        return {"ok": False, "id": sid, "error": "没有这台服务器: %s" % sid}

    cached = _get_cached(sid, ssh, force)
    if cached:
        return {"ok": True, "id": sid, "cached": True, "ts": cached.get("ts"),
                "elapsed_ms": 0, "result": cached.get("result")}

    lock = _sid_lock(sid)
    if not lock.acquire(timeout=TOTAL_BUDGET + 1.0):
        cached = _get_cached(sid, ssh, force=True)
        return {"ok": True, "id": sid, "cached": True, "ts": (cached or {}).get("ts"),
                "elapsed_ms": 0, "busy": True,
                "result": (cached or {}).get("result")}
    try:
        # 排队等待期间可能已经有人跑完，再看一次缓存
        cached = _get_cached(sid, ssh, force)
        if cached:
            return {"ok": True, "id": sid, "cached": True, "ts": cached.get("ts"),
                    "elapsed_ms": 0, "result": cached.get("result")}

        with _RUNNING_LOCK:
            _RUNNING.add(str(sid))
        t0 = time.monotonic()
        deadline = t0 + TOTAL_BUDGET
        timeline = []

        def stage(name, fn):
            st = time.monotonic()
            start_ms = _ms(t0)
            try:
                val = fn()
            except Exception as e:
                val = {"error": "%s: %s" % (e.__class__.__name__, e)}
                _log("阶段 %s 失败：%s" % (name, traceback.format_exc()))
            timeline.append({"step": name, "start_ms": start_ms, "ms": _ms(st),
                             "ok": not (isinstance(val, dict) and val.get("error"))})
            return val

        local = stage("本地环境", lambda: _collect_local(min(deadline, t0 + 9.0)))

        def _resolve_all():
            h4 = s.get("host") or ""
            h6 = s.get("host6") or ""
            r = _resolve(h4, min(deadline, time.monotonic() + 2.5))
            r["v4_source"] = h4
            r["v6_source"] = h6 or h4
            if h6:
                r6 = _resolve(h6, min(deadline, time.monotonic() + 2.5))
                r["v6"] = r6.get("v6") or []
                r["v6_error"] = r6.get("error") or ""
                r["v6_elapsed_ms"] = r6.get("elapsed_ms") or 0
            return r

        resolved = stage("解析目标", _resolve_all)

        # 目标探测和路由并行，给收尾留 1 秒
        target_box, route_box = {}, {}

        def _target():
            target_box["v"] = _collect_target(s.get("host") or "", s.get("port") or 22,
                                              resolved, min(deadline - 0.9, time.monotonic() + 14.0),
                                              host6=s.get("host6") or "")

        def _route(fam, addr):
            route_box[fam] = _tracert(addr, 4 if fam == "v4" else 6,
                                      min(deadline - 0.5, time.monotonic() + 12.5))

        jobs = [_target]
        if (resolved.get("v4") or []):
            jobs.append(lambda: _route("v4", resolved["v4"][0]))
        if (resolved.get("v6") or []):
            jobs.append(lambda: _route("v6", resolved["v6"][0]))
        st = time.monotonic()
        _parallel(jobs, min(deadline - 0.4, time.monotonic() + 14.0))
        timeline.append({"step": "目标与路由", "start_ms": _ms(t0), "ms": _ms(st),
                         "ok": bool(target_box.get("v"))})
        target = target_box.get("v") or {
            "port": int(s.get("port") or 22), "ports": [], "resolved": resolved,
            "icmp": {"v4": {"ok": False, "error": "未完成"}, "v6": {"ok": False, "error": "未完成"}},
            "tcp": {"v4": {}, "v6": {}}, "tls": {"tested": False, "reason": "未完成"},
        }
        route = route_box

        ssh_data = {"ran": False, "ok": False, "skipped": "未请求深度诊断（ssh=0）"}
        if int(ssh or 0):
            ssh_data = stage("SSH 自检", lambda: _collect_ssh(sid, deadline))

        elapsed = _ms(t0)
        result = {
            "id": sid,
            "name": s.get("name") or s.get("host") or sid,
            "host": s.get("host") or "",
            "host6": s.get("host6") or "",
            "port": int(s.get("port") or 22),
            "user": s.get("user") or "",
            "auth": s.get("auth") or "",
            "started": int(time.time()),
            "elapsed_ms": elapsed,
            "budget_ms": int(TOTAL_BUDGET * 1000),
            "local": local,
            "target": target,
            "route": route,
            "ssh": ssh_data,
            "timeline": timeline,
        }
        result["conclusion"] = _judge(result)
        result["finished"] = int(time.time())

        with _CACHE_LOCK:
            c = _load_cache_locked()
            c.setdefault("servers", {})[str(sid)] = {
                "ts": int(time.time()), "ssh": int(ssh or 0), "result": result,
            }
            _save_cache_locked()

        return {"ok": True, "id": sid, "cached": False, "ts": int(time.time()),
                "elapsed_ms": elapsed, "result": result}
    finally:
        with _RUNNING_LOCK:
            _RUNNING.discard(str(sid))
        lock.release()


# ---------------- 复制文本（脱敏） ----------------
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_HEX_RE = re.compile(r"\b[0-9a-fA-F]{32,}\b")
_PRIV_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")
_LINK_RE = re.compile(r"\b(?:vless|vmess|ss|ssr|trojan|hysteria2?|hy2|tuic)://\S+", re.I)
_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pass|pwd|token|secret|api[_-]?key|private[_-]?key|authorization)"
    r"(\s*[:=]\s*)(\S+)")
_AUTH_LINE_RE = re.compile(r"(?im)^\s*(Authorization|Proxy-Authorization)\s*:\s*[^\r\n]*")
_COOKIE_LINE_RE = re.compile(r"(?im)^\s*(Cookie|Set-Cookie)\s*:\s*[^\r\n]*")
_BEARER_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{1,}")
_APIKEY_RE = re.compile(r"(?i)\b(X-Api-Key|Api-Key|X-Auth-Token|X-Access-Token)\s*[:=]\s*[^\s,;]+")
_TOKEN_KEY_RE = re.compile(r"(?i)\b(access_token|refresh_token|id_token|session|sessionid)\s*([:=])\s*[^\s,;]+")
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
_PRIVATE_V4_RE = re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|"
                            r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b")
_LINKLOCAL_RE = re.compile(r"\bfe80:[0-9a-fA-F:]+\b")
_IPV6_FIND_RE = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,}[0-9a-fA-F:]*\b")
_USERPATH_RE = re.compile(r"(?i)\b([A-Z]:\\Users\\)[^\\\s\"']+")


def _mask(text, result):
    text = str(text or "")
    local_ips = []
    try:
        local_ips = list((result.get("local") or {}).get("ips") or [])
    except Exception:
        pass
    # 长的先替换，避免 192.168.1.1 被 192.168.1.10 截断
    for ip in sorted(set(local_ips), key=len, reverse=True):
        if ip:
            text = text.replace(ip, "<本机IP>")
    v6_nets = []
    for ip in local_ips:
        if ":" in str(ip):
            try:
                v6_nets.append(ipaddress.ip_network(str(ip).split("%")[0] + "/64", strict=False))
            except Exception:
                pass
    if v6_nets:
        def _v6sub(m):
            s = m.group(0)
            try:
                a = ipaddress.ip_address(s)
            except Exception:
                return s
            for net in v6_nets:
                if a in net:
                    return "<本机IPv6>"
            return s
        text = _IPV6_FIND_RE.sub(_v6sub, text)
    text = _PRIVATE_V4_RE.sub("<本机IP>", text)
    text = _LINKLOCAL_RE.sub("<本机IPv6>", text)
    text = _PRIV_RE.sub("<私钥已脱敏>", text)
    text = _LINK_RE.sub("<订阅链接已脱敏>", text)
    text = _UUID_RE.sub("<UUID已脱敏>", text)
    text = _AUTH_LINE_RE.sub(lambda m: m.group(1) + ": <已脱敏>", text)
    text = _COOKIE_LINE_RE.sub(lambda m: m.group(1) + ": <已脱敏>", text)
    text = _BEARER_RE.sub(lambda m: m.group(1) + " <已脱敏>", text)
    text = _APIKEY_RE.sub(lambda m: m.group(1) + ": <已脱敏>", text)
    text = _TOKEN_KEY_RE.sub(lambda m: m.group(1) + m.group(2) + "<已脱敏>", text)
    text = _SK_RE.sub("<sk-已脱敏>", text)
    text = _SECRET_RE.sub(lambda m: m.group(1) + m.group(2) + "<已脱敏>", text)
    text = _HEX_RE.sub("<已脱敏>", text)
    text = _USERPATH_RE.sub(lambda m: m.group(1) + "<用户>", text)
    return text


def _short_text(result):
    c = result.get("conclusion") or {}
    conf = {"high": "高", "medium": "中", "low": "低"}.get(c.get("confidence"), c.get("confidence") or "未知")
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(result.get("finished") or time.time()))
    lines = [
        "%s（%s:%s）%s" % (result.get("name") or result.get("id"),
                           result.get("host") or "", result.get("port") or "", ts),
        c.get("summary") or "",
        "置信度：%s；影响范围：%s；判定：%s。" % (
            conf,
            "、".join(c.get("scope") or []) or "无",
            c.get("verdict") or "-"),
    ]
    loc = result.get("local") or {}
    local_bits = []
    if loc.get("proxy_processes"):
        local_bits.append("代理进程 " + "、".join(_fmt_proc(p) for p in loc["proxy_processes"]))
    if loc.get("tun_adapters"):
        first = _fmt_tun(loc["tun_adapters"][0])
        more = (" 等 %d 个" % len(loc["tun_adapters"])) if len(loc["tun_adapters"]) > 1 else ""
        if loc.get("tun_up"):
            local_bits.append("TUN " + first + more)
        else:
            local_bits.append("TUN 未发现活动网卡：" + first + more)
    if local_bits:
        lines.append("本机：" + "；".join(local_bits) + "。")
    sug = c.get("suggestions") or []
    if sug:
        lines.append("建议：" + " ".join("%d) %s" % (i + 1, x) for i, x in enumerate(sug[:4])))
    lines.append("（本机单线路本地探测；未接第三方多点，不判断是否为方向性不可达。）")
    return _mask("\n".join(lines), result)


def _full_text(result):
    c = result.get("conclusion") or {}
    tgt = result.get("target") or {}
    loc = result.get("local") or {}
    rt = result.get("route") or {}
    ss = result.get("ssh") or {}
    conf = {"high": "高", "medium": "中", "low": "低"}.get(c.get("confidence"), c.get("confidence") or "未知")
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(result.get("finished") or time.time()))

    def yn(v):
        return "通" if v else "不通"

    def tcp_row(fam):
        rows = []
        for p in tgt.get("ports") or []:
            v = ((tgt.get("tcp") or {}).get(fam) or {}).get(str(p)) or {}
            if v.get("ok"):
                res = "可达 %s" % _fmt_ms(v.get("ms"))
            elif v.get("skipped"):
                res = "跳过（%s）" % v.get("skipped")
            else:
                res = "失败：%s（%s）" % (v.get("error") or "未知", _fmt_ms(v.get("ms")))
            rows.append("| %s | %s | %s |" % (_family_label(fam), p, res))
        return rows

    md = []
    md.append("# VPS 诊断报告")
    md.append("")
    md.append("- 服务器：%s" % (result.get("name") or result.get("id")))
    md.append("- 地址：%s:%s" % (result.get("host") or "", result.get("port") or ""))
    if result.get("host6"):
        md.append("- IPv6 地址：%s" % result.get("host6"))
    md.append("- 登录方式：%s" % ("密钥" if result.get("auth") == "key" else "密码"))
    md.append("- 诊断时间：%s" % ts)
    md.append("- 耗时：%.1f 秒（上限 25 秒）" % (int(result.get("elapsed_ms") or 0) / 1000.0))
    md.append("- 判定：`%s`；置信度：%s；影响范围：%s" % (
        c.get("verdict") or "-", conf, "、".join(c.get("scope") or []) or "无"))
    md.append("")
    md.append("## 结论")
    md.append("")
    md.append(c.get("summary") or "")
    md.append("")
    md.append("## 本地环境")
    md.append("")
    md.append("| 项目 | 结果 |")
    md.append("| --- | --- |")
    md.append("| 代理进程 | %s |" % ("、".join(
        _fmt_proc(p) for p in loc.get("proxy_processes") or []) or "未发现"))
    if loc.get("tun_adapters"):
        tun_txt = "、".join(_fmt_tun(a) for a in loc["tun_adapters"])
        if not loc.get("tun_up"):
            tun_txt += "；均未活动"
    else:
        tun_txt = "未发现"
    md.append("| TUN 网卡 | %s |" % tun_txt)
    sp = loc.get("sysproxy") or {}
    md.append("| 系统代理 | %s |" % ("开启（%s）" % (sp.get("server") or "-") if sp.get("enabled") else "关闭"))
    md.append("| PAC | %s |" % (sp.get("pac") or "无"))
    md.append("| DNS v4 | %s |" % ("、".join((loc.get("dns") or {}).get("v4") or []) or "—"))
    md.append("| DNS v6 | %s |" % ("、".join((loc.get("dns") or {}).get("v6") or []) or "—"))
    md.append("| 本机 IPv4 对照 | %s（%s） |" % (yn((loc.get("ping_v4") or {}).get("ok")),
                                              _fmt_ms((loc.get("ping_v4") or {}).get("rtt_ms"))))
    md.append("| 本机 IPv6 对照 | %s（%s） |" % (yn((loc.get("ping_v6") or {}).get("ok")),
                                              _fmt_ms((loc.get("ping_v6") or {}).get("rtt_ms"))))
    md.append("")
    md.append("## 目标探测")
    md.append("")
    md.append("| 项目 | IPv4 | IPv6 |")
    md.append("| --- | --- | --- |")
    i4 = (tgt.get("icmp") or {}).get("v4") or {}
    i6 = (tgt.get("icmp") or {}).get("v6") or {}

    def icmp_cell(v):
        if v.get("skipped"):
            return "未测（%s）" % v.get("skipped")
        return "%s（%s）" % (yn(v.get("ok")), _fmt_ms(v.get("rtt_ms")))

    md.append("| ICMP | %s | %s |" % (icmp_cell(i4), icmp_cell(i6)))
    md.append("")
    md.append("### TCP")
    md.append("")
    md.append("| 地址族 | 端口 | 结果 |")
    md.append("| --- | --- | --- |")
    md.extend(tcp_row("v4"))
    md.extend(tcp_row("v6"))
    md.append("")
    tls = tgt.get("tls") or {}
    md.append("### TLS")
    md.append("")

    def _tls_lines(label, t):
        if not isinstance(t, dict):
            return
        if t.get("skipped"):
            md.append("- %s：未测（%s）" % (label, t.get("skipped")))
            return
        md.append("- %s 端口 %s：%s" % (
            label, t.get("port") or tls.get("port"),
            "握手成功" if t.get("ok") else ("失败：" + str(t.get("error") or ""))))
        if t.get("ok"):
            md.append("- %s 证书 subject：%s" % (label, t.get("subject") or "—"))
            md.append("- %s 证书 issuer：%s" % (label, t.get("issuer") or "—"))
            md.append("- %s 有效期：%s 至 %s（剩 %s 天）" % (
                label, t.get("not_before") or "—", t.get("not_after") or "—",
                t.get("days_left")))

    if isinstance(tls.get("v4"), dict) or isinstance(tls.get("v6"), dict):
        _tls_lines("IPv4", tls.get("v4"))
        _tls_lines("IPv6", tls.get("v6"))
    elif tls.get("tested"):
        _tls_lines("目标", tls)
    else:
        md.append("- 未测试：%s" % (tls.get("reason") or "—"))
    md.append("")
    md.append("## 路由")
    md.append("")
    for fam in ("v4", "v6"):
        r = rt.get(fam) or {}
        if not r:
            continue
        md.append("### %s（最后响应：%s；%s）" % (
            _family_label(fam), r.get("last_ip") or "无",
            "已到达目标" if r.get("reached") else "未到达"))
        md.append("")
        md.append("| 跳 | IP | 耗时 |")
        md.append("| --- | --- | --- |")
        for h in r.get("hops") or []:
            md.append("| %s | %s | %s |" % (h.get("n"), h.get("ip") or "*",
                                            _fmt_ms(h.get("rtt_ms")) if h.get("rtt_ms") is not None else "—"))
        md.append("")
    md.append("## SSH 自检")
    md.append("")
    if ss.get("ran"):
        md.append("- 结果：%s" % ("成功" if ss.get("ok") else ("失败：" + str(ss.get("error") or ""))))
        md.append("- 耗时：%s" % _fmt_ms(ss.get("elapsed_ms")))
        if ss.get("commands"):
            md.append("")
            md.append("```text")
            for cmd in ss["commands"]:
                md.append("$ " + str(cmd.get("cmd") or cmd.get("label")))
                if cmd.get("skipped"):
                    md.append("[跳过] " + str(cmd.get("skipped")))
                elif cmd.get("error"):
                    md.append("[错误] " + str(cmd.get("error")))
                else:
                    md.append((cmd.get("stdout") or "").rstrip())
                    if cmd.get("stderr"):
                        md.append("[stderr] " + (cmd.get("stderr") or "").rstrip())
                md.append("")
            md.append("```")
    else:
        md.append("- 未运行深度诊断：%s" % (ss.get("skipped") or "ssh=0"))
    md.append("")
    md.append("## 证据")
    md.append("")
    for x in c.get("evidence") or []:
        md.append("- " + str(x))
    md.append("")
    md.append("## 建议")
    md.append("")
    for i, x in enumerate(c.get("suggestions") or []):
        md.append("%d. %s" % (i + 1, x))
    md.append("")
    md.append("## 不知道 / 未测")
    md.append("")
    for x in c.get("unknown") or []:
        md.append("- " + str(x))
    md.append("")
    md.append("## 时间线")
    md.append("")
    for t in result.get("timeline") or []:
        md.append("- %s：+%s ms，耗时 %s ms%s" % (
            t.get("step"), t.get("start_ms"), t.get("ms"), "" if t.get("ok") else "（有错误）"))
    md.append("")
    md.append("> 脱敏说明：UUID、私钥、密码、token、订阅链接、本机 IP 已打码。数据只来自本机探测，未接 Globalping / RIPE / RDAP 等第三方。")
    return _mask("\n".join(md), result)


# ---------------- 路由 ----------------
router = APIRouter()


def _panel_guard(req):
    p = _panel()
    denied, ip = p._guard(req)
    return p, denied, ip


def _want(req, name, default=""):
    try:
        return str(req.query_params.get(name) or default)
    except Exception:
        return default


def _flag(req, name):
    return _want(req, name, "").strip().lower() in ("1", "true", "yes", "on")


@router.post("/api/diag")
async def ep_diag(req: Request):
    """一键诊断。整个探测在 asyncio.to_thread 里跑，事件循环不会被阻塞。"""
    p = _panel()
    denied, ip = p._guard(req)
    if denied:
        return denied
    sid = _want(req, "id")
    if not sid:
        return JSONResponse({"ok": False, "error": "缺少 id"}, status_code=200)
    ssh = 1 if _flag(req, "ssh") else 0
    force = _flag(req, "force")
    try:
        out = await asyncio.to_thread(run_diag, sid, ssh, force)
    except Exception as e:
        _log("诊断接口异常：%s" % traceback.format_exc())
        return JSONResponse({"ok": False, "error": str(e) or e.__class__.__name__}, status_code=200)
    try:
        p._audit(ip, "VPS诊断", "%s ssh=%s cached=%s %.1fs" % (
            sid, ssh, out.get("cached"), int(out.get("elapsed_ms") or 0) / 1000.0))
    except Exception:
        pass
    return out


@router.get("/api/diag/state")
def ep_diag_state(req: Request):
    """只读缓存，不联网；卡片轮询用这个。"""
    p = _panel()
    denied, _ip = p._guard(req)
    if denied:
        return denied
    try:
        servers = p.load_servers().get("servers", [])
    except Exception:
        servers = []
    with _CACHE_LOCK:
        c = _load_cache_locked()
        recs = {k: dict(v) for k, v in (c.get("servers") or {}).items()}
    with _RUNNING_LOCK:
        running = sorted(_RUNNING)
    rows = []
    for s in servers:
        sid = str(s.get("id") or "")
        rec = recs.get(sid) or {}
        result = rec.get("result") or {}
        concl = result.get("conclusion") or {}
        ts = int(rec.get("ts") or 0)
        rows.append({
            "id": sid,
            "name": s.get("name") or s.get("host") or sid,
            "host": s.get("host") or "",
            "port": s.get("port") or 22,
            "ts": ts,
            "age": (int(time.time()) - ts) if ts else None,
            "ssh": int(rec.get("ssh") or 0),
            "verdict": concl.get("verdict") or "",
            "summary": concl.get("summary") or "",
            "confidence": concl.get("confidence") or "",
            "scope": concl.get("scope") or [],
            "level": concl.get("level") or "",
            "running": sid in running,
            "stale": bool(ts and (time.time() - ts) > CACHE_SECONDS),
        })
    return {"ok": True, "now": int(time.time()), "running": running,
            "cache_seconds": CACHE_SECONDS, "servers": rows}


@router.get("/api/diag/last")
def ep_diag_last(req: Request):
    p = _panel()
    denied, _ip = p._guard(req)
    if denied:
        return denied
    sid = _want(req, "id")
    with _CACHE_LOCK:
        c = _load_cache_locked()
        rec = (c.get("servers") or {}).get(str(sid))
        rec = dict(rec) if isinstance(rec, dict) else None
    if not rec:
        return {"ok": True, "id": sid, "empty": True, "result": None}
    return {"ok": True, "id": sid, "empty": False, "ts": rec.get("ts"),
            "ssh": rec.get("ssh"), "result": rec.get("result")}


@router.get("/api/diag/copy")
def ep_diag_copy(req: Request):
    p = _panel()
    denied, _ip = p._guard(req)
    if denied:
        return denied
    sid = _want(req, "id")
    mode = (_want(req, "mode", "short") or "short").strip().lower()
    with _CACHE_LOCK:
        c = _load_cache_locked()
        rec = (c.get("servers") or {}).get(str(sid))
        rec = dict(rec) if isinstance(rec, dict) else None
    if not rec or not rec.get("result"):
        return {"ok": False, "error": "这台服务器还没有诊断结果，先点「一键诊断」", "text": ""}
    result = rec["result"]
    text = _full_text(result) if mode == "full" else _short_text(result)
    return {"ok": True, "id": sid, "mode": mode, "ts": rec.get("ts"), "text": text}
