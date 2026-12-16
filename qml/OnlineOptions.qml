import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    enter: Reveal {}
    exit: Reveal { closing: true }
    id: popup
    objectName: 'onlineBatchOptions'
    property var original: ({})
    property bool saving: false
    signal save(var options)
    readonly property var keys: ["enter", "double_enter", "", "button_enter", "auto"]
    function showSettings(o) {
        original = o
        mode.currentIndex = o.score_mode === "parts" ? 1 : 0
        method.currentIndex = o.output_method === "buttons" ? 1 : 0
        const index = keys.indexOf(o.key)
        submit.currentIndex = index < 0 ? keys.indexOf(o.output_method === 'buttons' ? 'auto' : 'enter') : index
        limit.checked = o.limit_enabled
        count.text = String(o.limit)
        wait.text = String(o.wait_seconds)
        twice.checked = o.double_pass
        open()
    }
    anchors.centerIn: parent
    width: Math.min(parent.width, 440); height: Math.min(parent.height, body.implicitHeight + 40)
    padding: 18; modal: true; focus: true
    closePolicy: saving ? Popup.NoAutoClose : Popup.CloseOnEscape | Popup.CloseOnPressOutside
    background: Panel {}
    contentItem: ScrollView {
        id: scroll; clip: true; contentWidth: availableWidth
        ColumnLayout {
            id: body; width: scroll.availableWidth; spacing: 12; enabled: !popup.saving
            Txt { text: "批量设置"; font.pixelSize: 18; font.bold: true }
            GridLayout {
                columns: 2; Layout.fillWidth: true; columnSpacing: 10; rowSpacing: 10
                Txt { text: "打分方式"; color: ui.muted }
                Pick { id: mode; model: ["填总分", "按小题分别打分"]; Layout.fillWidth: true }
                Txt { text: "分数输出"; color: ui.muted }
                Pick {
                    id: method; objectName: 'onlineScoreOutput'
                    model: ["输入得分框", "点击打分按钮"]; Layout.fillWidth: true
                    // 仅在用户选择按钮输出时带出默认值；重新打开时保留手动保存的选项。
                    onActivated: index => {
                        if (index === 1 && popup.original.output_method !== 'buttons') submit.currentIndex = popup.keys.indexOf('auto')
                    }
                }
                Txt { text: "提交方式"; color: ui.muted }
                Pick { id: submit; objectName: 'onlineSubmitMethod'; model: ["按回车", "按两次回车", "点击提交按钮", "点击提交后回车", "平台自动提交"]; Layout.fillWidth: true }
                Txt { text: "等待秒数"; color: ui.muted }
                Field { id: wait; Layout.fillWidth: true; placeholderText: "0 至 30 秒"; validator: IntValidator { bottom: 0; top: 30 } }
                CheckBox { id: limit; text: "限制份数" }
                Field { id: count; Layout.fillWidth: true; enabled: limit.checked; validator: IntValidator { bottom: 1 } }
            }
            CheckBox { id: twice; text: "双次评分" }
            Txt { text: "修改打分方式或分数输出后，需要重新框选区域。"; color: ui.muted; wrapMode: Text.Wrap; Layout.fillWidth: true; font.pixelSize: 13 }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Btn { text: "取消"; onClicked: popup.close() }
                Btn {
                    text: popup.saving ? "保存中…" : "保存设置"; kind: "primary"
                    enabled: wait.acceptableInput && (!limit.checked || count.acceptableInput)
                    onClicked: popup.save(Object.assign({}, popup.original, {
                        score_mode: mode.currentIndex ? "parts" : "total", output_method: method.currentIndex ? "buttons" : "field",
                        key: popup.keys[submit.currentIndex], double_pass: twice.checked, wait_seconds: Number(wait.text),
                        limit_enabled: limit.checked, limit: count.acceptableInput ? Number(count.text) : popup.original.limit
                    }))
                }
            }
        }
    }
}
