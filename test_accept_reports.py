"""Offscreen report edits, polling recovery and close-before-autosave. No server."""
import json
import os
import shutil
import tempfile
from pathlib import Path

sandbox = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
if Path('C:/Windows/Fonts/msyh.ttc').exists():
    shutil.copyfile('C:/Windows/Fonts/msyh.ttc', sandbox.name + '/msyh.ttc')
os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software',
                  QT_QPA_FONTDIR=sandbox.name,
                  GRADER_DATA_DIR=sandbox.name, GRADER_MOCK='1', GRADER_PORT='0')
from PySide6.QtCore import QObject, QSettings, QUrl, Signal, Slot, QElapsedTimer
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent, QQmlExpression, QQmlEngine
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


class Bridge(QObject):
    finished = Signal(int, bool, str)

    def __init__(self):
        super().__init__()
        self.calls = []

    @Slot(int, str, str, str, str)
    def request(self, key, method, path, body, files):
        self.calls.append((key, method, path, json.loads(body)))

    def take(self, method, path):
        wait(lambda: any(c[1:3] == (method, path) for c in self.calls))
        return self.calls.pop(next(i for i, c in enumerate(self.calls) if c[1:3] == (method, path)))

    def reply(self, call, data, ok=True):
        self.finished.emit(call[0], ok, json.dumps(data) if ok else data)


def wait(predicate):
    clock = QElapsedTimer()
    clock.start()
    while not predicate():
        assert clock.elapsed() < 4000, bridge.calls
        QTest.qWait(20)


def js(obj, code):
    e = QQmlExpression(QQmlEngine.contextForObject(obj), obj, code)
    result = e.evaluate()
    assert not e.hasError(), e.error().toString()
    return result[0] if isinstance(result, tuple) else result


def tree(item):
    yield item
    for child in item.childItems():
        yield from tree(child)


def pane(n):
    loader = next(x for x in tree(win.contentItem()) if x.objectName() == 'pane'+str(n))
    wait(lambda: loader.property('item') is not None)
    return loader.property('item')


if __name__ == '__main__':
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, sandbox.name)
    QQuickStyle.setStyle('Basic')
    app = QApplication([])
    app.setOrganizationName('Test')
    app.setApplicationName('Reports')
    bridge = Bridge()
    engine = QQmlApplicationEngine()
    ctx = engine.rootContext()
    ctx.setContextProperty('backend', bridge)
    ctx.setContextProperty('origin', 'http://127.0.0.1:0')
    qml = Path(__file__).resolve().parent / 'qml'
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(qml / 'State.qml')))
    ui = component.create()
    ctx.setContextProperty('ui', ui)
    ui.setProperty('onlineReport', False)
    ui.setProperty('page', 2)
    engine.load(QUrl.fromLocalFile(str(qml / 'Main.qml')))
    win = engine.rootObjects()[0]
    reports = pane(2)
    local = next(x for x in tree(reports) if x.metaObject().className().startswith('ReportLocal'))
    base = '/api/projects/p'
    p = dict(id='p', name='Test', questions=[dict(id='q', index=1, full_score=10, sub_count=2, regions=[])])
    bridge.reply(bridge.take('GET', '/api/projects'), [p])

    def load(running):
        bridge.reply(bridge.take('GET', base), dict(project=p, job=dict(running=running, done=1, total=2)))
        bridge.reply(bridge.take('GET', base+'/results'), [])
        bridge.reply(bridge.take('GET', base+'/summary'), {})

    load(False)
    editor = next(x for x in local.children() if x.metaObject().className().startswith('ReportEditor'))
    for cap in ('5', 'null'):
        js(editor, 'edit(' + json.dumps(p) + ', {index:0}, {id:"r",question_id:"q",question_index:1,score:7,dimensions:'
                  '[{number:1,score:4,max:%s},{number:2,score:3,max:%s}]}, "parts")' % (cap, cap))
        QTest.qWait(300)
        fields = [x for x in tree(win.contentItem()) if x.isVisible() and x.property('placeholderText') == '得分']
        assert [x.property('text') for x in fields] == ['4', '3']
        fields[0].setProperty('text', '6')
        fields[1].setProperty('text', '1')
        js(editor, 'save()')
        if cap == '5':
            assert not editor.property('saving') and '第 1' in editor.property('message')
            fields[0].setProperty('text', '5')
            fields[1].setProperty('text', '2')
            js(editor, 'save()')
        put = bridge.take('PUT', base+'/results/r')
        assert put[3] == dict(recorded_total=7, sub_scores=[5, 2] if cap == '5' else [6, 1])
        assert not win.close() and win.isVisible()
        bridge.reply(put, {})
        load(False)
        QTest.qWait(300)
    js(local, 'job = {running:true, done:0, total:2}')
    bridge.reply(bridge.take('GET', base+'/job'), 'offline', False)
    assert local.property('pollError')
    bridge.reply(bridge.take('GET', base+'/job'), dict(running=True, done=1, total=2))
    assert not local.property('pollError')
    bridge.reply(bridge.take('GET', base+'/job'), dict(running=False))
    load(False)
    assert not local.property('busy') and not local.property('pollError')
    ui.setProperty('page', 1)
    desk = pane(1)
    bridge.reply(bridge.take('GET', '/api/projects'), [p])
    bridge.reply(bridge.take('GET', base), dict(project=p, job={}))
    js(desk, 'question.rubric="last edit"; changed()')
    assert not win.close() and win.isVisible(), 'close discarded pending edits'
    put = bridge.take('PUT', base)
    assert put[3]['questions'][0]['rubric'] == 'last edit'
    assert win.isVisible()
    bridge.reply(put, 'save failed', False)
    QTest.qWait(150)
    assert win.isVisible() and desk.property('dirty')
    back = next(x for x in tree(win.contentItem()) if x.property('text') == '返回编辑' and x.isVisible() and x.metaObject().indexOfSignal('clicked()') >= 0)
    js(back, 'clicked()')
    QTest.qWait(300)
    assert not win.close()
    bridge.reply(bridge.take('PUT', base), {})
    wait(lambda: not win.isVisible())
    print('PASS: report parts, null caps, retry after poll failure, pending save on close')
