"""Offscreen regression for local choice questions: layout, manual re-framing, import labels.

1. 选择题（填涂型）的评分规则框按可用高度收缩，1360×896 窗口下「开始阅卷」的
   全部按钮都在首屏内；切回主观题、放大窗口后会恢复；展开答案后仍可滚动。
2. 自动识别题目信息（AI 框选）保存区域后，点手动框选会先删除 AI 框选（含跨页），
   只保留以前手动框过的区域；之后拖出的框标为「手动框选」。
3. 本地阅卷的「AI 对话」按钮文案为「AI 对话修改评分规则」；选择题的截图导入
   提交按钮为「识别答案并写入评分规则」。
"""
import json
import os
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

sandbox = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(GRADER_DATA_DIR=sandbox.name, GRADER_PORT='0', GRADER_MOCK='1',
                  QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software', QT_QPA_FONTDIR=sandbox.name,
                  QT_SCALE_FACTOR='1', QML_DISABLE_DISK_CACHE='1')
for f in ('msyh.ttc', 'msyhbd.ttc', 'segoeui.ttf', 'seguisym.ttf'):
    shutil.copyfile('C:/Windows/Fonts/' + f, sandbox.name + '/' + f)

from PySide6.QtCore import QObject, QSettings, QTimer, Qt, qInstallMessageHandler
from PySide6.QtGui import QFontDatabase
from PySide6.QtQml import QQmlEngine, QQmlExpression
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pymupdf
import main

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
    origin = ctx.contextProperty('origin')
    root = win.contentItem()

    def tree(x):
        yield x
        for child in x.childItems():
            yield from tree(child)

    def expr(script, scope=win):
        e = QQmlExpression(ctx, scope, script)
        value = e.evaluate()
        assert not e.hasError(), e.error().toString()
        return value[0] if isinstance(value, tuple) else value

    def expr_on(obj, script):
        e = QQmlExpression(QQmlEngine.contextForObject(obj), obj, script)
        value = e.evaluate()
        assert not e.hasError(), e.error().toString()
        return value[0] if isinstance(value, tuple) else value

    def named(name):
        return next(x for x in tree(root) if x.objectName() == name)

    def button(label, parent=None):
        matches = [x for x in tree(parent or root) if x.isVisible() and x.property('text') == label
                   and x.metaObject().indexOfSignal('clicked()') >= 0]
        assert matches, ('missing', label)
        return matches[-1]

    def click(item):
        assert item.isEnabled() and item.isVisible(), ('disabled', item.property('text'))
        pt = item.mapToItem(root, item.width() / 2, item.height() / 2).toPoint()
        assert 0 <= pt.x() < win.width() and 0 <= pt.y() < win.height(), (item.property('text'), pt)
        clicked.append(item.property('text') or item.objectName())
        QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, pt)

    def hit(label, parent=None):
        click(button(label, parent))

    def api(method, path, body=None):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
        request = urllib.request.Request(origin + path, data=data, method=method,
                                         headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode('utf-8'))

    clicked = []

    def steps():
        yield 3200
        state.setProperty('page', 1)
        desk = None
        for _ in range(150):
            yield 100
            desk = named('pane1').property('item')
            if desk is not None:
                break
        assert desk is not None, 'local page did not load'

        project = api('POST', '/api/projects', {'name': '选择题回归', 'grade': '高一', 'subject': '地理',
                                                'question_type': '解答题', 'pages_per_student': 2})
        pid = project['id']
        state.setProperty('projectId', pid)
        for _ in range(80):
            yield 100
            if expr('!busy', desk):
                break
        expr('load("' + pid + '")', desk)
        for _ in range(80):
            yield 100
            if expr('project.id', desk) == pid and expr('!busy', desk):
                break
        assert expr('project.id', desk) == pid and expr('!busy', desk), 'project did not load'

        pdf = Path(sandbox.name) / 'choice-416.pdf'
        with pymupdf.open() as doc:
            for number in (1, 2):
                page = doc.new_page()
                page.insert_text((100, 120), 'Answer sheet page %d' % number)
            doc.save(pdf)
        expr('upload("cards",' + json.dumps([str(pdf)]) + ')', desk)
        for _ in range(100):
            yield 100
            if expr('hasPaper && project.page_count === 2 && !busy', desk):
                break
        assert expr('hasPaper && project.page_count === 2 && !busy', desk), 'paper upload failed'
        assert expr('project.pages_per_student === 2', desk)
        win.setWidth(1360); win.setHeight(896)
        yield 400

        # ---- (1) 选择题布局：评分规则框收缩后，所有按钮都在 1360×896 的首屏内 ----------------
        type_field = next(x for x in tree(desk) if x.isVisible() and x.property('editable')
                          and x.property('editText') is not None)
        type_field.setProperty('editText', '选择题（填涂型）')
        yield 200
        expr("Object.assign(question, {sub_count:25, full_score:50, "
             "step:2, bubble:{option_count:4, policy:'zero', layout:'horizontal', group_size:5}}); changed()", desk)
        for _ in range(60):
            yield 100
            if expr('!dirty && !saving && !busy', desk):
                break
        assert expr('!dirty && !saving && !busy && !errorText', desk), expr('errorText', desk)
        yield 500
        scroll = named('localQuestionScroll')
        rubric = next(x for x in tree(desk) if x.property('fieldKey') == 'rubric')
        assert rubric.isVisible(), 'rubric note is not visible'
        assert 28 <= rubric.height() <= 80, rubric.height()
        assert expr('contentHeight', scroll) <= scroll.height() + .5, (
            expr('contentHeight', scroll), scroll.height())
        assert expr('contentItem.contentY', scroll) == 0
        visible_buttons = [x for x in tree(scroll) if x.isVisible() and x.height() > 0
                           and x.metaObject().indexOfSignal('clicked()') >= 0
                           and (x.property('text') or '').strip()]
        labels = {'展开答案', '导入答案', '规则补充', 'AI 对话修改评分规则', '框选答案区域',
                  '试运行当前页', '开始批量自动阅卷', '补批失败项'}
        seen = {x.property('text') for x in visible_buttons}
        assert labels <= seen, (labels - seen, seen)
        region = next(x for x in tree(desk) if x.objectName() == 'localSelectAnswerRegion')
        assert region.property('text') == '框选答案区域' and region.property('kind') == 'soft'
        assert region.height() >= 44 and region.width() >= 132, (region.width(), region.height())
        roster = next(x for x in tree(desk) if x.objectName() == 'localRosterUpload')
        assert roster.isVisible() and roster.isEnabled()
        assert roster.property('text') == '提交学生姓名和学号文件'
        check = next(x for x in tree(desk) if x.isVisible() and x.property('text') == '识别考生信息')
        assert abs(check.mapToItem(scroll, 0, check.height() / 2).y()
                   - roster.mapToItem(scroll, 0, roster.height() / 2).y()) <= 2
        assert any(x.isVisible() and x.property('text') == '框选答题区域' for x in tree(desk))
        assert not any('一题跨页或分多处作答都适用' in (x.property('text') or '') for x in tree(desk))
        # 区域按钮与「区域选择」标题同一行（垂直中心一致），省下的高度留给评分规则框。
        section_title = next(x for x in tree(desk) if x.isVisible() and x.property('text') == '区域选择'
                             and x.metaObject().indexOfSignal('clicked()') < 0)
        title_cy = section_title.mapToItem(scroll, 0, section_title.height() / 2).y()
        button_cy = region.mapToItem(scroll, 0, region.height() / 2).y()
        assert abs(title_cy - button_cy) <= 1, (title_cy, button_cy)
        assert rubric.height() >= 63, rubric.height()
        for item in visible_buttons:
            top = item.mapToItem(scroll, 0, 0).y()
            bottom = top + item.height()
            assert top >= -0.5 and bottom <= scroll.height() + 0.5, (
                item.property('text'), round(top, 1), round(bottom, 1), scroll.height())
        for section in ('评分规则', '区域选择', '开始阅卷'):
            item = next(x for x in tree(desk) if x.isVisible() and x.property('text') == section)
            assert item.mapToItem(scroll, 0, 0).y() + item.height() <= scroll.height() + 0.5, section

        # 选择题的截图导入入口：按钮文案改为「识别答案并写入评分规则」。
        hit('导入答案')
        yield 400
        assert button('识别答案并写入评分规则').property('text') == '识别答案并写入评分规则'
        hit('关闭')
        yield 400
        if out := os.environ.get('GRADER_TEST_PREVIEW'):
            win.grabWindow().save(out)
            import json as _json
            print('PREVIEW_GEOMETRY ' + _json.dumps({
                'region': [region.x(), region.y(), region.width(), region.height()],
                'kind': region.property('kind'), 'size': [win.width(), win.height()],
                'rubric': rubric.height(), 'content': expr('contentHeight', scroll)}), flush=True)

        # 展开答案后需要滚动（允许），收起后回到首屏、评分规则框恢复。
        hit('展开答案')
        yield 600
        assert named('localBubbleKey').isVisible()
        assert expr('contentHeight', scroll) > scroll.height()
        hit('收起答案')
        yield 600
        assert expr('contentHeight', scroll) <= scroll.height() + .5
        assert 28 <= rubric.height() <= 80, rubric.height()

        # 换成主观题：评分规则框恢复完整高度，开始阅卷仍可见。
        type_field = next(x for x in tree(desk) if x.isVisible() and x.property('editable')
                          and x.property('editText') is not None)
        type_field.setProperty('editText', '解答题')
        for _ in range(60):
            yield 100
            if expr('!dirty && !saving && !busy', desk):
                break
        yield 500
        assert expr('question.question_type', desk) == '解答题'
        assert rubric.height() >= 130, rubric.height()
        assert expr('contentHeight', scroll) <= scroll.height() + .5
        type_field = next(x for x in tree(desk) if x.isVisible() and x.property('editable')
                          and x.property('editText') is not None)
        type_field.setProperty('editText', '选择题（填涂型）')
        for _ in range(60):
            yield 100
            if expr('!dirty && !saving && !busy', desk):
                break
        yield 500
        assert 28 <= rubric.height() <= 80 and expr('contentHeight', scroll) <= scroll.height() + .5

        # 窗口缩小到最小值时允许滚动而不夹碎评分规则框；还原后再次全部可见。
        win.setWidth(944); win.setHeight(650)
        yield 600
        assert rubric.height() >= 28, rubric.height()
        assert expr('contentHeight', scroll) > scroll.height()
        win.setWidth(1360); win.setHeight(896)
        yield 600
        assert expr('contentHeight', scroll) <= scroll.height() + .5
        assert 28 <= rubric.height() <= 80, rubric.height()
        print('PASS: local choice layout keeps every action button in the 1360x896 first screen', flush=True)

        # ---- (2) 自动识别 → 手动框选：先删 AI 框选，再重新框 ----------------------------
        detect = {
            'questions': [{
                'index': 1, 'title': '第1题', 'question_type': '选择题（填涂型）',
                'sub_count': 25, 'full_score': 50, 'sample_page': 0,
                'parts': [
                    {'sample_page': 0, 'region': {'page': 0, 'x': .1, 'y': .55, 'w': .8, 'h': .2}},
                    {'sample_page': 1, 'region': {'page': 1, 'x': .1, 'y': .15, 'w': .8, 'h': .2}},
                ]}],
            'review_hint': '测试识别结果', 'warnings': []}
        review = desk.findChild(QObject, 'localReview')
        assert review is not None, 'localReview dialog missing'
        expr_on(review, 'detect(' + json.dumps(detect, ensure_ascii=False) + ')')
        yield 400
        assert review.property('visible'), 'detect dialog did not open'
        hit('确认保存作答区和题目信息')
        for _ in range(80):
            yield 100
            if expr('question.regions.length', desk) == 2 and expr('!busy && !dirty', desk):
                break
        assert expr('question.regions.length', desk) == 2, expr('question.regions.length', desk)
        assert expr('question.regions.every(r => r.label === "自动识别")', desk)
        assert expr('Object.keys(question.page_regions).length', desk) == 2
        yield 500  # let the dialog finish its exit transition before clicking behind it

        hit('框选作答区')
        yield 400
        assert expr('previewSelecting', desk), 'manual selecting did not start'
        assert expr('question.regions.length', desk) == 0, 'AI regions were not cleared'
        assert expr('Object.keys(question.page_regions).length', desk) == 0
        assert any('已清除 AI 框选' in (x.property('text') or '') for x in tree(root))
        yield 900
        assert expr('!dirty && !saving', desk), 'clearing AI regions was not saved'
        saved = api('GET', '/api/projects/' + pid)['project']['questions'][0]
        assert saved['regions'] == [], saved['regions']

        drag = named('answerRegionDrag')
        assert drag.isVisible() and drag.isEnabled(), 'drag area is not active'
        start = drag.mapToItem(root, drag.width() * .1, drag.height() * .05).toPoint()
        end = drag.mapToItem(root, drag.width() * .85, drag.height() * .4).toPoint()
        QTest.mousePress(win, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(win, end, 80)
        QTest.mouseRelease(win, Qt.LeftButton, Qt.NoModifier, end)
        yield 400
        assert expr('question.regions.length', desk) == 1, expr('question.regions.length', desk)
        assert expr('question.regions[0].label', desk) == '手动框选'
        undo = button('撤销')
        hit('完成框选', undo.parentItem())
        yield 300
        assert not expr('previewSelecting', desk)

        # 再次进入手动框选：只有手动区域时保留，不弹「清除」提示，也不删除已有手动框。
        hit('框选作答区')
        yield 300
        assert expr('previewSelecting', desk) and expr('question.regions.length', desk) == 1
        undo = button('撤销')
        hit('完成框选', undo.parentItem())
        yield 300

        # 混合：旧的手动框 + 新的 AI 框。从右侧「框选答案区域」进入，同样只清理 AI 框。
        expr("question.regions = [question.regions[0], {page:1,x:.1,y:.15,w:.8,h:.2,label:'自动识别'}]; "
             "question.page_regions = {1:{page:1,x:.1,y:.15,w:.8,h:.2,label:'自动识别'}}; "
             "question.template_page = 0; changed()", desk)
        for _ in range(60):
            yield 100
            if expr('!dirty && !saving && !busy', desk):
                break
        yield 500
        assert expr('question.regions.length', desk) == 2
        hit('框选答案区域')
        yield 400
        assert expr('previewSelecting', desk)
        assert expr('question.regions.length', desk) == 1
        assert expr('question.regions[0].label', desk) == '手动框选'
        assert expr('Object.keys(question.page_regions).length', desk) == 0
        undo = button('撤销')
        hit('完成框选', undo.parentItem())
        yield 400
        yield 900
        saved = api('GET', '/api/projects/' + pid)['project']['questions'][0]
        assert len(saved['regions']) == 1 and saved['regions'][0]['label'] == '手动框选', saved['regions']

        # 名单上传：从「开始阅卷」行的按钮进入 uploadRoster，真实走 /roster 路由并显示核对结果。
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.append(['姓名', '学号'])
        sheet.append(['张三', '2025999'])
        xlsx = Path(sandbox.name) / 'roster.xlsx'
        book.save(xlsx)
        expr_on(named('localEditor'), 'uploadRoster(' + json.dumps(str(xlsx)) + ')')
        shown = False
        for _ in range(100):
            yield 100
            if any(x.isVisible() and '已读取 1 人的姓名和学号' in (x.property('text') or '') for x in tree(root)):
                shown = True
                break
        assert shown, 'roster upload result was not shown'
        hit('关闭')
        yield 400
        assert not warnings, warnings[:4]
        print('PASS: manual re-framing clears AI regions (both entry points) and keeps manual ones', flush=True)

    it = steps()

    def tick():
        try:
            QTimer.singleShot(next(it), tick)
        except StopIteration:
            QApplication.exit(0)
        except Exception:
            import traceback
            traceback.print_exc()
            print('Last interactions:', clicked[-6:], flush=True)
            QApplication.exit(1)

    QTimer.singleShot(0, tick)
    QTimer.singleShot(90000, lambda: QApplication.exit(9))
    return exec_app()


QApplication.exec = staticmethod(run)
sys.exit(main.main())
