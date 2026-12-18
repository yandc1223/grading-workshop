import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ApplicationWindow {
    id: win
    title: '阅卷工坊 4.1.11 · 由严东晨设计，仅供学习交流' + (ui.windowMarker ? ' ' + ui.windowMarker : '')
    visible: true
    // 网阅主界面保持紧凑：宽度够放下工具栏，高度尽量贴合内容。
    readonly property int onlineWidth: 394
    readonly property int onlineHeight: Math.min(570, Math.max(430, Screen.desktopAvailableHeight - 60))
    property var onlinePage: null
    property var localPage: null
    property var reportsPage: null
    readonly property bool pendingEdits: !!(localPage?.dirty || localPage?.saving || onlinePage?.dirty || onlinePage?.saving)
    onClosing: event => {
        if (reportsPage?.saving) {
            event.accepted = false
            ui.toast('正在保存复核结果，请稍后再退出。')
            return
        }
        if (!pendingEdits || exitPrompt.discard) return
        event.accepted = false
        if (exitPrompt.visible) return
        exitPrompt.open()
        if (localPage?.dirty && !localPage.busy) localPage.flush()
        if (onlinePage?.dirty) onlinePage.save(true)
    }
    Dialog {
        id: exitPrompt
        property bool discard: false
        modal: true
        anchors.centerIn: parent
        width: Math.min(350, win.width - 20)
        title: '退出阅卷工坊'
        contentItem: ColumnLayout {
            Txt {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                text: win.localPage?.saving || win.onlinePage?.saving
                      ? '正在保存，完成后将自动退出。' : '仍有修改未保存，请返回检查后再退出。'
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Btn { text: '放弃并退出'; onClicked: { exitPrompt.discard = true; win.close() } }
                Btn { text: '返回编辑'; kind: 'primary'; onClicked: exitPrompt.close() }
            }
        }
    }
    onPendingEditsChanged: if (!pendingEdits && exitPrompt.visible) Qt.callLater(function() {
        if (exitPrompt.visible && !pendingEdits) win.close()
    })
    // 短结果保持小窗；长结果只增加高度。达到屏幕上限后由内容区滚动。
    readonly property int batchHeightLimit: Math.max(200, Screen.desktopAvailableHeight - 72)
    readonly property int batchHeight: Math.min(batchHeightLimit, Math.max(200, Math.ceil((onlinePage?.monitorHeight || 0) + 4)))
    readonly property int compactHeight: ui.monitor ? batchHeight : onlineHeight
    width: onlineWidth
    height: onlineHeight
    minimumWidth: ui.compact ? onlineWidth : 944
    minimumHeight: ui.compact ? compactHeight : 650
    maximumWidth: ui.compact ? onlineWidth : 16777215
    maximumHeight: ui.compact ? compactHeight : 16777215
    font.family: 'Microsoft YaHei UI'; font.pixelSize: 14
    color: ui.bg
    palette.window: ui.bg; palette.windowText: ui.ink; palette.text: ui.ink; palette.button: ui.card
    palette.buttonText: ui.ink; palette.base: ui.card; palette.alternateBase: ui.bg; palette.highlight: '#5559db'
    palette.highlightedText: '#ffffff'; palette.placeholderText: ui.muted; palette.mid: ui.line; palette.light: ui.card; palette.dark: ui.muted
    property bool wideWasMaximized: false
    readonly property bool narrow: width < 800
    readonly property var pages: ['Online.qml','Local.qml','Reports.qml','Settings.qml']
    readonly property var labels: ['网阅模式','本地阅卷','统计报告','模型设置']
    Connections {
        target: ui
        function onCompactChanged() {
            if (ui.compact && win.visibility === Window.Maximized) {
                win.wideWasMaximized = true
                win.showNormal()
            } else if (ui.compact) win.wideWasMaximized = false
            Qt.callLater(win.resizeForPage)
        }
        function onMessage(text) { notice.text = text; toast.open(); toastTimer.restart() }
    }
    function resizeCompactHeight() { if (ui.compact) height = compactHeight }
    function resizeForPage() {
        if (ui.compact) {
            win.width = onlineWidth
            resizeCompactHeight()
        } else {
            win.width = Math.min(1360, Math.max(minimumWidth, Screen.desktopAvailableWidth - 36))
            win.height = Math.min(896, Math.max(minimumHeight, Screen.desktopAvailableHeight - 64))
            if (wideWasMaximized) win.showMaximized()
        }
    }
    onCompactHeightChanged: Qt.callLater(win.resizeCompactHeight)
    component IconAction: ToolButton {
        id: tool
        property string glyph
        property string hint
        property bool lit: false
        property int iconSize: 20
        implicitWidth: win.narrow ? 32 : 36; implicitHeight: implicitWidth
        Accessible.name: hint
        ToolTip.visible: hovered; ToolTip.text: hint; ToolTip.delay: 420
        background: Rectangle {
            radius: 10; color: tool.hovered || tool.lit ? ui.soft : 'transparent'
            border.color: tool.visualFocus ? ui.accent : 'transparent'
            Behavior on color { ColorAnimation { duration: ui.motion * .65 } }
        }
        contentItem: Item { Glyph { anchors.centerIn: parent; width: tool.iconSize; height: width; glyph: tool.glyph; ink: tool.hovered || tool.lit ? ui.accent : ui.muted } }
    }
    header: Rectangle {
        visible: !ui.monitor
        height: visible ? (win.narrow ? 40 : 70) : 0
        color: ui.card
        Rectangle { width: parent.width; height: 1; anchors.bottom: parent.bottom; color: ui.line }
        RowLayout {
            anchors.fill: parent; anchors.leftMargin: win.narrow ? 8 : 24; anchors.rightMargin: win.narrow ? 4 : 8
            spacing: win.narrow ? 2 : 8
            Rectangle {
                visible: !win.narrow; implicitWidth: 36; implicitHeight: 36; radius: 12
                gradient: Gradient { GradientStop { position: 0; color: '#7777f9' } GradientStop { position: 1; color: '#484ad0' } }
                Glyph { width: 26; height: 26; anchors.centerIn: parent; glyph: 'local'; ink: 'white'; rotation: -9 }
            }
            Txt { visible: !win.narrow; text: '阅卷工坊'; font.pixelSize: 19; font.bold: true; Layout.rightMargin: win.width > 1080 ? 34 : 8 }
            Rectangle {
                id: rail
                objectName: 'navigationRail'
                property int unit: win.narrow ? 68 : win.width > 1080 ? 118 : 104
                Layout.preferredWidth: unit * 4 + 8; Layout.preferredHeight: win.narrow ? 36 : 44
                Layout.minimumWidth: unit * 4 + 8
                radius: 13; color: ui.bg
                Rectangle {
                    x: 4 + ui.page * rail.unit; y: 4; width: rail.unit; height: rail.height-8; radius: 10
                    color: ui.card; border.color: Qt.alpha(ui.accent,.13)
                    Behavior on x { NumberAnimation { duration: ui.motion + (ui.reduced ? 0 : 60); easing.type: Easing.OutQuint } }
                }
                Row {
                    anchors.centerIn: parent
                    Repeater {
                        model: win.labels
                        delegate: AbstractButton {
                            id: tab
                            required property string modelData
                            required property int index
                            readonly property bool chosen: ui.page === index
                            width: rail.unit; height: rail.height - 8; text: modelData
                            Accessible.name: modelData
                            onClicked: ui.go(index)
                            background: Rectangle { radius: 10; color: tab.hovered && !tab.chosen ? Qt.alpha(ui.accent,.06) : 'transparent'; border.color: tab.visualFocus ? ui.accent : 'transparent' }
                            contentItem: Item {
                                Row {
                                    spacing: 7; anchors.centerIn: parent
                                    Glyph { visible: !win.narrow; glyph: ['online','local','report','settings'][tab.index]; ink: label.color }
                                    Txt { id: label; height: 20; text: tab.modelData; color: tab.chosen ? ui.accent : ui.muted; font.bold: tab.chosen; font.pixelSize: win.narrow ? 11 : 14; Behavior on color { ColorAnimation { duration: ui.motion*.65 } } }
                                }
                            }
                        }
                    }
                }
            }
            Rectangle {
                objectName: 'modelConnectionBadge'
                implicitHeight: 20; implicitWidth: statusRow.implicitWidth + (win.narrow ? 10 : 14); radius: 10
                color: ui.modelOnline ? Qt.alpha(ui.good,.12) : Qt.alpha(ui.bad,.12)
                border.color: ui.modelOnline ? Qt.alpha(ui.good,.4) : Qt.alpha(ui.bad,.4)
                Row {
                    id: statusRow
                    anchors.centerIn: parent; spacing: win.narrow ? 3 : 5
                    Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: 5; height: 5; radius: 3
                        color: ui.modelOnline ? ui.good : ui.bad
                    }
                    Txt {
                        font.pixelSize: win.narrow ? 10 : 11
                        text: ui.modelStatus
                        color: ui.modelOnline ? ui.good : ui.bad
                    }
                }
            }
            Item { Layout.fillWidth: true }
            Txt {
                visible: !win.narrow; text: ui.modelName; color: ui.muted; elide: Text.ElideRight
                font.pixelSize: 12; Layout.maximumWidth: 220
            }
            Rectangle { visible: !win.narrow; implicitHeight: 20; implicitWidth: 1; color: ui.line; Layout.leftMargin: 6 }
            IconAction { visible: !win.narrow; glyph: 'motion'; hint: ui.reduced ? '恢复动画' : '减少动态效果'; lit: ui.reduced; onClicked: ui.reduced = !ui.reduced }
            IconAction {
                objectName: 'themeButton'
                implicitWidth: win.narrow ? 26 : 30; iconSize: 15
                glyph: ui.dark ? 'sun' : 'moon'; hint: ui.dark ? '浅色模式' : '深色模式'; onClicked: ui.dark = !ui.dark
            }
        }
    }
    Item {
        anchors.fill: parent; anchors.margins: ui.monitor ? 2 : win.narrow ? 6 : 16
        Repeater {
            model: win.pages
            delegate: Loader {
                id: pane
                required property int index
                required property string modelData
                objectName: 'pane' + index
                property bool selected: ui.page === index
                property bool visited: false
                onSelectedChanged: if (selected) visited = true
                active: selected || visited || index === 0
                source: modelData; asynchronous: true
                anchors.fill: parent; enabled: selected; visible: selected
                onVisibleChanged: if (visible && status === Loader.Ready) entrance.restart()
                onLoaded: {
                    if (index === 0) win.onlinePage = item
                    if (index === 1) win.localPage = item
                    if (index === 2) win.reportsPage = item
                    if (visible) entrance.restart()
                }
                ParallelAnimation {
                    id: entrance
                    NumberAnimation { target: pane; property: 'opacity'; from: .3; to: 1; duration: ui.motion; easing.type: Easing.OutCubic }
                    NumberAnimation { target: lift; property: 'y'; from: 9; to: 0; duration: ui.motion; easing.type: Easing.OutCubic }
                }
                transform: Translate { id: lift }
                BusyIndicator { anchors.centerIn: parent; running: pane.status === Loader.Loading }
                Txt { anchors.centerIn: parent; visible: pane.status === Loader.Error; text: '无法加载' + win.labels[pane.index]; color: ui.bad }
            }
        }
    }
    Popup {
        id: toast
        parent: Overlay.overlay; x: (parent.width-width)/2; y: parent.height-height-26
        width: Math.min(parent.width-32,notice.implicitWidth+42); padding: 14; z: 1000
        background: Rectangle { color: ui.dark ? '#414c69' : '#233252'; radius: 14 }
        contentItem: Txt { id: notice; color: 'white'; wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter; maximumLineCount: 5; elide: Text.ElideRight }
        enter: Transition { NumberAnimation { property: 'opacity'; from: 0; to: 1; duration: ui.motion*.7 } }
        exit: Transition { NumberAnimation { property: 'opacity'; to: 0; duration: ui.motion*.7 } }
        Timer { id: toastTimer; interval: 3600; onTriggered: toast.close() }
    }
}
