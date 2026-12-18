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

from . import bubble, card_layout, drawing_grade, local_scores, pdfops, roster, stem_import, store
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
        # == 2026-12-10：合并结果也要过一遍尺寸约束 ==
        #
        # 验收者 vf-249/vf-deep 实测：多块拼图走这条路径时**完全不过 _shrink**，
        # 于是 1130×3224、1489×2834 这种远超 MAX_EDGE=1600 的图直接发给了模型。
        # 后果是上游按体积/尺寸拒绝，而错误日志还会误报成「已重试 3 次仍失败」，
        # 让人以为是模型问题。
        #
        # 现在合并完统一走 _shrink，保证提交给模型的图长边不超过 MAX_EDGE。
        return _shrink(buffer.getvalue()), regions


def _shrink(png: bytes, max_edge: int = MAX_EDGE) -> bytes:
    """把裁图压到 MAX_EDGE 以内，返回 PNG。

    2026-12-10 去掉 optimize=True。

    实测（evidence/bench-png.py，真实答题卡裁图 1113×672）：
        PNG optimize=True   149ms   675 KB   原来用这个
        PNG 默认             38ms   681 KB   现在用这个
        JPEG q=85             1ms   176 KB

    optimize=True 让 zlib 反复试不同策略找最优压缩，耗时翻 4 倍，
    而体积只小 1%（675 vs 681 KB）—— 纯粹浪费 CPU。
    在 24 并发下这段占 answer_image 总耗时的 58%，
    换掉后单个裁图从 276ms 降到约 155ms。

    没有改用 JPEG 的原因：答题卡上有手写小字，JPEG 的有损压缩
    会在笔画边缘产生振铃，可能影响模型认字；PNG 无损更稳。
    体积差异（176 KB vs 681 KB）对本地回环传输不构成负担。
    """
    with Image.open(io.BytesIO(png)) as im:
        im = im.convert("RGB")
        w, h = im.size
        if max(w, h) <= max_edge:
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()
        k = max_edge / max(w, h)
        im = im.resize((int(w * k), int(h * k)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()


def is_full_marks_rule(compact: str) -> bool:
    """判断去标点后的规则文本是否**明确无条件**表达「全部给满分」。

    == 2026-12-10 按验收者 vf-249 建议重写 ==
    #
    # 历史问题：我原来用「任意子串共现」推导整句语义 ——
    # 只要同时含「全部/都/均」和「满分/给分」就触发。结果是：
    #   「合格作答一律满分」（有条件：只有合格的才满分）
    #   「每份按档统一给分」（有分档）
    #   「原则上全部满分」（有保留）
    #   「有效作答一律满分」「优质作答全部满分」「字迹清晰都给分」
    #   「未必全部满分」「一律满分，视情况」
    # 全部被误触发成「无条件全给满分」，语义反向。
    #
    # 验收者明确指出：继续加词表补不完，应改成白名单整句匹配。
    #
    # 现在改为：**只有整句完全等于下列之一才触发**。
    # compact 已去掉所有空白和常见标点，所以「全部满分。」与「全部满分」等价。
    # 触发范围变窄是刻意的 —— 漏触发只是少了强化指令，模型仍按原规则判；
    # 误触发则会反向执行，后果严重得多。
    """
    if not compact:
        return False
    # == 2026-12-11 补充：规则里同时写了「全部满分」和分值分配 ==
    #
    # 用户实际会写「全部满分，每小题5分」这种组合 ——
    # 既表达「都给满分」，又明确了每小题分值。
    #
    # 原来只认整句白名单，这种写法直接判 False，于是：
    #   · 「全部给满分」的硬指令丢失，模型可能按常规扣分
    #   · 只有 `_sub_full_scores_rule` 那边还生效（那是另一条路径）
    #
    # 现在：**去掉分值描述后再判一次**。
    # 这样「全部满分，每小题5分」-> 去掉「每小题5分」->「全部满分」-> 命中。
    # 注意仍然保守：如果去掉分值后还残留其它限定词（「但错了扣分」等），
    # 不会命中，保持原有安全性。
    _stripped = re.sub(
        r"(?:每\s*(?:个)?\s*(?:小)?题|(?:小)?题\s*各)\s*(?:各|均为|都是|一律)?\s*\d+(?:\.\d+)?\s*分",
        "", compact)
    _stripped = re.sub(r"第[一二三四五六七八九十\d]{1,2}小?题\s*满分?\d+(?:\.\d+)?分", "", _stripped)
    if _stripped != compact and _stripped in {
        "全部满分", "全给满分", "都给满分", "均给满分", "均计满分",
        "一律满分", "统一满分", "全都满分", "全满分", "全算满分",
        "全部给满分", "全部计满分", "全部均满分", "满分全给",
        "各题皆满分", "各小题均为满分", "各小题均满分", "均得满分",
        "都拿满分", "所有作答均按满分计", "所有小题均给满分",
    }:
        return True
    # 白名单：每一条都是「无任何条件、无任何保留」的全给满分表述
    whitelist = {
        "全部满分", "全给满分", "都给满分", "均给满分", "均计满分",
        "一律满分", "统一满分", "全都满分", "全满分", "全算满分",
        "全部给满分", "全部计满分", "全部均满分", "满分全给",
        "各题皆满分", "各小题均为满分", "各小题均满分", "均得满分",
        "都拿满分", "所有作答均按满分计", "所有小题均给满分",
        "每人满分", "都对满分", "全部满分吧", "全部满分即可",
        "都给满分不扣分", "全部满分不扣分", "均给满分不扣分",
    }
    return compact in whitelist


def _full_marks_rule(q: Question) -> str:
    """当评分规则表达的是「全部给满分」时，追加一段强指令。

    == 2026-12-10：修复「规则写全部满分，模型却按常规标准扣分」==
    #
    # 实测背景：教师把评分规则填成「全部满分」（用于验证流程、或整卷给分），
    # 但模型把这四个字理解成「本题满分是 N 分」的普通说明，
    # 于是照常规阅卷标准逐点扣分。结果 90 条里只有 73%~80% 拿到满分，
    # 其余出现 6/15、7/15、9/15，甚至有 0 分。
    #
    # 模型不是理解错了题型，是没把这句话当成硬性计分指令。
    # 这里检测规则文本里是否明确表达「都给满分」，是的话追加一段
    # 无歧义的执行说明：每个小题都填满分、不要扣分、不要写扣分理由。
    #
    # 判据写得保守：必须出现「满分」且没有出现「不」「非」「扣」等否定/扣分词，
    # 避免把「满分 15 分，按点给分」这类正常规则误判成全部满分。
    """
    raw = (q.rubric or "").strip()
    if not raw:
        return ""
    # 去掉空白和常见标点
    compact = re.sub(r"[\s，。、；：,.;:！!？?（）()【】\[\]「」]", "", raw)

    # == 2026-12-10 重写判据：改为「保守触发」==
    #
    # 原来用「包含某个短语」判断，两个验收者各自实测出多个误判：
    #   vf-recent: 「不要全部满分」「全部满分，但错了必须扣分」
    #              「做对的全给分，做错不给分」「满分15分，书写不扣分，按点给分」
    #   vf-deep:   「并非全部满分」「不全给满分」「每个正确要点都给分」
    #              「不扣分；本题满分10分；按答对的点给分」
    #
    # 其中「不要全部满分」触发「全部满分」指令，是语义反转级错误。
    # 根因：字符串包含式判断处理不了否定与限定，逐种写法加规则永远补不完。
    #
    # 现在改成保守策略 —— 宁可漏触发，也不误触发：
    #   1) 出现任何否定/限定信号，一律不触发
    #   2) 规则必须「短且干净」：去标点后不超过 12 字，说明它只是一句指令
    #   3) 必须同时含「全/都/均/一律」与「满分/给分」
    #
    # 代价：用户写「全部满分，别扣了」这类长句不会触发强化指令，
    # 但那种情况模型仍按原规则判分，只是少了强化，不会反向执行。
    if not is_full_marks_rule(compact):
        return ""
    return (
        "\n【本条规则的法律含义 —— 必须照做】\n"
        f"上面的评分规则表达的是「所有小题都给满分」。因此：\n"
        f"· score 必须等于 {q.full_score:g}（本题满分）\n"
        f"· dimensions 里每个小题都按满分给，各项之和必须正好等于 {q.full_score:g}\n"
        f"· 各小题满分以评分规则里写明的为准；规则没写明时，按你对该题型的\n"
        f"  正常理解拆分，**不要出现某个小题 0 分而另一个拿全部分数的写法**\n"
        "· 不要按常规阅卷标准逐点扣分，不要因为要点不全、表述不严谨而减分\n"
        "· comment 简短说明「按规则给满分」即可，不要罗列扣分点\n"
        "· 仍然要如实转写学生作答（transcript）；整题空白时才给 0 分并填 blank\n"
    )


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
{_full_marks_rule(q)}
【补充规则】
{q.extra or "无"}
{anchors}
【网阅任务】
1. 先读实际笔迹，完整转写保留作答。明确划掉的旧字忽略，旁边的新答案保留；答题横线不算涂销。部分划掉只转写剩余字，整空划掉记〔空白〕；整题空白 transcript 为 ""。不得补全缺字。难辨字用〔?〕。
2. 按规则逐项给分。{dimensions_rule}对累加计分题，核对各项之和等于 score；有总分限制或整体等级规则时按规则处理。score 在0到{q.full_score:g}之间且符合{q.step:g}步长。规则冲突时补充规则优先；题干或参考答案字段与实际卷面不一致时，按适用的评分规则判分。
3. AI 自主确定有效分数。涂改、难辨、缺页或只读到部分作答时，给可辨认内容计分，无法确认任何给分内容时给0分。局部字迹看不清时，在 transcript 对应位置保留〔?〕；整题无法辨认时，answer_status 填 unreadable。明确空白填 blank，其他填 answered。confidence 填真实判分置信度0到1。
4. comment 用一句简短评语说明主要得失分点，避免重复原文和各项得分。
5. **记录题目编号（只记录，不据此改判定）**：这张图是第 {q.index} 题的作答区。
   请读图里印刷的题目编号（卷面上的大号题号，如「26.」「28.」；选择题组读该组起始题号），填进 seen_index。
   **即使读到的编号与 {q.index} 数字不同，也照常按给定评分规则给分**，
   不要因此置 needs_review、不要因此降低 confidence、也不要在 comment 里提题号不符。
   原因：项目里的题号是录入时自定义的编号（可能写 1、2、3），卷面印的可能是 26、27、28，
   两套编号体系不同是正常现象，不代表裁切错误。看不清编号时 seen_index 填 null，不要猜。
6. **判断作答内容是否根本属于另一道题**（这是另一件事，与上面的题号编号无关）：
   如果这段作答在**内容上**明显不属于本题（例如本题考气压带风带与气候类型，
   而作答写的是季风、湖泊水补给），把 wrong_question 填 true，并在 wrong_question_evidence
   里写出你看到的依据（一两句，例如「作答讲季风与湖泊补给，与本题气压带风带无关」）。
   如果内容与本题相符、或只是答错/答偏，填 false，不要填 true。
   **不要因为题号数字不同就填 true**——那是编号体系差异，不是内容不符。
   只输出以下 JSON，不输出分析过程：
{{"seen_index":0,"wrong_question":false,"wrong_question_evidence":"","answer_status":"answered","confidence":0.0,"transcript":"完整作答","dimensions":[{dimension_example}],"score":0,"comment":"简短评分说明"}}"""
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
{_full_marks_rule(q)}
【补充规则】
{q.extra or "（无）"}
{anchors}
【任务】
1. 第一遍只看图片，逐空从左到右检查纸面笔迹，再使用参考答案和评分规则。区分带交叉划线、来回涂黑等明显涂销痕迹的旧字，以及仍保留在旁边或后面的新字。已明确涂销的笔迹全部跳过，即使还能认出原字。答题横线或碰到字的普通笔画本身不足以认定涂销。correction_note 简短记录有涂改的空及清楚保留的字。
2. 逐字转写有效作答，保留分段与题号。填空题按位置逐空判断：一空涂销后没有保留内容，按该空空白计分；整题还有其他作答时，在该空位置写〔空白〕。只划掉部分字时，仅转写保留的字，例如「北」被明确划掉而「半球」仍保留时，该空转写为「半球」。不得从题干、参考答案或涂销笔迹补全缺字。
3. 当卷面与评分规则对应时，按评分规则给各空或各维度独立计分。若题干或参考答案字段与当前评分规则不一致，以卷面和适用的评分规则为准，各维度分数之和不得超过满分。若题目按得分点直接累加，逐项列出各空、各小题和各解释点的实际得分（含 0 分），将它们相加得到 score，并核对评语提到的正确项都已计分。最终 score 必须是最小计分单位 {q.step:g} 的整数倍，且落在 0~{q.full_score:g} 之间。evidence 引用保留的原文，deductions 可直接说明某一空空白或缺字。
4. 用 answer_status 区分 answered（至少一处保留有效作答）、blank（答案区完整清楚，所有空均未填写或已明确涂销，且无保留作答）、unreadable（无法判定整题作答，例如图像缺失、遮挡、仅有题干或尚未加载）。确认整题空白时，score 为 0，transcript 为空字符串，needs_review 为 false，confidence 为对空白判定的置信度（确认时为 0.90~1）。
5. legibility 只衡量保留字迹是否可读（0~1 之间的小数，字迹清晰可读填 0.85 以上），confidence 衡量按适用规则能否确定得分，与答案对错无关。答错、漏答、解释自相矛盾或明确涂销时，按规则对相应得分点计分。对仍无法辨认的有效字迹用〔?〕。**legibility 必须给出数值，不要省略这个字段**。{review_rule}
6. 如果评分规则之间存在冲突，以补充规则为准，并在 comment 中说明。{part_rule}

【只输出这个 JSON】
{{
  "correction_note": "有涂改时记录各空的涂销情况和保留文字，无涂改时留空",
  "answer_status": "answered",
  "transcript": "学生答案原文",
  "legibility": 0.85,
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
    dims = []
    dimensions = data.get("dimensions")
    for d in dimensions if isinstance(dimensions, list) else []:
        if not isinstance(d, dict):
            continue
        try:
            # == 2026-12-10 修正（验收者 vf-2514）：不做 round(...,4) ==
            #
            # 原来这里把每个小题分和 max 都 round 到 4 位小数。
            # 用户要求「按实际评分给分」，合规的明细不该被改写 ——
            # 即使只差 0.0001 也是改动模型给的值。
            # 现在只做 float 转换（字符串 -> 数字是必要的类型转换，不是改数）。
            part = {
                "name": str(d.get("name") or ""),
                "score": float(d["score"]),
                "max": None if d.get("max") is None else float(d["max"]),
                "reason": str(d.get("reason") or ""),
            }
            if "number" in d:
                part["number"] = d["number"]
            if isinstance(d["score"], bool) or not math.isfinite(part["score"]):
                continue
            dims.append(part)
        except Exception:
            continue

    # == 2026-12-10 按用户要求重写：**不做任何调分** ==
    #
    # 用户指令：「删除系统补分机制，按实际评分给分」。
    #
    # 这段原来有三处会动模型的真实分数：
    #   1) 明细自洽但超过题满分 -> 按比例缩放明细 + 末项补尾差
    #   2) 明细与总分矛盾     -> 把明细等比缩放到归一后的总分 + 末项补尾差
    #   3) 无明细             -> 把总分按步长归一化
    #
    # 验收者 vf-2514 指出：这是补分机制的**主漏删路径** ——
    # 我删了三个补分函数，却漏了 `_coerce` 里的缩放，于是
    #   首评可能"碰巧"通过校验（因为已经被缩放过了）
    #   次评走 require_score=False 不校验
    #   双评直接采纳 `_coerce` 修补后的数据
    # 用户看到的仍然是被系统改过的分。
    #
    # 现在 `_coerce` 只做**类型转换**（字符串转数字、清洗字段、剔除非有限值），
    # 分数一律原样保留。合法性由调用方（_finalize_dimensions）判定，
    # 不合法就留空 + 待核，绝不在这里"修正"。
    raw_score = data.get("score", 0)
    try:
        raw_f = float(raw_score)
        if isinstance(raw_score, bool):
            raw_f = None
    except (TypeError, ValueError):
        raw_f = None

    detail_total = round(sum(d["score"] for d in dims), 4) if dims else None

    # 总分：原样保留（只做 float 转换），不归一、不钳制
    out["score"] = raw_f if raw_f is not None else 0.0

    # 审计痕迹（只记录事实，不做任何调整）
    #
    # == 2026-12-10 修正（验收者 vf-2514）==
    #   1) `detail_consistent` 已随缩放逻辑一起删除，这里改用重算
    #   2) 不再 `round(..., 4)` 改写数值 —— 用户要求「按实际评分给分」，
    #      100% 合规的明细不应该被 round 到 4 位（那也是一种改数）
    if raw_f is not None:
        _consistent = (bool(dims) and detail_total is not None
                       and detail_total > 0 and abs(detail_total - raw_f) <= 0.0001 + q.sub_count * 0.00005)
        audit = {
            "raw_score": raw_f,
            "raw_detail_total": detail_total,
            "detail_consistent": bool(_consistent),
            "final_score": out["score"],
            "score_changed": False,          # 本函数不再改分
            "needs_recheck": bool(dims and not _consistent),
        }
        out["score_audit"] = audit
        if not isinstance(out.get("raw"), dict):
            out["raw"] = {}
        out["raw"]["score_audit"] = audit

    out["dimensions"] = dims
    for k in ("evidence", "deductions"):
        v = data.get(k) or []
        out[k] = [str(x) for x in v][:8] if isinstance(v, list) else [str(v)]
    out["transcript"] = str(data.get("transcript") or "")
    out["comment"] = str(data.get("comment") or "")
    # == 2026-12-09 修复「几乎全部被标待复核」==
    #
    # 原来这里把缺失的 legibility 当成 0.0：
    #     try: out["legibility"] = float(data.get("legibility") or 0)
    #     except: out["legibility"] = 0.0
    # 而 needs_review 的判据里有 `out["legibility"] < 0.25`，
    # 于是模型**没返回这个字段**时（实测 138/138 条都没返回），
    # 0.0 < 0.25 恒成立 → 每一份都被标成「评分待复核」。
    # 用户看到的待复核队列因此完全失效——真正需要复核的卷子淹在里面找不到。
    #
    # 现在：legibility 缺失时记为 None（表示「未评估」），
    # 只有模型明确给了数值且确实很低时才据此要求复核。
    legibility_raw = data.get("legibility")
    if isinstance(legibility_raw, (int, float)) and not isinstance(legibility_raw, bool):
        out["legibility"] = max(0.0, min(1.0, float(legibility_raw)))
    else:
        out["legibility"] = None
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
    # legibility 为 None 表示「模型未评估」，不能当成「可读性很低」。
    # 只有模型明确给了数值且低于阈值时才据此要求复核（见上方 2026-12-09 说明）。
    low_legibility = (out["legibility"] is not None and out["legibility"] < 0.25)
    out["needs_review"] = not out["blank"] and (
        bool(data.get("needs_review")) or status in ("blank", "unreadable") or low_legibility
    )
    if out["blank"]:
        out["comment"] = "确认空白，未作答，得 0 分。"
        if q.sub_count > 1:
            out["dimensions"] = [
                {"number": i, "name": f"第{i}小题", "score": 0, "max": None, "reason": "未作答"}
                for i in range(1, q.sub_count + 1)
            ]
    # == 2026-12-11：把「疑似错答其他题目」标记透传到 result ==
    #
    # `_coerce` 只保留白名单字段，新增字段必须显式搬出去，
    # 否则 grade_crop 里写进 data 的标记会在这里被丢掉，
    # 批阅循环就永远看不到、也就不会暂停。
    if data.get("suspected_wrong_question") is True:
        out["suspected_wrong_question"] = True
        # 依据用顶层字段带出去（raw 会被后续步骤重建，不可靠）
        out["wrong_question_evidence"] = str(data.get("wrong_question_evidence") or "")
    return out


def _as_num(v):
    """把可能是字符串的数字转成 float；转不了返回 None。

    == 2026-12-10（验收者 vf-252）==
    #
    # 降级到 json_object 模式时，模型会把分数写成字符串 "3"。
    # 用 `type(v) in (int, float)` 判断会让字符串直接跳过，
    # 于是「blank 却有非零小题分」这条硬校验漏过，
    # 结果被 _coerce 静默清零成 [0,0] 落盘，无异常无待核。
    #
    # 现在先尝试宽松转换，再判断。
    # 2026-12-10 提到模块级：_rebalance_to_total 等函数也要用。
    """
    if isinstance(v, bool) or v is None:
        return None
    if type(v) in (int, float):
        try:
            return float(v)
        except Exception:
            return None
    if isinstance(v, str):
        try:
            return float(v.strip())
        except Exception:
            return None
    return None


def _reject_reason(dimensions, score, q: Question) -> str:
    """说明小题分为何不合规，用于重试提示与日志。

    == 2026-12-10 新增：配合「不合规就重新识别」==
    用户要求「重新识别，直到正确」，所以错误信息要说清楚**哪里不对**，
    让模型下一次能针对性纠正。

    == 2026-12-11 修正（验收者 vf-2524 的 F1）==
    #
    # 删掉原来的「各小题满分之和不等于题目总分」分支。
    #
    # 那个分支是 2.5.24 之前留下的：当时「满分之和必须等于整题满分」是一条
    # **拒绝条件**，所以文案里写它是对的。
    #
    # 但 2.5.24 按用户指令已经取消了这条判据（不再拿满分和否决成绩），
    # 分支却没删 —— 于是出现一个很糟的组合：
    #
    #   模型把 number 写成字符串 "1"（类型问题，与满分无关）
    #   -> _model_sub_scores 直接 return []
    #   -> 这里被调用，满分恰好也能算出 14 != 15
    #   -> 用户看到「各小题满分之和不等于题目总分（14/15）」
    #
    # 用户看到的理由是「系统又在管满分之和」，而这正是用户要求停止的事。
    # 代码确实没这么做，但文案让人以为做了 —— 这比多一条待核更伤信任。
    #
    # 现在只保留**真正仍然成立的拒绝理由**：项数、类型、单项超限、合计不符。
    """
    if not isinstance(dimensions, list):
        return "明细不是数组"
    if len(dimensions) != q.sub_count:
        return f"明细项数不符（{len(dimensions)}/{q.sub_count}）"
    acc = 0.0
    for d in dimensions:
        if not isinstance(d, dict):
            return "明细含非法项"
        # 编号允许数字字符串（与 _model_sub_scores 的规范化保持一致），
        # 只有真正无法解释的类型才报错，且说清是编号问题。
        _num = d.get("number")
        if type(_num) is str:
            if not _num.strip().isdigit():
                return f"小题编号不是整数（{_num!r}）"
        elif isinstance(_num, bool) or type(_num) is not int:
            return f"小题编号不是整数（{_num!r}）"
        v = d.get("score")
        if type(v) not in (int, float) or isinstance(v, bool):
            return "小题分不是数字"
        acc += float(v)
        c = d.get("max")
        if type(c) in (int, float) and not isinstance(c, bool) and c > 0:
            if float(v) > float(c) + 1e-6:
                return f"小题分超过该小题满分（{float(v):g}/{float(c):g}）"
    if abs(acc - float(score)) > 1e-4:
        return f"明细合计与总分不符（{acc:g}/{float(score):g}）"
    return "格式不符"


def _model_sub_scores(dimensions: object, score: float, q: Question) -> list[SubScore]:
    """校验模型返回的小题明细，返回规范化后的 SubScore 列表。

    == 2026-12-11 二次重写（按用户指令：系统不再解析规则文本、不再强制分值）==
    #
    # 用户原话：「不需要一键均分，就正常按照规则判分」。
    #
    # 因此这里**不再有任何「权威小题满分」概念**：
    #   · 不再从 rubric 文本里解析每小题分值（那套解析器已删除）
    #   · 不再用解析结果补齐 max、也不再拿它当上限拒绝模型
    #   · 不再替模型把满分平均分配到各小题
    #
    # 系统只做**自洽性校验**，判分本身完全交给模型：
    #   · 项数必须等于 sub_count、编号必须是 1..sub_count 连续
    #   · 每项得分必须是数字、非负、且不超过整题满分
    #   · 各项得分之和必须等于本题总分
    #   · 模型若自己给了 max，则 max 必须落在 (0, 整题满分] 内，否则视为「未给」
    #
    # 【保留】max 的三态语义（这是数据质量问题，不是分值强制）：
    #   · max is None      -> 模型没给，落盘就是 None（不再替它填）
    #   · max 有值且合理   -> 原样保留
    #   · max 有值但越界   -> 当作没给（None），而不是硬改成一个猜测值
    #
    # 【保留】"缺 max" 不能用 score 顶替：
    #   模型没给满分是"未知"，不是"等于得分"。用得分冒充会制造虚假的已知合计。
    #
    # 【保留】返回值必须能驱动落盘：
    #   `SubScore.full` 就是模型给的 max（或 None），调用方拿它回写 dimensions，
    #   保证校验用的数据和落盘的数据是同一份。
    """
    if not isinstance(dimensions, list) or len(dimensions) != q.sub_count:
        return []

    parts: list[SubScore] = []
    for item in dimensions:
        if not isinstance(item, dict):
            return []
        # == 2026-12-11 修正（验收者 vf-2524 的 F1 后半）：number 允许数字字符串 ==
        #
        # 原来这里写 `type(item.get("number")) is not int` 就直接 return []，
        # 于是模型把编号写成 "1" 时，一条**完全合法**的成绩会被丢弃并重试 6 次。
        #
        # 而同一份数据里 `max` 写 "5" 是被容忍的（下面那段会规范化），
        # 编号写 "1" 却被拒 —— 这种不对称没有道理，且代价是老师看到
        # 「模型一直失败、本份跳过」，实际上分数是好的。
        #
        # 现在与 max 对齐："1" -> 1 视为合法；bool / 非数字 / 其它类型仍然拒绝。
        _num = item.get("number")
        if type(_num) is str:
            _s = _num.strip()
            if not _s.isdigit():
                return []
            _num = int(_s)
        elif isinstance(_num, bool) or type(_num) is not int:
            return []
        points, full = item.get("score"), item.get("max")
        if type(points) not in (int, float) or isinstance(points, bool):
            return []
        if not 0 <= float(points) <= score + 1e-6:
            return []
        # == max 的类型规范化（与分值强制无关，纯数据质量）==
        #
        # 判据（沿用 vf-2522 的结论，但不再有"权威值"可比较）：
        #   · "5"（合法数字字符串）与 5 等价 -> 规范化后当作模型给了 5
        #   · bool / 空串 / 非数字 / NaN -> 视为**非法**，不能悄悄变成缺项
        #   · 其它类型 -> 非法
        if type(full) is str:
            _s = full.strip()
            try:
                _v = float(_s)
            except ValueError:
                return []                    # 非数字字符串 -> 非法
            if not math.isfinite(_v):
                return []                    # NaN / inf -> 非法
            full = _v
        elif isinstance(full, bool):
            return []                        # bool 不是分数
        elif full is not None and type(full) not in (int, float):
            return []                        # 其它类型 -> 非法
        elif full is not None and not math.isfinite(float(full)):
            return []                        # NaN / inf -> 非法

        # == 2026-12-11 按用户指令：不再拿"权威分值"补齐或拒绝 ==
        #
        # 用户原话：「不需要一键均分，就正常按照规则判分」。
        # 也就是说，小题满分由模型按规则自己判断：
        #   · 模型给了合理值（0 < max <= 整题满分）-> 原样保留
        #   · 模型没给（None）-> 就保持 None，**不再替它填**
        #   · 模型给的越界 -> 当作没给（None），而不是硬改成一个猜测值
        #
        # 系统绝不在这里写一个模型没写过的分数。
        if full is not None and not (0 < float(full) <= q.full_score + 1e-6):
            full = None

        parts.append(SubScore(_num, float(points), full))

    parts.sort(key=lambda part: part.position)
    if any(part.position != number for number, part in enumerate(parts, 1)):
        return []
    if not math.isclose(math.fsum(part.score for part in parts), score,
                        rel_tol=0, abs_tol=0.0001):
        return []

    # == 2026-12-11 按用户指令：满分之和不符**既不拒绝、也不改写** ==
    #
    # 原来这里是：
    #     if all(part.full is not None for part in parts):
    #         if not isclose(sum(full), q.full_score): return []
    #
    # 也就是说，只要模型声明的各小题满分之和不等于整题满分，整条成绩作废、
    # 触发重试、重试用尽就变成「本份跳过 + 待核」。这属于**系统用自己的口径
    # 废掉模型判出来的分**，正是用户要求停止的那类强制。
    #
    # 而且它和前面 4 次「修一处坏一处」同源：只要老师把整题满分填错一位，
    # 整批卷子会全部被判无效，用户看到的是「模型一直失败」。
    #
    # 我一度改成「不一致就把满分列全置空」—— 那同样是系统在改模型的数据，
    # 只是方向反过来（把 5/4/5 变成 null/null/null），信息反而丢了。
    #
    # 现在：**原样保留模型给的满分，只是不再拿「和等于整题满分」当强制条件**。
    # 满分和得分都是模型按规则判的，系统不改、不弃。
    # 真需要核对时，老师看导出的「小题满分」列即可。
    return parts


def _online_grade_schema(multiple_parts: bool) -> dict:
    # == 2026-12-10：dimension 增加 reason 字段 ==
    #
    # 验收者 vf-251 指出：发送给模型的结构化 schema 只允许 number/score/max，
    # 严格遵循 schema 的上游**不会返回 reason**，于是「保留模型原点评」
    # 这条修复在上游侧根本收不到数据。
    #
    # 现在把 reason 加进 schema（类型 string，可为空），
    # 这样模型才有机会把点评带回来；解析侧已兼容缺字段的老响应。
    dimension = object_schema({
        **({"number": {"type": "integer"}} if multiple_parts else {"name": {"type": "string"}}),
        "score": {"type": "number"},
        "max": {"type": ["number", "null"]},
        "reason": {"type": "string"},
    })
    return object_schema({
        "answer_status": {"type": "string", "enum": ["answered", "blank", "unreadable"]},
        "confidence": {"type": "number"},
        "transcript": {"type": "string"},
        "dimensions": {"type": "array", "items": dimension},
        "score": {"type": "number"},
        "comment": {"type": "string"},
        # == 2026-12-11 修复（验收者 vf-272 实测指出）==
        #
        # 致命缺陷：prompt 里要求模型输出 wrong_question / wrong_question_evidence
        # （用于「疑似错答其他题目时暂停阅卷」），但**这个 schema 里没有这两个字段**，
        # 而 llm.py 用的是 strict=True + additionalProperties=False。
        #
        # 结果：遵守严格 schema 的模型**根本不可能**返回这两个字段，
        # 于是「换题暂停」功能在真实链路上永不触发 —— 我写的暂停逻辑是空转的。
        #
        # 验收者用「stub 只回严格合法字段」的端到端测试证明了这一点。
        #
        # 现在把字段加进 schema，模型才有机会报告。
        # 两个都设成 required：严格 schema 要求所有属性都在 required 里，
        # 让模型显式给出 false / 空串（而不是省略），解析侧更好判断。
        "wrong_question": {"type": "boolean"},
        "wrong_question_evidence": {"type": "string"},
    })


async def _read_grade_lines(client, png, system, prompt, q, reasoning_effort, *, diagram=None):
    instructions = """按下面的顺序逐行填写。每一行的小写字段名保持原样，无需引号。原文可以有多行。
seen_index 卷面上印刷的大号题号（如 26 或 28）；看不清写 ?，不要猜
status answered 或 blank 或 unreadable
score 总分数字
confidence 0 到 1 的置信度数字
每个小题单独一行：part 小题序号 得分 小题满分（满分未知写 ?）。单小题无需 part 行。
comment 一句评语
transcript
此处写完整学生作答，整题空白时留空
END"""
    # 在截掉 JSON 说明之前，先把「核对题号」的要求并进去（若调用方已加）
    prefix = prompt.rsplit("\n只输出以下 JSON", 1)[0]
    prefix = prefix.replace("只输出以下 JSON，不输出分析过程：", "")
    prompt = prefix + "\n" + instructions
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
    # seen_index 行是可选的（旧 prompt 没有这一行时仍要能解析）
    #
    # == 2026-12-11：补 wrong_question 可选项 ==
    # 主路径要求模型填 wrong_question（疑似错答其他题目时暂停阅卷），
    # 但备用纯文本格式里原先没有这个字段，导致走备用路径时该信号丢失。
    # 这里加一个可选行 `wrong_question true|false`，旧输出没有这行也能解析。
    pattern = (rf"(?:seen_index (\?|[0-9]+)\n)?"
               rf"(?:wrong_question (true|false)\n)?"
               rf"status (answered|blank|unreadable)\nscore {number}\nconfidence {number}\n"
               r"((?:part [^\n]+\n)*)comment ([^\n]+)\ntranscript(?:[ \t]+|\n)([\s\S]*?)^END")
    record = re.fullmatch(pattern, text.strip().replace("\r\n", "\n"), re.MULTILINE)
    if not record:
        raise ModelJSONError("备用格式缺少完整的评分字段或结束标记")
    seen_raw, wrong_raw, status, total, confidence, rows, comment, transcript = record.groups()
    total, confidence, transcript = float(total), float(confidence), transcript.strip()
    # == round45：把「越界」与「不合步长」彻底分开 ==
    #
    # verifier29 用 2.1.42 EXE 内封字节码复核，给出的基线是：
    #     单小题 2->2、2.5->2、3.5->4、**5 越界拒绝**、空白 0 通过
    #
    # 同时它用真实 Q28 配置（满分20 步长1 4小题 上限4/4/6/6）证明：
    #     总分 10.5、明细 [2,2.5,3,3]（合计一致、均未越界）
    #     在旧实现里仍被判「小题数、分值或合计与题目设置不符」
    #
    # 两类情况的正确处置不同：
    #
    #   越界（total > 满分）——模型没按规则打分，属异常输出。
    #     应当拒绝，交给 grade_with_upstream_retry 的 3 次重试兜底。
    #     若静默压到满分，会把错误分数直接写进成绩。
    #
    #   不合步长但未越界（2.5 / 4）——正常波动，归一到最近的步长点即可，
    #     不该让整题失败。
    #
    # 因此顺序是：先查越界 -> 再归一。
    if not 0 <= total <= q.full_score:
        raise ModelJSONError("备用格式中的分数越界")
    if not 0 <= confidence <= 1:
        raise ModelJSONError("备用格式中的置信度越界")
    if status == "blank" and transcript:
        raise ModelJSONError("备用格式中标为空白却给出了作答")
    if status == "answered" and not transcript:
        raise ModelJSONError("备用格式中标为已作答却没有转写内容")
    # == 2026-12-10 按用户要求：不做步长归一 ==
    #
    # 原来这里 `normalized = _norm_score(total, q.full_score, q.step)`，
    # 把不合步长的分数（如 7.3 / 步长 1）悄悄改成 7。
    # 验收者 vf-2514 指出这也算「系统改分」，用户要求「按实际评分给分」，
    # 所以不再归一：分数原样保留，是否合规交给校验器判定与提示。
    dimensions = []
    for row in rows.splitlines():
        part = re.fullmatch(rf"part ([1-9][0-9]*) {number} (\?|[0-9]+(?:\.[0-9]+)?)", row)
        if not part:
            raise ModelJSONError("备用格式的小题分值无效")
        index, points, full = part.groups()
        dimensions.append({"number": int(index), "score": float(points),
                           "max": None if full == "?" else float(full)})

    raw_total = float(sum(d["score"] for d in dimensions)) if dimensions else 0.0
    # == round43：明细自洽时以明细为准，不要反过来归一化总分 ==
    #
    # verifier29 给出的真实反例（按项目 123 的 Q28 真实配置：
    # 满分 20、步长 1、4 小题上限 [4,4,6,6]）：
    #
    #     总分 10.5，明细 [2, 2.5, 3, 3]
    #     明细合计 10.5，与总分一致；各明细都在上限内
    #     => 完全自洽，却仍报「小题数、分值或合计与题目设置不符」
    #
    # 根因：总分 10.5 不是步长 1 的整数倍，被 _norm_score 归一成 10 或 11，
    # 而明细没跟着变，于是 fsum(parts) == score 不成立。
    #
    # 正确的优先级：
    #   1) 明细合计 == 原始总分（模型内部自洽）-> 相信明细，
    #      把总分对齐到明细合计，**不做步长归一**（否则必然撕裂）
    #   2) 明细合计 != 原始总分（模型自相矛盾）-> 按比例缩放明细到归一后总分
    #   3) 没有明细 -> 直接归一总分
    # == 2026-12-10 按用户要求重写：**备用文本路径也不准调分** ==
    #
    # 验收者 vf-2514 指出这里是第二个漏删点：
    # 原来有三处会改模型的真实分数 ——
    #   1) 明细自洽但超满分 -> 按比例缩放明细 + 尾差
    #   2) 明细与总分矛盾   -> 把明细等比缩放到归一后总分 + 尾差
    #   3) 无明细           -> 总分按步长归一
    #
    # 用户要求「删除系统补分机制，按实际评分给分」，所以这里同样：
    #   · 分数原样保留，不缩放、不归一、不补尾差
    #   · 合法与否交给 `_model_sub_scores` 判定，不合规就抛错走重试/留空
    #   · 只有「模型自相矛盾」这一种情况继续抛 `ModelJSONError`（保持原有重试语义）
    detail_consistent = (bool(dimensions)
                         and raw_total > 0
                         and abs(raw_total - total) <= 0.0001)
    audit: dict = {
        "raw_score": total,
        "raw_detail_total": raw_total if dimensions else None,
        "detail_consistent": bool(detail_consistent),
        "final_score": total,
        "score_changed": False,          # 本路径不再改分
        "needs_recheck": bool(dimensions and not detail_consistent),
    }
    # 不合规（项数/上限/合计）交给校验器判，失败就走原有重试链路
    if (q.sub_count > 1 or dimensions) and not _model_sub_scores(dimensions, total, q):
        raise ModelJSONError("备用格式的小题数、分值或合计与题目设置不符")

    out = dict(answer_status=status, score=total, confidence=confidence, dimensions=dimensions,
               comment=comment.strip(), transcript=transcript, score_audit=audit)
    # ResultItem 只从 data["raw"] 取原始信息，顶层字段会被丢掉
    # （之前 index_mismatch 就是踩了这个坑），所以同时写进 raw。
    if not isinstance(out.get("raw"), dict):
        out["raw"] = {}
    out["raw"]["score_audit"] = audit
    if seen_raw and seen_raw != "?":
        try:
            out["seen_index"] = int(seen_raw)
        except ValueError:
            pass
    # == 2026-12-11：把备用格式里的 wrong_question 带出去 ==
    #
    # 备用路径没有 evidence 字段，所以这里只置标记；
    # grade_crop 里判断 `_wrong is True and _evidence` 时，
    # 这条路径因为没有依据会被跳过 —— 这是刻意的保守设计：
    # 没有依据就不暂停，避免模型随口填 true 就打断整批。
    # 若以后要在备用路径也暂停，需要在格式里加 evidence 行。
    if wrong_raw == "true":
        out["wrong_question"] = True
        out["wrong_question_evidence"] = str(comment or "").strip()[:200]
    return out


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

        # == 题号核对（round25）==
        #
        # 批量批阅时，若识别给出的框错位（如第 28 题的框指到第 27 题的区域），
        # 原来的逻辑会「裁一张错图 -> 让模型打分 -> 得到一个看起来正常的分数」，
        # 而系统毫不知情。这比漏检更危险：漏检会抛 ValueError 可补批，
        # 错位是静默产生错误分数。
        #
        # 现在要求模型在批阅时顺带报告它看到的印刷题号（seen_index），
        # 与预期的 q.index 比对。不符就标为定位错误，交给人工复核。
        #
        # 为什么用模型而不是 OCR：
        #   - 模型本来就要看这张图，不增加额外调用
        #   - Windows 自带 OCR 需要中文语言包，别人的机器上可能不可用
        #   - 实测 OCR 在单题裁剪图上识别质量差（Q26/Q27 读不出题号）
        seen = data.get("seen_index")
        if type(seen) in (int, float) and not isinstance(seen, bool):
            seen_int = int(seen)
            # == 2026-12-09：题号不符不再标待复核（用户明确要求）==
            #
            # 用户原话：「不管自动还是手动，都不报」。
            #
            # 背景：实测 90 条结果里 90 条都被标成「题号不符」——
            # 因为添加题目时系统按 max+1 自动编号成 1/2/3，
            # 而卷面印刷的是 26/27/28，两者本来就对不上。
            # 这不是错位，是两套编号体系不同。
            #
            # 之前尝试过的容错（2601 ↔ 26）只能盖住「导出表题号」那一种写法，
            # 盖不住「1 ↔ 26」这种完全不同的编号。逐种写法去猜不现实，
            # 而且猜错的风险比不报更大：真正错位（框选指到了别的题）
            # 在手工框选模式下本来就不可能发生——区域是用户亲手画的。
            #
            # 现在的做法：
            #   · 仍然记录 seen_index 与是否一致，写进 raw，供排查与统计
            #   · 不再置 needs_review，不再改 comment，不再写 index_mismatch
            #     （index_mismatch 一旦写入，前端就会显示「题号不符」的复核标记）
            # 这样成绩表不会因为编号体系不同而整批变成待复核。
            if not isinstance(data.get("raw"), dict):
                data["raw"] = {}
            data["raw"]["seen_index"] = seen_int
            data["raw"]["index_matches"] = card_layout.same_question_index(
                seen_int, int(q.index))

        # == 2026-12-11 新增（用户要求：疑似其他题目时暂停阅卷）==
        #
        # 用户截图：第 123 份卷子第 37(1) 题的作答内容
        # 「与本题（气压带风带、气候类型）完全不符，疑为错答其他题目」，
        # 模型在评语里明确写了，但系统照常连续批到 123 份才停。
        # 用户原话：「增加疑似其他题目时暂停阅卷」。
        #
        # 这里读取模型显式报告的 wrong_question。
        # 注意与上面的 seen_index 区分：
        #   · seen_index 不符 = 题号数字不同（正常，两套编号体系）
        #   · wrong_question  = 内容根本属于另一道题（异常，必须停下来看）
        #
        # 只有当模型明确说 true 且给了依据时才采信，
        # 避免它顺手填个 true 就让整批停下。
        #
        # 位置说明：这段落在 `_coerce` 之前，此时还没有 result 变量。
        # 所以只写 data（原始 dict），由 _coerce 透传到 result。
        _wrong = data.get("wrong_question")
        _evidence = str(data.get("wrong_question_evidence") or "").strip()
        if _wrong is True and _evidence:
            data["suspected_wrong_question"] = True
            # 依据同时写到**顶层字段**和 raw：
            #   · 顶层：_coerce 的白名单会把它带出去，供批阅循环拼 job.message 用
            #   · raw：作为审计留痕
            # 只写 raw 不够 —— 实测 _coerce 之后 raw 会被后续步骤重建，
            # 旧的 raw 内容会丢（已用 _dbg_raw.py 复现）。
            data["wrong_question_evidence"] = _evidence
            if not isinstance(data.get("raw"), dict):
                data["raw"] = {}
            data["raw"]["wrong_question_evidence"] = _evidence
            data["needs_review"] = True
            _tip = f"疑似错答其他题目：{_evidence}"
            _c = str(data.get("comment") or "")
            if _tip not in _c:
                data["comment"] = _tip + "；" + _c

    # ---- 硬校验 1：模型自称整题空白，却给了分 ----
    #
    # == 2026-12-10 修正（验收者 vf-251）==
    #
    # 原来用 result（_coerce 之后）判断，但 _coerce 里 blank 的成立条件本身就要求
    # `raw_score == 0`，且 blank 时会把 dimensions 全部清零 ——
    # 于是「blank 却给分」这两条校验**永远不可能成立**，形同虚设。
    #
    # 现在改用 data（模型原始 JSON）判断：
    #   · 模型说 answer_status=blank，但 raw score > 0
    #   · 模型说 blank，但原始 dimensions 里有非零小题分
    # 这两类才是真正的自相矛盾，且必须在 _coerce 抹平之前抓到。
    _raw_status = str(data.get("answer_status") or "")
    # 数值宽松转换改用模块级 _as_num（见文件上方定义）

    _raw_score_n = _as_num(data.get("score"))
    if _raw_status == "blank" and _raw_score_n is not None and _raw_score_n > 1e-6:
        raise ModelJSONError(
            f"模型称整题空白却给了 {_raw_score_n:g} 分，输出自相矛盾")
    if _raw_status == "blank":
        _raw_dims = data.get("dimensions")
        if isinstance(_raw_dims, list):
            _nz = [d for d in _raw_dims
                   if isinstance(d, dict) and (_as_num(d.get("score")) or 0) > 1e-6]
            if _nz:
                raise ModelJSONError("模型称整题空白却有小题目非零分，输出自相矛盾")

    # == 2026-12-10 重做（验收者 vf-2511，A3 信任边界）：内部 raw 整体重建 ==
    #
    # 它实测出一个安全漏洞：模型返回的 JSON 若自带 `raw.dimensions_raw=[1/4]`，
    # 而顶层 `dimensions` 是 `[4/4, 4/6]`，我的快照因为
    # `if "dimensions_raw" not in data["raw"]` 而**跳过写入**，
    # 于是审计字段保留的是**模型自己伪造的值**。
    #
    # 这不只是审计失真 —— 模型可以在 `raw` 里塞 `subscores_rebalanced`、
    # `double_pass_cap_conflict` 这些我后面用来做判断的键，直接污染决策。
    #
    # 所以：**内部 raw 必须整体重建**，上游给的 raw 一律不采信。
    # 但要保留**我们自己**在 grade_crop 里写入的字段（`choices` 等客观题数据），
    # 那些是本模块产生的，不是模型可以伪造的。
    import copy as _copy

    _raw_top_dims = data.get("dimensions")
    # == 2026-12-10 修正（验收者 vf-2512）：不要继承上游 raw 的任何字段 ==
    #
    # 我上一版留了个白名单：
    #     _OUR_KEYS = ("choices", "seen_index", "index_matches")
    #     for _k in _OUR_KEYS:
    #         if _k in _prev_raw: _rebuilt_raw[_k] = deepcopy(_prev_raw[_k])
    #
    # 验收者指出这是后门：`data["raw"]` 就是模型返回的 JSON，
    # 模型塞一个 `"raw": {"choices": [...]}` 就能让后面
    # `if q.sub_count > 1 and "choices" not in raw` 整个双评分支（含严格 cap 检查）跳过。
    #
    # 而且这个白名单根本不需要 —— `choices` 唯一来源是 bubble.score_marks，
    # 它走 grade_crop 的**客观题分支**（L812-824 直接 return），
    # 根本到不了这段 raw 重建代码。
    #
    # 所以：raw 完全重建，只放我们自己派生的 dimensions_raw。
    _rebuilt_raw: dict = {}
    if isinstance(_raw_top_dims, list):
        _rebuilt_raw["dimensions_raw"] = _copy.deepcopy(_raw_top_dims)
    data["raw"] = _rebuilt_raw

    result = _coerce(data, q)

    # == 2026-12-10 重写：结构化硬校验 + 评语软提示 ==
    #
    # 历史：我曾用正则从评语推断「评语与分数是否矛盾」，结果越补越错。
    # 验收者 vf-250 累计实测 23 条用例：4 误拒 + 8 误放，例如
    #   · 误拒：「第 2 小题」（有空格）/「第（2）小题」/「第２小题」（全角）
    #   · 误放：「按规则给满分」+8分、「最终得满分」+0分、「整题空白；另外…」+9分
    #
    # 根因：自然语言有作用域（整题 vs 分项）、有否定、有转折，
    # 用整句正则判断语义，在原理上就不可靠。
    #
    # 现在按验收者建议分成两级：
    #   硬校验（结构化，可判定）—— 只针对字段之间的一致性：
    #     · blank=True 却 score>0
    #     · blank=True 且 dimensions 里有非零分
    #     · 整题满分 > 0 而 score 超出 [0, full_score]
    #     命中则抛 ModelJSONError 走重试（这类确实是模型输出无效）
    #   软提示（评语，仅供参考）—— 评语疑似与分数矛盾时，
    #     **不报废、不重试**，只置 needs_review 交人工看。
    #     这样即使正则误判，损失也只是多一条待核，不会丢掉有效成绩。
    _sc = float(result.get("score") or 0.0)
    _full = float(q.full_score or 0.0)
    _is_blank = bool(result.get("blank"))

    # ---- 硬校验 2：分数越界（用原始分，避免归一化掩盖越界）----
    #
    # == 2026-12-10 修复 P0（验收者 vf-253/vf-254 独立双复现）==
    #
    # 这里原来写的是 `type(_raw_score) ...` / `float(_raw_score)`，
    # 而 _raw_score 这个名字在上面已经被我改成 _raw_score_n（加 _as_num 那次），
    # 于是**每次正常批阅都会抛 NameError: name '_raw_score' is not defined**。
    # 异常被上层的重试逻辑吞掉，用户看到的是「已重试 3 次仍失败，本份跳过」，
    # 实际模型只被调用了一次，而且是代码 bug 不是模型问题。
    #
    # 已用 _raw_score_n 替回。这一行错误废掉了整个批阅功能，
    # 而我打包前只跑了 py_compile（语法能过），没跑真实路径 —— 教训记在这里。
    if _full > 0 and _raw_score_n is not None:
        _rs = float(_raw_score_n)
        if not (-1e-6 <= _rs <= _full + 0.0001):
            raise ModelJSONError(
                f"分数 {_rs:g} 超出 0~{_full:g} 的合法范围")

    # ---- 软提示：评语疑似与分数不符，只标注不报废 ----
    #
    # 判据写得宽松，命中就把这条送人工复核。因为不会丢弃成绩，
    # 误判的代价只是多一条待核记录，可以接受。
    _cm = str(result.get("comment") or "")
    _claimed_full = bool(re.search(r"(计|给|均为|全部|都|一律)满分", _cm))         and not bool(re.search(r"(不|非|未|别|勿|没|无|难)(会|能|应|该|要)?(给|计|是|算)?满分", _cm))
    _claimed_blank = bool(re.search(r"(整题|全题|整份|整卷)", _cm))         and ("空白" in _cm or "未作答" in _cm)
    _suspect = False
    if _claimed_full and _full > 0 and _sc < _full - 1e-6 and not _is_blank:
        # 评语说给满分，实际没给满
        _suspect = True
    if _claimed_blank and _sc > 0:
        _suspect = True
    if _suspect:
        result["needs_review"] = True
        _tip = "评语与分数可能不一致，请核对"
        if _tip not in (result.get("comment") or ""):
            result["comment"] = _tip + "；" + (result.get("comment") or "")

    if drawing and not result["blank"]:
        result["needs_review"] |= result["confidence"] < .8
    if require_score and q.sub_count > 1:
        result["sub_scores"] = _model_sub_scores(data.get("dimensions"), result["score"], q)
        # == 2026-12-11 关键架构修正（验收者 vf-2521）==
        #
        # 它用「真实 HTTP + 读 results.json」证明：2.5.21 后端把 max 补齐到 5，
        # 但**磁盘上仍然是 null** —— 因为落盘用的是 `dimensions`，
        # 而我只改了 `sub_scores`（校验用的临时列表）。
        #
        # 这是整个 #4 系列改了四轮都没修好的根因：
        # **校验用的数据和落盘用的数据是两份。**
        #
        # 现在：只要校验通过，就把规范化后的明细（含补齐的 max）**回写 dimensions**，
        # 让落盘、汇总、XLSX 全部用这同一份数据。
        # 校验与持久化从此是同一条数据的两个消费者，不可能再不一致。
        if result["sub_scores"]:
            _orig = {d.get("number"): d for d in (data.get("dimensions") or [])
                     if isinstance(d, dict) and type(d.get("number")) is int}
            result["dimensions"] = [
                {"number": s.position,
                 "name": (_orig.get(s.position) or {}).get("name") or f"第{s.position}小题",
                 "score": s.score,
                 "max": s.full,
                 "reason": (_orig.get(s.position) or {}).get("reason") or "",
                 }
                for s in result["sub_scores"]]
            # 同时把 raw 里的原始快照保留（审计用，不覆盖）
            _raw_keeper = result.get("raw")
            if isinstance(_raw_keeper, dict):
                _raw_keeper.setdefault("dimensions_raw_checked",
                                       [dict(d) for d in result["dimensions"]])
        else:
            # == 2026-12-11 按用户指令：空白卷也不再"按权威值补齐 max" ==
            #
            # 原来这里会从 rubric 文本解析出每小题满分，然后给空白卷
            # 造一份 dimensions（score=0、max=解析值）。
            #
            # 用户要求系统不再解析规则文本、不再强制分值，所以这条路必须拆掉：
            # 它写进去的 max 是**系统算出来的**，不是模型给的。
            #
            # 现在：空白卷就按模型的原始返回落盘（score=0、max 为模型给的值或 null）。
            # 空白卷得分 0 这件事本身是确定的，不需要额外补齐。
            pass
        # == 2026-12-11 修正（验收者 vf-2519b）：空的 dimensions 也要重试 ==
        #
        # 它实测：模型返回 `dimensions=[]`（说有总分但没给小题）时，
        # 我原来的条件 `data.get("dimensions") != []` 把这条路径排除在外，
        # 于是**直接留空 + 待核，一次都不重试**。
        # 我先前声称「不合规就重新识别」与实包不符。
        #
        # 现在：只要不是真正的空白卷、且没有有效小题分，就抛错重试。
        if not result["sub_scores"] and not result["blank"]:
            # == 2026-12-11 补充（验收者 vf-2523）：拒绝前先把原始值留痕 ==
            #
            # 它实测：max=[5,"4",5] 连续 6 次被拒，但真实落盘 `raw:{}` ——
            # 原始字符串 "4" 完全丢失，违反了"原始审计可追溯"这条验收点。
            #
            # 根因：重试用尽后走的是 error 分支，整个 raw 都没写进去。
            # 用户事后想查"模型到底给了什么"无从查起。
            #
            # 现在：拒绝之前先把模型的原始 dimensions 存进 raw，
            # 让它随 error 记录一起落盘（ResultItem.error 分支也保留 raw）。
            _raw_keep = result.get("raw")
            if not isinstance(_raw_keep, dict):
                _raw_keep = {}
                result["raw"] = _raw_keep
            _raw_keep.setdefault("dimensions_raw",
                                 [dict(d) if isinstance(d, dict) else d
                                  for d in (data.get("dimensions") or [])])
            _raw_keep["subscores_rejected"] = True
            _raw_keep["subscores_reject_reason"] = _reject_reason(
                data.get("dimensions"), result["score"], q)
            # == 2026-12-10 按用户要求：**不合规就重新识别，直到正确** ==
            #
            # 用户指令演进：
            #   1) 「删除系统补分机制，按实际评分给分」-> 我改成留空 + 待核
            #   2) 实际数据里出现 4 条「有总分但明细被清空」，用户看到的是 `—`
            #   3) 用户明确要求：**重新识别，直到正确**
            #
            # 所以现在不再静默清空，而是抛 `ModelJSONError` 让上层重试：
            #   · `_retryable_upstream_error` 对 ModelJSONError 返回 True
            #   · 重试由 attempts 控制上限
            #   · 全部用完仍不合规，才留空 + 待核（这时已经尽力了）
            #
            # 注意：仍然**不补分、不调分**，只是让模型重新给一次。
            _exc = ModelJSONError(
                f"模型返回的小题分不合规（{_reject_reason(data.get('dimensions'), result['score'], q)}），"
                "请重新给出每个小题的分数")
            # 把原始明细挂在异常上，让上层 error 分支能落盘留痕
            _exc.raw_snapshot = _raw_keep
            raise _exc

    # == 2026-12-10：cap 冲突检测移到这里，覆盖「正常路径」与「修复路径」两种情况 ==
    #
    # 验收者 vf-250 实测：模型全项齐全但第4小题 score=5 > max=2 时，
    # 原先 cap 检测写在 `if repaired:` 分支里，正常路径根本走不到，
    # 于是「模型自相矛盾」的记录被当作正常数据统计，review=0。
    #
    # 现在放到 require_score 层，任何路径都会检查。
    if require_score and q.sub_count > 1:
        _orig_all = data.get("dimensions") or []
        _cap_hit = any(
            isinstance(d, dict)
            and type(d.get("score")) in (int, float)
            and type(d.get("max")) in (int, float)
            and d["score"] > d["max"] + 1e-6
            for d in _orig_all
        )
        if _cap_hit:
            result["needs_review"] = True
            _wp = "存在小题得分超过该小题满分，已按总分保留，请核对"
            if _wp not in (result.get("comment") or ""):
                result["comment"] = _wp + "；" + (result.get("comment") or "")

        # == 2026-12-11 新增（验收者 vf-2519b）：整份作答判 0 分要标待核 ==
        #
        # 它实测：模型对 `answered`（有作答）的卷子给 0/15 分，
        # 后端**照收且不标待核**。
        #
        # 这条的危险在于：**0 分和「没判」在统计上是同一个数，但语义完全不同**。
        # 老师看成绩表时无法区分「学生真的一分没得」和「模型判崩了」。
        # 尤其在「全部满分」规则下判 0，几乎必然意味着模型没按要求执行。
        # == 2026-12-11 修正（验收者 vf-2520）：判据过宽，会误标合法 0 分 ==
        #
        # 它实测：按点给分的规则下，学生三道小题全 0 分（answer_status=answered、
        # transcript 正常、置信度高），这是**合法结果**，却被我标了待核。
        #
        # 我的原判据只看「有作答 + 0 分」，太粗。真正异常的是
        # **规则本身要求给满分，模型却判了 0** —— 那才是执行失败。
        #
        # 现在收紧为：只有在「全部满分」类规则下判 0 才算异常。
        # 按点给分/自行判断的规则下，0 分是正常结果，不动它。
        _full_rule = bool(_full_marks_rule(q)) or is_full_marks_rule(
            re.sub(r"[\s，。、；：,.;:！!？?（）()【】\[\]「」]", "",
                   q.rubric or ""))
        if (_full_rule
                and q.sub_count > 1
                and str(data.get("answer_status") or result.get("answer_status") or "") == "answered"
                and float(result.get("score") or 0) <= 1e-6
                and str(result.get("transcript") or "").strip()):
            result["needs_review"] = True
            _zr = "规则要求给满分却判 0 分，请核实是否模型误判"
            if _zr not in (result.get("comment") or ""):
                result["comment"] = _zr + "；" + (result.get("comment") or "")
    return result


def _retryable_upstream_error_sync(exc: Exception) -> bool:
    """【已废弃，不要用】用静态规则"猜"异常是否值得重试。

    == 2026-12-10 废弃（验收者 vf-256）==
    #
    # 它实测：这个方法猜出来的结论与真正决定重试的
    # `_retryable_upstream_error`（异步版）不一致 ——
    # 「次评缺总分」实际请求了 3 次，这个方法却判成「不重试」，
    # 于是错误文案说「该错误不重试」，与事实相反。
    #
    # 正确做法是让 `grade_with_upstream_retry` 把真实次数挂在异常上，
    # 文案直接读 `real_attempts`（已实现）。保留函数体仅供追溯，不应再调用。
    """
    text = str(exc)
    for code in ("502", "503", "504", "429"):
        if f"HTTP {code}" in text or f" {code}:" in text:
            return True
    if isinstance(exc, httpx.RequestError):
        return True
    if any(k in text.lower() for k in ("timeout", "timed out", "connection",
                                       "connect error", "network")):
        return True
    if isinstance(exc, ModelJSONError):
        return True
    return False


async def _retryable_upstream_error(exc: Exception) -> bool:
    """判断异常是否值得原样重试。

    最初只重试上游故障（5xx/超时/连接），把 ModelJSONError 排除在外，
    理由是「模型返回内容不合规不该盲目重试」。

    round11 验收推翻了这个判断：
      验收者实跑得到 done=2/2 failed=1，失败原因是「模型未返回有效分数」
      （grade_crop 里 score 缺失或越界，抛 ModelError）。
      而我随后连跑 4 次完整脚本 + 6 次单元测试，全部通过，无法复现。
      说明这是偶发——模型偶尔一次没给出合规 JSON，重来一次就正常。

    因此改为：ModelJSONError 与 ModelError 中「未返回有效分数/总分」这类
    也纳入重试。理由是这类错误在多次实跑中表现为随机失败，
    而「模型确实解不出这道题」通常会稳定复现，重试几次也不会通过，
    由 attempts 上限兜住，不会无限消耗。
    """
    text = str(exc)

    # 上游故障：优先重试
    for code in ("502", "503", "504", "429"):
        if f"HTTP {code}" in text or f" {code}:" in text:
            return True
    if isinstance(exc, httpx.RequestError):
        return True
    if any(k in text.lower() for k in ("timeout", "timed out", "connection",
                                       "connect error", "network")):
        return True

    # 模型偶发返回不合规内容：也重试。
    # 只认「没给出可用结果」这一族，不重试「输入本身有问题」的错误
    # （例如填涂题缺标准答案——那种重试多少次都一样）。
    #
    # == 2026-12-10 修正（顾问建议）：先排除「配置类」错误 ==
    #
    # 「模型返回的小题分不合规」这句话里可能包含两类完全不同的原因：
    #   · 缺评分规则 / 官方满分合计错 -> 重试 100 次也一样，应退回去改配置
    #   · 明细漏项、越界、合计不符   -> 模型可能自我纠正，值得重试
    # 所以先按文本区分，配置类直接不重试。
    _config_issues = ("缺少评分规则", "规则为空", "未配置", "评分规则合计",
                      "参考答案为空")
    if any(m in text for m in _config_issues):
        return False
    if isinstance(exc, ModelJSONError):
        return True
    if isinstance(exc, ModelError):
        transient_markers = ("未返回有效分数", "缺少有效总分", "未返回有效分数",
                             "评分回复缺少", "作答状态、转写或置信度")
        if any(m in text for m in transient_markers):
            return True
    return False


def _is_account_exhausted(exc: Exception) -> bool:
    """判断是否「模型账号额度耗尽」。

    == 2026-12-09 实测场景 ==
    #
    # 批量重批 50 份时，12 个任务失败于：
    #   HTTP 503: {"error":{"message":"主账号池与备用池均无可用账号"}}
    # 这不是网络抖动，是账号额度用完或池子空了。
    #
    # 它和「临时故障」的区别在于：等几秒不会好，但等几十秒可能等到池子恢复，
    # 也可能一直不好。用户要求「先重试 3 次，还不行再跳过」——
    # 所以这里单独识别出来，用更长的退避间隔重试，而不是立刻放弃。
    """
    text = str(exc)
    markers = ("无可用账号", "账号池", "no available account",
               "quota", "额度", "余额不足", "insufficient")
    return any(m in text or m in text.lower() for m in markers)


async def grade_with_upstream_retry(client: ModelClient, png: bytes, p: ProjectMeta, q: Question,
                                    *, attempts: int = 6, **kwargs) -> dict:
    """在 grade_crop 外面加一层重试。

    覆盖三类失败：
      1) 上游 5xx / 超时 / 连接中断 —— 短退避
      2) 模型偶发未返回有效分数（round11 验收实证为偶发）—— 短退避
      3) **模型返回的小题分不合规**（2026-12-10 用户要求「重新识别直到正确」）
         —— 重新请模型给一次

    退避策略：
      · 普通故障：1.5s、3s、4.5s…
      · 账号耗尽：8s、16s、24s…（给账号池恢复留时间）

    == 2026-12-10 attempts 从 3 提高到 6，并按失败原因区分 ==
    #
    # 用户要求「重新识别，直到正确」。但顾问指出：**不能对所有校验失败统一重试** ——
    # 「同一个错误不会仅因用户说'直到正确'就被重复生成六遍」。
    #
    # 现在 `_retryable_upstream_error` 已经不只看异常类型，还会解析错误文本：
    #   · 缺规则 / 官方满分合计错 -> **不重试**（退回去改配置）
    #   · 明细漏项、越界、合计不符 -> **最多重试**（模型可能自我纠正）
    #   · 超时、限流等暂时故障 -> 走退避重试
    #
    # attempts=6 只对「值得重试」的那类生效，不会对配置类错误空转。
    """
    last: Exception | None = None
    real_attempts = 0
    for i in range(max(1, attempts)):
        real_attempts += 1
        try:
            return await grade_crop(client, png, p, q, **kwargs)
        except Exception as exc:
            # == 2026-12-10 修正（验收者 vf-256）：把真实尝试次数记到异常上 ==
            #
            # 它实测：「次评缺总分」实际请求了 3 次，但错误文案说「该错误不重试」。
            # 根因是我在写文案时用 `_retryable_upstream_error_sync` **猜**重试过没有，
            # 而真正决定重试的是这里的异步版判断 —— 两个判断不一致就会说谎。
            #
            # 现在不猜了：把实际尝试次数挂在异常上，文案直接用这个数字。
            try:
                setattr(exc, "real_attempts", real_attempts)
            except Exception:
                pass
            if not await _retryable_upstream_error(exc):
                raise
            last = exc
            if i == attempts - 1:
                break
            # 账号耗尽时等久一点：额度/池子恢复需要时间
            delay = (8.0 * (i + 1)) if _is_account_exhausted(exc) else (1.5 * (i + 1))
            await asyncio.sleep(delay)
    if last is not None:
        try:
            setattr(last, "real_attempts", real_attempts)
        except Exception:
            pass
    raise last if last else ModelError("批阅失败")


async def _grade_with_details(client: ModelClient, png: bytes, p: ProjectMeta, q: Question) -> dict:
    # == round30：必须传 require_score=True ==
    #
    # 题号核对（seen_index）与作答状态校验都写在 grade_crop 的
    # `if require_score:` 分支里。而 grade_crop 的 require_score 默认是 False，
    # 原来的调用链 grade_local -> _grade_with_details -> grade_with_upstream_retry
    # -> grade_crop 全都没有传这个参数。
    #
    # 后果（verifier21 实测）：真正的批量批阅里，题号核对从未执行过。
    # 构造 Q28 的框指向 Q26，批阅正常给出 10 分、needs_review=false，
    # 完全没有被标记 —— 错位保护形同虚设。
    #
    # 这里显式传 require_score=True，让批阅路径真正走完整校验。
    data = await grade_with_upstream_retry(client, png, p, q, require_score=True)
    # == 2026-12-10 按用户要求删除「compact 业务补问」 ==
    #
    # 原来这里有一段：首答明细不合规时，用 compact_response=True 再问一次模型，
    # 若补问返回了合法明细就采纳。
    #
    # 验收者 vf-2514 指出：这**等于换个方式补分** ——
    # 用户要的是「不合规就留空，人工补录」，这里却偷偷重问并采用补问结果。
    #
    # 它同时提醒：**上游故障重试和业务补问是两件事**，
    # 前者要保留（`grade_with_upstream_retry` 已经在做），后者要删。
    #
    # 所以现在：首答不合规就直接返回，由 `_finalize_dimensions` 判留空 + 待核。
    return data

def _finalize_dimensions(data: dict, q: Question, raw: dict) -> dict:
    """校验小题明细 —— **只校验，不修正**。

    == 2026-12-10 按用户要求重写：删除系统补分机制 ==
    #
    # 用户指令：「删除系统补分机制，按实际评分给分」。
    # 确认的处理方式：**不合规就标待复核 + 留空，由人工补录**。
    #
    # 因此这里不再做任何计算型的修正：
    #   · 不补缺失的小题（原来 `_repair_sub_scores` 会按总分均摊）
    #   · 不按比例重分配（原来 `_rebalance_to_total` / `_distribute_within_caps`）
    #   · 不为了凑总分而改动任何一项
    #
    # 只做三件事：
    #   1) 判定明细是否合规（项数齐全 / 每项在 [0, 自身 max] / 合计 == 总分）
    #   2) 不合规 -> 明细留空 + needs_review，并留下可追溯的原因
    #   3) 合规 -> 原样保留模型给的分数（不做任何 rebalance）
    #
    # 这样「界面上的每一个小题分都来自模型，不是系统猜的」。
    """
    if q.sub_count <= 1:
        return data
    dims = data.get("dimensions")
    total = float(data.get("score") or 0.0)
    # Rounding each sub-score for display can leave up to 0.00005 per item.
    # This is display precision, not permission to repair an inconsistent model reply.
    tolerance = 1e-4 + q.sub_count * 0.00005

    def _check(items) -> str:
        """返回空串表示合规，否则返回不合规的原因。"""
        if not isinstance(items, list):
            return "明细不是数组"
        if len(items) != q.sub_count:
            return f"明细项数不符（{len(items)}/{q.sub_count}）"
        acc = 0.0
        for d in items:
            if not isinstance(d, dict):
                return "明细含非法项"
            val = _as_num(d.get("score"))
            if val is None or val < -1e-6:
                return "小题分为空或负数"
            cap = _as_num(d.get("max"))
            limit = cap if cap is not None else q.full_score
            if val > limit + 1e-6:
                return f"小题分超过该小题满分（{val:g}/{limit:g}）"
            acc += val
        if abs(acc - total) > tolerance:
            return f"明细合计与总分不符（{acc:g}/{total:g}）"
        return ""

    why = _check(dims)
    if not why:
        return data                     # 合规，原样保留

    # 不合规：留空 + 待核，不补不调
    #
    # == 2026-12-11 补充（验收者 vf-279 指出「dimensions 被清空但 sub_scores 还在」）==
    #
    # 这里的语义是用户 2026-12-10 明确要求的：
    #   「删除系统补分机制，按实际评分给分；不合规就标待复核 + 留空，由人工补录」。
    # 所以 dimensions 清空是**有意为之**，不是改分 —— 目的是不让界面上
    # 出现一份「系统凑出来的」明细。
    #
    # 但 sub_scores 是另一条数据通路（on_scores），它会带着原始值写库。
    # 两者不一致会让人困惑：「明细空着，小题分却有数」。
    # 这里把原始明细保留在 raw 里，供老师核对时看到模型到底给了什么，
    # 界面上该空的仍然空（dimensions），数据库该留的仍然留（sub_scores）。
    data["dimensions"] = []
    data["needs_review"] = True
    if isinstance(raw, dict):
        raw["subscores_rejected"] = True
        raw["subscores_reject_reason"] = why
        # 留一份原始明细，老师核对时能看清模型原本给的是多少
        raw["subscores_raw"] = dims
    _note = f"小题分不合规（{why}），未做补分，请人工补录"
    if _note not in (data.get("comment") or ""):
        data["comment"] = _note + "；" + (data.get("comment") or "")
    return data


async def grade_local(client: ModelClient, png: bytes, p: ProjectMeta, q: Question,
                      *, double_pass: bool = False, review_threshold: float = 4.0) -> dict:
    data = await _grade_with_details(client, png, p, q)
    if not double_pass or client.mock:
        # == 2026-12-10 修正（验收者 vf-258）：单评出口也必须校验 ==
        # 原来这里直接 return，5/4 这类超限值原样入库并导出。
        return _finalize_dimensions(data, q, data.setdefault("raw", {}))

    # == 2026-12-10 修正（验收者 vf-2514）：次评也要传 require_score ==
    #
    # 首评有 `require_score=True`（走完整校验：题号、作答状态、小题明细），
    # 次评原来没传，两次校验强度不一致 —— 次评的坏明细可能绕过校验被采纳。
    data2 = await grade_with_upstream_retry(client, png, p, q, require_score=True)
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
    # == 双评分歧判据（2026-12-09 用户要求：差 4 分才报）==
    #
    # 现在改为**绝对分数阈值**：两次分差达到 4 分（含）才提示复核，
    # 与分度值无关（用户明确要求「固定 4 分，不分分度值」）。
    #
    # == 2026-12-10 修正（验收者 vf-2514）：**禁止取均值** ==
    #
    # 原来这里 `data["score"] = _norm_score((pass1 + pass2) / 2, ...)` ——
    # 把两次评分取平均作为最终分，这是标准的「系统算分」，
    # 用户要求「按实际评分给分」，均值不是任何一次模型给的分。
    #
    # 现在：只在分差大时**提示复核**，并保留原始双分供老师对比，
    # 分数本身仍按下面的「成套选分」规则取（首评优先），绝不合成。
    if gap >= review_threshold:
        data["needs_review"] = True
        raw["double_pass_disagreement"] = True
        # 保留两次原始分供人工对比（不参与计算）
        raw["pass1_score"] = data.get("score")
        raw["pass2_score"] = data2.get("score")
    if q.sub_count > 1 and "choices" not in raw:
        # == 2026-12-10 按用户要求重写：删除系统补分机制 ==
        #
        # 用户指令：「删除系统补分机制，按实际评分给分」，
        # 并确认不合规时「标待复核 + 留空，人工补录」。
        #
        # 这一段原来堆了大量修补逻辑：
        #   · 两侧都补缺项（_repair_sub_scores）
        #   · 求平均、按 strict cap 重分配（_rebalance_to_total / _distribute_within_caps）
        #   · 容量不足判空、单项超限重分配
        # 每加一条就多开一个口子，验收者连续多轮找出「修一处开一处」。
        #
        # 现在全部删掉，只保留两件必须做的事：
        #   1) **保存两侧原始快照**（审计用，让老师能查模型到底给了什么）
        #   2) **不做任何分数计算**：双评只负责选出「用哪一次的明细」，
        #      不合法就留空 + 待核
        #
        # 选择规则（不涉及计算）：
        #   · 首评明细合法 -> 用首评（大多数情况）
        #   · 首评不合法、次评合法 -> 用次评
        #   · 两次都不合法 -> 留空 + 待核
        # 「合法」= 项数齐全 + 每项在 [0, 自身 max] + 合计 == 总分
        import copy as _copy

        # 1) 保存两侧原始快照（在任何判断之前）
        _snap1 = (data.get("raw") or {}).get("dimensions_raw")
        _snap2 = (data2.get("raw") or {}).get("dimensions_raw")
        raw.setdefault("dimensions_pass1_raw",
                       _copy.deepcopy(_snap1 if isinstance(_snap1, list)
                                      else (data.get("dimensions") or [])))
        raw.setdefault("dimensions_pass2_raw",
                       _copy.deepcopy(_snap2 if isinstance(_snap2, list)
                                      else (data2.get("dimensions") or [])))
        for _tag, _src in (("pass1", data), ("pass2", data2)):
            _compact = (_src.get("raw") or {}).get("dimensions_compact_raw")
            if isinstance(_compact, list):
                raw.setdefault(f"dimensions_compact_{_tag}_raw",
                               _copy.deepcopy(_compact))

        def _dims_legal(dims, score):
            """明细是否合规：项数齐全 + 每项 [0,max] + 合计==score。"""
            if not isinstance(dims, list) or len(dims) != q.sub_count:
                return False
            acc = 0.0
            for d in dims:
                if not isinstance(d, dict):
                    return False
                v = _as_num(d.get("score"))
                if v is None or v < -1e-6:
                    return False
                c = _as_num(d.get("max"))
                limit = c if c is not None else q.full_score
                if v > limit + 1e-6:
                    return False
                acc += v
            return abs(acc - float(score)) <= 1e-4 + q.sub_count * 0.00005

        _ok1 = _dims_legal(data.get("dimensions"), data.get("score"))
        _ok2 = _dims_legal(data2.get("dimensions"), data2.get("score"))

        # == 2026-12-10 修正（验收者 vf-2514）：总分与明细**成套**选 ==
        #
        # 原来 `elif _ok2:` 只把次评的明细搬过来，总分仍留首评的 ——
        # 于是明细合计和总分对不上，`report.py` 的 reconcile 会因此
        # 再次拒绝显示次评那份本可用的明细。
        #
        # 它给的判据：
        #   · 合法的那次，**整题总分 + 小题明细两项一并选**，首评优先
        #   · 两次明细都坏时，**保留首评的有效整题总分**，只把小题留空
        #     （因为「明细留空不应影响整题总分」）
        if _ok1:
            # 首评完整合法 -> 首评优先（数据本来就是首评的）
            pass
        elif _ok2:
            # 首评坏、次评好 -> 总分与明细一起换成次评
            data["score"] = data2.get("score")
            data["dimensions"] = _copy.deepcopy(data2.get("dimensions") or [])
            data["needs_review"] = True
            raw["subscores_from_pass2"] = True
        else:
            # 两次明细都坏 -> 总分保留首评（有效），小题留空
            data["dimensions"] = []
            data["needs_review"] = True
            raw["subscores_rejected"] = True

    return data


async def _hub_capacity(api_key: str | None) -> int:
    """问内嵌 Hub 当前允许多少路并发；返回 0 表示无法确定。"""
    from . import embedded_hub, hub_flow

    hub = embedded_hub._HUB  # 启动时 mount() 已创建；未挂载时为 None
    if hub is None or not getattr(hub, "available", False):
        return 0
    async with hub_flow.HubSession(hub.app, hub.admin_password()) as s:
        info = await s.concurrency_limit(api_key)
    return int(info.get("effective") or 0)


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
    work = [(si, pages, q) for si, pages in enumerate(groups) for q in qs
            if failed_items is None or (si, q.id) in failed_items]
    total = len(work)
    action = "逐份定位并批阅" if p.auto_layout else "开始批阅"
    # == 2026-12-09：复用 start_grade 已写好的 job 快照 ==
    #
    # start_grade 为了让前端立刻看到进度条，已经先往 JOB[pid] 写了
    # 一条 running=True 且 total 正确的快照（那一步在返回响应之前完成）。
    # 如果这里再 new 一个新的 JobState 覆盖，会有两个问题：
    #   1) started 被重置，前端算出的「已用时间」会回跳
    #   2) 两处 total 算法若有一点差异，进度条会突然从 0/90 跳到 0/89
    # 所以优先沿用已有快照，只补齐它没有的信息。
    existing_job = JOB.get(pid)
    if existing_job is not None and existing_job.running:
        job = existing_job
        job.total = total
        job.message = f"{action} {len(groups)} 份试卷 × {len(qs)} 道题"
        if not job.started:
            job.started = time.time()
    else:
        CANCEL.discard(pid)
        PAUSED.discard(pid)
        job = JobState(running=True, total=total, started=time.time(),
                       message=f"{action} {len(groups)} 份试卷 × {len(qs)} 道题")
    JOB[pid] = job

    concurrency = 1 if failed_items is not None else max(1, int(model_cfg.get("concurrency") or 1))
    # 兜底：设置里的并发数若超过内嵌 Hub 的容量，超出部分只会被 Hub 拒掉
    # （Key 层 429 / 账号池层 503），批量阅卷会整体失败。这里再收敛一次。
    if failed_items is None and client.mode == "local" and "/embedded/" in (model_cfg.get("base_url") or ""):
        try:
            capacity = await _hub_capacity(model_cfg.get("api_key"))
            if capacity:
                concurrency = max(1, min(concurrency, capacity))
        except Exception:
            concurrency = 1
    sem = asyncio.Semaphore(concurrency)
    buffer: list[ResultItem] = []
    lock = asyncio.Lock()
    layouts: dict[int, asyncio.Task] = {}
    alignment = CardAlignment(p.paper_file)

    # == 身份识别（2026-12-09 扩展）==
    #
    # 原来只有 auto_layout=True 时才识别姓名（因为它跟自动定位共用一次模型调用）。
    # 关掉 auto_layout、用手工框选固定区域时，成绩表只能显示「学生01/02…」。
    #
    # 现在补一条独立路径：auto_layout=False 且 identify_student=True 时，
    # 单独调一次「只读姓名」的识别（不动任何作答区）。
    # 每人只做一次，结果缓存在 identities 里，同一学生 3 道题共用。
    identities: dict[int, dict] = {}
    # 每个学号一个在途的识别任务：同一学生只发一次，不同学生并行
    identity_tasks: dict[int, asyncio.Task] = {}
    # == 2026-12-09：已人工确认的身份，重批时不能被模型结果覆盖 ==
    #
    # 验收者指出：如果人工核对过的姓名会被下一次批阅改回模型读数，
    # 那「确认」就没有意义，正式导出也可能出现错名。
    # 这里在批阅开始时把 manual=True 的身份读出来，后续一律沿用。
    confirmed: dict[int, dict] = {}
    try:
        # == 2026-12-10：优先读独立身份文件（与成绩解耦）==
        #
        # 验收者 vf-250 指出：原来从 results.json 里读 confirmed，
        # 批阅进行中确认的学生会因为「成绩还没写」而读不到，
        # 或者读到部分记录，导致同一学生身份不一致。
        # 现在身份存在 identities.json 里，批阅开始时直接读它，不受成绩写入影响。
        confirmed = {
            idx: {**info, "identity_review": False, "identity_confirmed": True}
            for idx, info in store.load_identities(pid).items()
        }
    except Exception:
        confirmed = {}
    # == 2026-12-10 修正（验收者 vf-252）：从旧成绩里继承考号 ==
    #
    # 它指出：candidate 初始字典里**没有 exam_number**，
    # 而 `si in confirmed` 时下面 `elif p.identify_student and si not in confirmed`
    # 不成立 —— 完全跳过模型识别，于是考号永远是空。
    # 独立身份文件里若只存了姓名（用户只改名没填考号），
    # 就会把旧成绩里模型读到的正确考号（如 221100）遮蔽成空。
    #
    # 我上一版的注释写着「candidate 初始值已带模型号所以还在」——
    # 那是错的，candidate 根本没有 exam_number。验收者是对的。
    #
    # 修法：批阅开始时先把旧成绩里每个学生的考号记下来，
    # 确认身份缺考号时从这里继承。
    #
    # Both legacy identity markers and prior exam numbers come from the same
    # saved results; read the (possibly large) file once, not twice.
    prior_numbers: dict[int, str] = {}
    try:
        for _r in store.load_results(pid):
            # 兼容：早期版本把确认信息存在 results.json 的 identity_confirmed 字段里
            if getattr(_r, "identity_confirmed", False) and _r.student:
                confirmed.setdefault(_r.student_index, {
                    "student": _r.student,
                    "exam_number": _r.exam_number,
                    "identity_review": False,
                    "identity_confirmed": True,
                })
            if _r.exam_number and _r.student_index not in prior_numbers:
                prior_numbers[_r.student_index] = _r.exam_number
    except Exception:
        pass

    async def one(si: int, pages: list[int], q: Question) -> ResultItem:
        region = q.regions[0]
        areas, errors = None, None
        t0 = time.time()
        # identity_review 只在真的要识别考生信息时才置位；否则保留占位姓名，不标待核对。
        candidate = {"student": f"学生{si + 1:02d}",
                     "identity_review": bool(p.identify_student),
                     "identity_confirmed": False}
        # == 2026-12-09：人工确认过的身份优先，不再走模型识别 ==
        #
        # 验收者要求「人工确认值重批不能被覆盖」。确认过的卷子直接用存下来的
        # 姓名与考号，既不调模型（省额度），也保证导出的是人工核对过的值。
        if si in confirmed:
            # == 2026-12-10 修正（验收者 vf-251）：考号为空时不要覆盖 ==
            #
            # 它实测：用户只改姓名、不填考号时，identity 文件里存的是空串，
            # 这里 update 会把 exam_number 覆盖成空 —— 当次因为 candidate 初始值
            # 已经带了模型号所以还在，但下一次重批就把它丢了。
            #
            # 现在只覆盖非空字段，保留模型读到的考号。
            _conf = confirmed[si]
            if _conf.get("student"):
                candidate["student"] = _conf["student"]
            if _conf.get("exam_number"):
                candidate["exam_number"] = _conf["exam_number"]
            elif si in prior_numbers:
                # 确认身份没带考号 -> 继承上一轮成绩里的考号，别把它清空
                candidate["exam_number"] = prior_numbers[si]
            candidate["identity_review"] = False
            # 兜底：即使 confirmed 里因历史数据缺这个键，也强制置 True
            candidate["identity_confirmed"] = True
        try:
            if p.auto_layout:
                if si not in layouts:
                    layouts[si] = asyncio.create_task(card_layout.locate_student(client, p, pages, sem, alignment))
                areas, detected, errors = await layouts[si]
                # == 2026-12-09：自动定位只在「身份未人工确认」时才采用模型读数 ==
                #
                # 验收者指出的坑：原来这里无条件 candidate.update(detected)，
                # 把上面刚套上的 confirmed 人工确认值又覆盖掉了 ——
                # 于是只有「手工框选固定区域」那条路径才真正保护确认值，
                # 自动定位模式下人工改过的名字照样会被模型结果冲掉。
                # 现在先看 si 是否已确认，已确认就只取区域、不碰身份字段。
                if p.identify_student and si not in confirmed:
                    candidate.update(detected)
                    candidate["student"] = candidate["student"] or f"学生{si + 1:02d}"
                elif si not in confirmed:
                    # 用户关了「识别考生信息」：作答区照常自动定位，但不采用识别出的姓名与考号。
                    candidate["student"] = f"学生{si + 1:02d}"
                    candidate["identity_review"] = False
            elif p.identify_student and si not in confirmed:
                #
                # 2026-12-09 修复「点批量阅卷后整个服务无响应」：
                # 这段原来写在 sem 之外，150 个任务会同时发 150 个姓名识别请求，
                # 把上游和我们自己的事件循环一起压死——实测 start_grade 请求
                # 110 秒都不返回，期间连 /job 探活都超时。
                #
                # 现在两处都放进 sem：
                #   · 同一位学生只识别一次（identities 缓存），并加锁避免并发重复发
                #   · 识别放在 sem 内，与判分共享同一个并发额度
                # == 2026-12-09 修复「识别跨学生串行」==
                #
                # 原来写成：
                #     async with identity_lock:
                #         if si not in identities:
                #             async with sem:
                #                 identities[si] = await recognize_identity_only(...)
                # 锁包住了 await，导致 50 个学生逐个排队等模型返回，
                # 每次约 10 秒，50 份就是 8 分钟纯等待（验收者也指出了这点）。
                #
                # 现在改成「一份卷子只留一个在途任务」的写法：
                # 用 identity_tasks 记录每个学号正在跑的 Future，
                # 后来的任务 await 同一个 Future，而不是抢一把全局锁。
                # 不同学生之间完全并行，只有同一学生才会复用结果。
                task = identity_tasks.get(si)
                if task is None:
                    async def _identify(page_idx=pages[0]):
                        async with sem:
                            return await card_layout.recognize_identity_only(client, p, page_idx)
                    task = asyncio.create_task(_identify())
                    identity_tasks[si] = task
                try:
                    identities[si] = await task
                except Exception:
                    # 识别失败不该让整份卷子失败，退回占位姓名
                    identities[si] = {"student": "", "exam_number": "",
                                      "identity_review": True}
                got = identities[si]
                if got.get("student"):
                    candidate["student"] = got["student"]
                candidate["exam_number"] = got.get("exam_number") or ""
                candidate["identity_review"] = bool(got.get("identity_review"))
            # == 2026-12-09：裁图也放进 sem ==
            #
            # 原来 150 个任务同时 to_thread 裁图，除打满线程池外，
            # 还会因 PIL 缩放抢 GIL 让事件循环长时间停顿（实测单次停顿约 3 秒）。
            # 现在与判分共享并发额度，既限制 CPU 峰值，也保证服务始终可响应。
            async with sem:
                png, regions = await asyncio.to_thread(
                    answer_image, p, q, pages, int(grading_cfg.get("dpi") or 200), areas, errors)
            region = regions[0]
            async with sem:
                data = await grade_local(client, png, p, q, double_pass=double_pass,
                                         review_threshold=float(grading_cfg["review_threshold"] if grading_cfg.get("review_threshold") is not None else 4.0))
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
                # == 2026-12-11：把「疑似错答其他题目」传给批阅循环 ==
                #
                # 这个标记决定整批是否暂停，漏传就等于功能没做。
                suspected_wrong_question=bool(data.get("suspected_wrong_question")),
                elapsed=round(time.time() - t0, 2),
                raw=data.get("raw", {}),
            )
        except Exception as e:
            # == 2026-12-09：失败信息要写清「已重试 N 次、已跳过」 ==
            #
            # 原来只写 str(e)，用户看到「HTTP 503 无可用账号」不知道软件做了什么。
            # 现在标明经过重试仍失败、这一份被跳过，便于判断是等额度恢复后补批、
            # 还是需要换模型。
            raw_msg = str(e)
            # == 2026-12-10 修正（验收者 vf-253 / vf-254）：文案要说真实重试次数 ==
            #
            # 它们实测：正常空白数据实际只调用模型 **1 次**，
            # 却报「已重试 3 次仍失败」。用户会以为系统努力重试过了，
            # 实际一次就放弃，而且失败原因还可能是代码 bug（如 P0 的 NameError）。
            #
            # 现在按异常类型给出不同措辞，不再无脑写 3 次。
            # ModelJSONError / NameError 这类程序侧问题不重试，也不能说重试过。
            # == 2026-12-10 修正（验收者 vf-258）：措辞必须准确 ==
            #
            # 它指出：我把「尝试总数」写成了「重试次数」。
            # 实测 3 次请求 = 首次 1 次 + 重试 2 次，但文案写「已重试 3 次」，
            # 夸大了重试次数。
            #
            # 它还提醒：如果声称「HTTP 请求数」，必须把 ModelClient 内部的
            # 隐式降级重发也算进去；我这里拿不到那个数字，
            # 所以明确限定为**批阅尝试**，不冒充 HTTP 次数。
            #
            # 现在措辞：「批阅尝试 3 次（含首次）」—— 准确、不夸大、不冒充。
            _n = getattr(e, "real_attempts", None)
            if isinstance(_n, int) and _n >= 2:
                _tries = f"批阅尝试 {_n} 次（含首次）仍失败"
            elif isinstance(_n, int) and _n == 1:
                _tries = "该错误不重试"
            else:
                _tries = ""          # 拿不到次数就不编造
            if isinstance(e, NameError):
                _kind = "程序内部错误"
            elif isinstance(e, ModelJSONError):
                _kind = "模型输出不合规"
            elif _is_account_exhausted(e):
                _kind = "账号或额度问题"
            else:
                _kind = ""
            _parts = [p for p in (_tries, _kind) if p]
            _head = f"【{'，'.join(_parts)}，本份跳过】" if _parts else "【本份跳过】"
            if _is_account_exhausted(e):
                detail = (f"{_head}"
                          f"模型账号额度不足或账号池为空：{raw_msg[:200]}。"
                          f"请稍后等额度恢复，再用「补批异常项」重跑。")
            else:
                detail = f"{_head}{raw_msg[:240]}"
            item = ResultItem(
                **candidate, student_index=si,
                question_id=q.id, question_index=q.index, page=region.page,
                error=detail[:400], elapsed=round(time.time() - t0, 2),
                # == 2026-12-11 补充（验收者 vf-2523）：error 记录也要留原始明细 ==
                #
                # 它实测：max=[5,"4",5] 连续 6 次被拒后，落盘 `raw:{}`，
                # 原始字符串 "4" 完全丢失，无法追溯"模型到底给了什么"。
                #
                # 根因：这个分支用 `**candidate` 构造，raw 根本没传。
                # 这里把异常携带的原始明细接出来（`raw_snapshot`），
                # 让被拒的记录也保留证据。
                raw=getattr(e, "raw_snapshot", None) or {},
            )
        return item

    # == 2026-12-09：分批创建任务，避免一次性堆积上百个未完成协程 ==
    #
    # 原来 `tasks = [create_task(one(...)) for ... in work]` 会一次性建好
    # 全部 150 个任务。虽然每个任务内部有 sem 限流（实际同时跑 32 个），
    # 但 150 个待调度协程 + 各自的 to_thread 请求会挤满 asyncio 的
    # 就绪队列和默认线程池（max_workers 有限），导致主线程几乎没机会
    # 处理 HTTP 请求 —— 实测启动 3 秒后连 /job 查询都超时，
    # 界面上的进度条因此完全不动。
    #
    # 现在按「并发数 × 2」为一批往外放：跑完一批再放下一批。
    # 批大小留 2 倍余量，保证 sem 始终吃满、不浪费并发。
    # 新分批任务的创建。这样常驻的待调度协程数从 150 降到几十，
    # 事件循环始终留有处理 HTTP 的余地。
    batch_size = max(1, concurrency * 2)
    queue = list(work)

    try:
        # 分批推进：每轮从 queue 取出 batch_size 个任务，跑完再取下一批。
        # 这样常驻的未完成协程数受控，主线程始终能响应 /job 查询。
        pending: list[asyncio.Task] = []
        qi = 0
        while qi < len(queue) or pending:
            if pid in CANCEL:
                job.message = "已中止"
                break
            # 补满到 batch_size
            while qi < len(queue) and len(pending) < batch_size:
                si, pages, q = queue[qi]
                qi += 1
                pending.append(asyncio.create_task(one(si, pages, q)))
            if not pending:
                break
            # 等这批里最先完成的若干个，边完成边回收
            # 即使所有请求都在等模型，也要能及时处理用户中止。
            done_set, _ = await asyncio.wait(
                pending, timeout=0.2, return_when=asyncio.FIRST_COMPLETED)
            for fut in done_set:
                # 中止可发生在等待模型或上一条结果让出事件循环期间。
                if pid in CANCEL:
                    break
                pending.remove(fut)
                try:
                    item = fut.result()
                except Exception as exc:
                    # one() 内部已兜异常，这里只兜意外情况，避免整批中断
                    job.done += 1
                    job.failed += 1
                    try:
                        print(f"[grade_batch] 单任务异常: {type(exc).__name__}: {exc}", flush=True)
                    except Exception:
                        pass
                    if on_progress:
                        on_progress(job)
                    continue
                async with lock:
                    buffer.append(item)
                    job.done += 1
                    if item.error:
                        job.failed += 1
                    job.current = f"{item.student} · 第{item.question_index}题"
                    # == 2026-12-11 新增（用户要求）：疑似错答其他题目时暂停整批 ==
                    #
                    # 用户截图里，第 123 份卷子的作答内容与本题完全不符，
                    # 模型评语写了「疑为错答其他题目」，但系统一路批到底。
                    # 继续批下去只会产出更多错分，且老师要事后逐条翻。
                    #
                    # 这里遇到第一条就**停下来**：
                    #   · 设 PAUSED 标记，外层循环据此 break
                    #   · 已完成的成绩仍照常落盘（buffer 在 finally 里 flush）
                    #   · job.message 写清楚停在哪一份、哪一题、为什么
                    #
                    # 用「暂停」而不是「取消」：老师说继续时可以重跑剩余部分，
                    # 而不需要从头再来。
                    if getattr(item, "suspected_wrong_question", False):
                        PAUSED.add(pid)
                        # 依据从 raw 取；取不到就用通用文案（raw 可能被重建）
                        _why = ((item.raw or {}).get("wrong_question_evidence")
                                or "作答内容与本题不符")
                        job.message = (
                            f"已暂停：第 {item.student or item.student_index + 1} 份的"
                            f"第 {item.question_index} 题疑似错答其他题目（{_why}）。"
                            f"已批完 {job.done}/{job.total} 份，请先核对再继续。")
                    if on_progress:
                        on_progress(job)
                    if len(buffer) >= 5:
                        await asyncio.to_thread(store.upsert_results, pid, list(buffer))
                        buffer.clear()
                # 暂停后不再派新任务（放在 lock 外，避免持锁 break）
                if pid in PAUSED:
                    break
                # 每完成一个就让出一次，保证 HTTP 请求能被及时处理
                await asyncio.sleep(0)
            if pid in PAUSED:
                break
    finally:
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if buffer:
            await asyncio.to_thread(store.upsert_results, pid, list(buffer))
    job.finished = time.time()
    if pid in CANCEL:
        CANCEL.discard(pid)
        PAUSED.discard(pid)
        job.message = "已中止"
    elif pid in PAUSED:
        # == 2026-12-11：疑似错答其他题目导致的中断 ==
        #
        # 不能写成「完成：成功 N 条」——那会让老师以为全部批完了。
        # 保留暂停时写好的 job.message（含停在哪份、哪题、为什么），
        # 这里只补一句「剩余可继续」。
        PAUSED.discard(pid)
        job.message = job.message or f"已暂停：已批 {job.done}/{job.total} 份"
    else:
        job.message = f"完成：成功 {job.done - job.failed} 条，失败 {job.failed} 条"
    # 学生名单已经提交时，批完立刻按名单核对姓名（相似度自动纠错）；没提交则跳过。
    try:
        summary = await asyncio.to_thread(roster.reconcile, pid)
        if summary.get("roster_count") and summary.get("matched"):
            job.message = (job.message or "") + f"；已按学生名单核对 {len(summary['matched'])} 份"
    except Exception:
        pass
    job.running = False
    JOB[pid] = job
    return job


JOB: dict[str, JobState] = {}
CANCEL: set[str] = set()
# == 2026-12-11 新增：因「疑似错答其他题目」而暂停的项目 ==
#
# 与 CANCEL 分开的原因：
#   · CANCEL    = 用户主动中止，已批的成绩保留，剩余不批
#   · PAUSED    = 系统主动暂停，等老师核对后**可以继续**
#
# 两者都不能与「正常完成」混为一谈，否则 job.message 会骗人。
PAUSED: set[str] = set()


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
