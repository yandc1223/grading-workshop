"""全局配置与路径。所有运行期数据落在 grader/data 下，便于整盘拷贝。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

APP_VERSION = "2.1.7"
APP_USER_MODEL_ID = "Yandongchen.GradingWorkshop"
APP_CREDIT = "由严东晨设计，AGPL-3.0 开源"
APP_PRODUCT_NAME = "阅卷工坊 · 全智能自动阅卷系统"
APP_WINDOW_TITLE = APP_PRODUCT_NAME
COMPACT_VIEWPORT = (432, 576)  # Web content size in logical pixels.
COMPACT_WINDOW = (COMPACT_VIEWPORT[0] + 16, COMPACT_VIEWPORT[1] + 46)  # Launch estimate with window frame.

FROZEN = getattr(sys, "frozen", False)

if FROZEN:
    # 打包后：只读资源在 _MEIPASS，可写数据放 exe 同级，保证 U 盘可移植
    APP_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    RUN_ROOT = Path(sys.executable).resolve().parent
else:
    APP_ROOT = Path(__file__).resolve().parent.parent
    RUN_ROOT = APP_ROOT

BASE_DIR = APP_ROOT
WEB_DIR = APP_ROOT / "web"
DATA_DIR = RUN_ROOT / "data"
PROJECTS_DIR = DATA_DIR / "projects"
SETTINGS_FILE = DATA_DIR / "settings.json"

for d in (DATA_DIR, PROJECTS_DIR):
    d.mkdir(parents=True, exist_ok=True)

DEFAULT_SETTINGS = {
    "model": {
        "base_url": "http://127.0.0.1:11434/v1",
        "api_key": "local",
        "model": "qwen3-vl:8b",
        "timeout": 180,
        "concurrency": 2,
        "temperature": 0.2,
        "max_tokens": 4096,
    },
    "grading": {
        "review_threshold": 0.5,
        "dpi": 200,
    },
    "rpa": {
        "countdown": 3,
        "submit_key": "enter",
        "score_pos": None,
        "submit_pos": None,
        "answer_rect": None,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_settings() -> dict:
    if SETTINGS_FILE.exists():
        try:
            user = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except Exception:
            user = {}
        return _deep_merge(DEFAULT_SETTINGS, user)
    return json.loads(json.dumps(DEFAULT_SETTINGS))


def save_settings(patch: dict) -> dict:
    cur = load_settings()
    merged = _deep_merge(cur, patch)
    text = json.dumps(merged, ensure_ascii=False, indent=2)
    with NamedTemporaryFile(dir=SETTINGS_FILE.parent, delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        staged.write_text(text, encoding="utf-8")
        staged.replace(SETTINGS_FILE)
    finally:
        staged.unlink(missing_ok=True)
    return merged


def model_ready() -> bool:
    """本地模型是否可达（用于前端提示，不做硬性拦截）。"""
    s = load_settings()["model"]
    return bool(s.get("base_url"))


def env_flag(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}
