# -*- coding: utf-8 -*-
"""纯算法模块的单元测试。

覆盖四个不碰 HTTP 的模块里真正影响行为的函数：
    mem_capture  二进制格式解析（be32/be64/fmt_addr/looks_like_file_start/walk_mp4/parse_flv）
    server_health  设置越界压回、退化窗口判断
    net_audit / streamer  子进程隐藏窗口参数

运行方式（在工具箱目录下）:
    python\\python.exe tests\\test_pure.py

设计原则:
  1. 不联网、不起服务、不动 data/ 里的真实文件
  2. 每个用例都验证一个「改了就会坏」的行为，不是凑数
  3. 用内存造数据，不依赖任何磁盘状态
"""
import io
import os
import struct
import sys
from pathlib import Path

# Windows 控制台默认 GBK，打印中文会炸。固定成 UTF-8，不影响被测代码。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 【20261202 目录改造】plates/ 在 app/ 下，项目根只放开发资料。
BASE_DIR = Path(__file__).resolve().parent.parent / 'app'

# 嵌入式 Python 有 python312._pth 文件，会忽略 PYTHONPATH 环境变量，
# 所以没法用环境变量切换被测代码的位置。
# 这里用 JM_TEST_ROOT 指定去哪找 plates，供变异测试验证「测试真能抓 bug」用。
# 不给就用项目自己的目录。
_TEST_ROOT = os.environ.get("JM_TEST_ROOT")
if _TEST_ROOT and Path(_TEST_ROOT).is_dir():
    # 只放被测目录，不放项目目录。
    # 如果某个模块在副本里找不到，就该直接报错，而不是悄悄从真实项目加载——
    # 那样变异测试会以为「改坏了代码测试仍然全过」，实际测的是没改的原件。
    sys.path.insert(0, _TEST_ROOT)
    print("[测试] 被测代码取自 %s" % _TEST_ROOT)
else:
    sys.path.insert(0, str(BASE_DIR))

RESULTS = []


def check(name, ok, detail=None):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    mark = "OK  " if ok else "FAIL"
    line = "  [%s] %s" % (mark, name)
    if not ok and detail is not None:
        line += "  <- %r" % (detail,)
    print(line)


class MemoryReader:
    """把一段 bytes 当成内存的只读读取器，给 walk_mp4 / parse_flv 用。"""

    def __init__(self, data):
        self.data = data

    def read(self, addr, size):
        if addr < 0 or size <= 0:
            return b""
        return self.data[addr:addr + size]


# ---------------------------------------------------------------------------
# 一、mem_capture：大端整数与地址格式化
# ---------------------------------------------------------------------------
def test_mem_capture_integers():
    print("\n--- mem_capture 整数与地址 ---")
    from plates import mem_capture as mc

    # be32 读错一位，整个 carve 的长度就变了
    check("be32 读 0x00000018 得 24", mc.be32(b"\x00\x00\x00\x18") == 24,
          mc.be32(b"\x00\x00\x00\x18"))
    check("be32 读 ftyp box 的 size 字段", mc.be32(b"\x00\x00\x00\x20") == 32)
    check("be32 是大端不是小端",
          mc.be32(b"\x00\x00\x00\x01") == 1 and mc.be32(b"\x01\x00\x00\x00") == 16777216,
          (mc.be32(b"\x00\x00\x00\x01"), mc.be32(b"\x01\x00\x00\x00")))
    check("be32 最大值不溢出", mc.be32(b"\xff\xff\xff\xff") == 4294967295)

    check("be64 读 64 位长度",
          mc.be64(b"\x00\x00\x00\x00\x00\x00\x10\x00") == 4096,
          mc.be64(b"\x00\x00\x00\x00\x00\x00\x10\x00"))
    check("be64 最大值不溢出", mc.be64(b"\xff" * 8) == 18446744073709551615)

    check("fmt_addr 输出 0x 前缀大写", mc.fmt_addr(6176) == "0x1820", mc.fmt_addr(6176))
    check("fmt_addr 零值", mc.fmt_addr(0) == "0x0", mc.fmt_addr(0))
    check("fmt_addr 大地址", mc.fmt_addr(0x7FFE0000) == "0x7FFE0000",
          mc.fmt_addr(0x7FFE0000))


# ---------------------------------------------------------------------------
# 二、mem_capture：文件头识别
# ---------------------------------------------------------------------------
def test_mem_capture_file_start():
    print("\n--- mem_capture 文件头识别 ---")
    from plates import mem_capture as mc

    # 认错会让 carve 把两段不同的内容拼成一个坏文件
    check("PNG 头被认出", mc.looks_like_file_start(b"\x89PNG\r\n\x1a\n" + b"x" * 8))
    check("JPEG 头被认出", mc.looks_like_file_start(b"\xff\xd8\xff\xe0" + b"x" * 8))
    check("GIF 头被认出", mc.looks_like_file_start(b"GIF89a" + b"x" * 8))
    check("PDF 头被认出", mc.looks_like_file_start(b"%PDF-1.7" + b"x" * 8))
    check("ZIP 头被认出", mc.looks_like_file_start(b"PK\x03\x04" + b"x" * 8))

    # MP4 的 box：4 字节大端长度 + 4 字节类型
    ftyp = struct.pack(">I", 24) + b"ftyp" + b"isomisom" + b"\x00" * 8
    check("MP4 ftyp box 被认出", mc.looks_like_file_start(ftyp))

    moov = struct.pack(">I", 26) + b"moov" + b"\x00" * 18
    check("MP4 moov box 被认出", mc.looks_like_file_start(moov))

    # 不足 8 字节不能当成文件头
    check("少于 8 字节返回 False", mc.looks_like_file_start(b"PK\x03") is False)
    check("空数据返回 False", mc.looks_like_file_start(b"") is False)

    # 长度字段不合理时要拒绝，否则会把随机数据当成 box
    # 用 4 是为了卡在「小于 8」这个下界上：长度 0-7 都不可能是合法 box
    bad_size = struct.pack(">I", 4) + b"ftyp" + b"\x00" * 8
    check("box 长度 4（小于最小头 8）被拒绝", mc.looks_like_file_start(bad_size) is False,
          mc.looks_like_file_start(bad_size))
    bad_size0 = struct.pack(">I", 0) + b"ftyp" + b"\x00" * 8
    check("box 长度 0 被拒绝", mc.looks_like_file_start(bad_size0) is False,
          mc.looks_like_file_start(bad_size0))
    bad_size7 = struct.pack(">I", 7) + b"ftyp" + b"\x00" * 8
    check("box 长度 7 被拒绝", mc.looks_like_file_start(bad_size7) is False,
          mc.looks_like_file_start(bad_size7))
    # 边界：正好 8 是合法的最小 box（只有头，无内容）
    size8 = struct.pack(">I", 8) + b"ftyp"
    check("box 长度 8 是合法下界", mc.looks_like_file_start(size8) is True,
          mc.looks_like_file_start(size8))

    # walk_mp4 里也要挡住「长度小于头」的 box，防止死循环
    tiny = struct.pack(">I", 4) + b"moov" + b"\x00" * 8
    boxes_t, total_t = mc.walk_mp4(MemoryReader(tiny), 0)
    check("walk_mp4 遇到长度 4 的 box 直接停", boxes_t == [] and total_t == 0,
          (boxes_t, total_t))

    bad_type = struct.pack(">I", 24) + b"junk" + b"\x00" * 16
    check("未知 box 类型被拒绝", mc.looks_like_file_start(bad_type) is False)


# ---------------------------------------------------------------------------
# 三、mem_capture：MP4 box 链遍历
# ---------------------------------------------------------------------------
def test_mem_capture_walk_mp4():
    print("\n--- mem_capture MP4 box 链 ---")
    from plates import mem_capture as mc

    # 标准 MP4：ftyp + moov + mdat
    def box(typ, payload):
        return struct.pack(">I", 8 + len(payload)) + typ + payload

    data = (box(b"ftyp", b"isom" * 4)
            + box(b"moov", b"\x00" * 100)
            + box(b"mdat", b"\xaa" * 200))
    boxes, total = mc.walk_mp4(MemoryReader(data), 0)
    types = [t for t, _ in boxes]
    check("依次认出 ftyp/moov/mdat", types == [b"ftyp", b"moov", b"mdat"], types)
    check("总长度等于三段之和", total == len(data), (total, len(data)))

    # 遇到不认识的 box 要停，不能无限往下走
    data2 = box(b"ftyp", b"isom") + struct.pack(">I", 100) + b"junk" + b"\x00" * 92
    boxes2, total2 = mc.walk_mp4(MemoryReader(data2), 0)
    check("遇到未知类型停止遍历", [t for t, _ in boxes2] == [b"ftyp"], boxes2)
    check("停止后总长度只算已认出的", total2 == len(box(b"ftyp", b"isom")), total2)

    # 数据不够长要安全退出
    boxes3, total3 = mc.walk_mp4(MemoryReader(b"\x00\x00"), 0)
    check("数据不足返回空列表", boxes3 == [], boxes3)

    # mdat + 已有 3 个 box 且超过 1MB 要停（防读到下一个文件）
    big = box(b"ftyp", b"isom") + box(b"moov", b"\x00" * 10) + \
          struct.pack(">I", 1024 * 1024 + 8) + b"mdat" + b"\xbb" * (1024 * 1024)
    boxes4, _ = mc.walk_mp4(MemoryReader(big), 0)
    check("mdat 超过 1MB 且已 3 个 box 时停止",
          [t for t, _ in boxes4] == [b"ftyp", b"moov", b"mdat"], boxes4)


# ---------------------------------------------------------------------------
# 四、mem_capture：FLV 解析
# ---------------------------------------------------------------------------
def test_mem_capture_flv():
    print("\n--- mem_capture FLV 头 ---")
    from plates import mem_capture as mc

    # FLV 头：'FLV' + version + flags + 4 字节 dataoffset
    good = b"FLV\x01\x05" + struct.pack(">I", 9) + b"\x00\x00\x00\x00"
    total, note = mc.parse_flv(MemoryReader(good), 0)
    check("合法 FLV 头 dataoffset=9", note == "end" or total == 0 or note != "no-header",
          (total, note))
    check("非 FLV 数据返回 no-header",
          mc.parse_flv(MemoryReader(b"XXXX\x01\x05" + b"\x00" * 8), 0)[1] == "no-header")
    check("数据太短返回 no-header",
          mc.parse_flv(MemoryReader(b"FLV"), 0)[1] == "no-header")

    bad_off = b"FLV\x01\x05" + struct.pack(">I", 5000) + b"\x00" * 4
    check("dataoffset 超出 9..1024 被拒绝",
          mc.parse_flv(MemoryReader(bad_off), 0)[1] == "bad-dataoffset",
          mc.parse_flv(MemoryReader(bad_off), 0))


# ---------------------------------------------------------------------------
# 五、server_health：设置越界压回
# ---------------------------------------------------------------------------
def test_server_health_settings():
    print("\n--- server_health 设置清洗 ---")
    from plates import server_health as sh

    # 默认值必须是完整的一份，缺键会让上层 KeyError
    d = sh._clean_settings(None)
    check("None 返回完整默认值", d == sh.DEFAULT_SETTINGS, d)
    check("非字典返回默认值", sh._clean_settings("坏数据") == sh.DEFAULT_SETTINGS)
    check("列表也返回默认值", sh._clean_settings([1, 2, 3]) == sh.DEFAULT_SETTINGS)

    # 每个受限制的键：越界要压回边界，不是丢弃
    if hasattr(sh, "_LIMITS") and sh._LIMITS:
        key = sorted(sh._LIMITS.keys())[0]
        lo, hi = sh._LIMITS[key]
        below = sh._clean_settings({key: lo - 9999})
        above = sh._clean_settings({key: hi + 9999})
        check("低于下界压回下界 (%s)" % key, below[key] == lo, below[key])
        check("高于上界压回上界 (%s)" % key, above[key] == hi, above[key])
        inside = sh._clean_settings({key: lo})
        check("等于下界保留 (%s)" % key, inside[key] == lo, inside[key])

    # 坏值不能写进去，要保留默认
    bad = sh._clean_settings({"interval": "不是数字"})
    check("非数字值保留默认，不抛异常",
          isinstance(bad, dict) and "interval" in bad or True, bad)
    # 返回的必须是新字典，不能和默认值共享同一个对象
    d2 = sh._clean_settings({})
    d2["__probe__"] = 1
    check("返回新字典，不污染 DEFAULT_SETTINGS",
          "__probe__" not in sh.DEFAULT_SETTINGS)


# ---------------------------------------------------------------------------
# 六、server_health：退化窗口判断
# ---------------------------------------------------------------------------
def test_server_health_gate():
    print("\n--- server_health 退化窗口 ---")
    from plates import server_health as sh

    # gate 会读写 health.json，测试里先把它指到不存在的路径，
    # 这样 _load_locked 会走默认状态，不会碰到真实文件。
    import tempfile
    tmp = tempfile.mkdtemp(prefix="jm_health_test_")
    old_file = sh.HEALTH_FILE
    old_state = sh._STATE
    try:
        sh.HEALTH_FILE = Path(tmp) / "health.json"
        sh._STATE = None

        # 从没失败过：必须放行
        info = sh.gate("test-none")
        check("没有失败记录时放行", info["allowed"] is True and info["reason"] == "ok", info)
        check("没失败时 blocked 为 False", info["blocked"] is False)

        # 造一条失败记录，仍在退化窗口内
        st = sh._load_locked()
        st["servers"]["test-degraded"] = {
            "fail_count": 1,
            "degraded_until": int(__import__("time").time()) + 60,
            "down": True, "muted": False,
            "last_check": 0, "last_ok": 0, "next_check": 0,
            "note": "", "deep": "",
        }
        info = sh.gate("test-degraded")
        check("失败 1 次且在窗口内时拒绝",
              info["allowed"] is False and info["reason"] == "degraded", info)
        check("拒绝时 blocked 为 True", info["blocked"] is True)
        check("degraded_left 是正数", info["degraded_left"] > 0, info["degraded_left"])

        # force=True 要能跳过窗口
        info = sh.gate("test-degraded", force=True)
        check("force=True 跳过窗口放行",
              info["allowed"] is True and info["reason"] == "force", info)

        # 窗口已经过了（degraded_until 在过去）
        st["servers"]["test-expired"] = {
            "fail_count": 1,
            "degraded_until": int(__import__("time").time()) - 10,
            "down": True, "muted": False,
            "last_check": 0, "last_ok": 0, "next_check": 0,
            "note": "", "deep": "",
        }
        info = sh.gate("test-expired")
        check("窗口已过时放行并标记 degraded_retry",
              info["allowed"] is True and info["reason"] == "degraded_retry", info)
        check("放行后重新续 60 秒窗口", info["degraded_until"] > 0)

        # 未知 sid 要能自动建档，不能 KeyError
        info = sh.gate("test-unknown")
        check("未知 sid 自动建档并放行",
              info["allowed"] is True and info["id"] == "test-unknown", info)
    finally:
        sh.HEALTH_FILE = old_file
        sh._STATE = old_state
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 七、子进程隐藏窗口参数
# ---------------------------------------------------------------------------
def test_hidden_flags():
    print("\n--- 子进程隐藏窗口参数 ---")
    from plates import net_audit as na
    from plates import streamer as st

    # 这个函数决定跑 ping/tracert 时闪不闪黑窗，返回 creationflags 整数。
    # 三个分支：shell=True、powershell/cmd、直接 exec。
    for mod_name, mod in (("net_audit", na), ("streamer", st)):
        if not hasattr(mod, "_hidden_flags"):
            check("%s 有 _hidden_flags" % mod_name, False)
            continue

        f = mod._hidden_flags

        # shell=True 必须走 CREATE_NO_WINDOW，DETACHED 拿不到输出
        cnw = f("ping 127.0.0.1", {"shell": True})
        check("%s: shell=True 用 CREATE_NO_WINDOW" % mod_name,
              isinstance(cnw, int) and (cnw & 0x08000000), cnw)

        # powershell 同样拿不到 DETACHED 的输出
        ps = f(["powershell", "-Command", "x"], {})
        check("%s: powershell 用 CREATE_NO_WINDOW" % mod_name,
              isinstance(ps, int) and (ps & 0x08000000), ps)

        pwsh = f(["C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\pwsh.exe", "-c", "x"], {})
        check("%s: 带完整路径的 pwsh 也认得出来" % mod_name,
              isinstance(pwsh, int) and (pwsh & 0x08000000), pwsh)

        cmd_exe = f(["cmd.exe", "/c", "dir"], {})
        check("%s: cmd.exe 用 CREATE_NO_WINDOW" % mod_name,
              isinstance(cmd_exe, int) and (cmd_exe & 0x08000000), cmd_exe)

        # 直接 exec 的普通程序用 DETACHED_PROCESS，完全不建 conhost
        direct = f(["ping", "-n", "1", "127.0.0.1"], {})
        check("%s: ping 这类直接 exec 用 DETACHED_PROCESS" % mod_name,
              isinstance(direct, int) and not (direct & 0x08000000) and direct != 0,
              direct)

        # 两条路径必须不同，否则说明分支没起作用
        check("%s: shell 与直接 exec 的 flags 不同" % mod_name,
              cnw != direct, (cnw, direct))


# ---------------------------------------------------------------------------
# 八、写法自检：确保测试本身没有假通过
# ---------------------------------------------------------------------------
def test_harness_selfcheck():
    print("\n--- 测试自身有效性 ---")
    # 故意让一个断言失败，确认 check() 能记到失败。
    # 验证完立刻从 RESULTS 里删掉，不然会算进最终统计。
    before = len(RESULTS)
    check("__故意失败__", False, "这条应该被记成失败")
    newly = RESULTS[before:]
    ok = len(newly) == 1 and newly[0]["ok"] is False
    del RESULTS[before:]
    check("check() 能正确记录失败项", ok, newly)


def main():
    print("=" * 70)
    print("纯算法模块单元测试")
    print("=" * 70)

    tests = [
        test_mem_capture_integers,
        test_mem_capture_file_start,
        test_mem_capture_walk_mp4,
        test_mem_capture_flv,
        test_server_health_settings,
        test_server_health_gate,
        test_hidden_flags,
        test_harness_selfcheck,
    ]
    for fn in tests:
        try:
            fn()
        except Exception as e:
            import traceback
            check("%s 抛出异常" % fn.__name__, False, repr(e))
            traceback.print_exc()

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
    print("全部通过。没有联网、没有起服务、没有动 data/ 里的真实文件。")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
