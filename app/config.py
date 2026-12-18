"""全局配置与路径。所有运行期数据落在 grader/data 下，便于整盘拷贝。"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile

APP_VERSION = "4.1.11"
APP_USER_MODEL_ID = "Yandongchen.GradingWorkshop"
APP_CREDIT = "由严东晨设计，仅供学习交流"
APP_WINDOW_TITLE = f"阅卷工坊 · {APP_CREDIT}"

# 扫码接入时，把内置 Hub 的账号并发上限与 API Key 并发上限一并提到这个值。
# 依据：Hub 建表时 accounts.max_concurrency 默认 1、api_keys.max_concurrency 默认 2，
# 这两层任一为本就会限制批量阅卷并发。实测 Hub 对 2 路并发完全放行；
# 更高值虽也被 Hub 放行，但上游是否接受未经经验证，故保守取 2。
HUB_CONCURRENCY_TARGET = 24
# 扫码接入时同时把 API Key 的每分钟请求上限提到这个值。
#
# == 为什么必须一起调（2026-12-09）==
# Hub 除了并发数，还有一层 rpm 限速（默认 60 次/分钟）。
# 实测：一路并发下每题约 3~5 秒，一分钟约发 12~20 次；
# 32 路就是每分钟 400~650 次，60 的 rpm 会先于并发数把请求挡住
# （返回 429「API Key 速率限制」），并发数调再大也快不起来。
# 这里按「32 路 × 每分钟约 60 次」留充足量。
HUB_RPM_TARGET = 1800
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

# 源码模式下允许把可写数据目录指到别处，避免测试运行污染仓库里的 data/
# （内含 hub.db、admin.secret、vault.key 等会变动的运行期文件）。
# 打包运行不受影响：没有设置该变量时行为与原来完全一致。
_override = os.environ.get("GRADER_DATA_DIR", "").strip()

BASE_DIR = APP_ROOT
DATA_DIR = Path(_override) if _override else RUN_ROOT / "data"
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
        "concurrency": 24,
        "temperature": 0.2,
        "max_tokens": 4096,
    },
    "grading": {
        # 双评两次判分的**绝对分差**达到此值就提示复核（与分度值无关）。
        # 判据在 grading.py：`gap >= review_threshold`。
        #
        # == 2026-12-09 从 0.5 改为 4.0（用户要求「差 4 分再报」）==
        # 旧语义是 `gap > 0.5 × 分度值`，即分度值 1 时差 1 分就报，过于敏感；
        # 两次判分本来就有正常波动，20 分的题判 18/19 很常见，
        # 却会被标成「双评待复核」，复核队列被无意义地塞满。
        "review_threshold": 4.0,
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
    # Read-modify-write must be serial across the Qt bridge's worker threads.
    # Without this lock two settings saves can overwrite each other, or replace
    # the same destination concurrently and surface WinError 5.
    with _SETTINGS_LOCK:
        cur = load_settings()
        merged = _deep_merge(cur, patch)
        text = json.dumps(merged, ensure_ascii=False, indent=2)
        with NamedTemporaryFile(dir=SETTINGS_FILE.parent, delete=False) as tmp:
            staged = Path(tmp.name)
        try:
            staged.write_text(text, encoding="utf-8")
            for attempt in range(5):
                try:
                    staged.replace(SETTINGS_FILE)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    import time
                    time.sleep(.02 * (attempt + 1))
        finally:
            staged.unlink(missing_ok=True)
        return merged


_SETTINGS_LOCK = threading.RLock()


def model_ready() -> bool:
    """本地模型是否可达（用于前端提示，不做硬性拦截）。"""
    s = load_settings()["model"]
    return bool(s.get("base_url"))


def env_flag(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}
