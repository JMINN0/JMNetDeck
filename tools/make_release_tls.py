# -*- coding: utf-8 -*-
"""给发布版生成一套全新的自签证书。

为什么不能沿用开发机的证书
--------------------------------------------------------------------------
开发机的 data/tls/ 里有：
  * jm-ca.key      自己的 CA 私钥
  * jm-server.key  服务器私钥
  * SAN 里绑着这台机器当时的局域网 IP

如果把这两个私钥打进发布版，等于把 CA 私钥公开给所有下载者：
拿到的人可以给任意域名签一张「被你的 CA 信任」的证书。
SAN 里的固定 IP 换台机器也对不上。

这个脚本做的事
--------------------------------------------------------------------------
在目标目录里从零生成：
  * jm-ca.crt / jm-ca.key        新的自签 CA
  * jm-server.crt / jm-server.key 由这套新 CA 签的服务器证书
  * server.cnf / server.ext       配置留档，方便以后重签

SAN 只写 localhost / 127.0.0.1 / ::1 和运行时的本机名，
不写任何固定局域网 IP —— 换机器不会失效。

用法
--------------------------------------------------------------------------
    python tools/make_release_tls.py --target <目标目录>
    python tools/make_release_tls.py --target <目标目录> --renew
"""
import argparse
import datetime
import ipaddress
import os
import shutil
import socket
import sys

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
except ImportError:
    print('缺少 cryptography，请先安装：python -m pip install cryptography')
    sys.exit(2)


CA_CN = 'JM NetDeck Local CA'
SRV_CN = 'JM NetDeck'

SERVER_CNF = """[req]
distinguished_name=req_distinguished_name
req_extensions=req_ext
prompt=no

[req_distinguished_name]
CN={cn}

[req_ext]
subjectAltName=@alt_names

[alt_names]
DNS.1=localhost
IP.1=127.0.0.1
IP.2=::1
"""

SERVER_EXT = """authorityKeyIdentifier=keyid,issuer
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=@alt_names

[alt_names]
DNS.1=localhost
IP.1=127.0.0.1
IP.2=::1
"""


def build_ca():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, CA_CN),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, 'JM NetDeck'),
    ])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False,
                key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    return key, cert


def build_server(ca_key, ca_cert):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, SRV_CN)])

    alt = [
        x509.DNSName('localhost'),
        x509.IPAddress(ipaddress.ip_address('127.0.0.1')),
        x509.IPAddress(ipaddress.ip_address('::1')),
    ]
    try:
        host = socket.gethostname()
        if host:
            alt.append(x509.DNSName(host))
    except Exception:
        pass

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False,
                key_encipherment=True, data_encipherment=False,
                key_agreement=False, key_cert_sign=False, crl_sign=False,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    return key, cert, alt


def write_key(path, key):
    path.write_bytes(key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ))


def write_cert(path, cert):
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--target', required=True,
                    help='目标目录，会在它下面建 data/tls/')
    ap.add_argument('--renew', action='store_true',
                    help='目标已有证书时覆盖（默认拒绝覆盖）')
    args = ap.parse_args()

    tls = os.path.join(args.target, 'data', 'tls')
    files = ['jm-ca.crt', 'jm-ca.key', 'jm-server.crt', 'jm-server.key']
    exist = [f for f in files if os.path.isfile(os.path.join(tls, f))]
    if exist and not args.renew:
        print('目标已有证书，拒绝覆盖（加 --renew 强制）:')
        for f in exist:
            print('  ' + os.path.join(tls, f))
        return 1

    os.makedirs(tls, exist_ok=True)

    print('=' * 62)
    print('生成发布版专用证书')
    print('=' * 62)
    print('目标: %s' % tls)
    print('')

    ca_key, ca_cert = build_ca()
    srv_key, srv_cert, alt = build_server(ca_key, ca_cert)

    from pathlib import Path
    tls_p = Path(tls)
    write_key(tls_p / 'jm-ca.key', ca_key)
    write_cert(tls_p / 'jm-ca.crt', ca_cert)
    write_key(tls_p / 'jm-server.key', srv_key)
    write_cert(tls_p / 'jm-server.crt', srv_cert)
    (tls_p / 'server.cnf').write_text(
        SERVER_CNF.format(cn=SRV_CN), encoding='utf-8')
    (tls_p / 'server.ext').write_text(SERVER_EXT, encoding='utf-8')

    # 清掉旧 CA 的序列号和任何遗留备份
    for junk in ('jm-ca.srl', 'jm-server.csr'):
        p = tls_p / junk
        if p.exists():
            p.unlink()
    for name in os.listdir(tls):
        if name.startswith('_backup-'):
            shutil.rmtree(os.path.join(tls, name), ignore_errors=True)

    print('  [OK] jm-ca.crt / jm-ca.key        新的自签 CA')
    print('  [OK] jm-server.crt / jm-server.key 由新 CA 签发')
    print('  [OK] server.cnf / server.ext       配置留档')
    print('')
    print('  SAN:')
    for a in alt:
        print('    ' + str(a))
    print('')
    print('  【注意】SAN 里不含固定局域网 IP，')
    print('         换机器后局域网访问需要跑 tools/renew_tls_for_current_ip.py 重签。')
    print('')

    # 自检：证书能读、私钥能配
    try:
        loaded = x509.load_pem_x509_certificate((tls_p / 'jm-server.crt').read_bytes())
        serialization.load_pem_private_key((tls_p / 'jm-server.key').read_bytes(), password=None)
        print('  自检: 证书可解析，私钥可加载，签发者=%s' %
              loaded.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value)
    except Exception as e:
        print('  [FAIL] 自检失败: %s' % e)
        return 1

    return 0


if __name__ == '__main__':
    sys.exit(main())
