"""Assert the dropdown popup paints a card background and readable option text."""
import os, sys, tempfile
from pathlib import Path
from PySide6.QtCore import QTimer, QSettings, QMetaObject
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
    state = ctx.contextProperty('ui')

    def tree(item):
        yield item
        for child in item.childItems():
            yield from tree(child)

    def check():
        picks = [x for x in tree(win.contentItem()) if 'Pick' in x.metaObject().className()]
        assert picks, 'no dropdowns on the online page'
        for pick in picks[:4]:
            evaluate(pick, 'popup.open()')
        QTimer.singleShot(500, lambda: verify(picks))

    def evaluate(scope, script):
        e = QQmlExpression(ctx, scope, script)
        value = e.evaluate()
        if e.hasError():
            raise AssertionError(e.error().toString())
        return value[0] if isinstance(value, tuple) else value

    def verify(picks):
        for pick in picks[:4]:
            card = state.property('card')
            color = evaluate(pick, 'popup.background.color')
            width = evaluate(pick, 'popup.background.border.width')
            visible = evaluate(pick, 'popup.visible')
            text = evaluate(pick, 'popup.contentItem.model && popup.contentItem.count')
            assert color == card, (color, card)
            assert width == 1, width
            assert visible, 'popup did not open'
            assert text and text > 0, ('no options', text)
        print('PASS: dropdown popup uses card background + border,', len(picks), 'dropdowns', flush=True)
        QApplication.exit(0)

    QTimer.singleShot(2600, check)
    QTimer.singleShot(6000, lambda: QApplication.exit(4))
    return exec_app()

QApplication.exec = staticmethod(run)
sys.exit(main.main())
