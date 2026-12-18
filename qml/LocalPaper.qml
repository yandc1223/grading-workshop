import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Panel {
    id: paper
    required property var host
    signal importRequested()
    property bool selecting: false
    property real zoom: 1
    property var trial: null
    readonly property var q: host.question
    readonly property int relative: host.page % (host.project.pages_per_student || 1)
    readonly property var boxes: {
        host.change
        if (!q) return []
        if (trial && Math.floor(trial.page / host.project.pages_per_student) === Math.floor(host.page / host.project.pages_per_student))
            return (trial.regions || [trial.region]).filter(r => r && r.page === relative)
        return q.regions.filter(r => r.page === relative)
    }
    onQChanged: { trial = null; selecting = false }
    Connections {
        target: paper.host
        function onRunningChanged() { if (paper.host.running) paper.selecting = false }
    }
    function reset() { trial = null; selecting = false; zoom = 1; viewport.contentX = viewport.contentY = 0 }
    function update(parts) {
        trial = null
        q.regions = parts.sort((a,b) => a.page - b.page)
        q.page_regions = {}
        q.template_page = parts.length ? host.page - relative + parts[0].page : null
        host.changed()
    }
    // 进入手动框选时先删除 AI 框选（「自动识别」），只保留此前手动框出的区域，避免重框时与 AI 框重叠。
    function toggleSelecting() {
        if (selecting) { selecting = false; return }
        trial = null
        if (q && q.regions.some(r => r.label === '自动识别')) {
            update(q.regions.filter(r => r.label !== '自动识别'))
            ui.toast('已清除 AI 框选，请重新框选作答区域')
        }
        selecting = true
    }
    function add(box) {
        if (box.w < .015 || box.h < .01) return
        if (q.regions.some(r => r.page === relative && ['x','y','w','h'].every(k => Math.abs(r[k]-box[k]) < .01))) return ui.toast('这块区域已经框过了')
        update(q.regions.concat([box]))
    }
    function checkAreas() {
        const areas = []
        for (const item of host.project.questions) {
            for (const r of item.regions) if (r.page === relative) areas.push({index:item.index,bbox:[r.x,r.y,r.x+r.w,r.y+r.h].map(n => Math.round(n*1000))})
        }
        if (!areas.length) return ui.toast('本页还没有作答区')
        host.action('POST','/region-check',{page:host.page,areas:areas},function(d) {
            host.showInfo('区域核对 · ' + d.checked + ' 块',(d.ok ? '通过' : '请检查框选位置') + '\n' + (d.hint || '') + '\n' + (d.issues || []).map(x => typeof x === 'string' ? x : JSON.stringify(x)).join('\n'))
        },'正在核对作答区…')
    }
    readonly property string meta: host.ready
        ? [host.project.grade, host.project.subject, Math.ceil((host.project.page_count || 0) / (host.project.pages_per_student || 1)) + ' 份', '每份 ' + (host.project.pages_per_student || 1) + ' 页'].filter(Boolean).join(' · ')
        : '导入答题卡后，在预览中框选作答区域'

    ColumnLayout {
        anchors.fill: parent; anchors.margins: 14; spacing: 9
        // 标题与操作按钮：宽度不够时自动换行，任何按钮都不会被裁掉。
        ColumnLayout {
            Layout.fillWidth: true; spacing: 4
            // 项目设置紧跟项目名，试卷信息在同一行靠右。
            RowLayout {
                id: paperHeader
                Layout.fillWidth: true; spacing: 10
                Txt {
                    objectName: "paperTitle"
                    Layout.maximumWidth: paperHeader.width * .45; elide: Text.ElideRight
                    font.pixelSize: 20; font.bold: true
                    text: host.ready ? host.project.name : '本地阅卷'
                }
                Btn { objectName: 'localProjectSettings'; text: '项目设置'; compact: true; enabled: host.editable; onClicked: host.openSettings() }
                Txt {
                    objectName: "paperMeta"
                    Layout.fillWidth: true; Layout.minimumWidth: 0; horizontalAlignment: Text.AlignRight
                    elide: Text.ElideRight; color: ui.muted; font.pixelSize: 12
                    text: paper.meta
                }
            }
            Flow {
                Layout.fillWidth: true; Layout.topMargin: 2; spacing: 6
                Btn {
                    text: '答题卡分组'; compact: true; enabled: host.editable && host.project.page_count >= 2
                    onClicked: host.pairCards()
                }
                Btn {
                    text: '① 自动识别题目信息'; compact: true; enabled: host.editable && host.hasPaper
                    ToolTip.visible: hovered; ToolTip.text: '自动识别作答区域、题号、小题数与满分'
                    onClicked: host.detectAreas()
                }
                Btn {
                    text: '② 上传试卷'; compact: true; enabled: host.editable
                    ToolTip.visible: hovered; ToolTip.text: '上传完整试卷（PDF / Word / 图片），供 AI 生成答案'
                    onClicked: host.choose('exam')
                }
                Btn {
                    objectName: 'localUploadAnswers'
                    text: '③ 上传答案'; compact: true; enabled: host.editable && host.project.answer_source !== 'ai'
                    ToolTip.visible: hovered; ToolTip.text: '上传答案（PDF / Word / 图片），直接写入参考答案与评分规则'
                    onClicked: host.choose('answers')
                }
                Btn {
                    objectName: 'localGenerateAnswers'
                    text: '③ AI 生成答案'; compact: true; enabled: host.editable && host.project.answer_source !== 'document'
                    ToolTip.visible: hovered; ToolTip.text: '依据已上传的试卷推导答案并写入评分规则（不处理选择题）'
                    onClicked: host.generate()
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true; spacing: 4
            enabled: host.hasPaper && !host.busy
            Btn { text: '‹'; implicitWidth: 32; enabled: host.page > 0; onClicked: host.page-- }
            Field {
                Layout.preferredWidth: 52; horizontalAlignment: TextInput.AlignHCenter
                text: host.hasPaper ? String(host.page + 1) : '0'
                validator: IntValidator { bottom: 1; top: host.project.page_count || 1 }
                onEditingFinished: if (acceptableInput) host.page = Number(text) - 1
            }
            Txt { text: '/ ' + (host.project.page_count || 0); color: ui.muted }
            Btn { text: '›'; implicitWidth: 32; enabled: host.page + 1 < host.project.page_count; onClicked: host.page++ }
            Rectangle { width: 1; height: 18; color: ui.line; Layout.leftMargin: 4; Layout.rightMargin: 4 }
            Btn { text: '−'; implicitWidth: 32; onClicked: paper.zoom = Math.max(.4,paper.zoom/1.25) }
            Btn { text: paper.zoom === 1 ? '适合整页' : Math.round(paper.zoom*100) + '%'; onClicked: paper.zoom = 1 }
            Btn { text: '＋'; implicitWidth: 32; onClicked: paper.zoom = Math.min(4,paper.zoom*1.25) }
            Txt {
                Layout.fillWidth: true; horizontalAlignment: Text.AlignRight; elide: Text.ElideRight
                color: ui.muted; font.pixelSize: 12
                text: host.hasPaper ? '第 ' + (Math.floor(host.page/host.project.pages_per_student)+1) + ' 份 · 第 ' + (relative+1) + ' 面' : ''
            }
        }
        Rectangle {
            Layout.fillHeight: true; Layout.fillWidth: true; radius: 10; color: ui.bg
            Flickable {
                id: viewport
                anchors.fill: parent; anchors.margins: 4; clip: true
                boundsBehavior: Flickable.StopAtBounds
                contentWidth: Math.max(width, image.width); contentHeight: Math.max(height, image.height)
                ScrollBar.vertical: ScrollBar {}
                ScrollBar.horizontal: ScrollBar {}
                Image {
                    id: image
                    x: (viewport.contentWidth-width)/2; y: (viewport.contentHeight-height)/2
                    readonly property real ratio: sourceSize.height > 0 ? sourceSize.width / sourceSize.height : 1
                    width: Math.max(1,Math.min(viewport.width-14,(viewport.height-14)*ratio)*paper.zoom)
                    height: width / Math.max(.001,ratio)
                    asynchronous: true; source: host.pageUrl(host.page,140)
                    visible: status === Image.Ready
                    onSourceChanged: { viewport.contentX = 0; viewport.contentY = 0 }
                }
                Item {
                    id: stage
                    x: image.x; y: image.y; width: image.width; height: image.height
                    visible: image.visible
                    Repeater {
                        model: paper.boxes
                        delegate: Rectangle {
                            required property var modelData
                            x: modelData.x*stage.width; y: modelData.y*stage.height
                            width: modelData.w*stage.width; height: modelData.h*stage.height
                            color: Qt.alpha(paper.trial ? ui.good : ui.accent,.11)
                            border.color: paper.trial ? ui.good : ui.accent; border.width: 2; radius: 3
                            Txt {
                                x: 4; y: 3; text: modelData.label || '作答区'; font.pixelSize: 11
                                color: paper.trial ? ui.good : ui.accent
                            }
                        }
                    }
                    Rectangle {
                        id: rubber
                        visible: drag.pressed
                        x: Math.min(drag.sx,drag.ex); y: Math.min(drag.sy,drag.ey)
                        width: Math.abs(drag.ex-drag.sx); height: Math.abs(drag.ey-drag.sy)
                        color: Qt.alpha(ui.accent,.14); border.color: ui.accent; border.width: 1
                    }
                    MouseArea {
                        id: drag
                        objectName: 'answerRegionDrag'
                        preventStealing: true
                        anchors.fill: parent; enabled: paper.selecting && host.editable && !!paper.q && host.hasPaper
                        cursorShape: enabled ? Qt.CrossCursor : Qt.ArrowCursor
                        property real sx; property real sy; property real ex; property real ey
                        function move(m) { ex = Math.min(width,Math.max(0,m.x)); ey = Math.min(height,Math.max(0,m.y)) }
                        onPressed: m => { move(m); sx = ex; sy = ey }
                        onPositionChanged: m => move(m)
                        onReleased: m => {
                            move(m)
                            paper.add({page:paper.relative,label:'手动框选',x:Math.min(sx,ex)/width,y:Math.min(sy,ey)/height,w:Math.abs(sx-ex)/width,h:Math.abs(sy-ey)/height})
                        }
                    }
                }
            }
            ColumnLayout {
                anchors.centerIn: parent; spacing: 10; visible: !host.hasPaper
                Item {
                    Layout.alignment: Qt.AlignHCenter; implicitWidth: 120; implicitHeight: 110; visible: viewport.height > 250
                    Rectangle { anchors.centerIn: parent; width: 78; height: 88; radius: 14; rotation: 12; color: Qt.alpha(ui.accent,.21) }
                    Rectangle {
                        anchors.centerIn: parent; width: 72; height: 88; radius: 13; rotation: -9; color: ui.card; border.color: Qt.alpha(ui.accent,.27)
                        Glyph { anchors.centerIn: parent; width: 52; height: 52; glyph: 'local'; ink: ui.accent }
                    }
                }
                Txt { Layout.alignment: Qt.AlignHCenter; text: host.ready ? '导入学生答题卡' : '准备一场本地阅卷'; font.bold: true; font.pixelSize: 19 }
                Txt { Layout.alignment: Qt.AlignHCenter; text: '导入一份合并后的 PDF，或选择存放答题卡的照片'; color: ui.muted }
                Btn { Layout.alignment: Qt.AlignHCenter; enabled: !host.busy; text: host.ready ? '选择文件' : '＋ 创建本地阅卷'; kind: 'primary'; onClicked: paper.importRequested() }
            }
            BusyIndicator { anchors.centerIn: parent; running: image.status === Image.Loading }
            Txt { anchors.centerIn: parent; visible: image.status === Image.Error; text: '无法加载答题卡预览'; color: ui.bad }
        }
        RowLayout {
            Layout.fillWidth: true; spacing: 4
            enabled: host.editable && !!paper.q && host.hasPaper
            Btn { text: paper.selecting ? '完成框选' : '框选作答区'; kind: paper.selecting ? 'primary' : 'soft'; onClicked: paper.toggleSelecting() }
            Btn { text: '撤销'; enabled: paper.boxes.length > 0 && !paper.trial; onClicked: { const parts = paper.q.regions.slice(); parts.splice(parts.lastIndexOf(paper.boxes[paper.boxes.length-1]),1); paper.update(parts) } }
            Btn { text: '清除本页'; enabled: paper.boxes.length > 0; onClicked: paper.update(paper.q.regions.filter(r => r.page !== paper.relative)) }
            Item { Layout.fillWidth: true }
            Btn { text: 'AI 核对'; onClicked: paper.checkAreas() }
        }
        Txt {
            Layout.fillWidth: true; elide: Text.ElideRight; color: ui.muted; font.pixelSize: 12
            text: paper.selecting ? '拖动添加区域，可连续框选或翻页追加。本页 ' + paper.boxes.length + ' 块' : !host.hasPaper ? '导入后可手动框选，或让 AI 识别作答区。' : (paper.trial ? '绿色为试批区域 · ' : '') + '每份 ' + host.project.pages_per_student + ' 页  ·  当前题本页 ' + paper.boxes.length + ' 块  ·  本题共 ' + (host.change >= 0 && paper.q ? paper.q.regions.length : 0) + ' 块'
        }
    }
}
