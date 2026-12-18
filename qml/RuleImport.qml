import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs

RuleDialog {
    id: sheet
    property var activeCard
    property bool choice
    property bool checking: false
    property string status
    property int requestToken: 0
    readonly property bool local: topic.mode === "本地阅卷"
    readonly property bool pending: stem.pending || answer.pending
    readonly property bool hasText: !!(topic.prompt || topic.reference || topic.answer_key)
    height: Math.min(parent ? parent.height - 20 : 680, Math.max(320, layout.implicitHeight + 2 * padding))

    function begin(c, key) {
        ++requestToken
        topic = c
        original = key
        choice = host.choice
        checking = false
        activeCard = choice ? answer : stem
        stem.change([])
        answer.change([])
        open()
    }
    onClosed: { ++requestToken; busy = false; stem.change([]); answer.change([]) }

    function capture(card) {
        if (ui.windowMarker) return fail("另一个窗口操作正在进行")
        activeCard = card
        busy = true
        error = ""
        status = "请框选当前题目资料…"
        const old = ui.windowMarker
        let marker = "阅卷工坊框选-"
        for (let i = 0; i < 32; i++) marker += Math.floor(Math.random() * 16).toString(16)
        ui.windowMarker = marker
        Qt.callLater(function() {
            ui.call("POST", "/api/rpa/capture", {marker: marker, material: true}, function(result) {
                ui.windowMarker = old
                sheet.busy = false
                sheet.status = ""
                if (result.image) card.add([result.image])
            }, function(message) {
                ui.windowMarker = old
                sheet.fail(message)
            })
        })
    }
    function pick(card) {
        activeCard = card
        files.open()
    }
    FileDialog {
        id: files
        title: "选择本题图片"
        fileMode: FileDialog.OpenFiles
        nameFilters: ["图片 (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff)"]
        onAccepted: sheet.activeCard.add(selectedFiles)
    }
    Shortcut {
        sequence: "Ctrl+V"
        enabled: sheet.opened && !sheet.busy && !sheet.checking && !files.visible
        onActivated: sheet.activeCard.add([""])
    }

    // Local endpoints write through to disk. Online recognition returns a delta
    // only; keep the original bubble configuration except invalidated fields.
    function applySettings(changes) {
        const previous = host.context
        const delta = Object.assign({}, changes)
        const countChanged = delta.sub_count !== undefined && delta.sub_count !== previous.sub_count
        const scoreChanged = delta.full_score !== undefined && delta.full_score !== previous.full_score
        if (countChanged || scoreChanged || delta.answer_key !== undefined) {
            const bubble = Object.assign({}, previous.bubble)
            if (countChanged) bubble.answer_key = ""
            if (countChanged || scoreChanged) bubble.weights = ""
            if (delta.answer_key !== undefined) bubble.answer_key = delta.answer_key
            delete delta.answer_key
            delta.bubble = bubble
        }
        host.updated(delta)
        sync()
    }
    function applyLocal(data) {
        const delta = {grade: data.grade, subject: data.subject}
        for (const k of ["question_type", "sub_count", "full_score", "step", "prompt", "prompt_pages",
                         "drawing_required", "reference", "rubric", "bubble"]) {
            if (data.question[k] != null) delta[k] = data.question[k]
        }
        host.updated(delta)
        sync()
    }
    function request(path, body, success) {
        const ticket = ++requestToken
        function post() {
            if (!sheet.opened || sheet.requestToken !== ticket) return
            if (!sheet.current()) return
            ui.call("POST", path, body, function(data) {
                if (sheet.opened && sheet.requestToken === ticket) success(data)
            }, function(message) { if (sheet.opened && sheet.requestToken === ticket) sheet.fail(message) })
        }
        if (local) {
            body.project_id = host.context.project_id
            body.question_id = host.context.id
            host.flush(post, function(message) { sheet.fail(message) })
        } else {
            body.context = topic
            post()
        }
    }
    function review() {
        busy = false
        status = ""
        count.text = String(topic.sub_count)
        full.text = String(topic.full_score)
        step.text = String(topic.step)
        checking = true
        scroll.contentItem.contentY = 0
    }
    function submit() {
        if (busy || !current()) return
        error = ""
        if (!pending) return review()
        busy = true
        status = "正在识别资料…"
        const body = {prompt_images: stem.pending ? stem.photos : [], answer_images: answer.pending ? answer.photos : []}
        request(local ? "/api/rubric/images/local" : "/api/rubric/images/online", body, function(data) {
            if (sheet.local) sheet.applyLocal(data)
            else {
                const changes = Object.assign({}, data.materials, data.settings)
                const max = changes.full_score || sheet.topic.full_score
                if (!sheet.choice && !changes.step) changes.step = 1
                if (changes.step > max) changes.step = Math.min(max, sheet.topic.step)
                sheet.applySettings(changes)
            }
            if (stem.pending) stem.saved = true
            if (answer.pending) answer.saved = true
            if (sheet.choice) {
                sheet.busy = false
                sheet.status = "已写入答案和评分规则，请核对。"
            } else sheet.review()
        })
    }
    function draft() {
        if (busy || !current()) return
        const n = Number(count.text), f = Number(full.text), s = Number(step.text)
        if (!Number.isInteger(n) || n < 1 || n > 100 || !isFinite(f) || !isFinite(s) || !(f > 0 && s > 0 && s <= f))
            return fail("小题数应为 1–100 的整数；满分、分度值须为正数，分度值不能大于满分。")
        if (!local && (f > 1000 || s < 0.01)) return fail("网阅满分不能超过 1000，分度值不能低于 0.01。")
        error = ""
        busy = true
        status = "正在起草评分规则…"
        applySettings({sub_count: n, full_score: f, step: s})
        const body = local ? {} : {from_materials: true, messages: [{role: "user",
            content: "请按当前题型，根据题干与参考答案起草可直接用于阅卷的完整规则。以本次参考答案中的给分要求为准。"}]}
        request(local ? "/api/rubric/images/local/draft" : "/api/rubric/chat", body, function(data) {
            if (sheet.local) sheet.applyLocal(data)
            else {
                if (!(data.draft || "").trim()) return sheet.fail(data.reply || "资料不足，未能起草评分规则")
                sheet.host.applyDraft(data.draft)
            }
            sheet.busy = false
            sheet.close()
            ui.toast(sheet.topic.question_type === sheet.host.bubbleType ? "已填入标准答案" : "已填入评分规则，请核对")
        })
    }

    contentItem: ColumnLayout {
        id: layout
        spacing: 12
        RowLayout {
            Txt {
                Layout.fillWidth: true; font.pixelSize: 19; font.bold: true
                text: sheet.checking ? "核对题目设置" : sheet.choice ? "导入答案" : "截图导入"
            }
            Btn { text: "关闭"; kind: "ghost"; enabled: !sheet.busy; onClicked: sheet.close() }
        }
        ScrollView {
            id: scroll
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredHeight: body.implicitHeight
            contentWidth: availableWidth; clip: true
            ColumnLayout {
                id: body
                width: scroll.availableWidth - 10; spacing: 10
                Txt {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; color: ui.muted; font.pixelSize: 13
                    text: sheet.checking ? [sheet.topic.grade, sheet.topic.subject, sheet.topic.question_type].join(" · ") + "　请逐项核对，确认后生成规则。"
                        : "每栏最多 3 张，可用 Ctrl+V 粘贴到选中栏。请只提交本题资料。"
                }
                RulePhotos { id: stem; dialog: sheet; title: "题干"; Layout.fillWidth: true; visible: !sheet.choice && !sheet.checking }
                RulePhotos { id: answer; dialog: sheet; title: "参考答案"; Layout.fillWidth: true; visible: !sheet.checking }
                GridLayout {
                    visible: sheet.checking; enabled: !sheet.busy
                    columns: 2; Layout.fillWidth: true; columnSpacing: 16; rowSpacing: 8
                    Txt { text: "小题数" }
                    Field { id: count; Layout.fillWidth: true; inputMethodHints: Qt.ImhDigitsOnly }
                    Txt { text: "满分" }
                    Field { id: full; Layout.fillWidth: true; inputMethodHints: Qt.ImhFormattedNumbersOnly }
                    Txt { text: "分度值" }
                    Field { id: step; Layout.fillWidth: true; inputMethodHints: Qt.ImhFormattedNumbersOnly }
                }
                Txt {
                    visible: sheet.hasText; text: sheet.host.context?.answer_source === "ai" ? "AI 生成资料 · 请核对" : "当前题目资料"
                    font.bold: true
                }
                Txt {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    visible: !!sheet.topic.prompt; text: "题干：" + (sheet.topic.prompt || "")
                }
                Txt {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    visible: !!(sheet.topic.answer_key || sheet.topic.reference)
                    text: "答案：" + (sheet.topic.answer_key || sheet.topic.reference || "")
                }
            }
        }
        Txt {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            text: sheet.error || sheet.status; visible: !!text; color: sheet.error ? ui.bad : ui.good
        }
        RowLayout {
            Layout.fillWidth: true; enabled: !sheet.busy
            Btn { visible: sheet.checking; text: "返回"; onClicked: { sheet.checking = false; sheet.status = ""; sheet.error = "" } }
            Item { Layout.fillWidth: true }
            Btn {
                kind: "primary"
                text: sheet.checking ? "确认并生成" : sheet.choice ? "识别答案并写入评分规则" : sheet.pending ? "提交并生成评分规则" : "根据资料生成评分规则"
                enabled: sheet.checking || sheet.pending || (!sheet.choice && sheet.hasText)
                onClicked: sheet.checking ? sheet.draft() : sheet.submit()
            }
        }
    }
}
