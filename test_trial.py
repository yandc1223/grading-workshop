"""Verify the trial popup and the compact in-progress result card."""
import os, sys, tempfile
from pathlib import Path
from PySide6.QtCore import QTimer, QSettings
from PySide6.QtGui import QFontDatabase
from PySide6.QtQml import QQmlEngine, QQmlExpression
from PySide6.QtQuick import QQuickWindow
from PySide6.QtWidgets import QApplication
import main

sandbox = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', GRADER_PORT='0',
                  GRADER_DATA_DIR=sandbox.name, QT_QPA_FONTDIR=sandbox.name)
import shutil
for f in ('msyh.ttc', 'msyhbd.ttc'):
    source = Path('C:/Windows/Fonts') / f
    if source.exists():
        shutil.copyfile(source, sandbox.name + '/' + f)
QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, sandbox.name)
out = Path(tempfile.gettempdir()) / 'grading-workshop-previews'
out.mkdir(parents=True, exist_ok=True)
exec_app = QApplication.exec


class TestApp(QApplication):
    def __init__(self, *args):
        super().__init__(*args)
        for name in ('msyh.ttc', 'msyhbd.ttc'):
            QFontDatabase.addApplicationFont('C:/Windows/Fonts/' + name)


main.QApplication = TestApp


def run():
    win = next(w for w in QApplication.topLevelWindows() if isinstance(w, QQuickWindow))
    ctx = QQmlEngine.contextForObject(win)

    def tree(item):
        yield item
        for child in item.childItems():
            yield from tree(child)

    def lookup(name):
        return next(x for x in tree(win.contentItem()) if x.objectName() == name)

    def page():
        return lookup('pane0').property('item')

    def evaluate(script, scope):
        e = QQmlExpression(ctx, scope, script)
        value = e.evaluate()
        if e.hasError():
            raise AssertionError(e.error().toString())
        return value[0] if isinstance(value, tuple) else value

    def short(script):
        return '很长很长的识别内容。' * 26

    def steps():
        yield 2900
        p = page()
        # 1) 试评结果走弹窗，不再出现在设置区里。
        trial = {'number': 0, 'score': 4, 'full': 20, 'transcript': '太阳辐射 地面辐射', 'comment': '示例评语'}
        # 弹窗是 Overlay 的兄弟节点，不在页面对象里，用整窗作用域按 id 找不到，改用信号触发。
        evaluate('trial = %s' % __import__('json').dumps(trial, ensure_ascii=False), p)
        evaluate('openTrial()', p)
        yield 700
        assert evaluate('trialVisible()', p), 'trial popup did not open'
        assert win.grabWindow().save(str(out / 'online-trial.png'))
        evaluate('closeTrial()', p)
        yield 400
        assert not evaluate('trialVisible()', p), 'trial popup did not close'
        # 2) 批量进行中的结果是小卡片，高度随文本伸缩。
        evaluate('job = {running:true, confirmed:1, preview:{number:2, score:4, full:20, transcript:"短", comment:""}}', p)
        yield 600
        card = lookup('onlineResultCard')
        small = card.height()
        evaluate('job = {running:true, confirmed:1, preview:{number:2, score:4, full:20, transcript:"%s", comment:""}}'
                 % ('很长很长的识别内容。' * 26), p)
        yield 700
        tall = lookup('onlineResultCard').height()
        assert tall > small + 20, (small, tall)
        assert win.grabWindow().save(str(out / 'online-running-card.png'))
        print('PASS: trial popup opens/closes; running card %d -> %d px' % (small, tall), flush=True)
        QApplication.exit(0)

    it = steps()

    def tick():
        try:
            QTimer.singleShot(next(it), tick)
        except StopIteration:
            QApplication.exit(0)
        except Exception:
            import traceback
            traceback.print_exc()
            QApplication.exit(1)

    QTimer.singleShot(0, tick)
    QTimer.singleShot(20000, lambda: QApplication.exit(9))
    return exec_app()


QApplication.exec = staticmethod(run)
sys.exit(main.main())
