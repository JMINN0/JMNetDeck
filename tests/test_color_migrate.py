# -*- coding: utf-8 -*-
"""监控条颜色迁移的测试。

守的是两件事：
  1. 旧配置里被前端写坏的白色，要能按硬件统一回来
  2. 用户手动改过的颜色，迁移不能覆盖

背景：早期前端「默认色」按钮只认 cpu/gpu/mem 三个精确 key，
点一下会把 cpu_freq、gpu_temp、mem_speed 刷成白色 #e8eaed。
同一个硬件的数字颜色不一致，看起来很乱。

运行: python\python.exe tests\test_color_migrate.py
"""
import os# -*- coding: utf-8 -*-
"""验证颜色迁移逻辑：用真实配置跑一遍，看改了什么、没改什么。"""
import io
import json
import sys

# 【20261202 目录改造】项目根放开发资料（tools/docs/_AI协作），程序本体在 app/。
# 这两个要分开：
#   PROJECT  —— tools/ 在这里，export_clean.py 从这里取
#   ROOT     —— plates/ 在这里，import 和 chdir 用它
PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(PROJECT, 'app')
sys.path.insert(0, ROOT)
import os
os.chdir(ROOT)

from plates import self_update as su

print('=' * 70)
print('一、语法与导入')
print('=' * 70)
print('  self_update 导入成功')

print('')
print('=' * 70)
print('二、默认色规则（三层必须一致）')
print('=' * 70)
KEYS = ['cpu', 'cpu_freq', 'cpu_temp', 'cpu_power',
        'gpu', 'gpu_clock', 'gpu_temp', 'gpu_mem', 'gpu_fan',
        'mem', 'mem_speed', 'net', 'net_ping', 'fps', 'fps_1low']
print('  %-14s %-12s' % ('key', '默认色'))
for k in KEYS:
    print('  %-14s %-12s' % (k, su._item_default_color(k)))

print('')
print('=' * 70)
print('三、拿真实配置跑迁移')
print('=' * 70)
cfg_path = os.path.join(ROOT, '.taskbar.json')
before = json.load(io.open(cfg_path, encoding='utf-8-sig'))

print('  迁移前:')
for it in before.get('items', []):
    print('    %-12s %s' % (it.get('key'), it.get('color')))

# 先 norm 再迁移（模拟 _read_taskbar_cfg 的顺序）
normed = su._norm_taskbar_items(before.get('items'), before.get('font_size', 12))
migrated, n = su._migrate_taskbar_colors(normed)

print('')
print('  迁移后（改了 %d 项）:' % n)
for it in migrated:
    old = next((x.get('color') for x in before.get('items', [])
                if x.get('key') == it.get('key')), '?')
    mark = ' ←改了' if str(old).lower() != str(it.get('color')).lower() else ''
    print('    %-12s %-10s (原 %-10s)%s' % (it.get('key'), it.get('color'), old, mark))

print('')
print('=' * 70)
print('四、验证规则正确性')
print('=' * 70)
fails = 0


def check(name, ok, detail=None):
    global fails
    print('  [%s] %s%s' % ('OK  ' if ok else 'FAIL', name,
                           '' if ok or detail is None else '  <- %r' % (detail,)))
    if not ok:
        fails += 1


# 期望的迁移结果
EXPECT = {
    'cpu': '#ef4444',        # 本来就对，不变
    'cpu_freq': '#ef4444',   # 白 → 红
    'cpu_temp': '#ef4444',   # 本来就对
    'gpu': '#22c55e',        # 本来就对
    'gpu_clock': '#f97316',  # 橙色，推断是用户手改的，保留
    'gpu_temp': '#22c55e',   # 白 → 绿
    'mem': '#eab308',        # 本来就对
    'mem_speed': '#eab308',  # 白 → 黄
    'net': '#3b82f6',        # 白 → 蓝（新规则）
}

got = {it['key']: it['color'] for it in migrated}
for k, want in EXPECT.items():
    ok = str(got.get(k, '')).lower() == want.lower()
    check('%s = %s' % (k, want), ok, got.get(k))

print('')
print('=' * 70)
print('五、幂等性（再跑一次不该再变）')
print('=' * 70)
again, n2 = su._migrate_taskbar_colors(migrated)
check('第二次迁移改动数为 0', n2 == 0, n2)
check('第二次结果和第一次相同', again == migrated)

print('')
print('=' * 70)
print('六、不覆盖用户手动改的颜色')
print('=' * 70)
custom = [
    {'key': 'cpu_freq', 'color': '#ffffff', 'color_custom': True, 'size': 12},
    {'key': 'gpu_temp', 'color': '#00ff00', 'color_custom': True, 'size': 12},
]
out, nc = su._migrate_taskbar_colors(custom)
check('color_custom=True 的不动', nc == 0, nc)
check('cpu_freq 还是白的', out[0]['color'] == '#ffffff', out[0]['color'])
check('gpu_temp 还是绿的', out[1]['color'] == '#00ff00', out[1]['color'])

print('')
print('=' * 70)
print('七、异常输入不崩')
print('=' * 70)
for bad in (None, [], [None], [{}], [{'key': None}], 'not a list', 123):
    try:
        r, c = su._migrate_taskbar_colors(bad)
        check('输入 %r 不崩' % (bad,), True)
    except Exception as e:
        check('输入 %r 不崩' % (bad,), False, str(e)[:50])

print('')
print('=' * 70)
if fails == 0:
    print('全部通过')
    sys.exit(0)
print('失败 %d 项' % fails)
sys.exit(1)
