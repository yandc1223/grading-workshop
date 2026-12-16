import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    enter: Reveal {}
    exit: Reveal { closing: true }
    id: popup
    property string title
    property bool locked: false
    default property alias body: column.data
    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    focus: true
    padding: 20
    width: 460
    closePolicy: locked ? Popup.NoAutoClose : Popup.CloseOnEscape
    background: Panel {}
    contentItem: ColumnLayout {
        id: column
        spacing: 12
        RowLayout {
            Layout.fillWidth: true
            Txt { text: popup.title; font.pixelSize: 18; font.bold: true; Layout.fillWidth: true; elide: Text.ElideRight }
            Btn { text: '关闭'; enabled: !popup.locked; onClicked: popup.close() }
        }
    }
}
