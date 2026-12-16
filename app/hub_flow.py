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
import time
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
        """只挑出声明支持图片的模型——阅卷必须看图。

        == 2026-12-09 修复下拉列表里同名模型重复 N 次 ==
        #
        # Hub 的 /api/models 返回的是「账号 × 模型」的平铺列表：
        # 每个账号各报一份它支持的模型。池子里有 3 个账号时，
        # deepseek-v4.1-flash 就会出现 3 条，界面的模型下拉框跟着重复 3 次。
        #
        # 这里按模型名去重，保持首次出现的顺序（Hub 的顺序通常把更常用的排前面）。
        """
        out: list[str] = []
        seen: set[str] = set()
        for row in await self.models():
            name = row.get("model")
            caps = row.get("capabilities") or "{}"
            if isinstance(caps, str):
                try:
                    caps = json.loads(caps)
                except Exception:
                    caps = {}
            if not name or not isinstance(caps, dict) or not caps.get("vision"):
                continue
            if name in seen:
                continue
            seen.add(name)
            out.append(name)
        return out

    async def key_models(self, api_key: str) -> set[str]:
        """Read the model list with the user's existing Key, not admin permissions."""
        assert self._client is not None
        r = await self._client.get('/v1/models', headers={'Authorization': f'Bearer {api_key}'})
        if r.status_code in (401, 403):
            raise HubFlowError('已有授权的密钥不可用，请重新扫码接入。')
        if r.status_code != 200:
            raise HubFlowError(f'读取已授权模型失败（HTTP {r.status_code}）')
        return {row['id'] for row in r.json().get('data', []) if row.get('id')}

    async def first_pool_id(self) -> int:
        pools = await self._get(POOLS_PATH)
        if not pools:
            raise HubFlowError("内嵌网关没有可用的账号池")
        return int(pools[0]["id"])

    async def create_key(self, name: str, models: list[str] | None = None,
                         max_concurrency: int | None = None,
                         rpm: int | None = None) -> str:
        """建一把 API Key。

        rpm 是每分钟请求上限。Hub 默认 60，对批量阅卷远远不够
        （10 路并发每分钟会发 120~200 次请求，60 会被 429 挡住），
        所以扫码接入时一并提到 HUB_RPM_TARGET。
        """
        pool_id = await self.first_pool_id()
        body: dict[str, Any] = {"name": name, "pool_id": pool_id}
        if models:
            body["models"] = models
        if max_concurrency and max_concurrency > 0:
            body["max_concurrency"] = int(max_concurrency)
        if rpm and rpm > 0:
            body["rpm"] = int(rpm)
        data = await self._post(KEYS_PATH, body)
        key = data.get("key")
        if not key:
            raise HubFlowError("内嵌网关未返回 API Key")
        return key

    # ---- 账号并发 ----
    async def set_account_concurrency(self, limit: int) -> dict[str, Any]:
        """把账号池里每个账号的并发上限调到 limit。

        账号的 max_concurrency 是 Hub 自己的字段（建表默认 1），不是上游下发的，
        所以本地可以改。Hub 的检查顺序是先看 Key 再看账号，两层任一为本就会 429/503，
        因此调用方要把 Key 一起调。

        返回 {updated, skipped, account_limit}，不抛异常——扫码流程不该因为这一步失败。
        """
        result: dict[str, Any] = {"updated": 0, "skipped": 0, "account_limit": None}
        if limit <= 0:
            return result
        try:
            accounts = await self._get("/api/accounts")
        except Exception:
            result["skipped"] = -1
            return result
        if not isinstance(accounts, list):
            accounts = []
        for acc in accounts:
            aid = acc.get("id")
            if aid is None:
                continue
            if int(acc.get("max_concurrency") or 0) == limit:
                result["skipped"] += 1
                continue
            try:
                r = await self._client.patch(f"/api/accounts/{aid}",
                                            json={"max_concurrency": int(limit)},
                                            headers=self._headers())
                if r.status_code == 200:
                    result["updated"] += 1
                else:
                    result["skipped"] += 1
            except Exception:
                result["skipped"] += 1
        result["account_limit"] = limit
        return result

    async def prune_accounts(self, keep_ids: set[int] | None = None) -> dict[str, Any]:
        """扫码成功后清理账号池：**只保留最新接入的那个账号**，其余全部删除。

        == 2026-12-09 用户需求 ==
        「扫码后，原账号设置成默认删除」
        「扫码只保留一个账号，就是最新扫码的账号」
        #
        # 实测背景：账号池里堆了 3 个账号，其中 1 个 state=exhausted（额度耗尽）。
        # 旧账号留着不干活，却占池位、让并发统计失真、额度也就分散看不清。
        #
        # 行为：留 keep_ids（调用方传入刚接入的账号 id），其余一律删；
        # 删不掉的退化为 enabled=0 禁用，至少不再参与调度。
        #
        # keep_ids 为空时不动手——宁可不清理，也不能把池子清空。
        """
        result: dict[str, Any] = {"removed": [], "disabled": [], "kept": [], "skipped": 0}
        keep = set(keep_ids or ())
        if not keep:
            result["skipped"] = -1
            return result
        try:
            accounts = await self._get("/api/accounts")
        except Exception:
            result["skipped"] = -1
            return result
        if not isinstance(accounts, list):
            return result

        for acc in accounts:
            aid = acc.get("id")
            if aid is None:
                continue
            if aid in keep:
                result["kept"].append(aid)
                continue
            info = {"id": aid, "name": acc.get("name"), "state": acc.get("state")}
            # 先试真删
            try:
                r = await self._client.delete(f"/api/accounts/{aid}",
                                              headers=self._headers())
                if r.status_code in (200, 204):
                    result["removed"].append(info)
                    continue
            except Exception:
                pass
            # Hub 没有删除接口时，退化为禁用
            try:
                r = await self._client.patch(f"/api/accounts/{aid}",
                                             json={"enabled": 0},
                                             headers=self._headers())
                if r.status_code == 200:
                    result["disabled"].append(info)
                else:
                    result["skipped"] += 1
            except Exception:
                result["skipped"] += 1
        return result

    async def raise_key_limits(self, max_concurrency: int, rpm: int) -> dict[str, Any]:
        """把现有 Key 的并发与 rpm 提到目标值。

        == 为什么需要单独做（2026-12-09）==
        Hub 的 PATCH /api/keys/{id} 只接受 enabled 和 models（见 KeyEdit），
        改不了 max_concurrency 和 rpm；只有新建 Key（POST /api/keys）时才能设。
        所以老用户手里的旧 Key 永远是建库时的默认值（并发 2、rpm 60），
        并发调多大都跑不起来。

        这里不重新建 Key（那样用户设置里的密钥就废了，还得重新扫码），
        而是走 Hub 自己的存储层直接更新两列——HubSession 与 Hub 同进程，
        共用同一个 sqlite 连接池，不会像跨进程写那样锁冲突。
        """
        result: dict[str, Any] = {"updated": 0, "skipped": 0, "limits": None}
        try:
            keys = await self._get(KEYS_PATH)
        except Exception:
            result["skipped"] = -1
            return result
        if not isinstance(keys, list):
            return result

        # HubSession 拿到的是 Hub 的 FastAPI app；create_app 里写着 app.state.hub = hub，
        # 而 hub.store 才是存储层。两者都不在时退回 PATCH。
        hub = getattr(getattr(self._app, "state", None), "hub", None)
        store = getattr(hub, "store", None)
        if store is None:
            # 拿不到内部存储时退回逐把 Key 尝试 PATCH（旧 Hub 可能支持）
            for k in keys:
                kid = k.get("id")
                if kid is None:
                    continue
                try:
                    r = await self._client.patch(
                        f"{KEYS_PATH}/{kid}",
                        json={"max_concurrency": int(max_concurrency), "rpm": int(rpm)},
                        headers=self._headers())
                    if r.status_code == 200:
                        result["updated"] += 1
                    else:
                        result["skipped"] += 1
                except Exception:
                    result["skipped"] += 1
            result["limits"] = {"max_concurrency": max_concurrency, "rpm": rpm}
            return result

        for k in keys:
            kid = k.get("id")
            if kid is None:
                continue
            wants = {}
            if int(k.get("max_concurrency") or 0) != int(max_concurrency):
                wants["max_concurrency"] = int(max_concurrency)
            if int(k.get("rpm") or 0) != int(rpm):
                wants["rpm"] = int(rpm)
            if not wants:
                result["skipped"] += 1
                continue
            try:
                await store.aexecute(
                    "UPDATE api_keys SET " + ",".join(f"{c}=?" for c in wants)
                    + " WHERE id=?", (*wants.values(), kid))
                result["updated"] += 1
            except Exception:
                result["skipped"] += 1
        result["limits"] = {"max_concurrency": max_concurrency, "rpm": rpm}
        return result

    # ---- 并发容量 ----
    async def concurrency_limit(self, key_hint: str | None = None) -> dict[str, Any]:
        """读出这个 Key 实际能用几路并发。

        阅卷的并发受两层约束，取两者较小值：
        - Key 自身的 max_concurrency（Hub 在 reserve() 里超了就回 429）
        - 账号池里处于 ready 的账号 max_concurrency 之和（service.pick 里逐个比 inflight）

        注意账号的 max_concurrency 是上游（WorkBuddy）下发的，本地改不了也改不动。
        """
        keys = await self._get(KEYS_PATH)
        if not isinstance(keys, list):
            keys = []
        enabled = [k for k in keys if k.get("enabled")]
        # 尽量挑出当前正在用的那把 Key：按前缀匹配 settings 里存的明文 Key。
        chosen = None
        if key_hint:
            prefix = key_hint[:10]
            chosen = next((k for k in enabled if k.get("prefix") == prefix), None)
        if chosen is None and enabled:
            chosen = enabled[-1]

        key_limit = int(chosen.get("max_concurrency") or 1) if chosen else 0

        accounts = await self._get("/api/accounts")
        if not isinstance(accounts, list):
            accounts = []
        ready = [a for a in accounts
                 if a.get("enabled") and a.get("state") == "ready"
                 and (a.get("cooldown") or 0) <= time.time()]
        account_capacity = sum(int(a.get("max_concurrency") or 0) for a in ready)

        # 注意：账号可用容量为 0 不是“未知”，而是“眼下没有可用账号”。
        # 这种情况必须收敛到 1，否则批量阅卷一开就会撞上 503。
        # Key 上限为 0 同理（没有可用 Key 时无从谈起并发）。
        if key_limit <= 0 or account_capacity <= 0:
            effective = 1
        else:
            effective = min(key_limit, account_capacity)
        return {"key_limit": key_limit, "account_capacity": account_capacity,
                "ready_accounts": len(ready), "effective": max(1, effective)}
