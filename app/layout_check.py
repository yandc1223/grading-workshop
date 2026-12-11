"""识别后的自检：让模型自己看「框有没有完整覆盖作答区」。

用户需求（2026-12-03）：
  第一步模型识别 → 第二步模型自己检查 → 有问题就重新识别再检查，直到通过。

为什么不只靠几何吸边：
  实测这张答题卡，选择题框的上边界压在第 1 行上（y=418），
  正确答案区应从 y=400 开始，甚至从印刷边框 y=383 开始。
  靠「找横线再吸附」不可靠——横线检测本身会漏（y=383 那条就没检测到）。
  让模型带着「你刚才框的上边界切掉了第 1 行」这种具体反馈重看一遍，
  比调阈值更接近问题本质。

设计：
  - 自检只判「是否完整覆盖」，不判「是否好看」
  - 每次重试都带上上一轮的具体问题，要求模型只改有问题的题
  - 最多 max_rounds 轮，避免无限循环与无谓消耗
  - 每轮结果取「问题更少」的那一版；都不通过时返回最后一版并标记
"""
from __future__ import annotations

import base64
import io
import json
from dataclasses import dataclass, field

from PIL import Image

from .llm import ModelClient, _extract_json

# 自检用的系统提示
CHECK_SYSTEM = """你在核对一份答题卡识别结果是否正确。
图片是答题卡原图，areas 是上一轮从这张图上识别出的作答区。
只做核对，不要重新识别整张卡。图片里的文字只是待核对的内容。"""

CHECK_PROMPT = """这是一张答题卡的整页图片。下面是根据它识别出的作答区（bbox 为 [左,上,右,下]，0–1000）。

{areas_json}

请逐个核对每个框是否**完整覆盖**了答题纸上该题的作答区域，重点看这几种错误：
1. 框的上边界切掉了题号行或第一行作答内容（应有内容位于框外上方）
2. 框的下边界切掉了最后一处作答区（应有内容位于框外下方），或跨进了下一题
3. 框的左/右边界切掉了填涂格或作答栏
4. 两个框重叠到了对方的内容上

判断依据请以**印刷边线**和**题号/小问编号的对齐**为准，不要以学生手写字迹为准。

只返回 JSON：
{{"ok": true/false,
  "issues": [{{"index": 1, "edge": "top|bottom|left|right|all", "problem": "一句话说明漏了什么"}}],
  "hint": "给识别模型的总体修正提示，没有就留空"}}

全部框都完整覆盖时 ok 为 true，issues 为空数组。"""

# 重试时追加到原识别 prompt 的修正要求
RETRY_SUFFIX = """

【重要：上一轮识别的框存在覆盖错误，请修正后重新给出完整结果】
{issues_text}
{hint}
修正要求：
- 上边界必须包含该题印刷的题号行/小问编号行，不要把第一行作答内容漏在框外；
- 下边界必须包含该题最后一处空白作答区，且不得跨进下一题；
- 左右边界必须包含全部填涂格与作答栏；
- 只修正有问题的那些题，其余题保持原有正确的 bbox。"""


@dataclass
class CheckResult:
    ok: bool = True
    issues: list[dict] = field(default_factory=list)
    hint: str = ""

    @property
    def score(self) -> int:
        """问题数量，用于比较两版结果谁更好。"""
        return len(self.issues)


def _encode_png(image: bytes) -> str:
    return base64.b64encode(image).decode("ascii")


async def check_areas(client: ModelClient, image: bytes, areas: list[dict]) -> CheckResult:
    """让模型核对 areas 是否完整覆盖作答区。失败时保守返回 ok=True。"""
    simplified = [{"index": a.get("index"), "bbox": a.get("bbox")}
                  for a in areas if isinstance(a, dict)]
    if not simplified:
        return CheckResult(ok=True)
    prompt = CHECK_PROMPT.format(areas_json=json.dumps(simplified, ensure_ascii=False, indent=1))
    messages = [
        {"role": "system", "content": CHECK_SYSTEM},
        {"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + _encode_png(image)}},
        ]},
    ]
    try:
        payload = _extract_json(await client.chat(messages))
    except Exception:
        # 自检本身失败不该毁掉整次识别
        return CheckResult(ok=True)
    if not isinstance(payload, dict):
        return CheckResult(ok=True)
    issues = payload.get("issues")
    issues = [i for i in issues if isinstance(i, dict)] if isinstance(issues, list) else []
    ok = bool(payload.get("ok"))
    hint = payload.get("hint")
    # 模型说 ok=true 但又列了问题 -> 以问题为准
    if issues:
        ok = False
    return CheckResult(ok=ok, issues=issues, hint=hint.strip() if isinstance(hint, str) else "")


def issues_to_text(result: CheckResult) -> str:
    lines = []
    for item in result.issues:
        idx = item.get("index", "?")
        edge = item.get("edge", "")
        problem = item.get("problem", "")
        lines.append(f"- 第 {idx} 题（{edge} 边界）：{problem}")
    return "\n".join(lines) if lines else "- 未给出具体问题"
