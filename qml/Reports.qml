import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: root
    implicitWidth: 900
    implicitHeight: 550
    readonly property var report: ui.onlineReport ? online : local
    readonly property bool saving: local.saving
    property bool ready: false
    Component.onCompleted: {
        ready = true
        if (visible) report.reload()
    }
    onVisibleChanged: if (ready && visible) report.reload()
    onReportChanged: if (ready && visible) report.reload()

    ColumnLayout {
        anchors.fill: parent
        spacing: 12
        RowLayout {
            spacing: 8
            Btn {
                text: "网阅统计"
                kind: ui.onlineReport ? "primary" : "normal"
                onClicked: ui.onlineReport = true
            }
            Btn {
                text: "本地统计"
                kind: ui.onlineReport ? "normal" : "primary"
                onClicked: ui.onlineReport = false
            }
            Pick {
                Layout.fillWidth: true
                Layout.minimumWidth: 120
                Layout.preferredWidth: 250
                model: root.report.choices
                currentIndex: root.report.selection
                displayText: currentIndex < 0 ? (ui.onlineReport ? "暂无批次" : "暂无项目") : currentText
                enabled: count > 0 && !root.report.busy
                onActivated: index => root.report.select(index)
            }
            Btn {
                text: root.report.busy ? "读取中…" : "刷新"
                enabled: !root.report.busy
                onClicked: root.report.reload()
            }
            Btn {
                visible: ui.onlineReport && online.last > 0
                text: "识别记录"
                onClicked: online.recognize(online.last)
            }
            Btn {
                visible: !ui.onlineReport
                enabled: local.canExport
                text: "留痕 PDF"
                onClicked: local.download("pdf")
            }
            Btn {
                visible: !ui.onlineReport
                enabled: local.canExport
                text: "成绩 Excel"
                kind: "soft"
                onClicked: local.download("xlsx")
            }
        }
        RowLayout {
            spacing: 12
            Repeater {
                model: 4
                Panel {
                    required property int index
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    Layout.preferredHeight: 82
                    Column {
                        anchors.left: parent.left
                        anchors.leftMargin: 18
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 2
                        Txt {
                            color: ui.muted
                            font.pixelSize: 13
                            text: (ui.onlineReport ? ["已确认答卷", "平均分", "最高分", "最低分"] :
                                                    ["已评分答卷", "平均分", "最高分", "待复核题次"])[index]
                        }
                        Txt {
                            font.pixelSize: 24
                            font.bold: true
                            text: root.report.metrics[index] ?? "—"
                            color: index === 1 ? ui.accent : index === 3 && !ui.onlineReport && Number(text) > 0 ? ui.bad : ui.ink
                        }
                    }
                }
            }
        }
        Txt {
            Layout.fillWidth: true
            visible: text !== ""
            text: root.report.error
            color: ui.bad
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            maximumLineCount: 3
            elide: Text.ElideRight
        }
        ReportOnline {
            id: online
            visible: ui.onlineReport
            Layout.fillHeight: true
            Layout.fillWidth: true
        }
        ReportLocal {
            id: local
            visible: !ui.onlineReport
            Layout.fillHeight: true
            Layout.fillWidth: true
        }
    }
}
