#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""受限只读探测。

边界：
- 只接受私有 IP 字面量，不接受域名/URL。
- HTTP 只请求固定路径，只读 GET，3 秒超时，最多读 64 KB。
- 不跟随跨主机重定向，不带 Cookie，不使用全局 opener。
- 自动指纹只对默认网关做一次（进程内每个网关一次），失败不重试。
- 安全自查只做 TCP connect 23/7547，不读 banner、不发写请求。
"""

from __future__ import annotations

import html as _html
import http.client
import ipaddress
import random
import re
import socket
import ssl
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from .store import load_settings

MAX_BYTES = 64 * 1024
HTTP_TIMEOUT = 3.0
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JMNetToolbox/1.0 (ONT read-only)"

TR064_PATHS = ("/tr64desc.xml", "/rootDesc.xml")

ONT_TITLE_PATTERNS = (
    r"光猫", r"\bgpon\b", r"\bepon\b", r"\bxgpon\b", r"\bhgu\b",
    r"\bont\b", r"天翼宽带", r"中国移动光宽带", r"沃家", r"宽带家庭网关",
    r"智能光宽带", r"家庭光宽带",
)
# 只有 PON 协议/注册层面的词才算正文硬证据；光模块/SFP/光功率是光口硬件词，
# 交换机、OLT 上也会出现，单独不能说明这是光猫。
PON_BODY_STRONG_PATTERNS = (
    r"接收光功率", r"发送光功率", r"\bloid\b", r"\bgpon\b", r"\bepon\b",
    r"\bxgpon\b", r"ont注册", r"pon状态",
)
PON_CONTEXT_PATTERNS = (
    r"\bgpon\b", r"\bepon\b", r"\bxgpon\b", r"\bont\b", r"\bloid\b",
    r"pon状态", r"ont注册", r"光猫",
)
OPTICAL_PATTERNS = (
    r"光模块", r"\bsfp\b", r"接收光功率", r"发送光功率", r"光功率", r"光衰",
    r"\boptical\b",
)
ROUTER_TITLE_PATTERNS = (
    r"路由器", r"\brouter\b", r"\bwifi\b", r"\bwi-fi\b", r"\bmesh\b",
    r"无线设置", r"wlan设置",
)
AP_TITLE_PATTERNS = (r"接入点", r"access\s*point", r"无线\s*ap", r"\bap模式\b")
SWITCH_TITLE_PATTERNS = (r"交换机", r"\bswitch\b")
FACTORY_SSID_PATTERNS = (
    r"^chinanet-", r"^cmcc-", r"^cu_", r"^chinaunicom-", r"^tp-link_",
    r"^huawei-", r"^honor-", r"^zte-", r"^fiberhome", r"^hg-", r"^ont-",
    r"^tenda_", r"^mercury_", r"^mi-router", r"^xiaomi_",
)

# ip -> probe result
PROBE_CACHE: Dict[str, Dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()
_GATEWAY_STATE: Dict[str, Any] = {"key": "", "inflight": False, "last": None}
_GATEWAY_LOCK = threading.Lock()


def _text(pattern: str, raw: str, flags: int = re.I | re.S) -> str:
    m = re.search(pattern, raw or "", flags)
    if not m:
        return ""
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip()


def _has(pattern: str, raw: str) -> bool:
    return bool(re.search(pattern, raw or "", re.I))


def _clean_pattern(pattern: str) -> str:
    """把正则片段变成能放在 UI 里的短词。"""
    s = re.sub(r"\\b", "", pattern or "")
    s = s.replace("\\", "")
    return s.strip()


def parse_tr064_xml(text: str) -> Dict[str, Any]:
    """从 TR-064 描述 XML 里取短字段；不保留原始 XML。"""
    raw = text or ""
    low = raw.lower()
    manufacturer = _text(r"<manufacturer[^>]*>(.*?)</manufacturer>", raw)
    model = _text(r"<modelName[^>]*>(.*?)</modelName>", raw)
    friendly = _text(r"<friendlyName[^>]*>(.*?)</friendlyName>", raw)
    software = _text(r"<softwareVersion[^>]*>(.*?)</softwareVersion>", raw)
    hardware = _text(r"<hardwareVersion[^>]*>(.*?)</hardwareVersion>", raw)
    serial = _text(r"<serialNumber[^>]*>(.*?)</serialNumber>", raw)
    device_types = re.findall(r"<deviceType[^>]*>(.*?)</deviceType>", raw, re.I | re.S)
    service_types = re.findall(r"<serviceType[^>]*>(.*?)</serviceType>", raw, re.I | re.S)
    is_igd = "internetgatewaydevice" in low
    is_wan = ("wandevice" in low) or ("wanconnectiondevice" in low)
    is_pon = bool(re.search(r"\b(?:gpon|epon|xgpon|ont)\b", raw, re.I))
    return {
        "present": bool(raw.strip()),
        "is_igd": is_igd,
        "is_wan": is_wan,
        "is_pon": is_pon,
        "manufacturer": manufacturer,
        "model": model,
        "friendly_name": friendly,
        "software_version": software,
        "hardware_version": hardware,
        "serial_number": serial,
        "device_types": [str(x).strip() for x in device_types[:4]],
        "service_types": [str(x).strip() for x in service_types[:12]],
    }


def parse_http_document(text: str, server: str = "", scheme: str = "http",
                        port: int = 80, status: int = 200,
                        final_url: str = "") -> Dict[str, Any]:
    """把一次 HTTP 响应解析成短字段；调用方负责丢弃原始 HTML。"""
    raw = text or ""
    low = raw.lower()
    title = _text(r"<title[^>]*>(.*?)</title>", raw)
    if len(title) > 120:
        title = title[:120]
    keywords = [_clean_pattern(p) for p in ONT_TITLE_PATTERNS if _has(p, title)]
    has_pon_context = any(_has(p, raw) for p in PON_CONTEXT_PATTERNS)
    # “接收光功率”这类词必须和 pon/ont/loid 同现，才进入正文硬证据；
    # 只有“光模块/SFP/光功率”时放进 optical_hits，只做软证据。
    body_hits = ([_clean_pattern(p) for p in PON_BODY_STRONG_PATTERNS if _has(p, raw)]
                 if has_pon_context else [])
    optical_hits = [_clean_pattern(p) for p in OPTICAL_PATTERNS if _has(p, raw)]
    pon_registration = any(_has(p, raw) for p in (r"\bloid\b", r"ont注册"))
    login_hits = [_clean_pattern(p) for p in (r"login", r"登录", r"用户名", r"password", r"密码") if _has(p, raw)]
    tr064 = parse_tr064_xml(raw) if ("<root" in low or "urn:dslforum-org" in low) else parse_tr064_xml("")

    model = tr064.get("model") or ""
    if not model:
        model = _text(r"(?:型号|model)\s*[:：=]\s*([A-Za-z0-9_\-]{2,32})", raw)
    vendor = tr064.get("manufacturer") or ""
    firmware = tr064.get("software_version") or ""
    wan_type = ""
    for pat, label in ((r"\bpppoe\b", "PPPoE"), (r"\bdhcp\b", "DHCP"),
                       (r"静态\s*ip", "静态 IP"), (r"桥接", "桥接"), (r"\bbridge\b", "桥接")):
        if _has(pat, raw):
            wan_type = label
            break
    ssid = ""
    m = re.search(r"(?:SSID|无线网络名称|WiFi名称|WLAN名称)\s*[:：=]\s*([A-Za-z0-9_\-.\u4e00-\u9fa5]{2,32})", raw, re.I)
    if m:
        ssid = m.group(1).strip()
    factory_ssid = bool(ssid and any(re.search(p, ssid, re.I) for p in FACTORY_SSID_PATTERNS))
    return {
        "title": title,
        "server": (server or "").strip(),
        "status": int(status or 0),
        "scheme": scheme,
        "port": int(port or 0),
        "final_url": final_url,
        "keywords": keywords[:6],
        "body_hits": body_hits[:6],
        "optical_hits": optical_hits[:6],
        "pon_context": bool(has_pon_context),
        "pon_registration": bool(pon_registration),
        "login_hits": login_hits[:4],
        "router_page": any(_has(p, title) for p in ROUTER_TITLE_PATTERNS),
        "ap_page": any(_has(p, title) for p in AP_TITLE_PATTERNS),
        "switch_page": any(_has(p, title) for p in SWITCH_TITLE_PATTERNS),
        "manufacturer": vendor,
        "model": model,
        "firmware": firmware,
        "hardware": tr064.get("hardware_version") or "",
        "serial_number": tr064.get("serial_number") or "",
        "wan_type": wan_type,
        "ssid": ssid,
        "factory_ssid": factory_ssid,
        "tr064": tr064,
    }


def _decode_body(raw: bytes, content_type: str = "") -> str:
    charset = ""
    m = re.search(r"charset\s*=\s*([A-Za-z0-9_\-]+)", content_type or "", re.I)
    if m:
        charset = m.group(1)
    for enc in ([charset] if charset else []) + ["utf-8", "gbk", "latin-1"]:
        try:
            return raw.decode(enc, "ignore")
        except Exception:
            continue
    return raw.decode("utf-8", "ignore")


def _http_get_once(ip: str, port: int, path: str, timeout: float = HTTP_TIMEOUT) -> Dict[str, Any]:
    scheme = "https" if int(port) in (443, 8443) else "http"
    conn = None
    t0 = time.time()
    try:
        if scheme == "https":
            ctx = ssl._create_unverified_context()
            conn = http.client.HTTPSConnection(ip, int(port), timeout=timeout, context=ctx)
        else:
            conn = http.client.HTTPConnection(ip, int(port), timeout=timeout)
        headers = {
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Connection": "close",
        }
        conn.request("GET", path or "/", headers=headers)
        resp = conn.getresponse()
        raw = resp.read(MAX_BYTES)
        hdrs = {str(k).lower(): str(v) for k, v in resp.getheaders()}
        text = _decode_body(raw, hdrs.get("content-type", ""))
        return {
            "ok": True,
            "scheme": scheme,
            "port": int(port),
            "path": path,
            "status": int(resp.status),
            "headers": hdrs,
            "server": hdrs.get("server", ""),
            "location": hdrs.get("location", ""),
            "text": text,
            "bytes": len(raw),
            "elapsed_ms": int((time.time() - t0) * 1000),
        }
    except Exception as exc:
        return {
            "ok": False,
            "scheme": scheme,
            "port": int(port),
            "path": path,
            "error": type(exc).__name__,
            "elapsed_ms": int((time.time() - t0) * 1000),
        }
    finally:
        try:
            if conn:
                conn.close()
        except Exception:
            pass


def _same_host_location(location: str, ip: str, current_scheme: str,
                        current_port: int) -> Optional[Tuple[str, int, str]]:
    """返回同主机重定向的 (scheme, port, path)；跨主机/非白名单端口返回 None。"""
    if not location:
        return None
    try:
        parts = urlsplit(location)
        if not parts.scheme and not parts.netloc:
            return current_scheme, int(current_port), parts.path or "/"
        if parts.scheme not in ("http", "https"):
            return None
        host = (parts.hostname or "").strip()
        if host != ip:
            return None
        port = int(parts.port or (443 if parts.scheme == "https" else 80))
        if port not in (80, 443, 8080, 8443):
            return None
        return parts.scheme, port, parts.path or "/"
    except Exception:
        return None


def _fetch(ip: str, port: int, path: str = "/", max_redirects: int = 2) -> Dict[str, Any]:
    """同主机最多跟 2 次重定向；跨主机立即停。"""
    scheme = "https" if int(port) in (443, 8443) else "http"
    cur_port, cur_path = int(port), path or "/"
    result: Dict[str, Any] = {}
    for _ in range(max_redirects + 1):
        result = _http_get_once(ip, cur_port, cur_path)
        if not result.get("ok"):
            return result
        status = int(result.get("status") or 0)
        loc = result.get("location") or ""
        if status in (301, 302, 303, 307, 308) and loc:
            nxt = _same_host_location(loc, ip, scheme, cur_port)
            if not nxt:
                result["blocked_redirect"] = True
                result["text"] = ""
                return result
            scheme, cur_port, cur_path = nxt
            continue
        return result
    return result


def _fetch_doc(ip: str, port: int, path: str = "/") -> Optional[Dict[str, Any]]:
    res = _fetch(ip, port, path)
    if not res.get("ok"):
        return None
    if 500 <= int(res.get("status") or 0) < 600:
        return None
    doc = parse_http_document(
        res.get("text", ""), server=res.get("server", ""), scheme=res.get("scheme", "http"),
        port=res.get("port", port), status=res.get("status", 0),
        final_url="%s://%s:%s%s" % (res.get("scheme", "http"), ip, res.get("port", port), res.get("path", path)),
    )
    doc["ok"] = True
    doc["elapsed_ms"] = res.get("elapsed_ms", 0)
    doc["bytes"] = res.get("bytes", 0)
    doc["blocked_redirect"] = bool(res.get("blocked_redirect"))
    return doc


def probe_http(ip: str) -> Dict[str, Any]:
    """对一台设备做一次受限 HTTP 指纹。失败也返回结构化结果，不抛异常。"""
    t0 = time.time()
    ports = {"80": False, "443": False}
    doc = _fetch_doc(ip, 80, "/")
    if doc:
        ports["80"] = True
    else:
        doc = _fetch_doc(ip, 443, "/")
        if doc:
            ports["443"] = True

    if not doc:
        return {
            "ok": False, "ip": ip, "ports": ports, "error": "no_http_response",
            "ts": time.time(), "elapsed_ms": int((time.time() - t0) * 1000),
        }

    # 首页可能是空白 frameset；固定再试两个 TR-064/UPnP 描述路径。
    # 最多两个路径，不因为 404 无限换路径。
    if not doc.get("tr064", {}).get("present"):
        for path in TR064_PATHS:
            tr = _fetch_doc(ip, doc.get("port", 80), path)
            if tr and tr.get("tr064", {}).get("present"):
                doc["tr064"] = tr["tr064"]
                doc["tr064_path"] = path
                break

    doc["ok"] = True
    doc["ip"] = ip
    doc["ports"] = ports
    doc["ts"] = time.time()
    doc["elapsed_ms"] = int((time.time() - t0) * 1000)
    # 原始 HTML 不往外带
    doc.pop("text", None)
    return doc


def _ssdp_probe(ip: str, timeout: float = 1.0) -> bool:
    """只对目标 IP 发一个单播 M-SEARCH，不发全网广播。"""
    s = None
    try:
        msg = (
            "M-SEARCH * HTTP/1.1\r\n"
            "HOST: 239.255.255.250:1900\r\n"
            'MAN: "ssdp:discover"\r\n'
            "MX: 1\r\n"
            "ST: urn:dslforum-org:device:InternetGatewayDevice:1\r\n"
            "\r\n"
        ).encode("ascii")
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        s.sendto(msg, (ip, 1900))
        data, _addr = s.recvfrom(4096)
        return b"internetgatewaydevice" in (data or b"").lower()
    except Exception:
        return False
    finally:
        try:
            if s:
                s.close()
        except Exception:
            pass


def _tcp_open_timed(ip: str, port: int, timeout: float = 1.0):
    """返回 (是否连接成功, 毫秒)。"""
    s = None
    t0 = time.perf_counter()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect((ip, int(port)))
        return True, int((time.perf_counter() - t0) * 1000)
    except Exception:
        return False, int((time.perf_counter() - t0) * 1000)
    finally:
        try:
            if s:
                s.close()
        except Exception:
            pass


def _tcp_open(ip: str, port: int, timeout: float = 1.0) -> bool:
    return _tcp_open_timed(ip, port, timeout)[0]


def _pick_control_target(ip: str):
    """同网段随机高位地址 + 随机高位端口，用来识别本机代理/TUN 的'秒开'假象。"""
    try:
        net = ipaddress.IPv4Network(str(ip) + "/24", strict=False)
        candidates = []
        for last in (254, 253, 252, 250):
            cand = str(net.network_address + last)
            if cand != str(ip) and ipaddress.IPv4Address(cand) in net:
                candidates.append(cand)
        target = random.choice(candidates) if candidates else str(net.network_address + 254)
        return target, random.randint(40000, 60000)
    except Exception:
        return "192.0.2.254", random.randint(40000, 60000)


def _pick_control_port(exclude=None):
    for _ in range(8):
        port = random.randint(40000, 60000)
        if port != exclude:
            return port
    return 40000 if exclude != 40000 else 40001


def _finding(id_: str, title: str, severity: str, evidence: str, fix: str,
             source: str = "observed") -> Dict[str, Any]:
    return {"id": id_, "title": title, "severity": severity, "evidence": evidence,
            "fix": fix, "source": source}


def probe_security(ip: str, http_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """安全自查：只做 LAN 侧、只读、单目标。"""
    http_meta = http_meta or {}
    # 对照组：同网段一个大概率未占用的地址 + 两个不同随机高位端口。
    # TUN/代理常见行为是对任意目标都接受，这会让 23/7547 假阳性；
    # 真设备不会同时开两个随机高位端口，所以两次都成功才可疑。
    control_ip, control_port = _pick_control_target(ip)
    control_ok, control_ms = _tcp_open_timed(control_ip, control_port, timeout=0.8)
    attempts = [{"port": int(control_port), "ok": bool(control_ok),
                 "ms": int(control_ms)}]
    second_ok = False
    second_port = None
    if control_ok:
        second_port = _pick_control_port(control_port)
        second_ok, second_ms = _tcp_open_timed(control_ip, second_port, timeout=0.8)
        attempts.append({"port": int(second_port), "ok": bool(second_ok),
                         "ms": int(second_ms)})
    proxy_suspected = bool(control_ok and second_ok)
    control = {
        "ip": control_ip,
        "port": int(control_port),
        "ports": [int(control_port)] + ([int(second_port)] if second_port else []),
        "attempts": attempts,
        "ok": bool(proxy_suspected),
        "ms": int(control_ms),
    }
    telnet = None
    tr069 = None
    if not proxy_suspected:
        telnet = _tcp_open(ip, 23)
        tr069 = _tcp_open(ip, 7547)
    ssdp = _ssdp_probe(ip)
    findings: List[Dict[str, Any]] = []

    scheme = (http_meta.get("scheme") or "").lower()
    if scheme == "http":
        findings.append(_finding(
            "ont.http.admin", "管理页使用 HTTP", "low",
            "80 端口能打开管理页，没有走 HTTPS。LAN 内低风险，跨网段/远程风险更高。",
            "如果设备支持 HTTPS，改用 HTTPS 访问；不要在不可信网络里输入管理口令。",
        ))
    elif scheme == "https":
        findings.append(_finding(
            "ont.https.admin", "管理页使用 HTTPS", "info",
            "管理页通过 HTTPS 返回。自签名证书仍然可能被伪造，不能只凭证书判断设备身份。",
            "确认浏览器地址栏里的 IP 是你要管理的那台设备。",
        ))
    else:
        findings.append(_finding(
            "ont.http.unknown", "管理页协议未确认", "unknown",
            "没有拿到管理页响应，无法判断是 HTTP 还是 HTTPS。", "点“重新检测”再试一次。",
            source="unknown",
        ))

    if proxy_suspected:
        detail = "；".join(
            "%s:%s %s %sms" % (control_ip, a["port"],
                               "成功" if a["ok"] else "失败", a["ms"])
            for a in attempts)
        findings.append(_finding(
            "ont.ports.proxy", "端口检测：本机代理干扰，未确认", "unknown",
            "对照组两次探测：%s；两次都成功，和正常局域网的超时/拒绝不一致；"
            "本次不判断 23/7547。未确认不代表端口关闭。" % detail,
            "关闭本机代理/TUN 后重新检测，或换一台没有代理的电脑检查。",
            source="unknown",
        ))
    elif telnet:
        findings.append(_finding(
            "ont.telnet.lan", "Telnet 23 对 LAN 开放", "high",
            "TCP 23 能连接。只说明 LAN 侧开放，不代表 WAN 侧暴露。",
            "在光猫管理页里关闭 Telnet/远程维护；不要用默认口令。",
        ))
    else:
        findings.append(_finding(
            "ont.telnet.closed", "Telnet 23 未开放", "info",
            "TCP 23 连接失败或超时。", "无需处理。",
        ))

    tr064 = http_meta.get("tr064") or {}
    if tr064.get("is_igd"):
        findings.append(_finding(
            "ont.upnp.igd", "探测到 UPnP/TR-064 描述", "low",
            "设备返回了 InternetGatewayDevice 描述。UPnP 是功能，不是漏洞。",
            "如果不使用 UPnP，可在管理页关闭；不要在公网侧开放。",
        ))
    elif ssdp:
        findings.append(_finding(
            "ont.upnp.ssdp", "单播 SSDP 有 UPnP 响应", "low",
            "设备对单播 M-SEARCH 返回了 IGD 响应。只说明 LAN 侧能探测到 UPnP。",
            "如果不使用 UPnP，可在管理页关闭；不要在公网侧开放。",
        ))
    else:
        findings.append(_finding(
            "ont.upnp.unknown", "UPnP/TR-064 未探测到", "unknown",
            "没有拿到 IGD 描述，单播 SSDP 也没有响应；可能是关闭了，也可能只响应组播。",
            "需要时在管理页确认 UPnP 状态。", source="unknown",
        ))

    findings.append(_finding(
        "ont.wps.unknown", "WPS 状态未检测", "unknown",
        "WPS 开关通常在登录后的无线设置里，未登录无法确认。", "登录管理页后检查 WPS 是否关闭。",
        source="unknown",
    ))

    ssid = http_meta.get("ssid") or ""
    if ssid:
        if http_meta.get("factory_ssid"):
            findings.append(_finding(
                "ont.wifi.default_ssid", "WiFi 名称像出厂默认值", "medium",
                "SSID 命中常见出厂前缀。", "改成自己的 WiFi 名称，不要用门牌号/手机号。",
            ))
        else:
            findings.append(_finding(
                "ont.wifi.ssid", "已读到 WiFi 名称", "info",
                "页面里能读到 SSID；密码没有读取。", "确认名称里没有个人信息。",
            ))
    else:
        findings.append(_finding(
            "ont.wifi.ssid.unknown", "WiFi 名称未获取", "unknown",
            "公开页面没有返回 SSID；需要登录后才能读。", "登录管理页后自行检查。",
            source="unknown",
        ))

    if not proxy_suspected:
        if tr069:
            findings.append(_finding(
                "ont.tr069.lan", "TR-069 7547 对 LAN 开放", "medium",
                "TCP 7547 能连接。LAN 侧开放不等于 WAN 侧暴露。",
                "如果不是运营商远程管理需要的，咨询运营商后再决定是否关闭。",
            ))
        else:
            findings.append(_finding(
                "ont.tr069.closed", "TR-069 7547 未开放", "info",
                "TCP 7547 连接失败或超时。", "无需处理。",
            ))

    return {
        "findings": findings,
        "ports": {"23": (None if proxy_suspected else bool(telnet)),
                  "7547": (None if proxy_suspected else bool(tr069))},
        "upnp_ssdp": bool(ssdp),
        "proxy_suspected": bool(proxy_suspected),
        "control": control,
    }


def _info_from_http(http_meta: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "vendor": http_meta.get("manufacturer") or "",
        "model": http_meta.get("model") or "",
        "firmware": http_meta.get("firmware") or "",
        "hardware": http_meta.get("hardware") or "",
        "wan_type": http_meta.get("wan_type") or "",
        "ssid": http_meta.get("ssid") or "",
        "source": "tr064" if (http_meta.get("tr064") or {}).get("present") else "http",
    }


def probe_device(ip: str, mac: str = "", with_security: bool = True) -> Dict[str, Any]:
    """用户点开设备时调用：一次 HTTP 指纹 +（可选）安全自查。

    自动网关指纹只做 HTTP，不扫 23/7547；端口检查留给用户点开时的
    安全自查，避免启动时对网关做额外连接。
    """
    http_meta = probe_http(ip)
    security = probe_security(ip, http_meta) if with_security else {"findings": [], "ports": {}}
    info = _info_from_http(http_meta)
    result = {
        "ok": bool(http_meta.get("ok")),
        "ip": ip,
        "mac": mac or "",
        "http": http_meta,
        "info": info,
        "security": security,
        "ts": time.time(),
    }
    _store_probe(ip, mac, result)
    return result


def _store_probe(ip: str, mac: str, result: Dict[str, Any]):
    with _CACHE_LOCK:
        PROBE_CACHE[ip] = result


def ensure_security(ip: str, mac: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """缓存里只有 HTTP 指纹时，用户点开再补一次安全自查。"""
    res = result if isinstance(result, dict) else {}
    sec = res.get("security") or {}
    if sec.get("findings"):
        return res
    http_meta = res.get("http") if isinstance(res.get("http"), dict) else {}
    res["security"] = probe_security(ip, http_meta)
    _store_probe(ip, mac, res)
    return res


def get_cached_probe(ip: str, mac: str = "", max_age: float = 600.0) -> Optional[Dict[str, Any]]:
    with _CACHE_LOCK:
        rec = PROBE_CACHE.get(ip)
    if not rec:
        return None
    if max_age and (time.time() - float(rec.get("ts") or 0)) > max_age:
        return None
    cm = (rec.get("mac") or "").strip().lower().replace("-", ":")
    m = (mac or "").strip().lower().replace("-", ":")
    if cm and m and cm != m:
        return None
    return rec


def _probe_gateway_worker(ip: str, mac: str, key: str):
    try:
        try:
            result = probe_device(ip, mac, with_security=False)
        except Exception as exc:
            # 失败也落一条负缓存，避免下一轮又去试同一个网关。
            result = {
                "ok": False, "ip": ip, "mac": mac,
                "http": {"ok": False, "error": type(exc).__name__, "ports": {"80": False, "443": False}},
                "info": {}, "security": {"findings": [], "ports": {}},
                "ts": time.time(), "error": type(exc).__name__,
            }
            _store_probe(ip, mac, result)
        try:
            tr = (result.get("http") or {}).get("tr064") or {}
            title = (result.get("http") or {}).get("title") or ""
            print("[ont] 网关只读指纹: %s %s %s" % (ip, ("ok" if result.get("ok") else "no_http"), (title[:60] or tr.get("model") or "")))
        except Exception:
            pass
    finally:
        with _GATEWAY_LOCK:
            _GATEWAY_STATE["inflight"] = False
            _GATEWAY_STATE["last"] = PROBE_CACHE.get(ip)


def maybe_probe_gateway(gateway_ip: str, gateway_mac: str = "") -> Optional[Dict[str, Any]]:
    """启动/网关变化时触发一次；同一个网关进程内只探一次，失败也不重试。"""
    gw = (gateway_ip or "").strip()
    if not gw:
        return None
    try:
        addr = ipaddress.ip_address(gw)
        if not addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast:
            return None
        if str(addr).startswith(("198.18.", "198.19.")):
            return None
    except Exception:
        return None
    st = load_settings()
    if not st.get("enabled", True) or not st.get("probe_gateway", True):
        return None
    key = gw + "|" + (gateway_mac or "").strip().lower()
    with _GATEWAY_LOCK:
        prev_key = _GATEWAY_STATE.get("key") or ""
        last = _GATEWAY_STATE.get("last")
        if prev_key == key and last is not None:
            # 用户要求：每个网关每次启动/网关变化只探一次；失败也不重试。
            return last
        # 第一次扫描可能还没拿到网关 MAC；后来补上了，不因此再探一次。
        if last is not None and prev_key == gw + "|":
            _GATEWAY_STATE["key"] = key
            return last
        if _GATEWAY_STATE.get("inflight"):
            return None
        _GATEWAY_STATE["key"] = key
        _GATEWAY_STATE["inflight"] = True
    print("[ont] 正在读取网关公开页面以判断是否光猫: %s" % gw)
    try:
        t = threading.Thread(target=_probe_gateway_worker, args=(gw, gateway_mac or "", key), daemon=True)
        t.start()
    except Exception:
        with _GATEWAY_LOCK:
            _GATEWAY_STATE["inflight"] = False
    return None


def reset_gateway_state():
    """测试用：清掉进程内的网关一次性状态。"""
    with _GATEWAY_LOCK:
        _GATEWAY_STATE["key"] = ""
        _GATEWAY_STATE["inflight"] = False
        _GATEWAY_STATE["last"] = None
