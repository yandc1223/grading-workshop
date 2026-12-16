import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    enter: Reveal {}
    exit: Reveal { closing: true }
    id: auth
    width: 430
    height: Math.min(522, parent.height - 12)
    modal: true
    focus: true
    padding: 22
    closePolicy: Popup.CloseOnEscape
    background: Panel {}
    signal authorized(var data)
    signal chosen(string name)
    property int revision: 0
    property bool inFlight: false
    property string message: ''
    property string accountNotice: ''
    property bool failed: false
    property var models: []
    property string loginId: ''
    property double expires: 0

    onOpened: begin()
    onClosed: {
        ++revision
        timer.stop()
        code.source = ''
        loginId = ''
        models = []
    }
    function fail(reason) {
        timer.stop()
        code.source = ''
        failed = true
        message = reason
    }
    function begin() {
        const token = ++revision
        failed = false
        accountNotice = ''
        message = '正在获取二维码…'
        inFlight = true
        function error(reason) {
            inFlight = false
            if (token === revision) fail('获取二维码失败：' + reason)
        }
        ui.call('GET', '/api/hub/status', null, function(info) {
            if (revision !== token) { inFlight = false; return }
            if (!info.available) { error(info.error || '内嵌网关不可用'); return }
            ui.call('POST', '/api/hub/oauth/start', {}, function(data) {
                inFlight = false
                if (revision !== token) return
                if (!data.qr || !data.login_id) { fail('未获取有效二维码，请重试'); return }
                loginId = String(data.login_id)
                expires = Date.now() + (data.expires_in || 600) * 1000
                message = '请用 WorkBuddy 手机客户端扫码授权'
                code.source = data.qr
                if (!failed) timer.restart()
            }, error)
        }, error)
    }
    function poll() {
        if (Date.now() >= expires) { fail('二维码已过期，请重新获取'); return }
        const token = revision
        inFlight = true
        ui.call('POST', '/api/hub/oauth/poll', {login_id: loginId}, function(data) {
            inFlight = false
            if (!data.done) {
                if (token === revision) timer.restart()
                return
            }
            const changes = data.account_prune || {}
            const notices = []
            function names(list) { return list.map(a => a.name || '#' + a.id).join('、') }
            if (changes.removed?.length) notices.push('已删除旧账号：' + names(changes.removed))
            if (changes.disabled?.length) notices.push('已停用旧账号：' + names(changes.disabled))
            accountNotice = notices.join('；')
            if (token !== revision) {
                ui.toast('授权已完成。返回模型设置可查看，当前阅卷设置未改变。' + accountNotice)
                return
            }
            authorized(data)
            code.source = ''
            models = data.models || []
            if (!models.length) { fail('授权成功，但该账号没有支持图片的模型，无法用于阅卷。'); return }
            choice.currentIndex = Math.max(0, models.indexOf(data.model))
            message = '授权成功。选择阅卷模型后，点击「使用此模型」即可启用。'
        }, function(reason) {
            inFlight = false
            if (token === revision) fail('授权失败：' + reason)
        })
    }
    Timer { id: timer; interval: 2500; onTriggered: auth.poll() }
    contentItem: ColumnLayout {
        spacing: 12
        Txt { text: 'WorkBuddy 扫码接入'; font.pixelSize: 18; font.bold: true }
        Flickable {
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: width
            contentHeight: body.implicitHeight
            clip: true
            ScrollBar.vertical: ScrollBar {}
            ColumnLayout {
                id: body
                width: parent.width
                spacing: 14
                Txt {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    color: auth.failed ? ui.bad : ui.muted
                    text: auth.message
                }
                Rectangle {
                    Layout.alignment: Qt.AlignHCenter
                    implicitWidth: 274
                    implicitHeight: 274
                    color: 'white'
                    radius: 12
                    visible: code.source.toString() !== ''
                    Image {
                        id: code
                        anchors { fill: parent; margins: 12 }
                        cache: false
                        smooth: false
                        fillMode: Image.PreserveAspectFit
                        onStatusChanged: if (status === Image.Error) auth.fail('二维码加载失败，请重新获取')
                    }
                }
                Txt {
                    Layout.fillWidth: true
                    visible: code.source.toString() !== ''
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    color: ui.bad
                    text: '请不要选择教育旗舰版'
                }
                Pick {
                    id: choice
                    Layout.fillWidth: true
                    visible: auth.models.length > 0
                    model: auth.models
                }
                Txt {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    color: ui.muted
                    text: auth.accountNotice
                }
            }
        }
        RowLayout {
            Item { Layout.fillWidth: true }
            Btn { text: '关闭'; onClicked: auth.close() }
            Btn { visible: auth.failed; text: '重新获取'; onClicked: auth.begin() }
            Btn {
                visible: auth.models.length > 0
                kind: 'primary'
                text: '使用此模型'
                onClicked: { auth.chosen(choice.currentText); auth.close() }
            }
        }
    }
}
