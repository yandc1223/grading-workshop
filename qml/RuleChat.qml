import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

RuleDialog {
    id: chat
    readonly property bool keyMode: topic.question_type === host.bubbleType
    readonly property string label: keyMode ? "标准答案" : "评分规则"
    readonly property string latest: (keyMode ? topic.answer_key : topic.rubric) || ""
    property var messages: []
    property string status
    property int turnToken: 0

    function begin(c, key) {
        topic = c
        original = key
        ++turnToken
        messages = []
        history.clear()
        status = "使用当前配置的模型，填入前请核对内容。"
        error = ""
        input.clear()
        history.append({user: false, instruction: true, draft: "", fresh: false,
            body: keyMode ? "请发教师答案，或提供完整原题和选项让我拟答。"
                : c.prompt || c.reference ? "已读取题目资料。可以直接起草，或告诉我各小题的分值和给分要求。"
                : "请提供题干、参考答案和各得分点的分值，也可以粘贴已有规则一起修改。"})
        open()
        input.forceActiveFocus()
    }

    function send(text, shortcut) {
        const content = text.trim()
        if (!content || busy || !current()) return
        if (content.length > 32000) return fail("消息不能超过 32000 字")
        const turn = {role: "user", content: content}
        const turns = messages.concat([turn]).slice(-21)
        busy = true
        error = ""
        status = ""
        history.append({user: true, instruction: false, body: content, draft: "", fresh: false})
        Qt.callLater(list.positionViewAtEnd)
        const ticket = ++turnToken
        ui.call("POST", "/api/rubric/chat", {context: topic, messages: turns}, function(data) {
            // A late reply may belong to a previous question or a closed sheet.
            if (ticket !== chat.turnToken || !chat.current()) return
            const draft = (data.draft || "").trim()
            const reply = data.reply || ""
            if (draft) {
                const c = Object.assign({}, chat.topic)
                c[chat.keyMode ? "answer_key" : "rubric"] = draft
                chat.topic = c
            }
            history.append({user: false, instruction: false, body: reply, draft: chat.latest, fresh: !!draft})
            const answer = reply + (draft ? "\n\n" + chat.label + "草稿\n" + draft : "")
            chat.messages = turns.concat([{role: "assistant", content: answer.slice(0,32000)}])
            if (!shortcut) input.clear()
            chat.busy = false
            chat.status = "填入前请核对内容。"
            input.forceActiveFocus()
            Qt.callLater(list.positionViewAtEnd)
        }, function(message) {
            if (ticket !== chat.turnToken) return
            history.remove(history.count - 1)
            chat.fail(message)
            input.forceActiveFocus()
        })
    }

    ListModel { id: history }
    contentItem: ColumnLayout {
        spacing: 10
        RowLayout {
            Txt { text: chat.label + "助手"; font.pixelSize: 19; font.bold: true; Layout.fillWidth: true }
            Btn { text: chat.busy ? "后台处理 · 关闭" : "关闭"; kind: "ghost"; onClicked: {
                ++chat.turnToken; chat.busy = false; chat.close()
            } }
        }
        Txt {
            Layout.fillWidth: true; wrapMode: Text.Wrap; color: ui.muted; font.pixelSize: 13
            textFormat: Text.PlainText
            text: [chat.topic.mode, chat.topic.grade, chat.topic.subject, chat.topic.question_type,
                chat.topic.sub_count + " 小题", "满分 " + chat.topic.full_score, "分度值 " + chat.topic.step].join(" · ")
        }
        ListView {
            id: list
            clip: true; spacing: 10; model: history
            Layout.fillWidth: true; Layout.fillHeight: true
            ScrollBar.vertical: ScrollBar {}
            delegate: Rectangle {
                id: message
                required property bool user
                required property bool instruction
                required property string body
                required property string draft
                required property bool fresh
                width: list.width - 32; x: user ? 20 : 0
                height: block.implicitHeight + 24; radius: 12
                color: user ? ui.soft : ui.bg
                ColumnLayout {
                    id: block
                    width: parent.width - 24; x: 12; y: 12; spacing: 8
                    Txt { text: message.user ? "我" : "AI 助手"; font.bold: true; color: ui.accent; font.pixelSize: 12 }
                    Txt {
                        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        text: message.body; visible: !!text
                    }
                    Txt {
                        visible: !message.user && !message.instruction
                        color: ui.muted; font.pixelSize: 13
                        text: message.fresh ? chat.label + "草稿" : (message.draft ? "未生成新草稿，沿用上一版" : "暂无可填入内容")
                    }
                    Txt {
                        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        text: message.draft; visible: !!text
                    }
                    Btn {
                        visible: !message.user && !message.instruction
                        text: "填入" + chat.label; kind: "primary"
                        enabled: !chat.busy && !!message.draft
                        onClicked: {
                            if (!chat.current()) return
                            chat.host.applyDraft(message.draft)
                            chat.sync()
                            chat.status = "已填入" + chat.label + "，可继续修改。"
                            chat.error = ""
                        }
                    }
                }
            }
        }
        Txt {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            text: chat.busy ? "AI 正在回复…" : chat.error || chat.status
            color: chat.error ? ui.bad : ui.muted; font.pixelSize: 13
        }
        RowLayout {
            Btn {
                text: "起草" + chat.label; enabled: !chat.busy; kind: "soft"
                onClicked: chat.send("请根据当前题目信息和已有材料起草" + chat.label + "。", true)
            }
            Btn {
                text: chat.keyMode ? "检查当前答案" : "检查当前规则"; enabled: !chat.busy && !!chat.latest
                onClicked: chat.send("请检查当前" + chat.label + "，指出具体问题和需要确认的内容。", true)
            }
        }
        RowLayout {
            ScrollView {
                Layout.fillWidth: true; Layout.preferredHeight: 86; clip: true
                Memo {
                    id: input
                    placeholderText: "输入要求，Shift + Enter 换行"
                    readOnly: chat.busy; wrapMode: TextEdit.Wrap
                    Keys.onPressed: function(event) {
                        if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) &&
                            !(event.modifiers & Qt.ShiftModifier) && !input.inputMethodComposing) {
                            event.accepted = true
                            chat.send(text, false)
                        }
                    }
                }
            }
            Btn { text: "发送"; kind: "primary"; enabled: !chat.busy && !!input.text.trim(); onClicked: chat.send(input.text, false) }
        }
    }
}
