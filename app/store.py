"""轻量 JSON 项目存储。一个项目一个目录：project.json / paper.pdf / results.json / pages/"""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .config import PROJECTS_DIR
from .schemas import ProjectMeta, ResultItem, new_id


def project_dir(pid: str) -> Path:
    return PROJECTS_DIR / pid


def _ensure(pid: str) -> Path:
    d = project_dir(pid)
    (d / "pages").mkdir(parents=True, exist_ok=True)
    return d


def list_projects() -> list[dict]:
    items = []
    for d in sorted(PROJECTS_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        f = d / "project.json"
        if f.exists():
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
                items.append({
                    "id": m["id"],
                    "name": m["name"],
                    "grade": m.get("grade", ""),
                    "subject": m.get("subject", ""),
                    "page_count": m.get("page_count", 0),
                    "questions": len(m.get("questions", [])),
                    "created": m.get("created", 0),
                })
            except Exception:
                continue
    return items


def create_project(name: str, grade: str, subject: str, question_type: str) -> ProjectMeta:
    pid = new_id("p")
    _ensure(pid)
    meta = ProjectMeta(id=pid, name=name, grade=grade, subject=subject, question_type=question_type)
    save_project(meta)
    return meta


def load_project(pid: str) -> ProjectMeta:
    f = project_dir(pid) / "project.json"
    if not f.exists():
        raise FileNotFoundError(pid)
    return ProjectMeta(**json.loads(f.read_text(encoding="utf-8")))


def _write_json(target: Path, content: str) -> None:
    with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        staged.write_text(content, encoding="utf-8")
        staged.replace(target)
    finally:
        staged.unlink(missing_ok=True)


def save_project(meta: ProjectMeta) -> None:
    _write_json(_ensure(meta.id) / "project.json", meta.model_dump_json(indent=2))


def delete_project(pid: str) -> None:
    d = project_dir(pid).resolve()
    if d.parent != PROJECTS_DIR.resolve() or d.name != pid or load_project(pid).id != pid:
        raise ValueError("考试项目路径无效")
    with TemporaryDirectory(dir=PROJECTS_DIR, ignore_cleanup_errors=True) as folder:
        d.rename(Path(folder) / "removed")


class ResultsReadError(ValueError):
    pass


def load_results(pid: str) -> list[ResultItem]:
    f = project_dir(pid) / "results.json"
    if not f.exists():
        return []
    deleted = set(load_project(pid).deleted_question_ids)
    try:
        rows = json.loads(f.read_text(encoding="utf-8-sig"))
        if not isinstance(rows, list):
            raise ValueError("成绩文件格式无效")
        return [ResultItem(**x) for x in rows
                if x["question_id"] not in deleted]
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise ResultsReadError("无法读取已保存的成绩，请检查考试目录中的 results.json。") from exc


def save_results(pid: str, items: list[ResultItem]) -> None:
    _write_json(_ensure(pid) / "results.json",
                json.dumps([i.model_dump() for i in items], ensure_ascii=False, indent=1))


def upsert_results(pid: str, new_items: list[ResultItem]) -> None:
    cur = load_results(pid)
    idx = {(r.student_index, r.question_id): r for r in cur}
    for it in new_items:
        idx[(it.student_index, it.question_id)] = it
    save_results(pid, list(idx.values()))
