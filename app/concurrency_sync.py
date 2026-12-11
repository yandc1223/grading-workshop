"""把模型设置里的并发数与内嵌 Hub 的实际容量对齐。

为什么需要这个模块：
本地批量阅卷按 `model.concurrency` 并发发请求。但内嵌 Hub 对每个 API Key 有
`max_concurrency` 上限（默认 2），对每个账号也有 `max_concurrency`（WorkBuddy
下发的，通常是 1）。用户把模型设置里的并发数调到超过 Hub 允许值时，多出来的
请求会被 Hub 拒掉——账号池层面表现为 503「没有满足模型能力、余额、状态和并发
要求的账号」，Key 层面表现为 429「API Key 并发已满」。批量阅卷因此整体失败。

所以并发数不该由用户自由填写，应由 Hub 的真实容量决定：
- 能读到容量 → 写成 min(Key 上限, 账号可用容量之和)
- 读不到（未授权、Hub 不可用、异常）→ 退回 1，宁慢不错
"""
from __future__ import annotations

from typing import Any

SAFE_FALLBACK = 1


async def probe_capacity(hub: Any, hub_session: Any, api_key: str | None) -> dict:
    """读取 Hub 的并发容量。失败时返回 fallback，不抛异常。"""
    result = {"key_limit": 0, "account_capacity": 0, "ready_accounts": 0,
              "effective": SAFE_FALLBACK, "source": "fallback", "error": None}
    if hub is None or not getattr(hub, "available", False):
        result["error"] = "内嵌网关不可用"
        return result
    try:
        async with hub_session(hub.app, hub.admin_password()) as s:
            info = await s.concurrency_limit(api_key)
    except Exception as exc:
        result["error"] = str(exc)
        return result
    result.update({k: info[k] for k in ("key_limit", "account_capacity", "ready_accounts", "effective")
                   if k in info})
    result["source"] = "hub"
    return result


def is_unauthorized(capacity: dict) -> bool:
    """Hub 可用，但一根账号、一把 Key 都没有——即用户还没完成扫码接入。

    这种情况和「已授权但账号挂了」必须区分开：
    - 已授权但账号不可用：真实容量就是 1，应该收敛到 1，否则会超发被拒
    - 完全未授权：容量为 0 只是因为还没配，此时不该拿 0 去覆盖默认值，
      否则新装用户开一次设置页就把并发从默认的 2 打回 1
    """
    if capacity.get("source") != "hub":
        return False
    return int(capacity.get("key_limit") or 0) <= 0 and int(capacity.get("account_capacity") or 0) <= 0


def apply_to_settings(load, save, capacity: dict) -> dict:
    """把容量写进 settings.model.concurrency，同时写进当前激活的 profile。

    load/save 由调用方传入（app.config.load_settings / save_settings），
    避免本模块反向依赖 app.config 造成循环导入。
    """
    # 完全未授权时不写盘，保留现有值（新装的是 DEFAULT_SETTINGS 里的默认值）。
    if is_unauthorized(capacity):
        current = load()
        keep = int((current.get("model") or {}).get("concurrency") or SAFE_FALLBACK)
        return {"concurrency": keep, "changed": False, "skipped": "尚未完成扫码接入，保持现有并发设置"}

    want = int(capacity.get("effective") or SAFE_FALLBACK)
    want = max(1, min(want, 100))
    current = load()
    model = dict(current.get("model") or {})
    changed = model.get("concurrency") != want
    model["concurrency"] = want

    patch: dict[str, Any] = {"model": model}
    active = current.get("active_model_profile")
    profiles = current.get("model_profiles") or []
    if active and isinstance(profiles, list):
        new_profiles = []
        for p in profiles:
            if isinstance(p, dict) and p.get("id") == active and isinstance(p.get("model"), dict):
                pm = dict(p["model"])
                if pm.get("concurrency") != want:
                    pm["concurrency"] = want
                    changed = True
                p = {**p, "model": pm}
            new_profiles.append(p)
        patch["model_profiles"] = new_profiles

    if changed:
        save(patch)
    return {"concurrency": want, "changed": changed}
