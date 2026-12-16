"""Standalone offscreen acceptance test. Only synthetic project data and a mock grader."""
import json
import os
from pathlib import Path
import sys
import tempfile


def run():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.environ.update(GRADER_DATA_DIR=folder, GRADER_PORT='0', GRADER_MOCK='1',
                          QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        import pymupdf
        from PySide6.QtCore import QSettings, QTimer, Qt
        from PySide6.QtQml import QQmlEngine, QQmlExpression
        from PySide6.QtQuick import QQuickWindow
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        import main

        QSettings.setDefaultFormat(QSettings.IniFormat)
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, folder)
        pdf = Path(folder) / 'synthetic.pdf'
        with pymupdf.open() as doc:
            for _ in range(2):
                doc.new_page().insert_text((90, 90), 'Synthetic answer sheet')
            doc.save(pdf)

        def steps():
            win = next(w for w in QApplication.topLevelWindows() if isinstance(w, QQuickWindow))
            root = win.contentItem()
            ctx = QQmlEngine.contextForObject(win)
            failures = []

            def tree(item):
                yield item
                for child in item.childItems():
                    yield from tree(child)

            def named(name):
                return next(x for x in tree(root) if x.objectName() == name)

            def js(code, scope=None):
                e = QQmlExpression(ctx, scope or desk, code)
                v = e.evaluate()
                assert not e.hasError(), e.error().toString()
                return v[0] if isinstance(v, tuple) else v

            def until(condition):
                for _ in range(240):
                    if condition():
                        return
                    yield 50
                raise AssertionError('Timeout: ' + js('JSON.stringify([activity,errorText,busy,saving,dirty])'))

            def click(text, occurrence=-1):
                matches = [x for x in tree(root) if x.isVisible() and x.property('text') == text
                           and x.metaObject().indexOfSignal('clicked()') >= 0]
                assert matches, text
                item = matches[occurrence]
                assert item.isEnabled(), text
                pos = item.mapToItem(root, item.width()/2, item.height()/2).toPoint()
                QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, pos)

            def draw(end=.4):
                a = drag.mapToItem(root, drag.width()*.7, drag.height()*end).toPoint()
                b = drag.mapToItem(root, drag.width()*.1, drag.height()*.1).toPoint()
                QTest.mousePress(win, Qt.LeftButton, Qt.NoModifier, a)
                QTest.mouseMove(win, b, 35)
                QTest.mouseRelease(win, Qt.LeftButton, Qt.NoModifier, b)

            js('ui.reduced = true; ui.go(1)', win)
            for _ in range(240):
                if named('pane1').property('item') is not None:
                    break
                yield 50
            desk = named('pane1').property('item')
            assert desk is not None, 'Local page did not load'
            yield from until(lambda: not js('busy'))
            yield 150
            click('＋ 新建'); yield 150
            for ch in '123':
                QTest.keyClick(win, ord(ch))
            click('创建项目')
            yield from until(lambda: js('editable && project.name === "123"'))
            js('upload("cards", [' + json.dumps(str(pdf)) + '])')
            drag = named('answerRegionDrag')
            yield from until(lambda: js('editable && project.page_count === 2') and drag.isVisible())
            yield 150
            click('＋ 添加'); yield 100
            assert js('project.questions.length === 2 && qi === 1')
            click('框选作答区'); yield 100
            draw(); draw()
            assert js('question.regions.length === 1 && Math.abs(question.regions[0].w-.6)<.02')
            click('撤销'); assert js('question.regions.length === 0')
            draw(); click('清除本页'); assert js('question.regions.length === 0')
            draw()
            # Keep selection mode active while the job changes to read-only.
            js('job = {running:true}')
            yield 50
            assert js('running && !editable'), js('JSON.stringify(job)')
            draw(.65)
            if js('question.regions.length !== 1 || previewSelecting'):
                failures.append('region drag enabled during grading')
                js('question.regions = question.regions.slice(0,1)')
            js('job = {}')
            # Edit while the previous PUT is in flight, then immediately reload.
            js('question.title="first"; changed(); flush(); question.title="latest"; changed(); reload()')
            yield from until(lambda: js('!busy && !dirty && !saving'))
            assert js('question.title === "latest" && question.regions.length === 1')
            # Lose one acknowledgement, then retry the same snapshot via the real PUT.
            js('question.title="retry"; changed(); flush(); ui.pending[ui.serial][1]("test failure"); delete ui.pending[ui.serial]')
            assert js('dirty && !!errorText && !saving')
            yield 150
            click('重试保存')
            yield from until(lambda: js('!dirty && !saving'))
            if js('!!errorText'):
                failures.append('retry succeeded but error remains visible')
            click('删除'); yield 150
            click('关闭'); yield 150
            assert js('project.questions.length === 2')
            click('删除'); yield 150
            click('确认'); yield 150
            yield from until(lambda: js('editable && project.questions.length === 1'))
            assert js('question.index === 1 && question.regions.length === 0')
            js('question.index=999; changed(); addQuestion()')
            if js('question.index !== 1'):
                failures.append('new question exceeds the accepted index range')
                js('question.index=1; changed()')
            # Multiple additions within a single clock tick must not alias on deletion.
            js('project.questions[0].index=2; changed(); for (let i=0;i<8;i++) addQuestion()')
            if not js('project.questions.every((q,i,a)=>a.findIndex(r=>r.id===q.id)===i)'):
                failures.append('duplicate question IDs on rapid additions')
            js('doublePass=true')
            click('删除', 0); yield 150
            click('确认'); yield 150
            yield from until(lambda: js('!ready && !busy && !projects.length'))
            if js('doublePass || qi !== 0 || !!question'):
                failures.append('last project deletion left stale editor state')
            assert not failures, failures
            print('PASS: project/question CRUD, region drag/undo/clear, read-only job, queued saves, retry and reload')

        def tick():
            try:
                QTimer.singleShot(next(iterator), tick)
            except StopIteration:
                QApplication.exit(0)
            except Exception:
                import traceback
                traceback.print_exc()
                QApplication.exit(1)

        iterator = steps()
        original = QApplication.exec

        def execute(app):
            QTimer.singleShot(800, tick)
            QTimer.singleShot(50000, lambda: QApplication.exit(9))
            return original()

        QApplication.exec = execute
        try:
            return main.main()
        finally:
            QApplication.exec = original


if __name__ == '__main__':
    sys.exit(run())
