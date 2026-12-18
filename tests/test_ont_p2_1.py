#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2.1 分类函数单元测试：mock HTML，不访问网络。"""

import os
import sys
import tempfile
import unittest

# 便携 Python 的 sys.path[0] 可能是 python312.zip；从项目根目录跑 unittest 时
# 必须自己把项目根加进来，否则 import plates 会失败。
# 【20261202 目录改造】plates/ 在 app/ 下，项目根只放开发资料。
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

# 必须在导入 plates.ont.store 之前设置，避免测试写到用户的 data/ont。
_TMP = tempfile.mkdtemp(prefix="jm-ont-test-")
os.environ["JM_ONT_DATA_DIR"] = _TMP

from plates.ont.classify import annotate_devices, classify_device
from plates.ont.probe import parse_http_document
from plates.ont.store import load_settings, save_settings, set_override


def make_probe(html, server="", scheme="http", port=80):
    p = parse_http_document(html, server=server, scheme=scheme, port=port)
    p["ok"] = True
    p["ts"] = 1.0
    return p


class OntClassifyTest(unittest.TestCase):
    def test_ont_page(self):
        html = ("<html><head><title>天翼宽带家庭网关</title></head>"
                "<body>GPON 接收光功率 -18.5 dBm LOID</body></html>")
        probe = make_probe(html, server="lighttpd")
        d = classify_device({"ip": "192.168.1.1", "mac": "d8:bb:c1:11:22:33"},
                            gateway_ip="192.168.1.1", probe=probe)
        self.assertEqual(d["device_type"], "ont")
        self.assertEqual(d["confidence"], "high")
        self.assertEqual(d["ont"]["mode"], "router")
        self.assertTrue(any("http.title" in x for x in d["type_evidence"]))

    def test_router_page(self):
        html = ("<html><head><title>TP-LINK 路由器</title></head>"
                "<body>无线设置 WAN 口</body></html>")
        probe = make_probe(html, server="Boa")
        d = classify_device({"ip": "192.168.1.1", "mac": "b0:25:aa:11:22:33"},
                            gateway_ip="192.168.1.1", probe=probe)
        self.assertEqual(d["device_type"], "router")
        self.assertNotEqual(d["device_type"], "ont")
        self.assertEqual(d["confidence"], "high")

    def test_unknown_page(self):
        html = "<html><head><title>Welcome</title></head><body>hello</body></html>"
        probe = make_probe(html, server="nginx")
        d = classify_device({"ip": "192.168.1.50", "mac": "00:11:22:33:44:55"},
                            gateway_ip="192.168.1.1", probe=probe)
        self.assertEqual(d["device_type"], "unknown")
        self.assertEqual(d["confidence"], "unknown")

    def test_oui_checked_prefixes(self):
        from plates.ont.oui import lookup_oui
        self.assertIn("H3C", lookup_oui("dc:65:55:aa:bb:cc"))
        self.assertIn("MSI", lookup_oui("d8:bb:c1:aa:bb:cc"))
        self.assertIn("ASUS", lookup_oui("48:5b:39:aa:bb:cc"))
        self.assertIn("华为", lookup_oui("00:e0:fc:aa:bb:cc"))

    def test_oui_only_gateway_is_not_ont(self):
        # 00:e0:fc 是 2026-11-20 macvendors 核对过的华为前缀；OUI 仍不能单独判 ont。
        d = classify_device({"ip": "192.168.1.1", "mac": "00:e0:fc:11:22:33"},
                            gateway_ip="192.168.1.1", probe=None)
        self.assertEqual(d["device_type"], "router")
        self.assertNotEqual(d["device_type"], "ont")
        self.assertTrue(d["ont"]["candidate"])

    def test_bridge_ont_is_medium(self):
        html = ("<html><head><title>GPON 光猫</title></head>"
                "<body>ONT 注册状态</body></html>")
        probe = make_probe(html, server="lighttpd")
        d = classify_device({"ip": "192.168.1.2", "mac": "d8:bb:c1:aa:bb:cc"},
                            gateway_ip="192.168.1.1", probe=probe)
        self.assertEqual(d["device_type"], "ont")
        self.assertEqual(d["confidence"], "medium")
        self.assertEqual(d["ont"]["mode"], "bridge")

    def test_annotate_and_manual_override(self):
        devices = [{"ip": "192.168.1.1", "mac": "d8:bb:c1:11:22:33"},
                   {"ip": "192.168.1.9", "mac": "00:11:22:33:44:55"}]
        annotate_devices(devices, gateway_ip="192.168.1.1")
        self.assertTrue(devices[0]["is_gateway"])
        self.assertEqual(devices[0]["device_type"], "router")
        self.assertTrue(set_override("00:11:22:33:44:55", "192.168.1.9", "ont"))
        annotate_devices(devices, gateway_ip="192.168.1.1")
        self.assertEqual(devices[1]["device_type"], "ont")
        self.assertEqual(devices[1]["type_override"], "ont")

    def test_switch_with_optical_module_is_switch(self):
        html = ("<html><head><title>交换机管理</title></head>"
                "<body>光模块状态</body></html>")
        probe = make_probe(html, server="nginx")
        d = classify_device({"ip": "192.168.50.55", "mac": "00:11:22:33:44:01",
                             "is_gateway": True, "oui_vendor": "思科"},
                            gateway_ip="192.168.50.1", probe=probe)
        self.assertEqual(d["device_type"], "switch")
        self.assertNotEqual(d["device_type"], "ont")

    def test_user_repro_switch_body_hits_optical(self):
        # 独立复核给的原复现：手动 body_hits=['光模块'] 也不能当 PON 硬证据。
        d = classify_device(
            {"ip": "192.168.50.55", "mac": "00:11:22:33:44:01",
             "is_gateway": True, "oui_vendor": "思科"},
            gateway_ip="192.168.50.1",
            probe={"http": {"ok": True, "title": "交换机管理",
                            "body_hits": ["光模块"], "server": "nginx"}, "ports": {}})
        self.assertEqual(d["device_type"], "switch")
        self.assertFalse(any("光模块" in x for x in d["type_evidence"]))

    def test_router_with_gpon_uplink_is_router(self):
        html = ("<html><head><title>AX3000 路由器</title></head>"
                "<body>支持 GPON/EPON 上行</body></html>")
        probe = make_probe(html, server="nginx")
        d = classify_device({"ip": "192.168.1.1", "mac": "b0:25:aa:11:22:33",
                             "is_gateway": True},
                            gateway_ip="192.168.1.1", probe=probe)
        self.assertEqual(d["device_type"], "router")
        self.assertNotEqual(d["device_type"], "ont")

    def test_router_with_sfp_module_is_router(self):
        html = ("<html><head><title>TL-WDR7660 路由器</title></head>"
                "<body>SFP 光模块状态</body></html>")
        probe = make_probe(html, server="nginx")
        d = classify_device({"ip": "192.168.1.1", "mac": "b0:25:aa:11:22:34",
                             "is_gateway": True},
                            gateway_ip="192.168.1.1", probe=probe)
        self.assertEqual(d["device_type"], "router")
        self.assertNotEqual(d["device_type"], "ont")

    def test_ont_with_pon_keywords_is_ont(self):
        html = ("<html><head><title>天翼宽带家庭网关</title></head>"
                "<body>GPON 接收光功率 -18.5 dBm LOID</body></html>")
        probe = make_probe(html, server="lighttpd")
        d = classify_device({"ip": "192.168.1.1", "mac": "d8:bb:c1:11:22:33",
                             "is_gateway": True},
                            gateway_ip="192.168.1.1", probe=probe)
        self.assertEqual(d["device_type"], "ont")
        self.assertEqual(d["confidence"], "high")

    def test_nongateway_switch_with_optical_module_is_switch(self):
        html = ("<html><head><title>交换机管理</title></head>"
                "<body>光模块状态</body></html>")
        probe = make_probe(html, server="nginx")
        d = classify_device({"ip": "192.168.50.56", "mac": "00:11:22:33:44:02",
                             "is_gateway": False, "oui_vendor": "思科"},
                            gateway_ip="192.168.50.1", probe=probe)
        self.assertEqual(d["device_type"], "switch")
        self.assertNotEqual(d["device_type"], "ont")

    def test_tr064_model_is_hard_evidence(self):
        html = ("<root><device><deviceType>urn:dslforum-org:device:InternetGatewayDevice:1</deviceType>"
                "<manufacturer>华为</manufacturer><modelName>HG8245</modelName></device></root>")
        probe = make_probe(html, server="lighttpd")
        d = classify_device({"ip": "192.168.1.1", "mac": "d8:bb:c1:11:22:33"},
                            gateway_ip="192.168.1.1", probe=probe)
        self.assertEqual(d["device_type"], "ont")
        self.assertTrue(any("tr064.model" in x for x in d["type_evidence"]))

    def test_igd_router_without_ont_model_is_not_ont(self):
        html = ("<root><device><deviceType>urn:dslforum-org:device:InternetGatewayDevice:1</deviceType>"
                "<manufacturer>华为</manufacturer><modelName>Router AX3</modelName></device></root>")
        probe = make_probe(html, server="lighttpd")
        d = classify_device({"ip": "192.168.1.1", "mac": "d8:bb:c1:11:22:33"},
                            gateway_ip="192.168.1.1", probe=probe)
        self.assertEqual(d["device_type"], "router")
        self.assertNotEqual(d["device_type"], "ont")

    def test_settings_defaults(self):
        st = load_settings()
        self.assertTrue(st["probe_gateway"])
        self.assertFalse(st["show_suspect"])
        save_settings({"probe_gateway": False, "show_suspect": True})
        st2 = load_settings()
        self.assertFalse(st2["probe_gateway"])
        self.assertTrue(st2["show_suspect"])


if __name__ == "__main__":
    unittest.main()
