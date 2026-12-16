import QtQuick
Rectangle {
    radius: 9
    color: parent.activeFocus ? ui.card : Qt.tint(ui.card,Qt.alpha(ui.bg,.5))
    border.color: parent.activeFocus ? ui.accent : parent.hovered ? Qt.alpha(ui.accent,.52) : ui.line
    Behavior on border.color { ColorAnimation { duration: ui.motion * .6 } }
}
