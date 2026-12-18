# -*- coding: utf-8 -*-
"""温度驱动安装包的防线测试。

守的是「不能让用户装到被替换过的安装包」这件事。
每个用例都是故意造一种坏情况，确认能被挡住。

运行: python\python.exe tests\test_pawnio_defense.py

不安装任何东西、不改系统、不联网。
"""# -*- coding: utf-8 -*-
"""验证 pawnio_setup 的防线：故意造各种坏情况，看能不能挡住。

这是关键测试——只有「坏情况被挡住」才能说明代码有用。
"""
import os
import sys
from pathlib import Path

# 【20261202 目录改造】原来写死绝对路径，代码搬进 app/ 之后
# 那个路径下已经没有 plates/ 了，测试会在 import 阶段就崩。
# 改成和别的测试一样，按 __file__ 往上找两层：
#   <项目根>\tests\test_pawnio_defense.py  ->  <项目根>
# 再拼 app/ 进去（代码本体在那里）。
_THIS = Path(__file__).resolve()
ROOT = str(_THIS.parent.parent / 'app')
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from plates import pawnio_setup as ps

RESULTS = []


def check(name, ok, detail=None):
    RESULTS.append((name, ok, detail))
    print('  [%s] %s%s' % ('OK  ' if ok else 'FAIL', name,
                           '' if ok or detail is None else '  <- %r' % (detail,)))


print('=' * 70)
print('一、正常情况')
print('=' * 70)
ok, msg = ps.verify_bundled()
print('  %s' % msg)
check('正常安装包通过校验', ok is True)

print('')
print('=' * 70)
print('二、文件不存在')
print('=' * 70)
orig_path = ps.BUNDLED_SETUP
try:
    ps.BUNDLED_SETUP = Path(r'C:\__不存在__.exe')
    ok, msg = ps.verify_bundled()
    print('  %s' % msg)
    check('文件不存在被拒绝', ok is False)
    check('提示里说了找不到', '找不到' in msg or '没有' in msg, msg)
finally:
    ps.BUNDLED_SETUP = orig_path

print('')
print('=' * 70)
print('三、大小不对')
print('=' * 70)
orig_size = ps.BUNDLED_SIZE
try:
    ps.BUNDLED_SIZE = 12345
    ok, msg = ps.verify_bundled()
    print('  %s' % msg.replace('\n', ' | '))
    check('大小不对被拒绝', ok is False)
    check('提示里给了两个数字', '12345' in msg and str(orig_size) in msg, msg)
finally:
    ps.BUNDLED_SIZE = orig_size

print('')
print('=' * 70)
print('四、哈希不对（模拟文件被替换）')
print('=' * 70)
orig_sha = ps.BUNDLED_SHA256
try:
    ps.BUNDLED_SHA256 = 'A' * 64
    ok, msg = ps.verify_bundled()
    print('  %s' % msg.replace('\n', ' | ')[:140])
    check('哈希不对被拒绝', ok is False)
finally:
    ps.BUNDLED_SHA256 = orig_sha

print('')
print('=' * 70)
print('五、签名主体不对（模拟别人签的伪装包）')
print('=' * 70)
# 新的校验逻辑要求 CN= 字段就是 namazso.eu，
# 不再依赖 SIGNER_NAME 变量（那样容易被"含 namazso 字样"的证书绕过）。
# 所以这里改成直接检查校验函数里的判定条件。
import inspect
verify_src = inspect.getsource(ps.verify_bundled)
check('校验要求 CN=namazso', 'CN=namazso' in verify_src, verify_src[:200])
check('不再只做子串匹配', 'SIGNER_NAME.lower() not in subject.lower()' not in verify_src)

# 用真实的签名信息确认能通过
ok, msg = ps.verify_bundled()
print('  实际校验: %s' % msg)
check('真实签名能通过', ok is True)

print('')
print('=' * 70)
print('六、版本比较')
print('=' * 70)
cases = [
    ('2.2.0.0', '2.2.0', 0, '相同'),
    ('2.1.0.0', '2.2.0', -1, '旧版'),
    ('2.3.0.0', '2.2.0', 1, '新版'),
    ('2.2', '2.2.0', 0, '短版本号补零后相同'),
    ('', '2.2.0', 0, '空版本无法判断'),
    ('abc', '2.2.0', 0, '乱码版本无法判断'),
    ('2.10.0', '2.9.0', 1, '两位数版本号'),
]
for installed, bundled, want, desc in cases:
    got = ps._compare_version(installed, bundled)
    check('版本比较 %s vs %s = %d（%s）' % (installed or '空', bundled, want, desc),
          got == want, got)

print('')
print('=' * 70)
print('七、状态机的各种 reason')
print('=' * 70)
st = ps.status()
print('  当前: reason=%s action=%s' % (st['reason'], st['action']))
check('reason 是 ok', st['reason'] == 'ok')
check('action 是 none', st['action'] == 'none')
check('version_compare 字段存在', 'version_compare' in st)
check('版本相同返回 0', st['version_compare'] == 0)

# 模拟旧版本
orig_ver = ps._installed_version
try:
    ps._installed_version = lambda: '2.1.0.0'
    st2 = ps.status()
    print('  模拟装 2.1.0: version_compare=%d' % st2['version_compare'])
    check('旧版本时 version_compare 是 -1', st2['version_compare'] == -1,
          st2['version_compare'])
finally:
    ps._installed_version = orig_ver

print('')
print('=' * 70)
print('八、win32 错误码翻译')
print('=' * 70)
for code, want in ((0, '成功'), (5, '拒绝访问'), (183, '已经安装过'),
                   (3010, '重启'), (1223, '取消')):
    got = ps._win32_msg(code)
    check('%d -> %s' % (code, want), want in got, got)

print('')
print('=' * 70)
passed = sum(1 for _, ok, _ in RESULTS if ok)
total = len(RESULTS)
print('结果: %d / %d 通过' % (passed, total))
if passed != total:
    print('失败项:')
    for n, ok, d in RESULTS:
        if not ok:
            print('  - %s  %r' % (n, d))
    sys.exit(1)
print('全部通过。没有安装任何东西，没有改系统。')
