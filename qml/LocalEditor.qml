import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs

Panel {
    id: editor
    objectName: 'localEditor'
    required property var host
    readonly property var q: host.question
    property bool loading: true
    property string loadedQuestionId: ''
    property string loadedAnswerKey: ''
    readonly property bool bubble: typePick.editText === '选择题（填涂型）'
    // 选择题（填涂型）比主观题多出填涂设置。按可用高度收缩评分规则框，
    // 把「开始阅卷」的按钮留在首屏；空间富余时仍撑回完整高度。
    property real fitShrink: 0
    readonly property int wantedRubricHeight: 150
    readonly property int rubricMinHeight: bubble ? 28 : 56
    readonly property int rubricShrinkLimit: wantedRubricHeight - rubricMinHeight
    function fitRules() {
        if (!scroll.height || !editor.q) return
        const shortfall = scroll.contentHeight - scroll.height
        const fit = Math.max(0, Math.min(rubricShrinkLimit, Math.round(fitShrink + shortfall)))
        if (fit !== fitShrink) fitShrink = fit
    }
    Timer { id: fitTimer; interval: 40; onTriggered: editor.fitRules() }
    readonly property var policies: ['fixed_1','fixed_2','fixed_3','fixed_4','fixed_5','zero','half','half_up','half_down','ratio','ratio_up','ratio_down','ignore_extra_ratio','ignore_extra_half']
    function fill() {
        loading = true
        identify.checked = host.project.identify_student !== false
        const id = q?.id || ''
        const b = q?.bubble || {}
        const key = b.answer_key || ''
        if (id !== loadedQuestionId) materials.checked = false
        if (id !== loadedQuestionId || key !== loadedAnswerKey) keyInput.text = key
        loadedQuestionId = id
        loadedAnswerKey = key
        if (!q) { loading = false; return }
        titleEdit.text = q.title || ''
        typePick.editText = q.question_type || host.project.question_type
        number.text = String(q.index); sub.text = String(q.sub_count); full.text = String(q.full_score); step.text = String(q.step)
        prompt.text = q.prompt || ''; reference.text = q.reference || ''; rubric.text = q.rubric || ''; extra.text = q.extra || ''
        anchorsEdit.text = (q.anchors || []).map(a => a.score + ' | ' + a.text).join('\n')
        options.text = String(b.option_count || options.fallback)
        group.text = String(b.group_size || group.fallback)
        style.currentIndex = b.style === 'closed' ? 1 : 0
        direction.currentIndex = b.layout === 'vertical' ? 1 : 0
        policy.currentIndex = Math.max(0,policies.indexOf(b.policy || 'fixed_2'))
        weights.text = b.weights || ''
        loading = false
        fitTimer.restart()
    }
    onQChanged: { if (!loading) fill(); fitTimer.restart() }
    onBubbleChanged: fitTimer.restart()
    Component.onCompleted: fill()
    function write(key,value) {
        if (!loading && q && q[key] !== value) {
            q[key] = value
            host.changed()
        }
    }
    function option(key,value) {
        if (!q || loading) return
        const b = Object.assign({},q.bubble || {})
        if (b[key] === value) return
        b[key] = value; write('bubble',b)
    }
    function ruleContext() {
        host.change
        if (!q) return {}
        return Object.assign({},q,{mode:'本地阅卷',project_id:host.project.id,answer_source:host.project.answer_source,grade:host.project.grade,subject:host.project.subject,question_type:q.question_type || host.project.question_type})
    }
    function patch(data) {
        if (!q) return
        for (const key of Object.keys(data)) {
            if (key === 'grade' || key === 'subject') host.project[key] = data[key]
            else if (key !== 'id' && key !== 'mode' && key !== 'project_id') q[key] = data[key]
        }
        fill(); host.changed()
    }
    function uploadRoster(path) {
        if (!q || !path || host.busy) return
        host.afterSave(function() {
            ui.upload(host.path + '/roster', {}, {file: path}, function(data) {
                host.finish()
                host.showInfo('学生名单核对', data.message || ('已读取 ' + (data.roster_count || 0) + ' 人的名单'))
                host.reload()
            }, function(message) { host.fail(message) })
        }, '正在核对 AI 识别的考生姓名…')
    }
    component NumberEdit: Field {
        required property string fieldKey
        property bool integer: false
        Layout.fillWidth: true; Layout.preferredWidth: 1
        validator: RegularExpressionValidator { regularExpression: integer ? /[0-9]{1,4}/ : /[0-9]{1,5}(\.[0-9]{0,4})?/ }
        onTextEdited: if (acceptableInput && Number(text) > 0) editor.write(fieldKey, Number(text))
        onActiveFocusChanged: if (!activeFocus && editor.q && (!acceptableInput || Number(text) <= 0)) text = String(editor.q[fieldKey])
    }
    component BubbleNumber: Field {
        id: input
        required property string fieldKey
        required property int fallback
        required property int minimum
        required property int maximum
        Layout.fillWidth: true
        inputMethodHints: Qt.ImhDigitsOnly
        validator: IntValidator { bottom: input.minimum; top: input.maximum }
        onTextEdited: if (acceptableInput && /^[0-9]+$/.test(text)) editor.option(fieldKey, Number(text))
        onActiveFocusChanged: if (!activeFocus)
            text = String(editor.q?.bubble?.[fieldKey] || fallback)
    }
    component BubbleSetting: ColumnLayout {
        id: setting
        required property string title
        default property alias control: body.data
        Layout.fillWidth: true; spacing: 4
        Caption { text: setting.title }
        ColumnLayout { id: body; Layout.fillWidth: true }
    }
    component Note: ScrollView {
        id: note
        property alias text: area.text
        property alias hint: area.placeholderText
        property string fieldKey
        Layout.fillWidth: true; Layout.preferredHeight: 92; clip: true
        contentWidth: availableWidth
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        Memo {
            id: area; wrapMode: TextEdit.Wrap
            onTextChanged: {
                if (editor.loading || !editor.q) return
                if (note.fieldKey === 'anchors') {
                    const values = []
                    for (const line of text.split('\n')) {
                        const pos = line.indexOf('|')
                        const score = Number(line.slice(0,pos))
                        if (pos > 0 && isFinite(score)) values.push({score:score,text:line.slice(pos+1).trim(),note:''})
                    }
                    editor.write('anchors',values)
                } else editor.write(note.fieldKey,text)
            }
        }
    }
    component Caption: Txt { color: ui.muted; font.pixelSize: 12; Layout.fillWidth: true }
    component Section: ColumnLayout {
        property string title
        property string glyph
        property string note: ''
        default property alias content: inner.data
        // 标题行右侧的按钮槽：规则补充、截图导入、AI 对话修改评分规则放这里，与标题同排。
        property alias actions: headerRow.data
        Layout.fillWidth: true; spacing: editor.bubble ? 5 : 7
        Rectangle { Layout.fillWidth: true; height: 1; color: ui.line; Layout.topMargin: editor.bubble ? 1 : 3 }
        RowLayout {
            id: headerRow
            Layout.fillWidth: true; spacing: 6
            Glyph { glyph: parent.parent.glyph; ink: ui.accent; width: 17; height: 17 }
            Txt { text: parent.parent.title; font.bold: true; font.pixelSize: 15; Layout.fillWidth: !parent.parent.note }
            Txt {
                visible: !!parent.parent.note
                text: parent.parent.note
                color: ui.muted; font.pixelSize: 12
                Layout.fillWidth: true; Layout.minimumWidth: 0
                elide: Text.ElideRight
            }
        }
        ColumnLayout { id: inner; Layout.fillWidth: true; spacing: editor.bubble ? 5 : 7 }
    }
    ColumnLayout {
        anchors.fill: parent; anchors.margins: 13; spacing: 8
        RowLayout {
            Layout.fillWidth: true; spacing: 6
            Glyph { glyph: 'local'; ink: ui.accent; width: 18; height: 18 }
            Txt { text: '题目设置'; font.bold: true; font.pixelSize: 15; Layout.fillWidth: true }
            Btn { text: '＋ 加题'; kind: 'soft'; enabled: host.editable; onClicked: host.addQuestion() }
            Btn { text: '删除'; enabled: host.editable && !!editor.q; onClicked: host.removeQuestion() }
        }
        ColumnLayout {
            visible: !editor.q; Layout.fillHeight: true; Layout.fillWidth: true; spacing: 10
            Item { Layout.fillHeight: true }
            Glyph { Layout.alignment: Qt.AlignHCenter; glyph: 'local'; ink: Qt.alpha(ui.muted,.55); width: 40; height: 40 }
            Txt { Layout.alignment: Qt.AlignHCenter; text: host.ready ? '添加题目后设置评分规则' : '新建或选择项目后编辑题目'; color: ui.muted }
            Btn {
                Layout.alignment: Qt.AlignHCenter; visible: host.ready
                text: '＋ 添加题目'; kind: 'soft'; enabled: host.editable; onClicked: host.addQuestion()
            }
            Item { Layout.fillHeight: true }
        }
        ScrollView {
            id: scroll
            objectName: 'localQuestionScroll'
            visible: !!editor.q; clip: true; Layout.fillWidth: true; Layout.fillHeight: true
            contentWidth: availableWidth; ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            onHeightChanged: fitTimer.restart()
            onContentHeightChanged: fitTimer.restart()
            onVisibleChanged: if (visible) fitTimer.restart()
            ColumnLayout {
                width: scroll.availableWidth - 12; spacing: editor.bubble ? 5 : 8; enabled: host.editable
                GridLayout {
                    Layout.fillWidth: true; columns: 2; columnSpacing: 8; rowSpacing: 4
                    Caption { text: '题目名称' }
                    Caption { text: '题型 · 可自填' }
                    Field { id: titleEdit; Layout.fillWidth: true; Layout.preferredWidth: 1; onTextEdited: editor.write('title',text) }
                    Pick {
                        id: typePick; editable: true; model: host.types
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        onEditTextChanged: if (editText.trim()) editor.write('question_type',editText.trim())
                    }
                }
                GridLayout {
                    Layout.fillWidth: true; columns: 4; columnSpacing: 8; rowSpacing: 4
                    Caption { text: '题号' }
                    Caption { text: '小题数' }
                    Caption { text: '满分' }
                    Caption { text: '分度值' }
                    NumberEdit { id: number; fieldKey: 'index'; integer: true }
                    NumberEdit { id: sub; fieldKey: 'sub_count'; integer: true }
                    NumberEdit { id: full; fieldKey: 'full_score' }
                    NumberEdit { id: step; fieldKey: 'step' }
                }
                ColumnLayout {
                    visible: editor.bubble; Layout.fillWidth: true; spacing: 5
                    RowLayout {
                        Layout.fillWidth: true; spacing: 8
                        BubbleSetting {
                            title: '选择题选项数'; Layout.preferredWidth: 100
                            BubbleNumber { id: options; objectName: 'localBubbleOptions'; fieldKey: 'option_count'; minimum: 2; maximum: 8; fallback: 4 }
                        }
                        BubbleSetting {
                            title: '填涂样式'; Layout.preferredWidth: 145
                            Pick { id: style; objectName: 'localBubbleStyle'; model: ['方括号型','封闭型']; Layout.fillWidth: true; onActivated: i => editor.option('style',i ? 'closed' : 'brackets') }
                        }
                        BubbleSetting {
                            title: '排列方向'; Layout.preferredWidth: 145
                            Pick { id: direction; objectName: 'localBubbleDirection'; model: ['选项横排','选项竖排']; Layout.fillWidth: true; onActivated: i => editor.option('layout',i ? 'vertical' : 'horizontal') }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 8
                        BubbleSetting {
                            title: '每组题数'; Layout.preferredWidth: 85
                            BubbleNumber { id: group; objectName: 'localBubbleGroup'; fieldKey: 'group_size'; minimum: 1; maximum: 100; fallback: 5 }
                        }
                        BubbleSetting {
                            title: '多选题打分'; Layout.preferredWidth: 305
                            Pick {
                                id: policy; objectName: 'localBubblePolicy'; Layout.fillWidth: true
                                model: [1,2,3,4,5].map(n => '错/多选 0 分，少选得 ' + n + ' 分').concat([
                                    '错/多/少选得 0 分','少选得一半','一半上取整','一半下取整','按比例得分',
                                    '按比例上取整','按比例下取整','忽略多选，按比例','忽略多选，得一半'])
                                onActivated: i => editor.option('policy',editor.policies[i])
                            }
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    Btn {
                        id: materials; compact: !editor.bubble; checkable: true
                        Layout.fillWidth: editor.bubble
                        kind: editor.bubble ? 'soft' : 'normal'
                        textAlignment: editor.bubble ? Text.AlignLeft : Text.AlignHCenter
                        text: (checked ? '收起' : '展开') + (editor.bubble ? '答案' : '题干与答案')
                        onCheckedChanged: fitTimer.restart()
                    }
                    Item { visible: !editor.bubble; Layout.fillWidth: true }
                    RuleTools {
                        Layout.fillWidth: false
                        dense: !editor.bubble; part: 'import'; importKind: 'soft'
                        context: chatTools.context; flush: chatTools.flush
                        onUpdated: patch => editor.patch(patch)
                    }
                }
                Note { id: prompt; visible: materials.checked && !editor.bubble; fieldKey: 'prompt'; hint: '题干与材料' }
                Note { id: reference; visible: materials.checked && !editor.bubble; fieldKey: 'reference'; hint: '参考答案' }
                ColumnLayout {
                    id: keyBox
                    visible: materials.checked && editor.bubble; Layout.fillWidth: true; spacing: 7
                    readonly property string endpoint: '/questions/' + (editor.q?.id || '') + '/answer-key/'
                    Caption { text: '标准答案' }
                    ScrollView {
                        Layout.fillWidth: true; Layout.preferredHeight: 82; clip: true; contentWidth: availableWidth
                        Memo {
                            id: keyInput; objectName: 'localBubbleKey'; wrapMode: TextEdit.Wrap
                            placeholderText: '按题号顺序填写，例如 A, B, CD'
                        }
                    }
                    Field { id: weights; Layout.fillWidth: true; placeholderText: '各小题分值（可选），留空均分'; onTextEdited: editor.option('weights',text) }
                    RowLayout {
                        Btn {
                            objectName: 'localBubbleKeyApply'
                            text: '写入评分规则'; compact: true; kind: 'primary'
                            enabled: !!keyInput.text.trim()
                            onClicked: host.action('POST',keyBox.endpoint+'apply',{text:keyInput.text},function(d){
                                keyInput.text = d.answer_key
                                host.reload()
                                ui.toast('已写入答案和评分规则，请核对')
                            })
                        }
                    }
                }
                Section {
                    title: '评分规则'; glyph: 'motion'
                    actions: [
                        Btn {
                            id: advanced; text: '规则补充'; compact: true
                            checkable: true; checked: false
                            onCheckedChanged: fitTimer.restart()
                        },
                        RuleTools {
                            id: chatTools; dense: true; part: "chat"
                            chatLabel: 'AI 对话修改评分规则'
                            context: editor.ruleContext()
                            flush: function(ok,fail) {
                                if (host.busy) return fail('请等待当前操作完成')
                                host.failedSave = fail
                                host.afterSave(function(){ host.finish(); ok() })
                            }
                            onUpdated: patch => editor.patch(patch)
                        }
                    ]
                    Note {
                        id: rubric; fieldKey: 'rubric'; hint: '点「起草评分规则」，把参考答案和给分要求告诉助手。'
                        Layout.preferredHeight: editor.wantedRubricHeight - editor.fitShrink
                        Layout.minimumHeight: editor.rubricMinHeight
                    }
                    Note { id: extra; visible: advanced.checked; fieldKey: 'extra'; hint: '补充评分要求' }
                    Note { id: anchorsEdit; visible: advanced.checked; fieldKey: 'anchors'; hint: '评分样例，每行一条：分数 | 学生答案' }
                }
                Section {
                    title: '区域选择'; glyph: 'local'; note: '框选答题区域'
                    // 按钮与「区域选择」标题同一行，省下的纵向空间留给评分规则框。
                    actions: [
                        Btn {
                            objectName: 'localSelectAnswerRegion'
                            text: host.previewSelecting ? '完成框选' : '框选答案区域'
                            kind: host.previewSelecting ? 'primary' : 'soft'
                            implicitHeight: 44; font.pixelSize: 15
                            Layout.preferredWidth: 150; Layout.minimumWidth: 132
                            enabled: host.editable && host.hasPaper
                            onClicked: host.toggleSelecting()
                        }
                    ]
                }
                Section {
                    title: '开始阅卷'; glyph: 'online'
                    // 用 Flow 而不是 RowLayout：窄窗口下名单按钮自动换行，不会把编辑区撑宽。
                    Flow {
                        Layout.fillWidth: true; spacing: 4
                        component SmallCheckBox: CheckBox {
                            id: control
                            font.pixelSize: 12; implicitHeight: 30
                            indicator: Rectangle {
                                implicitWidth: 17; implicitHeight: 17; radius: 4
                                x: control.leftPadding; anchors.verticalCenter: parent.verticalCenter
                                color: control.checked ? ui.accent : ui.card
                                border.color: control.activeFocus || control.checked ? ui.accent : ui.muted
                                Txt { anchors.centerIn: parent; text: '✓'; visible: control.checked; color: 'white'; font.pixelSize: 13 }
                            }
                        }
                        SmallCheckBox { id: identify; text: '识别考生信息'; onToggled: { host.project.identify_student = checked; host.changed() } }
                        SmallCheckBox { id: twiceBox; text: '启用双评'; checked: host.doublePass; onToggled: host.doublePass = checked }
                        Btn {
                            objectName: 'localRosterUpload'
                            text: '提交学生姓名和学号文件'
                            compact: true; kind: 'soft'; implicitHeight: 30
                            enabled: host.editable
                            onClicked: rosterPicker.open()
                        }
                    }
                    Btn { Layout.fillWidth: true; text: '试运行当前页'; kind: 'soft'; enabled: host.editable && host.hasPaper && !!editor.q && host.change >= 0 && editor.q.regions.length > 0; onClicked: host.trial() }
                    Btn { Layout.fillWidth: true; text: '开始批量自动阅卷'; kind: 'primary'; enabled: host.editable && host.hasPaper && !host.project.blocked_reason; onClicked: host.start(false) }
                    Btn { Layout.fillWidth: true; text: '补批失败项'; enabled: host.editable && host.hasPaper; onClicked: host.start(true) }
                    Btn { Layout.fillWidth: true; visible: host.running; text: '停止批量阅卷'; kind: 'danger'; enabled: !host.busy; onClicked: host.action('POST','/cancel',{},function(){ ui.toast('已请求停止') }) }
                }
            }
        }
    }
    FileDialog {
        id: rosterPicker
        title: '选择学生姓名和学号名单（Excel 或图片）'
        fileMode: FileDialog.OpenFile
        nameFilters: ['学生名单 (*.xlsx *.xlsm *.xls *.csv *.png *.jpg *.jpeg *.bmp *.webp)']
        onAccepted: editor.uploadRoster(ui.file(selectedFiles[0]))
    }
}
