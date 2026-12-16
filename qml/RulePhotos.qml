import QtQuick
import QtQuick.Layouts

Rectangle {
    id: card
    required property var dialog
    required property string title
    property var photos: []
    property bool saved: false
    readonly property bool pending: photos.length > 0 && !saved
    readonly property bool active: dialog.activeCard === card
    implicitHeight: contents.implicitHeight + 24
    color: ui.bg; radius: 12
    border.color: active ? ui.accent : ui.line
    TapHandler { onPressedChanged: if (pressed) card.dialog.activeCard = card }

    function change(items) {
        photos = items
        saved = false
        dialog.error = ""
        dialog.status = ""
    }
    function add(urls) {
        if (photos.length + urls.length > 3) return dialog.fail("每栏最多添加 3 张图片")
        const items = photos.slice()
        for (const url of urls) {
            const image = ui.ruleImage(url)
            if (!image.startsWith("data:image/jpeg;base64,")) return dialog.fail(image)
            if (image.length > 8000000) return dialog.fail("图片太大，请只截取本题")
            items.push(image)
        }
        change(items)
    }

    ColumnLayout {
        id: contents
        x: 12; y: 12; width: parent.width - 24; spacing: 8
        RowLayout {
            Txt { text: card.title; font.bold: true; Layout.fillWidth: true }
            Txt { text: card.saved ? "已提交" : card.photos.length + " / 3"; color: card.saved ? ui.good : ui.muted }
        }
        RowLayout {
            enabled: !card.dialog.busy && card.photos.length < 3
            Btn { text: "框选截图"; kind: "soft"; onClicked: card.dialog.capture(card) }
            Btn { text: "选图片"; onClicked: card.dialog.pick(card) }
            Btn { text: "粘贴"; onClicked: { card.dialog.activeCard = card; card.add([""]) } }
        }
        RowLayout {
            visible: card.photos.length > 0
            Repeater {
                model: card.photos
                delegate: Rectangle {
                    id: thumb
                    required property int index
                    required property string modelData
                    implicitWidth: Math.min(128, (contents.width - 12) / 3); implicitHeight: 80
                    color: "white"; radius: 6
                    Image {
                        anchors.fill: parent; anchors.margins: 4
                        source: thumb.modelData; cache: false; asynchronous: true
                        sourceSize.width: 240; sourceSize.height: 160; fillMode: Image.PreserveAspectFit
                    }
                    Btn {
                        anchors.right: parent.right; text: "×"; width: 26; height: 26; horizontalPadding: 0
                        enabled: !card.dialog.busy
                        Accessible.name: "移除第 " + (thumb.index + 1) + " 张图片"
                        onClicked: {
                            const items = card.photos.slice()
                            items.splice(thumb.index, 1)
                            card.change(items)
                        }
                    }
                }
            }
        }
    }
}
