import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: root
    implicitWidth: 900; implicitHeight: 640
    Layout.minimumWidth: 360; Layout.minimumHeight: 500
    property var menu: ({})
    property var options: ({})
    property var capture: ({})
    property var trial: null
    property var job: ({})
    property bool summary: false
    property bool resultsDismissed: false
    property string activity: ""
    property bool dirty: false
    property bool saving: false
    property int revision: 0
    property int modelRevision: 0
    property int pollId: 0
    property bool offline: false
    property bool commandPending: false
    property bool pausedEditing: false
    // 只调节题目编辑区内的文本框，不让长规则推走主操作区。
    property real rulesFit: 0
    readonly property bool running: !!job.running
    readonly property bool paused: running && job.pause_state === "paused"
    // A paused run is the one case where changing the question is part of recovery.
    readonly property bool editableRun: paused && pausedEditing && !activity
    // 待确认提交会保留在任务记录中，但不应锁住停止后的界面。
    readonly property bool monitoring: running || (!resultsDismissed && (summary || !!job.pending))
    readonly property bool wide: width >= 760
    // 小窗的内边距不能随自身高度变化，否则测量结果会反复撑开、收缩。
    readonly property bool shortWindow: monitoring || height < 465
    readonly property bool tightSetup: !monitoring && shortWindow
    readonly property real monitorHeight: monitoring
        ? pane.contentHeight + (running ? (editableRun ? resumeActions.implicitHeight : runningActions.implicitHeight) : summaryActions.implicitHeight)
          + outer.spacing + (offline ? offlineNotice.implicitHeight + outer.spacing : 0)
        : 0
    readonly property bool busy: activity !== "" || !menu.current || commandPending
    readonly property var marks: capture.marks || ({})
    readonly property bool parts: options.score_mode === "parts"
    readonly property bool buttons: options.output_method === "buttons"
    readonly property bool needButton: options.key === "" || options.key === "button_enter"
    readonly property bool scored: parts ? !!editor.subCount && (marks.score_points || []).length === editor.subCount : !!marks.score
    readonly property bool ready: !!marks.answer && scored && (!needButton || !!marks.submit)
    readonly property bool canStart: ready && !!trial && !!trial.token && !trial.mock && !busy && !saving && !running && !dirty
    readonly property string scoreLabel: (parts ? "小题" : "") + (buttons ? "按钮组" : "得分框") + (parts ? " " + (marks.score_points || []).length + "/" + editor.subCount : "")
    readonly property string submitLabel: ({"enter":"回车提交", "double_enter":"双回车提交", "":"点击提交", "button_enter":"点击后回车", "auto":"自动提交"})[options.key] || ""
    readonly property string countLabel: options.limit_enabled ? "最多 " + options.limit + " 份" : "不限份数"
    readonly property string status: !running ? (job.pending ? "停止 · 存在待确认提交" : job.manual_end ? "本轮已完成 · 人工确认收尾" : job.limit && job.confirmed >= job.limit ? "本轮已完成" : "本轮已结束") : job.review ? "等待人工复核" : job.operator_wait ? "请移开窗口" : job.end_prompt ? "等待确认收尾" : job.finishing ? "正在结束批阅" : job.duplicate_wait ? "等待新答题卡" : job.retry_token ? "等待重试" : paused ? "阅卷已暂停" : job.pause_state === "requested" ? "暂停中…" : "正在批量阅卷"

    Component.onCompleted: load()
    Connections {
        target: ui
        function onModelChangedByUser() { root.invalidateAllTrials() }
    }
    function invalidateTrial() { trial = null; trialSheet.live = null; trialSheet.close() }
    function invalidateAllTrials() { invalidateTrial(); root.modelRevision++ }
    onMonitoringChanged: {
        if (visible) ui.monitor = monitoring
        fitTimer.restart()
    }
    onEditableRunChanged: fitTimer.restart()
    onPausedChanged: if (!paused) pausedEditing = false
    onVisibleChanged: if (visible) ui.monitor = monitoring
    function editPausedQuestion() {
        if (!paused || busy || saving || offline) return
        if (dirty) { pausedEditing = true; return }
        const report = job.report_id
        activity = "正在读取暂停题目…"
        ui.call("GET", "/api/rpa/config", null, function(data) {
            activity = ""
            if (!paused || report !== job.report_id || dirty || commandPending) return
            if (data.current !== menu.current) clearCapture()
            menu = data
            options = data.batch
            editor.fill(data.question)
            pausedEditing = true
            pane.contentY = 0
        }, fail)
    }
    function load() {
        activity = "正在读取题目…"
        ui.call("GET", "/api/rpa/config", null, function(data) {
            menu = data; options = data.batch; editor.fill(data.question); dirty = false
            checkJob()
        }, fail)
    }
    function fail(message) { activity = ""; ui.toast(message) }
    function invalidate() { invalidateTrial(); revision++; dirty = true; saveDelay.restart() }
    Timer { id: saveDelay; interval: 800; onTriggered: root.save(false) }
    function save(explicit) {
        if (saving || busy || !dirty || (running && !paused)) return
        const q = editor.question(), error = editor.error(q)
        if (error) { if (explicit) ui.toast(error); return }
        const current = revision
        saving = true
        ui.call("PUT", "/api/rpa/question?current=" + menu.current, q, function(data) {
            saving = false
            if (current === revision) dirty = false
            else saveDelay.restart()
        }, function(msg) { saving = false; ui.toast(msg) })
    }
    function clearCapture() {
        const id = capture.id
        invalidateTrial(); capture = {}; pane.contentY = 0
        if (id && !running) ui.call("DELETE", "/api/rpa/capture/" + encodeURIComponent(id), null, function(){}, function(){})
    }
    function change(action, target) {
        if (busy || saving || (running && !paused)) return
        const q = action === "delete" && target === menu.current ? null : editor.question()
        if (q && editor.error(q)) { ui.toast(editor.error(q)); return }
        activity = "正在更新题目…"
        ui.call("POST", "/api/rpa/questions/change", {current: menu.current, action: action, target: target || "", question: q}, function(data) {
            if (menu.current !== data.current) { invalidateAllTrials(); editor.fill(data.question); clearCapture() }
            menu = data; dirty = false; activity = ""
        }, fail)
    }
    function setOptions(next) {
        if (busy || running) return
        activity = "正在保存设置…"
        ui.call("PUT", "/api/rpa/options", next, function(data) {
            if (data.score_mode !== options.score_mode || data.output_method !== options.output_method) clearCapture()
            else if (data.speed !== options.speed || data.key !== options.key || data.double_pass !== options.double_pass) trial = null
            options = data; activity = ""; settings.close()
            if (dirty) saveDelay.restart()
        }, function(msg) { fail(msg); options = Object.assign({},options) })
    }
    // The picker and the operator guard locate this exact native top-level window by title.
    function marked(path, payload, success, error) {
        if (ui.windowMarker) { error("另一个窗口操作正在进行"); return }
        let id = ""
        for (let i = 0; i < 32; ++i) id += Math.floor(Math.random()*16).toString(16)
        const marker = (path === "start" ? "阅卷工坊提交-" : "阅卷工坊框选-") + id
        ui.windowMarker = marker
        payload[path === "start" ? "operator_marker" : "marker"] = marker
        Qt.callLater(function() {
            ui.call("POST", "/api/rpa/" + path, payload, function(data) {
                ui.windowMarker = ""; success(data)
            }, function(msg) { ui.windowMarker = ""; error(msg) })
        })
    }
    function withQuestion(label, callback) {
        if (busy || running || saving) return
        const q = editor.question(), error = editor.error(q)
        if (error) { ui.toast(error); return }
        activity = label
        ui.call("PUT", "/api/rpa/question?current=" + menu.current, q, function() { dirty = false; callback() }, fail)
    }
    function pick(mode) {
        withQuestion(mode === "auto" ? "正在识别区域…" : "正在框选区域…", function() {
            marked(mode === "auto" ? "capture/auto" : "capture", {capture_id: mode === "adjust" ? capture.id : null, sub_count: parts ? editor.subCount : 1}, function(data) {
                activity = ""
                if (data.cancelled) return
                invalidateTrial(); capture = data
            }, fail)
        })
    }
    function dryRun() {
        const q = editor.question()
        if (!(editor.bubble && q.bubble.answer_key) && (!q.rubric || q.rubric.includes("【待填写"))) {
            ui.toast(editor.bubble ? "请按顺序填入标准答案" : "请填写实际评分规则和分值"); return
        }
        const model = modelRevision
        invalidateTrial()
        withQuestion("AI 正在试评…", function() {
            ui.call("POST", "/api/rpa/trial", Object.assign({}, marks, {capture_id:capture.id, key:options.key}), function(data) {
                activity = ""
                if (model !== modelRevision) { ui.toast("模型已切换，请重新试评"); return }
                trial = data
                // 试运行结果用独立弹窗展示，设置区不再被撑长。
                openTrial()
            }, fail)
        })
    }
    // 供自检与外部触发：把当前试评结果用弹窗展示。
    function openTrial() { if (!trial) return false; trialSheet.live = trial; trialSheet.open(); return true }
    function closeTrial() { trialSheet.close() }
    function trialVisible() { return trialSheet.visible }
    // 供自检写入评分规则，模拟真实长文本。
    function setRules(text) {
        editor.fill(Object.assign({}, editor.question(), {rubric: text}))
        invalidate()
        return true
    }
    function start() {
        if (!canStart) return
        activity = "正在启动批量阅卷…"
        const token = trial.token; invalidateTrial(); summary = false; resultsDismissed = false
        marked("start", {token:token, batch:true, limit:options.limit_enabled ? options.limit : null, wait_seconds:options.wait_seconds}, function(data) {
            activity = ""; acceptJob(data); pane.contentY = 0
        }, function(msg) { fail(msg); checkJob() })
    }
    Timer { id: poll; interval: 550; onTriggered: root.checkJob() }
    // 等布局稳定后再测量：清空或设置标记也会改变可用高度，不能只监听窗口尺寸。
    Timer { id: fitTimer; interval: 30; onTriggered: root.fitRules() }
    function fitRules() {
        if (!pane.height || (monitoring && !editableRun)) return
        const shortfall = pane.contentHeight - pane.height
        const fit = Math.max(0, Math.min(editor.fitShrinkLimit, Math.round(rulesFit + shortfall)))
        if (fit !== rulesFit) rulesFit = fit
    }
    function checkJob() {
        const ticket = ++pollId
        ui.call("GET", "/api/rpa/job", null, function(data) {
            if (ticket !== pollId) return
            if (activity === "正在读取题目…") activity = ""
            acceptJob(data)
        }, function(msg) {
            if (ticket !== pollId) return
            offline = true; poll.interval = 1400; poll.restart()
        })
    }
    function acceptJob(data) {
        offline = false
        if (!data.running || data.pause_state !== "paused") pausedEditing = false
        const reveal = running !== !!data.running || (data.review && data.review.token !== job.review?.token) || data.pause_state !== job.pause_state
        if (data.running || (data.pending && (!job.pending || data.report_id !== job.report_id))) resultsDismissed = false
        if (data.report_id !== job.report_id) { rulesFit = 0; fitTimer.restart() }
        if (running && !data.running) summary = true
        // Keep the current review fields, focus and scroll position across unchanged polls.
        if (JSON.stringify(job) !== JSON.stringify(data)) job = data
        if (reveal) pane.contentY = 0
        if (running) { poll.interval = 550; poll.restart() }
    }
    onJobChanged: syncFinishPrompt()
    function syncFinishPrompt() {
        const prompt = job.end_prompt
        if (prompt && prompt.token) {
            if (finishSheet.token !== prompt.token || !finishSheet.visible) {
                finishSheet.token = prompt.token
                finishSheet.waitedSeconds = prompt.seconds || 10
                finishSheet.open()
            }
        } else if (finishSheet.visible) {
            finishSheet.close()
        }
    }
    function leaveResults(openStats) {
        if (running) return
        resultsDismissed = true
        summary = false
        rulesFit = 0
        pane.contentY = 0
        if (openStats) {
            ui.onlineReportTarget = job.report_id ?? null
            ui.onlineReport = true
            ui.go(2)
        } else if (job.pending) ui.toast('最后一份提交仍待核对，请在网阅平台确认。')
    }
    function command(path, body) {
        if (!running || commandPending) return
        commandPending = true; poll.stop(); ++pollId
        ui.call("POST", "/api/rpa/" + path, body, function(data) {
            commandPending = false; acceptJob(data)
        }, function(msg) { commandPending = false; ui.toast(msg); checkJob() })
    }
    function pauseOrResume() {
        if (job.review) {
            const decision = result.decision()
            if (decision) command("review", decision)
        } else if (job.retry_token) command("retry/" + encodeURIComponent(job.retry_token), null)
        else if (paused && dirty) {
            const q = editor.question(), error = editor.error(q), id = job.report_id
            if (error) { ui.toast(error); return }
            activity = "正在保存题目…"
            ui.call("PUT", "/api/rpa/question?current=" + menu.current, q, function() {
                dirty = false; activity = ""
                if (paused && id === job.report_id) command("pause", {report_id:id,paused:false})
            }, fail)
        } else command("pause", {report_id:job.report_id, paused:!paused})
    }
    component Card: Panel {
        property int inset: root.tightSetup ? 5 : root.shortWindow ? 6 : 8
        default property alias childrenList: box.data
        Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop
        implicitHeight: box.implicitHeight + 2 * inset
        radius: 13
        ColumnLayout { id: box; x: 10; y: parent.inset; width: parent.width - 20; spacing: root.shortWindow ? 5 : 6 }
    }
    component Heading: Txt { font.bold: true; font.pixelSize: 14; Layout.fillWidth: true }
    component Hint: Txt { color: ui.muted; font.pixelSize: 12; Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText }
    component Tag: Rectangle {
        property string label
        property bool done
        implicitWidth: tagDisplay.implicitWidth + 12; implicitHeight: 22; radius: 7; color: done ? Qt.alpha(ui.good,0.1) : ui.bg
        Row {
            id: tagDisplay; anchors.centerIn: parent; spacing: 4
            Rectangle { anchors.verticalCenter: parent.verticalCenter; width: 6; height: 6; radius: 3; color: parent.parent.done ? ui.good : 'transparent'; border.color: parent.parent.done ? ui.good : ui.muted }
            Txt { text: parent.parent.label; font.pixelSize: 11; color: parent.parent.done ? ui.good : ui.muted }
        }
    }
    ColumnLayout {
        id: outer
        anchors.fill: parent; spacing: root.tightSetup ? 4 : 6
        Hint { id: offlineNotice; visible: root.offline; color: ui.bad; text: "任务状态暂时无法读取，正在重连。必要时请按 F8 停止。" }
        Flickable {
            id: pane; objectName: "onlineSetupViewport"; Layout.fillWidth: true; Layout.fillHeight: true; clip: true
            contentWidth: width; contentHeight: grid.implicitHeight + 4; boundsBehavior: Flickable.StopAtBounds
            onHeightChanged: if (!root.monitoring || root.editableRun) fitTimer.restart()
            onContentHeightChanged: if (!root.monitoring || root.editableRun) fitTimer.restart()
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
            GridLayout {
                id: grid; width: pane.width; columns: root.wide ? 2 : 1; rowSpacing: root.shortWindow ? 5 : 8; columnSpacing: 12
                Card {
                    visible: root.monitoring && !root.editableRun
                    RowLayout {
                        Heading { text: root.status }
                        Txt { color: ui.accent; font.bold: true; text: (root.job.confirmed || 0) + (root.job.limit ? " / " + root.job.limit : "") + " 份" }
                    }
                    ProgressBar { visible: !!root.job.limit; Layout.fillWidth: true; to: root.job.limit || 1; value: root.job.confirmed || 0; Behavior on value { NumberAnimation { duration: ui.motion; easing.type: Easing.OutCubic } } }
                    Hint { text: root.job.message || ""; color: ui.ink; visible: !!text }
                    Hint { text: root.job.note || ""; visible: !!text; color: ui.bad }
                    // 保留提交份数与 F8 提示：否则任务状态没有可见反馈。
                    Hint { text: "已发出提交 " + (root.job.submitted || 0) + " 份" + (root.job.pending ? (root.job.finishing ? " · 正在核对收尾" : root.job.end_prompt ? " · 待确认本轮收尾" : " · 等待确认换卷") : "") + (root.running ? "  ·  F8 停止" : "") }
                }
                // Paused recovery may edit the question, but a normal running batch does not.
                Card {
                    visible: !root.monitoring || root.editableRun
                    enabled: !root.busy
                    RowLayout {
                        objectName: "onlineQuestionBar"
                        Layout.fillWidth: true; spacing: 4
                        Heading { text: "题目设置"; Layout.fillWidth: false }
                        Pick {
                            id: questionPick; model: root.menu.questions || []; textRole: "label"; implicitHeight: root.tightSetup ? 27 : 30; font.pixelSize: 12; Layout.fillWidth: true; Layout.minimumWidth: 80
                            displayText: root.menu.current ? "题目 " + root.menu.current + " · " + editor.label : "正在加载…"
                            enabled: !root.saving
                            currentIndex: (root.menu.questions || []).findIndex(v => v.id === root.menu.current)
                            onActivated: function(index) {
                                const target = model[index].id
                                currentIndex = Qt.binding(() => (root.menu.questions || []).findIndex(v => v.id === root.menu.current))
                                if (target !== root.menu.current) root.change("switch", target)
                            }
                        }
                        OnlineBtn { text: root.saving ? "保存中…" : root.dirty ? "保存" : "已保存"; kind: "ghost"; enabled: root.dirty && !root.saving; onClicked: root.save(true) }
                        OnlineBtn { text: "＋ 新题"; kind: "soft"; enabled: !root.saving; onClicked: root.change("new", "") }
                        OnlineBtn { kind: "ghost"; text: "删除"; enabled: !root.saving; onClicked: remove.open() }
                    }
                    OnlineEditor {
                        id: editor; Layout.fillWidth: true; tight: root.shortWindow
                        fitShrink: root.rulesFit
                        onFitShrinkLimitChanged: if (!root.monitoring || root.editableRun) fitTimer.restart()
                        onLayoutChanged: fitTimer.restart()
                        running: root.running; questionId: root.menu.current || ""
                        onEdited: if (root.menu.current) root.invalidate()
                    }
                }
                // 批量阅卷中，状态和识别结果在同一个可滚动区。
                Card {
                    id: resultCard; objectName: "onlineResultCard"
                    visible: root.monitoring && !!result.live
                    Layout.fillHeight: false
                    OnlineResult {
                        id: result; Layout.fillWidth: true
                        compact: true
                        count: root.monitoring ? Math.max(root.job.confirmed || 0, root.job.preview?.number || 0) : 0
                        live: root.job.preview || null
                        review: root.running ? root.job.review || null : null
                        reportId: root.monitoring ? root.job.report_id ?? null : null
                        onShownNumberChanged: pane.contentY = 0
                    }
                }
            }
        }
        // 展开规则或清空标记时，网阅区域和批量设置都留在首屏，不随上方编辑区滚动。
        ColumnLayout {
            visible: !root.monitoring
            Layout.fillWidth: true; spacing: root.tightSetup ? 5 : 8
            Card {
                enabled: !root.busy
                RowLayout {
                    objectName: "onlineRegionBar"
                    Layout.fillWidth: true; enabled: !root.saving; spacing: 4
                    Heading { text: "网阅区域"; Layout.fillWidth: false }
                    Txt {
                        Layout.fillWidth: true; elide: Text.ElideRight
                        font.pixelSize: 11; color: ui.muted
                        text: root.capture.id
                            ? (root.capture.title || "无标题窗口")
                            : "标记答案区、" + root.scoreLabel + (root.needButton ? "、提交按钮" : "") + "。"
                    }
                    OnlineBtn { text: "调整标记"; kind: "ghost"; visible: !!root.capture.id; onClicked: root.pick("adjust") }
                    OnlineBtn { objectName: "onlineClearRegion"; text: "清空区域"; kind: "ghost"; visible: !!root.capture.id; onClicked: root.clearCapture() }
                }
                RowLayout {
                    objectName: "onlineRegionActions"
                    uniformCellSizes: true
                    Layout.fillWidth: true; enabled: !root.saving; spacing: 6
                    OnlineBtn {
                        text: root.capture.id ? "重新框选" : "手动框选"; kind: "soft"
                        implicitHeight: root.tightSetup ? 28 : 32; font.pixelSize: 13; Layout.fillWidth: true
                        onClicked: root.pick("manual")
                    }
                    OnlineBtn {
                        text: "自动识别区域"; Accessible.name: "自动识别区域"
                        implicitHeight: root.tightSetup ? 28 : 32; font.pixelSize: 13; Layout.fillWidth: true
                        onClicked: root.pick("auto")
                    }
                }
                MarkGuide { visible: root.wide && !root.capture.id && root.height > 700; Layout.fillWidth: true; scoreLabel: root.scoreLabel; submit: root.needButton }
                Flow {
                    visible: !!root.capture.id; Layout.fillWidth: true; spacing: 6
                    Tag { label: "答案区"; done: !!root.marks.answer }
                    Tag { label: root.scoreLabel; done: root.scored }
                    Tag { visible: root.needButton || done; label: "提交按钮"; done: !!root.marks.submit }
                    Tag { visible: done; label: "换卷标识"; done: !!root.marks.identity }
                }
            }
            Card {
                enabled: !root.busy
                RowLayout {
                    objectName: "onlineBatchBar"
                    Layout.fillWidth: true; spacing: 5
                    Heading { text: "批量阅卷"; Layout.fillWidth: false }
                    Item { Layout.fillWidth: true }
                    Switch {
                        id: autoGrade; text: "AI 自主批阅"; font.pixelSize: 12; implicitHeight: root.tightSetup ? 28 : 30; spacing: 5
                        checked: !!root.options.ai_takeover
                        onClicked: root.setOptions(Object.assign({},root.options,{ai_takeover:checked}))
                        indicator: Rectangle {
                            implicitWidth: 34; implicitHeight: 18; radius: 9
                            x: autoGrade.leftPadding; anchors.verticalCenter: parent.verticalCenter
                            color: autoGrade.checked ? ui.accent : ui.muted
                            Rectangle {
                                width: 14; height: 14; radius: 7; color: 'white'; y: 2
                                x: 2 + autoGrade.visualPosition * 16
                                Behavior on x { enabled: !autoGrade.down; NumberAnimation { duration: ui.motion } }
                            }
                        }
                    }
                    OnlineBtn { text: "批量设置"; implicitHeight: 26; font.pixelSize: 11; onClicked: settings.showSettings(root.options) }
                }
            }
        }
        RowLayout {
            objectName: "onlineActionBar"
            visible: !root.monitoring; Layout.fillWidth: true
            Hint { visible: root.wide; text: root.activity || (root.canStart ? "试评完成，请核对后再批量提交。" : !root.marks.answer ? "请先标记答案区域。" : !root.ready ? "请补齐打分或提交标记。" : "试运行不会向平台提交分数。") }
            Btn { visible: !root.menu.current && !root.activity; text: "重试"; onClicked: root.load() }
            Btn { text: root.activity && !root.wide ? root.activity : "试运行（不提交）"; Layout.fillWidth: !root.wide; kind: root.trial ? "normal" : "soft"; enabled: !root.busy && !root.saving && !!root.marks.answer && (!(root.parts || root.buttons) || root.scored); onClicked: root.dryRun() }
            Btn { text: "开始批量阅卷"; kind: "primary"; enabled: root.canStart; Layout.fillWidth: !root.wide; onClicked: confirm.open() }
        }
        RowLayout {
            id: runningActions; objectName: "onlineRunningActions"
            visible: root.running && !root.editableRun
            Layout.fillWidth: true
            Hint { visible: root.wide; text: "请保持平台位置不变，避免遮挡已标记区域。" }
            Btn {
                text: root.job.review ? "确认分数并继续" : root.job.retry_token ? "重试当前份" : root.paused ? "继续阅卷" : root.job.pause_state === "requested" ? "正在暂停…" : "暂停阅卷"
                Layout.fillWidth: !root.wide; kind: "primary"
                enabled: !root.busy && !root.saving && !root.offline && root.job.report_id != null && !root.job.duplicate_wait && root.job.pause_state !== "requested"
                onClicked: root.pauseOrResume()
            }
            Btn { text: "停止 · F8"; kind: "danger"; enabled: !root.commandPending; Layout.fillWidth: !root.wide; onClicked: root.command("stop",null) }
            Btn { visible: root.paused; text: "修改题目"; kind: "soft"; enabled: !root.busy && !root.saving && !root.offline; Layout.fillWidth: !root.wide; onClicked: root.editPausedQuestion() }
        }
        RowLayout {
            id: resumeActions; objectName: "onlineResumeActions"
            visible: root.editableRun
            Layout.fillWidth: true
            Btn { text: root.dirty ? "保存并继续阅卷" : "继续阅卷"; kind: "primary"; Layout.fillWidth: true
                enabled: !root.busy && !root.saving && !root.offline && root.job.report_id != null && root.job.pause_state === "paused"
                onClicked: root.pauseOrResume() }
            Btn { text: "停止 · F8"; kind: "danger"; enabled: !root.commandPending; Layout.fillWidth: true; onClicked: root.command("stop",null) }
        }
        RowLayout {
            id: summaryActions; objectName: "onlineSummaryActions"
            visible: root.monitoring && !root.running
            Layout.fillWidth: true
            Btn { objectName: "onlineBackToSetup"; text: "返回题目设置"; Layout.fillWidth: true; onClicked: root.leaveResults(false) }
            Btn { objectName: "onlineOpenStats"; text: "查看统计"; kind: "primary"; Layout.fillWidth: true; onClicked: root.leaveResults(true) }
        }
    }
    OnlineOptions { id: settings; saving: root.busy; onSave: function(next) { root.setOptions(next) } }
    OnlineTrial { id: trialSheet; onRetry: root.dryRun() }
    OnlineFinish {
        id: finishSheet
        busy: root.commandPending
        onDecide: function(finishNow) {
            if (root.commandPending || !root.job.end_prompt || root.job.end_prompt.token !== finishSheet.token) return
            root.command("finish", {token: finishSheet.token, end: finishNow})
        }
    }
    component Ask: Popup {
        enter: Reveal {}
        exit: Reveal { closing: true }
        property string title
        property string message
        property string actionLabel
        signal accepted()
        id: ask; modal: true; focus: true; anchors.centerIn: parent; width: Math.min(parent.width,400); padding: 20
        background: Panel {}
        contentItem: ColumnLayout {
            spacing: 16
            Heading { text: ask.title }
            Hint { text: ask.message; color: ui.ink }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Btn { text: "取消"; onClicked: ask.close() }
                Btn { text: ask.actionLabel; kind: "danger"; onClicked: { ask.close(); ask.accepted() } }
            }
        }
    }
    Ask { id: remove; title: "删除题目 " + (root.menu.current || "") + "？"; message: "将删除当前题目及其评分规则，操作无法撤销。"; actionLabel: "删除题目"; onAccepted: root.change("delete", root.menu.current) }
    Ask {
        id: confirm; title: "确认批量提交？"; actionLabel: "开始并提交"
        message: (root.job.pending ? "上一轮末份提交仍待核对，请先在网阅平台确认。\n\n" : "")
                 + "将向「" + (root.capture.title || "无标题窗口") + "」实际填写并提交分数。\n" + root.submitLabel + " · " + root.countLabel + (root.options.ai_takeover ? " · AI 自主批阅" : "") + "。请先核对试评结果和平台位置。按 F8 可停止。"
        onAccepted: root.start()
    }
}
