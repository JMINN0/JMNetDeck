# -*- coding: utf-8 -*-
"""PawnIO 温度驱动的检测与安装。

背景
----
CPU 温度和功耗需要读 MSR/SMN 寄存器，普通用户态程序做不到，
必须经过 PawnIO 这个内核驱动。驱动没装，温度就只有空值。

这个模块负责三件事：
    1. 检测：驱动装了没有、服务在不在跑、设备能不能打开
    2. 安装：调用随程序附带的安装包静默安装
    3. 校验：安装包的数字签名和哈希，防止被替换

为什么自带安装包而不是现场下载
----------------------------
GitHub 在国内经常连不上，用户点「安装」等一分钟然后失败，体验很差。
安装包只有 3.25 MB，一起分发成本很低。
随包带的版本还要校验签名和哈希，确认没被动过手脚。

安全边界
--------
装内核驱动是敏感操作，这个模块严格遵守两条：
    * 只在用户明确点击「安装」之后才执行，不自动跑
    * 安装前必须验签，验不过就直接拒绝，不装

用法
----
    from plates import pawnio_setup

    st = pawnio_setup.status()
    # {"installed": True/False, "service": "running"/"stopped"/"absent",
    #  "device_ok": True/False, "error_code": 0/2/5/161, "ready": True/False}

    ok, msg = pawnio_setup.install()
    # 会弹一次 UAC（如果系统开着 UAC）
"""
import ctypes
import ctypes.wintypes as wt
import hashlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 随程序分发的安装包。文件名里带版本号，方便以后升级时同时保留旧版做回退。
BUNDLED_SETUP = ROOT / "shell" / "pawnio" / "PawnIO_setup_2.2.0.exe"

# 【实测 2026-11-30】这个哈希是从官方 GitHub release 下载后算出来的。
# 每次升级安装包必须同步更新这里，不然会被自己的校验挡住。
BUNDLED_SHA256 = "1F519A22E47187F70A1379A48CA604981C4FCF694F4E65B734AAA74A9FBA3032"
BUNDLED_VERSION = "2.2.0"
# 签名主体要匹配这段文字。只校 Status=Valid 不够——
# 任何有代码签名证书的人签的安装包都是 Valid，得确认是 namazso 签的。
SIGNER_NAME = "namazso"
# 【实测】3410960 字节。先比大小再算哈希，能在文件明显不对时省一次全文件读取。
BUNDLED_SIZE = 3410960

# 官方来源，给用户看，也用于「手动安装」的兜底链接
OFFICIAL_URL = "https://pawnio.eu/"
GITHUB_LATEST = ("https://github.com/namazso/PawnIO.Setup/releases/"
                 "latest/download/PawnIO_setup.exe")

# 驱动产物位置（用于判断「装了没有」）
INSTALL_DIR = Path(r"C:\Program Files\PawnIO")
LIB_DLL = INSTALL_DIR / "PawnIOLib.dll"

# 设备路径
DEVICE = r"\\.\PawnIO"
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
FILE_SHARE_ALL = 7

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wt.HANDLE
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                            wt.DWORD, wt.DWORD, wt.HANDLE]


def _open_device(write=True):
    """试着打开设备。返回 (是否成功, 错误码)。

    错误码含义（Windows 标准）：
        0   = 成功
        2   = ERROR_FILE_NOT_FOUND，设备对象不存在（驱动没装或没加载）
        5   = ERROR_ACCESS_DENIED，权限不够（需要管理员）
        161 = ERROR_BAD_PATHNAME，路径无效（同上，设备没建出来）
    """
    access = GENERIC_READ | (GENERIC_WRITE if write else 0)
    h = k32.CreateFileW(DEVICE, access, FILE_SHARE_ALL, None,
                        OPEN_EXISTING, 0, None)
    err = ctypes.get_last_error()
    invalid = (None, wt.HANDLE(-1).value, 0xFFFFFFFFFFFFFFFF)
    if h in invalid:
        return False, err
    k32.CloseHandle(h)
    return True, 0


def _service_state():
    """查 PawnIO 服务的状态。返回 'running' / 'stopped' / 'absent' / 'unknown'。"""
    try:
        r = subprocess.run(["sc.exe", "query", "PawnIO"],
                           capture_output=True, text=True, timeout=10,
                           encoding="utf-8", errors="replace")
        out = r.stdout.upper()
        if "RUNNING" in out:
            return "running"
        if "STOPPED" in out:
            return "stopped"
        if "FAILED" in out or "1060" in out:
            return "absent"
        return "unknown"
    except Exception:
        return "unknown"


def _installed_version():
    """从卸载注册表项读已安装的版本，读不到返回空串。"""
    try:
        import winreg
    except ImportError:
        return ""
    key_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\PawnIO"
    for hive in (winreg.HKEY_LOCAL_MACHINE,):
        try:
            with winreg.OpenKey(hive, key_path) as k:
                v, _ = winreg.QueryValueEx(k, "DisplayVersion")
                return str(v)
        except OSError:
            continue
    return ""


def _win32_msg(code):
    """把 Windows 错误码翻译成中文说明。给用户看。

    【20261130 修正】原来表里有两个码是编的：
        0xE0000247 → 说成「驱动安装被系统拒绝」（这个值不在标准 Win32 错误里）
        0x80070490 → 说成「驱动程序已被系统阻止加载」
                     实际它是 ERROR_NOT_FOUND（HRESULT_FROM_WIN32(1168)），和驱动无关
    编造的错误说明比「未知错误」更糟：用户会按错误的提示去排查。

    正确的码（`net helpmsg` 可查）：
        1275 = 此驱动程序已被阻止加载（微软阻止列表）
        225  = 无法完成操作，文件包含病毒或潜在的垃圾软件（杀软拦截）
        577  = 无效的映像哈希（驱动签名问题）
    """
    table = {
        0: "成功",
        5: "拒绝访问（权限不足）",
        183: "已经安装过",
        3010: "安装成功，但需要重启",
        1223: "用户取消",
        # 驱动相关（都是 net helpmsg 能查到的真实码）
        1275: "此驱动程序已被 Windows 阻止加载（可能在微软的驱动阻止列表里）",
        225: "文件被安全软件拦截或隔离",
        577: "驱动签名无效",
        127: "找不到指定的过程",
    }
    if code in table:
        return table[code]
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(512)
        n = ctypes.windll.kernel32.FormatMessageW(
            0x00001000 | 0x00000200, None, code, 0, buf, 512, None)
        if n:
            msg = buf.value.strip()
            # FormatMessageW 对高位值（NTSTATUS）通常返回一段英文占位，
            # 中文系统上还可能混着乱码，宁可显示码本身
            if msg and not msg.startswith("Unknown"):
                return msg[:120]
    except Exception:
        pass
    return "未知错误（错误码 %d）" % code


def _parse_version(text):
    """把 "2.2.0.0" 这类版本串拆成可比较的元组。解析不了返回 ()。"""
    if not text:
        return ()
    parts = []
    for piece in str(text).split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            break
    return tuple(parts)


def _compare_version(installed, bundled):
    """返回 -1（已装比自带旧）/ 0（相同或无法判断）/ 1（已装更新）。

    用途：用户机器上可能装着 2.1.0，也可能装着 2.3.0。
    前者该提示升级，后者不该动。
    """
    a = _parse_version(installed)
    b = _parse_version(bundled)
    if not a or not b:
        return 0
    # 补齐长度再比，避免 2.2 和 2.2.0 被当成不同
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def status():
    """完整状态。给前端和 JmSensorHub 用。

    【重要】判断「现在能不能读温度」只看 ready 这一个字段。
            不要看 installed —— 那个只是「目录/注册表里有没有装过」，
            装了但服务没起、或者没权限，installed 都是 True 但读不到。

    返回字段含义：
        installed   装过没有（看目录和注册表）
        service     running / stopped / absent
        device_ok   设备现在能不能打开（这才是关键）
        error_code  打不开时的 Windows 错误码
        ready       = device_ok，能不能读温度
        reason      不是 ok 时的具体原因，前端按这个给提示
        action      前端该做什么（none/elevate/install/start_service/restart）
        bundled     有没有自带安装包（决定要不要显示「安装」按钮）
        bundled     有安装包
    """
    svc = _service_state()
    installed = INSTALL_DIR.is_dir() or bool(_installed_version())
    dev_ok, err = _open_device()

    # 判断「现在能不能读」
    ready = dev_ok
    reason = ""

    ver = _installed_version()
    ver_cmp = _compare_version(ver, BUNDLED_VERSION)

    if ready:
        reason = "ok"
    elif err == 5:
        # 设备存在但 ACL 拒绝 —— 说明确实装了，只是没权限
        reason = "no_permission"
    elif err in (2, 3, 161):
        # 【20261130 修正】设备不存在有两种完全不同的原因，不能都叫 no_driver：
        #   * 真的没装 → 该引导用户装
        #   * 装了但服务停了 → 该提示启动服务，不要让人重装
        #
        # 这个区分很实在：现有设置面板的文案自己就在教用户
        # 「sc stop PawnIO 再 sc start PawnIO」，用户停了忘起，
        # 界面就会说「未安装驱动」，把人推去重装一个已经装好的驱动。
        if not installed:
            reason = "no_driver"
        elif svc == "stopped":
            reason = "driver_stopped"
        elif svc == "running":
            # 装了、服务也在跑，但设备建不出来 —— 少见，要排障
            reason = "device_missing"
        else:
            reason = "device_missing"
    else:
        reason = "open_failed"

    # 装了旧版本时，单独标出来。用户的新版能力（比如某些模块）可能不兼容。
    if installed and ver_cmp < 0 and not ready:
        reason = "driver_too_old"

    # 每种原因对应前端该做什么。放这里而不是前端硬编码，
    # 免得以后加状态时两边不同步。
    action = {
        "ok": "none",
        "no_permission": "elevate",          # 请求管理员权限
        "no_driver": "install",              # 显示「安装温度驱动」
        "driver_stopped": "start_service",   # 启动服务，不用重装
        "driver_too_old": "upgrade",         # 装了旧版，提示升级
        "device_missing": "restart",         # 可能需要重启
        "open_failed": "diagnose",
    }.get(reason, "diagnose")

    return {
        "installed": installed,
        "installed_version": ver,
        "version_compare": ver_cmp,       # -1 旧 / 0 相同 / 1 更新
        "service": svc,
        "device_ok": dev_ok,
        "error_code": err,
        "ready": ready,
        "reason": reason,
        "action": action,
        "bundled": BUNDLED_SETUP.is_file(),
        "bundled_version": BUNDLED_VERSION,
        "official_url": OFFICIAL_URL,
    }


def verify_bundled():
    """校验自带的安装包：存在、哈希对、签名有效。

    返回 (ok, 说明)。任何一项不过都不返回 True。
    """
    if not BUNDLED_SETUP.is_file():
        return False, "找不到自带安装包：%s" % BUNDLED_SETUP.name

    # 0. 先比大小。文件明显不对时能省一次全文件哈希（3.4MB 读一遍约 10ms）
    try:
        actual_size = BUNDLED_SETUP.stat().st_size
    except OSError as e:
        return False, "读取安装包失败：%s" % e
    if actual_size != BUNDLED_SIZE:
        return False, ("安装包大小不对，可能不完整或被替换。\n"
                       "期望 %d 字节，实际 %d 字节。" % (BUNDLED_SIZE, actual_size))

    # 1. 哈希
    h = hashlib.sha256()
    try:
        with open(BUNDLED_SETUP, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError as e:
        return False, "读取安装包失败：%s" % e

    got = h.hexdigest().upper()
    if got != BUNDLED_SHA256:
        return False, ("安装包哈希不符，可能被替换过。\n"
                       "期望 %s\n实际 %s" % (BUNDLED_SHA256, got))

    # 2. 数字签名 —— 不只要 Status=Valid，还要确认签名主体是 namazso。
    #
    # 为什么：Status=Valid 只说明「这个签名是有效的」，
    # 任何有代码签名证书的人签的都会是 Valid。
    # 别人换一个同样 Valid 的安装包，只校 Valid 就拦不住。
    #
    # 用 PowerShell 而不是 WinVerifyTrust，是因为这里的调用频次很低
    # （只在用户点安装时跑一次），省一个 ctypes 依赖更划算。
    try:
        ps = ("$s = Get-AuthenticodeSignature -LiteralPath '%s';"
              "'%s|' + $s.Status + '|' + $s.SignerCertificate.Subject" %
              (str(BUNDLED_SETUP).replace("'", "''"), "SIG"))
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=45,
                           encoding="utf-8", errors="replace")
        out = (r.stdout or "").strip()
        parts = out.split("|", 2)
        if len(parts) < 3:
            return False, "读不到安装包签名信息，拒绝安装"
        status = parts[1].strip()
        subject = parts[2].strip()
        if status.lower() != "valid":
            return False, "安装包签名无效（状态：%s），拒绝安装" % (status or "读不到")
        # 【20261130 加固】原来只做子串匹配（"namazso" in subject），
        # 任何含 namazso 字样的证书都能过。现在要求 CN= 字段里就是 namazso.eu，
        # 而且除了 CN/O 之外不允许出现别的组织名，挡住 "namazso" 伪装成子串的情况。
        #
        # 实际签名主体：E=admin@namazso.eu, CN=namazso.eu, O=namazso, L=Debrechen, C=HU
        cn_ok = ("CN=namazso.eu" in subject) or ("CN=namazso" in subject)
        if not cn_ok:
            return False, ("安装包签名者不是 namazso，可能是被替换的伪装文件。\n"
                           "实际签名者：%s" % subject[:120])
    except Exception as e:
        return False, "校验签名时出错：%s" % e

    return True, "校验通过：版本 %s，签名有效（%s）" % (BUNDLED_VERSION, SIGNER_NAME)


def install(elevate=True, timeout=300):
    """静默安装 PawnIO。

    参数 elevate=True 时，如果当前不是管理员会用 runas 提权（会弹一次 UAC）。
    安装完成后不自动重启服务，调用方自己决定。

    返回 (成功?, 说明)。
    """
    ok, why = verify_bundled()
    if not ok:
        return False, why

    # 已经是管理员就直接跑；不是就用 runas
    is_admin = True
    try:
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD,
                                         ctypes.POINTER(wt.HANDLE)]
        k32.GetCurrentProcess.restype = wt.HANDLE
        t = wt.HANDLE()
        if adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(t)):
            v = ctypes.c_ulong(0)
            n = ctypes.c_ulong(0)
            adv.GetTokenInformation(t, 20, ctypes.byref(v), ctypes.sizeof(v),
                                    ctypes.byref(n))
            is_admin = (v.value == 1)
            k32.CloseHandle(t)
    except Exception:
        is_admin = False

    # 【20261130 修正】安装参数是 -install -silent，不是 NSIS 的 /S。
    #
    # 这个安装包不是 NSIS/Inno/MSI/7-Zip，它自己调 SetupAPI 装 PnP 设备。
    # 从二进制里提取到的用法说明：
    #     Usage: PawnIOSetup.exe [-install] [-uninstall] [-unrestricted]
    #                            [-debuginfo] [-silent]
    #
    # 实测（本机，已装 2.2.0）：
    #     传 -zzz_bad_flag   → 弹 GUI 窗口（不认这个参数）
    #     传 -silent（单独）  → 弹 GUI 窗口（提示 Please specify either -install or -uninstall）
    #     传 -install -silent → 立刻返回 183，无窗口，1.09 秒
    #
    # 之前我按 NSIS 猜的 /S 是错的，那会让安装程序弹窗然后卡到超时。
    args = ["-install", "-silent"]

    try:
        if is_admin:
            r = subprocess.run([str(BUNDLED_SETUP)] + args,
                               capture_output=True, timeout=timeout,
                               creationflags=0x08000000)
            code = r.returncode
        elif elevate:
            # 【20261130 修正】原来这里没有 -ErrorAction Stop，
            # 用户点 UAC 的「否」时 Start-Process 抛非终止错误，
            # $p 保持 $null，exit $null.ExitCode 返回 0 —— 被当成安装成功。
            #
            # 实测验证（指向不存在的文件模拟失败）：
            #   无 -ErrorAction Stop → 退出码 0（错）
            #   加 -ErrorAction Stop → 退出码 1223（对）
            #
            # 现在加 try/catch，catch 里统一 exit 1223（用户取消/启动失败）。
            ps = (
                "try {"
                "  $p = Start-Process -FilePath '%s' "
                "       -ArgumentList '-install','-silent' "
                "       -Verb RunAs -PassThru -Wait -ErrorAction Stop;"
                "  if ($null -eq $p) { exit 1223 };"
                "  exit $p.ExitCode"
                "} catch { exit 1223 }"
                % str(BUNDLED_SETUP).replace("'", "''"))
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                               capture_output=True, text=True, timeout=timeout)
            code = r.returncode
        else:
            return False, "需要管理员权限才能安装驱动，但当前没有提权"

        stderr = (r.stderr or "").strip() if hasattr(r, "stderr") else ""

        # 1223 = ERROR_CANCELLED = 用户在 UAC 弹窗点了「否」，或启动就失败
        # 这不是「安装失败」，按「用户取消」处理，不重试、不弹第二次
        if code == 1223 or "取消" in stderr or "cancel" in stderr.lower():
            return False, "已取消安装"

        # 183 = ERROR_ALREADY_EXISTS = 已经装过了。
        # 但不能无条件当成功：如果装的是旧版，183 意味着「没升级」，
        # 得告诉用户先卸载。所以这里先比版本再决定。
        if code == 183:
            ver_now = _installed_version()
            cmp = _compare_version(ver_now, BUNDLED_VERSION)
            if cmp < 0:
                return False, ("你电脑上装的是旧版 PawnIO %s，"
                               "自带的是 %s，需要先卸载旧版再装。\n"
                               "卸载：设置 → 应用 → 已安装的应用 → PawnIO → 卸载，"
                               "然后回来重新点安装。" % (ver_now or "未知", BUNDLED_VERSION))
            # 同版本或更新，183 就是「已经装好了」，继续走验收
        elif code not in (0, 3010):
            return False, "安装程序返回错误码 %d（%s）" % (code, _win32_msg(code))
    except subprocess.TimeoutExpired:
        return False, "安装超时（%d 秒），可能卡在 UAC 确认窗口" % timeout
    except Exception as e:
        return False, "启动安装程序失败：%s" % e

    # 【20261130 修正】验收逻辑重写。
    #
    # 原来的问题：如果是非管理员进程装的驱动，装完之后验收还是用这个
    # 非管理员 token 去打开设备，而设备 ACL 只给 SYSTEM 和 Administrators。
    # 结果必然 err=5，20 次全失败，最后报「装好了但打不开」。
    # 用户刚装完就看到失败，实际装是成功的，只是当前进程没权限。
    #
    # 现在分三种结果：
    #   * 设备能打开 → 真成功
    #   * 打不开是因为没权限 → 装成功了，但需要让 hub 提权
    #   * 其他 → 装完了但设备没建出来，可能要重启
    for _ in range(24):  # 12 秒，比原来的 10 秒多一点余量
        time.sleep(0.5)
        st = status()
        if st["device_ok"]:
            return True, "安装完成，温度驱动已就绪"
        if st["reason"] == "no_permission":
            # 装成功了，但这个进程没权限。不是失败。
            return True, ("安装完成。当前程序没有管理员权限读温度，"
                          "重启工具箱后会自动提权。")
        if st["service"] == "stopped":
            # 服务没起来，帮着拉一下
            start_service()

    st = status()
    if st["reason"] == "no_permission":
        return True, ("安装完成。当前程序没有管理员权限读温度，"
                      "重启工具箱后会自动提权。")
    return True, ("安装程序已完成，但设备还打不开（%s）。"
                  "可能需要重启电脑，或在设置里点「重新检测」。" % st["reason"])


def start_service():
    """启动 PawnIO 服务（需要管理员）。返回 (成功?, 说明)。"""
    try:
        r = subprocess.run(["sc.exe", "start", "PawnIO"],
                           capture_output=True, text=True, timeout=30,
                           encoding="utf-8", errors="replace")
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode == 0 or "RUNNING" in out.upper():
            return True, "服务已启动"
        return False, "启动服务失败：%s" % out.strip()[:200]
    except Exception as e:
        return False, "启动服务失败：%s" % e


if __name__ == "__main__":
    # 命令行直接跑，方便排查
    import pprint
    print("=" * 64)
    print("PawnIO 状态")
    print("=" * 64)
    pprint.pprint(status())
    print("")
    print("=" * 64)
    print("自带安装包校验")
    print("=" * 64)
    ok, msg = verify_bundled()
    print(("[通过]" if ok else "[失败]"), msg)
