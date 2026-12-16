import QtQuick
import QtQuick.Controls
TextField {
    implicitHeight: 36; implicitWidth: 148; leftPadding: 10; rightPadding: 10
    color: ui.ink; placeholderTextColor: ui.muted; font.pixelSize: 14
    background: InputBox {}
    selectByMouse: true; hoverEnabled: true; opacity: enabled ? 1 : .54
}
