import QtQuick
import QtQuick.Controls
TextArea {
    padding: 10; wrapMode: TextEdit.Wrap; selectByMouse: true
    color: ui.ink; placeholderTextColor: ui.muted; font.pixelSize: 14
    background: InputBox { implicitWidth: 180; implicitHeight: 96 }
    hoverEnabled: true
}
