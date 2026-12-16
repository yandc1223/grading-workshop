import QtQuick
import QtQuick.Layouts

RowLayout {
    id: tools
    // The host owns persistence. For local imports flush(ok, fail) must finish
    // writing the editor before the server reads the question from disk.
    property var context: null
    property var flush: null
    property bool dense: false
    // 由宿主拆开放置：素材栏放「截图导入」，评分规则栏放对话入口。
    property string part: "both"
    property string chatLabel: "AI 对话"
    property string importKind: "normal"
    signal updated(var patch)
    readonly property string bubbleType: "选择题（填涂型）"
    readonly property bool choice: !!context && [bubbleType, "选择题"].includes(context.question_type)
    spacing: dense ? 4 : 6

    function snapshot() {
        const q = context || {}
        const bubble = q.bubble || {}
        const c = { mode: q.mode, title: q.title || "", grade: q.grade || "", subject: q.subject || "", start_index: q.index || 1,
                    question_type: q.question_type, sub_count: Number(q.sub_count),
                    full_score: Number(q.full_score), step: Number(q.step), prompt: q.prompt || "",
                    reference: q.reference || "", rubric: q.rubric || "", extra: q.extra || "" }
        if (q.question_type === bubbleType) {
            c.option_count = Number(bubble.option_count || 4)
            c.answer_key = bubble.answer_key || ""
        }
        return c
    }

    function key() {
        const q = context || {}
        return JSON.stringify([q.project_id, q.id, snapshot()])
    }

    function valid(previous) {
        return enabled && visible && context && previous === key()
    }

    function applyDraft(text) {
        if (context.question_type === bubbleType)
            updated({bubble: Object.assign({}, context.bubble, {answer_key: text})})
        else
            updated({rubric: text})
    }

    function start(dialog) {
        const c = snapshot()
        if (!c.question_type || !Number.isInteger(c.sub_count) || c.sub_count < 1 ||
            !(c.step > 0 && c.full_score >= c.step)) {
            ui.toast("请先核对题型、小题数、满分和分度值")
            return
        }
        dialog.begin(c, key())
    }

    Btn {
        implicitHeight: tools.dense ? 28 : 36
        implicitWidth: contentItem.implicitWidth + (tools.dense ? 16 : 28)
        horizontalPadding: tools.dense ? 7 : 10
        font.pixelSize: tools.dense ? 12 : 13
        visible: tools.part !== "chat"
        kind: tools.importKind
        text: tools.choice ? "导入答案" : "截图导入"
        enabled: !!tools.context
        onClicked: tools.start(materials)
    }
    Btn {
        implicitHeight: tools.dense ? 28 : 36
        implicitWidth: contentItem.implicitWidth + (tools.dense ? 16 : 28)
        horizontalPadding: tools.dense ? 7 : 10
        font.pixelSize: tools.dense ? 12 : 13
        visible: tools.part !== "import"
        kind: "soft"
        text: tools.chatLabel
        enabled: !!tools.context
        onClicked: tools.start(chat)
    }
    Item { visible: !tools.dense && tools.part === "both"; Layout.fillWidth: true }
    RuleChat { id: chat; host: tools }
    RuleImport { id: materials; host: tools }
}
