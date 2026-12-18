"""学生名单（姓名 + 学号）：读取 Excel/图片，并与 AI 识别的考生身份核对。

名单是真实姓名的权威来源。识别出来的姓名可能有错别字（手写/印刷识别都会），
所以按「学号精确匹配 → 姓名相似度 + 唯一性」的顺序自动匹配；拿不准的不改。
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
import unicodedata
from difflib import SequenceMatcher

from . import store

ROSTER_FILE = "roster.json"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
EXCEL_SUFFIXES = (".xlsx", ".xlsm")
NAME_THRESHOLD = 0.6
SHORT_NAME_THRESHOLD = 0.5
MARGIN = 0.08


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _header(value) -> str:
    return re.sub(r"[\s\u3000]+", "", _cell(value)).lower()


def _header_columns(row) -> tuple[int | None, int | None]:
    name_col = number_col = None
    for index, cell in enumerate(row):
        text = _header(cell)
        if not text:
            continue
        if name_col is None and ("姓名" in text or text in ("名字", "name", "studentname")
                                 or "学生名字" in text):
            name_col = index
        elif number_col is None and any(key in text for key in (
                "学号", "考号", "考生号", "准考证", "学籍号", "studentid", "studentnumber")):
            number_col = index
    return name_col, number_col


def normalize_name(value) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"[\s\u3000·•.*_\-]+", "", text)


def normalize_number(value) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    text = re.sub(r"[\s\-]+", "", text)
    return text.lstrip("0") or text


def _dedupe(entries: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen = set()
    for entry in entries:
        name = " ".join(_cell(entry.get("name")).split())
        number = _cell(entry.get("number")).replace(" ", "")
        if not name:
            continue
        key = (normalize_name(name), normalize_number(number))
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "number": number})
    return out


def _rows_to_entries(rows) -> list[dict]:
    rows = [list(row) for row in rows]
    for index, row in enumerate(rows[:30]):
        name_col, number_col = _header_columns(row)
        if name_col is None:
            continue
        entries = []
        for row in rows[index + 1:]:
            if name_col >= len(row):
                continue
            name = _cell(row[name_col])
            number = _cell(row[number_col]) if number_col is not None and number_col < len(row) else ""
            if not name or name in ("姓名", "合计", "总计"):
                continue
            entries.append({"name": name, "number": number})
        return _dedupe(entries)
    return []


def parse_excel(raw: bytes) -> list[dict]:
    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    except Exception as exc:
        raise ValueError("无法读取这个 Excel 名单，请确认文件是 .xlsx 格式且没有损坏") from exc
    try:
        entries: list[dict] = []
        for sheet in book.worksheets:
            entries.extend(_rows_to_entries(sheet.iter_rows(values_only=True)))
    finally:
        try:
            book.close()
        except Exception:
            pass
    entries = _dedupe(entries)
    if not entries:
        raise ValueError("Excel 名单中没有读到学生姓名，请确认表头有「姓名」和「学号」两列")
    return entries


def parse_csv(raw: bytes) -> list[dict]:
    text = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("无法读取这个 CSV 名单，请另存为 UTF-8 编码")
    entries = _rows_to_entries(csv.reader(io.StringIO(text)))
    if not entries:
        raise ValueError("CSV 名单中没有读到学生姓名，请确认表头有「姓名」和「学号」两列")
    return entries


_ROSTER_PROMPT = """这是一份学生名单图片（打印表格、截图或手写名单）。请按图片逐行读出每位学生的姓名和学号。
要求：
- 只抄图片中看得清的内容，不要猜、不要补全、不要编造学号；看不清的学号留空字符串。
- 「学号 / 考号 / 准考证号 / 编号」等编号列都是学号；姓名列是学生姓名。
- 忽略表头、序号列、班级、成绩等与姓名学号无关的列。
- 按图片从上到下逐人列出，不要漏人，不要重复。
只返回一个 JSON 对象：{"students":[{"name":"张三","number":"20250101"}]}。"""


async def recognize_image(raw: bytes) -> list[dict]:
    """把名单图片交给当前视觉模型读成 [{name, number}]。"""
    from PIL import Image

    from .llm import ModelClient

    client = ModelClient()
    if client.mock:
        raise ValueError("当前是离线模拟模式。请先在「模型设置」连接视觉模型，再识别图片名单")
    try:
        with Image.open(io.BytesIO(raw)) as original:
            picture = original.convert("RGB")
            picture.thumbnail((2000, 2000))
            buffer = io.BytesIO()
            picture.save(buffer, "PNG")
    except Exception as exc:
        raise ValueError("无法读取这张名单图片，请换一张清晰的图片") from exc
    try:
        result = await client.vision(buffer.getvalue(), _ROSTER_PROMPT)
    except Exception as exc:
        raise ValueError(f"名单图片识别失败：{str(exc)[:160]}") from exc
    students = result.get("students") if isinstance(result, dict) else None
    if not isinstance(students, list):
        raise ValueError("模型没有返回可用的学生名单，请换一张清晰的图片重试")
    entries = []
    for item in students:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        number = item.get("number")
        if isinstance(number, (int, float)) and not isinstance(number, bool):
            number = _cell(number)
        if isinstance(name, str) and name.strip():
            entries.append({"name": name.strip()[:60],
                            "number": str(number).strip()[:40] if number is not None else ""})
    entries = _dedupe(entries)
    if not entries:
        raise ValueError("没有从图片中识别出学生姓名，请换一张清晰的名单图片重试")
    return entries


def load_roster(pid: str) -> dict:
    path = store.project_dir(pid) / ROSTER_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"entries": [], "source": ""}
    entries = []
    for item in data.get("entries") or []:
        if isinstance(item, dict) and str(item.get("name") or "").strip():
            entries.append({"name": str(item["name"]).strip(), "number": str(item.get("number") or "").strip()})
    return {"entries": entries, "source": str(data.get("source") or ""),
            "updated": data.get("updated") or 0}


def save_roster(pid: str, entries: list[dict], source: str = "") -> dict:
    payload = {"entries": _dedupe(entries), "source": source, "updated": time.time()}
    target = store._ensure(pid) / ROSTER_FILE
    store._write_json(target, json.dumps(payload, ensure_ascii=False, indent=1))
    return payload


def _placeholder(name: str) -> bool:
    return bool(re.fullmatch(r"学生\d+", (name or "").strip()))


def _ratio(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def _similarity_threshold(left: str, right: str) -> float:
    return SHORT_NAME_THRESHOLD if min(len(left), len(right)) <= 2 else NAME_THRESHOLD


def _score_against(entry: dict, names: set[str], numbers: set[str]) -> tuple[float, str]:
    """一份卷子的 AI 读数（可能多个名字/号码）与一位名单学生的匹配分。"""
    target_number = normalize_number(entry.get("number"))
    if target_number and any(normalize_number(number) == target_number for number in numbers):
        return 1.0, "number"
    target_name = normalize_name(entry.get("name"))
    best = 0.0
    enough = False
    for name in names:
        candidate = normalize_name(name)
        if not candidate or not target_name:
            continue
        score = _ratio(candidate, target_name)
        if score > best:
            best = score
            enough = score >= _similarity_threshold(candidate, target_name)
    if enough:
        return best, "name"
    return 0.0, ""


def _observed(pid: str) -> dict[int, dict]:
    results = store.load_results(pid)
    identities = store.load_identities(pid)
    observed: dict[int, dict] = {}
    for result in results:
        item = observed.setdefault(result.student_index, {"names": set(), "numbers": set()})
        name = (result.student or "").strip()
        if name and not _placeholder(name):
            item["names"].add(name)
        if result.exam_number:
            item["numbers"].add(str(result.exam_number).strip())
    for index, info in identities.items():
        item = observed.setdefault(index, {"names": set(), "numbers": set()})
        if info.get("student"):
            item["names"].add(str(info["student"]).strip())
        if info.get("exam_number"):
            item["numbers"].add(str(info["exam_number"]).strip())
    return observed


def reconcile(pid: str, entries: list[dict] | None = None) -> dict:
    """把名单与 AI 识别出的考生姓名/学号核对，自动匹配并写回结果与身份。

    只在有把握时写：学号相同，或姓名相似度够高且没有相近的竞争者。
    """
    roster = {"entries": entries} if entries is not None else load_roster(pid)
    roster_entries = _dedupe(roster.get("entries") or [])
    summary: dict = {"roster_count": len(roster_entries), "observed": 0, "matched": [],
                     "unmatched": [], "changed": 0, "missing_roster": []}
    if not roster_entries:
        summary["message"] = "还没有提交学生名单。"
        return summary
    observed = _observed(pid)
    summary["observed"] = len(observed)

    ranked: list[tuple[float, int, int, str]] = []
    for index, item in observed.items():
        scored = []
        for number, entry in enumerate(roster_entries):
            score, method = _score_against(entry, item["names"], item["numbers"])
            if score:
                scored.append((score, number, method))
        if not scored:
            continue
        scored.sort(key=lambda row: (-row[0], row[1]))
        best_score, best_number, best_method = scored[0]
        # 姓名相似度匹配必须明显优于第二名（唯一）才自动采用；学号一致则直接可信。
        if best_method == "name" and len(scored) > 1 and best_score - scored[1][0] < MARGIN:
            continue
        ranked.append((best_score, index, best_number, best_method))
    ranked.sort(key=lambda row: (-row[0], row[1], row[2]))

    assigned: dict[int, tuple[int, float, str]] = {}
    used: set[int] = set()
    for score, index, number, method in ranked:
        if index in assigned or number in used:
            continue
        assigned[index] = (number, round(score, 4), method)
        used.add(number)

    results = store.load_results(pid)
    identities = store.load_identities(pid)
    updated_results = []
    identity_updates: dict[int, dict] = {}
    for result in results:
        new = result
        if result.student_index in assigned:
            number, score, method = assigned[result.student_index]
            entry = roster_entries[number]
            item = observed.get(result.student_index) or {"names": set(), "numbers": set()}
            old = _old_reading(item)
            target = entry.get("number") or old["number"]
            identity_updates[result.student_index] = {"student": entry["name"], "exam_number": target}
            if (result.student != entry["name"] or result.exam_number != target
                    or result.identity_review or not result.identity_confirmed):
                new = result.model_copy(update={
                    "student": entry["name"],
                    "exam_number": target,
                    "identity_review": False,
                    "identity_confirmed": True,
                })
        updated_results.append(new)

    for index in sorted(assigned):
        if index not in identity_updates:
            entry = roster_entries[assigned[index][0]]
            old = _old_reading(observed.get(index) or {})
            identity_updates[index] = {"student": entry["name"],
                                       "exam_number": entry.get("number") or old["number"]}

    changed = 0
    for index in sorted(assigned):
        number, score, method = assigned[index]
        entry = roster_entries[number]
        item = observed.get(index) or {"names": set(), "numbers": set()}
        old = _old_reading(item)
        numbers = {normalize_number(value) for value in item["numbers"]}
        number_changed = bool(entry.get("number")) and normalize_number(entry["number"]) not in numbers
        changed_here = old["name"] != entry["name"] or number_changed
        if changed_here:
            changed += 1
        summary["matched"].append({
            "index": index, "name": entry["name"], "exam_number": entry.get("number") or old["number"],
            "old_name": old["name"], "old_number": old["number"],
            "score": score, "method": method, "changed": changed_here,
        })
    for index in sorted(observed):
        if index in assigned:
            continue
        old = _old_reading(observed[index])
        summary["unmatched"].append({"index": index, "name": old["name"],
                                     "exam_number": old["number"]})
    for number, entry in enumerate(roster_entries):
        if number not in used:
            summary["missing_roster"].append({"name": entry["name"], "number": entry.get("number") or ""})

    summary["changed"] = changed
    if updated_results != results or identity_updates:
        if updated_results != results:
            store.save_results(pid, updated_results)
        merged = dict(identities)
        for index, info in identity_updates.items():
            current = merged.get(index) or {}
            if current.get("student") != info["student"] or current.get("exam_number") != info["exam_number"]:
                merged[index] = info
        if merged != identities:
            store.save_identities(pid, merged)
    summary["message"] = describe(summary)
    return summary


def _old_reading(item: dict) -> dict:
    names = sorted(item.get("names") or [])
    numbers = sorted(item.get("numbers") or [])
    return {"name": names[0] if names else "", "number": numbers[0] if numbers else ""}


def describe(summary: dict) -> str:
    lines = [f"已读取 {summary.get('roster_count', 0)} 人的姓名和学号。"]
    if not summary.get("observed"):
        lines.append("当前还没有可核对的 AI 识别姓名（尚未批阅，或未开启「识别考生信息」）。"
                     "提交的名单已保存，批阅后会按这份名单自动核对。")
        return "\n".join(lines)
    lines.append(f"与 AI 识别结果核对：自动匹配 {len(summary.get('matched') or [])} 份，"
                 f"其中修正 {summary.get('changed', 0)} 份。")
    fixed = [item for item in (summary.get("matched") or []) if item.get("changed")]
    for item in fixed[:12]:
        via = "学号一致" if item.get("method") == "number" else f"姓名相似度 {item.get('score', 0):.2f}"
        lines.append(f"第 {item['index'] + 1} 份：{item.get('old_name') or '（未读出姓名）'} → "
                     f"{item['name']}（{via}）")
    if len(fixed) > 12:
        lines.append(f"……另有 {len(fixed) - 12} 份已修正")
    unmatched = summary.get("unmatched") or []
    for item in unmatched[:12]:
        lines.append(f"第 {item['index'] + 1} 份：AI 读到「{item.get('name') or '（空）'}」，"
                     "名单里没有足够接近的姓名，未自动修改，请人工核对")
    if len(unmatched) > 12:
        lines.append(f"……另有 {len(unmatched) - 12} 份未匹配")
    missing = summary.get("missing_roster") or []
    if missing:
        lines.append(f"名单中有 {len(missing)} 人没有对上已识别的答卷（可能缺考）："
                     + "、".join(item["name"] for item in missing[:12])
                     + ("……" if len(missing) > 12 else ""))
    return "\n".join(lines)
