import QtQuick
import QtQuick.Controls

Popup {
    enter: Reveal {}
    exit: Reveal { closing: true }
    required property var host
    property var topic: ({})
    property string original
    property bool busy: false
    property string error
    readonly property string stale: "题目或设置已变更，请关闭后重新打开。"
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(720, parent ? parent.width - 20 : 720)
    height: Math.min(700, parent ? parent.height - 20 : 700)
    modal: true
    focus: true
    padding: width < 500 ? 12 : 20
    closePolicy: Popup.CloseOnEscape
    background: Panel {}

    function fail(message) {
        busy = false
        error = message || "操作失败，请重试"
    }
    function current() {
        if (host.valid(original)) return true
        fail(stale)
        return false
    }
    function sync() {
        original = host.key()
        topic = host.snapshot()
    }
}
