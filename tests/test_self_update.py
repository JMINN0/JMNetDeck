# -*- coding: utf-8 -*-
"""自更新分发清单的测试。

守的是这个项目的命门：self_update 决定哪些文件会送到用户机器上。
如果它漏掉一个模块，用户机更新后 import 失败，整个后端起不来，
而且本机测不出来（本机文件本来就在，缺了也不知道）。

运行: python\\python.exe tests\\test_self_update.py

不联网、不实际执行更新，只调用它的「列出要分发的文件」函数。
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 【20261202 目录改造】plates/ 现在在 app/ 下，项目根只放开发资料。
PROJECT = Path(__file__).resolve().parent.parent
ROOT = PROJECT / 'app'
sys.path.insert(0, str(ROOT))
os.chdir(str(ROOT))

from plates import self_update as su

RESULTS = []


def check(name, ok, detail=None):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    mark = "OK  " if ok else "FAIL"
    line = "  [%s] %s" % (mark, name)
    if not ok and detail is not None:
        line += "  <- %r" % (detail,)
    print(line)


def main():
    print("=" * 70)
    print("自更新分发清单测试")
    print("=" * 70)

    fn = getattr(su, "_iter_source_files", None)
    if fn is None:
        print("找不到 _iter_source_files，模块结构变了，测试需要更新")
        return 1

    print("\n--- 配置 ---")
    print("  HOT_DIRS       = %s" % (su.HOT_DIRS,))
    print("  COLD_DIRS      = %s" % (su.COLD_DIRS,))
    print("  EXTRA_PACKAGES = %s" % (getattr(su, "EXTRA_PACKAGES", "<没这个变量>"),))

    print("\n--- 真实项目的分发清单 ---")
    files = fn(ROOT)
    names = set(f[0] for f in files)
    hot = [f for f in files if f[1] == "hot"]
    cold = [f for f in files if f[1] == "cold"]
    print("  共 %d 个：hot %d，cold %d" % (len(files), len(hot), len(cold)))

    # 后端跑起来必须有的文件，一个都不能漏
    must_have = [
        "plates/__init__.py",
        "plates/transfer.py",
        "plates/self_update.py",
        "plates/net_diag.py",
        "launcher.py",
        "boot_check.py",
        "tray_app.py",
        # 【20261130】温度驱动的两块必须有，否则用户点「安装驱动」没反应
        "shell/pawnio/PawnIO_setup_2.2.0.exe",
        "shell/modules/AMDFamily17.bin",
        "shell/modules/IntelMSR.bin",
    ]
    for m in must_have:
        check("分发清单包含 %s" % m, m in names, m)

    # 这两个目录里的文件必须能被 _kind_for_rel 认出来，
    # 否则 _extract_zip 会静默丢弃（那里是 if not kind: continue）
    if hasattr(su, "_kind_for_rel"):
        for rel in ("shell/pawnio/PawnIO_setup_2.2.0.exe",
                    "shell/modules/AMDFamily17.bin",
                    "shell/modules/IntelMSR.bin"):
            check("_kind_for_rel 认识 %s" % rel.split("/")[-1],
                  su._kind_for_rel(rel) == "cold", su._kind_for_rel(rel))
        # 反向：shell 下的其他东西不能被误发
        for rel in ("shell/JmStrip.exe.bak-20261121-1847",
                    "shell/jmstrip.log"):
            check("_kind_for_rel 拒绝 %s" % rel.split("/")[-1],
                  su._kind_for_rel(rel) is None, su._kind_for_rel(rel))

    # 绝对不能发出去的东西
    bad = [n for n in names if "__pycache__" in n or ".bak-" in n or n.endswith(".pyc")]
    check("没有误发 __pycache__ / .bak / .pyc", not bad, bad[:8])

    # 【20261130】下划线开头的备份目录也要挡住。
    # 原来只认 ".bak-"，"_bak-" 这种漏过去了，导致 0.6MB 旧页面进了更新包。
    dir_backup = [n for n in names
                  if any(part.startswith(("_bak-", "_backup-", "_archive", "_old"))
                         for part in n.split("/")[:-1])]
    check("没有误发 _bak-/_archive 备份目录", not dir_backup, dir_backup[:8])

    # 字体资源必须全部在（6 个页面依赖它，少一个图标就空）
    fonts = [
        "static/vendor/fontawesome/css/all.min.css",
        "static/vendor/fontawesome/webfonts/fa-solid-900.woff2",
        "static/vendor/fontawesome/webfonts/fa-solid-900.ttf",
    ]
    for f in fonts:
        check("字体资源包含 %s" % f.split("/")[-1], f in names, f)

    # 数据目录不能发（会把别人的密码和日志覆盖掉）
    data_leak = [n for n in names if n.startswith("data/")]
    check("没有把 data/ 目录发出去", not data_leak, data_leak[:8])

    print("\n--- 默认更新仓库兜底 ---")
    old_source = getattr(su, "SOURCE_FILE", None)
    tmp_src_dir = tempfile.mkdtemp(prefix="jm_su_src_")
    try:
        su.SOURCE_FILE = Path(tmp_src_dir) / "update_source.json"
        cfg_missing = su._read_source_cfg()
        check("没有 update_source.json 时默认绑定 JMINN0/JMNetDeck",
              cfg_missing.get("github_repo") == "JMINN0/JMNetDeck" and hasattr(su, "DEFAULT_GITHUB_REPO"),
              cfg_missing)
        Path(su.SOURCE_FILE).write_text('{"github_repo":"some/other","github_token":"tk"}', encoding="utf-8")
        cfg_custom = su._read_source_cfg()
        check("本地配置了其他仓库时以配置为准",
              cfg_custom.get("github_repo") == "some/other" and cfg_custom.get("github_token") == "tk",
              cfg_custom)
    finally:
        if old_source is not None:
            su.SOURCE_FILE = old_source
        shutil.rmtree(tmp_src_dir, ignore_errors=True)

    print("\n--- EXTRA_PACKAGES 机制 ---")
    if not hasattr(su, "EXTRA_PACKAGES"):
        check("存在 EXTRA_PACKAGES 配置项", False, "以后加顶层包会漏发")
    else:
        check("存在 EXTRA_PACKAGES 配置项", True)

        tmp = tempfile.mkdtemp(prefix="jm_su_test_")
        old_extra = su.EXTRA_PACKAGES
        try:
            os.makedirs(os.path.join(tmp, "plates"))
            os.makedirs(os.path.join(tmp, "static"))
            os.makedirs(os.path.join(tmp, "fakepkg"))
            Path(tmp, "plates", "a.py").write_text("x=1", encoding="utf-8")
            Path(tmp, "static", "b.html").write_text("<html>", encoding="utf-8")
            Path(tmp, "fakepkg", "c.py").write_text("y=2", encoding="utf-8")
            Path(tmp, "launcher.py").write_text("z=3", encoding="utf-8")

            su.EXTRA_PACKAGES = ()
            before = set(f[0] for f in fn(Path(tmp)))
            check("未登记的顶层包不会被分发",
                  "fakepkg/c.py" not in before, sorted(before))

            su.EXTRA_PACKAGES = ("fakepkg",)
            after = set(f[0] for f in fn(Path(tmp)))
            check("登记后的顶层包会被分发",
                  "fakepkg/c.py" in after, sorted(after))

            # 已登记的不该把原来那些挤掉
            check("登记新包不影响 plates 和 static",
                  "plates/a.py" in after and "static/b.html" in after, sorted(after))
        finally:
            su.EXTRA_PACKAGES = old_extra
            shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    print("\n" + "=" * 70)
    print("结果: %d / %d 通过" % (passed, total))
    if passed != total:
        print("\n失败项:")
        for r in RESULTS:
            if not r["ok"]:
                print("  - %s  %r" % (r["name"], r["detail"]))
        print("=" * 70)
        return 1
    print("全部通过。没有联网、没有执行真实更新。")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
