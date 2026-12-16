import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// 试运行结果：独立弹窗展示，不再挤在设置区里。
Popup {
    id: sheet
    objectName: "onlineTrialSheet"
    property var live: null
    signal retry()
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(parent ? parent.width - 20 : 460, 520)
    height: Math.min(parent ? parent.height - 20 : 640, body.implicitHeight + 40)
    padding: 0
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape
    enter: Reveal {}
    exit: Reveal { closing: true }
    background: Panel { radius: 16 }

    ColumnLayout {
        id: body
        anchors.fill: parent
        anchors.margins: 16
        spacing: 10
        RowLayout {
            Layout.fillWidth: true
            Txt { text: '试运行结果'; font.pixelSize: 16; font.bold: true; Layout.fillWidth: true }
            Btn { text: '关闭'; compact: true; onClicked: sheet.close() }
        }
        ScrollView {
            Layout.fillWidth: true; Layout.fillHeight: true
            clip: true; contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ColumnLayout {
                width: parent.width
                OnlineResult { Layout.fillWidth: true; showHeading: false; live: sheet.live }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            Txt {
                Layout.fillWidth: true; color: ui.muted; font.pixelSize: 12
                text: '试运行不会向平台提交分数。核对无误后再开始批量阅卷。'
                wrapMode: Text.Wrap
            }
            Btn { text: '重新试评'; kind: 'soft'; compact: true; onClicked: { sheet.close(); sheet.retry() } }
        }
    }
}
