"""Offscreen QML regression for the 10 s 'no next sheet' prompt and manual finish state."""
import json
import os
import tempfile
from pathlib import Path


def run(tmp):
    os.environ.update(GRADER_DATA_DIR=tmp, GRADER_PORT='0', GRADER_MOCK='1',
                      QT_SCALE_FACTOR='1', QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software',
                      QT_QUICK_CONTROLS_STYLE='Basic', QML_DISABLE_DISK_CACHE='1')
    import shutil
    os.environ['QT_QPA_FONTDIR'] = tmp
    for font in ('msyh.ttc', 'msyhbd.ttc'):
        source = Path('C:/Windows/Fonts') / font
        if source.exists():
            shutil.copyfile(source, Path(tmp) / font)
    from PySide6.QtCore import QObject, Signal, Slot, Qt, QSettings, QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent, QQmlExpression
    from PySide6.QtQuick import QQuickWindow
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    class Bridge(QObject):
        finished = Signal(int, bool, str)

        def __init__(self):
            super().__init__()
            self.requests = []

        @Slot(int, str, str, str, str)
        def request(self, ident, method, path, body, files):
            self.requests.append((method + ' ' + path, ident, json.loads(body)))

        def reply(self, route, data, ok=True):
            match = next((r for r in self.requests if r[0] == route), None)
            assert match, (route, self.requests)
            self.requests.remove(match)
            self.finished.emit(match[1], ok, json.dumps(data) if ok else data)
            return match[2]

    class FontApp(QApplication):
        def __init__(self, *args):
            super().__init__(*args)
            for font in ('msyh.ttc', 'msyhbd.ttc'):
                QFontDatabase.addApplicationFont(str(Path(tmp) / font))

    app = FontApp([])
    app.setOrganizationName('Acceptance')
    app.setApplicationName('Online')
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
    bridge = Bridge()
    engine = QQmlApplicationEngine()
    ctx = engine.rootContext()
    ctx.setContextProperty('backend', bridge)
    qml = Path(__file__).resolve().parent / 'qml'
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(qml / 'State.qml')))
    state = component.create()
    assert state, component.errorString()
    state.setProperty('reduced', True)
    ctx.setContextProperty('ui', state)
    engine.load(str(qml / 'Main.qml'))
    win = engine.rootObjects()[0]
    assert isinstance(win, QQuickWindow) and app.platformName() == 'offscreen'

    def evaluate(scope, script):
        expr = QQmlExpression(ctx, scope, script)
        value = expr.evaluate()
        assert not expr.hasError(), expr.error().toString()
        return value[0] if isinstance(value, tuple) else value

    def tree(item):
        yield item
        for child in item.childItems():
            yield from tree(child)

    def find(name):
        return next(x for x in tree(win.contentItem()) if x.objectName() == name)

    def button(label, visible=True):
        return next(x for x in tree(win.contentItem()) if x.isVisible() == visible and x.property('text') == label
                    and x.metaObject().indexOfSignal('clicked()') >= 0)

    def dialog():
        obj = online.findChild(QObject, 'onlineFinishDialog')
        return obj

    def dialog_tree():
        yield from tree(win.contentItem())
        d = dialog()
        if d is not None:
            yield from tree(d.property('contentItem'))

    def click_in(item):
        assert item.isEnabled(), item.property('text')
        pt = item.mapToItem(win.contentItem(), item.width()/2, item.height()/2).toPoint()
        assert 0 < pt.x() < win.width() and 0 < pt.y() < win.height(), (item.property('text'), pt)
        QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, pt)
        QTest.qWait(60)

    def dialog_button(label):
        return next(x for x in dialog_tree() if x.isVisible() and x.property('text') == label
                    and x.metaObject().indexOfSignal('clicked()') >= 0)

    def finish_requests():
        return [r for r in bridge.requests if r[0] == 'POST /api/rpa/finish']

    def drain():
        # Resource/model probes from State.qml run independent of this prompt test.
        bridge.requests = [r for r in bridge.requests if not r[0].startswith('GET /api/model/')
                           and not r[0].startswith('GET /api/settings') and not r[0].startswith('GET /api/hub/')]

    shots = Path(tempfile.gettempdir()) / 'grading-workshop-previews'
    shots.mkdir(parents=True, exist_ok=True)

    def click(label):
        item = button(label)
        assert item.isEnabled(), label
        pt = item.mapToItem(win.contentItem(), item.width()/2, item.height()/2).toPoint()
        assert 0 < pt.x() < win.width() and 0 < pt.y() < win.height(), (label, pt)
        QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, pt)
        QTest.qWait(60)

    def page(index):
        for _ in range(150):
            QTest.qWait(20)
            obj = find('pane' + str(index)).property('item')
            if obj:
                return obj
        raise AssertionError(('page load timeout', index))

    online = page(0)
    question = dict(grade='高一', subject='数学', question_type='解答题', full_score=10,
                    sub_count=1, step=1, rubric='原规则', bubble={})
    batch = dict(key='enter', output_method='field', score_mode='total', limit_enabled=False,
                 limit=10, wait_seconds=2, double_pass=False)
    config = dict(current='1', questions=[dict(id='1', label='示例')], question=question, batch=batch)
    bridge.reply('GET /api/rpa/config', config)
    bridge.reply('GET /api/rpa/job', dict(running=False))
    QTest.qWait(120)
    preview = dict(number=3, score=0, full=20, confidence=.97, transcript='示例作答', comment='未得分')

    # A regular running job has no timeout dialog.
    running = dict(running=True, report_id=42, confirmed=2, submitted=3, pending=True,
                   message='正在确认当前答卷换卷', preview=preview)
    evaluate(online, 'job=' + json.dumps(running, ensure_ascii=False))
    QTest.qWait(150)
    assert dialog() is not None, 'finish dialog was not instantiated'
    assert not dialog().property('visible'), 'finish dialog visible before timeout'
    assert state.property('monitor'), 'monitor should remain active'

    # The 10-second timeout shows the prompt without resolving the pending submission.
    prompted = dict(running, pending=True, message='已等待超过 10 秒，未检测到新答卷。请确认是否结束本次批阅。',
                    end_prompt=dict(token='finish-token-1', seconds=10))
    evaluate(online, 'acceptJob(' + json.dumps(prompted, ensure_ascii=False) + ')')
    QTest.qWait(350)
    assert dialog().property('visible'), 'timeout dialog did not open'
    assert evaluate(online, 'status') == '等待确认收尾', evaluate(online, 'status')
    texts = [x.property('text') or '' for x in dialog_tree() if x.isVisible()]
    assert any('已等待超过 10 秒' in t for t in texts), texts
    assert any('最后一份已经提交' in t for t in texts) and any('人工确认收尾' in t for t in texts), texts
    assert any('继续等待' == t for t in texts) and any('结束本次批阅' == t for t in texts), texts
    assert evaluate(online, 'job.pending'), 'showing the prompt must not confirm the submission'
    assert win.grabWindow().save(str(shots / 'finish-dialog-414.png'))
    print('PASS: timeout prompt opens with accurate wording and both choices', flush=True)

    # Continue waiting sends the exact one-time token and keeps the same run alive.
    drain()
    click_in(dialog_button('继续等待'))
    assert len(finish_requests()) == 1 and finish_requests()[0][2] == dict(token='finish-token-1', end=False), bridge.requests
    after_wait = dict(running, message='正在等待新答卷…', end_prompt=None)
    bridge.reply('POST /api/rpa/finish', after_wait)
    QTest.qWait(400)
    assert not dialog().property('visible'), 'continue did not close the prompt'
    assert evaluate(online, 'running && job.pending'), 'continue must leave the submission pending'

    # If a new sheet appears while the prompt is open, the client closes it without answering.
    evaluate(online, 'acceptJob(' + json.dumps(dict(prompted, end_prompt=dict(token='finish-token-2', seconds=10)),
                                               ensure_ascii=False) + ')')
    QTest.qWait(350)
    assert dialog().property('visible')
    evaluate(online, 'acceptJob(' + json.dumps(running, ensure_ascii=False) + ')')
    QTest.qWait(400)
    assert not dialog().property('visible'), 'new-sheet job did not close the prompt'
    assert not finish_requests(), 'new sheet must not send finish'

    # Ending is requested explicitly; the local status only becomes completed when the job says so.
    evaluate(online, 'acceptJob(' + json.dumps(dict(prompted, end_prompt=dict(token='finish-token-3', seconds=10)),
                                               ensure_ascii=False) + ')')
    QTest.qWait(350)
    assert dialog().property('visible')
    drain()
    click_in(dialog_button('结束本次批阅'))
    assert len(finish_requests()) == 1 and finish_requests()[0][2] == dict(token='finish-token-3', end=True), bridge.requests
    checking = dict(running, message='正在核对答卷并结束本次批阅…', end_prompt=None)
    bridge.reply('POST /api/rpa/finish', checking)
    QTest.qWait(400)
    assert not dialog().property('visible')
    assert evaluate(online, 'running && job.pending'), 'end click alone must not mark the run finished'
    assert evaluate(online, 'status') != '本轮已完成 · 人工确认收尾'

    finished = dict(running, running=False, submitted=3, confirmed=3, pending=False, manual_end=True,
                    message='已结束本次批阅，共纳入统计 3 份。最后一份为人工确认收尾。', end_prompt=None)
    evaluate(online, 'acceptJob(' + json.dumps(finished, ensure_ascii=False) + ')')
    QTest.qWait(450)
    assert not dialog().property('visible'), 'finish dialog still visible after completion'
    assert evaluate(online, 'status') == '本轮已完成 · 人工确认收尾', evaluate(online, 'status')
    assert '3 / ' not in evaluate(online, 'status')
    assert '人工确认收尾' in (evaluate(online, 'job.message') or '')
    assert win.grabWindow().save(str(shots / 'finish-completed-414.png'))
    print('PASS: continue, late new sheet, end choice, and manual-finish status are consistent', flush=True)

    # The report page shows the manual end separately from ordinary auto-confirmed rows.
    assert evaluate(online, 'monitoring && !running'), 'finished-run summary was not shown'
    evaluate(online, 'leaveResults(true)')
    QTest.qWait(150)
    for _ in range(150):
        QTest.qWait(20)
        reports = find('pane2').property('item')
        if reports:
            break
    assert reports is not None, ('report page failed to load', evaluate(online, 'status'), state.property('page'))
    runs = [dict(id=42, started=1797354237.0, grade='高一', subject='地理', question_type='解答题',
                 full=20, batch_limit=None, state='completed')]
    detail = dict(run=runs[0], page=1, pages=1, last_recognized=3,
                  stats=dict(total=3, unconfirmed=0, confirmed=3, manual_end=1, average=9.33, highest=20, lowest=0),
                  scores=[dict(number=1, score=20, confidence=.98, blank=0, reviewed=0, confirmed=1, manual_end=0, parts=[]),
                          dict(number=2, score=8, confidence=.95, blank=0, reviewed=0, confirmed=1, manual_end=0, parts=[]),
                          dict(number=3, score=0, confidence=.97, blank=0, reviewed=0, confirmed=1, manual_end=1, parts=[])])
    bridge.reply('GET /api/rpa/reports', runs)
    bridge.reply('GET /api/rpa/reports/42?page=1', detail)
    QTest.qWait(250)
    text = ' | '.join(x.property('text') or '' for x in tree(reports) if x.isVisible())
    assert '人工确认收尾' in text and '1 份人工确认收尾' in text, text
    assert '待核对' not in text and '3' in text
    assert win.grabWindow().save(str(shots / 'finish-report-414.png'))
    print('PASS: online report separates manual finish confirmation and counts all three scores', flush=True)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        run(tmp)
