"""Isolated regressions for responsiveness and concurrent writes (4.1.3)."""
import asyncio
import io
import os
import shutil
import tempfile
import threading
import time
import zipfile
from contextlib import suppress
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch


async def run():
    from app import main, store, grading, config
    from app.schemas import ProjectMeta, Question, ResultItem, Region
    import httpx

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                  base_url="http://127.0.0.1") as c:
        p = ProjectMeta(id="perf_internal", name="自检", questions=[
            Question(id="q1", index=1, title="标题", rubric="规则", full_score=10, sub_count=2, regions=[Region()]),
            Question(id="q2", index=2, title="二", rubric="规则", full_score=10, sub_count=1, regions=[Region()]),
        ])
        store.save_project(p)
        base = "/api/projects/" + p.id

        # Two edits of separate result rows must both survive.
        r1 = ResultItem(id="r1", student_index=0, question_id="q1", score=7, needs_review=True, confidence=.1,
                        dimensions=[{"number": 1, "score": 3, "max": 5}, {"number": 2, "score": 4, "max": 5}])
        r2 = ResultItem(id="r2", student_index=1, question_id="q1", score=5, needs_review=True,
                        dimensions=[{"number": 1, "score": 2, "max": 5}, {"number": 2, "score": 3, "max": 5}])
        store.save_results(p.id, [r1, r2])
        original_save = store.save_results
        first_entered, release = asyncio.Event(), __import__("threading").Event()
        calls = [0]
        lock = __import__("threading").Lock()
        def staged(pid, items):
            with lock:
                calls[0] += 1
                n = calls[0]
            if n == 1:
                release.wait(2)
            return original_save(pid, items)
        with patch.object(main.store, "save_results", staged):
            task = asyncio.create_task(c.put(base + "/results/r1", json={"comment": "已核对，保留"}))
            await asyncio.sleep(.05)
            task2 = asyncio.create_task(c.put(base + "/results/r2", json={"score": 6}))
            await asyncio.sleep(.05)
            release.set()
            a, b = await asyncio.gather(task, task2)
        assert (a.status_code, b.status_code) == (200, 200), (a.text, b.text)
        items = {r.id: r for r in store.load_results(p.id)}
        assert items["r1"].comment == "已核对，保留" and items["r1"].needs_review, items["r1"]
        assert items["r1"].dimensions == r1.dimensions and items["r2"].score == 6, items

        # A comment-only API update leaves a review flag intact. Clicking the
        # UI's explicit review confirmation sends the score too and clears it.
        r = await c.put(base + "/results/r1", json={"comment": "只写评语"})
        assert r.status_code == 200 and r.json()["needs_review"] is True, r.text
        r = await c.put(base + "/results/r1", json={"score": 7.0, "comment": "已核对"})
        assert r.status_code == 200 and r.json()["needs_review"] is False, r.text
        # A real score change invalidates the old split for manual re-entry.
        r = await c.put(base + "/results/r1", json={"score": 7.5, "comment": "改正"})
        assert r.json()["dimensions"] == [] and r.json()["needs_review"] is True

        # Answer key update must not race with a project rename and silently lose the key.
        q = store.load_project(p.id).questions[0]
        q.question_type = "选择题（填涂型）"; q.sub_count = 2; q.bubble = {"option_count": 4, "answer_key": ""}
        proj = store.load_project(p.id); proj.questions[0] = q; store.save_project(proj)
        orig_project = store.save_project
        entered, gate = __import__("threading").Event(), __import__("threading").Event()
        def slow_project(meta):
            if not entered.is_set():
                entered.set(); gate.wait(2)
            return orig_project(meta)
        with patch.object(main.store, "save_project", slow_project):
            put = asyncio.create_task(c.put(base, json={"name": "新名称"}))
            await asyncio.sleep(.05)
            key = asyncio.create_task(c.post(base + "/questions/q1/answer-key/apply", json={"text": "A, B"}))
            await asyncio.sleep(.05)
            gate.set()
            rr = await asyncio.gather(put, key)
        assert all(res.status_code == 200 for res in rr), [res.text for res in rr]
        after = store.load_project(p.id)
        assert after.name == "新名称" and after.questions[0].bubble["answer_key"] == "A, B", (after.name, after.questions[0].bubble)

        # HTTP-heavy read/export must not freeze the asyncio heartbeat.
        big = ProjectMeta(id="perf_big", name="大项目", questions=[Question(id=f"q{i}", index=i+1, rubric="r", regions=[Region()]) for i in range(20)])
        store.save_project(big); (store.project_dir(big.id) / "paper.pdf").write_bytes(b"")
        big_results = [ResultItem(student_index=j, question_id=q.id, score=5, transcript="作答" * 200, dimensions=[{"number": 1, "score": 5, "max": 10}])
                       for j in range(300) for q in big.questions]
        store.save_results(big.id, big_results)
        ticks = [0]; worst = [0.0]; stop = asyncio.Event()
        async def beat():
            while not stop.is_set():
                t = time.perf_counter(); await asyncio.sleep(.002); worst[0] = max(worst[0], time.perf_counter() - t); ticks[0] += 1
        hb = asyncio.create_task(beat())
        try:
            for route in ("/api/projects/perf_big", "/api/projects/perf_big/summary", "/api/projects/perf_big/results"):
                res = await c.get(route)
                assert res.status_code == 200, (route, res.status_code, res.text[:200])
                if route.endswith("summary"):
                    assert "students" in res.json()
            # Settings reads must not block the loop either.
            await c.get("/api/settings")
        finally:
            stop.set(); await hb
        # Main loop should get many turn opportunities during multi-MB JSON work.
        assert ticks[0] >= 8, ticks[0]

        # A batch upsert and a manual review edit both read-modify-write the
        # whole results file from worker threads. Hold the first save while
        # issuing the edit; without a shared result lock the edit would load
        # old rows and delete the graded row (or block / race on replacement).
        race = ProjectMeta(id="perf_race", name="成绩写入串行", questions=[
            Question(id="rq1", index=1, full_score=10, sub_count=1)])
        store.save_project(race)
        old = ResultItem(id="r_old", student_index=0, question_id="rq1", score=4)
        new = ResultItem(id="r_new", student_index=1, question_id="rq1", score=5)
        store.save_results(race.id, [old])
        entered, release = __import__("threading").Event(), __import__("threading").Event()
        original_save = store.save_results
        def staged_save(pid, items):
            if pid == race.id and not entered.is_set():
                entered.set()
                release.wait(3)
            return original_save(pid, items)
        with patch.object(store, "save_results", staged_save):
            try:
                batch = asyncio.create_task(asyncio.to_thread(store.upsert_results, race.id, [new]))
                assert await asyncio.to_thread(entered.wait, 2), "batch save never started"
                edit = asyncio.create_task(c.put("/api/projects/" + race.id + "/results/r_old", json={"score": 8}))
                await asyncio.sleep(.15)
                assert not edit.done(), "manual edit bypassed the result write lock"
            finally:
                release.set()
            res = await edit
            await batch
        assert res.status_code == 200, res.text
        after = {r.id: r for r in store.load_results(race.id)}
        assert after["r_old"].score == 8 and after["r_new"].score == 5, after

        # Report aggregates must preserve errors, incomplete subquestion rows
        # and review counters while computing question stats in one pass.
        from app import report
        rp = ProjectMeta(id="perf_report", name="统计等价", questions=[
            Question(id="q1", index=1, full_score=10, sub_count=2),
            Question(id="q2", index=2, full_score=8, sub_count=1)])
        rows = [
            ResultItem(student_index=0, question_id="q1", question_index=1, score=6,
                       dimensions=[{"number": 1, "score": 3, "max": 5}, {"number": 2, "score": 3, "max": 5}]),
            ResultItem(student_index=0, question_id="q2", question_index=2, score=3),
            ResultItem(student_index=1, question_id="q1", question_index=1, score=7, needs_review=True),
            ResultItem(student_index=1, question_id="q2", question_index=2, score=0, error="模型失败"),
            ResultItem(student_index=2, question_id="q1", question_index=1, score=2,
                       dimensions=[{"number": 1, "score": 2, "max": 5}]),
            ResultItem(student_index=2, question_id="q2", question_index=2, score=4),
        ]
        stats = report.compute(rp, rows)
        assert stats["class"] == {"count": 3, "avg": 7.5, "max": 9.0, "min": 6.0, "std": 1.5,
                                  "full_total": 18.0, "review": 2, "errors": 1, "graded": 2}, stats["class"]
        q1, q2 = stats["questions"]
        assert (q1["id"], q1["count"], q1["avg"], q1["max"], q1["min"], q1["review"]) == ("q1", 3, 5.0, 7, 2, 2), q1
        assert (q2["id"], q2["count"], q2["avg"], q2["max"], q2["min"], q2["zero"], q2["review"]) == ("q2", 2, 3.5, 4, 3, 0, 0), q2
        by_index = {s["index"]: s for s in stats["students"]}
        assert by_index[0]["by_subquestion"] == {"q1": {1: 3.0, 2: 3.0}, "q2": {1: 3.0}}, by_index[0]
        assert [r["max"] for r in by_index[0]["subquestion_rows"]["q1"]] == [5.0, 5.0]
        assert by_index[0]["subquestion_rows"]["q2"][0]["max"] is None
        assert by_index[1]["subquestion_notes"]["q1"] == "未记录小题分"
        assert by_index[2]["subquestion_notes"]["q1"] == "小题编号缺失或明细不完整"

        # Cancelling a route must not release its project lock while the
        # worker thread is still inside the write.  Repeated cancellation must
        # also keep the gate closed until that worker is really finished.
        gate = ProjectMeta(id="perf_cancel", name="原项目", questions=[
            Question(id="cq1", index=1, title="一", rubric="规则", regions=[Region()]),
            Question(id="cq2", index=2, title="二", rubric="规则", regions=[Region()]),
        ])
        store.save_project(gate)
        entered, release = threading.Event(), threading.Event()
        real_project_save = store.save_project
        def held_project_save(meta):
            if meta.id == gate.id and len(meta.questions) == 1 and not entered.is_set():
                entered.set()
                if not release.wait(4):
                    raise TimeoutError("test worker gate timed out")
            real_project_save(meta)
        with patch.object(store, "save_project", held_project_save):
            deletion = asyncio.create_task(main.delete_question(gate.id, "cq1"))
            try:
                assert await asyncio.to_thread(entered.wait, 2), "worker never entered the save"
                deletion.cancel()
                await asyncio.sleep(.05)
                deletion.cancel()
                await asyncio.sleep(.05)
                assert not deletion.done(), "cancelled route released an in-flight write worker"
                rename = asyncio.create_task(main.update_project(gate.id, {"name": "新名称"}))
                await asyncio.sleep(.1)
                assert not rename.done(), "next writer entered before the old worker finished"
                assert store.load_project(gate.id).name == "原项目"
                release.set()
                with suppress(asyncio.CancelledError):
                    await deletion
                renamed = await asyncio.wait_for(rename, 2)
                assert renamed.name == "新名称" and store.load_project(gate.id).name == "新名称"
                assert [q.id for q in store.load_project(gate.id).questions] == ["cq2"]
            finally:
                release.set()
                if deletion.done() and not deletion.cancelled():
                    deletion.exception()

        # An edit cancelled from the queue must leave grading unable to start
        # until the edit worker finishes; no stale row may overwrite it later.
        edited = ProjectMeta(id="perf_cancel_edit", name="人工改分", paper_file=str(store.project_dir("perf_cancel_edit") / "paper.pdf"),
                             questions=[Question(id="eq1", index=1, title="题", rubric="规则", full_score=10, sub_count=1, regions=[Region()])])
        store.project_dir(edited.id).mkdir(parents=True, exist_ok=True)
        Path(edited.paper_file).write_bytes(b"")
        store.save_project(edited)
        store.save_results(edited.id, [ResultItem(id="edit_row", student_index=0, question_id="eq1", question_index=1,
                                                   score=0, error="模拟失败")])
        entered, release = threading.Event(), threading.Event()
        real_result_save = store.save_results
        def held_result_save(pid, items):
            if pid == edited.id and items and items[0].manual and not entered.is_set():
                entered.set()
                if not release.wait(4):
                    raise TimeoutError("test result gate timed out")
            real_result_save(pid, items)
        with patch.object(store, "save_results", held_result_save):
            edit = asyncio.create_task(c.put("/api/projects/perf_cancel_edit/results/edit_row", json={"score": 3}))
            try:
                assert await asyncio.to_thread(entered.wait, 2), "edit worker never entered the save"
                edit.cancel()
                await asyncio.sleep(.05)
                edit.cancel()
                await asyncio.sleep(.05)
                assert not edit.done()
                try:
                    await main.start_grade(edited.id, {"failed_only": True})
                except main.HTTPException as exc:
                    assert exc.status_code == 409, exc.detail
                else:
                    raise AssertionError("grading started while a manual edit worker was still committing")
                release.set()
                with suppress(asyncio.CancelledError):
                    await edit
                row = store.load_results(edited.id)[0]
                assert row.score == 3 and row.manual and not row.error, row
                try:
                    await main.start_grade(edited.id, {"failed_only": True})
                except main.HTTPException as exc:
                    assert exc.status_code == 400 and "没有可补批" in exc.detail, exc.detail
                else:
                    raise AssertionError("grading accepted a failed row that was already manually fixed")
                assert not grading.get_job(edited.id).running
            finally:
                release.set()
                if edit.done() and not edit.cancelled():
                    edit.exception()

        # Exports are snapshots, not a shared mutable file.  Pause the first
        # workbook after opening its output ZIP; a second export must finish,
        # stay valid, contain the new row, and not affect the first snapshot.
        stock = ProjectMeta(id="perf_export", name="导出快照", questions=[
            Question(id="xq1", index=1, title="题", rubric="规则", full_score=10)])
        store.save_project(stock)
        first_row = ResultItem(student_index=0, question_id="xq1", question_index=1, score=6)
        second_row = ResultItem(student_index=1, question_id="xq1", question_index=1, score=8)
        store.save_results(stock.id, [first_row])
        export_root = Path(tempfile.mkdtemp(prefix="grader-export-test-"))
        entered, release = threading.Event(), threading.Event()
        real_open_zip = zipfile.ZipFile.__init__
        def pause_first_zip(self, *args, **kwargs):
            real_open_zip(self, *args, **kwargs)
            if self.mode == "w" and not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("test export gate timed out")
        def controlled_export_dir(pid, prefix):
            folder = Path(tempfile.mkdtemp(prefix="grader-export-" + prefix + "-", dir=export_root))
            return folder, folder / ("成绩统计.xlsx" if prefix == "xlsx" else "批改留痕.pdf")
        from openpyxl import load_workbook
        with patch.object(main, "_new_export_dir", controlled_export_dir), \
             patch.object(zipfile.ZipFile, "__init__", pause_first_zip):
            first = asyncio.create_task(c.get("/api/projects/perf_export/export/xlsx"))
            try:
                assert await asyncio.to_thread(entered.wait, 2), "first export never entered workbook save"
                store.save_results(stock.id, [first_row, second_row])
                second = await c.get("/api/projects/perf_export/export/xlsx")
                assert second.status_code == 200, second.text[:200]
                z = zipfile.ZipFile(io.BytesIO(second.content))
                assert z.testzip() is None
                book = load_workbook(io.BytesIO(second.content), read_only=True)
                assert book["明细"].max_row == 3, book["明细"].max_row
                book.close()
                assert len(list(export_root.iterdir())) == 1, "second export reused or deleted first snapshot"
                assert not first.done()
                release.set()
                response = await asyncio.wait_for(first, 3)
                assert response.status_code == 200, response.text[:200]
                z = zipfile.ZipFile(io.BytesIO(response.content))
                assert z.testzip() is None
                book = load_workbook(io.BytesIO(response.content), read_only=True)
                assert book["明细"].max_row == 2, book["明细"].max_row
                book.close()
                assert list(export_root.iterdir()) == [], "export snapshots were not removed after sending"
                fixed = store.project_dir(stock.id) / "成绩统计.xlsx"
                assert not fixed.exists(), "export still writes into the shared project path"
            finally:
                release.set()
                if first.done() and not first.cancelled():
                    first.exception()
                shutil.rmtree(export_root, ignore_errors=True)

        # A client cancellation while the workbook worker is still writing must
        # not delete its private directory early.  Clean it only once the
        # worker returns, including when cancellation is repeated.
        export_root.mkdir(exist_ok=True)
        entered, release = threading.Event(), threading.Event()
        def cancelled_export(project, out):
            entered.set()
            if not release.wait(4):
                raise TimeoutError("test export gate timed out")
            out.write_bytes(b"private")
        with patch.object(main, "_new_export_dir", controlled_export_dir), \
             patch.object(main.report, "export_xlsx", cancelled_export):
            try:
                request = asyncio.create_task(main.export_xlsx(stock.id))
                assert await asyncio.to_thread(entered.wait, 2), "export worker never started"
                request.cancel()
                await asyncio.sleep(.05)
                request.cancel()
                await asyncio.sleep(.05)
                assert not request.done(), "cancelled export deleted/returned while its worker was writing"
                private_files = list(export_root.glob("**/*.xlsx"))
                assert not private_files, "cancelled route already returned before worker completed"
                release.set()
                with suppress(asyncio.CancelledError):
                    await request
                assert list(export_root.iterdir()) == [], "cancelled export left a scratch directory"
            finally:
                release.set()
                if request.done() and not request.cancelled():
                    request.exception()
                shutil.rmtree(export_root, ignore_errors=True)

        print("PASS: cancelled writes hold the gate; edits block grading; exports are private snapshots", flush=True)
        print("PASS: batch/manual result writes serialize; report aggregates remain exact", flush=True)
        print("PASS: concurrent result edits, remark-only review state, key/project race, loop heartbeat",
              f"ticks={ticks[0]} worst={worst[0]*1000:.1f}ms", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.environ.update(GRADER_DATA_DIR=folder, GRADER_PORT="0", GRADER_MOCK="1")
        asyncio.run(run())
