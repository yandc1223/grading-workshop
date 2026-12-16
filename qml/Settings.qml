import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: page
    implicitWidth: 900
    implicitHeight: 550
    property var profiles: []
    property string activeId: ""
    property var savedModel: ({})
    property var capacity: null
    property var workBuddy: ({models: [], active: '', message: ''})
    property bool readingWorkBuddy: false
    property int workBuddyRevision: 0
    property bool loaded: false
    property bool busy: false
    property int probeRevision: 0
    property int capacityRevision: 0
    property bool testing: false
    property string result: ""
    property bool success: false
    property var suggestions: []
    property bool ready: false
    property int loadedDpi: 200
    readonly property bool locked: busy || auth.visible || auth.inFlight

    Component.onCompleted: {
        ready = true
        if (visible) reload()
    }
    onVisibleChanged: {
        if (!visible) { auth.revision++; auth.inFlight = false; auth.close() }
        else if (ready && !loaded && !busy) reload()
        else if (ready && loaded) { refreshCapacity(); refreshWorkBuddy() }
    }

    function newId() {
        return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function(c) {
            const n = Math.floor(Math.random() * 16)
            return (c === 'x' ? n : ((n & 3) | 8)).toString(16)
        })
    }
    function resetTest() {
        ++probeRevision
        testing = false
        result = ''
        suggestions = []
    }
    function showProfile(index) {
        const p = profiles[index] || {}
        const m = p.model || {}
        profileName.text = p.name || ''
        endpoint.text = m.base_url || ''
        key.text = m.api_key || ''
        modelName.text = m.model || ''
        concurrency.text = String(m.concurrency ?? 2)
        timeout.text = String(m.timeout ?? 180)
        tokens.text = String(m.max_tokens ?? 4096)
        resetTest()
    }
    function populate(data) {
        const items = (data.model_profiles || []).slice()
        savedModel = data.model || {}
        let index = items.findIndex(p => p.id === data.active_model_profile)
        if (index < 0) index = items.length
        activeId = items[index]?.id || newId()
        items[index] = { id: activeId, name: items[index]?.name || '', model: savedModel }
        profiles = items
        profile.model = items.map(p => (p.name || p.model.model || '离线模拟')
                                  + (p.id === activeId ? '（使用中）' : '')).concat(['＋ 新增模型配置'])
        profile.currentIndex = index
        dpi.text = String(data.grading?.dpi || 200)
        loadedDpi = Number(dpi.text)
        showProfile(index)
        loaded = true
        refreshCapacity()
    }
    function reload() {
        busy = true
        resetTest()
        ui.call('GET', '/api/settings', null, function(data) {
            busy = false
            populate(data)
            refreshWorkBuddy()
        }, function(message) {
            busy = false
            ui.toast('读取模型设置失败：' + message)
        })
    }
    function refreshCapacity() {
        const version = ++capacityRevision
        capacity = null
        ui.call('GET', '/api/hub/concurrency', null, function(data) {
            if (version === capacityRevision) capacity = data
        }, function(message) {
            if (version === capacityRevision) capacity = {error: message}
        })
    }
    function refreshWorkBuddy() {
        const revision = ++workBuddyRevision
        readingWorkBuddy = true
        ui.call('GET', '/api/hub/model-choice', null, function(data) {
            if (revision !== workBuddyRevision) return
            readingWorkBuddy = false
            const models = data.models || []
            workBuddy = {models: models, active: data.active || '', message: !data.authorized
                ? '尚未扫码接入。' : !models.length ? '当前授权没有可用的视觉模型。' : ''}
            hubModel.currentIndex = Math.max(0, models.indexOf(workBuddy.active))
        }, function(message) {
            if (revision !== workBuddyRevision) return
            readingWorkBuddy = false
            workBuddy = {models: [], active: '', message: message}
        })
    }
    function switchWorkBuddy(name) {
        if (!name || busy) return
        if (formDirty()) { pendingModel = name; confirmApply.open(); return }
        doSwitchWorkBuddy(name)
    }
    property string pendingModel: ''
    function formDirty() {
        if (!loaded) return false
        const m = draft(), old = profiles[profile.currentIndex]?.model || {}
        return ['base_url','api_key','model','concurrency','timeout','max_tokens'].some(k => String(m[k] ?? '') !== String(old[k] ?? ''))
            || profileName.text.trim() !== (profiles[profile.currentIndex]?.name || '')
            || String(loadedDpi) !== String(dpi.text)
    }
    function doSwitchWorkBuddy(name) {
        resetTest()
        busy = true
        ui.call('POST', '/api/hub/model-choice', {model: name}, function(data) {
            busy = false
            // 以切换响应为准；失败则保留原草稿，避免并发重读覆盖新模型。
            populate(data)
            refreshWorkBuddy()
            ui.modelChangedByUser()
            ui.refreshModel()
            ui.toast('已启用 ' + data.model.model)
        }, function(message) {
            busy = false
            ui.toast('切换模型失败：' + message)
            refreshWorkBuddy()
        })
    }
    function draft() {
        const previous = profiles[profile.currentIndex]?.model || {}
        return { base_url: endpoint.text.trim(), api_key: key.text.trim() || 'local',
                 model: modelName.text.trim(), temperature: previous.temperature ?? 0.2,
                 concurrency: Number(concurrency.text), timeout: Number(timeout.text),
                 max_tokens: Number(tokens.text) }
    }
    function probe() {
        const version = ++probeRevision
        testing = true
        result = ''
        suggestions = []
        ui.call('POST', '/api/model/ping', draft(), function(data) {
            if (version !== probeRevision) return
            testing = false
            success = !!data.ok
            result = data.detail || (success ? '连接正常' : '连接失败')
            suggestions = data.models || []
        }, function(message) {
            if (version !== probeRevision) return
            testing = false
            success = false
            result = '连接失败：' + message
        })
    }
    function save(thenSwitch = '') {
        for (const input of [concurrency, timeout, dpi, tokens]) {
            if (!input.acceptableInput) {
                input.forceActiveFocus()
                ui.toast(input === concurrency ? '并发数须为 1 到 32 的整数' : '超时、渲染精度和输出上限须为正整数')
                return
            }
        }
        const m = draft()
        doSave(m, thenSwitch)
    }
    function doSave(m, thenSwitch) {
        const changed = Object.keys(m).some(k => m[k] !== savedModel[k])
        const items = profiles.slice()
        const index = profile.currentIndex
        const id = items[index]?.id || newId()
        items[index] = {id: id, name: profileName.text.trim(), model: m}
        busy = true
        ui.call('POST', '/api/settings', {model: m, model_profiles: items,
                active_model_profile: id, grading: {dpi: Number(dpi.text)}}, function(data) {
            busy = false
            populate(data)
            if (changed) ui.modelChangedByUser()
            ui.refreshModel()
            if (thenSwitch) { doSwitchWorkBuddy(thenSwitch); return }
            refreshWorkBuddy()
            ui.toast(m.base_url ? '已启用 ' + (profileName.text || m.model || '模型配置') : '已启用离线模拟')
        }, function(message) {
            busy = false
            ui.toast('保存模型设置失败：' + message)
        })
    }

    SettingsAuth {
        id: auth
        anchors.centerIn: parent
        onAuthorized: function(data) {
            populate(data.settings)
            refreshWorkBuddy()
            if (data.model) ui.modelChangedByUser()
            ui.refreshModel()
        }
        onChosen: name => page.switchWorkBuddy(name)
    }
    Popup {
        id: confirmApply; parent: Overlay.overlay; anchors.centerIn: parent; modal: true; padding: 18; width: 390
        background: Panel {}
        contentItem: ColumnLayout {
            spacing: 12
            Txt { text: "有未保存的模型设置"; font.bold: true; font.pixelSize: 16 }
            Txt { text: "继续会切换模型。是否先保存当前表单修改？"; wrapMode: Text.Wrap; Layout.fillWidth: true }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Btn { text: "取消"; onClicked: confirmApply.close() }
                Btn { text: "先保存并继续"; kind: "primary"; onClicked: {
                    confirmApply.close()
                    page.save(page.pendingModel)
                } }
                Btn { text: "放弃修改并继续"; kind: "danger"; onClicked: {
                    confirmApply.close()
                    page.doSwitchWorkBuddy(page.pendingModel)
                } }
            }
        }
    }

    component Caption: Txt {
        color: ui.muted
        font.pixelSize: 13
        textFormat: Text.PlainText
    }
    component Positive: Field {
        Layout.fillWidth: true
        Layout.minimumWidth: 50
        validator: RegularExpressionValidator { regularExpression: /[1-9][0-9]{0,8}/ }
        inputMethodHints: Qt.ImhDigitsOnly
    }
    component Heading: Txt { font.pixelSize: 17; font.bold: true }
    ColumnLayout {
        anchors.fill: parent
        spacing: 12
        ScrollView {
            id: scroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            RowLayout {
                width: scroll.availableWidth - 10
                spacing: 14
                enabled: page.loaded && !page.locked
                Panel {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 440
                    Layout.fillHeight: true
                    implicitHeight: form.implicitHeight + 36
                    ColumnLayout {
                        id: form
                        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 18 }
                        spacing: 8
                        RowLayout {
                            Heading { text: '模型配置' }
                            Item { Layout.fillWidth: true }
                            Caption { text: '接口地址留空时使用离线模拟' }
                        }
                        GridLayout {
                            Layout.fillWidth: true
                            columns: 2
                            uniformCellWidths: true
                            columnSpacing: 14
                            rowSpacing: 6
                            Caption { text: '切换模型' }
                            Caption { text: '配置名称' }
                            Pick {
                                id: profile
                                Layout.fillWidth: true
                                Layout.minimumWidth: 80
                                onActivated: index => page.showProfile(index)
                            }
                            Field {
                                id: profileName
                                Layout.fillWidth: true
                                maximumLength: 60
                                placeholderText: '留空时使用模型名'
                            }
                            Caption { text: '接口地址  ·  OpenAI 兼容'; Layout.columnSpan: 2 }
                            Field {
                                id: endpoint
                                Layout.fillWidth: true
                                Layout.columnSpan: 2
                                placeholderText: 'http://127.0.0.1:11434/v1'
                                onTextEdited: page.resetTest()
                            }
                            Caption { text: '模型名' }
                            Caption { text: 'API Key' }
                            RowLayout {
                                Layout.fillWidth: true
                                Field {
                                    id: modelName
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 50
                                    placeholderText: 'qwen3-vl:8b'
                                    onTextEdited: { ++page.probeRevision; page.testing = false; page.result = '' }
                                }
                                Pick {
                                    visible: page.suggestions.length > 0
                                    Layout.preferredWidth: 78
                                    displayText: '可选'
                                    model: page.suggestions
                                    popup.width: Math.max(width, 260)
                                    onActivated: function(index) {
                                        modelName.text = page.suggestions[index]
                                        page.result = ''
                                    }
                                }
                            }
                            Field {
                                id: key
                                Layout.fillWidth: true
                                echoMode: TextInput.Password
                                placeholderText: '本地可填 local'
                                onTextEdited: page.resetTest()
                            }
                        }
                        Rectangle { Layout.fillWidth: true; Layout.topMargin: 6; implicitHeight: 1; color: ui.line }
                        Heading { text: '阅卷参数'; Layout.topMargin: 4 }
                        GridLayout {
                            Layout.fillWidth: true
                            columns: 2
                            uniformCellWidths: true
                            columnSpacing: 14
                            rowSpacing: 6
                            Caption { text: '并发数  ·  1–32' }
                            Caption { text: '超时（秒）' }
                            Positive { id: concurrency; validator: RegularExpressionValidator { regularExpression: /([1-9]|[12][0-9]|3[0-2])/ } }
                            Positive { id: timeout }
                            Caption { text: '渲染精度（DPI）' }
                            Caption { text: '输出上限（tokens）' }
                            Positive { id: dpi }
                            Positive { id: tokens }
                        }
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: false
                    Layout.preferredWidth: Math.min(390, scroll.availableWidth * 0.35)
                    Layout.minimumWidth: 285
                    Layout.fillHeight: true
                    spacing: 14
                    Panel {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        implicitHeight: scanBox.implicitHeight + 36
                        ColumnLayout {
                            id: scanBox
                            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 18 }
                            spacing: 12
                            Heading { text: 'WorkBuddy 接入' }
                            Caption {
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                text: '首次接入或更换账号时扫码；切换模型无需重新扫码。'
                            }
                            Caption {
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                visible: page.readingWorkBuddy || !!page.workBuddy.message || !!page.workBuddy.active
                                text: page.readingWorkBuddy ? '正在读取已授权模型…'
                                      : page.workBuddy.message || '当前使用：' + page.workBuddy.active
                            }
                            Pick {
                                id: hubModel; objectName: 'workBuddyModelPicker'
                                Layout.fillWidth: true
                                visible: page.workBuddy.models.length > 0
                                enabled: !page.readingWorkBuddy
                                model: page.workBuddy.models
                                Accessible.name: '选择 WorkBuddy 模型'
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                Btn {
                                    Layout.fillWidth: true
                                    text: '扫码接入'
                                    ToolTip.visible: hovered
                                    ToolTip.text: '扫码接入新账号后，网关仅保留新接入的账号。'
                                    onClicked: { page.resetTest(); auth.open() }
                                }
                                Btn { text: '刷新'; enabled: !page.readingWorkBuddy; onClicked: page.refreshWorkBuddy() }
                                Btn {
                                    text: '启用此模型'; kind: 'soft'
                                    visible: hubModel.visible
                                    enabled: hubModel.enabled && !!hubModel.currentText && hubModel.currentText !== page.workBuddy.active
                                    onClicked: page.switchWorkBuddy(hubModel.currentText)
                                }
                            }
                        }
                    }
                    Panel {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        implicitHeight: capBox.implicitHeight + 36
                        ColumnLayout {
                            id: capBox
                            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 18 }
                            spacing: 10
                            RowLayout {
                                Heading { text: '网关并发' }
                                Item { Layout.fillWidth: true }
                                Btn { text: '刷新'; onClicked: page.refreshCapacity() }
                            }
                            Txt {
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                textFormat: Text.PlainText
                                color: ui.accent
                                text: !page.capacity ? '正在读取可用并发…'
                                      : page.capacity.source !== 'hub' ? '暂时无法读取网关容量'
                                      : page.capacity.unauthorized ? '尚未扫码接入'
                                      : '当前可用 ' + page.capacity.effective + ' 路'
                            }
                            Caption {
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                text: !page.capacity ? '' : page.capacity.source !== 'hub'
                                      ? (page.capacity.error || '网关不可用') + '，批量阅卷按 1 路进行。'
                                      : page.capacity.unauthorized ? '扫码接入后会按账号实际能力自动设置并发。'
                                      : '当前密钥上限 ' + page.capacity.key_limit + ' 路，账号可用 ' + page.capacity.account_capacity + ' 路。'
                                      + (Number(concurrency.text) > page.capacity.effective ? '批量阅卷将自动限制为 ' + page.capacity.effective + ' 路。' : '')
                            }
                            Btn {
                                visible: page.capacity?.source === 'hub' && !page.capacity.unauthorized
                                text: '填入可用并发'
                                onClicked: concurrency.text = String(Math.max(1, Math.min(32, page.capacity.effective)))
                            }
                        }
                    }
                }
            }
        }
        Panel {
            Layout.fillWidth: true
            implicitHeight: 64
            RowLayout {
                anchors { fill: parent; margins: 14 }
                spacing: 10
                Btn { text: '重新读取'; enabled: !page.locked; onClicked: page.reload() }
                Txt {
                    Layout.fillWidth: true
                    textFormat: Text.PlainText
                    text: page.busy ? '正在处理…' : page.testing ? '正在测试连接…' : page.result
                    color: page.busy || page.testing ? ui.muted : page.success ? ui.good : ui.bad
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    font.pixelSize: 13
                    ToolTip.visible: hover.hovered && truncated
                    ToolTip.text: text.replace(/&/g, '&amp;').replace(/</g, '&lt;')
                    HoverHandler { id: hover }
                }
                Btn { text: '测试连接'; enabled: page.loaded && !page.locked && !page.testing; onClicked: page.probe() }
                Btn { text: '保存并启用'; kind: 'primary'; enabled: page.loaded && !page.locked; onClicked: page.save() }
            }
        }
    }
}
