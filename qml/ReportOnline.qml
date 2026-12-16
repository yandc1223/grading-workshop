import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: root
    property var runs: []
    property int selection: -1
    property var dataSet: ({})
    property int request: 0
    property string error: ""
    property bool busy: false
    readonly property var choices: runs.map(r => Qt.formatDateTime(new Date(1000 * r.started), "yyyy-MM-dd hh:mm:ss")
                                             + "  ·  " + r.grade + r.subject + "  ·  " + r.question_type)
    readonly property var run: dataSet.run || ({})
    readonly property var stats: dataSet.stats || ({})
    readonly property var parts: dataSet.subquestions || []
    readonly property int last: dataSet.last_recognized || 0
    readonly property var metrics: [stats.confirmed, rounded(stats.average), rounded(stats.highest), rounded(stats.lowest)]
    readonly property string api: "/api/rpa/reports"

    function rounded(value) {
        return value == null ? "—" : Number(value.toFixed(2))
    }
    function pct(value) {
        return value == null ? "—" : Number((value * 100).toFixed(1)) + "%"
    }
    function fail(token, message) {
        if (token !== request) return
        busy = false
        error = "读取网阅统计失败：" + message
    }
    function reload() {
        const token = ++request
        const target = ui.onlineReportTarget
        const oldId = target ?? runs[selection]?.id
        busy = true
        error = ""
        ui.call("GET", api, null, list => {
            if (token !== request) return
            if (ui.onlineReportTarget === target) ui.onlineReportTarget = null
            runs = list
            const index = list.findIndex(r => r.id === oldId)
            if (list.length) select(Math.max(index, 0), target != null || index < 0 ? 1 : dataSet.page || 1)
            else {
                selection = -1
                dataSet = {}
                busy = false
            }
        }, msg => fail(token, msg))
    }
    function select(index, page = 1) {
        const token = ++request
        selection = index
        busy = true
        error = ""
        if (run.id !== runs[index].id) dataSet = {}
        ui.call("GET", api + "/" + runs[index].id + "?page=" + page, null, detail => {
            if (token !== request) return
            dataSet = detail
            busy = false
            sheets.positionViewAtBeginning()
        }, msg => fail(token, msg))
    }
    function recognize(number) {
        if (number < 1 || number > last || !Number.isInteger(number)) return
        const token = ++history.token
        history.number = number
        jump.text = String(number)
        history.entry = {}
        history.message = "正在读取识别记录…"
        if (!history.opened) history.open()
        ui.call("GET", api + "/" + run.id + "/recognition/" + number, null, result => {
            if (token !== history.token) return
            history.message = ""
            history.entry = result
            recordScroll.contentY = 0
        }, msg => { if (token === history.token) history.message = msg })
    }
    onVisibleChanged: if (!visible) history.close()

    component Cell: Txt {
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        elide: Text.ElideRight
        textFormat: Text.PlainText
        font.pixelSize: 13
    }
    Txt {
        anchors.centerIn: parent
        visible: !root.dataSet.run && !root.error
        text: root.busy ? "正在读取网阅批次…" : "完成一轮批量网阅后，可在这里查看逐份得分。"
        color: ui.muted
    }
    ColumnLayout {
        anchors.fill: parent
        visible: !!root.dataSet.run
        spacing: 10
        Txt {
            Layout.fillWidth: true
            color: ui.muted
            text: {
                const state = ({running:"阅卷中", review:"已暂停", completed:"已完成", stopped:"已停止", interrupted:"已中断"})[root.run.state]
                return (state || "状态未知") + "   ·   满分 " + (root.run.full ?? "—") + " 分   ·   "
                    + (root.run.batch_limit == null ? "不限份数" : "计划 " + root.run.batch_limit + " 份")
                    + (root.stats.manual_end ? "   ·   " + root.stats.manual_end + " 份人工确认收尾" : "")
                    + (root.stats.unconfirmed ? "   ·   " + root.stats.unconfirmed + " 份提交待核对" : "")
            }
        }
        RowLayout {
            Layout.fillHeight: true
            spacing: 12
            Panel {
                Layout.fillWidth: true
                Layout.fillHeight: true
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 10
                    RowLayout {
                        Txt { text: "逐份得分"; font.bold: true; font.pixelSize: 16 }
                        Item { Layout.fillWidth: true }
                        Txt { text: "点按答卷查看明细"; color: ui.muted; font.pixelSize: 12 }
                    }
                    RowLayout {
                        Layout.rightMargin: 10
                        Cell { text: "答卷"; color: ui.muted }
                        Cell { text: "得分"; color: ui.muted }
                        Cell { text: "置信度"; color: ui.muted }
                        Cell { text: "提交状态"; color: ui.muted; Layout.preferredWidth: 2 }
                    }
                    ListView {
                        id: sheets
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        model: root.dataSet.scores || []
                        ScrollBar.vertical: ScrollBar {}
                        Txt { anchors.centerIn: parent; visible: !sheets.count; text: "本轮暂无提交记录"; color: ui.muted }
                        delegate: ColumnLayout {
                            id: sheet
                            required property var modelData
                            property bool expanded: false
                            width: sheets.width - 10
                            spacing: 0
                            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: ui.line }
                            Rectangle {
                                Layout.fillWidth: true
                                implicitHeight: Math.max(42, cells.implicitHeight + 14)
                                color: hover.hovered || sheet.expanded ? ui.soft : "transparent"
                                HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
                                TapHandler { onTapped: sheet.expanded = !sheet.expanded }
                                RowLayout {
                                    id: cells
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    Cell { text: !sheet.modelData.number ? "试运行卷" : "第 " + sheet.modelData.number + " 份" }
                                    Cell { text: sheet.modelData.score ?? "—"; font.bold: true; color: ui.accent }
                                    Cell { text: root.pct(sheet.modelData.confidence) }
                                    Cell {
                                        Layout.preferredWidth: 2
                                        wrapMode: Text.Wrap
                                        elide: Text.ElideNone
                                        color: sheet.modelData.confirmed ? ui.good : ui.bad
                                        text: (sheet.modelData.confirmed ? (sheet.modelData.manual_end ? "人工确认收尾" : "已确认") : "待核对") + (sheet.modelData.blank ? " · 空白卷" : "")
                                              + (sheet.modelData.reviewed ? " · 人工复核" : "")
                                    }
                                }
                            }
                            RowLayout {
                                visible: sheet.expanded
                                Layout.topMargin: 6
                                Layout.bottomMargin: 6
                                Txt {
                                    Layout.fillWidth: true
                                    wrapMode: Text.Wrap
                                    text: (sheet.modelData.parts || []).map(p => "第 " + p.position + " 小题：" + p.score
                                            + (p.full == null ? "" : " / " + p.full)).join("　") || "暂无小题分"
                                }
                                Btn {
                                    visible: sheet.modelData.number > 0 && sheet.modelData.number <= root.last
                                    text: "识别记录"
                                    kind: "ghost"
                                    onClicked: root.recognize(sheet.modelData.number)
                                }
                            }
                        }
                    }
                    RowLayout {
                        Layout.alignment: Qt.AlignHCenter
                        visible: root.dataSet.pages > 1
                        Btn { text: "上一页"; enabled: !root.busy && root.dataSet.page > 1; onClicked: root.select(root.selection, root.dataSet.page - 1) }
                        Txt { text: (root.dataSet.page || 1) + " / " + (root.dataSet.pages || 1) }
                        Btn { text: "下一页"; enabled: !root.busy && root.dataSet.page < root.dataSet.pages; onClicked: root.select(root.selection, root.dataSet.page + 1) }
                    }
                }
            }
            Panel {
                visible: root.run.sub_count > 1 || root.parts.length > 0
                Layout.preferredWidth: Math.max(362, root.width * 0.4)
                Layout.fillHeight: true
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 10
                    Txt { text: "小题统计"; font.bold: true; font.pixelSize: 16 }
                    Txt {
                        text: root.parts.length ? root.parts[0].samples + " / " + root.stats.confirmed + " 份已确认答卷有小题分"
                                                : "共 " + root.run.sub_count + " 小题，暂无已确认的小题分"
                        color: ui.muted
                    }
                    RowLayout {
                        Layout.rightMargin: 10
                        Repeater {
                            model: ["小题", "满分", "平均分", "得分率", "零分数"]
                            Cell { required property string modelData; text: modelData; color: ui.muted }
                        }
                    }
                    ListView {
                        id: questions
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        model: root.parts
                        ScrollBar.vertical: ScrollBar {}
                        delegate: RowLayout {
                            required property var modelData
                            width: questions.width - 10
                            height: 38
                            Cell { text: modelData.position }
                            Cell { text: modelData.full ?? "—" }
                            Cell { text: root.rounded(modelData.average) }
                            Cell { text: modelData.full ? root.pct(modelData.average / modelData.full) : "—"; color: ui.accent }
                            Cell { text: modelData.zero }
                        }
                    }
                }
            }
        }
    }

    Dialog {
        id: history
        enter: Reveal {}
        exit: Reveal { closing: true }
        property int token: 0
        property int number: 1
        property string message: ""
        property var entry: ({})
        title: "识别记录"
        anchors.centerIn: parent
        modal: true
        width: Math.min(680, root.width - 32)
        height: root.height - 12
        onClosed: ++token
        contentItem: ColumnLayout {
            RowLayout {
                Btn { text: "上一份"; enabled: history.number > 1; onClicked: root.recognize(history.number - 1) }
                Field {
                    id: jump
                    Layout.preferredWidth: 66
                    validator: IntValidator { bottom: 1; top: root.last }
                    onAccepted: root.recognize(Number(text))
                }
                Txt { text: "/ " + root.last }
                Btn { text: "跳转"; kind: "ghost"; enabled: jump.acceptableInput; onClicked: root.recognize(Number(jump.text)) }
                Btn { text: "下一份"; enabled: history.number < root.last; onClicked: root.recognize(history.number + 1) }
                Item { Layout.fillWidth: true }
                Btn { text: "关闭"; onClicked: history.close() }
            }
            Flickable {
                id: recordScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                contentHeight: recordText.implicitHeight
                ScrollBar.vertical: ScrollBar {}
                Txt {
                    id: recordText
                    width: recordScroll.width - 14
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    lineHeight: 1.45
                    text: {
                        if (history.message) return history.message
                        const e = history.entry
                        const header = "第 " + history.number + " 份   ·   " + e.score + " / " + e.full + " 分   ·   置信度 " + root.pct(e.confidence)
                                       + (e.reviewed ? "   ·   已人工确认" : "") + (e.elapsed ? "   ·   " + e.elapsed.toFixed(1) + " 秒" : "")
                        const labels = (e.button_labels || []).map(a => "已识别按钮：" + a.join("、") + " 分")
                        const details = (e.parts || []).map(p => [p.name, p.score + (p.max == null ? "" : "/" + p.max) + " 分", p.reason].filter(Boolean).join(" · "))
                        return [header, e.transcript || (e.blank ? "确认空白，未作答" : "未识别到作答内容"),
                                details.join("\n"), labels.join("\n"), e.comment].filter(Boolean).join("\n\n")
                    }
                }
            }
        }
    }
}
