"""Persist recognition results, scores and confirmations for online batches."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence
from contextlib import closing, contextmanager

from .config import DATA_DIR
from .schemas import ProjectMeta, Question, SubScore

REPORTS_DB = DATA_DIR / "online_reports.sqlite3"
PAGE_SIZE = 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started REAL NOT NULL,
    grade TEXT NOT NULL,
    subject TEXT NOT NULL,
    question_type TEXT NOT NULL,
    full REAL NOT NULL,
    batch_limit TEXT,
    state TEXT NOT NULL DEFAULT 'running'
);
CREATE TABLE IF NOT EXISTS scores (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    number INTEGER NOT NULL,
    score REAL NOT NULL,
    confidence REAL NOT NULL,
    blank INTEGER NOT NULL,
    reviewed INTEGER NOT NULL,
    confirmed INTEGER NOT NULL DEFAULT 0,
    manual_end INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, number)
);
CREATE TABLE IF NOT EXISTS sub_scores (
    run_id INTEGER NOT NULL,
    number INTEGER NOT NULL,
    position INTEGER NOT NULL,
    score REAL NOT NULL,
    full REAL,
    PRIMARY KEY (run_id, number, position),
    FOREIGN KEY (run_id, number) REFERENCES scores(run_id, number) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS run_subquestions (
    run_id INTEGER PRIMARY KEY REFERENCES runs(id),
    sub_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recognition_results (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    number INTEGER NOT NULL CHECK (number > 0),
    result_json TEXT NOT NULL,
    PRIMARY KEY (run_id, number)
);
"""


@contextmanager
def connect():
    with closing(sqlite3.connect(REPORTS_DB, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA)
        # 旧库没有这一列。区分自动检测到换卷和操作者明确确认收尾。
        columns = {row["name"] for row in db.execute("PRAGMA table_info(scores)")}
        if "manual_end" not in columns:
            try:
                db.execute("ALTER TABLE scores ADD COLUMN manual_end INTEGER NOT NULL DEFAULT 0")
            except sqlite3.OperationalError:
                # 另一个读取连接可能同时补列；确认已存在后才忽略该错误。
                columns = {row["name"] for row in db.execute("PRAGMA table_info(scores)")}
                if "manual_end" not in columns:
                    raise
        with db:
            yield db


def begin(project: ProjectMeta, question: Question, limit: int | None) -> int:
    with connect() as db:
        cursor = db.execute(
            """INSERT INTO runs (started, grade, subject, question_type, full, batch_limit)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (time.time(), project.grade, project.subject, question.question_type or project.question_type,
             question.full_score, str(limit) if limit is not None else None),
        )
        run_id = cursor.lastrowid
        if question.sub_count > 1:
            db.execute("INSERT INTO run_subquestions (run_id, sub_count) VALUES (?, ?)",
                       (run_id, question.sub_count))
        return run_id


def record_submission(run_id: int, number: int, score: float, confidence: float,
                      blank: bool, reviewed: bool, parts: Sequence[SubScore] = ()) -> None:
    with connect() as db:
        db.execute(
            """INSERT INTO scores (run_id, number, score, confidence, blank, reviewed)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (run_id, number, score, confidence, blank, reviewed),
        )
        if parts:
            db.executemany(
                "INSERT INTO sub_scores (run_id, number, position, score, full) VALUES (?, ?, ?, ?, ?)",
                ((run_id, number, *part) for part in parts),
            )


def discard_unsubmitted(run_id: int, number: int) -> None:
    with connect() as db:
        db.execute("DELETE FROM scores WHERE run_id = ? AND number = ? AND NOT confirmed", (run_id, number))


def confirm_submission(run_id: int, number: int, *, manual: bool = False) -> None:
    with connect() as db:
        db.execute("UPDATE scores SET confirmed = 1, manual_end = ? WHERE run_id = ? AND number = ?",
                   (int(manual), run_id, number))


def finish(run_id: int, state: str) -> None:
    with connect() as db:
        db.execute("UPDATE runs SET state = ? WHERE id = ?", (state, run_id))


def save_recognition(run_id: int, number: int, result_json: str) -> None:
    with connect() as db:
        db.execute(
            """INSERT INTO recognition_results (run_id, number, result_json) VALUES (?, ?, ?)
               ON CONFLICT (run_id, number) DO UPDATE SET result_json = excluded.result_json""",
            (run_id, number, result_json),
        )


def read_recognition(run_id: int, number: int) -> str | None:
    with connect() as db:
        row = db.execute(
            "SELECT result_json FROM recognition_results WHERE run_id = ? AND number = ?", (run_id, number),
        ).fetchone()
        return row["result_json"] if row is not None else None


def list_runs() -> list[dict]:
    with connect() as db:
        return [dict(row) for row in db.execute("SELECT * FROM runs ORDER BY id DESC")]


def _subquestion_summary(db: sqlite3.Connection, run_id: int) -> list[dict]:
    return [dict(row) for row in db.execute(
        """SELECT p.position, COUNT(*) AS samples, AVG(p.score) AS average,
                  COUNT(CASE WHEN p.score = 0 THEN 1 END) AS zero,
                  CASE WHEN MIN(p.full) = MAX(p.full) AND MAX(p.score) <= MAX(p.full)
                       THEN MAX(p.full) END AS full
             FROM sub_scores p JOIN scores s USING (run_id, number)
            WHERE p.run_id = ? AND s.number > 0 AND s.confirmed
            GROUP BY p.position ORDER BY p.position""",
        (run_id,),
    )]


def detail(run_id: int, page: int) -> dict | None:
    with connect() as db:
        db.execute("BEGIN")
        row = db.execute(
            """SELECT runs.*, run_subquestions.sub_count FROM runs
                 LEFT JOIN run_subquestions ON run_subquestions.run_id = runs.id
                WHERE runs.id = ?""",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        stats = dict(db.execute(
            """SELECT COUNT(*) AS total,
                      COUNT(CASE WHEN NOT confirmed THEN 1 END) AS unconfirmed,
                      COUNT(CASE WHEN confirmed AND number > 0 THEN 1 END) AS confirmed,
                      COUNT(CASE WHEN confirmed AND manual_end AND number > 0 THEN 1 END) AS manual_end,
                      AVG(CASE WHEN confirmed AND number > 0 THEN score END) AS average,
                      MAX(CASE WHEN confirmed AND number > 0 THEN score END) AS highest,
                      MIN(CASE WHEN confirmed AND number > 0 THEN score END) AS lowest
                 FROM scores WHERE run_id = ?""",
            (run_id,),
        ).fetchone())
        pages = max(1, (stats["total"] + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(page, pages)
        scores = [dict(score) for score in db.execute(
            "SELECT * FROM scores WHERE run_id = ? ORDER BY number LIMIT ? OFFSET ?",
            (run_id, PAGE_SIZE, (page - 1) * PAGE_SIZE),
        )]
        if scores:
            by_number = {score["number"]: score for score in scores}
            for score in scores:
                score["parts"] = []
            for part in db.execute(
                """SELECT number, position, score, full FROM sub_scores
                    WHERE run_id = ? AND number BETWEEN ? AND ? ORDER BY number, position""",
                (run_id, scores[0]["number"], scores[-1]["number"]),
            ):
                by_number[part["number"]]["parts"].append(
                    {"position": part["position"], "score": part["score"], "full": part["full"]}
                )
        last_recognized = db.execute(
            "SELECT COALESCE(MAX(number), 0) FROM recognition_results WHERE run_id = ?", (run_id,),
        ).fetchone()[0]
        return {"run": dict(row), "stats": stats, "scores": scores, "last_recognized": last_recognized,
                "subquestions": _subquestion_summary(db, run_id), "page": page, "pages": pages}
