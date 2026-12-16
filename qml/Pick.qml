import QtQuick
import QtQuick.Controls

ComboBox {
    id: picker
    implicitHeight: 36; implicitWidth: 148
    leftPadding: 10; rightPadding: 26
    font.pixelSize: 14
    hoverEnabled: true
    opacity: enabled ? 1 : .54
    // 外框：所有下拉框都要有可见边框，和输入框保持一致。
    background: Rectangle {
        radius: 9
        color: picker.enabled ? ui.card : ui.bg
        border.width: picker.visualFocus ? 2 : 1
        border.color: picker.visualFocus ? ui.accent : picker.hovered ? Qt.alpha(ui.accent,.5) : ui.line
        Behavior on border.color { ColorAnimation { duration: ui.motion * .55 } }
    }
    contentItem: TextField {
        padding: 0; background: null; clip: true
        text: picker.editable ? picker.editText : ''
        enabled: picker.editable
        readOnly: !picker.editable || picker.down
        autoScroll: picker.editable
        selectByMouse: true
        validator: picker.validator
        inputMethodHints: picker.inputMethodHints
        font: picker.font
        color: ui.ink
        selectionColor: ui.accent; selectedTextColor: ui.card
        verticalAlignment: Text.AlignVCenter
        Text {
            anchors.fill: parent; visible: !picker.editable
            text: picker.displayText; font: picker.font
            color: picker.enabled ? ui.ink : ui.muted
            verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight
        }
    }
    indicator: Item {
        width: 14; height: 14; x: picker.width - 20; y: (picker.height - height) / 2
        rotation: picker.popup.visible ? 180 : 0
        Behavior on rotation { NumberAnimation { duration: ui.motion * .7; easing.type: Easing.OutCubic } }
        Repeater {
            model: 2
            Rectangle { width: 7; height: 1.6; radius: 1; color: ui.muted; x: index ? 6 : 2; y: 6; rotation: index ? -45 : 45 }
        }
    }
    delegate: ItemDelegate {
        id: option
        required property var modelData
        // 只有鼠标悬停或键盘选中的那一项才高亮；不再依赖 highlighted，
        // 否则弹层打开时可能整列都被当成高亮，看起来三个选项颜色都一样深。
        readonly property bool active: option.hovered || ListView.isCurrentItem
        width: picker.width
        implicitHeight: 34
        contentItem: Text {
            leftPadding: 10; rightPadding: 10
            // 兼容字符串数组与对象数组：有 textRole 取字段，否则直接用元素本身。
            text: picker.textRole ? (option.modelData && option.modelData[picker.textRole] !== undefined
                                     ? option.modelData[picker.textRole] : option.modelData) : option.modelData
            font.pixelSize: 14
            color: option.active ? ui.accent : ui.ink
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        background: Rectangle {
            color: option.active ? ui.soft : 'transparent'
            radius: 7
        }
        HoverHandler { cursorShape: Qt.PointingHandCursor }
    }
    // 弹层：白底 + 边框，避免选项与背景同色看不清。
    popup: Popup {
        y: picker.height + 4
        width: picker.width
        implicitHeight: Math.min(contentItem.implicitHeight + 8, picker.Window.height - 40)
        padding: 4
        background: Rectangle {
            radius: 10
            color: ui.card
            border.width: 1
            border.color: ui.line
        }
        contentItem: ListView {
            clip: true
            implicitHeight: contentHeight
            model: picker.delegateModel
            currentIndex: picker.highlightedIndex
            ScrollIndicator.vertical: ScrollIndicator { }
        }
    }
}
