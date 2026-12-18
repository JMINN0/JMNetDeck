#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
网络诊断模块 - WebSocket实时推送架构
检测:广播风暴、网络环路、ARP欺骗
"""

import subprocess
import re
import struct
import time
import threading
import asyncio
import socket
import json
from pathlib import Path
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect, Form
from fastapi.responses import JSONResponse
# 【性能优化】psutil已局部化到get_active_interfaces函数内,消除启动阻塞

from . import PlateInfo, PlateRegistry
from .transfer import deny_non_admin, ws_trusted
from .ont.oui import lookup_oui
from .ont.classify import annotate_devices
from .ont.store import load_settings
from .ont.probe import maybe_probe_gateway

# ===== Windows 子进程统一隐藏窗口（2026-11-06）=====
# Windows Terminal 作为默认终端宿主时，每个 console 子进程都会弹一个窗口；
# ping/tracert 并发扫描会瞬间堆出几百个窗口。这里统一加 CREATE_NO_WINDOW +
# STARTF_USESHOWWINDOW，不改并发、不限速。
_CNW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0)
_SI = None
if hasattr(subprocess, "STARTUPINFO"):
    _SI = subprocess.STARTUPINFO()
    _SI.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)


def _hidden_flags(cmd, kw):
    # shell=True 和 powershell/pwsh 拿不到 DETACHED 的输出，退回 CREATE_NO_WINDOW；
    # 直接 exec（ping/tracert/arp/netsh/ipconfig 等大头）用 DETACHED_PROCESS，完全不建 conhost。
    if kw.get("shell"):
        return _CNW
    if isinstance(cmd, (list, tuple)) and cmd:
        exe = str(cmd[0]).lower().replace("\\", "/").rsplit("/", 1)[-1]
        if exe in ("powershell", "powershell.exe", "pwsh", "pwsh.exe", "cmd", "cmd.exe"):
            return _CNW
    return _DETACHED


def _run(cmd, **kw):
    kw.setdefault("creationflags", _hidden_flags(cmd, kw))
    if _SI is not None:
        kw.setdefault("startupinfo", _SI)
    return subprocess.run(cmd, **kw)


def _popen(cmd, **kw):
    kw.setdefault("creationflags", _hidden_flags(cmd, kw))
    if _SI is not None:
        kw.setdefault("startupinfo", _SI)
    return subprocess.Popen(cmd, **kw)


def _check_output(cmd, **kw):
    kw.setdefault("creationflags", _hidden_flags(cmd, kw))
    if _SI is not None:
        kw.setdefault("startupinfo", _SI)
    return subprocess.check_output(cmd, **kw)


def _async_exec(*args, **kw):
    # asyncio 的 Windows 子进程最终也走 subprocess.Popen，这里统一不建控制台。
    kw.setdefault("creationflags", _hidden_flags(args[0] if args else "", kw))
    return asyncio.create_subprocess_exec(*args, **kw)


net_diag_app = APIRouter()

# ========== 【Gemini设备别名持久化】持久化存储引擎 ==========
DEVICE_NAMES_FILE = Path(__file__).parent.parent / "device_names.json"  # 项目根目录
GATEWAY_HISTORY_FILE = Path(__file__).parent.parent / "data" / "gateway_history.json"

def normalize_mac(mac: str) -> str:
    """MAC格式标准化:小写+冒号分隔,防止格式差异导致识别失败"""
    if not mac:
        return ""
    # 移除所有分隔符(横杠、冒号、空格、点),转为小写
    mac_clean = mac.lower().replace("-", "").replace(":", "").replace(" ", "").replace(".", "")
    # 重新用冒号分隔
    return ":".join([mac_clean[i:i+2] for i in range(0, len(mac_clean), 2)])

def load_device_names() -> dict:
    """加载设备别名账本,文件不存在返回空字典"""
    try:
        if DEVICE_NAMES_FILE.exists():
            with open(DEVICE_NAMES_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        print(f"[设备账本] 加载失败: {e}")
    return {}

def save_device_names(names_dict: dict):
    """原子化写入账本:先写临时文件再重命名,防止断电损坏"""
    import tempfile
    import os
    try:
        temp_file = DEVICE_NAMES_FILE.parent / f"device_names.tmp"
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(names_dict, f, ensure_ascii=False, indent=2)
        # Atomic rename
        os.replace(str(temp_file), str(DEVICE_NAMES_FILE))
        print(f"[设备账本] 已保存 {len(names_dict)} 条别名")
    except Exception as e:
        print(f"[设备账本] 保存失败: {e}")

def save_device_name(mac: str, alias: str) -> bool:
    """保存单个设备别名"""
    mac_norm = normalize_mac(mac)
    names_dict = load_device_names()
    names_dict[mac_norm] = alias
    save_device_names(names_dict)
    return True

def inject_device_aliases(devices: list) -> list:
    """查表换名: 用户别名 > 自动命名(路由追踪); 并保留 is_new 语义"""
    names_dict = load_device_names()
    auto_names = load_auto_names()
    for dev in devices:
        mac_norm = normalize_mac(dev.get("mac", ""))
        if mac_norm and mac_norm in names_dict:
            dev["alias"] = names_dict[mac_norm]  # 添加alias字段
            # 【Gemini覆盖】用户别名直接替换vendor,不留括号
            dev["vendor"] = names_dict[mac_norm]
            # 【V64 修复】同时覆盖 name 字段 (前端 l2_devices 走 d.name fallback)
            dev["name"] = names_dict[mac_norm]
        elif mac_norm and mac_norm in auto_names:
            # 【20260926】路由追踪自动命名(不覆盖用户命名)
            _auto = auto_names[mac_norm].get("name", "")
            if _auto:
                dev["alias"] = _auto
                dev["vendor"] = _auto
                dev["name"] = _auto
                dev["alias_auto"] = True
        # 【V62 任务 2】未在账本中的 MAC → is_new=true → 前端闪烁提示
        if mac_norm and mac_norm not in names_dict:
            dev["is_new"] = True
    return devices


# ========== 【20260926】局域网设备：进出事件 / 已知账本 / 自动命名 ==========
LAN_EVENTS_FILE = Path(__file__).parent.parent / "lan_events.json"
LAN_KNOWN_FILE = Path(__file__).parent.parent / "lan_known.json"
LAN_AUTO_NAMES_FILE = Path(__file__).parent.parent / "lan_auto_names.json"
LAN_MAC_HIST_FILE = Path(__file__).parent.parent / "lan_mac_history.json"  # 【v150】IP-MAC 历史监测


def _load_json_safe(path, default):
    try:
        if path.exists():
            with open(path, "r", encoding="utf-8-sig") as f:
                return json.load(f)
    except Exception as e:
        print(f"[LAN账本] 加载失败 {path.name}: {e}")
    return default


def _save_json_atomic(path, data):
    try:
        tmp = str(path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        import os as _os
        _os.replace(tmp, str(path))
    except Exception as e:
        print(f"[LAN账本] 保存失败 {path.name}: {e}")


def load_auto_names() -> dict:
    return _load_json_safe(LAN_AUTO_NAMES_FILE, {})


def record_lan_event(evt: dict):
    """进出事件落盘(保留最近200条)"""
    events = _load_json_safe(LAN_EVENTS_FILE, [])
    events.append(evt)
    _save_json_atomic(LAN_EVENTS_FILE, events[-200:])


def mark_known(devices: list) -> dict:
    """已记录设备账本: 首次见到的设备 known=False(陌生), 见过则 known=True"""
    known = _load_json_safe(LAN_KNOWN_FILE, {})
    now = time.time()
    result = {}
    for d in devices:
        m = _norm_mac(d.get("mac", ""))
        if not m:
            d["known"] = False
            continue
        if m in known:
            d["known"] = True
            d["first_seen"] = known[m].get("first_seen")
            known[m]["last_seen"] = now
            d["last_seen"] = now
        else:
            d["known"] = False
            known[m] = {"first_seen": now, "last_seen": now}
        result[m] = d.get("known", False)
    _save_json_atomic(LAN_KNOWN_FILE, known)
    return result


def _default_gateway_ip() -> str:
    """【v150】读默认路由网关(供 MAC 历史监测标记网关变化; 失败返回空串)"""
    import subprocess
    try:
        out = _run(["route", "print", "0.0.0.0"], capture_output=True, timeout=3).stdout.decode("gbk", errors="ignore")
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
                return parts[2]
    except Exception:
        pass
    return ""


_GW_IP_CACHE = {"ip": "", "ts": 0.0}


def _default_gateway_ip_cached(ttl: float = 60.0) -> str:
    """默认网关 60 秒缓存：10 秒轮询里不要每轮 route print。"""
    now = time.time()
    try:
        if _GW_IP_CACHE.get("ip") and (now - float(_GW_IP_CACHE.get("ts") or 0)) < ttl:
            return _GW_IP_CACHE["ip"]
    except Exception:
        pass
    ip = _default_gateway_ip()
    if ip:
        _GW_IP_CACHE["ip"] = ip
        _GW_IP_CACHE["ts"] = now
        return ip
    return _GW_IP_CACHE.get("ip") or ""


def _gateway_mac_from_devices(devices: list, gateway_ip: str) -> str:
    """从 ARP/NDP 列表里找网关 MAC；找不到返回空串。"""
    if not gateway_ip:
        return ""
    for d in devices or []:
        if d.get("ip") == gateway_ip:
            m = _norm_mac(d.get("mac", ""))
            if m:
                return m
    return ""


def _ont_maybe_probe_gateway(devices: list, gateway_ip: str):
    """启动/网关变化时触发一次只读网关指纹；不阻塞调用方。"""
    try:
        maybe_probe_gateway(gateway_ip, _gateway_mac_from_devices(devices, gateway_ip))
    except Exception as _e:
        print(f"[ONT] 网关指纹触发失败: {_e}")


def _update_mac_history(devices: list) -> list:
    """【v150】IP-MAC 历史监测: 同一 IP 的 MAC 发生变化 → 记为可疑变化
    返回 [{"ip","old","new","is_gateway","ts"}]; 历史文件保存每个 IP 最近一次的 MAC
    本机自己的行不参与(优雅跳过), 避免自己换网卡等操作产生噪声
    """
    hist = _load_json_safe(LAN_MAC_HIST_FILE, {})
    now = time.time()
    changed = []
    out = dict(hist)
    # 【v150b】先按 IP 归并: 同一 IP 多行时优先取与历史一致的 MAC, 每轮每个 IP 最多报一次
    by_ip = {}
    for d in devices or []:
        ip = d.get("ip", "")
        mac = _norm_mac(d.get("mac", ""))
        if not ip or "." not in ip or not mac or d.get("is_local"):
            continue
        if mac.startswith("00:15:5d"):
            continue  # 【v150b】Hyper-V/WSL 虚拟网卡不进历史, 避免虚拟机重启造成误报
        by_ip.setdefault(ip, [])
        if mac not in by_ip[ip]:
            by_ip[ip].append(mac)
    for ip, macs in by_ip.items():
        rec = hist.get(ip)
        old = (rec or {}).get("mac") or ""
        if old and old in macs:
            cur = old  # 与历史一致的那一行优先, 视为未变化
        else:
            cur = macs[0]
        if old and old != cur:
            changed.append({"ip": ip, "old": old, "new": cur, "ts": now})
            for d in devices:
                if d.get("ip") == ip and _norm_mac(d.get("mac", "")) == cur:
                    d["mac_changed"] = True
                    d["prev_mac"] = old
            out[ip] = {"mac": cur, "ts": now, "prev_mac": old, "prev_ts": rec.get("ts")}
        else:
            out[ip] = {"mac": cur, "ts": now}
    # 【v150b】清理: 30 天没再出现的条目删除, 防历史文件无限增长
    _cut = now - 30 * 86400
    for _ip_old in [k for k, v in out.items() if (v or {}).get("ts", 0) < _cut]:
        del out[_ip_old]
    if changed:
        gw = _default_gateway_ip() or (diag_state.get("matrix_gateway") or "").strip()
        for c in changed:
            c["is_gateway"] = bool(gw) and c["ip"] == gw
    _save_json_atomic(LAN_MAC_HIST_FILE, out)
    return changed


def _dns_query_a(server: str, domain: str, timeout: float = 1.5):
    """【v150】最小 DNS A 记录查询(原生 UDP); 返回 (rcode, [ips]) 或 None(无响应/解析失败)"""
    import socket as _ds
    import struct as _dstruct
    import random as _drand
    try:
        tid = _drand.randint(1, 65535)
        pkt = _dstruct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0)
        for _part in domain.split("."):
            pkt += bytes([len(_part)]) + _part.encode("ascii")
        pkt += b"\x00" + _dstruct.pack("!HH", 1, 1)
        s = _ds.socket(_ds.AF_INET, _ds.SOCK_DGRAM)
        s.settimeout(timeout)
        try:
            s.sendto(pkt, (server, 53))
            data, _ = s.recvfrom(512)
        finally:
            s.close()
        if len(data) < 12:
            return None
        rid, flags, qd, an, _ns, _ar = _dstruct.unpack("!HHHHHH", data[:12])
        if rid != tid:
            return None
        rcode = flags & 0x000F
        pos = 12
        for _ in range(qd):
            while pos < len(data):
                if data[pos] == 0:
                    pos += 1
                    break
                if data[pos] & 0xC0 == 0xC0:
                    pos += 2
                    break
                pos += 1 + data[pos]
            pos += 4
        ips = []
        for _ in range(an):
            if pos + 12 > len(data):
                break
            if data[pos] & 0xC0 == 0xC0:
                pos += 2
            else:
                while pos < len(data):
                    if data[pos] == 0:
                        pos += 1
                        break
                    if data[pos] & 0xC0 == 0xC0:
                        pos += 2
                        break
                    pos += 1 + data[pos]
            if pos + 10 > len(data):
                break
            _atype, _acls, _attl, _alen = _dstruct.unpack("!HHIH", data[pos:pos + 10])
            pos += 10
            if _atype == 1 and _alen == 4 and pos + 4 <= len(data):
                ips.append(".".join(str(b) for b in data[pos:pos + 4]))
            pos += _alen
        return (rcode, ips)
    except Exception:
        return None


def _check_gateway_drift(gw):
    """记录默认网关变化，短时间内从 3.x 跳到 4.x 时提示可能有多个 DHCP/私接路由。"""
    now = time.time()
    data = {"gateway": "", "ts": 0.0, "changes": []}
    try:
        if GATEWAY_HISTORY_FILE.exists():
            data.update(json.loads(GATEWAY_HISTORY_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    prev = (data.get("gateway") or "").strip()
    changed = bool(prev and gw and prev != gw)
    if changed:
        data.setdefault("changes", []).append({"old": prev, "new": gw, "ts": now})
        data["changes"] = data["changes"][-10:]
    data["gateway"] = gw
    data["ts"] = now
    try:
        GATEWAY_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        GATEWAY_HISTORY_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    recent = [c for c in data.get("changes", []) if now - float(c.get("ts") or 0) <= 900]
    if not changed:
        return {"changed": False, "old": prev, "new": gw, "count": len(recent)}
    return {"changed": True, "old": prev, "new": gw, "seconds": int(now - float(data["changes"][-1]["ts"])),
            "count": len(recent)}


def _check_dhcp_dns():
    """【v150】DHCP/DNS 体检: 静态IP与网段、DHCP 服务器、DNS 响应与异常解析
    返回 {"dhcp": {"level","msg"}, "dns": {"level","msg"}, "evidence": {...}}
    level 取值: ok / yellow(可优化) / orange(影响使用) / red(断网级)
    """
    import subprocess
    import re as _re2
    import socket as _s2
    result = {"dhcp": {"level": "ok", "msg": "正常"}, "dns": {"level": "ok", "msg": "正常"}, "evidence": {}}
    local_ip = ""
    try:
        _t = _s2.socket(_s2.AF_INET, _s2.SOCK_DGRAM)
        _t.connect(("223.5.5.5", 53))
        local_ip = _t.getsockname()[0]
        _t.close()
    except Exception:
        pass
    if local_ip.startswith(("198.18.", "198.19.")):
        # 【v150b】TUN 代理抢默认路由时换用物理网卡地址, 避免把虚拟网卡当主网卡体检
        try:
            import psutil as _ps2
            for _n2, _as2 in _ps2.net_if_addrs().items():
                if any(v in _n2.lower() for v in ("tun", "tap", "wsl", "vethernet", "virtual", "vpn")):
                    continue
                for _a2 in _as2:
                    if _a2.family == _s2.AF_INET and _a2.address and not _a2.address.startswith(("127.", "169.254.", "198.18.", "198.19.")):
                        local_ip = _a2.address
                        break
                if not local_ip.startswith(("198.18.", "198.19.")):
                    break
        except Exception:
            pass
    info = {"dhcp_enabled": None, "gateway": "", "dhcp_server": "", "dns": []}
    try:
        out = _check_output("ipconfig /all", shell=True, timeout=8)
        try:
            txt = out.decode("utf-8")
        except Exception:
            txt = out.decode("gbk", errors="ignore")
        cur = {}
        cur_lines = []
        sections = []
        def _flush():
            if cur.get("ip"):
                d = dict(cur)
                d["_lines"] = list(cur_lines)
                sections.append(d)
        for line in txt.splitlines():
            s = line.strip()
            if ("适配器" in s or "adapter" in s.lower()) and s.endswith(":"):
                _flush()
                cur = {}
                cur_lines = []
                continue
            cur_lines.append(line)
            m = _re2.match(r"(?:IPv4 地址|IPv4 Address)[.\s]*:\s*(\d+\.\d+\.\d+\.\d+)", s)
            if m and "ip" not in cur:
                cur["ip"] = m.group(1)
                continue
            if "DHCP 已启用" in s or "DHCP Enabled" in s:
                cur["dhcp_enabled"] = ("是" in s) or ("yes" in s.lower())
                continue
            m = _re2.match(r"(?:DHCP 服务器|DHCP Server)[.\s]*:\s*(\d+\.\d+\.\d+\.\d+)", s)
            if m:
                cur["dhcp_server"] = m.group(1)
                continue
            m = _re2.match(r"(?:子网掩码|Subnet Mask)[.\s]*:\s*(\d+\.\d+\.\d+\.\d+)", s)
            if m:
                cur["mask"] = m.group(1)
                continue
        _flush()
        for sec in sections:
            if sec.get("ip") == local_ip:
                info = sec
                break
        # 【v150b】默认网关与 DNS 用两段式提取: 值可能写在标签行, 也可能是下一行的续行
        # (本机网卡先列 IPv6 网关 fe80::, IPv4 网关在续行; DNS 第二项也在续行)
        sec_lines = info.get("_lines") or []
        for _i, _ln in enumerate(sec_lines):
            if "默认网关" in _ln or "Default Gateway" in _ln:
                _ips = _re2.findall(r"\d+\.\d+\.\d+\.\d+", _ln)
                if _ips:
                    info["gateway"] = _ips[0]
                else:
                    for _j in range(_i + 1, min(_i + 3, len(sec_lines))):
                        _m2 = _re2.match(r"^\s*(\d+\.\d+\.\d+\.\d+)\s*$", sec_lines[_j])
                        if _m2:
                            info["gateway"] = _m2.group(1)
                            break
                break
        _dns_found = []
        for _i, _ln in enumerate(sec_lines):
            if ("DNS 服务器" in _ln) or ("DNS Servers" in _ln):
                _ips = _re2.findall(r"\d+\.\d+\.\d+\.\d+", _ln)
                _dns_found.extend(_ips)
                # 【v150b】续行可能是 IPv6 地址(先列 v6 DNS 的情况), 单 token 行继续扫, 遇到标签行或空行才停
                for _j in range(_i + 1, len(sec_lines)):
                    _ln2 = sec_lines[_j].strip()
                    if not _ln2:
                        break
                    if not _re2.match(r"^\S+$", _ln2):
                        break
                    _m2 = _re2.match(r"^(\d+\.\d+\.\d+\.\d+)$", _ln2)
                    if _m2:
                        _dns_found.append(_m2.group(1))
                break
        if _dns_found:
            info["dns"] = _dns_found[:2]
        if not info.get("dns"):
            for sec in sections:
                if sec.get("dns"):
                    info["dns"] = sec["dns"]
                    break
    except Exception:
        pass

    def _segt(x):
        return ".".join(x.split(".")[:3]) + "." if x and x.count(".") == 3 else ""

    def _same_subnet(a, b, mask):
        # 【v150b】有子网掩码时按掩码判断(兼容 /16 等大网段), 没有时退回前三段比较
        try:
            import ipaddress as _ipa2
            if mask and mask.count(".") == 3:
                _net = _ipa2.IPv4Network(f"{a}/{mask}", strict=False)
                return _ipa2.IPv4Address(b) in _net
        except Exception:
            pass
        return _segt(a) == _segt(b)

    gw = info.get("gateway") or ""
    dhcp = {"level": "ok", "msg": "正常"}
    if local_ip.startswith("169.254."):
        dhcp = {"level": "red", "msg": "没有获取到有效 IP(169.254 自动地址), DHCP 可能失效或网线没连好"}
    elif info.get("dhcp_enabled") is False:
        if gw and local_ip and not _same_subnet(local_ip, gw, info.get("mask")):
            dhcp = {"level": "orange", "msg": f"本机是手动静态 IP({local_ip}), 而且与网关({gw})不在同一网段, 会影响上网; 建议改回自动获取, 或者改成正确网段"}
        else:
            dhcp = {"level": "yellow", "msg": f"本机是手动静态 IP({local_ip}); 如果不是有意设置的, 建议改回自动获取(DHCP)"}
    elif info.get("dhcp_enabled") is True:
        dserv = info.get("dhcp_server") or ""
        if dserv and gw and not _same_subnet(dserv, gw, info.get("mask")):
            dhcp = {"level": "orange", "msg": f"DHCP 服务器地址({dserv})与网关({gw})不在同一网段, 地址分配可能有问题"}
        elif not gw:
            dhcp = {"level": "yellow", "msg": "没有读到默认网关; 如果无法上网, 检查路由器连接"}
    else:
        # 【v150c】读不到网卡配置(段没匹配上或异常): 不冒充"正常", 标记未检测
        dhcp = {"level": "none", "msg": "没有读到本机网卡配置, DHCP 体检未完成"}
    drift = _check_gateway_drift(gw) if gw else None
    if drift and drift.get("changed") and drift.get("seconds", 9999) <= 900:
        dmsg = ("默认网关在 %s 秒内从 %s 变成 %s，可能有多个 DHCP 服务器或私接路由器在抢地址。"
                "请检查工位、会议室和角落有没有私自接入的路由器；二级路由的主线要插 WAN 口，"
                "插 LAN 口就必须关掉它的 DHCP。" % (drift.get("seconds"), drift.get("old"), drift.get("new")))
        if dhcp.get("level") in ("ok", "yellow"):
            dhcp = {"level": "red" if drift.get("count", 0) >= 2 else "orange", "msg": dmsg}
        elif dhcp.get("msg"):
            dhcp["msg"] = dhcp["msg"] + "；" + dmsg
    result["dhcp"] = dhcp

    dns_list = info.get("dns") or []
    dns = {"level": "ok", "msg": "正常"}
    if not dns_list:
        dns = {"level": "yellow", "msg": "没有读到 DNS 服务器地址"}
    else:
        srv = dns_list[0]
        sys_fail = False
        hijack_msg = ""
        got_a = False
        for dom in ("www.baidu.com", "www.qq.com"):
            r = _dns_query_a(srv, dom, timeout=1.5)
            if r is None or r[0] != 0:
                sys_fail = True
                break
            if not r[1]:
                # 【v150b】rcode=0 但没有 A 记录(CNAME-only 或响应截断) → 不算失败, 换下一个域名
                continue
            got_a = True
            fake = [ip for ip in r[1] if ip.startswith("198.18.") or ip.startswith("198.19.")]
            bad = [ip for ip in r[1] if _ip_is_upstream_private(ip) or ip.startswith("0.")]
            if fake:
                hijack_msg = f"系统 DNS({srv})把 {dom} 解析到 {fake[0]}(代理软件 fake-IP 网段), 属于代理环境现象"
                break
            if bad:
                hijack_msg = f"系统 DNS({srv})把 {dom} 解析到 {bad[0]}(内网/保留地址), 疑似 DNS 被劫持或网关拦截"
                break
        if hijack_msg:
            lvl = "yellow" if "fake-IP" in hijack_msg else "orange"
            dns = {"level": lvl, "msg": hijack_msg}
        elif sys_fail:
            pub = _dns_query_a("223.5.5.5", "www.baidu.com", timeout=2.0)
            if pub is not None and pub[0] == 0 and pub[1]:
                dns = {"level": "orange", "msg": f"系统 DNS({srv})没有正常响应, 直连公共 DNS 可以解析; 上网可能变慢或部分网站打不开(需要检查路由器 DNS 设置)"}
            else:
                dns = {"level": "orange", "msg": f"系统 DNS({srv})没有正常响应, 公共 DNS 也没有连上; 无法上网时优先检查这里"}
        elif not got_a:
            dns = {"level": "yellow", "msg": f"DNS({srv})有响应但没有取到 A 记录(可能是 CNAME-only 或响应截断), 结果仅供参考"}
        else:
            dns = {"level": "ok", "msg": f"DNS 响应正常(服务器 {srv})"}
    result["dns"] = dns
    result["evidence"] = {"local_ip": local_ip, "gateway": gw, "dhcp_server": info.get("dhcp_server") or "", "dns_servers": dns_list, "dhcp_enabled": info.get("dhcp_enabled"), "mask": info.get("mask") or "", "gateway_drift": drift}
    return result


def apply_topo_aliases(devices: list, topology: list) -> list:
    """路由追踪里的网关/路由器名字 → 写入自动命名账本。
    规则: 用户已命名 > 已有自动名 > 新自动名(仅本地网段设备, 不含互联网/待探测)"""
    import time as _t
    user_names = load_device_names()
    auto = load_auto_names()
    touched = []
    for node in (topology or []):
        ip = (node.get("ip") or "").strip()
        alias = (node.get("tag") or node.get("alias") or node.get("name") or "").strip()
        if not ip or ip in ("*", "超时", "待探测"):
            continue
        if alias in ("互联网", "待探测", "未知"):
            alias = ""
        if not alias:
            # 无标签时按跳数/IP 语义推导(仅本地侧可自动命名)
            try:
                hop = int(node.get("hop") or 99)
            except Exception:
                hop = 99
            if hop == 1:
                alias = "本机网关"
            elif ip.startswith(("192.168.", "10.", "172.", "100.64.")):
                alias = "局域网设备"
            else:
                continue
        for d in devices:
            if d.get("ip") != ip:
                continue
            m = _norm_mac(d.get("mac", ""))
            if not m or m in user_names or m in auto:
                continue
            auto[m] = {"name": alias, "ts": _t.time(), "src": "trace"}
            touched.append({"ip": ip, "name": alias})
    if touched:
        _save_json_atomic(LAN_AUTO_NAMES_FILE, auto)
    return touched

# ========== V65d 局域网看门狗: online/offline 状态标记 ==========
# 【物理事件】存储设备历史, 以 mac 作 key, 保留 5 个扫描周期 (默认 50 秒)
_l2_snapshot = {"devices_by_mac": {}, "last_scan_ts": 0, "scan_cycle": 0}
OFFLINE_RETENTION_CYCLES = 5  # 保留 5 个扫描周期 (默认 50 秒), 之后清除离线设备

def _l2_diff_against_snapshot(devices: list) -> list:
    """V65d 任务 D: 标记设备 online / offline / is_back
    设备离后在 last_snapshot 里保留 5 个扫描周期 (默认 50 秒),期间前端显示离线
    设备重新上线 → 从离线变回在线 + is_back=true 闪一下
    """
    import time as _t
    now = _t.time()
    last = _l2_snapshot["devices_by_mac"]
    cur_map = {}
    cycle = _l2_snapshot.get("scan_cycle", 0) + 1
    _l2_snapshot["scan_cycle"] = cycle

    for d in devices:
        mac = d.get("mac", "")
        if not mac or mac == "未知":
            d["online"] = True
            d["is_back"] = False
            ip = d.get("ip", "")
            if ip:
                cur_map["ip:" + ip] = d
            continue
        mac_norm = normalize_mac(mac)
        cur_map[mac_norm] = d
        d["online"] = True
        # 【V65d 任务 D】上次有同 mac → 不闪；上次没有(本轮新增或重新上线)→ is_back 闪
        if last and mac_norm in last:
            old_state = last[mac_norm].get("online", True)
            d["is_back"] = (not old_state)  # 重新上线: 之前离线 → 闪
        else:
            d["is_back"] = False  # 首次扫: 不闪

    # 补上离线设备(上次在 last 本次不在 → 标记为 offline)
    offline_list = []
    for mac_norm, dev_old in last.items():
        if mac_norm.startswith("ip:"):
            continue
        if mac_norm not in cur_map:
            d_off = dict(dev_old)
            d_off["online"] = False
            d_off["is_back"] = False
            # 保留 N 个扫描周期, 之后清除
            d_off["_offline_cycle"] = dev_old.get("_offline_cycle", cycle)
            offline_list.append(d_off)

    # 合并: 在线 + 离线 (在 last_snapshot 里都保留)
    new_last = dict(last)  # 复制旧的
    for k, v in cur_map.items():
        # 如果之前离线 → 保留 _offline_cycle 计数, 默认用当前 cycle (避免被认成离线)
        if k in new_last:
            v["_offline_cycle"] = new_last[k].get("_offline_cycle", cycle)
        new_last[k] = v
    # 【V65d 任务 D】把离线设备写回 new_last
    for d_off in offline_list:
        mac_norm = None
        for k, v in last.items():
            if k.startswith("ip:"):
                continue
            if v is d_off or v.get("ip") == d_off.get("ip"):
                mac_norm = k
                break
        if mac_norm:
            new_last[mac_norm] = d_off

    # 清除超过保留周期的离线设备
    to_remove = []
    for k, v in new_last.items():
        if k.startswith("ip:"):
            continue
        if not v.get("online", True):
            first_off = v.get("_offline_cycle", cycle)
            if cycle - first_off > OFFLINE_RETENTION_CYCLES:
                to_remove.append(k)
    for k in to_remove:
        del new_last[k]

    _l2_snapshot["devices_by_mac"] = new_last
    _l2_snapshot["last_scan_ts"] = now
    return devices, offline_list

    _l2_snapshot["devices_by_mac"] = new_last
    _l2_snapshot["last_scan_ts"] = now
    return devices, offline_list



# ========== 【Gemini多网卡测绘】网络接口发现引擎 ==========
def get_active_interfaces():
    """提取所有活跃网卡及其IP地址,区分物理/虚拟"""
    import psutil  # 惰性加载:将2秒psutil开销从启动期移至首次请求时
    import ipaddress

    interfaces = []

    for iface_name, addrs in psutil.net_if_addrs().items():
        iface_lower = iface_name.lower()

        # 过滤虚拟网卡关键字
        is_virtual = any(kw in iface_lower for kw in [
            'meta', 'tailscale', 'vmware', 'virtual', 'loopback', 'tun', 'tap',
            'radmin', 'hamachi', 'wireguard', 'vpn', '加速', 'game', 'wan', 'ppp'
        ])

        ipv4 = None
        netmask = None
        gateway = None

        for addr in addrs:
            if addr.family == 2:  # AF_INET (IPv4)
                ip_candidate = addr.address
                mask_candidate = addr.netmask

                # 过滤无效IP
                if ip_candidate.startswith('127.') or ip_candidate.startswith('169.254.') or ip_candidate.startswith('198.18.'):
                    continue

                ipv4 = ip_candidate
                netmask = mask_candidate
                break

        if ipv4:
            # 【Gemini判定】先判断IP段,再判断关键字
            # 以下IP段100%是虚拟/内部桥接
            if ipv4.startswith('26.') or ipv4.startswith('100.64.') or ipv4.startswith('100.127.'):
                # Radmin VPN / CGNAT
                ip_type = "虚拟VPN"
                is_virtual = True
            elif ipv4.startswith('192.168.137.') or ipv4.startswith('192.168.56.') or ipv4.startswith('192.168.131.'):
                # Windows热点 / VirtualBox Host-Only / Hyper-V内部
                ip_type = "虚拟热点/内部桥"
                is_virtual = True
            elif ipv4.startswith('10.') and not ipv4.startswith('10.0.0.'):
                # 企业VPN常见10.x段(排除10.0.0.x家庭路由)
                ip_type = "虚拟VPN/企业网"
                is_virtual = True
            elif any(ipv4.startswith(f'172.{i}.') for i in range(16, 32)):
                # Docker/Kubernetes企业私有网段 172.16-31.x
                ip_type = "虚拟容器网"
                is_virtual = True
            elif is_virtual:
                # 关键字判定为虚拟
                ip_type = "虚拟VPN/加速器"
            else:
                # 局域网(192.168.x.x 除去特殊段)
                ip_type = "局域网"

            interfaces.append({
                "name": iface_name,
                "ip": ipv4,
                "netmask": netmask,
                "type": ip_type,
                "is_virtual": is_virtual
            })

    # 按真实网卡优先排序
    interfaces.sort(key=lambda x: (x['is_virtual'], x['name']))

    return interfaces

# WebSocket连接列表
ws_clients = []

# 【子进程追踪】活跃子进程字典(用于stop强杀)- { test_id: process_object }
active_processes = {}

# 【真实网关修正函数】穿透虚拟网关(198.18.x.x),寻找真实局域网关
def get_physical_gateway(virtual_gateway: str = None) -> str:
    """
    穿透:198.18.x.x是TUN代理虚拟IP,TCP探测必超时
    返回真实真实网关IP(192.168.x.1/10.x.x.1/172.16.x.1)
    """
    if virtual_gateway and not virtual_gateway.startswith("198.18."):
        return virtual_gateway  # 不是虚拟网关,直接返回

    # 从psutil网卡信息中寻找真实网关
    try:
        import socket
        hostname = socket.gethostname()
        local_ip = socket.gethostbyname(hostname)

        # 如果本地IP是192.168开头,网关通常是.1或.254
        if local_ip.startswith("192.168."):
            segments = local_ip.split(".")
            gw_candidate1 = f"{segments[0]}.{segments[1]}.{segments[2]}.1"
            gw_candidate2 = f"{segments[0]}.{segments[1]}.{segments[2]}.254"
            return gw_candidate1
        elif local_ip.startswith("10."):
            # 10.x.x.x网段
            parts = local_ip.split(".")
            return f"{parts[0]}.{parts[1]}.0.1"
        elif local_ip.startswith("172.16.") or local_ip.startswith("172.17."):
            parts = local_ip.split(".")
            return f"{parts[0]}.{parts[1]}.{parts[2]}.1"
    except:
        pass

    # 默认fallback
    return "192.168.1.1"

# 全局检测状态
diag_state = {
    "running": False,
    "progress": 0,
    "results": {},
    "log": [],
    "start_time": None,
    "overall": None,
    # 【延迟监控矩阵】监控池与心跳状态
    "active_matrix_ips": set(),  # 所有被监控的IP集合
    "matrix_latency": {},       # 当前延迟字典 {ip: ms}
    "running_matrix": False,    # 心跳循环运行状态
    "matrix_task": None,        # 心跳任务引用
    "matrix_interval": 1.0,     # 心跳间隔(秒),支持100ms-1000ms
    "matrix_timeout": 0.5,      # 探测超时(秒),默认500ms
    "matrix_gateway": "192.168.1.1",  # 本地网关IP(默认值,支持动态更新)
    "l2_scan_interval": 10,  # 【V64】L2 扫描频率(秒), 前端 IP 监控启动时同步
    "matrix_targets": {},       # 三柱自定义目标(local/domestic/proxy)
    "matrix_dual_cache": {}     # 双栈预解析缓存 {ip: (v4, v6)}
}
# 【20260916 并发治理】诊断引擎任务句柄与所属WS(放模块级, 不进 diag_state: /status 会整体序列化)
_diag_task = None
_diag_ws = None


# ============ HTTP 接口 ============

@net_diag_app.get("/interfaces")
async def api_get_interfaces():
    """获取活跃网卡列表,修复网卡404"""
    return get_active_interfaces()


# ============ WebSocket 推送 ============

@net_diag_app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """WebSocket实时推送诊断进度(全量统一入口)"""
    # 【V80g 安全加固】诊断 WS 仅本机或已验证IP
    from .transfer import ws_trusted as _ws_trusted, ws_origin_ok as _ws_origin_ok
    if not _ws_origin_ok(websocket):
        await websocket.close(code=4403)
        return
    # 【20260913 修复】先 accept 再 close(4401), 否则浏览器收到 1006, 前端误判服务器死亡
    await websocket.accept()
    if not _ws_trusted(websocket):
        await websocket.close(code=4401)
        return
    from .transfer import get_user_role as _get_user_role, is_localhost as _is_localhost, is_blacklisted as _is_blacklisted
    _ws_ip = websocket.client.host if getattr(websocket, "client", None) else ""
    _ws_admin = _is_localhost(_ws_ip) or _get_user_role(_ws_ip) in ("host", "admin")
    ws_clients.append(websocket)

    try:
        while True:
            data = await websocket.receive_text()
            if _is_blacklisted(_ws_ip):
                await websocket.close(code=1008)
                break

            # 【Gemini架构】支持JSON指令格式
            try:
                msg = json.loads(data)
                msg_type = msg.get("type", "")
            except:
                # 旧格式兼容
                msg = None
                msg_type = ""

            # 【检测引擎】start_all和start_single都调用run_diagnostic_engine
            # 访客只能看状态，不能启动、停止或改诊断目标
            _control = msg_type in ("start_all", "start_single", "stop", "start_matrix",
                                    "l2_monitor_start", "l2_monitor_stop", "stop_matrix",
                                    "update_targets", "start_mtr")
            if not _control and isinstance(data, str) and (data in ("start", "stop") or data.startswith("single:")):
                _control = True
            if _control and not _ws_admin:
                await websocket.send_json({"type": "error", "code": "admin_required",
                                           "msg": "访客只能查看诊断状态，不能启动、停止或修改诊断"})
                continue

            if msg_type == "start_all" or data == "start":
                # 全量检测:传入所有test_ids + interface_ip
                try:
                    from .transfer import add_log, is_localhost
                    _dip = websocket.client.host if websocket.client else "系统"
                    add_log("网络诊断", "开始全量诊断", _dip, source="net", category="network",
                            role=("host" if is_localhost(_dip) else "admin"))
                except Exception:
                    pass
                interface_ip = msg.get("interface_ip") if msg else None
                asyncio.create_task(run_diagnostic_engine(websocket, ['broadcast', 'loop', 'arp', 'full_radar', 'link_stability'], interface_ip=interface_ip))
            elif msg_type == "start_single":
                # 单项检测:传入单个test_id(封装为列表) + interface_ip + targets
                test_id = msg.get("test_id", "")
                interface_ip = msg.get("interface_ip")
                targets = msg.get("targets", {})  # 【Gemini靶向参数】自定义探测目标
                if test_id:
                    asyncio.create_task(run_diagnostic_engine(websocket, [test_id], interface_ip=interface_ip, targets=targets))
            elif data.startswith("single:"):
                # 单项检测(旧格式兼容)
                test_id = data.split(":")[1]
                asyncio.create_task(run_diagnostic_engine(websocket, [test_id]))
            elif msg_type == "stop" or data == "stop":
                diag_state["running"] = False

                # 【强制终止】终止所有活跃子进程
                killed_count = 0
                for test_id, proc in active_processes.items():
                    try:
                        proc.terminate()
                        proc.kill()
                        killed_count += 1
                    except:
                        pass
                active_processes.clear()

            # 【延迟监控矩阵启动】读取interval参数
            elif msg_type == "start_matrix":
                raw_interval = msg.get("interval", 1.0)
                raw_timeout = msg.get("timeout", 0.5)
                targets = msg.get("targets", {})
                raw_lan_interval = msg.get("lan_scan_interval", 10)

                # 【V77 清残留】启动时清空旧监控池与双栈缓存,只保留本次 targets(防止老版本残留IP继续入池)
                diag_state["active_matrix_ips"] = set()
                diag_state["matrix_dual_cache"] = {}

                # 【类型纠偏+阈值熔断】强制转换为浮点数秒级
                # 防止前端传500(毫秒)被当成500秒处理
                interval = float(raw_interval) / 1000 if raw_interval > 10 else float(raw_interval)
                timeout = min(float(raw_timeout) / 1000 if raw_timeout > 10 else float(raw_timeout), 2.0)
                lan_interval = max(2, min(60, int(raw_lan_interval)))

                # 保存到全局状态
                diag_state["matrix_interval"] = interval
                diag_state["matrix_timeout"] = timeout
                diag_state["l2_scan_interval"] = lan_interval

                # 【v9.0兼容】如果前端发数组(动态IP卡片),转成五柱dict结构
                if isinstance(targets, list):
                    targets = {"local": targets[0] if len(targets) > 0 else diag_state.get("matrix_gateway", "192.168.1.1")}
                    for i, ip in enumerate(targets):
                        if i == 0:
                            targets["local"] = ip
                        elif i == 1:
                            targets["modem"] = ip
                        elif i == 2:
                            targets["domestic"] = ip
                        elif i == 3:
                            targets["overseas"] = ip
                        elif i == 4:
                            targets["custom"] = ip

                # 【穿透】如果local是198.18虚拟网关,强制替换为真实真实网关
                local_target = targets.get("local")
                if local_target and local_target.startswith("198.18."):
                    real_local = get_physical_gateway(local_target)
                    targets["local"] = real_local
                    print(f"[启动穿透] 198.18 → {real_local}")
                elif not local_target:
                    # 【关键】如果用户未设置local,使用当前网关
                    targets["local"] = diag_state.get("matrix_gateway", "192.168.1.1")

                # 【V78 只监控用户目标】不再强制入池五柱(local/domestic/overseas),只监控 targets 显式提供的目标
                # targets 结构: {custom: "ip1,ip2"} 或兼容旧五柱格式(仅 custom 生效)
                custom_ip = targets.get("custom") if isinstance(targets, dict) else ""
                if custom_ip:
                    for cip in custom_ip.split(','):
                        cip = cip.strip()
                        if cip:
                            diag_state["active_matrix_ips"].add(cip)

                # 【监控目标映射】custom 为主要目标(动态卡),旧五柱字段仅透传保留
                diag_state["matrix_targets"] = {
                    "local": "",
                    "modem": "",
                    "domestic": "",
                    "overseas": "",
                    "custom": custom_ip
                }

                diag_state["matrix_interval"] = interval
                diag_state["matrix_timeout"] = timeout
                diag_state["matrix_targets"] = targets
                diag_state["running_matrix"] = True
                # 【WS绑定修复】始终更新当前websocket引用,确保心跳推送到最新客户端
                diag_state["matrix_ws"] = websocket
                # 启动心跳循环
                if diag_state.get("matrix_task") is None:
                    diag_state["matrix_task"] = asyncio.create_task(matrix_heartbeat_loop())
                # 【V8.9】并行拉起局域网看门狗
                if diag_state.get("lan_audit_task") is None:
                    diag_state["lan_audit_task"] = asyncio.create_task(lan_continuous_audit_loop())
                await websocket.send_json({"type": "matrix_started", "interval": interval, "timeout": timeout})

            elif msg_type == "l2_monitor_start":
                # 【v183】局域网活跃设备单独监测：只跑 L2 看门狗，不探测 IP 延迟
                try:
                    _iv = int(msg.get("scan_interval") or 10)
                except Exception:
                    _iv = 10
                diag_state["l2_scan_interval"] = max(2, min(60, _iv))
                diag_state["matrix_ws"] = websocket
                diag_state["lan_audit_standalone"] = True
                if diag_state.get("lan_audit_task") is None or diag_state["lan_audit_task"].done():
                    diag_state["lan_audit_task"] = asyncio.create_task(lan_continuous_audit_loop())
                await websocket.send_json({"type": "l2_monitor_state", "on": True, "scan_interval": diag_state["l2_scan_interval"]})

            elif msg_type == "l2_monitor_stop":
                # 【v183】停看门狗；若 IP 监控没在跑就一起收尾，在跑则保持
                diag_state["lan_audit_standalone"] = False
                if not diag_state.get("running_matrix", False):
                    if diag_state.get("lan_audit_task"):
                        diag_state["lan_audit_task"].cancel()
                        diag_state["lan_audit_task"] = None
                await websocket.send_json({"type": "l2_monitor_state", "on": False})

            elif msg_type == "stop_matrix":
                # 【软着陆+重置】状态位+任务句柄都要清零
                diag_state["running_matrix"] = False
                diag_state["matrix_task"] = None  # 【关键】复位任务句柄,允许二次启动
                if diag_state.get("lan_audit_task") and not diag_state.get("lan_audit_standalone"):
                    diag_state["lan_audit_task"].cancel()
                    diag_state["lan_audit_task"] = None
                await websocket.send_json({"type": "matrix_stopped"})
                print("[指令] 监控已停止,任务已复位")
                # 【修复】移除未定义的killed_count变量引用

            elif msg_type == "update_targets":
                # 【热更新目标IP】即时生效,不需要停止再启动
                new_targets = msg.get("targets", {})
                if new_targets:
                    # 更新active_matrix_ips(五柱)
                    for key in ["local", "modem", "domestic", "overseas", "custom"]:
                        val = new_targets.get(key)
                        if val:
                            diag_state["active_matrix_ips"].add(val)
                            # 清除双栈缓存，强制重新解析
                            diag_state.setdefault("matrix_dual_cache", {}).pop(val, None)
                    # 更新matrix_targets映射表
                    diag_state["matrix_targets"].update(new_targets)
                    print(f"[热更新] 目标已更新: {new_targets}")
                    await websocket.send_json({"type": "targets_updated", "targets": new_targets})

            elif msg_type == "start_mtr":
                # 【V70 MTR式】路由追踪完成后,对全跳并发ping统计
                mtr_hops = msg.get("hops", [])  # [{hop,ip}...]
                mtr_count = int(msg.get("count", 10))
                mtr_count = max(3, min(30, mtr_count))
                mtr_stack = msg.get("stack", "v4")
                if mtr_hops:
                    asyncio.create_task(run_mtr(websocket, mtr_hops, mtr_count, mtr_stack))
                    print(f"[MTR] 启动全跳统计({mtr_stack}), {len(mtr_hops)}跳 x {mtr_count}包")
            else:
                await websocket.send_json({
                    "type": "error",
                    "msg": f"未知指令: {data}"
                })

    except WebSocketDisconnect:
        try:
            ws_clients.remove(websocket)
        except ValueError:
            pass
        # 【20260916 并发治理】断开即清孤儿: 取消仍绑定此WS的诊断任务(其心跳由包装器 finally 清理)
        global _diag_task, _diag_ws
        if _diag_task is not None and not _diag_task.done() and _diag_ws is websocket:
            _diag_task.cancel()


async def push_status(ws: WebSocket, data: dict):
    """推送状态到WebSocket"""
    try:
        await ws.send_json(data)
    except:
        pass


async def _diag_engine_body(ws: WebSocket, test_ids: list, interface_ip=None, targets=None, heartbeat_task=None):
    """【Gemini核心引擎】统一诊断核心 - 原子化拆分与组合

    原则:
    - 检测单元:单项检测是唯一的最小执行单元
    - 并行检测:一键并行只是多个原子的asyncio.gather

    参数:
    - test_ids: ['broadcast', 'loop', 'arp'] 全量
    - test_ids: ['broadcast'] 单项
    - interface_ip: 手动指定的网卡IP(可选)
    - targets: 自定义探测目标(link_stability专用)
    """
    global diag_state, active_processes

    # 【状态初始化】单一事实来源 - 使用update模式防止覆盖active_matrix_ips
    _is_full_run = len(test_ids) > 1
    diag_state.update({
        "running": True,
        "progress": 0,
        "log": [],
        "start_time": time.time()
    })
    # 【20261015 修·Gemini4 审查】单项检测不再清空上一轮全量结果（原来会把 full_radar 等旧结果冲掉）
    if _is_full_run:
        diag_state["results"] = {}
    # 【保留延迟监控矩阵字段】active_matrix_ips, matrix_latency, running_matrix
    active_processes = {}

    mode_str = "全量并行" if len(test_ids) > 1 else "单项"
    await push_status(ws, {"type": "log", "msg": f"[{mode_str}] 启动网络检测..."})
    print(f"DEBUG: [run_diagnostic_engine] 接收test_ids={test_ids}")

    # 【物理检测定义】单一事实来源
    all_checks = {
        "broadcast": ("广播风暴", async_check_broadcast_storm, "2s"),
        "arp": ("局域网寻址与安全审计", async_check_arp_spoofing, "即时"),
        "full_radar": ("路由追踪与设备扫描", async_check_full_radar, "30s"),  # 【修正】Ping 510 IP + Tracert 熔断
        "link_stability": ("链路波动示波器", async_check_link_stability, "1s"),
        # 【20261015 网络体检三件套】DNS 泄露与劫持 / 梯子出口质量 / 站点连通性
        "dns_audit": ("DNS 泄露与劫持检测", async_check_dns_audit, "约30s"),
        "proxy_audit": ("梯子出口质量体检", async_check_proxy_audit, "约15s"),
        "site_matrix": ("外网站点连通性巡检", async_check_site_matrix, "约90s")
    }

    checks = [(tid, all_checks[tid][0], all_checks[tid][1], all_checks[tid][2])
              for tid in test_ids if tid in all_checks]

    if not checks:
        await push_status(ws, {"type": "error", "msg": "无效的测试ID"})
        diag_state["running"] = False
        heartbeat_task.cancel()
        return

    # 【检测单元】异步进度回调工厂
    async def make_progress_callback(test_id):
        async def callback(progress, msg, extra=None):
            payload = {
                "type": "test_progress",
                "test_id": test_id,
                "progress": progress,
                "msg": msg,
                "elapsed": int(time.time() - diag_state["start_time"])
            }
            if extra:
                payload.update(extra)
            await push_status(ws, payload)
        return callback

    # 【检测单元】单一检测执行单元
    async def run_single_check(test_id, name, func, estimated_time):
        if not diag_state["running"]:
            return {"test_id": test_id, "result": {"status": "aborted", "msg": "检测已停止"}}

        # 推送test_start
        await push_status(ws, {
            "type": "test_start",
            "test_id": test_id,
            "name": name,
            "estimated_time": estimated_time
        })
        await push_status(ws, {"type": "log", "msg": f"[{name}] 预计耗时: {estimated_time}"})
        print(f"DEBUG: [test_start] test_id={test_id}, name={name}")

        # 执行检测(传入进度回调)
        progress_cb = await make_progress_callback(test_id)

        # 【Gemini多网卡参数传递】full_radar需要interface_ip和targets
        if test_id == 'full_radar':
            kwargs = {}
            if interface_ip:
                kwargs['interface_ip'] = interface_ip
            if targets:
                kwargs['targets'] = targets
            result = await func(test_id=test_id, progress_callback=progress_cb, websocket=ws, **kwargs)
        # 【Gemini靶向参数传递】link_stability需要targets
        elif test_id == 'link_stability' and targets:
            result = await func(test_id=test_id, progress_callback=progress_cb, targets=targets)
        else:
            result = await func(test_id=test_id, progress_callback=progress_cb)

        # 推送test_complete
        await push_status(ws, {"type": "test_complete", "test_id": test_id, "data": result})
        await push_status(ws, {"type": "log", "msg": f"[{name}] {result.get('msg', '完成')}"})
        print(f"DEBUG: [test_complete] test_id={test_id}, status={result.get('status')}")

        return {"test_id": test_id, "result": result}

    # 【并行】asyncio.gather统一执行
    tasks = [run_single_check(tid, name, func, est) for tid, name, func, est in checks]
    results_list = await asyncio.gather(*tasks, return_exceptions=True)

    # 【停止推送】
    heartbeat_task.cancel()

    # 【结果汇总】单一结果处理逻辑
    for item in results_list:
        if isinstance(item, Exception):
            diag_state["results"]["error"] = {"status": "error", "msg": str(item)}
        elif isinstance(item, dict):
            diag_state["results"][item["test_id"]] = item["result"]

    diag_state["running"] = False
    diag_state["progress"] = 100
    active_processes = {}

    overall = get_overall_health(diag_state["results"])
    diag_state["overall"] = overall

    await push_status(ws, {"type": "complete", "overall": overall})
    await push_status(ws, {"type": "log", "msg": f"检测完成: {overall['msg']} ({overall['score']}分)"})
    print(f"DEBUG: [complete] overall={overall}")


def _kill_stale_diag_procs():
    """【20260916 并发治理】终止被取消诊断可能残留的子进程(tracert/ping 等), 防孤儿"""
    for _tid, _proc in list(active_processes.items()):
        try:
            _proc.terminate()
            _proc.kill()
        except BaseException:
            pass
    active_processes.clear()


# 【20261030】自动诊断改为按时间判断：10 分钟内测过就跳过，超过就自动重跑。
_auto_diag_last = {"ts": 0.0}


@net_diag_app.get("/auto_diag_done")
async def auto_diag_done_flag():
    ts = float(_auto_diag_last.get("ts") or 0)
    age = (time.time() - ts) if ts else None
    # safe=True 标记本进程已加载隐藏窗口版子进程包装；旧进程没有这个字段，
    # 前端看到 safe 缺失就暂停自动诊断，避免重启前再触发几百个窗口。
    return {"ts": ts, "age_s": age, "safe": True}


async def run_diagnostic_engine(ws: WebSocket, test_ids: list, interface_ip=None, targets=None):
    _auto_diag_last["ts"] = time.time()
    """【20260916 并发治理】"最新为准"包装: 起新诊断前取消仍在跑的旧诊断(含其心跳与子任务),
    防止 F5 连点/多入口叠加多个 full_radar 互相覆盖 diag_state。"""
    global _diag_task, _diag_ws
    prev = _diag_task
    if prev is not None and not prev.done():
        prev.cancel()
        try:
            await prev
        except BaseException:
            pass
    _kill_stale_diag_procs()
    heartbeat = asyncio.create_task(heartbeat_sender(ws))
    task = asyncio.create_task(_diag_engine_body(ws, test_ids, interface_ip, targets, heartbeat))
    _diag_task = task
    _diag_ws = ws
    try:
        await task
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass
        if not heartbeat.done():
            heartbeat.cancel()
        try:
            await heartbeat
        except BaseException:
            pass
        # 【20260916 竞态修复·红队[70]】归属判断必须先于子进程清理:
        # 快速连点时 wrapper#2 可能已接管(_diag_task 已指向新任务), 旧包装器若在此无条件清进程,
        # 会误杀新诊断刚起的 tracert/ping; 仅当自己仍是当前任务时才清理。
        if _diag_task is task:
            _kill_stale_diag_procs()
            _diag_task = None


async def heartbeat_sender(ws: WebSocket):
    """【状态推送】每500ms强制推送,防止WebSocket假死"""
    while diag_state.get("running", False):
        try:
            await push_status(ws, {
                "type": "heartbeat",
                "running": diag_state.get("running", False),
                "elapsed": int(time.time() - diag_state.get("start_time", time.time()))
            })
            await asyncio.sleep(0.5)
        except:
            break


# 【废弃函数】run_checks_async已合并到run_diagnostic_engine
# 【废弃函数】run_checks_async已合并到run_diagnostic_engine
# 原 run_single_async 函数已删除,逻辑合并到统一引擎


# ============ HTTP API(保留兼容) ============

@net_diag_app.get("/interfaces")
async def get_interfaces_api(request: Request):
    """【Gemini多网卡API】返回所有活跃网络接口"""
    interfaces = get_active_interfaces()
    return JSONResponse(content={
        "interfaces": interfaces,
        "count": len(interfaces)
    })

@net_diag_app.post("/start")
async def start_diagnosis(request: Request):
    """HTTP启动检测(兼容旧客户端)"""
    # 【20261207 统一判定】原来这里硬编码判断
    #     ip == "127.0.0.1" or ip == "::1" or ip.startswith("::ffff:127.")
    # 有三个问题：
    #   1. 和 is_localhost 口径不一致（少了 127.x 其他地址）
    #   2. 拿不到 scope["jm_local"]，从 2357 进来的识别不了
    #   3. 拒绝时返回 200 + {"error":...}，调用方不好区分
    # 现在统一走 deny_non_admin，与本文件其他改状态接口一致。
    denied = deny_non_admin(request)
    if denied:
        return denied

    # 重置并启动
    # 【状态初始化】使用update模式防止覆盖active_matrix_ips
    diag_state.update({
        "running": True,
        "progress": 0,
        "results": {},
        "log": ["开始检测..."],
        "start_time": time.time()
    })
    # 【保留延迟监控矩阵字段】active_matrix_ips, matrix_latency, running_matrix

    threading.Thread(target=run_checks_sync, daemon=True).start()
    try:
        from .transfer import add_log, is_localhost
        _ip = request.client.host if request.client else "系统"
        add_log("网络诊断", "开始全量诊断", _ip, source="net", category="network",
                role=("host" if is_localhost(_ip) else "admin"))
    except Exception:
        pass
    return {"status": "started", "msg": "检测已启动"}


@net_diag_app.get("/status")
async def get_status(request: Request):
    """HTTP获取状态(兼容旧客户端)"""
    # 【20261217】诊断状态只给服主/管理员；访客页面没有网络诊断卡，
    # 不应在切后台/回前台时读到诊断结果/进度。
    denied = deny_non_admin(request)
    if denied:
        return denied
    # 【20260916 白名单投影·红队[72]】只返回明确可序列化字段: 句柄(Task/WebSocket)一律不进响应,
    # 新字段默认不外泄, 从根上杜绝"监控运行中 /status 500"第三次发生(前两次: diag_task/diag_ws、matrix_ws/matrix_task)
    _allow = ("running", "progress", "results", "log", "start_time", "overall",
              "active_matrix_ips", "matrix_latency", "running_matrix", "matrix_interval",
              "matrix_timeout", "matrix_gateway", "l2_scan_interval", "matrix_targets",
              "matrix_dual_cache")
    return {k: diag_state.get(k) for k in _allow}


@net_diag_app.post("/stop")
async def stop_diagnosis(request: Request):
    denied = deny_non_admin(request)
    if denied:
        return denied
    """停止检测"""
    diag_state["running"] = False
    diag_state["log"].append("检测已停止")
    return {"status": "stopped"}


@net_diag_app.post("/single")
async def run_single_http(request: Request):
    """HTTP单项检测(兼容旧客户端)"""
    # 【20261207 统一判定】与 /start 同规则，原来硬编码判断回环地址。
    denied = deny_non_admin(request)
    if denied:
        return denied
    data = await request.json()
    test_id = data.get("test_id", "")

    tests = {
        "broadcast": ("广播风暴", async_check_broadcast_storm, "2s"),
        "loop": ("网络环路", async_check_network_loop, "50s"),
        "arp": ("ARP欺骗", async_check_arp_spoofing, "即时"),
        "dns_audit": ("DNS 泄露与劫持检测", async_check_dns_audit, "约30s"),
        "proxy_audit": ("梯子出口质量体检", async_check_proxy_audit, "约15s"),
        "site_matrix": ("外网站点连通性巡检", async_check_site_matrix, "约90s")
    }

    if test_id not in tests:
        return {"error": "未知测试ID"}

    name, func, estimated = tests[test_id]

    # HTTP模式:直接调用async函数(无需WebSocket推送)
    result = await func(test_id=test_id, progress_callback=None)

    return {
        "test_id": test_id,
        "name": name,
        "result": result,
        "estimated_time": estimated
    }

# ========== 【Gemini设备别名API】物理改名接口 ==========
# ========== V8.7 双栈解析API ==========
@net_diag_app.get("/resolve")
async def resolve_target_http(target: str = ""):
    """预解析目标双栈地址，供前端未启监控时提前展示
    V63: resolve_dual_stack gethostbyaddr 可能卡 15s → 加上 3s 超时控制
    """
    if not target:
        return {"error": "need ?target=xxx"}
    try:
        v4, v6 = await asyncio.wait_for(
            asyncio.to_thread(resolve_dual_stack, target),
            timeout=3.0
        )
    except asyncio.TimeoutError:
        # 【V63】超时仅返回 v4（IP字面量就是v4），避免卡 15s
        import re
        if re.match(r'^\d+\.\d+\.\d+\.\d+$', target):
            v4, v6 = target, None
        else:
            v4, v6 = None, None
    return {"target": target, "ipv4": v4 or "", "ipv6": v6 or ""}

# ========== 【Gemini设备别名API】物理改名接口 ==========
@net_diag_app.post("/set_alias")
async def set_device_alias(request: Request):
    denied = deny_non_admin(request)
    if denied:
        return denied
    """保存设备别名到持久化存储"""
    data = await request.json()
    mac = data.get("mac", "")
    alias = data.get("alias", "")

    if not mac or not alias:
        return {"success": False, "error": "MAC和别名不能为空"}

    # 保存到JSON账本
    success = save_device_name(mac, alias)
    return {"success": success, "mac": mac, "alias": alias}

@net_diag_app.get("/get_aliases")
async def get_all_aliases():
    """获取所有设备别名"""
    names_dict = load_device_names()
    return {"aliases": names_dict}


@net_diag_app.get("/l2_snapshot")
async def get_l2_snapshot():
    """V65d 调试: 查看 _l2_snapshot 当前状态"""
    import time
    snap = _l2_snapshot.get("devices_by_mac", {})
    return {
        "last_scan_ts": _l2_snapshot.get("last_scan_ts", 0),
        "age_sec": time.time() - _l2_snapshot.get("last_scan_ts", 0) if _l2_snapshot.get("last_scan_ts", 0) else None,
        "tracked_macs": list(snap.keys()),
        "tracked_count": len(snap)
    }


def run_checks_sync():
    """同步检测(HTTP兼容)"""
    global diag_state

    checks = [
        ("broadcast", "广播风暴", check_broadcast_storm),
        ("loop", "网络环路", check_network_loop),
        ("arp", "ARP欺骗", check_arp_spoofing)
    ]

    for i, (test_id, name, func) in enumerate(checks):
        if not diag_state["running"]:
            break

        diag_state["log"] = [f"正在检测: {name}"]
        result = func()
        diag_state["results"][test_id] = result
        diag_state["progress"] = int((i + 1) / len(checks) * 100)

    diag_state["running"] = False
    diag_state["progress"] = 100
    diag_state["overall"] = get_overall_health(diag_state["results"])


# ============ 检测函数 ============

def check_broadcast_storm(progress_callback=None):
    """广播风暴检测(Gemini包长比率算法)"""
    try:
        import psutil
        # 进度0%:开始采样
        if progress_callback:
            progress_callback(0, "开始采样网卡数据...")

        before = psutil.net_io_counters()

        # 进度10%-50%:等待2秒采样窗口(每0.4秒更新一次)
        for i in range(5):
            time.sleep(0.4)
            if progress_callback:
                progress_callback(10 + i * 8, f"采样中... {i+1}/5")

        after = psutil.net_io_counters()

        # 进度60%:计算速率
        if progress_callback:
            progress_callback(60, "计算包速率...")

        packets_delta = after.packets_recv - before.packets_recv
        bytes_delta = after.bytes_recv - before.bytes_recv

        # 【物理修正】速率=增量÷真实采样时间(2秒)
        rate = packets_delta / 2
        bytes_rate = bytes_delta / 2
        avg_size = bytes_delta / packets_delta if packets_delta > 0 else 0

        # 进度80%:判定结果
        if progress_callback:
            progress_callback(80, "判定检测结果...")

        # 极客数据面板
        geek_data = {
            "RxPackets_before": before.packets_recv,
            "RxPackets_after": after.packets_recv,
            "RxBytes_before": before.bytes_recv,
            "RxBytes_after": after.bytes_recv,
            "pps": round(rate),
            "bytes_per_sec": round(bytes_rate),
            "avg_packet_size": round(avg_size),
            "duration_sec": 2
        }

        result = None
        if rate > 3000 and avg_size < 200:
            result = {
                "status": "error",
                "msg": "广播风暴!二层环路",
                "detail": f"{round(rate)}包/秒,平均{round(avg_size)}字节",
                "raw_data": geek_data,
                "fix_guide": "二层网络环路!立即检查交换机,必有网线形成环路。逐根拔线排查。"
            }
        elif rate > 3000 and avg_size > 1000:
            bandwidth = bytes_rate * 8 / 1_000_000
            result = {
                "status": "ok",
                "msg": "高负载正常下载",
                "detail": f"带宽{round(bandwidth, 1)}Mbps",
                "raw_data": geek_data,
                "fix_guide": "正在高速下载或视频,网络正常。"
            }
        elif rate > 500:
            result = {
                "status": "warning",
                "msg": f"流量较高 {round(rate)}包/秒",
                "detail": f"平均包大小{round(avg_size)}字节",
                "raw_data": geek_data,
                "fix_guide": "网络负载高,可能是P2P或多人使用。"
            }
        else:
            result = {
                "status": "ok",
                "msg": f"正常 {round(rate)}包/秒",
                "detail": "普通上网水平",
                "raw_data": geek_data,
                "fix_guide": "网络健康。"
            }

        # 进度100%:检测完成
        if progress_callback:
            progress_callback(100, result["msg"])

        return result
    except Exception as e:
        return {"status": "error", "msg": str(e), "raw_data": {"error": str(e)}}


def check_network_loop(progress_callback=None):
    """网络环路检测(Gemini ABAB循环检测)"""
    # 【20261103 修复】下面用到了 test_id 做活跃进程登记，但函数签名里没有这个参数，
    # 原来每次调用都会抛 NameError，被外层 except 吞掉，报「name 'test_id' is not defined」。
    test_id = "loop"
    try:
        # 进度0%:启动Tracert
        # 【自定义目的地】默认为 www.bilibili.com
        trace_target = "www.bilibili.com"
        if progress_callback:
            progress_callback(0, f"启动Tracert路由追踪 → {trace_target}...")

        # 【物理修正】timeout=50秒(覆盖15跳×3次×1秒=45秒最大耗时)
        proc = _popen(
            ["tracert", "-d", "-h", "15", "-w", "1000", trace_target],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='gbk'
        )

        # 记录到全局活跃进程字典
        active_processes[test_id] = proc

        # 等待完成(带timeout)
        try:
            stdout, stderr = proc.communicate(timeout=50)
            output = stdout
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            output = stdout
            raise subprocess.TimeoutExpired("tracert", 50)
        finally:
            # 从活跃列表移除
            if test_id in active_processes:
                active_processes.pop(test_id)

        # 进度40%:解析输出
        if progress_callback:
            progress_callback(40, "解析路由跳数...")

        # output已在上面从stdout赋值
        ips = re.findall(r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})', output)

        # 进度60%:ABAB循环检测
        if progress_callback:
            progress_callback(60, "检测路由循环...")

        # 极客数据面板
        geek_data = {
            "tracert_output": output[:500],
            "hop_chain": ips[:15],
            "hop_count": len(ips),
            "timeout_count": len(re.findall(r'\*\s+\*\s+\*', output))
        }

        # ABAB循环检测(物理防线:排除AAAA同一IP重复)
        loop_ips = []
        for i in range(len(ips) - 3):
            if ips[i] == ips[i+2] and ips[i+1] == ips[i+3] and ips[i] != ips[i+1]:
                loop_ips = [ips[i], ips[i+1]]
                geek_data["loop_pattern"] = f"{ips[i]} <-> {ips[i+1]}"
                break

        # 进度80%:判定结果
        if progress_callback:
            progress_callback(80, "生成检测结果...")

        result = None
        if loop_ips:
            result = {
                "status": "error",
                "msg": "三层环路!路由循环",
                "detail": f"IP循环: {loop_ips[0]} ↔ {loop_ips[1]}",
                "raw_data": geek_data,
                "fix_guide": f"数据包在{loop_ips[0]}和{loop_ips[1]}间循环。登录这两个设备,修正静态路由。"
            }
        else:
            hop_matches = re.findall(r'^\s*(\d+)\s+', output, re.MULTILINE)
            hop_count = len(hop_matches)
            if hop_count > 0:
                result = {
                    "status": "ok",
                    "msg": "路由正常",
                    "detail": f"检测到{hop_count}跳",
                    "raw_data": geek_data,
                    "fix_guide": "路由链路正常。"
                }
            else:
                result = {
                    "status": "warning",
                    "msg": "路由波动/禁Ping",
                    "detail": "ISP可能禁用ICMP",
                    "raw_data": geek_data,
                    "fix_guide": "ISP禁Ping导致,网络连通正常。"
                }

        # 进度100%:检测完成
        if progress_callback:
            progress_callback(100, result["msg"])

        return result

    except subprocess.TimeoutExpired:
        # 【物理修正】超时时间改为50秒
        result = {
            "status": "warning",
            "msg": "Tracert超时",
            "detail": "网络延迟较高(非环路)",
            "raw_data": {"timeout": True, "duration": "50s"},
            "fix_guide": "延迟高或目标不可达,不是环路。"
        }
        if progress_callback:
            progress_callback(100, result["msg"])
        return result
    except Exception as e:
        return {"status": "error", "msg": str(e), "raw_data": {"error": str(e)}}


def check_arp_spoofing(progress_callback=None):
    """ARP欺骗检测(Gemini严格正则:禁止匹配分割线)"""
    try:
        # 进度0%:启动ARP表读取
        if progress_callback:
            progress_callback(0, "读取ARP缓存表...")

        result = _run(
            ["arp", "-a"],
            capture_output=True, text=True, encoding='gbk'
        )

        # 进度30%:解析ARP表
        if progress_callback:
            progress_callback(30, "解析ARP映射...")

        lines = result.stdout.split('\n')
        mac_ip_map = {}

        # Gemini严格正则:必须匹配完整MAC地址格式
        # MAC格式: xx-xx-xx-xx-xx-xx 或 xx:xx:xx:xx:xx:xx
        # 禁止匹配纯破折号 ---
        mac_regex = re.compile(
            r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\s+'
            r'([0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2})'
        )

        for line in lines:
            match = mac_regex.search(line)
            if not match:
                continue  # 丢弃分割线、标题、空行

            ip = match.group(1)
            mac = match.group(2).replace('-', ':').lower()

            # 过滤组播/广播地址
            if mac.startswith('01:00:5e') or mac == 'ff:ff:ff:ff:ff:ff':
                continue
            if ip.endswith('.255') or ip.startswith('224.') or ip.startswith('239.'):
                continue

            if mac in mac_ip_map:
                mac_ip_map[mac].append(ip)
            else:
                mac_ip_map[mac] = [ip]

        # 进度60%:检测冲突
        if progress_callback:
            progress_callback(60, "检测MAC-IP冲突...")

        # 极客数据面板
        geek_data = {
            "arp_table_lines": len(lines),
            "valid_entries": len(mac_ip_map),
            "mac_ip_pairs": {mac: ips for mac, ips in mac_ip_map.items()}
        }

        conflicts = {mac: ips for mac, ips in mac_ip_map.items() if len(ips) > 1}

        # 进度80%:生成结果
        if progress_callback:
            progress_callback(80, "生成检测结果...")

        result = None
        if conflicts:
            geek_data["conflicts"] = conflicts
            geek_data["conflict_count"] = len(conflicts)

            conflict_mac = list(conflicts.keys())[0]
            conflict_ips = conflicts[conflict_mac]

            result = {
                "status": "warning",
                "msg": f"ARP异常:{len(conflicts)}个MAC多IP",
                "detail": f"{conflict_mac}映射到{conflict_ips}",
                "raw_data": geek_data,
                "fix_guide": "一MAC多IP可能是ARP劫持。检查网关设备,确认IP分配表。如异常设备存在,立即断网排查。"
            }
        else:
            result = {
                "status": "ok",
                "msg": "ARP表正常",
                "detail": f"发现{len(mac_ip_map)}个正常映射",
                "raw_data": geek_data,
                "fix_guide": "ARP缓存正常,无劫持迹象。"
            }


        # 【检测原理】ARP欺骗检测机制
        principle = "通过解析ARP缓存表,检测一MAC多IP异常映射,识别ARP劫持攻击的物理特征(同一MAC地址响应多个逻辑地址)。"

        # 进度100%:检测完成
        result["principle"] = principle
        if progress_callback:
            progress_callback(100, result["msg"])

        return result
    except Exception as e:
        result = {"status": "error", "msg": str(e), "raw_data": {"error": str(e)}, "principle": "异常中断,未能完成ARP缓存解析。"}
        if progress_callback:
            progress_callback(100, result["msg"])
        return result


# ============ 异步检测函数(用于WebSocket并行检测) ============

async def async_check_broadcast_storm(test_id="broadcast", progress_callback=None):
    """异步广播风暴检测(时间对齐:预计2秒)"""
    try:
        import psutil
        # 预估时间显示
        if progress_callback:
            await progress_callback(0, "启动网卡采样(预计2秒)")

        # 使用asyncio.sleep替代time.sleep(不阻塞事件循环)
        before = psutil.net_io_counters()

        # 采样窗口:2秒,每0.4秒推送进度
        for i in range(5):
            await asyncio.sleep(0.4)
            elapsed = (i + 1) * 0.4
            if progress_callback:
                await progress_callback(10 + i * 16, f"采样中... {elapsed}s / 2s")

        after = psutil.net_io_counters()

        # 进度60%:计算速率
        if progress_callback:
            await progress_callback(60, "计算包速率...")

        packets_delta = after.packets_recv - before.packets_recv
        bytes_delta = after.bytes_recv - before.bytes_recv

        # 【物理修正】速率=增量÷真实采样时间(2秒)
        rate = packets_delta / 2
        bytes_rate = bytes_delta / 2
        avg_size = bytes_delta / packets_delta if packets_delta > 0 else 0

        # 进度80%:判定结果
        if progress_callback:
            await progress_callback(80, "判定检测结果...")

        # 极客数据面板
        geek_data = {
            "RxPackets_before": before.packets_recv,
            "RxPackets_after": after.packets_recv,
            "RxBytes_before": before.bytes_recv,
            "RxBytes_after": after.bytes_recv,
            "pps": round(rate),
            "bytes_per_sec": round(bytes_rate),
            "avg_packet_size": round(avg_size),
            "duration_sec": 2,
            "estimated_time": "2s"
        }

        result = None
        if rate > 3000 and avg_size < 200:
            result = {
                "status": "error",
                "msg": "广播风暴!二层环路",
                "detail": f"{round(rate)}包/秒,平均{round(avg_size)}字节",
                "raw_data": geek_data,
                "fix_guide": "二层网络环路!立即检查交换机,必有网线形成环路。逐根拔线排查。"
            }
        elif rate > 3000 and avg_size > 1000:
            bandwidth = bytes_rate * 8 / 1_000_000
            result = {
                "status": "ok",
                "msg": "高负载正常下载",
                "detail": f"带宽{round(bandwidth, 1)}Mbps",
                "raw_data": geek_data,
                "fix_guide": "正在高速下载或视频,网络正常。"
            }
        elif rate > 500:
            result = {
                "status": "warning",
                "msg": f"流量较高 {round(rate)}包/秒",
                "detail": f"平均包大小{round(avg_size)}字节",
                "raw_data": geek_data,
                "fix_guide": "网络负载高,可能是P2P或多人使用。"
            }
        else:
            result = {
                "status": "ok",
                "msg": f"正常 {round(rate)}包/秒",
                "detail": "普通上网水平",
                "raw_data": geek_data,
                "fix_guide": "网络健康。"
            }

        # 【检测原理】广播风暴检测机制
        principle = "通过捕捉真实网卡RxPackets的突增频率,结合平均包长(MTU)进行比对,识别人为造就的二层物理反馈回路。"

        # 进度100%:检测完成
        result["principle"] = principle
        if progress_callback:
            await progress_callback(100, result["msg"])

        return result
    except Exception as e:
        result = {"status": "error", "msg": str(e), "raw_data": {"error": str(e)}, "principle": "异常中断,未能完成物理采样。"}
        if progress_callback:
            await progress_callback(100, result["msg"])
        return result


async def async_check_network_loop(test_id="loop", progress_callback=None, targets=None):
    """【Gemini并发拓扑引擎】3秒显影 - 同时发射10枚探针"""
    global active_processes

    try:
        if progress_callback:
            await progress_callback(10, "并发探测启动:同时发射10枚探针...")

        start_time = time.time()
        target = "114.114.114.114"
        # 【自定义目的地穿透】用户可在全雷达面板输入框设定
        if targets and targets.get("custom_trace", "").strip():
            target = targets["custom_trace"].strip()

        # 【并行】同时执行10个tracert进程
        async def check_hop(hop_idx):
            try:
                proc = await _async_exec(
                    "tracert", "-d", "-h", str(hop_idx), "-w", "500", target,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE
                )
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=3)
                output = stdout.decode('gbk', errors='ignore') if stdout else ""
                ips = re.findall(r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})', output)

                # 取最后一个非目标IP作为这一跳
                hop_ip = None
                for ip in ips:
                    if ip != target:
                        hop_ip = ip

                status = "timeout" if ('*' in output and not hop_ip) else "ok" if hop_ip else "unknown"
                return {"hop": hop_idx, "ip": hop_ip, "status": status}
            except asyncio.TimeoutError:
                return {"hop": hop_idx, "ip": None, "status": "timeout"}
            except Exception:
                return {"hop": hop_idx, "ip": None, "status": "error"}

        tasks = [check_hop(i) for i in range(1, 11)]
        results = await asyncio.gather(*tasks)
        elapsed = time.time() - start_time

        if progress_callback:
            await progress_callback(60, f"探测完成({elapsed:.1f}s),构建拓扑...")

        # 【结果汇总】去重并构建拓扑
        import ipaddress
        topology = []
        seen_ips = set()

        for r in results:
            hop_num, ip_str = r["hop"], r["ip"]

            if ip_str and ip_str not in seen_ips:
                seen_ips.add(ip_str)
                tag, node_color = "未知节点", "#aaa"

                # 【修正】先判断目标IP
                if ip_str == target:
                    tag, node_color = "🏁 最终目的地(114 DNS)", "#e91e63"
                elif hop_num == 1:
                    # 【TUN 虚拟网关识别】198.18.x.x 是代理软件 Fake-IP 段
                    if ip_str.startswith("198.18."):
                        tag, node_color = "⚠️ 代理软件虚拟网关(TUN劫持)", "#ffeb3b"
                    else:
                        tag, node_color = "🏠 局域网(网关)", "#4caf50"
                else:
                    try:
                        ip_obj = ipaddress.ip_address(ip_str)
                        if ip_obj.is_private:
                            tag, node_color = "🏠 局域网", "#3a86ff"
                        elif ip_str.startswith("100.") and 64 <= int(ip_str.split('.')[1]) <= 127:
                            tag, node_color = "☁️ 互联网(运营商NAT)", "#00bcd4"
                        else:
                            tag, node_color = "🌐 互联网", "#9c27b0"
                    except ValueError:
                        pass

                topology.append({"hop": hop_num, "ip": ip_str, "tag": tag, "color": node_color, "status": r["status"]})

        # 补充超时跳
        for r in results:
            if r["status"] == "timeout" and r["hop"] not in [t["hop"] for t in topology]:
                topology.append({"hop": r["hop"], "ip": "*", "tag": "⏱️ 超时", "color": "#666", "status": "timeout"})

        topology.sort(key=lambda x: x["hop"])

        if progress_callback:
            await progress_callback(80, f"拓扑构建完成:共{len(topology)}跳")

        geek_data = {
            "topology": topology,
            "hop_count": len([t for t in topology if t["ip"] != "*"]),
            "timeout_count": len([t for t in topology if t["ip"] == "*"]),
            "elapsed_time": round(elapsed, 2),
            "target": target,
            "estimated_time": "3s"
        }

        # 环路检测
        ips = [t["ip"] for t in topology if t["ip"] != "*"]
        for i in range(len(ips) - 3):
            if ips[i] == ips[i+2] and ips[i+1] == ips[i+3] and ips[i] != ips[i+1]:
                geek_data["loop_pattern"] = f"{ips[i]} <-> {ips[i+1]}"
                return {
                    "status": "error",
                    "msg": "三层环路!路由循环",
                    "detail": f"IP循环: {ips[i]} ↔ {ips[i+1]}",
                    "raw_data": geek_data,
                    "fix_guide": f"数据包在{ips[i]}和{ips[i+1]}间循环。",
                    "principle": "并发探测拓扑链路,识别路由循环异常。"
                }

        hop_count = geek_data["hop_count"]
        status, msg = ("warning", "路由波动/部分超时") if geek_data["timeout_count"] > 3 else ("ok", f"路由正常({hop_count}跳)")

        result = {
            "status": status,
            "msg": msg,
            "detail": f"扫描耗时{elapsed:.1f}s,检测到{hop_count}跳",
            "raw_data": geek_data,
            "fix_guide": "路由链路正常。" if status == "ok" else "部分节点超时,可能是ISP禁Ping。",
            "principle": "利用asyncio并发执行10个tracert进程,3秒内完成全链路拓扑探测。"
        }

        if progress_callback:
            await progress_callback(100, result["msg"])

        return result

    except Exception as e:
        result = {"status": "error", "msg": str(e), "raw_data": {"error": str(e)}, "principle": "并发探测异常中断。"}
        if progress_callback:
            await progress_callback(100, result["msg"])
        return result


async def async_check_arp_spoofing(test_id="arp", progress_callback=None):
    """局域网寻址与安全审计 - ARP劫持+IP冲突双向检测(预计即时)"""
    proc = None
    # 【Gemini物理防线】声明初始result_data,防止except分支空指针
    result_data = {
        "status": "error", "msg": "未初始化", "raw_data": {},
        "principle": "双向扫描ARP缓存表:(1)正向检测一MAC多IP识别ARP劫持;(2)反向检测一IP多MAC识别IP冲突。"
    }
    try:
        # 预估时间显示
        if progress_callback:
            await progress_callback(0, "读取ARP缓存表(预计即时)")

        # 【物理修正】使用_async_exec(禁止同步 subprocess 阻塞)
        proc = await _async_exec(
            "arp", "-a",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )

        # 记录到全局活跃进程字典
        active_processes[test_id] = proc

        # 等待完成
        stdout, stderr = await proc.communicate()
        output = stdout.decode('gbk', errors='ignore') if stdout else ""

        # 从活跃字典移除
        if test_id in active_processes:
            active_processes.pop(test_id)

        # 进度30%:解析ARP表
        if progress_callback:
            await progress_callback(30, "解析ARP映射...")

        lines = output.split('\n')
        mac_ip_map = {}

        mac_regex = re.compile(
            r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\s+'
            r'([0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2})'
        )

        for line in lines:
            match = mac_regex.search(line)
            if not match:
                continue

            ip = match.group(1)
            mac = match.group(2).replace('-', ':').lower()

            # 【物理过滤】屏蔽组播/广播地址
            if mac.startswith('01:00:5e') or mac == 'ff:ff:ff:ff:ff:ff':
                continue
            if ip.endswith('.255') or ip.startswith('224.') or ip.startswith('239.') or ip == '127.0.0.1':
                continue

            if mac in mac_ip_map:
                mac_ip_map[mac].append(ip)
            else:
                mac_ip_map[mac] = [ip]

        # 进度60%:检测双向冲突(ARP劫持 + IP冲突)
        if progress_callback:
            await progress_callback(60, "检测MAC-IP双向冲突...")

        # 【正向检测】一MAC多IP = 疑似 ARP 劫持; 【v149】先剥离"本机多地址"这种正常情况
        _benign_multi, mac_conflicts = _split_benign_multi_mac(mac_ip_map)

        # 【反向检测】一IP多MAC = IP冲突
        ip_mac_map = {}
        for mac, ips in mac_ip_map.items():
            for ip in ips:
                if ip in ip_mac_map:
                    if mac not in ip_mac_map[ip]:
                        ip_mac_map[ip].append(mac)
                else:
                    ip_mac_map[ip] = [mac]
        ip_conflicts = {ip: macs for ip, macs in ip_mac_map.items() if len(macs) > 1}

        geek_data = {
            "arp_table_lines": len(lines),
            "valid_entries": len(mac_ip_map),
            "mac_ip_pairs": {mac: ips for mac, ips in mac_ip_map.items()},
            "mac_conflicts": mac_conflicts,  # 疑似ARP劫持(可能误报, 正常项见 benign_multi_ip)
            "benign_multi_ip": _benign_multi,  # 本机多地址(正常)
            "ip_conflicts": ip_conflicts,    # IP冲突
            "estimated_time": "即时"
        }

        # 进度80%:生成综合结果
        if progress_callback:
            await progress_callback(80, "生成综合审计结果...")

        # 【智能判定】双向异常综合分析
        has_mac_conflict = len(mac_conflicts) > 0
        has_ip_conflict = len(ip_conflicts) > 0

        if has_mac_conflict and has_ip_conflict:
            status = "error"
            msg = f"局域网异常:可疑MAC多IP({len(mac_conflicts)}项)+IP冲突({len(ip_conflicts)}个)"
            detail_parts = []
            for mac, ips in list(mac_conflicts.items())[:2]:
                detail_parts.append(f"{mac}映射多IP:{ips}")
            for ip, macs in list(ip_conflicts.items())[:2]:
                detail_parts.append(f"IP {ip}被{len(macs)}个MAC抢占")
            detail = "; ".join(detail_parts)
            fix_guide = "先核对路由器后台的IP分配表,确认有没有陌生设备;一MAC多IP可能是该设备本身有多个地址,也可能是中间人攻击。"
        elif has_mac_conflict:
            status = "warning"
            msg = f"可疑的一MAC多IP:{len(mac_conflicts)}项"
            conflict_mac = list(mac_conflicts.keys())[0]
            conflict_ips = mac_conflicts[conflict_mac]
            detail = f"{conflict_mac}同时映射到{conflict_ips};一MAC多IP可能是该设备配置了多个地址,也可能是ARP劫持"
            fix_guide = "先核对路由器后台的DHCP/静态分配记录;确认不是设备多地址之后,再按ARP劫持排查(可绑定静态ARP或启用网关防护)。"
        elif has_ip_conflict:
            status = "warning"
            msg = f"IP冲突:{len(ip_conflicts)}个IP被多个MAC响应"
            conflict_ip = list(ip_conflicts.keys())[0]
            conflict_macs = ip_conflicts[conflict_ip]
            detail = f"IP {conflict_ip} 同时被 {conflict_macs} 响应"
            fix_guide = "局域网存在IP冲突!两台设备手动配置了相同IP。检查DHCP分配,修正冲突设备的IP地址。"
        else:
            status = "ok"
            msg = "局域网寻址正常"
            detail = f"发现{len(mac_ip_map)}个正常MAC-IP映射,无ARP劫持或IP冲突" + (f"; 本机多地址{len(_benign_multi)}项已按正常处理" if _benign_multi else "")
            fix_guide = "局域网寻址安全,ARP表正常,无劫持或冲突迹象。"

        # 【检测原理】局域网寻址与安全审计机制
        principle = "双向扫描ARP缓存表:(1)正向检测一MAC多IP识别ARP劫持;(2)反向检测一IP多MAC识别IP冲突。覆盖中间人攻击与手动分配冲突两种常见局域网故障。"

        # 【Gemini全量赋值】确保result_data完整结构
        result_data = {
            "status": status,
            "msg": msg,
            "detail": detail,
            "raw_data": geek_data,
            "fix_guide": fix_guide,
            "principle": principle
        }

        # 进度100%:检测完成
        if progress_callback:
            await progress_callback(100, result_data["msg"])

        return result_data
    except Exception as e:
        result_data = {"status": "error", "msg": str(e), "raw_data": {"error": str(e)}, "principle": "异常中断,未能完成ARP缓存解析。"}
        if progress_callback:
            await progress_callback(100, result_data["msg"])
        return result_data


# ========== 【20261015 网络体检三件套】DNS / 出口 / 站点（实现见 net_audit.py） ==========
async def async_check_dns_audit(test_id="dns_audit", progress_callback=None):
    """DNS 泄露 + 劫持检测"""
    from .net_audit import perform_dns_audit
    return await perform_dns_audit(progress_callback)


async def async_check_proxy_audit(test_id="proxy_audit", progress_callback=None):
    """梯子出口质量体检"""
    from .net_audit import perform_proxy_audit
    return await perform_proxy_audit(progress_callback)


async def async_check_site_matrix(test_id="site_matrix", progress_callback=None):
    """外网站点连通性巡检"""
    from .net_audit import perform_site_matrix
    return await perform_site_matrix(progress_callback)


async def async_check_subnet_audit(test_id="subnet", progress_callback=None):
    """异步子网掩码与IP冲突审计(预计即时)"""
    try:
        import ipaddress
        import psutil

        if progress_callback:
            await progress_callback(0, "读取网络接口配置(预计即时)")

        # 读取默认网关
        gateway_ip = None
        try:
            proc_gw = await _async_exec(
                "route", "print", "0.0.0.0",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout_gw, _ = await proc_gw.communicate()
            gw_output = stdout_gw.decode('gbk', errors='ignore')
            gw_match = re.search(r'0\.0\.0\.0\s+0\.0\.0\.0\s+(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})', gw_output)
            if gw_match:
                gateway_ip = gw_match.group(1)
        except Exception:
            pass

        if progress_callback:
            await progress_callback(20, "解析接口与网段边界...")

        # 收集活跃IPv4接口
        interfaces = psutil.net_if_addrs()
        iface_list = []
        for iface_name, addrs in interfaces.items():
            ipv4 = None
            netmask = None
            for addr in addrs:
                if addr.family == 2:  # AF_INET
                    ipv4 = addr.address
                    netmask = addr.netmask
            if not ipv4 or ipv4.startswith('127.') or ipv4 == '0.0.0.0':
                continue
            if not netmask:
                continue

            # 【物理屏蔽】跳过虚拟网卡/代理网卡,防止误报
            iface_lower = iface_name.lower()
            if any(kw in iface_lower for kw in ['meta', 'tailscale', 'vmware', 'virtual', 'hyper-v', 'loopback', 'tun', 'tap']):
                continue  # 跳过代理/虚拟网卡
            # 【变量名修正】使用已定义的ipv4变量,而非未定义的ip
            if any(ipv4.startswith(prefix) for prefix in ['198.18.', '169.254.', '192.168.137.', '192.168.56.', '10.0.2.']):
                continue  # 跳过代理/热点/NAT虚拟网段

            iface_list.append({"name": iface_name, "ip": ipv4, "netmask": netmask})

        if progress_callback:
            await progress_callback(40, "校验掩码与网关边界...")

        # 掩码错配推演
        mask_warnings = []
        iface_results = []
        for iface in iface_list:
            try:
                network = ipaddress.IPv4Network(f"{iface['ip']}/{iface['netmask']}", strict=False)
                iface_info = {
                    "name": iface["name"], "ip": iface["ip"], "netmask": iface["netmask"],
                    "network": str(network.network_address), "broadcast": str(network.broadcast_address),
                    "prefix_len": network.prefixlen, "host_count": network.num_addresses - 2
                }
                if gateway_ip:
                    gw_obj = ipaddress.IPv4Address(gateway_ip)
                    if gw_obj not in network:
                        mask_warnings.append({
                            "iface": iface["name"], "ip": iface["ip"], "netmask": iface["netmask"],
                            "network": str(network.network_address), "gateway": gateway_ip,
                            "reason": f"网关{gateway_ip}不在{network}网段内"
                        })
                        iface_info["gateway_status"] = "mismatch"
                        iface_info["gateway"] = gateway_ip
                    else:
                        iface_info["gateway_status"] = "ok"
                        iface_info["gateway"] = gateway_ip
                iface_results.append(iface_info)
            except Exception as e:
                iface_results.append({"name": iface["name"], "ip": iface["ip"], "netmask": iface["netmask"], "error": str(e)})

        if progress_callback:
            await progress_callback(60, "反向扫描IP冲突...")

        # IP冲突逆向推演(一IP多MAC)
        ip_mac_map = {}
        try:
            proc_arp = await _async_exec(
                "arp", "-a",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            stdout_arp, _ = await proc_arp.communicate()
            arp_output = stdout_arp.decode('gbk', errors='ignore')
            mac_regex = re.compile(
                r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\s+'
                r'([0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2})'
            )
            for line in arp_output.split('\n'):
                match = mac_regex.search(line)
                if not match:
                    continue
                ip = match.group(1)
                mac = match.group(2).replace('-', ':').lower()
                if mac.startswith('01:00:5e') or mac == 'ff:ff:ff:ff:ff:ff':
                    continue
                if ip.endswith('.255') or ip.startswith('224.') or ip.startswith('239.'):
                    continue
                if ip in ip_mac_map:
                    if mac not in ip_mac_map[ip]:
                        ip_mac_map[ip].append(mac)
                else:
                    ip_mac_map[ip] = [mac]
        except Exception:
            pass

        ip_conflicts = {ip: macs for ip, macs in ip_mac_map.items() if len(macs) > 1}

        if progress_callback:
            await progress_callback(80, "生成审计结果...")

        geek_data = {
            "interfaces": iface_results, "gateway": gateway_ip,
            "mask_warnings": mask_warnings, "ip_conflicts": ip_conflicts,
            "arp_entry_count": len(ip_mac_map), "estimated_time": "即时"
        }

        has_mask_error = len(mask_warnings) > 0
        has_ip_conflict = len(ip_conflicts) > 0

        if has_mask_error and has_ip_conflict:
            status, msg = "error", f"掩码错配({len(mask_warnings)}项) + IP冲突({len(ip_conflicts)}个)"
            detail_parts = []
            for w in mask_warnings[:2]:
                detail_parts.append(f"{w['iface']}: 网关{w['gateway']}越界")
            for ip, macs in list(ip_conflicts.items())[:2]:
                detail_parts.append(f"IP {ip} 被{len(macs)}个MAC抢占")
            detail = "; ".join(detail_parts)
            fix_guide = "1.修正掩码配置使网关在同一子网 2.排查IP冲突设备"
        elif has_mask_error:
            status, msg = "warning", f"掩码错配: {len(mask_warnings)}个接口网关越界"
            w = mask_warnings[0]
            detail = f"{w['iface']}({w['ip']}/{w['netmask']}): 网关{w['gateway']}不在{w['network']}内"
            fix_guide = "修改本机子网掩码使网关落入同一物理子网"
        elif has_ip_conflict:
            status, msg = "warning", f"IP冲突: {len(ip_conflicts)}个IP被多个MAC响应"
            ip0 = list(ip_conflicts.keys())[0]
            detail = f"IP {ip0} 同时被 {ip_conflicts[ip0]} 响应"
            fix_guide = "检查网络中是否有手动配置了相同IP的设备"
        else:
            status, msg = "ok", "子网审计正常"
            detail = f"{len(iface_results)}个接口掩码匹配, {len(ip_mac_map)}个ARP条目无冲突"
            fix_guide = "网络接口配置正常"

        principle = "通过ipaddress库进行按位与运算校验网关是否越界,反向扫描ARP表识别一IP多MAC的物理冲突。"
        result_data = {
            "status": status, "msg": msg, "detail": detail,
            "raw_data": geek_data, "fix_guide": fix_guide, "principle": principle
        }
        if progress_callback:
            await progress_callback(100, result_data["msg"])
        return result_data

    except Exception as e:
        result_data = {
            "status": "error", "msg": str(e), "raw_data": {"error": str(e)},
            "principle": "异常中断,未能完成子网审计。"
        }
        if progress_callback:
            await progress_callback(100, result_data["msg"])
        return result_data


async def async_check_device_radar(test_id="radar", progress_callback=None):
    """异步局域网与跨网段组播雷达(预计5s)"""
    try:
        import psutil
        if progress_callback:
            await progress_callback(0, "底层初始化(预计5s)")

        # 【Gemini第一步】获取默认网关IP
        default_gateway = None
        try:
            proc_gw = await _async_exec(
                "route", "print", "0.0.0.0",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            stdout_gw, _ = await proc_gw.communicate()
            gw_output = stdout_gw.decode('gbk', errors='ignore')
            gw_match = re.search(r'0\.0\.0\.0\s+0\.0\.0\.0\s+(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})', gw_output)
            if gw_match:
                default_gateway = gw_match.group(1)
        except Exception:
            pass

        # 【Gemini第二步】真·全网段动态遍历 - ipaddress库计算(支持/23等大网段)
        import ipaddress
        local_ip = None
        local_netmask = None
        all_hosts = []

        # 获取本机真实网卡IP和掩码
        for iface_name, addrs in psutil.net_if_addrs().items():
            iface_lower = iface_name.lower()
            if any(kw in iface_lower for kw in ['meta', 'tailscale', 'vmware', 'virtual', 'loopback', 'tun', 'tap']):
                continue
            for addr in addrs:
                if addr.family == 2:  # AF_INET
                    ip_candidate = addr.address
                    mask_candidate = addr.netmask
                    if not ip_candidate.startswith('127.') and not ip_candidate.startswith('198.18.'):
                        local_ip = ip_candidate
                        local_netmask = mask_candidate
                        break
            if local_ip:
                break

        # 【物理计算】使用ipaddress库计算全网段主机列表
        if local_ip and local_netmask:
            try:
                net = ipaddress.IPv4Network(f"{local_ip}/{local_netmask}", strict=False)
                all_hosts = [str(ip) for ip in net.hosts()]  # 包含 192.168.1.x + 192.168.2.x
                if progress_callback:
                    await progress_callback(10, f"全网段唤醒:共{len(all_hosts)}个IP...")
            except Exception:
                gw_parts = default_gateway.split('.') if default_gateway else ['192', '168', '1']
                all_hosts = [f"{gw_parts[0]}.{gw_parts[1]}.{gw_parts[2]}.{i}" for i in range(1, 255)]
        else:
            gw_parts = default_gateway.split('.') if default_gateway else ['192', '168', '1']
            all_hosts = [f"{gw_parts[0]}.{gw_parts[1]}.{gw_parts[2]}.{i}" for i in range(1, 255)]

        # 【Gemini核心突破】网络测绘协议穿透 - mDNS唤醒 + 跨网段广播探针
        import socket
        import struct

        # 【Gemini修正】第一步:清空旧ARP表(必须在唤醒前执行!)
        if progress_callback:
            await progress_callback(10, "清空旧ARP缓存,准备重新扫描...")
        try:
            proc_clear_arp = await _async_exec(
                "arp", "-d", "*",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            await proc_clear_arp.communicate()
        except Exception:
            pass
        await asyncio.sleep(0.3)  # 等待清空完成

        # 【物理突破一】全网段暴力发包 - mDNS端口5353(苹果/安卓全量响应)
        async def force_arp_wake(target_ip):
            """发送空UDP包到5353端口,逼迫Windows底层发送ARP广播查询"""
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setblocking(False)  # 非阻塞模式
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                # 不求回应,只为了触发ARP广播
                sock.sendto(b'\x00', (target_ip, 5353))
                sock.close()
            except Exception:
                pass

        if progress_callback:
            await progress_callback(15, f"全网段唤醒:共{len(all_hosts)}个IP...")

        # 并发唤醒全网段(触发ARP填充)
        tasks = [force_arp_wake(host) for host in all_hosts]
        await asyncio.gather(*tasks)

        if progress_callback:
            await progress_callback(20, "mDNS唤醒完成,等待设备响应...")

        # 【物理突破三】ONVIF组播探针 + 监听回应(跨网段监控发现)
        discovered_cameras = []

        async def onvif_multicast_probe_with_listen():
            """发送ONVIF探针并监听摄像头回传"""
            try:
                onvif_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                onvif_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                ttl = struct.pack('b', 4)
                onvif_sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, ttl)
                # ONVIF WS-Discovery SOAP报文
                onvif_probe = '<?xml version="1.0"?><Envelope xmlns="http://www.w3.org/2003/05/soap-envelope"><Header><Action xmlns="http://schemas.xmlsoap.org/ws/2004/08/addressing">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</Action></Header><Body><Probe xmlns="http://schemas.xmlsoap.org/ws/2005/04/discovery"><Types>NetworkVideoTransmitter</Types></Probe></Body></Envelope>'
                onvif_sock.sendto(onvif_probe.encode(), ('239.255.255.250', 3702))

                # 【Gemini监听】监听摄像头回传(2秒超时)
                onvif_sock.settimeout(2.0)
                loop = asyncio.get_event_loop()
                try:
                    while True:
                        data, addr = await loop.run_in_executor(None, onvif_sock.recvfrom, 65535)
                        camera_ip = addr[0]
                        resp_text = data.decode('utf-8', errors='ignore')
                        # 提取厂商信息
                        vendor_match = re.search(r'(Hikvision|Dahua|Uniview|AXIS|Samsung|Sony|Canon)', resp_text)
                        vendor = vendor_match.group(1) if vendor_match else "ONVIF摄像头"
                        discovered_cameras.append({"ip": camera_ip, "vendor": vendor, "source": "onvif", "is_camera": True})
                except socket.timeout:
                    pass
                onvif_sock.close()
            except Exception:
                pass

        # 【物理突破四】海康SADP探针 + 监听回应
        async def sadp_broadcast_probe_with_listen():
            """发送海康SADP探针并监听回传"""
            try:
                sadp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sadp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sadp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                # SADP探针数据包(海康私有协议)
                sadp_probe = bytes([0x42, 0x4c, 0x49, 0x53, 0x54, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
                sadp_sock.sendto(sadp_probe, ('255.255.255.255', 37020))

                # 【Gemini监听】监听海康设备回传(2秒超时)
                sadp_sock.settimeout(2.0)
                loop = asyncio.get_event_loop()
                try:
                    while True:
                        data, addr = await loop.run_in_executor(None, sadp_sock.recvfrom, 1024)
                        camera_ip = addr[0]
                        discovered_cameras.append({"ip": camera_ip, "vendor": "海康威视(SADP", "source": "sadp", "is_camera": True})
                except socket.timeout:
                    pass
                sadp_sock.close()
            except Exception:
                pass

        # 并发发送跨网段广播探针并监听
        await asyncio.gather(onvif_multicast_probe_with_listen(), sadp_broadcast_probe_with_listen())

        if progress_callback:
            await progress_callback(30, "跨网段广播已发送,等待设备响应...")

        # 【Gemini物理等待】给Windows内核时间接收ARP回应
        await asyncio.sleep(2.0)

        # 再次发送一轮mDNS唤醒(确保深度休眠设备被唤醒)
        tasks2 = [force_arp_wake(host) for host in all_hosts]
        await asyncio.gather(*tasks2)
        await asyncio.sleep(1.0)

        if progress_callback:
            await progress_callback(50, "读取ARP缓存表...")

        # 【关键】此时不清空ARP表!直接读取刚唤醒填充的新表
        proc = await _async_exec(
            "arp", "-a",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        active_processes[test_id] = proc
        stdout, stderr = await proc.communicate()
        output = stdout.decode('gbk', errors='ignore') if stdout else ""
        if test_id in active_processes:
            active_processes.pop(test_id)

        devices = []
        mac_regex = re.compile(
            r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\s+'
            r'([0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2})'
        )

        for line in output.split('\n'):
            match = mac_regex.search(line)
            if not match:
                continue
            ip = match.group(1)
            mac = match.group(2).replace('-', ':').lower()
            if mac.startswith('01:00:5e') or mac == 'ff:ff:ff:ff:ff:ff':
                continue
            if ip.endswith('.255') or ip.startswith('224.') or ip.startswith('239.'):
                continue
            vendor = lookup_oui(mac)
            # 【Gemini网关标识】判断是否为默认网关；vendor 只放 OUI 厂商，网关角色用 is_gateway
            is_camera = any(kw in vendor for kw in ["海康", "大华", "宇视", "雄迈", "天地伟业"])
            devices.append({"ip": ip, "mac": mac, "vendor": vendor, "oui_vendor": vendor,
                            "is_camera": is_camera, "is_gateway": ip == default_gateway,
                            "source": "arp"})

        # 【Gemini合并】将ONVIF/SADP发现的摄像头合并到devices(去重)
        arp_ips = {d["ip"] for d in devices}
        for cam in discovered_cameras:
            if cam["ip"] not in arp_ips:
                devices.append(cam)
                arp_ips.add(cam["ip"])  # 防止重复添加

        if progress_callback:
            await progress_callback(35, f"ARP表+摄像头探针:共{len(devices)}个设备...")

        # 【Gemini中心节点】在列表开头插入本机IP作为"我的位置"
        try:
            # 获取本机主IP(非127.0.0.1)
            local_ips = []
            for iface_name, addrs in psutil.net_if_addrs().items():
                iface_lower = iface_name.lower()
                # 跳过虚拟网卡
                if any(kw in iface_lower for kw in ['meta', 'tailscale', 'vmware', 'virtual', 'loopback', 'tun', 'tap']):
                    continue
                for addr in addrs:
                    if addr.family == 2:  # AF_INET
                        ip_addr = addr.address
                        if not ip_addr.startswith('127.') and not ip_addr.startswith('198.18.') and not ip_addr.startswith('169.254.'):
                            local_ips.append(ip_addr)
            if local_ips:
                # 取第一个真实网卡IP作为本机标识
                my_ip = local_ips[0]
                devices.insert(0, {
                    "ip": my_ip,
                    "mac": "本机",
                    "vendor": "★ 我的电脑",
                    "is_camera": False,
                    "is_local": True,
                    "source": "local"
                })
        except Exception:
            pass

        # 主动组播雷达 - ONVIF WS-Discovery
        onvif_devices = []
        try:
            import socket
            import uuid

            onvif_probe = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"'
                ' xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"'
                ' xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"'
                ' xmlns:tns="http://www.onvif.org/ver10/network/wsdl">'
                '<e:Header><w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>'
                '<w:MessageID>uuid:{probe_uuid}</w:MessageID>'
                '<w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To></e:Header>'
                '<e:Body><d:Probe><d:Types>tns:NetworkVideoTransmitter</d:Types></d:Probe></e:Body>'
                '</e:Envelope>'
            )

            probe_msg = onvif_probe.format(probe_uuid=str(uuid.uuid4()))
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.settimeout(2.0)
            ttl = struct.pack('b', 4)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, ttl)
            sock.bind(('', 0))
            sock.sendto(probe_msg.encode('utf-8'), ('239.255.255.250', 3702))

            start_time = time.time()
            while time.time() - start_time < 2.0:
                try:
                    data, addr = sock.recvfrom(65535)
                    resp = data.decode('utf-8', errors='ignore')
                    device_ip = addr[0]
                    device_info = {"ip": device_ip, "source": "onvif", "raw_response_size": len(data)}

                    xaddrs_match = re.search(r'<d:XAddrs>(.*?)</d:XAddrs>', resp, re.DOTALL)
                    if xaddrs_match:
                        device_info["xaddrs"] = xaddrs_match.group(1).strip()[:200]

                    scopes_match = re.search(r'<d:Scopes>(.*?)</d:Scopes>', resp, re.DOTALL)
                    if scopes_match:
                        scopes = scopes_match.group(1)
                        device_info["scopes"] = scopes[:300]
                        model_match = re.search(r'hardware/(\S+)', scopes)
                        if model_match:
                            device_info["model"] = model_match.group(1)

                    onvif_devices.append(device_info)
                except socket.timeout:
                    break
                except Exception:
                    continue
            sock.close()
        except Exception as e:
            onvif_devices = [{"error": str(e)}]

        if progress_callback:
            await progress_callback(70, f"组播雷达:发现{len(onvif_devices)}个ONVIF设备,汇总...")

        # 合并去重
        arp_ips = {d["ip"] for d in devices}
        for od in onvif_devices:
            if "error" in od:
                continue
            if od["ip"] not in arp_ips:
                devices.append({
                    "ip": od["ip"], "mac": od.get("model", "组播发现"),
                    "vendor": od.get("model", "ONVIF设备"),
                    "is_camera": True, "source": "onvif", "detail": od
                })

        camera_count = sum(1 for d in devices if d.get("is_camera"))
        vendor_stats = {}
        for d in devices:
            v = d.get("vendor", "未知")
            vendor_stats[v] = vendor_stats.get(v, 0) + 1

        if progress_callback:
            await progress_callback(90, "生成设备雷达结果...")

        geek_data = {
            "total_devices": len(devices), "camera_count": camera_count,
            "onvif_count": len([d for d in onvif_devices if "error" not in d]),
            "vendor_stats": vendor_stats, "devices": devices,
            "onvif_raw": onvif_devices, "estimated_time": "3s"
        }

        if len(devices) == 0:
            status, msg = "warning", "未发现任何设备"
            detail = "ARP表为空且组播雷达无响应"
            fix_guide = "检查网络连接"
        elif camera_count > 0:
            status, msg = "ok", f"发现{len(devices)}个设备(含{camera_count}个监控设备)"
            detail = f"厂商分布: {', '.join(f'{v}({c})' for v, c in sorted(vendor_stats.items(), key=lambda x: -x[1])[:5])}"
            fix_guide = "监控设备已识别,可检查IP是否为默认地址"
        else:
            status, msg = "ok", f"发现{len(devices)}个设备"
            detail = f"厂商分布: {', '.join(f'{v}({c})' for v, c in sorted(vendor_stats.items(), key=lambda x: -x[1])[:5])}"
            fix_guide = "网络设备正常"

        principle = "突破IPv4单播路由限制,向底层发送UDP组播探针(ONVIF WS-Discovery),唤醒跨网段休眠设备,结合OUI指纹溯源。"
        result_data = {
            "status": status, "msg": msg, "detail": detail,
            "raw_data": geek_data, "fix_guide": fix_guide, "principle": principle
        }
        if progress_callback:
            await progress_callback(100, result_data["msg"])
        return result_data

    except Exception as e:
        result_data = {
            "status": "error", "msg": str(e), "raw_data": {"error": str(e)},
            "principle": "异常中断,未能完成设备雷达扫描。"
        }
        if progress_callback:
            await progress_callback(100, result_data["msg"])
        return result_data





# ========== 双栈路由追踪引擎 ==========

def resolve_dual_stack(target: str):
    """解析目标的双栈IP地址
    V8.5: 纯IP字面量直接用正则匹配跳过socket调用,防止AF_INET6对IPv4的
    无意义DNS查询(在Windows某些配置下会触发网络查询延迟)
    V8.6: 纯IPv4公网地址通过PTR反向DNS+AAAA查询获取配对IPv6
    V63: Clash Fake-IP 检测 (198.18.0.0/15) → 立即返回 None,避免 gethostbyaddr 15s 超时
    """
    import socket, re
    v4_addr = None
    v6_addr = None

    # 【V63】Clash Fake-IP 检测 (198.18.0.0/15) → 立即返回,避免 15s gethostbyaddr 超时
    if isinstance(target, str) and (target.startswith('198.18.') or target.startswith('198.19.')):
        return None, None

    # 正则短路:纯IPv4(x.x.x.x)直接返回,零延迟
    if re.match(r'^\d+\.\d+\.\d+\.\d+$', target):
        # 【V9.0】优先检索路由追踪拓扑缓存中的v4-v6配对
        topo_cache = diag_state.get("traceroute_v4_to_v6", {})
        v6_cached = topo_cache.get(target)
        if v6_cached and ':' in v6_cached:
            return target, v6_cached

        # 局域网: MAC→NDP(已有方法)
        v6 = get_ipv6_by_mac(target)
        if v6:
            return target, v6

        # 公网IPv4: PTR反向DNS + AAAA查询
        # 判断是否局域网
        is_lan = target.startswith('192.168.') or target.startswith('10.') or target.startswith('172.')
        if not is_lan:
            try:
                # PTR反向DNS获取域名
                hostname = socket.gethostbyaddr(target)[0]
                # 从域名查IPv6 AAAA记录
                addrs6 = socket.getaddrinfo(hostname, None, socket.AF_INET6)
                for a in addrs6:
                    addr = a[4][0]
                    # 过滤链路本地地址
                    if not addr.startswith('fe80:'):
                        v6_addr = addr
                        break
                if v6_addr:
                    return target, v6_addr
            except:
                pass

        return target, None

    # 纯IPv6(包含:)直接返回
    if ':' in target:
        v4 = get_ipv4_by_mac(target)
        if v4:
            return v4, target

        # 公网IPv6: PTR反向DNS + A查询
        is_lan = target.startswith('fe80:') or target.startswith('fc') or target.startswith('fd')
        if not is_lan:
            try:
                hostname = socket.gethostbyaddr(target)[0]
                addrs4 = socket.getaddrinfo(hostname, None, socket.AF_INET)
                if addrs4:
                    v4_addr = addrs4[0][4][0]
                    return v4_addr, target
            except:
                pass

        return None, target

    # 域名才走真实DNS解析
    try:
        addrs = socket.getaddrinfo(target, None, socket.AF_INET)
        if addrs:
            v4_addr = addrs[0][4][0]
    except:
        pass
    try:
        addrs = socket.getaddrinfo(target, None, socket.AF_INET6)
        if addrs:
            v6_addr = addrs[0][4][0]
    except:
        pass
    return v4_addr, v6_addr


def get_ipv6_neighbors() -> dict:
    """获取IPv6 NDP邻居表, key=MAC地址, value=IPv6地址列表"""
    import subprocess, re
    mac_ipv6 = {}
    try:
        out = _check_output('netsh interface ipv6 show neighbors', shell=True,
                                       timeout=5).decode('gbk', errors='ignore')
        for line in out.splitlines():
            m = re.search(r'([0-9a-fA-F:]+:[0-9a-fA-F:]+)\s+([0-9a-fA-F\-]{17})', line)
            if m:
                ipv6_addr = m.group(1)
                mac = m.group(2).lower().replace('-', ':')
                if 'ff:ff' in mac or '00:00:00' in mac:
                    continue
                if mac not in mac_ipv6:
                    mac_ipv6[mac] = []
                if ipv6_addr not in mac_ipv6[mac]:
                    mac_ipv6[mac].append(ipv6_addr)
    except:
        pass
    return mac_ipv6


def get_mac_for_ip(ip: str) -> str:
    """通过arp表获取指定IP的MAC地址"""
    import subprocess, re
    try:
        out = _check_output('arp -a', shell=True, timeout=5).decode('gbk', errors='ignore')
        for line in out.splitlines():
            if ip in line:
                m = re.search(r'([0-9a-fA-F\-]{17})', line)
                if m:
                    return m.group(1).lower().replace('-', ':')
    except:
        pass
    return ""


def get_ipv6_by_mac(ipv4: str) -> str:
    """通过IPv4查MAC再查IPv6邻居表,返回对应IPv6地址"""
    mac = get_mac_for_ip(ipv4)
    if not mac:
        return None
    neighbors = get_ipv6_neighbors()
    v6_list = neighbors.get(mac, [])
    return v6_list[0] if v6_list else None


def get_ipv4_by_mac(ipv6: str) -> str:
    """通过IPv6查MAC再查ARP表,返回对应IPv4(反向很少用,但提供对称性)"""
    import subprocess, re
    try:
        out = _check_output('netsh interface ipv6 show neighbors', shell=True,
                                       timeout=5).decode('gbk', errors='ignore')
        target_mac = ""
        for line in out.splitlines():
            if ipv6 in line:
                m = re.search(r'([0-9a-fA-F\-]{17})', line)
                if m:
                    target_mac = m.group(1).lower().replace('-', ':')
                    break
        if target_mac:
            out2 = _check_output('arp -a', shell=True, timeout=5).decode('gbk', errors='ignore')
            for line in out2.splitlines():
                if target_mac in line.lower():
                    m = re.search(r'(\d+\.\d+\.\d+\.\d+)', line)
                    if m:
                        return m.group(1)
    except:
        pass
    return None


async def run_tracert_stack(websocket, target_ip: str, stack_type: str):
    """异步流式执行 tracert -4/-6,逐个跃点推送,返回 hops 列表
    【V76 增量统计重叠】新可达跳一出现立即启动该跳 MTR 统计,路径发现与统计并行,不等全部跳完
    """
    import re
    import asyncio
    hops_list = []
    print(f"[v9 tracert] Starting {stack_type} trace to {target_ip}")
    cmd = ["tracert"]
    if stack_type == "v4":
        cmd.append("-4")
    else:
        cmd.append("-6")
    cmd.extend(["-d", "-h", "10", "-w", "200", target_ip])

    # 【V76 增量统计】ip -> 统计任务; 新可达跳出现立即开跑,不等 tracert 结束
    stat_tasks = {}
    done_count = 0
    total_tasks = 0
    mtr_started = False

    async def _safe_send(msg):
        try:
            await websocket.send_json(msg)
        except Exception:
            pass

    def _on_hop_stat_done(task, ip):
        nonlocal done_count
        try:
            res = task.result()
        except Exception:
            res = None
        done_count += 1
        if res is not None:
            asyncio.create_task(_safe_send({
                "type": "mtr_progress", "done": done_count, "total": total_tasks,
                "ip": ip, "result": res, "stack": stack_type
            }))
        if done_count >= total_tasks:
            asyncio.create_task(_safe_send({"type": "mtr_done", "total": total_tasks, "stack": stack_type}))

    def _start_stat(ip):
        nonlocal total_tasks, mtr_started
        if ip in stat_tasks:
            return
        total_tasks += 1
        task = asyncio.create_task(mtr_probe_hop(ip, 10))
        stat_tasks[ip] = task
        task.add_done_callback(lambda t, ip=ip: _on_hop_stat_done(t, ip))
        if not mtr_started:
            mtr_started = True
            asyncio.create_task(_safe_send({"type": "mtr_start", "total_hops": 1, "count": 10, "stack": stack_type}))

    try:
        # debug logging removed (cross-machine path issue)
        proc = await _async_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        line_count = 0
        match_count = 0
        max_hop_seen = 0
        # 【V58 熔断】stdout 静默2秒则熔断(Windows tracert 最后几跳 * * * 不 flush stdout)
        while True:
            try:
                line_bytes = await asyncio.wait_for(proc.stdout.readline(), timeout=2.0)
            except asyncio.TimeoutError:
                if proc.returncode is not None or max_hop_seen >= 10:
                    proc.kill()
                    break
                continue
            if not line_bytes:
                break
            line_count += 1
            line = line_bytes.decode('gbk', errors='ignore').strip()
            # Match hop number + latency (ms/毫秒/ms/超时)
            m = re.search(r'^\s*(\d+)\s+.*?(\d+\s*(?:ms|毫秒|ms)|<1\s*(?:ms|毫秒|ms)|\*).*', line)
            if m:
                match_count += 1
                hop_num = int(m.group(1))
                max_hop_seen = max(max_hop_seen, hop_num)
                # Extract IP from the line
                ip_match = re.search(r'(\d+\.\d+\.\d+\.\d+|[0-9a-fA-F:]+:[0-9a-fA-F:]+)', line)
                hop_ip = ip_match.group(1) if ip_match else '*'
                hops_list.append({"hop": hop_num, "ip": hop_ip, "stack": stack_type})
                await websocket.send_json({
                    "type": "test_progress_dual",
                    "stack": stack_type,
                    "hop": hop_num,
                    "ip": hop_ip
                })
                # 【V76 增量统计】新可达跳立即启动该跳统计(与路径发现重叠)
                if hop_ip != '*':
                    _start_stat(hop_ip)
                # 【V9.0 路由拓扑双栈对焦】v4和v6同一hop配对写入缓存
                if hop_ip != '*' and ':' not in hop_ip:
                    diag_state.setdefault("tracert_hop_v4", {})[hop_num] = hop_ip
                elif hop_ip != '*' and ':' in hop_ip:
                    diag_state.setdefault("tracert_hop_v6", {})[hop_num] = hop_ip
                v4h = diag_state.get("tracert_hop_v4", {}).get(hop_num)
                v6h = diag_state.get("tracert_hop_v6", {}).get(hop_num)
                if v4h and v6h:
                    diag_state.setdefault("traceroute_v4_to_v6", {})[v4h] = v6h
                    diag_state["traceroute_v4_to_v6"][v6h] = v4h
                    # 【v147 红队[97]】新一次追踪给这对地址一次重试机会：清掉 v6 连续失败计数(否则同地址刷新后永久停探)
                    _mf = diag_state.get("matrix_v6_fail")
                    if _mf:
                        _mf.pop(v4h, None)
                        _mf.pop(v6h, None)
            # debug logging removed (cross-machine path issue)
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
    except Exception as e:
        print(f"[tracert {stack_type}] error: {e}")
    # 【V74 trace_done】路径发现完成 → 前端渲染占位行 + 从缓存恢复已完成的统计
    real_hops = [h for h in hops_list if h.get("ip") and h.get("ip") != "*"]
    await _safe_send({"type": "trace_done", "stack": stack_type, "hops": real_hops, "count": 10})
    # 【V80】逐跳 PTR+归属后台推送(异步, 失败静默)
    if real_hops:
        asyncio.create_task(send_hop_meta(websocket, real_hops, stack_type))
    # 【V76】不再启动 run_mtr: 统计任务已在路径发现过程中增量启动,mtr_done 由最后一个回调推送
    print(f"[MTR] {stack_type} 路径发现完成 {len(real_hops)}跳, 增量统计已重叠启动({len(stat_tasks)}任务)")
    return hops_list


async def async_check_full_radar(test_id="full_radar", progress_callback=None, interface_ip=None, targets=None, websocket=None):
    """【Gemini多网卡寻址】Ping暴力洗地 + Tracert熔断 + 手动指定网卡IP"""
    import ipaddress

    try:
        if progress_callback:
            await progress_callback(5, "获取本机网段配置与协议探测...")

        start_time = time.time()

        # 【Gemini物理变量】target必须在入口处锁死,确保全局可见
        # 先检测IPv6支持
        has_ipv6 = False
        try:
            proc_ip = await _async_exec(
                "ipconfig",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout_ip, _ = await proc_ip.communicate()
            ip_output = stdout_ip.decode('gbk', errors='ignore')
            if re.search(r'240e:[0-9a-fA-F]{1,4}', ip_output):
                has_ipv6 = True
        except Exception:
            pass

        # 【物理目的地锁定】tracert追踪目标(用户可自定义)
        custom_trace = (targets or {}).get("custom_trace", "").strip()
        target = custom_trace if custom_trace else ("www.bilibili.com" if has_ipv6 else "114.114.114.114")

        # 【20260916 B01缺口补丁】目标解析预检：域名解析失败时给明确结论(这本身就是 DNS 问题的信号), 不再静默空白
        try:
            import ipaddress as _ipa_pre
            _tgt_is_ip = True
            try:
                _ipa_pre.ip_address(target)
            except ValueError:
                _tgt_is_ip = False
        except Exception:
            _tgt_is_ip = True
        if not _tgt_is_ip:
            _dns_ok = False
            try:
                await asyncio.wait_for(asyncio.to_thread(socket.getaddrinfo, target, None), timeout=4)
                _dns_ok = True
            except Exception:
                _dns_ok = False
            if not _dns_ok:
                _msg = f"目标「{target}」域名解析失败：无法解析就无从追踪——这本身就是 DNS 问题的信号（请检查本机 DNS 设置或上游 DNS）"
                if progress_callback:
                    await progress_callback(8, _msg)
                return {"status": "error", "msg": _msg, "raw_data": {"L3_Topology": [], "dns_failure": True}}

        if progress_callback:
            await progress_callback(8, f"探测目标: {target} ({'IPv6' if has_ipv6 else 'IPv4'})")

        # 【Gemini物理参数】如果指定了interface_ip,检查是否为环回地址
        if interface_ip:
            # 【环回地址强制切换】::1 或 127.x.x.x 无法扫描设备,必须切换到真实网卡
            if interface_ip in ["::1", "127.0.0.1"] or interface_ip.startswith("127.") or interface_ip.startswith("::ffff:127."):
                if progress_callback:
                    await progress_callback(10, "检测到环回地址,自动切换到真实网卡...")
                # 强制寻找第一个真实网卡 IP
                interfaces = get_active_interfaces()
                physical_ifaces = [i for i in interfaces if not (i['ip'].startswith("127.") or i['ip'].startswith("::") or i['ip'] == "0.0.0.0")]
                if physical_ifaces:
                    local_ip = physical_ifaces[0]['ip']
                    netmask = physical_ifaces[0]['netmask']
                    gateway_ip = physical_ifaces[0].get('gateway')
                else:
                    # 【20261202】原来这里写死了开发机的 IP，换台机器就是错的。
                    # 改成让系统自己给一个可用的本机地址；拿不到才用 RFC1918 占位。
                    try:
                        _s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                        _s.connect(("8.8.8.8", 80))   # 不发包，只是让内核选出口
                        local_ip = _s.getsockname()[0]
                        _s.close()
                    except Exception:
                        local_ip = "192.168.1.10"
                    netmask = "255.255.255.0"
                    gateway_ip = None
            else:
                local_ip = interface_ip
                interfaces = get_active_interfaces()
                matched = [i for i in interfaces if i['ip'] == interface_ip]
                netmask = matched[0]['netmask'] if matched else '255.255.255.0'
                gateway_ip = None

            if progress_callback:
                await progress_callback(10, f"锁定网卡IP: {local_ip}/{netmask}")
        else:
            # ========== 自动探测本机物理IP(未指定interface_ip时) ==========
            local_ip = None
            netmask = None
            gateway_ip = None

            # 【20261007 修复】优先用 psutil 取物理网卡,避免 ipconfig 中文输出编码差异导致解析失败后落到默认IP
            try:
                _phys = [i for i in get_active_interfaces()
                         if not i.get('is_virtual') and i.get('ip')
                         and not i['ip'].startswith(('127.', '169.254.', '198.18.'))]
                if _phys:
                    local_ip = _phys[0]['ip']
                    netmask = _phys[0].get('netmask') or None
            except Exception:
                pass

            if not local_ip:
                try:
                    proc_if = await _async_exec(
                        "ipconfig", "-all",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE
                    )
                    stdout_if, _ = await proc_if.communicate()
                    # 【20261007 修复】兼容 UTF-8 与 GBK 两种控制台编码
                    try:
                        if_output = stdout_if.decode('utf-8')
                    except Exception:
                        if_output = stdout_if.decode('gbk', errors='ignore')

                    lines = if_output.split('\n')
                    in_ethernet = False
                    for line in lines:
                        if '以太网适配器' in line or 'Ethernet' in line.lower():
                            in_ethernet = True
                            continue
                        if in_ethernet:
                            if 'IPv4 地址' in line or 'IPv4 Address' in line.lower():
                                match = re.search(r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})', line)
                                if match:
                                    local_ip = match.group(1)
                            if '子网掩码' in line or 'Subnet Mask' in line.lower():
                                match = re.search(r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})', line)
                                if match:
                                    netmask = match.group(1)
                            if '默认网关' in line or 'Default Gateway' in line.lower():
                                match = re.search(r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})', line)
                                if match:
                                    gateway_ip = match.group(1)
                            if line.strip().startswith('未知适配器') or line.strip().startswith('无线') or line.strip().startswith('WLAN'):
                                if local_ip:
                                    break
                except Exception:
                    pass

        # 【v149b】兜底补齐网关 IP: 自动探测分支里 gateway_ip 可能为 None,
        # 这里用 route print 0.0.0.0 的真实默认路由补齐, 供设备行 is_gateway 判定使用
        if not gateway_ip:
            try:
                _rp = await _async_exec(
                    "route", "print", "0.0.0.0",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL
                )
                try:
                    _rp_out, _ = await asyncio.wait_for(_rp.communicate(), timeout=3)
                except asyncio.TimeoutError:
                    _rp_out = b""
                _rp_txt = _rp_out.decode("gbk", errors="ignore")
                _cands = []
                for _line in _rp_txt.splitlines():
                    _parts = _line.split()
                    if len(_parts) >= 3 and _parts[0] == "0.0.0.0" and _parts[1] == "0.0.0.0":
                        _cands.append(_parts)
                # 【v149c】多默认路由时: 优先选接口列等于本机 IP 的那条(按列数把关, 防永久路由行把 metric 当接口),
                # 其次选 metric 最小的那条, 最后退回第一条
                _pick = None
                for _parts in _cands:
                    if len(_parts) >= 5 and _parts[3] == local_ip:
                        _pick = _parts
                        break
                if _pick is None and _cands:
                    def _rp_metric(_p):
                        try:
                            return int(_p[4])
                        except Exception:
                            return 999999
                    _pick = sorted(_cands, key=_rp_metric)[0]
                if _pick is not None:
                    try:
                        ipaddress.IPv4Address(_pick[2])
                        gateway_ip = _pick[2]
                    except Exception:
                        pass
            except Exception:
                pass

        # 【Gemini fallback】自动探测失败时的默认值
        # 【20261202】原来写死开发机 IP，换台机器就错。改成问内核要出口地址。
        if not local_ip:
            try:
                _s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                _s.connect(("8.8.8.8", 80))
                local_ip = _s.getsockname()[0]
                _s.close()
            except Exception:
                local_ip = "192.168.1.10"
        if not netmask:
            netmask = "255.255.254.0"

        if progress_callback:
            await progress_callback(10, f"本机网段: {local_ip}/{netmask}")
        # ========== else分支结束 ==========

        # 【Gemini网卡归属标注】记录当前使用的网卡信息
        interface_info = {
            "ip": local_ip,
            "netmask": netmask,
            "gateway": gateway_ip,
            "source": interface_ip if interface_ip else "自动探测"
        }

        # ========== 第二步:ICMP Ping 暴力洗地唤醒引擎 ==========
        # 【原理】ICMP Ping 是网络协议栈的一等公民,操作系统内核必须先发 ARP 才能发包!

        async def icmp_ping_wake(target_ip):
            """【土方法杀手锏】用 Ping 逼迫操作系统发出 ARP 请求"""
            try:
                # -n 1 只发1个包,-w 200 超时200ms(不管通不通,ARP表都会更新)
                proc = await _async_exec(
                    "ping", "-n", "1", "-w", "200", str(target_ip),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                await proc.wait()
            except Exception:
                pass

        async def scan_devices_with_ping():
            """【Ping暴力洗地版】先清空ARP表,再并发Ping全网段,最后读取"""

            try:
                # 【20260926 跨网段改造】收集所有物理网卡的 /24 网段统一扫描
                # (代理/TUN 开启时 local_ip 可能是 198.18.x.x → 只扫 TUN 网段会漏掉真实局域网)
                host_nets = []
                try:
                    host_nets.append(ipaddress.IPv4Network(f"{local_ip}/{netmask}", strict=False))
                except Exception:
                    pass
                try:
                    import socket as _sk
                    _VIRT = ("tun", "tap", "wsl", "vethernet", "hyper-v", "virtual", "vpn", "loopback", "bluetooth")
                    for _name, _addrs in psutil.net_if_addrs().items():
                        _low = _name.lower()
                        if any(v in _low for v in _VIRT):
                            continue
                        for _a in _addrs:
                            if _a.family == _sk.AF_INET and _a.address and not _a.address.startswith(("127.", "169.254.", "198.18.")):
                                try:
                                    host_nets.append(ipaddress.IPv4Network(f"{_a.address}/24", strict=False))
                                except Exception:
                                    continue
                except Exception:
                    pass
                uniq_nets = []
                _seen_nets = set()
                for _n in host_nets:
                    if _n.num_addresses > 1024:
                        _n = ipaddress.IPv4Network(f"{_n.network_address}/24", strict=False)
                    if str(_n) in _seen_nets:
                        continue
                    _seen_nets.add(str(_n))
                    uniq_nets.append(_n)
                if not uniq_nets:
                    uniq_nets = [ipaddress.IPv4Network(f"{local_ip}/24", strict=False)]
                all_hosts = []
                for _n in uniq_nets:
                    for _h in _n.hosts():
                        all_hosts.append(_h)
                        if len(all_hosts) >= 1200:
                            break
                    if len(all_hosts) >= 1200:
                        break
                def _net_rank(_x):
                    try:
                        if gateway_ip and ipaddress.IPv4Address(gateway_ip) in _x:
                            return 0
                    except Exception:
                        pass
                    if str(_x.network_address).startswith("198.18."):
                        return 9
                    return 5
                uniq_nets.sort(key=_net_rank)
                net = uniq_nets[0]
                total_hosts = len(all_hosts)
            except Exception:
                net = ipaddress.IPv4Network(f"{local_ip}/24", strict=False)
                all_hosts = list(net.hosts())
                total_hosts = len(all_hosts)

            # 【V59 TPL 兑底】跨网段常见设备默认 IP 兑底,避免漏拍摄像头/录像机
            TPL_IPS = [
                "192.168.1.64", "192.168.0.64", "10.0.0.64", "10.0.0.108",
                "192.168.1.108", "192.168.1.1", "192.168.0.1", "10.0.0.1",
                "192.168.1.254", "10.0.0.254", "192.168.0.254", "192.168.1.250",
                "192.168.1.200", "10.0.0.200", "192.168.1.100", "10.0.0.100",
                "192.168.0.100", "192.168.0.110", "192.168.0.120", "192.168.0.130",
                "192.168.1.110", "192.168.1.120", "192.168.1.130", "192.168.1.150",
                "10.0.0.110", "10.0.0.120", "10.0.0.130", "10.0.0.150",
                "192.168.99.1", "10.10.10.1"
            ]
            tpl_set = set(ipaddress.IPv4Address(ip) for ip in TPL_IPS if ip != local_ip)
            if progress_callback:
                await progress_callback(15, f"Ping扫描: 正在轰炸 {total_hosts} 个IP + {len(tpl_set)} TPL...")

            # 清空旧 ARP 表
            try:
                proc_clear = await _async_exec(
                    "arp", "-d", "*",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                await proc_clear.communicate()
            except Exception:
                pass

            # 【关键】并发 Ping 全网段
            semaphore = asyncio.Semaphore(100)

            async def ping_with_semaphore(ip):
                async with semaphore:
                    await icmp_ping_wake(ip)

            ping_tasks = [ping_with_semaphore(ip) for ip in all_hosts]
            # 【V59】追加 TPL 兑底 IP 扫描,不受本子网限制
            for tpl_ip_obj in tpl_set:
                if tpl_ip_obj not in net:
                    ping_tasks.append(ping_with_semaphore(str(tpl_ip_obj)))
            await asyncio.gather(*ping_tasks, return_exceptions=True)

            if progress_callback:
                await progress_callback(20, "等待 ARP 响应 (1.5秒)...")

            # 等待 1.5 秒让内核消化 ARP 回应
            await asyncio.sleep(1.5)

            # 读取 ARP 表
            proc = await _async_exec(
                "arp", "-a",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, _ = await proc.communicate()
            output = stdout.decode('gbk', errors='ignore')

            devices = []
            mac_regex = re.compile(r'(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\s+([0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2})')

            # 【Gemini本机显影】首先注入本机设备到列表开头
            import socket
            my_mac = "未知MAC"

            # 【剥离】遍历所有网卡接口找到本机IP对应的真实MAC
            for iface_name, addrs in psutil.net_if_addrs().items():
                has_my_ip = False
                temp_mac = ""
                for addr in addrs:
                    # 检查是否是本机IP(AF_INET=2)
                    if addr.family == socket.AF_INET and addr.address == local_ip:
                        has_my_ip = True
                    # 检查是否是MAC地址(AF_LINK=-1或17,不同系统不同)
                    elif addr.family == psutil.AF_LINK or str(addr.family) == 'AF_LINK':
                        temp_mac = addr.address.replace('-', ':').lower()

                if has_my_ip and temp_mac:
                    my_mac = temp_mac
                    break

            # 插入本机设备(第一行显示★标识)
            devices.insert(0, {
                "ip": local_ip,
                "mac": my_mac,
                "vendor": "★ 我的电脑",
                "oui_vendor": lookup_oui(my_mac),
                "is_local": True
            })

            for line in output.split('\n'):
                m = mac_regex.search(line)
                if not m:
                    continue
                ip, mac = m.group(1), m.group(2).replace('-', ':').lower()
                if mac.startswith('01:00:5e') or mac == 'ff:ff:ff:ff:ff:ff':
                    continue
                if ip == local_ip:
                    continue  # 本机已在前面插入,跳过ARP表中的重复
                vendor = lookup_oui(mac)
                devices.append({"ip": ip, "mac": mac, "vendor": vendor, "oui_vendor": vendor,
                                "is_gateway": (ip == gateway_ip)})

            # 【Gemini设备别名注入】查表换名
            devices = inject_device_aliases(devices)

            # ========== 安全状态检测:MAC冲突和IP冲突 ==========
            # 构建 MAC->IPs 和 IP->MACs 映射
            mac_to_ips = {}
            ip_to_macs = {}
            for dev in devices:
                mac = dev.get('mac', '').lower()
                ip = dev.get('ip', '')
                if mac and mac != '未知mac':
                    if mac not in mac_to_ips:
                        mac_to_ips[mac] = []
                    mac_to_ips[mac].append(ip)
                if ip:
                    if ip not in ip_to_macs:
                        ip_to_macs[ip] = []
                    ip_to_macs[ip].append(mac)

            # 【v149】本机网卡清单与网关, 用于区分"一台设备多个地址"和"MAC 被冒充"
            _li_sec = None
            try:
                _li_sec = _local_machine_info()
            except Exception:
                _li_sec = None
            _local_macs = set((_li_sec or {}).get("macs") or [])
            _local_ips = set((_li_sec or {}).get("ips") or [])
            _gw_ip = ""
            _gw_mac = ""
            for _d in devices:
                if _d.get("is_gateway") and _d.get("mac"):
                    _gw_ip, _gw_mac = _d.get("ip", ""), _d.get("mac", "").lower()
                    break

            # 为每个设备注入安全状态
            for dev in devices:
                mac = dev.get('mac', '').lower()
                ip = dev.get('ip', '')
                security_status = 'ok'
                conflict_info = ''

                # 【证据注入】改为对象格式,包含冲突详情
                # 检测:一MAC多IP
                if mac in mac_to_ips and len(mac_to_ips[mac]) > 1:
                    _all_ips = mac_to_ips[mac]
                    other_ips = [oip for oip in _all_ips if oip != ip]
                    if mac in _local_macs and all(_x in _local_ips for _x in _all_ips):
                        # 本机多地址(真网卡+虚拟网卡/别名地址): 正常情况, 不算劫持
                        dev['security_status'] = {
                            'level': 'info',
                            'type': 'LOCAL_MULTI_IP',
                            'evidence': f'本机网卡 {mac} 对应多个本机地址: {", ".join(_all_ips)}',
                            'conflict_with': other_ips
                        }
                    elif mac in _local_macs:
                        # 本机 MAC 上出现了不属于本机的 IP: 更像有设备在冒充本机 MAC
                        dev['security_status'] = {
                            'level': 'danger',
                            'type': 'MAC_SPOOFING',
                            'evidence': f'本机 MAC {mac} 被其他 IP 使用: {", ".join(_all_ips)}(可能有设备在冒充本机 MAC)',
                            'conflict_with': other_ips
                        }
                    elif _gw_mac and mac == _gw_mac:
                        # 网关 MAC 下挂多个 IP: 可能是网关多地址, 也可能是伪造
                        dev['security_status'] = {
                            'level': 'warning',
                            'type': 'GATEWAY_MULTI_IP',
                            'evidence': f'网关 MAC {mac} 对应多个 IP: {", ".join(_all_ips)}(建议核对路由器后台)',
                            'conflict_with': other_ips
                        }
                    else:
                        # 无法只凭 ARP 表区分"一台设备多个地址"与"ARP 劫持"
                        dev['security_status'] = {
                            'level': 'warning',
                            'type': 'MAC_MULTI_IP',
                            'evidence': f'MAC {mac} 同时映射到 IP: {", ".join(_all_ips)}(可能是该设备有多个地址, 也可能是 ARP 劫持; 可核对路由器 DHCP 分配表或设备指纹)',
                            'conflict_with': other_ips
                        }

                # 检测:一IP多MAC(IP冲突)
                if ip in ip_to_macs and len(ip_to_macs[ip]) > 1:
                    other_macs = [omac for omac in ip_to_macs[ip] if omac != mac and omac]
                    dev['security_status'] = {
                        'level': 'danger',
                        'type': 'IP_CONFLICT',
                        'evidence': f'IP {ip} 正被多个真实网卡抢占: {", ".join(ip_to_macs[ip])}',
                        'conflict_with': other_macs
                    }

            devices = _merge_l2_devices(devices)
            try:
                devices = annotate_devices(devices, gateway_ip=gateway_ip or _default_gateway_ip_cached())
            except Exception as _e:
                print(f"[ONT分类] 全量雷达失败: {_e}")
            return devices

        # ========== 第三步:双栈并行路由追踪 + L2设备扫描 ==========
        topology = []

        if progress_callback:
            await progress_callback(25, "双栈并行路由追踪 + 设备扫描...")

        # 并行:设备扫描 | v4路由追踪 | v6路由追踪
        import psutil
        net_start = psutil.net_io_counters()
        scan_task = asyncio.create_task(scan_devices_with_ping())

        custom_trace = (targets or {}).get("custom_trace", "").strip()
        dual_target = custom_trace if custom_trace else ("www.bilibili.com" if has_ipv6 else "114.114.114.114")

        target_v4, target_v6 = resolve_dual_stack(dual_target)
        trace_tasks = []
        if target_v4 and websocket:
            trace_tasks.append(asyncio.create_task(run_tracert_stack(websocket, target_v4, "v4")))
        elif websocket:
            trace_tasks.append(asyncio.create_task(run_tracert_stack(websocket, dual_target, "v4")))
        if target_v6 and websocket:
            trace_tasks.append(asyncio.create_task(run_tracert_stack(websocket, target_v6, "v6")))

        # 等待设备和追踪全部完成
        devices = await scan_task
        all_trace_results = []
        if trace_tasks:
            # 【V60 第一期】30秒硬超时保险, 防止 v6 极端丢包下 tracert 无限挂起
            try:
                all_trace_results = await asyncio.wait_for(
                    asyncio.gather(*trace_tasks, return_exceptions=True),
                    timeout=30.0
                )
            except asyncio.TimeoutError:
                print("[V60] tracert 30s 硬超时, 强制收齐已有结果")
                for task in trace_tasks:
                    if not task.done():
                        task.cancel()
                all_trace_results = [t.result() if t.done() and not t.cancelled() and t.exception() is None else [] for t in trace_tasks]
            # 合并双栈追踪结果填充 topology
            for result in all_trace_results:
                if isinstance(result, list):
                    for h in result:
                        topology.append({"hop": h["hop"], "ip": h["ip"], "stack": h.get("stack", "v4")})

        start_time_after = time.time() - start_time

        # 【v9 IPv6邻居发现】Windows netsh 采集链路层IPv6邻居
        ipv6_neighbors = {}
        try:
            proc_v6 = await _async_exec(
                'netsh', 'interface', 'ipv6', 'show', 'neighbors',
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, _ = await proc_v6.communicate()
            for line in stdout.decode('gbk', errors='ignore').split('\n'):
                parts = line.strip().split()
                if len(parts) >= 4 and ':' in parts[0] and parts[2] not in ('无法访问', 'inaccessible'):
                    mac_addr = _norm_mac(parts[3])
                    if not mac_addr:
                        continue
                    ipv6_neighbors.setdefault(mac_addr, []).append(parts[0])
        except Exception:
            pass

        # 挂载IPv6到匹配MAC的设备; 无匹配的全局地址生成"仅 v6"行 (与看门狗口径一致)
        matched_macs = set()
        for dev in devices:
            dev_mac = _norm_mac(dev.get('mac', ''))
            if dev_mac and dev_mac in ipv6_neighbors:
                g = _v6_global_only(ipv6_neighbors[dev_mac])
                if g:
                    dev['ipv6'] = g
                matched_macs.add(dev_mac)
        for mac_addr, addrs in ipv6_neighbors.items():
            if mac_addr in matched_macs:
                continue
            g = _v6_global_only(addrs)
            if not g:
                continue
            if not any(d.get('ip') == g[0] for d in devices):
                devices.append({"ip": g[0], "mac": mac_addr, "name": _get_device_name(g[0], mac_addr),
                                "ipv6": g, "ipv6_only": True})
        net_end = psutil.net_io_counters()

        elapsed_total = time.time() - start_time

        # 【底噪计算】计算扫描期间的平均包速率
        packets_sent_diff = net_end.packets_sent - net_start.packets_sent
        packets_recv_diff = net_end.packets_recv - net_start.packets_recv
        bytes_recv_diff = net_end.bytes_recv - net_start.bytes_recv

        total_packets = packets_sent_diff + packets_recv_diff
        pps = int(total_packets / elapsed_total) if elapsed_total > 0 else 0
        avg_packet_size = int(bytes_recv_diff / packets_recv_diff) if packets_recv_diff > 0 else 0

        # 【风暴判定】pps > 3000 且平均包长 < 200 = 广播风暴特征
        is_storm = pps > 3000 and avg_packet_size < 200
        noise_status = "danger" if is_storm else "ok"
        noise_msg = "⚠️ 二层广播风暴警报!" if is_storm else "收发速率正常"

        if progress_callback:
            await progress_callback(100, f"完成:拓扑{len(topology)}跳+设备{len(devices)}个")

        # 【v150】DHCP/DNS 体检(独立检查, 失败静默); 影响使用的项目计入健康分
        _dhcp_dns = {"dhcp": {"level": "none", "msg": "体检未完成"}, "dns": {"level": "none", "msg": "体检未完成"}, "evidence": {}}
        try:
            _dhcp_dns = await asyncio.to_thread(_check_dhcp_dns)
        except Exception as _e:
            print(f"[DHCP/DNS体检] 失败: {_e}")
        _dd_issues = 0
        for _x in (_dhcp_dns.get("dhcp") or {}, _dhcp_dns.get("dns") or {}):
            if _x.get("level") in ("orange", "red"):
                _dd_issues += 1

        # 【安全审计】提取有冲突的设备
        security_alerts = [d for d in devices if d.get("security_status") and d.get("security_status").get("level") == "danger"]
        issues_count = len(security_alerts) + (1 if noise_status == "danger" else 0) + _dd_issues
        health_score = max(0, 100 - issues_count * 15)

        # 【分层结构】RAW_DATA 物理逻辑分层
        geek_data = {
            "Audit_Summary": {
                "health_score": health_score,
                "issues_found": issues_count,
                "hop_count": len(topology),
                "device_count": _count_devices(devices),
                "elapsed_time": round(elapsed_total, 2)
            },
            "L2_Environmental": {
                "pps": pps,
                "avg_packet_size": avg_packet_size,
                "status": noise_status,
                "msg": noise_msg
            },
            "L2_Devices": devices,
            "L3_Topology": topology,
            "Security_Alerts": security_alerts,
            "DhcpDns": _dhcp_dns,
            "Network_Context": {
                "interface": local_ip,
                "netmask": netmask,
                "gateway": gateway_ip,
                "target": target,
                "interface_info": interface_info
            }
        }

        # 【20260915】记录最近一次全量雷达结果摘要, 供"上次诊断 N 台"徽章读取
        # 【v150b】附上体检摘要, 供页面刷新后恢复顶部自检条
        _scan_checks = {
            "dhcp": _dhcp_dns.get("dhcp") or {},
            "dns": _dhcp_dns.get("dns") or {},
            "ip_conflict": any((d.get("security_status") or {}).get("type") == "IP_CONFLICT" for d in devices),
            "mac_warn": any(((d.get("security_status") or {}).get("level") == "warning") and ((d.get("security_status") or {}).get("type") in ("MAC_MULTI_IP", "GATEWAY_MULTI_IP")) for d in devices),
            "mac_spoof": any((d.get("security_status") or {}).get("type") == "MAC_SPOOFING" for d in devices),
            "storm": noise_status == "danger",
        }
        _write_last_scan(devices, checks=_scan_checks)

        # 【监控IP池注册】将所有发现的IP加入监控池
        diag_state["active_matrix_ips"].clear()  # 先清空旧池

        # 【V60 IP池严格首尾】只入 Hop 1 (本地主网关), 拦截 Hop 2+ 骨干网节点
        for node in topology:
            if node.get("ip") and node["ip"] not in ["*", "超时"]:
                if node.get("hop", 99) == 1:  # 只入 Hop 1
                    diag_state["active_matrix_ips"].add(node["ip"])

        # 【V59 L2 限额】L2 设备入池最多 20 个,避免 Pool 膨胀
        # 【20260915】仅 v6 设备不进 ICMP 监控池 (池为 v4 延迟矩阵设计)
        l2_count = 0
        for dev in devices:
            if dev.get("ipv6_only"):
                continue
            if dev.get("ip") and not dev["ip"].startswith("未知"):
                if l2_count < 20:
                    diag_state["active_matrix_ips"].add(dev["ip"])
                    l2_count += 1

        # 注册三大核心链路IP(网关、国内、国际)
        # 【真实网关修正】调用修正函数穿透虚拟网关(198.18.x.x)
        real_gateway = get_physical_gateway(gateway_ip)
        if gateway_ip and gateway_ip.startswith("198.18."):
            print(f"[虚拟网关穿透] {gateway_ip} → {real_gateway}")

        diag_state["matrix_gateway"] = real_gateway
        diag_state["active_matrix_ips"].add(real_gateway)
        diag_state["active_matrix_ips"].add("223.5.5.5")  # 国内DNS
        diag_state["active_matrix_ips"].add("8.8.8.8")   # 国际DNS

        # 【三柱目标更新】如果用户已设置targets,使用自定义IP
        targets = diag_state.get("matrix_targets", {})
        if targets.get("local"):
            diag_state["active_matrix_ips"].add(targets["local"])
        if targets.get("domestic"):
            diag_state["active_matrix_ips"].add(targets["domestic"])
        if targets.get("overseas"):
            diag_state["active_matrix_ips"].add(targets["overseas"])
        elif targets.get("proxy"):
            diag_state["active_matrix_ips"].add(targets["proxy"])

        # 【广播】通知前端IP池已更新
        geek_data["matrix_pool_size"] = len(diag_state["active_matrix_ips"])

        # 【Gemini网卡归属标注】在detail中显示网卡信息
        interface_label = f"[网卡: {local_ip}" if interface_info.get('source') == '自动探测' else f"[手动锁定: {interface_ip}"

        # 【V58 解除 IP 监控依赖】诊断完成后,主动推送 l2_devices 给前端
        # 【V65d 任务 D】diff 标记 online/offline/is_back + 推 offline 设备
        if websocket:
            try:
                # 【20260926】合并可靠扫描(ARP+NDP+本机)结果, 保证网关等设备在列(供自动命名)
                try:
                    _extra = await asyncio.to_thread(_scan_lan_devices)
                    _have = {}
                    for _d in devices:
                        if _d.get("ip"):
                            _have.setdefault(_d["ip"], _d)
                    for _d in _extra:
                        _ipx = _d.get("ip")
                        if not _ipx:
                            continue
                        _exist = _have.get(_ipx)
                        if _exist is None:
                            devices.append(_d)
                            _have[_ipx] = _d
                        else:
                            # 【v149】同 IP 已有行: 缺 MAC 时补全(如本机行"未知MAC"→真 MAC), 并保留附加地址
                            _em = _exist.get("mac", "")
                            _nm = _d.get("mac", "")
                            if _nm and _norm_mac(_nm) and not _norm_mac(_em):
                                _exist["mac"] = _nm
                            for _x in (_d.get("extra_ips") or []):
                                _ex = _exist.setdefault("extra_ips", [])
                                if _x not in _ex:
                                    _ex.append(_x)
                            if _d.get("is_local"):
                                _exist["is_local"] = True
                    devices = _consolidate_local_devices(devices)
                except Exception as _e:
                    print(f"[设备合并] 失败: {_e}")
                try:
                    apply_topo_aliases(devices, topology)
                    diag_state["last_topo"] = topology  # 【20260926】供看门狗循环补自动命名
                except Exception as _e:
                    print(f"[自动命名] 失败: {_e}")
                inject_device_aliases(devices)
                # 【v150】IP-MAC 历史监测(与看门狗共用同一份历史)
                try:
                    _mac_changes = _update_mac_history(devices)
                    _evs = []
                    for _mc in _mac_changes:
                        _tag = "网关" if _mc.get("is_gateway") else "设备"
                        _msg = f"[{_tag}MAC变化] IP {_mc['ip']} 的 MAC 从 {_mc['old']} 变为 {_mc['new']}"
                        print(_msg)
                        _ev = {"type": "mac_change", "ip": _mc["ip"], "mac": _mc["new"], "name": "",
                               "known": True, "old_mac": _mc["old"], "is_gateway": _mc.get("is_gateway"),
                               "ts": _mc.get("ts", time.time()), "msg": _msg}
                        record_lan_event(_ev)
                        _evs.append(_ev)
                    if _evs:
                        await websocket.send_json({"type": "l2_event", "events": _evs})
                except Exception as _e:
                    print(f"[MAC历史] 失败: {_e}")
                mark_known(devices)
                _ont_gw = gateway_ip or _default_gateway_ip_cached()
                _ont_maybe_probe_gateway(devices, _ont_gw)
                try:
                    devices = annotate_devices(devices, gateway_ip=_ont_gw)
                except Exception as _e:
                    print(f"[ONT分类] 推送前失败: {_e}")
                geek_data["L2_Devices"] = devices
                _ont_st = load_settings()
                online_devs, offline_devs = _l2_diff_against_snapshot(devices)
                try:
                    _can_ont = bool(ws_trusted(websocket))
                except Exception:
                    _can_ont = False
                geek_data["ont_enabled"] = bool(_ont_st.get("enabled", True))
                geek_data["can_ont"] = _can_ont
                await websocket.send_json({"type": "l2_devices", "devices": online_devs,
                                           "offline_devices": offline_devs,
                                           "scan_interval": diag_state.get("l2_scan_interval", 30),
                                           "ont_enabled": bool(_ont_st.get("enabled", True)),
                                           "can_ont": _can_ont})
            except Exception as e:
                print(f"[V58 l2_devices push] error: {e}")

        # 【v150b】体检/风暴结果影响总分: 红或风暴=error, 橙=warning(安全事件由 arp 引擎单独计分, 不在这里重复扣)
        _fr_status = "ok"
        _dd_levels2 = [(_dhcp_dns.get("dhcp") or {}).get("level"), (_dhcp_dns.get("dns") or {}).get("level")]
        # 【v150c】安全事件(IP冲突/劫持)已由 arp 引擎单独计分, 这里不重复扣分
        if "red" in _dd_levels2 or noise_status == "danger":
            _fr_status = "error"
        elif "orange" in _dd_levels2:
            _fr_status = "warning"
        result = {
            "status": _fr_status,
            "msg": f"追踪完成({elapsed_total:.1f}s) | 监控池{len(diag_state['active_matrix_ips'])}IP",
            "detail": f"路由{len(topology)}跳 + 设备{len(devices)}个 {interface_label}]",
            "raw_data": geek_data,
            "fix_guide": "网络拓扑已绘制完成。点击'高频持续'启动持续延迟监控",
            "principle": "ICMP Ping暴力洗地唤醒全网段设备,Tracert连续超时3次熔断终止。"
        }

        return result

    except Exception as e:
        import traceback
        return {
            "status": "error",
            "msg": str(e),
            "raw_data": {"error": str(e), "traceback": traceback.format_exc()},
            "principle": "追踪异常。"
        }



# ============ 全域活体心跳引擎 ============
# 【物理控制阀】最多并发10个探测,防止Windows进程创建瓶颈
matrix_semaphore = asyncio.Semaphore(20)   # 【20260920】10→20: ICMP/TCP race 每目标占 2 槽, 20 才够原并发面

# ============ 智能探针分流 ============

def is_public_dns(ip: str) -> bool:
    """判断是否为已知公共DNS服务器"""
    return ip in ["223.5.5.5", "8.8.8.8", "114.114.114.114", "240c::6666", "240c::6644"]


def _is_lan_ip(ip: str) -> bool:
    """【V59】判断是否为私有网段 (内网),用于选择 ICMP/TCP 探测策略"""
    if not ip:
        return False
    # IPv6 链路本地 + 环回
    if ip.startswith('fe80:') or ip.startswith('fd') or ip == '::1' or ip == '127.0.0.1':
        return True
    # IPv4 RFC1918 私有网段
    if ip.startswith('192.168.') or ip.startswith('10.'):
        return True
    if ip.startswith('172.'):
        try:
            second = int(ip.split('.')[1])
            if 16 <= second <= 31:
                return True
        except (ValueError, IndexError):
            pass
    return False


# ============ STUN NAT类型检测引擎 (V71) ============
# RFC 3489 经典测试: 判断本地NAT映射与过滤行为,评估P2P游戏联机能力
STUN_SERVERS = [
    ("stun.miwifi.com", 3478),      # 小米,国内可达
    ("stun.qq.com", 3478),          # 腾讯
    ("stun.chat.bilibili.com", 3478), # B站
    ("stun.l.google.com", 19302),   # Google备用
]

def _stun_build_binding_request(change_ip: bool = False, change_port: bool = False):
    """构造STUN Binding Request (RFC 3489)
    返回: (packet_bytes, transaction_id)
    """
    import os
    msg_type = 0x0001  # Binding Request
    attrs = b""
    if change_ip or change_port:
        # CHANGE-REQUEST 属性: 要求服务器改源IP/端口回包
        flags = 0
        if change_ip:
            flags |= 0x04
        if change_port:
            flags |= 0x02
        attrs = struct.pack("!HHI", 0x0003, 4, flags)
    msg_len = len(attrs)
    # RFC 5389: transaction ID = 96bit = 12字节(不是16!16会导致服务器只回前12字节,tid校验失败)
    tid = os.urandom(12)
    packet = struct.pack("!HHI", msg_type, msg_len, 0x2112A442) + tid + attrs
    return packet, tid

def _stun_parse_mapped_address(data: bytes, tid: bytes):
    """解析STUN响应中的XOR-MAPPED-ADDRESS / MAPPED-ADDRESS
    返回: (ip, port) 或 None
    """
    if len(data) < 20:
        return None
    # 校验transaction id
    if data[8:20] != tid:
        return None
    pos = 20
    magic = struct.unpack("!I", data[4:8])[0]
    while pos + 4 <= len(data):
        atype, alen = struct.unpack("!HH", data[pos:pos+4])
        pos += 4
        if pos + alen > len(data):
            break
        # MAPPED-ADDRESS (0x0001) 或 XOR-MAPPED-ADDRESS (0x0020)
        if atype in (0x0001, 0x0020) and alen >= 8:
            family = data[pos+1]
            port = struct.unpack("!H", data[pos+2:pos+4])[0]
            if atype == 0x0020:  # XOR需要异或
                port ^= (magic >> 16)
                ip_int = struct.unpack("!I", data[pos+4:pos+8])[0] ^ magic
                ip = ".".join(str((ip_int >> (8*i)) & 0xFF) for i in (3,2,1,0))
            else:
                ip = ".".join(str(b) for b in data[pos+4:pos+8])
            return (ip, port)
        pos += alen + (4 - alen % 4) % 4  # 4字节对齐
    return None

async def _stun_query(server, port, timeout=2.0, change_ip=False, change_port=False):
    """发一次STUN查询,返回 (mapped(ip,port), rtt_ms) 或 (None, None)"""
    loop = asyncio.get_event_loop()
    packet, tid = _stun_build_binding_request(change_ip, change_port)
    try:
        # 解析服务器域名
        infos = await asyncio.wait_for(
            loop.getaddrinfo(server, port, family=__import__('socket').AF_INET, type=__import__('socket').SOCK_DGRAM),
            timeout=3.0
        )
        if not infos:
            return (None, None)
        server_addr = infos[0][4]
    except Exception:
        return (None, None)

    sock = __import__('socket').socket(__import__('socket').AF_INET, __import__('socket').SOCK_DGRAM)
    sock.setblocking(False)
    try:
        t0 = time.time()
        await loop.sock_sendto(sock, packet, server_addr)
        data, _ = await asyncio.wait_for(loop.sock_recvfrom(sock, 2048), timeout=timeout)
        rtt = (time.time() - t0) * 1000
        mapped = _stun_parse_mapped_address(data, tid)
        return (mapped, rtt)
    except Exception:
        return (None, None)
    finally:
        sock.close()

async def _stun_query_sock(sock, server, port, timeout=2.0, change_ip=False, change_port=False):
    """【V80e 红队修正】在指定socket上发STUN查询,保持同一本机源端口
    跨源端口比较外部映射端口不成立(受限锥型也会逐源端口换端口),必须同socket
    【v148 20261008 修正2】返回值增加回包来源src和查询目标server_addr,供改址回包测试鉴别
    """
    loop = asyncio.get_event_loop()
    packet, tid = _stun_build_binding_request(change_ip, change_port)
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(server, port, family=socket.AF_INET, type=socket.SOCK_DGRAM),
            timeout=3.0
        )
        if not infos:
            return (None, None, None, None)
        server_addr = infos[0][4]
    except Exception:
        return (None, None, None, None)
    try:
        t0 = time.time()
        await loop.sock_sendto(sock, packet, server_addr)
        deadline = time.time() + timeout
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                return (None, None, None, None)
            data, src = await asyncio.wait_for(loop.sock_recvfrom(sock, 2048), timeout=remain)
            mapped = _stun_parse_mapped_address(data, tid)
            if mapped:
                return (mapped, (time.time() - t0) * 1000, src, server_addr)
            # 【V80f 红队修正】事务ID不匹配的迟到包丢弃后继续等, 避免被下一次查询误当成自身应答
    except Exception:
        return (None, None, None, None)


def _ip_is_upstream_private(ip: str) -> bool:
    """【v149】判断 IP 是否属于上游私网(运营商大内网候选)
    只认 RFC1918(10/8, 172.16/12, 192.168/16)、运营商 CGNAT(100.64/10) 与链路本地(169.254/16);
    不认 198.18/15(代理 fake-IP 测试段)与 240/4 等边角段, 避免把本机代理路径当成运营商内网
    (Python 3.12 的 is_private 不含 100.64/10, 这里显式枚举, 不依赖版本行为)
    """
    try:
        import ipaddress
        a = ipaddress.ip_address(ip)
        if a.version != 4:
            return False
        for _net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16"):
            if a in ipaddress.ip_network(_net):
                return True
        return False
    except Exception:
        return False


def _detect_cgnat():
    """【v149】轻量路由追踪识别运营商大内网:
    本机网关(第 1 跳)之后、第一个公网地址之前出现私网地址 → 运营商级 NAT(大内网)
    返回 {"cgnat": True/False/None, "hop": 跳数, "gateway": "地址", "hops": {跳数: 地址}}
    """
    import subprocess
    import re as _re
    result = {"cgnat": None, "hop": None, "gateway": None, "hops": {}}
    try:
        r = _run(["tracert", "-d", "-h", "4", "-w", "700", "223.5.5.5"],
                           capture_output=True, timeout=9, shell=False)
        txt = (r.stdout or b"").decode("gbk", errors="ignore")
    except Exception:
        return result
    hops = {}
    for line in txt.splitlines():
        m = _re.match(r"\s*(\d+)\s+(.*)$", line)
        if not m:
            continue
        num = int(m.group(1))
        mm = _re.search(r"(\d+\.\d+\.\d+\.\d+)", m.group(2))
        if mm:
            hops[num] = mm.group(1)
    result["hops"] = hops
    for num in sorted(hops):
        if num <= 1:
            continue
        ip = hops[num]
        if _ip_is_upstream_private(ip):
            result["cgnat"] = True
            result["hop"] = num
            result["gateway"] = ip
            return result
        result["cgnat"] = False
        return result
    return result


async def detect_nat_type():
    """【V71】STUN NAT类型检测主流程
    返回: {"type": 类型名, "type_en": 英文, "mapped_ip": 公网IP, "mapped_port": 端口,
           "is_public": 是否公网, "symmetric": 是否对称, "gaming": 游戏评级, "detail": 说明}
    """
    import socket as _s
    # 获取本地IP(判断是否公网)
    local_ip = ""
    try:
        ts = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
        ts.connect(("223.5.5.5", 53))
        local_ip = ts.getsockname()[0]
        ts.close()
    except Exception:
        pass

    # 【V80e 红队修正】全部测试复用同一个UDP socket = 同一本机源端口;
    # 旧版每次 _stun_query 新建 socket,跨源端口比较映射端口会把受限锥型误判成对称型
    sock = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        sock.bind(("0.0.0.0", 0))  # 【V80f 红队修正】先绑定才能取到真实本机源端口, 否则 getsockname 恒为 0
        local_port = sock.getsockname()[1]
    except Exception:
        local_port = 0
    evidence = {"local_port": local_port, "same_socket": True, "server1": None, "mapped1": None,
                "server2": None, "mapped2": None, "symmetric": False, "server2_failed": False,
                "full_cone_tested": False, "full_cone_reply": False, "full_cone_note": "",
                "full_cone_server": None, "full_cone_reply_src": None}

    # 【v149】并行启动运营商大内网探测(与 STUN 测试同时进行; 正常几秒内返回, 超时则跳过该结果)
    try:
        _cg_task = asyncio.create_task(asyncio.to_thread(_detect_cgnat))
    except Exception:
        _cg_task = None

    try:
        # Test I: 向主服务器查询,拿公网映射地址
        mapped1 = None
        server_used = None
        for srv, prt in STUN_SERVERS:
            m, _rtt, _src, _addr = await _stun_query_sock(sock, srv, prt)
            if m:
                mapped1 = m
                server_used = srv
                break

        if not mapped1:
            _cg0 = {"cgnat": None, "hop": None, "gateway": None}
            if _cg_task is not None:
                try:
                    _cg0 = await asyncio.wait_for(_cg_task, timeout=6.5)
                except Exception:
                    pass
            return {"type": "检测失败", "type_en": "blocked", "mapped_ip": None, "mapped_port": None,
                    "is_public": False, "symmetric": False, "gaming": "unknown",
                    "detail": "所有STUN服务器无响应,可能UDP 3478被封或网络受限", "evidence": evidence,
                    "cgnat": _cg0.get("cgnat"), "cgnat_hop": _cg0.get("hop"), "cgnat_gateway": _cg0.get("gateway")}

        evidence["server1"] = server_used
        evidence["mapped1"] = f"{mapped1[0]}:{mapped1[1]}"

        # 判断是否公网(本地IP == 映射IP)
        is_public = (local_ip and local_ip == mapped1[0])

        # Symmetric检测: 同一socket(同源端口)再打另一台STUN,外部端口变化才是对称型
        symmetric = False
        mapped2 = None
        server2_used = None
        for srv, prt in STUN_SERVERS:
            if srv == server_used:
                continue
            m, _rtt2, _src2, _addr2 = await _stun_query_sock(sock, srv, prt)
            if m:
                mapped2 = m
                server2_used = srv
                break
        if mapped2:
            symmetric = (mapped2[1] != mapped1[1])
        else:
            evidence["server2_failed"] = True
        evidence["server2"] = server2_used
        evidence["mapped2"] = f"{mapped2[0]}:{mapped2[1]}" if mapped2 else None
        evidence["symmetric"] = symmetric

        # Full Cone检测【v148 20261008 修正2】改址回包必须来自"改过的地址"才算证据;
        # 多数服务器忽略改址请求、从原地址正常回包,那种回包在任何NAT下都会到达,不能当全锥证据
        full_cone = False
        if not symmetric and not is_public and mapped2:
            evidence["full_cone_tested"] = True
            ignored = []
            for srv, prt in STUN_SERVERS:
                m_full, _rtt3, src, srv_addr = await _stun_query_sock(sock, srv, prt, timeout=1.5, change_ip=True, change_port=True)
                if m_full is None:
                    continue
                if src and srv_addr and (src[0], src[1]) != (srv_addr[0], srv_addr[1]):
                    full_cone = True
                    evidence["full_cone_server"] = srv
                    evidence["full_cone_reply_src"] = "%s:%d" % (src[0], src[1])
                    evidence["full_cone_note"] = "收到来自改址的回包,确认为全锥型"
                    break
                ignored.append(srv)
            evidence["full_cone_reply"] = full_cone
            if ignored:
                evidence["full_cone_ignored"] = ignored
            if not full_cone:
                evidence["full_cone_note"] = "没有服务器从改过的地址回包:无法确认全锥(服务器可能忽略这旧协议,回包也可能被NAT过滤或本机防火墙拦下)"
    finally:
        sock.close()

    # 分类
    if is_public:
        nat_type, type_en, gaming = "公网IP", "open_internet", "excellent"
        detail = "本机直接持有公网IP,无NAT,P2P联机最佳"
    elif symmetric:
        nat_type, type_en, gaming = "对称型NAT", "symmetric", "poor"
        detail = "每个目标分配不同映射端口,STUN打洞基本失效,P2P游戏当不了房主/匹配慢/易掉线"
    elif full_cone:
        nat_type, type_en, gaming = "全锥型NAT", "full_cone", "good"
        detail = "外部主机知道映射端口即可连入,P2P联机顺畅,可当房主"
    else:
        nat_type, type_en, gaming = "锥型NAT（未细分）", "cone_unknown", "fair"
        detail = "同一源端口的对外映射稳定,属于锥型类(不是对称型);全锥和受限的进一步区分需要STUN服务器支持改址回包并且本机防火墙放行,本机测不出来;能不能当房主以实际联机为准"

    # 【v149】收取大内网探测结果
    _cg = {"cgnat": None, "hop": None, "gateway": None}
    if _cg_task is not None:
        try:
            _cg = await asyncio.wait_for(_cg_task, timeout=6.5)
        except Exception:
            pass
    evidence["cgnat"] = _cg.get("cgnat")
    evidence["cgnat_hop"] = _cg.get("hop")

    return {"type": nat_type, "type_en": type_en, "mapped_ip": mapped1[0], "mapped_port": mapped1[1],
            "is_public": is_public, "symmetric": symmetric, "gaming": gaming, "detail": detail,
            "local_ip": local_ip, "stun_server": server_used, "evidence": evidence,
            "cgnat": _cg.get("cgnat"), "cgnat_hop": _cg.get("hop"), "cgnat_gateway": _cg.get("gateway")}

@net_diag_app.get("/detect_nat")
async def api_detect_nat():
    """HTTP端点: NAT类型检测"""
    try:
        result = await detect_nat_type()
        return JSONResponse(result)
    except Exception as e:
        return JSONResponse({"type": "检测异常", "type_en": "error", "error": str(e),
                             "gaming": "unknown", "detail": f"检测过程异常: {e}"}, status_code=500)


# ============ 系统代理状态读取与切换 (V73) ============
# 原理: 系统代理开关存在 HKCU\...\Internet Settings\ProxyEnable (REG_DWORD)
#       TUN 模式由代理客户端虚拟网卡承载,注册表管不到,只能检测并提示跳转客户端
SYSPROXY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
TUN_KEYWORDS = ("meta", "mihomo", "clash", "verge", "tun", "sing-box", "singbox",
                "v2ray", "nettunnel", "tap-windows")
TUN_EXCLUDE = ("teredo", "isatap", "6to4", "pseudo-interface", "wan miniport", "loopback")


def _read_sysproxy():
    """读取系统代理注册表状态, 返回 (enabled, server, autoconfig)"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SYSPROXY_KEY) as k:
            enabled, _ = winreg.QueryValueEx(k, "ProxyEnable")
            try:
                server, _ = winreg.QueryValueEx(k, "ProxyServer")
            except OSError:
                server = ""
            try:
                auto, _ = winreg.QueryValueEx(k, "AutoConfigURL")
            except OSError:
                auto = ""
        return bool(enabled), server or "", auto or ""
    except Exception:
        return False, "", ""


def _detect_tun_adapters():
    """检测活跃 TUN/TAP 虚拟网卡(代理客户端), 返回名字列表
    【v148 20261008】排除 Windows 自带隧道与伪接口: Teredo Tunneling Pseudo-Interface
    的名字里有 "Tunneling", 会被 "tun" 关键词误匹配; isatap/6to4/回环同理
    """
    try:
        import psutil
        stats = psutil.net_if_stats()
        found = []
        for name, st in stats.items():
            if not (st and st.isup):
                continue
            low = name.lower()
            if any(x in low for x in TUN_EXCLUDE):
                continue
            if any(kw in low for kw in TUN_KEYWORDS):
                found.append(name)
        return found
    except Exception:
        return []


def _detect_proxy_processes():
    """检测常见代理客户端进程, 返回 [{name, pid}]"""
    try:
        import psutil
        procs = []
        for p in psutil.process_iter(["name"]):
            try:
                nm = (p.info.get("name") or "").lower()
            except Exception:
                continue
            if any(kw in nm for kw in ("clash", "mihomo", "verge", "v2ray", "sing-box", "singbox", "xray", "nekoray", "nekobox", "surge")):
                procs.append({"name": p.info.get("name"), "pid": p.pid})
        return procs[:5]
    except Exception:
        return []


@net_diag_app.get("/proxy_status")
async def api_proxy_status():
    """读取系统代理与TUN状态(只读)"""
    enabled, server, auto = _read_sysproxy()
    tun_list = _detect_tun_adapters()
    procs = _detect_proxy_processes()
    local_ips = []
    try:
        import psutil
        for name, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family.name == "AF_INET" and not a.address.startswith("127."):
                    local_ips.append(a.address)
    except Exception:
        pass
    return JSONResponse({
        "proxy_enabled": enabled,
        "proxy_server": server,
        "auto_config_url": auto,
        "tun_adapters": tun_list,
        "tun_present": len(tun_list) > 0,
        "proxy_processes": procs,
        "local_ips": local_ips,
        "platform": "windows"
    })


@net_diag_app.post("/proxy_toggle")
async def api_proxy_toggle(request: Request):
    denied = deny_non_admin(request)
    if denied:
        return denied
    """切换系统代理开关(写入注册表 + WinINet刷新), 返回新状态
    注意: TUN模式网卡无法由注册表控制, 前端需另行引导
    """
    try:
        body = await request.json()
        target = bool(body.get("enable"))
        server_val = (body.get("server") or "").strip()[:128]
        if any(ord(_ch) < 32 for _ch in server_val):
            server_val = ""
    except Exception:
        target = None
        server_val = ""
    if target is None:
        return JSONResponse({"ok": False, "error": "缺少 enable 参数"}, status_code=400)
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SYSPROXY_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1 if target else 0)
            # 【v151】开启时允许同时写入代理服务器地址(数值列填写)
            if target and server_val:
                try:
                    winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, server_val)
                except Exception:
                    pass
        try:
            import ctypes
            INTERNET_OPTION_SETTINGS_CHANGED = 39
            INTERNET_OPTION_REFRESH = 37
            h = ctypes.windll.Wininet.InternetSetOptionW
            h(None, INTERNET_OPTION_SETTINGS_CHANGED, None, 0)
            h(None, INTERNET_OPTION_REFRESH, None, 0)
        except Exception:
            pass
        enabled, server, _ = _read_sysproxy()
        return JSONResponse({"ok": True, "proxy_enabled": enabled, "proxy_server": server})
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


async def _static_ip_check(ip: str) -> dict:
    """【v154】静态 IP 可用性检查: 格式 / 同网段 / 网段与广播地址 / 网关与本机 / ARP / ping。返回 {ok, reason}

    【v154b 审查修复】
    - ARP 匹配从"整段输出找子串"改成"按行取第 1 个字段精确相等", 避免 192.168.1.10 误中 192.168.1.100。
    - 显式拒绝网段地址与广播地址。
    - 网段判断自身出错时不再静默跳过, 改为明确拒绝并给出原因。
    """
    def _okip(x):
        try:
            p = x.split(".")
            return len(p) == 4 and all(q.isdigit() and 0 <= int(q) <= 255 for q in p)
        except Exception:
            return False
    if not _okip(ip):
        return {"ok": False, "reason": "地址格式不正确"}
    snap = {}
    try:
        snap = await asyncio.to_thread(_check_dhcp_dns)
    except Exception:
        pass
    ev = snap.get("evidence") or {}
    gw = ev.get("gateway") or ""
    mask = ev.get("mask") or ""
    local = ev.get("local_ip") or ""
    if not gw:
        return {"ok": False, "reason": "没有读到网关, 无法判断这个地址是否可用"}
    try:
        import ipaddress as _ipa3
        _m = mask if (mask and mask.count(".") == 3) else "255.255.254.0"  # 【v154c】与 full_radar 兜底一致(本网络为 /23)
        _net = _ipa3.IPv4Network(f"{gw}/{_m}", strict=False)
        _ipobj = _ipa3.IPv4Address(ip)
        if _ipobj not in _net:
            return {"ok": False, "reason": "这个地址和网关不在同一个网段"}
        if _ipobj == _net.network_address or _ipobj == _net.broadcast_address:
            return {"ok": False, "reason": "这个地址是网段地址或广播地址, 不能给设备使用"}
    except Exception:
        return {"ok": False, "reason": "网络参数读不出来, 现在不能自动判断这个地址是否可用"}
    if ip in (gw, local):
        return {"ok": False, "reason": "这个地址是网关或本机当前地址"}
    def _in_arp(x):
        import subprocess as _sp
        try:
            out = _run(["arp", "-a"], capture_output=True, timeout=5).stdout.decode("gbk", errors="ignore")
            for _line in out.splitlines():
                _parts = _line.split()
                if _parts and _parts[0] == x:
                    return True
            return False
        except Exception:
            return False
    if await asyncio.to_thread(_in_arp, ip):
        return {"ok": False, "reason": "这个地址已经出现在 ARP 表里(可能已被占用)"}
    try:
        _ping = await _async_exec("ping", "-n", "1", "-w", "400", ip,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        _out, _ = await asyncio.wait_for(_ping.communicate(), timeout=3)
        _txt = (_out or b"").decode("gbk", errors="ignore")
        if ("TTL=" in _txt) or ("ttl=" in _txt):
            return {"ok": False, "reason": "这个地址可以 ping 通, 正在被使用"}
    except Exception:
        pass
    return {"ok": True, "reason": ""}


@net_diag_app.post("/ip_static_check")
async def api_ip_static_check(request: Request):
    """【v154】检查候选静态 IP 是否可用

    【20261207】补上管理员限制。这个接口会发 ARP 探测，
    虽然不改状态，但会让本机向任意 IP 发包，不该让访客调用。
    """
    denied = deny_non_admin(request)
    if denied:
        return denied
    try:
        body = await request.json()
        ip = (body.get("ip") or "").strip()
    except Exception:
        ip = ""
    return JSONResponse(await _static_ip_check(ip))


def _primary_iface_name() -> str:
    """【v152】取默认出口对应的网卡名(netsh 用), 找不到返回空串"""
    try:
        li = _local_machine_info() or {}
        pip = li.get("primary_ip") or ""
        # 【v152b】优先非虚拟网卡, 防止把设置写到 TUN/虚拟网卡上
        for p in li.get("pairs") or []:
            if p.get("ip") == pip and p.get("iface") and not p.get("virtual"):
                return p["iface"]
        for p in li.get("pairs") or []:
            if p.get("ip") == pip and p.get("iface"):
                return p["iface"]
    except Exception:
        pass
    return ""


@net_diag_app.get("/dhcp_dns_snapshot")
async def api_dhcp_dns_snapshot():
    """【v152】DHCP/DNS 当前值快照(供设置行读取)"""
    try:
        res = await asyncio.to_thread(_check_dhcp_dns)
        return JSONResponse(res)
    except Exception as e:
        return JSONResponse({"dhcp": {"level": "none", "msg": str(e)[:80]}, "dns": {"level": "none", "msg": str(e)[:80]}, "evidence": {}})


def _run_netsh(cmd, timeout=20):
    import subprocess
    try:
        r = _run(cmd, capture_output=True, timeout=timeout)
        out = (r.stderr or r.stdout or b"").decode("gbk", errors="ignore")[:200]
        return r.returncode == 0, out
    except Exception as e:
        return False, str(e)[:200]


@net_diag_app.post("/dns_set")
async def api_dns_set(request: Request):
    denied = deny_non_admin(request)
    if denied:
        return denied
    """【v152】修改本机 DNS: mode=auto 改回自动获取; mode=static + servers 设置静态 DNS"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    mode = (body.get("mode") or "").strip()
    iface = await asyncio.to_thread(_primary_iface_name)
    if not iface:
        return JSONResponse({"ok": False, "error": "没有找到默认出口对应的网卡名"})
    if mode == "auto":
        ok, msg = await asyncio.to_thread(_run_netsh, ["netsh", "interface", "ip", "set", "dns", "name=" + iface, "source=dhcp"])
    elif mode == "static":
        servers = [s.strip() for s in (body.get("servers") or []) if isinstance(s, str) and s.strip()]
        if len(servers) > 2:
            return JSONResponse({"ok": False, "error": "最多支持 2 个 DNS 地址"})
        def _ok_ip(x):
            try:
                parts = x.split(".")
                return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)
            except Exception:
                return False
        if not servers or not all(_ok_ip(x) for x in servers):
            return JSONResponse({"ok": False, "error": "DNS 地址格式不正确"})
        ok, msg = await asyncio.to_thread(_run_netsh, ["netsh", "interface", "ip", "set", "dns", "name=" + iface, "source=static", "address=" + servers[0]])
        for _i2, _s2 in enumerate(servers[1:], start=2):
            await asyncio.to_thread(_run_netsh, ["netsh", "interface", "ip", "add", "dns", "name=" + iface, "address=" + _s2, "index=" + str(_i2)])
    else:
        return JSONResponse({"ok": False, "error": "未知模式"})
    if ok:
        await asyncio.to_thread(_run_netsh, ["ipconfig", "/flushdns"])
    snap = {}
    try:
        snap = await asyncio.to_thread(_check_dhcp_dns)
    except Exception:
        pass
    return JSONResponse({"ok": ok, "msg": msg, "snapshot": snap})


@net_diag_app.post("/ip_mode_set")
async def api_ip_mode_set(request: Request):
    denied = deny_non_admin(request)
    if denied:
        return denied
    """【v152】把本机 IP 获取方式改为自动获取(DHCP)并续租"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    _mode = (body.get("mode") or "")
    if _mode not in ("dhcp", "renew", "static"):
        return JSONResponse({"ok": False, "error": "未知模式"})
    iface = await asyncio.to_thread(_primary_iface_name)
    if not iface:
        return JSONResponse({"ok": False, "error": "没有找到默认出口对应的网卡名"})
    if _mode == "dhcp":
        ok, msg = await asyncio.to_thread(_run_netsh, ["netsh", "interface", "ip", "set", "address", "name=" + iface, "source=dhcp"], 30)
        if ok:
            await asyncio.to_thread(_run_netsh, ["ipconfig", "/renew", iface], 30)
    elif _mode == "static":
        _ip = (body.get("ip") or "").strip()
        def _okip2(x):
            try:
                p = x.split(".")
                return len(p) == 4 and all(q.isdigit() and 0 <= int(q) <= 255 for q in p)
            except Exception:
                return False
        if not _okip2(_ip):
            return JSONResponse({"ok": False, "error": "IP 地址格式不正确"})
        _snap = {}
        try:
            _snap = await asyncio.to_thread(_check_dhcp_dns)
        except Exception:
            pass
        _ev = _snap.get("evidence") or {}
        _gw = _ev.get("gateway") or ""
        _mask = _ev.get("mask") or "255.255.254.0"  # 【v154c】与 full_radar 兜底一致
        if not _gw:
            return JSONResponse({"ok": False, "error": "没有读到网关, 无法设置静态地址"})
        # 【v154b 审查修复】执行前服务端再复查一次, 不单信前端检查结果
        _re = await _static_ip_check(_ip)
        if not _re.get("ok"):
            return JSONResponse({"ok": False, "error": "地址可用性复查没有通过: " + (_re.get("reason") or "未知原因")})
        ok, msg = await asyncio.to_thread(_run_netsh, ["netsh", "interface", "ip", "set", "address", "name=" + iface, "source=static", "address=" + _ip, "mask=" + _mask, "gateway=" + _gw], 30)
    else:
        ok, msg = await asyncio.to_thread(_run_netsh, ["ipconfig", "/renew", iface], 30)
        # 【v153b】ipconfig /renew 失败时退出码可能仍为 0, 用输出文本兜底判定
        if ok and msg:
            _low = msg.lower()
            if ("失败" in msg or "没有" in msg or "无法" in msg or "超时" in msg or "出错" in msg
                    or "unable" in _low or "failed" in _low or "error" in _low):
                ok = False
    # 【v154】静态设置同样用输出文本兜底判定失败
    if _mode == "static" and ok and msg:
        _low3 = msg.lower()
        if ("失败" in msg or "没有" in msg or "无法" in msg or "超时" in msg or "出错" in msg
                or "unable" in _low3 or "failed" in _low3 or "error" in _low3):
            ok = False
    snap = {}
    try:
        snap = await asyncio.to_thread(_check_dhcp_dns)
    except Exception:
        pass
    return JSONResponse({"ok": ok, "msg": msg, "snapshot": snap})

# ============ MTR式全跳并发统计引擎 (V70) ============
# 仿itdog路由追踪页: 追踪出全路径后,对每一跳并发ping N包,统计latest/min/max/avg/loss
mtr_semaphore = asyncio.Semaphore(20)

async def mtr_probe_hop(ip: str, count: int = 10, timeout: float = 0.5):
    """【V70】对单跳并发发 count 个ping包,返回统计
    返回: {"ip":ip, "sent":count, "recv":n, "loss":pct, "latest":ms, "min":ms, "max":ms, "avg":ms}
    物理: ping包间隔80ms,符合防火墙阈值; 并发控制防止进程风暴
    """
    latencies = []
    recv = 0
    latest = None
    async with mtr_semaphore:
        for i in range(count):
            _, lat = await ping_probe(ip, timeout)
            if lat != "timeout" and lat is not None:
                latencies.append(lat)
                recv += 1
                latest = lat
            if i < count - 1:
                await asyncio.sleep(0.08)  # 80ms间隔防防火墙
    loss = round((count - recv) / count * 100) if count > 0 else 100
    if recv == 0:
        return {"ip": ip, "sent": count, "recv": 0, "loss": 100,
                "latest": None, "min": None, "max": None, "avg": None}
    return {"ip": ip, "sent": count, "recv": recv, "loss": loss,
            "latest": round(latest, 1), "min": round(min(latencies), 1),
            "max": round(max(latencies), 1), "avg": round(sum(latencies) / recv, 1)}

# ============ 【V80 对标itdog】逐跳 PTR 反查 + IP归属(带缓存,失败降级不阻塞) ============
# 教训(V63):fake-IP 下 gethostbyaddr 会把主流程拖到 15 秒 → 这里 1.5 秒熔断 + 198.18/15 直接跳过
GEO_CACHE_FILE = Path(__file__).parent.parent / "ip_geo_cache.json"
_geo_cache = None

# 【V80b】PTR 专用小线程池: 与默认池隔离, 防止系统解析卡死时占满默认池
from concurrent.futures import ThreadPoolExecutor as _TPE
_ptr_executor = _TPE(max_workers=4, thread_name_prefix="ptr-dns")

def _load_geo_cache() -> dict:
    global _geo_cache
    if _geo_cache is not None:
        return _geo_cache
    try:
        if GEO_CACHE_FILE.exists():
            with open(GEO_CACHE_FILE, "r", encoding="utf-8") as f:
                _geo_cache = json.load(f)
        else:
            _geo_cache = {}
    except Exception:
        _geo_cache = {}
    return _geo_cache

def _save_geo_cache():
    if _geo_cache is None:
        return
    try:
        tmp = GEO_CACHE_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_geo_cache, f, ensure_ascii=False, indent=1)
        tmp.replace(GEO_CACHE_FILE)
    except Exception as e:
        print(f"[GeoCache] 保存失败: {e}")

def _is_public_ip(ip: str) -> bool:
    try:
        import ipaddress
        a = ipaddress.ip_address(ip)
        return not (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved)
    except Exception:
        return False

async def ptr_lookup(ip: str) -> str:
    """反向DNS(PTR)查询,1.5秒熔断;fake-IP(198.18/15)与超时直接返回空串"""
    if not ip or ip == '*' or ip.startswith('198.18.') or ip.startswith('198.19.'):
        return ""
    loop = asyncio.get_running_loop()
    try:
        res = await asyncio.wait_for(loop.run_in_executor(_ptr_executor, socket.gethostbyaddr, ip), timeout=1.5)
        return res[0] if res and res[0] else ""
    except Exception:
        return ""

def _geo_fetch_sync(payload: list) -> list:
    """同步批量查询(仅在线程池里跑); ip-api.com 免费 batch,中文结果"""
    import urllib.request
    req = urllib.request.Request(
        "http://ip-api.com/batch?fields=status,country,regionName,city,isp,as,query&lang=zh-CN",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=4) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))

async def geo_lookup_batch(ips: list) -> dict:
    """批量IP归属查询,命中缓存不发请求,整批失败降级返回空(归属仅供参考)"""
    cache = _load_geo_cache()
    todo = [ip for ip in ips if _is_public_ip(ip) and ip not in cache]
    if todo:
        loop = asyncio.get_running_loop()
        try:
            payload = [{"query": ip} for ip in todo[:100]]
            data = await asyncio.wait_for(loop.run_in_executor(None, _geo_fetch_sync, payload), timeout=6)
            for item in data or []:
                q = item.get("query")
                if not q:
                    continue
                if item.get("status") == "success":
                    cache[q] = {
                        "country": item.get("country") or "",
                        "region": item.get("regionName") or "",
                        "city": item.get("city") or "",
                        "isp": item.get("isp") or "",
                        "as": (item.get("as") or "").split(" ")[0],
                    }
                else:
                    cache[q] = {}
            _save_geo_cache()
        except Exception as e:
            print(f"[Geo] 批量查询失败(降级): {e}")
    out = {}
    for ip in ips:
        if cache.get(ip):
            out[ip] = cache[ip]
    return out

async def send_hop_meta(websocket, hops: list, stack: str):
    """【V80】路径发现完成后异步推送逐跳 PTR + 归属,不阻塞 MTR 主链路"""
    ips = [h.get("ip") for h in hops if h.get("ip") and h.get("ip") != "*"]
    if not ips:
        return
    ptr_tasks = {ip: asyncio.ensure_future(ptr_lookup(ip)) for ip in ips}
    geo_map = await geo_lookup_batch(ips)
    items = {}
    for ip in ips:
        try:
            ptr = await asyncio.wait_for(ptr_tasks[ip], timeout=2)
        except Exception:
            ptr = ""
        entry = {"ptr": ptr}
        if ip in geo_map:
            entry["geo"] = geo_map[ip]
        items[ip] = entry
    try:
        await websocket.send_json({"type": "hop_meta", "stack": stack, "items": items})
    except Exception:
        pass

async def run_mtr(websocket, hops: list, count: int = 10, stack: str = "v4"):
    """【V70 MTR式】对全跳并发统计,逐跳推送进度,最后推完整结果
    hops: [{hop:1, ip:"1.2.3.4"}...] 按跳排序
    stack: 'v4'|'v6' 双栈区分(消息带stack字段供前端分表)
    """
    await websocket.send_json({"type": "mtr_start", "total_hops": len(hops), "count": count, "stack": stack})
    results = {}
    task_map = {asyncio.ensure_future(mtr_probe_hop(h["ip"], count)): h["ip"] for h in hops if h.get("ip")}
    done_hops = 0
    for coro in asyncio.as_completed(task_map.keys()):
        ip = None
        try:
            res = await coro
            ip = res.get("ip")
        except Exception as e:
            # 从task_map反查ip
            pass
        if ip is None:
            continue
        results[ip] = res
        done_hops += 1
        try:
            await websocket.send_json({"type": "mtr_progress", "done": done_hops, "total": len(task_map), "ip": ip, "result": res, "stack": stack})
        except Exception:
            return
    try:
        await websocket.send_json({"type": "mtr_done", "total": len(task_map), "stack": stack})
    except Exception:
        pass

async def ping_probe(ip: str, timeout: float = 0.5) -> tuple:
    """【V59】ICMP Ping 探测, 解析 ping 输出取真实 RTT(避免进程调度开销)
    【V74】IPv6 地址自动加 -6 参数(Windows ping 对纯v6地址不加 -6 会报错)
    【20260920 JMINNO】纳入 matrix_semaphore, 防止高频下 ping.exe 无上限并发
    """
    async with matrix_semaphore:
        try:
            is_v6 = ':' in ip
            cmd = ["ping"]
            if is_v6:
                cmd.append("-6")
            cmd.extend(["-n", "1", "-w", str(int(timeout * 1000)), ip])
            proc = await _async_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            finally:
                # 【20260920 JMINNO】超时/被 race 取消时杀死 ping.exe, 防止孤儿进程堆积
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            if proc.returncode == 0:
                out = stdout.decode('gbk', errors='ignore')
                # 【V59 关键修复】从 ping 输出取真实 RTT, 不是墙钟时间
                # Windows 中/英文: "时间=1ms" / "time=1ms" / "time<1ms"
                m = re.search(r'(?:时间|time)[<=](\d+)\s*ms', out)
                if m:
                    return (ip, float(m.group(1)))
                # fallback: 墙钟时间(不准确)
                return (ip, "timeout")
        except (asyncio.TimeoutError, Exception):
            pass
    return (ip, "timeout")


async def intelligent_probe(ip: str, port: int = 53, timeout: float = 0.5, force_icmp: bool = False) -> tuple:
    """【20260920 JMINNO】内网/指定目标只用 ICMP; 公网 ICMP 与 TCP:53 race:
    - 内网(或 force_icmp): 路由器自身 TCP 栈/DNS 应答要 10ms+, race 会抢先于 ping.exe 启动返回,
      导致"第一跳比后面跳还高"的假象, 故内网只用 ICMP
    - 公网: ICMP(测真实路径) 与 TCP:53(对真 DNS 服务器最快拿真 RTT) 并行 race, 双失败才 timeout
    """
    if force_icmp or _is_lan_ip(ip):
        return await ping_probe(ip, timeout)
    t_icmp = asyncio.create_task(ping_probe(ip, timeout))
    t_tcp = asyncio.create_task(live_probe(ip, port, timeout))
    pending = {t_icmp, t_tcp}
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                try:
                    r = t.result()
                except Exception:
                    continue
                if r and r[1] != "timeout":
                    for p in pending:
                        p.cancel()
                    return r
    finally:
        for p in (t_icmp, t_tcp):
            if not p.done():
                p.cancel()
    return (ip, "timeout")
async def live_probe(ip: str, port: int = 53, timeout: float = 0.5) -> tuple:
    """
    单IP异步探针(高精度测距 v2.0)
    物理策略:纯TCP握手测距,零进程开销
    - ConnectionRefusedError → 目标绝对在线(TCP RST已回传),直接计算延迟
    - asyncio.TimeoutError → 目标不通,直接返回timeout,禁止调用ping.exe
    参数:timeout - 超时秒数,默认0.5秒(用户可调)
    返回:(ip, latency_ms) 或 (ip, "timeout") 表示超时
    """
    async with matrix_semaphore:
        start = time.perf_counter()
        writer = None
        try:
            timeout_sec = float(timeout)
            conn = asyncio.wait_for(
                asyncio.open_connection(ip, port),
                timeout=timeout_sec
            )
            reader, writer = await conn
            elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
            if writer:
                writer.close()
                await writer.wait_closed()
            return (ip, elapsed_ms)

        except (ConnectionRefusedError, OSError) as e:
            # 【修正】TCP RST回传 = 目标绝对在线 + 已完成一次往返
            # 禁止降级到ping.exe,直接计算高精延迟
            if writer:
                try:
                    writer.close()
                    await writer.wait_closed()
                except:
                    pass
            elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
            return (ip, elapsed_ms)

        except (asyncio.TimeoutError, Exception):
            # 【物理降维】高频模式下不通就是超时,绝对禁止拉起ping.exe进程
            if writer:
                try:
                    writer.close()
                    await writer.wait_closed()
                except:
                    pass
            return (ip, "timeout")


async def lan_continuous_audit_loop():
    """V8.9 轻量级局域网看门狗：每10秒静默扫描ARP+NDP，检测新设备加入/离开"""
    import traceback
    import subprocess, re
    print("[局域网看门狗] 启动（每10秒轮询）")
    last_devices = {}
    while diag_state.get("running_matrix", False) or diag_state.get("lan_audit_standalone", False):   # 【v183】单独监测时也转
        try:
            # 【物理侦测】在线程池中执行同步 subprocess 调用，不阻塞事件循环
            devices = await asyncio.to_thread(_scan_lan_devices)
            _ont_gw = _default_gateway_ip_cached()
            _ont_maybe_probe_gateway(devices, _ont_gw)
            current = {d["ip"]: d for d in devices}
            ws = diag_state.get("matrix_ws")

            # 【20260926】已知/陌生账本(须在事件生成前判定)
            known_map = {}
            _known_cache = _load_json_safe(LAN_KNOWN_FILE, {})
            for d in devices:
                _m = _norm_mac(d.get("mac", ""))
                known_map[d.get("ip", "")] = bool(_m and _m in _known_cache)

            events = []
            if last_devices:
                # 新加入
                for ip, dev in current.items():
                    if ip.startswith("169.254."):
                        continue  # link-local 自身地址, 非真实设备
                    if ip not in last_devices:
                        name = dev.get("name", "未知设备")
                        mac = dev.get("mac", "未知")
                        is_known = known_map.get(ip, False)
                        kind = "已知设备回归" if is_known else "发现陌生设备"
                        log_msg = f"[设备变动] {kind}: {name} (IP: {ip} | MAC: {mac})"
                        print(log_msg)
                        events.append({"type": "join", "ip": ip, "mac": mac, "name": name,
                                       "known": is_known, "ts": time.time(),
                                       "msg": log_msg})
                        if ws:
                            await ws.send_json({"type": "matrix_log", "msg": log_msg,
                                                "color": "#4caf50" if is_known else "#ff9800"})
                # 离线
                for ip in last_devices:
                    if ip.startswith("169.254."):
                        continue
                    if ip not in current:
                        dev = last_devices[ip]
                        name = dev.get("name", "未知设备")
                        mac = dev.get("mac", "未知")
                        log_msg = f"[设备变动] 设备已离开局域网: {name} (IP: {ip})"
                        print(log_msg)
                        events.append({"type": "leave", "ip": ip, "mac": mac, "name": name,
                                       "known": known_map.get(ip, False), "ts": time.time(),
                                       "msg": log_msg})
                        if ws:
                            await ws.send_json({"type": "matrix_log", "msg": log_msg, "color": "#ff9800"})
            last_devices = current

            # 事件落盘 + 结构化推送(前端 Toast/记录条)
            for ev in events:
                try:
                    record_lan_event(ev)
                except Exception:
                    pass
            if events and ws:
                try:
                    await ws.send_json({"type": "l2_event", "events": events})
                except Exception:
                    pass

            # 推送给前端活跃设备列表
            if ws:
                # 【20260926】用最近一次拓扑补自动命名(网关/路由器)
                try:
                    apply_topo_aliases(devices, diag_state.get("last_topo") or [])
                except Exception:
                    pass
                # 【V64d】过别名账本(前端名字靠 vendor / name 字段; 含自动命名)
                inject_device_aliases(devices)
                # 【v150】IP-MAC 历史监测: 同一 IP 的 MAC 变化 → 设备打标 + 事件推送
                try:
                    _mac_changes = _update_mac_history(devices)
                    _evs = []
                    for _mc in _mac_changes:
                        _nm = ""
                        for _d0 in devices:
                            if _d0.get("ip") == _mc["ip"]:
                                _nm = _d0.get("name") or _d0.get("vendor") or ""
                                break
                        _tag = "网关" if _mc.get("is_gateway") else "设备"
                        _msg = f"[{_tag}MAC变化] IP {_mc['ip']} 的 MAC 从 {_mc['old']} 变为 {_mc['new']}"
                        print(_msg)
                        _ev = {"type": "mac_change", "ip": _mc["ip"], "mac": _mc["new"], "name": _nm,
                               "known": True, "old_mac": _mc["old"], "is_gateway": _mc.get("is_gateway"),
                               "ts": _mc.get("ts", time.time()), "msg": _msg}
                        record_lan_event(_ev)
                        _evs.append(_ev)
                    if _evs and ws:
                        await ws.send_json({"type": "l2_event", "events": _evs})
                except Exception as _e:
                    print(f"[MAC历史] 失败: {_e}")
                # 【20260926】已知/陌生标记
                mark_known(devices)
                try:
                    devices = annotate_devices(devices, gateway_ip=_ont_gw)
                except Exception as _e:
                    print(f"[ONT分类] 看门狗推送前失败: {_e}")
                _ont_st = load_settings()
                # 【V65d 任务 D】diff 标记 online/offline/is_back
                online_devs, offline_devs = _l2_diff_against_snapshot(devices)
                try:
                    _can_ont = bool(ws_trusted(ws))
                except Exception:
                    _can_ont = False
                await ws.send_json({"type": "l2_devices", "devices": online_devs,
                                    "offline_devices": offline_devs,
                                    "scan_interval": diag_state.get("l2_scan_interval", 10),
                                    "ont_enabled": bool(_ont_st.get("enabled", True)),
                                    "can_ont": _can_ont})
        except Exception as e:
            print(f"[局域网看门狗异常] {e}")
        await asyncio.sleep(float(diag_state.get("l2_scan_interval", 10)))


def _norm_mac(mac: str) -> str:
    """归一化 MAC 为小写冒号格式; 非法返回空串"""
    m = (mac or '').strip().lower().replace('-', ':')
    return m if re.match(r'^([0-9a-f]{2}:){5}[0-9a-f]{2}$', m) else ''


def _v6_global_only(addrs) -> list:
    """只保留全局 IPv6 (排除 fe80 链路本地与 ff 组播), 去重保序"""
    out = []
    for a in addrs or []:
        a = (a or '').strip()
        low = a.lower()
        if not a or low.startswith('fe80') or low.startswith('ff'):
            continue
        if a not in out:
            out.append(a)
    return out


def _count_devices(devices: list) -> int:
    """设备数口径: 按归一化 MAC 去重; 无 MAC 的行各自计 1"""
    mac_seen = set()
    count = 0
    for d in devices or []:
        m = _norm_mac(d.get('mac', ''))
        if m:
            if m not in mac_seen:
                mac_seen.add(m)
                count += 1
        else:
            count += 1
    return count


def _write_last_scan(devices: list, checks: dict = None) -> None:
    """把最近一次全量雷达结果摘要写入项目根 last_scan.json (原子替换)
    【v150b】checks: 自检摘要(DHCP/DNS 级别与安全项), 供页面刷新后恢复顶部自检条
    """
    try:
        payload = {"count": _count_devices(devices), "ts": int(time.time() * 1000)}
        if checks:
            payload["checks"] = checks
        path = Path(__file__).parent.parent / "last_scan.json"
        tmp = path.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        tmp.replace(path)
    except Exception as e:
        print(f"[last_scan] 写入失败: {e}")


def _is_invalid_device(ip: str, mac: str) -> bool:
    """v57 局域网设备有效性过滤：拦截非单播/组播/环回/广播
    设计原则：MAC 存在时才检查 MAC 项，避免误杀 MAC 缺失的合法设备
    """
    # 1. 环回
    if ip in ('127.0.0.1', '::1'):
        return True
    # 【V61b】IPv6 链路本地 (fe80::/10) → 一律拦截 (路由器接口/NDP 虚拟记录, MAC 有无无关)
    mac_lower = (mac or '').lower().replace('-', ':').strip()
    if ip.lower().startswith('fe80:'):
        return True
    # 【V61c】Clash/Sing-box TUN 模式的 Fake-IP 虚拟网段 (RFC 2544 benchmarking 预留区)
    if ip.startswith('198.18.') or ip.startswith('198.19.'):
        return True
    # 2. IPv6 组播 MAC (33:33:* 是 IPv6 ND/MLD 协议专用)
    if mac_lower.startswith('33:33:'):
        return True
    # 3. IPv4 子网广播
    if ip.endswith('.255'):
        return True
    # 4. IPv4 D 类组播 (224.0.0.0/4)
    try:
        first_octet = int(ip.split('.')[0])
        if 224 <= first_octet <= 239:
            return True
    except (ValueError, IndexError):
        pass
    # 5. 广播/无效 MAC（仅在 MAC 实际存在时检查，避免 ARP 解析失败时误杀）
    if mac_lower and mac_lower in ('ff:ff:ff:ff:ff:ff', '00:00:00:00:00:00'):
        return True
    return False


def _merge_l2_devices(devices):
    """【20260926 P0】按 MAC 合并同一设备多行(本机多网卡/多IP), 标注本机, 修正跨网段"""
    try:
        local_macs = set()
        local_prefixes2 = set()
        local_ips2 = set()
        try:
            import psutil as _ps
            import socket as _sk
            _VIRT2 = ("tun", "tap", "wsl", "vethernet", "hyper-v", "virtual", "vpn", "loopback", "bluetooth")
            for _name, _addrs in _ps.net_if_addrs().items():
                for _a in _addrs:
                    if str(_a.family) in ("AF_LINK", "-1", "17") and getattr(_a, "address", ""):
                        local_macs.add(_norm_mac(_a.address))
                    if _a.family == _sk.AF_INET and _a.address and not _a.address.startswith(("127.", "169.254.")):
                        local_ips2.add(_a.address)
                        if not any(v in _name.lower() for v in _VIRT2):
                            local_prefixes2.add(".".join(_a.address.split(".")[:3]) + ".")
        except Exception:
            pass
        merged = {}
        order = []
        for d in devices:
            ip = d.get("ip", "")
            if ip.startswith(("169.254.", "127.", "224.", "239.")):
                continue
            m = _norm_mac(d.get("mac", ""))
            key = m if m else "ip:" + ip
            if key not in merged:
                merged[key] = d
                order.append(key)
                if (m and m in local_macs) or ip in local_ips2:
                    d["is_local"] = True
                if ":" in ip:
                    vs = d.setdefault("ipv6", [])
                    if ip not in vs:
                        vs.append(ip)
            else:
                base = merged[key]
                if ":" in ip:
                    vs = base.setdefault("ipv6", [])
                    if ip not in vs:
                        vs.append(ip)
                elif ip != base.get("ip"):
                    extra = base.setdefault("extra_ips", [])
                    if ip not in extra:
                        extra.append(ip)
        out = []
        # 【20260926】主网段 = 默认出口本机IP的 /24 (比网卡名判断可靠)
        try:
            import socket as _sk3
            _s = _sk3.socket(_sk3.AF_INET, _sk3.SOCK_DGRAM)
            _s.connect(("8.8.8.8", 80))
            primary_prefix = ".".join(_s.getsockname()[0].split(".")[:3]) + "."
            _s.close()
        except Exception:
            primary_prefix = ""
        for k in order:
            d = merged[k]
            if d.get("ipv6_only") and not d.get("ip"):
                continue
            if d.get("is_local"):
                d["cross_subnet"] = False
            else:
                _ip = d.get("ip", "")
                if "." in _ip and primary_prefix:
                    pref = ".".join(_ip.split(".")[:3]) + "."
                    d["cross_subnet"] = (pref != primary_prefix)
                else:
                    d["cross_subnet"] = False
            out.append(d)
        return out
    except Exception:
        return devices


def _scan_lan_devices():
    """同步函数：扫描 ARP 表 + IPv6 邻居表，返回局域网设备列表"""
    import subprocess, re
    devices = []
    # 【v149】本机网卡注入改用 psutil 直读(IP 与 MAC 一步到位, 不再依赖 ipconfig 文本解析;
    # 旧版 ipconfig 解析偶发丢失 MAC, 会导致"我的电脑"重复行和离线幽灵行)
    _li = None
    try:
        _li = _local_machine_info()
    except Exception:
        _li = None
    if _li and _li.get("pairs"):
        for _p in _li["pairs"]:
            _ip2, _mac2 = _p.get("ip", ""), _p.get("mac", "") or ""
            if not _ip2 or _is_invalid_device(_ip2, _mac2):
                continue
            if not any(d['ip'] == _ip2 and (d.get('mac') or '') == _mac2 for d in devices):
                _v2 = lookup_oui(_mac2)
                devices.append({"ip": _ip2, "mac": _mac2, "name": _get_device_name(_ip2, _mac2),
                                "vendor": _v2, "oui_vendor": _v2})
    else:
        # 兜底: psutil 不可用时退回 ipconfig 文本解析(旧逻辑保留)
        try:
            out = _check_output("ipconfig /all", shell=True, timeout=8).decode('gbk', errors='ignore')
            section_ips = []
            section_mac = ''
            def _flush():
                mac_norm = section_mac.lower().replace('-', ':') if section_mac else ''
                if not mac_norm:
                    return
                for _ip in section_ips:
                    if not _is_invalid_device(_ip, mac_norm) and not any(d['ip'] == _ip and d['mac'] == mac_norm for d in devices):
                        _v2 = lookup_oui(mac_norm)
                        devices.append({"ip": _ip, "mac": mac_norm, "name": _get_device_name(_ip, mac_norm),
                                        "vendor": _v2, "oui_vendor": _v2})
            for line in out.splitlines():
                line_s = line.strip()
                if '适配器' in line_s or 'adapter' in line_s.lower():
                    _flush()
                    section_ips = []
                    section_mac = ''
                    continue
                m_ip = re.search(r'IPv4\s*地址[.\s]*:\s*(\d+\.\d+\.\d+\.\d+)', line_s)
                m_mac = re.search(r'物理地址[.\s]*:\s*((?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2})', line_s)
                if m_ip:
                    section_ips.append(m_ip.group(1))
                if m_mac:
                    section_mac = m_mac.group(1)
            _flush()
        except Exception:
            pass
    try:
        out = _check_output("arp -a", shell=True, timeout=8).decode('gbk', errors='ignore')
        for line in out.splitlines():
            line = line.strip()
            if not line: continue
            m = re.search(r'(\d+\.\d+\.\d+\.\d+)', line)
            if not m: continue
            ip = m.group(1)
            mm = re.search(r'([0-9a-fA-F\-]{17})', line)
            mac = mm.group(1).lower().replace('-', ':') if mm else ''
            if _is_invalid_device(ip, mac):
                continue
            if not any(d['ip'] == ip for d in devices):
                _v2 = lookup_oui(mac)
                devices.append({"ip": ip, "mac": mac, "name": _get_device_name(ip, mac),
                                "vendor": _v2, "oui_vendor": _v2})
    except Exception:
        pass
    # 【20260926】跨网段标记: 物理网卡前缀为本地, 虚拟网卡(TUN/WSL等)不算
    try:
        local_prefixes = set()
        try:
            import psutil as _ps
            import socket as _sk
            _VIRT = ("tun", "tap", "wsl", "vethernet", "hyper-v", "virtual", "vpn", "loopback", "bluetooth")
            for _name, _addrs in _ps.net_if_addrs().items():
                if any(v in _name.lower() for v in _VIRT):
                    continue
                for _a in _addrs:
                    if _a.family == _sk.AF_INET and _a.address and not _a.address.startswith(("127.", "169.254.")):
                        local_prefixes.add(".".join(_a.address.split(".")[:3]) + ".")
        except Exception:
            _ipc = _check_output("ipconfig", shell=True, timeout=8).decode('gbk', errors='ignore')
            for line in _ipc.splitlines():
                m = re.search(r'IPv4\s*地址[.\s]*:\s*(\d+\.\d+\.\d+)\.', line)
                if m:
                    local_prefixes.add(m.group(1) + '.')
        for d in devices:
            ip = d.get("ip", "")
            if ':' in ip or '.' not in ip:
                continue
            pref = '.'.join(ip.split('.')[:3]) + '.'
            d["net_seg"] = pref + 'x'
            d["cross_subnet"] = bool(local_prefixes) and (pref not in local_prefixes)
    except Exception:
        pass
    try:
        out = _check_output("netsh interface ipv6 show neighbors", shell=True, timeout=8).decode('gbk', errors='ignore')
        for line in out.splitlines():
            line = line.strip()
            if not line: continue
            parts = line.split()
            if len(parts) < 2 or ':' not in parts[0]:
                continue
            v6g = _v6_global_only([parts[0]])
            if not v6g:
                continue
            ip = v6g[0]
            mac_c = _norm_mac(parts[1])
            if not mac_c:
                continue
            if _is_invalid_device(ip, mac_c):
                continue
            # 【20260915】按 MAC 合并进已有 IPv4 设备行; 找不到才保留为仅 v6 设备
            matched = None
            for d in devices:
                if _norm_mac(d.get('mac', '')) == mac_c and ':' not in (d.get('ip') or ''):
                    matched = d
                    break
            if matched is not None:
                v6s = matched.setdefault('ipv6', [])
                if ip not in v6s:
                    v6s.append(ip)
            elif not any(d['ip'] == ip for d in devices):
                _v2 = lookup_oui(mac_c)
                devices.append({"ip": ip, "mac": mac_c, "name": _get_device_name(ip, mac_c),
                                "vendor": _v2, "oui_vendor": _v2, "ipv6": [ip], "ipv6_only": True})
    except Exception:
        pass
    devices = _merge_l2_devices(devices)
    devices = _consolidate_local_devices(devices)
    try:
        devices = annotate_devices(devices, gateway_ip=_default_gateway_ip_cached())
    except Exception as _e:
        print(f"[ONT分类] 看门狗失败: {_e}")
    return devices

@net_diag_app.get("/lan_events")
async def get_lan_events():
    """局域网设备进出事件记录(最近50条)"""
    return {"events": _load_json_safe(LAN_EVENTS_FILE, [])[-50:]}


@net_diag_app.get("/last_scan")
async def last_scan_info():
    """最近一次全量局域网扫描摘要 (count/ts), 无记录返回空对象"""
    path = Path(__file__).parent.parent / "last_scan.json"
    try:
        if path.exists():
            return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        pass
    return {}


# ===== 【20260915】IPv6 三态检测与一键开关 =====
IPV6_PROBE_TARGETS = ("2400:3200::1", "240c::6666")
IPV6_VIRTUAL_HINTS = ("wsl", "vethernet", "hyper-v", "virtual", "tap", "tun", "vpn",
                      "loopback", "bluetooth", "虚拟", "pseudo")


def _is_admin_token() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _ps_json_nd(cmd: str, timeout: int = 25):
    """net_diag 本地 PowerShell JSON helper (不跨模块 import)"""
    import subprocess
    try:
        full = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + cmd
        r = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", full],
                           capture_output=True, timeout=timeout)
        txt = r.stdout.decode("utf-8", errors="ignore").strip()
        if not txt:
            return None
        return json.loads(txt)
    except Exception:
        return None


def _ipv6_bindings_raw():
    data = _ps_json_nd("Get-NetAdapterBinding -ComponentID ms_tcpip6 | Select-Object Name,Enabled | ConvertTo-Json -Compress")
    if data is None:
        return []
    if isinstance(data, dict):
        data = [data]
    return [{"name": str(d.get("Name", "")), "enabled": bool(d.get("Enabled"))} for d in data]


def _ipv6_physical_names():
    phys = _ps_json_nd("Get-NetAdapter -Physical | Select-Object -ExpandProperty Name | ConvertTo-Json -Compress")
    if isinstance(phys, list):
        return {str(x) for x in phys}
    if isinstance(phys, str):
        return {phys}
    return set()


def _ipv6_global_addrs():
    data = _ps_json_nd("Get-NetIPAddress -AddressFamily IPv6 | Select-Object IPAddress,InterfaceAlias,AddressState | ConvertTo-Json -Compress")
    if data is None:
        return []
    if isinstance(data, dict):
        data = [data]
    out = []
    for d in data:
        a = str(d.get("IPAddress", ""))
        low = a.lower()
        if not a or low.startswith("fe80") or a == "::1":
            continue
        st = d.get("AddressState", "")
        if isinstance(st, (int, float)):
            if int(st) != 4:  # 4=Preferred
                continue
        elif isinstance(st, str) and st and st != "Preferred":
            continue
        out.append({"ip": a, "iface": d.get("InterfaceAlias", ""), "state": st})
    return out


def _ipv6_registry_dc():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters") as k:
            try:
                v, _ = winreg.QueryValueEx(k, "DisabledComponents")
                return int(v)
            except FileNotFoundError:
                return 0
    except Exception:
        return None


def _tcp_probe6(host: str, port: int = 53, timeout: float = 1.5):
    import socket as _s
    s = None
    try:
        t0 = time.perf_counter()
        s = _s.socket(_s.AF_INET6, _s.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect((host, port))
        return {"ok": True, "ms": int((time.perf_counter() - t0) * 1000)}
    except Exception:
        return {"ok": False, "ms": None}
    finally:
        try:
            if s:
                s.close()
        except Exception:
            pass


_ipv6_snap_lock = threading.Lock()
_ipv6_snap_inflight = None


def _ipv6_snapshot_compute():
    """现算, 不走缓存; PS 采集与探测并行以压低响应时间"""
    import concurrent.futures as _cf
    with _cf.ThreadPoolExecutor(max_workers=5) as ex:
        f_bind = ex.submit(_ipv6_bindings_raw)
        f_phys = ex.submit(_ipv6_physical_names)
        f_addr = ex.submit(_ipv6_global_addrs)
        f_probe = ex.submit(lambda: [dict({"target": t}, **_tcp_probe6(t)) for t in IPV6_PROBE_TARGETS])
        bind_raw = f_bind.result()
        phys_names = f_phys.result()
        addrs = f_addr.result()
        probes = f_probe.result()
    def _is_phy(n):
        if phys_names:
            return n in phys_names
        low = n.lower()
        return not any(h in low for h in IPV6_VIRTUAL_HINTS)
    bindings = [dict(b, physical=_is_phy(b["name"])) for b in bind_raw]
    dc = _ipv6_registry_dc()
    probe_ok = any(p["ok"] for p in probes)
    disabled_bindings = [b["name"] for b in bindings if not b["enabled"]]
    dc_off = False
    if isinstance(dc, int):
        dc_off = bool(dc & 0x01) or bool(dc & 0x10) or dc in (0xFF, 0xFFFFFFFF)
    if not addrs and (disabled_bindings or dc_off):
        state = "off"
    elif not addrs:
        state = "no_address"
    elif not probe_ok:
        state = "no_route"
    else:
        state = "ok"
    try:
        tun = _detect_tun_adapters()
    except Exception:
        tun = []
    try:
        proxy_enabled, _, _ = _read_sysproxy()
    except Exception:
        proxy_enabled = False
    return {
        "state": state,
        "bindings": bindings,
        "disabled_bindings": disabled_bindings,
        "disabled_components": dc,
        "global_addrs": addrs,
        "probes": probes,
        "probe_ok": probe_ok,
        "tun_adapters": tun,
        "proxy_enabled": bool(proxy_enabled),
        "credible": not (tun or proxy_enabled),
        "is_admin": _is_admin_token(),
    }


def _ipv6_snapshot():
    """单飞(single-flight): 并发调用共享同一次现算, 避免 PS 采集重叠叠加。
    不做 TTL 缓存 —— toggle 后"正在生效"的反馈依赖新鲜快照。"""
    global _ipv6_snap_inflight
    import concurrent.futures as _cf
    with _ipv6_snap_lock:
        fut = _ipv6_snap_inflight
        leader = fut is None
        if leader:
            fut = _cf.Future()
            _ipv6_snap_inflight = fut
    if not leader:
        return fut.result()
    try:
        data = _ipv6_snapshot_compute()
        fut.set_result(data)
        return data
    except BaseException as e:
        fut.set_exception(e)
        raise
    finally:
        with _ipv6_snap_lock:
            _ipv6_snap_inflight = None


@net_diag_app.get("/ipv6_status")
async def ipv6_status():
    return await asyncio.to_thread(_ipv6_snapshot)


@net_diag_app.post("/ipv6_toggle")
async def ipv6_toggle(action: str = Form(...), confirm: str = Form(default=""), request: Request = None):
    denied = deny_non_admin(request)
    if denied:
        return denied
    if confirm not in ("1", "true", "True"):
        return JSONResponse({"ok": False, "msg": "缺少确认参数"}, status_code=400)
    if action not in ("on", "off"):
        return JSONResponse({"ok": False, "msg": "action 仅支持 on/off"}, status_code=400)

    def work():
        import subprocess
        changed, failed, logs = [], [], []

        def run_ps(cmd):
            full = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + cmd
            r = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", full],
                               capture_output=True, timeout=40)
            err = (r.stderr or b"").decode("utf-8", "ignore") + (r.stdout or b"").decode("utf-8", "ignore")
            return r.returncode == 0, err

        snap = _ipv6_snapshot()

        def denied(err):
            low = err.lower()
            return ("拒绝" in err) or ("access is denied" in low) or ("administrator" in low) or ("权限" in err)

        if action == "on":
            dc = snap.get("disabled_components")
            if isinstance(dc, int) and dc != 0:
                ok, err = run_ps(r"Set-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -Value 0 -Type DWord")
                if not ok:
                    return {"ok": False, "need_admin": denied(err), "msg": "修改系统 IPv6 设置失败",
                            "detail": err[-300:], "changed": changed, "failed": failed}
                logs.append(f"DisabledComponents {dc} -> 0")
            targets = [b["name"] for b in snap["bindings"]
                       if (not b["enabled"]) and b.get("physical", True)]
            if not targets:
                return {"ok": True, "changed": [], "failed": [], "logs": logs,
                        "msg": "没有需要开启的物理网卡（虚拟网卡不动）"}
            for name in targets:
                ename = name.replace("'", "''")
                ok, err = run_ps(f"Enable-NetAdapterBinding -Name '{ename}' -ComponentID ms_tcpip6")
                (changed if ok else failed).append(name)
                if not ok and denied(err):
                    return {"ok": False, "need_admin": True, "msg": f"启用网卡失败（权限不足）: {name}",
                            "detail": err[-200:], "changed": changed, "failed": failed}
        else:
            targets = [b["name"] for b in snap["bindings"]
                       if b["enabled"] and b.get("physical", True)
                       and not any(h in b["name"].lower() for h in IPV6_VIRTUAL_HINTS)]
            if not targets:
                return {"ok": True, "changed": [], "failed": [], "logs": logs,
                        "msg": "没有可关闭的物理网卡（可能已关闭或采集失败）"}
            for name in targets:
                ename = name.replace("'", "''")
                ok, err = run_ps(f"Disable-NetAdapterBinding -Name '{ename}' -ComponentID ms_tcpip6")
                (changed if ok else failed).append(name)
                if not ok and denied(err):
                    return {"ok": False, "need_admin": True, "msg": f"关闭网卡失败（权限不足）: {name}",
                            "detail": err[-200:], "changed": changed, "failed": failed}
        return {"ok": True, "changed": changed, "failed": failed, "logs": logs,
                "partial": bool(failed)}

    res = await asyncio.to_thread(work)
    if res.get("ok"):
        try:
            from . import transfer as _tr
            _tr._net_env_cache["ts"] = 0
            _tr._conn_cache["ts"] = 0
        except Exception:
            pass
        try:
            from . import transfer as _tr2
            _tr2.add_log("网络设置", f"IPv6 {action}: 成功 {len(res.get('changed', []))} 项 / 失败 {len(res.get('failed', []))} 项", "系统", source="net", role="host")
        except Exception:
            pass
    return JSONResponse(res)


async def _scan_cidr_async(cidr: str = "192.168.1.0/24", concurrency: int = 15):
    """V64 改 2 A 方案: 异步主动扫 C 段
    使用 asyncio.Semaphore 限流, 避免 Windows 防火墙拦截
    返回: (新发现 IP 列表, 完整结果)
    """
    import asyncio
    import ipaddress
    import subprocess as _sp
    try:
        net = ipaddress.IPv4Network(cidr, strict=False)
    except Exception as e:
        return [], {"error": str(e)}

    sem = asyncio.Semaphore(concurrency)
    results = []

    async def _ping_one(ip_str):
        async with sem:
            try:
                proc = await _async_exec(
                    "ping", "-n", "1", "-w", "500", ip_str,
                    stdout=_sp.DEVNULL, stderr=_sp.DEVNULL
                )
                await asyncio.wait_for(proc.wait(), timeout=2.0)
                return ip_str
            except Exception:
                return None

    # 排除网络号和广播
    targets = [str(ip) for ip in net.hosts()]
    # 并发扫
    raw = await asyncio.gather(*[_ping_one(ip) for ip in targets], return_exceptions=True)
    alive = [ip for ip in raw if ip and isinstance(ip, str)]
    return alive, {"scanned": len(targets), "alive": len(alive), "alive_list": alive}



def _get_local_ips() -> set:
    """V65d 任务 A: 拿本机所有 IPv4 地址"""
    import socket as _sk
    ips = set()
    try:
        ips.add(_sk.gethostbyname(_sk.gethostname()))
    except Exception:
        pass
    try:
        for info in _sk.getaddrinfo(_sk.gethostname(), None):
            ips.add(info[4][0])
    except Exception:
        pass
    return ips


def _local_machine_info():
    """【v149】本机网卡清单(IP+MAC), 用于设备列表的本机识别、MAC 补全与"我的电脑"合并
    返回 {"ips", "macs", "pairs": [{"ip","mac","iface","virtual"}], "primary_ip", "primary_mac"}; psutil 不可用返回 None
    """
    pairs = []
    ips = []
    macs = []
    _VIRT = ("tun", "tap", "wsl", "vethernet", "hyper-v", "virtual", "vpn", "loopback",
             "bluetooth", "meta", "radmin", "tailscale")
    try:
        import psutil
        for name, addrs in psutil.net_if_addrs().items():
            mac = ""
            v4 = []
            for a in addrs:
                fam = str(getattr(a, "family", ""))
                if fam in ("AF_LINK", "-1", "17") and getattr(a, "address", ""):
                    m = _norm_mac(a.address)
                    if m:
                        mac = m
                elif fam in ("AF_INET", "2") and getattr(a, "address", ""):
                    ip = a.address
                    if not ip.startswith(("127.", "169.254.", "198.18.", "198.19.")):
                        v4.append(ip)
            for ip in v4:
                pairs.append({"ip": ip, "mac": mac, "iface": name, "virtual": any(v in name.lower() for v in _VIRT)})
                ips.append(ip)
                if mac and mac not in macs:
                    macs.append(mac)
    except Exception:
        return None
    primary_ip = ""
    try:
        import socket as _sk
        s = _sk.socket(_sk.AF_INET, _sk.SOCK_DGRAM)
        s.connect(("223.5.5.5", 53))
        primary_ip = s.getsockname()[0]
        s.close()
    except Exception:
        pass
    if not primary_ip:
        for p in pairs:
            if not p.get("virtual"):
                primary_ip = p["ip"]
                break
        if not primary_ip and pairs:
            primary_ip = pairs[0]["ip"]
    primary_mac = ""
    for p in pairs:
        if p["ip"] == primary_ip and p.get("mac"):
            primary_mac = p["mac"]
            break
    return {"ips": ips, "macs": macs, "pairs": pairs, "primary_ip": primary_ip, "primary_mac": primary_mac}


def _consolidate_local_devices(devices: list) -> list:
    """【v149】把本机的多块网卡合并成一行(主网卡 IP 作行内地址, 其余填入 extra_ips)
    解决"我的电脑"显示成两行(真网卡+WSL 虚拟网卡)与 MAC 偶发缺失导致的重复行
    """
    try:
        linfo = _local_machine_info() or {}
    except Exception:
        linfo = {}
    local_ips = set(linfo.get("ips") or [])
    local_macs = set(m for m in (linfo.get("macs") or []) if m)
    if not local_ips and not local_macs:
        return devices
    locals_all = []
    for d in devices:
        ip = d.get("ip", "")
        m = _norm_mac(d.get("mac", ""))
        if d.get("is_local") or (ip and ip in local_ips) or (m and m in local_macs):
            d["is_local"] = True
            locals_all.append(d)
    v4_locals = [d for d in locals_all if d.get("ip") and ":" not in d["ip"]]
    if len(locals_all) < 2 or not v4_locals:
        return devices
    primary = None
    p_ip = linfo.get("primary_ip") or ""
    for d in v4_locals:
        if d.get("ip") == p_ip:
            primary = d
            break
    if primary is None:
        primary = v4_locals[0]
    for d in locals_all:
        if d is primary:
            continue
        ip = d.get("ip", "")
        if ip and ":" in ip:
            vs = primary.setdefault("ipv6", [])
            if ip not in vs:
                vs.append(ip)
        elif ip:
            extra = primary.setdefault("extra_ips", [])
            if ip not in extra:
                extra.append(ip)
        for x in (d.get("extra_ips") or []):
            extra2 = primary.setdefault("extra_ips", [])
            if x not in extra2:
                extra2.append(x)
        for v in (d.get("ipv6") or []):
            vs2 = primary.setdefault("ipv6", [])
            if v not in vs2:
                vs2.append(v)
    if not _norm_mac(primary.get("mac", "")) and linfo.get("primary_mac"):
        primary["mac"] = linfo["primary_mac"]
    skip = set(id(d) for d in locals_all if d is not primary)
    out = []
    done = False
    for d in devices:
        if id(d) in skip:
            continue
        if d is primary:
            if not done:
                out.append(primary)
                done = True
            continue
        out.append(d)
    return out


def _split_benign_multi_mac(mac_ip_map: dict):
    """【v149】把"一MAC多IP"拆成 (本机多地址的正常项, 其余可疑项)
    本机网卡 MAC 且所有 IP 都是本机地址 → 正常(多地址); 其余交给上层按可疑处理
    """
    benign = {}
    suspicious = {}
    try:
        _li = _local_machine_info() or {}
        local_macs = set(_li.get("macs") or [])
        local_ips = set(_li.get("ips") or [])
    except Exception:
        local_macs, local_ips = set(), set()
    for mac, ips in (mac_ip_map or {}).items():
        ip_list = list(ips or [])
        if len(ip_list) <= 1:
            continue
        if mac in local_macs and all(x in local_ips for x in ip_list):
            benign[mac] = ip_list
        else:
            suspicious[mac] = ip_list
    return benign, suspicious


def _get_device_name(ip: str, mac: str = '') -> str:
    """v57 从设备别名账本读取名称。第二期将加入 OUI 厂商查询。
    V64 修复: 优先用 mac 作 key 查账本 (账本 key 是 MAC 不是 IP)
    V65d 任务 A: 本机 IP 默认名 “我的电脑”
    """
    try:
        names = load_device_names() if 'load_device_names' in globals() else {}
    except Exception:
        names = {}
    try:
        if mac and mac != '未知':
            mac_norm = mac.lower().replace('-', ':').strip()
            if mac_norm in names:
                return names[mac_norm]
    except Exception:
        pass
    # 【V65d 任务 A】本机未命名 → 返回“我的电脑”
    try:
        if ip in _get_local_ips():
            return '我的电脑'
    except Exception:
        pass
    return ip


async def matrix_heartbeat_loop():
    """
    延迟监控循环:每秒推送所有IP的实时延迟
    物理逻辑:从diag_state["active_matrix_ips"]取IP池,并发探测,广播结果
    使用diag_state["matrix_ws"]作为推送目标,支持客户端切换
    """
    import traceback
    loop_count = 0
    print("[矩阵心跳] 心跳循环启动")
    while diag_state["running_matrix"]:
        try:
            loop_count += 1
            # 【高频并发】精确计时:探测耗时 + 补偿等待
            start_tick = time.perf_counter()

            # 获取当前监控池
            ips = list(diag_state["active_matrix_ips"])
            if loop_count <= 1 or loop_count % 300 == 0:
                print(f"[矩阵心跳#{loop_count}] IP池: {len(ips)}个, ips={ips[:5]}")
            if not ips:
                await asyncio.sleep(1)
                continue

            # 【动态参数】读取用户设定的interval
            interval = diag_state.get("matrix_interval", 1.0)
            # 【修正】超时必须小于间隔,防止慢速包拖慢刷新频率
            timeout = min(diag_state.get("matrix_timeout", 0.5), interval * 0.9)
            if loop_count <= 1 or loop_count % 300 == 0:
                print(f"[矩阵心跳#{loop_count}] interval={interval}s, timeout={timeout}s")

            # 【物理并发双栈】每个IP同时探测v4和v6——对同一个物理节点双协议对账
            # 使用预解析缓存(matrix_dual_cache)，避免每轮调用arp/netsh
            tasks = []
            task_map = []
            dual_cache = diag_state.setdefault("matrix_dual_cache", {})
            is_first_round = (loop_count == 1)
            for ip in ips:
                # 【20260916 稳定性修复】字面 IP 直接判定栈, 不进 DNS 解析(避免 bogon/保留地址 getaddrinfo 永久挂起拖死整个循环)
                import ipaddress as _ipa
                _lit = None
                try:
                    _a = _ipa.ip_address(ip)
                    _lit = 'v6' if _a.version == 6 else 'v4'
                except ValueError:
                    _lit = None
                if _lit == 'v6':
                    dual_cache[ip] = (None, ip)
                elif _lit == 'v4':
                    # 【v147 修复 JMINNO"IP监控里 IPv6 全都没状态"】字面IPv4不再直接 (ip,None)：
                    # 先查路由追踪"双栈对焦"缓存(内存查表零成本)；每轮重查→追踪刷新后自动补上v6探针
                    # 【v147 红队[96] H2】只接受全局单播 2000::/3(首字符 2/3)，排除 fe80 链路本地与 fc00::/7 ULA、::1
                    _pair = (diag_state.get("traceroute_v4_to_v6", {}).get(ip) or "").lower()
                    _pair_ok = (':' in _pair) and (_pair[:1] in ('2', '3'))
                    # 【v147 红队[96] H1】配对 v6 连续失败≥5轮→停探该死地址，等路由追踪刷新出新配对再启用
                    _mf = diag_state.get("matrix_v6_fail", {}).get(ip)
                    if _pair_ok and _mf and _mf.get("pair") == _pair and int(_mf.get("n", 0)) >= 5:
                        dual_cache[ip] = (ip, None)
                    elif _pair_ok:
                        dual_cache[ip] = (ip, _pair)
                    elif ip not in dual_cache:
                        dual_cache[ip] = (ip, None)
                elif ip not in dual_cache:
                    # 【V67c 域名】首轮只存 v4；次轮起解析(带超时兜底)
                    if is_first_round:
                        dual_cache[ip] = (ip, None)
                    else:
                        try:
                            dual_cache[ip] = await asyncio.wait_for(asyncio.to_thread(resolve_dual_stack, ip), timeout=2.5)
                        except Exception:
                            dual_cache[ip] = (ip, None)
                # 【V67c 域名】已缓存条目如果 v6=None, 重查(带超时兜底)
                elif not is_first_round and dual_cache.get(ip) == (ip, None) and _lit is None:
                    try:
                        dual_cache[ip] = await asyncio.wait_for(asyncio.to_thread(resolve_dual_stack, ip), timeout=2.5)
                    except Exception:
                        pass
                v4, v6 = dual_cache[ip]
                _lan_key = _is_lan_ip(ip)   # 【20260920】内网目标(v4 键)= 首跳/网关, v6 配对也按内网只用 ICMP
                if v4:
                    tasks.append(intelligent_probe(v4, timeout=timeout, force_icmp=_lan_key))
                    task_map.append({"key": ip, "stack": "v4"})
                if v6 and v6 != v4:
                    tasks.append(intelligent_probe(v6, timeout=timeout, force_icmp=_lan_key))
                    task_map.append({"key": ip, "stack": "v6"})
                if not v6 and v4:
                    pass  # 只有v4，不探测v6
            results = await asyncio.gather(*tasks, return_exceptions=True)
            # 【20260916】单探针异常兜底为 timeout, 不让一个坏目标掀翻整轮轮询
            results = ['timeout' if isinstance(r, BaseException) else r for r in results]
            if loop_count <= 1 or loop_count % 300 == 0:
                print(f"[矩阵心跳#{loop_count}] 探测完成, tasks={len(results)}个")

            # 计算实际探测耗时
            probe_elapsed = time.perf_counter() - start_tick
            latency_dict = {}
            dual_stack_latency = {}  # 每个IP的双栈延迟 {ip: {"v4": ms, "v6": ms, "ipv4": str, "ipv6": str}}
            for i, (probed_ip, ms) in enumerate(results):
                entry = task_map[i]
                master_key = entry["key"]
                stack = entry["stack"]
                # 【v147 红队[96] H1】v6 连续失败计数：失败累加(≥5轮停探该死地址)，成功清零
                if stack == "v6":
                    _mf = diag_state.setdefault("matrix_v6_fail", {})
                    _is_bad = (ms == "timeout") or (not isinstance(ms, (int, float))) or (isinstance(ms, (int, float)) and ms <= 0)
                    _pair_now = (dual_cache.get(master_key) or (None, None))[1]
                    if _is_bad:
                        _mf[master_key] = {"pair": _pair_now, "n": int((_mf.get(master_key) or {}).get("n", 0)) + 1}
                    else:
                        _mf[master_key] = {"pair": _pair_now, "n": 0}
                # 单栈键：给前端兼容
                latency_dict[probed_ip] = ms
                # 双栈键
                if master_key not in dual_stack_latency:
                    v4_addr, v6_addr = dual_cache.get(master_key, (None, None))
                    dual_stack_latency[master_key] = {"v4": None, "v6": None, "ipv4": v4_addr or "无", "ipv6": v6_addr or ""}
                dual_stack_latency[master_key][stack] = ms

            # 更新全局状态
            diag_state["matrix_latency"] = latency_dict

            # 【WebSocket广播】推送matrix_latency数据包 + 用户自定义pillars
            gateway_ip = diag_state.get("matrix_gateway")
            targets = diag_state.get("matrix_targets", {})

            # 【五柱定位】优先使用用户自定义目标
            pillars = {
                "local": targets.get("local") or gateway_ip or "192.168.1.1",
                "modem": targets.get("modem") or "",  # 用户可设置,空则跳过
                "domestic": targets.get("domestic") or "223.5.5.5",
                "overseas": targets.get("overseas") or targets.get("proxy") or "8.8.8.8",
                "custom": targets.get("custom") or ""  # 用户可设置,空则跳过
            }

            # 【虚拟网关穿透】如果local是198.18,强制替换为真实网关
            if pillars["local"] and pillars["local"].startswith("198.18."):
                pillars["local"] = get_physical_gateway(pillars["local"])
                print(f"[五柱穿透] 198.18虚拟网关 → {pillars['local']}")

            current_ws = diag_state.get("matrix_ws")
            if current_ws:
                await current_ws.send_json({
                    "type": "matrix_latency",
                    "data": latency_dict,
                    "pillars": pillars,
                    "dual_stack": dual_stack_latency
                })

            # 【补偿计时】扣除探测耗时,确保频率绝对稳定
            wait_time = max(0.01, interval - probe_elapsed)
            await asyncio.sleep(wait_time)

        except asyncio.CancelledError:
            # 【物理静默】任务取消时正常退出,不报错不断连
            print("[矩阵心跳] 任务已取消,平滑下线")
            return

        except Exception as e:
            print(f"[矩阵心跳异常] {e}")
            traceback.print_exc()
            await asyncio.sleep(2)


async def start_matrix_monitor(websocket: WebSocket):
    """启动延迟监控"""
    if diag_state["running_matrix"]:
        return

    diag_state["matrix_ws"] = websocket
    diag_state["running_matrix"] = True
    diag_state["matrix_task"] = asyncio.create_task(matrix_heartbeat_loop())


async def stop_matrix_monitor():
    """停止延迟监控"""
    diag_state["running_matrix"] = False
    if diag_state["matrix_task"]:
        diag_state["matrix_task"].cancel()
        try:
            await diag_state["matrix_task"]
        except asyncio.CancelledError:
            pass
        diag_state["matrix_task"] = None



async def async_check_link_stability(test_id="link_stability", progress_callback=None, targets=None):
    """链路波动示波器 - 三维节点TCP测距(预计1s)

    参数:
    - targets: 自定义探测目标 {local: IP, domestic: IP, proxy: IP}
    """
    try:
        import psutil
        # 【环境物理快照】采集瞬时的CPU和网络IO状态
        net_io = psutil.net_io_counters()
        cpu_usage = psutil.cpu_percent(interval=None)
        env_snapshot = {
            "cpu": cpu_usage,
            "bytes_sent": net_io.bytes_sent,
            "bytes_recv": net_io.bytes_recv,
            "timestamp": time.time()
        }

        if progress_callback:
            await progress_callback(0, "获取网关IP与锚点配置(预计1s)")

        # 【第一步】获取本地网关IP - 【修正】过滤虚拟网卡
        gateway_ip = None
        try:
            proc_gw = await _async_exec(
                "route", "print", "0.0.0.0",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout_gw, _ = await proc_gw.communicate()
            gw_output = stdout_gw.decode('gbk', errors='ignore')
            # 【修正】提取所有网关,按优先级筛选真实真实网关
            gw_matches = re.findall(r'0\.0\.0\.0\s+0\.0\.0\.0\s+(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})', gw_output)
            # 【黑名单】过滤虚拟网卡网段
            VIRTUAL_PREFIXES = ['26.', '169.254.', '100.64.', '198.18.', '192.168.56.', '192.168.137.', '10.0.2.']
            for gw_candidate in gw_matches:
                is_virtual = any(gw_candidate.startswith(prefix) for prefix in VIRTUAL_PREFIXES)
                if not is_virtual:
                    gateway_ip = gw_candidate
                    break  # 取第一个真实真实网关
            # 如果全是虚拟网关,降级取192.168.x.x或10.x.x.x
            if not gateway_ip and gw_matches:
                for gw_candidate in gw_matches:
                    if gw_candidate.startswith('192.168.') or gw_candidate.startswith('10.'):
                        gateway_ip = gw_candidate
                        break
        except Exception:
            pass

        if progress_callback:
            await progress_callback(30, "并发TCP握手探针测距...")

        # 【Gemini靶向参数注入】使用用户自定义目标IP,未指定则回退默认值
        # targets格式: {local: IP, domestic: IP, proxy: IP}
        # 【v148 20261008 自动端口】每个目标按端口列表依次尝试,第一个能连通的端口用来测距;
        # 本地网关优先 53(DNS 必开),国内优先 53 失败退 443/80,国际优先 443(53 常被运营商拦截)
        probes = {
            "local": {
                "name": "本地路由",
                "host": (targets and targets.get("local")) or gateway_ip or "192.168.1.1",
                "ports": [53, 443, 80],
                "timeout": 1.0
            },
            "domestic": {
                "name": "国内宽带",
                "host": (targets and targets.get("domestic")) or "223.5.5.5",
                "ports": [53, 443, 80],
                "timeout": 1.0
            },
            "overseas": {
                "name": "国际/代理",
                "host": (targets and (targets.get("overseas") or targets.get("proxy"))) or "8.8.8.8",
                "ports": [443, 53, 80],
                "timeout": 1.0
            }
        }

        # 【Gemini三路并发】asyncio.gather并行探测
        async def probe_tcp(key, probe):
            """单路TCP测距函数:按端口列表依次尝试,第一个能连通的端口用来测距"""
            last = "timeout"
            for port in probe["ports"]:
                try:
                    # 【高精度计时器】使用perf_counter,精度达纳秒级
                    start_time = time.perf_counter()
                    conn = asyncio.wait_for(
                        asyncio.open_connection(probe["host"], port),
                        timeout=probe["timeout"]
                    )
                    reader, writer = await conn
                    elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
                    writer.close()
                    await writer.wait_closed()
                    return (key, {
                        "ms": elapsed_ms,
                        "status": "ok" if elapsed_ms < 500 else "slow",
                        "ip": probe["host"],
                        "port": port
                    })
                except asyncio.TimeoutError:
                    last = "timeout"
                    continue
                except Exception as e:
                    last = str(e)[:50]
                    continue
            return (key, {"ms": None, "status": "timeout" if last == "timeout" else "error", "error": last, "ip": probe["host"]})

        # 【物理并发】三路同时探测,无串行等待
        probe_tasks = [probe_tcp(k, p) for k, p in probes.items()]
        probe_results = await asyncio.gather(*probe_tasks)
        results = dict(probe_results)  # 转换为字典格式

        if progress_callback:
            await progress_callback(70, "智能诊断与排障建议...")

        # 【第三步】智能判定排障建议
        local_ok = results.get("local", {}).get("status") == "ok"
        local_ms = results.get("local", {}).get("ms")
        domestic_ok = results.get("domestic", {}).get("status") == "ok"
        domestic_ms = results.get("domestic", {}).get("ms")
        overseas_ok = results.get("overseas", {}).get("status") == "ok"
        overseas_ms = results.get("overseas", {}).get("ms")

        # 延迟阈值判定
        local_bad = not local_ok or (local_ms and local_ms > 20)
        domestic_bad = not domestic_ok or (domestic_ms and domestic_ms > 100)
        overseas_bad = not overseas_ok or (overseas_ms and overseas_ms > 200)

        if local_bad:
            status = "error"
            msg = "本地网络异常"
            detail = (f"本地路由延迟 {local_ms}ms" if local_ms else "本地路由连接超时")
            fix_guide = "局域网拥堵或Wi-Fi信号极差!请重启本地路由器或插网线,无需怀疑运营商。"
        elif domestic_bad:
            status = "warning"
            msg = "运营商链路波动"
            detail = (f"国内节点延迟 {domestic_ms}ms" if domestic_ms else "国内节点连接超时")
            fix_guide = "运营商光纤链路故障或光猫瓶颈!如果是游戏掉线,属宽带线路背锅。"
        elif overseas_bad:
            status = "warning"
            msg = "国际/代理节点异常"
            detail = (f"国际节点延迟 {overseas_ms}ms" if overseas_ms else "国际节点连接超时")
            fix_guide = "典型的代理软件(VPN/加速器)节点宕机或被墙阻断!局域网与宽带一切健康,请更换软件节点。"
        else:
            status = "ok"
            msg = "链路稳定"
            detail = f"本地{local_ms}ms / 国内{domestic_ms}ms / 国际{overseas_ms}ms"
            fix_guide = "网络链路一切正常,延迟健康。"

        geek_data = {
            "local": {
                "ms": local_ms,
                "status": results.get("local", {}).get("status"),
                "ip": results.get("local", {}).get("ip", gateway_ip),
                "port": results.get("local", {}).get("port")
            },
            "domestic": {
                "ms": domestic_ms,
                "status": results.get("domestic", {}).get("status"),
                "ip": results.get("domestic", {}).get("ip", "223.5.5.5"),
                "port": results.get("domestic", {}).get("port")
            },
            "overseas": {
                "ms": overseas_ms,
                "status": results.get("overseas", {}).get("status"),
                "ip": results.get("overseas", {}).get("ip", "8.8.8.8"),
                "port": results.get("overseas", {}).get("port")
            },
            "gateway": gateway_ip,
            "estimated_time": "1s",
            "env_snapshot": env_snapshot
        }

        principle = "利用纯异步TCP三次握手(SYN/ACK),同时对本地网关、国内骨干、国际出口进行并发探针测距,通过多维延迟对比,精准物理定位断流与高延迟的故障节点。"
        result_data = {
            "status": status, "msg": msg, "detail": detail,
            "raw_data": geek_data, "fix_guide": fix_guide, "principle": principle
        }
        if progress_callback:
            await progress_callback(100, result_data["msg"])
        return result_data

    except Exception as e:
        result_data = {
            "status": "error", "msg": str(e), "raw_data": {"error": str(e)},
            "principle": "异常中断,未能完成链路测距。"
        }
        if progress_callback:
            await progress_callback(100, result_data["msg"])
        return result_data


def get_overall_health(results):
    """计算总体健康度"""
    if not results:
        return {"status": "ok", "msg": "无数据", "score": 100}

    score = 100
    msg = "网络健康"

    for test_id, r in results.items():
        if r.get("status") == "error":
            score -= 40
            msg = r.get("msg", "异常")
        elif r.get("status") == "warning":
            score -= 20
            if score > 80:
                msg = r.get("msg", "轻微异常")

    return {"status": "ok" if score >= 80 else "warning" if score >= 60 else "error", "msg": msg, "score": max(0, score)}


# P2.1 光猫只读接口：/net_diag/ont/*
try:
    from .ont.api import router as _ont_router
    net_diag_app.include_router(_ont_router, prefix="/ont")
except Exception as _e:
    print(f"[ONT] 接口挂载失败: {_e}")


# Plate注册信息
plate_info = PlateInfo(
    name="net_diag",
    display_name="网络诊断",
    description="检测广播风暴、网络环路、ARP欺骗",
    icon="fa-heartbeat",
    route_prefix="/net_diag",
    color="#ff9800",
    status="active",
    module="net_diag"
)

PlateRegistry.register(plate_info, net_diag_app)