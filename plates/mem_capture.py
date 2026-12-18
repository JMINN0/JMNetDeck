#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mem_capture.py - 只读扫描微信/Chromium 进程内存与磁盘缓存里的视频数据。

只读约束（代码里没有任何写入目标进程的调用）：
  * OpenProcess(PROCESS_VM_READ|PROCESS_QUERY_INFORMATION)
  * VirtualQueryEx 遍历 + ReadProcessMemory 分块读取
  * 不写目标进程内存、不注入 DLL、不 hook、不挂起/结束进程
  * 不改任何配置、不移动窗口、不抢前台
  * 输出只写脚本上一级的 _memcap 目录

用法：
  python mem_capture.py --list
  python mem_capture.py --scan <pid>
  python mem_capture.py --cache

可选参数：
  --scan 1234,5678      一次扫多个进程
  --max-bytes 2048      单进程最多读多少 MB（默认 2048）
  --timeout 600         单进程最多扫多少秒（默认 600）
  --sigs mp4,ts,flv,m3u8,moof,mdat
  --no-carve            只统计候选，不落盘
  --out DIR             覆盖输出目录
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

TARGET_NAMES = [
    "weixin.exe",
    "wechat.exe",
    "wechatappex.exe",
    "wechatapp.exe",
    "chrome.exe",
    "msedge.exe",
]

CHUNK = 4 * 1024 * 1024          # 4MB 一块
OVERLAP = 4096                   # 块间重叠，防止签名跨块漏掉
READ_SLEEP = 0.005               # 每块之间睡 5ms
DEFAULT_MAX_BYTES = 2 * 1024 ** 3
DEFAULT_TIMEOUT = 600
MAX_CARVE_TOTAL = 2 * 1024 ** 3  # 单次运行最多写 2GB

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400

MEM_COMMIT = 0x1000
PAGE_GUARD = 0x100
READABLE_PROTECT = 0x02 | 0x04 | 0x08 | 0x20 | 0x40 | 0x80

TH32CS_SNAPPROCESS = 0x00000002
CREATE_NO_WINDOW = 0x08000000

TOP_BOXES = {
    b"ftyp", b"moov", b"mdat", b"free", b"moof", b"mfra", b"styp",
    b"sidx", b"ssix", b"wide", b"skip", b"uuid", b"meta", b"pdin",
    b"emsg", b"prft", b"mvex", b"udta", b"iods",
}

MP4_EXT = {"mp4": "mp4", "fmp4_frag": "mp4", "ts": "ts", "flv": "flv",
           "m3u8": "m3u8", "mdat_raw": "mdat"}

TS_RE = re.compile(rb"\x47(?:[\s\S]{187}\x47){19}", re.S)

IMG_JPEG = b"\xff\xd8\xff"
IMG_PNG = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# Win32 结构
# ---------------------------------------------------------------------------

if ctypes.sizeof(ctypes.c_void_p) == 8:
    class MEMORY_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BaseAddress", ctypes.c_void_p),
            ("AllocationBase", ctypes.c_void_p),
            ("AllocationProtect", wt.DWORD),
            ("PartitionId", wt.WORD),
            ("RegionSize", ctypes.c_size_t),
            ("State", wt.DWORD),
            ("Protect", wt.DWORD),
            ("Type", wt.DWORD),
        ]
else:
    class MEMORY_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BaseAddress", ctypes.c_void_p),
            ("AllocationBase", ctypes.c_void_p),
            ("AllocationProtect", wt.DWORD),
            ("RegionSize", ctypes.c_size_t),
            ("State", wt.DWORD),
            ("Protect", wt.DWORD),
            ("Type", wt.DWORD),
        ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


k32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)

k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.CloseHandle.restype = wt.BOOL
k32.CloseHandle.argtypes = [wt.HANDLE]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p,
                                ctypes.POINTER(MEMORY_BASIC_INFORMATION),
                                ctypes.c_size_t]
k32.ReadProcessMemory.restype = wt.BOOL
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
k32.Process32FirstW.restype = wt.BOOL
k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.restype = wt.BOOL
k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.GetCurrentProcess.restype = wt.HANDLE
k32.GetCurrentProcess.argtypes = []

psapi.GetProcessMemoryInfo.restype = wt.BOOL
psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE,
                                       ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
                                       wt.DWORD]


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def now_tag() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def human_mb(n: float) -> str:
    return f"{n:,.1f}"


def self_peak_mb() -> float:
    c = PROCESS_MEMORY_COUNTERS_EX()
    c.cb = ctypes.sizeof(c)
    if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb):
        return c.PeakWorkingSetSize / 1024 / 1024
    return 0.0


def be32(b: bytes) -> int:
    return struct.unpack(">I", b)[0]


def be64(b: bytes) -> int:
    return struct.unpack(">Q", b)[0]


def fmt_addr(a: int) -> str:
    return f"0x{a:X}"


# ---------------------------------------------------------------------------
# 读者抽象：进程内存 / 磁盘文件
# ---------------------------------------------------------------------------

class ProcessReader:
    def __init__(self, handle, pid: int):
        self.handle = handle
        self.pid = pid
        self.failed = 0

    def read(self, addr: int, size: int) -> bytes:
        """只读读取，失败返回空 bytes；不做重试轰炸。"""
        if size <= 0:
            return b""
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = k32.ReadProcessMemory(self.handle, ctypes.c_void_p(addr), buf, size,
                                   ctypes.byref(got))
        if not ok or got.value == 0:
            self.failed += 1
            return b""
        return buf.raw[:got.value]

    def close(self):
        if self.handle:
            k32.CloseHandle(self.handle)
            self.handle = None


class NullReader:
    """目标进程已经退出时用：只写预取到的字节。"""

    def read(self, offset: int, size: int) -> bytes:
        return b""

    def close(self):
        pass


class FileReader:
    def __init__(self, path: Path):
        self.path = path
        self._fh = open(path, "rb", buffering=0)
        self.failed = 0

    def read(self, offset: int, size: int) -> bytes:
        try:
            self._fh.seek(offset)
            return self._fh.read(size) or b""
        except OSError:
            self.failed += 1
            return b""

    def close(self):
        try:
            self._fh.close()
        except OSError:
            pass


class ChainReader:
    """把 Chromium 缓存里连续的 f_XXXXXX 1MB 分块当成一个流读。

    只用于 carve，不参与签名扫描。越界读返回已经读到的部分。
    """

    def __init__(self, paths, start: int):
        self.files = []
        for p in paths:
            try:
                self.files.append((str(p), os.path.getsize(p)))
            except OSError:
                continue
        self.start = start
        self.total = max(0, sum(s for _, s in self.files) - start)
        self._handles = {}
        self.failed = 0

    def read(self, offset: int, size: int) -> bytes:
        pos = self.start + offset
        out = bytearray()
        acc = 0
        for path, fsize in self.files:
            if pos >= acc + fsize:
                acc += fsize
                continue
            inner = pos - acc
            take = min(size - len(out), fsize - inner)
            fh = self._handles.get(path)
            if fh is None:
                try:
                    fh = open(path, "rb", buffering=0)
                except OSError:
                    self.failed += 1
                    break
                self._handles[path] = fh
            try:
                fh.seek(inner)
                data = fh.read(take) or b""
            except OSError:
                self.failed += 1
                break
            out += data
            pos += len(data)
            acc += fsize
            if len(out) >= size or not data:
                break
        return bytes(out)

    def close(self):
        for fh in self._handles.values():
            try:
                fh.close()
            except OSError:
                pass
        self._handles.clear()


CHUNK_NAME_RE = re.compile(r"^f_([0-9a-fA-F]{6})$")
BLOCK_SIZE = 1024 * 1024


def looks_like_file_start(head: bytes) -> bool:
    """判断一段数据的开头是不是一个新文件/新缓存条目的头。"""
    if len(head) < 8:
        return False
    if head.startswith(b"\x89PNG\r\n\x1a\n") or head.startswith(b"\xff\xd8\xff"):
        return True
    if head.startswith((b"GIF8", b"RIFF", b"%PDF", b"PK\x03\x04")):
        return True
    size = be32(head[0:4])
    typ = head[4:8]
    return typ in TOP_BOXES and 8 <= size <= 1024 ** 3


def chain_candidates(path: Path, start: int, declared: int):
    """MP4 声明长度超过当前 f_ 文件时，按编号往后拼连续 1MB 分块。

    Chromium 的大条目会拆成 1MB 一片的 f_ 文件；只有整片 1MB、且开头不是
    新文件头的，才当成同一段的后继，避免把后面的小缓存条目拼进来。
    """
    m = CHUNK_NAME_RE.match(path.name)
    if not m:
        return [path]
    n = int(m.group(1), 16)
    chain = [path]
    try:
        total = path.stat().st_size - start
    except OSError:
        return chain
    while total < declared and len(chain) < 4096:
        nxt = path.with_name(f"f_{n + 1:06x}")
        try:
            sz = nxt.stat().st_size
        except OSError:
            break
        if sz != BLOCK_SIZE:
            break
        try:
            with open(nxt, "rb") as f:
                head = f.read(16)
        except OSError:
            break
        if looks_like_file_start(head):
            break
        chain.append(nxt)
        total += sz
        n += 1
    return chain


# ---------------------------------------------------------------------------
# 候选
# ---------------------------------------------------------------------------

@dataclass
class Candidate:
    kind: str
    offset: int
    length: int
    source: str = "mem"
    pid: int = 0
    path: str = ""
    boxes: int = 0
    detail: str = ""
    carved: str = ""
    declared: int = 0
    complete: bool = False
    validated: bool = False
    validate_method: str = ""
    validate_note: str = ""
    prefetch: bytes = field(default=b"", repr=False, compare=False)

    def to_dict(self):
        d = asdict(self)
        d.pop("prefetch", None)
        d["offset"] = fmt_addr(self.offset)
        return d


# ---------------------------------------------------------------------------
# MP4 / FLV 结构
# ---------------------------------------------------------------------------

def walk_mp4(reader, start: int, max_len: int = 2 * 1024 ** 3):
    """沿 box 链走，返回 (boxes, total_len)。boxes 是 [(type, size), ...]。"""
    boxes = []
    off = 0
    while off < max_len and len(boxes) < 128:
        head = reader.read(start + off, 16)
        if len(head) < 8:
            break
        size = be32(head[0:4])
        typ = head[4:8]
        hdr = 8
        if size == 1:
            if len(head) < 16:
                break
            size = be64(head[8:16])
            hdr = 16
        elif size == 0:
            # box 到文件尾，内存里无法知道尾在哪
            if typ in TOP_BOXES:
                boxes.append((typ, 0))
            break
        if size < hdr or size > 1024 ** 3:
            break
        if typ not in TOP_BOXES:
            break
        boxes.append((typ, size))
        off += size
        if typ == b"mdat" and len(boxes) >= 3:
            # 普通 MP4 一般到这里就结束了；继续读会读到下一个文件
            if off >= 1024 * 1024:
                break
    return boxes, off


def parse_flv(reader, start: int, max_len: int = 1024 ** 3):
    head = reader.read(start, 13)
    if len(head) < 13 or head[0:3] != b"FLV":
        return 0, "no-header"
    data_offset = be32(head[5:9])
    if not (9 <= data_offset <= 1024):
        return 0, "bad-dataoffset"
    off = data_offset + 4  # 跳过 PreviousTagSize0
    tags = 0
    while off < max_len and tags < 200000:
        th = reader.read(start + off, 11)
        if len(th) < 11:
            break
        ttype = th[0]
        dsize = (th[1] << 16) | (th[2] << 8) | th[3]
        if ttype not in (8, 9, 18) or dsize > 32 * 1024 * 1024:
            break
        off += 11 + dsize + 4
        tags += 1
    if tags < 1:
        return 0, "no-tag"
    return off, f"tags={tags}"


# ---------------------------------------------------------------------------
# 扫描器
# ---------------------------------------------------------------------------

class Scanner:
    def __init__(self, reader, source: str, kinds, pid: int = 0,
                 path: str = "", deadline: float | None = None,
                 max_candidates: int = 400):
        self.reader = reader
        self.source = source
        self.kinds = set(kinds)
        self.pid = pid
        self.path = path
        self.deadline = deadline
        self.max_candidates = max_candidates
        self.cands: list[Candidate] = []
        self.seen_ftyp: set[int] = set()
        self.seen_ts: set[int] = set()
        self.seen_flv: set[int] = set()
        self.seen_m3u8: set[int] = set()
        self.seen_frag: set[int] = set()
        self.moof_hits: list[Candidate] = []
        self.mdat_count = 0
        self.bytes_fed = 0
        self.jpeg = 0
        self.png = 0
        self.timeout_hit = False
        self.prefetch_bytes = 0
        self.max_prefetch = 256 * 1024 * 1024

    def _capture(self, cand: Candidate, buf: bytes, base: int):
        """候选命中时顺手把当前块里的字节留下来。

        浏览器会在扫描之后释放媒体缓冲，事后再 ReadProcessMemory 可能读不到；
        能当场拿到的部分先存着，落盘时先写这段。
        """
        rel = cand.offset - base
        if rel < 0 or rel >= len(buf):
            return
        avail = min(cand.length, len(buf) - rel)
        if avail <= 0 or self.prefetch_bytes + avail > self.max_prefetch:
            return
        cand.prefetch = bytes(buf[rel:rel + avail])
        self.prefetch_bytes += avail

    def _extend_prefetch(self, buf: bytes, base: int):
        """候选跨块时，把下一块接在上次的预取后面。"""
        for c in list(self.cands) + list(self.moof_hits):
            if not c.prefetch or len(c.prefetch) >= c.length:
                continue
            need = c.offset + len(c.prefetch)
            if not (base <= need < base + len(buf)):
                continue
            take = min(c.length - len(c.prefetch), base + len(buf) - need)
            if take > 0 and self.prefetch_bytes + take <= self.max_prefetch:
                c.prefetch += buf[need - base:need - base + take]
                self.prefetch_bytes += take

    # -- 入口 ---------------------------------------------------------------
    def feed(self, buf: bytes, base: int, overlap: int = 0):
        if self.deadline and time.time() > self.deadline:
            self.timeout_hit = True
            raise TimeoutError("scan deadline reached")
        self._extend_prefetch(buf, base)
        self.bytes_fed += len(buf)
        if "mp4" in self.kinds:
            self._scan_ftyp(buf, base)
        if "ts" in self.kinds:
            self._scan_ts(buf, base)
        if "flv" in self.kinds:
            self._scan_flv(buf, base)
        if "m3u8" in self.kinds:
            self._scan_m3u8(buf, base)
        if "moof" in self.kinds:
            self._scan_moof(buf, base)
        if "mdat" in self.kinds:
            self._scan_mdat(buf, base)
        # 图片只统计新进来的部分，避免重叠重复计数
        if overlap < len(buf):
            self.jpeg += buf.count(IMG_JPEG, overlap)
            self.png += buf.count(IMG_PNG, overlap)

    # -- MP4 ---------------------------------------------------------------
    def _scan_ftyp(self, buf: bytes, base: int):
        i = buf.find(b"ftyp")
        while i != -1:
            if i >= 4:
                self._try_mp4(base + i - 4, buf, base)
            i = buf.find(b"ftyp", i + 4)

    def _try_mp4(self, start: int, buf: bytes = b"", base: int = 0):
        if start in self.seen_ftyp or len(self.cands) >= self.max_candidates:
            return
        self.seen_ftyp.add(start)
        head = self.reader.read(start, 8)
        if len(head) < 8:
            return
        size = be32(head[0:4])
        if not (8 <= size <= 64 * 1024 * 1024):
            return
        boxes, total = walk_mp4(self.reader, start)
        if len(boxes) < 3:
            return
        if total < 1024:
            return
        types = {b[0] for b in boxes}
        if not ({b"moov", b"moof"} & types):
            return
        if b"mdat" not in types and b"moof" not in types:
            return
        detail = "+".join(b[0].decode("latin-1") for b in boxes[:8])
        cand = Candidate(
            kind="mp4", offset=start, length=total, source=self.source,
            pid=self.pid, path=self.path, boxes=len(boxes), detail=detail)
        self._capture(cand, buf, base)
        self.cands.append(cand)

    # -- TS ----------------------------------------------------------------
    def _scan_ts(self, buf: bytes, base: int):
        if len(self.cands) >= self.max_candidates:
            return
        pos = 0
        while True:
            m = TS_RE.search(buf, pos)
            if not m:
                break
            start = base + m.start()
            # 同一段连续包的子串会反复命中。往前一个 188 字节包如果还是
            # 0x47，说明这一段的上游已经报过，跳过；缓冲区起点处也要查，
            # 因为上一块的尾巴可能不在本块里。
            prev = self.reader.read(start - 188, 1) if start >= 188 else b""
            if prev == b"\x47":
                pos = m.end()
                continue
            added_len = 0
            if start not in self.seen_ts and len(self.cands) < self.max_candidates:
                self.seen_ts.add(start)
                added_len = self._add_ts(start, buf, base)
            pos = m.start() + added_len if added_len else m.end()

    def _add_ts(self, start: int, buf: bytes = b"", base: int = 0):
        packets = 20
        probe = 188 * 64
        limit_packets = (512 * 1024 ** 2) // 188
        while packets < limit_packets:
            chunk = self.reader.read(start + packets * 188, probe)
            if not chunk:
                break
            added = 0
            while (added + 1) * 188 <= len(chunk):
                p = added * 188
                if chunk[p] != 0x47:
                    break
                added += 1
            packets += added
            if added < 64:
                break
            if self.deadline and time.time() > self.deadline:
                self.timeout_hit = True
                break
        self.cands.append(Candidate(
            kind="ts", offset=start, length=packets * 188, source=self.source,
            pid=self.pid, path=self.path, detail=f"packets={packets}"))
        self._capture(self.cands[-1], buf, base)
        return packets * 188

    # -- FLV ---------------------------------------------------------------
    def _scan_flv(self, buf: bytes, base: int):
        i = buf.find(b"FLV\x01")
        while i != -1:
            start = base + i
            if start not in self.seen_flv and len(self.cands) < self.max_candidates:
                self.seen_flv.add(start)
                length, note = parse_flv(self.reader, start)
                if length >= 1024:
                    cand = Candidate(
                        kind="flv", offset=start, length=length,
                        source=self.source, pid=self.pid, path=self.path,
                        detail=note)
                    self._capture(cand, buf, base)
                    self.cands.append(cand)
            i = buf.find(b"FLV\x01", i + 4)

    # -- m3u8 --------------------------------------------------------------
    def _scan_m3u8(self, buf: bytes, base: int):
        i = buf.find(b"#EXTM3U")
        while i != -1:
            start = base + i
            if start not in self.seen_m3u8 and len(self.cands) < self.max_candidates:
                self.seen_m3u8.add(start)
                self._add_m3u8(start, buf, base)
            i = buf.find(b"#EXTM3U", i + 7)

    def _add_m3u8(self, start: int, buf: bytes = b"", base: int = 0):
        raw = self.reader.read(start, 16384)
        if not raw.startswith(b"#EXTM3U"):
            return
        end = raw.find(b"#EXT-X-ENDLIST")
        if end != -1:
            nl = raw.find(b"\n", end)
            length = (nl + 1) if nl != -1 else end + 15
        else:
            length = min(len(raw), 8192)
        self.cands.append(Candidate(
            kind="m3u8", offset=start, length=length, source=self.source,
            pid=self.pid, path=self.path, detail=f"bytes={length}"))
        self._capture(self.cands[-1], buf, base)

    # -- fMP4 fragment ------------------------------------------------------
    def _scan_moof(self, buf: bytes, base: int):
        i = buf.find(b"moof")
        while i != -1:
            if i >= 4:
                self._try_frag(base + i - 4, buf, base)
            i = buf.find(b"moof", i + 4)

    def _try_frag(self, start: int, buf: bytes = b"", base: int = 0):
        if start in self.seen_frag or len(self.moof_hits) >= 80:
            return
        self.seen_frag.add(start)
        head = self.reader.read(start, 8)
        if len(head) < 8:
            return
        size = be32(head[0:4])
        if not (8 <= size <= 64 * 1024 * 1024):
            return
        nxt = self.reader.read(start + size, 8)
        if len(nxt) < 8 or nxt[4:8] != b"mdat":
            return
        msize = be32(nxt[0:4])
        if not (8 <= msize <= 1024 ** 3):
            return
        cand = Candidate(
            kind="fmp4_frag", offset=start, length=size + msize,
            source=self.source, pid=self.pid, path=self.path,
            detail=f"moof+mdat={size}+{msize}")
        self._capture(cand, buf, base)
        self.moof_hits.append(cand)

    # -- mdat ---------------------------------------------------------------
    def _scan_mdat(self, buf: bytes, base: int):
        i = buf.find(b"mdat")
        while i != -1:
            if i >= 4:
                size = be32(buf[i - 4:i])
                if 1024 * 1024 <= size <= 2 * 1024 ** 3:
                    self.mdat_count += 1
            i = buf.find(b"mdat", i + 4)

    # -- 收尾 --------------------------------------------------------------
    def finish(self) -> list[Candidate]:
        # 只在完全没找到 ftyp 型 MP4 时，才把 moof 分片作为候选，避免噪音
        if not any(c.kind == "mp4" for c in self.cands):
            self.cands.extend(self.moof_hits[:40])
        return self.cands


# ---------------------------------------------------------------------------
# 进程枚举
# ---------------------------------------------------------------------------

def enum_processes():
    """返回 [{pid, name, path}]，用 Toolhelp 拿名字，不需要打开进程。"""
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (None, wt.HANDLE(-1).value):
        return []
    out = []
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        if not k32.Process32FirstW(snap, ctypes.byref(pe)):
            return []
        while True:
            out.append({"pid": pe.th32ProcessID, "name": pe.szExeFile,
                        "ppid": pe.th32ParentProcessID})
            if not k32.Process32NextW(snap, ctypes.byref(pe)):
                break
    finally:
        k32.CloseHandle(snap)
    return out


def process_mem_mb(pid: int):
    h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not h:
        h = k32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
    if not h:
        return None
    try:
        c = PROCESS_MEMORY_COUNTERS_EX()
        c.cb = ctypes.sizeof(c)
        if psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
            return c.WorkingSetSize / 1024 / 1024
        return None
    finally:
        k32.CloseHandle(h)


def process_image_path(pid: int) -> str:
    h = k32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(len(buf))
        fn = getattr(k32, "QueryFullProcessImageNameW", None)
        if fn is None:
            return ""
        if fn(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        k32.CloseHandle(h)


def list_targets():
    rows = []
    procs = enum_processes()
    by_name = {}
    for p in procs:
        n = (p["name"] or "").lower()
        if n in TARGET_NAMES:
            by_name.setdefault(n, []).append(p)

    for name in TARGET_NAMES:
        for p in by_name.get(name, []):
            pid = p["pid"]
            h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION,
                                False, pid)
            readable = bool(h)
            if h:
                k32.CloseHandle(h)
            rows.append({
                "pid": pid,
                "name": p["name"],
                "ppid": p["ppid"],
                "mem_mb": process_mem_mb(pid),
                "readable": readable,
                "path": process_image_path(pid),
            })
    # 微信新版可能叫 Weixin.exe，子进程带 AppEx；把名字里带 weixin/wechat 的都列出来
    for p in procs:
        n = (p["name"] or "").lower()
        if ("weixin" in n or "wechat" in n) and n not in TARGET_NAMES:
            pid = p["pid"]
            h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION,
                                False, pid)
            readable = bool(h)
            if h:
                k32.CloseHandle(h)
            rows.append({
                "pid": pid, "name": p["name"], "ppid": p["ppid"],
                "mem_mb": process_mem_mb(pid), "readable": readable,
                "path": process_image_path(pid),
            })
    rows.sort(key=lambda r: (r["name"].lower(), r["pid"]))
    return rows


# ---------------------------------------------------------------------------
# 内存扫描
# ---------------------------------------------------------------------------

def iter_regions(handle):
    addr = 0
    max_addr = 0x7FFFFFFFFFFF
    while addr < max_addr:
        mbi = MEMORY_BASIC_INFORMATION()
        got = k32.VirtualQueryEx(handle, ctypes.c_void_p(addr),
                                 ctypes.byref(mbi), ctypes.sizeof(mbi))
        if not got:
            break
        size = int(mbi.RegionSize or 0)
        if size <= 0:
            break
        yield addr, size, int(mbi.State), int(mbi.Protect)
        addr += size


def scan_process(pid: int, max_bytes: int = DEFAULT_MAX_BYTES,
                 timeout: int = DEFAULT_TIMEOUT, kinds=("mp4", "ts", "flv",
                                                       "m3u8", "moof", "mdat"),
                 progress=None):
    """只读扫描一个进程。返回 (stats, candidates)。"""
    started = time.time()
    deadline = started + timeout
    h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
    if not h:
        err = ctypes.get_last_error()
        return {
            "pid": pid, "ok": False, "error": f"OpenProcess failed err={err}",
            "scanned_mb": 0, "elapsed_s": 0, "candidates": 0,
        }, []
    reader = ProcessReader(h, pid)
    scanner = Scanner(reader, "mem", kinds, pid=pid, deadline=deadline)
    stats = {
        "pid": pid, "ok": True, "error": "", "regions_total": 0,
        "regions_skipped": 0, "read_failures": 0, "scanned_bytes": 0,
        "scanned_mb": 0, "elapsed_s": 0, "candidates": 0,
        "timeout": False, "jpeg": 0, "png": 0, "mdat": 0,
    }
    try:
        for base, size, state, protect in iter_regions(h):
            stats["regions_total"] += 1
            if state != MEM_COMMIT:
                continue
            if protect & PAGE_GUARD or not (protect & READABLE_PROTECT):
                stats["regions_skipped"] += 1
                continue
            if stats["scanned_bytes"] >= max_bytes:
                break
            off = 0
            tail = b""
            while off < size and stats["scanned_bytes"] < max_bytes:
                if time.time() > deadline:
                    stats["timeout"] = True
                    break
                n = min(CHUNK, size - off, max_bytes - stats["scanned_bytes"])
                if n <= 0:
                    break
                data = reader.read(base + off, n)
                if not data:
                    stats["read_failures"] += 1
                    break
                buf = tail + data
                try:
                    scanner.feed(buf, base + off - len(tail), overlap=len(tail))
                except TimeoutError:
                    stats["timeout"] = True
                    break
                stats["scanned_bytes"] += len(data)
                tail = data[-OVERLAP:]
                off += n
                # 小块不按 4MB 的节奏睡，避免几千次 5ms 把扫描拖成几分钟
                time.sleep(READ_SLEEP if n >= 1024 * 1024 else 0.0005)
                if progress and (stats["regions_total"] % 50 == 0):
                    progress(stats)
            if stats["timeout"]:
                break
    finally:
        reader.close()
        k32.CloseHandle(h)

    cands = scanner.finish()
    stats["elapsed_s"] = round(time.time() - started, 2)
    stats["scanned_mb"] = round(stats["scanned_bytes"] / 1024 / 1024, 1)
    stats["candidates"] = len(cands)
    stats["jpeg"] = scanner.jpeg
    stats["png"] = scanner.png
    stats["mdat"] = scanner.mdat_count
    stats["peak_self_mb"] = round(self_peak_mb(), 1)
    return stats, cands


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def find_ffprobe():
    p = shutil.which("ffprobe")
    if p:
        return p
    for c in (r"C:\ffmpeg\bin\ffprobe.exe",
              r"C:\Program Files\ffmpeg\bin\ffprobe.exe"):
        if os.path.exists(c):
            return c
    return None


def ffprobe_check(path: Path, kind: str):
    """返回 (ok, note)。m3u8 不交给 ffprobe，避免它去联网拉分片。"""
    if kind == "m3u8":
        return None, "skip-ffprobe"
    exe = find_ffprobe()
    if not exe:
        return None, "no-ffprobe"
    try:
        p = subprocess.run(
            [exe, "-v", "error", "-show_format", "-print_format", "json",
             str(path)],
            capture_output=True, timeout=25, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"ffprobe-error:{type(e).__name__}"
    if p.returncode != 0:
        tail = (p.stderr or b"")[-160:].decode("utf-8", "replace").strip()
        return False, f"ffprobe-rc={p.returncode} {tail}"
    try:
        info = json.loads(p.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return False, "ffprobe-bad-json"
    fmt = info.get("format") or {}
    fname = fmt.get("format_name", "")
    if not fname:
        return False, "ffprobe-no-format"
    dur = fmt.get("duration", "?")
    return True, f"{fname} dur={dur}"


def structural_check(path: Path, kind: str):
    size = path.stat().st_size
    if kind in ("mp4", "fmp4_frag"):
        reader = FileReader(path)
        try:
            boxes, total = walk_mp4(reader, 0, max_len=size + 16)
        finally:
            reader.close()
        need = 2 if kind == "fmp4_frag" else 3
        if len(boxes) >= need and total <= size + 16:
            return True, f"boxes={len(boxes)} total={total}"
        return False, f"boxes={len(boxes)} total={total} size={size}"
    if kind == "ts":
        with open(path, "rb") as f:
            data = f.read(188 * 2000)
        if len(data) < 188 * 20:
            return False, f"only {len(data)} bytes"
        n = len(data) // 188
        ok = all(data[i * 188] == 0x47 for i in range(n))
        good = sum(1 for i in range(n) if data[i * 188] == 0x47)
        return ok, f"packets={n} sync={good}"
    if kind == "flv":
        reader = FileReader(path)
        try:
            length, note = parse_flv(reader, 0, max_len=size)
        finally:
            reader.close()
        return length > 0, note
    if kind == "m3u8":
        with open(path, "rb") as f:
            data = f.read(20000)
        ok = (data.startswith(b"#EXTM3U") and b"#EXT-X-" in data
              and b"\x00" not in data)
        if ok:
            printable = sum(1 for b in data if 9 <= b <= 13 or 32 <= b <= 126)
            ok = printable / max(1, len(data)) > 0.9
        return ok, data[:16].decode("latin-1", "replace")
    return False, "unknown-kind"


def validate(cand: Candidate, path: Path):
    ok, note = ffprobe_check(path, cand.kind)
    if ok is None:
        ok, note2 = structural_check(path, cand.kind)
        cand.validated = bool(ok)
        cand.validate_method = "structure"
        cand.validate_note = note2
        return
    cand.validated = bool(ok)
    cand.validate_method = "ffprobe"
    cand.validate_note = note


# ---------------------------------------------------------------------------
# Carve
# ---------------------------------------------------------------------------

def carve(cand: Candidate, reader, outdir: Path, tag: str,
          budget: dict) -> bool:
    ext = MP4_EXT.get(cand.kind, "bin")
    if cand.source == "cache":
        base = Path(cand.path).name[:40].replace(" ", "_") or "cache"
        name = f"cache_{base}_{cand.kind}_{fmt_addr(cand.offset)}.{ext}"
    else:
        name = f"mem_p{cand.pid}_{fmt_addr(cand.offset)}_{cand.kind}_{tag}.{ext}"
    dest = outdir / name
    if dest.exists():
        dest = outdir / (dest.stem + "_1" + dest.suffix)
    length = int(cand.length)
    if length <= 0:
        return False
    cand.declared = length
    if budget["written"] + length > budget["limit"]:
        cand.validate_note = "skipped: carve budget"
        return False
    if budget["count"] >= budget["max_files"]:
        cand.validate_note = "skipped: file count"
        return False

    written = 0
    with open(dest, "wb") as f:
        off = 0
        if cand.prefetch:
            head = cand.prefetch[:length]
            f.write(head)
            written = len(head)
            off = written
        while off < length:
            n = min(CHUNK, length - off)
            data = reader.read(cand.offset + off, n)
            if not data:
                break
            f.write(data)
            written += len(data)
            off += len(data)
            if cand.source == "mem":
                time.sleep(READ_SLEEP)
            if cand.source == "mem" and time.time() > budget.get("deadline", 1e18):
                break
    if written < 1024:
        try:
            dest.unlink()
        except OSError:
            pass
        return False
    budget["written"] += written
    budget["count"] += 1
    cand.carved = str(dest)
    cand.length = written
    cand.complete = cand.declared > 0 and written >= cand.declared
    if written < cand.declared:
        cand.detail = (cand.detail + f" partial={written}/{cand.declared}").strip()
    return True


# ---------------------------------------------------------------------------
# 磁盘缓存扫描
# ---------------------------------------------------------------------------

def cache_roots():
    up = Path(os.environ.get("USERPROFILE", r"C:\Users\Default"))
    appdata = Path(os.environ.get("APPDATA", up / "AppData" / "Roaming"))
    local = Path(os.environ.get("LOCALAPPDATA", up / "AppData" / "Local"))
    roots = [
        appdata / "Tencent",
        appdata / "Tencent" / "xwechat",
        up / "Documents" / "WeChat Files",
        appdata / "Tencent" / "Weixin",
        local / "Tencent",
    ]
    # 第五步的备用路径
    roots += [Path(os.environ.get("TEMP", local / "Temp")), local / "Temp"]
    seen = set()
    out = []
    for r in roots:
        try:
            key = str(r.resolve()).lower()
        except OSError:
            continue
        if key in seen:
            continue
        # 父目录已经列过就不重复扫（Tencent 下面包含 xwechat）
        if any(key.startswith(str(Path(p).resolve()).lower() + os.sep) for p in out):
            continue
        seen.add(key)
        if r.is_dir():
            out.append(r)
    return out


def iter_files(root: Path, skip_dirs: set[str]):
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name.lower() in skip_dirs:
                                continue
                            stack.append(Path(e.path))
                        elif e.is_file(follow_symlinks=False):
                            yield Path(e.path)
                    except OSError:
                        continue
        except OSError:
            continue


def scan_cache(outdir: Path, kinds, max_file=512 * 1024 ** 2,
               max_files=0, deadline=None, carve_budget=None,
               do_carve=True, roots_override=None):
    roots = ([Path(x) for x in roots_override if Path(x).is_dir()]
             if roots_override else cache_roots())
    stats = {
        "roots": [str(r) for r in roots],
        "files_seen": 0, "files_scanned": 0, "files_skipped_size": 0,
        "files_skipped_read": 0, "bytes_scanned": 0, "elapsed_s": 0,
        "candidates": 0, "carved": 0, "validated": 0,
        "validated_complete": 0,
        "per_root": {}, "largest_mb": 0.0,
    }
    started = time.time()
    all_cands: list[Candidate] = []
    budget = carve_budget or {"written": 0, "limit": MAX_CARVE_TOTAL,
                              "count": 0, "max_files": 200, "deadline": deadline}
    dedupe = set()
    skip_dirs = {"_memcap", "$recycle.bin", "system volume information"}

    for root in roots:
        if deadline and time.time() > deadline:
            break
        rstat = {"files": 0, "bytes": 0, "candidates": 0}
        for path in iter_files(root, skip_dirs):
            stats["files_seen"] += 1
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size <= 0:
                continue
            if size > max_file:
                stats["files_skipped_size"] += 1
                continue
            if max_files and stats["files_scanned"] >= max_files:
                break
            if deadline and time.time() > deadline:
                break
            try:
                reader = FileReader(path)
            except OSError:
                stats["files_skipped_read"] += 1
                continue
            scanner = Scanner(reader, "cache", kinds,
                              path=str(path), deadline=deadline)
            try:
                off = 0
                tail = b""
                ok_read = False
                while off < size:
                    n = min(CHUNK, size - off)
                    data = reader.read(off, n)
                    if not data:
                        break
                    ok_read = True
                    buf = tail + data
                    try:
                        scanner.feed(buf, off - len(tail), overlap=len(tail))
                    except TimeoutError:
                        break
                    stats["bytes_scanned"] += len(data)
                    rstat["bytes"] += len(data)
                    tail = data[-OVERLAP:]
                    off += n
            finally:
                reader.close()
            if not ok_read:
                stats["files_skipped_read"] += 1
                continue
            stats["files_scanned"] += 1
            rstat["files"] += 1
            cands = scanner.finish()
            for c in cands:
                try:
                    rd = FileReader(path)
                except OSError:
                    continue
                cr = None
                try:
                    head = rd.read(c.offset, 65536)
                    key = (c.kind, c.length,
                           hashlib.sha1(head).hexdigest() if head else "")
                    if key in dedupe:
                        continue
                    dedupe.add(key)
                    all_cands.append(c)
                    rstat["candidates"] += 1
                    reader_for_carve = rd
                    if (c.kind in ("mp4", "fmp4_frag")
                            and c.offset + c.length > size):
                        chain = chain_candidates(path, c.offset, c.length)
                        if len(chain) > 1:
                            cr = ChainReader(chain, c.offset)
                            reader_for_carve = cr
                            c.detail = (c.detail +
                                        f" chain={len(chain)}").strip()
                    if do_carve and carve(c, reader_for_carve, outdir, "cache",
                                          budget):
                        stats["carved"] += 1
                        validate(c, Path(c.carved))
                        if c.validated:
                            stats["validated"] += 1
                        if c.validated and c.complete:
                            stats["validated_complete"] += 1
                    c.prefetch = b""
                finally:
                    rd.close()
                    if cr:
                        cr.close()
        stats["per_root"][str(root)] = rstat

    stats["elapsed_s"] = round(time.time() - started, 2)
    stats["candidates"] = len(all_cands)
    stats["scanned_mb"] = round(stats["bytes_scanned"] / 1024 / 1024, 1)
    stats["peak_self_mb"] = round(self_peak_mb(), 1)
    if all_cands:
        stats["largest_mb"] = round(max(c.length for c in all_cands) / 1024 / 1024, 2)
    return stats, all_cands


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def ensure_outdir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def print_targets(rows):
    if not rows:
        print("[list] 没有找到目标进程（Weixin/WeChat/WeChatAppEx/Chrome/Edge）。")
        return
    print(f"{'PID':>7}  {'进程':<20} {'内存MB':>9}  {'可读':<4} 路径")
    for r in rows:
        mb = f"{r['mem_mb']:.1f}" if r["mem_mb"] is not None else "-"
        print(f"{r['pid']:>7}  {r['name']:<20} {mb:>9}  "
              f"{'yes' if r['readable'] else 'no':<4} {r['path']}")


def print_scan(stats, cands):
    print(f"[scan] pid={stats['pid']} ok={stats['ok']} "
          f"scanned={stats['scanned_mb']}MB elapsed={stats['elapsed_s']}s "
          f"regions={stats.get('regions_total', 0)} "
          f"skipped={stats.get('regions_skipped', 0)} "
          f"read_fail={stats.get('read_failures', 0)} "
          f"timeout={stats.get('timeout', False)}")
    if stats.get("error"):
        print(f"[scan] error: {stats['error']}")
    print(f"[scan] candidates={len(cands)} carved={stats.get('carved', 0)} "
          f"validated={stats.get('validated', 0)} "
          f"complete={stats.get('validated_complete', 0)} "
          f"jpeg={stats.get('jpeg', 0)} "
          f"png={stats.get('png', 0)} mdat_hits={stats.get('mdat', 0)}")
    for c in cands:
        print(f"  - {c.kind:<10} {fmt_addr(c.offset):>14} "
              f"{c.length/1024/1024:8.2f}MB boxes={c.boxes:<3} {c.detail}")
        if c.carved:
            print(f"      carved={c.carved} valid={c.validated} "
                  f"complete={c.complete} "
                  f"({c.validate_method}: {c.validate_note})")


def write_report(outdir: Path, payload: dict) -> Path:
    p = outdir / f"report_{now_tag()}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                 encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def parse_kinds(s: str):
    out = [x.strip().lower() for x in s.split(",") if x.strip()]
    ok = {"mp4", "ts", "flv", "m3u8", "moof", "mdat"}
    bad = [x for x in out if x not in ok]
    if bad:
        raise argparse.ArgumentTypeError(f"unknown sig: {bad}")
    return out


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    ap = argparse.ArgumentParser(
        description="只读扫描微信/Chromium 进程内存与磁盘缓存中的视频数据")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true", help="列出目标进程")
    g.add_argument("--scan", metavar="PID", help="扫描进程，支持 1234,5678")
    g.add_argument("--cache", action="store_true", help="扫描磁盘缓存")
    ap.add_argument("--max-bytes", type=int, default=2048,
                    help="单进程最多读多少 MB，默认 2048")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                    help="单次扫描最多多少秒，默认 600")
    ap.add_argument("--sigs", type=parse_kinds,
                    default=["mp4", "ts", "flv", "m3u8", "moof", "mdat"])
    ap.add_argument("--no-carve", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--roots", default="",
                    help="--cache 时只扫这些目录，分号分隔")
    ap.add_argument("--max-files", type=int, default=0,
                    help="--cache 时最多扫多少个文件，0 为不限")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    args = ap.parse_args(argv)

    script_dir = Path(__file__).resolve().parent
    outdir = Path(args.out) if args.out else (script_dir.parent / "_memcap")
    ensure_outdir(outdir)
    tag = now_tag()

    if args.list:
        rows = list_targets()
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            print_targets(rows)
        # 固定文件名，反复 --list 不会堆一堆报告
        p = outdir / "targets_last.json"
        p.write_text(json.dumps(
            {"tool": "mem_capture", "action": "list",
             "time": datetime.now().isoformat(), "targets": rows},
            ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    if args.scan:
        pids = []
        for part in args.scan.split(","):
            part = part.strip()
            if part:
                pids.append(int(part))
        all_stats = []
        all_cands = []
        for pid in pids:
            stats, cands = scan_process(
                pid, max_bytes=args.max_bytes * 1024 * 1024,
                timeout=args.timeout, kinds=args.sigs)
            if not args.no_carve and stats.get("ok"):
                budget = {"written": 0, "limit": MAX_CARVE_TOTAL,
                          "count": 0, "max_files": 200,
                          "deadline": time.time() + args.timeout}
                h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION,
                                    False, pid)
                rd = ProcessReader(h, pid) if h else NullReader()
                try:
                    for c in cands:
                        if carve(c, rd, outdir, tag, budget):
                            validate(c, Path(c.carved))
                        c.prefetch = b""
                finally:
                    rd.close()
                    if h:
                        k32.CloseHandle(h)
                stats["carved"] = sum(1 for c in cands if c.carved)
                stats["validated"] = sum(1 for c in cands if c.validated)
                stats["validated_complete"] = sum(
                    1 for c in cands if c.validated and c.complete)
                if cands:
                    stats["largest_mb"] = round(
                        max(c.length for c in cands) / 1024 / 1024, 2)
            stats["peak_self_mb"] = round(self_peak_mb(), 1)
            stats["candidate_detail"] = [c.to_dict() for c in cands]
            all_stats.append(stats)
            all_cands.extend(cands)
            if not args.json:
                print_scan(stats, cands)
        payload = {"tool": "mem_capture", "action": "scan",
                   "time": datetime.now().isoformat(), "tag": tag,
                   "scans": all_stats, "outdir": str(outdir)}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            rp = write_report(outdir, payload)
            print(f"[scan] report: {rp}")
        return 0

    if args.cache:
        deadline = time.time() + args.timeout
        roots_override = [x.strip() for x in args.roots.split(";") if x.strip()]
        stats, cands = scan_cache(outdir, args.sigs, deadline=deadline,
                                  do_carve=not args.no_carve,
                                  max_files=args.max_files,
                                  roots_override=roots_override)
        payload = {"tool": "mem_capture", "action": "cache",
                   "time": datetime.now().isoformat(), "tag": tag,
                   "cache": stats,
                   "candidates": [c.to_dict() for c in cands],
                   "outdir": str(outdir)}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"[cache] roots={len(stats['roots'])} "
                  f"files={stats['files_scanned']}/{stats['files_seen']} "
                  f"scanned={stats['scanned_mb']}MB "
                  f"elapsed={stats['elapsed_s']}s "
                  f"candidates={stats['candidates']} "
                  f"carved={stats['carved']} validated={stats['validated']} "
                  f"complete={stats.get('validated_complete', 0)} "
                  f"largest={stats['largest_mb']}MB")
            for c in cands[:60]:
                print(f"  - {c.kind:<10} {c.length/1024/1024:8.2f}MB "
                      f"{c.path} @{fmt_addr(c.offset)}")
                if c.carved:
                    print(f"      carved={c.carved} valid={c.validated} "
                          f"complete={c.complete} "
                          f"({c.validate_method}: {c.validate_note})")
            for root, s in stats["per_root"].items():
                print(f"    {root}: files={s['files']} "
                      f"mb={s['bytes']/1024/1024:.1f} cand={s['candidates']}")
            rp = write_report(outdir, payload)
            print(f"[cache] report: {rp}")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
