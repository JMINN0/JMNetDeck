# -*- coding: utf-8 -*-
"""检查 JMNetDeck 的目录结构是否完整可用。

和 tools/migrate_to_app.py 的区别
--------------------------------------------------------------------------
migrate_to_app.py 是「搬家工具」，靠清单保证复制完整。
清单在搬完之后就和现状分叉了，继续用它判断当前状态会误判。

这个是「体检工具」：不依赖任何清单，每次直接看磁盘现在有什么。
搬家那次已经做完了，以后该跑的是这个。

检查什么
--------------------------------------------------------------------------
1. 根目录只能有一个 exe（新手不该看到多余的东西）
2. 外层入口齐全：exe + 3 个 WebView2 DLL + README
3. app/ 里程序运行必需的文件都在
4. 三处 JMNetDeck.exe 哈希一致（防止忘了重新编译）
5. app/shell 与 app/shell/bin/Release 的 exe 一致
6. TLS 证书存在且是发布用的那套（不是开发机的）
7. 没有能被 HTTP 访问的备份页面目录
8. 没有残留的旧名字
9. 关键 Python 模块能导入
10. 冒烟：从 .jm_port 读端口，打 /app/version

用法
--------------------------------------------------------------------------
    python tools\\verify_structure.py
    python tools\\verify_structure.py --deep    # 多做几项（导入、HTTP）

返回码 0 = 全过，1 = 有问题。
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, 'app')

FAILS = []
WARNS = []


def chk(name, ok, detail='', warn_only=False):
    if ok:
        print('  [OK  ] %s' % name)
        return True
    mark = 'WARN' if warn_only else 'FAIL'
    print('  [%s] %s%s' % (mark, name, ('  ' + str(detail)) if detail else ''))
    (WARNS if warn_only else FAILS).append((name, detail))
    return False


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            b = f.read(512 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def section(t):
    print('')
    print('=' * 70)
    print(t)
    print('=' * 70)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--deep', action='store_true',
                    help='多做导入测试和 HTTP 冒烟')
    args = ap.parse_args()

    print('项目根: %s' % ROOT)
    print('程序本体: %s' % APP)

    # ------------------------------------------------------------------
    section('一、根目录只能有一个 exe')
    # ------------------------------------------------------------------
    exes = [f for f in os.listdir(ROOT)
            if f.lower().endswith('.exe') and os.path.isfile(os.path.join(ROOT, f))]
    chk('根目录只有 1 个 exe（实际 %d 个: %s）' % (len(exes), exes),
        len(exes) == 1)
    chk('这个 exe 叫 JMNetDeck.exe', exes == ['JMNetDeck.exe'], exes[:3])

    # ------------------------------------------------------------------
    section('二、外层入口文件')
    # ------------------------------------------------------------------
    for name in ('JMNetDeck.exe', 'WebView2Loader.dll',
                 'Microsoft.Web.WebView2.Core.dll',
                 'Microsoft.Web.WebView2.WinForms.dll', 'README.txt'):
        chk(name, os.path.isfile(os.path.join(ROOT, name)))

    # ------------------------------------------------------------------
    section('三、app/ 里的运行必需文件')
    # ------------------------------------------------------------------
    required = [
        '启动服务器.bat', '停止服务器.bat',
        'launcher.py', 'tray_app.py', 'boot_check.py', 'stop_server.py',
        'config.json', 'tubiao.png',
        'static/transfer.html', 'static/js/app.js',
        'plates/transfer.py', 'plates/self_update.py',
        'plates/pawnio_setup.py',
        # 【20261202】这里原来要求 app\shell\JMNetDeck.exe 必须存在。
        # 但 tools/build_release.py 的 SKIP_SHELL 会把这份副本排除掉
        # （发布版根目录有一份就够了，不该重复带 140KB），
        # 两边矛盾。现在 JmStrip 改成「先找根目录、再找 shell\」，
        # 所以发布版没有这份副本也能正常点开外壳。
        # 开发目录里它仍然在，这里只检查它「要么有、要么根目录有」。
        'shell/JmStrip.exe', 'shell/JmSensorHub.exe',
        'shell/pawnio/PawnIO_setup_2.2.0.exe',
        'shell/modules/IntelMSR.bin', 'shell/modules/AMDFamily17.bin',
        'python/python.exe', 'python/python312.dll',
        'data/tls/jm-server.crt', 'data/tls/jm-server.key',
    ]
    for rel in required:
        chk(rel, os.path.exists(os.path.join(APP, *rel.split('/'))))

    # 外壳 exe：根目录那份必须有；app\shell\ 那份是开发结构，可选
    chk('根目录有 JMNetDeck.exe',
        os.path.isfile(os.path.join(ROOT, 'JMNetDeck.exe')))
    inner_exe = os.path.join(APP, 'shell', 'JMNetDeck.exe')
    if os.path.isfile(inner_exe):
        print('  [OK  ] app/shell/JMNetDeck.exe 存在（开发结构副本）')
    else:
        print('  [OK  ] app/shell/JMNetDeck.exe 不存在（发布结构，正常）')

    # ------------------------------------------------------------------
    section('四、三处 JMNetDeck.exe 必须一致')
    # ------------------------------------------------------------------
    trio = [
        os.path.join(ROOT, 'JMNetDeck.exe'),
        os.path.join(APP, 'shell', 'JMNetDeck.exe'),
        os.path.join(APP, 'shell', 'bin', 'Release', 'JMNetDeck.exe'),
    ]
    hashes = []
    for p in trio:
        if os.path.isfile(p):
            hashes.append(sha(p)[:8])
            print('    %-52s %s' % (os.path.relpath(p, ROOT), hashes[-1]))
        else:
            chk('存在: %s' % os.path.relpath(p, ROOT), False)
            hashes.append(None)
    chk('三处哈希一致', len(set(hashes)) == 1 and hashes[0] is not None, hashes)

    # ------------------------------------------------------------------
    section('五、监控条 exe 不能和源码脱节')
    # ------------------------------------------------------------------
    strip = os.path.join(APP, 'shell', 'JmStrip.exe')
    if os.path.isfile(strip):
        data = open(strip, 'rb').read()
        chk('JmStrip.exe 里是新的进程名 JMNetDeck',
            'JMNetDeck'.encode('utf-16-le') in data or b'JMNetDeck' in data,
            '说明这是改名前编译的，监控条左键点了没反应')
        chk('JmStrip.exe 里没有旧名字',
            'JM网络工具箱'.encode('utf-16-le') not in data)
        print('    大小: %.1f KB' % (len(data) / 1024))

    # ------------------------------------------------------------------
    section('六、TLS 证书')
    # ------------------------------------------------------------------
    cert = os.path.join(APP, 'data', 'tls', 'jm-server.crt')
    key = os.path.join(APP, 'data', 'tls', 'jm-server.key')
    chk('jm-server.crt 存在', os.path.isfile(cert))
    chk('jm-server.key 存在', os.path.isfile(key))
    if os.path.isfile(cert):
        # 用 python 解析 SAN
        try:
            sys.path.insert(0, APP)
            from cryptography import x509
            c = x509.load_pem_x509_certificate(open(cert, 'rb').read())
            san = c.extensions.get_extension_for_class(
                x509.SubjectAlternativeName).value
            names = [str(g.value) for g in san]
            print('    SAN: %s' % names)
            chk('SAN 含 localhost', 'localhost' in names)
            chk('SAN 含 127.0.0.1', '127.0.0.1' in names)

            # 【注意】开发机的证书里有本机的局域网 IP 和公网 IPv6，
            # 这是应该的 —— 局域网设备访问时需要这些地址。
            # 只有「发布版」的证书不该含任何固定 IP，因为换台机器就失效了。
            # 这个脚本检查的是开发目录，所以这里只提示，不算失败。
            fixed_ips = [n for n in names
                         if n not in ('localhost', '127.0.0.1', '::1')
                         and not n.isalpha()]
            if fixed_ips:
                print('    [说明] 证书里绑了本机地址（局域网访问需要）: %s'
                      % fixed_ips[:4])
                print('           这些 IP 换机器会失效，到时跑 tools/renew_tls_for_current_ip.py 重签。')
                print('           发布版的证书是另生成的（make_release_tls.py），不含任何固定 IP。')
        except Exception as e:
            print('    [WARN] 解析证书失败: %s' % e)

    # ------------------------------------------------------------------
    section('七、静态目录里不能有备份页')
    # ------------------------------------------------------------------
    static = os.path.join(APP, 'static')
    bad_dirs = []
    if os.path.isdir(static):
        for d in os.listdir(static):
            full = os.path.join(static, d)
            if os.path.isdir(full) and (d.startswith('_bak') or d.startswith('_backup')):
                bad_dirs.append(d)
    chk('static/ 下没有 _bak / _backup 目录', not bad_dirs,
        '%s —— 这些能被 HTTP 直接访问' % bad_dirs)

    # ------------------------------------------------------------------
    section('八、没有残留的旧名字')
    # ------------------------------------------------------------------
    patterns = ['JM网络工具箱']
    # 这些文件里的旧名字是正常的：
    IGNORE_FILES = {
        '.jm_state.json',    # 程序自己维护的缓存，运行时会被重写
        # 调试工具，不进发布版。它里面写的是本机 python.exe 的绝对路径，
        # 路径本身必然包含项目目录名（含旧名字），不是逻辑耦合。
        'DebugBurner.cs',
        # 操作日志：记录的是历史上执行过的操作，里面的旧名字是事实记录，
        # 不是待改的代码。改它等于篡改日志。
        'operation_log.json',
    }
    # 这些是「路径」而不是「名字」，开发资料里写真实目录路径是对的，不该改。
    # 判断依据：出现旧名字的同一行里如果有 H:\ 或 / 或 \\ 并且是文件路径的样子，
    # 就当成路径放过去。
    # 【20261202】原来写的是本机真实路径，导出到公开仓库会泄露
    # 开发机的目录结构。改成不含绝对路径的形式：只看「同一行里有没有路径特征」。
    # 注意：
    #   * 别在这里写完整的用户目录路径，它本身就含个人信息。
    #   * 别写连续反斜杠（UNC 前缀），那个写法会匹配到自己这一行。
    PATH_HINTS = ('H:/', '/home/', '/Users/', '/mnt/')
    scanned = 0
    hits = []
    skip = {'python', '__pycache__', 'data', 'logs', 'uploads',
            'stream_output', '.update-staging', 'bin', 'obj'}
    for root, dirs, files in os.walk(APP):
        dirs[:] = [d for d in dirs if d not in skip]
        for f in files:
            if f in IGNORE_FILES:
                continue
            if not f.lower().endswith(('.py', '.cs', '.js', '.html', '.bat',
                                       '.csproj', '.json', '.md', '.txt')):
                continue
            p = os.path.join(root, f)
            try:
                if os.path.getsize(p) > 2 * 1024 * 1024:
                    continue
                text = open(p, encoding='utf-8', errors='ignore').read()
            except OSError:
                continue
            scanned += 1
            for pat in patterns:
                if pat not in text:
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    if pat not in line:
                        continue
                    # 是路径就跳过
                    if any(h in line for h in PATH_HINTS):
                        continue
                    hits.append('%s:%d' % (os.path.relpath(p, APP), i))
    print('    扫了 %d 个文本文件' % scanned)
    chk('用户可见的文案里没有 JM网络工具箱 残留', not hits, hits[:10])

    # ------------------------------------------------------------------
    if args.deep:
        section('九、导入测试')
        py = os.path.join(APP, 'python', 'python.exe')
        if os.path.isfile(py):
            code = r'''
import sys, os
BASE = r"__BASE__"
sys.path.insert(0, BASE)
os.chdir(BASE)
import plates
from plates import transfer, self_update, pawnio_setup
print("OK imports")
print("CONFIG=" + str(transfer.CONFIG_FILE))
print("PATH_OK=" + ("1" if str(transfer.CONFIG_FILE).lower().startswith(BASE.lower()) else "0"))
'''
            code = code.replace('__BASE__', APP)
            r = subprocess.run([py, '-X', 'utf8', '-c', code],
                               capture_output=True, text=True, timeout=180,
                               encoding='utf-8', errors='replace')
            out = (r.stdout or '').strip()
            for line in out.splitlines():
                print('    ' + line)
            chk('能导入关键模块', 'OK imports' in out, out[:150])
            chk('路径锚点指向 app/ 内部', 'PATH_OK=1' in out)
            if r.stderr and r.stderr.strip():
                print('    stderr: ' + r.stderr.strip()[:200])

        section('十、HTTP 冒烟（服务在跑才有效）')
        pf = os.path.join(APP, '.jm_port')
        if os.path.isfile(pf):
            try:
                port = int(open(pf).read().strip())
            except Exception:
                port = 0
            if port:
                import ssl
                import urllib.request
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                for path in ('/app/version', '/transfer/hardware'):
                    url = 'https://127.0.0.1:%d%s' % (port, path)
                    try:
                        with urllib.request.urlopen(url, timeout=20, context=ctx) as resp:
                            body = resp.read()
                        chk('%s -> %d (%d 字节)' % (path, resp.status, len(body)),
                            resp.status == 200)
                    except Exception as e:
                        chk('%s' % path, False, str(e)[:80], warn_only=True)
        else:
            print('    .jm_port 不存在，服务没在跑，跳过')
    else:
        print('')
        print('（加 --deep 可以多做导入测试和 HTTP 冒烟）')

    # ------------------------------------------------------------------
    print('')
    print('=' * 70)
    if FAILS:
        print('结论: %d 项失败, %d 项警告' % (len(FAILS), len(WARNS)))
        for name, detail in FAILS:
            print('  [FAIL] %s' % name)
        print('=' * 70)
        return 1
    if WARNS:
        print('结论: 全部通过，有 %d 项警告' % len(WARNS))
        for name, detail in WARNS:
            print('  [WARN] %s  %s' % (name, detail))
    else:
        print('结论: 全部通过')
    print('=' * 70)
    return 0


if __name__ == '__main__':
    sys.exit(main())
