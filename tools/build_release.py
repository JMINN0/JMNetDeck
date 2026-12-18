# -*- coding: utf-8 -*-
"""生成发布版目录结构，验证「根目录只留一个 exe」能不能跑。

方案 A（子代理建议）：
    JM-NetDeck\
    ├─ JMNetDeck.exe          唯一门面
    ├─ WebView2Loader.dll      必须同目录（3 个）
    ├─ README.txt              三行说明
    └─ app\                    隐藏，整个项目根平移进来

关键原理：把「现在整个项目根」原样搬进 app/，
内部所有 Path(__file__).parent.parent 自动指向 app/，
一处代码都不用改。

这个脚本只做复制和验证，不改开发目录。
"""
import os
import shutil
import subprocess
import sys
import time

# 【20261202 目录改造后】SRC 指向 app/，不是开发目录根。
#
# 开发目录现在是：
#   <项目根>\
#   ├─ JMNetDeck.exe             ← 外层入口
#   ├─ _AI协作\ docs\ tests\ tools\
#   └─ app\                      ← 程序本体，这才是发布版的来源
#
# 如果 SRC 还指向根目录，生成出来的发布版会变成
#   JMNetDeck\app\app\...  双层嵌套。
#
# 【20261202 可移植】原来写死绝对路径，导出到公开仓库后别人跑不了。
# 改成按本文件位置推导：
#   tools/build_release.py -> 上一级是项目根 -> 再下面就是 app/
_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT = os.path.dirname(_HERE)
SRC = os.path.join(_PROJECT, 'app')

# 产物默认放在「项目根的上一级\_build\JMNetDeck」。
# 想换位置就设环境变量 JM_BUILD_OUT，或者改这一行。
BUILD = os.environ.get('JM_BUILD_OUT') or os.path.join(
    os.path.dirname(_PROJECT), '_build', 'JMNetDeck')

# 不进发布版的东西
SKIP_DIRS = {
    '__pycache__', '.venv', '.venv.dead_20260920_140734', '_archive_backups',
    '_AI协作', 'tests', 'tools', '_roslyn_sensor', 'docs',
    '.update-staging', '.update-backup', '__pycache__',
}
SKIP_DIR_NAMES = {
    '_bak-cdn-20261130', '_backup', 'node_modules', 'obj',
    # 'bin' 在任意层级都跳过。
    # 注意：外层 exe 是直接从磁盘读 SRC\shell\bin\Release\JM网络工具箱.exe，
    # 不走 os.walk，所以这里跳过 bin 不影响生成发布版的外层入口。
    # app\ 里也就不需要再带一份 140KB 的重复 exe。
    'bin',
}
# shell 下只留必要的
SKIP_SHELL = {
    '_restore_proj', '_tmp_proj', '_roslyn', '_t1.cs',
    'JmShell_new.exe', 'JmShell_final.exe', 'JM网络工具箱.new.exe',
    'JMNetDeck.new.exe',
    'jmstrip.log',
    # 【20261202】app\shell\JMNetDeck.exe 是外壳的副本。
    # 发布版里根目录已经有一份 JMNetDeck.exe（build 时会从
    # shell/bin/Release/ 取），app\shell\ 这份是多余的：
    #   * 多占 140KB
    #   * 开机自启（jm_app_settings.APP_EXE）会指到它，
    #     而它的 ResolveHome 走「命中上级目录」分支，
    #     不是发布结构分支，日志里能看出差别
    'JMNetDeck.exe',
}

# 根目录下不进发布版的文件
#
# 【20261202 安全】data/ 里全是用户数据，发布版一律不带。
#
# 实测发现发布版里混进了：
#   data/tls/jm-server.key      TLS 私钥
#   data/tls/jm-ca.key          CA 私钥
#   data/server_panel/servers.json  真实服务器地址、root、SSH 密钥路径
#   data/server_panel/users.json    服务器面板用户
#   data/mcp.db                     MCP 的 key 和消息记录
#   data/jm_spikes.jsonl            性能采样（含进程名）
#
# 发布版要的只是目录骨架，data/ 下的文件一个都不用带，
# 程序第一次启动会自己建。所以整棵 data/ 排除，只保留空目录。
SKIP_TOP_DIRS = {
    'data',          # 全部用户数据，见上
}
SKIP_ROOT_FILES = {
    # 备份
    'boot_check.py.bak-20261121-184507',
    'config.json.bak-20261130-修可移植性',
    'jm_strip_control.py.bak-20261121-185537',
    'launcher.py.bak-20261020-下载器前',
    'launcher.py.bak-20261021-0016-线路池前',
    'launcher.py.bak-20261021-0113-服务器板块部署前',
    'launcher.py.bak-20261022-0138-布局前',
    'launcher.py.bak-20261022-0210-mcp',
    'tray_app.py.bak-20261121-184507',
    # 日志
    'server.log', 'spawn.log', 'update_restart.log',
    '启动自检.log', '启动自检_历史.log', '启动自检_问题.log',
    # 运行时状态
    '.jm_port', '.jm_state.json', '.jm_tray.pid', '.jm_strip_mode',
    '.jm_browser_open', '.jm_open_card', '.update-result.json',
    '.update.lock', '.jm_boot_check.lock',
    # 用户数据（这些是用户在运行时产生的，不能带进发布版）
    # 【注意】config.json 不在这里——它是程序必需的默认配置，
    # 发布版必须带一份干净的。用户数据是 data/ 目录下的东西。
    'blacklist.json', 'user_roles.json', 'device_names.json',
    'lan_auto_names.json', 'lan_events.json', 'lan_known.json',
    'lan_mac_history.json', 'ip_geo_cache.json', 'last_scan.json',
    'operation_log.json', 'app_settings.json', 'update_source.json',
    '.taskbar.json',
    # 文档（发布版只留 README）
    'README-服务器板块.md', 'README-下载器.md',
    # 【重要】启动服务器.bat / 停止服务器.bat 不能跳过！
    # 它们是 exe 定位「程序本体目录」的唯一标记：
    #   JmShell.cs 的 ResolveHome 靠 File.Exists(app/启动服务器.bat) 判断。
    # 我第一次生成时把它们排除了，结果 exe 找不到 app/，
    # 退回到老目录去启动后端（实测过，会跑到 exe 所在目录的上一级）。
    # 发布结构里它们被藏在 app/ 里，用户看不到，但 exe 需要它们。
    # '启动服务器.bat', '停止服务器.bat',   ← 故意注释掉，不要加回来
}


def should_skip(rel_path, is_dir=False):
    parts = rel_path.replace('\\', '/').split('/')
    name = parts[-1]
    # 【20261202 安全】data/ 整棵排除：里面是 TLS 私钥、真实 VPS 凭据、用户数据。
    if parts[0] in SKIP_TOP_DIRS:
        return True
    if name in SKIP_DIRS or name in SKIP_DIR_NAMES:
        return True
    if '.bak-' in name or name.endswith('.pyc') or name.endswith('.log'):
        return True
    if len(parts) == 1 and name in SKIP_ROOT_FILES:
        return True
    # shell 目录下的过滤
    if len(parts) >= 2 and parts[0] == 'shell' and len(parts) == 2:
        if name in SKIP_SHELL:
            return True
    return False


def copy_project():
    print('=' * 70)
    print('生成发布结构')
    print('=' * 70)

    if os.path.isdir(BUILD):
        shutil.rmtree(BUILD, ignore_errors=True)

    outer = BUILD
    app_dir = os.path.join(outer, 'app')
    os.makedirs(app_dir, exist_ok=True)

    copied = 0
    skipped = 0
    total_bytes = 0

    for root, dirs, files in os.walk(SRC):
        rel_root = os.path.relpath(root, SRC)
        if rel_root == '.':
            rel_root = ''

        # 过滤目录
        keep = []
        for d in dirs:
            rel = (rel_root + '/' + d) if rel_root else d
            if should_skip(rel, is_dir=True):
                skipped += 1
                continue
            keep.append(d)
        dirs[:] = keep

        for f in files:
            rel = (rel_root + '/' + f) if rel_root else f
            if should_skip(rel):
                skipped += 1
                continue
            src_f = os.path.join(root, f)
            dst_f = os.path.join(app_dir, rel.replace('/', os.sep))
            os.makedirs(os.path.dirname(dst_f), exist_ok=True)
            try:
                shutil.copy2(src_f, dst_f)
                copied += 1
                total_bytes += os.path.getsize(dst_f)
            except OSError as e:
                print('  复制失败 %s: %s' % (rel, e))

    print('  app/ 内文件: %d 个，%.1f MB' % (copied, total_bytes / 1048576))
    print('  跳过: %d 项' % skipped)

    # 外层：exe + WebView2 DLL
    print('')
    print('  复制外层文件:')
    outer_files = [
        # 【20261202 改名后】文件已经从 JM网络工具箱.exe 改名为 JMNetDeck.exe。
        #
        # 注意：这里必须从 bin\Release\ 取，不能从 shell\ 取。
        # 历史上踩过两次：
        #   1. shell\JM网络工具箱.exe 曾经是 11-21 的旧版（645BD5A7），
        #      不认识 app\ 结构，用户双击会看到「请双击这个目录里的启动服务器.bat」，
        #      而那个文件藏在隐藏的 app\ 里，等于把人引向一个看不到的位置。
        #   2. 改代码后忘记重新编译，复制的还是上一版。
        # 现在根目录、app\shell\、app\shell\bin\Release\ 三处哈希必须一致。
        ('shell/bin/Release/JMNetDeck.exe', 'JMNetDeck.exe'),
        ('shell/WebView2Loader.dll', 'WebView2Loader.dll'),
        ('shell/Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.Core.dll'),
        ('shell/Microsoft.Web.WebView2.WinForms.dll', 'Microsoft.Web.WebView2.WinForms.dll'),
    ]
    for src_rel, dst_name in outer_files:
        src_f = os.path.join(SRC, src_rel.replace('/', os.sep))
        if not os.path.isfile(src_f):
            print('    [缺失] %s' % src_rel)
            continue
        dst_f = os.path.join(outer, dst_name)
        # 【20261202】这里原来用 shutil.copy2，DLL 被别的进程占用时
        # 会抛 PermissionError，被外层 try/except 静默吞掉，
        # 结果是「结构生成了但 DLL 全丢」，exe 起不来还看不出原因。
        # 现在改成循环重试 + 明确报错。
        copied = False
        last_err = None
        for attempt in range(6):
            try:
                if os.path.exists(dst_f):
                    try:
                        os.remove(dst_f)
                    except OSError:
                        pass
                shutil.copyfile(src_f, dst_f)
                copied = True
                break
            except OSError as e:
                last_err = e
                time.sleep(1.0)
        if copied:
            print('    %-46s %6.1f KB' % (dst_name, os.path.getsize(src_f) / 1024))
        else:
            print('    [失败] %-40s %s' % (dst_name, last_err))
            raise SystemExit('外层文件复制失败，发布结构不完整')

    # README.txt
    readme = os.path.join(outer, 'README.txt')
    with open(readme, 'w', encoding='utf-8') as f:
        f.write(
            'JM NetDeck 局域网工具箱\n'
            '========================================\n'
            '\n'
            '启动：双击 JMNetDeck.exe\n'
            '\n'
            '退出：在界面里按 Ctrl+Shift+Q\n'
            '\n'
            'app 文件夹是程序本体，不要删除、不要改名。\n'
            '\n'
            '如果杀毒软件提示「未知发布者」，这是因为程序还没有数字签名，\n'
            '选择「更多信息」→「仍要运行」即可。\n'
            '\n'
            '第一次启动会慢一些（约 20 到 40 秒），因为要初始化依赖和证书。\n'
            '之后再启动大概 5 秒。\n'
            '\n'
            '局域网内其他设备访问：在程序界面里会有地址，通常是\n'
            'https://<本机IP>:2356/ ，浏览器提示证书不受信任是正常的，\n'
            '因为这个证书是本机自签的。\n'
        )
    print('    README.txt')

    # 【20261202】发布版需要一份干净的默认配置。
    # 不能直接拷开发目录的 config.json——里面可能有用户的手机热点路径、
    # 自定义端口等。这里写一份最小的默认值。
    default_config = os.path.join(app_dir, 'config.json')
    with open(default_config, 'w', encoding='utf-8') as f:
        f.write(
            '{\n'
            '  "upload_dir": "uploads",\n'
            '  "video_scan_root": "",\n'
            '  "port": 2356,\n'
            '  "allow_external": true,\n'
            '  "external_port": 2356\n'
            '}\n'
        )
    print('    app/config.json（默认配置）')

    # 清掉运行时产生的空目录里的垃圾
    for d in ('uploads', 'stream_output'):
        p = os.path.join(app_dir, d)
        if os.path.isdir(p):
            for f in os.listdir(p):
                fp = os.path.join(p, f)
                if os.path.isfile(fp):
                    os.remove(fp)

    # 【20261202 安全】data/ 被整棵排除，这里重建空骨架。
    # 程序启动时会自己往里写；只有 tls/ 必须提前有证书，
    # 否则 use_tls=False，服务只走 HTTP，而外壳固定连 https:// → 白屏。
    print('')
    print('  重建 data/ 骨架并生成发布版专用证书:')
    for sub in ('tls', 'downloader', 'proxy_pool', 'server_panel',
                'downloader/progress'):
        os.makedirs(os.path.join(app_dir, 'data', *sub.split('/')), exist_ok=True)

    tls_script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              'make_release_tls.py')
    if not os.path.isfile(tls_script):
        raise SystemExit('缺少 tools/make_release_tls.py，无法生成发布版证书')
    r = subprocess.run([sys.executable, '-X', 'utf8', tls_script,
                        '--target', app_dir, '--renew'],
                       capture_output=True, text=True,
                       encoding='utf-8', errors='replace')
    for line in (r.stdout or '').splitlines():
        print('    ' + line)
    if r.returncode != 0:
        print((r.stderr or '')[:500])
        raise SystemExit('生成发布版证书失败')

    return outer, app_dir


def verify(app_dir):
    """验证 app/ 里的 Python 能正常导入。"""
    print('')
    print('=' * 70)
    print('验证：app/ 里的代码能跑吗')
    print('=' * 70)

    py = os.path.join(app_dir, 'python', 'python.exe')
    if not os.path.isfile(py):
        print('  找不到 python.exe: %s' % py)
        return False

    # 1. 检查关键路径锚点
    test_code = '''
import sys, os
BASE = r"__BASE_DIR__"
sys.path.insert(0, BASE)
os.chdir(BASE)

# 目录锚点检查
checks = []
for rel in ("plates", "static", "shell", "data", "python"):
    p = os.path.join(BASE, rel)
    checks.append((rel, os.path.isdir(p)))

# 关键文件
for rel in ("launcher.py", "tray_app.py", "boot_check.py", "config.json"):
    p = os.path.join(BASE, rel)
    checks.append((rel, os.path.isfile(p)))

for name, ok in checks:
    print("  [%s] %s" % ("OK  " if ok else "FAIL", name))

# 能导入 plates 吗
try:
    import plates
    from plates import transfer
    print("  [OK  ] import plates.transfer")
except Exception as e:
    print("  [FAIL] import plates.transfer: %s" % e)

# transfer 的路径解析
try:
    from plates import transfer as t
    print("  UPLOAD_DIR  = %s" % t.UPLOAD_DIR)
    print("  CONFIG_FILE = %s" % t.CONFIG_FILE)
    cfg_ok = str(t.CONFIG_FILE).lower().startswith(BASE.lower())
    print("  [%s] CONFIG_FILE 在 app/ 内部" % ("OK  " if cfg_ok else "FAIL"))
    up_ok = str(t.UPLOAD_DIR).lower().startswith(BASE.lower())
    print("  [%s] UPLOAD_DIR 在 app/ 内部" % ("OK  " if up_ok else "FAIL"))
except Exception as e:
    print("  [FAIL] %s" % e)
'''.replace('__BASE_DIR__', app_dir)

    tmp_py = os.path.join(app_dir, '_verify.py')
    with open(tmp_py, 'w', encoding='utf-8') as f:
        f.write(test_code)

    r = subprocess.run([py, '-X', 'utf8', tmp_py],
                       capture_output=True, text=True, timeout=180,
                       encoding='utf-8', errors='replace')
    print((r.stdout or '').rstrip())
    if r.stderr and r.stderr.strip():
        print('  stderr: %s' % r.stderr.strip()[:400])

    os.remove(tmp_py)
    return 'FAIL' not in (r.stdout or '')


def main():
    outer, app_dir = copy_project()
    ok = verify(app_dir)

    print('')
    print('=' * 70)
    print('外层目录内容')
    print('=' * 70)
    for name in sorted(os.listdir(outer)):
        p = os.path.join(outer, name)
        if os.path.isdir(p):
            n = sum(len(fs) for _, _, fs in os.walk(p))
            print('  [目录] %-30s %d 个文件' % (name, n))
        else:
            print('  [文件] %-30s %6.1f KB' % (name, os.path.getsize(p) / 1024))

    print('')
    print('=' * 70)
    if ok:
        print('验证通过：app/ 结构可用，Path 锚点全部正确')
        print('目标目录: %s' % outer)
        return 0
    print('验证失败，看上面的 FAIL 项')
    return 1


if __name__ == '__main__':
    sys.exit(main())
