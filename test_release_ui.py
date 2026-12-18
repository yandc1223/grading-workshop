"""Offscreen mouse/key release checks with an isolated grader and no live submissions."""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from PySide6.QtCore import QObject, QSettings, QTimer, Qt, qInstallMessageHandler
from PySide6.QtGui import QFontDatabase
from PySide6.QtQml import QQmlEngine, QQmlExpression
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pymupdf
import main

sandbox = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(GRADER_DATA_DIR=sandbox.name, GRADER_PORT='0', GRADER_MOCK='1',
                  QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', QT_QPA_FONTDIR=sandbox.name)
for f in ('msyh.ttc', 'msyhbd.ttc', 'segoeui.ttf', 'seguisym.ttf'):
    shutil.copyfile('C:/Windows/Fonts/' + f, sandbox.name + '/' + f)
QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, sandbox.name)
exec_app = QApplication.exec
warnings = []


class TestApp(QApplication):
    def __init__(self, *args):
        super().__init__(*args)
        for file in ('msyh.ttc', 'msyhbd.ttc'):
            QFontDatabase.addApplicationFont(str(Path(sandbox.name) / file))


main.QApplication = TestApp


def log(kind, ctx, text):
    if 'qml:' in text and not ('Error transferring' in text or 'Cannot open: http' in text):
        warnings.append(text)
        print(text[:350], flush=True)


qInstallMessageHandler(log)


def run():
    win = next(w for w in QApplication.topLevelWindows() if isinstance(w, QQuickWindow))
    ctx = QQmlEngine.contextForObject(win)
    state = ctx.contextProperty('ui')
    root = win.contentItem()
    clicked = []

    def tree(x):
        yield x
        for child in x.childItems():
            yield from tree(child)

    def named(name):
        return next(x for x in tree(root) if x.objectName() == name)

    def expr(script, scope=win):
        e = QQmlExpression(ctx, scope, script)
        value = e.evaluate()
        assert not e.hasError(), e.error().toString()
        return value[0] if isinstance(value, tuple) else value

    def btn(label, parent=None):
        matches = [x for x in tree(parent or root) if x.isVisible() and x.property('text') == label
                   and x.metaObject().indexOfSignal('clicked()') >= 0]
        assert matches, ('missing', label)
        return matches[-1]

    def click(item):
        assert item.isEnabled() and item.isVisible(), ('disabled', item.property('text'))
        pt = item.mapToItem(root, item.width()/2, item.height()/2).toPoint()
        assert 0 <= pt.x() < win.width() and 0 <= pt.y() < win.height(), (item.property('text'),pt)
        QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, pt)
        clicked.append(item.property('text') or item.objectName())

    def hit(label, parent=None):
        click(btn(label, parent))

    def enter(item, text):
        click(item)
        QTest.keyClick(win, Qt.Key_A, Qt.ControlModifier)
        for ch in text:
            QTest.keyClick(win, ord(ch))

    def center(item):
        return item.mapToItem(root, item.width()/2, item.height()/2)

    def reveal(item, scroll):
        top = item.mapToItem(scroll, 0, 0).y()
        bottom = top + item.height()
        delta = min(0, top - 4) + max(0, bottom - scroll.height() + 4)
        if abs(delta) > .5:
            expr(f'contentItem.contentY = Math.max(0, Math.min(contentItem.contentHeight - contentItem.height, '
                 f'contentItem.contentY + ({delta})))', scroll)
        yield 100

    def next_choice(item):
        click(item)
        yield 190
        assert expr('popup.visible', item)
        QTest.keyClick(win, Qt.Key_Down)
        QTest.keyClick(win, Qt.Key_Return)
        yield 280
        assert not expr('popup.visible', item)

    def steps():
        yield 3200
        online = named('pane0').property('item')
        assert expr('!!menu.current', online)
        original = state.property('dark')
        for expected in (not original, original):
            click(named('themeButton')); yield 350
            assert state.property('dark') == expected
        hit('＋ 新题'); yield 700
        assert expr('menu.questions.length', online) == 2
        hit('删除'); yield 360
        hit('取消'); yield 330
        assert expr('menu.questions.length', online) == 2
        hit('删除'); yield 350
        hit('删除题目'); yield 700
        assert expr('menu.questions.length', online) == 1
        for label in ('截图导入', 'AI 对话修改评分规则', '批量设置'):
            hit(label); yield 500
            hit('取消' if label == '批量设置' else '关闭'); yield 350
        for name in ('onlineMaterialToggle', 'onlineRuleExpand'):
            for checked in (True, False):
                click(named(name)); yield 350
                assert named(name).property('checked') == checked
        for label, index in [('本地阅卷',1), ('模型设置',3), ('统计报告',2), ('网阅模式',0), ('本地阅卷',1)]:
            hit(label, named('navigationRail')); yield 850
            assert state.property('page') == index and named('pane'+str(index)).property('item').isVisible(), label
        desk = named('pane1').property('item')
        assert not btn('＋ 添加').isEnabled()
        hit('＋ 新建'); yield 400
        for char in '123':
            QTest.keyClick(win, ord(char))
        yield 180
        hit('创建项目'); yield 1100
        assert expr('project.name', desk) == '123'
        click(named('localProjectSettings')); yield 400
        hit('保存'); yield 850
        assert expr('project.name', desk) == '123'
        type_field = next(x for x in tree(desk) if x.isVisible() and x.property('editable') and x.property('editText') is not None)
        click(type_field); yield 150
        QTest.keyClick(win, Qt.Key_A, Qt.ControlModifier)
        QTest.keyClick(win, Qt.Key_X); yield 1050
        assert expr('question.question_type.toLowerCase() === "x" && !dirty && !errorText', desk)
        hit('＋ 添加'); yield 1100
        assert expr('project.questions.length === 2 && !errorText && !dirty', desk), expr('errorText', desk)
        hit('删除', desk); yield 350
        hit('确认'); yield 850
        assert expr('project.questions.length', desk) == 1
        for label in ('截图导入','AI 对话修改评分规则'):
            hit(label); yield 400
            hit('关闭'); yield 350
        for label in ('展开题干与答案', '收起题干与答案', '规则补充', '规则补充'):
            hit(label); yield 300
        type_field.setProperty('editText', '选择题（填涂型）'); yield 850
        options, style, direction, group, policy = [named('localBubble'+suffix) for suffix in
                                                    ('Options','Style','Direction','Group','Policy')]
        key = named('localBubbleKey')
        scroll = named('localQuestionScroll')
        rubric = next(x for x in tree(desk) if x.property('fieldKey') == 'rubric')
        original_width = win.width()
        win.setWidth(win.minimumWidth()); yield 350
        line1 = [center(x) for x in (options,style,direction)]
        line2 = [center(x) for x in (group,policy)]
        expand, importing = btn('展开答案'), btn('导入答案')
        assert abs(line1[0].y()-line1[1].y()) < 1 and abs(line1[1].y()-line1[2].y()) < 1
        assert line1[0].x() < line1[1].x() < line1[2].x()
        assert abs(line2[0].y()-line2[1].y()) < 1 and line2[0].x() < line2[1].x()
        assert line1[0].y() < line2[0].y() < center(expand).y() < center(rubric).y()
        assert abs(center(expand).y()-center(importing).y()) < 1 and center(expand).x() < center(importing).x()
        if out := os.environ.get('GRADER_TEST_PREVIEW'):
            assert win.grabWindow().save(str(Path(out) / f'local-bubble-{os.environ.get("QT_SCALE_FACTOR", "1")}.png'))
        right_edges = [control.mapToItem(scroll, control.width(), 0).x() for control in (importing, policy)]
        assert abs(right_edges[0] - right_edges[1]) < 2, right_edges
        for control in (options,style,direction,group,policy,expand,importing):
            edge = control.mapToItem(scroll, control.width(), control.height())
            assert 0 <= edge.x() <= scroll.width() and 0 <= edge.y() <= scroll.height(), edge
        assert not key.isVisible() and not any(
            x.isVisible() and x.property('text') in ('尚未录入答案','录入答案','展开题干与答案') for x in tree(desk))
        win.setWidth(original_width); yield 350
        enter(options, '5'); enter(group, '8'); yield 850
        assert expr('question.bubble.option_count === 5 && question.bubble.group_size === 8 && !dirty', desk)
        for item in (style, direction, policy):
            yield from next_choice(item)
        yield 550
        assert expr('question.bubble.style === "closed" && question.bubble.layout === "vertical" && question.bubble.policy === "fixed_3" && !dirty', desk)
        hit('导入答案'); yield 350
        hit('关闭'); yield 350
        count = next(x for x in tree(desk) if x.property('fieldKey') == 'sub_count')
        original_count = count.property('text')
        enter(count, '2'); yield 700
        hit('展开答案'); yield 350
        assert key.isVisible() and not btn('写入评分规则').isEnabled()
        assert not any(x.property('text') == '校验并预览' for x in tree(desk) if x.isVisible())
        assert not any(x.objectName() == 'localBubbleKeyPreview' for x in tree(desk))
        yield from reveal(key, scroll)
        enter(key, 'A'); yield 200
        assert btn('写入评分规则').isEnabled()
        yield from reveal(btn('写入评分规则'), scroll)
        hit('写入评分规则')
        for _ in range(40):
            yield 100
            if expr('!busy', desk):
                break
        assert expr('!question.bubble.answer_key && !busy', desk), expr('JSON.stringify(question.bubble)', desk)
        yield from reveal(key, scroll)
        enter(key, 'A, EC'); yield 200
        yield from reveal(btn('写入评分规则'), scroll)
        hit('写入评分规则')
        for _ in range(40):
            yield 100
            if expr('question.bubble.answer_key === "A, CE" && !busy', desk):
                break
        assert expr('question.bubble.answer_key === "A, CE" && !busy && !dirty', desk), expr('JSON.stringify(question.bubble)', desk)
        assert key.property('text') == 'A, CE'
        assert expr('question.rubric.includes("共 2 小题") && question.rubric.includes("少选得 3 分") '
                    '&& question.rubric.includes("2. CE")', desk), expr('question.rubric', desk)
        yield from reveal(btn('收起答案'), scroll)
        hit('收起答案'); yield 250
        assert not key.isVisible()
        expr('contentItem.contentY = 0', scroll); yield 250
        type_field.setProperty('editText', 'x'); enter(count, original_count); yield 850
        assert not options.isVisible() and btn('展开题干与答案').isVisible()
        path = Path(sandbox.name) / 'sample.pdf'
        with pymupdf.open() as pdf:
            for _ in range(2):
                pdf.new_page().insert_text((100,100), 'Test answer 3+4=7')
            pdf.save(path)
        expr('upload("cards",[' + json.dumps(str(path)) + '])', desk); yield 1800
        assert expr('hasPaper && project.page_count === 2', desk)
        hit('›'); yield 350
        assert expr('page', desk) == 1
        hit('‹'); yield 350
        assert expr('page', desk) == 0
        hit('＋'); yield 240
        hit('125%'); yield 300
        hit('框选作答区'); yield 250
        drag = named('answerRegionDrag')
        assert drag.isVisible() and drag.isEnabled()
        def draw():
            start = drag.mapToItem(root, drag.width()*.1, drag.height()*.05).toPoint()
            end = drag.mapToItem(root, drag.width()*.85, drag.height()*.4).toPoint()
            QTest.mousePress(win, Qt.LeftButton, Qt.NoModifier, start)
            QTest.mouseMove(win, end, 80)
            QTest.mouseRelease(win, Qt.LeftButton, Qt.NoModifier, end)
        for undo in ('撤销', '清除本页', None):
            draw(); yield 300
            assert expr('question.regions.length',desk) == 1
            assert btn('试运行当前页').isEnabled()
            if undo:
                hit(undo); yield 300
                assert expr('question.regions.length', desk) == 0 and not btn('试运行当前页').isEnabled()
        hit('完成框选', btn('撤销').parentItem()); yield 650
        scroll = named('localQuestionScroll')
        expr('contentItem.contentY = Math.max(0,contentItem.contentHeight-contentItem.height)',scroll); yield 250
        hit('启用双评'); yield 200
        assert desk.property('doublePass')
        hit('启用双评'); yield 200
        assert not desk.property('doublePass')
        hit('试运行当前页'); yield 1500
        hit('关闭'); yield 350
        # 4.1.8 起写入标准答案会同时写入评分规则；这里清空它，保留「没有规则不能出分」的检查。
        note = next(x for x in tree(desk) if x.property('fieldKey') == 'rubric')
        note.setProperty('text', ''); yield 1000
        assert expr('!question.rubric && !dirty && !busy', desk)
        hit('开始批量自动阅卷'); yield 350
        hit('确认'); yield 700
        assert expr('!running && !job.done',desk), 'empty rubric must not produce scores'
        note = next(x for x in tree(desk) if x.property('fieldKey') == 'rubric')
        note.setProperty('text','答出 7 得 10 分，否则 0 分。'); yield 1000
        assert expr('!!question.rubric && !dirty && !errorText', desk)
        hit('开始批量自动阅卷'); yield 350
        hit('确认'); yield 3000
        assert expr('!running && job.done === 2 && !job.failed',desk), expr('JSON.stringify(job)',desk)
        hit('成绩统计 →'); yield 900
        assert state.property('page') == 2 and not state.property('onlineReport')
        assert btn('成绩 Excel').isEnabled() and btn('留痕 PDF').isEnabled()
        for label in ('网阅统计', '刷新', '本地统计', '刷新'):
            hit(label); yield 500
            if label != '刷新':
                assert state.property('onlineReport') == (label == '网阅统计')
        hit('模型设置', named('navigationRail')); yield 700
        settings = named('pane3').property('item')
        hit('重新读取'); yield 550
        assert expr('loaded && !busy', settings)
        hit('测试连接'); yield 700
        assert expr('!testing && !success && !!result', settings)
        hit('保存并启用'); yield 650
        assert expr('!busy && !!activeId', settings)
        hit('网阅模式', named('navigationRail')); yield 600
        assert state.property('page') == 0 and win.width() == 394
        fields = [x for x in named('onlineQuestionFields').childItems() if x.property('editable')]
        assert len(fields) == 3
        click(fields[2]); yield 150
        QTest.keyClick(win, Qt.Key_A, Qt.ControlModifier)
        QTest.keyClick(win, Qt.Key_Z); yield 150
        assert fields[2].property('editText').lower() == 'z', ('editable question type',fields[2].property('editText'))
        yield 1100
        assert expr('!dirty && !saving', online)
        arrow = fields[2].mapToItem(root, fields[2].width()-12, fields[2].height()/2).toPoint()
        QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, arrow); yield 350
        assert expr('popup.visible', fields[2])
        QTest.keyClick(win, Qt.Key_Down); QTest.keyClick(win, Qt.Key_Return); yield 350
        assert not expr('popup.visible', fields[2]) and fields[2].property('editText').lower() != 'z'
        assert not warnings, warnings[:4]
        print('PASS: %d mouse interactions, navigation, editing, dialogs, project, PDF, reports, settings' % len(clicked), flush=True)

    it = steps()
    def tick():
        try:
            QTimer.singleShot(next(it), tick)
        except StopIteration:
            QApplication.exit(0)
        except Exception:
            import traceback
            traceback.print_exc()
            print('Last interactions:',clicked[-6:], flush=True)
            QApplication.exit(1)
    QTimer.singleShot(0,tick)
    QTimer.singleShot(80000,lambda: QApplication.exit(9))
    return exec_app()


QApplication.exec = staticmethod(run)
sys.exit(main.main())
