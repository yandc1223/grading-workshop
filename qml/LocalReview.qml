import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

LocalDialog {
    id: review
    objectName: 'localReview'
    required property var host
    property bool cards: false
    property string token: ''
    property var rows: []
    property var part: null
    property string note: ''
    title: cards ? '核对题目信息与答题区域' : '逐题核对答案草稿'
    width: Math.min(980,host.width-12); height: Math.min(720,host.height+18)
    locked: host.busy
    function detect(data) {
        if (!data.questions.length) return ui.toast('未识别出作答区。' + host.detectionReminder)
        cards = true; token = ''
        note = (data.review_hint || '位置可能有偏差，请核对每一道题。') + ' ' + (data.warnings || []).join('；')
        rows = data.questions.map(c => {
            const old = host.project.questions.find(q => q.index === c.index && (!c.printed || q.regions.length)) || {}
            // 模型给不出小题数/满分时留空，由用户核对；这里先补成可用数字，避免整份存不下去。
            const sub = Number(c.sub_count ?? old.sub_count)
            const full = Number(c.score_conflict ? NaN : (c.full_score ?? old.full_score))
            return Object.assign({},c,{use:true,
                question_type: c.question_type || old.question_type || '解答题',
                sub_count: Number.isInteger(sub) && sub >= 1 && sub <= 100 ? sub : (Number(old.sub_count) || 1),
                full_score: full >= .01 && full <= 1000 ? full : (Number(old.full_score) || 10)})
        })
        part = rows[0].parts[0]; open()
    }
    function drafts(data) {
        if (!data.drafts || !data.drafts.length) return ui.toast('未获得与现有题号匹配的草稿，请核对试卷与题号')
        cards = false; token = data.token || ''; part = null
        note = (data.notice || '请核对每题分值和内容。') + ((data.missing || []).length ? ' 未匹配题号：' + data.missing.join('、') : '') + ((data.failed_pages || []).length ? ' 解析失败页：' + data.failed_pages.join('、') : '')
        rows = data.drafts.map(item => Object.assign({},item,{use:true})); open()
    }
    function applyCards() {
        const selected = rows.filter(row => row.use)
        if (!selected.length) return ui.toast('请至少选择一道题')
        // 识别结果里的题号/小题数/满分可能为空或是字符串，这里统一转成数字再校验，
        // 缺省值按现有题目或常识补齐，避免一有空格就整份保存不了。
        const previous = host.project.questions || []
        for (const row of selected) {
            const old = previous.find(q => q.index === Number(row.index)) || {}
            row.index = Number(row.index)
            row.sub_count = Number(row.sub_count)
            row.full_score = Number(row.full_score)
            if (!Number.isInteger(row.sub_count) || row.sub_count < 1 || row.sub_count > 100)
                row.sub_count = Number.isInteger(Number(old.sub_count)) && old.sub_count >= 1 ? Number(old.sub_count) : 1
            if (!(row.full_score >= .01 && row.full_score <= 1000))
                row.full_score = old.full_score >= .01 ? Number(old.full_score) : 10
        }
        const seen = new Set()
        const list = host.clone(host.project.questions)
        const first = list[0]
        const initial = list.length === 1 && !host.job.total && first.index === 1 && first.title === '第1题'
            && first.full_score === 10 && first.step === 1 && first.sub_count === 1 && !first.question_type
            && !first.regions.length && !first.prompt && !first.reference && !first.rubric && !first.extra
            && !Object.keys(first.bubble).length && !first.anchors.length
        if (initial && !selected.some(c => c.index === first.index)) list.pop()
        for (const row of selected) {
            if (!Number.isInteger(row.index) || row.index < 1 || row.index > 999 || !Number.isInteger(row.sub_count) || row.sub_count < 1 || row.sub_count > 100 || !(row.full_score >= .01 && row.full_score <= 1000)) return ui.toast('请核对第 ' + (rows.indexOf(row)+1) + ' 行的题号、小题数和满分')
            for (const p of row.parts) {
                const key = p.region.page + '/' + row.index
                if (seen.has(key)) return ui.toast('同一页的题号不能重复')
                seen.add(key)
            }
            let item = list.find(q => q.index === row.index && (!q.regions.length || q.regions.some(r => row.parts.some(p => p.region.page === r.page))))
            if (!item) { item = {}; list.push(item) }
            const pageRegions = Object.assign({},item.page_regions || {})
            const regions = row.parts.map(p => {
                const manual = pageRegions[p.sample_page]
                const r = manual && manual.label === '手动框选' ? manual : Object.assign({},p.region,{label:'自动识别'})
                pageRegions[p.sample_page] = r
                return r
            })
            Object.assign(item,{index:row.index,title:item.title || row.title || '第'+row.index+'题',question_type:row.question_type,sub_count:row.sub_count,full_score:row.full_score,step:Math.min(item.step || 1,row.full_score),regions:regions,template_page:row.sample_page,page_regions:pageRegions})
        }
        host.action('PUT','',{questions:list,auto_layout:false,identify_student:host.project.identify_student !== false},function(saved) {
            review.close(); host.project = saved; host.qi = Math.max(0,saved.questions.findIndex(q => q.index === selected[0].index)); host.page = selected[0].sample_page
            ui.toast('作答区已保存，请核对评分规则')
        })
    }
    function applyDrafts() {
        const values = rows.filter(row => row.use).map(row => ({index:row.index,prompt:row.prompt || '',reference:row.reference || '',rubric:row.rubric || '',answer_key:row.answer_key || ''}))
        if (!values.length) return ui.toast('请先勾选要写入的题目')
        const payload = token ? {token:token,drafts:values} : {confirm:true,drafts:values,only:values.map(row => row.index)}
        host.action('POST',token ? '/answers/import/confirm' : '/answer/generate',payload,function(d) {
            host.project = Object.assign({}, host.project, {answer_source: d.answer_source})
            review.close(); host.reload(); ui.toast('已写入 ' + d.applied.length + ' 道题')
        })
    }
    Txt { objectName: 'detectedQuestionReminder'; visible: review.cards; Layout.fillWidth: true; text: host.detectionReminder; wrapMode: Text.Wrap; color: ui.accent; font.pixelSize: 13; font.bold: true }
    Txt { Layout.fillWidth: true; text: review.note; wrapMode: Text.Wrap; color: ui.muted; font.pixelSize: 13; maximumLineCount: 3; elide: Text.ElideRight }
    RowLayout {
        Layout.fillHeight: true; Layout.fillWidth: true; enabled: !review.locked
        Rectangle {
            visible: review.cards; Layout.preferredWidth: review.width*.40; Layout.fillHeight: true; color: ui.bg; radius: 10
            Image {
                id: pageImage
                anchors.fill: parent; anchors.margins: 6; fillMode: Image.PreserveAspectFit; asynchronous: true
                source: review.part ? host.pageUrl(review.part.sample_page,120) : ''
                Rectangle {
                    readonly property var box: review.part ? review.part.region : ({x:0,y:0,w:0,h:0})
                    visible: pageImage.status === Image.Ready
                    x: (pageImage.width-pageImage.paintedWidth)/2+box.x*pageImage.paintedWidth
                    y: (pageImage.height-pageImage.paintedHeight)/2+box.y*pageImage.paintedHeight
                    width: box.w*pageImage.paintedWidth; height: box.h*pageImage.paintedHeight
                    border.color: ui.accent; border.width: 2; color: Qt.alpha(ui.accent,.12)
                }
            }
        }
        ScrollView {
            id: area; Layout.fillWidth: true; Layout.fillHeight: true; clip: true; contentWidth: availableWidth
            ColumnLayout {
                width: area.availableWidth - 14; spacing: 12
                Repeater {
                    model: review.rows
                    ColumnLayout {
                        id: item
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true; spacing: 6
                        RowLayout {
                            CheckBox {
                                visible: !review.token; checked: true
                                text: review.cards ? '使用' : '第 ' + item.modelData.index + ' 题'
                                onToggled: item.modelData.use = checked
                            }
                            Txt { visible: !!review.token; text: '第 ' + item.modelData.index + ' 题'; font.bold: true }
                            Txt { visible: review.cards && !!item.modelData.score_conflict; text: '分值冲突'; color: ui.bad }
                            Repeater {
                                model: item.modelData.parts || []
                                Btn {
                                    required property var modelData
                                    text: '查看第 ' + (modelData.sample_page+1) + ' 页'; kind: review.part === modelData ? 'primary' : 'soft'
                                    onClicked: review.part = modelData
                                }
                            }
                        }
                        GridLayout {
                            visible: review.cards; columns: 4; Layout.fillWidth: true
                            Txt { text: '题号' }
                            Txt { text: '题型' }
                            Txt { text: '小题数' }
                            Txt { text: '满分' }
                            Field { Layout.preferredWidth: 68; text: String(item.modelData.index); onTextEdited: item.modelData.index = Number(text) }
                            Pick { Layout.fillWidth: true; model: review.host.types; currentIndex: model.indexOf(item.modelData.question_type); displayText: currentIndex < 0 ? item.modelData.question_type || '' : currentText; onActivated: i => item.modelData.question_type = model[i] }
                            Field { Layout.preferredWidth: 70; text: String(item.modelData.sub_count ?? ''); onTextEdited: item.modelData.sub_count = Number(text) }
                            Field { Layout.preferredWidth: 70; text: String(item.modelData.full_score ?? ''); onTextEdited: item.modelData.full_score = Number(text) }
                        }
                        Txt { visible: !review.cards && !!text; Layout.fillWidth: true; wrapMode: Text.Wrap; text: (item.modelData.warnings || []).join('；'); color: ui.bad }
                        Repeater {
                            model: review.cards ? [] : review.token ? ['prompt','reference','rubric','answer_key'] : ['prompt','reference','rubric']
                            RowLayout {
                                required property string modelData
                                Layout.fillWidth: true; property string key: modelData
                                Txt { Layout.preferredWidth: 78; text: ({prompt:'题干',reference:'参考答案',rubric:'评分规则',answer_key:'填涂答案'})[parent.key] }
                                Memo {
                                    Layout.fillWidth: true; Layout.preferredWidth: 1; wrapMode: TextEdit.Wrap
                                    text: item.modelData[parent.key] || ''
                                    onTextChanged: if (activeFocus) item.modelData[parent.key] = text
                                }
                            }
                        }
                        Rectangle { height: 1; Layout.fillWidth: true; color: ui.line }
                    }
                }
            }
        }
    }
    Btn { Layout.alignment: Qt.AlignRight; text: review.locked ? '正在保存…' : review.cards ? '确认保存作答区和题目信息' : '已核对，确认写入'; kind: 'primary'; enabled: !review.locked; onClicked: review.cards ? review.applyCards() : review.applyDrafts() }
    onClosed: { rows = []; part = null }
}
