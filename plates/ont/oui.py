#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地 OUI 厂商表。

只放人工核对过的前缀，不打包完整 IEEE 库。键统一是 8 个字符
（例如 ``4c:b1:6c``），查询函数自己把 MAC 归一化。
OUI 只说明厂商，不决定设备类型；类型判断在 classify.py。
"""

from __future__ import annotations

import re

# 2026-11-20：沿用 net_diag.py 里原有的两份小表，合并成一份。
# 新增前缀前先核对 IEEE 注册信息，不要把猜测写进来。
OUI_DB = {
    "4c:b1:6c": "海康威视", "c0:56:e3": "海康威视",
    "f8:ce:07": "海康威视", "fc:5f:49": "海康威视",
    "d4:43:0e": "海康威视",
    "e0:50:8b": "大华", "3c:ef:8c": "大华",
    "04:f9:f8": "大华",
    "f8:a2:d6": "苹果", "a4:b1:97": "苹果",
    # 2026-11-20 用 api.macvendors.com 逐个核对：
    # dc:65:55 = New H3C Intelligence Terminal；d8:bb:c1 = Micro-Star (MSI)；
    # 48:5b:39 = ASUSTek；00:e0:fc = HUAWEI TECHNOLOGIES。
    "d8:bb:c1": "微星(MSI)", "48:5b:39": "华硕(ASUS)", "dc:65:55": "新华三(H3C)",
    "00:e0:fc": "华为",
    "70:a8:d3": "小米", "78:11:dc": "小米",
    "00:e0:4c": "Realtek",
    "b0:25:aa": "TP-Link", "50:c7:bf": "TP-Link", "c0:a4:76": "TP-Link",
    "88:25:2c": "中兴",
    "4c:11:bf": "思科",
    "b4:fb:e4": "锐捷",
    "80:e5:26": "宇视",
    "44:19:b6": "雄迈",
    "20:17:42": "天地伟业",
    "52:54:00": "KVM/QEMU",
    "00:0c:29": "VMware",
    "00:50:56": "VMware",
    # 常见 IoT 芯片。只作 iot 的软提示，不当光猫证据。
    "24:0a:c4": "乐鑫", "30:ae:a4": "乐鑫",
    "84:f3:eb": "乐鑫", "a4:cf:12": "乐鑫",
}

# 这些厂商做光猫，也做路由器/AP/手机。只算“光猫厂商”软证据。
ONT_VENDOR_KEYS = (
    "华为", "huawei", "中兴", "zte", "烽火", "fiberhome", "九联", "unionman",
    "天邑", "tewa", "创维", "skyworth", "兆能", "znergy", "中移", "中国移动",
    "中国电信", "中国联通",
)

PHONE_VENDOR_KEYS = (
    "苹果", "apple", "小米", "xiaomi", "红米", "redmi", "oppo", "vivo",
    "三星", "samsung", "华为", "huawei", "荣耀", "honor", "一加", "oneplus",
)

CAMERA_VENDOR_KEYS = ("海康", "hikvision", "大华", "dahua", "宇视", "uniview", "雄迈", "xiongmai", "天地伟业", "tiandy")
IOT_VENDOR_KEYS = ("乐鑫", "espressif", "tuya", "涂鸦", "realtek")
NETWORK_VENDOR_KEYS = ("tp-link", "tplink", "锐捷", "ruijie", "思科", "cisco", "华三", "h3c", "网件", "netgear")


def normalize_mac(mac: str) -> str:
    """把 MAC 归一化成小写冒号格式；非法返回空串。"""
    s = (mac or "").strip().lower().replace("-", ":").replace(".", ":")
    s = re.sub(r"[^0-9a-f:]", "", s)
    if re.match(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$", s):
        return s
    return ""


def mac_prefix(mac: str) -> str:
    """取 OUI 前缀（8 字符，带两个冒号）。"""
    m = normalize_mac(mac)
    return m[:8] if m else ""


def lookup_oui(mac: str) -> str:
    """返回厂商名；查不到返回“未知设备”。"""
    prefix = mac_prefix(mac)
    if not prefix:
        return "未知设备"
    return OUI_DB.get(prefix, "未知设备")


def is_random_mac(mac: str) -> bool:
    """本地管理位为 1 的 MAC（手机私有地址、虚拟网卡常见）。"""
    m = normalize_mac(mac)
    if not m:
        return False
    try:
        return bool(int(m[:2], 16) & 0x02)
    except Exception:
        return False


def _contains_any(text: str, keys) -> bool:
    low = (text or "").lower()
    return any(k.lower() in low for k in keys)


def is_ont_vendor(vendor: str) -> bool:
    return _contains_any(vendor, ONT_VENDOR_KEYS)


def vendor_kind(vendor: str) -> str:
    """给分类器用的厂商大类提示，不直接决定类型。"""
    if not vendor or vendor == "未知设备":
        return "unknown"
    if _contains_any(vendor, CAMERA_VENDOR_KEYS):
        return "camera"
    if _contains_any(vendor, IOT_VENDOR_KEYS):
        return "iot"
    if _contains_any(vendor, ("虚拟机", "vmware", "kvm", "qemu")):
        return "virtual"
    if _contains_any(vendor, NETWORK_VENDOR_KEYS):
        return "network"
    if _contains_any(vendor, ONT_VENDOR_KEYS):
        return "ont_vendor"
    if _contains_any(vendor, PHONE_VENDOR_KEYS):
        return "phone"
    return "unknown"


def vendor_display(vendor: str) -> str:
    """去掉括号里的英文，列表里更好读；未知保持原样。"""
    v = (vendor or "").strip()
    if not v:
        return "未知设备"
    return re.sub(r"\([^)]*\)$", "", v).strip() or v
