"""OpenAI 兼容的模型客户端。默认指向本机 Ollama / vLLM，也可改回任意云 API。

设计要点：客户端不绑定具体模型，只依赖 /v1/chat/completions 协议，
因此本地 Qwen3-VL、线上豆包/DeepSeek 可以随时切换，只改 base_url 与 model 两项。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from logging.handlers import RotatingFileHandler
from typing import Any
from weakref import WeakKeyDictionary

import httpx

from .config import DATA_DIR, load_settings


class ModelError(RuntimeError):
    pass


class ModelJSONError(ModelError):
    """The model did not produce a usable structured response."""


def _unique_fields(pairs):
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ModelJSONError("模型回复含有重复的 JSON 字段")
        fields[name] = value
    return fields


def _invalid_constant(_):
    raise ModelJSONError("模型回复含有非有限 JSON 数值")


_grading_formats: WeakKeyDictionary[ModelClient, str] = WeakKeyDictionary()


def object_schema(properties: dict) -> dict:
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def _unsupported_option(response: httpx.Response, name: str) -> bool:
    if response.status_code not in (400, 422):
        return False
    detail = response.text.lower()
    return name in detail and any(word in detail for word in (
        "unsupported", "not supported", "not support", "unknown", "unrecognized",
        "unexpected", "extra_forbidden", "extra inputs", "not permitted",
        "not allowed", "invalid value", "not a valid", "must be one of", "literal_error",
    ))


def _extract_json(text: str) -> dict:
    text = (text or "").strip().lstrip("\ufeff").strip()
    if text.startswith("<think>") and "</think>" in text:
        text = text.split("</think>", 1)[1].strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text).strip()
    if not text:
        raise ModelJSONError("模型回复正文为空")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or text.startswith("["):
        raise ModelJSONError("模型未返回 JSON 对象")
    # Keep unfinished containers intact. A complete nested object is not a grade.
    suffix = text[end+1:]
    candidate = (text[start:end+1] if end > start and not re.search(r"[{}\[\]]", suffix)
                 and not suffix.lstrip().startswith(",") else text[start:])
    try:
        return json.loads(candidate, strict=False, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    except json.JSONDecodeError:
        # Skip quoted strings when removing a trailing comma (including quoted student work).
        clean = re.sub(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])', lambda m: "" if m[0] == "," else m[0],
                       candidate, flags=re.DOTALL)
        try:
            return json.loads(clean, strict=False, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
        except json.JSONDecodeError as exc:
            raise ModelJSONError(f"模型未返回完整、合法的 JSON（解析位置 {exc.pos + 1}，正文 {len(text)} 字符）") from exc


def _mock_enabled() -> bool:
    return os.environ.get("GRADER_MOCK", "").strip().lower() in {"1", "true", "yes"}


def _mock_grade(prompt: str, full_score: float, step: float) -> dict:
    """离线演示用：按文本长度给出稳定可复现的分数，便于先把界面和流程跑通。"""
    h = int(hashlib.md5(prompt.encode("utf-8", "ignore")).hexdigest()[:8], 16)
    ratio = 0.55 + (h % 35) / 100.0
    raw = full_score * min(ratio, 0.95)
    score = round(raw / max(step, 0.01)) * max(step, 0.01)
    score = max(0.0, min(score, full_score))
    return {
        "transcript": "（离线模拟模式：此处应为视觉模型识别出的学生答案原文）",
        "legibility": 0.82,
        "score": score,
        "dimensions": [
            {"name": "内容", "score": round(score * 0.5, 1), "max": round(full_score * 0.5, 1),
             "reason": "观点基本明确，论据与论点关联度一般。"},
            {"name": "表达", "score": round(score * 0.3, 1), "max": round(full_score * 0.3, 1),
             "reason": "语言通顺，存在个别用词不当。"},
            {"name": "发展", "score": round(score * 0.2, 1), "max": round(full_score * 0.2, 1),
             "reason": "有一定思辨意识，深度不足。"},
        ],
        "evidence": ["（模拟引用）"],
        "deductions": ["论证层次较平，缺少递进"],
        "comment": "结构完整，建议补充具体事例支撑观点。",
        "confidence": 0.66,
        "needs_review": False,
    }


class ModelClient:
    def __init__(self, override: dict | None = None):
        s = load_settings()["model"]
        if override:
            s = {**s, **override}
        self.base_url = (s.get("base_url") or "").rstrip("/")
        self.api_key = s.get("api_key") or "local"
        self.model = s.get("model") or "qwen3-vl:8b"
        self.timeout = float(s.get("timeout") or 180)
        self.temperature = float(s.get("temperature") if s.get("temperature") is not None else 0.2)
        self.max_tokens = int(s.get("max_tokens") or 4096)
        self.mock = _mock_enabled() or not self.base_url

    @property
    def mode(self) -> str:
        if self.mock:
            return "mock" if not self.base_url else "offline-mock"
        return "local" if any(k in self.base_url for k in ("127.0.0.1", "localhost", "0.0.0.0")) else "remote"

    async def ping(self) -> dict:
        if self.mock:
            return {"ok": False, "mode": self.mode, "detail": "离线模拟模式，未连接真实模型"}
        try:
            async with httpx.AsyncClient(timeout=8) as c:
                r = await c.get(f"{self.base_url}/models",
                                headers={"Authorization": f"Bearer {self.api_key}"})
                if r.status_code == 200:
                    names = [m.get("id") for m in (r.json().get("data") or [])]
                    names = [name for name in names if isinstance(name, str) and name]
                    if not self.model or self.model not in names:
                        return {"ok": False, "reachable": True, "mode": self.mode, "models": names,
                                "detail": "服务可达，但可用列表中未找到当前模型，请核对模型名。"}
                    return {"ok": True, "mode": self.mode, "models": names,
                            "detail": f"已连接，可用模型：{', '.join(names[:6]) or '未列出'}"}
                return {"ok": False, "mode": self.mode, "detail": f"HTTP {r.status_code}"}
        except Exception as e:
            return {"ok": False, "mode": self.mode, "detail": f"连接失败：{e}"}

    async def chat(self, messages: list[dict], json_mode: bool = True,
                   *, reasoning_effort: str | None = None, json_schema: dict | None = None) -> str:
        if self.mock:
            raise ModelError("mock")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        grading_format = _grading_formats.get(self, "json_schema") if json_schema is not None else "json_object"
        if json_mode and grading_format == "json_schema":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "grading_result", "strict": True, "schema": json_schema},
            }
        elif json_mode and grading_format == "json_object":
            payload["response_format"] = {"type": "json_object"}
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=self.timeout) as c:
            r = await c.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
            # Retry only explicitly rejected options, stepping down the response format.
            # Authentication, rate-limit and server failures must not duplicate inference.
            while r.status_code >= 400:
                if (payload.get("response_format", {}).get("type") == "json_schema"
                        and (_unsupported_option(r, "response_format") or _unsupported_option(r, "json_schema"))):
                    _grading_formats[self] = "json_object"
                    payload["response_format"] = {"type": "json_object"}
                    r = await c.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
                    continue
                rejected = next((name for name in ("reasoning_effort", "response_format")
                                 if name in payload and _unsupported_option(r, name)), None)
                if rejected is None:
                    raise ModelError(f"HTTP {r.status_code}: {r.text[:300]}")
                if rejected == "response_format" and json_schema is not None:
                    _grading_formats[self] = "text"
                payload.pop(rejected)
                r = await c.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
            try:
                data = r.json()
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ModelJSONError("模型接口返回的响应无法解析为 JSON") from exc
        if isinstance(data, dict) and data.get("error"):
            raise ModelError("模型服务返回错误，请检查模型服务记录")
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (TypeError, KeyError, IndexError) as exc:
            raise ModelJSONError("模型接口返回结构异常，缺少回复内容") from exc
        if isinstance(content, list) and all(isinstance(part, dict) and part.get("type") == "text"
                                            and isinstance(part.get("text"), str) for part in content):
            content = "".join(part["text"] for part in content)
        if content is not None and not isinstance(content, str):
            raise ModelJSONError("模型回复的内容格式异常")
        if json_mode and (json_schema is not None or choice.get("finish_reason") == "length"):
            try:
                _extract_json(content or "")
            except ModelJSONError as exc:
                finish = choice.get("finish_reason")
                finish = finish if finish in ("stop", "length", "content_filter", "tool_calls") else "unknown"
                usage = data.get("usage")
                tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
                reason = "模型达到输出长度上限，评分回复被截断" if finish == "length" else str(exc)
                log = logging.getLogger("grader.model_format")
                try:
                    if not log.handlers:
                        handler = RotatingFileHandler(DATA_DIR / "model-format.log", maxBytes=131072,
                                                      backupCount=1, encoding="utf-8")
                        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
                        log.addHandler(handler)
                        log.propagate = False
                    log.warning("finish=%s tokens=%s format=%s chars=%s %s", finish,
                                tokens if type(tokens) is int else "-", grading_format, len(content or ""), reason)
                except OSError:
                    pass
                raise ModelJSONError(reason) from exc
        return content or ""

    async def vision_text(self, image_png: bytes, prompt: str, system: str = "", json_mode: bool = False,
                          *, reasoning_effort: str | None = None, json_schema: dict | None = None) -> str:
        b64 = base64.b64encode(image_png).decode()
        messages: list[dict] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        })
        return await self.chat(messages, json_mode=json_mode, reasoning_effort=reasoning_effort,
                               json_schema=json_schema)

    async def vision(self, image_png: bytes, prompt: str, system: str = "", json_mode: bool = True,
                     *, reasoning_effort: str | None = None, json_schema: dict | None = None) -> dict:
        return _extract_json(await self.vision_text(image_png, prompt, system, json_mode,
                                                   reasoning_effort=reasoning_effort, json_schema=json_schema))

    async def text_json(self, prompt: str, system: str = "", json_mode: bool = True) -> dict:
        messages: list[dict] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        text = await self.chat(messages, json_mode=json_mode)
        return _extract_json(text)
