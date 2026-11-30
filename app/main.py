"""阅卷工坊 · FastAPI 服务。启动后浏览器访问 http://127.0.0.1:8765"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import filecmp
import json
import os
import re
import shutil
from contextlib import asynccontextmanager
from html import escape
from tempfile import NamedTemporaryFile, TemporaryDirectory
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictInt

from . import bubble, card_layout, card_pairing, embedded_hub, grading, hub_flow, local_scores, pdfops, report, store
from .card_alignment import CardAlignment, match_exam_page, template_page
from .desktop_layout import router as desktop_router
from .rpa_batch import router as rpa_router, stop_for_shutdown
from .rubric_chat import router as rubric_chat_router
from .config import APP_VERSION, APP_WINDOW_TITLE, DATA_DIR, WEB_DIR, load_settings, save_settings
from .llm import ModelClient
from .schemas import ProjectMeta, Question, ResultItem

LOCAL_ONLY = True
_TASKS: set[asyncio.Task] = set()
# 阅卷工坊自身服务地址；扫码成功后写回的 base_url 必须指向本进程。
HOST_FOR_CLIENT = f"127.0.0.1:{os.environ.get('GRADER_PORT', '8765')}"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    tasks = tuple(_TASKS)
    for task in tasks:
        task.cancel()
    await asyncio.gather(stop_for_shutdown(), *tasks, return_exceptions=True)


app = FastAPI(title="阅卷工坊", version=APP_VERSION, lifespan=lifespan)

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


@app.get("/api/health")
async def health():
    client = ModelClient()
    return {"ok": True, "version": APP_VERSION, "model": {"model": client.model},
            "mode": client.mode, "mock": client.mock}


@app.get("/api/settings")
async def get_settings():
    return load_settings()


@app.post("/api/settings")
async def post_settings(patch: dict = Body(...)):
    return save_settings(patch)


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
            data = await s.start_oauth()
    except hub_flow.HubFlowError as exc:
        raise HTTPException(502, str(exc))
    _HUB_LOGIN["id"] = data.get("login_id")
    return {"login_id": data.get("login_id"), "qr": data.get("qr"),
            "expires_in": data.get("expires_in", 600)}


_HUB_LOGIN: dict[str, Any] = {}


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
            models = await s.vision_models()
            # 只把视觉模型列进 Key 白名单：阅卷必须能看图，避免用户选到纯文本模型。
            key = await s.create_key("阅卷工坊", models or None)
    except hub_flow.HubFlowError as exc:
        raise HTTPException(502, str(exc))
    base_url = f"http://{HOST_FOR_CLIENT}{embedded_hub.HUB_MOUNT}/v1"
    settings = load_settings()
    profile = {"base_url": base_url, "api_key": key,
               "model": (models[0] if models else settings["model"].get("model"))}
    saved = save_settings({"model": profile})
    return {"done": True, "models": models, "key": key,
            "base_url": base_url, "model": profile["model"], "settings": saved}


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


@app.get("/api/projects")
async def list_projects():
    return store.list_projects()


@app.post("/api/projects")
async def create_project(payload: dict = Body(...)):
    meta = store.create_project(
        name=(payload.get("name") or "未命名阅卷").strip(),
        grade=payload.get("grade") or "高三",
        subject=payload.get("subject") or "语文",
        question_type=payload.get("question_type") or "作文题",
    )
    q = Question(index=1, title="第1题", full_score=float(payload.get("full_score") or 10),
                 step=float(payload.get("step") or 1))
    meta.pages_per_student = max(1, int(payload.get("pages_per_student") or 1))
    meta.auto_layout = True
    meta.questions = [q]
    store.save_project(meta)
    return meta


@app.get("/api/projects/{pid}")
async def get_project(pid: str):
    p = _project(pid)
    return {
        "project": p,
        "job": grading.get_job(pid).model_dump(),
        "paper_url": f"/api/projects/{pid}/paper.pdf" if p.paper_file else None,
    }


@app.put("/api/projects/{pid}")
async def update_project(pid: str, payload: dict = Body(...)):
    p = _project(pid)
    previous_pages = p.pages_per_student
    if isinstance(payload.get("auto_layout"), bool):
        p.auto_layout = payload["auto_layout"]
    for k in ("name", "grade", "subject", "question_type", "pages_per_student"):
        if k in payload and payload[k] is not None:
            setattr(p, k, payload[k])
    if "questions" in payload and isinstance(payload["questions"], list):
        p.questions = [Question(**q) for q in payload["questions"]]
        if any(q.id in p.deleted_question_ids for q in p.questions):
            raise HTTPException(409, "题目已删除，请重新打开考试后编辑")
    p.pages_per_student = max(1, int(p.pages_per_student))
    if p.pages_per_student != previous_pages:
        for question in p.questions:
            question.page_regions.clear()
            question.template_page = None
    store.save_project(p)
    return p


@app.delete("/api/projects/{pid}")
async def delete_project(pid: str):
    _project(pid)
    if grading.get_job(pid).running:
        raise HTTPException(409, "批阅进行中，请先停止任务")
    store.delete_project(pid)
    grading.JOB.pop(pid, None)
    return {"ok": True}


@app.delete("/api/projects/{pid}/questions/{qid}")
async def delete_question(pid: str, qid: str):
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


@app.post("/api/projects/{pid}/paper")
async def upload_paper(pid: str, file: UploadFile):
    p = _project(pid)
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "请上传 PDF 文件")
    def write_pdf(path: Path) -> None:
        with path.open("wb") as target:
            shutil.copyfileobj(file.file, target)

    return _import_paper(p, write_pdf)


@app.post("/api/projects/{pid}/photos")
async def upload_photos(pid: str, files: list[UploadFile]):
    p = _project(pid)
    return _import_paper(p, lambda path: pdfops.photos_to_pdf([file.file for file in files], path))


def _import_paper(p: ProjectMeta, write_pdf):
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
        if changed and store.load_results(p.id):
            raise HTTPException(409, "此考试已有成绩。请新建本地阅卷后导入另一批答题卡，原考试和成绩会保留。")
        if pages:
            staged.replace(target)
    if not pages:
        raise HTTPException(400, "无法读取答题卡，请检查 PDF 或照片文件是否完整、可打开")
    p.paper_file = str(target)
    p.page_count = pages
    if changed:
        for question in p.questions:
            question.page_regions.clear()
            question.template_page = None
    store.save_project(p)
    return {"ok": True, "page_count": pages,
            "students": -(-pages // max(1, p.pages_per_student))}


@app.get("/api/projects/{pid}/paper.pdf")
async def get_paper(pid: str):
    p = _project(pid)
    if not p.paper_file:
        raise HTTPException(404, "未上传")
    return FileResponse(p.paper_file, media_type="application/pdf")


@app.get("/api/projects/{pid}/page/{idx}.png")
async def page_png(pid: str, idx: int, dpi: int = Query(110, ge=60, le=300)):
    p = _project(pid)
    if not p.paper_file:
        raise HTTPException(404, "未上传")
    try:
        data = pdfops.render_page_png(p.paper_file, idx, dpi=dpi)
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
    project, _, revision = _pairing_paper(pid)
    return {"revision": revision, "page_count": project.page_count,
            "pages_per_student": max(2, project.pages_per_student)}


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
    p, paper, _ = _pairing_paper(pid, payload.revision)
    size = _group_size(p, payload)
    groups = payload.groups if payload.groups is not None else payload.pairs or []
    if p.page_count % size or any(len(group) != size for group in groups):
        raise HTTPException(400, f"请核对缺页或多扫的页面，每份必须配齐 {size} 页。")
    order = [page for group in groups for page in group]
    if sorted(order) != list(range(p.page_count)):
        raise HTTPException(400, "每张原页必须恰好使用一次。")
    keys = await asyncio.to_thread(_page_keys, paper)
    _pairing_paper(pid, payload.revision)
    p.confirmed_sheet_keys = [[keys[page] for page in group] for group in groups]
    if p.pages_per_student == size and order == list(range(p.page_count)):
        store.save_project(p)
        return {"reset_regions": 0}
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
    with NamedTemporaryFile(dir=store.project_dir(p.id), prefix="paper-paired-", suffix=".pdf", delete=False) as stream:
        target = Path(stream.name)
    try:
        pdfops.reorder_pages(paper, target, order)
        p.paper_file = str(target)
        store.save_project(p)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return {"reset_regions": reset_regions}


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
                areas = sorted(known.values(), key=lambda area: area.bbox[1])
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
        areas = sorted(known.values(), key=lambda area: area.bbox[1])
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
    return {"questions": card_layout.combine_detected(questions), "identity": card_layout.student_identity(identities),
            "matched_pages": matched_pages, "printed_pages": printed_pages,
            "read_identity": bool(identities), "warnings": warnings}


@app.post("/api/projects/{pid}/trial")
async def trial_grade(pid: str, payload: dict = Body(...)):
    double_pass = _local_double_pass(payload)
    p = _project(pid)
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
        grading_cfg = load_settings()["grading"]
        png, regions = await asyncio.to_thread(grading.answer_image, p, q, pages, int(grading_cfg["dpi"]), areas, errors)
        result = await grading.grade_local(client, png, p, q, double_pass=double_pass,
                                           review_threshold=float(grading_cfg.get("review_threshold") or 0.5))
    except Exception as exc:
        raise HTTPException(502, f"试运行失败：{exc}") from exc
    return {**result, "page": answer_page, "region": regions[0], "regions": regions, "identity": candidate,
            "mock": client.mock, "full_score": q.full_score, "double_pass": double_pass and not client.mock,
            "image": base64.b64encode(png).decode("ascii")}


def _local_double_pass(payload: dict) -> bool:
    value = payload.get("double_pass", False)
    if type(value) is not bool:
        raise HTTPException(422, "双评选项必须为启用或关闭")
    return value


def _validate_local_rubric(question: Question) -> None:
    total = local_scores.declared_fill_total(question)
    if total is not None and not question.extra.strip() and not local_scores.same_score(total, question.full_score):
        raise HTTPException(400, f"第 {question.index} 题评分规则合计 {total:g} 分，题目满分设为 "
                            f"{question.full_score:g} 分。请核对两处设置。")


@app.post("/api/projects/{pid}/grade")
async def start_grade(pid: str, payload: dict = Body(default={})):
    double_pass = _local_double_pass(payload)
    p = _project(pid)
    if not p.paper_file:
        raise HTTPException(400, "请先上传答题卡 PDF")
    if not any(q.regions for q in p.questions):
        raise HTTPException(400, "请先为至少一道题框选答案区域")
    job = grading.get_job(pid)
    if job.running:
        raise HTTPException(409, "已有批阅任务在运行")
    existing = store.load_results(pid)
    ids = payload.get("question_ids") or None
    failed_items = None
    if payload.get("failed_only") is True:
        eligible = {q.id for q in p.questions if q.regions and (not ids or q.id in ids)}
        count = (p.page_count + p.pages_per_student - 1) // p.pages_per_student
        failed_items = {(r.student_index, r.question_id) for r in existing
                        if r.error and r.question_id in eligible and 0 <= r.student_index < count}
        if not failed_items:
            raise HTTPException(400, "没有可补批的异常项")
        ids = list({qid for _, qid in failed_items})
    try:
        for question in p.questions:
            if question.regions and (not ids or question.id in ids):
                _validate_local_rubric(question)
                bubble.configured(p, question)
                if p.auto_layout and (question.question_type or p.question_type) != bubble.QUESTION_TYPE and not (question.rubric.strip() or question.reference.strip()):
                    raise ValueError("请先填写评分规则或参考答案")
    except ValueError as exc:
        raise HTTPException(400, f"第 {question.index} 题：{exc}") from exc
    task = asyncio.create_task(_run(pid, ids, failed_items, double_pass))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    await asyncio.sleep(0.15)
    return grading.get_job(pid).model_dump()


async def _run(pid: str, ids: list[str] | None, failed_items: set[tuple[int, str]] | None, double_pass: bool):
    try:
        await grading.grade_batch(pid, ids, failed_items=failed_items, double_pass=double_pass)
    except Exception as e:
        j = grading.get_job(pid)
        j.running = False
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
    _project(pid)
    return [r.model_dump() for r in store.load_results(pid)]


@app.put("/api/projects/{pid}/results/{rid}")
async def update_result(pid: str, rid: str, payload: dict = Body(...)):
    if "sub_scores" in payload and grading.get_job(pid).running:
        raise HTTPException(409, "请等批阅结束后再保存小题分。")
    items = store.load_results(pid)
    for i, r in enumerate(items):
        if r.id == rid:
            if "sub_scores" in payload:
                q = next((q for q in _project(pid).questions if q.id == r.question_id), None)
                if not q or q.sub_count <= 1 or r.error:
                    raise HTTPException(400, "此记录没有可补录的小题分。")
                recorded = payload.get("recorded_total")
                if type(recorded) not in (int, float) or not local_scores.same_score(recorded, r.score):
                    raise HTTPException(409, "总分已更新，请刷新统计后再补录。")
                scores = payload["sub_scores"]
                if (not isinstance(scores, list) or len(scores) != q.sub_count
                        or any(type(s) not in (int, float) or not 0 <= s <= r.score for s in scores)):
                    raise HTTPException(422, "请填写所有小题的有效得分。")
                dimensions = [{"number": i, "name": f"第{i}小题", "score": score, "max": None,
                               "reason": "教师确认的小题得分"} for i, score in enumerate(scores, 1)]
                parts, note = local_scores.reconcile(q, r.score, dimensions)
                if not parts:
                    raise HTTPException(422, note)
                r.dimensions = dimensions
                store.save_results(pid, items)
                return r.model_dump()
            if "score" in payload:
                q = next((q for q in _project(pid).questions if q.id == r.question_id), None)
                v = float(payload["score"])
                if q:
                    v = max(0.0, min(v, q.full_score))
                r.score = round(v, 2)
                r.error = ""
            if "comment" in payload:
                r.comment = str(payload["comment"])
            r.manual = True
            r.needs_review = False
            items[i] = r
            store.save_results(pid, items)
            return r.model_dump()
    raise HTTPException(404, "记录不存在")


@app.get("/api/projects/{pid}/summary")
async def summary(pid: str):
    p = _project(pid)
    return report.compute(p)


@app.get("/api/projects/{pid}/export/pdf")
async def export_pdf(pid: str):
    p = _project(pid)
    if not p.paper_file:
        raise HTTPException(404, "未上传")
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
    out = store.project_dir(pid) / "批改留痕.pdf"
    pdfops.export_annotated(p.paper_file, out, marks, p.pages_per_student)
    return FileResponse(str(out), media_type="application/pdf",
                        filename=f"{p.name}_批改留痕.pdf")


@app.get("/api/projects/{pid}/export/xlsx")
async def export_xlsx(pid: str):
    p = _project(pid)
    out = store.project_dir(pid) / "成绩统计.xlsx"
    report.export_xlsx(p, out)
    return FileResponse(str(out),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        filename=f"{p.name}_成绩统计.xlsx")


@app.post("/api/projects/{pid}/rubric/draft")
async def rubric_draft(pid: str, payload: dict = Body(...)):
    p = _project(pid)
    q = next((x for x in p.questions if x.id == payload.get("question_id")), None)
    if not q:
        raise HTTPException(404, "题目不存在")
    try:
        text = await grading.draft_rubric(p, q, payload.get("materials", ""))
    except Exception as e:
        raise HTTPException(502, f"模型调用失败：{e}")
    return {"rubric": text}


@app.post("/api/projects/{pid}/rubric/optimize")
async def rubric_optimize(pid: str, payload: dict = Body(...)):
    p = _project(pid)
    q = next((x for x in p.questions if x.id == payload.get("question_id")), None)
    if not q:
        raise HTTPException(404, "题目不存在")
    text = (payload.get("text") or q.rubric or "").strip()
    if not text:
        raise HTTPException(400, "评分规则为空")
    try:
        out = await grading.optimize_rubric(p, q, text)
    except Exception as e:
        raise HTTPException(502, f"模型调用失败：{e}")
    return {"rubric": out}


app.include_router(rpa_router)
app.include_router(desktop_router)
app.include_router(rubric_chat_router)


def main_page() -> HTMLResponse:
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    html = re.sub(r"<title\b[^>]*>.*?</title\s*>", "", html, flags=re.IGNORECASE | re.DOTALL)
    title = f"<title>{escape(APP_WINDOW_TITLE)}</title>"
    return HTMLResponse(html.replace("<head>", f"<head>\n{title}", 1), headers={"Cache-Control": "no-cache"})


for path in ("/", "/index.html", f"/ui/{APP_VERSION}/", f"/ui/{APP_VERSION}/index.html"):
    app.add_api_route(path, main_page, methods=["GET", "HEAD"], include_in_schema=False)

web_files = StaticFiles(directory=str(WEB_DIR), html=True)
app.mount(f"/ui/{APP_VERSION}", web_files, name="versioned_web")
app.mount("/", web_files, name="web")
