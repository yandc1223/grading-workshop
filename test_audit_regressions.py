"""Release audit regressions: pure parsers, HTTP contracts and no live models/X11 input."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if '--api' not in sys.argv:
    from app.answer_key import parse
    assert parse('A, CD, B', start_index=1, sub_count=3, option_count=4).answers == {1:'A', 2:'CD', 3:'B'}
    assert parse('1:A 2:CD 3:B', start_index=1, sub_count=3, option_count=4).answers == {1:'A', 2:'CD', 3:'B'}
    assert parse('1:A 2:B 3:D', start_index=1, sub_count=3, option_count=4).answers == {1:'A', 2:'B', 3:'D'}
    assert parse('1-3: ABD', start_index=1, sub_count=3, option_count=4).answers == {1:'A', 2:'B', 3:'D'}
    assert parse('5:A 6:CD', start_index=5, sub_count=2, option_count=4).ok
    assert parse('5-6: AB', start_index=5, sub_count=2, option_count=4).ok
    for text in ('1:A 2:B 3:D ４：Ｄ', '1:A 2:B 3:D 1:A', '1-3: ABD 1-3: ABD', '1:A 2:B 3:D 2:E'):
        assert not parse(text, start_index=1, sub_count=3, option_count=4).ok, text
    from app import bubble, grading
    from app.schemas import ProjectMeta, Question
    for n, total in ((6, 10), (7, 10), (3, 10), (6, 0.07), (4, 10)):
        p = ProjectMeta(id='probe', name='probe', question_type=bubble.QUESTION_TYPE)
        q = Question(index=1, title='t', question_type=bubble.QUESTION_TYPE, sub_count=n, full_score=total, step=1,
                     bubble={'option_count':4, 'answer_key':','.join(['AB']*n)})
        options = bubble.configured(p, q)
        result = bubble.score_marks(options, {'answers':['AB']*n, 'confidence':.98})
        assert result['score'] == total
        data = grading._finalize_dimensions(grading._coerce(result, q), q, result.setdefault('raw', {}))
        assert len(data['dimensions']) == n and not data['needs_review'], data
        assert abs(sum(d['score'] for d in data['dimensions']) - total) <= 1e-4 + n * 5e-5
        # Missing a part must still not be silently filled or accepted.
        wrong = bubble.score_marks(options, {'answers':['']*n, 'confidence':.98})
        assert wrong['score'] == 0 and all(d['score'] == 0 for d in wrong['dimensions']), wrong
    for text in ('A, E', 'A, AA, B', '1:A 2:B 3:D 1:A'):
        try:
            bubble.parse_key(text, 3, 4)
        except ValueError:
            pass
        else:
            raise AssertionError(text)
    print('PASS: answer format, duplicates/out-of-range, bubble rounding', flush=True)
else:
    from app import main, store
    from app.schemas import Question
    async def test_api():
        import httpx, pymupdf
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://127.0.0.1') as c:
            proj = (await c.post('/api/projects', json={'name':'自审'})).json(); pid = proj['id']; base = '/api/projects/'+pid
            # Invalid model fields cannot enter storage via PUT.
            for bad in ({"sub_count":0},{"sub_count":-3},{"index":0},{"full_score":-5},{"bubble":{"option_count":1}},{"bubble":{"option_count":9}}):
                data = store.load_project(pid).model_dump(exclude={'questions'})
                data['questions'] = [Question(index=1, question_type='选择题（填涂型）', sub_count=2, full_score=10, step=1, bubble={'option_count':4,'answer_key':''}).model_dump() | bad]
                r = await c.put(base, json={'questions': data['questions']}); assert r.status_code == 422, (bad,r.status_code,r.text)
            stored = store.load_project(pid)
            assert stored.questions[0].sub_count == 1
            q = Question(index=3, title='选择', question_type='选择题（填涂型）', sub_count=2, full_score=10, step=1, bubble={'option_count':5,'answer_key':''})
            stored.questions = [q]; store.save_project(stored)
            for text, good in [('5:A 6:DC', False), ('3:A 4:DC', True), ('A, CD', True), ('1:A', False), ('A, F', False), ('A, CC', False), ('A', False)]:
                r = await c.post(base+'/questions/'+q.id+'/answer-key/preview', json={'text':text})
                assert r.status_code == 200, (text,r.text)
                d = r.json(); assert d['complete'] == good, (text,d)
                if good:
                    r = await c.post(base+'/questions/'+q.id+'/answer-key/apply', json={'text':text}); assert r.status_code == 200, r.text
                    assert r.json()['answer_key'] == 'A, CD', r.json()
                    assert store.load_project(pid).questions[0].bubble['answer_key'] == 'A, CD'
            import time
            def draft(token, key, source='doc'):
                main._IMPORT_DRAFTS[token] = (pid, [{'index':3,'prompt':'','reference':'','rubric':'','answer_key':key}], time.monotonic()+1000)
                return token
            for token, key in [('badkey','1:A'),('badkey2','A')]:
                r = await c.post(base+'/answers/import/confirm', json={'token':draft(token,key),'drafts':[{'index':3}]}); assert r.status_code == 400 and '填涂答案无效' in r.text, (key,r.status_code,r.text)
                assert token in main._IMPORT_DRAFTS and store.load_project(pid).questions[0].bubble['answer_key'] == 'A, CD'
            for token, body in [('empty', {'drafts':[]}), ('valid', {'drafts':[{'index':3,'answer_key':'A, CD'}]})]:
                body['token'] = token
                if token == 'valid': draft(token, 'A, CD')
                else: main._IMPORT_DRAFTS[token] = (pid, [{'index':3}], time.monotonic()+1000)
                r = await c.post(base+'/answers/import/confirm', json=body); assert r.status_code == (400 if token == 'empty' else 200), (token,r.status_code,r.text)
            assert 'empty' in main._IMPORT_DRAFTS and 'valid' not in main._IMPORT_DRAFTS
            assert store.load_project(pid).questions[0].bubble['answer_key'] == 'A, CD'
            # Unframed choice placeholder does not block grading another framed question.
            with pymupdf.open() as pdf:
                for _ in range(2): pdf.new_page().insert_text((80,80), 'Student answer 7')
                paper = Path(main.DATA_DIR)/'paper.pdf'; pdf.save(paper)
            q1 = Question(index=1, question_type='选择题（填涂型）', sub_count=2, full_score=10, step=1, bubble={'option_count':4,'answer_key':''})
            q2 = Question(index=2, question_type='解答题', sub_count=2, full_score=10, step=1, regions=[{'page':0,'x':.1,'y':.1,'w':.7,'h':.5}], rubric='答对一点得5分。')
            proj = store.load_project(pid); proj.questions=[q1,q2]; proj.paper_file=str(paper); proj.page_count=2; store.save_project(proj)
            r = await c.post(base+'/grade', json={}); assert r.status_code == 200, (r.status_code,r.text)
            for _ in range(100):
                job = (await c.get(base+'/job')).json()
                if not job['running']: break
                await asyncio.sleep(.12)
            assert not job['running'] and job['failed'] == 0 and job['done'] == job['total'] == 2, job
            r = await c.put(base+'/results/'+store.load_results(pid)[0].id, json={'score':5})
            assert r.status_code == 200, r.text
            one = r.json(); assert not one['dimensions'] and one['needs_review'] and one['manual'], one
            summary = (await c.get(base+'/summary')).json(); assert summary['class']['review'] >= 1
            print('PASS: API validation, token preservation, unframed precheck, grading and manual score', flush=True)
    asyncio.run(test_api())
