#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零流量设备分类。

规则（P2.1）：
- 本机 -> pc high。
- 只有拿到光猫硬证据才判 ont：页面标题/正文的 PON/光猫关键词，
  或 TR-064 描述里的 PON 信息/型号模式。
- OUI 只定厂商，单独不能判 ont；端口 7547 也不是光猫独有，只算候选。
- 默认网关没有硬证据时判 router，不判 ont。
- 用户手动覆盖（type_override）优先于自动分类。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .oui import (
    is_ont_vendor, lookup_oui, normalize_mac, vendor_display, vendor_kind,
)
from .probe import (
    AP_TITLE_PATTERNS, ONT_TITLE_PATTERNS, PON_BODY_STRONG_PATTERNS,
    ROUTER_TITLE_PATTERNS, SWITCH_TITLE_PATTERNS, get_cached_probe,
)
from .store import load_overrides

# 型号里出现这些片段时，TR-064 的 DeviceInfo 可以当光猫硬证据。
ONT_MODEL_PATTERNS = (
    r"\bhg\d", r"\bf\d{3}\b", r"\bung\d", r"\ban\d{4}\b", r"\bgm\d", r"\bont\b",
    r"\bgpon\b", r"\bepon\b", r"\bxgpon\b",
)


def _has(pattern: str, text: str) -> bool:
    return bool(re.search(pattern, text or "", re.I))


def _short(value: str, limit: int = 60) -> str:
    s = re.sub(r"\s+", " ", str(value or "")).strip()
    return s[:limit]


def _ports_from_cache(cached: Optional[Dict[str, Any]]) -> Dict[str, bool]:
    if not cached:
        return {}
    sec = cached.get("security") or {}
    ports = sec.get("ports") or {}
    return {str(k): bool(v) for k, v in ports.items()}


def classify_device(dev: Dict[str, Any], gateway_ip: str = "",
                    probe: Optional[Dict[str, Any]] = None,
                    override: str = "") -> Dict[str, Any]:
    """返回要合并进设备行的分类字段；不修改传入的 dev。"""
    d = dict(dev or {})
    ip = str(d.get("ip") or "")
    mac = normalize_mac(str(d.get("mac") or ""))
    is_local = bool(d.get("is_local"))
    is_gateway = bool(d.get("is_gateway")) or bool(gateway_ip and ip == gateway_ip)
    oui_vendor = str(d.get("oui_vendor") or lookup_oui(mac) or "未知设备")
    vkind = vendor_kind(oui_vendor)

    cached = probe
    if cached is None:
        # 网关指纹由 maybe_probe_gateway 每 10 分钟刷新；分类侧不要因为缓存过 10 分钟
        # 就把光猫打回路由器。其他设备按 10 分钟过期。
        cached = get_cached_probe(ip, mac, max_age=(0 if is_gateway else 600.0))
    http: Dict[str, Any] = {}
    if isinstance(cached, dict):
        http = cached.get("http") if isinstance(cached.get("http"), dict) else cached
    if not isinstance(http, dict):
        http = {}

    probe_ok = bool(http.get("ok"))
    title = str(http.get("title") or "")
    server = str(http.get("server") or "")
    tr064 = http.get("tr064") if isinstance(http.get("tr064"), dict) else {}
    model = str(http.get("model") or tr064.get("model") or "")
    manufacturer = str(http.get("manufacturer") or tr064.get("manufacturer") or "")
    ports = _ports_from_cache(cached)
    port7547 = bool(ports.get("7547"))

    hard: List[str] = []
    if title and any(_has(p, title) for p in ONT_TITLE_PATTERNS):
        hard.append("http.title:" + _short(title))
    # 即使调用方手动传了 body_hits，也只认 PON 协议强词，且必须有 pon/ont/loid 上下文；
    # 光模块/SFP/单独的光功率不能当硬证据。
    raw_body_hits = http.get("body_hits") or []
    body_hits = [h for h in raw_body_hits
                 if any(_has(p, str(h)) for p in PON_BODY_STRONG_PATTERNS)]
    if not (http.get("pon_context") or http.get("pon_registration") or tr064.get("is_pon")):
        body_hits = []
    if body_hits:
        hard.append("http.pon:" + ",".join(str(x) for x in body_hits[:3]))
    if tr064.get("is_pon"):
        hard.append("tr064.pon")
    if model and any(_has(p, model) for p in ONT_MODEL_PATTERNS):
        hard.append("tr064.model:" + _short(model))

    soft: List[str] = []
    if oui_vendor and oui_vendor != "未知设备":
        soft.append("oui:" + vendor_display(oui_vendor))
    if is_gateway:
        soft.append("gateway")
    if title:
        soft.append("http.title:" + _short(title))
    if server:
        soft.append("http.server:" + _short(server, 30))
    if tr064.get("is_igd"):
        soft.append("tr064.igd")
    if port7547:
        soft.append("port:7547")
    if http.get("login_hits"):
        soft.append("http.login")
    optical_hits = http.get("optical_hits") or []
    if optical_hits:
        soft.append("http.optical:" + ",".join(str(x) for x in optical_hits[:3]))

    hard_ont = bool(hard)
    page_router = bool(title and any(_has(p, title) for p in ROUTER_TITLE_PATTERNS))
    page_ap = bool(title and any(_has(p, title) for p in AP_TITLE_PATTERNS))
    page_switch = bool(title and any(_has(p, title) for p in SWITCH_TITLE_PATTERNS))
    # 反证例外：TR-064 明确是 PON，或页面出现 LOID/ONT 注册。
    strong_pon = bool(tr064.get("is_pon") or http.get("pon_registration"))
    negative_page = bool((page_switch or page_ap or page_router) and not strong_pon)
    candidate = bool(
        (hard_ont or (is_ont_vendor(oui_vendor) and len(soft) >= 2) or (port7547 and len(soft) >= 2))
        and not negative_page
    )

    device_type = "unknown"
    confidence = "unknown"
    mode = "unknown"

    if is_local:
        device_type, confidence = "pc", "high"
        hard = ["local"]
    elif d.get("manual"):
        device_type, confidence = "ont", "high"
        hard = ["user.manual"] + hard
        mode = "router" if is_gateway else "unknown"
    elif override == "ont":
        device_type, confidence = "ont", "high"
        hard = ["user.mark"] + hard
        mode = "router" if is_gateway else "unknown"
    elif override == "router":
        device_type, confidence = "router", "high"
        hard = ["user.not_ont"] + hard
    elif page_switch and not strong_pon:
        # 反证优先：标题明确是交换机时，即使正文出现 GPON/光模块，也先判交换机。
        device_type, confidence = "switch", "high"
        mode = "unknown"
    elif page_ap and not strong_pon:
        device_type, confidence = "ap", "high"
        mode = "unknown"
    elif page_router and not strong_pon:
        # AX3000/TL-WDR 等路由器页面可能写“支持 GPON/EPON 上行”，不能据此判光猫。
        device_type, confidence = "router", ("high" if (probe_ok or tr064.get("is_igd")) else "medium")
        mode = "router" if is_gateway else "unknown"
    elif hard_ont:
        device_type = "ont"
        confidence = "high" if is_gateway else "medium"
        mode = "router" if is_gateway else "bridge"
    elif is_gateway:
        device_type = "router"
        confidence = "high" if (tr064.get("is_igd") or page_router or probe_ok) else "medium"
        mode = "router"
    elif page_ap:
        device_type, confidence = "ap", "high"
    elif page_switch:
        device_type, confidence = "switch", "high"
    elif page_router:
        device_type, confidence = "router", "medium"
    elif vkind in ("iot", "camera"):
        device_type, confidence = "iot", "medium"
    elif vkind == "phone":
        device_type, confidence = "phone", "low"

    evidence = []
    for item in (hard + soft):
        s = _short(item, 70)
        if s and s not in evidence:
            evidence.append(s)
    evidence = evidence[:8]

    vendor_out = str(d.get("vendor") or "").strip()
    if not vendor_out or vendor_out in ("未知设备", "未知", "unknown", "Unknown"):
        vendor_out = manufacturer or oui_vendor
    if is_local:
        # 本机行显示“我的电脑”，不要被网卡厂商覆盖；用户别名会在后面由 inject_device_aliases 覆盖。
        vendor_out = str(d.get("name") or d.get("vendor") or "我的电脑")

    ont = {
        "candidate": candidate,
        "mode": mode if device_type == "ont" else ("router" if is_gateway else "unknown"),
        "vendor": manufacturer or (oui_vendor if oui_vendor != "未知设备" else ""),
        "model": model,
        "firmware": str(http.get("firmware") or tr064.get("software_version") or ""),
        "wan_type": str(http.get("wan_type") or ""),
        "ssid": str(http.get("ssid") or ""),
        "adapter": "generic" if (probe_ok or tr064.get("present")) else "unsupported",
        "supported": bool(probe_ok or tr064.get("present")),
        "source": ("tr064" if tr064.get("present") else ("http" if probe_ok else ("user" if (override or d.get("manual")) else "none"))),
        "last_read": http.get("ts") or (cached or {}).get("ts") or 0,
    }

    return {
        "device_type": device_type,
        "confidence": confidence,
        "type_confidence": confidence,
        "type_evidence": evidence,
        "oui_vendor": oui_vendor,
        "vendor": vendor_out,
        "is_gateway": is_gateway,
        "type_override": override or None,
        "ont": ont,
    }


def annotate_devices(devices: List[Dict[str, Any]], gateway_ip: str = "") -> List[Dict[str, Any]]:
    """给设备列表补分类字段；任何异常都降级成 unknown，不影响列表。"""
    if not isinstance(devices, list):
        return devices
    try:
        overrides = load_overrides()
    except Exception:
        overrides = {}
    for d in devices:
        if not isinstance(d, dict):
            continue
        try:
            mac = normalize_mac(str(d.get("mac") or ""))
            key = mac if mac else ("ip:" + str(d.get("ip") or ""))
            rec = overrides.get(key)
            override = str(rec.get("type") or "") if isinstance(rec, dict) else ""
            out = classify_device(d, gateway_ip=gateway_ip, override=override)
            d.update(out)
        except Exception:
            d.setdefault("device_type", "unknown")
            d.setdefault("confidence", "unknown")
            d.setdefault("type_confidence", d.get("confidence", "unknown"))
            d.setdefault("type_evidence", [])
            d.setdefault("is_gateway", bool(gateway_ip and d.get("ip") == gateway_ip))
    return devices
