"""扫码授权流程：在阅卷工坊内部完成「扫码 → 建 Key → 写模型设置」。

为什么需要这一层：
Hub 的管理接口要求管理会话（Cookie + CSRF），普通用户不该知道管理员密码。
本模块在进程内直接调用 Hub 的 ASGI 应用（不经网络），用程序内部持有的
管理员密码建立会话，替用户完成原本要在管理台点四次的操作。

安全边界：
- 全程只访问 127.0.0.1 上本进程内的应用，不对外暴露；
- 管理员密码由 embedded_hub 生成并存于阅卷工坊 data 目录；
- 只读取「模型目录」和「新建 Key」，不读取任何账号凭据明文。
"""
from __future__ import annotations

import json
from typing import Any

import httpx

LOGIN_PATH = "/api/login"
OAUTH_START = "/api/oauth/start"
OAUTH_POLL = "/api/oauth/{lid}/poll"
KEYS_PATH = "/api/keys"
MODELS_PATH = "/api/models"
POOLS_PATH = "/api/pools"


class HubFlowError(RuntimeError):
    pass


class HubSession:
    """用 httpx.ASGITransport 直接驱动内嵌 Hub，不占网络端口。"""

    def __init__(self, hub_app, password: str):
        self._app = hub_app
        self._password = password
        self._client: httpx.AsyncClient | None = None
        self._csrf: str | None = None

    async def __aenter__(self) -> "HubSession":
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self._app),
            # Hub 校验 Host 头，只接受回环主机名；这里必须伪装成 127.0.0.1。
            base_url="http://127.0.0.1",
            timeout=30,
        )
        await self.login()
        return self

    async def __aexit__(self, *exc) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def login(self) -> None:
        assert self._client is not None
        r = await self._client.post(LOGIN_PATH, json={"password": self._password})
        if r.status_code != 200:
            raise HubFlowError(f"内嵌网关登录失败（HTTP {r.status_code}）")
        self._csrf = r.json().get("csrf")
        if not self._csrf:
            raise HubFlowError("内嵌网关未返回会话令牌")

    def _headers(self) -> dict[str, str]:
        return {"x-csrf-token": self._csrf or ""}

    async def _get(self, path: str) -> Any:
        assert self._client is not None
        r = await self._client.get(path)
        if r.status_code != 200:
            raise HubFlowError(f"{path} 返回 HTTP {r.status_code}")
        return r.json()

    async def _post(self, path: str, payload: dict | None = None) -> Any:
        assert self._client is not None
        r = await self._client.post(path, json=payload or {}, headers=self._headers())
        if r.status_code != 200:
            detail = ""
            try:
                detail = r.json().get("error", {}).get("message", "")
            except Exception:
                detail = r.text[:200]
            raise HubFlowError(f"{path} 返回 HTTP {r.status_code}：{detail}")
        return r.json()

    # ---- 业务动作 ----
    async def start_oauth(self) -> dict:
        return await self._post(OAUTH_START)

    async def poll_oauth(self, login_id: str) -> dict:
        return await self._post(OAUTH_POLL.format(lid=login_id))

    async def models(self) -> list[dict]:
        data = await self._get(MODELS_PATH)
        return data.get("models") or []

    async def vision_models(self) -> list[str]:
        """只挑出声明支持图片的模型——阅卷必须看图。"""
        out: list[str] = []
        for row in await self.models():
            name = row.get("model")
            caps = row.get("capabilities") or "{}"
            if isinstance(caps, str):
                try:
                    caps = json.loads(caps)
                except Exception:
                    caps = {}
            if name and isinstance(caps, dict) and caps.get("vision"):
                out.append(name)
        return out

    async def first_pool_id(self) -> int:
        pools = await self._get(POOLS_PATH)
        if not pools:
            raise HubFlowError("内嵌网关没有可用的账号池")
        return int(pools[0]["id"])

    async def create_key(self, name: str, models: list[str] | None = None) -> str:
        pool_id = await self.first_pool_id()
        body: dict[str, Any] = {"name": name, "pool_id": pool_id}
        if models:
            body["models"] = models
        data = await self._post(KEYS_PATH, body)
        key = data.get("key")
        if not key:
            raise HubFlowError("内嵌网关未返回 API Key")
        return key
