"""Keep online controls visible after clearing regions and changing output mode."""
import json
import os, sys, tempfile
from pathlib import Path
from PySide6.QtCore import QObject, QTimer, QSettings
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

LONG_RULES = "\\n".join([
    "第(1)题（共8分）",
    "第1空（2分）：答“太阳辐射”得2分；答错或空白得0分。",
    "第2空（2分）：答“地面辐射”得2分；答错或空白得0分。",
    "第3空（2分）：答“大气逆辐射”得2分；答错或空白得0分。",
    "第4空（2分）：答“C、B、A”得2分；顺序错误、答错或空白得0分。",
    "",
    "第(2)题（2分）",
    "答“B”得2分；答错或空白得0分。",
    "第(3)题（2分）",
    "答“C”得2分；答错或空白得0分。",
    "第(4)题（4分）",
    "判断晴天得2分；答出云层薄、白天削弱弱、夜晚保温弱各得1分。",
])


def run():
    win = next(w for w in QApplication.topLevelWindows() if isinstance(w, QQuickWindow))
    ctx = QQmlEngine.contextForObject(win)

    def tree(item):
        yield item
        for child in item.childItems():
            yield from tree(child)

    def lookup(name):
        return next(x for x in tree(win.contentItem()) if x.objectName() == name)

    def evaluate(script, scope):
        e = QQmlExpression(ctx, scope, script)
        value = e.evaluate()
        if e.hasError():
            raise AssertionError(e.error().toString())
        return value[0] if isinstance(value, tuple) else value

    def check_first_screen(state, *, collapsed=True):
        viewport = lookup('onlineSetupViewport')
        content = viewport.property('contentHeight')
        height = viewport.height()
        print(f'{state}: editor {content}/{height}', flush=True)
        if collapsed:
            assert content <= height + 1, ('setup area overflows the window', content, height)
        for name in ('onlineRegionBar', 'onlineRegionActions', 'onlineBatchBar', 'onlineActionBar'):
            row = lookup(name)
            top = row.mapToItem(win.contentItem(), 0, 0).y()
            bottom = row.mapToItem(win.contentItem(), 0, row.height()).y()
            assert row.isVisible() and height <= top < bottom <= win.height(), (name, top, bottom, win.height())

    def steps():
        yield 2900
        p = lookup('pane0').property('item')
        # 已框选 + 长评分规则，就是用户截图里的真实情形。
        evaluate('capture = {id:"mock", title:"从一教育 | 努力阅卷中 - Google Chrome", '
                 'marks:{answer:[0,0,12,12], score:[44,55], submit:[22,44]}}', p)
        # 用页面自带的接口写入长评分规则，模拟真实情形。
        evaluate('setRules(%s)' % json.dumps(LONG_RULES.replace('\\n', '\n'), ensure_ascii=False), p)
        yield 1400
        check_first_screen('marked')
        assert win.grabWindow().save(str(out / 'online-long-rules.png'))
        evaluate('click()', lookup('onlineClearRegion'))
        yield 400
        assert not evaluate('!!capture.id', p)
        check_first_screen('cleared')
        assert win.grabWindow().save(str(out / 'online-cleared-rules.png'))
        lookup('onlineMaterialToggle').setProperty('checked', True)
        yield 350
        check_first_screen('expanded', collapsed=False)
        lookup('onlineMaterialToggle').setProperty('checked', False)
        yield 300
        check_first_screen('collapsed again')

        popup = p.findChild(QObject, 'onlineBatchOptions')
        assert popup is not None
        evaluate('showSettings({score_mode:"total", output_method:"field", key:"enter", limit:5,wait_seconds:1,limit_enabled:false,double_pass:false})', popup)
        yield 350
        method, submit = lookup('onlineScoreOutput'), lookup('onlineSubmitMethod')
        assert submit.property('currentText') == '按回车'
        evaluate('currentIndex = 1; activated(1)', method)
        assert submit.property('currentText') == '平台自动提交'
        save = next(x for x in tree(win.contentItem()) if x.isVisible() and x.property('text') == '保存设置')
        evaluate('click()', save)
        yield 550
        assert evaluate('options.output_method === "buttons" && options.key === "auto"', p)
        check_first_screen('button mode')
        evaluate('showSettings({score_mode:"total", output_method:"buttons", key:"button_enter", limit:5,wait_seconds:1,limit_enabled:false,double_pass:false})', popup)
        yield 350
        assert submit.property('currentText') == '点击提交后回车', 'reopening must preserve explicitly saved choices'
        evaluate('close()', popup)
        print('PASS: clear capture, pinned controls, and button-mode submit defaults', flush=True)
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
    QTimer.singleShot(25000, lambda: QApplication.exit(9))
    return exec_app()


QApplication.exec = staticmethod(run)
sys.exit(main.main())
