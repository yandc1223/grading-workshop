"""Isolated Qt smoke test. Renders pages without touching the live workstation."""
import os, sys, tempfile
from pathlib import Path
from PySide6.QtCore import QObject, QTimer, QSettings
from PySide6.QtQml import QQmlEngine, QQmlExpression
from PySide6.QtQuick import QQuickWindow
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication
import main

sandbox = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', GRADER_PORT='0',
                  GRADER_DATA_DIR=sandbox.name, QT_QPA_FONTDIR=sandbox.name)
import shutil
for f in ('msyh.ttc', 'msyhbd.ttc', 'segoeui.ttf', 'seguisym.ttf'):
    source = Path('C:/Windows/Fonts') / f
    if source.exists():
        shutil.copyfile(source, sandbox.name + '/' + f)
QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, sandbox.name)
exec_app = QApplication.exec
out = Path(tempfile.gettempdir()) / 'grading-workshop-previews'
out.mkdir(exist_ok=True)


class TestApp(QApplication):
    """离屏环境不自带字体，手动装入系统雅黑，保证截图能看清中文。"""
    def __init__(self, *args):
        super().__init__(*args)
        for name in ('msyh.ttc', 'msyhbd.ttc'):
            QFontDatabase.addApplicationFont('C:/Windows/Fonts/' + name)


main.QApplication = TestApp


def run():
    win = next(w for w in QApplication.topLevelWindows() if isinstance(w, QQuickWindow))
    ctx = QQmlEngine.contextForObject(win)
    state = ctx.contextProperty('ui')

    def expr(s, scope=win):
        e = QQmlExpression(ctx, scope, s)
        v = e.evaluate()
        if e.hasError():
            raise ValueError(e.error().toString())
        return v[0] if isinstance(v, tuple) else v

    def tree(item):
        yield item
        for child in item.childItems():
            yield from tree(child)

    def lookup(name):
        return next(x for x in tree(win.contentItem()) if x.objectName() == name)

    def online():
        return lookup('pane0').property('item')

    def check_layout(strict):
        # 窄窗宽度由窗口自身决定（会随版本调整），这里只要求三段一致。
        assert win.width() == win.minimumWidth() == win.maximumWidth() <= 460, \
            (win.width(), win.minimumWidth(), win.maximumWidth())
        assert win.height() == win.minimumHeight() == win.maximumHeight()
        viewport = lookup('onlineSetupViewport')
        if strict and win.height() >= 600:
            # 允许 6px 的取整误差。
            assert viewport.property('contentHeight') <= viewport.height() + 6, \
                (viewport.property('contentHeight'), viewport.height())
            # 底部留一点余量，避免最后一行贴着窗口边缘被截断。
            assert viewport.property('contentHeight') >= viewport.height() - 40, \
                (viewport.property('contentHeight'), viewport.height())
        # 评分规则框只在题目编辑区内占用空间，不得把外部操作区推走。
        rules = next((x for x in tree(lookup('pane0').property('item'))
                      if x.metaObject().className().startswith('QQuickScrollView')), None)
        if rules is not None:
            assert rules.height() <= viewport.height(), \
                (rules.height(), viewport.height())
        for name in ('QuestionBar', 'QuestionFields', 'MaterialBar', 'RuleBar',
                     'RegionBar', 'RegionActions', 'BatchBar', 'ActionBar'):
            row = lookup('online' + name)
            for item in row.childItems():
                if item.isVisible() and item.width() > 0:
                    assert -.5 <= item.x() and item.x() + item.width() <= row.width() + .5, \
                        (name, item.x(), item.width(), row.width())
        fields = lookup('onlineQuestionFields')
        assert fields.property('columns') == 3
        cells = [x for x in fields.childItems() if x.isVisible() and x.width() > 0]
        rows = {round(x.y()) for x in cells}
        assert len(rows) >= 4, rows
        inputs = [x for x in cells if x.height() >= 24]
        widths = [x.width() for x in inputs]
        assert len(widths) == 6 and max(widths) - min(widths) <= 1, widths
        # 速度选择已从前端移除，后端字段保留。
        assert not any(x.metaObject().className().startswith('QQuickComboBox')
                       for x in lookup('onlineBatchBar').childItems()), 'speed picker still visible'

    def toggle(objectName, value):
        form = next(x for x in tree(online()) if x.metaObject().className().startswith('OnlineEditor'))
        target = next(x for x in tree(form) if x.objectName() == objectName)
        target.setProperty('checked', value)

    def anchors():
        return [round(lookup('online' + n).mapToItem(win.contentItem(), 0, 0).y(), 1)
                for n in ('MaterialBar', 'RuleBar', 'RegionBar', 'RegionActions')]

    def check_no_jump():
        base = anchors()
        toggle('onlineMaterialToggle', True)
        yield 520
        assert anchors()[2] >= base[2], (base, anchors())
        toggle('onlineMaterialToggle', False)
        toggle('onlineRuleExpand', True)
        yield 520
        assert anchors()[2] >= base[2], (base, anchors())
        toggle('onlineRuleExpand', False)
        yield 520
        assert anchors()[2] == base[2], (base, anchors())

    def check_result():
        page = online()
        expr('job = {running:true, confirmed:1, preview:{number:2, score:10, full:20, transcript:"短", comment:""}}', page)
        yield 620
        short = lookup('onlineResultCard').height()
        expr('job = {running:true, confirmed:1, preview:{number:2, score:10, full:20, transcript:"'
             + '很长的解析内容。' * 30 + '", comment:""}}', page)
        yield 620
        tall = lookup('onlineResultCard').height()
        assert tall > short + 20, (short, tall)
        expr('job = {}', page)
        yield 400

    def check_local_chrome():
        """本地页：顶部那栏已删掉，两个勾选框与「开始阅卷」同行，模型名后有连接状态。"""
        page = lookup('pane1').property('item')
        # 用隔离数据目录里真实建一个项目，页面切回本地后会自动加载它。
        expr('ui.call("POST","/api/projects",{name:"布局自检",grade:"高一",subject:"语文"},function(d){ ui.projectId = d.id })')
        yield 900
        expr('ui.go(0)')
        yield 400
        expr('ui.go(1)')
        yield 1600
        page = lookup('pane1').property('item')
        boxes = [x for x in tree(page) if 'CheckBox' in x.metaObject().className()]
        texts = {x.property('text'): x for x in boxes}
        assert '识别考生信息' in texts and '启用双评' in texts, list(texts)
        a, b = texts['识别考生信息'], texts['启用双评']
        assert abs(a.mapToItem(page, 0, a.height() / 2).y() - b.mapToItem(page, 0, b.height() / 2).y()) < 4, 'checkboxes not on one row'
        assert state.property('modelStatus') in ('检测中', '模拟模式', '连接正常', '未匹配', '未连接')
        # 项目名与试卷信息在同一行（用 objectName 定位，避免依赖文案）。
        header_row = [lookup(n) for n in ('paperTitle', 'localProjectSettings', 'paperMeta')]
        ys = {round(x.mapToItem(page, 0, x.height() / 2).y()) for x in header_row}
        assert max(ys) - min(ys) <= 1, ys
        title, settings_btn, meta = header_row
        assert 0 <= settings_btn.x() - (title.x() + title.width()) <= 12
        assert settings_btn.x() + settings_btn.width() <= meta.x()
        buttons = {x.property('text'): x for x in tree(page) if 'Btn' in x.metaObject().className() and x.isVisible()}
        assert all(text in buttons for text in ('① 自动识别题目信息', '② 上传试卷', '③ 上传答案', '③ AI 生成答案'))
        upload, generate = lookup('localUploadAnswers'), lookup('localGenerateAnswers')
        for source, expected in [('', (True, True)), ('document', (True, False)), ('ai', (False, True)), ('', (True, True))]:
            expr(f'project = Object.assign({{}}, project, {{answer_source:"{source}"}})', page)
            assert (upload.isEnabled(), generate.isEnabled()) == expected, source
        for left, right in [('展开题干与答案','截图导入'), ('规则补充','AI 对话')]:
            l, r = buttons[left], buttons[right]
            end = l.mapToItem(page, l.width(), l.height()/2)
            start = r.mapToItem(page, 0, r.height()/2)
            assert end.x() <= start.x() and abs(end.y()-start.y()) < 4, (left, right)
        assert win.grabWindow().save(str(out / f'local-editor-{os.environ.get("QT_SCALE_FACTOR","1").replace(".","_")}.png'))
        # 工具栏里的按钮必须都有可见外框，风格统一。
        for button in [x for x in tree(page) if 'Btn' in x.metaObject().className()]:
            if not button.property('visible') or button.width() <= 0:
                continue
            bg = button.property('background')
            if bg is None:
                continue
            width = expr('background.border.width', button)
            color = expr('background.border.color', button)
            assert width >= 1, ('no border', button.property('text'))
            assert color.alpha() > 0.1, ('transparent border', button.property('text'))
        review = page.findChild(QObject, 'localReview')
        assert review is not None
        expr('detect({questions:[{index:1,parts:[{sample_page:0,region:{x:.1,y:.1,w:.3,h:.4}}]}]})', review)
        yield 360
        reminder = lookup('detectedQuestionReminder')
        assert reminder.isVisible() and '重新框选答题区域' in reminder.property('text')
        expr('close()', review)
        yield 350

    def steps():
        yield 2900
        scale = os.environ.get('QT_SCALE_FACTOR', '1').replace('.', '_')
        for tag, index in [('online', 0), ('marked', 0), ('local', 1), ('reports', 2), ('settings', 3), ('dark', 0)]:
            expr(f'ui.go({index})')
            if tag == 'dark':
                expr('ui.dark=true')
            if tag == 'marked':
                expr('capture = {id:"mock", title:"模拟网阅平台", marks:{answer:[0,0,12,12], score:[44,55], identity:[0,0,12,12], submit:[22,44]}};'
                     ' options = Object.assign({}, options, {key:"", ai_takeover:true})', online())
            yield 950
            loader = lookup('pane' + str(index))
            print(tag, win.width(), win.height(), state.property('modelName'), flush=True)
            assert win.grabWindow().save(str(out / f'{tag}-4.0.2-{scale}.png'))
            assert loader.property('item') is not None, tag
            rail, badge, moon = (lookup(name) for name in ('navigationRail', 'modelConnectionBadge', 'themeButton'))
            assert badge.isVisible() and 0 <= badge.x() - rail.x() - rail.width() <= 8
            assert moon.width() <= 30 and 0 <= win.width() - moon.mapToItem(win.contentItem(), moon.width(), 0).x() <= 9
            if index == 0:
                check_layout(True)
            else:
                assert win.width() >= 944
        expr('ui.dark=false; ui.go(0)')
        yield 700
        expr('ui.go(1)')
        yield 700
        yield from check_local_chrome()
        expr('ui.go(0)')
        yield 500
        yield from check_no_jump()
        yield from check_result()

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
    return exec_app()


QApplication.exec = staticmethod(run)
sys.exit(main.main())
