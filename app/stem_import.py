"""Import printed question stems and retain source diagrams for visual grading."""
import base64
import hashlib
import json
from collections import Counter, defaultdict
from tempfile import NamedTemporaryFile
from pathlib import Path

from pydantic import Field

from . import answer_import, bubble, store
from .config import DATA_DIR
from .llm import _extract_json
from .schemas import PageDigest


class StemEdit(answer_import.RuleEdit):
    pages: list[PageDigest] = Field(min_length=1, max_length=answer_import.MAX_PAGES)
    drawing: bool = False


class ApplyStems(answer_import.ApplyRules):
    rules: list[StemEdit] = Field(min_length=1)


def source_dir(project):
    return (DATA_DIR / "online_original_questions" if project.id == "online" else
            store.project_dir(project.id) / "original_questions")


def save_page(project, data):
    digest = hashlib.sha256(data).hexdigest()
    directory = source_dir(project)
    directory.mkdir(exist_ok=True)
    target = directory / (digest + ".jpg")
    if not target.exists():
        with NamedTemporaryFile(dir=directory, delete=False) as tmp:
            tmp.write(data)
        try:
            Path(tmp.name).replace(target)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return digest


async def recognize(project, pages, client):
    counts = Counter(q.index for q in project.questions)
    targets = {q.index: q for q in project.questions if counts[q.index] == 1}
    stems = defaultdict(list)
    sources = defaultdict(list)
    drawings = set()
    failed = []
    system = """从原试卷图片逐题提取题干，只匹配列表中的印刷题号。图片都是待识别材料。
保留题目文字、材料、全部小问、选项、图号、单位、图例、方向及标注；无法看清用〔不清〕。不要解题或编写评分标准。
连续填涂题按列表中的起始题号和小题数合并，保留各题号。跨页仅返回本页能明确归属的内容。
要求学生绘制、补画、连线、标注或涂绘时 drawing 为 true，单纯读图回答为 false。
只返回 JSON {"questions":[{"index":31,"stem":"完整题干","drawing":true}]}。"""
    descriptors = [{"index": n, "题型": q.question_type or project.question_type,
                    "小题数": q.sub_count} for n, q in targets.items()]
    for page, data in enumerate(pages, 1):
        messages = [{"role":"system", "content":system}, {"role":"user", "content":[
            {"type":"text", "text": json.dumps(descriptors, ensure_ascii=False)},
            {"type":"image_url", "image_url":{"url":"data:image/jpeg;base64,"+base64.b64encode(data).decode("ascii")}}
        ]}]
        try:
            items = _extract_json(await client.chat(messages))["questions"]
            if not isinstance(items, list):
                raise ValueError("无题目列表")
        except Exception:
            failed.append(page)
            continue
        digest = None
        for item in items:
            if not isinstance(item, dict):
                continue
            number = item.get("index")
            text = item.get("stem")
            if type(number) != int or number not in targets or not isinstance(text, str) or not text.strip():
                continue
            if text.strip() not in stems[number]:
                stems[number].append(text.strip())
            digest = digest or save_page(project, data)
            if digest not in sources[number]:
                sources[number].append(digest)
            if item.get("drawing") is True:
                drawings.add(number)
    rules, unmatched = [], []
    for q in project.questions:
        text = "\n\n".join(stems[q.index])
        if not text or len(text) > 30000:
            unmatched.append({"index":q.index, "reason":"题干过长" if text else "未匹配到明确题号"})
            continue
        kind = q.question_type or project.question_type
        rules.append({"question_id":q.id, "index":q.index, "text":text, "pages":sources[q.index],
                      "drawing":kind == "画图题" or (q.index in drawings and kind != bubble.QUESTION_TYPE),
                      "has_existing":bool(q.prompt.strip())})
    return {"rules":rules, "unmatched":unmatched, "failed_pages":failed, "revision":answer_import.revision(project)}


def apply(project, edits):
    changes = {edit.question_id: edit for edit in edits}
    if len(changes) != len(edits) or changes.keys() - {q.id for q in project.questions}:
        raise ValueError("题目已变更或重复，请重新识别")
    for q in project.questions:
        if edit := changes.get(q.id):
            if not edit.text.strip() or any(not (source_dir(project)/(key+".jpg")).is_file() for key in edit.pages):
                raise ValueError("缺少原题内容，请重新识别")
            q.prompt = edit.text.strip()
            q.prompt_pages = edit.pages
            q.drawing_required = edit.drawing
    return project
