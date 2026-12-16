import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// 提交后的换卷等待超时。只询问操作者，不把“没看到下一份”当作自动完成。
Popup {
    id: sheet
    objectName: "onlineFinishDialog"
    property string token: ""
    property real waitedSeconds: 10
    property bool busy: false
    signal decide(bool finishNow)

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(parent ? parent.width - 18 : 420, 430)
    height: Math.min(parent ? parent.height - 18 : 600, body.implicitHeight + 40)
    padding: 0
    modal: true
    focus: true
    closePolicy: Popup.NoAutoClose
    enter: Reveal {}
    exit: Reveal { closing: true }
    background: Panel { radius: 16 }
    onClosed: token = ""

    ColumnLayout {
        id: body
        anchors.fill: parent
        anchors.margins: 18
        spacing: 11

        RowLayout {
            Layout.fillWidth: true
            spacing: 9
            Rectangle {
                implicitWidth: 28; implicitHeight: 28; radius: 14
                color: Qt.alpha(ui.accent, .12)
                Txt {
                    anchors.centerIn: parent
                    text: "…"; color: ui.accent; font.pixelSize: 20; font.bold: true
                }
            }
            Txt {
                Layout.fillWidth: true
                text: "未检测到新答卷"
                font.pixelSize: 17
                font.bold: true
                wrapMode: Text.Wrap
            }
        }
        Txt {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: ui.ink
            font.pixelSize: 14
            text: "已等待超过 " + (sheet.waitedSeconds > 0 ? String(sheet.waitedSeconds) : "10")
                  + " 秒。最后一份已经提交，但尚未确认是否还有下一份。是否结束本次批阅？"
        }
        Txt {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: ui.muted
            font.pixelSize: 13
            text: "结束本次批阅后，最后一份会纳入统计，并标记为“人工确认收尾”。"
        }
        Txt {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: ui.muted
            font.pixelSize: 12
            text: "选择“继续等待”后，如果仍没有新答卷，稍后会再次提醒。出现新答卷时会自动继续阅卷。"
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 3
            spacing: 8
            Btn {
                objectName: "onlineFinishWait"
                Layout.fillWidth: true
                text: "继续等待"
                enabled: !sheet.busy
                onClicked: sheet.decide(false)
            }
            Btn {
                objectName: "onlineFinishConfirm"
                Layout.fillWidth: true
                text: "结束本次批阅"
                kind: "primary"
                enabled: !sheet.busy
                onClicked: sheet.decide(true)
            }
        }
    }
}
