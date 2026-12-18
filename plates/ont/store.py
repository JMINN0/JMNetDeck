#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""光猫功能的本地偏好存储。

只写本地偏好（开关、手动类型覆盖），不写光猫配置。
文件放在 data/ont/，整个 data/ 已经在 .gitignore 里。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict

_HERE = Path(__file__).resolve()
_PROJECT_ROOT = _HERE.parent.parent.parent
DATA_DIR = Path(os.environ.get("JM_ONT_DATA_DIR") or (_PROJECT_ROOT / "data" / "ont"))

SETTINGS_FILE = DATA_DIR / "settings.json"
OVERRIDES_FILE = DATA_DIR / "overrides.json"

DEFAULT_SETTINGS: Dict[str, Any] = {
    "enabled": True,
    "probe_gateway": True,
    "show_suspect": False,
}

_SETTINGS_LOCK = threading.Lock()
_OVERRIDES_LOCK = threading.Lock()


def _ensure_dir():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def _load_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, type(default)):
                return raw
    except Exception:
        pass
    return default


def _save_json_atomic(path: Path, data: Any) -> bool:
    _ensure_dir()
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".ont-", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        if tmp:
            try:
                os.unlink(tmp)
            except Exception:
                pass
        return False


def load_settings() -> Dict[str, Any]:
    with _SETTINGS_LOCK:
        raw = _load_json(SETTINGS_FILE, {})
    out = dict(DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        for key in DEFAULT_SETTINGS:
            if key in raw:
                out[key] = bool(raw[key])
    return out


def save_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    """只接受已知的布尔开关，其他键忽略。"""
    with _SETTINGS_LOCK:
        raw = _load_json(SETTINGS_FILE, {})
        if not isinstance(raw, dict):
            raw = {}
        data = dict(DEFAULT_SETTINGS)
        for key in DEFAULT_SETTINGS:
            if key in raw:
                data[key] = bool(raw[key])
        for key in DEFAULT_SETTINGS:
            if key in (patch or {}):
                data[key] = bool(patch[key])
        data["schema"] = "jm.ont.settings/1"
        _save_json_atomic(SETTINGS_FILE, data)
    return load_settings()


def _override_key(mac: str = "", ip: str = "") -> str:
    m = (mac or "").strip().lower().replace("-", ":")
    if m and m not in ("未知", "unknown", "未知mac"):
        return m
    return "ip:" + (ip or "").strip()


def load_overrides() -> Dict[str, Any]:
    with _OVERRIDES_LOCK:
        raw = _load_json(OVERRIDES_FILE, {})
    return raw if isinstance(raw, dict) else {}


def get_override(mac: str = "", ip: str = "") -> str:
    key = _override_key(mac, ip)
    rec = load_overrides().get(key)
    if isinstance(rec, dict):
        return str(rec.get("type") or "")
    return ""


def set_override(mac: str = "", ip: str = "", type_: str = "auto") -> bool:
    """type_: ont / router / auto（auto 表示删除覆盖）。"""
    key = _override_key(mac, ip)
    if not key or key == "ip:":
        return False
    with _OVERRIDES_LOCK:
        data = _load_json(OVERRIDES_FILE, {})
        if not isinstance(data, dict):
            data = {}
        data["schema"] = "jm.ont.overrides/1"
        if type_ == "auto":
            data.pop(key, None)
        else:
            data[key] = {"type": type_, "ip": ip or "", "mac": mac or ""}
        return _save_json_atomic(OVERRIDES_FILE, data)
