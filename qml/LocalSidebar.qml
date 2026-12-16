import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// 左侧栏：考试项目 + 题目列表，与 3.0.0 的位置和分组一致。
Panel {
    id: side
    required property var host
    implicitWidth: 196
    radius: 12

    component GroupHead: RowLayout {
        property string title
        property string removeLabel: '删除'
        property string addLabel: '＋ 新建'
        property bool canRemove: false
        property bool canAdd: true
        signal remove()
        signal add()
        Layout.fillWidth: true; spacing: 4
        Txt { text: parent.title; font.bold: true; font.pixelSize: 14; Layout.fillWidth: true }
        Btn {
            text: parent.removeLabel; compact: true
            enabled: parent.canRemove; onClicked: parent.remove()
        }
        Btn {
            text: parent.addLabel; compact: true; kind: 'soft'
            enabled: parent.canAdd; onClicked: parent.add()
        }
    }

    component Row2: Rectangle {
        id: row
        property string title
        property string meta
        property string badge
        property bool chosen: false
        implicitHeight: 46; radius: 9
        color: chosen ? ui.soft : 'transparent'
        border.color: chosen ? Qt.alpha(ui.accent,.45) : 'transparent'
        Behavior on color { ColorAnimation { duration: ui.motion * .6 } }
        Rectangle {
            id: tag
            visible: !!row.badge
            anchors.left: parent.left; anchors.leftMargin: 8; anchors.verticalCenter: parent.verticalCenter
            implicitWidth: Math.max(24, badgeText.implicitWidth + 12); implicitHeight: 22; radius: 7
            color: row.chosen ? ui.accent : ui.bg
            Txt {
                id: badgeText; anchors.centerIn: parent; text: row.badge; font.pixelSize: 11
                color: row.chosen ? 'white' : ui.muted; font.bold: row.chosen
            }
        }
        ColumnLayout {
            anchors.left: tag.visible ? tag.right : parent.left
            anchors.leftMargin: tag.visible ? 8 : 10
            anchors.right: parent.right; anchors.rightMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            spacing: 1
            Txt {
                Layout.fillWidth: true; elide: Text.ElideRight; text: row.title
                font.pixelSize: 13; font.bold: row.chosen; color: row.chosen ? ui.accent : ui.ink
            }
            Txt { Layout.fillWidth: true; elide: Text.ElideRight; text: row.meta; font.pixelSize: 11; color: ui.muted; visible: !!row.meta }
        }
    }

    ColumnLayout {
        anchors.fill: parent; anchors.margins: 10; spacing: 8
        GroupHead {
            title: '考试项目'; canRemove: side.host.ready && side.host.editable
            canAdd: !side.host.busy
            onRemove: side.host.removeProject()
            onAdd: side.host.newProject()
        }
        ListView {
            id: projectList
            Layout.fillWidth: true; Layout.preferredHeight: Math.min(contentHeight, 150)
            Layout.minimumHeight: 52
            clip: true; spacing: 4; boundsBehavior: Flickable.StopAtBounds
            model: side.host.projects
            delegate: Row2 {
                required property var modelData
                width: projectList.width
                title: modelData.name
                meta: [modelData.grade, modelData.subject].filter(Boolean).join(' · ')
                chosen: modelData.id === side.host.project.id
                HoverHandler { cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: side.host.load(modelData.id) }
            }
            Txt {
                visible: !side.host.projects.length
                width: projectList.width; horizontalAlignment: Text.AlignHCenter
                text: '还没有考试项目'; color: ui.muted; font.pixelSize: 12
            }
        }
        Rectangle { Layout.fillWidth: true; height: 1; color: ui.line }
        GroupHead {
            title: '题目列表'; addLabel: '＋ 添加'
            canAdd: side.host.editable
            canRemove: side.host.editable && !!side.host.question
            onRemove: side.host.removeQuestion()
            onAdd: side.host.addQuestion()
        }
        ListView {
            id: questionList
            Layout.fillWidth: true; Layout.fillHeight: true
            clip: true; spacing: 4; boundsBehavior: Flickable.StopAtBounds
            model: {
                side.host.change
                return side.host.project.questions || []
            }
            delegate: Row2 {
                required property var modelData
                required property int index
                width: questionList.width
                badge: String(modelData.index)
                title: modelData.title || ('第' + modelData.index + '题')
                meta: modelData.full_score + ' 分'
                chosen: index === side.host.qi
                HoverHandler { cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: side.host.selectQuestion(index) }
            }
            Txt {
                visible: !(side.host.project.questions || []).length
                width: questionList.width; horizontalAlignment: Text.AlignHCenter
                text: side.host.ready ? '还没有题目' : '先新建或选择项目'
                color: ui.muted; font.pixelSize: 12
            }
        }
        Rectangle { Layout.fillWidth: true; height: 1; color: ui.line }
        Btn {
            Layout.fillWidth: true; text: '导入答题卡'; kind: 'soft'
            enabled: side.host.editable; onClicked: side.host.choose('cards')
        }
        Txt {
            Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter
            color: ui.muted; font.pixelSize: 11
            text: side.host.hasPaper
                ? [side.host.project.page_count + ' 页',
                   Math.ceil(side.host.project.page_count / (side.host.project.pages_per_student || 1)) + ' 份',
                   '每份 ' + (side.host.project.pages_per_student || 1) + ' 页'].join(' · ')
                : '导入后自动显示页数'
        }
    }
}
