# -*- coding: utf-8 -*-
"""按本机当前的 IP 重新签发服务器证书。

背景：
    data/tls/jm-server.crt 的 SAN 里写死了签发时的 IP。
    换网络、换机器、DHCP 换地址之后，手机上访问就会报「证书与网站名不符」。
    以前的处理办法是手工用 openssl 重签，换一台机器就得重来一次。

这个工具做的事：
    1. 读出本机所有可用的 IPv4/IPv6 地址（跳过环回、链路本地、虚拟网卡）
    2. 用已有的 CA（jm-ca.key / jm-ca.crt）重签服务器证书，SAN 覆盖这些地址
    3. 写回 data/tls/，先备份旧的
    4. 验证新证书能正常加载、SAN 包含当前主 IPv4

用法：
    python tools/renew_tls_for_current_ip.py            # 只检查，打印会写什么
    python tools/renew_tls_for_current_ip.py --apply    # 实际重签
    python tools/renew_tls_for_current_ip.py --apply --restart   # 重签后提示重启

依赖：cryptography（项目已装，paramiko 依赖它）
"""
import argparse
import datetime
import ipaddress
import os
import shutil
import socket
import ssl
import sys
from pathlib import Path

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
except ImportError:
    print('缺少 cryptography，请先安装：python -m pip install cryptography')
    sys.exit(2)

ROOT = Path(__file__).resolve().parent.parent
TLS_DIR = ROOT / 'data' / 'tls'
CERT = TLS_DIR / 'jm-server.crt'
KEY = TLS_DIR / 'jm-server.key'
CA_CERT = TLS_DIR / 'jm-ca.crt'
CA_KEY = TLS_DIR / 'jm-ca.key'


def set_tls_dir(path):
    """允许指定别的 tls 目录，方便在副本上验证。"""
    global TLS_DIR, CERT, KEY, CA_CERT, CA_KEY
    TLS_DIR = Path(path)
    CERT = TLS_DIR / 'jm-server.crt'
    KEY = TLS_DIR / 'jm-server.key'
    CA_CERT = TLS_DIR / 'jm-ca.crt'
    CA_KEY = TLS_DIR / 'jm-ca.key'

# 这些网段上的地址不给手机用，写进 SAN 只会让证书更乱
SKIP_PREFIXES = ('127.', '169.254.', '0.')


def local_addresses():
    """收集本机可用的地址。返回 (ipv4 列表, ipv6 列表)。"""
    v4, v6 = [], []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            fam, _, _, _, sockaddr = info
            addr = sockaddr[0]
            if fam == socket.AF_INET:
                if addr.startswith(SKIP_PREFIXES):
                    continue
                if addr not in v4:
                    v4.append(addr)
            elif fam == socket.AF_INET6:
                addr = addr.split('%')[0]  # 去掉 zone id
                if addr in ('::1',) or addr.startswith('fe80'):
                    continue
                if addr not in v6:
                    v6.append(addr)
    except OSError:
        pass

    # 补上默认路由出去的源地址，这个才是别人真正连过来的地址
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(('223.5.5.5', 53))
        primary = s.getsockname()[0]
        s.close()
        if primary.startswith(SKIP_PREFIXES) is False and primary not in v4:
            v4.insert(0, primary)
    except OSError:
        pass

    return v4, v6


def primary_ipv4(v4):
    """默认路由走的那个地址，没有就取第一个。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(('223.5.5.5', 53))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return v4[0] if v4 else None


def current_san():
    """读现有证书的 SAN，读不到返回 None。"""
    if not CERT.is_file():
        return None
    try:
        info = ssl._ssl._test_decode_cert(str(CERT))
        return info.get('subjectAltName') or ()
    except Exception:
        return None


def san_has(san, ip):
    if not san:
        return False
    for kind, value in san:
        if kind == 'IP Address':
            try:
                if ipaddress.ip_address(value) == ipaddress.ip_address(ip):
                    return True
            except ValueError:
                continue
    return False


def build_cert(v4, v6):
    """用 CA 重签服务器证书。"""
    ca_cert = x509.load_pem_x509_certificate(CA_CERT.read_bytes())
    ca_key = serialization.load_pem_private_key(CA_KEY.read_bytes(), password=None)

    if KEY.is_file():
        srv_key = serialization.load_pem_private_key(KEY.read_bytes(), password=None)
    else:
        srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    # SAN：本机名 + localhost + 所有地址
    alt = [
        x509.DNSName('localhost'),
        x509.DNSName(socket.gethostname()),
        x509.IPAddress(ipaddress.ip_address('127.0.0.1')),
        x509.IPAddress(ipaddress.ip_address('::1')),
    ]
    for ip in v4:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(ip)))
        except ValueError:
            pass
    for ip in v6:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(ip)))
        except ValueError:
            pass

    # 去重，保持顺序
    seen = set()
    uniq = []
    for a in alt:
        k = str(a.value)
        if k in seen:
            continue
        seen.add(k)
        uniq.append(a)

    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'JM Toolbox')])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName(uniq), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False)
    )
    cert = builder.sign(ca_key, hashes.SHA256())
    return cert, srv_key


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true', help='实际写入（默认只检查）')
    ap.add_argument('--restart', action='store_true', help='写完提示需要重启后端')
    ap.add_argument('--tls-dir', metavar='DIR',
                    help='指定 tls 目录（默认 项目/data/tls），用于在副本上验证')
    args = ap.parse_args()

    if args.tls_dir:
        set_tls_dir(args.tls_dir)

    print('项目目录: %s' % ROOT)
    print('证书目录: %s' % TLS_DIR)
    print('')

    if not CA_CERT.is_file() or not CA_KEY.is_file():
        print('缺少 CA 文件，无法重签：')
        print('  %s  %s' % (CA_CERT, '有' if CA_CERT.is_file() else '缺'))
        print('  %s  %s' % (CA_KEY, '有' if CA_KEY.is_file() else '缺'))
        print('')
        print('需要先用 openssl 生成一套 CA，或从备份恢复 data/tls/ 目录。')
        return 2

    v4, v6 = local_addresses()
    print('本机 IPv4: %s' % (', '.join(v4) if v4 else '无'))
    print('本机 IPv6: %s' % (', '.join(v6) if v6 else '无'))
    primary = primary_ipv4(v4)
    print('主地址:   %s' % (primary or '未知'))
    print('')

    san = current_san()
    if san is None:
        print('现有证书: 不存在或读不出来')
        need = True
    else:
        print('现有证书 SAN:')
        for kind, value in san:
            print('   %-12s %s' % (kind, value))
        missing = [ip for ip in ([primary] if primary else []) if not san_has(san, ip)]
        if missing:
            print('')
            print('缺这些地址: %s' % ', '.join(missing))
            need = True
        else:
            print('')
            print('当前主地址已在 SAN 里，不需要重签。')
            need = False

    if not args.apply:
        print('')
        print('这是检查模式。加 --apply 实际重签。')
        return 0

    if not need:
        return 0

    print('')
    print('=== 重签 ===')
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = TLS_DIR / ('_backup-' + stamp)
    backup.mkdir(parents=True, exist_ok=True)
    for f in (CERT, KEY):
        if f.is_file():
            shutil.copy2(f, backup / f.name)
    print('旧证书已备份到 %s' % backup)

    cert, srv_key = build_cert(v4, v6)
    CERT.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    KEY.write_bytes(srv_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption()))
    print('已写入 %s' % CERT)
    print('已写入 %s' % KEY)

    # 立刻验证新证书能被 ssl 模块加载
    print('')
    print('=== 验证 ===')
    try:
        info = ssl._ssl._test_decode_cert(str(CERT))
        new_san = info.get('subjectAltName') or ()
        print('新证书 SAN:')
        for kind, value in new_san:
            print('   %-12s %s' % (kind, value))
        if primary and san_has(new_san, primary):
            print('')
            print('主地址 %s 已在 SAN 里。' % primary)
        else:
            print('')
            print('警告：主地址 %s 不在新 SAN 里，请检查。' % primary)
            return 1
        # 加载一次，确认 key 和 cert 配对
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(CERT), str(KEY))
        print('证书与私钥配对正常，可被 TLS 上下文加载。')
    except Exception as e:
        print('验证失败: %s: %s' % (type(e).__name__, e))
        return 1

    if args.restart:
        print('')
        print('需要重启后端才能生效：关掉工具箱再打开，或运行 stop_server.py 后重新启动。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
