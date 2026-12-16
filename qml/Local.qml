import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs

Item {
    id: desk
    implicitWidth: 900
    implicitHeight: 550
    readonly property string base: '/api/projects'
    readonly property string path: base + '/' + (project.id || '')
    readonly property bool ready: !!project.id
    readonly property bool hasPaper: !!project.paper_file && project.page_count > 0
    readonly property bool running: !!job.running
    readonly property bool editable: ready && !busy && !running
    readonly property var types: ['填空题','解答题','选择题（填涂型）','画图题','阅读理解题','作文题','计算题','证明题','选择题','判断题']
    readonly property string detectionReminder: '请修改题目信息，并核对、重新框选答题区域。'
    property var projects: []
    property var project: ({questions: []})
    property var job: ({})
    property int qi: 0
    property int questionSerial: 0
    property var question: project.questions[qi] || null
    property int page: 0
    property int change: 0
    property int saved: 0
    property bool saving: false
    property bool busy: false
    property string activity: ''
    property var next: null
    property var failedSave: null
    property bool initialized: false
    property bool polling: false
    property bool doublePass: false
    property int attempt: 0
    property string errorText: ''
    readonly property bool dirty: saved !== change
    function clone(value) { return JSON.parse(JSON.stringify(value)) }
    function changed() {
        if (!ready || running) return
        change++
        errorText = ''
        delay.restart()
    }
    // Only one PUT at a time; actions that depend on edits wait for the last snapshot.
    function flush() {
        delay.stop()
        if (saving) return
        if (!dirty) {
            const action = next
            next = null; failedSave = null
            if (action) action()
            return
        }
        const version = change
        errorText = ''
        saving = true
        ui.call('PUT', path, {questions:clone(project.questions),grade:project.grade,subject:project.subject,identify_student:project.identify_student,auto_layout:false}, function() {
            saved = version
            saving = false
            if (next || dirty) flush()
        }, function(message) {
            saving = false
            next = null
            errorText = message
            if (failedSave) { const cb = failedSave; failedSave = null; finish(); cb(message) }
            else fail('保存失败：' + message)
        })
    }
    function afterSave(action, label) {
        if (busy) return
        busy = true
        activity = label || '正在处理…'
        next = action
        flush()
    }
    function finish() { busy = false; activity = '' }
    function fail(message) { finish(); ui.toast(message) }
    function action(method, suffix, data, done, status) {
        afterSave(function() {
            ui.call(method, path + suffix, data, function(value) { finish(); done(value) }, fail)
        }, status)
    }
    function load(id) {
        afterSave(function() {
            ui.call('GET', base, null, function(items) {
                projects = items
                const target = items.find(p => p.id === id) || items[0]
                if (!target) {
                    project = {questions:[]}; job = {}; page = 0; qi = 0
                    doublePass = false; preview.reset(); ui.projectId = ''; finish(); return
                }
                ui.call('GET', base + '/' + target.id, null, function(data) {
                    const same = project.id === target.id
                    const qid = same && question ? question.id : ''
                    project = data.project
                    job = data.job || {}
                    qi = Math.max(0, project.questions.findIndex(q => q.id === qid))
                    page = same ? Math.max(0, Math.min(page, project.page_count - 1)) : 0
                    if (!same) doublePass = false
                    preview.reset()
                    ui.projectId = target.id
                    finish()
                }, fail)
            }, fail)
        }, '正在打开项目…')
    }
    function reload() { load(project.id) }
    // 顶栏的「答题卡分组」与「自动识别题目信息」按钮在这里接到对应流程。
    function pairCards() { action('GET','/pair-cards',null,pairing.begin) }
    function detectAreas() {
        if (!editable || !hasPaper) return
        ui.toast(detectionReminder)
        action('POST','/detect-card?page='+page,{},review.detect,'正在识别样卷…')
    }
    readonly property bool previewSelecting: preview ? preview.selecting : false
    function toggleSelecting() { if (preview) { preview.trial = null; preview.selecting = !preview.selecting } }
    function report() {
        afterSave(function() { finish(); ui.projectId = project.id; ui.onlineReport = false; ui.go(2) })
    }
    function pageUrl(n, dpi) {
        return hasPaper ? ui.image(path + '/page/' + n + '.png?dpi=' + dpi + '&v=' + project.paper_generation + '-' + project.group_version) : ''
    }
    function selectQuestion(n) {
        if (busy) return
        qi = n
        preview.selecting = false
        if (question && question.regions.length && hasPaper) {
            const offset = question.regions[0].page
            const target = page - page % project.pages_per_student + offset
            page = target < project.page_count ? target : offset
        }
    }
    function addQuestion() {
        if (!editable) return
        const list = project.questions.slice()
        let i = list.reduce((m,q) => Math.max(m,q.index),0) + 1
        if (i > 999) {
            i = 1
            while (i <= 999 && list.some(q => q.index === i)) ++i
            if (i > 999) return ui.toast('题号已用完（1–999）')
        }
        const id = 'q_' + Date.now().toString(36) + '_' + (++questionSerial).toString(36)
        list.push({id:id,index:i,title:'第' + i + '题',sub_count:1,full_score:10,step:1,regions:[],anchors:[],bubble:{},page_regions:{}})
        project = Object.assign({}, project, {questions:list})
        selectQuestion(list.length - 1)
        changed()
    }
    function ask(label, message, callback) {
        confirm.title = label; confirmText.text = message; confirm.proceed = callback; confirm.open()
    }
    function showInfo(title, text, image) {
        info.title = title; infoText.text = text
        crop.source = image ? 'data:image/png;base64,' + image : ''
        info.open()
    }
    function removeQuestion() {
        ask('删除题目', '删除「' + question.title + '」及其关联成绩？此操作无法撤销。', function() {
            action('DELETE','/questions/' + question.id, null, reload)
        })
    }
    function newProject() { settings.edit(false) }
    function openSettings() { settings.edit(true) }
    function removeProject() {
        ask('删除项目', '将永久删除「' + project.name + '」及其答题卡和成绩，确认继续？', function() {
            action('DELETE','',null,function(){ load('') })
        })
    }
    function start(retry) {
        const count = project.questions.filter(q => q.regions.length).length
        if (!count) return ui.toast('请先框选作答区域')
        ask(retry ? '补批失败项' : '开始批阅', '项目：' + project.name + '\n共 ' + count + ' 道已框选题目，' + Math.ceil(project.page_count/project.pages_per_student) + ' 份答题卡。' + (doublePass ? '已开启双评。' : '') + (retry ? '\n仅重新批阅失败项。' : '\n重新批阅可能覆盖已有成绩，请确认作答区和评分规则。'), function() {
            action('POST','/grade',{failed_only:retry,double_pass:doublePass},function(d) { job = d },'正在启动批阅…')
        })
    }
    function trial() {
        action('POST','/trial',{question_id:question.id,page:page,double_pass:doublePass},function(d) {
            preview.trial = d
            const person = project.identify_student && d.identity ? (d.identity.student || '姓名待核对') + '  ' + (d.identity.exam_number || '考号待核对') : ''
            showInfo('试批 · ' + d.score + ' / ' + d.full_score + ' 分', '第 ' + (d.page+1) + ' 页  ' + person + '  ·  ' + (d.mock ? '离线模拟' : d.double_pass ? '双评' : '单评') + '，未计入统计\n\n识别内容\n' + (d.transcript || '未识别到内容') + '\n\n评语\n' + (d.comment || '—') + '\n' + (d.deductions || []).join('\n') + '\n' + (d.evidence || []).join('\n'),d.image)
        },'正在试批本题…')
    }
    function choose(kind) {
        if (kind === 'answers' && project.answer_source === 'ai') return ui.toast('已使用 AI 生成答案，不能再上传答案。')
        files.purpose = kind
        files.fileMode = kind === 'exam' ? FileDialog.OpenFile : FileDialog.OpenFiles
        files.nameFilters = kind === 'cards' ? ['答题卡 (*.pdf *.jpg *.jpeg *.png *.webp)'] : ['试卷与答案 (*.pdf *.doc *.docx *.jpg *.jpeg *.png)']
        files.open()
    }
    function upload(kind, paths) {
        const cards = kind === 'cards'
        const pdf = cards && paths.some(p => /\.pdf$/i.test(p))
        if (pdf && paths.length !== 1) return ui.toast('请选择一个 PDF，或多张照片')
        if (cards && !pdf) paths.sort((a,b) => a.replace(/\d+/g,n => n.padStart(16,'0')).localeCompare(b.replace(/\d+/g,n => n.padStart(16,'0'))))
        const submit = function() {
            const endpoint = cards ? (pdf ? '/paper' : '/photos') + (hasPaper ? '?force=true' : '') : kind === 'exam' ? '/exam' : '/answers/import'
            afterSave(function() {
                ui.upload(path + endpoint, {}, pdf || kind === 'exam' ? {file:paths[0]} : {files:paths}, function(data) {
                    finish()
                     if (kind === 'answers') { review.drafts(data); return }
                    if (cards) page = 0
                    ui.toast('已导入 ' + (data.page_count || data.pages) + ' 页')
                    reload()
                }, fail)
            },kind === 'answers' ? '正在解析答案…' : '正在导入…')
        }
        if (cards && hasPaper) ask('更换答题卡','更换后将清空旧成绩、分组、身份和作答区。若要保留旧记录，请新建项目。确认覆盖吗？',submit)
        else submit()
    }
    function generate() {
        if (project.answer_source === 'document') return ui.toast('已使用上传的答案，不能再由 AI 生成答案。')
        action('GET','/answer-state',null,function(state) {
            if (!state.ai_generate_enabled) return ui.toast(state.reason)
            ask('生成答案草稿', 'AI 将依据试卷生成答案与评分规则，核对后才能写入项目。',function() {
                action('POST','/answer/generate',{},review.drafts,'正在生成答案草稿…')
            })
        })
    }
    Timer { id: delay; interval: 450; onTriggered: desk.flush() }
    Timer {
        interval: 1100; repeat: true; running: desk.running
        onTriggered: {
            if (desk.polling) return
            const id = desk.project.id
            desk.polling = true
            ui.call('GET',desk.path + '/job',null,function(d) {
                desk.polling = false; desk.attempt = 0
                if (desk.project.id === id) {
                    desk.job = d
                    if (!d.running) ui.toast(d.message || '批阅结束')
                }
            },function(e) { desk.polling = false; if (++desk.attempt % 10 === 1) ui.toast(e) })
        }
    }
    Component.onCompleted: { initialized = true; load(ui.projectId) }
    onVisibleChanged: {
        if (!initialized) return
        if (visible && !busy) load(ui.projectId)
        else if (!visible && dirty) flush()
    }
    ColumnLayout {
        anchors.fill: parent
        spacing: 10
        RowLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; spacing: 10
            // 左侧与 3.0.0 一致：考试项目 / 题目列表侧栏 + 答题卡画布。
            LocalSidebar { host: desk; Layout.fillHeight: true; Layout.preferredWidth: 196; Layout.minimumWidth: 176; Layout.maximumWidth: 250 }
            ColumnLayout {
                Layout.fillHeight: true; Layout.fillWidth: true; spacing: 10
                LocalPaper { id: preview; host: desk; Layout.fillHeight: true; Layout.fillWidth: true; onImportRequested: desk.ready ? desk.choose('cards') : settings.edit(false) }
            }
            LocalEditor { host: desk; Layout.fillHeight: true; Layout.preferredWidth: Math.max(330,Math.min(440,desk.width*0.34)) }
        }
        Panel {
            Layout.fillWidth: true; Layout.preferredHeight: 66
            RowLayout {
                anchors.fill: parent; anchors.margins: 12; spacing: 6
                BusyIndicator { running: desk.busy; visible: running; Layout.preferredWidth: 28; Layout.preferredHeight: 28 }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 3
                    Txt {
                        Layout.fillWidth: true; elide: Text.ElideRight
                        text: desk.activity || desk.errorText || desk.project.blocked_reason || desk.job.message || (desk.ready ? (desk.dirty ? '保存中…' : '更改已自动保存') : '新建项目，开始本地阅卷')
                        color: desk.errorText || desk.project.blocked_reason ? ui.bad : ui.ink
                        ToolTip.visible: stateHover.hovered; ToolTip.text: text
                        HoverHandler { id: stateHover }
                    }
                    ProgressBar { visible: desk.running; Layout.fillWidth: true; to: desk.job.total || 1; value: desk.job.done || 0 }
                    Txt { visible: !!desk.job.total; font.pixelSize: 12; color: ui.muted; text: (desk.job.done || 0) + ' / ' + (desk.job.total || 0) + '   失败 ' + (desk.job.failed || 0) }
                }
                Btn { visible: !!desk.errorText; text: '重试保存'; onClicked: desk.flush() }
                Btn { visible: !!desk.project.blocked_reason; text: '核对解锁'; enabled: desk.editable; onClicked: { ack.clear(); unblock.open() } }
                Btn { text: '成绩统计 →'; enabled: desk.ready && !desk.busy; kind: 'soft'; onClicked: desk.report() }
            }
        }
    }
    FileDialog {
        id: files
        property string purpose
        title: purpose === 'cards' ? '选择一个 PDF 或多张照片（按文件名排序）' : purpose === 'exam' ? '上传试卷' : '选择答案解析文档'
        onAccepted: desk.upload(purpose,Array.from(selectedFiles,url => ui.file(url)))
    }
    LocalDialog {
        id: settings
        property bool editing
        title: editing ? '项目设置' : '新建阅卷项目'
        locked: desk.busy
        function edit(existing) {
            editing = existing
            const p = existing ? desk.project : {}
            nameField.text = p.name || ''; grade.text = p.grade || '高一'; subject.text = p.subject || '语文'; pages.value = p.pages_per_student || 1
            open(); nameField.forceActiveFocus()
        }
        Txt { text: '项目名称' }
        Field { id: nameField; Layout.fillWidth: true; placeholderText: '如：高一语文期末考试'; maximumLength: 100 }
        RowLayout {
            Txt { text: '年级' }
            Field { id: grade; Layout.fillWidth: true; maximumLength: 30 }
            Txt { text: '学科' }
            Field { id: subject; Layout.fillWidth: true; maximumLength: 30 }
        }
        RowLayout { Txt { text: '每份答题卡页数' } SpinBox { id: pages; from: 1; to: 999; editable: true } }
        Txt { text: '照片按文件名排序导入。多页混排时，可在导入后使用自动分组。'; wrapMode: Text.Wrap; Layout.fillWidth: true; color: ui.muted }
        RowLayout {
            Btn { text: '删除项目'; kind: 'danger'; visible: settings.editing; enabled: !desk.busy; onClicked: {
                settings.close()
                desk.ask('删除项目','将永久删除「' + desk.project.name + '」及其答题卡和成绩，确认继续？',function() { desk.action('DELETE','',null,function(){ desk.load('') }) })
            } }
            Item { Layout.fillWidth: true }
            Btn {
                text: settings.editing ? '保存' : '创建项目'; kind: 'primary'
                enabled: !desk.busy && !!nameField.text.trim() && !!grade.text.trim() && !!subject.text.trim()
                onClicked: {
                    const data = {name:nameField.text.trim(),grade:grade.text.trim(),subject:subject.text.trim(),pages_per_student:pages.value}
                    if (!settings.editing) data.question_type = '解答题'
                    desk.afterSave(function() {
                        ui.call(settings.editing ? 'PUT' : 'POST',settings.editing ? desk.path : desk.base,data,function(p) {
                            desk.finish(); settings.close(); desk.load(p.id)
                        },desk.fail)
                    })
                }
            }
        }
    }
    LocalDialog {
        id: confirm
        property var proceed
        Txt { id: confirmText; wrapMode: Text.Wrap; Layout.fillWidth: true; textFormat: Text.PlainText }
        Btn { text: '确认'; kind: 'primary'; Layout.alignment: Qt.AlignRight; onClicked: { confirm.close(); confirm.proceed() } }
    }
    LocalDialog {
        id: info; width: 620
        Image { id: crop; visible: status === Image.Ready; Layout.fillWidth: true; Layout.preferredHeight: 168; fillMode: Image.PreserveAspectFit; cache: false }
        ScrollView { Layout.fillWidth: true; Layout.preferredHeight: crop.visible ? 230 : 330; clip: true; contentWidth: availableWidth
            Memo { id: infoText; readOnly: true; wrapMode: TextEdit.Wrap }
        }
    }
    LocalDialog {
        id: unblock; title: '核对卷组与考生身份'
        Txt { text: desk.project.blocked_reason || ''; wrapMode: Text.Wrap; Layout.fillWidth: true; color: ui.bad }
        Field { id: ack; Layout.fillWidth: true; placeholderText: '请写明已核对的内容（至少四个字）' }
        Btn { text: '已核对，解除阻断'; enabled: ack.text.trim().length >= 4; onClicked: { unblock.close(); desk.action('POST','/unblock',{confirmed:true,ack:ack.text},desk.reload) } }
    }
    LocalReview { id: review; host: desk }
    LocalPairing { id: pairing; host: desk }
}
