"""Offline HTTP regressions; run standalone with python test_accept_backend.py."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx


class BackendAcceptance(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="grader-backend-")
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, GRADER_DATA_DIR=tmp.name, GRADER_MOCK="1",
                         GRADER_PORT="0", QT_SCALE_FACTOR="1")
        env.start()
        self.addCleanup(env.stop)
        from app import config, grading, main, store
        from app.schemas import ProjectMeta, Question, Region, ResultItem
        root = Path(tmp.name)
        for module, key, value in ((store, 'PROJECTS_DIR', root / 'projects'),
                                   (config, 'SETTINGS_FILE', root / 'settings.json')):
            override = patch.object(module, key, value)
            override.start()
            self.addCleanup(override.stop)
        self.store, self.main, self.grading = store, main, grading
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test')
        self.addAsyncCleanup(self.http.aclose)
        self.single = Question(index=1, regions=[Region()], rubric='答对给分')
        self.multi = Question(index=2, regions=[Region()], sub_count=2, rubric='每问五分')
        self.p = ProjectMeta(id='offline', name='测试', identify_student=False,
                             questions=[self.single, self.multi], paper_file=str(root / 'test.pdf'), page_count=1)
        self.pid = self.p.id
        self.base = '/api/projects/' + self.pid
        self.addCleanup(grading.JOB.pop, self.pid, None)
        self.addCleanup(grading.CANCEL.discard, self.pid)
        self.addCleanup(grading.PAUSED.discard, self.pid)
        self.a = ResultItem(question_id=self.single.id, score=7, needs_review=True)
        self.b = ResultItem(question_id=self.multi.id, question_index=2, score=7.125, needs_review=True,
                            dimensions=[dict(number=1, score=3, max=5), dict(number=2, score=4.125, max=5)])
        store.save_project(self.p)
        store.save_results(self.pid, [self.a, self.b])

    async def edit(self, item, status=200, **payload):
        response = await self.http.put(self.base + '/results/' + item.id, json=payload)
        self.assertEqual(response.status_code, status, response.text)
        saved = next(r for r in self.store.load_results(self.pid) if r.id == item.id)
        if status == 200:
            self.assertEqual(response.json(), saved.model_dump())
        return saved

    async def test_unchanged_score_preserves_split(self):
        result = await self.edit(self.b, score=self.b.score, comment='已复核')
        self.assertEqual(result.dimensions, self.b.dimensions)
        self.assertEqual(result.score, self.b.score)
        self.assertEqual(result.comment, '已复核')
        self.assertTrue(result.manual)
        self.assertFalse(result.needs_review)

    async def test_single_review(self):
        result = await self.edit(self.a, score=8)
        self.assertTrue(result.manual)
        self.assertFalse(result.needs_review)

    async def test_fractional_totals(self):
        self.a.score, self.b.score = 0.1, 0.2
        self.store.save_results(self.pid, [self.a, self.b])
        summary = (await self.http.get(self.base + '/summary')).json()
        self.assertEqual(summary['students'][0]['total'], 0.3)
        self.assertEqual(summary['class']['max'], 0.3)

    async def test_replace_and_restore_parts(self):
        result = await self.edit(self.b, score=6)
        self.assertFalse(result.dimensions)
        self.assertTrue(result.needs_review)
        await self.edit(self.b, 409, recorded_total=7, sub_scores=[3, 3])
        await self.edit(self.b, 422, recorded_total=6, sub_scores=[3, 2])
        restored = await self.edit(self.b, recorded_total=6, sub_scores=[3, 3])
        self.assertFalse(restored.needs_review)
        summary = (await self.http.get(self.base + '/summary')).json()
        self.assertEqual(summary['class']['review'], 1)
        self.assertEqual(summary['students'][0]['by_subquestion'][self.multi.id], {'1': 3, '2': 3})

    async def test_confirm_parts_preserves_caps(self):
        await self.edit(self.b, 422, recorded_total=7.125, sub_scores=[6, 1.125])
        result = await self.edit(self.b, recorded_total=7.125, sub_scores=[4, 3.125])
        self.assertEqual([part['max'] for part in result.dimensions], [5, 5])
        self.assertTrue(result.manual)
        self.assertFalse(result.needs_review)

    def make_paper(self):
        import pymupdf
        with pymupdf.open() as doc:
            doc.new_page()
            doc.save(self.p.paper_file)

    async def test_import_cannot_overwrite_replaced_question(self):
        route = self.base + '/answers/import'
        with patch.object(self.main.answer_import, 'read_pages', return_value=[]), \
             patch.object(self.main.answer_import, 'recognize', return_value={'rules': [{'index': 1, 'reference': 'old'}]}):
            draft = (await self.http.post(route, files={'files': ('a.pdf', b'synthetic')})).json()
        self.p.questions[0] = self.single.model_copy(update={'id': 'replacement', 'reference': 'new'})
        self.store.save_project(self.p)
        response = await self.http.post(route + '/confirm', json={'token': draft['token'], 'drafts': draft['drafts']})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.store.load_project(self.pid).questions[0].reference, 'new')
        self.p.questions[0] = self.single
        self.store.save_project(self.p)
        response = await self.http.post(route + '/confirm', json={'token': draft['token'], 'drafts': draft['drafts']})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.store.load_project(self.pid).questions[0].reference, 'old')

    async def test_expired_draft(self):
        self.main._IMPORT_DRAFTS['expired'] = (self.pid, [{'index': 1, 'reference': 'old'}], 0)
        response = await self.http.post(self.base + '/answers/import/confirm', json={'token': 'expired'})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.store.load_project(self.pid).answer_source, '')

    async def test_import_numbering_and_atomic_validation(self):
        import time
        self.multi.question_type = '选择题（填涂型）'
        self.store.save_project(self.p)
        route = self.base + '/answers/import/confirm'
        rows = [{'index': 1, 'reference': '7'}, {'index': 2, 'answer_key': '2:B 3:DC'}]
        self.main._IMPORT_DRAFTS['numbered'] = (self.pid, rows, time.monotonic() + 100)
        bad = [dict(rows[0], answer_key='A'), dict(rows[1], answer_key='B, CD')]
        response = await self.http.post(route, json={'token': 'numbered', 'drafts': bad})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.store.load_project(self.pid).answer_source, '')
        response = await self.http.post(route, json={'token': 'numbered', 'drafts': rows})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.store.load_project(self.pid).questions[1].bubble['answer_key'], 'B, CD')

    async def test_ambiguous_assignment(self):
        questions = [self.single.model_dump(), self.multi.model_dump()]
        questions[1]['id'] = self.single.id
        response = await self.http.put(self.base, json={'questions': questions})
        self.assertEqual(response.status_code, 422)
        self.make_paper()
        self.p.exam_file = self.p.paper_file
        self.store.save_project(self.p)
        for bad in (1.9, True, '1.2'):
            response = await self.http.post(self.base + '/answer/generate', json={'confirm': True, 'drafts': [{'index': bad, 'reference': 'wrong'}]})
            self.assertEqual(response.status_code, 400)
        self.multi.index = 1
        self.store.save_project(self.p)
        response = await self.http.post(self.base + '/answer/generate', json={'confirm': True, 'drafts': [{'index': 1, 'reference': 'wrong'}]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.store.load_project(self.pid).answer_source, '')

    async def test_retry_only_checks_failed_questions(self):
        self.make_paper()
        self.p.questions[1].rubric = ''
        self.store.save_project(self.p)
        self.a.error = '临时失败'
        self.store.save_results(self.pid, [self.a, self.b])
        with patch.object(self.grading, 'grade_local', return_value={'score': 8}) as model:
            response = await self.http.post(self.base + '/grade', json={'failed_only': True})
            self.assertEqual(response.status_code, 200, response.text)
            await asyncio.gather(*self.main._TASKS)
            job = self.grading.get_job(self.pid)
            self.assertEqual((job.total, job.done, job.failed), (1, 1, 0))
            saved = self.store.load_results(self.pid)
            self.assertEqual(saved[0].score, 8)
            self.assertEqual(saved[1], self.b)
            model.assert_awaited_once()

    async def test_cancel_during_model_wait(self):
        self.make_paper()
        started = asyncio.Event()

        async def wait_for_model(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        with patch.object(self.grading, 'grade_local', wait_for_model):
            await self.main.start_grade(self.pid, {})
            await asyncio.wait_for(started.wait(), 5)
            self.assertTrue(self.grading.cancel(self.pid))
            await asyncio.wait_for(asyncio.gather(*self.main._TASKS), 2)
            job = self.grading.get_job(self.pid)
            self.assertFalse(job.running)
            self.assertIn('中止', job.message)
            self.assertEqual(self.store.load_results(self.pid), [self.a, self.b])

    async def test_cancel_before_background_start(self):
        self.make_paper()
        with patch.object(self.grading, 'grade_local', return_value={'score': 1}) as model:
            state = await self.main.start_grade(self.pid, {})
            self.assertTrue(state['running'])
            self.assertTrue(self.grading.cancel(self.pid))
            await asyncio.gather(*self.main._TASKS)
            job = self.grading.get_job(self.pid)
            self.assertFalse(job.running)
            self.assertIn('中止', job.message)
            self.assertEqual(job.done, 0)
            self.assertEqual(self.store.load_results(self.pid), [self.a, self.b])
            model.assert_not_awaited()

    async def test_late_model_result_after_cancel(self):
        self.make_paper()
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args, **kwargs):
            started.set()
            await release.wait()
            return {'score': 1}

        with patch.object(self.grading, 'grade_local', delayed):
            await self.main.start_grade(self.pid, {})
            await asyncio.wait_for(started.wait(), 5)
            self.assertTrue(self.grading.cancel(self.pid))
            release.set()
            await asyncio.gather(*self.main._TASKS)
            self.assertEqual(self.store.load_results(self.pid), [self.a, self.b])


if __name__ == '__main__':
    unittest.main(verbosity=2)
