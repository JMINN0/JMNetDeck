#!/usr/bin/env python3
"""导出可公开的 JM 网络工具箱源码。

只复制白名单里的源码和静态资源，绝不复制 data/、_AI协作/、备份、
运行时缓存、真实服务器配置或数据库。复制完做一次轻量密钥扫描。
"""
import argparse
import os
import re
import shutil
import sys
from pathlib import Path

# 【20261202 目录改造后】
# 项目结构变成：
#   <根>\JMNetDeck.exe   LICENSE  NOTICE  README.md  .gitignore
#   <根>\app\            launcher.py  plates\  static\  shell\ ...
#   <根>\tools\  tests\  docs\        开发资料
#
# 所以这里要区分两个根：
#   PROJECT  项目根，放 LICENSE / NOTICE / README.md / .gitignore / tools / tests / docs
#   SOURCE   代码根，即 app\，放 launcher.py / plates / static / shell
#
# 原来是 SOURCE = parent.parent 指向项目根，搬完之后那边已经没有 launcher.py 了，
# 实测导出结果：14 个程序文件缺失、4 个目录缺失，导出来的是一个跑不起来的空壳。
PROJECT = Path(__file__).resolve().parent.parent
SOURCE = PROJECT / "app"

# 从代码根（app/）取的文件
FILES = [
    "launcher.py",
    "tray_app.py",
    "boot_check.py",
    "stop_server.py",
    "jm_app_settings.py",
    "jm_apply_pending.py",
    "jm_hidewin.py",
    "jm_strip_control.py",
    "jm_sysmon.py",
    "jm_taskbar.py",
    "jm_update_restart.py",
    "jm_watch_spawn.py",
    "requirements.txt",
    "version.json",
    "启动服务器.bat",
    "停止服务器.bat",
]

# 从项目根取的发布用文件
ROOT_FILES = [
    "LICENSE",
    "NOTICE",
    "README.md",
    ".gitignore",
    "README.txt",
]
# 【20261201 修正】原来只导 4 个 .py，漏了 8 个 jm_*.py。
# 那些是托盘、监控条控制、自更新重启等必需文件，
# 漏掉的后果是用户拿到的源码根本跑不起来。
# 从代码根（app/）取的目录
DIRS = ["plates", "static", "android-client", "android-native",
        "shell/modules"]

# 从项目根取的目录（开发资料，不在 app/ 下）
#
# 【20261202 注意】tools/ 曾经整个导出，但里面有一批「只有 JMINNO 这台机器能用」
# 的脚本，写死了本机绝对路径：
#   ai_bridge.py:19   写死了开发机的用户目录（本机专用）
#   migrate_to_app.py  含本机绝对路径（搬迁专用，不上公开仓库）
# 导出到公开仓库等于公布开发机的用户名和目录结构。
#
# 所以 tools/ 改成「只导白名单」，列表在 tools_export_whitelist() 里。
ROOT_DIRS = ["tests", "docs"]

# shell/modules 单独列出来：PawnIO 的 .bin 和 .p 源码都在里面，
# LGPL 要求分发二进制时提供对应源码，所以要一起导。

IGNORE_DIRS = {
    "__pycache__", ".venv", ".venv.dead_20260920_140734", "_archive_backups",
    "_AI协作", "data", "uploads", "stream_output", "python", "图片",
}

# tools/ 下可以公开的脚本。
# 判断标准：里面没有本机绝对路径（C:\Users\... / 本机盘符路径）、
# 没有私人 token、换台机器能直接跑。
TOOLS_WHITELIST = [
    "export_clean.py",       # 本文件，别人要用它做二次导出
    "verify_structure.py",   # 结构体检
    "make_release_tls.py",   # 生成发布版证书
    "renew_tls_for_current_ip.py",  # 换机器后重签证书
    "build_release.py",      # 生成发布目录
]

# tests/ 里不能直接导出的文件。
#
# 【20261202】test_export_scanner.py 的全部内容就是一份「敏感数据样本库」：
#   'host = "192.168.1.50"'
#   'mac = "00:11:22:33:44:55"'
#   'path = "example_ed25519"'
#   'token = "<redacted-sample>"'
# 它的作用就是喂给扫描器看能不能抓到。所以只要导出它，扫描器必然报满屏，
# 而那些都是假的测试数据，不是真泄露。
#
# 但这个文件本身对贡献者有价值（想加扫描规则时要跑它），
# 所以不删，只在导出时跳过，并在导出的 tests 目录里留一份说明。
TESTS_SKIP = {
    "test_export_scanner.py",
}
IGNORE_SUFFIXES = {".pyc", ".pyo", ".log", ".db", ".sqlite", ".sqlite3", ".zip", ".apk"}
IGNORE_PATTERNS = [
    re.compile(r"\.bak-"), re.compile(r"\.broken-"), re.compile(r"^\.jm_"), re.compile(r"^server\.log$"),
    re.compile(r"^JmToolbox.*\.apk\.sha256\.txt$"),
]

SCAN_PATTERNS = {
    "私钥内容": re.compile(r"BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY"),
    "本机 SSH 私钥名": re.compile(
        r"(?:jm_server_ed25519|yin_tw_ed25519|id_rsa|id_ed25519)\b"),
    # 【20261202】原来这条写的是 re.compile(r"[A-Za-z]:[\\/]+测试[\\/]")，
    # 「测试」是开发机上的目录名，不该硬编码进通用扫描器。
    # 现在改成识别「盘符 + 本机常见个人目录」，任何机器都适用。
    "个人目录": re.compile(
        r"[A-Za-z]:[\\/]+(?:测试|Users|用户|Documents and Settings|桌面|Desktop)[\\/]",
        re.I),
    "Administrator 用户目录": re.compile(r"C:[\\/]+Users[\\/]+Administrator", re.I),
    "GitHub token": re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    "开源前需处理": re.compile(r"TODO_JMINNO|需 JMINNO 确认"),
    # 【20261201】内网 IP 只报「真实私有段」，不报代码里的默认值和保留段。
    #
    # 为什么收紧：第一版规则扫出 202 处，其中 90% 是误报——
    #   net_diag.py 里 192.168.1.1 是默认网关常量，192.168.137. 是 Windows 热点网卡前缀
    #   tests 里 192.168.1.1 + 假 MAC 是测试用的假数据
    #   requirements.txt 的 pillow==10.0.1 被当成 10.0.0.1
    # 误报太多会让人直接忽略整份报告，等于没有扫描。
    #
    # 排除的都是「网络设备的出厂默认值」，代码里当常量用的：
    #   192.168.1.x / 192.168.0.x  绝大多数路由器默认网段
    #   192.168.56.x               VirtualBox
    #   192.168.99.x               Docker
    #   192.168.137.x              Windows 移动热点
    #   10.0.0.x / 10.10.10.x      常见默认值
    #   172.16.0.x                 常见 VPN 默认
    #   192.168.50.x               tests/test_ont_p2_2.py 刻意造的测试网段
    #                              （50 不是任何厂商的默认值，是测试专用）
    #   x.x.x.0/NN                 CIDR 网段定义（如 192.168.0.0/16），
    #                              这是协议常量不是具体主机地址
    "疑似真实内网 IP": re.compile(
        r"\b(?:"
        r"192\.168\.(?!1\.\d+|0\.\d+|56\.\d+|99\.\d+|137\.\d+|50\.\d+)"
        r"\d{1,3}\.\d{1,3}(?!/)"
        r"|10\.(?!0\.0\.|10\.10\.)\d{1,3}\.\d{1,3}\.\d{1,3}(?!/)"
        r"|172\.(?:1[6-9]|2\d|3[01])\.(?!16\.0\.)\d{1,3}\.\d{1,3}(?!/)"
        r")\b"),
    # MAC 只报「看起来像真设备的」。
    #
    # 实测误报来源（都已确认是协议常量）：
    #   01:00:5e:xx  IPv4 组播 MAC 前缀（net_diag.py:1759）
    #   ff:ff:ff:ff 广播
    #   00:11:22 / 11:22:33 / aa:bb:cc / 12:34:56  测试里造的假 MAC
    #   33:33:xx     IPv6 组播
    #   01:80:c2    生成树协议
    # 【20261202】下面这些前缀在 tests/ 里当测试数据用，实测都不在项目自带的
    # OUI 库里，是刻意造的假 MAC，不是真实设备：
    #   d8:bb:c1 / 00:e0:fc / b0:25:aa / dc:65:55 / 48:5b:39
    "疑似真实 MAC": re.compile(
        r"\b(?!00:11:22|11:22:33|aa:bb:cc|12:34:56"
        r"|01:00:5e|ff:ff:ff|33:33:|01:80:c2|00:00:00"
        r"|d8:bb:c1|00:e0:fc|b0:25:aa|dc:65:55|48:5b:39)"
        r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}\b"),
}
TEXT_SUFFIXES = {".py", ".js", ".html", ".css", ".md", ".json", ".txt", ".bat",
                 ".ps1", ".yml", ".yaml", ".toml", ".ini", ".cfg",
                 # 【20261201 补充】.cs 原来没扫，而 shell/*.cs 里有绝对路径
                 ".cs", ".csproj", ".sln", ".sh", ".xml", ".conf", ".inf"}

# 扫描时要放过的具体行。
#
# 【20261202】有几处会被规则命中，但它们不是泄露：
#   mem_capture.py:  os.environ.get("USERPROFILE", r"C:\Users\Default")
#                     → Windows 的系统默认用户目录，不是某个真人的目录
#   server.html:      placeholder="/home/user/.ssh/id_ed25519"
#                     → 输入框提示文字，Linux 通用示例
#   docs 里:          /root/.ssh/id_rsa、/etc/shadow
#                     → 安全文档在讲攻击面，写的是通用路径
#
# 判据：只放过「一眼能看出是系统默认值或文档示例」的字面量，
# 不放行任何看起来像具体主机/具体用户的地址。
SCAN_ALLOW_LINES = (
    r"C:\Users\Default",
    r'placeholder="/home/user/.ssh/',
    "/root/.ssh/id_rsa",
    "/etc/shadow",
    # server_panel.py 的脱敏替换字面量本身含私钥头，是规则不是私钥
    "-----BEGIN PRIVATE KEY-----***",
)

# 这些目录里的文档是开发过程记录，不进发布版。
# 它们含大量内网 IP、SSH 私钥名、个人目录，扫描也救不了，直接排除。
EXCLUDE_DOCS = {
    "docs/VPS-WireGuard桥接方案-20261024.md",
    "docs/梯子专用交接-20261024.md",
    "docs/安全权限加固-20261024.md",
    "docs/工具箱交接-第二批-20261029.md",
    "docs/工具箱安全升级交接-20261029.md",
    "docs/手机独立控制-20261024.md",
    "docs/给手机端AI的设计说明-20261024.md",
    "docs/原生版-安装与测试-20261023.md",
    "docs/开源与App化-评估与路线-20261022.md",
    "docs/下载器测试-20261020",
    "docs/AI Studio远程访问修复-20261024.md",
    "docs/远程服务器-台湾迁移-20261029.md",
    "docs/screenshots-release",
}


def ignored(path: Path) -> bool:
    if path.name in IGNORE_DIRS or path.suffix.lower() in IGNORE_SUFFIXES:
        return True
    return any(p.search(path.name) for p in IGNORE_PATTERNS)


def _doc_excluded(rel_posix: str) -> bool:
    """这份文档是不是「开发过程记录」，不该进发布版。

    这些文档里全是内网 IP、SSH 私钥名、个人目录路径，
    靠扫描只能发现问题，改不掉——它们本来就是内部记录。
    所以直接不导出。
    """
    for pat in EXCLUDE_DOCS:
        if rel_posix == pat or rel_posix.startswith(pat.rstrip("/") + "/"):
            return True
    return False


def copy_tree(src: Path, dst: Path, base: Path = None):
    """递归复制 src 到 dst。

    base 是项目根，用来算相对路径（判断 EXCLUDE_DOCS）。
    rel 是相对于 base 的路径，dst 已经是对应目录，
    所以目录结构直接用 rel 的末段拼即可。
    """
    if base is None:
        base = src
    for root, dirs, files in os.walk(src):
        root_p = Path(root)
        dirs[:] = [d for d in dirs if not ignored(root_p / d)]

        # 这个目录对应的输出位置：dst + 相对 src 的路径
        rel_from_src = root_p.relative_to(src)
        out = dst / rel_from_src
        out.mkdir(parents=True, exist_ok=True)

        for name in files:
            f = root_p / name
            if ignored(f):
                continue
            # 检查是不是被排除的内部文档（相对项目根判断）
            try:
                rel_file = f.relative_to(base).as_posix()
            except ValueError:
                rel_file = name
            if _doc_excluded(rel_file):
                continue
            shutil.copy2(f, out / name)


def _copy_tests(src: Path, dst: Path):
    """复制 tests/，跳过样本库文件，并在目标目录留一份说明。

    为什么单独写：test_export_scanner.py 里全是假的敏感样本
    （内网 IP、MAC、SSH 密钥名、GitHub token），
    它的用途就是喂给扫描器验证规则有效。直接导出会让扫描器报满屏假警报。
    """
    skipped = []
    for root, dirs, files in os.walk(src):
        root_p = Path(root)
        dirs[:] = [d for d in dirs if not ignored(root_p / d)]
        rel_from_src = root_p.relative_to(src)
        out = dst / rel_from_src
        out.mkdir(parents=True, exist_ok=True)
        for name in files:
            f = root_p / name
            if ignored(f):
                continue
            if name in TESTS_SKIP:
                skipped.append(name)
                continue
            shutil.copy2(f, out / name)

    if skipped:
        note = dst / "_SKIPPED.md"
        note.write_text(
            "# 这些测试文件没有导出\n\n"
            + "".join("- `%s`\n" % n for n in sorted(set(skipped)))
            + "\n原因：它们的全部内容就是一份敏感数据样本库（内网 IP、MAC、"
            "SSH 密钥名、GitHub token），用来验证导出扫描器能抓到这些格式。\n"
            "直接放进仓库会让扫描器对自己报满屏假警报。\n\n"
            "需要它们的话，从源码仓库的开发分支取，不要在发布分支里加回来。\n",
            encoding="utf-8")


def scan(target: Path):
    hits = []
    for root, dirs, files in os.walk(target):
        dirs[:] = [d for d in dirs if d not in ("python", "__pycache__", ".git")]
        for name in files:
            p = Path(root) / name
            if p.suffix.lower() not in TEXT_SUFFIXES or p.name == "export_clean.py":
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for label, pat in SCAN_PATTERNS.items():
                for m in pat.finditer(text):
                    line = text.count("\n", 0, m.start()) + 1
                    # 取这一行的原文，看是不是允许放过的系统默认值
                    line_start = text.rfind("\n", 0, m.start()) + 1
                    line_end = text.find("\n", m.start())
                    if line_end < 0:
                        line_end = len(text)
                    line_text = text[line_start:line_end]
                    if any(a in line_text for a in SCAN_ALLOW_LINES):
                        continue
                    hits.append((str(p.relative_to(target)), line, label))
    return hits


def examples(target: Path):
    d = target / "docs" / "examples"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.example.json").write_text(
        '{\n  "schema_version": 1,\n  "bind_host": "127.0.0.1",\n  "port": 0,\n'
        '  "lan_access": false,\n  "upload_dir": "",\n  "log_level": "info"\n}\n',
        encoding="utf-8")
    (d / "servers.example.json").write_text('{"servers": []}\n', encoding="utf-8")
    (d / "pool.example.json").write_text('{"proxies": []}\n', encoding="utf-8")


def sanitize_public_files(target: Path):
    """公开导出前的个别脱敏：去掉开发机专用目录快捷按钮与真实网段注释。

    这些不是密钥，但会暴露作者本机盘符目录/局域网网段；只在导出副本里处理，
    不改开发目录里的可用界面。
    """
    appjs = target / "static" / "js" / "app.js"
    if appjs.is_file():
        lines = appjs.read_text(encoding="utf-8", errors="ignore").splitlines(keepends=True)
        kept = []
        for ln in lines:
            # 只保留不带具体本机盘符路径的快捷入口（如根目录按钮）
            if 'class="btn-quick-dir"' in ln and "loadServerPath('')" not in ln:
                continue
            kept.append(ln)
        appjs.write_text("".join(kept), encoding="utf-8", newline="")
    nd = target / "plates" / "net_diag.py"
    if nd.is_file():
        s = nd.read_text(encoding="utf-8", errors="ignore")
        s = re.sub(r"(all_hosts = \[str\(ip\) for ip in net\.hosts\(\)\]\s*)#[^\r\n]*",
                   r"\1# 列出网段内所有主机地址", s)
        nd.write_text(s, encoding="utf-8", newline="")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("target", help="导出目标目录，不能是项目目录本身")
    ap.add_argument("--force", action="store_true", help="目标非空时仍继续")
    args = ap.parse_args()
    target = Path(args.target).expanduser().resolve()
    if target == SOURCE or SOURCE in target.parents \
            or target == PROJECT or PROJECT in target.parents:
        print("目标不能放在项目目录内部，避免把 data/ 和备份卷进去。", file=sys.stderr)
        return 2
    if target.exists() and any(target.iterdir()) and not args.force:
        print("目标目录不是空的；确认后用 --force。", file=sys.stderr)
        return 2
    target.mkdir(parents=True, exist_ok=True)

    # 【20261202】三个来源分开取：
    #   项目根  -> LICENSE / NOTICE / README / .gitignore / README.txt
    #   app/    -> 程序源码、静态资源、shell/modules
    #   项目根  -> tests / tools / docs
    for name in ROOT_FILES:
        src = PROJECT / name
        if src.is_file():
            shutil.copy2(src, target / name)

    for name in FILES:
        src = SOURCE / name
        if src.is_file():
            shutil.copy2(src, target / name)

    for name in DIRS:
        src = SOURCE / name
        if src.is_dir():
            copy_tree(src, target / name, base=SOURCE)

    for name in ROOT_DIRS:
        src = PROJECT / name
        if src.is_dir():
            if name == "tests":
                # tests/ 要跳过样本库文件，见 TESTS_SKIP 的说明
                _copy_tests(src, target / name)
            else:
                copy_tree(src, target / name, base=PROJECT)

    # tools/ 只导公开能用的那几个（没有本机绝对路径的）
    tools_dst = target / "tools"
    tools_dst.mkdir(parents=True, exist_ok=True)
    for name in TOOLS_WHITELIST:
        src = PROJECT / "tools" / name
        if src.is_file():
            shutil.copy2(src, tools_dst / name)
    examples(target)
    # 不在导出里复制图标；确认版权后再手动加入。
    (target / "docs" / "ASSETS-TODO.md").write_text(
        "# 资源说明\n\n- `tubiao.png` 暂不随源码仓库分发，发布包中的图标由项目作者提供。\n"
        "- FontAwesome 当前走 CDN，正式离线版需要放到本地 `static/vendor/` 并附许可。\n"
        "- FFmpeg 二进制为 GPLv3，发布安装包时保留 `NOTICE` 中的许可证与源码获取说明。\n",
        encoding="utf-8")

    sanitize_public_files(target)

    hits = scan(target)
    print("导出完成：%s" % target)
    print("已复制源码、静态资源、测试和文档；未复制 data/、_AI协作/、备份和运行时。")
    if hits:
        print("\n密钥/隐私扫描命中 %d 处，请逐条处理后再提交：" % len(hits))
        for path, line, label in hits:
            print("  %s:%s  %s" % (path, line, label))
        return 1
    print("密钥/隐私扫描：没有命中已知的固定密码、私钥、个人地址。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
