import QtQuick
Rectangle {
    radius: 16
    color: ui.card
    border.color: ui.line
    Behavior on color { ColorAnimation { duration: ui.motion } }
}
