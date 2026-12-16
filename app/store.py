"""轻量 JSON 项目存储。一个项目一个目录：project.json / paper.pdf / results.json / pages/"""
from __future__ import annotations

import json
import os
import threading
import time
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
        # A report request may briefly hold the old file open on Windows.
        # Retry only the atomic replace; the original file stays intact.
        for attempt in range(5):
            try:
                staged.replace(target)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(.02 * (attempt + 1))
    finally:
        staged.unlink(missing_ok=True)


_RESULTS_MUTEX_GUARD = threading.Lock()
_RESULTS_MUTEX: dict[str, threading.RLock] = {}


def results_mutex(pid: str) -> threading.RLock:
    """Serialize whole-file read-modify-write for one project's results.

    API edits run in worker threads while a running batch merges its latest
    rows via ``upsert_results``.  They must not save stale copies over each
    other.  This is a plain re-entrant lock; async callers only hold it while
    executing inside a worker thread.
    """
    with _RESULTS_MUTEX_GUARD:
        lock = _RESULTS_MUTEX.get(pid)
        if lock is None:
            lock = threading.RLock()
            _RESULTS_MUTEX[pid] = lock
        return lock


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
    with results_mutex(pid):
        _write_json(_ensure(pid) / "results.json",
                    json.dumps([i.model_dump() for i in items], ensure_ascii=False, indent=1))


def load_identities(pid: str) -> dict[int, dict]:
    """读取该项目里人工确认过的学生身份（独立存储，与成绩解耦）。

    == 2026-12-10 新增（验收者 vf-250 建议）==
    #
    # 它指出：把确认身份塞进 results.json 的 ResultItem 里，
    # 会和批阅的写入时序竞争 —— 批阅进行中确认、或首次批阅尚无落盘时，
    # 都会出现「确认丢失」或「部分学生被改、部分没改」。
    # 建议「身份应按学生独立持久化」。
    #
    # 这里用单独的 identities.json，键是 student_index：
    #   {"0": {"student": "张三", "exam_number": "270812"}}
    #
    # 批阅流程和确认接口都读写这个文件，与成绩完全解耦，
    # 不存在谁覆盖谁的问题。
    """
    f = project_dir(pid) / "identities.json"
    if not f.exists():
        return {}
    try:
        raw = json.loads(f.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[int, dict] = {}
    for key, val in raw.items():
        try:
            idx = int(key)
        except (TypeError, ValueError):
            continue
        if not isinstance(val, dict):
            continue
        name = str(val.get("student") or "").strip()
        if not name:
            continue
        out[idx] = {"student": name,
                    "exam_number": str(val.get("exam_number") or "").strip()}
    return out


def save_identities(pid: str, mapping: dict[int, dict]) -> None:
    """写入人工确认身份。只保存有姓名的条目。"""
    payload = {
        str(k): {"student": v.get("student") or "",
                 "exam_number": v.get("exam_number") or ""}
        for k, v in mapping.items()
        if (v.get("student") or "").strip()
    }
    _write_json(_ensure(pid) / "identities.json",
                json.dumps(payload, ensure_ascii=False, indent=1))


# == 2026-12-10 重写：统一的版本 + 提交协调机制（验收者 vf-255 / vf-256 / vf-257）==
#
# 背景与教训：
#   验收者实测「配对等待页指纹期间，人工确认 004444 成功；配对失败后回滚成 003333」，
#   以及更严重的一条 —— 给配对加锁后，确认请求被排队 1.766s，
#   配对成功把身份迁到 index1，出队的确认却写到了**新 index0（另一份卷）**。
#
# 结论（验收者原话）：
#   · 「只用独立锁不能建立跨入口互斥」—— 我原来写了两套互不相干的锁，等于没锁
#   · 「确认必须绑定客户端看见的纸卷/组修订版本，不能只在服务端拿最新版本」
#   · 「版本不符 409 而非重放患者/考生索引语义」—— student_index 是组序号，
#     页序一变它指向的卷就换了，绝不能拿旧 index 重放
#
# 所以这里不再是「一把锁」，而是：
#   project_revision(pid) -> 内容指纹，覆盖 project/results/identities/paper 四份
#   commit_with(pid, expected, ...) -> 版本不符就拒绝，让调用方返回 409
#
# 锁只用于把「校验版本 → 落盘」这段缩短到最小，正确性由版本校验保证。


def project_revision(pid: str) -> dict:
    """取项目相关文件的当前版本指纹。

    覆盖四份：
      · project.json   （页序、题框、阻断状态等）
      · results.json   （成绩）
      · identities.json（人工确认身份）
      · paper.pdf      （答题卡内容本身）

    调用方在**开始操作前**记下它，提交时再取一次比对；
    不一致说明中途有人改过，本次提交必须放弃（返回 409 让用户重读）。
    """
    import hashlib

    d = project_dir(pid)
    out: dict[str, str] = {}
    for key, name in (("project", "project.json"),
                      ("results", "results.json"),
                      ("identities", "identities.json"),
                      ("paper", "paper.pdf")):
        f = d / name
        try:
            h = hashlib.sha256()
            with open(f, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            out[key] = h.hexdigest()[:16]
        except Exception:
            out[key] = ""      # 不存在或读不到
    return out


def revisions_equal(a: dict, b: dict) -> bool:
    """比较两份版本指纹。只比较调用方关心的键。"""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    keys = set(a) | set(b)
    return all(a.get(k) == b.get(k) for k in keys)


# 跨入口互斥锁：所有「校验版本 + 落盘」的短临界区共用这一把（按项目）。
# 注意这只是**缩短竞态窗口**，正确性靠 project_revision 校验。
_COMMIT_LOCKS: dict[str, threading.RLock] = {}
_COMMIT_LOCKS_GUARD = threading.Lock()


def commit_lock(pid: str) -> threading.RLock:
    """取某个项目的提交锁（可重入）。只应包住「校验 → 落盘」的短临界区。"""
    with _COMMIT_LOCKS_GUARD:
        lock = _COMMIT_LOCKS.get(pid)
        if lock is None:
            lock = threading.RLock()
            _COMMIT_LOCKS[pid] = lock
        return lock


def write_bytes_atomic(target: Path, payload: bytes, attempts: int = 5) -> None:
    """把 bytes 原子地写到 target：同目录临时文件 + replace。

    == 2026-12-10 新增（验收者 vf-257）==
    #
    # 它实测出一个数据损坏路径：恢复 project.json 时我用了
    # `Path.write_bytes(payload)` —— 它的语义是**先截断再写**，
    # 一旦 write 失败（比如被字节锁禁写），文件就变成 0 字节，
    # 后续连 load 都做不到，原本可恢复的数据彻底毁掉。
    #
    # `_write_json` 一直是「临时文件 + replace」，是正确的；但我手写的
    # 恢复逻辑绕过了它，直接 write_bytes。
    #
    # 现在统一走这个助手：
    #   · 写到同目录临时文件（同盘才能原子 rename）
    #   · fsync 后再 replace
    #   · 失败时删临时文件，原文件保持原样（绝不会被截断）
    #   · 对 Windows 上偶发的共享冲突做短暂重试
    """
    target = Path(target)
    last: Exception | None = None
    for attempt in range(max(1, attempts)):
        staged: Path | None = None
        try:
            with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
                staged = Path(tmp.name)
                tmp.write(payload)
                tmp.flush()
                try:
                    os.fsync(tmp.fileno())
                except Exception:
                    pass
            staged.replace(target)
            return
        except Exception as exc:
            last = exc
            if staged is not None:
                try:
                    staged.unlink(missing_ok=True)
                except Exception:
                    pass
            if attempt < attempts - 1:
                import time
                time.sleep(0.08 * (attempt + 1))
    raise last if last else OSError("写入失败")


def upsert_results(pid: str, new_items: list[ResultItem]) -> None:
    """按 (student_index, question_id) 合并写入结果。

    == 2026-12-10：合并时保护人工确认的身份 ==
    #
    # 验收者 vf-249 稳定复现：批阅进行中调用身份确认 API，落盘 identity_confirmed=True，
    # 但批阅结束后被覆盖回模型名 + False（新旧包都有）。
    #
    # 根因：批阅任务在开始时就把 confirmed 快照读进内存，之后每小时写盘时
    # 用内存里的 ResultItem **整条替换**新记录 —— 包括身份字段。
    # 用户在批阅过程中确认的身份，就被这份过期的内存快照盖掉了。
    #
    # 现在合并时做一层保护：磁盘上已有的 identity_confirmed=True 记录，
    # 其 student / exam_number / identity_confirmed / identity_review 不被覆盖。
    # 这样「批阅中确认」和「批阅后确认」都能保留。
    """
    with results_mutex(pid):
        _upsert_results_locked(pid, new_items)


def _upsert_results_locked(pid: str, new_items: list[ResultItem]) -> None:
    cur = load_results(pid)
    idx = {(r.student_index, r.question_id): r for r in cur}

    # == 2026-12-10 修正（验收者 vf-250）：按 student_index 保护，不是按行 ==
    #
    # 上一版只对「同一 (student_index, question_id) 已有行」保护身份字段。
    # 但批阅进行中确认身份时，往往只有先跑完的那几题落了盘 ——
    # 例如 Q1 已存在、Q2/Q3 还没写。确认后：
    #   · Q1 那行被保护 ✅
    #   · Q2/Q3 随后以**模型身份**插入 ❌
    # 同一学生三条记录身份不一致，summary 会显示冲突。
    #
    # 现在改为：先把磁盘上所有「已人工确认」的学生身份收集成一份学生级快照，
    # 本次写入的任何一条记录，只要属于该学生，都用快照覆盖身份字段。
    confirmed_by_student: dict[int, dict] = {}
    # == 2026-12-10 修正（验收者 vf-251）：必须同时读独立身份文件 ==
    #
    # 上一版只从 cur（磁盘上的 results.json）里找「已确认」的记录。
    # 但首次批阅在途时，results 里还没有任何行 —— 用户在批阅过程中确认身份，
    # 写进的是 identities.json，这里读不到，保护就失效，
    # 随后写入的成绩仍是模型身份。
    #
    # 现在先读 identities.json（权威来源），再用 results 里的历史确认补漏。
    try:
        for idx_, info in load_identities(pid).items():
            if info.get("student"):
                confirmed_by_student[idx_] = {
                    "student": info["student"],
                    "exam_number": info.get("exam_number") or "",
                }
    except Exception:
        pass
    for r in cur:
        if getattr(r, "identity_confirmed", False) and r.student:
            confirmed_by_student.setdefault(r.student_index, {
                "student": r.student,
                "exam_number": r.exam_number,
            })

    for it in new_items:
        key = (it.student_index, it.question_id)
        snap = confirmed_by_student.get(it.student_index)
        if snap:
            it.student = snap["student"]
            # == 2026-12-10 修正（验收者 vf-251）：考号只在确认值非空时覆盖 ==
            #
            # 原来无条件写成 snap["exam_number"]。用户只改姓名、没填考号时，
            # 那个值是空串，会把模型识别到的正确考号一并抹掉，
            # 于是 identities.json（空）与 results.json（有）出现分歧。
            # 现在保留模型读到的考号，只在人工确实填了考号时才覆盖。
            if snap.get("exam_number"):
                it.exam_number = snap["exam_number"]
            it.identity_confirmed = True
            it.identity_review = False
        idx[key] = it
    save_results(pid, list(idx.values()))
