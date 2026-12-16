import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Dialog {
    enter: Reveal {}
    exit: Reveal { closing: true }
    id: editor
    property string mode: ""
    property bool saving: false
    property int editToken: 0
    property string message: ""
    property var project: ({})
    property var student: ({})
    property var record: ({})
    property var question: ({})
    property var fields: []
    signal saved(string projectId)
    modal: true
    anchors.centerIn: parent
    width: 486
    height: Math.min(parent.height, mode === "identity" ? 300 : 390)
    closePolicy: saving ? Popup.NoAutoClose : Popup.CloseOnEscape
    title: mode === "identity" ? "核对考生信息" : (mode === "score" ? "复核评分" : "核对小题分") + "  ·  第 " + record.question_index + " 题"

    function edit(p, st, item, action) {
        if (saving) return
        editToken++
        project = p
        student = st
        record = item || {}
        question = p.questions.find(q => q.id === record.question_id) || {}
        mode = action
        message = ""
        nameField.text = st.name || ""
        exam.text = st.exam_number || ""
        score.text = record.error ? "" : String(record.score ?? "")
        comment.text = record.comment || ""
        const values = []
        if (mode === "parts") {
            for (let n = 1; n <= question.sub_count; ++n) {
                const matches = (record.dimensions || []).filter(d => Number(d.number) === n)
                const numeric = matches.length && matches.every(d => typeof d.score === "number" || (typeof d.score === "string" && valid(d.score, record.score)))
                // null means unknown, not zero. A scoring point's cap is not a whole subquestion's cap.
                const cap = matches.length === 1 ? matches[0].max : null
                values.push({value: numeric ? String(Number(matches.reduce((sum, d) => sum + Number(d.score), 0).toFixed(4))) : "",
                             max: cap != null && String(cap).trim() && isFinite(cap) ? Math.min(Number(cap), record.score) : record.score})
            }
        }
        fields = values
        scroll.contentY = 0
        open()
    }
    function valid(text, max) {
        return /^(?:\d+(?:\.\d*)?|\.\d+)$/.test(text.trim()) && Number(text) <= max
    }
    function save() {
        if (saving) return
        if (project.id !== ui.projectId) {
            message = "当前项目已切换，请关闭后刷新。"
            return
        }
        let path = "/api/projects/" + project.id
        let payload
        const ticket = ++editToken
        if (mode === "identity") {
            if (!nameField.text.trim()) { message = "姓名不能为空。"; return }
            path += "/identity/" + student.index
            payload = {student:nameField.text.trim(), exam_number:exam.text.trim(),
                       paper_generation:project.paper_generation ?? 0, group_version:project.group_version ?? 0}
        } else {
            path += "/results/" + record.id
            if (mode === "score") {
                if (!valid(score.text, question.full_score)) { message = "请填写 0 至 " + question.full_score + " 分之间的得分。"; return }
                payload = {score:Number(score.text), comment:comment.text}
            } else {
                const values = []
                let sum = 0
                for (let i = 0; i < inputs.count; ++i) {
                    const value = inputs.itemAt(i).value
                    const cap = inputs.itemAt(i).cap
                    if (!valid(value, cap)) { message = "第 " + (i + 1) + " 小题得分应在 0 至 " + cap + " 分之间。"; return }
                    const number = Number(value)
                    values.push(number)
                    sum += number
                }
                if (Math.abs(sum - record.score) > 0.005 + 1e-9) { message = "各小题得分合计为 " + Number(sum.toFixed(4)) + " 分，应等于本题总分 " + record.score + " 分。"; return }
                payload = {recorded_total:record.score, sub_scores:values}
            }
        }
        saving = true
        message = ""
        ui.call("PUT", path, payload, () => {
            saving = false
            const stillVisible = visible && editor.editToken === ticket
            editor.editToken++
            close()
            if (!stillVisible) { ui.toast("已保存上次修改，请刷新核对。"); saved(project.id); return }
            ui.toast(mode === "identity" ? "已保存考生信息" : mode === "score" ? "已保存复核评分" : "已保存小题分")
            saved(project.id)
        }, msg => {
            saving = false
            if (editor.editToken !== ticket) return
            message = msg
            if (!visible) ui.toast(msg)
        })
    }
    contentItem: ColumnLayout {
        spacing: 8
        Flickable {
            id: scroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentHeight: form.implicitHeight
            enabled: !editor.saving
            ScrollBar.vertical: ScrollBar {}
            ColumnLayout {
                id: form
                width: scroll.width - 14
                spacing: 8
                Txt {
                    Layout.fillWidth: true
                    visible: editor.mode !== "identity"
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    text: (editor.student.name || "第 " + (editor.student.index + 1) + " 份") + "  ·  "
                            + (editor.mode === "parts" ? "各小题之和须为 " + editor.record.score + " 分" : "满分 " + editor.question.full_score + " 分")
                }
                Txt { visible: editor.mode === "identity"; text: "考生姓名" }
                Field { id: nameField; visible: editor.mode === "identity"; Layout.fillWidth: true; maximumLength: 60 }
                Txt { visible: editor.mode === "identity"; text: "准考证号（可留空）" }
                Field { id: exam; visible: editor.mode === "identity"; Layout.fillWidth: true; maximumLength: 32; placeholderText: "字母、数字或横线" }
                Field { id: score; visible: editor.mode === "score"; Layout.fillWidth: true; placeholderText: "确认得分" }
                Memo {
                    id: comment
                    visible: editor.mode === "score"
                    Layout.fillWidth: true
                    Layout.minimumHeight: 95
                    wrapMode: TextEdit.Wrap
                    placeholderText: "评语"
                }
                Repeater {
                    id: inputs
                    model: editor.fields
                    RowLayout {
                        required property int index
                        required property var modelData
                        property alias value: input.text
                        property var cap: modelData.max
                        Txt { text: "第 " + (index + 1) + " 小题"; Layout.preferredWidth: 94 }
                        Field { id: input; text: modelData.value; Layout.fillWidth: true; placeholderText: "得分" }
                    }
                }
            }
        }
        Txt {
            visible: !!text
            Layout.fillWidth: true
            text: editor.message
            color: ui.bad
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            maximumLineCount: 3
            elide: Text.ElideRight
        }
        RowLayout {
            Layout.alignment: Qt.AlignRight
            Btn { text: "取消"; enabled: !editor.saving; onClicked: editor.close() }
            Btn { text: editor.saving ? "保存中…" : "确认保存"; kind: "primary"; enabled: !editor.saving; onClicked: editor.save() }
        }
    }
}
