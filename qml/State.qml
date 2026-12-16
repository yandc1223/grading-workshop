import QtQuick
import QtCore as Core

Item {
    id: state
    Core.Settings { id: preferences; property bool night: false; property bool reduce: false }
    property alias dark: preferences.night
    property alias reduced: preferences.reduce
    readonly property int motion: reduced ? 0 : 240
    readonly property color bg: dark ? '#111521' : '#f3f5fb'
    readonly property color card: dark ? '#1d2232' : '#ffffff'
    readonly property color ink: dark ? '#eef1ff' : '#19243f'
    readonly property color muted: dark ? '#abb5d0' : '#62708b'
    readonly property color line: dark ? '#323a50' : '#dfe4f0'
    readonly property color accent: dark ? '#a7afff' : '#5155d9'
    readonly property color soft: dark ? '#303656' : '#edefff'
    readonly property color good: dark ? '#62dbbf' : '#087b69'
    readonly property color bad: dark ? '#ff969c' : '#bd374a'
    property string projectId: ''
    property bool onlineReport: true
    property var onlineReportTarget: null
    readonly property bool compact: page === 0
    property bool monitor: false
    property string windowMarker: ''
    property int page: 0
    property string modelName: '正在载入'
    property string modelStatus: '检测中'
    readonly property bool modelOnline: modelStatus === '连接正常'
    property int probeId: 0
    property int serial: 0
    property var pending: ({})
    signal message(string text)
    signal modelChangedByUser()
    function go(index) {
        if (index < 0 || index > 3 || monitor) return
        if (index < 2) onlineReport = index === 0
        page = index
    }
    function toast(text) { if (text) message(String(text)) }
    function file(url) { return backend.local(String(url)) }
    function image(path) { return path && path.startsWith('/') ? origin + path : (path || '') }
    function ruleImage(url) { return backend.ruleImage(String(url || '')) }
    function request(method,path,body,files,success,error) {
        const id = ++serial
        pending[id] = [success,error]
        backend.request(id,method,path,JSON.stringify(body ?? null),files ? JSON.stringify(files) : '')
    }
    function call(method,path,body,success,error) { request(method,path,body,null,success,error) }
    function upload(path,fields,files,success,error) { request('POST',path,fields,files,success,error) }
    function download(path,name) {
        const id = ++serial
        pending[id] = [dest => { if (dest) toast('已保存到 ' + dest) }]
        backend.download(id,path,name)
    }
    function refreshModel(periodic = false) {
        const id = ++probeId
        if (!periodic) modelStatus = '检测中'
        deadline.restart()
        call('GET','/api/model/ping',null,function(d) {
            if (id !== probeId) return
            deadline.stop()
            modelName = d.mock ? '模拟模型' : (d.model || '未配置')
            modelStatus = d.mock ? '模拟模式' : d.ok === true ? '连接正常' : d.reachable ? '未匹配' : '未连接'
        }, function() {
            if (id !== probeId) return
            deadline.stop()
            modelStatus = '未连接'
            modelName = '服务未就绪'
        })
    }
    Timer { id: deadline; interval: 10000; onTriggered: { ++state.probeId; state.modelStatus = '未连接'; if (state.modelName === '正在载入') state.modelName = '检测超时' } }
    Timer { interval: 30000; running: true; repeat: true; onTriggered: if (!deadline.running) state.refreshModel(true) }
    Connections {
        target: backend
        function onFinished(id,ok,data) {
            const cb = state.pending[id]
            delete state.pending[id]
            if (!cb) return
            if (ok) { if (cb[0]) cb[0](JSON.parse(data)) }
            else if (cb[1]) cb[1](data)
            else state.toast(data)
        }
    }
    Component.onCompleted: refreshModel()
}
