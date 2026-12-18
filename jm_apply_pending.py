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


def apply_pending_if_any() -> dict:
    """把待应用的后端文件落地。返回一份结果摘要，没做事就返回 {'applied': 0}。"""
    state = _load_state()
    if state.get("state") not in ("staged", "applied_static"):
        return {"applied": 0, "reason": "no-pending"}

    cold = [e for e in state.get("files", []) if e.get("kind") == "cold"]
    if not cold:
        return {"applied": 0, "reason": "no-cold-files"}

    stage_dir = Path(state.get("stage_dir") or "")
    if not stage_dir.is_dir():
        logger.error("[自更新] 启动应用失败：暂存目录不存在 %s", stage_dir)
        state["state"] = "failed"
        state["error"] = "stage-dir-missing"
        _save_state(state)
        return {"applied": 0, "error": "stage-dir-missing"}

    build = state.get("build") or time.strftime("%Y%m%d_%H%M%S")
    backup_dir = BACKUP_ROOT / build
    applied = []
    try:
        for entry in cold:
            rel = entry["path"]
            src = stage_dir / rel
            dst = HOME / rel
            if not src.is_file():
                raise FileNotFoundError(rel)
            if entry.get("sha256") and _sha256(src) != entry["sha256"]:
                raise ValueError(f"{rel} 校验失败")
            if dst.is_file():
                bak = backup_dir / rel
                bak.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bak)
            _atomic_copy(src, dst)
            applied.append(rel)
    except Exception as exc:
        logger.exception("[自更新] 启动应用失败，开始回滚")
        for rel in applied:
            bak = backup_dir / rel
            try:
                if bak.is_file():
                    _atomic_copy(bak, HOME / rel)
            except Exception:
                logger.exception("[自更新] 回滚 %s 失败", rel)
        state["state"] = "failed"
        state["error"] = str(exc)
        state["failed_at"] = int(time.time() * 1000)
        _save_state(state)
        return {"applied": 0, "error": str(exc), "rolled_back": applied}

    state["state"] = "done"
    state["cold_applied_at"] = int(time.time() * 1000)
    state["cold_applied"] = applied
    _save_state(state)
    logger.info("[自更新] 启动时应用了 %d 个后端文件：%s", len(applied), ", ".join(applied))
    return {"applied": len(applied), "files": applied, "build": build}
