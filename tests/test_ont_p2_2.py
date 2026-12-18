#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2.2 导出/迁移回归 + Bug 2/3/4 的接口级测试。"""

import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

# 【20261202 目录改造】plates/ 在 app/ 下，项目根只放开发资料。
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

_TMP = tempfile.mkdtemp(prefix="jm-ont-p22-test-")
os.environ["JM_ONT_DATA_DIR"] = _TMP

import plates.ont.api as api  # noqa: E402
import plates.ont.probe as probe  # noqa: E402
import plates.transfer as transfer  # noqa: E402
from plates.ont.classify import annotate_devices  # noqa: E402
from plates.ont.probe import parse_http_document  # noqa: E402
from plates.ont.store import set_override  # noqa: E402


def make_result(ip, mac, html, server="nginx", findings=None, ssid="ChinaNet-ABCD"):
    http = parse_http_document(html, server=server)
    http.update({"ok": True, "ts": time.time(), "ssid": ssid, "factory_ssid": True})
    return {
        "ok": True, "ip": ip, "mac": mac, "ts": time.time(),
        "http": http,
        "info": {"vendor": "华为", "model": "HG8245", "firmware": "V1",
                 "wan_type": "PPPoE", "ssid": ssid, "source": "tr064"},
        "security": {
            "findings": findings or [
                {"id": "ont.http.admin", "title": "管理页使用 HTTP", "severity": "low",
                 "evidence": "80 端口能打开管理页。", "fix": "改用 HTTPS。", "source": "observed"}
            ],
            "ports": {"23": False, "7547": False},
            "proxy_suspected": False,
            "control": {"ip": "192.168.50.254", "port": 50000, "ok": False, "ms": 800},
        },
    }


class OntP22Test(unittest.TestCase):
    def setUp(self):
        probe.PROBE_CACHE.clear()
        probe.reset_gateway_state()

    def test_manual_mark_list_and_popover_and_auto(self):
        ip, mac = "192.168.50.10", "d8:bb:c1:50:10:01"
        # 非网关设备，缓存里是一台 AX3000 路由器页面。
        probe._store_probe(ip, mac, make_result(
            ip, mac,
            "<html><head><title>AX3000 路由器</title></head><body>支持 GPON/EPON 上行</body></html>",
            server="nginx"))

        set_override(mac=mac, ip=ip, type_="ont")
        devices = [{"ip": ip, "mac": mac}]
        annotate_devices(devices, gateway_ip="192.168.50.1")
        self.assertEqual(devices[0]["device_type"], "ont")
        self.assertEqual(devices[0]["confidence"], "high")

        payload = api._device_payload(ip, mac, False, gateway_ip="192.168.50.1")
        self.assertEqual(payload["device_type"], "ont")
        self.assertEqual(payload["confidence"], "high")
        self.assertTrue(api._target_allowed(ip, mac, False, "192.168.50.1"))

        set_override(mac=mac, ip=ip, type_="auto")
        devices2 = [{"ip": ip, "mac": mac}]
        annotate_devices(devices2, gateway_ip="192.168.50.1")
        self.assertEqual(devices2[0]["device_type"], "router")
        payload2 = api._device_payload(ip, mac, False, gateway_ip="192.168.50.1")
        self.assertEqual(payload2["device_type"], "router")
        # 缓存还在，所以 /info 仍可打开；分类已回到自动结果。
        self.assertTrue(api._target_allowed(ip, mac, False, "192.168.50.1"))

    def test_override_allows_info_without_cache(self):
        ip, mac = "192.168.50.11", "d8:bb:c1:50:11:01"
        set_override(mac=mac, ip=ip, type_="ont")
        self.assertTrue(api._target_allowed(ip, mac, False, "192.168.50.1"))
        set_override(mac=mac, ip=ip, type_="auto")
        self.assertFalse(api._target_allowed(ip, mac, False, "192.168.50.1"))

    def test_validate_target_network_and_broadcast(self):
        for bad in ("192.168.50.255", "10.0.0.0"):
            with self.assertRaises(ValueError):
                api._validate_target(bad)
        self.assertEqual(api._validate_target("192.168.50.1"), "192.168.50.1")

    def test_proxy_control_skips_port_findings(self):
        servers, ports = [], []
        for _ in range(2):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(5)
            servers.append(srv)
            ports.append(srv.getsockname()[1])

            def accept_loop(s=srv):
                try:
                    while True:
                        c, _ = s.accept()
                        c.close()
                except Exception:
                    pass

            threading.Thread(target=accept_loop, daemon=True).start()
        old_pick, old_port, old_ssdp = (probe._pick_control_target,
                                        probe._pick_control_port, probe._ssdp_probe)
        try:
            probe._pick_control_target = lambda ip: ("127.0.0.1", ports[0])
            probe._pick_control_port = lambda exclude=None: ports[1]
            probe._ssdp_probe = lambda ip: False
            r = probe.probe_security("192.168.50.250", {})
        finally:
            probe._pick_control_target, probe._pick_control_port, probe._ssdp_probe = (
                old_pick, old_port, old_ssdp)
            for s in servers:
                s.close()
        self.assertTrue(r["proxy_suspected"])
        self.assertEqual(r["ports"], {"23": None, "7547": None})
        self.assertEqual(len(r["control"]["attempts"]), 2)
        self.assertTrue(all(a["ok"] for a in r["control"]["attempts"]))
        ids = [f["id"] for f in r["findings"]]
        self.assertIn("ont.ports.proxy", ids)
        self.assertNotIn("ont.telnet.lan", ids)
        proxy_finding = [f for f in r["findings"] if f["id"] == "ont.ports.proxy"][0]
        self.assertIn("未确认", proxy_finding["title"])

    def test_slow_proxy_120ms_is_detected(self):
        old_pick, old_port, old_tcp, old_ssdp = (probe._pick_control_target,
                                                 probe._pick_control_port,
                                                 probe._tcp_open_timed,
                                                 probe._ssdp_probe)
        try:
            probe._pick_control_target = lambda ip: ("127.0.0.1", 50001)
            probe._pick_control_port = lambda exclude=None: 50002
            probe._ssdp_probe = lambda ip: False

            def slow_tcp(ip, port, timeout=1.0):
                return True, 120

            probe._tcp_open_timed = slow_tcp
            r = probe.probe_security("192.168.50.250", {})
        finally:
            (probe._pick_control_target, probe._pick_control_port,
             probe._tcp_open_timed, probe._ssdp_probe) = (
                old_pick, old_port, old_tcp, old_ssdp)
        self.assertTrue(r["proxy_suspected"])
        self.assertEqual(r["ports"], {"23": None, "7547": None})
        self.assertEqual([a["ms"] for a in r["control"]["attempts"]], [120, 120])
        self.assertIn("ont.ports.proxy", [f["id"] for f in r["findings"]])

    def test_export_endpoint_headers_and_body(self):
        ip, mac = "192.168.50.2", "d8:bb:c1:50:02:01"
        probe._store_probe(ip, mac, make_result(
            ip, mac,
            "<html><head><title>天翼宽带家庭网关</title></head>"
            "<body>GPON 接收光功率 -18.5 dBm LOID</body></html>",
            server="lighttpd"))

        class Req:
            class C:
                host = "127.0.0.1"
            client = C()
            headers = {"x-jm-ont": "1", "origin": "", "host": ""}

        with patch.object(transfer, "is_localhost", return_value=True), \
                patch.object(transfer, "is_blacklisted", return_value=False), \
                patch.object(api, "_gateway_ip", return_value=ip), \
                patch.object(api, "_rate_limited", return_value=False):
            resp = asyncio.run(api.ont_export(Req(), ip=ip, mac=mac, manual="0", format="json"))
            resp_csv = asyncio.run(api.ont_export(Req(), ip=ip, mac=mac, manual="0", format="csv"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("attachment", resp.headers.get("content-disposition", ""))
        self.assertGreater(int(resp.headers.get("x-jm-ont-items", "0")), 0)
        body = resp.body.decode("utf-8")
        self.assertIn("jm.ont.export/1", body)
        self.assertNotIn("ChinaNet-ABCD", body)
        self.assertEqual(resp_csv.status_code, 200)
        self.assertTrue(resp_csv.body.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"ChinaNet-ABCD", resp_csv.body)

    def test_normal_control_keeps_port_findings(self):
        old_pick, old_tcp, old_ssdp = (probe._pick_control_target,
                                      probe._tcp_open_timed, probe._ssdp_probe)
        try:
            probe._pick_control_target = lambda ip: ("127.0.0.1", 1)
            probe._ssdp_probe = lambda ip: False

            def fake_tcp(ip, port, timeout=1.0):
                if port == 23:
                    return True, 2
                if port == 7547:
                    return False, 1
                return False, 1  # 对照组：拒绝/超时，正常网络

            probe._tcp_open_timed = fake_tcp
            r = probe.probe_security("192.168.50.250", {})
        finally:
            probe._pick_control_target, probe._tcp_open_timed, probe._ssdp_probe = old_pick, old_tcp, old_ssdp
        self.assertFalse(r["proxy_suspected"])
        self.assertEqual(r["ports"], {"23": True, "7547": False})
        ids = [f["id"] for f in r["findings"]]
        self.assertIn("ont.telnet.lan", ids)
        self.assertNotIn("ont.ports.proxy", ids)

    def test_ssid_title_mask_in_info_and_export(self):
        ip, mac = "192.168.50.3", "d8:bb:c1:50:03:01"
        title = "ChinaNet-ReviewCanary - 登录"
        probe._store_probe(ip, mac, make_result(
            ip, mac,
            "<html><head><title>%s</title></head><body>GPON LOID</body></html>" % title,
            server="lighttpd", ssid="ChinaNet-ReviewCanary"))

        class Req:
            class C:
                host = "127.0.0.1"
            client = C()
            headers = {"x-jm-ont": "1", "origin": "", "host": ""}

        with patch.object(transfer, "is_localhost", return_value=True), \
                patch.object(transfer, "is_blacklisted", return_value=False), \
                patch.object(api, "_gateway_ip", return_value=ip):
            info_resp = asyncio.run(api.ont_info(
                Req(), ip=ip, mac=mac, manual="1", force=""))
        info_text = json.dumps(info_resp, ensure_ascii=False)
        self.assertNotIn("ReviewCanary", info_text)
        self.assertIn("Chi***", info_text)

        data, _ = api._export_payload(ip, mac, False, gateway_ip=ip)
        export_text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn("ReviewCanary", export_text)
        self.assertNotIn("ChinaNet-ReviewCanary", export_text)
        self.assertIn("Chi***", export_text)
        # title/server/keywords 都要过同一层打码。
        pub_http = api._public_http(
            {"title": title, "server": title, "keywords": [title]},
            "ChinaNet-ReviewCanary")
        self.assertNotIn("ReviewCanary", json.dumps(pub_http, ensure_ascii=False))
        # 没有已知 SSID 时，前缀正则也能打掉。
        self.assertNotIn("ReviewCanary", api._mask_text(title))

    def test_export_payload_no_secrets(self):
        ip, mac = "192.168.50.1", "d8:bb:c1:50:01:01"
        probe._store_probe(ip, mac, make_result(
            ip, mac,
            "<html><head><title>天翼宽带家庭网关</title></head>"
            "<body>GPON 接收光功率 -18.5 dBm LOID</body></html>",
            server="lighttpd"))
        data, count = api._export_payload(ip, mac, False, gateway_ip=ip)
        self.assertIsNotNone(data)
        self.assertGreater(count, 0)
        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn("ChinaNet-ABCD", text)
        self.assertIn("Chi***CD", text)
        self.assertIn("不包含宽带账号", data["notice"])
        self.assertEqual(data["toolbox_version"], "2026.11.20-p2.2")
        for forbidden in ("password", "passwd", "account"):
            self.assertNotIn('"%s"' % forbidden, text)
        csv_bytes = api._export_csv(data)
        csv_text = csv_bytes.decode("utf-8-sig")
        self.assertNotIn("ChinaNet-ABCD", csv_text)
        self.assertIn("不包含宽带账号", csv_text)


if __name__ == "__main__":
    unittest.main()
