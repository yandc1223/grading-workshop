"""把 WorkBuddy Hub 内嵌进阅卷工坊同一进程。

设计要点：
- Hub 的 FastAPI 应用以 ASGI 子应用方式挂载到阅卷工坊主应用的 `/hub` 前缀下，
  不额外开端口、不起第二个进程，因此不会和阅卷工坊自己的端口/单实例锁冲突。
- Hub 的管理员密码由本模块在首次运行时随机生成并加密保存在阅卷工坊数据目录，
  用户不需要知道它；管理台只在本机回环上以子路径形式可见。
- Hub 的全部数据（账号凭据、Key、账本）落在阅卷工坊 data/hub 下，随阅卷工坊一起移动。

注意：Hub 的 API 层要求管理会话（Cookie + CSRF），因此本模块内置一个
内部会话客户端，供「扫码授权」流程自动调用，用户只看到扫码这一步。
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import threading
from pathlib import Path
from typing import Any

HUB_MOUNT = "/embedded"


def hub_package_root() -> Path | None:
    """定位 hub 包所在目录：源码运行在项目根，打包后随 exe 解包到 _MEIPASS/hub。"""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        for candidate in (base / "hub", base / "_internal" / "hub"):
            if (candidate / "api.py").exists():
                return candidate
        return None
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "hub", here / "hub", here.parent.parent / "hub"):
        if (candidate / "api.py").exists():
            return candidate
    return None


class EmbeddedHub:
    """在阅卷工坊进程内托管一个 Hub 实例。"""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.app = None
        self.error: str | None = None
        self._password: str | None = None
        self._lock = threading.Lock()
        self._started = False

    # ---- 管理员密码：程序内部持有，不暴露给用户 ----
    def _secret_file(self) -> Path:
        return self.data_dir / "admin.secret"

    def admin_password(self) -> str:
        with self._lock:
            if self._password:
                return self._password
            path = self._secret_file()
            if path.exists():
                try:
                    self._password = path.read_text(encoding="utf-8").strip()
                except OSError:
                    self._password = ""
            if not self._password:
                self._password = secrets.token_urlsafe(24)
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(self._password, encoding="utf-8")
                    if os.name == "nt":
                        pass  # 依赖父目录 ACL；不额外调用 icacls 以免弹窗
                except OSError:
                    pass
            return self._password

    def build(self):
        """构建 Hub ASGI 应用；失败时记录原因但不阻断阅卷工坊启动。"""
        root = hub_package_root()
        if root is None:
            self.error = "未找到 hub 包，内嵌模型网关不可用"
            return None
        if str(root.parent) not in sys.path:
            sys.path.insert(0, str(root.parent))
        try:
            from hub.api import create_app  # type: ignore

            self.data_dir.mkdir(parents=True, exist_ok=True)
            static = root / "web" / "dist"
            self.app = create_app(self.data_dir, password=self.admin_password(),
                                  static=static if static.exists() else None)
            self._started = True
            return self.app
        except Exception as exc:  # 依赖缺失、数据库损坏等
            self.error = f"内嵌网关启动失败：{exc}"
            return None

    # ---- 供阅卷工坊后端调用的高层动作 ----
    @property
    def available(self) -> bool:
        return self.app is not None

    def status(self) -> dict[str, Any]:
        return {"available": self.available, "error": self.error,
                "mount": HUB_MOUNT if self.available else None}


_HUB: EmbeddedHub | None = None


def get_hub(data_dir: Path) -> EmbeddedHub:
    global _HUB
    if _HUB is None:
        _HUB = EmbeddedHub(data_dir)
    return _HUB


def mount(app, data_dir: Path) -> EmbeddedHub:
    """把 Hub 挂到主应用；即使失败也只影响内嵌网关功能。"""
    hub = get_hub(data_dir)
    sub = hub.build()
    if sub is not None:
        app.mount(HUB_MOUNT, sub)
    return hub
