"""Offscreen QML acceptance with a manually driven in-memory bridge; no app server."""
import json
import os
from pathlib import Path
import tempfile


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
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    class Bridge(QObject):
        finished = Signal(int, bool, str)

        @Slot(int, str, str, str, str)
        def request(self, ident, method, path, body, files):
            requests.append((method + ' ' + path, ident, json.loads(body)))

        def reply(self, route, data, ok=True):
            match = next((r for r in requests if r[0] == route), None)
            assert match, (route, requests)
            requests.remove(match)
            self.finished.emit(match[1], ok, json.dumps(data) if ok else data)
            return match[2]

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

    def button(label):
        return next(x for x in tree(win.contentItem()) if x.isVisible() and x.property('text') == label
                    and x.metaObject().indexOfSignal('clicked()') >= 0)

    def click(label):
        item = button(label)
        assert item.isEnabled(), label
        pt = item.mapToItem(win.contentItem(), item.width()/2, item.height()/2).toPoint()
        assert 0 < pt.x() < win.width() and 0 < pt.y() < win.height(), (label, pt)
        QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, pt)
        QTest.qWait(40)

    def page(index):
        for _ in range(150):
            QTest.qWait(20)
            obj = find('pane' + str(index)).property('item')
            if obj:
                return obj
        raise AssertionError(('page load timeout', index))

    requests = []
    app = QApplication([])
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
    online = page(0)
    question = dict(grade='高一', subject='数学', question_type='解答题', full_score=10,
                    sub_count=1, step=1, rubric='原规则', bubble={})
    batch = dict(key='enter', output_method='field', score_mode='total', limit_enabled=False,
                 limit=10, wait_seconds=2, double_pass=False)
    config = dict(current='1', questions=[dict(id='1', label='示例')], question=question, batch=batch)
    bridge.reply('GET /api/rpa/config', config)
    bridge.reply('GET /api/rpa/job', dict(running=False))
    QTest.qWait(100)
    click('批量设置')
    evaluate(find('onlineScoreOutput'), 'currentIndex=1; activated(1)')
    assert find('onlineSubmitMethod').property('currentIndex') == 4
    find('onlineSubmitMethod').setProperty('currentIndex', 2)
    click('保存设置')
    saved = dict(batch, output_method='buttons', key='')
    assert bridge.reply('PUT /api/rpa/options', saved) == saved
    QTest.qWait(60)
    click('批量设置')
    assert find('onlineSubmitMethod').property('currentIndex') == 2
    click('取消')
    print('PASS: button output auto default and saved manual submission')

    evaluate(online, 'capture={id:"mock",marks:{answer:[1,2]}}; dryRun()')
    bridge.reply('PUT /api/rpa/question?current=1', {})
    evaluate(state, 'modelChangedByUser()')
    bridge.reply('POST /api/rpa/trial', dict(score=8, full=10, token='stale'))
    assert evaluate(online, 'trial === null && !trialVisible()'), 'stale model trial accepted'
    print('PASS: rejected late trial after model change')

    paused = dict(running=True, report_id=71, pause_state='paused', message='请核对题目')
    evaluate(online, 'job=' + json.dumps(paused))
    QTest.qWait(120)
    assert state.property('monitor') and not find('onlineQuestionBar').isVisible()
    click('修改题目')
    bridge.reply('GET /api/rpa/config', '测试读取失败', ok=False)
    assert not find('onlineQuestionBar').isVisible() and button('修改题目').isEnabled()
    click('修改题目')
    bridge.reply('GET /api/rpa/config', dict(config, question=dict(question, rubric='最新规则', full_score=15)))
    QTest.qWait(100)
    editor = next(x for x in tree(online) if x.metaObject().className().startswith('OnlineEditor'))
    assert evaluate(editor, 'question().rubric==="最新规则" && question().full_score===15'), 'paused editor stale'
    evaluate(online, 'setRules("修正规则")')
    QTest.qWait(40)
    click('保存并继续阅卷')
    assert not any(r[0] == 'POST /api/rpa/pause' for r in requests)
    assert bridge.reply('PUT /api/rpa/question?current=1', {})['rubric'] == '修正规则'
    preview = dict(number=3, score=7, full=15, transcript='示例作答')
    reviewing = dict(running=True, report_id=71, preview=preview, review=dict(token='rev', threshold=80))
    assert bridge.reply('POST /api/rpa/pause', reviewing) == dict(report_id=71, paused=False)
    QTest.qWait(100)
    assert not button('上一份').isEnabled()
    click('确认分数并继续')
    split_preview = dict(preview, number=4, parts=[dict(position=1, score=3, max=5), dict(position=2, score=4, max=10)])
    split_job = dict(reviewing, preview=split_preview, review=dict(token='split', threshold=80))
    assert bridge.reply('POST /api/rpa/review', split_job) == dict(token='rev', score=7, part_scores=None)
    QTest.qWait(100)
    inputs = [x for x in tree(find('onlineReviewFields')) if x.metaObject().className().startswith('Field')]
    assert len(inputs) == 3 and inputs[-1].property('text') == '7'
    evaluate(inputs[0], 'text="9"; textEdited()')
    click('确认分数并继续')
    assert not any(r[0] == 'POST /api/rpa/review' for r in requests)
    evaluate(inputs[0], 'text="2"; textEdited()')
    evaluate(online, 'acceptJob(' + json.dumps(dict(split_job, message='同一份复核刷新')) + ')')
    QTest.qWait(60)
    assert inputs[-1].property('text') == '6'
    click('确认分数并继续')
    pending = dict(running=False, pending=True, report_id=71, preview=dict(preview, comment='长评语\n'*120))
    assert bridge.reply('POST /api/rpa/review', pending) == dict(token='split', score=6, part_scores=[2, 4])
    QTest.qWait(120)
    assert win.height() == win.property('batchHeightLimit')
    pane = find('onlineSetupViewport')
    assert pane.property('contentHeight') > pane.height()
    click('返回题目设置')
    assert not state.property('monitor') and evaluate(online, 'job.pending')
    print('PASS: paused refresh, save then resume, single/split review scores, bounded batch window')

    evaluate(state, 'go(3)')
    settings = page(3)
    model = dict(model='demo', base_url='', api_key='local', concurrency=2, timeout=180, max_tokens=4096, temperature=0.2)
    data = dict(model=model, active_model_profile='demo', model_profiles=[dict(id='demo', model=model, name='demo')], grading=dict(dpi=200))
    bridge.reply('GET /api/settings', data)
    bridge.reply('GET /api/hub/model-choice', dict(authorized=True, models=['vision']))
    QTest.qWait(100)
    name = next(x for x in tree(settings) if x.property('placeholderText') == '留空时使用模型名')
    name.setProperty('text', '保存失败保留草稿')
    click('启用此模型')
    click('先保存并继续')
    bridge.reply('POST /api/settings', '测试保存失败', ok=False)
    assert name.property('text') == '保存失败保留草稿' and not evaluate(settings, 'busy')
    assert not any(r[0] == 'POST /api/hub/model-choice' for r in requests)
    for action in ['先保存并继续', '放弃修改并继续']:
        name.setProperty('text', action)
        click('启用此模型')
        click(action)
        if action == '先保存并继续':
            saved = bridge.reply('POST /api/settings', data)
            assert saved['model_profiles'][0]['name'] == action
        assert not any(r[0] == 'GET /api/settings' for r in requests), 'racing reload'
        assert bridge.reply('POST /api/hub/model-choice', data) == {'model':'vision'}
        QTest.qWait(60)
        while any(r[0] == 'GET /api/hub/model-choice' for r in requests):
            bridge.reply('GET /api/hub/model-choice', dict(authorized=True, models=['vision']))
        assert not evaluate(settings, 'formDirty()')
    print('PASS: save before model switch and discard without concurrent reload')
    evaluate(state, 'go(0)')
    evaluate(online, 'setRules("退出前最后一次修改")')
    assert not win.close() and win.isVisible()
    assert bridge.reply('PUT /api/rpa/question?current=1', {})['rubric'] == '退出前最后一次修改'
    QTest.qWait(100)
    assert not win.isVisible()
    print('PASS: online edit flushed before closing')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        run(tmp)
