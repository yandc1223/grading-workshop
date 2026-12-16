"""Exercise answer-source locking on successful confirmation, using isolated project data."""
import asyncio
import os
from pathlib import Path
import tempfile
import time

import httpx
import pymupdf


async def run():
    from app import main

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url='http://127.0.0.1') as client:
        async def create(name):
            data = (await client.post('/api/projects', json={'name': name})).json()
            assert data.get('id'), data
            return '/api/projects/' + data['id'], data['id']

        document, doc_id = await create('Document source')
        ai, ai_id = await create('AI source')
        docs = '/answers/import'
        generate = '/answer/generate'
        state = '/answer-state'
        expiry = time.monotonic() + main._IMPORT_DRAFT_TTL
        main._IMPORT_DRAFTS['empty'] = (doc_id, [{'index': 1}], expiry)
        assert (await client.post(document + docs + '/confirm', json={'token': 'empty'})).status_code == 400
        assert (await client.get(document + state)).json()['answer_source'] == ''
        main._IMPORT_DRAFTS['valid'] = (doc_id, [{'index': 1, 'reference': '7'}], expiry)
        inserted = await client.post(document + docs + '/confirm', json={'token': 'valid'})
        assert inserted.status_code == 200 and inserted.json()['answer_source'] == 'document'
        assert not (await client.get(document + state)).json()['ai_generate_enabled']
        for payload in ({}, {'confirm': True, 'drafts': [{'index': 1, 'reference': '8'}]}):
            assert (await client.post(document + generate, json=payload)).status_code == 409
        assert main.store.load_project(doc_id).questions[0].reference == '7'

        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((60, 90), '1. What is 3 + 4?')
            exam = Path(main.DATA_DIR) / 'exam.pdf'
            pdf.save(exam)
        project = main.store.load_project(ai_id)
        main.store.save_project(project.model_copy(update={'exam_file': str(exam)}))
        assert (await client.get(ai + state)).json()['ai_generate_enabled']
        assert (await client.post(ai + generate, json={'confirm': True, 'drafts': []})).status_code == 400
        assert (await client.get(ai + state)).json()['answer_source'] == ''
        saved = await client.post(ai + generate, json={'confirm': True, 'drafts': [{'index': 1, 'reference': '7'}]})
        assert saved.status_code == 200 and saved.json()['answer_source'] == 'ai'
        assert (await client.post(ai + docs)).status_code == 409
        main._IMPORT_DRAFTS['stale'] = (ai_id, [{'index': 1, 'reference': '8'}], expiry)
        assert (await client.post(ai + docs + '/confirm', json={'token': 'stale'})).status_code == 409
        assert main.store.load_project(ai_id).questions[0].reference == '7'
    print('PASS: both sources lock on confirmed write; failed attempts and stale drafts cannot overwrite')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        os.environ['GRADER_DATA_DIR'] = data
        asyncio.run(run())
