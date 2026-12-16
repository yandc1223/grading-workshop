"""Batch-mode chrome: no settings card when paused, no top navigation, card sizes to text."""
import os, sys, tempfile
import json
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
    state = ctx.contextProperty('ui')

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

    def check_fit(footer, *, overflow=False):
        pane = lookup('onlineSetupViewport')
        content = pane.property('contentHeight')
        assert (content > pane.height() + 1) == overflow, (content, pane.height(), win.height())
        actions = lookup(footer)
        assert actions.isVisible() and actions.mapToItem(win.contentItem(), 0, actions.height()).y() <= win.height()
        assert pane.mapToItem(win.contentItem(), 0, pane.height()).y() <= actions.mapToItem(win.contentItem(), 0, 0).y()
        return pane

    def steps():
        yield 2900
        p = page()
        preview = ('number:2, score:8, full:20, confidence:.95, elapsed:2.1, '
                   'transcript:"(1) 阳光 地面辐射 降水 A,C,B\\n(2) B\\n(3) B\\n(4) 晴", '
                   'comment:"第(1)题仅第2空正确"')
        # 1) 运行中：无题目设置、无顶部导航、卡片按内容高。
        evaluate('job = {running:true, confirmed:1, submitted:1, preview:{%s}}' % preview, p)
        yield 800
        assert evaluate('monitoring', p), 'should be in batch mode'
        assert state.property('monitor'), 'top navigation must be hidden during batch'
        # 短内容仍是小窗，状态、文字与按钮全部可见。
        assert win.height() == win.maximumHeight() <= 480, (win.height(), win.maximumHeight())
        short_height = win.height()
        check_fit('onlineRunningActions')
        assert not evaluate('visible', lookup('onlineQuestionBar')), 'settings bar must be hidden while running'
        card = lookup('onlineResultCard')
        # 小卡带翻页行：上一份 / 当前 / 总数 / 下一份 / 收起。
        # 翻页按钮并在标题行里，且「收起」已移除。
        buttons = [x.property('text') for x in tree(card)
                   if 'Btn' in x.metaObject().className() and x.property('text')]
        assert '上一份' in buttons and '下一份' in buttons, buttons
        assert '收起' not in buttons, buttons
        # 置信度等元信息并入第一排下方的一行小字。
        # Txt 是 Label，文本挂在内部 Text 上，这里直接读 OnlineResult 的元信息属性。
        result_obj = next(x for x in tree(card) if 'OnlineResult' in x.metaObject().className())
        meta = result_obj.property('metaLine')
        assert '置信度' in meta and '第 2 份' in meta, meta
        # 总数取本轮已确认份数，至少显示 1。
        assert evaluate('job.confirmed', p) >= 1
        assert win.grabWindow().save(str(out / 'batch-running.png'))
        # 2) 暂停时换成长评语，小窗长高但仍露出底部按钮。
        medium = json.dumps('第（1）题存在遗漏，核对后按步骤给分。\n' * 6 + '评语结束')
        evaluate('job = {running:true, pause_state:"paused", confirmed:1, preview:{%s,comment:%s}}' % (preview, medium), p)
        yield 700
        assert evaluate('paused', p), 'should be paused'
        assert state.property('monitor'), 'navigation must stay hidden when paused'
        assert not evaluate('visible', lookup('onlineQuestionBar')), 'settings must stay hidden when paused'
        assert win.height() > short_height + 50, (win.height(), short_height)
        check_fit('onlineRunningActions')
        assert win.grabWindow().save(str(out / 'batch-paused.png'))
        evaluate('job = {running:true, confirmed:1, preview:{%s}}' % preview, p)
        yield 350
        assert win.height() == short_height, (win.height(), short_height)
        # 3) 停止后仍待确认。极长内容达到上限，且可滚至最后一行。
        ending = '最后一行，完整显示。'
        very_long = json.dumps('请核对原卷作答及对应分值。\n' * 120 + ending)
        evaluate('job = {running:false, pending:true, submitted:2, report_id:7, preview:{%s,comment:%s}}' % (preview, very_long), p)
        yield 700
        assert state.property('monitor'), 'navigation hidden while a submit is pending'
        assert win.height() == win.property('batchHeightLimit'), win.height()
        pane = check_fit('onlineSummaryActions', overflow=True)
        pane.setProperty('contentY', pane.property('contentHeight') - pane.height())
        yield 100
        comment = next(x for x in tree(card) if (x.property('text') or '').endswith(ending))
        assert not comment.property('truncated'), 'comment truncated'
        bottom = comment.mapToItem(pane, 0, comment.height()).y()
        assert 0 < bottom <= pane.height() + 1, (bottom, pane.height())
        assert win.grabWindow().save(str(out / 'batch-pending.png'))
        # 4) 待确认时返回设置，不篡改提交状态。
        evaluate('click()', lookup('onlineBackToSetup'))
        yield 600
        assert not state.property('monitor'), 'navigation should return afterwards'
        assert win.height() == win.property('onlineHeight'), win.height()
        assert evaluate('visible', lookup('onlineQuestionBar')), 'settings should return afterwards'
        assert evaluate('job.pending', p) and evaluate('job.submitted', p) == 2
        # 5) 新批次的末份待核对时，「查看统计」也必须能切页。
        evaluate('acceptJob({running:false, pending:true, report_id:8, preview:{%s}})' % preview, p)
        yield 500
        assert state.property('monitor') and win.height() < 480, win.height()
        check_fit('onlineSummaryActions')
        evaluate('click()', lookup('onlineOpenStats'))
        yield 750
        assert state.property('page') == 2 and state.property('onlineReport') and not state.property('monitor')
        assert evaluate('job.pending', p), 'viewing reports must not resolve an uncertain submission'
        evaluate('go(0)', state)
        yield 500
        assert not state.property('monitor') and lookup('onlineQuestionBar').isVisible()
        print('PASS: adaptive window, long text scroll, pinned actions, and both pending-state buttons', flush=True)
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
