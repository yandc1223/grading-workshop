"""阅卷工坊 · Qt 客户端本地业务接口。"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import filecmp
import json
import math
import os
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from html import escape
from tempfile import NamedTemporaryFile, TemporaryDirectory, mkdtemp
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, StrictInt

from . import answer_generate, answer_import, answer_key, bubble, card_layout, card_pairing, concurrency_sync, docx_import, docx_table, embedded_hub, grading, hub_flow, local_scores, pdfops, report, roster, store
from .card_alignment import CardAlignment, match_exam_page, template_page
from .desktop_layout import router as desktop_router
from .rpa_batch import router as rpa_router, stop_for_shutdown
from .rubric_chat import router as rubric_chat_router
from .config import (APP_VERSION, APP_WINDOW_TITLE, DATA_DIR, HUB_CONCURRENCY_TARGET,
                     HUB_RPM_TARGET,
                     load_settings, save_settings)
from .llm import ModelClient
from .schemas import ProjectMeta, Question, ResultItem

LOCAL_ONLY = True
_TASKS: set[asyncio.Task] = set()
# 答案解析导入的草稿缓存：token -> (项目 id, 草稿列表, 过期时间)
# == 为什么需要缓存（2026-12-07）==
# 用户要求 ② 也提供草稿核对。若「确认」时重新解析文档，模型每次结果不同
# （实测同一文档连续调用返回 3~4 个草稿、题号还会变），
# 用户核对的内容与实际写入的就不是同一份。
# 因此草稿阶段把结果存进内存，确认时按 token 取回，**不再解析、不再调模型**。
_IMPORT_DRAFTS: dict[str, tuple[str, list[dict], float]] = {}
_IMPORT_DRAFT_TTL = 3600.0
# 阅卷工坊自身服务地址；扫码成功后写回的 base_url 必须指向本进程。
HOST_FOR_CLIENT = f"127.0.0.1:{os.environ.get('GRADER_PORT', '8765')}"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # == 启动时把旧 Key 的并发与 rpm 对齐到当前目标值（2026-12-09）==
    #
    # Hub 的 PATCH /api/keys 改不了 max_concurrency / rpm，只有新建时才设得上。
    # 于是老用户手里的 Key 永远停在建库默认值（并发 2、rpm 60），
    # 把默认并发调到 20 也对他们无效——必须在启动时主动更新一次。
    #
    # 放在启动而不是每次扫码：老用户不重新扫码也能受益。
    # 失败只影响这一个优化项，不影响阅卷主流程，所以全部吞掉异常。
    try:
        if EMBEDDED.available:
            async with hub_flow.HubSession(EMBEDDED.app, EMBEDDED.admin_password()) as s:
                # 账号并发也一起提上来：Key 提了但账号仍是旧值时，
                # effective = min(Key, 账号之和) 仍会被账号卡住（实测正是如此）。
                await s.set_account_concurrency(HUB_CONCURRENCY_TARGET)
                await s.raise_key_limits(HUB_CONCURRENCY_TARGET, HUB_RPM_TARGET)
    except Exception:
        pass
    yield
    tasks = tuple(_TASKS)
    for task in tasks:
        task.cancel()
    await asyncio.gather(stop_for_shutdown(), *tasks, return_exceptions=True)


app = FastAPI(title="阅卷工坊", version=APP_VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)

# 内嵌 WorkBuddy Hub：同进程托管，不额外占端口。失败只影响该功能，不影响阅卷。
EMBEDDED = embedded_hub.mount(app, DATA_DIR / "hub")


@app.exception_handler(store.ResultsReadError)
async def unreadable_results(request, exc):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


def _project(pid: str) -> ProjectMeta:
    try:
        return store.load_project(pid)
    except FileNotFoundError:
        raise HTTPException(404, "项目不存在")


def _area_order(area):
    """答题卡确认列表的排序键：先按题号，再按版面位置。

    原先只按 bbox 纵坐标排，得到的是「版面从上到下」的顺序。
    但一张答题卡的两面常常并排在一页里（左侧第1页、右侧第2页），
    于是纵向排序会给出「27、1、26、28」这种看起来乱序的结果。
    用户核对时是按题号看的，所以以题号为主键；同题号（跨页续答）再按页面与纵坐标。
    """
    relative = area.bbox[1]
    return (area.index, relative)


@app.get("/api/health")
async def health():
    client = ModelClient()
    return {"ok": True, "version": APP_VERSION, "model": {"model": client.model},
            "mode": client.mode, "mock": client.mock}


@app.get("/api/settings")
async def get_settings():
    return await asyncio.to_thread(load_settings)


@app.post("/api/settings")
async def post_settings(patch: dict = Body(...)):
    model = patch.get("model", {})
    if not isinstance(model, dict):
        raise HTTPException(422, "模型设置必须是对象。")
    if "concurrency" in model:
        value = model["concurrency"]
        if type(value) is not int or not 1 <= value <= 32:
            raise HTTPException(422, "并发数须为 1 到 32 的整数。")
    return await asyncio.to_thread(save_settings, patch)


@app.get("/api/model/ping")
async def model_ping():
    client = ModelClient()
    return {**await client.ping(), "model": client.model, "mock": client.mock}


# ---------------- 内嵌 Hub：扫码授权 ----------------

@app.get("/api/hub/status")
async def hub_status():
    """内嵌网关是否可用；不可用时前端隐藏扫码入口并给出原因。"""
    info = EMBEDDED.status()
    if info["available"]:
        try:
            async with hub_flow.HubSession(EMBEDDED.app, EMBEDDED.admin_password()) as s:
                info["vision_models"] = await s.vision_models()
        except Exception as exc:
            info["vision_models"] = []
            info["probe_error"] = str(exc)
    return info


@app.post("/api/hub/oauth/start")
async def hub_oauth_start():
    """向用户展示官方授权二维码。"""
    if not EMBEDDED.available:
        raise HTTPException(503, EMBEDDED.error or "内嵌网关不可用")
    try:
        async with hub_flow.HubSession(EMBEDDED.app, EMBEDDED.admin_password()) as s:
            # 记下扫码前已有的账号 id：扫码完成后靠差集判断哪个是新接入的，
            # 用来实现「扫码后只保留最新账号」。
            try:
                existed = await s._get("/api/accounts")
                before = {int(a["id"]) for a in existed
                          if isinstance(a, dict) and a.get("id") is not None}
            except Exception:
                before = set()
            data = await s.start_oauth()
    except hub_flow.HubFlowError as exc:
        raise HTTPException(502, str(exc))
    _HUB_LOGIN["id"] = data.get("login_id")
    _HUB_LOGIN["before"] = before
    return {"login_id": data.get("login_id"), "qr": data.get("qr"),
            "expires_in": data.get("expires_in", 600)}


_HUB_LOGIN: dict[str, Any] = {}


def _is_workbuddy_model(model: dict) -> bool:
    if not model.get('api_key'):
        return False
    try:
        url = urlsplit(model.get('base_url') or '')
        return (url.scheme == 'http' and url.hostname in ('127.0.0.1', 'localhost', '::1')
                and url.path.rstrip('/') == f'{embedded_hub.HUB_MOUNT}/v1')
    except ValueError:
        return False


def _workbuddy_key(settings: dict) -> str:
    key = (settings.get('workbuddy') or {}).get('api_key')
    if key:
        return key
    # 旧版本只把授权写进当前模型/配置，不要求已经扫码的用户重扫。
    candidates = [settings['model'], *((p.get('model') or {}) for p in settings.get('model_profiles', []))]
    return next((m['api_key'] for m in candidates if _is_workbuddy_model(m)), '')


def _activate_workbuddy_model(settings: dict, key: str, name: str) -> dict:
    profiles = list(settings.get('model_profiles') or [])
    old_id = settings.get('active_model_profile')
    active = settings['model']
    previous = next((p for p in profiles if p.get('id') == 'workbuddy'), {})
    if old_id and _is_workbuddy_model(active) and not previous:
        previous = next((p for p in profiles if p.get('id') == old_id), {})
    if not previous:
        old_key = _workbuddy_key(settings)
        previous = next((p for p in profiles if _is_workbuddy_model(p.get('model') or {})
                         and p['model']['api_key'] == old_key), {})
    profile_id = previous.get('id') or 'workbuddy'
    model = {**(active if _is_workbuddy_model(active) else previous.get('model', active)),
             'base_url': f'http://{HOST_FOR_CLIENT}{embedded_hub.HUB_MOUNT}/v1',
             'api_key': key, 'model': name}
    profile = {'id': profile_id, 'name': '', 'model': model}
    if previous:
        profiles[profiles.index(previous)] = profile
    else:
        profiles.append(profile)
    return save_settings({'model': model, 'model_profiles': profiles,
                          'active_model_profile': profile_id, 'workbuddy': {'api_key': key}})


async def _workbuddy_models(key: str) -> list[str]:
    if not EMBEDDED.available:
        raise HTTPException(503, EMBEDDED.error or '内嵌网关不可用')
    try:
        async with hub_flow.HubSession(EMBEDDED.app, EMBEDDED.admin_password()) as session:
            allowed = await session.key_models(key)
            return [name for name in await session.vision_models() if name in allowed]
    except hub_flow.HubFlowError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get('/api/hub/model-choice')
async def workbuddy_model_choices():
    settings = load_settings()
    key = _workbuddy_key(settings)
    if not key:
        return {'authorized': False, 'models': [], 'active': ''}
    models = await _workbuddy_models(key)
    active = settings['model']
    return {'authorized': True, 'models': models,
            'active': active['model'] if _is_workbuddy_model(active) and active['api_key'] == key else ''}


@app.post('/api/hub/model-choice')
async def workbuddy_select_model(payload: dict = Body(...)):
    key = _workbuddy_key(load_settings())
    if not key:
        raise HTTPException(409, '请先扫码接入 WorkBuddy。')
    name = payload.get('model')
    if not isinstance(name, str) or name not in await _workbuddy_models(key):
        raise HTTPException(422, '此模型不在当前授权的视觉模型列表中。请刷新列表后重试。')
    settings = load_settings()
    if _workbuddy_key(settings) != key:
        raise HTTPException(409, 'WorkBuddy 授权已更新，请刷新模型列表后重试。')
    return _activate_workbuddy_model(settings, key, name)


@app.post("/api/hub/oauth/poll")
async def hub_oauth_poll(payload: dict = Body(default={})):
    """轮询授权结果；成功后自动建 Key 并写入模型设置。"""
    if not EMBEDDED.available:
        raise HTTPException(503, EMBEDDED.error or "内嵌网关不可用")
    login_id = payload.get("login_id") or _HUB_LOGIN.get("id")
    if not login_id:
        raise HTTPException(400, "授权会话不存在，请重新获取二维码")
    try:
        async with hub_flow.HubSession(EMBEDDED.app, EMBEDDED.admin_password()) as s:
            result = await s.poll_oauth(login_id)
            if not result.get("done"):
                return {"done": False}
            # 先把账号并发上限提上来，再建 Key 并把 Key 上限设成同一个值。
            # Hub 检查并发时 Key 与账号两层都要过，任何一层为低值都会卡住批量阅卷。
            account_sync = await s.set_account_concurrency(HUB_CONCURRENCY_TARGET)
            # == 2026-12-09 用户需求：扫码后只保留最新接入的这个账号 ==
            #
            # 判断「哪个是新账号」：扫码开始前先记下池子里已有的 id（_HUB_LOGIN["before"]），
            # 扫码后再取一次，多出来的那个就是刚接入的。
            # poll_oauth 的响应里没有稳定的账号 id 字段，不能依赖它。
            try:
                accounts_now = await s._get("/api/accounts")
            except Exception:
                accounts_now = []
            now_ids = {int(a["id"]) for a in accounts_now
                       if isinstance(a, dict) and a.get("id") is not None}
            new_ids = now_ids - set(_HUB_LOGIN.get("before") or ())
            if new_ids:
                prune = await s.prune_accounts(keep_ids=new_ids)
            else:
                # 识别不出新账号时不动手，避免把整个池子清空
                prune = {"skipped": -1,
                         "reason": "未识别到新接入的账号，已跳过清理"}
            models = await s.vision_models()
            # 只把视觉模型列进 Key 白名单：阅卷必须能看图，避免用户选到纯文本模型。
            key = await s.create_key("阅卷工坊", models or None,
                                     max_concurrency=HUB_CONCURRENCY_TARGET,
                                     rpm=HUB_RPM_TARGET)
            # 顺手把历史遗留的旧 Key 也提到同样的并发与 rpm
            key_limits = await s.raise_key_limits(HUB_CONCURRENCY_TARGET, HUB_RPM_TARGET)
    except hub_flow.HubFlowError as exc:
        raise HTTPException(502, str(exc))
    base_url = f"http://{HOST_FOR_CLIENT}{embedded_hub.HUB_MOUNT}/v1"
    selected = next((name for name in models if name != 'auto'), models[0] if models else '')
    if selected:
        _activate_workbuddy_model(load_settings(), key, selected)
    else:
        save_settings({'workbuddy': {'api_key': key}})
    # 授权刚完成，顺手把并发数对齐到 Hub 的真实容量。
    capacity = await concurrency_sync.probe_capacity(EMBEDDED, hub_flow.HubSession, key)
    if selected:
        concurrency_sync.apply_to_settings(load_settings, save_settings, capacity)
    saved = load_settings()
    return {"done": True, "models": models, "key": key,
             "base_url": base_url, "model": selected, "settings": saved,
            "concurrency": capacity, "account_sync": account_sync,
            "account_prune": prune}


@app.post("/api/model/ping")
async def test_model_settings(payload: dict = Body(...)):
    return await ModelClient({name: payload[name] for name in ("base_url", "api_key", "model")
                              if name in payload}).ping()


@app.get("/api/hub/usage")
async def hub_usage():
    """查看当前授权账号的余额与今日用量（给界面上的“额度”提示用）。"""
    if not EMBEDDED.available:
        return {"available": False, "error": EMBEDDED.error}
    try:
        async with hub_flow.HubSession(EMBEDDED.app, EMBEDDED.admin_password()) as s:
            summary = await s._get("/api/summary")
            accounts = await s._get("/api/accounts")
    except Exception as exc:
        return {"available": False, "error": str(exc)}
    ready = [a for a in accounts if a.get("state") == "ready"]
    return {"available": True,
            "accounts": len(accounts), "ready": len(ready),
            "balance_micro": summary.get("balance_micro"),
            "last24h": summary.get("last24h")}


@app.get("/api/hub/concurrency")
async def hub_concurrency():
    """当前 Hub 允许多少路并发，以及模型设置里的并发数是否偏大。

    只读：不改设置，供前端在设置页显示提示。
    """
    settings = load_settings()
    api_key = (settings.get("model") or {}).get("api_key")
    capacity = await concurrency_sync.probe_capacity(EMBEDDED, hub_flow.HubSession, api_key)
    configured = int((settings.get("model") or {}).get("concurrency") or 1)
    capacity["configured"] = configured
    # 尚未扫码接入时容量为 0 只表示“还没配”，不是“实际只有 1 路”，因此不报不匹配。
    capacity["unauthorized"] = concurrency_sync.is_unauthorized(capacity)
    capacity["mismatch"] = (not capacity["unauthorized"]) and configured > capacity["effective"]
    return capacity


@app.post("/api/hub/concurrency/sync")
async def hub_concurrency_sync():
    """把模型设置里的并发数对齐到 Hub 的真实容量。"""
    settings = load_settings()
    api_key = (settings.get("model") or {}).get("api_key")
    capacity = await concurrency_sync.probe_capacity(EMBEDDED, hub_flow.HubSession, api_key)
    applied = concurrency_sync.apply_to_settings(load_settings, save_settings, capacity)
    return {**capacity, **applied}


@app.get("/api/projects")
async def list_projects():
    return await asyncio.to_thread(store.list_projects)


@app.post("/api/projects")
async def create_project(payload: dict = Body(...)):
    # create_project 会立即落盘，先确认所有数值都能用于建项。
    try:
        if any(isinstance(payload.get(k), bool) for k in ("full_score", "step", "pages_per_student")):
            raise ValueError
        full_score = float(payload.get("full_score", 10))
        step = float(payload.get("step", 1))
        pages = payload.get("pages_per_student", 1)
        if isinstance(pages, float) and not pages.is_integer():
            raise ValueError
        pages = int(pages)
        if pages < 1 or not all(math.isfinite(v) and v > 0 for v in (full_score, step)):
            raise ValueError
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(422, "满分和步长须为有限正数，每份页数须为正整数。") from exc
    q = Question(index=1, title="第1题", full_score=full_score, step=step)
    meta = store.create_project(
        name=(payload.get("name") or "未命名阅卷").strip(),
        grade=payload.get("grade") or "高三",
        subject=payload.get("subject") or "语文",
        question_type=payload.get("question_type") or "作文题",
    )
    meta.pages_per_student = pages
    # == 2026-12-11 按用户要求：逐份定位作答区默认关闭 ==
    #
    # 用户原话：「把逐份识别答题区域，在任何情况下都默认关闭，或者直接删掉，
    # 这个会影响识别精度」。
    #
    # 背景：逐份定位是**每份卷子都让模型重新猜一次作答区**。
    # 实测同一张图连续识别 3 次，模型给出的题号集合都不一样
    # （[1,26,27] / [1,26,27] / [1,26,27,28]），定位框位置也随之漂移。
    # 而一旦用「自动识别答题区域」得到过区域，它会覆盖成固定区域使用；
    # 逐份定位再猜一遍只会引入新的偏差。
    #
    # 所以新建项目不再默认打开它。需要时用户可以在界面上手动勾选。
    #
    # 注意：**不影响识别考生姓名**。姓名识别有独立路径
    # （grading.py 里 `auto_layout=False 且 identify_student=True` 那条），
    # 关掉逐份定位后成绩表照样能显示真实姓名。
    meta.auto_layout = False
    meta.questions = [q]
    store.save_project(meta)
    return meta


@app.get("/api/projects/{pid}")
async def get_project(pid: str):
    def work():
        p = _project(pid)
        return {
            "project": p,
            "job": grading.get_job(pid).model_dump(),
            "paper_url": f"/api/projects/{pid}/paper.pdf" if p.paper_file else None,
        }
    return await asyncio.to_thread(work)


@app.put("/api/projects/{pid}")
async def update_project(pid: str, payload: dict = Body(...)):
    # == 2026-12-10 修正（验收者 vf-257）：项目改名也要走版本校验 ==
    #
    # 它实测：配对等待页指纹时，PUT 项目改名返回 200；随后配对也 200，
    # 名称却被恢复成旧值 —— 因为配对用的是操作开始时的快照，
    # 中间别人改的名字被它整体覆盖。
    #
    # 现在：改名也纳入同一把提交锁和版本校验。
    # 客户端可传 revision（它读到的版本）；不传则按当前最新提交（保持旧行为）。
    _expected = payload.get("revision") if isinstance(payload.get("revision"), dict) else None
    # == 2026-12-10 修正（验收者 vf-258）：必须用 asyncio.Lock，不能用 threading.RLock ==
    # 原因见 _commit_guard 的说明：FastAPI 单事件循环线程 + RLock 可重入 = 没锁。
    async with _commit_guard(pid) as guard:
        if grading.get_job(pid).running and any(
                key in payload for key in ("questions", "question_type", "pages_per_student",
                                           "grade", "subject", "auto_layout", "identify_student")):
            raise HTTPException(409, "批阅进行中，请先停止任务再修改批阅设置。")
        if _expected is not None:
            _now = store.project_revision(pid)
            if not store.revisions_equal(_expected, _now):
                raise HTTPException(
                    409,
                    "项目在别处已被修改，请刷新后重试（本次修改未生效）。")
        return await guard.run(_update_project_body, pid, payload)


def _update_project_body(pid: str, payload: dict):
    p = _project(pid)
    previous_pages = p.pages_per_student
    if isinstance(payload.get("auto_layout"), bool):
        p.auto_layout = payload["auto_layout"]
    if isinstance(payload.get("identify_student"), bool):
        p.identify_student = payload["identify_student"]
    for k in ("name", "grade", "subject", "question_type", "pages_per_student"):
        if k in payload and payload[k] is not None:
            setattr(p, k, payload[k])
    if "questions" in payload and isinstance(payload["questions"], list):
        try:
            p.questions = [Question(**q) for q in payload["questions"]]
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, "题目或作答区域格式不正确。") from exc
        if len({q.id for q in p.questions}) != len(p.questions) or any(not q.id.strip() for q in p.questions):
            raise HTTPException(422, "题目标识为空或重复，无法区分关联成绩。")
        if any(q.id in p.deleted_question_ids for q in p.questions):
            raise HTTPException(409, "题目已删除，请重新打开考试后编辑")
    p.pages_per_student = max(1, int(p.pages_per_student))
    if p.pages_per_student != previous_pages:
        # == 2026-12-10 修正（验收者 vf-259，E4）：改组前先看有没有依赖旧分组的数据 ==
        #
        # 它实测：项目编辑把每份 2 页改成 3 页，凭证和指纹都没变，
        # 旧凭证确认返回 200，006666 被写到新分组的 index 1 —— 错绑。
        #
        # 它给的修法：「所有改变卷组边界的入口都应使旧凭证失效；
        #              已有身份或成绩时，还要**拒绝直接改组**，
        #              或在显式配对中重新绑定，不能只递增版本而继续沿用旧索引。」
        #
        # 现在：有成绩或已确认身份 -> 拒绝，让用户走「重新配对」这条明确路径。
        _has_results = False
        try:
            _has_results = bool(store.load_results(pid))
        except Exception:
            _has_results = True          # 读不出来就当有，保守拒绝
        _has_ident = False
        try:
            _has_ident = bool(store.load_identities(pid))
        except Exception:
            _has_ident = True
        if _has_results or _has_ident:
            raise HTTPException(
                409,
                "这个考试已经有成绩或已确认的考生信息，不能直接改每份页数。"
                "请用「重新归类」重新绑定每份卷子的页，再核对考生信息。")
        for question in p.questions:
            question.page_regions.clear()
            question.template_page = None
        p.confirmed_sheet_keys = []
        p.group_version = int(getattr(p, "group_version", 0) or 0) + 1
    if isinstance(payload.get("questions"), list):
        for q in p.questions:
            if (not 1 <= q.index <= 999 or not 1 <= q.sub_count <= 100
                    or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                               and math.isfinite(v) and v > 0 for v in (q.full_score, q.step))
                    or q.step > q.full_score):
                raise HTTPException(422, f"第 {q.index} 题：题号应为 1–999，小题数应为 1–100，满分和分度值须为正数，且分度值不能大于满分。")
            if q.bubble:
                try:
                    bubble.BubbleOptions.model_validate(q.bubble)
                except ValueError as exc:
                    raise HTTPException(422, f"第 {q.index} 题填涂设置无效：{exc}") from exc
            # regions 页码相对每份卷，page_regions 的键则为 PDF 绝对页码。
            if (any(not 0 <= r.page < p.pages_per_student for r in q.regions)
                    or any(i < 0 or (p.page_count and i >= p.page_count) for i in q.page_regions)):
                raise HTTPException(422, f"第 {q.index} 题作答区域页码超出范围。")
            for r in (*q.regions, *q.page_regions.values()):
                if not (0 <= r.x < r.x + r.w <= 1 + 1e-9 and 0 <= r.y < r.y + r.h <= 1 + 1e-9):
                    raise HTTPException(422, f"第 {q.index} 题作答区域须在页面内，且宽高必须大于零。")
    store.save_project(p)
    return p


@app.delete("/api/projects/{pid}")
async def delete_project(pid: str):
    def work():
        _project(pid)
        if grading.get_job(pid).running:
            raise HTTPException(409, "批阅进行中，请先停止任务")
        store.delete_project(pid)
        grading.JOB.pop(pid, None)
        return {"ok": True}
    async with _commit_guard(pid) as guard:
        return await guard.run(work)


@app.delete("/api/projects/{pid}/questions/{qid}")
async def delete_question(pid: str, qid: str):
    def work():
        p = _project(pid)
        if grading.get_job(pid).running:
            raise HTTPException(409, "批阅进行中，请先停止任务")
        if qid in p.deleted_question_ids:
            return {"ok": True}
        if not any(q.id == qid for q in p.questions):
            raise HTTPException(404, "题目不存在")
        p.questions = [q for q in p.questions if q.id != qid]
        p.deleted_question_ids.append(qid)
        store.save_project(p)
        grading.JOB.pop(pid, None)
        return {"ok": True}
    async with _commit_guard(pid) as guard:
        return await guard.run(work)


@app.post("/api/projects/{pid}/paper")
async def upload_paper(pid: str, file: UploadFile, force: bool = Query(default=False)):
    # == 2026-12-10（验收者 vf-257）：换卷也纳入同一把跨入口锁 ==
    #
    # 它指出「换卷、批阅落盘不共用」锁，配对等待期间换卷会互相覆盖。
    # _import_paper 是同步函数，所以直接用 commit_lock 包住即可；
    # 上传本身耗时（读文件、转 PDF），建议调用方先完成 IO 再进锁，
    # 但这里必须保证「读快照 → 写盘」整段不被打断，所以整段包起来。
    def _run():
        p = _project(pid)
        if not (file.filename or "").lower().endswith(".pdf"):
            raise HTTPException(400, "请上传 PDF 文件")

        def write_pdf(path: Path) -> None:
            with path.open("wb") as target:
                shutil.copyfileobj(file.file, target)

        return _import_paper(p, write_pdf, force=force)

    # == 2026-12-10 修正（验收者 vf-258）：改用 asyncio.Lock 统一 ==
    #
    # 原来用 `with store.commit_lock`（threading.RLock）跨 await 持有 ——
    # 同一事件循环线程里其它请求可以重入，等于没锁。
    # 现在统一走 _commit_guard（纯 asyncio.Lock），
    # 等待 to_thread 期间锁仍持有，其它协程排队。
    async with _commit_guard(pid) as guard:
        return await guard.run(_run)


@app.post("/api/projects/{pid}/photos")
async def upload_photos(pid: str, files: list[UploadFile], force: bool = Query(default=False)):
    def _run():
        p = _project(pid)
        return _import_paper(
            p, lambda path: pdfops.photos_to_pdf([f.file for f in files], path),
            force=force)

    async with _commit_guard(pid) as guard:
        return await guard.run(_run)


# ---------------- 试卷 / 答案 / AI 生成答案 ----------------
# 用户需求：本地阅卷里加三个按钮
#   1) 上传试卷         → 保存题干文件，供按钮 3 推导答案
#   2) 上传答案解析     → 提取现成答案与评分规则（权威来源）
#   3) AI生成答案并写入评分规则 → 依据按钮 1 的试卷推导；按钮 2 用过则禁用

@app.post("/api/projects/{pid}/exam")
async def upload_exam(pid: str, file: UploadFile):
    """按钮 1：上传试卷（题干），供 AI 推导答案用。

    与 /paper（答题卡）分开存放：答题卡是学生作答的载体，
    试卷是印有题干的材料，两者可以是不同文件。
    """
    # Parsing Word/PDF/image is CPU-bound; keep it off the API event loop.
    raw = await asyncio.to_thread(file.file.read)
    name = (file.filename or "").lower()
    supported = (name.endswith(".pdf") or name.endswith(".docx")
                 or name.endswith(".doc") or name.endswith((".jpg", ".jpeg", ".png")))
    if not supported:
        raise HTTPException(400, "请上传 PDF、Word（.docx）或图片")
    def work():
        return _save_exam(pid, name, raw)
    async with _commit_guard(pid) as guard:
        return await guard.run(work)


def _save_exam(pid: str, name: str, raw: bytes):
    p = _project(pid)
    directory = store.project_dir(pid)
    target = directory / "exam.pdf"
    try:
        if not raw:
            raise ValueError("文件为空")
        if name.endswith((".docx", ".doc")):
            # 用户更常拿到的是 Word 版试卷，这里转成 PDF 再进识别链路
            try:
                raw = docx_import.docx_to_pdf(raw)
            except docx_import.DocxError as exc:
                raise ValueError(str(exc))
            target.write_bytes(raw)
            pages = pdfops.page_count(target)
        elif name.endswith(".pdf"):
            with TemporaryDirectory(dir=directory) as tmp:
                staged = Path(tmp) / "exam.pdf"
                staged.write_bytes(raw)
                pages = pdfops.page_count(staged)
                if pages < 1:
                    raise ValueError("试卷没有可读取的页面")
                staged.replace(target)
        else:
            pdfops.photos_to_pdf([io.BytesIO(raw)], target)
            pages = pdfops.page_count(target)
    except Exception as exc:
        raise HTTPException(400, f"试卷读取失败：{exc}")
    p.exam_file = str(target)
    if not p.paper_file:
        # 还没传答题卡时，允许先用试卷当作答载体，保证能走通识别流程
        pass
    store.save_project(p)
    return {"ok": True, "pages": pages, "file": str(target)}


@app.post("/api/projects/{pid}/region-check")
async def region_check(pid: str, payload: dict = Body(default={})):
    """让模型核对指定区域的覆盖情况，供验收脚本与界面使用。

    为什么要独立接口：
      单纯用像素几何判断「框是否完整覆盖作答区」不可靠 ——
      标题、题号行、作答行在不同版式下几何特征互相重叠，
      实测调了 10 版阈值，每版都是按住这头翘起那头。
      语义层面的判断（这行字属于本题吗）交给模型，几何只做硬校验。

    payload 可传 areas 覆盖默认区域；不传则用项目里已保存的区域。
    返回 ok / issues / hint。
    """
    from . import layout_check

    def prepare():
        p = _project(pid)
        page = int(payload.get("page", 0) or 0)
        areas = payload.get("areas")
        if not isinstance(areas, list) or not areas:
            areas = []
            for q in p.questions:
                rg = q.page_regions.get(page) if q.page_regions else None
                if rg is None:
                    rg = next((r for r in q.regions if r.page == page), None)
                if rg is None:
                    continue
                areas.append({"index": q.index,
                              "bbox": [round(rg.x * 1000, 1), round(rg.y * 1000, 1),
                                       round((rg.x + rg.w) * 1000, 1),
                                       round((rg.y + rg.h) * 1000, 1)]})
        if not areas:
            raise HTTPException(400, "没有可核对的区域")
        for area in areas:
            box = area.get("bbox") if isinstance(area, dict) else None
            if not (isinstance(box, list) and len(box) == 4
                    and all(type(v) in (int, float) for v in box)
                    and 0 <= box[0] < box[2] <= 1000 and 0 <= box[1] < box[3] <= 1000):
                raise HTTPException(422, "作答区域须使用 0–1000 范围内的左、上、右、下坐标，且宽高必须大于零。")
        return p, page, areas
    p, page, areas = await asyncio.to_thread(prepare)

    try:
        image = await asyncio.to_thread(pdfops.render_page_png, p.paper_file, page, 145)
    except Exception as exc:
        raise HTTPException(400, f"无法渲染页面：{exc}")

    client = ModelClient()
    try:
        result = await layout_check.check_areas(client, image, areas)
    except Exception as exc:
        raise HTTPException(502, f"自检失败：{exc}")

    return {"ok": result.ok,
            "issues": result.issues,
            "hint": result.hint,
            "checked": len(areas)}


@app.get("/api/projects/{pid}/answer-state")
async def answer_state(pid: str):
    """答案来源在确认写入后锁定；仍可继续手动编辑题干和规则。"""
    def work():
        p = _project(pid)
        has_exam = bool(p.exam_file and Path(p.exam_file).exists())
        if p.answer_source == "document":
            reason = "已使用上传的答案，不能再由 AI 生成答案。"
        else:
            reason = "" if has_exam else "请先点击「② 上传试卷」。"
        return {"answer_source": p.answer_source, "has_exam": has_exam,
                "ai_generate_enabled": not reason, "reason": reason}
    return await asyncio.to_thread(work)


def _draft_warnings(draft, q, *, others: dict[int, str] | None = None) -> list[str]:
    """草稿的自动体检项，供人工核对时参考。

    验收者 verifier31/32 实测的几类污染，这里做机器能判的部分：
      · 题干里混入参考答案（对应「参考答案被拼进题干」）
      · 题干过短（可能只有标题，缺材料/设问）
      · 规则里出现「不可评」「无法」这类把评分规则变成空壳的表述
      · **串题**：本题的答案/规则与另一题高度重合（verifier32 实测的 Q31(2) 事故）
    """
    warns: list[str] = []
    prompt = (getattr(draft, "prompt", "") or "").strip()
    rubric = (getattr(draft, "rubric", "") or "").strip()
    reference = (getattr(draft, "reference", "") or "").strip()

    if prompt and len(prompt) < 60:
        warns.append(f"题干只有 {len(prompt)} 字，可能缺材料或设问")
    # 题干混答案：题干里出现了「参考答案」字样，或与 reference 大段重合
    if prompt and ("参考答案" in prompt or "答案：" in prompt):
        warns.append("题干里疑似混入了参考答案")
    if not rubric:
        warns.append("没有生成评分规则")
    else:
        dead = [w for w in ("不可评", "无法执行扣分", "无法执行", "各0分", "合计0分")
                if w in rubric]
        if dead:
            warns.append(f"评分规则含「{'、'.join(dead)}」这类不可用表述，不能直接用于批阅")
    if not reference:
        warns.append("没有生成参考答案")

    # == 串题检测（2026-12-07，verifier32/33 实测事故驱动）==
    #
    # 事故：试卷 Q31(2) 是「日期分布作图（2分）」，答案文档该行空白；
    # 模型补全时串到了下一题的「冷暖气团箭头各1分，雨区1分，共3分」。
    #
    # == round57 修正两个缺陷 ==
    #   1) others 原来是 {题号: 文本}，reference 与 rubric 同题号互相覆盖，
    #      导致传进来的多半是空值 -> 永不报警。现在按字段分开传。
    #   2) 原来只用 `a in b` 包含判断，两题共享「同一段评分描述」但整段文本
    #      不同（题号/前缀不同）时命中不了。改为：**包含 或 相似度超阈值**。
    #
    # 相似度用「公共子串占比」的粗算：把长文本按句/分号切开，
    # 统计有多少片段在另一题里也出现。足够抓「整段照搬」这种明显串题。
    if others:
        for field_name, text, pool_key in (
                ("参考答案", reference, "reference"),
                ("评分规则", rubric, "rubric"),
        ):
            if not text or len(text) < 12:
                continue
            pool = others.get(pool_key) or {}
            for other_idx, other_text in pool.items():
                if other_idx == q.index or not other_text:
                    continue
                other = other_text.strip()
                if len(other) < 12:
                    continue
                if _looks_copied(text.strip(), other):
                    warns.append(
                        f"{field_name}与第 {other_idx} 题的内容高度重合，疑似串题")
                    break
    return warns


def _looks_copied(a: str, b: str) -> bool:
    """判断两段文本是否「高度重合」（用于串题检测）。

    == round58：修掉通用说明导致的误报 ==
    #
    # 实测（verifier34）：两题各加一句通用说明
    #   「作图时请使用图例标注并保持图面清晰」
    # 就被判「疑似串题」——这是误报，这类套话本来就该在多题出现。
    #
    # 根因：round57 加的「≥12 字公共子串」判据太宽，一条通用句子就够了。
    #
    # 现在的判据（更严格，只抓「整段照搬」）：
    #   1) 一方完全包含另一方，且被包含的一方长度 >= 30 字
    #      （太短的包含可能只是引用了同一句套话）
    #   2) 按分号/句号切成片段后，**≥60% 的片段重合且至少 3 段**
    #      （要求多段同时重合，单句套话不会满足）
    #
    # 不再使用「任意 12 字子串」这种宽松判据。
    """
    if not a or not b:
        return False
    a, b = a.strip(), b.strip()
    if not a or not b:
        return False

    # ① 整段包含，且被包含的一方足够长
    if a in b and len(a) >= 30:
        return True
    if b in a and len(b) >= 30:
        return True

    # ② 多片段重合
    def pieces(t: str) -> list[str]:
        raw = re.split(r"[；;。\n]", t)
        return [p.strip() for p in raw if len(p.strip()) >= 12]

    pa, pb = pieces(a), pieces(b)
    if len(pa) < 3 or len(pb) < 3:
        return False
    set_b = set(pb)
    shared = [p for p in pa if p in set_b]
    return len(shared) >= 3 and len(shared) / len(pa) >= 0.6


def _draft_index(value) -> int:
    if isinstance(value, str) and value.strip().isdecimal() and len(value.strip()) <= 5:
        value = int(value)
    if type(value) is not int or not 1 <= value <= 999:
        raise HTTPException(400, "草稿题号应为 1–999 的整数。")
    return value


def _check_draft_targets(p, selected: set[int]) -> None:
    # 不同页可以有相同题号，但按题号确认的答案不能自动套到多道题上。
    for index in selected:
        if sum(q.index == index for q in p.questions) != 1:
            raise HTTPException(400, f"第 {index} 题不存在或题号重复，请先核对题号。")


def _save_confirmed_drafts(p, payload: dict, only: set[int] | None) -> dict:
    """把用户核对并提交的草稿内容写入项目，**不调用任何模型**。

    请求体里 `drafts` 是前端在草稿阶段拿到、用户核对/编辑后的内容：
        [{"index": 26, "prompt": "...", "reference": "...", "rubric": "..."}, ...]

    只有 index 出现在 `only` 里的题会被写入（未给 only 则写全部）。
    写入前做最低限度的完整性校验，拒绝明显空壳的内容。
    """
    drafts = payload.get("drafts")
    if not isinstance(drafts, list) or not drafts:
        raise HTTPException(
            400, "缺少要写入的草稿内容。请先生成草稿、核对后再提交。")

    by_index: dict[int, dict] = {}
    for item in drafts:
        if not isinstance(item, dict):
            raise HTTPException(400, "草稿格式不正确。")
        idx = _draft_index(item.get("index"))
        if idx in by_index:
            raise HTTPException(400, f"第 {idx} 题草稿重复，请核对后提交。")
        by_index[idx] = item
    _check_draft_targets(p, set(by_index))

    problems: list[str] = []
    questions = []
    applied = []
    for q in p.questions:
        if only is not None and q.index not in only:
            questions.append(q)
            continue
        item = by_index.get(q.index)
        if item is None:
            questions.append(q)
            continue

        # == round58：保存时**不能 strip**，否则会改变用户提交的文本 ==
        #
        # 实测（verifier34）：提交带边界留白的内容（开头 2 个空格、末尾 2 个换行），
        # 返回成功后回读只剩 26 字符（原 30 字符）——首尾被吃掉。
        # 用户的原文（尤其是缩进、分点换行）是有意义的，不能擅自裁掉。
        #
        # 因此：保存原样文本；只在判断「是否为空」时用 strip 后的结果。
        prompt_raw = str(item.get("prompt") or "")
        reference_raw = str(item.get("reference") or "")
        rubric_raw = str(item.get("rubric") or "")
        prompt_text = prompt_raw
        reference_text = reference_raw
        rubric_text = rubric_raw
        # 判空用 strip 后的值
        prompt_blank = not prompt_raw.strip()
        reference_blank = not reference_raw.strip()
        rubric_blank = not rubric_raw.strip()

        # 拒绝空壳：什么都没写就不算有效草稿
        if prompt_blank and reference_blank and rubric_blank:
            problems.append(f"第 {q.index} 题：草稿内容为空")
            questions.append(q)
            continue
        # 评分规则里出现「不可评」「各0分」这类空壳表述，不能写入正式配置
        if not rubric_blank and any(w in rubric_raw for w in
                                    ("不可评", "无法执行扣分", "各0分", "合计0分")):
            problems.append(
                f"第 {q.index} 题：评分规则含「不可评」这类不可用表述")

        changes = {}
        if not prompt_blank:
            changes["prompt"] = prompt_text
        if not reference_blank:
            changes["reference"] = reference_text
        if not rubric_blank:
            changes["rubric"] = rubric_text
        if changes:
            q = q.model_copy(update=changes)
            applied.append({"index": q.index,
                            "prompt": not prompt_blank,
                            "reference": not reference_blank,
                            "rubric": not rubric_blank})
        questions.append(q)

    if problems:
        # 有问题就不写，把问题原样返回，让用户改
        raise HTTPException(400, "以下草稿不能写入：" + "；".join(problems))
    if not applied:
        raise HTTPException(400, "没有可写入的题目（可能未勾选任何题）")

    p = p.model_copy(update={"questions": questions, "answer_source": "ai"})
    store.save_project(p)

    return {"ok": True, "mode": "confirmed", "applied": applied,
            "answer_source": "ai", "notice": "已按你核对的内容写入。"}


@app.post("/api/projects/{pid}/answer/generate")
async def generate_answers(pid: str, payload: dict = Body(default={})):
    """按钮 3：依据上传的试卷，由 AI 推导每题的答案与评分规则。

    == round51（用户选定方案 C，验收者 verifier31 建议）：默认不落库 ==

    实测教训：AI 直接覆盖正式评分规则已多次造成数据损坏。
      · Q28 被写成「各小问各0分，合计0分」
      · Q26 两套互相冲突的规则被拼在一起
      · Q27 reference 同时保存了错误的「约10%」和原卷答案 13.3%
    而这些内容一旦写入就被用于批卷，直接产生错误分数。

    因此改为**两段式**：
      1) 默认行为（不带 confirm）：只生成草稿并返回，**完全不改项目数据**
      2) 显式 confirm=true：才真正写回

    前端需要展示草稿让用户逐题核对，确认后再带 confirm 重发。
    在没有可信的人工核对之前，草稿绝不进入正式配置。
    """
    p = _project(pid)
    if p.answer_source == "document":
        raise HTTPException(409, "已使用上传的答案，不能再由 AI 生成答案。")
    if not p.exam_file or not Path(p.exam_file).exists():
        raise HTTPException(400, "请先点击「② 上传试卷」。")
    if grading.get_job(pid).running:
        raise HTTPException(409, "批阅进行中，请先停止任务")

    # == round56：确认时直接写入「用户核对过的那份内容」，不再重跑模型 ==
    #
    # 实测缺陷（verifier32 抓到）：旧实现 confirm 时**重新调用一次模型**，
    # 用户核对的是草稿 A，实际写入的是重新生成的 B，两者可能不同——
    # 等于核对白做，而且会引入用户没看过的内容。
    #
    # 现在改为两段式真正确认：
    #   1) 第一段 POST（不带 confirm）：后端调用模型生成草稿并返回，同时给每份
    #      草稿一次性 token（服务端缓存内容）
    #   2) 第二段 POST（带 confirm + drafts）：**按用户提交的内容原样写入**，
    #      只做完整性校验，**完全不调用模型**
    #
    # 严格解析 confirm：只接受布尔 true 或字符串 "true"，避免 "false" 被当成真。
    raw_confirm = payload.get("confirm")
    confirm = raw_confirm is True or (isinstance(raw_confirm, str)
                                      and raw_confirm.strip().lower() == "true")

    # 用户可只勾选部分题目写入；未提供则写入全部已生成的题
    only_raw = payload.get("only")
    only: set[int] | None = None
    if only_raw is not None:
        if not isinstance(only_raw, list):
            raise HTTPException(400, "请核对要写入的题号列表。")
        only = {_draft_index(x) for x in only_raw}

    # ---- 第二段：直接按提交的草稿内容写入，不调模型 ----
    if confirm:
        def confirm_drafts():
            current = _project(pid)
            if current != p or grading.get_job(pid).running:
                raise HTTPException(409, "项目已更新或正在批阅，请刷新后再提交。")
            return _save_confirmed_drafts(current, payload, only)
        async with _commit_guard(pid) as guard:
            return await guard.run(confirm_drafts)

    # ---- 第一段：生成草稿 ----
    # 让 answer_generate 用试卷文件读取；它读的是 project.paper_file，
    # 这里临时把 exam_file 挂上去，避免改动该模块的签名。
    patched = p.model_copy(update={"paper_file": p.exam_file,
                                   "page_count": pdfops.page_count(p.exam_file)})
    client = ModelClient()

    # == round52：优先走「文本层精确提取」，失败才退回视觉路径 ==
    #
    # 实测这份试卷 PDF 自带完整文本层（题干、表格、官方参考答案）。
    # 文本提取的分值与答案不会错，AI 只负责展开评分细则。
    # 扫描件没有文本层，此时返回 has_text_layer=False，再退回旧的视觉路径，
    # 并在结果里明确标注「不可靠，需逐项核对」。
    try:
        result = await answer_generate.generate_from_text_layer(patched, client)
    except Exception as exc:
        result = answer_generate.GenerateResult(path="vision")
        result.note = f"文本层提取失败：{exc}"

    if not result.answers:
        # 文本层路径没拿到内容（多半是扫描件），退回视觉路径
        try:
            vision = await answer_generate.generate_from_paper(patched, client)
            if vision.answers:
                vision.note = (result.note + " 已改用 AI 读图识别，"
                               "题干与答案可能不准确，请务必逐项核对。").strip()
                result = vision
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except Exception as exc:
            if not result.note:
                raise HTTPException(502, f"生成失败：{exc}")

    # == 先构建草稿（不改任何项目数据）==
    drafts = []
    point_warnings = []
    # 串题检测用：收集所有题的 reference/rubric，供逐题比对
    _all_refs = {i: (getattr(d, "reference", "") or "")
                 for i, d in (result.answers or {}).items()}
    _all_rubs = {i: (getattr(d, "rubric", "") or "")
                 for i, d in (result.answers or {}).items()}
    for q in p.questions:
        draft = result.answers.get(q.index)
        if draft is None:
            continue
        # == 2026-12-11 修正（验收者 vf-291 实测指出：只改了文本层，漏了视觉层）==
        #
        # 原来这里是：
        #     if from_text_layer:  用 draft.points_ok
        #     else:                ok_pts, why = check_rubric_points(...)  ← 旧正则
        #
        # 我上一版只把**文本层**生成改成了结构化分值，视觉路径仍然：
        #   1. 直接拿旧正则的结果当 API 的 points_ok
        #   2. 提示没有「可能不准」免责声明
        #   3. 即使 draft 带了合法结构化分值也**完全忽略**
        #
        # 验收者实测：HTTP 200、points_ok=false、无免责声明、旧正则调用 1 次，
        # 注入合法 [2,4] 也照旧。→ 兜底承诺三项全部违背。
        #
        # 现在：结构化分值优先，旧正则只在不具备结构化数据时兜底且不置 false。
        _units = getattr(draft, "score_units", None) or []
        if getattr(draft, "from_text_layer", False):
            ok_pts = bool(getattr(draft, "points_ok", True))
            why = getattr(draft, "points_reason", "") or ""
        elif _units:
            ok_pts, why = answer_generate.check_score_units(_units, q)
        elif draft.rubric:
            _ok_r, _why_r = answer_generate.check_rubric_points(draft.rubric, q)
            if _ok_r:
                ok_pts, why = True, ""
            else:
                # 文本提示只作为提示，**不置 ok_pts=False**，并明确免责
                ok_pts = True
                why = f"（自动提示，可能不准，请自行核对）{_why_r}"
        else:
            ok_pts, why = True, ""
        if not ok_pts:
            point_warnings.append(f"第 {q.index} 题：{why}")
        warns = list(getattr(draft, "warnings", []) or [])
        if not ok_pts and why and why not in warns:
            warns.append(why)
        # 串题检测：把其他题的内容传进去比对
        #
        # == round57：不能把 reference 和 rubric 按同一题号合并 ==
        #
        # 实测缺陷（verifier33 抓到）：原来写成
        #     others = {**refs, **rubs}
        # 同一题号下 rubric 会覆盖 reference；而 rubric 经常是空字符串，
        # 于是传给检测函数的全是空值，**永远比不出串题**。
        # 现在两者分开放，检测函数分别比对。
        others = {
            "reference": {i: t for i, t in _all_refs.items() if i != q.index},
            "rubric": {i: t for i, t in _all_rubs.items() if i != q.index},
        }
        warns.extend(_draft_warnings(draft, q, others=others))
        drafts.append({
            "index": q.index,
            "source_page": draft.source_page,
            # 关键：告诉用户这份草稿是「文本精确提取」还是「AI 读图」
            "from_text_layer": bool(getattr(draft, "from_text_layer", False)),
            "sub_points": getattr(draft, "sub_points", {}) or {},
            "prompt": draft.prompt,
            "reference": draft.reference,
            "rubric": draft.rubric,
            "unclear": draft.unclear,
            "points_ok": ok_pts,
            "points_reason": why,
            "warnings": warns,
        })

    if not confirm:
        # 未确认：只返回草稿，正式数据一字不改
        return {
            "ok": True,
            "mode": "draft",
            "drafts": drafts,
            "point_warnings": point_warnings,
            "missing": result.missing,
            "failed_pages": result.failed_pages,
            "skipped_choices": result.skipped_choices,
            "notice": ("以下为 AI 生成的**草稿**，尚未写入正式配置。"
                       "请逐题核对题干、参考答案与各小题分值（尤其分值必须与原卷一致），"
                       "确认无误后再提交。核对前这些内容不会用于批阅。"),
        }



@app.post("/api/projects/{pid}/answers/import")
async def import_answers(pid: str, files: list[UploadFile] | None = File(default=None),
                         confirm: bool = Form(default=False),
                         drafts: str = Form(default=""),
                         token: str = Form(default="")):
    """③ 上传答案：提取标准答案与评分规则供用户核对。"""
    p = _project(pid)
    if p.answer_source == "ai":
        raise HTTPException(409, "已使用 AI 生成答案，不能再上传答案。")
    if grading.get_job(pid).running:
        raise HTTPException(409, "批阅进行中，请先停止任务")

    files = files or []
    if not files:
        raise HTTPException(400, "请上传答案解析文件")

    payloads: list[tuple[str, bytes]] = []
    for f in files[:answer_import.MAX_PAGES]:
        raw = await asyncio.to_thread(f.file.read)
        if not raw:
            continue
        payloads.append((f.filename or "", raw))
    if not payloads:
        raise HTTPException(400, "上传的文件为空")

    try:
        pages = await asyncio.to_thread(answer_import.read_pages, payloads)
    except Exception as exc:
        raise HTTPException(400, f"文档读取失败：{exc}")

    # == round59：先用**确定性方式**从 docx 表格读选择题答案 ==
    #
    # 实测问题：答案解析 docx 里选择题答案在 Word 表格中，
    # docx_to_pdf 会把表格摊平，之后无论 AI 还是文本提取都无法配对
    # （实测导入返回 missing，答案键为空）。
    #
    # 验收者判断：「30 道 × 2 分，错一个键会让整批卷系统性误判，
    # 不能以『大体提对』为验收标准。」
    #
    # 因此这里直接读 XML 表格结构做行列配对——确定性、不经模型。
    # 结构不明确就**明确告诉用户读不出来**，请其手工录入，绝不猜。
    def extract_docx():
        keys: dict[int, dict] = {}
        notes: list[str] = []
        for q in p.questions:
            if (q.question_type or p.question_type) != bubble.QUESTION_TYPE:
                continue
            if not (1 <= q.sub_count <= 100):
                continue
            for fname, raw in payloads:
                if not docx_import.is_docx(fname):
                    continue
                got = docx_table.extract(
                    raw, start_index=q.index, sub_count=q.sub_count,
                    option_count=int((q.bubble or {}).get("option_count") or 4))
                if got.ok:
                    keys[q.index] = got.answers
                    notes.append(f"第 {q.index} 题：从表格读取到 {len(got.answers)} 个选择题答案")
                else:
                    notes.append(f"第 {q.index} 题：{got.reason}（需手工录入）")
                break
        return keys, notes
    table_keys, table_notes = await asyncio.to_thread(extract_docx)

    client = ModelClient()
    try:
        result = await answer_import.recognize(p, pages, client)
    except Exception as exc:
        raise HTTPException(502, f"解析失败：{exc}")

    # recognize 返回 {"rules":[{question_id,index,text,...}], "unmatched":[...], ...}
    rules = result.get("rules") or []
    unmatched = result.get("unmatched") or []
    failed_pages = result.get("failed_pages") or []
    # == round60：② 也改为两段式（先草稿、后确认）==
    #
    # 用户反馈：① 和 ③ 都会弹草稿层供核对，只有 ② 直接写入，
    # 想核对却没机会，导入错了只能重来。
    #
    # 现在 ② 的行为与 ③ 一致：
    #   不带 confirm -> 只返回草稿，**完全不改项目数据**
    #   带 confirm   -> 按提交的草稿内容原样写入，不再调模型
    #
    # 注意 fill_stem（题干补齐）与表格答案都在「确认后」才生效，
    # 保证草稿阶段项目数据一字不改。
    # confirm 通过查询参数传入（multipart 请求无法同时带 JSON body）

    # 组装草稿（含主观题字段、选择题答案、题干）
    draft_by_index: dict[int, dict] = {}
    for r in rules:
        idx = r.get("index")
        if idx is None:
            continue
        draft_by_index[idx] = {
            "index": idx,
            "prompt": r.get("prompt") or "",
            "reference": r.get("reference") or "",
            "rubric": r.get("text") or "",
        }
    for idx, keys in table_keys.items():
        item = draft_by_index.setdefault(
            idx, {"index": idx, "prompt": "", "reference": "", "rubric": ""})
        item["answer_key"] = ", ".join(keys[idx + i] for i in range(
            next((q.sub_count for q in p.questions if q.index == idx), len(keys))))

    # 题干缺失时用试卷文本层补（草稿阶段只填进草稿，不写项目）
    if p.exam_file and Path(p.exam_file).exists():
        try:
            from . import exam_text as _exam_text

            _ex = await asyncio.to_thread(_exam_text.extract, p.exam_file)
            if _ex.ok:
                for idx, item in draft_by_index.items():
                    if len((item.get("prompt") or "").strip()) >= 30:
                        continue
                    got = _ex.questions.get(idx)
                    if got and got.stem.strip():
                        item["prompt"] = got.stem
        except Exception:
            pass

    if not draft_by_index:
        reasons = "；".join(f"第 {u['index']} 题：{u['reason']}" for u in unmatched[:5])
        raise HTTPException(400, f"文档里没有找到可用的答案。{reasons}")

    if not confirm:
        # 草稿阶段：把结果存进内存缓存，返回 token；项目数据一字不改
        token = secrets.token_urlsafe(18)
        now = time.monotonic()
        for k in [k for k, v in _IMPORT_DRAFTS.items() if v[2] < now]:
            _IMPORT_DRAFTS.pop(k, None)
        drafts_sorted = sorted(draft_by_index.values(), key=lambda x: x["index"])
        # 留存解析时的题目，防止旧草稿写入后来复用该题号的新题或覆盖新答案。
        originals = {q.index: q for q in p.questions}
        cached_rows = [dict(row, _original=originals.get(row['index'])) for row in drafts_sorted]
        _IMPORT_DRAFTS[token] = (pid, cached_rows, now + _IMPORT_DRAFT_TTL)
        return {
            "ok": True,
            "mode": "draft",
            "token": token,
            "drafts": drafts_sorted,
            "missing": sorted({q.index for q in p.questions} - set(draft_by_index)),
            "unmatched": unmatched,
            "failed_pages": failed_pages,
            "table_notes": table_notes,
            "notice": ("以下是文档解析出来的草稿，尚未写入正式配置。"
                       "请逐题核对题干、参考答案、评分规则与选择题答案，"
                       "确认无误后再提交。核对前这些内容不会用于批阅。"),
        }



# == 选择题答案键：确定性录入 + 强制校验（2026-12-07）==
#
# 验收者 verifier31 的判断：
#   「30 道 × 2 分，错一个键会让同一小题在整批卷里被系统性误判，
#     不能以「大体提对」为验收标准。」
#
# 因此选择题答案**不交给 AI 提取**，改为：
#   1) 用户手工录入/粘贴，服务端做确定性解析（answer_key.parse）
#   2) 先返回预览 + 逐项校验结果，**不写库**
#   3) 用户确认后才写入；缺项、重复、越界、非法选项一律拒绝
#   4) 批阅入口会检查答案键是否完整，不完整就不允许按该键评分


@app.post("/api/projects/{pid}/answers/import/confirm")
async def confirm_import(pid: str, payload: dict = Body(...)):
    """确认写入答案解析草稿（JSON 接口，不涉及 multipart）。

    == 为什么单独做一个接口（2026-12-07）==
    #
    # 原本想在 /answers/import 里用表单参数区分「草稿」与「确认」，
    # 但实测 FastAPI 对「纯表单无文件」的 multipart 请求会报
    # Invalid multipart data（`files` 声明为 UploadFile 列表时无法为 None）。
    #
    # 因此确认阶段单独给一个 JSON 接口：只传 token + 用户编辑后的草稿，
    # **不重传文件、不重新解析、不调模型**。
    """
    async with _commit_guard(pid) as guard:
        return await guard.run(_confirm_import, pid, payload)


def _confirm_import(pid: str, payload: dict):
    p = _project(pid)
    if grading.get_job(pid).running:
        raise HTTPException(409, "批阅进行中，请先停止任务")
    if p.answer_source == "ai":
        raise HTTPException(409, "已使用 AI 生成答案，不能再上传答案。")
    token = str(payload.get("token") or "").strip()
    cached = _IMPORT_DRAFTS.get(token)
    if cached and cached[2] <= time.monotonic():
        _IMPORT_DRAFTS.pop(token, None)
        cached = None
    if not cached or cached[0] != pid:
        raise HTTPException(400, "草稿已过期或不存在，请重新上传答案解析文档。")

    base_drafts = {int(d["index"]): dict(d) for d in cached[1]}
    originals = {idx: row.pop('_original') for idx, row in base_drafts.items() if '_original' in row}
    drafts_in = payload.get("drafts")
    if 'drafts' in payload and not isinstance(drafts_in, list):
        raise HTTPException(400, "草稿格式不正确。")
    selected_indices = None
    if isinstance(drafts_in, list):
        selected_indices = set()
        for item in drafts_in:
            if not isinstance(item, dict):
                raise HTTPException(400, "草稿格式不正确。")
            idx = _draft_index(item.get("index"))
            if idx not in base_drafts or idx in selected_indices:
                raise HTTPException(400, f"第 {idx} 题草稿不存在或重复。")
            selected_indices.add(idx)
            base_drafts[idx].update(item)

    _check_draft_targets(p, set(base_drafts) if selected_indices is None else selected_indices)
    updated_qs = []
    applied = []
    problems = []
    for q in p.questions:
        item = base_drafts.get(q.index)
        if item is None or (selected_indices is not None and q.index not in selected_indices):
            updated_qs.append(q)
            continue
        if q.index in originals and originals[q.index] != q:
            raise HTTPException(409, f"第 {q.index} 题已更改，请重新导入答案。")
        if str(item.get("answer_key") or "").strip() and (q.question_type or p.question_type) != bubble.QUESTION_TYPE:
            problems.append(f"第 {q.index} 题不是填涂型选择题")
            updated_qs.append(q)
            continue
        changes = {}
        prompt_v = str(item.get("prompt") or "")
        ref_v = str(item.get("reference") or "")
        rub_v = str(item.get("rubric") or "")
        if prompt_v.strip():
            changes["prompt"] = prompt_v
        if ref_v.strip():
            changes["reference"] = ref_v
        if rub_v.strip():
            changes["rubric"] = rub_v
        key_v = str(item.get("answer_key") or "").strip()
        if key_v:
            try:
                options = bubble.BubbleOptions.model_validate(q.bubble or {})
                canonical = answer_key.canonical(key_v, start_index=q.index, sub_count=q.sub_count,
                                                 option_count=options.option_count)
            except ValueError as exc:
                problems.append(f"第 {q.index} 题：{exc}")
                updated_qs.append(q)
                continue
            changes["bubble"] = {**(q.bubble or {}), "answer_key": canonical}
        if changes:
            q = q.model_copy(update=changes)
            applied.append({"index": q.index,
                            "prompt": bool(prompt_v.strip()),
                            "reference": bool(ref_v.strip()),
                            "rubric": bool(rub_v.strip()),
                            "answer_key": bool(key_v)})
        updated_qs.append(q)
    if problems:
        raise HTTPException(400, "以下填涂答案无效，尚未写入：" + "；".join(problems))
    if not applied:
        raise HTTPException(400, "没有可写入的答案，请检查草稿。")
    p = p.model_copy(update={"questions": updated_qs, "answer_source": "document"})
    store.save_project(p)
    _IMPORT_DRAFTS.pop(token, None)
    return {"ok": True, "mode": "confirmed", "applied": applied,
            "missing": sorted({q.index for q in p.questions} - set(base_drafts)),
            "answer_source": "document"}


@app.post("/api/projects/{pid}/questions/{qid}/answer-key/preview")
async def preview_answer_key(pid: str, qid: str, payload: dict = Body(...)):
    """解析用户录入的选择题答案，返回预览与校验结果（不写库）。"""
    def work():
        p = _project(pid)
        q = next((x for x in p.questions if x.id == qid), None)
        if q is None:
            raise HTTPException(404, "题目不存在")
        if (q.question_type or p.question_type) != bubble.QUESTION_TYPE:
            raise HTTPException(400, "这不是填涂型选择题")

        text = str(payload.get("text") or "")
        try:
            options = bubble.BubbleOptions.model_validate(q.bubble or {})
        except ValueError as exc:
            raise HTTPException(422, f"题目填涂设置无效，请先修正：{exc}") from exc
        if not 1 <= q.index <= 999 or not 1 <= q.sub_count <= 100:
            raise HTTPException(422, "请先修正题号（1–999）和小题数（1–100），再录入答案。")
        parsed = answer_key.parse(text, start_index=q.index, sub_count=q.sub_count,
                                  option_count=options.option_count)
        current = _current_key(p, q)
        return {
            "ok": parsed.ok,
            "answers": parsed.answers,
            "errors": parsed.errors,
            "warnings": parsed.warnings,
            "changes": answer_key.diff(current, parsed.answers),
            "expected_count": q.sub_count,
            "got_count": len(parsed.answers),
            "complete": parsed.ok and len(parsed.answers) == q.sub_count,
        }
    return await asyncio.to_thread(work)


@app.post("/api/projects/{pid}/questions/{qid}/answer-key/apply")
async def apply_answer_key(pid: str, qid: str, payload: dict = Body(...)):
    """确认写入选择题答案。**不完整就拒绝**，绝不默认按空白答错。"""
    async with _commit_guard(pid) as guard:
        return await guard.run(_apply_answer_key, pid, qid, payload)


def _apply_answer_key(pid: str, qid: str, payload: dict):
    p = _project(pid)
    q = next((x for x in p.questions if x.id == qid), None)
    if q is None:
        raise HTTPException(404, "题目不存在")
    if (q.question_type or p.question_type) != bubble.QUESTION_TYPE:
        raise HTTPException(400, "这不是填涂型选择题")
    if grading.get_job(pid).running:
        raise HTTPException(409, "批阅进行中，请先停止任务")

    text = str(payload.get("text") or "")
    try:
        options = bubble.BubbleOptions.model_validate(q.bubble or {})
    except ValueError as exc:
        raise HTTPException(422, f"题目填涂设置无效，请先修正：{exc}") from exc
    if not 1 <= q.index <= 999 or not 1 <= q.sub_count <= 100:
        raise HTTPException(422, "请先修正题号（1–999）和小题数（1–100），再录入答案。")
    parsed = answer_key.parse(text, start_index=q.index, sub_count=q.sub_count,
                              option_count=options.option_count)
    if parsed.errors:
        # 有错误就不写，把问题原样返回，让用户改
        raise HTTPException(400, "；".join(parsed.errors))
    if len(parsed.answers) != q.sub_count:
        raise HTTPException(
            400, f"答案键不完整：应填 {q.sub_count} 个，实际 {len(parsed.answers)} 个")

    # 按题目小题顺序拼成 bubble.answer_key 期望的逗号格式
    ordered = [parsed.answers[q.index + i] for i in range(q.sub_count)]
    canonical = answer_key.canonical(text, start_index=q.index, sub_count=q.sub_count,
                                     option_count=options.option_count)
    updated = q.model_copy(update={
        "bubble": {**(q.bubble or {}), "answer_key": canonical},
    })
    # 手动粘贴答案并「写入评分规则」：同时用当前分值、多选计分和答案生成评分规则。
    try:
        sheet = bubble.configured(p, updated)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if sheet is not None:
        updated = updated.model_copy(update={"rubric": bubble.rule_text(updated, sheet)})
    p = p.model_copy(update={
        "questions": [updated if x.id == qid else x for x in p.questions],
    })
    store.save_project(p)
    return {"ok": True, "answer_key": ", ".join(ordered),
            "count": len(ordered), "rubric": updated.rubric}


def _current_key(p, q) -> dict[int, str]:
    """读取当前已保存的答案键，解析成 {小题号: 字母} 便于比对差异。"""
    raw = str((q.bubble or {}).get("answer_key") or "").strip()
    if not raw:
        return {}
    out: dict[int, str] = {}
    for i, token in enumerate(x.strip().upper() for x in raw.split(",")):
        if token:
            out[q.index + i] = token
    return out


@app.post("/api/projects/{pid}/answer/clear")
async def clear_answers(pid: str):
    """清除答案来源标记，让用户可以在「文档答案」与「AI 生成」之间切换。"""
    def work():
        p = _project(pid)
        if grading.get_job(pid).running:
            raise HTTPException(409, "批阅进行中，请先停止任务")
        p = p.model_copy(update={"answer_source": ""})
        store.save_project(p)
        return {"ok": True, "answer_source": ""}
    async with _commit_guard(pid) as guard:
        return await guard.run(work)


@app.post("/api/projects/{pid}/unblock")
async def unblock_project(pid: str, payload: dict = Body(default={})):
    """人工确认「数据已核对无误」后，解除项目的阻断状态。

    == 2026-12-10 新增（验收者 vf-253）==
    #
    # 它指出：`blocked_reason` 只有赋值、全树没有清除点，项目会被永久锁死 ——
    # 用户即使人工核对完，也没有任何办法恢复使用。
    #
    # 这个接口是显式的解封入口。要求调用方明确表态（confirmed=true），
    # 避免前端误触发。
    """
    async with _commit_guard(pid) as guard:
        return await guard.run(_unblock_project, pid, payload)


def _unblock_project(pid: str, payload: dict):
    p = _project(pid)
    if not p.blocked_reason:
        return {"ok": True, "blocked": False, "message": "项目未处于阻断状态"}
    # == 2026-12-10 修正（验收者 vf-254）：解封要更强的确认 ==
    #
    # 它实测：`confirmed=true` 就能解封，但前端没有任何入口，
    # 且区分不出「用户真核对过」和「脚本误触」。
    #
    # 现在要求同时提供核对说明（ack），并把解除原因记进日志，
    # 让解封成为一次可追溯的人工决定。
    # == 2026-12-10 修正（验收者 vf-255）：解封确认必须真的"强" ==
    #
    # 它实测：`ack=42`（数字）、`ack={}`（对象）都能解封，
    # 因为 `str(payload.get("ack"))` 会把它们转成 "42" / "{}" 且长度 ≥2。
    # 还有：`save_project` 失败时仍打印「已解除阻断」，是假日志。
    #
    # 现在要求：
    #   · ack 必须是 str 类型，不能是数字/对象/布尔的字符串化结果
    #   · ack 至少 4 个字符，且不能全是数字或标点
    #   · 保存失败不打印「已解除」，如实报错
    raw_ack = payload.get("ack")
    ack = raw_ack.strip() if isinstance(raw_ack, str) else ""
    if payload.get("confirmed") is not True or len(ack) < 4 or not any(
            ch.isalpha() or "\u4e00" <= ch <= "\u9fff" for ch in ack):
        raise HTTPException(
            400,
            f"项目当前处于阻断状态：{p.blocked_reason}。"
            "请先核对考生信息与成绩是否一致，再调用本接口，"
            "并同时传 confirmed=true（布尔真值）与 ack（核对说明，至少 4 个字符、"
            "需含文字，不能是纯数字或标点）。")
    # 先把解除原因记下来，保存成功后才认为解封生效
    _reason = p.blocked_reason
    p.blocked_reason = ""
    try:
        store.save_project(p)
    except Exception as exc:
        # 保存失败 —— 阻断实际还在，不能谎称已解除
        p.blocked_reason = _reason
        raise HTTPException(
            500,
            f"解除阻断失败（{str(exc)[:80]}），项目仍处于阻断状态：{_reason}。"
            "请检查磁盘空间后重试。")
    try:
        print(f"[unblock] {pid} 解除阻断，原因：{_reason}；核对说明：{ack}", flush=True)
    except Exception:
        pass
    return {"ok": True, "blocked": False, "message": "已解除阻断"}


def _import_paper(p: ProjectMeta, write_pdf, *, force: bool = False):
    if grading.get_job(p.id).running:
        raise HTTPException(409, "批阅进行中，请先停止任务")
    directory = store.project_dir(p.id)
    target = directory / "paper.pdf"
    with TemporaryDirectory(dir=directory) as folder:
        staged = Path(folder) / "paper.pdf"
        try:
            write_pdf(staged)
            pages = pdfops.page_count(staged)
        except Exception:
            pages = 0
        current = Path(p.paper_file) if p.paper_file else target
        changed = pages and (not current.exists() or not filecmp.cmp(staged, current, shallow=False))
        # == 2026-12-09：已有成绩时不再硬拒绝，改成可确认 ==
        #
        # 原来的规则是「换答题卡 + 已有成绩 → 直接 409」，理由是防止误覆盖。
        # 但用户的实际用法是：想拿一份新答题卡重批，这个拦截反而挡住正常操作，
        # 而报错文案「请新建本地阅卷」也容易被误解成「不支持」。
        #
        # 现在分成三种情况：
        #   · 没有成绩          → 照常导入
        #   · 有成绩 + force    → 允许，并清空旧成绩（试卷换了，旧分数已不对应）
        #   · 有成绩 + 未 force → 返回 409，但带上 needs_confirm 与成绩条数，
        #                          前端据此弹确认框，用户确认后带 force 重发
        existing = store.load_results(p.id) if changed else []
        if existing and not force:
            raise HTTPException(409, {
                "detail": (f"此考试已有 {len(existing)} 份成绩。"
                           f"换成新的答题卡后，旧成绩将不再对应新试卷。"),
                "needs_confirm": True,
                "result_count": len(existing),
                "hint": "确认覆盖会清空旧成绩；若想保留旧成绩，请用「＋ 新建」另开一个考试。",
            })
        # == 2026-12-10 修正（验收者 vf-255）：换卷要原子提交 ==
        #
        # 它实测：强制换卷时，清成绩（L1329）写失败会返回 500，
        # 但 PDF（L1309 staged.replace）**已经覆盖**了 —— 结果新卷配旧成绩，
        # 阻断标记为空，XLSX 照常导出旧分数。
        #
        # 现在把所有可能失败的写入放在 PDF 替换**之前**，PDF 替换作为最后一步：
        #   1) 先把旧 PDF / 旧成绩 / 旧身份备份成 bytes
        #   2) 按顺序写：清身份 → 清成绩 → 写项目元数据
        #   3) 以上都成功，才替换 PDF 文件
        #   4) 任何一步失败，把已写的按 bytes 恢复，PDF 还没动，保持一致
        _proj_dir = store.project_dir(p.id)
        _pdf_target = Path(target)
        _pdf_backup: bytes | None = None
        if _pdf_target.exists():
            try:
                _pdf_backup = _pdf_target.read_bytes()
            except Exception:
                _pdf_backup = None
        _res_path = _proj_dir / "results.json"
        _ident_path = _proj_dir / "identities.json"
        _project_path = _proj_dir / "project.json"

        # == 2026-12-10 修正（验收者 vf-256，选 A）：三态快照 ==
        #
        # 它实测：`_read_bytes` 把「读取失败」和「文件不存在」都返回 None，
        # 回滚时 None 会被当成「原本没有」而 unlink —— 原身份/成绩被删掉，
        # 接口还回报「未做任何修改」。这是数据丢失级缺陷。
        #
        # 现在分三种状态：
        #   OK      读到了 bytes，恢复时原样写回
        #   ABSENT  文件确实不存在，恢复时 unlink（正确语义）
        #   FAILED  读失败 —— 绝不当「不存在」，且**整个操作在修改前就中止**
        #           （验收者选 A：读不了就别改）
        _SNAP_OK, _SNAP_ABSENT, _SNAP_FAILED = "ok", "absent", "failed"

        def _read_snap(path_):
            if not path_.exists():
                return (_SNAP_ABSENT, None)
            try:
                return (_SNAP_OK, path_.read_bytes())
            except Exception as exc:
                return (_SNAP_FAILED, exc)

        _snap_bytes = {
            "results": _read_snap(_res_path),
            "identities": _read_snap(_ident_path),
            "project": _read_snap(_project_path),
        }
        # 选 A：任何一项读失败，在**做任何修改之前**中止
        _bad = [_label for _label, (_state, _) in _snap_bytes.items()
                if _state == _SNAP_FAILED]
        if _bad:
            raise HTTPException(
                500,
                "更换答题卡已取消：无法读取当前项目的"
                + "、".join({"results": "成绩", "identities": "考生信息",
                             "project": "项目配置"}[k] for k in _bad)
                + "，为避免数据无法恢复，本次未做任何修改。"
                  "请检查文件权限或磁盘状态后重试。")

        # 从原始 project.json 字节解析出"磁盘真实值"，供 _mark_blocked 用。
        # 这样写阻断标记时不会把内存 p 里已被改动的 paper_file/page_count 带出去。
        def _disk_baseline():
            state, payload = _snap_bytes.get("project", (None, None))
            if state == _SNAP_OK and payload:
                try:
                    raw = json.loads(payload.decode("utf-8-sig"))
                    return {
                        "paper_file": raw.get("paper_file"),
                        "page_count": raw.get("page_count"),
                        "pages_per_student": raw.get("pages_per_student"),
                        "confirmed_sheet_keys": raw.get("confirmed_sheet_keys") or [],
                    }
                except Exception:
                    pass
            return None

        def _mark_blocked(reason: str) -> bool:
            """把项目标记为需要核对，返回是否真的写进去了。

            == 2026-12-10 重写（验收者 vf-256，L39 与 L45-46）==
            #
            # 原来签名是 `_mark_blocked(proj, reason)`，写的是**内存里的 p**。
            # 但此时 p 已经被改过（paper_file=新PDF、page_count=新值、题框已清空），
            # 于是 save_project(p) 把 `_restore_bytes()` 刚恢复好的 project.json
            # **又覆盖成"新PDF+新页数+空框"** —— 回滚等于白做。
            # 它实测到「旧 PDF 6 页、元数据 4 页」就是这么来的。
            #
            # 现在改为：**从磁盘重新读 project.json，只改 blocked_reason 一个字段**，
            # 不碰其它任何内容。这样无论内存 p 被改成什么样，落盘的只有标记。
            #
            # 返回值：True=标记确实落盘（可以承诺"会阻止导出"）
            #         False=写不进去（绝不能说"已阻止"，见 L45-46）
            """
            try:
                fresh = store.load_project(p.id)
            except Exception:
                return False
            try:
                fresh.blocked_reason = reason
                # 关键：用**磁盘快照里的原始值**覆盖内存 p 的改动，
                # 否则 save_project 会把 paper_file/page_count/题框 又写回"新值"
                base = _disk_baseline()
                if base:
                    if base["paper_file"] is not None:
                        fresh.paper_file = base["paper_file"]
                    if base["page_count"] is not None:
                        fresh.page_count = base["page_count"]
                    if base["pages_per_student"] is not None:
                        fresh.pages_per_student = base["pages_per_student"]
                    if base["confirmed_sheet_keys"]:
                        fresh.confirmed_sheet_keys = base["confirmed_sheet_keys"]
                store.save_project(fresh)
                return True
            except Exception:
                try:
                    print(f"[import_paper] 无法写入阻断标记：{reason}", flush=True)
                except Exception:
                    pass
                return False

        def _restore_bytes() -> list[str]:
            """恢复三个文件。返回恢复失败的项（空列表表示全成功）。

            == 2026-12-10 修正（验收者 vf-256）==
            #
            # 原来这里 `except: pass` 把恢复失败吞掉，
            # 于是「清身份成功 → 注入 save_results 失败 → 回写身份也失败」时，
            # 旧身份实际已变空，接口却仍说「已保留」、不阻断、XLSX 还 200。
            #
            # 现在把失败项返回给调用方，由调用方决定是否阻断。
            """
            failed_items: list[str] = []
            labels = {"results": "成绩", "identities": "考生信息", "project": "项目配置"}
            for key, path_ in (("results", _res_path), ("identities", _ident_path),
                               ("project", _project_path)):
                state, payload = _snap_bytes[key]
                try:
                    if state == _SNAP_ABSENT:
                        path_.unlink(missing_ok=True)
                    elif state == _SNAP_OK:
                        # 原子写：绝不就地截断。
                        # `Path.write_bytes` 是先截断再写 —— 一旦写失败
                        # （例如被字节锁禁写），文件会变成 0 字节，
                        # 后续连 load 都做不到，原本可恢复的数据彻底毁掉。
                        # 验收者 vf-257 实测到过这条路径（p_85ee27332c）。
                        store.write_bytes_atomic(path_, payload)
                    else:
                        # 快照阶段就失败 —— 理论上前面已中止，这里兜底
                        failed_items.append(labels[key])
                except Exception:
                    failed_items.append(labels[key])
            return failed_items

        if pages:
            # == 2026-12-10 重做（验收者 vf-256）：一次提交，不留二次写盘 ==
            #
            # 它静态定位出我这版的三个反例：
            #   1) PDF 替换成功后（L1419）还有一次 save_project，
            #      它失败会返回 500 但 PDF 已换、page_count 还是旧值
            #   2) 第一次 save_project 已清题框并写盘，PDF 替换失败时
            #      只恢复 results/identities，project.json 留下半改状态
            #   3) identities 写失败被吞掉后仍然替换 PDF
            #
            # 现在的顺序：
            #   a) 在内存里把所有变更算好（题框清空、paper_file、page_count）
            #   b) 先写 identities（失败就整体中止，PDF 不动）
            #   c) 再写一次 project.json（含新版 paper_file/page_count）
            #   d) 清旧成绩
            #   e) 最后替换 PDF；失败则按 bytes 把三者全恢复
            # 全程只写一次 project.json，不留二次失败点。
            try:
                if changed:
                    for question in p.questions:
                        question.page_regions.clear()
                        question.template_page = None
                        question.regions.clear()
                        question.anchors.clear()
                    # 清身份：失败直接中止，不能"吞了还继续换 PDF"
                    try:
                        store.save_identities(p.id, {})
                        p.blocked_reason = ""
                    except Exception as exc:
                        raise RuntimeError(
                            f"未能清除上一份的考生姓名（{str(exc)[:60]}）") from exc
                    # == 2026-12-10 修正（验收者 vf-258）：换卷必须重置卷身份 ==
                    #
                    # 它实测：正常换卷 200 后 `confirmed_sheet_keys` 仍是**旧卷**的指纹；
                    # 重算新 PDF 证实指纹已不同，但拿旧指纹确认仍返回 200，
                    # 004444 落到了新卷上。
                    #
                    # 根因：配对记忆（缓存）被当成卷身份凭证，而换卷不清缓存。
                    #
                    # 现在：
                    #   · 配对记忆清空（新卷没有历史分组可复用）
                    #   · paper_generation 递增（旧代次的确认请求一律 409）
                    #   · group_version 归零（还没配对）
                    p.confirmed_sheet_keys = []
                    p.paper_generation = int(getattr(p, "paper_generation", 0) or 0) + 1
                    p.group_version = 0
                # 项目元数据：连同新的 paper_file / page_count 一次写完
                p.paper_file = str(target)
                p.page_count = pages
                store.save_project(p)
            except Exception as exc:
                _failed = _restore_bytes()
                if _failed:
                    # 恢复没做全：绝不能声称「已保留」，要阻断并如实说明。
                    # 标记写不进去时也不能承诺「会被拒绝」（验收者 vf-256 L45-46）。
                    _marked = _mark_blocked(
                        f"更换答题卡失败（{str(exc)[:60]}），"
                        f"且以下数据未能恢复：{'、'.join(_failed)}")
                    if _marked:
                        raise HTTPException(
                            500,
                            f"更换答题卡失败（{str(exc)[:80]}），且以下数据未能恢复："
                            + "、".join(_failed)
                            + "。本项目已标记为需要核对，批阅与导出会被拒绝。"
                              "请重新导入答题卡并核对考生信息。")
                    raise HTTPException(
                        500,
                        f"更换答题卡失败（{str(exc)[:80]}），且以下数据未能恢复："
                        + "、".join(_failed)
                        + "，并且无法写入阻断标记。请立即人工核对本项目的答题卡、"
                          "考生信息与成绩，不要直接批阅或导出。")
                raise HTTPException(
                    500,
                    f"更换答题卡失败（{str(exc)[:80]}），原有答题卡、成绩与考生信息"
                    "均已保留，未做任何修改。请检查磁盘空间后重试。")
            # 清旧成绩（对应旧卷，已无意义）——失败也要回滚
            try:
                if changed and force and existing:
                    store.save_results(p.id, [])
            except Exception as exc:
                _failed = _restore_bytes()
                if _failed:
                    _marked = _mark_blocked(
                        f"更换答题卡时清空旧成绩失败（{str(exc)[:60]}），"
                        f"且以下数据未能恢复：{'、'.join(_failed)}")
                    if _marked:
                        raise HTTPException(
                            500,
                            f"更换答题卡失败（{str(exc)[:80]}），且以下数据未能恢复："
                            + "、".join(_failed)
                            + "。本项目已标记为需要核对，批阅与导出会被拒绝。")
                    raise HTTPException(
                        500,
                        f"更换答题卡失败（{str(exc)[:80]}），且以下数据未能恢复："
                        + "、".join(_failed)
                        + "，并且无法写入阻断标记。请立即人工核对，不要直接批阅或导出。")
                raise HTTPException(
                    500,
                    f"更换答题卡失败（{str(exc)[:80]}），原有答题卡、成绩与考生信息"
                    "均已保留，未做任何修改。请检查磁盘空间后重试。")
            # 最后一步：替换 PDF。失败了把数据层与 project.json 全恢复
            try:
                staged.replace(target)
            except Exception as exc:
                _failed = _restore_bytes()
                if _pdf_backup is not None:
                    try:
                        store.write_bytes_atomic(_pdf_target, _pdf_backup)
                    except Exception:
                        _failed = list(set(_failed + ["答题卡文件"]))
                if _failed:
                    _marked = _mark_blocked(
                        f"更换答题卡失败（{str(exc)[:60]}），"
                        f"且以下数据未能恢复：{'、'.join(_failed)}")
                    if _marked:
                        raise HTTPException(
                            500,
                            f"更换答题卡失败（{str(exc)[:80]}），且以下数据未能恢复："
                            + "、".join(_failed)
                            + "。本项目已标记为需要核对，批阅与导出会被拒绝。")
                    raise HTTPException(
                        500,
                        f"更换答题卡失败（{str(exc)[:80]}），且以下数据未能恢复："
                        + "、".join(_failed)
                        + "，并且无法写入阻断标记。请立即人工核对，不要直接批阅或导出。")
                raise HTTPException(
                    500,
                    f"更换答题卡失败（{str(exc)[:80]}），原答题卡已保留，"
                    "成绩与考生信息已恢复。")
    if not pages:
        raise HTTPException(400, "无法读取答题卡，请检查 PDF 或照片文件是否完整、可打开")
    return {"ok": True, "page_count": pages,
            "students": -(-pages // max(1, p.pages_per_student)),
            "cleared_results": len(existing) if (force and changed) else 0}


@app.get("/api/projects/{pid}/paper.pdf")
async def get_paper(pid: str):
    def find():
        p = _project(pid)
        if not p.paper_file:
            raise HTTPException(404, "未上传")
        if not Path(p.paper_file).is_file():
            raise HTTPException(404, "答题卡文件不存在，请重新上传。")
        return p.paper_file
    return FileResponse(await asyncio.to_thread(find), media_type="application/pdf")


@app.get("/api/projects/{pid}/page/{idx}.png")
async def page_png(pid: str, idx: int, dpi: int = Query(110, ge=60, le=300)):
    def resolve():
        p = _project(pid)
        if not p.paper_file:
            raise HTTPException(404, "未上传")
        return p.paper_file
    paper_file = await asyncio.to_thread(resolve)
    try:
        # == 2026-12-10：页面预览也放进线程 ==
        #
        # 验收者 vf-251 实测：这个路由仍同步渲染，单页 @145dpi 心跳间隙
        # 中位 298.3ms、最坏 316.4ms。它明确说过「不要宣称所有预览卡顿已去」。
        # 现在改用 to_thread，与判分链路的渲染一样不占主线程。
        data = await asyncio.to_thread(pdfops.render_page_png, paper_file, idx, dpi)
    except IndexError:
        raise HTTPException(404, "页码超出范围")
    return Response(content=data, media_type="image/png",
                    headers={"Cache-Control": "public, max-age=600"})


class PairingRequest(BaseModel):
    revision: str
    pages_per_student: StrictInt | None = None


class PairingOrder(PairingRequest):
    groups: list[list[StrictInt]] | None = None
    pairs: list[tuple[StrictInt, StrictInt]] | None = None


def _pairing_paper(pid: str, expected: str | None = None) -> tuple[ProjectMeta, Path, str]:
    p = _project(pid)
    if not p.paper_file or p.page_count < 2:
        raise HTTPException(400, "请先导入至少两页答题卡。")
    if grading.get_job(pid).running or store.load_results(pid):
        raise HTTPException(409, "请在批阅前配对。这个考试已有批阅任务或成绩，可新建考试导入同一批扫描件。")
    paper = Path(p.paper_file)
    try:
        stat = paper.stat()
    except FileNotFoundError as exc:
        raise HTTPException(409, "答题卡文件已变更，请重新导入。") from exc
    revision = f"{paper.name}:{stat.st_mtime_ns}:{stat.st_size}:{p.pages_per_student}"
    if expected is not None and revision != expected:
        raise HTTPException(409, "答题卡已变更，请重新打开配对。")
    return p, paper, revision


@app.get("/api/projects/{pid}/pair-cards")
async def pairing_metadata(pid: str):
    def work():
        project, _, revision = _pairing_paper(pid)
        return {"revision": revision, "page_count": project.page_count,
                "pages_per_student": max(2, project.pages_per_student)}
    return await asyncio.to_thread(work)


def _group_size(project: ProjectMeta, request: PairingRequest) -> int:
    size = request.pages_per_student if request.pages_per_student is not None else max(2, project.pages_per_student)
    if not 2 <= size <= project.page_count:
        raise HTTPException(400, "每份卷页数需至少为 2，且不能超过导入的页数。")
    return size


def _page_keys(paper: Path) -> list[str]:
    # Fingerprint rendered content, independent of the order and the PDF object numbers.
    with pdfops.fitz.open(paper) as doc:
        return [hashlib.sha256(page.get_pixmap(dpi=72, alpha=False).tobytes("png")).hexdigest()
                for page in doc]


def _confirmed_pairing(keys: list[str], saved: list[list[str]], size: int):
    if (not saved or any(len(group) != size for group in saved)
            or len(set(keys)) != len(keys) or sorted(keys) != sorted(k for group in saved for k in group)):
        return None
    indices = {key: i for i, key in enumerate(keys)}
    groups = [[indices[key] for key in group] for group in saved]
    pages = [{"page": page, "position": slot, "position_source": "老师已核对原页"}
             for group in groups for slot, page in enumerate(group, 1)]
    return {"phase": "result", "pages": pages, "candidates": [], "issues": [],
            "groups": [{"anchor": group[0], "pages": group, "review": True,
                        "reasons": ["本次原页与老师核对过的页面逐张一致"]} for group in groups]}


@app.post("/api/projects/{pid}/pair-cards/suggest")
async def suggest_pairing(pid: str, payload: PairingRequest):
    p, paper, revision = _pairing_paper(pid, payload.revision)
    size = _group_size(p, payload)
    client = ModelClient()

    async def stream():
        if p.confirmed_sheet_keys:
            keys = await asyncio.to_thread(_page_keys, paper)
            remembered = _confirmed_pairing(keys, p.confirmed_sheet_keys, size)
            if remembered:
                _pairing_paper(pid, revision)
                yield json.dumps(remembered, ensure_ascii=False) + "\n"
                return
        async for event in card_pairing.suggest(client, paper, p.page_count, size):
            if event["phase"] == "result":
                try:
                    _pairing_paper(pid, revision)
                except HTTPException as exc:
                    event = {"phase": "error", "message": exc.detail}
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@app.put("/api/projects/{pid}/pair-cards")
async def apply_pairing(pid: str, payload: PairingOrder):
    # == 2026-12-10 新增（验收者 vf-256）：整段写操作加项目级锁 ==
    #
    # 它实测：配对等待页指纹期间，人工确认 004444 成功落盘；
    # 配对随后失败，回滚用早先快照把身份恢复成 003333 ——
    # 一笔已提交的成功操作被另一笔失败操作覆盖。
    #
    # 正确做法是让「读快照 → 改 → 落盘」这段不被其它写操作穿插。
    # 用 _commit_guard：异步锁（协程排队）+ 跨入口 RLock（所有写入口共用）
    async with _commit_guard(pid):
        return await _apply_pairing_locked(pid, payload)


async def _apply_pairing_locked(pid: str, payload: PairingOrder):
    p, paper, _ = _pairing_paper(pid, payload.revision)
    # == 2026-12-10 再修正（验收者 vf-253）：快照必须在任何修改之前拍 ==
    #
    # 它指出：我上一版把快照放在 L1526 附近，但那时
    # `p.confirmed_sheet_keys` 已被第 1443 行改过、q.regions 也已经开始被改，
    # 快照拍到的"旧值"其实是**改了一半的中间态**，回滚等于没回滚。
    #
    # 现在把快照提到函数最开头 —— 在任何赋值之前。
    _snap = {
        "paper_file": p.paper_file,
        "sheet_keys": [[k for k in group] for group in p.confirmed_sheet_keys],
        "pages_per_student": p.pages_per_student,
        "regions": {q.id: ([r.model_copy() for r in q.regions], dict(q.page_regions),
                           q.template_page, [a.model_copy() for a in q.anchors])
                    for q in p.questions},
    }
    # == 2026-12-10 修正（验收者 vf-255）：快照用原始字节，不用 load_results ==
    #
    # 它实测：批阅生成 3 条 → 删题后仍有 3 条物理记录 → 配对失败回滚后变 0 条。
    #
    # 根因：`store.load_results()` 按 `deleted_question_ids` 过滤，
    # 被删除题的历史在快照里就没了，回滚就把物理历史抹掉了。
    #
    # 现在直接读文件 bytes：既保住被删除题的历史，也保住未知字段和数字精度。
    _pdir = store.project_dir(p.id)
    _res_file = _pdir / "results.json"
    _ident_file = _pdir / "identities.json"


    # == 2026-12-10 修正（验收者 vf-257，F）：配对也要三态快照 ==
    #
    # 它实测：换卷改了，但配对仍用旧的 `_read_bytes` ——
    # 「配对同样读失败再诱发项目提交失败，配对 500 且 identities.json 实际丢失」。
    # 根因还是「读失败被当成文件不存在」，回滚时 unlink 掉了原身份文件。
    #
    # 这里与 _import_paper 用同一套三态语义：
    #   OK / ABSENT / FAILED，任何一项 FAILED 就在**做任何修改之前**中止。
    _SNAP_OK2, _SNAP_ABSENT2, _SNAP_FAILED2 = "ok", "absent", "failed"

    def _read_snap(path_):
        if not path_.exists():
            return (_SNAP_ABSENT2, None)
        try:
            return (_SNAP_OK2, path_.read_bytes())
        except Exception as exc:
            return (_SNAP_FAILED2, exc)

    _snap["_bytes"] = {
        "results": _read_snap(_res_file),
        "identities": _read_snap(_ident_file),
    }
    _failed_keys = [k for k, (st, _) in _snap["_bytes"].items() if st == _SNAP_FAILED2]
    if _failed_keys:
        raise HTTPException(
            500,
            "归类操作已取消：无法读取当前项目的"
            + "、".join({"results": "成绩", "identities": "考生信息"}[k]
                        for k in _failed_keys)
            + "，为避免数据无法恢复，本次未做任何修改。"
              "请检查文件权限或磁盘状态后重试。")
    _snap["results_bytes"] = _snap["_bytes"]["results"][1]
    _snap["identities_bytes"] = _snap["_bytes"]["identities"][1]
    _snap["results_existed"] = _snap["_bytes"]["results"][0] == _SNAP_OK2
    _snap["identities_existed"] = _snap["_bytes"]["identities"][0] == _SNAP_OK2
    # 兼容：某些逻辑仍要一份解析后的成绩列表
    try:
        _snap["results"] = store.load_results(p.id)
    except Exception:
        _snap["results"] = None
    try:
        _snap["identities"] = store.load_identities(p.id)
    except Exception:
        _snap["identities"] = {}

    def _restore(target_to_drop: Path | None = None) -> list[str]:
        """把项目、成绩、身份、文件全部恢复原样。返回恢复失败的项。

        == 2026-12-10 重写（验收者 vf-253 / vf-254 实测）==
        #
        # 它们查出的问题：
        #   · 原项目**没有** results.json 时，回滚会凭空创建一个 `[]` 文件
        #   · 已有 3 条成绩时，失败配对把 3 条历史直接覆写成 `[]`
        #   · 临时 PDF 不清理，留下 0B 文件或完整重排卷
        #
        # 现在：用 `_snap["results_existed"]` 区分「原本没有」和「原本是空」，
        # 原本没有就把文件删掉，而不是写空；临时文件一律清理。
        """
        failed: list[str] = []
        p.paper_file = _snap["paper_file"]
        p.confirmed_sheet_keys = _snap["sheet_keys"]
        p.pages_per_student = _snap["pages_per_student"]
        for q in p.questions:
            back = _snap["regions"].get(q.id)
            if back:
                q.regions = [r.model_copy() for r in back[0]]
                q.page_regions = dict(back[1])
                q.template_page = back[2]
                q.anchors = [a.model_copy() for a in back[3]]
        try:
            store.save_project(p)
        except Exception:
            failed.append("项目")

        # 成绩：用**原始字节**恢复，不走 save_results
        #
        # == 2026-12-10 修正（验收者 vf-255）：必须用 bytes ==
        #
        # 它实测：批阅生成 3 条成绩 → 删题后仍有 3 条物理记录 →
        # 配对失败回滚后变成 0 条，接口还声称「未做任何修改」。
        #
        # 根因：`store.load_results()` 会按 `deleted_question_ids` **过滤**，
        # 被删除题的历史记录在快照里就没了；回滚再 save_results 只写回过滤后的部分，
        # 于是物理历史被永久抹掉。
        #
        # 现在快照存的是 results.json 的原始 bytes，恢复原样写回，
        # 不经过任何 JSON 反序列化/序列化往返（也顺带保住未知字段与数字精度）。
        try:
            results_path = store.project_dir(p.id) / "results.json"
            raw = _snap.get("results_bytes")
            if raw is not None:
                store.write_bytes_atomic(results_path, raw)
            else:
                results_path.unlink(missing_ok=True)
        except Exception:
            failed.append("成绩")

        # 身份：同样用原始字节恢复
        try:
            ident_path = store.project_dir(p.id) / "identities.json"
            raw_i = _snap.get("identities_bytes")
            if raw_i is not None:
                store.write_bytes_atomic(ident_path, raw_i)
            else:
                ident_path.unlink(missing_ok=True)
        except Exception:
            failed.append("考生信息")

        # 临时 PDF：无论成功失败都要清理，避免残留 0B 或重排卷
        if target_to_drop is not None:
            try:
                target_to_drop.unlink(missing_ok=True)
            except Exception:
                failed.append("临时文件")
        return failed

    size = _group_size(p, payload)
    # == 2026-12-10 修正（验收者 vf-252）：old_size 必须在赋值之前取 ==
    #
    # 它实测：我把 old_size = p.pages_per_student 写在
    # `p.pages_per_student = size` **之后**，读到的已经是新值，
    # 于是 2→3 页的分组仍按新 size 切旧组，身份继续错绑。
    #
    # 这里在函数一开头就取旧值。
    old_size = max(1, int(p.pages_per_student or 1))
    groups = payload.groups if payload.groups is not None else payload.pairs or []
    if p.page_count % size or any(len(group) != size for group in groups):
        raise HTTPException(400, f"请核对缺页或多扫的页面，每份必须配齐 {size} 页。")
    order = [page for group in groups for page in group]
    if sorted(order) != list(range(p.page_count)):
        raise HTTPException(400, "每张原页必须恰好使用一次。")
    keys = await asyncio.to_thread(_page_keys, paper)
    _pairing_paper(pid, payload.revision)
    p.confirmed_sheet_keys = [[keys[page] for page in group] for group in groups]
    # == 2026-12-10 新增（验收者 vf-258）：配对成功递增分组版本 ==
    #
    # 它指出确认请求必须绑定「它看见的那一版分组」。这里每次配对成功就 +1，
    # 客户端拿到的 group_version 一旦过期，确认就会被 409 拒绝，
    # 不会像它实测那样「排队的旧请求把身份写到换序后的另一份卷」。
    p.group_version = int(getattr(p, "group_version", 0) or 0) + 1
    if p.pages_per_student == size and order == list(range(p.page_count)):
        # == 2026-12-10 修正（验收者 vf-255）：配对成功不能盲目清阻断 ==
        #
        # 它实测：部分回滚留下的 000007 被批到了错误的卷组，
        # 而同序配对"成功"后会把这个阻断清掉 —— 用户以为重新配对就好了，
        # 实际身份还是错的，成绩继续导给错误考生。
        #
        # 验收者的结论我接受：「即便配对类，也不能以同序/改序成功
        # 等价于一致性恢复（回滚曾可能已把身份移到错误组）」。
        #
        # 因此这里**不再自动清阻断**。阻断只能通过 /unblock 人工解除
        # （需要用户明确核对并提交说明）。
        store.save_project(p)
        return {"reset_regions": 0,
                "blocked": bool(p.blocked_reason),
                "blocked_reason": p.blocked_reason or ""}
    new_index = {old: new for new, old in enumerate(order)}
    reset_regions = 0
    for q in p.questions:
        sources = [(template_page(p, q, region.page), region) for region in q.regions]
        mapped = [(new_index[source], region) for source, region in sources if source is not None]
        if len(mapped) != len(sources) or not mapped or len({page % size for page, _ in mapped}) != len(mapped):
            reset_regions += bool(q.regions)
            q.regions.clear()
            q.page_regions.clear()
            q.template_page = None
            continue
        mapped.sort(key=lambda item: item[0] % size)
        q.template_page = mapped[0][0]
        sides = {region.page: page % size for page, region in mapped}
        q.regions = [region.model_copy(update={"page": page % size}) for page, region in mapped]
        q.page_regions = {
            new_index[old]: region.model_copy(update={"page": sides[region.page]})
            for old, region in q.page_regions.items() if old in new_index and new_index[old] % size == sides.get(region.page)
        }
    p.pages_per_student = size
    # == 2026-12-10 修正（验收者 vf-251）：重新配对必须同步迁移已确认身份 ==
    #
    # 它实测：把四页按 [旧页3,4]、[旧页1,2] 重新配对后，
    # 原先确认给「旧页1,2」的考生 000007 仍绑在 student_index=0 上，
    # 于是被套到现在占据 index=0 的「旧页3,4」——
    # **成绩被导给了错误的考生**，汇总和 XLSX 都错，用户很难发现。
    #
    # 根因：identities.json 用 student_index 作键，而 student_index 表示
    # 「第几组（按当前页序）」。页序一变，同一个 index 就指向不同的卷子了。
    #
    # == 2026-12-10 修正（验收者 vf-252）：三个问题一起修 ==
    #
    # 它指出我上一版（vf-251 之后改的）有三个缺陷：
    #   1) 用**新** size 去切**旧**组：旧组是按旧 pages_per_student 划分的，
    #      改组大小时 range(old_index*size,...) 完全错位，身份被绑到错误的卷子
    #   2) 先写 identities 再重排 PDF：中间失败就永久不一致
    #   3) 身份写入失败被 `except: pass` 吞掉，用户看不到
    #
    # 现在改为：
    #   · 先算出新旧组大小，按**旧** size 还原旧组包含哪些原始页
    #   · 把身份迁移暂存到内存，等 PDF 重排 + 项目保存**都成功**后再落盘
    #   · 身份写入失败不吞，明确抛错（此时 PDF 已重排，但身份没动，
    #     用户可以重新配对恢复）
    # old_size 已在函数开头取好（见上方说明），这里不再重复赋值
    pending_identities: dict[int, dict] | None = None
    # 记录「两组并入一组」造成的身份冲突，供返回给前端提示人工核对
    ident_conflicts: list[int] = []
    try:
        old_ident = store.load_identities(p.id)
        if old_ident:
            # order[new_pos] = old_page；求每个原始页的新位置
            new_pos_of_old = {old: newpos for newpos, old in enumerate(order)}
            moved: dict[int, dict] = {}
            for old_index, info in old_ident.items():
                # 关键：旧组必须用**旧** size 切，不能用新的
                old_pages = list(range(old_index * old_size, (old_index + 1) * old_size))
                if not old_pages or any(pg not in new_pos_of_old for pg in old_pages):
                    continue
                new_groups = {new_pos_of_old[pg] // size for pg in old_pages}
                # 同一份卷的页必须仍落在同一组，否则这份身份不再成立
                if len(new_groups) != 1:
                    continue
                ng = next(iter(new_groups))
                # == 2026-12-10 修正（验收者 vf-254）：同组冲突不能静默覆盖 ==
                #
                # 它实测：两份各带不同确认身份的 2 页卷合并成一份 4 页卷时，
                # 接口返回 200，后者身份直接覆盖前者，汇总和 XLSX 都用了后者。
                # 等于把前一组的成绩挂到了后一组的学生名下。
                #
                # 现在：目标组已被占用就说明「两组并入一组」，
                # 这种情况身份归属无法自动判断 —— 直接丢弃两份，留给人工确认，
                # 并记下冲突，让上层知道需要重新核对。
                if ng in moved:
                    moved.pop(ng, None)
                    ident_conflicts.append(ng)
                elif ng not in ident_conflicts:
                    moved[ng] = info
            pending_identities = moved
    except Exception:
        pending_identities = None
    with NamedTemporaryFile(dir=store.project_dir(p.id), prefix="paper-paired-", suffix=".pdf", delete=False) as stream:
        target = Path(stream.name)
    # == 2026-12-10 重做（验收者 vf-252 的原则）==
    #
    # 它的原话：「配对与身份应一起提交；如果无法保证一致，
    #            至少应阻止批阅和导出，直到重新确认。」
    #
    # 我上一版的做法是「PDF 重排成功后写身份，身份失败就报 500」——
    # 但此时 PDF 已经是新顺序了，报 500 也挡不住用户继续批阅导出错绑成绩。
    #
    # 现在改成真正的**原子提交**：
    #   1) 先把所有需要改的东西在内存里准备好
    #   2) 按「最容易失败 → 最不容易失败」的顺序写，任一步失败就全部回滚
    #   3) 回滚失败时（磁盘彻底坏了）留下明确的阻断标记，
    #      让批阅和导出直接拒绝，而不是默默用错绑身份继续跑
    try:
        # 1) 重排 PDF（最容易失败：文件系统、PDF 结构）
        pdfops.reorder_pages(paper, target, order)
        # 2) 写身份（第二个可能失败的点）
        if pending_identities is not None:
            store.save_identities(p.id, pending_identities)
        # 3) 提交项目元数据
        p.paper_file = str(target)
        store.save_project(p)
        # 4) 页序变了，旧成绩的 student_index 已不对应新卷
        #
        # 注意：有成绩时 _pairing_paper 会先返回 409，走不到这里；
        # 这段是给「批阅中途改了配对」等边界情况兜底。
        if order != list(range(p.page_count)) and _snap["results"]:
            store.save_results(p.id, [])
        # == 2026-12-10 修正（验收者 vf-255）：这里不再清阻断标记 ==
        #
        # 原注释写「配对成功说明已恢复正常」，但验收者实测否定了这个假设：
        # 部分回滚可能已经把身份移到错误的组，配对动作本身无法证明身份正确。
        #
        # 阻断只能通过 /unblock 人工解除。
    except BaseException as exc:
        # 任何一步失败 -> 全量回滚
        #
        # == 2026-12-10 修正（验收者 vf-253 / vf-254）：不能 bare raise ==
        #
        # 它们实测：原来最后是 `raise`，把 failed 列表整个丢掉 ——
        # 用户只看到原始异常（比如「PDF 重排失败」），
        # 完全不知道项目数据其实没能恢复、哪些没恢复。
        #
        # 现在分三种情况明确告知：
        #   · 回滚完全成功 -> 告诉用户「未做任何修改」
        #   · 回滚部分失败 -> 列出没恢复的项 + 已设阻断标记
        #   · 连阻断标记都写不进 -> 明说没有保护，要求人工核对
        failed = _restore(target)
        if not failed:
            raise HTTPException(
                500,
                f"重新配对失败（{str(exc)[:80]}），已恢复到操作前的状态，未做任何修改。")
        # 回滚没做全：写阻断标记
        marked = False
        try:
            p.blocked_reason = (
                f"配对失败（{str(exc)[:80]}），且以下数据未能自动恢复："
                + "、".join(failed)
                + "。请重新导入答题卡并核对考生信息")
            store.save_project(p)
            marked = True
        except Exception:
            marked = False
        if marked:
            raise HTTPException(
                500,
                "重新配对失败（" + str(exc)[:80] + "），且以下数据未能自动恢复："
                + "、".join(failed)
                + "。本项目已标记为需要核对，批阅与导出会被拒绝；"
                  "请重新导入答题卡并核对考生信息。")
        raise HTTPException(
            500,
            "重新配对失败（" + str(exc)[:80] + "），以下数据未能自动恢复："
            + "、".join(failed)
            + "，且无法写入阻断标记。请立即人工核对本项目的答题卡、"
              "考生信息与成绩，不要直接批阅或导出。")
    return {"reset_regions": reset_regions,
            # 有冲突时告诉前端：这些组原本是两份不同的卷，合并后身份无法自动判断
            "identity_conflicts": ident_conflicts,
            # == 2026-12-10 修正（验收者 vf-256）：重排支路也要返回阻断状态 ==
            #
            # 它实测：fast path（同序）的返回里有 blocked/blocked_reason，
            # 但重排支路没有 —— 标记还在，前端却显示「普通成功」，
            # 用户不知道项目其实还锁着、批阅会被 409。
            "blocked": bool(p.blocked_reason),
            "blocked_reason": p.blocked_reason or ""}


@app.post("/api/projects/{pid}/detect-card")
async def detect_card(pid: str, page: int = Query(default=0, ge=0)):
    p = _project(pid)
    if not p.paper_file or page >= p.page_count:
        raise HTTPException(400, "请先导入答题卡并选中样卷")
    if grading.get_job(pid).running:
        raise HTTPException(409, "批阅进行中，请先停止任务")
    client = ModelClient()
    candidates = []
    for entry in store.list_projects():
        if entry["id"] == pid or entry["subject"] != p.subject:
            continue
        try:
            candidates.append(store.load_project(entry["id"]))
        except (OSError, ValueError):
            continue
    alignment = CardAlignment(p.paper_file)
    stamp = Path(p.paper_file).stat().st_mtime_ns
    first = page - page % p.pages_per_student
    questions = []
    identities = []
    matched_pages = 0
    printed_pages = 0
    warnings = []
    previous = None
    for index in range(first, min(first + p.pages_per_student, p.page_count)):
        relative = index - first
        # On answer booklets, the blank form can match another exam even if
        # the student has ticked a different question number.
        booklet = await card_layout.printed_areas(p, index, previous, booklet_only=True) if candidates else []
        matched = await asyncio.to_thread(
            lambda: match_exam_page(alignment.features(index), candidates, relative)) if candidates and not booklet else []

        # == round33：模板匹配必须「够完整」才允许跳过识别 ==
        #
        # verifier22 复现的真实缺陷：同科目项目 A、B 上传同一份样卷，
        # 只在 A 保存 Q28 一个框，再对 B 调 detect-card ->
        # matched_pages=1、无告警、B 只返回 Q28 一题。
        #
        # 根因：模板匹配成功后直接 continue 跳过模型识别，而候选模板
        # 只要求「科目相同」，不检查那个项目是否完整——只存一题的项目
        # 也会被当作模板。
        #
        # 修法：匹配结果少于 MIN_TEMPLATE_QUESTIONS 题时，认为模板不完整，
        # 放弃这次匹配（记警告），改走正常识别流程。
        MIN_TEMPLATE_QUESTIONS = 2
        if matched and len(matched) < MIN_TEMPLATE_QUESTIONS:
            warnings.append(
                f"第 {index + 1} 页命中了其他项目的模板，但只匹配到 {len(matched)} 道题，"
                "模板可能不完整，已改用完整识别")
            matched = []

        if matched:
            matched_questions = [q for q, _ in matched]
            worksheet = await asyncio.to_thread(card_layout.worksheet_areas, p, index, matched_questions)
            refined = await asyncio.to_thread(card_layout.table_regions, p, index,
                                              [q for q in matched_questions if q.index not in worksheet])
            refined.update((n, a.region(relative)) for n, a in worksheet.items())
            matched_pages += 1
            for question, region in matched:
                questions.append({"index": question.index, "title": question.title,
                                  "question_type": question.question_type, "sub_count": question.sub_count,
                                  "full_score": question.full_score, "sample_page": index,
                                  "continuation": relative > min(part.page for part in question.regions),
                                  "region": refined.get(question.index, region).model_dump()})
            tail, region = max(matched, key=lambda item: item[1].y)
            previous = card_layout.Area(index=tail.index, title=tail.title, question_type=tail.question_type,
                                        sub_count=tail.sub_count, bbox=(0, 0, 1, 1), confidence=1)
            continue
        printed = booklet or (await card_layout.printed_areas(p, index, previous) if previous else await card_layout.printed_areas(p, index))
        if printed:
            printed = await card_layout.corroborate_printed_counts(p, alignment, index, printed, previous)
            printed_pages += 1
        areas = list(printed)
        # A numbered answer-book page has one writing panel. Its marks and
        # subquestion count may only be available on the separate question paper.
        one_booklet_question = len(printed) == 1 and printed[0].booklet_page
        if not one_booklet_question and (
                not printed or any(a.printed_box or a.full_score is None or a.sub_count is None for a in printed)
                or (previous and not any(a.continuation for a in printed))):
            try:
                if previous:
                    inferred, candidate = await card_layout.recognize_page(client, p, index, previous=previous)
                else:
                    inferred, candidate = await card_layout.recognize_page(client, p, index)
            except Exception as exc:
                warnings.append(f"第 {index + 1} 页模型识别失败：{exc}")
            else:
                identities.append(candidate)
                known = {a.index: a for a in printed}
                for area in inferred:
                    if area.continuation and (not previous or area.index != previous.index):
                        continue
                    original = known.get(area.index)
                    if original is None:
                        if not area.overlaps_printed_boxes(printed):
                            known[area.index] = area
                        continue
                    if original.printed_box:
                        continue
                    values = {}
                    if original.full_score is None:
                        values["full_score"] = area.full_score
                    observed_numbers = [number for number in area.sub_numbers
                                        if not original.verified_count or 1 <= number <= original.sub_count]
                    if not original.sub_numbers:
                        values["sub_numbers"] = observed_numbers
                    elif area.question_type != bubble.QUESTION_TYPE and original.question_type != bubble.QUESTION_TYPE:
                        # Accept additional explicitly observed, consecutive labels for this same panel.
                        numbers = set(original.sub_numbers)
                        for number in sorted(set(observed_numbers)):
                            if 1 <= number <= min(100, max(numbers) + 1):
                                numbers.add(number)
                        values["sub_numbers"] = sorted(numbers)
                    if original.sub_count is None:
                        values["sub_count"] = area.sub_count
                    known[area.index] = original.model_copy(
                        update={**values, "sub_points": {**area.sub_points, **original.sub_points}})
                areas = sorted(known.values(), key=_area_order)
        settings = {q.index: q for q in p.questions if not q.regions or any(r.page == relative for r in q.regions)}
        worksheet = await asyncio.to_thread(card_layout.worksheet_areas, p, index, [*settings.values(), *areas])
        known = {a.index: a for a in areas}
        for n, area in worksheet.items():
            old = settings.get(n)
            if n in known:
                current_area = known[n]
                verified_count = area.sub_count
                known[n] = current_area.model_copy(update={"bbox":area.bbox, "title":area.title,
                    "question_type": (old.question_type if old else "") or area.question_type,
                    "full_score": old.full_score if old and old.regions else current_area.full_score,
                    "sub_count": verified_count or current_area.sub_count,
                    "sub_numbers": [number for number in current_area.sub_numbers
                                    if verified_count is None or 1 <= number <= verified_count]})
            else:
                known[n] = area.model_copy(update={
                    "question_type": (old.question_type if old else "") or area.question_type,
                    "full_score": old.full_score if old and old.regions else None,
                })
        areas = sorted(known.values(), key=_area_order)
        if worksheet and not printed:
            printed_pages += 1
        if not areas:
            warnings.append(f"第 {index + 1} 页未找到可信的作答区域")
        if areas:
            previous = areas[-1]
        else:
            previous = None
        refined = await asyncio.to_thread(card_layout.table_regions, p, index,
                                          [q for q in [*areas, *p.questions] if q.index not in worksheet])
        known = {area.index for area in areas}
        for question in p.questions:
            if question.index in refined and question.index not in known:
                questions.append({"index": question.index, "title": question.title,
                                  "question_type": question.question_type, "sub_count": question.sub_count,
                                  "full_score": question.full_score, "sample_page": index, "printed": True,
                                  "region": refined[question.index].model_dump()})
        for area in areas:
            region = refined.get(area.index) or area.region(relative)
            questions.append({**area.model_dump(exclude={"bbox", "confidence"}),
                              "printed": area in printed or area.index in refined or area.index in worksheet,
                              "sample_page": index, "region": region.model_dump()})
    if not questions:
        message = "；".join(warnings) or "未找到可信的作答区域"
        raise HTTPException(400 if client.mock else (502 if not identities else 422),
                            f"{message}。请核对每份卷页数，或在预览中手动框选。")
    current = _project(pid)
    if current.pages_per_student != p.pages_per_student or Path(p.paper_file).stat().st_mtime_ns != stamp:
        raise HTTPException(409, "答题卡已更换，请重新识别样卷")

    # == 2026-12-11：把「这次是怎么识别的」如实告诉前端，并要求核对 ==
    #
    # 用户反馈：自动识别答题区域经常不准，但界面只说「找到 N 个作答区」，
    # 用户以为已经定位好了，直到批阅结果出错才发现框偏了。
    #
    # 用户最终决定：「回退到模型识别，然后模型识别完，提示手动核对框选区域」。
    # 既然作答区全部由视觉模型看图定位，那**每一块都需要核对**，
    # 所以这里 needs_review 直接等于作答区总数，提示语也按「必须核对」来写，
    # 不再区分「模型定位」和「版面定位」两种强弱提示。
    _total = len(questions)
    return {"questions": card_layout.combine_detected(questions), "identity": card_layout.student_identity(identities),
            "matched_pages": matched_pages, "printed_pages": printed_pages,
            "read_identity": bool(identities), "warnings": warnings,
            # 全部作答区都来自模型识别，全部需要人工核对
            "needs_review": _total,
            "basis": {"model": _total},
            "review_hint": (
                f"已识别出 {_total} 个作答区，均由模型看图定位，位置可能不准。"
                "请逐题点「查看作答区」核对；偏差较大时请改用手动框选。")}


@app.post("/api/projects/{pid}/trial")
async def trial_grade(pid: str, payload: dict = Body(...)):
    double_pass = _local_double_pass(payload)
    p = _project(pid)
    # == 2026-12-10 修正（验收者 vf-254）：试批也必须检查阻断 ==
    #
    # 它实测：项目已被标记阻断时，/grade、/export/pdf、/export/xlsx 都返回 409，
    # 但 /trial 返回 200 —— 用户照样能用错绑的身份试批，看到的分是错的。
    if p.blocked_reason:
        raise HTTPException(
            409,
            f"项目数据需要先核对：{p.blocked_reason}。"
            "请重新导入答题卡或重新配对后再试用批阅。")
    q = next((item for item in p.questions if item.id == payload.get("question_id")), None)
    if not p.paper_file or not q or not q.regions:
        raise HTTPException(400, "请先导入答题卡并框选当前题的答案区域")
    _validate_local_rubric(q)
    try:
        bubble.configured(p, q)
        if p.auto_layout and (q.question_type or p.question_type) != bubble.QUESTION_TYPE and not (q.rubric.strip() or q.reference.strip()):
            raise ValueError("请先填写该题的评分规则或参考答案")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    page = payload.get("page", 0)
    if not isinstance(page, int) or not 0 <= page < p.page_count:
        raise HTTPException(400, "页码超出范围")
    region = q.regions[0]
    per = max(1, p.pages_per_student)
    answer_page = page // per * per + region.page
    if not 0 <= region.page < per or answer_page >= p.page_count:
        raise HTTPException(400, "这份答题卡缺少答案所在页，请检查每份卷页数或重新框选")
    try:
        client = ModelClient()
        candidate = {}
        pages = list(range(page - page % per, min(page - page % per + per, p.page_count)))
        areas, errors = None, None
        if p.auto_layout:
            alignment = CardAlignment(p.paper_file)
            areas, candidate, errors = await card_layout.locate_student(client, p, pages, asyncio.Semaphore(1), alignment)
            if not p.identify_student:
                candidate = {}
        grading_cfg = load_settings()["grading"]
        png, regions = await asyncio.to_thread(grading.answer_image, p, q, pages, int(grading_cfg["dpi"]), areas, errors)
        result = await grading.grade_local(client, png, p, q, double_pass=double_pass,
                                           review_threshold=float(grading_cfg["review_threshold"] if grading_cfg.get("review_threshold") is not None else 4.0))
    except Exception as exc:
        raise HTTPException(502, f"试运行失败：{exc}") from exc
    return {**result, "page": answer_page, "region": regions[0], "regions": regions, "identity": candidate,
            "mock": client.mock, "full_score": q.full_score, "double_pass": double_pass and not client.mock,
            "image": base64.b64encode(png).decode("ascii")}


_PROJECT_ASYNC_LOCKS: dict[str, asyncio.Lock] = {}


def _project_async_lock(pid: str) -> asyncio.Lock:
    """按项目取一把 asyncio 锁，串行化「读-改-写」类接口。

    == 2026-12-10 修正（验收者 vf-257）==
    #
    # 它的原话：「只用独立锁不能建立跨入口互斥」。
    # 我原来写了两套互不相干的锁 —— store.project_lock(RLock)
    # 和这里的 asyncio.Lock —— 等于没锁：走 A 入口的和走 B 入口的根本不互斥。
    #
    # 现在改成：asyncio 这层只负责「协程间排队」，
    # 真正的跨入口互斥由 store.commit_lock(pid) 那把**同一把** RLock 提供，
    # 见 _commit_guard()。所有写入口（配对/确认/改名/换卷）都必须走它。
    """
    lock = _PROJECT_ASYNC_LOCKS.get(pid)
    if lock is None:
        lock = asyncio.Lock()
        _PROJECT_ASYNC_LOCKS[pid] = lock
    return lock


class _commit_guard:
    """项目级写事务锁 —— **只用 asyncio.Lock**。

    == 2026-12-10 重做（验收者 vf-258）==
    #
    # 我前两版都错了，它逐条指出了原因：
    #
    #   v1：写了两套互不相干的锁（threading.RLock + asyncio.Lock），
    #       —— 「只用独立锁不能建立跨入口互斥」
    #
    #   v2：统一成 threading.RLock，但 FastAPI 所有请求都在**同一个事件循环线程**
    #       里执行，RLock 允许**同线程重入** —— 配对在 await 期间让出控制权时，
    #       改名/上传请求进来，同一线程重入 RLock 直接成功，**等于没锁**。
    #
    # 它给出的正确方案（我照做）：
    #   · **单一 asyncio.Lock**，所有 async 写入口在同一个事件循环里 `async with` 获取
    #   · 等待 to_thread 时仍持有（async with 未退出，协程排队，不会重入）
    #   · **不要在事件循环里跨 await 持有不可重入的 threading.Lock** ——
    #     竞争请求会卡死事件循环，原持有者再也无法恢复
    #
    # 另加取消保护：协程被取消时不立刻释放，先等工作线程里的写事务结束，
    # 否则「取消后工作线程仍在写」会绕过互斥。
    """

    def __init__(self, pid: str):
        self.pid = pid
        self._lock: asyncio.Lock | None = None
        self._pending_tasks: set[asyncio.Task] = set()

    def track(self, task: asyncio.Task) -> None:
        """登记正在工作线程里执行写事务的任务，退出时先等它结束。"""
        self._pending_tasks.add(task)

    async def _drain_pending(self) -> bool:
        """Wait for every registered worker, including across cancellations.

        ``asyncio.wait`` does not cancel the worker tasks.  Keep draining if
        our own waiter is cancelled again, and consume worker exceptions so
        they cannot surface as unhandled-task warnings.
        """
        interrupted = False
        try:
            while True:
                pending = [t for t in tuple(self._pending_tasks) if not t.done()]
                if not pending:
                    break
                try:
                    await asyncio.wait(pending)
                except asyncio.CancelledError:
                    interrupted = True
                    continue
        finally:
            for task in tuple(self._pending_tasks):
                if task.done() and not task.cancelled():
                    try:
                        task.exception()
                    except BaseException:
                        pass
        return interrupted

    async def run(self, fn, /, *args, **kwargs):
        """在受保护的工作线程里执行写事务。

        Cancelling ``await asyncio.to_thread(...)`` does not stop the worker
        thread.  Shield the worker task and, when cancelled, keep holding the
        project lock until that thread has actually returned.  Repeated
        cancellations must not release the barrier early.
        """
        task = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
        self.track(task)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await self._drain_pending()
            raise

    async def __aenter__(self):
        self._lock = _project_async_lock(self.pid)
        await self._lock.acquire()
        self._pending_tasks = set()
        return self

    async def __aexit__(self, *exc_info):
        try:
            # run() already drains its worker on cancellation.  Keep the same
            # guarantee at the gate for any task registered via track(), even
            # if cancellation arrives again during __aexit__.
            interrupted = await self._drain_pending()
        finally:
            if self._lock is not None and self._lock.locked():
                self._lock.release()
        if interrupted:
            raise asyncio.CancelledError
        return False


def _local_double_pass(payload: dict) -> bool:
    value = payload.get("double_pass", False)
    if type(value) is not bool:
        raise HTTPException(422, "双评选项必须为启用或关闭")
    return value


def _validate_local_rubric(question: Question) -> None:
    """== 2026-12-11 按用户指令：这里不再解析规则文本，也不再据此拦截批阅 ==

    原来这里调用 `local_scores.declared_fill_total()`，从评分规则里
    用正则抓「第N空（X分）」并累加，一旦和题目满分对不上就抛 400，
    **整批卷都批不了**。

    这正是用户要求停止的那类行为：系统自己去解析规则文本、
    自己算出一个分值、再用它否决老师已经填好的设置。
    它的问题和判分侧那套解析器同源 —— 只要规则里有一句
    「任选一空」「封顶」之类没被黑名单覆盖的表述，就会误算出合计，
    然后老师看到的是「评分规则合计 12 分，题目满分设为 15 分」这种
    与实际情况不符的拦截，而且**无法绕过**。

    现在：判分完全按规则文本交给模型理解，系统不做文本分值解析。
    题目满分与规则的一致性由老师自己把握。
    """
    return None


@app.post("/api/projects/{pid}/grade")
async def start_grade(pid: str, payload: dict = Body(default={})):
    # == 2026-12-09 加计时：定位「点批量阅卷后要等 40 秒」==
    # == 2026-12-12 加固：print 必须包住异常 ==
    #
    # 实测发现（全功能验收 round-20261212）：当 stdout 被换成**会抛异常的流**时
    # （IDE 调试、服务化部署、CI 截获输出、管道重定向都可能这样），
    # `print(..., flush=True)` 会抛 OSError 并冒泡成 500，
    # 于是「空项目批阅」这种本该稳定返回 400 的路径变成 500。
    #
    # 这里的输出纯粹用于定位耗时，不该有能力影响请求结果，
    # 所以吞掉一切异常。用户双击启动时 stdout 是 None，print 本就会静默跳过，
    # 加固后行为完全一致。
    _t_start = time.time()
    def _lap(name):
        try:
            print(f"[start_grade] {name}: {time.time()-_t_start:.2f}s", flush=True)
        except Exception:
            pass
    double_pass = _local_double_pass(payload)
    # 编辑可能正在工作线程写入；从这里到设置 running 之间不让出事件循环。
    if _project_async_lock(pid).locked():
        raise HTTPException(409, "项目正在更新，请稍后再开始批阅。")
    p = _project(pid)
    _lap("读项目")
    # == 2026-12-10：有阻断标记时禁止批阅 ==
    #
    # 这是「配对/身份写入失败且回滚也失败」的兜底：
    # 磁盘上已出现半改状态，继续批阅会把成绩记到错误的考生名下。
    if p.blocked_reason:
        raise HTTPException(
            409,
            f"项目数据需要先核对：{p.blocked_reason}。"
            "请重新导入答题卡或重新配对后再批阅。")
    if not p.paper_file:
        raise HTTPException(400, "请先上传答题卡 PDF")
    if not any(q.regions for q in p.questions):
        raise HTTPException(400, "请先为至少一道题框选答案区域")

    if grading.get_job(pid).running:
        raise HTTPException(409, "已有批阅任务在运行")
    existing = store.load_results(pid)
    _lap("读已有成绩")
    ids = payload.get("question_ids") or None
    if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)):
        raise HTTPException(422, "题目列表格式不正确。")
    eligible = {q.id for q in p.questions if q.regions and (not ids or q.id in ids)}
    if not eligible:
        raise HTTPException(400, "所选题目没有可批阅的答案区域。")
    # 补批筛选和首帧进度共用实际 PDF 页数；先确定补批范围，避免被无关题的配置阻断。
    try:
        _actual_pages = pdfops.page_count(p.paper_file)
    except Exception:
        _actual_pages = 0
    if _actual_pages <= 0:
        _actual_pages = p.page_count
    _p_count = max(1, (_actual_pages + p.pages_per_student - 1) // max(1, p.pages_per_student))
    failed_items = None
    if payload.get("failed_only") is True:
        failed_items = {(r.student_index, r.question_id) for r in existing
                        if r.error and r.question_id in eligible and 0 <= r.student_index < _p_count}
        if not failed_items:
            raise HTTPException(400, "没有可补批的异常项")
        ids = list({qid for _, qid in failed_items})

    # == 选择题答案键硬校验（2026-12-07，验收者 verifier31 要求）==
    #
    # 「30 道 × 2 分，错一个键会让同一小题在整批卷里被系统性误判。」
    # 因此批阅前必须确认：凡是本次要批的选择题，答案键都必须完整。
    # 不完整就拒绝整个批阅请求，**绝不默认按空白/答错处理**。
    _picked = set(ids or [])
    # == 2026-12-11 修正（我的 bug）：预检必须在 _picked 定义之后 ==
    #
    # 上一版把这段插在 `_picked = ...` 之前，直接
    # `UnboundLocalError: cannot access local variable '_picked'`
    # ——所有批阅请求都 500，比原来的问题更严重。
    #
    # 真实事故（项目 123）：老师以为三道题都写了「全部满分」，
    # 但第 3 题的 `rubric` 实际是空字符串。模型没有评分依据，
    # 保守地把 30 份卷子里 5 份判了 0 分，评语是
    # 「评分规则未明确参考答案及小题满分，无法核定具体给分点，按常规标准暂记 0 分」。
    #
    # 顾问的判断我采纳：**「缺规则」是配置问题，不该产出 0 分**。
    # 0 分是「老师判的」，不是「老师没填所以系统猜的」，两者混在一起会毁掉成绩可信度。
    _rubric_problems: list[str] = []
    for _q in p.questions:
        if _picked and _q.id not in _picked:
            continue
        if not _q.regions:
            continue
        if (_q.question_type or p.question_type) == bubble.QUESTION_TYPE:
            continue                      # 选择题走答案键校验，不需要规则
        if not (_q.rubric.strip() or _q.reference.strip()):
            _rubric_problems.append(f"第 {_q.index} 题")
    if _rubric_problems:
        raise HTTPException(
            400,
            "以下题目的评分规则和参考答案都是空的，无法批阅（否则模型只能"
            "按常规标准猜分，会产出不可信的 0 分）："
            + "、".join(_rubric_problems)
            + "。请先在题目设置里填写评分规则。")

    _bubble_problems: list[str] = []
    for _q in p.questions:
        if _picked and _q.id not in _picked:
            continue
        if (_q.question_type or p.question_type) != bubble.QUESTION_TYPE:
            continue
        if not _q.regions:
            continue
        try:
            _options = bubble.BubbleOptions.model_validate(_q.bubble)
            if not _options.answer_key.strip():
                _bubble_problems.append(f"第 {_q.index} 题：选择题标准答案为空")
            else:
                bubble.configured(p, _q)
        except ValueError as exc:
            _bubble_problems.append(f"第 {_q.index} 题：{exc}")
    if _bubble_problems:
        raise HTTPException(
            400,
            "以下选择题的答案键不完整，不能开始批阅（请先在题目设置里"
            "录入或核对标准答案）：" + "；".join(_bubble_problems))

    try:
        for question in p.questions:
            if question.regions and (not ids or question.id in ids):
                _validate_local_rubric(question)
                bubble.configured(p, question)
                if p.auto_layout and (question.question_type or p.question_type) != bubble.QUESTION_TYPE and not (question.rubric.strip() or question.reference.strip()):
                    raise ValueError("请先填写评分规则或参考答案")
    except ValueError as exc:
        raise HTTPException(400, f"第 {question.index} 题：{exc}") from exc
    # == 2026-12-09 修复「点批量阅卷后长时间没反应」==
    #
    # 原来的顺序是：create_task(_run(...)) -> await sleep(0.15) -> 返回 job。
    # 但 create_task 只是把协程排进队列，_run 会在本协程让出后立刻开始执行，
    # 而它的开头有一大段同步代码（读 PDF、分页、渲染、裁图，以及被 413
    # 拒绝后的降级重编码）。事件循环是单线程，这些同步活儿把主线程占满，
    # sleep 的定时器回调只能排队等着，结果 sleep(0.15) 实测等了 26.24 秒。
    # 用户点完按钮就是在干等，进度条一直不出现。
    #
    # 现在的顺序：先把 job 快照写进 JOB（含 total）→ 立刻返回给前端 →
    # _run 在后台自己跑。这样前端拿到 total 就能马上画出 0/N 的进度条，
    # 不必等后台的同步初始化跑完。
    #
    # total 必须在这里算出来，不能依赖 _run 里赋值，否则前端首帧拿到的是
    # 上一次的旧值（实测出现过 total=None）。
    # == 2026-12-10 修正：用实际 PDF 页数，不用元数据 ==
    #
    # 验收者 vf-recent 实测：元数据说 10 页、实际 PDF 只有 9 页时，
    # 首帧 total=1 而最终 total=0 —— 快照算多了。
    #
    # 根因：这里原来用 p.page_count（项目元数据），而 grade_batch 里
    # 用的 len(groups)（pdfops.split_pages 实际切出来的组数）。
    # 元数据可能因为换卷、手工改 pages_per_student 等与实际不符。
    #
    # 现在两边都用实际页数。读 PDF 页数很快（毫秒级），不影响启动响应。
    if failed_items is not None:
        _q_count = len({qid for _, qid in failed_items})
        _total = len(failed_items)
    else:
        _picked_qs = [q for q in p.questions if q.regions and (not ids or q.id in ids)]
        _q_count = len(_picked_qs)
        _total = _p_count * _q_count
    # 清除上轮的标记后才发布 running，不能吞掉本轮刚收到的中止请求。
    grading.CANCEL.discard(pid)
    grading.PAUSED.discard(pid)
    grading.JOB[pid] = grading.JobState(
        running=True, total=_total, started=time.time(),
        message=("逐份定位并批阅" if p.auto_layout else "开始批阅")
                + f" {_p_count} 份试卷 × {max(1, _q_count)} 道题")
    _lap("写 job 快照")

    task = asyncio.create_task(_run(pid, ids, failed_items, double_pass))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    _lap("create_task 后（不等后台初始化）")
    return grading.get_job(pid).model_dump()


async def _run(pid: str, ids: list[str] | None, failed_items: set[tuple[int, str]] | None, double_pass: bool):
    try:
        await grading.grade_batch(pid, ids, failed_items=failed_items, double_pass=double_pass)
    except Exception as e:
        # 2026-12-09：把异常打到日志。原来只写进 job.message，
        # 服务端 stdout 看不到，批量任务「一瞬间就结束」时无从查起。
        #
        # == 2026-12-12 加固（全功能验收 round-20261212）==
        # 这一段是 asyncio.create_task 起的后台任务里的**异常处理分支**。
        # 如果 print / traceback.print_exc 自己抛异常（stdout 被换成会抛异常的流，
        # IDE 调试、服务化部署、CI 截获输出时都可能），异常会从未处理的后台任务冒出去，
        # 后果比原异常更严重：j.running 停在 True，界面永远显示「批阅中」，
        # 用户只能重启软件。
        # 现在把日志输出与状态写入分开保护，确保状态一定能被复位。
        import traceback
        try:
            print(f"[_run] 批阅失败 pid={pid}: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc()
        except Exception:
            pass
        j = grading.get_job(pid)
        j.running = False
        j.finished = time.time()
        j.message = f"批阅失败：{e}"
        grading.JOB[pid] = j


@app.get("/api/projects/{pid}/job")
async def job_state(pid: str):
    return grading.get_job(pid).model_dump()


@app.post("/api/projects/{pid}/cancel")
async def cancel_job(pid: str):
    return {"ok": grading.cancel(pid)}


@app.get("/api/projects/{pid}/results")
async def results(pid: str):
    def work():
        _project(pid)
        return [r.model_dump() for r in store.load_results(pid)]
    return await asyncio.to_thread(work)


@app.put("/api/projects/{pid}/identity/{student_index}")
async def confirm_identity(pid: str, student_index: int, payload: dict = Body(...)):
    # == 2026-12-10 新增（验收者 vf-256）：加项目级锁 ==
    #
    # 它实测：配对进行中确认身份会成功落盘，但配对失败回滚时
    # 用旧快照把这次确认覆盖掉（004444 → 003333）。
    # 用 _commit_guard：与配对/改名/换卷共用同一把跨入口锁
    async with _commit_guard(pid) as guard:
        def work():
            # A grading batch may be upserting results concurrently; hold
            # the results lock across the identity/result consistency commit.
            with store.results_mutex(pid):
                return _confirm_identity_locked(pid, student_index, payload)
        return await guard.run(work)


def _confirm_identity_locked(pid: str, student_index: int, payload: dict):
    """人工确认/补填某一份卷子的考生姓名与考号。

    背景：姓名识别是模型读图，实测同一页多次识别会给出不同结果
    （第19页先后出现「张琪洁」「张璟涵」「张璟潘」「张雨洁」），
    所以模型给的只能是候选，不能直接当成「已确认身份」导出。

    这个接口把人工确认值按 student_index 持久化写入该学生的所有记录，
    并置 manual=True、identity_review=False。之后重批不会覆盖它。

    校验：student_index 必须在有效范围内；姓名非空；考号只允许字母数字和横线。
    """
    name = " ".join(str(payload.get("student") or "").split())[:60]
    number = str(payload.get("exam_number") or "").strip()
    if not name:
        raise HTTPException(400, "请填写考生姓名")
    if number and not re.fullmatch(r"[A-Za-z0-9-]{1,32}", number):
        raise HTTPException(400, "考号只能包含字母、数字和横线")
    # == 2026-12-10：身份改为独立存储，不再依赖成绩记录 ==
    #
    # 验收者 vf-250 指出两个问题：
    #   1) 首次批阅尚无成绩时确认接口返回 200/updated=0，是假成功
    #   2) 批阅进行中确认，新写入的题会以模型身份插入，同一学生身份冲突
    #
    # 根因都是「把身份塞在成绩记录里」。现在改为独立文件：
    #   · 无论有没有成绩，都能保存确认身份
    #   · 批阅时从这里读快照，不与成绩写入竞争
    p = _project(pid)
    count = (p.page_count + p.pages_per_student - 1) // max(1, p.pages_per_student)
    if not 0 <= student_index < max(1, count):
        raise HTTPException(404, "这份卷子不存在")
    # == 2026-12-10 新增（验收者 vf-257）：确认必须绑定客户端看见的卷组 ==
    #
    # 它构造出一个严重反例：配对换序 [[2,3],[0,1]] 期间，对旧 index=0 的确认
    # 被锁排队；配对成功后身份从 index0 迁到 index1；
    # 出队的确认仍带旧 index=0，于是把 004444 写到了**另一份卷**上。
    #
    # 加锁反而让过期请求在语义失效后执行 —— 所以锁不够，必须校验语义。
    #
    # == 2026-12-10 重写（验收者 vf-258）：凭证改为必需，缺失一律 428 ==
    #
    # 它实测出的关键问题：
    #   · 带指纹 -> 409（保护生效）
    #   · **不带指纹 -> 200，把 004444 写到已换卷的 index0**（保护不存在）
    #   · 甚至带**旧卷**的指纹也能过 —— 因为换卷不清 confirmed_sheet_keys
    #
    # 我原来的实现是「传了就校验，没传就放行」，理由是兼容旧前端。
    # 这个取舍是错的：**兼容的代价是默认没有保护**。
    #
    # 现在凭证是必需的，两个维度：
    #   paper_generation —— 卷代次（换卷时 +1）
    #   group_version    —— 分组版本（配对成功时 +1）
    # 缺失 -> 428 Precondition Required（让客户端知道要带参数）
    # 不符 -> 409 Conflict（让客户端知道要重新读取）
    # 另保留 sheet_keys 比对作为第三重保险（有就比，没有也不放行凭证校验）。
    _gen = payload.get("paper_generation")
    _gver = payload.get("group_version")
    if type(_gen) is not int or type(_gver) is not int:
        raise HTTPException(
            428,
            "缺少卷组凭证：请带上 paper_generation 与 group_version "
            "（从项目详情接口获取），以免把考生信息写到错误的卷子上。")
    if _gen != int(getattr(p, "paper_generation", 0) or 0):
        raise HTTPException(
            409,
            "答题卡已经被更换过，这份考生信息对应的是旧试卷。"
            "请刷新后重新确认。")
    if _gver != int(getattr(p, "group_version", 0) or 0):
        raise HTTPException(
            409,
            "卷子分组刚刚变过（可能有人重新归类），"
            "为避免把考生信息写到错误的卷子上，本次修改未生效。"
            "请刷新列表后重新确认。")
    _client_keys = payload.get("sheet_keys")
    if isinstance(_client_keys, list) and _client_keys:
        _groups = p.confirmed_sheet_keys or []
        _current = _groups[student_index] if student_index < len(_groups) else None
        if _current is not None and list(_current) != list(_client_keys):
            raise HTTPException(
                409,
                "这份卷子的页序已经变了（可能刚重新归类），"
                "为避免把考生信息写到错误的卷子上，本次修改未生效。"
                "请刷新列表后重新确认。")

    # == 2026-12-10 修正（验收者 vf-251）：两个文件写入要保证一致 ==
    #
    # 它实测：注入第二次写入失败后，API 返回 500，但独立身份文件已经变成新值，
    # 成绩/汇总/XLSX 还是旧值 —— 两个文件永久不一致，重批也不会自愈。
    #
    # 现在改成「先算好，再一次提交」的顺序：
    #   1) 先读旧身份（用于回滚）
    #   2) 写成绩（若失败，什么都没变，直接抛错）
    #   3) 写身份（若失败，把成绩回滚回去）
    # 任一步失败，两个文件都回到原样，不会出现半改状态。
    old_identities = store.load_identities(pid)
    old_items = store.load_results(pid)

    # 2) 先写成绩
    items = [r.model_copy() for r in old_items]
    touched = 0
    for r in items:
        if r.student_index != student_index:
            continue
        r.student = name
        if number:
            r.exam_number = number
        r.identity_confirmed = True
        r.identity_review = False
        touched += 1
    if touched:
        store.save_results(pid, items)

    # 3) 再写身份；失败就把成绩回滚
    #
    # == 2026-12-10 修正（验收者 vf-252）：回滚失败必须如实说明 ==
    #
    # 它实测：持续写失败时，成绩已经改成 000008，但回滚也失败，
    # 我的代码却照样返回「未做任何修改」—— 用户以为数据没动，
    # 实际成绩/汇总/XLSX 已经是新值，身份文件还是旧值，两处永久不一致。
    #
    # 现在：先真正验证回滚是否成功，再决定返回什么。
    try:
        confirmed = dict(old_identities)
        confirmed[student_index] = {"student": name, "exam_number": number}
        store.save_identities(pid, confirmed)
    except Exception:
        rollback_ok = True
        if touched:
            try:
                store.save_results(pid, old_items)
            except Exception:
                rollback_ok = False
        if rollback_ok:
            raise HTTPException(500, "保存考生信息失败，未做任何修改，请重试")
        # 回滚也失败：磁盘上已出现半改状态。禁止继续批阅/导出。
        #
        # == 2026-12-10 修正（验收者 vf-253）：不能声称"已禁止"却写不进标记 ==
        #
        # 它指出：持续 _write_json 失败时，连 blocked_reason 也写不进项目文件，
        # 但我的代码仍返回「本项目的批阅与导出已暂时禁止」—— 这是假话，
        # 用户会以为有保护，实际没有任何保护。
        #
        # 现在分两种情况如实回答：
        #   · 标记写成功 -> 确实已阻断
        #   · 标记写失败 -> 明确说"无法标记，请立即人工核对"，不承诺保护
        marked = False
        try:
            proj = _project(pid)
            proj.blocked_reason = (
                f"修改 {name} 的考生信息时写入失败且回滚失败，"
                "成绩与考生信息可能不一致")
            store.save_project(proj)
            marked = True
        except Exception:
            marked = False
        if marked:
            raise HTTPException(
                500,
                "保存考生信息失败，且无法自动回滚。"
                "成绩可能已更新但考生信息未更新；"
                "本项目已标记为需要核对，批阅与导出会被拒绝。")
        raise HTTPException(
            500,
            "保存考生信息失败，且无法自动回滚，也无法写入阻断标记。"
            "磁盘可能已满或不可写 —— 请立即检查磁盘空间，"
            "并人工核对本项目的考生信息与成绩是否一致。")

    return {"ok": True, "updated": touched, "student": name,
            "exam_number": number, "saved": True}


@app.put("/api/projects/{pid}/results/{rid}")
async def update_result(pid: str, rid: str, payload: dict = Body(...)):
    async with _commit_guard(pid) as guard:
        return await guard.run(_update_result, pid, rid, payload)


def _update_result(pid: str, rid: str, payload: dict):
    if grading.get_job(pid).running:
        raise HTTPException(409, "请等批阅结束后再修改成绩。")
    if not any(key in payload for key in ("score", "sub_scores", "comment")):
        raise HTTPException(422, "请提交分数、小题分或评语。")
    # The whole read-modify-write must exclude a batch upsert from another
    # worker thread, otherwise this save could overwrite newly graded rows.
    with store.results_mutex(pid):
        return _update_result_locked(pid, rid, payload)


def _update_result_locked(pid: str, rid: str, payload: dict):
    items = store.load_results(pid)
    for r in items:
        if r.id == rid:
            q = next((q for q in _project(pid).questions if q.id == r.question_id), None)
            if "sub_scores" in payload:
                if not q or q.sub_count <= 1 or r.error:
                    raise HTTPException(400, "此记录没有可补录的小题分。")
                if "score" in payload:
                    raise HTTPException(422, "请先保存总分，再补录小题分。")
                recorded = payload.get("recorded_total")
                if type(recorded) not in (int, float) or recorded != r.score:
                    raise HTTPException(409, "总分已更新，请刷新统计后再补录。")
                scores = payload["sub_scores"]
                if (not isinstance(scores, list) or len(scores) != q.sub_count
                        or any(type(s) not in (int, float) or not 0 <= s <= r.score for s in scores)):
                    raise HTTPException(422, "请填写所有小题的有效得分。")
                # 只继承已对账的一项一行明细，避免把分项评分点的上限当成整小题满分。
                rows, _ = local_scores.reconcile_rows(q, r.score, r.dimensions)
                caps = {row["number"]: row["max"] for row in rows} if len(r.dimensions) == q.sub_count else {}
                dimensions = [{"number": i, "name": f"第{i}小题", "score": score, "max": caps.get(i),
                               "reason": "教师确认的小题得分"} for i, score in enumerate(scores, 1)]
                parts, note = local_scores.reconcile(q, r.score, dimensions)
                if not parts:
                    raise HTTPException(422, note)
                r.dimensions = dimensions
                r.needs_review = False
            elif "score" in payload:
                if type(payload["score"]) not in (int, float):
                    raise HTTPException(422, "分数必须是数值。")
                try:
                    v = float(payload["score"])
                except OverflowError as exc:
                    raise HTTPException(422, "分数超出数值范围。") from exc
                if not math.isfinite(v):
                    raise HTTPException(422, "分数必须是有限数值。")
                if q:
                    v = max(0.0, min(v, q.full_score))
                # 复核评语也会回传原分；仅总分真正变化时作废旧明细。
                if v != r.score or r.error:
                    r.score = v
                    r.dimensions = []
                r.error = ""
                r.needs_review = bool(q and q.sub_count > 1 and not local_scores.reconcile(q, r.score, r.dimensions)[0])
            if "comment" in payload:
                r.comment = str(payload["comment"])
            r.manual = True
            store.save_results(pid, items)
            return r.model_dump()
    raise HTTPException(404, "记录不存在")


@app.get("/api/projects/{pid}/summary")
async def summary(pid: str):
    return await asyncio.to_thread(_summary_compute, pid)


def _summary_compute(pid: str):
    return report.compute(_project(pid))


class _ExportFileResponse(FileResponse):
    """A private export snapshot owned by this response until it is sent."""

    def __init__(self, folder: Path, path: Path, **kwargs):
        self._export_folder = folder
        super().__init__(str(path), **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            _remove_export_dir(self._export_folder)


def _new_export_dir(pid: str, prefix: str) -> tuple[Path, Path]:
    """Create a private scratch folder outside the project's saved files."""
    folder = Path(mkdtemp(prefix="grader-export-" + prefix + "-"))
    return folder, folder / ("成绩统计.xlsx" if prefix == "xlsx" else "批改留痕.pdf")


def _remove_export_dir(folder: Path) -> None:
    for attempt in range(5):
        try:
            shutil.rmtree(folder)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 4:
                return
            time.sleep(.02 * (attempt + 1))


async def _run_export(worker, *args):
    """Wait out an export worker even when the HTTP request is cancelled.

    Cancelling ``to_thread`` would otherwise leave the worker writing into a
    folder the route is about to delete.  If the worker fails, re-raise its
    exception so the route's finally clause still cleans the private folder.
    """
    task = asyncio.create_task(asyncio.to_thread(worker, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        if not task.cancelled():
            try:
                task.exception()
            except BaseException:
                pass
        raise


@app.get("/api/projects/{pid}/export/pdf")
async def export_pdf(pid: str):
    folder, out = _new_export_dir(pid, "pdf")
    try:
        out, label = await _run_export(_export_pdf_file, pid, out)
        return _ExportFileResponse(folder, out, media_type="application/pdf",
                                   filename=f"{label}_批改留痕.pdf")
    except BaseException:
        _remove_export_dir(folder)
        raise


def _export_pdf_file(pid: str, out: Path):
    p = _project(pid)
    if p.blocked_reason:
        raise HTTPException(
            409,
            f"项目数据需要先核对：{p.blocked_reason}。请重新导入答题卡或重新配对后再导出。")
    if not p.paper_file:
        raise HTTPException(404, "未上传")
    if not Path(p.paper_file).is_file():
        raise HTTPException(404, "答题卡文件不存在，请重新上传。")
    qmap = {q.id: q for q in p.questions}
    marks = []
    for r in store.load_results(pid):
        q = qmap.get(r.question_id)
        if not q or r.error:
            continue
        regions = r.regions or ([r.region] if r.region else q.regions[:1])
        for i, region in enumerate(regions):
            marks.append({
                "student_index": r.student_index, "page": region.page,
                "region": region.model_dump(), "score": r.score if i == 0 else None,
                "full_score": q.full_score, "comment": r.comment,
            })
    pdfops.export_annotated(p.paper_file, out, marks, p.pages_per_student)
    return out, p.name


@app.get("/api/projects/{pid}/export/xlsx")
async def export_xlsx(pid: str):
    folder, out = _new_export_dir(pid, "xlsx")
    try:
        out, label = await _run_export(_export_xlsx_file, pid, out)
        return _ExportFileResponse(folder, out,
                                   media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                   filename=f"{label}_成绩统计.xlsx")
    except BaseException:
        _remove_export_dir(folder)
        raise


def _export_xlsx_file(pid: str, out: Path):
    p = _project(pid)
    if p.blocked_reason:
        raise HTTPException(
            409,
            f"项目数据需要先核对：{p.blocked_reason}。请重新导入答题卡或重新配对后再导出。")
    # Each response owns a private snapshot, so concurrent requests never
    # overwrite a workbook still being streamed or mix labels and contents.
    report.export_xlsx(p, out)
    return out, p.name


@app.post("/api/projects/{pid}/rubric/draft")
async def rubric_draft(pid: str, payload: dict = Body(...)):
    def find():
        p = _project(pid)
        q = next((x for x in p.questions if x.id == payload.get("question_id")), None)
        if not q:
            raise HTTPException(404, "题目不存在")
        return p, q
    p, q = await asyncio.to_thread(find)
    try:
        text = await grading.draft_rubric(p, q, payload.get("materials", ""))
    except Exception as e:
        raise HTTPException(502, f"模型调用失败：{e}")
    return {"rubric": text}


@app.post("/api/projects/{pid}/rubric/optimize")
async def rubric_optimize(pid: str, payload: dict = Body(...)):
    def find():
        p = _project(pid)
        q = next((x for x in p.questions if x.id == payload.get("question_id")), None)
        if not q:
            raise HTTPException(404, "题目不存在")
        text = (payload.get("text") or q.rubric or "").strip()
        if not text:
            raise HTTPException(400, "评分规则为空")
        return p, q, text
    p, q, text = await asyncio.to_thread(find)
    try:
        out = await grading.optimize_rubric(p, q, text)
    except Exception as e:
        raise HTTPException(502, f"模型调用失败：{e}")
    return {"rubric": out}


@app.post("/api/projects/{pid}/roster")
async def upload_roster(pid: str, file: UploadFile):
    """提交学生姓名和学号名单（Excel / CSV / 图片），并与 AI 识别的姓名核对。

    名单是真实姓名的依据：学号一致，或姓名相似度够高且唯一时，自动把结果与身份
    里的姓名/学号改正（错别字等情况）；拿不准的留待人工核对，不改动。
    """
    await asyncio.to_thread(_project, pid)
    if grading.get_job(pid).running:
        raise HTTPException(409, "批阅进行中，请等批阅结束后再提交学生名单")
    name = file.filename or ""
    suffix = Path(name).suffix.lower()
    raw = await asyncio.to_thread(file.file.read)
    if not raw:
        raise HTTPException(400, "名单文件为空")
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(413, "名单文件太大，请只提交学生姓名和学号所在的表格或图片")
    try:
        if suffix in roster.EXCEL_SUFFIXES:
            entries = await asyncio.to_thread(roster.parse_excel, raw)
        elif suffix == ".csv":
            entries = await asyncio.to_thread(roster.parse_csv, raw)
        elif suffix == ".xls":
            raise HTTPException(400, "暂不支持旧版 .xls，请用 Excel 另存为 .xlsx 后重试")
        elif suffix in roster.IMAGE_SUFFIXES:
            entries = await roster.recognize_image(raw)
        else:
            raise HTTPException(400, "请上传 Excel（.xlsx / .xlsm / .csv）或图片（.png / .jpg / .webp 等）")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not entries:
        raise HTTPException(400, "名单中没有读到学生姓名和学号")

    async with _commit_guard(pid) as guard:
        def work():
            roster.save_roster(pid, entries, name)
            return roster.reconcile(pid, entries)

        try:
            summary = await guard.run(work)
        except store.ResultsReadError as exc:
            raise HTTPException(409, str(exc)) from exc
    return {**summary, "source": name}


app.include_router(rpa_router)
app.include_router(desktop_router)
app.include_router(rubric_chat_router)
