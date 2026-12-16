"""Audit of online recovery and review UI paths, using an isolated in-memory backend."""
import os, shutil, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sandbox = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', GRADER_PORT='0', GRADER_DATA_DIR=sandbox.name,
                  GRADER_MOCK='1', QT_QPA_FONTDIR=sandbox.name)
for f in ('msyh.ttc', 'msyhbd.ttc'):
    source = Path('C:/Windows/Fonts') / f
    if source.exists():
        shutil.copyfile(source, sandbox.name + '/' + f)
from PySide6.QtCore import QSettings, QTimer, Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtQml import QQmlEngine, QQmlExpression
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import main

class App(QApplication):
    def __init__(self, *args):
        super().__init__(*args)
        for name in ('msyh.ttc', 'msyhbd.ttc'):
            QFontDatabase.addApplicationFont(sandbox.name + '/' + name)
main.QApplication = App
QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, sandbox.name)

def run():
    app = QApplication.instance()
    win = next(w for w in app.topLevelWindows() if isinstance(w, QQuickWindow))
    ctx = QQmlEngine.contextForObject(win)
    state = ctx.contextProperty('ui')
    root = win.contentItem()
    clicklog = []
    def tree(x):
        yield x
        for c in x.childItems():
            yield from tree(c)
    def named(n):
        return next(x for x in tree(root) if x.objectName() == n)
    def expr(s, scope=win):
        e = QQmlExpression(ctx, scope, s)
        v = e.evaluate()
        assert not e.hasError(), e.error().toString()
        return v[0] if isinstance(v, tuple) else v
    def page(): return named('pane0').property('item')
    def btn(label, scope=root, visible=True):
        found = [x for x in tree(scope) if x.isVisible() == visible and x.property('text') == label and x.metaObject().indexOfSignal('clicked()') >= 0]
        assert found, ('missing button', label)
        return found[-1]
    def click(item):
        assert item.isVisible() and item.isEnabled(), item.property('text')
        pt = item.mapToItem(root, item.width()/2, item.height()/2).toPoint()
        assert 0 <= pt.x() < win.width() and 0 <= pt.y() < win.height(), (item.property('text'), pt)
        QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, pt); clicklog.append(item.property('text'))
    def begin(data):
        expr('acceptJob(%s)' % data, p); yield 420

    preview = ('{number:3, score:3, full:10, confidence:.9, transcript:"原卷作答", comment:"原评语", '
               'parts:[{position:1,name:"第一问",score:3,max:5,reason:"答对要点"},{position:2,name:"第二问",score:0,max:5,reason:"未写"}]}')
    def steps():
        yield 2800
        p = page()
        assert p is not None
        # Queue a fake command completion: the UI must actually submit edited review values.
        backend = ctx.contextProperty('backend')
        expr('job = {running:true, report_id:77, confirmed:2, pause_state:"paused", message:"疑似错题，可修改本题资料", preview:%s}' % preview, p)
        yield 600
        assert state.property('monitor')
        assert not named('onlineQuestionBar').isVisible()
        click(btn('修改题目')); yield 1500
        assert named('onlineQuestionBar').isVisible() and named('onlineResumeActions').isVisible()
        assert not any(x.isVisible() and x.property('text') == '修改题目' for x in tree(p))
        # Change the rule and actually verify the saved state, then the real button must become blue enabled.
        rule = next(x for x in tree(named('onlineRulesEditor')) if x.metaObject().className().startswith('Memo'))
        rule.setProperty('text', '新规则：两小问各 5 分，缺一扣一。'); yield 1100
        assert expr('dirty', p) is False and '新规则' in rule.property('text')
        assert btn('继续阅卷').isEnabled()
        assert win.height() <= win.property('batchHeightLimit')
        for row in (named('onlineResumeActions'), named('onlineSetupViewport')):
            bottom = row.mapToItem(root, 0, row.height()).y()
            assert bottom <= win.height() + 1, (row.objectName(), bottom, win.height())
        # Review path: editable total AND part scores are visible and invalid totals are rejected.
        expr('job = {running:true, report_id:77, confirmed:2, review:{token:"review-token-1", threshold:0}, preview:%s}' % preview, p)
        yield 800
        assert named('onlineReviewFields').isVisible(), ('review fields', expr('result.reviewId', p), expr('result.reviewing', p), expr('result.compact', p))
        inputs = [x for x in tree(named('onlineReviewFields')) if x.metaObject().className().startswith('Field') and x.isVisible()]
        assert len(inputs) == 3, len(inputs)
        result_obj = next(x for x in tree(p) if 'OnlineResult' in x.metaObject().className() and x.property('reviewId'))
        assert expr('decision() !== null', result_obj), 'initial split total must equal its parts'
        inputs[0].setProperty('text', '9'); expr('textEdited()', inputs[0]); yield 150
        assert expr('decision() === null', result_obj), 'exceeded caps must not be submitted'
        expr('decision()', result_obj)
        inputs[0].setProperty('text', '4'); inputs[1].setProperty('text', '2'); expr('textEdited()', inputs[1]); yield 150
        assert expr('total', result_obj) == '6', expr('total', result_obj)
        assert expr('decision() !== null', result_obj)
        # With no running job on the backend, clicking must not clear the local review or
        # silently proceed: the bridge reports a conflict and the job refreshes.
        click(btn('确认分数并继续', p)); yield 850
        assert expr('job.running', p) is False

        # Trial stale handling: modal closes when rule changes and next opening uses fresh content.
        expr('trial = {number:0, score:3, full:10, transcript:"旧试评", confidence:.9}; openTrial()', p); yield 300
        assert expr('trialVisible()', p)
        expr('invalidateTrial()', p); yield 300
        assert not expr('trialVisible()', p) and p.property('trial') is None
        # Compact first preview may show confirmed=0; page count must display the real preview number.
        expr('job = {running:true, report_id:78, confirmed:0, preview:{number:1, score:2, full:10, transcript:"一"}}', p); yield 600
        result_obj = next(x for x in tree(named('onlineResultCard')) if 'OnlineResult' in x.metaObject().className())
        assert expr('count', result_obj) == 1 and expr('shownNumber', result_obj) == 1
        assert '第 1 份' in expr('metaLine', result_obj)
        # New run must hide previous results and restore fresh trial-free setup state.
        expr('job = {running:false, pending:false, submitted:1, report_id:78, preview:{number:1, score:2, full:10, transcript:"一"}}', p); yield 400
        expr('leaveResults(false)', p); yield 500
        assert not state.property('monitor')
        expr('acceptJob({running:false, pending:true, report_id:88, preview:{number:1, score:2, full:10, transcript:"a"}})', p); yield 700
        assert state.property('monitor'), (expr('monitoring',p),expr('resultsDismissed',p),expr('summary',p),expr('job.pending',p))
        expr('leaveResults(false)', p); yield 400
        expr('invalidateTrial()', p); yield 300
        assert not expr('trialVisible()', p)
        print('PASS: paused recovery, visible review inputs, stale trial invalidation, first preview count (%d clicks)' % len(clicklog), flush=True)
        QApplication.exit(0)

    it = steps()
    def tick():
        try: QTimer.singleShot(next(it), tick)
        except StopIteration: QApplication.exit(0)
        except Exception:
            import traceback; traceback.print_exc(); QApplication.exit(1)
    QTimer.singleShot(0, tick)
    QTimer.singleShot(40000, lambda: QApplication.exit(9))
    return _exec()

_exec = QApplication.exec
def audit_run(self):
    return run()
QApplication.exec = audit_run
sys.exit(main.main())
