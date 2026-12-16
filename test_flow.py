"""End-to-end local grading via Qt bridge, using synthetic input and mock scoring."""
import os, tempfile, json, time
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
import pymupdf
from main import Backend


def test_flow():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.environ.update(GRADER_MOCK='1', GRADER_DATA_DIR=folder, GRADER_PORT='0')
        app = QCoreApplication([])
        backend = Backend()
        backend.thread.start()
        loop = QEventLoop()
        results = []
        def finish(key, ok, text):
            results.append((ok, text)); loop.quit()
        backend.finished.connect(finish)
        timeout = QTimer(singleShot=True, interval=25000)
        timeout.timeout.connect(loop.quit)
        def request(method,path,data=None,files=None,dest=None):
            job = (1, method, path, json.dumps(data), json.dumps(files) if files else '')
            if dest:
                backend.jobs.put((*job, dest))
            else:
                backend.request(*job)
            timeout.start(); loop.exec(); timeout.stop()
            assert results, 'bridge timeout'
            ok, text = results.pop()
            assert ok, (path, text[:400])
            return json.loads(text)
        try:
            assert request('GET','/api/health')['mock']
            assert request('GET','/api/hub/status')['available']
            doc = pymupdf.open()
            page = doc.new_page(width=500,height=600)
            page.insert_text((100,150),'Sample answer: 3 + 4 = 7',fontsize=23)
            pdf = Path(folder)/'答题卡.pdf'
            doc.save(pdf); doc.close()
            proj = request('POST','/api/projects', {'name':'原生版模拟考试'})
            path = '/api/projects/'+proj['id']
            request('POST',path+'/paper',{}, {'file':str(pdf)})
            proj = request('GET',path)['project']
            assert proj['page_count']==1
            q = proj['questions'][0]
            q.update(regions=[dict(page=0,x=.1,y=.1,w=.8,h=.4,label='作答')],rubric='答对得10分')
            request('PUT',path,dict(questions=[q], identify_student=False))
            trial = request('POST',path+'/trial',dict(question_id=q['id'],page=0,double_pass=False))
            assert trial['mock']
            request('POST',path+'/grade',dict(failed_only=False,double_pass=False))
            for _ in range(80):
                job = request('GET',path+'/job')
                if not job['running']: break
                time.sleep(.1)
            assert not job['running'] and not job.get('failed'),job
            for ext,magic in [('xlsx',b'PK'),('pdf',b'%PDF')]:
                dest = Path(folder)/('成绩.'+ext)
                request('GET',path+'/export/'+ext,dest=str(dest))
                assert dest.read_bytes().startswith(magic)
            print('PASS: hub, create, PDF upload, settings, mock trial, batch, XLSX/PDF exports')
        finally:
            backend.stop()

if __name__ == '__main__': test_flow()
