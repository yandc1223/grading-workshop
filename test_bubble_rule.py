"""选择题截图识别答案后，本地阅卷的评分规则也应写入（4.1.7）。

不调用真实模型：把 rubric_chat._recognize_materials 换成固定识别结果，走真实的
/api/rubric/images/local 路由与磁盘保存，核对 rubric / bubble.answer_key。
"""
import asyncio
import os
import tempfile


def run():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        os.environ['GRADER_DATA_DIR'] = data
        os.environ['GRADER_MOCK'] = '1'
        os.environ['GRADER_PORT'] = '0'
        from app import bubble, main, rubric_chat, store
        from app.schemas import Question
        import httpx

        async def test_api():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                         base_url='http://127.0.0.1') as client:
                created = (await client.post('/api/projects', json={'name': '填涂规则'})).json()
                pid = created['id']
                q = Question(index=1, title='第1题', question_type=bubble.QUESTION_TYPE,
                             sub_count=3, full_score=10, step=1,
                             bubble={'option_count': 4, 'policy': 'zero',
                                     'layout': 'horizontal', 'group_size': 5})
                project = store.load_project(pid)
                project.questions = [q]
                store.save_project(project)

                original = rubric_chat._recognize_materials
                answer = {'value': 'A, BC, D'}

                async def recognized(request, payload, context):
                    return {'answer_key': answer['value']}, {}, False

                rubric_chat._recognize_materials = recognized
                try:
                    body = {'project_id': pid, 'question_id': q.id, 'prompt_images': [],
                            'answer_images': ['data:image/jpeg;base64,AAAA']}
                    response = await client.post('/api/rubric/images/local', json=body)
                    assert response.status_code == 200, (response.status_code, response.text)
                    saved = store.load_project(pid).questions[0]
                    assert saved.bubble['answer_key'] == 'A, BC, D', saved.bubble
                    text = saved.rubric
                    assert text == response.json()['question']['rubric']
                    assert '共 3 小题' in text and '满分 10 分' in text, text
                    assert '每小题 3.3333 分' in text, text
                    assert '错选、多选、少选均得 0 分' in text, text
                    assert '标准答案：1. A' in text and '2. BC' in text and '3. D' in text, text
                    # 填涂题仍按答案键判分，评分规则只是供教师核对的文字。
                    sheet = bubble.configured(store.load_project(pid), saved)
                    assert sheet is not None and sheet.key == ['A', 'BC', 'D']

                    # 自定义各小题分值与多选计分方式：生成文字跟随当前设置。
                    project = store.load_project(pid)
                    project.questions[0].bubble.update({'weights': '2, 3, 5', 'policy': 'fixed_1'})
                    store.save_project(project)
                    answer['value'] = 'A, B, CD'
                    response = await client.post('/api/rubric/images/local', json=body)
                    assert response.status_code == 200, (response.status_code, response.text)
                    text = store.load_project(pid).questions[0].rubric
                    assert '各小题分值依次为：2、3、5 分' in text, text
                    assert '少选得 1 分' in text, text
                    assert '标准答案：1. A' in text and '2. B' in text and '3. CD' in text, text

                    # 手动粘贴答案后点「写入评分规则」：同一个 apply 路由也生成规则，坏答案不落盘。
                    path = f'/api/projects/{pid}/questions/{q.id}/answer-key/apply'
                    before = store.load_project(pid).questions[0]
                    bad = await client.post(path, json={'text': 'A'})
                    assert bad.status_code == 400, (bad.status_code, bad.text)
                    now = store.load_project(pid).questions[0]
                    assert now.bubble['answer_key'] == before.bubble['answer_key'] and now.rubric == before.rubric
                    good = await client.post(path, json={'text': 'A, B, CD'})
                    assert good.status_code == 200, (good.status_code, good.text)
                    payload = good.json()
                    assert payload['answer_key'] == 'A, B, CD' and payload['count'] == 3, payload
                    saved = store.load_project(pid).questions[0]
                    assert saved.bubble['answer_key'] == 'A, B, CD'
                    assert '各小题分值依次为：2、3、5 分' in saved.rubric, saved.rubric
                    assert '少选得 1 分' in saved.rubric and '3. CD' in saved.rubric, saved.rubric
                    assert payload.get('rubric') == saved.rubric

                    # 普通选择题（非填涂）不写模板规则，仍走原来的资料识别/生成流程。
                    plain = Question(index=2, title='第2题', question_type='选择题',
                                     sub_count=1, full_score=3, step=1, rubric='原规则')
                    project = store.load_project(pid)
                    project.questions.append(plain)
                    store.save_project(project)

                    async def plain_recognized(request, payload, context):
                        return {'reference': 'B'}, {}, False

                    rubric_chat._recognize_materials = plain_recognized
                    body = {'project_id': pid, 'question_id': plain.id, 'prompt_images': [],
                            'answer_images': ['data:image/jpeg;base64,AAAA']}
                    response = await client.post('/api/rubric/images/local', json=body)
                    assert response.status_code == 200, (response.status_code, response.text)
                    assert store.load_project(pid).questions[1].rubric == '原规则'
                finally:
                    rubric_chat._recognize_materials = original

            print('PASS: choice screenshot import writes the scoring rule from scores/policy/answer key', flush=True)

        asyncio.run(test_api())


if __name__ == '__main__':
    run()
