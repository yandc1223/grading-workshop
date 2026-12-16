import QtQuick
import QtQuick.Layouts

Rectangle {
    id: guide
    required property string scoreLabel
    required property bool submit
    implicitHeight: 166; radius: 13; clip: true
    gradient: Gradient {
        orientation: Gradient.Horizontal
        GradientStop { position: 0; color: ui.soft }
        GradientStop { position: 1; color: ui.dark ? '#193739' : '#ddf5f1' }
    }
    Rectangle { x: -48; y: 88; width: 160; height: width; radius: 80; color: Qt.alpha(ui.accent,.06) }
    Rectangle { x: parent.width-98; y: -45; width: 140; height: width; radius: 70; color: Qt.alpha(ui.good,.055) }
    RowLayout {
        anchors.fill: parent; anchors.margins: 19; spacing: 20
        ColumnLayout {
            spacing: 9; Layout.minimumWidth: 120
            Txt { text: '标记示意'; font.pixelSize: 16; font.bold: true; Layout.bottomMargin: 4 }
            Repeater {
                model: ['框出答案区', '定位' + guide.scoreLabel, guide.submit ? '标记提交按钮' : '试运行核对分数']
                RowLayout {
                    spacing: 8
                    Rectangle {
                        implicitWidth: 20; implicitHeight: 20; radius: 7; color: index === 1 ? ui.good : ui.accent
                        Txt { anchors.centerIn: parent; text: index+1; font.bold: true; font.pixelSize: 11; color: ui.dark ? ui.bg : 'white' }
                    }
                    Txt { text: modelData; font.pixelSize: 12 }
                }
            }
        }
        Item {
            Layout.fillWidth: true; Layout.fillHeight: true
            Rectangle { anchors.fill: parent; anchors.topMargin: 6; anchors.bottomMargin: -6; radius: 12; color: Qt.alpha(ui.ink,.08) }
            Rectangle {
                anchors.fill: parent; color: ui.card; radius: 12
                Row {
                    x: 12; y: 10; spacing: 4
                    Repeater { model: 3; Rectangle { width: 6; height: 6; radius: 3; color: [ui.accent,ui.good,ui.line][index] } }
                }
                Rectangle { width: parent.width; height: 1; y: 25; color: ui.line }
                Rectangle {
                    id: selection
                    x: 12; y: 37; width: (parent.width-36)*.68; height: parent.height-49
                    radius: 4; color: Qt.alpha(ui.accent,.06); border.color: ui.accent
                    Repeater { model: 4; Rectangle { width: 6; height: 6; radius: 2; color: ui.accent; x: index%2 ? selection.width-3 : -3; y: index>1 ? selection.height-3 : -3 } }
                    Column {
                        anchors.centerIn: parent; width: parent.width*.8; spacing: 8
                        Repeater { model: [.6,1,.91,.76]; Rectangle { height: 4; width: parent.width*modelData; radius: 2; color: Qt.alpha(ui.accent,index ? .19 : .44) } }
                    }
                }
                Column {
                    x: selection.width+24; y: 37; spacing: 10; width: parent.width-x-12
                    Rectangle { width: parent.width; height: 30; radius: 6; color: Qt.alpha(ui.good,.08); border.color: ui.good; Txt { anchors.centerIn: parent; color: ui.good; text: '得分'; font.pixelSize: 11 } }
                    Rectangle { width: parent.width; height: 39; radius: 6; color: ui.soft; Txt { anchors.centerIn: parent; text: guide.submit ? '提交' : '↵'; color: ui.accent; font.bold: true; font.pixelSize: guide.submit ? 11 : 19 } }
                }
            }
        }
    }
}
