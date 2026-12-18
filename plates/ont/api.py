#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2.1/P2.2 只读接口，挂在 /net_diag/ont 下。

没有登录、没有凭据。返回公开页面能读到的信息、安全自查，以及不含
账号/密码的只读配置导出；所有探测都要求管理员身份，且只接受私有 IP 字面量。
"""

from __future__ import annotations

import asyncio
import csv
import io
import ipaddress
import json
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from . import P2_VERSION
from .classify import annotate_devices, classify_device
from .probe import ensure_security, get_cached_probe, probe_device
from .store import get_override, load_settings, save_settings, set_override

router = APIRouter()

_LAST_PROBE: Dict[str, float] = {}
_PROBE_LOCK = threading.Lock()


def _client_ip(req: Request) -> str:
    try:
        return req.client.host if getattr(req, "client", None) else ""
    except Exception:
        return ""


def _require(req: Request) -> Optional[JSONResponse]:
    """管理员或本机；不认 full MCP 钥匙。"""
    try:
        from ..transfer import get_user_role, is_blacklisted, is_localhost
    except Exception:
        return JSONResponse({"ok": False, "code": "server_error", "msg": "权限模块不可用"}, status_code=500)
    ip = _client_ip(req)
    if is_blacklisted(ip):
        return JSONResponse({"ok": False, "code": "blacklisted", "msg": "来源 IP 已被封禁"}, status_code=403)
    if is_localhost(ip):
        return None
    if get_user_role(ip) in ("host", "admin"):
        return None
    return JSONResponse({"ok": False, "code": "ont_forbidden", "msg": "访客只能看设备列表，不能读取光猫信息。"}, status_code=403)


def _origin_ok(req: Request) -> bool:
    try:
        origin = req.headers.get("origin", "")
        host = req.headers.get("host", "")
        if origin and host:
            return urlsplit(origin).netloc == host
        return True
    except Exception:
        return True


def _require_post(req: Request) -> Optional[JSONResponse]:
    if req.headers.get("x-jm-ont", "") != "1":
        return JSONResponse({"ok": False, "code": "csrf_required", "msg": "缺少 X-JM-ONT 请求头"}, status_code=403)
    if not _origin_ok(req):
        return JSONResponse({"ok": False, "code": "bad_origin", "msg": "请求来源与当前页面不一致"}, status_code=403)
    return None


def _gateway_ip() -> str:
    try:
        from ..net_diag import _default_gateway_ip_cached
        return _default_gateway_ip_cached()
    except Exception:
        return ""


def _validate_target(ip: str) -> str:
    raw = (ip or "").strip()
    try:
        addr = ipaddress.ip_address(raw)
    except Exception:
        raise ValueError("不是合法的 IP 地址")
    if addr.version != 4:
        raise ValueError("P2.1 只支持 IPv4 管理地址")
    if addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_link_local:
        raise ValueError("不是局域网单播地址")
    if not addr.is_private:
        raise ValueError("只允许私有地址")
    if str(addr).startswith(("198.18.", "198.19.")):
        raise ValueError("代理 fake-IP 网段不探测")
    # 按 /24 拒绝常见的网段地址和广播地址；不把 .0/.255 当主机探测。
    net = ipaddress.IPv4Network(str(addr) + "/24", strict=False)
    if addr == net.network_address or addr == net.broadcast_address:
        raise ValueError("不能是网段地址或广播地址")
    return str(addr)


def _mask_ssid(ssid: str) -> str:
    s = (ssid or "").strip()
    if not s:
        return ""
    if len(s) <= 6:
        return "***"
    return s[:3] + "***" + s[-2:]


# 常见出厂 SSID 前缀；只在文本里替换命中的 token，不碰其他单词。
_SSID_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:ChinaNet|CMCC|CU|CT|TP-LINK|H3C|HUAWEI|Xiaomi|"
    r"MERCURY|FAST|Tenda|Ruijie|ZTE)[-_ ]?[A-Za-z0-9]{2,}",
    re.I,
)


def _mask_text(text: Any, known_ssid: str = "") -> str:
    """把文本里的已知 SSID 和常见出厂 SSID token 打码。"""
    s = str(text or "")
    known = str(known_ssid or "").strip()
    if known:
        # 已知完整 SSID 先精确替换，避免前缀正则只截到一部分。
        s = s.replace(known, _mask_ssid(known))

    def _repl(m):
        return m.group(0)[:3] + "***"

    return _SSID_TOKEN_RE.sub(_repl, s)


def _public_http(http: Dict[str, Any], known_ssid: str = "") -> Dict[str, Any]:
    if not isinstance(http, dict):
        return {}
    keys = (
        "ok", "scheme", "port", "status", "title", "server", "keywords", "body_hits",
        "optical_hits", "pon_context", "pon_registration", "login_hits", "router_page", "ap_page", "switch_page", "manufacturer", "model",
        "firmware", "hardware", "wan_type", "factory_ssid", "ports", "blocked_redirect",
        "elapsed_ms", "ts", "error", "tr064_path",
    )
    out = {k: http.get(k) for k in keys if k in http}
    for key in ("title", "server"):
        if key in out:
            out[key] = _mask_text(out[key], known_ssid)
    if isinstance(out.get("keywords"), list):
        out["keywords"] = [_mask_text(x, known_ssid) for x in out["keywords"]]
    tr = http.get("tr064")
    if isinstance(tr, dict):
        out["tr064"] = {k: tr.get(k) for k in (
            "present", "is_igd", "is_wan", "is_pon", "manufacturer", "model",
            "friendly_name", "software_version", "hardware_version", "device_types",
        ) if k in tr}
        if "friendly_name" in out["tr064"]:
            out["tr064"]["friendly_name"] = _mask_text(out["tr064"]["friendly_name"], known_ssid)
    return out


def _public_info(info: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(info or {})
    out["ssid_display"] = _mask_ssid(str(out.get("ssid") or ""))
    out.pop("ssid", None)
    return out


def _public_device(dev: Dict[str, Any], known_ssid: str = "") -> Dict[str, Any]:
    """设备行里的 ont.ssid、type_evidence 也要打码；原始 SSID 只留在服务端内存。"""
    out = dict(dev or {})
    ont = dict(out.get("ont") or {})
    known = known_ssid or str(ont.get("ssid") or "")
    if ont.get("ssid"):
        ont["ssid"] = _mask_ssid(str(ont.get("ssid") or ""))
    out["ont"] = ont
    if isinstance(out.get("type_evidence"), list):
        out["type_evidence"] = [_mask_text(x, known) for x in out["type_evidence"]]
    return out


EXPORT_NOTICE = "不包含宽带账号、宽带密码、WiFi 密码或任何凭据。"
_EXPORT_LABELS = {
    "ip": "IP", "mac": "MAC", "vendor": "厂商", "model": "型号",
    "firmware": "固件", "mode": "模式", "wan_type": "WAN 类型",
    "ssid_display": "WiFi SSID（打码）",
}


def _export_payload(ip: str, mac: str = "", manual: bool = False,
                    probe: Optional[Dict[str, Any]] = None,
                    gateway_ip: Optional[str] = None):
    """生成导出数据；返回 (data, item_count) 或 (None, 0)。不写磁盘。"""
    cached = probe if probe is not None else get_cached_probe(ip, mac)
    if not isinstance(cached, dict):
        return None, 0
    gw = gateway_ip if gateway_ip is not None else _gateway_ip()
    raw_info = cached.get("info") or {}
    raw_http = cached.get("http") or {}
    known_ssid = str(raw_info.get("ssid") or raw_http.get("ssid") or "")
    dev = _public_device(_device_payload(ip, mac, manual, probe=cached, gateway_ip=gw),
                         known_ssid)
    info = _public_info(raw_info)
    ont = dev.get("ont") or {}
    http = _public_http(raw_http, known_ssid)
    sec = cached.get("security") or {}
    device = {
        "ip": ip,
        "mac": mac,
        "vendor": info.get("vendor") or ont.get("vendor") or dev.get("oui_vendor") or "",
        "model": info.get("model") or ont.get("model") or "",
        "firmware": info.get("firmware") or ont.get("firmware") or "",
        "mode": ont.get("mode") or "unknown",
        "wan_type": info.get("wan_type") or ont.get("wan_type") or "",
        # 只放打码值；完整 SSID 不进导出。
        "ssid_display": info.get("ssid_display") or ont.get("ssid") or "",
    }
    ts = float(cached.get("ts") or 0)
    probe_time = ""
    if ts:
        try:
            probe_time = datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")
        except Exception:
            probe_time = ""
    data = {
        "schema": "jm.ont.export/1",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "toolbox_version": P2_VERSION,
        "notice": EXPORT_NOTICE,
        "device": device,
        "security": {
            "findings": sec.get("findings") or [],
            "proxy_suspected": bool(sec.get("proxy_suspected")),
            "control": sec.get("control") or {},
            "ports": sec.get("ports") or {},
        },
        "probe": {
            "time": probe_time,
            "http": http,
            "ports": sec.get("ports") or {},
            "proxy_suspected": bool(sec.get("proxy_suspected")),
            "control": sec.get("control") or {},
        },
    }
    count = len([v for v in device.values() if v]) + len(data["security"]["findings"])
    return data, count


def _export_csv(data: Dict[str, Any]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["section", "key", "label", "value"])
    w.writerow(["meta", "schema", "格式版本", data.get("schema", "")])
    w.writerow(["meta", "generated_at", "生成时间", data.get("generated_at", "")])
    w.writerow(["meta", "toolbox_version", "工具箱版本", data.get("toolbox_version", "")])
    w.writerow(["meta", "probe_time", "探测时间", (data.get("probe") or {}).get("time", "")])
    w.writerow(["notice", "notice", "说明", data.get("notice", EXPORT_NOTICE)])
    for key, value in (data.get("device") or {}).items():
        w.writerow(["device", key, _EXPORT_LABELS.get(key, key), value])
    for f in ((data.get("security") or {}).get("findings") or []):
        if not isinstance(f, dict):
            continue
        label = "%s（%s）" % (f.get("title", ""), f.get("severity", "unknown"))
        w.writerow(["security", f.get("id", ""), label, f.get("evidence", "")])
    w.writerow(["notice", "notice", "说明", data.get("notice", EXPORT_NOTICE)])
    # utf-8-sig：Excel 打开中文不乱码。
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _safe_filename_part(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]", "_", value or "")[:40] or "device"


def _rate_limited(req: Request, ip: str, interval: float = 5.0) -> bool:
    key = _client_ip(req) + "|" + ip
    now = time.time()
    with _PROBE_LOCK:
        last = _LAST_PROBE.get(key, 0)
        if now - last < interval:
            return True
        _LAST_PROBE[key] = now
    return False


def _target_allowed(ip: str, mac: str = "", manual: bool = False,
                    gateway_ip: str = "") -> bool:
    """自动模式只允许网关/已有缓存；手动添加或用户标记成 ont 的也放行。"""
    if manual:
        return True
    if gateway_ip and ip == gateway_ip:
        return True
    if get_cached_probe(ip, mac):
        return True
    if get_override(mac, ip) == "ont":
        return True
    return False


def _device_payload(ip: str, mac: str = "", manual: bool = False,
                    probe: Optional[Dict[str, Any]] = None,
                    gateway_ip: Optional[str] = None) -> Dict[str, Any]:
    gw = gateway_ip if gateway_ip is not None else _gateway_ip()
    dev = {"ip": ip, "mac": mac, "manual": bool(manual), "is_gateway": bool(gw and ip == gw)}
    try:
        rec = probe if probe is not None else get_cached_probe(ip, mac)
        # 关键：弹窗也要套用服务端的 overrides，否则列表 ont、弹窗 router。
        override = get_override(mac, ip)
        out = classify_device(dev, gateway_ip=gw, probe=rec, override=override)
        dev.update(out)
    except Exception:
        dev.update({"device_type": "unknown", "confidence": "unknown",
                    "type_confidence": "unknown", "type_evidence": [],
                    "is_gateway": bool(gw and ip == gw)})
    return dev


@router.get("/settings")
async def ont_get_settings(request: Request):
    denied = _require(request)
    if denied:
        return denied
    return {"ok": True, **load_settings()}


@router.post("/settings")
async def ont_set_settings(request: Request):
    denied = _require(request) or _require_post(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "code": "bad_json", "msg": "请求体不是 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "code": "bad_json", "msg": "请求体格式不对"}, status_code=400)
    patch = {k: body[k] for k in ("enabled", "probe_gateway", "show_suspect") if k in body}
    data = save_settings(patch)
    return {"ok": True, **data}


@router.get("/device")
async def ont_device(request: Request, ip: str = "", mac: str = "", manual: str = ""):
    denied = _require(request)
    if denied:
        return denied
    try:
        target = _validate_target(ip)
    except ValueError as exc:
        return JSONResponse({"ok": False, "code": "bad_target", "msg": str(exc)}, status_code=400)
    gw = await asyncio.to_thread(_gateway_ip)
    dev = _device_payload(target, mac, manual in ("1", "true", "yes"), gateway_ip=gw)
    return {"ok": True, "device": _public_device(dev)}


@router.get("/info")
async def ont_info(request: Request, ip: str = "", mac: str = "", manual: str = "", force: str = ""):
    denied = _require(request) or _require_post(request)
    if denied:
        return denied
    st = load_settings()
    if not st.get("enabled", True):
        return JSONResponse({"ok": False, "code": "ont_disabled", "msg": "光猫功能已关闭"}, status_code=403)
    try:
        target = _validate_target(ip)
    except ValueError as exc:
        return JSONResponse({"ok": False, "code": "bad_target", "msg": str(exc)}, status_code=400)

    is_manual = manual in ("1", "true", "yes")
    gw = await asyncio.to_thread(_gateway_ip)
    # 自动模式只允许默认网关/缓存/用户标记成 ont 的设备，避免把接口变成内网扫描器。
    if not _target_allowed(target, mac, is_manual, gw):
        return JSONResponse({"ok": False, "code": "target_not_allowed",
                             "msg": "只允许读取默认网关、已有读取记录，或手动标记为光猫的设备。"}, status_code=403)
    cached = None if force in ("1", "true", "yes") else get_cached_probe(target, mac)
    if cached:
        result = await asyncio.to_thread(ensure_security, target, mac, cached)
        from_cache = True
    else:
        if _rate_limited(request, target, 5.0):
            return JSONResponse({"ok": False, "code": "rate_limited", "msg": "请求太快，请等几秒再试。"}, status_code=429)
        try:
            result = await asyncio.to_thread(probe_device, target, mac)
        except Exception:
            return JSONResponse({"ok": False, "code": "probe_failed", "msg": "读取失败，设备列表和其他功能不受影响。"}, status_code=502)
        from_cache = False

    raw_info = result.get("info") or {}
    raw_http = result.get("http") or {}
    known_ssid = str(raw_info.get("ssid") or raw_http.get("ssid") or "")
    dev = _public_device(_device_payload(target, mac, is_manual, probe=result, gateway_ip=gw),
                         known_ssid)
    http = _public_http(raw_http, known_ssid)
    info = _public_info(raw_info)
    security = result.get("security") or {"findings": [], "ports": {}}
    return {
        "ok": bool(result.get("ok")),
        "cached": from_cache,
        "device": dev,
        "info": info,
        "http": http,
        "security": security,
        "ip": target,
        "mac": mac,
        "ts": result.get("ts") or time.time(),
    }


@router.get("/export")
async def ont_export(request: Request, ip: str = "", mac: str = "",
                     manual: str = "", format: str = "json"):
    denied = _require(request) or _require_post(request)
    if denied:
        return denied
    st = load_settings()
    if not st.get("enabled", True):
        return JSONResponse({"ok": False, "code": "ont_disabled", "msg": "光猫功能已关闭"}, status_code=403)
    try:
        target = _validate_target(ip)
    except ValueError as exc:
        return JSONResponse({"ok": False, "code": "bad_target", "msg": str(exc)}, status_code=400)
    fmt = (format or "json").strip().lower()
    if fmt not in ("json", "csv"):
        return JSONResponse({"ok": False, "code": "bad_format", "msg": "format 只支持 json/csv"}, status_code=400)
    is_manual = manual in ("1", "true", "yes")
    gw = await asyncio.to_thread(_gateway_ip)
    if not _target_allowed(target, mac, is_manual, gw):
        return JSONResponse({"ok": False, "code": "target_not_allowed",
                             "msg": "只允许导出默认网关、已有读取记录，或手动标记为光猫的设备。"},
                            status_code=403)
    cached = get_cached_probe(target, mac)
    if not cached:
        return JSONResponse({"ok": False, "code": "no_probe_data",
                             "msg": "还没有这台设备的读取结果；先在弹窗里读取一次再导出。"},
                            status_code=409)
    if _rate_limited(request, target, 5.0):
        return JSONResponse({"ok": False, "code": "rate_limited", "msg": "导出太快，请等几秒再试。"}, status_code=429)
    try:
        cached = await asyncio.to_thread(ensure_security, target, mac, cached)
    except Exception:
        pass
    data, count = _export_payload(target, mac, is_manual, probe=cached, gateway_ip=gw)
    if not data:
        return JSONResponse({"ok": False, "code": "export_failed", "msg": "导出数据生成失败"}, status_code=500)
    if fmt == "json":
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        media = "application/json; charset=utf-8"
    else:
        body = _export_csv(data)
        media = "text/csv; charset=utf-8"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = "ont_export_%s_%s.%s" % (_safe_filename_part(target), stamp, fmt)
    headers = {
        "Content-Disposition": 'attachment; filename="%s"' % filename,
        "Cache-Control": "no-store",
        "X-JM-ONT-Items": str(count),
    }
    return Response(content=body, media_type=media, headers=headers)


@router.post("/mark")
async def ont_mark(request: Request):
    denied = _require(request) or _require_post(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "code": "bad_json", "msg": "请求体不是 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "code": "bad_json", "msg": "请求体格式不对"}, status_code=400)
    try:
        target = _validate_target(str(body.get("ip") or ""))
    except ValueError as exc:
        return JSONResponse({"ok": False, "code": "bad_target", "msg": str(exc)}, status_code=400)
    type_ = str(body.get("type") or "auto").strip().lower()
    if type_ not in ("ont", "router", "auto"):
        return JSONResponse({"ok": False, "code": "bad_type", "msg": "只支持 ont/router/auto"}, status_code=400)
    mac = str(body.get("mac") or "").strip()
    ok = set_override(mac=mac, ip=target, type_=type_)
    if not ok:
        return JSONResponse({"ok": False, "code": "save_failed", "msg": "保存手动标记失败"}, status_code=500)
    return {"ok": True, "ip": target, "mac": mac, "type": type_}
