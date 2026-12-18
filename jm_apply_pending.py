"""启动时应用待更新的后端文件。

这个文件**永远不在更新白名单里**，所以它本身不会被更新换掉，
可以安全地承担「检查 .update-state.json 并把暂存的后端文件落地」这件事。

调用点在 launcher.py 的最前面，早于 `from plates import ...`，
这样被换掉的 plates 模块会在同一轮启动里被加载成新版本。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import time
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

HOME = Path(__file__).resolve().parent
STATE_FILE = HOME / ".update-state.json"
BACKUP_ROOT = HOME / ".update-backup"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_copy(src: Path, dst: Path, retries: int = 8) -> None:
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
            time.sleep(0.25)
    try:
        tmp.unlink(missing_ok=True)
    except Exception:
        pass
    raise last if last else RuntimeError("替换失败")


def _load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(state: dict) -> None:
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


def _safe_target(rel: str) -> Path:
    rel_norm = str(rel or "").replace("\\", "/").strip("/")
    if not rel_norm or ".." in rel_norm.split("/") or ":" in rel_norm:
        raise ValueError("非法更新文件路径: %s" % rel)
    target = (HOME / rel_norm).resolve()
    home_res = HOME.resolve()
    if target != home_res and home_res not in target.parents:
        raise ValueError("更新文件路径越界: %s" % rel)
    return target


def _preflight_cold(cold, stage_dir: Path):
    for entry in cold:
        rel = str(entry.get("path") or "")
        src = stage_dir / rel
        _safe_target(rel)
        if not src.is_file():
            raise FileNotFoundError(rel)
        if entry.get("sha256") and _sha256(src) != entry["sha256"]:
            raise ValueError("%s 校验失败" % rel)
        low = rel.lower()
        if low.endswith(".py"):
            compile(src.read_text(encoding="utf-8-sig"), rel, "exec")
        elif low.endswith(".json"):
            json.loads(src.read_text(encoding="utf-8-sig"))


def _restore_backup_entry(rel: str, backup_dir: Path, created) -> bool:
    dst = HOME / rel
    bak = backup_dir / rel
    if bak.is_file():
        _atomic_copy(bak, dst)
        return True
    if rel in created and dst.exists():
        dst.unlink()
        return True
    return False


def apply_pending_if_any() -> dict:
    """把待应用的后端文件落地。返回一份结果摘要，没做事就返回 {'applied': 0}。"""
    state = _load_state()
    # 上次启动在替换文件途中被强制结束：根据状态里记录的已替换清单回滚，再标记失败
    if state.get("state") == "applying":
        backup_dir = Path(state.get("apply_backup_dir") or "")
        applied_prev = [str(x) for x in (state.get("apply_applied") or [])]
        created_prev = set(str(x) for x in (state.get("apply_created") or []))
        rolled = []
        for rel in applied_prev:
            try:
                if _restore_backup_entry(rel, backup_dir, created_prev):
                    rolled.append(rel)
            except Exception:
                logger.exception("[自更新] 恢复中断应用 %s 失败", rel)
        state["state"] = "failed"
        state["error"] = "interrupted-apply"
        state["failed_at"] = int(time.time() * 1000)
        state["rolled_back"] = rolled
        try:
            _save_state(state)
        except Exception:
            pass
        return {"applied": 0, "error": "interrupted-apply", "rolled_back": rolled}

    # 【20261219】只应用已经走过 /update/apply 的更新：此时 static 热文件已落盘。
    if state.get("state") != "applied_static":
        return {"applied": 0, "reason": "no-pending"}

    cold = [e for e in state.get("files", []) if e.get("kind") == "cold"]
    if not cold:
        return {"applied": 0, "reason": "no-cold-files"}

    stage_dir = Path(state.get("stage_dir") or "")
    if not stage_dir.is_dir():
        logger.error("[自更新] 启动应用失败：暂存目录不存在 %s", stage_dir)
        state["state"] = "failed"
        state["error"] = "stage-dir-missing"
        state["failed_at"] = int(time.time() * 1000)
        _save_state(state)
        return {"applied": 0, "error": "stage-dir-missing"}

    # 先做全量校验（哈希、Python 语法、JSON 结构、路径），任何一项失败都不动磁盘
    try:
        _preflight_cold(cold, stage_dir)
    except Exception as exc:
        logger.exception("[自更新] 更新包预检失败，未改动任何文件")
        state["state"] = "failed"
        state["error"] = "preflight-failed: %s" % exc
        state["failed_at"] = int(time.time() * 1000)
        _save_state(state)
        return {"applied": 0, "error": str(exc)}

    build = state.get("build") or time.strftime("%Y%m%d_%H%M%S")
    backup_dir = BACKUP_ROOT / (str(build) + "-" + uuid.uuid4().hex[:8])
    applied = []
    created = []
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        # 记录 applying 状态，逐个文件前先把目标写入清单，崩溃后可回滚
        state["state"] = "applying"
        state["apply_backup_dir"] = str(backup_dir)
        state["apply_applied"] = []
        state["apply_created"] = []
        _save_state(state)
        for entry in cold:
            rel = entry["path"]
            src = stage_dir / rel
            dst = HOME / rel
            if dst.is_file():
                bak = backup_dir / rel
                bak.parent.mkdir(parents=True, exist_ok=True)
                if not bak.exists():
                    shutil.copy2(dst, bak)
            else:
                created.append(rel)
                state["apply_created"] = created
            applied.append(rel)
            state["apply_applied"] = applied
            _save_state(state)
            _atomic_copy(src, dst)
    except Exception as exc:
        logger.exception("[自更新] 启动应用失败，开始回滚")
        rolled = []
        for rel in reversed(applied):
            try:
                if _restore_backup_entry(rel, backup_dir, set(created)):
                    rolled.append(rel)
            except Exception:
                logger.exception("[自更新] 回滚 %s 失败", rel)
        state["state"] = "failed"
        state["error"] = str(exc)
        state["failed_at"] = int(time.time() * 1000)
        state["rolled_back"] = rolled
        try:
            _save_state(state)
        except Exception:
            pass
        return {"applied": 0, "error": str(exc), "rolled_back": rolled}

    state["state"] = "done"
    state["cold_applied_at"] = int(time.time() * 1000)
    state["cold_applied"] = applied
    state["apply_applied"] = []
    state["apply_created"] = []
    _save_state(state)
    logger.info("[自更新] 启动时应用了 %d 个后端文件：%s", len(applied), ", ".join(applied))
    return {"applied": len(applied), "files": applied, "build": build}
