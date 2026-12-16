import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: root
    property var projects: []
    property int selection: -1
    property var project: ({})
    property var summary: ({})
    property var results: []
    property var job: ({})
    property string questionId: ""
    property int studentIndex: -1
    property int request: 0
    property bool busy: false
    readonly property bool saving: editor.saving
    property string error: ""
    readonly property var choices: projects.map(p => p.name)
    readonly property var questions: project.questions || []
    readonly property var question: questions.find(q => q.id === questionId)
    readonly property var stats: question ? (summary.questions || []).find(q => q.id === questionId) || {} : summary["class"] || {}
    readonly property var metrics: [question ? stats.count : stats.graded, stats.avg, stats.max, stats.review]
    readonly property var students: (summary.students || []).filter(s => (!pending.checked || s.errors || s.review || s.identity_review)
                                    && (!search.text.trim() || (s.name + " " + s.exam_number).toLowerCase().includes(search.text.trim().toLowerCase())))
    readonly property var student: students.find(s => s.index === studentIndex) || students[0]
    readonly property var records: student ? results.filter(r => r.student_index === student.index && (!question || r.question_id === questionId)) : []
    readonly property string api: "/api/projects/" + project.id
    readonly property bool canExport: !!project.id && !busy && !error && !job.running && !project.blocked_reason && results.length > 0
    onStudentChanged: details.contentY = 0
    onQuestionIdChanged: details.contentY = 0
    onVisibleChanged: if (!visible) {
        if (editor.saving) ui.toast("上次保存仍在处理中，返回后请刷新核对。")
        editor.editToken++
        editor.close()
    }

    function fail(token, message) {
        if (token !== request) return
        busy = false
        error = message
        if (job.running) pollError = true
    }
    property bool pollError: false
    function reload() {
        const token = ++request
        busy = true
        error = ""
        pollError = false
        ui.call("GET", "/api/projects", null, list => {
            if (token !== request) return
            projects = list
            const i = list.findIndex(p => p.id === ui.projectId)
            select(list.length ? Math.max(i, 0) : -1)
        }, msg => fail(token, msg))
    }
    function select(index) {
        const token = ++request
        selection = index
        const id = projects[index]?.id || ""
        const base = "/api/projects/" + id
        const failed = msg => fail(token, msg)
        if (project.id !== id) {
            questionId = ""
            studentIndex = -1
            search.clear()
            pending.checked = false
            summary = {}
            results = []
            project = {}
            job = {}
        }
        error = ""
        if (!job.running) pollError = false
        busy = !!id
        if (!id) return
        if (visible && ui.projectId !== id) ui.projectId = id
        ui.call("GET", base, null, info => {
            if (token !== request) return
            ui.call("GET", base + "/results", null, rows => {
                if (token !== request) return
                ui.call("GET", base + "/summary", null, data => {
                    if (token !== request) return
                    project = info.project
                    job = info.job
                    if (!question) questionId = ""
                    results = rows
                    summary = data
                    busy = false
                }, failed)
            }, failed)
        }, failed)
    }
    function retryFailed() {
        const token = ++request
        busy = true
        error = ""
        pollError = false
        ui.call("POST", api + "/grade", {failed_only:true, double_pass:doublePass.checked}, state => {
            if (token !== request) return
            busy = false
            job = state
            if (!state.running) select(selection)
            else ui.toast("正在逐项补批")
        }, msg => fail(token, msg))
    }
    Timer {
        interval: 1300
        running: root.visible && !!root.job.running && !root.busy
        onTriggered: {
            const token = root.request
            ui.call("GET", root.api + "/job", null, state => {
                if (token !== root.request) return
                root.pollError = false
                root.job = state
                if (state.running) restart()
                else root.select(root.selection)
            }, msg => {
                if (token !== root.request) return
                root.pollError = true
                ui.toast("暂时无法读取批阅进度：" + msg)
                restart()  // Read-only status query; retry on the next tick instead of freezing.
            })
        }
    }
    function download(format) {
        ui.download(api + "/export/" + format, project.name + (format === "pdf" ? "_批改留痕.pdf" : "_成绩统计.xlsx"))
    }
    function breakdown(st) {
        if (!question) return questions.map(q => q.index + "题 " + (st.by_q[q.id] ?? "—")).join("　")
        const parts = st.by_subquestion?.[questionId] || {}
        const filled = st.subquestion_filled?.[questionId] || []
        const values = []
        for (let n = 1; n <= question.sub_count; ++n)
            values.push("第" + n + "小题 " + (parts[n] ?? "—") + (filled.includes(n) ? "*" : ""))
        return values.join("　")
    }
    function status(st) {
        return [st.errors && "批阅异常", st.review && "评分待复核", st.identity_review && "身份待核对"].filter(Boolean).join(" · ")
    }

    Txt {
        anchors.centerIn: parent
        visible: !root.project.id && !root.error
        text: root.busy ? "正在读取本地成绩…" : "请先在本地阅卷中建立项目。"
        color: ui.muted
    }
    ColumnLayout {
        anchors.fill: parent
        visible: !!root.project.id
        spacing: 10
        RowLayout {
            spacing: 8
            Txt { visible: root.pollError; text: "进度重连中…"; color: ui.bad }
            Pick {
                Layout.fillWidth: true
                Layout.preferredWidth: 170
                model: ["班级成绩"].concat(root.questions.map(q => q.title || "第 " + q.index + " 题"))
                currentIndex: root.questions.findIndex(q => q.id === root.questionId) + 1
                onActivated: index => root.questionId = root.questions[index - 1]?.id || ""
            }
            Field {
                id: search
                placeholderText: "姓名或准考证号"
                Layout.preferredWidth: 160
            }
            CheckBox { id: pending; text: "只看待处理" }
            CheckBox {
                id: doublePass
                visible: retry.visible
                text: "双评"
                ToolTip.visible: hovered
                ToolTip.text: "补批默认单评；需要双评时请勾选后补批。"
            }
            Btn {
                id: retry
                text: "补批失败项"
                kind: "soft"
                visible: !!root.summary["class"]?.errors && !root.job.running
                enabled: !root.busy && !root.error
                onClicked: root.retryFailed()
            }
            Txt { visible: !!root.job.running; color: ui.accent; text: "批阅中  " + root.job.done + " / " + root.job.total }
        }
        RowLayout {
            Layout.fillHeight: true
            spacing: 12
            Panel {
                Layout.fillWidth: true
                Layout.fillHeight: true
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 14
                    spacing: 8
                    RowLayout {
                        Layout.rightMargin: 12
                        Layout.leftMargin: 10
                        Txt { text: "姓名 / 准考证号"; color: ui.muted; Layout.fillWidth: true }
                        Txt { text: "排名"; color: ui.muted; Layout.preferredWidth: 52 }
                        Txt { text: root.question ? "本题得分" : "总分"; color: ui.muted; Layout.preferredWidth: 70; horizontalAlignment: Text.AlignRight }
                    }
                    ListView {
                        id: roster
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        model: root.students
                        ScrollBar.vertical: ScrollBar {}
                        Txt {
                            anchors.centerIn: parent
                            visible: !roster.count
                            color: ui.muted
                            text: root.results.length ? "没有符合条件的答卷" : "还没有批阅结果"
                        }
                        delegate: Rectangle {
                            id: row
                            required property var modelData
                            width: roster.width - 8
                            height: content.implicitHeight + 20
                            radius: 9
                            color: root.student?.index === modelData.index || hover.hovered ? ui.soft : "transparent"
                            HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
                            TapHandler { onTapped: root.studentIndex = row.modelData.index }
                            ColumnLayout {
                                id: content
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 4
                                RowLayout {
                                    Txt {
                                        Layout.fillWidth: true
                                        textFormat: Text.PlainText
                                        text: (row.modelData.name || "学生" + (row.modelData.index + 1)) + "   " + (row.modelData.exam_number || "—")
                                        elide: Text.ElideRight
                                        font.bold: true
                                    }
                                    Txt { Layout.preferredWidth: 52; text: row.modelData.rank ?? "—" }
                                    Txt {
                                        Layout.preferredWidth: 70
                                        text: (root.question ? row.modelData.by_q[root.questionId] : row.modelData.total) ?? "—"
                                        color: ui.accent
                                        font.bold: true
                                        horizontalAlignment: Text.AlignRight
                                    }
                                }
                                Txt { Layout.fillWidth: true; text: root.breakdown(row.modelData); wrapMode: Text.Wrap; color: ui.muted; font.pixelSize: 13 }
                                Txt { Layout.fillWidth: true; text: root.status(row.modelData); visible: !!text; color: ui.bad; font.pixelSize: 12; wrapMode: Text.Wrap }
                            }
                        }
                    }
                    Txt {
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        visible: !!root.question
                        text: "* 系统按总分补全，非模型判断。缺失的小题分可在右侧补录。"
                        color: ui.muted
                        font.pixelSize: 12
                    }
                }
            }
            Panel {
                Layout.preferredWidth: root.width * 0.49
                Layout.fillHeight: true
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 10
                    RowLayout {
                        Txt {
                            Layout.fillWidth: true
                            textFormat: Text.PlainText
                            text: root.student ? (root.student.name || "学生" + (root.student.index + 1)) + "  ·  第 " + (root.student.index + 1) + " 份" : "逐份结果"
                            elide: Text.ElideRight
                            font.bold: true
                            font.pixelSize: 16
                        }
                        Btn {
                            visible: !!root.student
                            enabled: !root.busy && !root.error
                            text: root.student?.identity_review ? "核对考生信息" : "修改考生信息"
                            kind: "soft"
                            onClicked: editor.edit(root.project, root.student, null, "identity")
                        }
                    }
                    Flickable {
                        id: details
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        contentHeight: answers.implicitHeight
                        ScrollBar.vertical: ScrollBar {}
                        ColumnLayout {
                            id: answers
                            width: details.width - 12
                            spacing: 12
                            Txt { visible: !root.records.length; color: ui.muted; text: "暂无逐份批阅结果" }
                            Repeater {
                                model: root.records
                                ColumnLayout {
                                    id: answer
                                    required property var modelData
                                    readonly property var q: root.questions.find(item => item.id === modelData.question_id)
                                    readonly property string note: root.student?.subquestion_notes?.[modelData.question_id] || ""
                                    Layout.fillWidth: true
                                    spacing: 7
                                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: ui.line }
                                    RowLayout {
                                        Txt { text: "第 " + answer.modelData.question_index + " 题"; font.bold: true }
                                        Txt { text: answer.modelData.error ? "未评分" : answer.modelData.score + " / " + (answer.q?.full_score ?? "—") + " 分"; color: ui.accent }
                                        Item { Layout.fillWidth: true }
                                        Btn {
                                            visible: !!answer.q
                                            text: "复核评分"
                                            kind: "ghost"
                                            enabled: !root.busy && !root.error && !root.job.running
                                            onClicked: editor.edit(root.project, root.student, answer.modelData, "score")
                                        }
                                    }
                                    Txt {
                                        Layout.fillWidth: true
                                        wrapMode: Text.Wrap
                                        textFormat: Text.PlainText
                                        color: answer.modelData.manual && !answer.modelData.error ? ui.good : ui.bad
                                        visible: !!text
                                        text: {
                                            const r = answer.modelData
                                            if (r.error) return r.error
                                            if (r.manual) return "已人工修改"
                                            if (!r.needs_review) return ""
                                            return (r.raw?.double_pass_disagreement ?? (r.raw?.gap > 0)) ? "双评结果不一致，建议复核" : "评分待复核"
                                        }
                                    }
                                    Txt {
                                        Layout.fillWidth: true
                                        wrapMode: Text.Wrap
                                        textFormat: Text.PlainText
                                        visible: !!text
                                        text: answer.modelData.transcript || ""
                                    }
                                    Txt {
                                        Layout.fillWidth: true
                                        wrapMode: Text.Wrap
                                        textFormat: Text.PlainText
                                        visible: !!text
                                        color: ui.muted
                                        text: [answer.modelData.comment, (answer.modelData.deductions || []).join("；"), answer.note].filter(Boolean).join("\n")
                                    }
                                    Btn {
                                        text: answer.note ? "补录小题分" : "核对小题分"
                                        visible: answer.q?.sub_count > 1 && !answer.modelData.error
                                        enabled: !root.busy && !root.error && !root.job.running
                                        onClicked: editor.edit(root.project, root.student, answer.modelData, "parts")
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    ReportEditor {
        id: editor
        onSaved: id => { if (id === root.project.id && root.visible) root.select(root.selection) }
    }
}
