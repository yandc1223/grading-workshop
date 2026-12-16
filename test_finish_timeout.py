"""Isolated regressions for 4.1.4: post-submit timeout and explicit end-of-run confirmation."""
import asyncio
import os
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch


async def run():
    from PIL import Image
    from app import config, rpa, rpa_batch, rpa_reports, store
    from app.rpa_batch import FinishDecision, Job, Layout, Sheet, SubmittedSheets, Trial

    live: list[Image.Image] = []
    scheduled: list[tuple[float, object]] = []

    class FakeWindow:
        hwnd = 1
        owner = (1, 1)
        bounds = (0, 0, 100, 100)
        screen = (100, 100)
        title = "fake"
        def ensure_available(self): pass
        def ensure_box(self, _): pass
        def ensure_point(self, *_, **__): pass
        def ensure_foreground(self): pass
        def coords(self, point): return 10, 10

    async def fake_read(trial, job, *, writing=False):
        rpa_batch._check_stop()
        return live[0], 0

    def sheet(image):
        return Sheet(image, None)

    def paper(ink: int, label: int) -> Image.Image:
        # Dense distinct shapes so the ink-overlap duplicate detector sees real differences.
        image = Image.new("RGB", (100, 100), "white")
        if label == 0:
            for y in range(ink, ink + 30, 2):
                for x in range(4, 28, 2):
                    image.putpixel((x, y), (10, 10, 10))
        else:
            for y in range(4, 40, 2):
                for x in range(label * 28, min(label * 28 + 24, 98), 2):
                    image.putpixel((x, y), (10, 10, 10))
        return image

    async def nudge(seconds, value):
        await asyncio.sleep(seconds)
        live[0] = sheet(value)

    class LocalRequest:
        client = type("Client", (), {"host": "127.0.0.1"})()

    req = LocalRequest()
    def put_job(j):
        rpa_batch._job = j
    layout = Layout(capture_id="capture", answer=rpa.Box(x=0, y=0, w=.45, h=.4),
                    score=rpa.Point(x=.8, y=.8), key="auto")
    job = Job(running=True, report_id=None, message="正在确认换卷")
    put_job(job)
    a, b, c = paper(30, 0), paper(30, 1), paper(30, 2)
    project = store.ProjectMeta(id="fake", name="网阅")
    store.save_project(project)
    trial = Trial("test", layout, FakeWindow(), project, project.questions[0] if project.questions else None,
                  None, float("inf"), False)

    # A new stable sheet within the timeout wins.
    seen = SubmittedSheets(); seen.add(sheet(a))
    live.append(sheet(c))
    with patch.object(rpa_batch, "_read_current", fake_read), \
         patch.object(rpa_batch, "_check_stop", lambda: None), \
         patch.object(rpa_batch, "NEXT_TIMEOUT", .3):
        found = await asyncio.wait_for(rpa_batch._next_sheet(trial, job, sheet(a), seen), 5)
    assert found is not None and found.matches(sheet(c))
    assert job.end_prompt is None
    print("PASS: stable new sheet returns normally; duplicate never becomes a submission", flush=True)

    # The same screen beyond the deadline: present a prompt and do not guess.
    live[0] = sheet(a)
    job = Job(running=True, message="正在确认换卷")
    put_job(job)
    with patch.object(rpa_batch, "_read_current", fake_read), \
         patch.object(rpa_batch, "_check_stop", lambda: None), \
         patch.object(rpa_batch, "NEXT_TIMEOUT", .3):
        finder = asyncio.create_task(rpa_batch._next_sheet(trial, job, sheet(a), seen))
        await asyncio.sleep(.7)
        assert job.end_prompt, ("no prompt appeared at the timeout", job.message)
        assert finder and not finder.done() and job.pending is False
        prompt = job.end_prompt
        await asyncio.sleep(.6)
        assert job.end_prompt is not None and job.end_prompt.token == prompt.token, "prompt must stay until answered"
        # A wrong token and a correct token while no prompt is active are rejected.
        try:
            await rpa_batch.finish(req, FinishDecision(token="old", end=True))
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 409
        else:
            raise AssertionError("stale token accepted")
        job.end_prompt = None
        try:
            await rpa_batch.finish(req, FinishDecision(token=prompt.token, end=True))
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 409
        else:
            raise AssertionError("answer without a live prompt accepted")
        job.end_prompt = prompt

        # Choosing 'continue waiting' closes the prompt and starts another 10-second window.
        response = await rpa_batch.finish(req, FinishDecision(token=prompt.token, end=False))
        assert response.end_prompt is None
        await asyncio.sleep(.7)
        assert job.end_prompt and job.end_prompt.token != prompt.token, "continue must lead to another prompt after 10 s"
        second = job.end_prompt
        # Choosing 'end' is checked again: if a different sheet arrives, it is graded, not ignored.
        asyncio.create_task(nudge(.05, c))
        await rpa_batch.finish(req, FinishDecision(token=second.token, end=True))
        result = await asyncio.wait_for(finder, 5)
    assert result is not None and result.matches(sheet(c)), "new sheet was skipped after end was clicked"
    assert job.end_prompt is None
    print("PASS: 10 s prompt, repeat prompt, stale token rejected, new sheet beats end click", flush=True)

    # An answered end with the same screen must be re-verified before returning None.
    live[0] = sheet(a)
    job = Job(running=True, message="正在确认换卷")
    put_job(job)
    with patch.object(rpa_batch, "_read_current", fake_read), \
         patch.object(rpa_batch, "_check_stop", lambda: None), \
         patch.object(rpa_batch, "NEXT_TIMEOUT", .3):
        finder = asyncio.create_task(rpa_batch._next_sheet(trial, job, sheet(a), seen))
        await asyncio.sleep(.7)
        assert job.end_prompt
        r = await rpa_batch.finish(req, FinishDecision(token=job.end_prompt.token, end=True))
        assert r.end_prompt is None, "button should not stay clickable while verifying"
        assert not finder.done(), "returned before the end-of-run recheck"
        result = await asyncio.wait_for(finder, 5)
    assert result is None
    print("PASS: end choice is re-verified before completion", flush=True)

    # Stopping while a prompt is open must clear the prompt, with no residual future.
    live[0] = sheet(a)
    job = Job(running=True, message="正在确认换卷")
    put_job(job)
    with patch.object(rpa_batch, "_read_current", fake_read), \
         patch.object(rpa_batch, "_check_stop", lambda: None), \
         patch.object(rpa_batch, "NEXT_TIMEOUT", .3):
        finder = asyncio.create_task(rpa_batch._next_sheet(trial, job, sheet(a), seen))
        await asyncio.sleep(.7)
        assert job.end_prompt
        finder.cancel()
        with __import__("contextlib").suppress(asyncio.CancelledError):
            await finder
    assert job.end_prompt is None and rpa_batch._finish_choice is None
    print("PASS: cancel clears prompt and pending answer", flush=True)

    # DB upgrade from the prior schema, manual confirmation counted only once and separated from pending.
    with sqlite3.connect(rpa_reports.REPORTS_DB) as db:
        db.execute("DROP TABLE IF EXISTS scores")
        db.execute("CREATE TABLE scores (run_id INTEGER NOT NULL, number INTEGER NOT NULL, score REAL NOT NULL, "
                   "confidence REAL NOT NULL, blank INTEGER NOT NULL, reviewed INTEGER NOT NULL, "
                   "confirmed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (run_id, number))")
        db.execute("CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, started REAL NOT NULL, grade TEXT NOT NULL, "
                   "subject TEXT NOT NULL, question_type TEXT NOT NULL, full REAL NOT NULL, batch_limit TEXT, "
                   "state TEXT NOT NULL DEFAULT 'running')")
        db.execute("DELETE FROM runs")
        rid = db.execute("INSERT INTO runs (started, grade, subject, question_type, full, batch_limit) "
                         "VALUES (1,'高一','地理','解答题',20,'2')").lastrowid
        for n, v in ((1, 20), (2, 8), (3, 0)):
            db.execute("INSERT INTO scores VALUES (?, ?, ?, .9, 0, 0, 0)", (rid, n, v))
    rpa_reports.confirm_submission(rid, 1)
    rpa_reports.confirm_submission(rid, 2, manual=True)
    rpa_reports.finish(rid, "completed")
    detail = rpa_reports.detail(rid, 1)
    assert detail["stats"] == {"total": 3, "unconfirmed": 1, "confirmed": 2, "manual_end": 1,
                              "average": 14.0, "highest": 20.0, "lowest": 8.0}, detail["stats"]
    assert [x["manual_end"] for x in detail["scores"]] == [0, 1, 0]
    print("PASS: old report DB migrates; automatic and manual confirmations remain distinct", flush=True)

    # Full run wiring: one real graded/submitted sheet, timeout prompt, explicit end.
    # The platform stubs record the single submit; no second sheet is ever sent.
    from app.schemas import Question, ProjectMeta
    project = ProjectMeta(id="finish_run", name="网阅", questions=[
        Question(id="q1", index=1, title="题", prompt="题干", reference="答案", rubric="规则",
                 full_score=20, sub_count=1)])
    store.save_project(project)
    q = project.questions[0]
    run_layout = Layout(project_id=project.id, question_id=q.id, capture_id="capture",
                        answer=rpa.Box(x=0, y=0, w=.45, h=.4), score=rpa.Point(x=.8, y=.8), key="auto")
    submitted_scores = []

    def fake_fill(window, fields, submit_pos, submit_key, on_submit, verify_sheet):
        verify_sheet()
        on_submit()
        for _, score in fields:
            submitted_scores.append(score)

    async def fake_score(*args, **kwargs):
        return {"score": 8, "transcript": "示例作答", "comment": "符合评分要点", "blank": False,
                "confidence": .96, "elapsed": .01}

    def _make_reader(inner):
        def make(local_job):
            async def observed(*args, **kwargs):
                rpa_batch._check_stop()
                return live[0], 0
            return observed
        return make

    def finish_trial():
        return Trial("test", run_layout, FakeWindow(), project, q, None, float("inf"), False)

    async def run_and_finish(end_now):
        from contextlib import suppress
        rpa_batch._stop.clear()
        rid = rpa_reports.begin(project, q, None)
        job = Job(running=True, limit=None, capture_id="capture", report_id=rid, message="开始")
        put_job(job)
        live[0] = sheet(c)
        submitted_scores.clear()
        task = asyncio.create_task(rpa_batch._run(finish_trial(), job, True, 0))
        rpa_batch._task = task
        with patch.object(rpa_batch, "_read_current", _make_reader(None)(job)), \
             patch.object(rpa_batch, "_current", lambda trial, writing=False: live[0]), \
             patch.object(rpa_batch, "_score", fake_score), \
             patch.object(rpa_batch.rpa, "fill_scores", fake_fill), \
             patch.object(rpa_batch.SubmittedSheets, "__contains__", lambda self, other: False), \
             patch.object(rpa_batch.rpa, "stop_pressed", lambda: False), \
             patch.object(rpa_batch, "NEXT_TIMEOUT", .4):
            for _ in range(100):
                await asyncio.sleep(.05)
                if job.end_prompt:
                    break
            assert job.end_prompt and job.running, (job.message, job.submitted, job.confirmed)
            assert job.submitted == 1 and job.confirmed == 0 and job.pending is True
            assert submitted_scores == [8], submitted_scores
            if end_now is True:
                await rpa_batch.finish(req, FinishDecision(token=job.end_prompt.token, end=True))
            else:
                rpa_batch._stop.set()
                job.message = "正在停止"
            try:
                await asyncio.wait_for(task, 5)
            except asyncio.TimeoutError:
                print("DEBUG TIMEOUT", job.model_dump(), "stop", rpa_batch._stop.is_set(),
                      "prompt future", rpa_batch._finish_choice, flush=True)
                raise
        return rid, job

    rid, job = await run_and_finish(True)
    assert submitted_scores == [8], "manual end must not submit the last sheet twice"
    assert job.running is False and job.pending is False and job.manual_end is True, job
    assert (job.submitted, job.confirmed) == (1, 1), (job.submitted, job.confirmed)
    assert "人工确认收尾" in job.message, job.message
    assert rpa_batch._finish_choice is None and rpa_batch._stop.is_set() is False
    detail = rpa_reports.detail(rid, 1)
    assert detail["run"]["state"] == "completed", detail["run"]
    assert detail["stats"] == {"total": 1, "unconfirmed": 0, "confirmed": 1, "manual_end": 1,
                              "average": 8.0, "highest": 8.0, "lowest": 8.0}, detail["stats"]
    assert detail["scores"][0]["manual_end"] == 1 and detail["scores"][0]["confirmed"] == 1
    print("PASS: one submitted sheet + timed-out prompt + explicit end => completed, counted once", flush=True)

    # F8 / stop while the prompt is open stays an uncertain stop, not an automatic confirmation.
    rid, job = await run_and_finish(None)
    assert submitted_scores == [8]
    assert job.running is False and job.pending is True and job.manual_end is False
    assert "请核对最后一份" in job.message, job.message
    assert job.end_prompt is None and rpa_batch._finish_choice is None
    detail = rpa_reports.detail(rid, 1)
    assert detail["run"]["state"] == "stopped" and detail["stats"]["unconfirmed"] == 1, detail
    assert detail["stats"]["confirmed"] == 0 and detail["stats"]["average"] is None
    print("PASS: stop during the prompt keeps the last submission pending and unconfirmed", flush=True)

if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        os.environ.update(GRADER_DATA_DIR=data, GRADER_PORT="0", GRADER_MOCK="1")
        asyncio.run(run())
