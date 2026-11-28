"""阅卷引擎：拼提示词 → 视觉模型转写与分维度打分 → 一致性校验 → 归一化落库。"""
from __future__ import annotations

import asyncio
import io
import math
import re
import time
from typing import Awaitable, Callable

import httpx
from PIL import Image

from . import bubble, card_layout, drawing_grade, local_scores, pdfops, stem_import, store
from .card_alignment import CardAlignment
from .config import load_settings
from .llm import ModelClient, ModelError, ModelJSONError, object_schema
from .schemas import JobState, ProjectMeta, Question, Region, ResultItem, SubScore

MAX_EDGE = 1600


def answer_image(p: ProjectMeta, q: Question, pages: list[int], dpi: int,
                 areas: dict | None = None, errors: dict | None = None) -> tuple[bytes, list[Region]]:
    regions = []
    images = []
    for region in sorted(q.regions, key=lambda part: part.page):
        if not 0 <= region.page < len(pages):
            raise ValueError(f"这份答题卡缺少第 {region.page + 1} 页的作答区")
        page = pages[region.page]
        if areas is not None:
            region = card_layout.answer_region(q, page, areas, errors or {})
        regions.append(region)
        image = pdfops.crop_region_png(p.paper_file, page, region.model_dump(), dpi=dpi)
        images.append(_shrink(image))
    if len(images) == 1:
        return images[0], regions
    with io.BytesIO() as buffer:
        parts = []
        for png in images:
            with Image.open(io.BytesIO(png)) as image:
                parts.append(image.convert("RGB"))
        width = max(part.width for part in parts)
        gap = 24
        merged = Image.new("RGB", (width, sum(part.height for part in parts) + gap * (len(parts) - 1)), "#e5e7eb")
        top = 0
        for part in parts:
            merged.paste(part, (0, top))
            top += part.height + gap
        merged.save(buffer, format="PNG")
        return buffer.getvalue(), regions


def _shrink(png: bytes, max_edge: int = MAX_EDGE) -> bytes:
    with Image.open(io.BytesIO(png)) as im:
        im = im.convert("RGB")
        w, h = im.size
        if max(w, h) <= max_edge:
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            return buf.getvalue()
        k = max_edge / max(w, h)
        im = im.resize((int(w * k), int(h * k)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


def build_prompt(p: ProjectMeta, q: Question, *, autonomous: bool = False) -> tuple[str, str]:
    system = (
        f"你是一位经验丰富的{p.subject}阅卷教师，正在参加{p.grade}统一阅卷。"
        "你严格依据给定的评分规则打分，不臆造规则，不因字迹好坏直接加减分。"
        "你只输出 JSON，不输出任何解释性文字。"
    )
    anchors = ""
    if q.anchors:
        lines = []
        for a in q.anchors[:8]:
            if not a.text.strip():
                continue
            lines.append(f"- 判 {a.score:g} 分：{a.text.strip()[:300]}" + (f"（教师备注：{a.note}）" if a.note else ""))
        if lines:
            anchors = "\n【锚点样本】以下为同一规则下教师已判分的历史答案，仅用于校准尺度：\n" + "\n".join(lines) + "\n"

    if autonomous:
        dimensions_rule = "dimensions 记录各评分项的名称、得分、满分，不写逐项理由。"
        dimension_example = '{"name":"评分项","score":0,"max":0}'
        if q.sub_count > 1:
            dimensions_rule = (
                f"dimensions 按小题顺序汇总，每小题一项，number 为 1 到 {q.sub_count}，"
                "把同一小题的多个给分点合并，空白小题也记录 0 分。"
                "max 填规则明确的小题满分，未明确时填 null。无法按小题拆分时填空数组。"
            )
            dimension_example = '{"number":1,"score":0,"max":null}'
        prompt = f"""【题目】第{q.index}题 {q.title}；{q.question_type or p.question_type}，共{q.sub_count}小题。
【分值】满分{q.full_score:g}，步长{q.step:g}。
【题干】{q.prompt or "未提供"}
【参考答案】{q.reference or "未提供"}
【评分规则】
{q.rubric or "按该题型常规标准评分，在评语中简要说明采用的标准"}
【补充规则】
{q.extra or "无"}
{anchors}
【网阅任务】
1. 先读实际笔迹，完整转写保留作答。明确划掉的旧字忽略，旁边的新答案保留；答题横线不算涂销。部分划掉只转写剩余字，整空划掉记〔空白〕；整题空白 transcript 为 ""。不得补全缺字。难辨字用〔?〕。
2. 按规则逐项给分。{dimensions_rule}对累加计分题，核对各项之和等于 score；有总分限制或整体等级规则时按规则处理。score 在0到{q.full_score:g}之间且符合{q.step:g}步长。规则冲突时补充规则优先；题干或参考答案字段与实际卷面不一致时，按适用的评分规则判分。
3. AI 自主确定有效分数。涂改、难辨、缺页或只读到部分作答时，给可辨认内容计分，无法确认任何给分内容时给0分。局部字迹看不清时，在 transcript 对应位置保留〔?〕；整题无法辨认时，answer_status 填 unreadable。明确空白填 blank，其他填 answered。confidence 填真实判分置信度0到1。
4. comment 用一句简短评语说明主要得失分点，避免重复原文和各项得分。
只输出以下 JSON，不输出分析过程：
{{"answer_status":"answered","confidence":0.0,"transcript":"完整作答","dimensions":[{dimension_example}],"score":0,"comment":"简短评分说明"}}"""
        return system, prompt

    review_rule = (
        "卷面与评分规则对应且分数可确定时，needs_review 填 false，即使题干或参考答案与评分规则不一致。"
        "答案区无法确认、保留字迹或涂改妨碍判分、卷面与评分规则无法对应而不能确定分数时，needs_review 填 true。"
        "答案无法辨认且影响计分时，review_reason 填 unreadable_answer；卷面与评分规则无法对应时填 rubric_mismatch；其余填 none。"
    )

    part_rule = ""
    part_example = '{"name":"内容","score":0,"max":0,"reason":"…"}'
    if q.sub_count > 1:
        part_rule = (
            f"dimensions 必须逐小题汇总，从 number 1 到 {q.sub_count} 各写一项，"
            "不使用原卷大题号。把同小题的多个空和得分点相加，0 分小题也写一项，不另列得分点。"
            "max 只填可确认的小题满分，其余填 null。逐项核对 dimensions 里 score 的合计等于总分。"
        )
        part_example = '{"number":1,"name":"第1小题","score":0,"max":null,"reason":"…"}'
    prompt = f"""【题目】第{q.index}题 {q.title}（满分 {q.full_score:g} 分，最小计分单位 {q.step:g} 分）
【题型】{q.question_type or p.question_type}（共 {q.sub_count} 小题）
【题干】{q.prompt or "（未提供）"}
【参考答案】{q.reference or "（未提供）"}
【评分规则】
{q.rubric or "（未提供，请按该题型的常规评分标准处理，并在 comment 中说明你采用的维度）"}
【补充规则】
{q.extra or "（无）"}
{anchors}
【任务】
1. 第一遍只看图片，逐空从左到右检查纸面笔迹，再使用参考答案和评分规则。区分带交叉划线、来回涂黑等明显涂销痕迹的旧字，以及仍保留在旁边或后面的新字。已明确涂销的笔迹全部跳过，即使还能认出原字。答题横线或碰到字的普通笔画本身不足以认定涂销。correction_note 简短记录有涂改的空及清楚保留的字。
2. 逐字转写有效作答，保留分段与题号。填空题按位置逐空判断：一空涂销后没有保留内容，按该空空白计分；整题还有其他作答时，在该空位置写〔空白〕。只划掉部分字时，仅转写保留的字，例如「北」被明确划掉而「半球」仍保留时，该空转写为「半球」。不得从题干、参考答案或涂销笔迹补全缺字。
3. 当卷面与评分规则对应时，按评分规则给各空或各维度独立计分。若题干或参考答案字段与当前评分规则不一致，以卷面和适用的评分规则为准，各维度分数之和不得超过满分。若题目按得分点直接累加，逐项列出各空、各小题和各解释点的实际得分（含 0 分），将它们相加得到 score，并核对评语提到的正确项都已计分。最终 score 必须是最小计分单位 {q.step:g} 的整数倍，且落在 0~{q.full_score:g} 之间。evidence 引用保留的原文，deductions 可直接说明某一空空白或缺字。
4. 用 answer_status 区分 answered（至少一处保留有效作答）、blank（答案区完整清楚，所有空均未填写或已明确涂销，且无保留作答）、unreadable（无法判定整题作答，例如图像缺失、遮挡、仅有题干或尚未加载）。确认整题空白时，score 为 0，transcript 为空字符串，needs_review 为 false，confidence 为对空白判定的置信度（确认时为 0.90~1）。
5. legibility 只衡量保留字迹是否可读，confidence 衡量按适用规则能否确定得分，与答案对错无关。答错、漏答、解释自相矛盾或明确涂销时，按规则对相应得分点计分。对仍无法辨认的有效字迹用〔?〕。{review_rule}
6. 如果评分规则之间存在冲突，以补充规则为准，并在 comment 中说明。{part_rule}

【只输出这个 JSON】
{{
  "correction_note": "有涂改时记录各空的涂销情况和保留文字，无涂改时留空",
  "answer_status": "answered",
  "transcript": "学生答案原文",
  "legibility": 0.0,
  "dimensions": [{part_example}],
  "score": 0,
  "evidence": ["原文片段"],
  "deductions": ["扣分点及依据"],
  "comment": "给学生的 1-2 句评语，指出最值得改进的一点",
  "confidence": 0.0,
  "needs_review": false,
  "review_reason": "none"
}}"""
    return system, prompt


def _norm_score(v: float, full: float, step: float) -> float:
    step = step or 1.0
    v = max(0.0, min(float(v or 0), full))
    n = round(v / step)
    v = n * step
    if v > full:
        v = full
    return round(v, 4)


def _coerce(data: dict, q: Question) -> dict:
    out = dict(data)
    out["score"] = _norm_score(data.get("score", 0), q.full_score, q.step)
    dims = []
    dimensions = data.get("dimensions")
    for d in dimensions if isinstance(dimensions, list) else []:
        if not isinstance(d, dict):
            continue
        try:
            part = {
                "name": str(d.get("name") or ""),
                "score": round(float(d["score"]), 4),
                "max": None if d.get("max") is None else round(float(d["max"]), 4),
                "reason": str(d.get("reason") or ""),
            }
            if "number" in d:
                part["number"] = d["number"]
            if isinstance(d["score"], bool) or not math.isfinite(part["score"]):
                continue
            dims.append(part)
        except Exception:
            continue
    out["dimensions"] = dims
    for k in ("evidence", "deductions"):
        v = data.get(k) or []
        out[k] = [str(x) for x in v][:8] if isinstance(v, list) else [str(v)]
    out["transcript"] = str(data.get("transcript") or "")
    out["comment"] = str(data.get("comment") or "")
    try:
        out["legibility"] = max(0.0, min(1.0, float(data.get("legibility") or 0)))
    except Exception:
        out["legibility"] = 0.0
    try:
        confidence = float(data.get("confidence") or 0)
        out["confidence"] = confidence if 0 <= confidence <= 1 and not isinstance(data.get("confidence"), bool) else 0.0
    except Exception:
        out["confidence"] = 0.0
    status = data.get("answer_status")
    raw_score = data.get("score")
    raw_confidence = data.get("confidence")
    out["blank"] = (
        status == "blank" and type(raw_score) in (int, float) and raw_score == 0
        and type(raw_confidence) in (int, float) and 0.9 <= raw_confidence <= 1
        and not out["transcript"].strip() and data.get("needs_review") is False
    )
    out["needs_review"] = not out["blank"] and (
        bool(data.get("needs_review")) or status in ("blank", "unreadable") or out["legibility"] < 0.25
    )
    if out["blank"]:
        out["comment"] = "确认空白，未作答，得 0 分。"
        if q.sub_count > 1:
            out["dimensions"] = [
                {"number": i, "name": f"第{i}小题", "score": 0, "max": None, "reason": "未作答"}
                for i in range(1, q.sub_count + 1)
            ]
    return out


def _model_sub_scores(dimensions: object, score: float, q: Question) -> list[SubScore]:
    if not isinstance(dimensions, list) or len(dimensions) != q.sub_count:
        return []

    parts = []
    for item in dimensions:
        if not isinstance(item, dict) or type(item.get("number")) is not int:
            return []
        points, full = item.get("score"), item.get("max")
        if type(points) not in (int, float) or not 0 <= points <= score:
            return []
        if full is not None and (type(full) not in (int, float) or not 0 < full <= q.full_score or points > full):
            return []
        parts.append(SubScore(item["number"], points, full))

    parts.sort(key=lambda part: part.position)
    if any(part.position != number for number, part in enumerate(parts, 1)):
        return []
    if not math.isclose(math.fsum(part.score for part in parts), score, rel_tol=0, abs_tol=0.0001):
        return []

    known_total = math.fsum(part.full if part.full is not None else part.score for part in parts)
    if all(part.full is not None for part in parts):
        if not math.isclose(known_total, q.full_score, rel_tol=0, abs_tol=0.0001):
            return []
    elif known_total > q.full_score + 0.0001:
        return []
    return parts


def _online_grade_schema(multiple_parts: bool) -> dict:
    dimension = object_schema({
        **({"number": {"type": "integer"}} if multiple_parts else {"name": {"type": "string"}}),
        "score": {"type": "number"},
        "max": {"type": ["number", "null"]},
    })
    return object_schema({
        "answer_status": {"type": "string", "enum": ["answered", "blank", "unreadable"]},
        "confidence": {"type": "number"},
        "transcript": {"type": "string"},
        "dimensions": {"type": "array", "items": dimension},
        "score": {"type": "number"},
        "comment": {"type": "string"},
    })


async def _read_grade_lines(client, png, system, prompt, q, reasoning_effort, *, diagram=None):
    instructions = """按下面的顺序逐行填写。每一行的小写字段名保持原样，无需引号。原文可以有多行。
status answered 或 blank 或 unreadable
score 总分数字
confidence 0 到 1 的置信度数字
每个小题单独一行：part 小题序号 得分 小题满分（满分未知写 ?）。单小题无需 part 行。
comment 一句评语
transcript
此处写完整学生作答，整题空白时留空
END"""
    prompt = prompt.rsplit("\n只输出以下 JSON", 1)[0] + "\n" + instructions
    system = system.removesuffix("你只输出 JSON，不输出任何解释性文字。") + "只填写指定的逐行记录。"
    if diagram is None:
        text = await client.vision_text(png, prompt, system, reasoning_effort=reasoning_effort)
    else:
        project, originals = diagram
        prompt += "\n" + drawing_grade.evidence_instructions(project,q)
        prompt += "\n转写描述学生的实际画法。关键线条看不清时降低 confidence，并在 comment 说明位置。"
        content = [{"type":"text", "text":prompt},*drawing_grade.picture_parts(png,originals)]
        text = await client.chat([{"role":"system","content":system}, {"role":"user","content":content}],
                                 json_mode=False, reasoning_effort=reasoning_effort)
    number = r"([0-9]+(?:\.[0-9]+)?)"
    pattern = (rf"status (answered|blank|unreadable)\nscore {number}\nconfidence {number}\n"
               r"((?:part [^\n]+\n)*)comment ([^\n]+)\ntranscript(?:[ \t]+|\n)([\s\S]*?)^END")
    record = re.fullmatch(pattern, text.strip().replace("\r\n", "\n"), re.MULTILINE)
    if not record:
        raise ModelJSONError("备用格式缺少完整的评分字段或结束标记")
    status, total, confidence, rows, comment, transcript = record.groups()
    total, confidence, transcript = float(total), float(confidence), transcript.strip()
    if (not 0 <= total <= q.full_score or not 0 <= confidence <= 1
            or (status == "blank" and (transcript or total != 0)) or (status == "answered" and not transcript)
            or not math.isclose(total, _norm_score(total, q.full_score, q.step), abs_tol=.0001)):
        raise ModelJSONError("备用格式中的作答状态或分数无效")
    dimensions = []
    for row in rows.splitlines():
        part = re.fullmatch(rf"part ([1-9][0-9]*) {number} (\?|[0-9]+(?:\.[0-9]+)?)", row)
        if not part:
            raise ModelJSONError("备用格式的小题分值无效")
        index, points, full = part.groups()
        dimensions.append({"number": int(index), "score": float(points), "max": None if full == "?" else float(full)})
    if (q.sub_count > 1 or dimensions) and not _model_sub_scores(dimensions, total, q):
        raise ModelJSONError("备用格式的小题数、分值或合计与题目设置不符")
    return dict(answer_status=status, score=total, confidence=confidence, dimensions=dimensions,
                comment=comment.strip(), transcript=transcript)


async def grade_crop(client: ModelClient, png: bytes, p: ProjectMeta, q: Question,
                     *, require_score: bool = False, reasoning_effort: str | None = None,
                     compact_response: bool = False, line_response: bool = False,
                     detail_total: float | None = None) -> dict:
    model_options = {"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {}
    answer_sheet = bubble.configured(p, q)
    if answer_sheet:
        if client.mock:
            marks = {"answers": answer_sheet.key, "confidence": 1.0}
            result = bubble.score_marks(answer_sheet, marks)
            result["comment"] = "离线模拟：使用答案表演示计分，未调用视觉模型。"
        else:
            result = await bubble.read_marks(client, png, answer_sheet, structured=require_score,
                                             compact_response=compact_response, line_response=line_response, **model_options)
        if require_score and q.sub_count > 1:
            result["sub_scores"] = [
                SubScore(i, part["score"], part["max"]) for i, part in enumerate(result["dimensions"], 1)
            ]
        return result
    if client.mock:
        from .llm import _mock_grade
        await asyncio.sleep(0.35)
        return _coerce(_mock_grade(png[:200].hex(), q.full_score, q.step), q)
    drawing = drawing_grade.uses_diagram(p, q)
    system, prompt = build_prompt(p, q, autonomous=require_score and (not drawing or line_response))
    if len(q.regions) > 1:
        prompt += "\n作答区截图按卷内页码从上到下拼接，分隔线两侧属于同一道题。合并续答后评分，只给这一道题的总分。"
    if require_score and not drawing:
        model_options["json_schema"] = _online_grade_schema(q.sub_count > 1)
    if compact_response and not line_response:
        prompt += ("\n重试时请输出一个紧凑的完整 JSON 对象，省去缩进、Markdown 和额外解释。"
                   "保留完整作答转写、总分和所有应列出的小题分，comment 只写一句简短的关键得失分说明。")
    if detail_total is not None:
        prompt += (
            f"\n上一轮记录总分 {detail_total:g} 分，但没有可核对的小题明细。请复查作答和规则，"
            f"按顺序明确列出 {q.sub_count} 个小题的真实得分和总分。若核对结果不同，照实给分，不凑分。"
        )
    if drawing:
        try:
            originals = [(stem_import.source_dir(p)/(key+".jpg")).read_bytes() for key in q.prompt_pages]
        except OSError as exc:
            raise ModelError("原题图片缺失，请重新导入题干") from exc
        if line_response and require_score:
            data = await _read_grade_lines(client, png, system, prompt, q, reasoning_effort, diagram=(p, originals))
        else:
            data = await drawing_grade.read_score(client, png, originals, p, q, system, prompt, model_options,
                                                  highlight=p.subject == "地理")
    elif line_response and require_score:
        data = await _read_grade_lines(client, png, system, prompt, q, reasoning_effort)
    else:
        data = await client.vision(png, prompt, system=system, **model_options)
    score = data.get("score") if isinstance(data, dict) else None
    try:
        valid = not isinstance(score, bool) and math.isfinite(float(score)) and 0 <= float(score) <= q.full_score
    except (TypeError, ValueError, OverflowError):
        valid = False
    if not valid:
        if require_score:
            raise ModelJSONError("模型的评分回复缺少有效总分")
        raise ModelError("模型未返回有效分数")
    if require_score:
        transcript, status = data.get("transcript"), data.get("answer_status")
        confidence = data.get("confidence")
        if (not isinstance(transcript, str) or status not in ("answered", "blank", "unreadable")
                or type(confidence) not in (int, float) or not 0 <= confidence <= 1
                or (status == "answered" and not transcript.strip())
                or (status == "blank" and (transcript.strip() or float(score) != 0))):
            raise ModelJSONError("模型返回的作答状态、转写或置信度缺失或矛盾")
        data = {**data, "needs_review": drawing and data.get("needs_review") is True,
                "review_reason": "none"}
        if drawing and line_response:
            data["legibility"] = 1.0 if status != "unreadable" else 0.0
    result = _coerce(data, q)
    if drawing and not result["blank"]:
        result["needs_review"] |= result["confidence"] < .8
    if require_score and q.sub_count > 1:
        result["sub_scores"] = _model_sub_scores(data.get("dimensions"), result["score"], q)
        if not result["sub_scores"] and not result["blank"] and data.get("dimensions") != []:
            raise ModelJSONError("模型返回的小题分数缺失或合计不符")
    return result


async def _grade_with_details(client: ModelClient, png: bytes, p: ProjectMeta, q: Question) -> dict:
    data = await grade_crop(client, png, p, q)
    if q.sub_count <= 1 or client.mock or bubble.configured(p, q):
        return data
    if local_scores.reconcile(q, data["score"], data.get("dimensions", []))[0]:
        return data
    try:
        retry = await grade_crop(client, png, p, q, compact_response=True, detail_total=data["score"])
    except (ModelError, httpx.RequestError):
        return data
    parts, _ = local_scores.reconcile(q, retry["score"], retry.get("dimensions", []))
    if parts and local_scores.same_score(retry["score"], data["score"]):
        return {**data, "dimensions": retry["dimensions"],
                "needs_review": bool(data.get("needs_review") or retry.get("needs_review"))}
    return data

async def grade_local(client: ModelClient, png: bytes, p: ProjectMeta, q: Question,
                      *, double_pass: bool = False, review_threshold: float = 0.5) -> dict:
    data = await _grade_with_details(client, png, p, q)
    if not double_pass or client.mock:
        return data

    data2 = await grade_crop(client, png, p, q)
    gap = abs(float(data.get("score", 0)) - float(data2.get("score", 0)))
    raw = data.setdefault("raw", {})
    raw.update(pass1=data.get("score"), pass2=data2.get("score"), gap=gap, double_pass_disagreement=False)
    if drawing_grade.uses_diagram(p, q) and data2.get("needs_review"):
        data["needs_review"] = True
    if "choices" in raw:
        changed = raw["choices"] != data2.get("raw", {}).get("choices")
        if changed or data2.get("needs_review"):
            data["needs_review"] = True
            raw["double_pass_disagreement"] = changed
            data["comment"] += " 两次填涂识别不一致或需复核。"
    elif data.get("blank") != data2.get("blank"):
        data["needs_review"] = True
        raw["double_pass_disagreement"] = True
        data["comment"] += " 两次空白判定不一致。"
    elif gap > review_threshold * q.step:
        data["needs_review"] = True
        raw["double_pass_disagreement"] = True
        data["score"] = _norm_score(
            (float(data.get("score", 0)) + float(data2.get("score", 0))) / 2,
            q.full_score, q.step)
    if q.sub_count > 1 and "choices" not in raw:
        first, _ = local_scores.reconcile(q, raw["pass1"], data.get("dimensions", []))
        second, _ = local_scores.reconcile(q, raw["pass2"], data2.get("dimensions", []))
        if first and second and first != second:
            data["needs_review"] = True
            raw["double_pass_disagreement"] = True
        if (second and local_scores.same_score(data["score"], raw["pass2"])
                and not local_scores.reconcile(q, data["score"], data.get("dimensions", []))[0]):
            data["dimensions"] = data2["dimensions"]
        elif first and second and not local_scores.same_score(data["score"], raw["pass1"]):
            averaged = [
                {"number": i, "name": f"第{i}小题", "score": (first[i] + second[i]) / 2,
                 "max": None, "reason": "两次评分的平均值"}
                for i in first
            ]
            if local_scores.reconcile(q, data["score"], averaged)[0]:
                data["dimensions"] = averaged
    return data


async def grade_batch(
    pid: str,
    question_ids: list[str] | None = None,
    on_progress: Callable[[JobState], None] | None = None,
    *, failed_items: set[tuple[int, str]] | None = None, double_pass: bool = False,
) -> JobState:
    settings = load_settings()
    model_cfg = settings["model"]
    grading_cfg = settings["grading"]
    client = ModelClient()
    p = store.load_project(pid)
    if not p.paper_file:
        raise ValueError("尚未上传答题卡 PDF")

    qs = [q for q in p.questions if (not question_ids or q.id in question_ids)]
    qs = [q for q in qs if q.regions]
    if not qs:
        raise ValueError("没有可批改的题目：请先为题目框选答案区域")

    groups = pdfops.split_pages(p.paper_file, store.project_dir(pid) / "pages", p.pages_per_student)
    CANCEL.discard(pid)
    work = [(si, pages, q) for si, pages in enumerate(groups) for q in qs
            if failed_items is None or (si, q.id) in failed_items]
    total = len(work)
    action = "逐份定位并批阅" if p.auto_layout else "开始批阅"
    job = JobState(running=True, total=total, started=time.time(),
                   message=f"{action} {len(groups)} 份试卷 × {len(qs)} 道题")
    JOB[pid] = job

    concurrency = 1 if failed_items is not None else max(1, int(model_cfg.get("concurrency") or 1))
    sem = asyncio.Semaphore(concurrency)
    buffer: list[ResultItem] = []
    lock = asyncio.Lock()
    layouts: dict[int, asyncio.Task] = {}
    alignment = CardAlignment(p.paper_file)

    async def one(si: int, pages: list[int], q: Question) -> ResultItem:
        region = q.regions[0]
        areas, errors = None, None
        t0 = time.time()
        candidate = {"student": f"学生{si + 1:02d}", "identity_review": p.auto_layout}
        try:
            if p.auto_layout:
                if si not in layouts:
                    layouts[si] = asyncio.create_task(card_layout.locate_student(client, p, pages, sem, alignment))
                areas, detected, errors = await layouts[si]
                candidate.update(detected)
                candidate["student"] = candidate["student"] or f"学生{si + 1:02d}"
            png, regions = await asyncio.to_thread(answer_image, p, q, pages, int(grading_cfg.get("dpi") or 200), areas, errors)
            region = regions[0]
            async with sem:
                data = await grade_local(client, png, p, q, double_pass=double_pass,
                                         review_threshold=float(grading_cfg.get("review_threshold") or 0.5))
            item = ResultItem(
                **candidate, student_index=si, region=region, regions=regions if len(regions) > 1 else [],
                question_id=q.id, question_index=q.index, page=region.page,
                score=float(data.get("score", 0)),
                transcript=data.get("transcript", ""),
                dimensions=data.get("dimensions", []),
                evidence=data.get("evidence", []),
                deductions=data.get("deductions", []),
                comment=data.get("comment", ""),
                confidence=float(data.get("confidence", 0)),
                needs_review=bool(data.get("needs_review")),
                elapsed=round(time.time() - t0, 2),
                raw=data.get("raw", {}),
            )
        except Exception as e:
            item = ResultItem(
                **candidate, student_index=si,
                question_id=q.id, question_index=q.index, page=region.page,
                error=str(e)[:300], elapsed=round(time.time() - t0, 2),
            )
        return item

    tasks = [asyncio.create_task(one(si, pages, q)) for si, pages, q in work]

    try:
        for fut in asyncio.as_completed(tasks):
            item = await fut
            async with lock:
                buffer.append(item)
                job.done += 1
                if item.error:
                    job.failed += 1
                job.current = f"{item.student} · 第{item.question_index}题"
                if on_progress:
                    on_progress(job)
                if len(buffer) >= 5:
                    store.upsert_results(pid, buffer)
                    buffer.clear()
            if pid in CANCEL:
                job.message = "已中止"
                break
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if buffer:
            store.upsert_results(pid, buffer)
        await asyncio.gather(*tasks, return_exceptions=True)
    job.finished = time.time()
    if pid in CANCEL:
        CANCEL.discard(pid)
    else:
        job.message = f"完成：成功 {job.done - job.failed} 条，失败 {job.failed} 条"
    job.running = False
    JOB[pid] = job
    return job


JOB: dict[str, JobState] = {}
CANCEL: set[str] = set()


def get_job(pid: str) -> JobState:
    return JOB.get(pid) or JobState()


def cancel(pid: str) -> bool:
    if pid in JOB and JOB[pid].running:
        CANCEL.add(pid)
        return True
    return False


async def draft_rubric(p: ProjectMeta, q: Question, materials: str) -> str:
    client = ModelClient()
    if client.mock:
        return (
            "## 评分维度\n"
            f"1. 内容（{q.full_score * 0.5:g} 分）：观点是否明确、论据是否充分且与论点相关。\n"
            f"2. 表达（{q.full_score * 0.3:g} 分）：语言是否通顺，结构是否清晰，术语使用是否准确。\n"
            f"3. 发展（{q.full_score * 0.2:g} 分）：是否有思辨深度、独到见解或有效的迁移。\n\n"
            "## 扣分项\n- 缺少明确观点表述，总分不超过满分的 60%。\n- 论据与观点脱节，每处扣 1 分，累计不超过 3 分。"
        )
    prompt = f"""请为下面这道题起草一份可直接用于 AI 阅卷的评分规则。

【年级/科目】{p.grade} / {p.subject}
【题型】{q.question_type or p.question_type}
【题目】{q.title}
【满分】{q.full_score:g} 分，最小计分单位 {q.step:g} 分
【题干】{q.prompt}
【参考答案】{q.reference}
【教师提供的材料】
{materials or "（无，请依据该题型的通行评分标准起草）"}

要求：
1. 用 Markdown 分节：评分维度、各维度分值、可观察的判断标准、常见扣分项。
2. 判断标准必须可执行，避免「较好」「一般」这类无法量化的措辞，改成「能指出……并给出……例子」。
3. 维度分值之和必须等于 {q.full_score:g} 分。
4. 直接输出规则正文，不要任何前言或解释。"""
    msgs = [{"role": "system", "content": "你是高中命题与阅卷专家，擅长把模糊的评分标准改写成可执行条款。"},
            {"role": "user", "content": prompt}]
    return await client.chat(msgs, json_mode=False)


async def optimize_rubric(p: ProjectMeta, q: Question, text: str) -> str:
    client = ModelClient()
    if client.mock:
        return text + "\n\n## 可执行化补充\n- 观点明确：能用一句话概括中心论点，且全文围绕该论点展开。\n- 论据有效：每个分论点至少有一个具体事例，并说明事例与论点的关联。\n- 结构完整：具备引入、展开、收束三个层次。"
    prompt = f"""下面是一位教师写的评分规则，请把它改写成 AI 可以直接执行的形式。

科目：{p.subject}　题型：{q.question_type or p.question_type}　满分：{q.full_score:g} 分　步长：{q.step:g} 分

【原始规则】
{text}

改写要求：
1. 保留教师原意，不新增评分维度，不改变分值分配。
2. 把模糊表述替换为可观察、可判定的行为描述。
3. 补充「常见扣分情形 → 扣几分」的对应表。
4. 输出 Markdown，不要前言。"""
    msgs = [{"role": "system", "content": "你是评分规则工程师，只做改写，不做评价。"},
            {"role": "user", "content": prompt}]
    return await client.chat(msgs, json_mode=False)
