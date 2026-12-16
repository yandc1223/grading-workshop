"""成绩统计与导出。所有指标从 results.json 现算，保证与界面显示一致。"""
from __future__ import annotations

import statistics
from collections import Counter
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import local_scores, store
from .schemas import ProjectMeta, Question, ResultItem

THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
HEAD_FILL = PatternFill("solid", fgColor="EAF0F6")
WARN_FILL = PatternFill("solid", fgColor="FDECEC")


def subquestion_scores(q: Question, result: ResultItem) -> dict[int, float]:
    return local_scores.reconcile(q, result.score, result.dimensions)[0]


def compute(p: ProjectMeta, items: list[ResultItem] | None = None) -> dict:
    items = items if items is not None else store.load_results(p.id)
    qs = p.questions
    qmap = {q.id: q for q in qs}

    by_student: dict[int, dict] = {}
    for r in items:
        s = by_student.setdefault(r.student_index, {
            "index": r.student_index, "name": r.student, "exam_number": "", "total": 0.0,
            "identity_review": False, "identities": set(), "verified_identity": False,
            "by_q": {}, "by_subquestion": {}, "subquestion_notes": {},
            "subquestion_filled": {}, "subquestion_rows": {},
            "wrong": [], "review": 0, "errors": 0,
        })
        if r.student and not s["name"]:
            s["name"] = r.student
        if r.exam_number:
            s["identities"].add((r.student, r.exam_number))
            if not s["exam_number"] or (s["identity_review"] and not r.identity_review):
                s["exam_number"] = r.exam_number
                s["name"] = r.student or s["name"]
        s["verified_identity"] |= bool(r.exam_number and not r.identity_review)
        s["identity_review"] |= r.identity_review
        if r.error:
            s["errors"] += 1
            continue
        s["by_q"][r.question_id] = r.score
        q = qmap.get(r.question_id)
        if q:
            # Reconcile once: rows contain the same canonical parts as
            # reconcile(), and are also what the summary/XLSX need.
            rows, note = local_scores.reconcile_rows(q, r.score, r.dimensions)
            parts = {row["number"]: row["score"] for row in rows} if rows else {}
            if parts:
                s["by_subquestion"][q.id] = parts
                # == 2026-12-11（验收者 vf-2522）：同时存对账明细，供 XLSX 直接用 ==
                #
                # 它实测：历史数据里 number 是字符串 "1"/"2"、max 是 8/7，
                # summary 能正确显示得分，但导出的 XLSX「小题满分」列全空 ——
                # 因为我在 export_xlsx 里又自己查了一遍编号，那段只认 int。
                #
                # 根因是「同一份数据两处各自解释」。现在由 reconcile_rows 统一产出，
                # XLSX 只消费不再查号，兼容逻辑只存在于一处。
                if rows:
                    s["subquestion_rows"][q.id] = rows
                # == 2026-12-10 新增：记录哪些小题分是系统补的 ==
                #
                # 验收者 vf-250 指出：补全值和模型给值在汇总/Excel 里不可区分。
                # 这里把来源标记一并带出去，报表和前端据此显示。
                flags = local_scores.repair_flags(r.dimensions)
                filled = [n for n, f in flags.items() if f == "filled"]
                capped = [n for n, f in flags.items() if f == "cap"]
                if filled:
                    s.setdefault("subquestion_filled", {})[q.id] = filled
            elif note:
                s["subquestion_notes"][q.id] = note
        if q and q.full_score and r.score < q.full_score * 0.6:
            s["wrong"].append(r.question_index)
        if r.needs_review or (q and q.id in s["subquestion_notes"]):
            s["review"] += 1

    # 按显示的逐题分十进制相加，避免浮点尾差影响名次、界面和导出。
    for s in by_student.values():
        s["total"] = float(sum(Decimal(str(v)) for v in s["by_q"].values()))
    students = sorted(by_student.values(), key=lambda x: (bool(x["errors"]), -x["total"]))
    duplicate_numbers = Counter(s["exam_number"] for s in students if s["exam_number"])
    for i, s in enumerate(students, 1):
        conflicting = len(s.pop("identities")) > 1
        verified = s.pop("verified_identity")
        s["identity_review"] = (s["identity_review"] and not verified) or conflicting or duplicate_numbers[s["exam_number"]] > 1
        s["rank"] = None if s["errors"] else i
        if s["errors"]:
            s["total"] = None

    # One pass over the rows for question statistics.  Avoid rescanning all
    # results twice per question on large projects.
    stats: dict[str, dict] = {}
    for r in items:
        acc = stats.get(r.question_id)
        if acc is None:
            acc = stats[r.question_id] = {"vals": [], "review": 0}
        if not r.error:
            acc["vals"].append(r.score)
        if r.needs_review or r.question_id in by_student[r.student_index]["subquestion_notes"]:
            acc["review"] += 1
    questions = []
    for q in qs:
        acc = stats.get(q.id)
        vals = acc["vals"] if acc else []
        if vals:
            questions.append({
                "id": q.id, "index": q.index, "title": q.title or f"第{q.index}题",
                "full": q.full_score, "count": len(vals),
                "avg": round(statistics.fmean(vals), 2),
                "max": max(vals), "min": min(vals),
                "score_rate": round(statistics.fmean(vals) / q.full_score, 3) if q.full_score else 0,
                "zero": sum(1 for v in vals if v <= 0),
                "review": acc["review"],
            })

    totals = [s["total"] for s in students if s["total"] is not None]
    full_total = float(sum(Decimal(str(q.full_score)) for q in qs))
    klass = {
        "count": len(by_student),
        "avg": round(statistics.fmean(totals), 2) if totals else None,
        "max": max(totals) if totals else None,
        "min": min(totals) if totals else None,
        "std": round(statistics.pstdev(totals), 2) if len(totals) > 1 else 0,
        "full_total": full_total,
        "review": sum(bool(r.needs_review or r.question_id in by_student[r.student_index]["subquestion_notes"])
                      for r in items),
        "errors": sum(1 for r in items if r.error),
        "graded": len(totals),
    }
    return {"class": klass, "students": students, "questions": questions}


def _style_header(ws, row: int = 1) -> None:
    for c in ws[row]:
        c.font = Font(bold=True)
        c.fill = HEAD_FILL
        c.border = BORDER
        c.alignment = Alignment(horizontal="center", vertical="center")


def export_xlsx(p: ProjectMeta, out: Path) -> Path:
    items = store.load_results(p.id)
    data = compute(p, items)
    qs = p.questions
    qmap = {q.id: q for q in qs}
    wb = Workbook()

    ws = wb.active
    ws.title = "汇总"
    ws.append(["姓名", "准考证号", "总分"] + [f"第{q.index}题" for q in qs] + ["排名", "身份待核对", "评分待复核", "异常"])
    _style_header(ws)
    for s in data["students"]:
        row = [s["name"], s["exam_number"], s["total"]]
        for q in qs:
            row.append(s["by_q"].get(q.id, ""))
        row += [s["rank"], "是" if s["identity_review"] else "", s["review"] or "", s["errors"] or ""]
        ws.append(row)
        ws.cell(ws.max_row, 1).data_type = "s"
        ws.cell(ws.max_row, 2).data_type = "s"
        if s["review"] or s["errors"] or s["identity_review"]:
            for c in ws[ws.max_row]:
                c.fill = WARN_FILL
    ws.append([])
    k = data["class"]
    ws.append(["班级均分", k["avg"]])
    ws.append(["最高分", k["max"]])
    ws.append(["最低分", k["min"]])
    ws.append(["标准差", k["std"]])
    ws.append(["总人数", k["count"]])
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 21
    for i in range(3, 8 + len(qs)):
        ws.column_dimensions[get_column_letter(i)].width = 10
    ws.freeze_panes = "D2"

    ws2 = wb.create_sheet("明细")
    ws2.append(["姓名", "准考证号", "题号", "得分", "满分", "作答字数", "可读性", "置信度",
                "待复核", "给分建议", "答案复述"])
    _style_header(ws2)
    students = {s["index"]: s for s in data["students"]}
    parts_sheet = wb.create_sheet("小题得分")
    # == 2026-12-11 新增（验收者 vf-2521 指出）：导出「小题满分」列 ==
    #
    # 它指出：上一版 XLSX 的「小题得分」表只有 7 列，**没有小题满分**，
    # 于是后端补齐的 max 用户根本看不到 —— 只有得分 5 不算导出了 max。
    #
    # 这在真实场景里很重要：老师要判断「这个 5 分是满分还是丢分了」，
    # 必须同时看到得分和满分。否则 5/5 和 5/6 在表里长得一样。
    parts_sheet.append(["姓名", "准考证号", "题号", "本题得分",
                        "小题序号", "小题得分", "小题满分", "复核说明"])
    _style_header(parts_sheet)
    for r in sorted(items, key=lambda x: (x.student_index, x.question_index)):
        q = qmap.get(r.question_id)
        student = students[r.student_index]
        points = student["by_subquestion"].get(r.question_id, {})
        note = r.error or student["subquestion_notes"].get(r.question_id, "")
        legibility = r.raw.get("legibility") if isinstance(r.raw, dict) else None
        ws2.append([
            student["name"], student["exam_number"], r.question_index,
            None if r.error else r.score, q.full_score if q else "",
            len(r.transcript or ""),
            round(legibility, 2) if type(legibility) in (int, float) else None,
            round(r.confidence, 2),
            "是" if r.needs_review or note else "",
            "；".join(filter(None, ["；".join(r.deductions), note])),
            (r.transcript or "")[:400],
        ])
        for col in (1, 2, 10, 11):
            ws2.cell(ws2.max_row, col).data_type = "s"
        for number, score in (points.items() if points and not r.error else [(None, None)]):
            # == 2026-12-10：在「复核说明」里标出该小题分的来源 ==
            #
            # 验收者 vf-251 指出：我把 subquestion_filled 加进了 compute 的返回，
            # 但 export_xlsx 和前端都没有消费它，用户在导出的表格里依然分不清
            # 哪些小题分是模型给的、哪些是系统按总分补的。
            #
            # 这里利用现成的「复核说明」列标注来源，不新增列（不给用户改表格结构）。
            _tags = []
            if note:
                _tags.append(note)
            if r.needs_review:
                _tags.append("待复核")
            _filled = student["subquestion_filled"].get(r.question_id)
            if _filled and number in _filled:
                _tags.append("此小题分为系统补全（非模型判断）")
            # == 2026-12-11（验收者 vf-2522 #2）：改从对账结果取满分 ==
            #
            # 原来这里自己查一遍编号：
            #     if type(_d.get("number")) is int: _caps[...] = _d.get("max")
            # 历史数据的编号是字符串 "1"/"2"，整条被跳过，导出的满分列全空。
            #
            # 现在直接用 compute 里 reconcile_rows 产出的同一份对账结果 ——
            # 兼容逻辑只存在于 local_scores 一处，导出不再自己解释数据。
            _rows = {x["number"]: x for x in
                     student["subquestion_rows"].get(r.question_id, [])}
            _cap = (_rows.get(number) or {}).get("max")
            parts_sheet.append([student["name"], student["exam_number"], r.question_index,
                                None if r.error else r.score, number, score,
                                _cap,
                                "；".join(_tags)])
            for col in (1, 2, 8):
                parts_sheet.cell(parts_sheet.max_row, col).data_type = "s"
    parts_sheet.freeze_panes = "D2"
    parts_sheet.auto_filter.ref = parts_sheet.dimensions
    for col, width in zip("ABCDEFGH", (14, 21, 9, 12, 12, 12, 12, 40)):
        parts_sheet.column_dimensions[col].width = width
    for col, w in zip("ABCDEFGHIJK", (12, 21, 7, 8, 8, 10, 9, 9, 9, 46, 60)):
        ws2.column_dimensions[col].width = w
    for row in ws2.iter_rows(min_row=2):
        for c in row:
            c.border = BORDER
            if c.column in (10, 11):
                c.alignment = Alignment(wrap_text=True, vertical="top")
    ws2.freeze_panes = "D2"
    ws2.auto_filter.ref = ws2.dimensions

    ws3 = wb.create_sheet("题目分析")
    ws3.append(["题号", "题目", "满分", "作答人数", "平均分", "得分率", "最高", "最低", "零分人数", "待复核"])
    _style_header(ws3)
    for q in data["questions"]:
        ws3.append([q["index"], q["title"], q["full"], q["count"], q["avg"],
                    f"{q['score_rate'] * 100:.1f}%", q["max"], q["min"], q["zero"], q["review"]])
    for col, w in zip("ABCDEFGHIJ", (8, 30, 8, 10, 9, 9, 8, 8, 10, 9)):
        ws3.column_dimensions[col].width = w

    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out))
    return out
