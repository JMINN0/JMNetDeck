"""自更新：版本查询、暂存、静态文件热更新。

设计取舍（2026-11-03 第一版）：
- 只在本机可用，局域网请求一律拒绝。
- 分两步：先把新文件暂存到 `.update-staging/<版本>/`，再由用户点应用。
- 第一版只热替换 `static/` 下的网页资源，不碰 Python。Python 的改动只暂存，
  等下一次重启由启动流程应用，避免在多任务运行时覆盖正在被读取的模块。
- 每一步都先写临时文件再用 os.replace 原子替换，失败就整批回滚。
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import stat
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

logger = logging.getLogger(__name__)

router = APIRouter()

HOME = Path(__file__).resolve().parent.parent
STATE_FILE = HOME / ".update-state.json"
STAGING_ROOT = HOME / ".update-staging"
BACKUP_ROOT = HOME / ".update-backup"
VERSION_FILE = HOME / "version.json"
SOURCE_FILE = HOME / "update_source.json"

# 每个进程启动时生成一次，用来区分「同一份代码又启动了一遍」和「真的更新了」
BOOT_ID = uuid.uuid4().hex[:12]
STARTED_AT = int(time.time() * 1000)

# 允许热替换的目录：只有网页资源
HOT_DIRS = ("static/",)
# 只暂存、不热替换的：Python 代码。下次重启才应用。
COLD_DIRS = ("plates/",)
# 【20261130 新增】除 plates/ 外还要分发的顶层 Python 包。
# 加了这个表以后，新建顶层包只要在这里写一行，不用改下面扫描逻辑。
#
# 为什么必须有这张表：下面 COLD_DIRS 的扫描规则写死了「plates 下只收 .py」，
# 如果把新包建在项目根（比如 jmcore/），不登记就完全不会被分发。
# 结果是他本机改好了，用户机更新后 import 失败，整个后端起不来。
# 这是本项目唯一能「一次搞掉整个服务」的地方。
EXTRA_PACKAGES = (
    # "jmcore",      # 以后抽公共层时打开这一行
)

# 【20261130 新增】shell 下需要跟着更新走的东西。
#
# 为什么单独一张表：shell/ 里绝大多数是编译产物和备份，不能整目录发。
# 但这两样必须有，否则用户永远收不到：
#   shell/pawnio/  —— 温度驱动安装包（3.4MB），没有它用户点「安装驱动」没反应
#   shell/modules/ —— PawnIO 模块文件（AMDFamily17.bin / IntelMSR.bin），
#                     没有它驱动装了也读不到温度，会报 no_module
#
# 这个坑很隐蔽：本机测试时这两样本来就在，测不出来；
# 用户走一次自更新就永久缺这两块，而且报错信息看起来像「驱动没装好」。
SHELL_EXTRA_DIRS = (
    "shell/pawnio/",
    "shell/modules/",
)
# 只收这些后缀，防止把日志/临时文件带进去
SHELL_EXTRA_SUFFIXES = (".exe", ".bin", ".json", ".txt", ".md")

COLD_FILES = (
    "launcher.py", "tray_app.py", "stop_server.py", "boot_check.py", "version.json",
    "jm_update_restart.py", "jm_hidewin.py", "jm_sysmon.py",
    "jm_app_settings.py", "jm_strip_control.py", "jm_apply_pending.py",
)

# 永远不碰的东西
SKIP_SUFFIXES = (".apk", ".pyc", ".log")
SKIP_PARTS = ("__pycache__",)
SKIP_MARKERS = (".bak-", ".sha256.txt", ".part", ".tmp")
# 【20261130 修复】目录级排除。
# 原来的 SKIP_MARKERS 只认 ".bak-"，但备份目录常写成 "_bak-xxx" 或 "_archive"，
# 前面是下划线不是点，就漏过去了。结果我建的 static/_bak-cdn-20261130/
# 被当成正常资源塞进更新包，用户要多下载 0.6MB 的旧页面。
# 这里按「路径里有没有这些目录名片段」判断，前缀和后缀都能盖住。
SKIP_DIR_MARKERS = ("_bak-", "_backup-", "_archive", "_old", ".bak-")


def _is_skipped(rel: str) -> bool:
    low = rel.lower()
    if any(p in low for p in SKIP_PARTS):
        return True
    if any(p in low for p in SKIP_MARKERS):
        return True
    if any(low.endswith(s) for s in SKIP_SUFFIXES):
        return True
    # 目录级排除：检查路径里每一段有没有备份标记
    for part in low.split("/")[:-1]:
        if any(m in part for m in SKIP_DIR_MARKERS):
            return True
    return False


def _iter_source_files(source: Path):
    """列出源目录里要更新的文件，返回 [(相对路径, 分类)]。"""
    out = []
    for dirname in HOT_DIRS:
        base = source / dirname
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(source).as_posix()
            if _is_skipped(rel):
                continue
            out.append((rel, "hot"))
    for dirname in COLD_DIRS:
        base = source / dirname
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(source).as_posix()
            if _is_skipped(rel):
                continue
            # plates 下只收 .py，另外 plates/assets 里的资源全收
            if rel.endswith(".py") or rel.startswith("plates/assets/"):
                out.append((rel, "cold"))
    # 【20261130 新增】额外登记过的顶层包，整个目录的 .py 全部收。
    # 这里不加「只收 .py」以外的过滤，因为新包可能带数据文件。
    for dirname in EXTRA_PACKAGES:
        base = source / dirname
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(source).as_posix()
            if _is_skipped(rel):
                continue
            out.append((rel, "cold"))
    # 【20261130 新增】shell 下按白名单分发这两块。
    # 不加这个，用户走自更新永远拿不到温度驱动安装包和模块文件，
    # 而且报错会看起来像「驱动没装好」，很难查。
    for dirname in SHELL_EXTRA_DIRS:
        base = source / dirname
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if not path.suffix.lower() in SHELL_EXTRA_SUFFIXES:
                continue
            rel = path.relative_to(source).as_posix()
            if _is_skipped(rel):
                continue
            out.append((rel, "cold"))
    for name in COLD_FILES:
        path = source / name
        if path.is_file():
            out.append((name, "cold"))
    return sorted(set(out))


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_version() -> dict:
    try:
        with open(VERSION_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    return {
        "build": str(data.get("build") or "unknown"),
        "created": data.get("created"),
        "boot_id": BOOT_ID,
        "started_at": STARTED_AT,
        "home": str(HOME),
    }


def read_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def write_state(state: dict) -> None:
    # 用唯一临时文件，避免两个写者（HTTP 接口 / 启动时应用）互相截断同一个 .tmp
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix=".update-state-", suffix=".tmp", dir=str(HOME))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _local_only(request: Request):
    """只允许本机调用。

    【20261130 安全加固】原来只查 request.client.host。
    这挡不住 DNS rebinding：攻击者把 evil.com 重绑定到 127.0.0.1 后，
    request.client.host 确实是 127.0.0.1，但请求其实来自被控网页。

    现在多加一条 Host 检查。launcher 的中间件也会查，但这里再查一次，
    因为这些接口能触发提权安装，多一道不亏。
    """
    try:
        from plates import transfer
        ip = request.client.host if request.client else ""
        if not transfer.is_localhost(ip) or transfer.is_blacklisted(ip):
            return JSONResponse({"ok": False, "msg": "只有本机能更新"},
                                status_code=403)
        # Host 必须是我们自己的地址
        #
        # 【20261207 安全修复】原来这两处都是 fail-open：
        #     239: if host:                      ← 空 Host 时跳过检查
        #     246: except Exception: pass         ← 导入失败时静默放行
        #
        # 空 Host 单独看不足以绕过（HTTP/1.1 客户端和浏览器都会带 Host，
        # 而且后面还有 _auth_ok），但这和上面注释里"多一道不亏"的意思正好相反，
        # 出问题时反而少了一道。改成 fail-closed。
        host = request.headers.get("host", "")
        try:
            from launcher import _host_is_ours
        except Exception:
            return JSONResponse({"ok": False, "msg": "鉴权模块不可用"},
                                status_code=503)
        if not host or not _host_is_ours(host):
            return JSONResponse(
                {"ok": False, "msg": "请求地址不是本机地址",
                 "code": "bad_host"}, status_code=403)
        return None
    except Exception:
        pass
    return JSONResponse({"ok": False, "msg": "只有本机能更新"}, status_code=403)


@router.get("/version")
async def get_version(request: Request):
    info = read_version()
    state = read_state()
    staged = []
    if state.get("state") == "staged":
        staged = [f["path"] for f in state.get("files", []) if f.get("kind") == "cold"]
    # 局域网只给版本号，本机才给路径和暂存清单
    local = _local_only(request) is None
    if not local:
        return {"build": info["build"], "boot_id": info["boot_id"], "started_at": info["started_at"]}
    info["staged_cold"] = staged
    info["update_state"] = str(state.get("state") or "")
    info["update_error"] = str(state.get("error") or "")
    return info


@router.post("/update/stage")
async def stage_update(request: Request):
    denied = _local_only(request)
    if denied:
        return denied

    try:
        body = await request.json()
    except Exception:
        body = {}

    source_raw = str(body.get("source") or "").strip()
    if not source_raw:
        return JSONResponse({"ok": False, "msg": "缺少 source"}, status_code=400)

    source = Path(source_raw)
    if not source.is_absolute() or not source.is_dir():
        return JSONResponse({"ok": False, "msg": "source 必须是存在的绝对路径目录"}, status_code=400)
    try:
        if source.resolve() == HOME:
            return JSONResponse({"ok": False, "msg": "source 不能是当前目录"}, status_code=400)
    except Exception:
        pass

    files = _iter_source_files(source)
    if not files:
        return JSONResponse({"ok": False, "msg": "源目录里没有可更新的文件"}, status_code=400)

    build = time.strftime("%Y%m%d_%H%M%S")
    stage_dir = STAGING_ROOT / build
    try:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        stage_dir.mkdir(parents=True, exist_ok=True)
        entries = []
        total = 0
        for rel, kind in files:
            src = source / rel
            dst = stage_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            size = dst.stat().st_size
            total += size
            entries.append({"path": rel, "kind": kind, "size": size, "sha256": _sha256(dst)})
    except Exception as exc:
        logger.exception("[自更新] 暂存失败")
        return JSONResponse({"ok": False, "msg": f"暂存失败：{exc}"}, status_code=500)

    write_state({
        "state": "staged",
        "build": build,
        "stage_dir": str(stage_dir),
        "staged_at": int(time.time() * 1000),
        "files": entries,
        "total_bytes": total,
    })
    logger.info("[自更新] 已暂存 %s，%d 个文件，%d 字节", build, len(entries), total)
    return {
        "ok": True,
        "build": build,
        "file_count": len(entries),
        "hot_count": sum(1 for e in entries if e["kind"] == "hot"),
        "cold_count": sum(1 for e in entries if e["kind"] == "cold"),
        "total_bytes": total,
    }


# ---------------------------------------------------------------------------
# 更新源（GitHub Release）与 zip 上传
# ---------------------------------------------------------------------------

MAX_UPLOAD_BYTES = 80 * 1024 * 1024
MAX_UNZIPPED_BYTES = 500 * 1024 * 1024
GITHUB_TIMEOUT = 8
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
# 【20261219】默认绑定的公开更新仓库。update_source.json 不进公开导出，
# 新装的副本没有这个文件时也照样能查到 GitHub Release 更新；本地配置了别的仓库时以配置为准。
DEFAULT_GITHUB_REPO = "JMINN0/JMNetDeck"
COLD_FILES_LOWER = {name.lower() for name in COLD_FILES}
WIN_RESERVED = (
    {"con", "prn", "aux", "nul"}
    | {"com%d" % i for i in range(1, 10)}
    | {"lpt%d" % i for i in range(1, 10)}
)


class GithubError(Exception):
    """给前端看的中文错误。"""


def _read_source_cfg() -> dict:
    cfg = {"github_repo": DEFAULT_GITHUB_REPO, "github_token": ""}
    try:
        with open(SOURCE_FILE, encoding="utf-8-sig") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            repo = str(raw.get("github_repo") or "").strip()
            if repo:
                cfg["github_repo"] = repo
            cfg["github_token"] = str(raw.get("github_token") or "").strip()
    except Exception:
        pass
    return cfg


def _write_source_cfg(cfg: dict) -> None:
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix=".update-source-", suffix=".tmp", dir=str(HOME))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SOURCE_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _normalize_repo(raw) -> str:
    repo = str(raw or "").strip()
    repo = re.sub(r"^https?://(www\.)?github\.com/", "", repo, flags=re.I)
    repo = repo.strip().strip("/")
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    return repo


@router.get("/update/config")
async def get_update_config(request: Request):
    denied = _local_only(request)
    if denied:
        return denied
    cfg = _read_source_cfg()
    return {"ok": True, "github_repo": cfg["github_repo"], "token_set": bool(cfg["github_token"])}


@router.post("/update/config")
async def set_update_config(request: Request):
    denied = _local_only(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    repo = _normalize_repo(body.get("github_repo"))
    repo_was_empty = not repo
    if repo and not REPO_RE.match(repo):
        return JSONResponse(
            {"ok": False, "msg": "仓库格式要写成 owner/repo，例如 anomalyco/opencode"},
            status_code=400,
        )
    if repo_was_empty:
        # 【20261219】清空填写时恢复默认公开仓库，避免新装的副本失去更新检查。
        repo = DEFAULT_GITHUB_REPO
    token = body.get("github_token")
    if token is None:
        token = _read_source_cfg()["github_token"]
    token = str(token or "").strip()
    if len(token) > 300:
        return JSONResponse({"ok": False, "msg": "github_token 太长"}, status_code=400)
    cfg = {"github_repo": repo, "github_token": token}
    try:
        _write_source_cfg(cfg)
    except Exception as exc:
        logger.exception("[自更新] 写更新源配置失败")
        return JSONResponse({"ok": False, "msg": "保存更新源失败：%s" % exc}, status_code=500)
    return {
        "ok": True,
        "github_repo": repo,
        "token_set": bool(token),
        "msg": ("已恢复默认更新仓库 %s" % DEFAULT_GITHUB_REPO) if repo_was_empty else "已保存更新仓库",
    }


def _github_latest(repo: str, token: str) -> dict:
    import requests

    url = "https://api.github.com/repos/%s/releases/latest" % repo
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "JM-Toolbox-Updater",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        resp = requests.get(url, headers=headers, timeout=GITHUB_TIMEOUT)
    except requests.exceptions.Timeout:
        raise GithubError("请求 GitHub 超时（8 秒），检查网络或代理")
    except requests.exceptions.SSLError:
        raise GithubError("和 GitHub 的 TLS 连接失败，检查系统时间、代理或证书")
    except requests.exceptions.ConnectionError:
        raise GithubError("连不上 GitHub，检查网络、DNS 或代理")
    except requests.exceptions.RequestException as exc:
        raise GithubError("请求 GitHub 失败：%s" % exc)

    if resp.status_code == 404:
        raise GithubError("仓库 %s 不存在，或者还没有发布 Release" % repo)
    if resp.status_code == 401:
        raise GithubError("github_token 无效或已过期")
    if resp.status_code == 403:
        if resp.headers.get("X-RateLimit-Remaining") == "0":
            raise GithubError("GitHub 接口限流（403），等一会儿再试，或者配置 github_token")
        raise GithubError("GitHub 拒绝请求（403），可能是限流，或者 token 没有访问权限")
    if resp.status_code != 200:
        raise GithubError("GitHub 返回 HTTP %s" % resp.status_code)

    try:
        data = resp.json()
    except Exception:
        raise GithubError("GitHub 返回的内容不是合法 JSON")
    if not isinstance(data, dict):
        raise GithubError("GitHub 返回的 JSON 结构不对")
    return data


@router.get("/update/check")
async def check_update(request: Request):
    denied = _local_only(request)
    if denied:
        return denied

    cfg = _read_source_cfg()
    repo = cfg["github_repo"]
    version = read_version()
    current = {"build": version["build"], "created": version.get("created")}
    if not repo:
        return {
            "ok": True,
            "configured": False,
            "repo": "",
            "msg": "还没配置更新仓库",
            "current": current,
        }
    if not REPO_RE.match(repo):
        return {
            "ok": True,
            "configured": False,
            "repo": repo,
            "msg": "更新仓库格式不对，应该是 owner/repo",
            "current": current,
        }

    try:
        data = await asyncio.to_thread(_github_latest, repo, cfg["github_token"])
    except GithubError as exc:
        return {
            "ok": False,
            "configured": True,
            "repo": repo,
            "msg": str(exc),
            "current": current,
        }
    except Exception as exc:
        logger.exception("[自更新] 检查 GitHub 更新失败")
        return {
            "ok": False,
            "configured": True,
            "repo": repo,
            "msg": "检查更新失败：%s" % exc,
            "current": current,
        }

    tag = str(data.get("tag_name") or "").strip()
    latest_ver = tag[1:] if tag[:1] in ("v", "V") else tag
    zip_asset = {}
    for asset in data.get("assets") or []:
        if isinstance(asset, dict) and str(asset.get("name") or "").lower().endswith(".zip"):
            zip_asset = asset
            break
    body = str(data.get("body") or "")
    if len(body) > 6000:
        body = body[:6000] + "\n…"
    latest = {
        "tag": tag,
        "version": latest_ver,
        "name": str(data.get("name") or ""),
        "published_at": data.get("published_at"),
        "body": body,
        "html_url": str(data.get("html_url") or ""),
        "zip_url": str(zip_asset.get("browser_download_url") or ""),
        "zip_name": str(zip_asset.get("name") or ""),
        "zip_size": zip_asset.get("size"),
    }
    has_update = bool(latest_ver) and latest_ver.lower() != str(current["build"]).lower()
    return {
        "ok": True,
        "configured": True,
        "repo": repo,
        "latest": latest,
        "current": current,
        "has_update": has_update,
        "msg": "发现新版本 %s" % tag if has_update else "已经是最新版本",
    }


def _zip_rel_name(name: str) -> str:
    """把 zip 里的条目名规整成安全的相对路径；不安全就抛 ValueError。"""
    norm = str(name or "").replace("\\", "/")
    if not norm:
        return ""
    if "\x00" in norm:
        raise ValueError("压缩包里有非法文件名")
    if norm.startswith("/") or norm.startswith("//") or re.match(r"^[A-Za-z]:", norm):
        raise ValueError("压缩包里有绝对路径：%s" % name)
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("压缩包里有路径穿越：%s" % name)
    for part in parts:
        if ":" in part:
            raise ValueError("压缩包里有非法路径：%s" % name)
        if part != part.rstrip(" ."):
            raise ValueError("压缩包里有 Windows 末尾空格/点的非法路径：%s" % name)
        if part.split(".")[0].lower() in WIN_RESERVED:
            raise ValueError("压缩包里有系统保留文件名：%s" % name)
    return "/".join(parts)


def _kind_for_rel(rel: str):
    """复用 stage 的白名单：static/** 热更新，plates 的 py 和根目录 COLD_FILES 冷更新。"""
    rel = str(rel or "").replace("\\", "/").strip("/")
    if not rel or _is_skipped(rel):
        return None
    low = rel.lower()
    for dirname in HOT_DIRS:
        if low.startswith(dirname) and len(low) > len(dirname):
            return "hot"
    for dirname in COLD_DIRS:
        if low.startswith(dirname) and len(low) > len(dirname):
            if low.endswith(".py") or low.startswith("plates/assets/"):
                return "cold"
            return None
    # 【20261130 新增】shell/pawnio 和 shell/modules 走冷更新（重启后生效）。
    # 不加这段，_iter_source_files 会列它们，但 _extract_zip 里
    # `if not kind: continue` 会把它们静默丢掉，用户还是收不到。
    for dirname in SHELL_EXTRA_DIRS:
        d = dirname.lower()
        if low.startswith(d) and len(low) > len(d):
            if os.path.splitext(low)[1] in SHELL_EXTRA_SUFFIXES:
                return "cold"
            return None
    if low in COLD_FILES_LOWER:
        return "cold"
    return None


def _zip_common_root(members) -> str:
    """压缩包如果是“整个文件夹打包”，自动剥掉最外层目录。"""
    rels = [rel for _info, rel in members]
    if any(_kind_for_rel(rel) for rel in rels):
        return ""
    firsts = {rel.split("/")[0] for rel in rels if "/" in rel}
    if len(firsts) != 1:
        return ""
    prefix = firsts.pop()
    if all(rel == prefix or rel.startswith(prefix + "/") for rel in rels):
        return prefix + "/"
    return ""


def _extract_zip(zip_path: Path, stage_dir: Path):
    """逐条校验后解压白名单文件，返回 entries。"""
    entries = []
    stage_resolved = stage_dir.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        members = []
        seen_names = set()
        for info in zf.infolist():
            rel = _zip_rel_name(info.filename)
            if not rel or info.is_dir():
                continue
            key0 = rel.lower()
            if key0 in seen_names:
                raise ValueError("压缩包里有重复文件：%s" % rel)
            seen_names.add(key0)
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ValueError("压缩包里有符号链接：%s" % info.filename)
            if info.flag_bits & 0x1:
                raise ValueError("压缩包里的 %s 是加密文件，先解压再重新打包" % info.filename)
            members.append((info, rel))
        if not members:
            raise ValueError("压缩包是空的")

        prefix = _zip_common_root(members)
        if prefix:
            members = [(info, rel[len(prefix):]) for info, rel in members]
            logger.info("[自更新] 上传包自动去掉外层目录 %s", prefix)

        total_unzipped = sum(info.file_size for info, _rel in members)
        if total_unzipped > MAX_UNZIPPED_BYTES:
            raise ValueError("压缩包解压后超过 %d MB，已拒绝" % (MAX_UNZIPPED_BYTES // 1024 // 1024))

        seen_final = set()
        for info, rel in members:
            kind = _kind_for_rel(rel)
            if not kind:
                continue
            keyf = rel.lower()
            if keyf in seen_final:
                raise ValueError("压缩包里有重复文件：%s" % rel)
            seen_final.add(keyf)
            target = (stage_dir / rel).resolve()
            if target != stage_resolved and stage_resolved not in target.parents:
                raise ValueError("压缩包里的 %s 会写到项目目录之外，已拒绝" % rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            size = target.stat().st_size
            entries.append({"path": rel, "kind": kind, "size": size, "sha256": _sha256(target)})
    return entries


@router.post("/update/upload")
async def upload_update(request: Request, file: UploadFile = File(...)):
    denied = _local_only(request)
    if denied:
        return denied

    filename = (file.filename or "").strip()
    if filename and not filename.lower().endswith(".zip"):
        await file.close()
        return JSONResponse({"ok": False, "msg": "只接受 .zip 更新包"}, status_code=400)

    build = time.strftime("%Y%m%d_%H%M%S")
    stage_dir = STAGING_ROOT / ("upload-" + build)
    n = 1
    while stage_dir.exists():
        n += 1
        stage_dir = STAGING_ROOT / ("upload-%s-%d" % (build, n))
    tmp_zip = HOME / (".update-upload-" + uuid.uuid4().hex + ".zip")

    try:
        STAGING_ROOT.mkdir(parents=True, exist_ok=True)
        total = 0
        with open(tmp_zip, "wb") as out:
            while True:
                chunk = await file.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise OverflowError
                out.write(chunk)
        if total == 0:
            raise ValueError("上传的文件是空的")
        stage_dir.mkdir(parents=True, exist_ok=True)
        entries = _extract_zip(tmp_zip, stage_dir)
    except OverflowError:
        shutil.rmtree(stage_dir, ignore_errors=True)
        logger.warning("[自更新] 上传包超过 80MB，已拒绝")
        return JSONResponse({"ok": False, "msg": "更新包超过 80MB，已拒绝并清理"}, status_code=413)
    except zipfile.BadZipFile:
        shutil.rmtree(stage_dir, ignore_errors=True)
        return JSONResponse({"ok": False, "msg": "不是有效的 zip 文件"}, status_code=400)
    except ValueError as exc:
        shutil.rmtree(stage_dir, ignore_errors=True)
        logger.warning("[自更新] 上传包被拒绝：%s", exc)
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    except Exception as exc:
        shutil.rmtree(stage_dir, ignore_errors=True)
        logger.exception("[自更新] 解压上传包失败")
        return JSONResponse({"ok": False, "msg": "解压失败：%s" % exc}, status_code=500)
    finally:
        try:
            await file.close()
        except Exception:
            pass
        try:
            tmp_zip.unlink(missing_ok=True)
        except Exception:
            pass

    if not entries:
        shutil.rmtree(stage_dir, ignore_errors=True)
        return JSONResponse(
            {"ok": False, "msg": "压缩包里没有可更新的文件（只收 static/**、plates/**/*.py 和根目录白名单文件）"},
            status_code=400,
        )

    total_bytes = sum(e["size"] for e in entries)
    try:
        write_state({
            "state": "staged",
            "build": build,
            "stage_dir": str(stage_dir),
            "staged_at": int(time.time() * 1000),
            "source": "upload",
            "files": entries,
            "total_bytes": total_bytes,
        })
    except Exception as exc:
        logger.exception("[自更新] 写暂存状态失败")
        return JSONResponse({"ok": False, "msg": "写入暂存状态失败：%s" % exc}, status_code=500)

    logger.info("[自更新] 上传包已暂存 %s，%d 个文件，%d 字节", build, len(entries), total_bytes)
    return {
        "ok": True,
        "build": build,
        "file_count": len(entries),
        "hot_count": sum(1 for e in entries if e["kind"] == "hot"),
        "cold_count": sum(1 for e in entries if e["kind"] == "cold"),
        "total_bytes": total_bytes,
    }


def _atomic_copy(src: Path, dst: Path, retries: int = 5) -> None:
    """先写同目录唯一临时文件，再原子替换，遇到占用重试。"""
    import tempfile
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".jmnew-", suffix=".tmp", dir=str(dst.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out, 1 << 20)
        shutil.copystat(src, tmp)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    last = None
    for _ in range(retries):
        try:
            os.replace(tmp, dst)
            return
        except PermissionError as exc:
            last = exc
            time.sleep(0.2)
    try:
        tmp.unlink(missing_ok=True)
    except Exception:
        pass
    raise last if last else RuntimeError("替换失败")


@router.post("/update/download")
async def download_update(request: Request):
    """由本机后端下载 GitHub Release 的 zip 并走与上传相同的校验/暂存流程；用 NDJSON 流回报进度。"""
    denied = _local_only(request)
    if denied:
        return denied

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    zip_url = str(body.get("url") or "").strip()
    cfg = _read_source_cfg()
    if not zip_url:
        repo = cfg["github_repo"]
        if not repo or not REPO_RE.match(repo):
            return JSONResponse({"ok": False, "msg": "还没配置更新仓库"}, status_code=400)
        try:
            data = await asyncio.to_thread(_github_latest, repo, cfg["github_token"])
        except GithubError as exc:
            return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
        for asset in data.get("assets") or []:
            if isinstance(asset, dict) and str(asset.get("name") or "").lower().endswith(".zip"):
                zip_url = str(asset.get("browser_download_url") or "").strip()
                break
        if not zip_url:
            return JSONResponse({"ok": False, "msg": "最新 Release 没有 zip 更新包"}, status_code=400)
    try:
        from urllib.parse import urlparse
        u = urlparse(zip_url)
        if u.scheme != "https" or (u.hostname or "").lower() not in (
            "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"
        ):
            raise ValueError("更新包地址必须是 GitHub 的 https 地址")
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)

    def gen():
        import requests
        tmp_zip = HOME / (".update-download-" + uuid.uuid4().hex + ".zip")
        stage_dir = None
        try:
            yield json.dumps({"type": "progress", "phase": "download", "percent": 1, "loaded": 0, "total": 0}, ensure_ascii=False) + "\n"
            headers = {"User-Agent": "JM-Toolbox-Updater", "Accept": "application/octet-stream"}
            token = cfg.get("github_token") or ""
            from urllib.parse import urlparse as _urlparse, urljoin as _urljoin
            cur_url = zip_url
            resp = None
            for _hop in range(6):
                try:
                    hop_headers = dict(headers)
                    if token and (_urlparse(cur_url).hostname or "").lower() == "github.com":
                        hop_headers["Authorization"] = "Bearer " + token
                    resp = requests.get(cur_url, headers=hop_headers, stream=True, timeout=(8, 60), allow_redirects=False)
                except requests.exceptions.Timeout:
                    raise RuntimeError("下载更新包超时")
                except requests.exceptions.RequestException as exc:
                    raise RuntimeError("下载更新包失败：%s" % exc)
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("Location") or ""
                    try:
                        resp.close()
                    except Exception:
                        pass
                    if not loc:
                        raise RuntimeError("下载重定向缺少地址")
                    nxt = _urljoin(cur_url, loc)
                    pu = _urlparse(nxt)
                    if pu.scheme != "https" or (pu.hostname or "").lower() not in (
                        "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"
                    ):
                        raise RuntimeError("更新包下载被重定向到非 GitHub 地址，已拒绝")
                    cur_url = nxt
                    continue
                break
            if resp is None:
                raise RuntimeError("下载更新包失败：重定向次数过多")
            with resp:
                if resp.status_code == 404:
                    raise RuntimeError("更新包资产不存在（404），可能已被替换")
                if resp.status_code != 200:
                    raise RuntimeError("下载更新包失败：HTTP %s" % resp.status_code)
                try:
                    total = int(resp.headers.get("Content-Length") or 0)
                except Exception:
                    total = 0
                if total > MAX_UPLOAD_BYTES:
                    raise OverflowError
                loaded = 0
                last_emit = 0.0
                dl_started = time.time()
                with open(tmp_zip, "wb") as out:
                    for chunk in resp.iter_content(1 << 16):
                        if not chunk:
                            continue
                        if time.time() - dl_started > 600:
                            raise RuntimeError("下载更新包超时（超过 10 分钟）")
                        loaded += len(chunk)
                        if loaded > MAX_UPLOAD_BYTES:
                            raise OverflowError
                        out.write(chunk)
                        now = time.time()
                        if now - last_emit >= 0.08:
                            last_emit = now
                            if total > 0:
                                pct = min(78.0, max(1.0, loaded * 78.0 / total))
                            else:
                                pct = min(78.0, max(1.0, loaded * 78.0 / (4 * 1024 * 1024)))
                            yield json.dumps({"type": "progress", "phase": "download", "percent": round(pct, 1), "loaded": loaded, "total": total}, ensure_ascii=False) + "\n"
            if not tmp_zip.is_file() or tmp_zip.stat().st_size == 0:
                raise ValueError("下载的更新包是空的")
            if total > 0 and tmp_zip.stat().st_size != total:
                raise ValueError("更新包下载不完整（%d/%d 字节）" % (tmp_zip.stat().st_size, total))
            build = time.strftime("%Y%m%d_%H%M%S")
            n = 1
            stage_dir = STAGING_ROOT / ("download-" + build)
            while stage_dir.exists():
                n += 1
                stage_dir = STAGING_ROOT / ("download-%s-%d" % (build, n))
            yield json.dumps({"type": "progress", "phase": "extract", "percent": 82, "loaded": loaded, "total": total}, ensure_ascii=False) + "\n"
            STAGING_ROOT.mkdir(parents=True, exist_ok=True)
            stage_dir.mkdir(parents=True, exist_ok=True)
            entries = _extract_zip(tmp_zip, stage_dir)
            if not entries:
                raise ValueError("压缩包里没有可更新的文件（只收 static/**、plates/**/*.py 和根目录白名单文件）")
            version_build = ""
            try:
                vp = stage_dir / "version.json"
                if vp.is_file():
                    vb = json.loads(vp.read_text(encoding="utf-8"))
                    if isinstance(vb, dict):
                        version_build = str(vb.get("build") or "").strip()
            except Exception:
                version_build = ""
            total_bytes = sum(e["size"] for e in entries)
            write_state({
                "state": "staged",
                "build": build,
                "stage_dir": str(stage_dir),
                "staged_at": int(time.time() * 1000),
                "source": "download",
                "files": entries,
                "total_bytes": total_bytes,
            })
            logger.info("[自更新] 已下载并暂存 %s，%d 个文件，%d 字节", build, len(entries), total_bytes)
            yield json.dumps({"type": "progress", "phase": "extract", "percent": 100}, ensure_ascii=False) + "\n"
            yield json.dumps({"type": "done", "ok": True, "data": {
                "ok": True,
                "build": build,
                "file_count": len(entries),
                "hot_count": sum(1 for e in entries if e["kind"] == "hot"),
                "cold_count": sum(1 for e in entries if e["kind"] == "cold"),
                "total_bytes": total_bytes,
                "version_build": version_build,
            }}, ensure_ascii=False) + "\n"
        except OverflowError:
            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)
            yield json.dumps({"type": "error", "ok": False, "msg": "更新包超过 80MB，已拒绝并清理"}, ensure_ascii=False) + "\n"
        except zipfile.BadZipFile:
            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)
            yield json.dumps({"type": "error", "ok": False, "msg": "不是有效的 zip 文件"}, ensure_ascii=False) + "\n"
        except ValueError as exc:
            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)
            yield json.dumps({"type": "error", "ok": False, "msg": str(exc)}, ensure_ascii=False) + "\n"
        except Exception as exc:
            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)
            logger.exception("[自更新] 下载/暂存更新包失败")
            yield json.dumps({"type": "error", "ok": False, "msg": "下载更新失败：%s" % exc}, ensure_ascii=False) + "\n"
        finally:
            try:
                tmp_zip.unlink(missing_ok=True)
            except Exception:
                pass

    return StreamingResponse(gen(), media_type="application/x-ndjson")


@router.post("/update/apply")
async def apply_update(request: Request):
    denied = _local_only(request)
    if denied:
        return denied

    state = read_state()
    if state.get("state") != "staged":
        return JSONResponse({"ok": False, "msg": "没有待应用的更新"}, status_code=400)

    stage_dir = Path(state.get("stage_dir") or "")
    if not stage_dir.is_dir():
        return JSONResponse({"ok": False, "msg": "暂存目录不见了，请重新暂存"}, status_code=400)

    hot = [e for e in state.get("files", []) if e.get("kind") == "hot"]
    cold = [e for e in state.get("files", []) if e.get("kind") == "cold"]
    if not hot and not cold:
        return JSONResponse({"ok": False, "msg": "这次更新里没有可用的文件"}, status_code=400)

    backup_dir = BACKUP_ROOT / (str(state["build"]) + "-hot-" + uuid.uuid4().hex[:8])
    applied = []
    created = []
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        for entry in hot:
            rel = entry["path"]
            src = stage_dir / rel
            dst = HOME / rel
            if not src.is_file():
                raise FileNotFoundError(rel)
            if _sha256(src) != entry["sha256"]:
                raise ValueError(f"{rel} 校验失败")
            if dst.is_file():
                bak = backup_dir / rel
                bak.parent.mkdir(parents=True, exist_ok=True)
                if not bak.exists():
                    shutil.copy2(dst, bak)
            else:
                created.append(rel)
            _atomic_copy(src, dst)
            applied.append(rel)
    except Exception as exc:
        logger.exception("[自更新] 应用失败，开始回滚")
        rolled = []
        for rel in applied:
            bak = backup_dir / rel
            try:
                if bak.is_file():
                    _atomic_copy(bak, HOME / rel)
                    rolled.append(rel)
                elif rel in created:
                    pdel = HOME / rel
                    if pdel.exists():
                        pdel.unlink()
                    rolled.append(rel)
            except Exception:
                logger.exception("[自更新] 回滚 %s 失败", rel)
        try:
            state["state"] = "failed"
            state["error"] = "apply-failed: %s" % exc
            state["failed_at"] = int(time.time() * 1000)
            write_state(state)
        except Exception:
            logger.exception("[自更新] 写应用失败状态失败")
        return JSONResponse(
            {"ok": False, "msg": f"应用失败并已回滚：{exc}", "rolled_back": rolled},
            status_code=500,
        )

    state["applied_at"] = int(time.time() * 1000)
    state["applied_hot"] = applied
    state["state"] = "applied_static" if cold else "done"
    write_state(state)
    logger.info("[自更新] 热更新 %d 个网页文件，后端待应用 %d 个", len(applied), len(cold))
    return {
        "ok": True,
        "applied": applied,
        "need_restart": bool(cold),
        "cold_files": [e["path"] for e in cold],
        "backup_dir": str(backup_dir),
    }


@router.post("/update/restart")
async def restart_service(request: Request):
    """拉起一个分离的进程，把当前服务重启掉。返回后前端应轮询 /app/version 等 boot_id 变化。"""
    denied = _local_only(request)
    if denied:
        return denied

    import subprocess
    import sys as _sys

    state = read_state()
    if state.get("state") != "applied_static":
        return JSONResponse({"ok": False, "msg": "没有等待重启应用的后端更新"}, status_code=400)

    home = HOME
    agent = home / "jm_update_restart.py"
    if not agent.is_file():
        return JSONResponse({"ok": False, "msg": "缺少重启脚本"}, status_code=500)

    port = 2356
    try:
        with open(home / ".jm_port", encoding="utf-8") as f:
            port = int((f.read() or "").strip() or 2356)
    except Exception:
        pass

    old_boot = BOOT_ID
    py = _sys.executable or str(home / "python" / "python.exe")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        subprocess.Popen(
            [py, str(agent), str(os.getpid()), str(port)],
            cwd=str(home),
            creationflags=flags,
            close_fds=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        logger.exception("[自更新] 拉起重启进程失败")
        return JSONResponse({"ok": False, "msg": f"拉起重启进程失败：{exc}"}, status_code=500)

    logger.warning("[自更新] 已请求重启，端口 %s，旧 boot_id=%s", port, old_boot)
    return {"ok": True, "port": port, "old_boot_id": old_boot}


@router.get("/update/result")
async def update_result(request: Request):
    """读重启结果，给前端轮询用。只给本机。"""
    denied = _local_only(request)
    if denied:
        return denied
    try:
        with open(HOME / ".update-result.json", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"state": "none"}


TASKBAR_CFG = HOME / ".taskbar.json"
# 必须和 shell/JmStrip.cs 的 Cfg.Known 保持一致。
# 之前这里只有 7 个键，网页卡保存一次就会把新增的 12 个传感器从 items 里删掉。
TASKBAR_ITEM_KEYS = [
    "cpu", "cpu_freq", "cpu_temp", "cpu_power",
    "mem", "mem_used", "mem_total", "mem_speed",
    "gpu", "gpu_clock", "gpu_temp", "gpu_mem", "gpu_mem_total",
    "gpu_power", "gpu_fan", "gpu_fan_rpm", "gpu_mem_clock",
    "net", "net_ping", "net_loss",
    "fps", "fps_1low", "fps_01low",
]


def _item_default_color(key: str) -> str:
    """按硬件分组取默认颜色。和 JmStrip.Cfg.DefaultColor 同一条规则。

    【20261202 统一】原来只有 cpu/gpu/mem 三组，网络和帧率返回中性白。
    现在补齐 net（蓝）、fps（紫），让每个硬件都有自己的颜色，
    用户一眼能分出哪几个数字是同一个硬件的。

    改这里的时候必须同步三处，否则同一条数据在不同地方显示不同颜色：
        1. shell/_roslyn/src/Cfg.cs  的 DefaultColor()
        2. static/js/taskbar_card.js 的 GROUP_COLORS
        3. 这个函数
    """
    if key.startswith("cpu"):
        return "#ef4444"   # 红
    if key.startswith("gpu"):
        return "#22c55e"   # 绿
    if key.startswith("mem"):
        return "#eab308"   # 黄
    if key.startswith("net"):
        return "#3b82f6"   # 蓝
    if key.startswith("fps"):
        return "#a855f7"   # 紫
    return "#e8eaed"


TASKBAR_ITEM_COLORS = {k: _item_default_color(k) for k in TASKBAR_ITEM_KEYS}
# 【20261202 修正】原来 gpu_temp 和 net 的颜色写死成 #e8eaed（白），
# 和 _item_default_color 的规则不一致。现在用函数生成，永远同步。
TASKBAR_DEFAULT_ITEMS = [
    {"key": "cpu", "color": _item_default_color("cpu"), "size": 12, "dx": 0, "dy": 0},
    {"key": "mem", "color": _item_default_color("mem"), "size": 12, "dx": 0, "dy": 0},
    {"key": "gpu", "color": _item_default_color("gpu"), "size": 12, "dx": 0, "dy": 0},
    {"key": "gpu_temp", "color": _item_default_color("gpu_temp"), "size": 12, "dx": 0, "dy": 0},
    {"key": "net", "color": _item_default_color("net"), "size": 12, "dx": 0, "dy": 0},
]
TASKBAR_DEFAULTS = {
    "enabled": True, "opacity": 100, "bg": "#1e1a16", "taskbar_bg": "#1f1f1f",
    "fg": "#e8eaed", "font_size": 12, "height": 28, "width": 440, "offset_right": 300,
    "rows": 1, "item_width": 0, "interval_ms": 1000, "decimals": 0,
    "items": [dict(it) for it in TASKBAR_DEFAULT_ITEMS],
    "edit_mode": False, "edit_at": 0, "edit_result": "",
}
TASKBAR_ITEMS = [
    # 【20261215 同步】这里必须和 Cfg.Known、网页 ITEM_DEFS 的 23 项完全一致。
    # 少一项的后果：用户点一次保存，_norm_taskbar_items 就把那项从配置里删掉。
    ["cpu", "CPU 使用率"], ["cpu_freq", "CPU 频率"], ["cpu_temp", "CPU 温度"], ["cpu_power", "CPU 功耗"],
    ["gpu", "GPU 使用率"], ["gpu_clock", "GPU 频率"], ["gpu_temp", "GPU 温度"],
    ["gpu_mem", "显存"], ["gpu_mem_total", "总显存"], ["gpu_power", "GPU 功耗"],
    ["gpu_fan", "GPU 风扇"], ["gpu_fan_rpm", "风扇转速"], ["gpu_mem_clock", "显存频率"],
    ["mem", "内存"], ["mem_used", "内存已用"], ["mem_total", "内存总量"], ["mem_speed", "内存频率"],
    ["net", "上下行网速"], ["net_ping", "网络延迟"], ["net_loss", "丢包率"],
    ["fps", "FPS"], ["fps_1low", "1% Low"], ["fps_01low", "0.1% Low"],
]


def _clamp(value, lo, hi, fallback):
    try:
        value = int(value)
    except Exception:
        value = fallback
    return max(lo, min(hi, value))


def _clampf(value, lo, hi, fallback):
    try:
        value = float(value)
    except Exception:
        value = fallback
    return max(lo, min(hi, value))


def _as_bool(value, fallback=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    try:
        return bool(int(value))
    except Exception:
        return fallback


def _hex_color(value, fallback):
    if not isinstance(value, str):
        return fallback
    s = value.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return fallback
    try:
        int(s, 16)
    except ValueError:
        return fallback
    return "#" + s.lower()


def _norm_taskbar_items(raw, default_size=12):
    """把旧字符串数组和新对象数组统一成对象数组；坏数据不报错，套默认值。

    【20261202 新增 color_custom 字段】
    这个字段记录「用户有没有手动改过这一项的颜色」。
    迁移旧配置时靠它判断该不该覆盖：
        color_custom == True  → 用户改过，迁移时保留
        color_custom == False → 还是默认值，可以更新成新规则

    为什么需要它：光看颜色值分不出来。
    用户手动把 cpu_freq 改成白色，和旧的错误默认值白色，长得一模一样。
    """
    out = []
    seen = set()
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str):
                key = entry
                obj = {}
            elif isinstance(entry, dict):
                key = entry.get("key")
                obj = entry
            else:
                continue
            if not isinstance(key, str):
                continue
            key = key.strip().lower()
            if key not in TASKBAR_ITEM_KEYS or key in seen:
                continue
            seen.add(key)
            size = round(_clampf(obj.get("size", default_size), 8, 40, default_size), 1)
            if float(size).is_integer():
                size = int(size)
            out.append({
                "key": key,
                "color": _hex_color(obj.get("color"), TASKBAR_ITEM_COLORS.get(key, "#e8eaed")),
                "color_custom": bool(obj.get("color_custom", False)),
                "size": size,
                "dx": _clamp(obj.get("dx", 0), -2000, 2000, 0),
                "dy": _clamp(obj.get("dy", 0), -2000, 2000, 0),
                "row": _clamp(obj.get("row", 0), 0, 2, 0),
            })
    if not out:
        out = [dict(it) for it in TASKBAR_DEFAULT_ITEMS]
    return out


def _migrate_taskbar_colors(items):
    """把旧配置的颜色迁移到「按硬件统一」的规则。

    【20261202 新增】

    背景：早期前端「默认色」按钮只认 cpu/gpu/mem 三个精确 key，
    点一下会把 cpu_freq、gpu_temp、mem_speed 这些刷成白色 #e8eaed。
    结果同一个硬件的数字颜色不一致，看起来很乱。

    迁移规则（保守，只动确定是错的）：
        * color_custom == True        → 保留（用户手动改过）
        * color == "#e8eaed" 且 key 属于 cpu*/gpu*/mem*
                                      → 改成新的分组色（白→红/绿/黄）
        * 其他                         → 一律不动

    为什么不改其他颜色（比如 gpu_clock 的橙色 #f97316）：
    那个颜色不在任何默认值表里，很可能是用户自己选的。
    宁可少改，不要覆盖用户的选择。

    返回 (新列表, 改了几项)。
    """
    if not isinstance(items, list):
        return items, 0

    changed = 0
    out = []
    for it in items:
        if not isinstance(it, dict):
            out.append(it)
            continue
        item = dict(it)
        key = str(item.get("key") or "").lower()
        color = str(item.get("color") or "").lower()
        custom = bool(item.get("color_custom", False))

        if not custom and color == "#e8eaed":
            # 只有 cpu/gpu/mem 这三组会被前端刷成白色，也只改这三组
            if key.startswith(("cpu", "gpu", "mem")):
                want = _item_default_color(key)
                if want.lower() != color:
                    item["color"] = want
                    item["color_custom"] = False
                    changed += 1
            # 网络和帧率：如果还是白色，也统一成新的分组色
            elif key.startswith(("net", "fps")):
                want = _item_default_color(key)
                if want.lower() != color:
                    item["color"] = want
                    item["color_custom"] = False
                    changed += 1

        # 【20261202 修 bug】这里原来上面两个分支里写成 continue，
        # 结果改完颜色的项直接被跳过，没有 append 到 out 里。
        # 实测：9 项配置迁移后只剩 5 项，cpu_freq / gpu_temp / mem_speed / net 全丢了。
        # 现在改成 elif 结构，不管改没改都要 append。
        out.append(item)
    return out, changed


def _migrate_taskbar_file_once():
    """启动时把 .taskbar.json 里的旧颜色迁移到新规则，并写回文件。

    【20261202 新增】

    为什么必须写回文件：
    JmStrip（C# 监控条）直接从 .taskbar.json 读 items[].color，
    不经过任何 Python 的颜色函数。只在内存里迁移对它无效——
    实测过：Python 端迁移了但监控条颜色没变。

    为什么带备份：
    这个函数会改用户的配置文件。虽然只改「确定是错的白色」，
    但万一判断有误，用户要能退回去。

    幂等：迁移后的颜色不再是 #e8eaed，第二次跑不会改任何东西。
    """
    try:
        if not TASKBAR_CFG.is_file():
            return
        with open(TASKBAR_CFG, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return
        items = raw.get("items")
        if not isinstance(items, list) or not items:
            return

        migrated, n = _migrate_taskbar_colors(items)
        if n <= 0:
            return

        # 先备份再写
        bak = _backup_taskbar_cfg()
        raw["items"] = migrated
        raw["config_version"] = 2
        tmp = str(TASKBAR_CFG) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
        os.replace(tmp, TASKBAR_CFG)
        logger.info("[监控条] 颜色迁移 %d 项已写入，备份: %s", n,
                    bak.name if bak else "无")
    except Exception as exc:
        # 迁移失败不能影响启动
        logger.warning("[监控条] 颜色迁移写回失败（不影响启动）: %s", exc)


def _backup_taskbar_cfg():
    """每次写配置前留一份 .taskbar.json.bak-时间戳。"""
    try:
        if not TASKBAR_CFG.is_file():
            return None
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bak = TASKBAR_CFG.with_name(TASKBAR_CFG.name + ".bak-" + stamp)
        n = 1
        while bak.exists():
            bak = TASKBAR_CFG.with_name(TASKBAR_CFG.name + ".bak-" + stamp + "-" + str(n))
            n += 1
        shutil.copy2(str(TASKBAR_CFG), str(bak))
        return bak
    except Exception:
        logger.exception("[任务栏] 备份配置失败")
        return None


_TASKBAR_TEXT_CACHE = {"key": None, "text": None}


def _taskbar_cfg_text():
    """按文件元数据缓存 .taskbar.json 的文本，避免每次请求都读盘。"""
    try:
        st = TASKBAR_CFG.stat()
        key = (st.st_mtime_ns, st.st_size)
        if _TASKBAR_TEXT_CACHE["key"] == key:
            return _TASKBAR_TEXT_CACHE["text"]
        text = TASKBAR_CFG.read_text(encoding="utf-8")
        _TASKBAR_TEXT_CACHE["key"] = key
        _TASKBAR_TEXT_CACHE["text"] = text
        return text
    except Exception:
        return None


def _read_taskbar_cfg():
    """读监控条配置，顺手把旧颜色迁移到新规则。

    【20261202】迁移在这里做，不单独写个启动任务：
    读配置的所有路径都会经过这个函数，一处改完全都生效。
    迁移是幂等的（已经改过的不再变），跑多少次都一样。

    【20261215】文件内容按 (mtime_ns, size) 缓存：卡片预览每 2 秒读一次配置，
    原来每次都要开文件；现在只在文件真的变了以后才重新读盘。
    """
    cfg = dict(TASKBAR_DEFAULTS)
    try:
        text = _taskbar_cfg_text()
        user = json.loads(text) if text else None
        if isinstance(user, dict):
            cfg.update(user)
    except Exception:
        pass
    cfg["rows"] = _clamp(cfg.get("rows", 1), 1, 3, 1)
    cfg["item_width"] = _clamp(cfg.get("item_width", 0), 0, 400, 0)
    cfg["interval_ms"] = _clamp(cfg.get("interval_ms", 1000), 500, 5000, 1000)
    cfg["decimals"] = _clamp(cfg.get("decimals", 0), 0, 3, 0)
    cfg["items"] = _norm_taskbar_items(cfg.get("items"), cfg.get("font_size", 12))

    # 颜色迁移：只改「用户没手动改过、且还是白色」的 cpu/gpu/mem/net/fps 项。
    # 迁移结果不写回文件，只在内存里生效；用户下次保存配置时才落盘。
    # 这样万一迁移逻辑有问题，删掉这行就恢复原状，文件没被改过。
    try:
        migrated, n = _migrate_taskbar_colors(cfg["items"])
        if n > 0:
            cfg["items"] = migrated
            logger.info("[监控条] 已按硬件统一 %d 项颜色（原文件未改动）", n)
    except Exception as exc:
        logger.warning("[监控条] 颜色迁移跳过: %s", exc)

    return cfg


@router.get("/taskbar")
async def get_taskbar(request: Request):
    denied = _local_only(request)
    if denied:
        return denied
    return {"ok": True, "config": _read_taskbar_cfg(), "items": TASKBAR_ITEMS}


@router.post("/taskbar")
async def set_taskbar(request: Request):
    denied = _local_only(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求体不是 JSON"}, status_code=400)
    cfg = _read_taskbar_cfg()
    # _read_taskbar_cfg 已经 user.update 到默认值上，文件里不认识的顶层 key
    # （pos / fullscreen_pos / sensors 等）会留在 cfg 里，下面写回时原样保留。
    for key in ("enabled", "opacity", "bg", "taskbar_bg", "fg", "font_size", "height",
                "width", "offset_right", "rows", "item_width", "interval_ms", "decimals", "items", "edit_mode", "edit_at", "edit_result"):
        if key in body:
            cfg[key] = body[key]
    # 收口
    try:
        cfg["opacity"] = max(0, min(100, int(cfg["opacity"])))
        cfg["font_size"] = max(8, min(40, int(cfg["font_size"])))
        cfg["height"] = max(16, min(60, int(cfg["height"])))
        cfg["width"] = max(120, min(1200, int(cfg["width"])))
        cfg["offset_right"] = max(0, min(2000, int(cfg["offset_right"])))
        cfg["rows"] = max(1, min(3, int(cfg.get("rows", 1))))
        cfg["item_width"] = max(0, min(400, int(cfg.get("item_width", 0))))
        cfg["interval_ms"] = max(500, min(5000, int(cfg.get("interval_ms", 1000))))
        cfg["decimals"] = max(0, min(3, int(cfg.get("decimals", 0))))
        cfg["edit_at"] = max(0, int(cfg.get("edit_at") or 0))
    except Exception:
        return JSONResponse({"ok": False, "msg": "数值格式不对"}, status_code=400)
    cfg["edit_mode"] = _as_bool(cfg.get("edit_mode"), False)
    cfg["edit_result"] = str(cfg.get("edit_result") or "")
    cfg["items"] = _norm_taskbar_items(cfg.get("items"), cfg["font_size"])
    try:
        had_cfg = TASKBAR_CFG.is_file()
        bak = _backup_taskbar_cfg()
        if had_cfg and bak is None:
            return JSONResponse({"ok": False, "msg": "备份旧配置失败，这次不写"}, status_code=500)
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix=".taskbar-", suffix=".tmp", dir=str(HOME))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, TASKBAR_CFG)
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": f"写配置失败：{exc}"}, status_code=500)
    return {"ok": True, "config": cfg}


@router.get("/startup")
async def get_startup(request: Request):
    """读「开机自启动 / 启动时跳转网页」两个开关（只给本机）。"""
    denied = _local_only(request)
    if denied:
        return denied
    try:
        import jm_app_settings
        data = jm_app_settings.load()
        return {
            "ok": True,
            "autostart": bool(data.get("autostart")),
            "open_browser_on_start": bool(data.get("open_browser_on_start")),
            "startup_mode": data.get("startup_mode", "full"),
            "autostart_command": jm_app_settings.autostart_command(),
            "settings_file": str(jm_app_settings.SETTINGS_FILE),
        }
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": f"读取启动设置失败：{exc}"}, status_code=500)


@router.post("/startup")
async def set_startup(request: Request):
    """写两个开关；autostart 同时写 HKCU Run 的 JMToolbox。"""
    denied = _local_only(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "请求体不是 JSON"}, status_code=400)
    try:
        import jm_app_settings
        ok, msg, data = jm_app_settings.save(
            autostart=body.get("autostart") if "autostart" in body else None,
            open_browser_on_start=body.get("open_browser_on_start") if "open_browser_on_start" in body else None,
            startup_mode=body.get("startup_mode") if "startup_mode" in body else None,
        )
        payload = {
            "ok": bool(ok),
            "msg": msg,
            "autostart": bool(data.get("autostart")),
            "open_browser_on_start": bool(data.get("open_browser_on_start")),
            "startup_mode": data.get("startup_mode", "full"),
            "autostart_command": jm_app_settings.autostart_command(),
        }
        return JSONResponse(payload, status_code=200 if ok else 500)
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": f"保存启动设置失败：{exc}"}, status_code=500)


@router.post("/strip/open-settings")
async def open_strip_settings(request: Request):
    """只限本机：让硬件监控条打开当前模式（任务栏/全屏）的右键设置窗口。"""
    denied = _local_only(request)
    if denied:
        return denied
    try:
        import jm_strip_control
        ok, msg = await asyncio.to_thread(jm_strip_control.request_open_settings)
        return JSONResponse({"ok": bool(ok), "msg": msg}, status_code=200 if ok else 500)
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": f"打开硬件监控设置失败：{exc}"}, status_code=500)


@router.get("/sysmon")
async def sysmon(request: Request):
    """本机监控：CPU、内存、网速、显卡。只给本机。

    2026-11-20 P3.1：优先读 JmSensorHub（data/jm_sensor_port），80ms 超时；
    连不上再退回 jm_sysmon.sample()。新增字段回退时给 null，不把异常抛给前端。
    """
    denied = _local_only(request)
    if denied:
        return denied
    return await asyncio.to_thread(_sysmon_payload_sync)


@router.get("/pawnio")
async def pawnio_status(request: Request):
    """温度驱动（PawnIO）的安装与就绪状态。只给本机。

    【20261130 新增】前端用它决定要不要显示「安装温度驱动」的入口。
    只看 ready 字段，不要看 installed——装了但没权限一样读不到。

    单独一个接口而不是塞进 /sysmon，因为：
      * 查设备要打开一次句柄，不该每 700ms 跟着监控刷新调用
      * 装驱动是低频操作，状态变化不频繁，前端自己决定多久查一次
    """
    denied = _local_only(request)
    if denied:
        return denied
    try:
        from plates import pawnio_setup
        return await asyncio.to_thread(pawnio_setup.status)
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "msg": "读取温度驱动状态失败：%s" % exc},
            status_code=500)


@router.post("/pawnio/install")
async def pawnio_install(request: Request):
    """安装温度驱动。只给本机（管理操作）。

    【20261130 新增】会弹一次 UAC（如果系统开着 UAC）。
    安装前会校验自带安装包的 SHA256 和数字签名，验不过直接拒绝。
    """
    denied = _local_only(request)
    if denied:
        return denied
    try:
        from plates import pawnio_setup

        def _do():
            ok, msg = pawnio_setup.install()
            st = pawnio_setup.status()
            return {"ok": ok, "msg": msg, "status": st}

        return await asyncio.to_thread(_do)
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "msg": "安装温度驱动失败：%s" % exc},
            status_code=500)


@router.post("/pawnio/start_service")
async def pawnio_start_service(request: Request):
    """启动 PawnIO 服务（已装但服务停着时用）。只给本机。"""
    denied = _local_only(request)
    if denied:
        return denied
    try:
        from plates import pawnio_setup
        ok, msg = await asyncio.to_thread(pawnio_setup.start_service)
        return {"ok": ok, "msg": msg, "status": pawnio_setup.status()}
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "msg": "启动服务失败：%s" % exc},
            status_code=500)


SENSOR_PORT_FILE = HOME / "data" / "jm_sensor_port"
SENSOR_DEFAULT_PORT = 2358
SENSOR_EXTRA_NULL_KEYS = (
    "cpu_temp", "cpu_power", "mem_speed", "gpu_power", "gpu_fan",
    "gpu_mem_clock", "net_ping", "net_loss",
)


def _sensor_port() -> int:
    try:
        text = SENSOR_PORT_FILE.read_text(encoding="utf-8", errors="ignore").strip()
        if text:
            port = int(text)
            if 0 < port < 65536:
                return port
    except Exception:
        pass
    return SENSOR_DEFAULT_PORT


def _hub_get(path: str, timeout: float):
    """同步 GET JmSensorHub。调用方负责放到线程里，别阻塞事件循环。"""
    conn = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", _sensor_port(), timeout=timeout)
        conn.request("GET", path, headers={"Connection": "close"})
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            return None
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    finally:
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass


_SYSMON_CACHE = {"at": 0.0, "data": None}
_SYSMON_CACHE_LOCK = threading.Lock()


def _sysmon_payload_sync() -> dict:
    """400ms 内复用同一份采样，并用一把锁把并发请求合成一次 hub 连接。

    首页卡片、顶部监控条、任务栏条预览会同时请求 /app/sysmon；
    hub 快照本身 1 秒才更新一次，400ms 缓存不会让数值变旧。
    缓存命中用 monotonic，系统时间被 NTP 往回校时也不会一直命中旧数据。
    """
    with _SYSMON_CACHE_LOCK:
        now = time.monotonic()
        cached = _SYSMON_CACHE["data"]
        if cached is not None and now - _SYSMON_CACHE["at"] < 0.4:
            return dict(cached)
        data = _sysmon_sample_sync()
        _SYSMON_CACHE["at"] = now
        _SYSMON_CACHE["data"] = data
        return dict(data)


def _sysmon_sample_sync() -> dict:
    snap = _hub_get("/v1/snapshot", 0.08)
    if isinstance(snap, dict):
        metrics = snap.get("metrics")
        if isinstance(metrics, dict) and metrics:
            data = dict(metrics)
            data["ts"] = int(snap.get("ts") or time.time() * 1000)
            caps = snap.get("caps")
            if isinstance(caps, dict):
                gpu = caps.get("gpu")
                if isinstance(gpu, dict) and gpu.get("name"):
                    data["gpu_name"] = gpu["name"]
            data["source"] = "hub"
            return data
    try:
        import jm_sysmon
        data = jm_sysmon.sample()
    except Exception as exc:
        data = {
            "cpu": None, "mem": None, "mem_used": None, "mem_total": None,
            "cpu_freq": None, "net_up": None, "net_down": None,
            "gpu": None, "gpu_mem": None, "gpu_mem_total": None,
            "gpu_temp": None, "gpu_clock": None,
            "ts": int(time.time() * 1000),
            "ok": False, "msg": str(exc), "source": "none",
        }
        for key in SENSOR_EXTRA_NULL_KEYS:
            data[key] = None
        return data
    for key in SENSOR_EXTRA_NULL_KEYS:
        data.setdefault(key, None)
    data["source"] = "psutil"
    return data


@router.get("/sensors/top")
async def sensors_top(request: Request, metric: str = "cpu", n: int = 5):
    """只读代理：单指标 Top N，转发到 JmSensorHub。"""
    denied = _local_only(request)
    if denied:
        return denied
    metric = (metric or "cpu").strip().lower()
    if metric not in ("cpu", "mem", "gpu", "io"):
        metric = "cpu"
    n = max(1, min(20, int(n or 5)))
    data = await asyncio.to_thread(_hub_get, f"/v1/top?metric={metric}&n={n}", 0.5)
    if not isinstance(data, dict):
        return JSONResponse(
            {"ok": False, "ready": False, "metric": metric, "items": [],
             "msg": "传感器服务未运行"},
            status_code=503,
        )
    return data


@router.get("/sensors/top/all")
async def sensors_top_all(request: Request, n: int = 5):
    """只读代理：四个指标各 Top N。"""
    denied = _local_only(request)
    if denied:
        return denied
    n = max(1, min(20, int(n or 5)))
    data = await asyncio.to_thread(_hub_get, f"/v1/top/all?n={n}", 0.5)
    if not isinstance(data, dict):
        return JSONResponse(
            {"ok": False, "ready": False, "cpu": {"items": []}, "mem": {"items": []},
             "gpu": {"items": []}, "io": {"items": []}, "msg": "传感器服务未运行"},
            status_code=503,
        )
    return data


@router.get("/sensors/spikes")
async def sensors_spikes(request: Request, limit: int = 20, window_ms: int = 600000):
    """只读代理：JmSensorHub 已有尖峰检测（SpikeEngine）的最近事件。

    与原生“显示最近尖峰”窗口读同一份 /v1/spikes 数据；网页硬件卡的
    “卡顿检测”按钮据此复用已有检测结果，不再另起一套判定。
    """
    denied = _local_only(request)
    if denied:
        return denied
    limit = max(1, min(50, int(limit or 20)))
    window_ms = max(1000, min(3600000, int(window_ms or 600000)))
    since = int(time.time() * 1000) - window_ms
    data = await asyncio.to_thread(_hub_get, f"/v1/spikes?limit={limit}&since={since}", 0.5)
    if not isinstance(data, dict):
        return JSONResponse(
            {"ok": False, "ready": False, "events": [], "msg": "传感器服务未运行"},
            status_code=503,
        )
    data["window_ms"] = window_ms
    data["since"] = since
    return data


# 注册板块
from plates import PlateInfo, PlateRegistry  # noqa: E402

plate_info = PlateInfo(
    name="self_update",
    display_name="自更新",
    description="版本查询与网页资源热更新",
    icon="fa-arrows-rotate",
    route_prefix="/app",
    color="#22c55e",
    status="active",
    module="self_update",
)
PlateRegistry.register(plate_info, router)
