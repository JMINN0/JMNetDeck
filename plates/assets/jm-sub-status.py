#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成订阅页用的 status.json：流量、连接数、在线设备和归属地。

只读采集，不碰 sing-box 和 nginx。由 /etc/cron.d/jm-stats 每两分钟调用。
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

SUB_ROOT = Path("/var/www/sub")
_STATUS_FILES = sorted(SUB_ROOT.glob("*/status.json"))
STATUS = _STATUS_FILES[0] if _STATUS_FILES else (SUB_ROOT / "unknown" / "status.json")
SUB_DIR = STATUS.parent
STATE_DIR = Path("/var/lib/jm-sub")
TRAFFIC_STATE = STATE_DIR / "traffic.json"
SEEN_STATE = STATE_DIR / "seen.json"
MMDB = "/usr/share/GeoIP/dbip-city-lite.mmdb"

DEFAULT_TOTAL = 1073741824000
DEFAULT_EXPIRE = ""
DEFAULT_PROVIDER = ""
SEEN_WINDOW = 1800   # 30 分钟内连过的设备算“在线”


def iface():
    try:
        out = subprocess.run(["ip", "route", "get", "1.1.1.1"],
                             capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"\bdev\s+(\S+)", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    for name in os.listdir("/sys/class/net"):
        if name != "lo":
            return name
    return "eth0"


def counters(name):
    base = "/sys/class/net/%s/statistics/" % name
    try:
        return (int(open(base + "rx_bytes").read().strip()),
                int(open(base + "tx_bytes").read().strip()))
    except Exception:
        return 0, 0


def traffic():
    name = iface()
    rx, tx = counters(name)
    cur = rx + tx
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    last, acc = None, 0
    if TRAFFIC_STATE.exists():
        try:
            d = json.loads(TRAFFIC_STATE.read_text())
            last = int(d.get("last"))
            acc = int(d.get("acc", 0))
        except Exception:
            last = None
    if last is None:
        acc = cur
    elif cur >= last:
        acc += cur - last
    else:
        acc += cur
    try:
        TRAFFIC_STATE.write_text(json.dumps({"last": cur, "acc": acc}))
    except Exception:
        pass
    return acc, rx, tx


def live_connections(port=443):
    """指定端口上当前处于 ESTABLISHED 的连接数和来源 IP。"""
    try:
        out = subprocess.run(["ss", "-Htn", "state", "established"],
                             capture_output=True, text=True, timeout=8).stdout
    except Exception:
        return 0, []
    total = 0
    peers = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        # ss 在按状态过滤时可能省略状态列，从尾部取最稳：倒数第二是本地，最后是来源
        local, peer = parts[-2], parts[-1]
        if not local.endswith(":%d" % port):
            continue
        total += 1
        if peer.startswith("["):
            peer = peer[1:peer.index("]")] if "]" in peer else peer
        else:
            peer = peer.rsplit(":", 1)[0]
        if peer.startswith("::ffff:"):
            peer = peer[7:]
        peers.append(peer)
    uniq = []
    for p in peers:
        if p not in uniq:
            uniq.append(p)
    return total, uniq


def remember(peers):
    """记录每个来源 IP 最后一次出现的时刻，返回窗口内的设备列表。"""
    now = int(time.time())
    seen = {}
    if SEEN_STATE.exists():
        try:
            seen = json.loads(SEEN_STATE.read_text())
        except Exception:
            seen = {}
    norm = {}
    for ip, ts in seen.items():
        if ip.startswith("::ffff:"):
            ip = ip[7:]
        norm[ip] = max(int(ts), norm.get(ip, 0))
    seen = norm
    for ip in peers:
        seen[ip] = now
    fresh = {ip: ts for ip, ts in seen.items() if now - int(ts) <= SEEN_WINDOW}
    try:
        SEEN_STATE.write_text(json.dumps(fresh))
    except Exception:
        pass
    return sorted(fresh.items(), key=lambda kv: -int(kv[1]))


_readers = {}


def geo(ip):
    key = "v6" if ":" in ip else "v4"
    try:
        if key not in _readers:
            import geoip2.database
            _readers[key] = geoip2.database.Reader(MMDB, locales=["zh-CN", "en"])
        g = _readers[key].city(ip)
        bits = [g.country.name, g.subdivisions.most_specific.name, g.city.name]
        return "·".join([b for b in bits if b])
    except Exception:
        return ""


def _old_status():
    try:
        return json.loads(STATUS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _singbox_port():
    try:
        d = json.loads(Path("/etc/sing-box/config.json").read_text(encoding="utf-8"))
        for inbound in d.get("inbounds") or []:
            p = int(inbound.get("listen_port") or 0)
            if p > 0:
                return p
    except Exception:
        pass
    return 443


def main():
    old = _old_status()
    total = int(old.get("total") or DEFAULT_TOTAL)
    expire = old.get("expire") or DEFAULT_EXPIRE
    provider = old.get("provider") or DEFAULT_PROVIDER
    port = _singbox_port()
    used, rx, tx = traffic()
    conns, peers = live_connections(port)
    devices = remember(peers)

    shown = []
    for ip, _ts in devices:
        where = geo(ip)
        shown.append("%s %s" % (ip, where) if where else ip)

    data = {
        "total": total,
        "used": used,
        "remaining": max(0, total - used),
        "total_gb": round(total / 1073741824, 2),
        "used_gb": round(used / 1073741824, 3),
        "remaining_gb": round(max(0, total - used) / 1073741824, 2),
        "expire": expire,
        "provider": provider,
        "conns": conns,
        "ip_count": len(devices),
        "ips": shown,
        "window_min": SEEN_WINDOW // 60,
        "rx_bytes": rx,
        "tx_bytes": tx,
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    tmp = str(STATUS) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, STATUS)


if __name__ == "__main__":
    main()
