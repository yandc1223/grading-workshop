import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: form
    signal edited()
    signal layoutChanged()
    property bool loading: false
    property bool running: false
    property bool tight: false
    // 根据编辑区的实际可用高度，先收缩评分规则，再收缩填涂答案框。
    property real fitShrink: 0
    property string questionId: ""
    property var original: ({})
    readonly property bool bubble: type.editText.trim() === "选择题（填涂型）"
    readonly property string label: subject.editText + " · " + (prompt.text.trim().slice(0,24).replace(/\s+/g," ") || type.editText)
    readonly property int subCount: Number(sub.text)
    readonly property var policies: ["fixed_1","fixed_2","fixed_3","fixed_4","fixed_5","zero","half","half_up","half_down","ratio","ratio_up","ratio_down","ignore_extra_ratio","ignore_extra_half"]
    readonly property int wantedRulesHeight: expanded.checked ? 240 : tight ? 128 : 156
    readonly property int wantedKeyHeight: expanded.checked ? 200 : 58
    readonly property int rulesShrinkLimit: rules.visible ? wantedRulesHeight - (tight ? 30 : 56) : 0
    readonly property int fitShrinkLimit: rulesShrinkLimit + (key.visible ? wantedKeyHeight - (tight ? 30 : 44) : 0)
    // 首屏还有富余高度时才允许把规则框撑大。
    readonly property bool roomy: !expanded.checked && !materials.checked && !(bubble && details.checked)
    readonly property string materialSummary: {
        const parts = []
        if (prompt.text.trim()) parts.push("题干 " + prompt.text.trim().replace(/\s+/g," ").slice(0,18) + (prompt.text.trim().length > 18 ? "…" : ""))
        if (reference.text.trim()) parts.push("参考答案 " + reference.text.trim().replace(/\s+/g," ").slice(0,18) + (reference.text.trim().length > 18 ? "…" : ""))
        return parts.join("  ·  ")
    }
    spacing: tight ? 3 : 4

    function changed() { if (!loading) edited() }
    function fill(q) {
        loading = true
        original = q
        grade.editText = q.grade
        subject.editText = q.subject
        type.editText = q.question_type
        sub.text = String(q.sub_count)
        full.text = String(q.full_score)
        step.text = String(q.step)
        prompt.text = q.prompt || ""
        reference.text = q.reference || ""
        rules.text = [q.rubric, q.extra].filter(Boolean).join("\n")
        const b = q.bubble || {}
        key.text = b.answer_key || ""
        weights.text = b.weights || ""
        choices.text = String(b.option_count || 4)
        group.text = String(b.group_size || 5)
        policy.currentIndex = Math.max(0, policies.indexOf(b.policy || "fixed_2"))
        stylePick.currentIndex = b.style === "closed" ? 1 : 0
        direction.currentIndex = b.layout === "vertical" ? 1 : 0
        materials.checked = false
        details.checked = false
        expanded.checked = false
        loading = false
    }
    function question() {
        const keep = prompt.text.trim() && !bubble && type.editText.trim() !== "选择题"
        return {grade: grade.editText.trim(), subject: subject.editText.trim(), question_type: type.editText.trim(),
            full_score: Number(full.text), step: Number(step.text), sub_count: subCount,
            prompt: prompt.text.trim(), reference: reference.text.trim(), rubric: rules.text.trim(), extra: "",
            prompt_pages: keep ? original.prompt_pages || [] : [], drawing_required: keep && !!original.drawing_required ? true : false,
            bubble: {option_count: Number(choices.text), group_size: Number(group.text), policy: policies[policy.currentIndex],
                style: stylePick.currentIndex === 1 ? "closed" : "brackets", layout: direction.currentIndex === 1 ? "vertical" : "horizontal",
                answer_key: key.text.trim(), weights: weights.text.trim()}}
    }
    function error(q) {
        if (![q.grade,q.subject,q.question_type].every(v => v.length > 0 && v.length <= 30)) return "年级、学科和题型请填写 1 至 30 个字"
        if (!Number.isInteger(q.sub_count) || q.sub_count < 1 || q.sub_count > 100) return "小题数应为 1 至 100 的整数"
        if (!(q.full_score >= 0.01 && q.full_score <= 1000 && q.step >= 0.01 && q.step <= q.full_score)) return "满分应为 0.01 至 1000，分度值至少 0.01 且不能超过满分"
        if (q.full_score <= q.step && q.sub_count > 1) return "多道小题的满分不能等于分度值（请降低分度值或上调满分）"
        if (!choices.acceptableInput || !group.acceptableInput) return "填涂题选项数需为 2 至 8，每组 1 至 100 题"
        if (q.rubric.length > 30000 || q.prompt.length > 20000 || q.reference.length > 20000 || q.bubble.answer_key.length > 2000 || q.bubble.weights.length > 2000) return "题干或答案过长，请精简后再保存"
        return ""
    }
    component Caption: Txt { color: ui.muted; font.pixelSize: 11; Layout.fillWidth: true; elide: Text.ElideRight }
    component Hint: Txt { color: ui.muted; font.pixelSize: 11; Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText }
    component Choice: Pick {
        editable: true
        implicitHeight: form.tight ? 25 : 30; font.pixelSize: 12
        Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.minimumWidth: 0
        onEditTextChanged: form.changed()
    }
    component Numeric: Field {
        Layout.fillWidth: true; Layout.preferredWidth: 1; implicitHeight: form.tight ? 25 : 30
        leftPadding: 6; rightPadding: 4; font.pixelSize: 12
        onTextEdited: form.changed()
        validator: RegularExpressionValidator { regularExpression: /\d*\.?\d*/ }
    }
    component Notes: ScrollView {
        property alias text: edit.text
        property alias hint: edit.placeholderText
        property real preferred: 88
        property bool growing: false
        Layout.fillWidth: true
        Layout.preferredHeight: growing ? -1 : preferred
        Layout.fillHeight: growing
        Layout.minimumHeight: growing ? preferred : 0
        clip: true; contentWidth: availableWidth
        // 内容再多也只在自己内部滚动，不把外层布局撑高。
        Layout.maximumHeight: preferred
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        Memo { id: edit; wrapMode: TextEdit.Wrap; onTextChanged: form.changed() }
    }

    // 年级 / 学科 / 题型 一行，小题数 / 满分 / 分度值 另起一行。
    GridLayout {
        objectName: "onlineQuestionFields"
        columns: 3; uniformCellWidths: true
        columnSpacing: 6; rowSpacing: form.tight ? 2 : 3; Layout.fillWidth: true
        Caption { text: "年级" }
        Caption { text: "学科" }
        Caption { text: "题型 · 可自填" }
        Choice { id: grade; Accessible.name: "年级"; model: ["小学一年级","小学二年级","小学三年级","小学四年级","小学五年级","小学六年级","初一","初二","初三","高一","高二","高三"] }
        Choice { id: subject; Accessible.name: "学科"; model: ["语文","数学","英语","物理","化学","生物","政治","历史","地理","科学"] }
        Choice { id: type; Accessible.name: "题型"; model: ["填空题","解答题","选择题（填涂型）","画图题","阅读理解题","作文题","计算题","证明题","选择题","判断题"] }
        Caption { text: "小题数" }
        Caption { text: "满分" }
        Caption { text: "分度值" }
        Numeric { id: sub; Accessible.name: "小题数"; validator: IntValidator { bottom: 1; top: 100 } }
        Numeric { id: full; Accessible.name: "满分" }
        Numeric { id: step; Accessible.name: "分度值" }
    }

    // 题干与答案单独一栏，固定放在评分规则上方。
    RowLayout {
        objectName: "onlineMaterialBar"
        Layout.fillWidth: true; Layout.topMargin: 2; spacing: 4
        Txt { text: "题干与答案"; font.bold: true; font.pixelSize: 13; Layout.fillWidth: true; Layout.minimumWidth: 56 }
        RuleTools {
            dense: true; part: "import"; enabled: !form.running
            context: Object.assign({mode: "网阅", id: form.questionId}, form.question())
            onUpdated: function(patch) {
                form.fill(Object.assign({}, form.question(), patch))
                form.changed()
            }
        }
        OnlineBtn { id: materials; objectName: "onlineMaterialToggle"; kind: "ghost"; checkable: true; text: checked ? "收起" : "展开"; Accessible.name: materials.checked ? "收起题干与参考答案" : "展开题干与参考答案"; onCheckedChanged: form.layoutChanged() }
    }
    GridLayout {
        objectName: "onlineMaterials"
        visible: materials.checked
        columns: 2; columnSpacing: 6; Layout.fillWidth: true
        Notes { id: prompt; hint: "题干与材料（可选）"; Layout.preferredHeight: 100 }
        Notes { id: reference; hint: "参考答案（可选）"; Layout.preferredHeight: 100 }
    }

    RowLayout {
        objectName: "onlineRuleBar"
        Layout.fillWidth: true; spacing: 4
        Txt { text: form.bubble ? "标准答案" : "评分规则"; font.bold: true; font.pixelSize: 13; Layout.minimumWidth: 56; Layout.fillWidth: true }
        OnlineBtn { id: expanded; objectName: "onlineRuleExpand"; kind: "ghost"; checkable: true; text: checked ? "收起" : "展开编辑"; onCheckedChanged: form.layoutChanged() }
        RuleTools {
            dense: true; part: "chat"; chatLabel: "AI 对话修改评分规则"; enabled: !form.running
            context: Object.assign({mode: "网阅", id: form.questionId}, form.question())
            onUpdated: function(patch) {
                form.fill(Object.assign({}, form.question(), patch))
                form.changed()
            }
        }
    }
    Notes { id: key; visible: form.bubble; preferred: wantedKeyHeight - Math.max(0, Math.min(fitShrink, fitShrinkLimit) - rulesShrinkLimit); hint: "按题号顺序填写，如 A, B, AB, CD" }
    Notes {
        id: rules; visible: !form.bubble || (!key.text.trim() && !!text.trim())
        objectName: "onlineRulesEditor"
        preferred: wantedRulesHeight - Math.min(fitShrink, rulesShrinkLimit)
        hint: "写明标准答案、每个得分点和扣分条件。\n例如：列式正确 2 分，计算过程 2 分，结果 1 分。"
    }

    OnlineBtn { id: details; visible: form.bubble; text: checked ? "收起填涂设置" : "填涂设置"; checkable: true; kind: "soft"; onCheckedChanged: form.layoutChanged() }
    GridLayout {
        visible: form.bubble && details.checked; columns: 2; Layout.fillWidth: true
        Caption { text: "每题选项数" }
        Caption { text: "每组小题数" }
        Numeric { id: choices; validator: IntValidator { bottom: 2; top: 8 } }
        Numeric { id: group; validator: IntValidator { bottom: 1; top: 100 } }
        Pick { id: stylePick; model: ["括号式","封闭式"]; Layout.fillWidth: true; onActivated: form.changed() }
        Pick { id: direction; model: ["横向排列","纵向排列"]; Layout.fillWidth: true; onActivated: form.changed() }
        Caption { text: "多选计分"; Layout.columnSpan: 2 }
        Pick {
            id: policy; Layout.fillWidth: true; Layout.columnSpan: 2
            model: ["漏选得 1 分","漏选得 2 分","漏选得 3 分","漏选得 4 分","漏选得 5 分","漏选不得分","漏选得一半","一半向上取整","一半向下取整","按比例计分","比例向上取整","比例向下取整","忽略多选 · 比例","忽略多选 · 一半"]
            onActivated: form.changed()
        }
        Field { id: weights; Layout.fillWidth: true; Layout.columnSpan: 2; placeholderText: "逐题分值，如 2, 3, 5（留空平分）"; onTextEdited: form.changed() }
    }
}
