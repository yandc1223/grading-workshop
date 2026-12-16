import QtQuick
import QtQuick.Controls

Button {
    id: b
    property string kind: 'normal'
    // compact: 工具栏里的小按钮，窄窗口下能挤进一行。
    property bool compact: false
    property int textAlignment: Text.AlignHCenter
    readonly property bool filled: kind === 'primary' || kind === 'commit'
    implicitWidth: contentItem.implicitWidth + (compact ? 16 : 28)
    implicitHeight: compact ? 29 : 36
    horizontalPadding: compact ? 7 : 10
    font.pixelSize: compact ? 12 : 13
    font.weight: Font.Medium
    hoverEnabled: true
    opacity: enabled ? 1 : 0.48
    scale: down ? 0.97 : 1
    Behavior on scale { NumberAnimation { duration: ui.motion * .48; easing.type: Easing.OutCubic } }
    Behavior on opacity { NumberAnimation { duration: ui.motion * .6 } }

    // 所有按钮都带外框，风格统一；kind 只改变底色与文字色。
    background: Rectangle {
        radius: Math.min(10, height / 3)
        color: {
            if (b.filled) return b.hovered ? '#4545bd' : '#5559db'
            if (b.kind === 'danger') return Qt.alpha(ui.bad, b.hovered ? .2 : .09)
            if (b.kind === 'emphasis') return b.hovered ? Qt.alpha(ui.accent, .2) : Qt.alpha(ui.accent, .11)
            if (b.kind === 'soft') return b.hovered ? Qt.alpha(ui.accent, .18) : ui.soft
            return b.hovered ? ui.soft : ui.card
        }
        border.width: b.visualFocus ? 2 : 1
        border.color: {
            if (b.visualFocus) return ui.accent
            if (b.filled) return '#4545bd'
            if (b.kind === 'danger') return Qt.alpha(ui.bad, b.hovered ? .55 : .32)
            if (b.kind === 'emphasis') return Qt.alpha(ui.accent, b.hovered ? .6 : .42)
            if (b.kind === 'soft') return Qt.alpha(ui.accent, b.hovered ? .5 : .26)
            return b.hovered ? Qt.alpha(ui.accent, .45) : ui.line
        }
        Behavior on color { ColorAnimation { duration: ui.motion * .55 } }
        Behavior on border.color { ColorAnimation { duration: ui.motion * .55 } }
    }
    contentItem: Text {
        text: b.text; textFormat: Text.PlainText
        font.family: b.font.family
        font.pixelSize: b.font.pixelSize
        color: b.filled ? 'white'
             : b.kind === 'danger' ? ui.bad
             : b.kind === 'emphasis' || b.kind === 'soft' ? ui.accent
             : b.hovered ? ui.accent : ui.ink
        font.weight: b.kind === 'emphasis' ? Font.DemiBold : b.font.weight
        verticalAlignment: Text.AlignVCenter; horizontalAlignment: b.textAlignment; elide: Text.ElideRight
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor; enabled: b.enabled }
}
