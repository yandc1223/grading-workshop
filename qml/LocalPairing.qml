import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

LocalDialog {
    id: dlg
    required property var host
    property var metadata: ({})
    property var order: []
    property var details: ({})
    property int selected: 0
    property string statusText: ''
    readonly property int count: metadata.page_count || 0
    readonly property int original: order[selected] ?? -1
    title: '答题卡分组'
    width: Math.min(920,host.width-16); height: Math.min(730,host.height+16)
    locked: host.busy
    function begin(data) {
        metadata = data; size.value = data.pages_per_student
        reset(); open()
    }
    function reset() {
        selected = 0; details = {}
        order = Array.from({length:count},(_,i) => i)
        statusText = '当前按原页顺序分组。可自动识别，或修改原页码交换位置。保存前请核对姓名与页序。'
    }
    function move(index,page) {
        if (page < 0 || page >= count) return
        const list = order.slice()
        const previous = list.indexOf(page)
        if (previous !== -1) list[previous] = list[index]
        list[index] = page
        order = list; selected = index
    }
    function scan() {
        statusText = '如识别未完成，可继续手动分组，或重试自动识别。'
        host.action('POST','/pair-cards/suggest',{revision:metadata.revision,pages_per_student:size.value},function(d) {
            if (d.phase !== 'result') { statusText = d.message || '识别中断，请重试'; return }
            const list = Array(count).fill(-1)
            const hints = {}
            for (const p of d.pages || []) hints[p.page] = [p.name,p.exam_number,p.position_source,p.conflict].filter(Boolean).join(' · ')
            for (let i=0; i<d.groups.length; i++) {
                const group = d.groups[i]
                for (let j=0; j<group.pages.length; j++) {
                    const n = group.pages[j]
                    const slot = i*size.value+j
                    if (slot < count && Number.isInteger(n) && n >= 0 && n < count && !list.includes(n)) list[slot] = n
                }
            }
            details = hints; order = list; selected = 0
            const missing = Array.from({length:count},(_,i) => i).filter(i => !list.includes(i)).map(i => i+1)
            statusText = (missing.length ? '尚未配对的原页：' + missing.join('、') : '已预填所有页，请逐份核对后保存。') + ' ' + (d.issues || []).join('；')
        },'正在识别分组…')
    }
    function save() {
        if (count % size.value !== 0 || order.includes(-1) || new Set(order).size !== count) return ui.toast('请检查缺页或重复页，每张原页应恰好使用一次')
        const groups = []
        for (let i=0;i<count;i+=size.value) groups.push(order.slice(i,i+size.value))
        host.action('PUT','/pair-cards',{revision:metadata.revision,pages_per_student:size.value,groups:groups},function(d){
            dlg.close(); host.page = 0; host.reload()
            const conflicts = d.identity_conflicts || []
            const notices = ['归类已保存。']
            if (conflicts.length) notices.push('第 ' + conflicts.map(i => i+1).join('、') + ' 组身份冲突，已清空姓名和考号，请重新核对。')
            if (d.reset_regions) notices.push(d.reset_regions + ' 道题需重新框选。')
            if (d.blocked) notices.push(d.blocked_reason)
            if (notices.length > 1) host.showInfo('分组核对',notices.join('\n'))
            else ui.toast(notices[0])
        },'正在保存分组…')
    }
    RowLayout {
        enabled: !dlg.locked
        Txt { text: dlg.count + ' 页  ·  每份页数' }
        SpinBox { id: size; from: 2; to: Math.max(2,dlg.count); editable: true; onValueModified: dlg.reset() }
        Btn { text: '恢复原序'; onClicked: dlg.reset() }
        Btn { text: '自动识别分组'; kind: 'soft'; enabled: dlg.count % size.value === 0; onClicked: dlg.scan() }
    }
    ScrollView {
        Layout.fillWidth: true; Layout.preferredHeight: 52; contentWidth: availableWidth; clip: true
        Txt { width: parent.width; wrapMode: Text.Wrap; color: ui.muted; text: dlg.locked ? host.activity : dlg.count % size.value ? '总页数不是每份页数的整数倍，请核对缺页或重复扫描。' : dlg.statusText }
    }
    RowLayout {
        Layout.fillHeight: true; Layout.fillWidth: true; enabled: !dlg.locked
        ListView {
            id: pages
            Layout.fillHeight: true; Layout.fillWidth: true; clip: true; spacing: 5
            model: dlg.count; ScrollBar.vertical: ScrollBar {}
            delegate: Rectangle {
                id: slot
                required property int index
                readonly property int page: dlg.order[index] ?? -1
                width: pages.width-14; height: 64; radius: 8
                color: dlg.selected === index ? ui.soft : ui.bg
                RowLayout {
                    anchors.fill: parent; anchors.margins: 8
                    ColumnLayout {
                        Layout.fillWidth: true
                        Txt { text: '第 ' + (Math.floor(slot.index/size.value)+1) + ' 份  ·  第 ' + (slot.index%size.value+1) + ' 页' }
                        Txt { Layout.fillWidth: true; elide: Text.ElideRight; color: ui.muted; font.pixelSize: 12; text: dlg.details[slot.page] || (slot.page < 0 ? '待补选' : '请核对') }
                    }
                    Txt { text: '原页' }
                    Field {
                        Layout.preferredWidth: 62; text: slot.page >= 0 ? String(slot.page+1) : ''
                        validator: IntValidator { bottom: 1; top: Math.max(1,dlg.count) }
                        onEditingFinished: if (acceptableInput) dlg.move(slot.index,Number(text)-1)
                    }
                    Btn { text: '预览'; onClicked: dlg.selected = slot.index }
                }
            }
        }
        Rectangle {
            Layout.fillHeight: true; Layout.preferredWidth: dlg.width*.46; color: ui.bg; radius: 12
            Image { anchors.fill: parent; anchors.margins: 5; fillMode: Image.PreserveAspectFit; asynchronous: true; source: dlg.visible && dlg.original >= 0 ? host.pageUrl(dlg.original,105) : '' }
        }
    }
    RowLayout {
        Txt { Layout.fillWidth: true; text: '重新分组可能重置作答区或清除冲突身份。'; color: ui.muted }
        Btn { text: dlg.locked ? host.activity : '已核对，保存分组'; kind: 'primary'; enabled: !dlg.locked && dlg.count % size.value === 0; onClicked: dlg.save() }
    }
}
