import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: result
    property var live: null
    property var review: null
    property var reportId: null
    property var history: null
    // 批量小窗在标题行翻页；复核时只能编辑当前答卷。
    property bool compact: false
    // 本轮已确认份数，用于「/N」与「下一份」的边界。
    property int count: 0
    // 由外层弹窗提供标题时，隐藏自带的标题行，避免重复。
    property bool showHeading: true
    property bool fetching: false
    property int generation: 0
    readonly property var shown: history || live || ({})
    readonly property int shownNumber: shown.number || 0
    // 第一排下方的元信息：第几份 · 置信度 · 耗时。
    readonly property string metaLine: {
        const p = shown
        return [p.number == null ? (p.speed === "fast" ? "快速试评" : "标准试评") : p.number === 0 ? "试运行答卷" : "第 " + p.number + " 份",
                p.confidence != null ? "置信度 " + Math.round(p.confidence * 10000)/100 + "%" : "",
                isFinite(Number(p.elapsed)) && Number(p.elapsed) > 0 ? Number(p.elapsed).toFixed(1) + " 秒" : ""].filter(Boolean).join(" · ")
    }
    readonly property int last: live && live.number || 0
    readonly property string reviewId: review && review.token || ""
    readonly property bool split: !!(review && live && live.parts && live.parts.length && live.parts[0].position != null)
    property var fields: []
    property string total: ""
    spacing: 9
    function reset() { history = null; fetching = false; generation++ }
    onReportIdChanged: reset()
    onReviewIdChanged: {
        reset()
        total = ""
        fields = []
        if (reviewId) Qt.callLater(function() {
            if (!reviewId || !live) return
            fields = split ? live.parts.map(p => ({position:p.position, max:p.max ?? live.full, score:p.score})) : []
            if (split) Qt.callLater(function() { if (reviewId && split) recalc() })
            else total = String(live.score ?? "")
        })
    }
    function select(n) {
        if (reviewId || !Number.isInteger(n) || n < 1 || n > last || fetching) return
        if (n === last) { reset(); return }
        const ticket = ++generation
        fetching = true
        ui.call("GET", "/api/rpa/reports/" + reportId + "/recognition/" + n, null, function(data) {
            if (ticket !== generation) return
            history = data; fetching = false
        }, function(msg) { if (ticket === generation) { fetching = false; ui.toast(msg) } })
    }
    function recalc() {
        let sum = 0
        for (let i=0; i<parts.count; i++) {
            const s = parts.itemAt(i).value.trim()
            if (!s || !isFinite(Number(s))) { total = ""; return }
            sum += Number(s)
        }
        total = String(Number(sum.toFixed(4)))
    }
    function decision() {
        const values = []
        if (split) {
            if (parts.count !== live.parts.length) return null
            for (let i=0; i<parts.count; i++) {
                const s = parts.itemAt(i).value.trim()
                if (!s || !(Number(s) >= 0 && Number(s) <= fields[i].max)) { ui.toast("请核对第 " + fields[i].position + " 题分数"); return null }
                values.push(Number(s))
            }
        }
        if (!total.trim() || !(Number(total) >= 0 && Number(total) <= live.full)) { ui.toast("请核对总分"); return null }
        return {token:reviewId, score:Number(total), part_scores:split ? values : null}
    }
    component Body: Txt {
        property bool hidden: false
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        visible: !hidden && text.length > 0
    }
    RowLayout {
        visible: result.showHeading
        Layout.fillWidth: true; spacing: 8
        // 第一排集中放标题、翻页与置信度，把纵向空间留给识别内容。
        ColumnLayout {
            Layout.fillWidth: true; spacing: 2
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                Txt {
                    text: result.compact ? "本次识别" : result.reportId == null ? "试评结果" : "识别结果"
                    font.bold: true; font.pixelSize: result.compact ? 14 : 16; Layout.fillWidth: true
                }
                // 紧凑小卡的翻页：上一份 / 当前 / 总数 / 下一份。
                Btn {
                    visible: result.compact; text: "上一份"; compact: true
                    enabled: !result.reviewId && !result.fetching && (result.shown.number || 0) > 1
                    onClicked: result.select(result.shown.number - 1)
                }
                Field {
                    id: compactJump; visible: result.compact
                    enabled: !result.reviewId && !result.fetching
                    Layout.preferredWidth: 40; implicitHeight: 26; font.pixelSize: 11
                    horizontalAlignment: TextInput.AlignHCenter
                    validator: IntValidator { bottom: 1; top: Math.max(1, result.count) }
                    Binding { target: compactJump; property: "text"; value: String(result.shown.number || 1); when: !compactJump.activeFocus; restoreMode: Binding.RestoreNone }
                    onAccepted: { result.select(Number(text)); focus = false }
                }
                Txt { visible: result.compact; text: "/ " + Math.max(1, result.count); color: ui.muted; font.pixelSize: 11 }
                Btn {
                    visible: result.compact; text: "下一份"; compact: true
                    enabled: !result.reviewId && !result.fetching && !!result.history && (result.shown.number || 0) < result.count
                    onClicked: result.select(result.shown.number + 1)
                }
            }
            // 置信度与耗时并入第一排下方一行小字，不再单独占一块。
            Txt {
                Layout.fillWidth: true; elide: Text.ElideRight; color: ui.muted; font.pixelSize: 11
                visible: result.compact; text: result.metaLine
            }
        }
        Txt { color: ui.accent; text: result.shown.score ?? "—"; font.pixelSize: result.compact ? 26 : 30; font.bold: true }
        Txt { text: "/ " + (result.shown.full ?? "—") + " 分"; color: ui.muted }
    }
    // 无标题时（弹窗内）仍要显示分数。
    RowLayout {
        visible: !result.showHeading
        Layout.fillWidth: true
        Txt { text: "得分"; color: ui.muted; Layout.fillWidth: true }
        Txt { color: ui.accent; text: result.shown.score ?? "—"; font.pixelSize: 28; font.bold: true }
        Txt { text: "/ " + (result.shown.full ?? "—") + " 分"; color: ui.muted }
    }
    RowLayout {
        visible: !result.compact && result.last > 0 && !result.reviewId; enabled: !result.fetching
        Btn { text: "上一份"; enabled: result.shown.number > 1; onClicked: result.select(result.shown.number - 1) }
        Field {
            id: jump; Layout.preferredWidth: 62; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter
            validator: IntValidator { bottom: 1; top: result.last }
            Binding { target: jump; property: "text"; value: String(result.shown.number || 1); when: !jump.activeFocus; restoreMode: Binding.RestoreNone }
            onAccepted: { result.select(Number(text)); focus = false }
        }
        Txt { text: "/ " + result.last; color: ui.muted }
        Btn { text: "下一份"; enabled: !!result.history; onClicked: result.select(result.shown.number + 1) }
    }
    Btn { visible: !result.compact && !!result.history; text: "回到最新答卷"; kind: "soft"; onClicked: result.reset() }
    Body {
        color: ui.muted; font.pixelSize: 12
        hidden: result.compact
        text: {
            const p = result.shown
            return [p.mock ? "离线模拟 · 不可提交" : p.number == null ? (p.speed === "fast" ? "快速试评" : "标准试评") : p.number === 0 ? "试运行答卷" : "第 " + p.number + " 份",
                    p.reviewed ? "人工确认" : p.review ? "画图待复核" : p.unreadable_review ? "字迹待复核" : "",
                    p.confidence != null ? "置信度 " + Math.round(p.confidence * 10000)/100 + "%" : "",
                    isFinite(Number(p.elapsed)) && Number(p.elapsed) > 0 ? Number(p.elapsed).toFixed(1) + " 秒" : ""].filter(Boolean).join("  ·  ")
        }
    }
    Body { text: result.review ? (result.review.diagram ? "请复核关键画法及得分。" : result.review.unreadable ? "作答无法确认，请核对原卷。" : "置信度低于 " + result.review.threshold + "%，请复核。") : ""; color: ui.bad }
    ColumnLayout {
        objectName: "onlineReviewFields"
        Layout.fillWidth: true; visible: !!result.reviewId
        Repeater {
            id: parts; model: result.fields
            RowLayout {
                required property var modelData
                property alias value: partScore.text
                Txt { text: "第 " + modelData.position + " 题"; Layout.fillWidth: true }
                Field { id: partScore; text: String(modelData.score); Layout.preferredWidth: 100; onTextEdited: result.recalc(); validator: RegularExpressionValidator { regularExpression: /\d*\.?\d*/ } }
                Txt { text: "/ " + modelData.max; color: ui.muted }
            }
        }
        RowLayout {
            Txt { text: "复核总分"; font.bold: true; Layout.fillWidth: true }
            Field { Layout.preferredWidth: 100; text: result.total; readOnly: result.split; onTextEdited: result.total = text; validator: RegularExpressionValidator { regularExpression: /\d*\.?\d*/ } }
            Txt { text: "/ " + (result.shown.full ?? ""); color: ui.muted }
        }
    }
    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: ui.line }
    Body {
        text: result.shown.transcript || (result.shown.blank ? "空白，未作答" : "未识别到作答内容")
    }
    Body {
        text: (result.shown.button_labels || []).map((v,i) => "按钮组 " + (i+1) + "：" + v.join("、")).join("\n")
        color: ui.good
    }
    Body { text: result.shown.comment || ""; color: ui.muted }
    Repeater {
        model: result.shown.parts || []
        Body { required property var modelData; text: [modelData.name, modelData.score + (modelData.max == null ? "" : "/" + modelData.max) + " 分", modelData.reason].filter(Boolean).join(" · ") }
    }
}
