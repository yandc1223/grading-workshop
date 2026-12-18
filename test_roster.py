"""学生名单（Excel/图片）提交，并与 AI 识别的考生姓名按相似度自动核对（本地阅卷）。

不调用真实模型：图片路径用假 recognizer 验证路由分发；Excel 路径走真实 openpyxl 解析。
"""
import asyncio
import io
import os
import tempfile


def _xlsx(rows) -> bytes:
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def run():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        os.environ['GRADER_DATA_DIR'] = data
        os.environ['GRADER_MOCK'] = '1'
        os.environ['GRADER_PORT'] = '0'
        from app import main, roster, store
        from app.schemas import ResultItem
        import httpx

        async def test_api():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                         base_url='http://127.0.0.1') as client:
                created = (await client.post('/api/projects', json={'name': '名单核对'})).json()
                pid = created['id']
                q = store.load_project(pid).questions[0]

                def result(si, name, number, **kw):
                    return ResultItem(student_index=si, student=name, exam_number=number,
                                      question_id=q.id, question_index=1, identity_review=True, **kw)

                store.save_results(pid, [
                    result(0, '张璟涵', '2025001'),
                    result(1, '李铭', '2025002'),
                    result(2, '王芳', ''),
                ])
                rows = [['序号', '姓名', '学号'], [1, '张璟洁', '2025001'], [2, '李铭', '2025002'],
                        [3, '王芳', '2025003'], [4, '赵敏', '2025004']]
                files = {'file': ('学生名单.xlsx', _xlsx(rows),
                                  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}
                response = await client.post(f'/api/projects/{pid}/roster', files=files)
                assert response.status_code == 200, response.text
                data = response.json()
                assert data['roster_count'] == 4 and data['observed'] == 3, data
                assert len(data['matched']) == 3 and data['changed'] == 2, data
                matched = {item['index']: item for item in data['matched']}
                # 学号一致：AI 读错字也能对到真实姓名
                assert matched[0]['name'] == '张璟洁' and matched[0]['old_name'] == '张璟涵'
                assert matched[0]['method'] == 'number' and matched[0]['changed']
                assert matched[1]['name'] == '李铭' and not matched[1]['changed']
                assert matched[2]['name'] == '王芳' and matched[2]['changed']
                assert data['unmatched'] == []
                assert data['missing_roster'] == [{'name': '赵敏', 'number': '2025004'}]
                assert '已读取 4 人的姓名和学号' in data['message']
                assert '张璟涵 → 张璟洁' in data['message']

                saved = store.load_results(pid)
                assert saved[0].student == '张璟洁' and saved[0].exam_number == '2025001'
                assert saved[0].identity_confirmed and not saved[0].identity_review
                assert saved[1].student == '李铭'
                assert saved[2].student == '王芳' and saved[2].exam_number == '2025003'
                identities = store.load_identities(pid)
                assert identities[0] == {'student': '张璟洁', 'exam_number': '2025001'}
                assert identities[2] == {'student': '王芳', 'exam_number': '2025003'}
                stored = roster.load_roster(pid)
                assert stored['entries'][0] == {'name': '张璟洁', 'number': '2025001'}
                assert stored['source'] == '学生名单.xlsx'

                # 再做一次：结果已一致时不应反复「修正」。
                again = await client.post(f'/api/projects/{pid}/roster', files=files)
                assert again.status_code == 200, again.text
                assert again.json()['changed'] == 0, again.json()

                # 相似度接近且不唯一时不自动改名，留给人工核对。
                second = (await client.post('/api/projects', json={'name': '名单歧义'})).json()['id']
                question = store.load_project(second).questions[0]
                store.save_results(second, [ResultItem(student_index=0, student='张玉洁', exam_number='',
                                                       question_id=question.id, question_index=1)])
                ambiguous = [['姓名', '学号'], ['张雨洁', '2025101'], ['张璟洁', '2025102']]
                response = await client.post(f'/api/projects/{second}/roster',
                                             files={'file': ('歧义.xlsx', _xlsx(ambiguous))})
                assert response.status_code == 200, response.text
                body = response.json()
                assert body['matched'] == [] and len(body['unmatched']) == 1, body
                assert body['unmatched'][0]['name'] == '张玉洁'
                assert store.load_results(second)[0].student == '张玉洁'
                assert store.load_results(second)[0].identity_confirmed is False

                # 短名字（两个字）允许一个字不同，但仍可通过相似度匹配。
                third = (await client.post('/api/projects', json={'name': '短名字'})).json()['id']
                question = store.load_project(third).questions[0]
                store.save_results(third, [ResultItem(student_index=0, student='李铭', exam_number='',
                                                       question_id=question.id, question_index=1)])
                short = [['姓名', '学号'], ['李明', '2025201'], ['王芳', '2025202']]
                response = await client.post(f'/api/projects/{third}/roster',
                                             files={'file': ('短名.xlsx', _xlsx(short))})
                assert response.status_code == 200, response.text
                assert response.json()['matched'][0]['name'] == '李明', response.json()
                assert store.load_results(third)[0].student == '李明'

                # 图片路径：走 roster.recognize_image（这里用假识别器代替视觉模型）。
                original = roster.recognize_image
                seen = {}

                async def fake_image(raw):
                    seen['bytes'] = len(raw)
                    return [{'name': '陈晨', 'number': '2025301'}]

                roster.recognize_image = fake_image
                try:
                    response = await client.post(
                        f'/api/projects/{third}/roster',
                        files={'file': ('名单.png', b'\x89PNG\r\n\x1a\n' + b'0' * 32, 'image/png')})
                    assert response.status_code == 200, response.text
                    assert response.json()['roster_count'] == 1, response.json()
                    assert seen['bytes'] == 40
                finally:
                    roster.recognize_image = original

                # 还没有批阅结果时先保存名单；批阅后由 reconcile（grade_batch 末尾会调用）核对。
                fourth = (await client.post('/api/projects', json={'name': '先传名单'})).json()['id']
                roster_rows = [['学生姓名', '学号'], ['王小明', '2025401'], ['李小红', '2025402']]
                response = await client.post(f'/api/projects/{fourth}/roster',
                                             files={'file': ('名单.xlsx', _xlsx(roster_rows))})
                assert response.status_code == 200, response.text
                assert response.json()['observed'] == 0
                assert '还没有可核对的 AI 识别姓名' in response.json()['message']
                question = store.load_project(fourth).questions[0]
                store.save_results(fourth, [
                    ResultItem(student_index=0, student='王小明', exam_number='2025401',
                               question_id=question.id, question_index=1, identity_review=True),
                    ResultItem(student_index=1, student='李小红', exam_number='2025402',
                               question_id=question.id, question_index=1, identity_review=True)])
                summary = roster.reconcile(fourth)
                assert len(summary['matched']) == 2 and summary['changed'] == 0, summary
                assert '已按名单' in summary['message'] or summary['message']
                assert all(not r.identity_review for r in store.load_results(fourth))

                # 不支持的类型 / 没有表头的表格：给出明确错误，不写名单。
                bad = await client.post(f'/api/projects/{fourth}/roster',
                                        files={'file': ('名单.txt', b'abc', 'text/plain')})
                assert bad.status_code == 400 and 'Excel' in bad.text, bad.text
                bad = await client.post(f'/api/projects/{fourth}/roster',
                                        files={'file': ('无表头.xlsx', _xlsx([['甲', '乙'], ['张三', '123']]),
                                                        'application/octet-stream')})
                assert bad.status_code == 400 and '姓名' in bad.text, bad.text
                assert len(roster.load_roster(fourth)['entries']) == 2

                # 批阅结束自动核对：先提交名单，再 mock 批阅（假识别器读出错别字），
                # grade_batch 末尾的 reconcile 应把结果里的姓名改对并在 job.message 里说明。
                from pathlib import Path
                import pymupdf
                from app import card_layout
                from app.schemas import Region
                fifth = (await client.post('/api/projects', json={'name': '批阅核对'})).json()['id']
                proj = store.load_project(fifth)
                q5 = proj.questions[0]
                q5.question_type = '解答题'; q5.sub_count = 1
                q5.full_score = 10; q5.step = 1
                q5.rubric = '答出 7 得 10 分，否则 0 分。'
                q5.regions = [Region(page=0, x=.1, y=.1, w=.7, h=.5)]
                pdf = Path(main.DATA_DIR) / 'roster-paper.pdf'
                with pymupdf.open() as doc:
                    for _ in range(2):
                        doc.new_page().insert_text((80, 80), 'Student answer 7')
                    doc.save(pdf)
                proj.paper_file = str(pdf); proj.page_count = 2; proj.pages_per_student = 1
                store.save_project(proj)
                rows = [['姓名', '学号'], ['张璟洁', '2025501'], ['李明', '2025502']]
                response = await client.post(f'/api/projects/{fifth}/roster',
                                             files={'file': ('r.xlsx', _xlsx(rows))})
                assert response.status_code == 200 and response.json()['observed'] == 0, response.text
                original_identity = card_layout.recognize_identity_only

                async def fake_identity(client_, project_, page, *args, **kwargs):
                    names = ['张璟涵', '李铭']
                    numbers = ['2025501', '2025502']
                    return {'student': names[page % 2], 'exam_number': numbers[page % 2],
                            'identity_review': True}

                card_layout.recognize_identity_only = fake_identity
                try:
                    started = await client.post(f'/api/projects/{fifth}/grade', json={})
                    assert started.status_code == 200, started.text
                    job = {}
                    for _ in range(200):
                        await asyncio.sleep(.12)
                        job = (await client.get(f'/api/projects/{fifth}/job')).json()
                        if not job['running']:
                            break
                    assert not job['running'] and job['failed'] == 0 and job['done'] == 2, job
                    assert '已按学生名单核对 2 份' in job['message'], job['message']
                finally:
                    card_layout.recognize_identity_only = original_identity
                final = store.load_results(fifth)
                assert {r.student for r in final} == {'张璟洁', '李明'}, final
                assert {r.exam_number for r in final} == {'2025501', '2025502'}, final

            print('PASS: roster Excel/image upload and fuzzy AI-name reconciliation', flush=True)

        asyncio.run(test_api())


if __name__ == '__main__':
    run()
