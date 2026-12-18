#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JMNetDeck · 网络体检扩展模块（2026-10-15 首版；同日并入 Gemini 4 审查修正）

修正记录（2026-10-15，对应 Gemini 4 审查意见）：
1. 全部网络请求与系统命令改为线程池执行（asyncio.to_thread），不再阻塞事件循环；
   subprocess 加 CREATE_NO_WINDOW，避免 pythonw 模式下闪黑窗。
2. DNS 劫持判据不再用"前几个 IP 完全相等"（CDN 轮询会误报），改成
   "与全部公共 DNS 的结果没有任何重合"才提示人工看，并保留保留地址、全静默两类硬判据。
3. 机房特征关键词收窄，删掉 communication、network、llc、inc、ltd、technolog，
   避免把家宽运营商误判成机房。

三件套：DNS 泄露与劫持 / 梯子出口质量 / 外网站点连通性。只依赖标准库。
"""
import asyncio
import json
import os
import re
import socket
import struct
import subprocess
import time
import urllib.error
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JMNetToolbox/1.0"}
CN_PUBLIC_DNS = ["223.5.5.5", "119.29.29.29", "114.114.114.114"]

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



async def _progress(cb, pct, msg):
    if cb:
        try:
            await cb(pct, msg)
        except Exception:
            pass


def _dns_query_sync(server, domain, timeout=2.0):
    """最小 DNS A 记录查询（原生 UDP），返回 (rcode, [ips]) 或 None"""
    try:
        import random
        tid = random.randint(1, 65535)
        pkt = struct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0)
        for part in domain.split("."):
            pkt += bytes([len(part)]) + part.encode("ascii")
        pkt += b"\x00" + struct.pack("!HH", 1, 1)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        try:
            s.sendto(pkt, (server, 53))
            data, _ = s.recvfrom(1024)
        finally:
            s.close()
        if len(data) < 12:
            return None
        rid, flags, qd, an, _ns, _ar = struct.unpack("!HHHHHH", data[:12])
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
            _atype, _acls, _attl, _alen = struct.unpack("!HHIH", data[pos:pos + 10])
            pos += 10
            if _atype == 1 and _alen == 4 and pos + 4 <= len(data):
                ips.append(".".join(str(b) for b in data[pos:pos + 4]))
            pos += _alen
        return (rcode, ips)
    except Exception:
        return None


async def _dns_query(server, domain, timeout=2.0):
    return await asyncio.to_thread(_dns_query_sync, server, domain, timeout)


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(262144).decode("utf-8", "ignore")


def _http_json(url, timeout=8):
    try:
        return json.loads(_http_get(url, timeout))
    except Exception:
        return None


async def _http_get_async(url, timeout=8):
    return await asyncio.to_thread(_http_get, url, timeout)


async def _http_json_async(url, timeout=8):
    return await asyncio.to_thread(_http_json, url, timeout)


def _system_dns_servers():
    """从 ipconfig /all 读本机 IPv4 DNS 服务器（最多 4 个）"""
    servers = []
    try:
        out = _run(
            "ipconfig /all", shell=True, capture_output=True, timeout=10,
        )
        txt = out.stdout.decode("gbk", errors="ignore")
        lines = txt.splitlines()
        for i, line in enumerate(lines):
            if ("DNS 服务器" in line) or ("DNS Servers" in line):
                for c in re.findall(r"\d+\.\d+\.\d+\.\d+", line):
                    if c not in servers:
                        servers.append(c)
                for j in range(i + 1, min(i + 3, len(lines))):
                    s2 = lines[j].strip()
                    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", s2):
                        if s2 not in servers:
                            servers.append(s2)
                    elif s2:
                        break
    except Exception:
        pass
    return servers[:4]


# ============ 1. DNS 泄露与劫持检测 ============

async def perform_dns_audit(progress=None):
    principle = ("用多台解析器交叉对照同一个域名的解析结果，找出被篡改或拦截的痕迹；"
                 "再用 edns 回显服务查看目标侧实际看到的递归服务器，评估查询路径落在哪里。"
                 "本检测只报告事实和位置，不做打分。")
    await _progress(progress, 5, "读取本机 DNS 配置...")
    sys_dns = await asyncio.to_thread(_system_dns_servers)

    servers = []
    for s in sys_dns + CN_PUBLIC_DNS:
        if s not in servers:
            servers.append(s)

    # TUN/代理接管自检：向保留地址 192.0.2.1 发查询，正常环境不应有应答
    tun_hijack = False
    r_probe = await _dns_query("192.0.2.1", "www.qq.com", timeout=1.5)
    if r_probe is not None:
        tun_hijack = True

    domains = ["www.qq.com", "www.google.com"]
    matrix = {}
    total = len(domains) * len(servers)
    done = 0
    for dom in domains:
        matrix[dom] = {}
        results = await asyncio.gather(*[_dns_query(s, dom, timeout=2.0) for s in servers])
        for s, r in zip(servers, results):
            done += 1
            await _progress(progress, 15 + int(done / max(1, total) * 45), f"对照解析 {done}/{total}")
            if r is None:
                matrix[dom][s] = {"ok": False, "note": "无响应", "ips": []}
            else:
                rcode, ips = r
                if rcode == 0:
                    matrix[dom][s] = {"ok": True, "rcode": 0, "ips": ips[:8]}
                elif rcode == 3:
                    matrix[dom][s] = {"ok": False, "rcode": 3, "note": "NXDOMAIN", "ips": []}
                else:
                    matrix[dom][s] = {"ok": False, "rcode": rcode, "note": f"rcode={rcode}", "ips": []}

    await _progress(progress, 65, "查看出口侧递归服务器（edns 回显）...")
    edns = await _http_json_async("https://edns.ip-api.com/json", 10)
    egress = await _http_json_async("https://api.ipify.org?format=json", 8)
    egress_ip = (egress or {}).get("ip", "")
    resolver_ip = ((edns or {}).get("dns") or {}).get("ip", "")
    resolver_geo = ((edns or {}).get("dns") or {}).get("geo", "")

    await _progress(progress, 85, "汇总体检结论...")
    findings = []
    for dom in domains:
        row = matrix[dom]
        pub_union = set()
        for s in CN_PUBLIC_DNS:
            pub_union.update(row.get(s, {}).get("ips") or [])
        for s in sys_dns:
            ans = row.get(s, {})
            ips = set(ans.get("ips") or [])
            # 【20261015 修】不再用"前几个 IP 完全相等"判劫持（CDN 轮询会误报）；
            # 改成"与全部公共 DNS 的结果没有任何重合"才提示人工看
            if ips and pub_union and not (ips & pub_union):
                findings.append(f"本机 DNS({s}) 解析 {dom} 的结果 {sorted(ips)[:2]} "
                                f"与公共 DNS 的结果没有任何重合，可能被重定向，需要人工看一眼")
            for ip in sorted(ips):
                if ip.startswith(("0.", "127.")):
                    findings.append(f"本机 DNS({s}) 把 {dom} 解析到 {ip}（保留地址），疑似被拦截或篡改")
                if ip.startswith(("198.18.", "198.19.")):
                    findings.append(f"本机 DNS({s}) 把 {dom} 解析到 {ip}：这是代理软件 fake-IP 网段，属于代理环境现象，不是劫持")

    sys_ok = any(matrix[dom].get(s, {}).get("ok") for dom in domains for s in sys_dns)
    if sys_dns and not sys_ok:
        findings.append("本机配置的 DNS 全部没有正常应答，建议检查路由器 DNS 设置或代理软件的 DNS 配置")

    if tun_hijack:
        findings.append("检测到本机 UDP 53 端口被代理/TUN 接管（向保留地址 192.0.2.1 发查询也能收到应答），"
                        "解析对照结果只作参考；要精确对照请暂时退出代理再测")

    if resolver_ip:
        leak_note = f"出口侧看到这次查询的来源递归服务器是 {resolver_ip}"
        if resolver_geo:
            leak_note += f"（{resolver_geo}）"
        if ("China" in resolver_geo) or ("中国" in resolver_geo):
            leak_note += "；解析路径落在国内递归上，对常见泄露测试工具而言会显示为本地来源，是否算泄露取决于你的分流方式"
        findings.append(leak_note)

    # 硬判据：保留地址、被拦截、DNS 全静默；其余（重合度、fake-IP、TUN、回显）只做信息项
    hard = [f for f in findings if any(k in f for k in ("篡改", "拦截", "全部没有正常应答"))]
    if hard:
        status = "warning"
        msg = "DNS 体检发现需要处理的项目"
        detail = "；".join(hard[:3])
    else:
        status = "ok"
        msg = "DNS 体检完成，没有发现明显异常"
        detail = "；".join(findings[:3]) if findings else "系统 DNS 应答正常，多解析器结果一致"

    raw = {
        "system_dns": sys_dns,
        "matrix": matrix,
        "tun_hijack": tun_hijack,
        "egress_ip": egress_ip,
        "resolver_ip": resolver_ip,
        "resolver_geo": resolver_geo,
        "findings": findings,
    }
    fix = "如果发现系统 DNS 与公共 DNS 结果对不上，可以先把路由器或本机的 DNS 换成可信的公共 DNS（如 223.5.5.5），再复测对照。"
    await _progress(progress, 100, msg)
    return {"status": status, "msg": msg, "detail": detail, "raw_data": raw, "fix_guide": fix, "principle": principle}


# ============ 2. 梯子出口质量体检 ============

async def perform_proxy_audit(progress=None):
    principle = ("对照 ping0 一类质检站的常见项目：出口 IP、归属地、ASN、运营商、机房/家宽特征、"
                 "代理与风控标记。风控值和共享度属于各家私有数据库，这里用公开数据源与公开规则估算，结果是估算值。")
    await _progress(progress, 10, "获取当前出口 IP...")
    egress = await _http_json_async("https://api.ipify.org?format=json", 8) or {}
    ip = egress.get("ip", "")
    if not ip:
        who0 = await _http_json_async("https://ipwho.is/", 8) or {}
        ip = who0.get("ip", "")
    if not ip:
        await _progress(progress, 100, "拿不到出口 IP")
        return {"status": "error", "msg": "拿不到出口 IP，当前网络可能不通",
                "detail": "查询接口 api.ipify.org 和 ipwho.is 都没有返回", "raw_data": {},
                "fix_guide": "先确认这台机器能上网，再重新测。", "principle": principle}

    await _progress(progress, 40, f"查询 {ip} 的归属与标记...")
    who = await _http_json_async(f"https://ipwho.is/{ip}", 8) or {}
    flags = await _http_json_async(
        f"http://ip-api.com/json/{ip}?fields=status,country,regionName,city,isp,org,as,mobile,proxy,hosting&lang=zh-CN",
        8) or {}
    rdns = ""
    try:
        rdns = await asyncio.to_thread(lambda: socket.gethostbyaddr(ip)[0])
    except Exception:
        rdns = ""

    await _progress(progress, 70, "看第三方风险分（能取到就取）...")
    scam = ""
    try:
        txt = await _http_get_async(f"https://scamalytics.com/ip/{ip}", 8)
        m = re.search(r"[Ff]raud [Ss]core[^0-9]{0,30}(\d+)", txt)
        if m:
            scam = m.group(1)
    except Exception:
        scam = ""

    conn = who.get("connection") or {}
    asn = conn.get("asn") or flags.get("as") or ""
    isp = conn.get("isp") or flags.get("isp") or ""
    org = conn.get("org") or flags.get("org") or ""
    country = who.get("country") or flags.get("country") or ""
    city = who.get("city") or flags.get("city") or ""
    region = who.get("region") or flags.get("regionName") or ""
    host = flags.get("hosting")
    prox = flags.get("proxy")

    lower = (org + " " + isp).lower()
    # 【20261015 修】关键词收窄：删掉 communication、network、llc、inc、ltd、technolog，
    # 避免把家宽运营商（名称里常含这些词）误判成机房
    idc_kw = ("cloud", "datacenter", "data center", "hosting", "server", "vps")
    looks_idc = bool(host) if isinstance(host, bool) else any(k in lower for k in idc_kw)

    risks = []
    if prox is True:
        risks.append("公开库把该 IP 标记为代理/VPN")
    if isinstance(scam, str) and scam.isdigit() and int(scam) >= 50:
        risks.append(f"第三方风险分偏高（{scam}/100）")
    if looks_idc:
        risks.append("机房/数据中心特征明显，部分流媒体和 AI 网站可能触发风控")

    if risks:
        status = "warning"
        msg = "出口 IP 体检完成：有风控相关提示"
        detail = "；".join(risks[:3])
    else:
        status = "ok"
        msg = "出口 IP 体检完成：没有明显的风控提示"
        detail = "归属和运营商特征都正常"

    geo_line = " ".join([x for x in (country, region, city) if x])
    raw = {"ip": ip, "geo": geo_line, "asn": asn, "isp": isp, "org": org, "rdns": rdns,
           "hosting": host, "proxy_flag": prox, "scamalytics_score": scam,
           "looks_idc": looks_idc, "risks": risks}
    fix = "被平台风控挡住的场景（流媒体、AI 网站），优先换出口质量更好的节点，或在客户端里对这些站点单独指定节点。"
    await _progress(progress, 100, msg)
    return {"status": status, "msg": msg, "detail": detail, "raw_data": raw, "fix_guide": fix, "principle": principle}


# ============ 3. 外网站点连通性巡检 ============

SITE_LIST = [
    ("YouTube", "https://www.youtube.com/"),
    ("YouTube 图片 CDN", "https://i.ytimg.com/generate_204"),
    ("X / Twitter", "https://x.com/"),
    ("ChatGPT", "https://chatgpt.com/"),
    ("Claude", "https://claude.ai/"),
    ("Gemini", "https://gemini.google.com/"),
    ("Google AI Studio", "https://aistudio.google.com/"),
    ("Grok", "https://grok.com/"),
    ("DeepSeek", "https://chat.deepseek.com/"),
    ("GitHub", "https://github.com/"),
    ("Google 204（基础连通）", "https://www.gstatic.com/generate_204"),
]


async def _probe_one(name, url, timeout=10):
    def _do():
        req = urllib.request.Request(url, headers=UA)
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return {"code": getattr(r, "status", 200), "ms": int((time.time() - t0) * 1000), "err": ""}
        except urllib.error.HTTPError as e:
            return {"code": e.code, "ms": int((time.time() - t0) * 1000), "err": "http"}
        except Exception as e:
            return {"code": 0, "ms": int((time.time() - t0) * 1000), "err": type(e).__name__}
    r = await asyncio.to_thread(_do)
    r["name"] = name
    r["url"] = url
    return r


async def perform_site_matrix(progress=None):
    principle = ("对常用外网站点逐个发起 HTTPS 请求，记录响应码和耗时；"
                 "403/429 属于“网站可达但拒绝机器人”，与“连不上”分开统计。")
    sem = asyncio.Semaphore(4)
    done = 0

    async def run(name, url):
        nonlocal done
        async with sem:
            r = await _probe_one(name, url)
            done += 1
            await _progress(progress, int(done / len(SITE_LIST) * 90), f"[{done}/{len(SITE_LIST)}] {name}")
            return r

    results = await asyncio.gather(*[run(n, u) for n, u in SITE_LIST])
    ok, limited, fail = [], [], []
    for r in results:
        c = r["code"]
        if 0 < c < 400:
            ok.append(r)
        elif c in (401, 403, 405, 429):
            limited.append(r)
        else:
            fail.append(r)

    if len(fail) >= 3:
        status = "error"
        msg = f"有 {len(fail)} 个站点连不上"
    elif fail:
        status = "warning"
        msg = f"大部分站点通，{len(fail)} 个站点失败"
    else:
        status = "ok"
        msg = f"{len(ok)} 个站点可访问，{len(limited)} 个可达但被风控或限流"

    parts = []
    for r in fail:
        parts.append(f"{r['name']} 失败（{r['err'] or '无响应'}）")
    for r in limited:
        parts.append(f"{r['name']} 可达（状态码 {r['code']}）")
    for r in ok:
        if r["ms"] > 4000:
            parts.append(f"{r['name']} 偏慢（{r['ms']} ms）")
    detail = "；".join(parts[:5]) if parts else "全部目标正常"

    summary = [{"name": r["name"], "url": r["url"], "code": r["code"], "ms": r["ms"], "err": r["err"]} for r in results]
    fix = ("个别站点失败时，先在这个站点上重测一次；持续失败就检查客户端的分流规则有没有漏掉这个域名，"
           "或者在出口体检里看看当前节点是不是被该平台风控。")
    await _progress(progress, 100, msg)
    return {"status": status, "msg": msg, "detail": detail, "raw_data": {"sites": summary}, "fix_guide": fix,
            "principle": principle}
