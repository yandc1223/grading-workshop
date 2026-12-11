const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

const S = {
  projects: [], project: null, qi: 0, page: 0,
  settings: null, job: null, results: [], summary: null,
  saveTimer: null, pollTimer: null,
  drag: null, zoom: 1, selecting: false, paperVersion: 0,
  pendingSave: null, saving: Promise.resolve(), selectionRequest: 0,
  reportSource: 'online',
  localReportQuestion: null,
  onlineReport: { id: null, page: 1, request: 0, recognition: null },
  rpa: { answer: null, identity: null, score: null, scorePoints: [], submit: null,
    capture: null, token: null, options: null, job: null, busy: false, activity: '',
    pollTimer: null, pollGeneration: 0, summary: false, commandPending: false, takeoverSave: null },
};

const GRADES = ['小学一年级', '小学二年级', '小学三年级', '小学四年级', '小学五年级', '小学六年级', '初一', '初二', '初三', '高一', '高二', '高三'];

const BUBBLE_TYPE = '选择题（填涂型）';
const COMMON_TYPES = ['填空题', '解答题', BUBBLE_TYPE, '画图题'];
const SUBJECT_TYPES = new Map([
  ['语文', ['阅读理解题', '作文题']],
  ['数学', ['计算题', '证明题']],
  ['英语', ['阅读理解题', '作文题']],
  ['物理', ['计算题']],
  ['化学', ['计算题']],
  ['生物', []],
  ['政治', []],
  ['历史', []],
  ['地理', []],
]);
const CHOICES = {
  subject: ['语文', '数学', '英语', '物理', '化学', '生物', '政治', '历史', '地理', '科学'],
  type: [...COMMON_TYPES, '阅读理解题', '作文题', '计算题', '证明题', '选择题', '判断题'],
};
const CUSTOM_CHOICE = '::custom::';

function setChoice(select, value) {
  const selected = value || CHOICES[select.dataset.choice][0];
  if (!Array.from(select.options).some((option) => option.value === selected)) {
    select.add(new Option(selected, selected), select.options[select.options.length - 1]);
  }
  select.value = selected;
  select.dataset.previous = selected;
}

function replaceChoices(select, options, selected) {
  select.replaceChildren(...options.map((item) => new Option(item, item)),
    new Option('自定义…', CUSTOM_CHOICE));
  setChoice(select, selected || options[0]);
}

function questionTypes(subject) {
  const extra = SUBJECT_TYPES.get(subject);
  return extra ? [...COMMON_TYPES, ...extra] : CHOICES.type;
}

function fillTypeChoices(select, subject, selected) {
  replaceChoices(select, questionTypes(subject), selected);
  select.dataset.subject = subject;
}

function bindChoices() {
  for (const select of $$('select[data-choice]')) {
    replaceChoices(select, CHOICES[select.dataset.choice]);
    select.addEventListener('change', () => {
      if (select.value !== CUSTOM_CHOICE) {
        setChoice(select, select.value);
        return;
      }
      const name = select.labels[0].textContent;
      const custom = window.prompt(`请输入${name}`, '')?.trim();
      if (!custom || custom === CUSTOM_CHOICE) {
        setChoice(select, select.dataset.previous);
      } else if (custom.length > 30) {
        setChoice(select, select.dataset.previous);
        toast(`${name}最多 30 个字符`);
      } else {
        setChoice(select, custom);
      }
    });
  }
}

function toast(msg, ms = 2400) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._t);
  t._t = setTimeout(() => t.classList.remove('show'), ms);
}

function setText(element, value) {
  const text = String(value ?? '');
  if (element.textContent !== text) element.textContent = text;
}

function animateResult(element) {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches || !element.animate) return;
  element.getAnimations().forEach((animation) => animation.cancel());
  element.animate([{ opacity: 0.55, transform: 'translateY(4px)' },
    { opacity: 1, transform: 'translateY(0)' }], { duration: 170, easing: 'ease-out' });
}

async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: {} };
  if (opts.form) { init.body = opts.form; }
  else if (opts.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  const r = await fetch(path, init);
  if (!r.ok) {
    let msg = r.statusText;
    let detailObj = null;
    try {
      const j = await r.json();
      // == 2026-12-09：detail 可能是对象（如 {needs_confirm, result_count}）==
      // 原来一律当字符串用，对象会被转成 "[object Object]"，
      // 前端就拿不到 needs_confirm 这类结构化信息。
      // 现在保留对象本身，message 仍用可读文本。
      if (Array.isArray(j.detail)) {
        msg = j.detail.map((e) => e.msg.replace(/^Value error, /, '')).join('；');
      } else if (j.detail && typeof j.detail === 'object') {
        detailObj = j.detail;
        msg = j.detail.message || j.detail.detail || JSON.stringify(j.detail);
      } else if (j.detail) {
        msg = j.detail;
      }
    } catch (e) { /* 非 JSON 响应，保留 statusText */ }
    const err = new Error(msg);
    if (detailObj) err.detail = detailObj;
    throw err;
  }
  const ct = r.headers.get('content-type') || '';
  return ct.includes('application/json') ? r.json() : r.text();
}

function curQ() {
  return S.project && S.project.questions ? S.project.questions[S.qi] : null;
}

/* ---------------- 项目 ---------------- */

async function loadProjects() {
  S.projects = await api('/api/projects');
  renderProjects();
}

function renderProjects() {
  const box = $('#projectList');
  if (!S.projects.length) {
    box.innerHTML = '<div class="hint" style="padding:8px 4px">还没有项目，点右上角「+ 新建」。</div>';
    return;
  }
  box.innerHTML = S.projects.map((p) => `
    <button type="button" class="proj-item ${S.project && S.project.id === p.id ? 'active' : ''}" data-id="${p.id}">
      <div class="n">${esc(p.name)}</div>
      <div class="m">${esc(p.grade || '')} · ${esc(p.subject || '')} · ${p.questions} 题 · ${p.page_count} 页</div>
    </button>`).join('');
  box.querySelectorAll('.proj-item').forEach((el) => {
    el.onclick = () => selectProject(el.dataset.id).catch((e) => toast(e.message));
  });
}

async function selectProject(id, preferredQuestionId) {
  const request = ++S.selectionRequest;
  await flushSave();
  const [d, results] = await Promise.all([
    api(`/api/projects/${id}`), api(`/api/projects/${id}/results`),
  ]);
  if (request !== S.selectionRequest) return;
  clearInterval(S.pollTimer);
  S.project = d.project;
  $('#localDoublePass').checked = false;
  S.localReportQuestion = null;
  S.qi = Math.max(0, S.project.questions.findIndex(q => q.id === preferredQuestionId));
  S.page = 0;
  S.zoom = 1;
  S.selecting = false;
  S.job = d.job;
  S.results = results;
  S.trialRegion = null;
  S.summary = null;
  renderProjects();
  renderQuestions();
  fillEditor();
  renderPage();
  renderExam();
  renderJob(S.job);
  setBusy(S.job.running);
  if (S.job.running) pollJob();
  await loadSummary();
}

function renderExam() {
  const p = S.project;
  const info = p?.paper_file
    ? `${Math.ceil(p.page_count / p.pages_per_student)} 份 · ${p.page_count} 页 · 每份 ${p.pages_per_student} 页`
    : '尚未导入答题卡';
  $('#paperInfo').textContent = info;
  $('#examTitle').textContent = p?.name || '本地阅卷';
  $('#examMeta').textContent = p ? `${p.grade} · ${p.subject} · ${info}` : '导入答题卡后，在预览中框选作答区域';
  $('#btnEmptyImport').textContent = p ? '导入答题卡' : '＋ 创建本地阅卷';
}

function saveProject(patch = {}, delay = 350) {
  if (!S.project) return;
  Object.assign(S.project, patch);
  const { id, name, grade, subject, question_type, pages_per_student, auto_layout,
          identify_student, questions } = S.project;
  S.pendingSave = { id, body: structuredClone({ name, grade, subject, question_type, pages_per_student,
    auto_layout, identify_student, questions }) };
  clearTimeout(S.saveTimer);
  S.saveTimer = setTimeout(() => flushSave().catch((e) => toast('保存失败：' + e.message)), delay);
}

function flushSave() {
  clearTimeout(S.saveTimer);
  if (!S.pendingSave) return S.saving;
  const pending = S.pendingSave;
  S.pendingSave = null;
  const current = S.saving.catch(() => {}).then(() =>
    api(`/api/projects/${pending.id}`, { method: 'PUT', body: pending.body })
  );
  S.saving = current;
  current.catch(() => {
    if (S.saving === current && !S.pendingSave) S.pendingSave = pending;
  });
  return current;
}

function bindImport() {
  const dialog = $('#projectDialog');
  let targetId = null;
  let selection = [];
  let busy = false;
  const close = () => { if (!busy) dialog.close(); };
  const open = (p) => {
    targetId = p?.id || null;
    selection = [];
    $('#projectForm').reset();
    $('#newName').value = p?.name || '';
    $('#newGrade').value = p?.grade || '高一';
    setChoice($('#newSubject'), p?.subject);
    $('#newPps').value = p?.pages_per_student || 1;
    $('#projectDialogTitle').textContent = p ? '导入学生答题卡' : '创建本地阅卷';
    $('#importSummary').textContent = '照片按文件名顺序导入，支持 JPG、PNG、WebP。';
    $('#btnCreateProject').textContent = p ? '导入答题卡' : '创建考试';
    $('#btnCreateProject').disabled = Boolean(p);
    dialog.showModal();
  };
  $('#btnNewProject').onclick = () => open(null);
  $('#btnEmptyImport').onclick = $('#btnUpload').onclick = () => open(S.project);
  $('#btnCloseProject').onclick = $('#btnCancelProject').onclick = close;
  dialog.addEventListener('cancel', (event) => { if (busy) event.preventDefault(); });
  $('#btnPickPdf').onclick = () => $('#newPdf').click();
  $('#btnPickPhotos').onclick = () => $('#newPhotos').click();
  const sorter = new Intl.Collator('zh-CN', { numeric: true });
  function updateSelection(files, isPdf) {
    selection = files;
    $('#importSummary').textContent = !files.length ? '未找到支持的照片。'
      : isPdf ? files[0].name : `已选择 ${files.length} 张照片，从「${files[0].name}」开始`;
    $('#btnCreateProject').textContent = files.length ? '导入学生答题卡' : '创建考试';
    $('#btnCreateProject').disabled = Boolean(targetId && !files.length);
  }
  $('#newPdf').onchange = (e) => updateSelection([...e.target.files], true);
  $('#newPhotos').onchange = (e) => updateSelection([...e.target.files]
    .filter((file) => /\.(jpe?g|png|webp)$/i.test(file.name))
    .sort((a, b) => sorter.compare(a.webkitRelativePath || a.name, b.webkitRelativePath || b.name)), false);
  // == 2026-12-11 修复（验收者 vf-265 报）：新建项目对话框缺必填时毫无反馈 ==
  //
  // 现象：清空「考试名称」点「创建考试」，对话框不关、无 toast、无任何提示。
  // 根因与答题卡那个 bug 同类：字段带 required，浏览器原生校验在 submit 之前
  // 就拦下，下面 onsubmit 里的 `return toast('请输入考试名称和科目')` 永远执行不到。
  //
  // 实测（vf-265）：submit 次数 0、invalid 次数 1、全局 toast 为空、对话框仍打开。
  //
  // 这里补一个 invalid 监听，把第一个无效字段的名字用 toast 告诉用户。
  // 用 toast 是因为这个对话框里没有专门的 status 提示行。
  //
  // == 2026-12-11 修复（验收者 vf-266/sol 指出）==
  // invalid 事件对每个无效字段各触发一次，且**触发顺序是反的**（实测）。
  // 原来每次弹 toast，多个字段缺失时会连弹、用户只看到最后一个。
  // 改为：invalid 只记账，点完按钮后在下一帧统一取「表单里第一个无效字段」提示。
  const projectForm = $('#projectForm');
  let projectInvalidSeen = false;
  projectForm.addEventListener('invalid', (event) => {
    event.preventDefault();
    projectInvalidSeen = true;
  }, true);
  document.addEventListener('click', (e) => {
    if (!e.target?.closest?.('#btnCreateProject')) return;
    projectInvalidSeen = false;
    requestAnimationFrame(() => {
      if (!projectInvalidSeen) return;
      const first = projectForm.querySelector(':invalid');
      if (!first) return;
      let label = '';
      if (first.id) {
        label = document.querySelector(`label[for="${first.id}"]`)?.textContent?.trim() || '';
      }
      toast(`请填写「${label || '必填项'}」`);
      first.focus?.();
    });
  }, true);

  $('#projectForm').onsubmit = async (event) => {
    event.preventDefault();
    if (busy) return;
    const details = {
      name: $('#newName').value.trim(), grade: $('#newGrade').value,
      subject: $('#newSubject').value.trim(), pages_per_student: Number($('#newPps').value),
    };
    if (!details.name || !details.subject) return toast('请输入考试名称和科目');
    busy = true;
    const submit = $('#btnCreateProject');
    submit.disabled = true;
    $('#btnPickPdf').disabled = $('#btnPickPhotos').disabled = true;
    try {
      await flushSave();
      if (!targetId) {
        const p = await api('/api/projects', { method: 'POST',
          body: { ...details, question_type: '填空题', full_score: 5, step: 1 } });
        targetId = p.id;
      }
      if (selection.length) {
        const pdf = selection.length === 1 && /\.pdf$/i.test(selection[0].name);
        const endpoint = `/api/projects/${targetId}/${pdf ? 'paper' : 'photos'}`;
        const form = new FormData();
        for (const file of selection) form.append(pdf ? 'file' : 'files', file);
        // == 已有成绩时先确认再覆盖（2026-12-09）==
        //
        // 后端在「换答题卡 + 该项目已有成绩」时返回 409，带 needs_confirm 与成绩条数。
        // 原来直接把这个 409 当普通错误弹出来，用户会以为不支持换卷；
        // 现在弹一个确认框说清后果，确认后带 force=true 重发。
        try {
          await api(endpoint, { method: 'POST', form });
        } catch (e) {
          // 后端把结构化信息放在 detail 里，api() 已挂到 err.detail 上
          const info = e && e.detail && typeof e.detail === 'object' ? e.detail : null;
          const needsConfirm = Boolean(info && info.needs_confirm)
            || /needs_confirm/.test(String(e.message || ''));
          if (!needsConfirm) throw e;
          const count = (info && info.result_count != null) ? info.result_count : '若干';
          const ok = confirm(
            `这个考试已有 ${count} 份批改成绩。\n\n` +
            `换成新的答题卡后，旧成绩将不再对应新试卷。\n\n` +
            `点「确定」= 覆盖答题卡并清空旧成绩\n` +
            `点「取消」= 不动现有数据（想保留旧成绩，请用「＋ 新建」另开一个考试）`);
          if (!ok) {
            $('#importSummary').textContent = '已取消，原有答题卡和成绩保持不变。';
            return;
          }
          const form2 = new FormData();
          for (const file of selection) form2.append(pdf ? 'file' : 'files', file);
          await api(`${endpoint}?force=true`, { method: 'POST', form: form2 });
        }
        S.paperVersion++;
      }
      await api(`/api/projects/${targetId}`, { method: 'PUT', body: details });
      await loadProjects();
      await selectProject(targetId);
      switchView($('.tab[data-view="local"]'), { expandPaper: Boolean(selection.length) });
      dialog.close();
      toast(selection.length ? '答题卡已导入' : '考试已创建');
    } catch (e) {
      $('#importSummary').textContent = '导入失败：' + e.message;
    } finally {
      busy = false;
      submit.disabled = false;
      $('#btnPickPdf').disabled = $('#btnPickPhotos').disabled = false;
    }
  };
}

/* ---------------- 题目 ---------------- */

function renderQuestions() {
  const box = $('#questionList');
  const inReport = inLocalReport();
  $('#btnAddQuestion').disabled = !S.project;
  updateQuestionDeleteButton();
  if (!S.project) { box.innerHTML = ''; return; }
  const questions = S.project.questions;
  const total = questions.reduce((sum, q) => sum + q.full_score, 0);
  const totalActive = inReport && !S.localReportQuestion;
  box.innerHTML = (inReport ? `<button type="button" class="q-item ${totalActive ? 'active' : ''}" id="localReportTotal" aria-pressed="${totalActive}">
      <span class="t">总分</span><span class="s">${fmt(total)} 分</span></button>` : '') +
    questions.map((q, i) => {
      const active = inReport ? q.id === S.localReportQuestion : i === S.qi;
      return `
    <button type="button" class="q-item ${active ? 'active' : ''}" data-i="${i}" aria-pressed="${active}">
      <span class="idx">${q.index}</span>
      <span class="t" title="${esc(q.title || '未命名题目')}">${esc(q.title || '未命名题目')}</span>
      <span class="s">${q.full_score} 分</span>
    </button>`;
    }).join('');
  if (inReport) {
    $('#localReportTotal').onclick = () => {
      S.localReportQuestion = null;
      renderQuestions();
      renderReport();
    };
  }
  box.querySelectorAll('.q-item[data-i]').forEach((el) => {
    el.onclick = () => {
      S.qi = Number(el.dataset.i);
      S.selecting = false;
      if (inReport) {
        S.localReportQuestion = curQ().id;
        renderReport();
      }
      renderQuestions(); fillEditor(); drawOverlay(); renderRegion();
    };
  });
}

function inLocalReport() {
  return document.body.dataset.view === 'report' && S.reportSource === 'local';
}

function updateQuestionDeleteButton() {
  $('#btnDeleteQuestion').disabled = !curQ() || Boolean(S.job?.running) ||
    (inLocalReport() && !S.localReportQuestion);
}

const BUBBLE_DEFAULTS = {
  option_count: 4, style: 'brackets', layout: 'horizontal', group_size: 5,
  policy: 'fixed_2', answer_key: '', weights: '',
};

const LEGACY_BUBBLE_POLICIES = new Map([
  ['half', '少选得一半分'],
  ['half_up', '少选得一半分（上取整）'],
  ['half_down', '少选得一半分（下取整）'],
  ['ratio', '少选按比例得分'],
  ['ratio_up', '少选按比例得分（上取整）'],
  ['ratio_down', '少选按比例得分（下取整）'],
  ['ignore_extra_ratio', '错/多选不扣分，少选按比例得分'],
  ['ignore_extra_half', '错/多选不扣分，选对部分得一半分'],
]);

function bubbleFields(scope) {
  return $$(
    `#${scope}BubbleOptions [data-bubble], #${scope}BubbleRules [data-bubble]`
  );
}

function fillBubble(scope, settings = {}) {
  for (const field of bubbleFields(scope)) {
    const key = field.dataset.bubble;
    const value = settings[key] ?? BUBBLE_DEFAULTS[key];
    if (key === 'policy') {
      field.querySelector('[data-legacy]')?.remove();
      if (LEGACY_BUBBLE_POLICIES.has(value)) {
        const option = new Option('沿用旧规则 · ' + LEGACY_BUBBLE_POLICIES.get(value), value);
        option.dataset.legacy = '';
        field.add(option);
      }
    }
    field.value = value;
    if (key === 'policy' && field.selectedIndex === -1) field.value = BUBBLE_DEFAULTS.policy;
  }
}

function readBubble(scope) {
  const settings = scope === 'local' ? {weights: curQ()?.bubble?.weights || ''} : {};
  for (const field of bubbleFields(scope)) {
    const key = field.dataset.bubble;
    if (field.type === 'number') {
      const value = field.valueAsNumber;
      settings[key] = Number.isInteger(value) && value >= Number(field.min) && value <= Number(field.max)
        ? value : BUBBLE_DEFAULTS[key];
    } else {
      settings[key] = field.value.trim();
    }
  }
  return settings;
}

function showBubble(scope) {
  const online = scope === 'online';
  const type = $(online ? '#onlineType' : '#f-type').value;
  const active = type === BUBBLE_TYPE && (online || curQ());
  const choice = type === '选择题' || type === BUBBLE_TYPE;
  $('#' + scope + 'ImageRules').textContent = choice ? '导入答案' : '截图导入';
  const settings = readBubble(scope);
  const rubric = $(online ? '#onlineRubric' : '#f-rubric').value.trim();
  const legacy = rubric && !rubric.includes('【待填写') && !settings.answer_key;
  if (!online) {
    $('#localEqualWeights').hidden = !settings.weights;
    $('#localBubbleRules .hint').textContent = settings.weights
      ? '沿用本题已保存的分值：' + settings.weights
      : '各小题平分满分。多选答案可写为 AB。';
  }
  $(online ? '#onlineBubbleDetails' : '#localBubbleOptions').hidden = !active;
  if (online && !active) $('#onlineBubbleDetails').open = false;
  $(`#${scope}BubbleRules`).hidden = !active;
  $(`#${scope}TextRules`).hidden = Boolean(active && !legacy);
  $(online ? '#btnRpaDraft' : '#btnDraft').textContent = active ? '起草标准答案' : online ? '修改评分规则' : '起草评分规则';
  if (!online) $('#btnExtra').hidden = Boolean(active && !legacy);
  for (const field of bubbleFields(scope)) {
    field.disabled = !active || (online && Boolean(S.rpa.busy || S.rpa.job?.running || !S.rpa.options));
  }
}

/* ---------------- 选择题答案：区间批量粘贴 ---------------- */

// 打开「按区间粘贴答案」对话框。
// 支持 1-10: ABDBABDACB 与 1:A 2:B 混写；解析与校验全部在后端完成，
// 这里只负责收集输入、展示预览、确认后写入。
async function openAnswerKeyPaste(scope) {
  const project = S.project;
  const q = curQ();
  if (!project || !q) return;

  const old = document.getElementById('answerKeyPasteDialog');
  if (old) old.remove();

  const mask = document.createElement('div');
  mask.id = 'answerKeyPasteDialog';
  mask.style.cssText = 'position:fixed;inset:0;background:#0006;z-index:9999;'
    + 'display:flex;align-items:center;justify-content:center;';

  const box = document.createElement('div');
  box.style.cssText = 'background:#fff;border-radius:10px;width:min(760px,94vw);'
    + 'max-height:88vh;display:flex;flex-direction:column;overflow:hidden;';

  const head = document.createElement('div');
  head.style.cssText = 'padding:14px 18px;border-bottom:1px solid #e3e6ec;'
    + 'display:flex;justify-content:space-between;align-items:center;';
  head.innerHTML = `<strong>批量粘贴标准答案 · 第 ${q.index} 题（${q.sub_count} 小题）</strong>`;
  const closeBtn = document.createElement('button');
  closeBtn.className = 'sm ghost';
  closeBtn.textContent = '关闭';
  closeBtn.onclick = () => mask.remove();
  head.append(closeBtn);

  const body = document.createElement('div');
  body.style.cssText = 'padding:14px 18px;overflow:auto;flex:1;';

  const tip = document.createElement('div');
  tip.style.cssText = 'background:#eef3fb;border:1px solid #c9d8ef;border-radius:8px;'
    + 'padding:10px 12px;margin-bottom:12px;font-size:13px;line-height:1.7;';
  tip.innerHTML = '支持两种写法，可混用：<br>'
    + '· 区间：<code>1-10: ABDBABDACB</code>（题号连续，字母按顺序对应）<br>'
    + '· 逐题：<code>1:A 2:B 3:D</code><br>'
    + '<b>答案必须覆盖全部小题，缺一个都不能保存，也不能用于批阅。</b>';
  body.append(tip);

  const ta = document.createElement('textarea');
  ta.rows = 7;
  ta.style.cssText = 'width:100%;box-sizing:border-box;font-size:13px;'
    + 'font-family:Consolas,monospace;border:1px solid #e3e6ec;border-radius:6px;padding:8px;';
  ta.placeholder = '1-10: ABDBABDACB\n11-20: CACDABDBDC\n21-30: BABBDADCDB';
  ta.value = (q.bubble?.answer_key || '');
  body.append(ta);

  const result = document.createElement('div');
  result.style.cssText = 'margin-top:12px;font-size:13px;line-height:1.7;';
  body.append(result);

  const foot = document.createElement('div');
  foot.style.cssText = 'padding:12px 18px;border-top:1px solid #e3e6ec;'
    + 'display:flex;gap:10px;justify-content:flex-end;';
  const cancel = document.createElement('button');
  cancel.className = 'sm outline';
  cancel.textContent = '取消';
  cancel.onclick = () => mask.remove();
  const applyBtn = document.createElement('button');
  applyBtn.className = 'sm emphasis';
  applyBtn.textContent = '校验并保存';
  applyBtn.disabled = true;
  foot.append(cancel, applyBtn);

  const endpoint = `/api/projects/${project.id}/questions/${q.id}/answer-key`;
  let lastOk = false;

  async function doPreview() {
    lastOk = false;
    applyBtn.disabled = true;
    result.innerHTML = '<span style="color:#5b6472;">正在校验…</span>';
    let data;
    try {
      data = await api(`${endpoint}/preview`, { method: 'POST', body: { text: ta.value } });
    } catch (e) {
      result.innerHTML = `<span style="color:#b3261e;">校验失败：${e.message}</span>`;
      return;
    }
    const lines = [];
    lines.push(`已解析 <b>${data.got_count}</b> / ${data.expected_count} 个答案`);
    for (const err of data.errors || []) {
      lines.push(`<div style="color:#b3261e;">✗ ${err}</div>`);
    }
    if ((data.warnings || []).length) {
      for (const w of data.warnings) lines.push(`<div style="color:#8a6d00;">! ${w}</div>`);
    }
    if ((data.changes || []).length) {
      lines.push('<div style="margin-top:6px;color:#5b6472;">与当前已保存答案的差异：</div>');
      for (const c of data.changes.slice(0, 40)) {
        lines.push(`<div style="color:#5b6472;">· ${c}</div>`);
      }
      if (data.changes.length > 40) {
        lines.push(`<div style="color:#5b6472;">…共 ${data.changes.length} 处</div>`);
      }
    }
    result.innerHTML = lines.join('');
    lastOk = Boolean(data.complete);
    applyBtn.disabled = !lastOk;
  }

  ta.addEventListener('input', () => {
    clearTimeout(ta._t);
    ta._t = setTimeout(doPreview, 400);
  });

  applyBtn.onclick = async () => {
    if (!lastOk) return;
    applyBtn.disabled = true;
    try {
      const saved = await api(`${endpoint}/apply`, { method: 'POST', body: { text: ta.value } });
      // 同步到界面上的输入框，并触发保存
      const field = $(`#${scope}BubbleRules [data-bubble="answer_key"]`);
      if (field) {
        field.value = saved.answer_key;
        field.dispatchEvent(new Event('input', { bubbles: true }));
        field.dispatchEvent(new Event('change', { bubbles: true }));
      }
      mask.remove();
      toast(`已保存第 ${q.index} 题 ${saved.count} 个标准答案`);
    } catch (e) {
      applyBtn.disabled = false;
      result.innerHTML = `<span style="color:#b3261e;">保存失败：${e.message}</span>`;
    }
  };

  box.append(head, body, foot);
  mask.append(box);
  document.body.append(mask);
  ta.focus();
  if (ta.value.trim()) doPreview();
}

function bindBubble() {
  for (const scope of ['local', 'online']) {
    for (const panel of ['Options', 'Rules']) {
      $(`#${scope}Bubble${panel}`).append($(`#bubble${panel}Template`).content.cloneNode(true));
    }
    fillBubble(scope);
    // == 区间批量粘贴答案（2026-12-07）==
    //
    // 选择题常做成表格：题号一行、答案一行。摊平后逐字敲 30 个答案既慢又易错。
    // 这里提供「1-10: ABDBABDACB」这种区间粘贴，交给服务端做确定性解析：
    //   1) 先预览（含缺失/重复/越界/非法选项校验与新旧差异）
    //   2) 用户确认后才写入
    // 不完整的答案键一律拒绝写入，也不允许用于批阅（后端已硬校验）。
    const pasteBtn = $(`#${scope}BubbleRules [data-bubble-action="paste-range"]`);
    if (pasteBtn) {
      pasteBtn.onclick = () => openAnswerKeyPaste(scope);
    }
    const policy = $(`#${scope}BubbleOptions [data-bubble="policy"]`);
    policy.addEventListener('change', () => {
      if (!policy.selectedOptions[0]?.hasAttribute('data-legacy')) {
        policy.querySelector('[data-legacy]')?.remove();
      }
    });
  }
  $('#localBubbleRules .bubble-weights').remove();
  $('#onlineBubbleOptions').append($('#onlineBubbleRules .bubble-weights'));
  const equal = document.createElement('button');
  equal.id = 'localEqualWeights';
  equal.className = 'sm';
  equal.type = 'button';
  equal.textContent = '改为均分';
  equal.hidden = true;
  equal.onclick = () => {
    curQ().bubble.weights = '';
    saveProject();
    showBubble('local');
  };
  $('#localBubbleRules').append(equal);
  for (const field of bubbleFields('local')) {
    field.addEventListener('input', () => {
      const q = curQ();
      if (!q || $('#f-type').value !== BUBBLE_TYPE || !field.checkValidity()) return;
      q.bubble = {...q.bubble, ...readBubble('local')};
      saveProject();
      showBubble('local');
    });
  }
}

function validLocalBubble() {
  return $('#localBubbleOptions').hidden || bubbleFields('local').every((field) => field.reportValidity());
}

function fillEditor() {
  const q = curQ();
  const dis = !q;
  $('#view-local .grading-panel .body').classList.toggle('no-question', dis);
  ['#f-title', '#f-full', '#f-step', '#f-index', '#f-sub', '#f-prompt', '#f-ref', '#f-rubric', '#f-extra', '#f-anchors',
    '#f-type', '#f-grade', '#f-subject', '#btnDraft', '#localImageRules']
    .forEach((s) => { $(s).disabled = dis; });
  if (S.project) {
    $('#f-grade').value = S.project.grade || '高三';
    setChoice($('#f-subject'), S.project.subject);
  }
  if (!q) { showBubble('local'); return; }
  $('#f-title').value = q.title || '';
  fillTypeChoices($('#f-type'), S.project.subject, q.question_type || S.project.question_type);
  $('#f-full').value = formatScore(q.full_score);
  $('#f-step').value = q.step;
  $('#f-index').value = q.index;
  $('#f-sub').value = q.sub_count;
  $('#f-prompt').value = q.prompt || '';
  $('#f-ref').value = q.reference || '';
  $('#f-rubric').value = q.rubric || '';
  $('#f-extra').value = q.extra || '';
  $('#f-anchors').value = (q.anchors || []).map((a) => `${a.score} | ${a.text}`).join('\n');
  fillBubble('local', q.bubble);
  showBubble('local');
  renderProjects();
}

function bindEditor() {
  const simple = [
    ['#f-title', 'title', String],
    ['#f-full', 'full_score', Number],
    ['#f-step', 'step', Number],
    ['#f-index', 'index', Number],
    ['#f-sub', 'sub_count', Number],
    ['#f-prompt', 'prompt', (v) => v],
    ['#f-ref', 'reference', (v) => v],
    ['#f-rubric', 'rubric', (v) => v],
    ['#f-extra', 'extra', (v) => v],
  ];
  simple.forEach(([sel, key, cast]) => {
    $(sel).addEventListener('input', () => {
      const q = curQ(); if (!q) return;
      const input = $(sel);
      if (input.type === 'number' && (!input.value || !input.checkValidity())) return;
      q[key] = cast(input.value);
      if (['index', 'title', 'full_score'].includes(key)) renderQuestions();
      saveProject();
    });
  });

  $('#f-anchors').addEventListener('input', () => {
    const q = curQ(); if (!q) return;
    q.anchors = $('#f-anchors').value.split('\n').map((line) => {
      const m = line.split('|');
      if (m.length < 2) return null;
      const sc = parseFloat(m[0]);
      if (isNaN(sc)) return null;
      return { score: sc, text: m.slice(1).join('|').trim(), note: '' };
    }).filter(Boolean);
    saveProject();
  });

  $('#f-grade').addEventListener('change', () => {
    saveProject({ grade: $('#f-grade').value });
    renderExam();
  });
  $('#f-type').addEventListener('change', () => {
    const q = curQ();
    if (!q) return;
    q.question_type = $('#f-type').value;
    showBubble('local');
    saveProject();
  });
  $('#f-subject').addEventListener('change', () => {
    const subject = $('#f-subject').value.trim() || '语文';
    saveProject({ subject });
    const type = $('#f-type');
    fillTypeChoices(type, subject, type.value);
    renderExam();
  });
  $('#btnExtra').onclick = () => {
    const field = $('#extraField');
    field.hidden = !field.hidden;
    $('#btnExtra').setAttribute('aria-expanded', String(!field.hidden));
    if (!field.hidden) $('#f-extra').focus();
  };
  $('#btnAddQuestion').onclick = () => {
    if (!S.project) return toast('先新建项目');
    const n = Math.max(0, ...S.project.questions.map((q) => q.index)) + 1;
    S.project.questions.push({
      id: 'q_' + Math.random().toString(36).slice(2, 10),
      index: n, title: `第${n}题`, sub_count: 1, full_score: 10, step: 1,
      prompt: '', reference: '', rubric: '', extra: '', regions: [], anchors: [],
    });
    S.qi = S.project.questions.length - 1;
    S.selecting = false;
    renderQuestions(); fillEditor(); drawOverlay(); renderRegion();
    saveProject();
  };

  $('#btnDraft').onclick = () => openRubricChat(readLocalRubricChat, (draft) => {
    if ($('#f-type').value === BUBBLE_TYPE) return fillDraftKey('local', draft);
    curQ().rubric = draft;
    $('#f-rubric').value = draft;
    showBubble('local');
    saveProject();
  });

}

/* ---------------- 页面预览与框选 ---------------- */

function renderPage() {
  const p = S.project;
  const stage = $('#pageStage'), img = $('#pageImg'), empty = $('#pageEmpty');
  S.drag = null;
  stage.hidden = true;
  $('#pageCanvas').width = 0;
  empty.hidden = Boolean(p?.paper_file);
  $('#pageLabel').textContent = p?.paper_file ? `第 ${S.page + 1} / ${p.page_count} 页` : '第 0 / 0 页';
  $('#btnPrev').disabled = !p?.paper_file || S.page === 0;
  $('#btnNext').disabled = !p?.paper_file || S.page + 1 >= p.page_count;
  for (const id of ['btnZoomOut', 'btnZoomFit', 'btnZoomIn']) $('#' + id).disabled = !p?.paper_file;
  renderRegion();
  if (!p?.paper_file) { img.onload = img.onerror = null; img.removeAttribute('src'); return; }
  img.onload = () => { stage.hidden = false; fitCanvas(); };
  img.onerror = () => toast('答题卡预览加载失败');
  const src = localPageUrl(p, S.page, 140);
  if (img.getAttribute('src') !== src) img.src = src;
  else if (img.complete && img.naturalWidth) img.onload();
}

function fitCanvas() {
  const img = $('#pageImg'), c = $('#pageCanvas'), view = $('#paperViewport');
  if (document.body.classList.contains('desktop-resizing') ||
      $('#pageStage').hidden || !img.naturalWidth || !view.clientWidth || !view.clientHeight) return;
  const padding = getComputedStyle(view);
  const usableWidth = view.clientWidth - parseFloat(padding.paddingLeft) - parseFloat(padding.paddingRight);
  const usableHeight = view.clientHeight - parseFloat(padding.paddingTop) - parseFloat(padding.paddingBottom) - 1;
  const width = Math.max(1, Math.floor(Math.min(usableWidth, usableHeight * img.naturalWidth / img.naturalHeight))) * S.zoom + 'px';
  if (img.style.width !== width) img.style.width = width;
  const zoom = $('#btnZoomFit');
  const label = S.zoom === 1 ? '适合整页' : Math.round(S.zoom * 100) + '%';
  if (zoom.textContent !== label) zoom.textContent = label;

  const w = img.clientWidth, h = img.clientHeight;
  if (c.width === w && c.height === h) return;
  c.width = w;
  c.height = h;
  drawOverlay();
}

function localPageUrl(project, page, dpi) {
  const file = project.paper_file.split(/[\\/]/).pop();
  return `/api/projects/${project.id}/page/${page}.png?dpi=${dpi}&v=${encodeURIComponent(file)}-${S.paperVersion}`;
}

function renderRegion() {
  const q = curQ(), region = q?.regions?.[0], hasPaper = Boolean(S.project?.paper_file);
  const relative = hasPaper ? S.page % S.project.pages_per_student : 0;
  const currentSide = q?.regions?.some(part => part.page === relative);
  const busy = Boolean(S.job?.running);
  $('#btnDetectCard').disabled = !hasPaper || busy;
  // 试卷/答案三个按钮：上传类只要项目存在即可用；AI 生成还取决于是否已用文档答案
  for (const id of ['#btnUploadExam', '#btnUploadAnswers']) {
    const btn = $(id);
    if (btn) btn.disabled = busy || !S.project;
  }
  // AI 生成按钮的可用性由后端 answer-state 决定（是否有试卷、是否已用文档答案）。
  // renderRegion 会被频繁调用，这里异步刷新且不阻塞渲染。
  if (typeof refreshAnswerTools === 'function') refreshAnswerTools();
  $('#btnPairCards').disabled = !hasPaper || S.project.page_count < 2 || busy;
  // 「逐份定位作答区」开关已按用户要求删除，这里不再同步它的状态。
  // 「识别考生信息」是独立开关，默认打开；
  // 它与作答区定位无关，即使手动框选也要保持可操作，
  // 否则用户既看不到当前状态也无法修改。
  const identify = S.project?.identify_student !== false;
  $('#localIdentifyStudent').checked = identify;
  $('#localIdentifyStudent').disabled = !hasPaper || busy;
  $('#localIdentifyStudentHint').hidden = !hasPaper;
  if (!$('#localIdentifyStudentHint').hidden) {
    // == 2026-12-11 修正（我的 bug）：这里原来用 `auto` 三元判断 ==
    //
    // `auto` 原本是 `Boolean(S.project?.auto_layout)`，我在删除「逐份定位」
    // 开关时把它一起删了，却漏改了这个文件里后续 3 处引用，
    // 于是 renderRegion() 抛 `auto is not defined`，
    // **连带 renderPage() 后面的预览图加载全部中断** —— 用户看到的就是
    // 「答题卡预览打不开」。真实报错见页面底部 toast。
    //
    // 逐份定位已删除，auto 恒为 false，所以固定用「手动框选」这句说明。
    // 姓名识别仍是独立开关，与作答区定位无关，下面照常提示会读取姓名。
    $('#localIdentifyStudentHint').textContent =
      '会读取考生姓名与准考证号，用于成绩统计。';
  }
  $('#pageStage').classList.toggle('selecting', S.selecting);
  $('#btnRegion').disabled = !q || !hasPaper || busy;
  $('#btnRegion').setAttribute('aria-pressed', String(S.selecting));
  // 「完成框选」只在框选模式中出现
  const doneBtn = $('#btnRegionDone');
  if (doneBtn) doneBtn.hidden = !S.selecting;
  // 按钮文字：框选模式中提示当前已框几块，便于确认是否还要继续加
  //
  // == 2026-12-09 措辞修正 ==
  // 原来框过一块后按钮写「重新框选本题」，但实际逻辑已经是**追加**，
  // 「重新」会让用户以为会覆盖掉原来那块。改为「继续框选」。
  // 想重来请点右边的「清除」。
  const boxCount = (q?.regions || []).length;
  $('#btnRegion').textContent = S.selecting
    ? (boxCount ? `继续框选（已框 ${boxCount} 块）· 点此取消` : '拖拽框选 · 点此取消')
    : boxCount ? `继续框选（已框 ${boxCount} 块）` : '框选答案区域';
  // 2026-12-11：原为 `auto ? !q?.page_regions?.[S.page] : !currentSide`。
  // 逐份定位已删除，auto 恒为 false，直接按「本页有没有框」判断。
  $('#btnClearRegion').disabled = busy || !currentSide;
  $('#regionHint').textContent = S.selecting ? '在答题卡上拖拽绘制答案框'
    : hasPaper ? `第 ${Math.floor(S.page / S.project.pages_per_student) + 1} 份 · 第 ${S.page % S.project.pages_per_student + 1} 面` : '';
  // 只要本题有任何一块作答区就能试运行（多块时 regions[0] 未必在当前页）
  $('#btnTrial').disabled = !hasPaper || !boxCount || busy;
  $('#btnGrade').disabled = Boolean(S.job?.running) || !hasPaper || !S.project.questions.some((item) => item.regions?.length);
}

function drawOverlay() {
  const c = $('#pageCanvas'); if (!c || !c.width) return;
  const ctx = c.getContext('2d');
  ctx.clearRect(0, 0, c.width, c.height);
  const q = curQ(); if (!q) return;
  const W = c.width, H = c.height;
  function answerBox(x, y, w, h) {
    ctx.save();
    ctx.fillStyle = 'rgba(37,83,189,.14)';
    ctx.fillRect(x, y, w, h);
    ctx.strokeStyle = '#2553bd';
    ctx.lineWidth = 1;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(x, y, w, h);
    ctx.setLineDash([]);
    ctx.lineWidth = 3;
    const arm = Math.min(12, w / 2, h / 2);
    ctx.beginPath();
    for (const [cx, dx] of [[x, arm], [x + w, -arm]]) {
      for (const [cy, dy] of [[y, arm], [y + h, -arm]]) {
        ctx.moveTo(cx + dx, cy); ctx.lineTo(cx, cy); ctx.lineTo(cx, cy + dy);
      }
    }
    ctx.stroke();
    const label = `作答区域 · 第${q.index}题`;
    ctx.font = '12px "Microsoft YaHei UI", sans-serif';
    const labelWidth = ctx.measureText(label).width + 12;
    const labelX = Math.max(0, Math.min(x, W - labelWidth));
    const labelY = y >= 18 ? y - 18 : y;
    ctx.fillStyle = ctx.strokeStyle;
    ctx.fillRect(labelX, labelY, labelWidth, 18);
    ctx.fillStyle = '#fff';
    ctx.fillText(label, labelX + 6, labelY + 13);
    ctx.restore();
  }
  if (S.drag && S.drag.live) {
    const { x1, y1, x2, y2 } = S.drag;
    answerBox(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
    return;
  }
  const relative = S.page % S.project.pages_per_student;
  let shown = q.regions || [];
  // == 2026-12-11：逐份定位已删除，作答区一律取题目自己的 regions ==
  //
  // 这里原来有一段 `if (S.project.auto_layout) { ... }`：会去
  // trialRegion / page_regions / 批阅结果里找「这一份卷子在这一页」的框。
  // 现在「逐份定位作答区」已按用户要求整体删除，auto_layout 恒为 false，
  // 那段永不执行，所以直接删掉，只保留「用题目自己的 regions」。
  for (const r of shown) {
    if (r.page === relative) answerBox(r.x * W, r.y * H, r.w * W, r.h * H);
  }
}

function bindCanvas() {
  const c = $('#pageCanvas');
  const pos = (event) => {
    const rect = c.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(c.width, event.clientX - rect.left)),
      y: Math.max(0, Math.min(c.height, event.clientY - rect.top)),
    };
  };
  c.addEventListener('pointerdown', (event) => {
    if (!S.selecting || !curQ() || event.button !== 0) return;
    const p = pos(event);
    c.setPointerCapture(event.pointerId);
    // 记录是否按住了 Ctrl：按住表示「追加一块」，松开表示「替换本页原来的框」
    S.drag = { x1: p.x, y1: p.y, x2: p.x, y2: p.y, live: true };
  });
  c.addEventListener('pointermove', (event) => {
    if (!S.drag) return;
    const p = pos(event);
    S.drag.x2 = p.x;
    S.drag.y2 = p.y;
    drawOverlay();
  });
  c.addEventListener('pointercancel', () => { S.drag = null; drawOverlay(); });
  c.addEventListener('pointerup', (event) => {
    if (!S.drag) return;
    const { x1, y1 } = S.drag;
    const { x: x2, y: y2 } = pos(event);
    S.drag = null;
    const w = Math.abs(x2 - x1) / c.width, h = Math.abs(y2 - y1) / c.height;
    if (w < 0.015 || h < 0.01) { drawOverlay(); return; }
    const q = curQ();
    const region = {
      page: S.page % S.project.pages_per_student,
      label: '手动框选',
      x: Math.min(x1, x2) / c.width, y: Math.min(y1, y2) / c.height, w, h,
    };
    // == 2026-12-09：框选模式内一律「追加」==
    //
    // 用户要求：点按钮进入框选模式后，可以一直框、一直加，
    // 全部框完再点「完成框选」。所以这里不再按 Ctrl 区分追加/替换：
    //   · 框选模式中（S.selecting）→ 追加一块
    //   · 如果想替换，先点「清除」再框，或退出框选后重新进入
    //
    // 兼容说明：旧行为是「同一页只保留一个框」，跨页或分多处作答时框不进去，
    // 现在由「完成框选」显式结束，语义更清楚。
    const existing = (q.regions || []);
    const dup = existing.some(part => part.page === region.page
      && Math.abs(part.x - region.x) < 0.01 && Math.abs(part.y - region.y) < 0.01
      && Math.abs(part.w - region.w) < 0.01 && Math.abs(part.h - region.h) < 0.01);
    if (dup) {
      toast('这块区域已经框过了');
      drawOverlay();
      return;
    }
    // 2026-12-11：逐份定位已删除，auto_layout 恒为 false，
    // 原来 if/else 里的 else 分支（写 page_regions）永不执行，已移除。
    q.regions = [...existing, region].sort((a, b) => a.page - b.page);
    {
      const samePageCount = q.regions.filter(part => part.page === region.page).length;
      const total = q.regions.length;
      toast(total === 1 ? '已框 1 块' : `已框 ${total} 块（本页 ${samePageCount} 块）`);
      if (q.regions[0] && q.regions[0].page === region.page) q.template_page = S.page;
    }
    S.trialRegion = null;
    // == 2026-12-09：框完一块后**保持框选模式**，不要自动退出 ==
    //
    // 原来这里直接 `S.selecting = false`，框完第一块就退出，
    // 用户想再框第二块（一题跨左右页）还得重新点按钮，体验上像「只能框一块」。
    // 现在保持在框选模式，可以一直加；由「完成框选」或「点此取消」来结束。
    // 手动框选了作答区：直接保存。
    // 「逐份定位作答区」已按用户要求删除，不再有需要连带关闭的开关。
    saveProject();
    drawOverlay();
    renderRegion();
  });

  $('#btnRegion').onclick = () => {
    S.selecting = !S.selecting;
    renderRegion();
    if (S.selecting) $('#paperViewport').scrollIntoView({ block: 'nearest' });
  };
  // == 完成框选（2026-12-09）==
  // 框选模式下可以一直框、一直加，点这个按钮结束并保存。
  $('#btnRegionDone').onclick = () => {
    S.selecting = false;
    renderRegion();
    drawOverlay();
    const q = curQ();
    const n = q?.regions?.length || 0;
    saveProject();
    toast(n ? `框选完成，本题共 ${n} 块作答区` : '框选完成');
  };
  $('#btnClearRegion').onclick = () => {
    // 2026-12-11：逐份定位已删除，不再有 page_regions 需要清，
    // 直接按页从 regions 里剔除本页的框。
    curQ().regions = curQ().regions.filter(part => part.page !== S.page % S.project.pages_per_student);
    S.trialRegion = null;
    S.selecting = false;
    drawOverlay();
    renderRegion();
    saveProject();
  };
  $('#btnPrev').onclick = () => { S.selecting = false; S.page--; renderPage(); };
  $('#btnNext').onclick = () => { S.selecting = false; S.page++; renderPage(); };
  $('#btnZoomIn').onclick = () => { S.zoom = Math.min(4, S.zoom * 1.25); fitCanvas(); };
  $('#btnZoomOut').onclick = () => { S.zoom = Math.max(.4, S.zoom / 1.25); fitCanvas(); };
  $('#btnZoomFit').onclick = () => { S.zoom = 1; fitCanvas(); $('#paperViewport').scrollTo(0, 0); };
  const viewport = $('#paperViewport');
  viewport.addEventListener('wheel', (event) => {
    if (event.ctrlKey || event.metaKey) scrollWheel(event, viewport);
  }, {passive: false});
  new ResizeObserver(fitCanvas).observe(viewport);
}

function bindCardLayout() {
  const form = $('#cardLayoutForm'), dialog = $('#cardLayoutDialog');
  const scan = $('#btnCardScan'), apply = $('#btnCardApply'), close = $('#btnCardClose');
  const status = $('#cardLayoutStatus'), review = $('#cardLayoutReview'), rows = $('#cardLayoutRows');
  // 核对横幅：识别完成后告诉用户「框选可能不准」，见 scan 回调里的说明
  const reviewBanner = $('#cardLayoutBanner');
  let project, page, detected = [];
  const pageCountNote = () => project.page_count < project.pages_per_student
    ? ` 当前只导入了 ${project.page_count} 页，设置为每份 ${project.pages_per_student} 页，请核对。` : '';

  // == 2026-12-11 按用户要求删除「逐份定位作答区」开关的绑定 ==
  //
  // 原来这里给 `#localAutoLayout` 绑 onchange：勾选时弹出识别对话框、
  // 取消时写回 auto_layout=false。该复选框已从界面上删除，
  // 继续绑定会让 `$('#localAutoLayout')` 返回 null 并抛 TypeError，
  // 整个 bindCardLayout 初始化失败 —— 连带「自动识别答题区域」按钮也点不动。
  //
  // 识别入口保留在 `#btnDetectCard`（「自动识别答题区域」按钮）上。
  // 识别考生信息：完全独立的开关，默认打开。
  $('#localIdentifyStudent').onchange = (event) => {
    saveProject({identify_student: event.target.checked});
  };
  $('#btnDetectCard').onclick = () => {
    project = S.project;
    page = S.page;
    detected = [];
    review.hidden = apply.hidden = $('#cardLayoutPreview').hidden = true;
    if (reviewBanner) reviewBanner.hidden = true;
    scan.hidden = false;
    rows.replaceChildren();
    status.textContent = `以当前第 ${Math.floor(page / project.pages_per_student) + 1} 份答题卡为样卷。` + pageCountNote();
    dialog.showModal();
  };
  close.onclick = () => dialog.close();
  dialog.addEventListener('cancel', e => { if (close.disabled) e.preventDefault(); });
  scan.onclick = async () => {
    close.disabled = scan.disabled = true;
    status.textContent = '正在查找相同版式并识别作答区…';
    try {
      await flushSave();
      const result = await api(`/api/projects/${project.id}/detect-card?page=${page}`, {method:'POST'});
      detected = result.questions;
      const options = questionTypes(project.subject);
      rows.innerHTML = detected.map((q, i) => {
        const fallback = project.questions.find(old => (!q.printed || old.regions?.length) && old.index === q.index &&
          (!old.regions?.length || old.regions.some(part => q.parts.some(p => p.region.page === part.page))));
        const selected = options.includes(q.question_type) ? q.question_type : (fallback?.question_type || '解答题');
        return `<div class="card-layout-row${q.printed ? '' : ' needs-review'}">
          <div><label class="rpa-check"><input class="card-use" type="checkbox" checked> ${q.parts.length > 1 ? '跨页作答' : `第 ${q.sample_page + 1} 页`}</label>
          ${q.parts.map((part, j) => `<button type="button" class="sm card-preview-button" data-row="${i}" data-part="${j}">${j ? `第 ${part.sample_page + 1} 页续答` : '查看作答区'}</button>`).join(' ')}</div>
          <div class="field"><label for="card-index-${i}">题号</label><input id="card-index-${i}" type="number" min="1" max="999" value="${q.index}" required></div>
          <div class="field"><label for="card-type-${i}">题型</label><select id="card-type-${i}">${Array.from(new Set([...options, selected])).map(type =>
            `<option ${type === selected ? 'selected' : ''}>${esc(type)}</option>`).join('')}</select></div>
          <div class="field"><label for="card-sub-${i}">小题数</label><input id="card-sub-${i}" type="number" min="1" max="100" value="${q.sub_count ?? fallback?.sub_count ?? ''}" required></div>
          <div class="field"><label for="card-full-${i}">满分</label><input id="card-full-${i}" type="number" min="0.01" max="1000" step="any" value="${q.score_conflict ? '' : (q.full_score ?? fallback?.full_score ?? '')}" required>
          ${q.score_conflict ? '<span class="hint">分值不一致，请核对</span>' : ''}</div>
        </div>`;
      }).join('');
      for (const box of rows.querySelectorAll('.card-use')) {
        box.onchange = () => box.closest('.card-layout-row').querySelectorAll('.field :is(input, select)')
          .forEach(field => { field.disabled = !box.checked; });
      }
      const candidate = result.identity;
      const matching = (result.matched_pages ? `已匹配 ${result.matched_pages} 页已有版式。` : '')
        + (result.printed_pages ? '已从卷面定位，请查看作答区并补全缺少的分值。' : '');
      const identity = result.read_identity
        ? `样卷姓名 ${candidate.student || '待核对'}，准考证号 ${candidate.exam_number || '待核对'}${candidate.identity_review ? '（身份待核对）' : ''}。`
        : '阅卷时识别考生信息。';
      const warnings = result.warnings?.length ? ` ${result.warnings.join('；')}。` : '';
      status.textContent = `${matching}找到 ${detected.length} 个作答区。${identity}${warnings}` + pageCountNote();

      // == 2026-12-11 按用户要求：模型识别完成后必须提示手动核对 ==
      //
      // 用户原话：「模型识别完，提示手动核对框选区域」。
      //
      // 作答区全部由视觉模型看图定位，没有第二重证据可以保证位置准确，
      // 所以这里**无条件显示核对横幅**，并把每行的「查看作答区」按钮标黄，
      // 引导老师逐个点开确认。不再区分「模型定位 / 版面定位」两种强弱提示。
      if (reviewBanner) {
        const need = Number(result.needs_review) || detected.length;
        if (detected.length) {
          reviewBanner.hidden = false;
          reviewBanner.className = 'review-banner warn';
          reviewBanner.innerHTML =
            `<strong>请手动核对框选区域</strong><br>${esc(result.review_hint || '')}`
            + `<div class="review-banner-detail">`
            + `共 ${detected.length} 个作答区，位置由模型判断，可能有偏差。`
            + `核对无误后再点「保存作答区和题目信息」。</div>`;
        } else {
          reviewBanner.hidden = true;
        }
      }

      scan.hidden = true;
      review.hidden = apply.hidden = false;
    } catch (e) { status.textContent = e.message + pageCountNote(); }
    finally { close.disabled = scan.disabled = false; }
  };
  rows.onclick = (event) => {
    const button = event.target.closest('.card-preview-button');
    if (!button) return;
    const q = detected[Number(button.dataset.row)].parts[Number(button.dataset.part)];
    const preview = $('#cardLayoutPreview');
    $('#cardLayoutPhoto').src = localPageUrl(project, q.sample_page, 90);
    const {x,y,w,h} = q.region;
    Object.assign($('#cardLayoutBox').style, {left: x * 100 + '%', top: y * 100 + '%',
      width: w * 100 + '%', height: h * 100 + '%'});
    preview.hidden = false;
    preview.scrollIntoView({block:'nearest'});
  };
  // == 2026-12-11 修复 D1（验收者 vf-264 报，vf-265 复核出文案 bug）==
  //
  // 光在 onsubmit 里检查没用：浏览器原生表单校验（required / min / max）
  // 发生在 **submit 事件之前**。字段不合法时，onsubmit 压根不会执行，
  // 用户点按钮看到的就是「毫无反应」——对话框不关、无 toast、无提示。
  //
  // 所以必须监听 invalid 事件：它会在原生校验失败时对**每个**无效字段触发一次。
  //
  // 【vf-265 复核出的 bug】第一版用 `row.querySelector('label[for]')` 取字段名，
  // 而它返回的是**这一行第一个** label（永远是「题号」），与当前无效字段无关。
  // 实测：清空「满分」也提示「题号没填」，清空「小题数」还是「题号没填」。
  //
  // 现在改为**用无效字段自己的 id 反查 label[for=该id]**，
  // 找不到再退回最近的 .field 容器里的 label，最后才用「必填项」。
  // == 2026-12-11 修复（验收者 vf-266/sol 指出）：多个字段同时无效时只报第一个 ==
  //
  // 诊断实测（evidence/diag-status-writes.py，真 Chrome + 劫持 textContent）：
  // 三次 invalid 各写了一次 status（题号→小题数→满分），最后留下「满分」。
  // 而 :invalid 顺序和 invalid 触发顺序**都是正确的**，问题就是「覆写」本身。
  //
  // 试过 form.oninvalid（赋值式）——实测**完全收不到事件**：
  // 因为我在捕获阶段 preventDefault()，而 oninvalid 是冒泡阶段的属性处理器，
  // 被前面的 preventDefault 拦掉了。
  //
  // 所以仍然用 addEventListener(capture)，但加一个**本批次标志**：
  // 只写第一次，后面全部跳过。标志在一次提交结束后（setTimeout 0）复位。
  let reportedThisBatch = false;
  form.addEventListener('invalid', (event) => {
    event.preventDefault();               // 关掉浏览器自带气泡（位置常被对话框遮住）
    if (reportedThisBatch) { return; }    // 本批次已提示过，不再覆写
    reportedThisBatch = true;
    const field = event.target;
    if (!field) { return; }
    const row = field.closest('.card-layout-row');
    const rowNo = row ? Array.from(rows.children).indexOf(row) + 1 : 0;
    // 按字段自己的 id 精确找 label（旧版用 row.querySelector('label[for]')
    // 取的是行内第一个 label，永远返回「题号」）
    let label = '';
    if (field.id) {
      const own = row?.querySelector(`label[for="${field.id}"]`)
        || form.querySelector(`label[for="${field.id}"]`);
      label = own?.textContent?.trim() || '';
    }
    if (!label) {
      label = field.closest('.field')?.querySelector('label')?.textContent?.trim() || '必填项';
    }
    status.textContent = (rowNo ? `第 ${rowNo} 行` : '')
      + `「${label}」没填或格式不对，请补全后再点「保存作答区和题目信息」。`;
    field.focus?.();
    // 一次校验的所有 invalid 在同一个任务里同步派发完，
    // 下一轮事件循环再复位标志，保证下一次点击仍能提示
    setTimeout(() => { reportedThisBatch = false; }, 0);
  }, true);

  form.onsubmit = async (event) => {
    event.preventDefault();
    if (apply.hidden || project !== S.project) return;
    const selected = detected.flatMap((card, i) => rows.children[i].querySelector('.card-use').checked
      ? [{...card, index: $(`#card-index-${i}`).valueAsNumber, question_type: $(`#card-type-${i}`).value,
        sub_count: $(`#card-sub-${i}`).valueAsNumber, full_score: $(`#card-full-${i}`).valueAsNumber}] : []);
    if (!selected.length) { status.textContent = '至少勾选一个作答区。'; return; }
    // == 2026-12-11 说明（验收者 vf-265 复核）==
    //
    // 我原本在这里加了一段「满分缺失就提示」的检查，但 vf-265 实测证明它是**死代码**：
    // 字段带 required 时，浏览器原生校验先跑，触发 invalid 事件并阻止提交，
    // onsubmit 根本不会执行。所以那段检查永远到不了。
    //
    // 真正生效的是上面那个 invalid 事件监听（它已经能正确指出是哪个字段）。
    // 这里不再重复检查，避免留一段「看起来在防护、实际不执行」的代码误导后来者。
    const keys = selected.map(q => `${q.region.page}/${q.index}`);
    if (new Set(keys).size !== keys.length) { status.textContent = '同一页的题号需要各不相同。'; return; }
    close.disabled = apply.disabled = true;
    try {
      const questions = structuredClone(project.questions);
      const pristine = questions.length === 1 && !S.results.length && questions.every(q =>
        !q.regions?.length && !q.prompt && !q.reference && !q.rubric && !q.extra && !q.bubble?.answer_key);
      if (pristine && !selected.some(q => q.index === questions[0].index && q.region.page === 0)) questions.pop();
      for (const card of selected) {
        const existing = questions.find(q => q.index === card.index && (!q.regions?.length ||
          q.regions.some(r => card.parts.some(p => p.region.page === r.page))));
        const pageRegions = {...existing?.page_regions};
        const regions = card.parts.map(part => {
          const manual = pageRegions[part.sample_page];
          const region = manual?.label === '手动框选' ? manual : {...part.region,label:'自动识别'};
          pageRegions[part.sample_page] = region;
          return region;
        });
        const values = {index: card.index, title: existing?.title || card.title || `第${card.index}题`,
          question_type: card.question_type, sub_count: card.sub_count, full_score: card.full_score,
          step: Math.min(existing?.step || 1, card.full_score), regions, template_page: card.sample_page,
          page_regions: pageRegions};
        if (existing) Object.assign(existing, values);
        else questions.push(values);
      }
      await flushSave();
      // == 2026-12-11 修复 D2（验收者 vf-264 报）：不得覆盖用户的「识别考生信息」选择 ==
      //
      // 原来这里写死 `identify_student: true`。后果：用户手动取消勾选「识别考生信息」
      // （PUT 已确认能落盘为 false），只要再走一次「保存作答区和题目信息」，
      // 这个开关就被悄悄改回 true —— 用户不知道，下次批阅又会去读姓名。
      //
      // 现在改为**沿用项目当前值**：用户关了就保持关，开着就保持开。
      // 「默认打开」由新建项目时 `identify_student=True` 保证（见 main.py），
      // 不需要在这里每次强行置 true。
      //
      // 「逐份定位」已整体删除，所以 auto_layout 固定写 false。
      const saved = await api(`/api/projects/${project.id}`, {method:'PUT',
        body:{questions, auto_layout: false,
              identify_student: project.identify_student !== false}});
      Object.assign(project, saved);
      S.qi = saved.questions.findIndex(q => q.index === selected[0].index && q.regions[0]?.page === selected[0].region.page);
      S.page = selected[0].sample_page;
      await loadProjects();
      renderQuestions(); fillEditor(); renderPage();
      dialog.close();
      toast('作答区已保存，可以设置评分规则');
    } catch (e) { status.textContent = e.message; }
    finally { close.disabled = apply.disabled = false; }
  };
}

function scrollWheel(event, viewport) {
  event.preventDefault();
  if (!viewport) return;
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? viewport.clientHeight : 1;
  viewport.scrollBy(event.deltaX * unit, event.deltaY * unit);
}

function bindCardPairing() {
  const dialog = $('#pairCardsDialog');
  const scan = $('#btnScanPairs'), apply = $('#btnApplyPairCards'), close = $('#btnClosePairCards');
  const sizeInput = $('#pairCardsSize');
  const showOtherSlots = $('#pairSlotOverride');
  const status = $('#pairCardsStatus'), remaining = $('#pairCardsRemaining');
  const rows = $('#pairCardsRows'), preview = $('#pairCardsPreview');
  const pageDialog = $('#pairPageDialog'), pageScroll = $('#pairPageScroll'), pageZoom = $('#btnPairPageZoom');
  const panes = () => Array.from(pageScroll.querySelectorAll('.pair-page-pane'));
  const fields = (row) => Array.from(row.querySelectorAll('[data-pair-slot]'));
  const indexAt = (field) => Number(field.value) - 1;
  const scoreKey = (anchor, slot, page) => `${anchor}:${slot}:${page}`;
  let session = null;

  function pageAt(field) {
    return session.pages.get(indexAt(field));
  }

  function pageLabel(page) {
    const position = page.position ? `卷内第 ${page.position} 页` : {front: '疑似正面', back: '疑似背面'}[page.side];
    return [position, page.position_source, page.name, page.exam_number, page.conflict].filter(Boolean).join(' · ');
  }

  function slotLabel(index) {
    return `第 ${index + 1} 页`;
  }

  function selections() {
    return Array.from(rows.children, row => fields(row).map(indexAt));
  }

  function pageOption(page, score) {
    const detail = score ? `${score.similarity}%` : pageLabel(page);
    return new Option([`原第 ${page.page + 1} 页`, detail].filter(Boolean).join(' · '), page.page + 1);
  }

  function groupAt(row) {
    const chosen = fields(row).map(indexAt);
    const fromFirstPage = session.groups.get(chosen[0]);
    if (fromFirstPage?.pages[0] === chosen[0]) return fromFirstPage;
    const anchor = Number(row.dataset.anchor ?? -1);
    return chosen.includes(anchor) ? session.groups.get(anchor) : null;
  }

  function populateChoices(field) {
    const row = field.closest('fieldset');
    const slot = Number(field.dataset.pairSlot);
    const group = groupAt(row);
    const inRow = new Set(fields(row).filter(item => item !== field).map(indexAt));
    const used = new Set([...rows.children].filter(item => item !== row).flatMap(item => fields(item).map(indexAt)));
    const selected = field.value;
    const sameSlot = [], unknownSlot = [], otherSlot = [], occupied = [];
    for (const page of session.pages.values()) {
      if (inRow.has(page.page) && page.page !== indexAt(field)) continue;
      const score = group && session.scores.get(scoreKey(group.anchor, slot, page.page));
      const choice = {option: pageOption(page, score), score: score?.similarity ?? -1};
      if (page.position && page.position !== slot) {
        if (showOtherSlots.checked || page.page === indexAt(field)) otherSlot.push(choice);
      } else if (used.has(page.page)) occupied.push(choice);
      else if (page.position === slot) sameSlot.push(choice);
      else unknownSlot.push(choice);
    }
    const groups = [
      [`已识别为第 ${slot} 页`, sameSlot],
      ['页位未识别', unknownSlot],
      ['已用于其他分组', occupied],
      ['其他页位（手动纠正）', otherSlot],
    ];
    field.replaceChildren(new Option('请选择原页', ''));
    for (const [label, choices] of groups) {
      if (!choices.length) continue;
      const group = document.createElement('optgroup');
      group.label = label;
      group.append(...choices.sort((a, b) => b.score - a.score).map(choice => choice.option));
      field.append(group);
    }
    field.value = selected;
  }

  function updateRow(row) {
    const group = groupAt(row);
    const chosen = fields(row).map(indexAt);
    const preserved = group && group.pages.every((page, index) => page === null || page === chosen[index]);
    const scores = group ? chosen.map((page, index) => session.scores.get(scoreKey(group.anchor, index + 1, page))).filter(Boolean) : [];
    const conflicts = chosen.some((page, index) => {
      const reading = session.pages.get(page);
      return reading?.conflict || (reading?.position && reading.position !== index + 1);
    });
    const proposed = preserved && group.pages.filter(page => page !== null).length > 1;
    const needsReview = Boolean(scores.length || proposed || (preserved && group.review) || conflicts);
    row.toggleAttribute('data-review', needsReview);
    const evidence = row.querySelector('.pair-card-evidence');
    const summary = scores.map(score => `第 ${score.slot} 页字迹相似度 ${score.similarity}% · ${score.reason}`);
    evidence.textContent = [
      proposed && '建议配对 · 待核对', ...(preserved ? group.reasons : []), ...summary,
    ].filter(Boolean).join(' · ');
    evidence.hidden = !evidence.textContent;
    const check = row.querySelector('.pair-card-check');
    check.hidden = !needsReview;
    check.querySelector('input').checked = false;
    for (const field of fields(row)) {
      field.closest('label').querySelector('.hint').textContent = pageLabel(pageAt(field) || {});
    }
  }

  function updateStatus() {
    const {page_count: count} = session.meta;
    const size = session.size;
    const chosen = selections().flat().filter(page => session.pages.has(page));
    const duplicates = chosen.length - new Set(chosen).size;
    const unused = count - new Set(chosen).size;
    const unchecked = rows.querySelectorAll('.pair-card-check:not([hidden]) input:not(:checked)').length;
    setText(remaining, !validSize() ? `每份卷页数应在 2 到 ${count} 之间。`
      : count % size ? `共 ${count} 页，每份 ${size} 页，整除后余 ${count % size} 页。请核对漏扫或多扫。`
      : duplicates ? `有 ${duplicates} 处页码重复，请核对。`
      : unused ? `还有 ${unused} 页未配对。`
      : unchecked ? `还有 ${unchecked} 组配对建议待核对。` : `将保存 ${count / size} 份答题卡，每份 ${size} 页。`);
    apply.disabled = Boolean(!validSize() || count % size || duplicates || unused || unchecked || session.controller || session.saving);
  }

  function validSize() {
    const value = sizeInput.valueAsNumber;
    return Number.isInteger(value) && value >= 2 && value <= session.meta.page_count;
  }

  function renderRows(pages, groups = [], scores = []) {
    session.pages = new Map(pages.map(page => [page.page, page]));
    session.groups = new Map(groups.map(group => [group.anchor, group]));
    session.scores = new Map(scores.map(score => [scoreKey(score.anchor, score.slot, score.page), score]));
    const size = session.size;
    const slots = Math.ceil(session.meta.page_count / size);
    const fullness = group => group.pages.filter(page => page !== null).length;
    const proposed = [...groups].sort((a, b) => fullness(b) - fullness(a))
      .slice(0, slots).sort((a, b) => a.anchor - b.anchor);
    preview.hidden = true;
    rows.replaceChildren(...Array.from({length: slots}, (_, index) => {
      const row = $('#pairCardsRowTemplate').content.firstElementChild.cloneNode(true);
      const idea = proposed[index];
      row.querySelector('legend').textContent = `第 ${index + 1} 份`;
      if (idea) row.dataset.anchor = idea.anchor;
      const container = row.querySelector('.pair-card-fields');
      container.toggleAttribute('data-multi', size > 2);
      for (let index = 0; index < size; index++) {
        const label = $('#pairPageFieldTemplate').content.firstElementChild.cloneNode(true);
        label.querySelector('.pair-slot').textContent = slotLabel(index);
        const field = label.querySelector('select');
        field.dataset.pairSlot = index + 1;
        const page = session.pages.get(idea?.pages[index]);
        field.add(new Option('请选择原页', ''));
        if (page) {
          const score = session.scores.get(scoreKey(idea.anchor, index + 1, page.page));
          field.add(pageOption(page, score));
          field.value = page.page + 1;
        }
        container.insertBefore(label, container.lastElementChild);
      }
      updateRow(row);
      return row;
    }));
    updateStatus();
  }

  function pageImageUrl(page, dpi) {
    const version = encodeURIComponent(session.meta.revision);
    return `/api/projects/${session.project.id}/page/${page.page}.png?dpi=${dpi}&v=${version}`;
  }

  function originalTitle(page, index) {
    const side = slotLabel(index);
    return page ? `${side} · 原第 ${page.page + 1} 页` : `${side} · 未选页码`;
  }

  function showPreview(row) {
    row.append(preview);
    preview.replaceChildren(...fields(row).map((field, index) => {
      const page = pageAt(field);
      const figure = $('#pairPagePreviewTemplate').content.firstElementChild.cloneNode(true);
      const title = originalTitle(page, index);
      figure.querySelector('figcaption').textContent = title;
      const button = figure.querySelector('button');
      const image = button.querySelector('img');
      button.hidden = !page;
      button.setAttribute('aria-label', `放大查看${title}`);
      button.onclick = page ? () => openOriginal(row) : null;
      if (page) {
        image.alt = title;
        image.src = pageImageUrl(page, 110);
      }
      return figure;
    }));
    preview.hidden = false;
  }

  function openOriginal(row) {
    pageZoom.disabled = true;
    pageScroll.classList.remove('actual-size');
    pageZoom.textContent = '实际尺寸';
    pageZoom.setAttribute('aria-pressed', 'false');
    const selected = fields(row);
    pageScroll.style.setProperty('--page-columns', Math.min(selected.length, 4));
    pageScroll.toggleAttribute('data-many', selected.length > 2);
    pageScroll.replaceChildren(...selected.map((field, index) => {
      const figure = $('#pairPagePaneTemplate').content.firstElementChild.cloneNode(true);
      const pane = figure.querySelector('.pair-page-pane'), image = pane.querySelector('img'), note = pane.querySelector('p');
      const page = pageAt(field);
      const title = originalTitle(page, index);
      figure.querySelector('figcaption').textContent = title;
      pane.setAttribute('aria-label', title);
      image.alt = title;
      note.textContent = page ? '正在载入原页…' : '请先选择页码。';
      image.onload = () => {
        image.hidden = pageZoom.disabled = false;
        note.hidden = true;
      };
      image.onerror = () => { note.textContent = '无法读取原页。'; };
      if (page) image.src = pageImageUrl(page, 220);
      return figure;
    }));
    pageDialog.showModal();
    pageScroll.scrollTop = 0;
  }
  dialog.addEventListener('wheel', (event) => {
    if (event.ctrlKey || event.metaKey || event.target.closest('select')) scrollWheel(event, dialog);
  }, {passive: false});
  pageDialog.addEventListener('wheel', (event) => {
    if (event.ctrlKey || event.metaKey) scrollWheel(event, event.target.closest('.pair-page-pane'));
  }, {passive: false});
  pageZoom.onclick = () => {
    const actual = pageScroll.classList.toggle('actual-size');
    pageZoom.textContent = actual ? '适合窗口' : '实际尺寸';
    pageZoom.setAttribute('aria-pressed', String(actual));
    panes().forEach(pane => pane.scrollTo(0, 0));
  };
  $('#btnClosePairPage').onclick = () => pageDialog.close();
  pageDialog.onclose = () => {
    if (!pageDialog.open) pageScroll.replaceChildren();
  };

  rows.onclick = (event) => {
    const button = event.target.closest('.pair-card-view');
    if (button) {
      showPreview(button.closest('fieldset'));
      preview.scrollIntoView({block: 'nearest'});
    }
  };
  rows.addEventListener('focusin', (event) => {
    if (event.target.matches('[data-pair-slot]')) populateChoices(event.target);
  });
  rows.addEventListener('pointerdown', (event) => {
    if (event.target.matches('[data-pair-slot]') && document.activeElement === event.target) {
      populateChoices(event.target);
    }
  });
  rows.onchange = (event) => {
    const field = event.target;
    if (field.matches('[data-pair-slot]')) {
      const row = field.closest('fieldset');
      updateRow(row);
      if (!preview.hidden && preview.parentElement === row) showPreview(row);
    }
    updateStatus();
  };

  $('#btnPairCards').onclick = async () => {
    const current = {project: S.project, meta: null, size: 2, controller: null, saving: false};
    session = current;
    status.textContent = '正在读取答题卡…';
    remaining.textContent = '';
    scan.hidden = false;
    scan.disabled = apply.disabled = sizeInput.disabled = true;
    showOtherSlots.checked = false;
    showOtherSlots.disabled = true;
    preview.hidden = true;
    rows.replaceChildren();
    dialog.showModal();
    try {
      await flushSave();
      const meta = await api(`/api/projects/${current.project.id}/pair-cards`);
      if (session !== current) return;
      current.meta = meta;
      current.size = meta.pages_per_student;
      sizeInput.max = meta.page_count;
      sizeInput.value = current.size;
      sizeInput.disabled = showOtherSlots.disabled = false;
      renderRows(Array.from({length: meta.page_count}, (_, page) => ({page})));
      status.textContent = `共 ${meta.page_count} 页。`;
      scan.disabled = !validSize();
    } catch (error) {
      if (session === current) status.textContent = error.message;
    }
  };

  sizeInput.oninput = () => {
    if (!session?.meta) return;
    scan.disabled = !validSize();
    if (validSize() && session.size !== sizeInput.valueAsNumber) {
      session.size = sizeInput.valueAsNumber;
      scan.hidden = false;
      status.textContent = `共 ${session.meta.page_count} 页。`;
      renderRows(Array.from({length: session.meta.page_count}, (_, page) => ({page})));
    } else updateStatus();
  };

  scan.onclick = async () => {
    const current = session;
    if (!validSize()) return;
    current.controller = new AbortController();
    scan.disabled = apply.disabled = sizeInput.disabled = showOtherSlots.disabled = rows.inert = true;
    status.textContent = '正在读取第一页…';
    try {
      const response = await fetch(`/api/projects/${current.project.id}/pair-cards/suggest`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({revision: current.meta.revision, pages_per_student: current.size}), signal: current.controller.signal,
      });
      if (!response.ok) {
        const error = await response.json().catch(() => null);
        throw new Error(error?.detail || '无法启动配对识别。');
      }
      let pending = '', finished = false;
      for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
        pending += chunk;
        const lines = pending.split('\n');
        pending = lines.pop();
        for (const line of lines) {
          const event = JSON.parse(line);
          if (session !== current) return;
          if (event.phase === 'error') throw new Error(event.message);
          if (event.phase === 'result') {
            renderRows(event.pages, event.groups, event.candidates);
            const errors = [
              event.read_failures && `${event.read_failures} 页读取失败`,
              event.read_unattempted && `${event.read_unattempted} 页还未尝试`,
              event.detail_failures && `${event.detail_failures} 页局部重读失败`,
              event.detail_unattempted && `${event.detail_unattempted} 页还未局部重读`,
              event.compare_failures && `${event.compare_failures} 组字迹比较失败`,
              event.compare_unattempted && `${event.compare_unattempted} 组字迹还未比较`,
              event.pages.some(page => page.conflict) && '有重复扫描或识别冲突的原页，请核对。',
            ].filter(Boolean);
            const complete = event.groups.filter(group => group.pages.every(page => page !== null)).length;
            const message = complete
              ? `已预填 ${complete} 组，请核对后保存。`
              : errors.length ? '本次自动配对未完成，可手动核对原页。'
                : event.groups.length ? '已定位部分页面，请核对并补选。'
                : '没有足够的配对证据，请核对原页并选择。';
            status.textContent = [message, ...errors, ...(event.issues ?? [])].join(' · ');
            scan.hidden = Boolean(complete === rows.children.length && !errors.length);
            finished = true;
          } else {
            const stage = {read:'识别原页', detail:'放大重读笔迹', compare:'对比笔锋'}[event.phase];
            status.textContent = `${stage} ${event.done} / ${event.total}`;
          }
        }
      }
      if (!finished) throw new Error('识别中断，可重试或手动配对。');
    } catch (error) {
      if (session === current && error.name !== 'AbortError') status.textContent = error.message;
    } finally {
      if (session === current) {
        current.controller = null;
        scan.disabled = sizeInput.disabled = showOtherSlots.disabled = rows.inert = false;
        updateStatus();
      }
    }
  };

  apply.onclick = async () => {
    const current = session;
    const id = current.project.id;
    current.saving = true;
    apply.disabled = close.disabled = scan.disabled = sizeInput.disabled = showOtherSlots.disabled = rows.inert = true;
    status.textContent = '正在保存配对顺序…';
    try {
      const result = await api(`/api/projects/${id}/pair-cards`, {method: 'PUT',
        body: {revision: current.meta.revision, pages_per_student: current.size, groups: selections()}});
      S.paperVersion++;
      await selectProject(id, curQ()?.id);
      dialog.close();
      // == 2026-12-10 新增（验收者 vf-255）：必须提示身份冲突 ==
      //
      // 后端在「两份已确认身份的卷被合并成一组」时会丢弃冲突身份，
      // 并在返回里给出 identity_conflicts（组号列表）。
      // 之前前端完全没读这个字段，用户只看到「归类已保存」，
      // 完全不知道有考生的姓名已经被丢掉、需要重新确认。
      const conflicts = Array.isArray(result.identity_conflicts) ? result.identity_conflicts : [];
      if (conflicts.length) {
        const groups = conflicts.map(n => `第 ${Number(n) + 1} 组`).join('、');
        toast(`${groups}原本是不同考生、身份无法自动判断，已清空这些组的姓名与考号，请重新核对后再批阅。`, 9000);
      } else if (result.blocked) {
        toast(`归类已保存，但项目仍处于「需要核对」状态：${result.blocked_reason || ''}请核对后再批阅。`, 9000);
      } else {
        toast(result.reset_regions
          ? `归类已保存。${result.reset_regions} 道题需重新框选作答区。` : `归类已保存，每份 ${current.size} 页。`);
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      current.saving = false;
      close.disabled = scan.disabled = sizeInput.disabled = showOtherSlots.disabled = rows.inert = false;
      if (session === current) updateStatus();
    }
  };

  close.onclick = () => dialog.close();
  dialog.addEventListener('cancel', (event) => { if (session?.saving) event.preventDefault(); });
  dialog.onclose = () => {
    session?.controller?.abort();
    session = null;
    rows.inert = false;
  };
}

/* ---------------- 批阅 ---------------- */

async function startGrade(failedOnly = false) {
  if (!S.project) return toast('先新建项目');
  if (!failedOnly && !validLocalBubble()) return;
  const qs = S.project.questions.filter((q) => q.regions && q.regions.length);
  if (!qs.length) return toast('先框选至少一道题的作答区域');
  if (!S.project.paper_file) return toast('先上传答题卡 PDF');
  const project = S.project;
  const double_pass = $('#localDoublePass').checked;
  $('#btnGrade').disabled = true;
  $('#btnRetryFailed').disabled = true;
  $('#localDoublePass').disabled = true;
  try {
    await flushSave();
    if (project !== S.project) return;
    const job = await api(`/api/projects/${project.id}/grade`, {
      method: 'POST', body: {failed_only: failedOnly, double_pass},
    });
    if (project !== S.project) return;
    S.job = job;
    toast(failedOnly ? '正在逐项补批' : '已开始批阅');
    // == 2026-12-10：拿到启动响应就立刻画出进度条 ==
    //
    // 原来这里只存 job 不渲染，进度条要等 pollJob 的第一次轮询（900ms 后）
    // 才会出现。而后端刚开始批阅时的同步初始化会占住事件循环几秒到十几秒，
    // 那次 GET /job 实测要 8~21 秒才返回 —— 用户看到的就是「点了之后
    // 要等 15 秒进度条才出来」。
    //
    // 启动响应里已经带着 total（后端在返回前就算好了），
    // 所以这里直接渲染一次 0/total，进度条立即出现，不必等任何网络请求。
    renderJob(job);
    setBusy(job.running);
    pollJob();
  } catch (e) { toast('启动失败：' + e.message); setBusy(Boolean(S.job?.running)); }
}

async function trialGrade() {
  const q = curQ();
  const project = S.project;
  if (!q?.regions?.length || !project?.paper_file || !validLocalBubble()) return;
  const dialog = $('#trialDialog');
  const box = $('#trialResult');
  const page = S.page;
  const double_pass = $('#localDoublePass').checked;
  const request = ++trialGrade.request;
  box.textContent = '正在试运行，请稍候…';
  dialog.showModal();
  try {
    await flushSave();
    const r = await api(`/api/projects/${project.id}/trial`, {
      method: 'POST', body: { question_id: q.id, page, double_pass },
    });
    if (request !== trialGrade.request || !dialog.open) return;
    // == 2026-12-11 修正：删掉对 auto_layout 的依赖，否则姓名永远不显示 ==
    //
    // 原来这里写 `project.auto_layout && r.region`：逐份定位模式下才把试批的
    // 区域画到图上。现在逐份定位已删除，auto_layout 恒为 false，
    // 这个判断永远不成立 —— 试批框不会显示，也就看不出模型框到哪了。
    //
    // 改成只要后端返回了区域就画出来（试批本来就是为了看这一块）。
    if (r.region) {
      S.trialRegion = {student:Math.floor(r.page / project.pages_per_student), question:q.id, regions:r.regions || [r.region]};
      drawOverlay();
    }
    const identity = r.identity;
    // 姓名同理：原来绑在 auto_layout 上，现在只看「是否开启识别考生信息」。
    // 「识别考生信息」与作答区定位本来就是两个独立开关（见 schemas.py 的说明）。
    const showIdentity = project.identify_student !== false && identity;
    box.innerHTML = `<div class="trial-score">${r.score} / ${r.full_score} 分</div>
      <p class="hint">第 ${r.page + 1} 页 · ${r.mock ? '离线模拟，仅供流程演练' : (r.double_pass ? '双评结果' : '单评结果')} · 未计入统计</p>
      ${showIdentity ? `<p>姓名 ${esc(identity.student || '待核对')}　准考证号 ${esc(identity.exam_number || '待核对')}${identity.identity_review ? ' · 身份待核对' : ''}</p>` : ''}
      <div class="trial-text"><img alt="本次试运行的答案区"><b>答案识别</b><br>${esc(r.transcript || '未识别到内容')}</div>
      <div class="trial-text"><b>给分说明</b><br>${esc(r.comment || '—')}</div>
      ${(r.dimensions || []).map((d) => `<div class="trial-text">${esc(d.name)} · ${d.score}${d.max == null ? ' 分' : ` / ${d.max}`}<br>${esc(d.reason)}</div>`).join('')}`;
    box.querySelector('img').src = 'data:image/png;base64,' + r.image;
  } catch (e) {
    if (request === trialGrade.request) box.textContent = e.message;
  }
}
trialGrade.request = 0;

function setBusy(on) {
  $('#btnRetryFailed').disabled = on;
  $('#localDoublePass').disabled = on;
  $('#btnDeleteProject').disabled = on || !S.project;
  updateQuestionDeleteButton();
  // == 停止按钮常驻显示，批阅中才可点 ==
  //
  // 原来批阅结束就把按钮藏掉（hidden = !on），导致两个问题：
  //   1) 用户在批阅刚开始时点「开始」后，按钮消失得比状态更新快，看不到停止入口；
  //   2) 批阅中途刷新页面（或状态没同步上）时，明明在跑却没有停止按钮。
  // 现在永远显示，只是非批阅状态下置灰。
  $('#btnGrade').hidden = on;
  $('#btnCancel').hidden = false;
  $('#btnCancel').disabled = !on;
  $('#jobPill').hidden = !on;
  if (on) $('#jobPill').className = 'pill warn';
  renderRegion();
}

function renderJob(job) {
  const pct = job.total ? Math.round((job.done / job.total) * 100) : 0;
  $('#progressBar').style.width = pct + '%';
  $('#progressText').textContent = `${job.done} / ${job.total}`;
  $('#statusText').textContent = job.message || (job.running ? `正在批阅 ${job.current}` : '就绪');
  $('#jobPill').querySelector('span').textContent = job.running ? `批阅中 ${pct}%` : '';
}

function pollJob() {
  clearInterval(S.pollTimer);
  const project = S.project;
  const timer = setInterval(async () => {
    try {
      const job = await api(`/api/projects/${project.id}/job`);
      if (project !== S.project || timer !== S.pollTimer) return;
      S.job = job;
      renderJob(job);
      if (!job.running) {
        clearInterval(timer);
        S.pollTimer = null;
        setBusy(false);
        await loadResults();
        if (project === S.project) toast(job.message || '批阅完成');
      }
    } catch (e) { /* 下次轮询重试 */ }
  }, 900);
  S.pollTimer = timer;
}

async function loadResults() {
  if (!S.project) return;
  const project = S.project;
  const results = await api(`/api/projects/${project.id}/results`);
  if (project !== S.project) return;
  S.results = results;
  drawOverlay();
  await loadSummary();
}

async function loadSummary() {
  if (!S.project) return;
  const project = S.project;
  try {
    const summary = await api(`/api/projects/${project.id}/summary`);
    if (project !== S.project) return;
    S.summary = summary;
    renderReport();
  } catch (e) { toast('读取统计失败：' + e.message); }
}

function renderLocalScoreTable(selected) {
  $('#btnRetryFailed').hidden = !S.results.some(r => r.error);
  const s = S.summary || {class: {graded: 0, review: 0}, students: []};
  const qs = S.project?.questions || [];
  const stats = selected ? s.questions?.find(q => q.id === selected.id) : s.class;
  $('#stCount').textContent = selected ? (stats?.count ?? 0) : s.class.graded;
  $('#stAvg').textContent = stats?.avg ?? '—';
  $('#stMax').textContent = stats?.max ?? '—';
  $('#stReview').textContent = stats?.review ?? 0;
  const table = $('#resultTable');
  const tb = table.tBodies[0];
  const title = $('#localReportTitle');
  const note = $('#localScoreNote');
  const parts = selected ? Array.from({length: selected.sub_count}, (_, i) => i + 1) : [];
  title.textContent = selected ? `${selected.title || '第' + selected.index + '题'} · 小题成绩` : '班级成绩';
  table.classList.toggle('subquestion-scores', Boolean(selected));
  const individualHeaders = parts.map(n => `<th scope="col" class="num subquestion-cell">第 ${n} 小题</th>`).join('');
  table.tHead.rows[0].innerHTML = '<th scope="col">姓名</th><th scope="col">准考证号</th>' +
    (selected ? `<th scope="col" class="num">本题得分</th>${individualHeaders}`
      : '<th scope="col" class="num">总分</th><th scope="col">各题得分</th><th scope="col" class="num">排名</th><th scope="col">状态</th>');
  note.hidden = !selected || !s.students.some(st => parts.some(n => st.by_subquestion?.[selected.id]?.[n] == null));
  if (!s.students.length) {
    tb.innerHTML = `<tr><td colspan="${selected ? 3 + parts.length : 6}" class="table-empty">还没有批阅结果</td></tr>`;
    return;
  }
  const score = value => value == null ? '—' : fmt(value);
  tb.innerHTML = s.students.map(st => {
    const status = [st.errors && '批阅异常', st.review && '评分待复核', st.identity_review && '身份待核对'].filter(Boolean).join(' · ');
    const subscoreNote = selected ? st.subquestion_notes?.[selected.id] : '';
    // == 2026-12-10 新增（验收者 vf-251）：前端标出哪些小题分是系统补全的 ==
    //
    // 后端 report.compute 已经在 subquestion_filled 里给出编号列表，
    // 但前端一直没读它 —— 用户界面上分不清「模型给的分」和「系统猜的分」。
    // 这里给补全的小题分加一个星号 + tooltip 说明。
    const filledParts = selected ? (st.subquestion_filled?.[selected.id] || []) : [];
    const columns = selected
      ? `<td class="num local-score">${score(st.by_q[selected.id])}</td>${parts.map(n => {
        const isFilled = filledParts.includes(n);
        const tip = [subscoreNote, isFilled ? '此小题分为系统按总分补全（非模型判断）' : '']
          .filter(Boolean).join('；');
        return `<td class="num subquestion-cell${isFilled ? ' repaired' : ''}"${tip ? ` title="${esc(tip)}"` : ''}>${score(st.by_subquestion?.[selected.id]?.[n])}${isFilled ? '<span class="repaired-mark" aria-label="系统补全">*</span>' : ''}</td>`;
      }).join('')}`
      : `<td class="num local-score">${score(st.total)}</td>
        <td>${qs.map(q => `<span class="question-score">${q.index}题 <b>${score(st.by_q[q.id])}</b></span>`).join('　')}</td>
        <td class="num">${st.rank ?? '—'}</td><td>${status || '正常'}</td>`;
    return `
      <tr class="${st.review || st.errors || st.identity_review ? 'review' : ''}">
        <td>${esc(st.name)}</td>
        <td>${esc(st.exam_number || '—')}</td>
        ${columns}
      </tr>`;
  }).join('');
}

function renderReport() {
  const selected = S.project?.questions.find(q => q.id === S.localReportQuestion);
  renderLocalScoreTable(selected);
  $('#localResultTitle').textContent = selected ? `逐份结果 · 第 ${selected.index} 题` : '逐份结果';
  const cards = $('#resultCards');
  const scope = `${S.project?.id || ''}/${selected?.id || ''}`;
  if (cards.dataset.scope !== scope) {
    cards.dataset.scope = scope;
    cards.scrollTop = 0;
  }
  const byStudent = new Map();
  for (const result of S.results) {
    if (selected && result.question_id !== selected.id) continue;
    if (!byStudent.has(result.student_index)) byStudent.set(result.student_index, []);
    byStudent.get(result.student_index).push(result);
  }
  const entries = [...byStudent].sort(([a], [b]) => a - b);
  const identities = new Map((S.summary?.students || []).map(st => [st.index, st]));
  if (!entries.length) {
    cards.innerHTML = `<div class="hint">${selected ? '这道题暂无逐份批阅结果。' : '批阅完成后在此查看每份卷子的给分建议。'}</div>`;
    return;
  }
  cards.innerHTML = entries.map(([studentIndex, items]) => {
    const st = identities.get(studentIndex);
    const name = st?.name || items[0].student || `学生${studentIndex + 1}`;
    const total = items.some(r => r.error) ? '待补批' : fmt(items.reduce((sum, r) => sum + r.score, 0)) + ' 分';
    const parts = selected && !items[0].error ? st?.by_subquestion?.[selected.id] : null;
    const subscoreNote = selected && !items[0].error ? st?.subquestion_notes?.[selected.id] : '';
    const subquestions = parts && selected.sub_count > 1
      ? `<div class="hint">小题得分</div><ol class="local-result-parts" aria-label="小题得分">${Object.entries(parts).map(([n, score]) =>
        `<li aria-label="第 ${n} 小题得 ${fmt(score)} 分"><span>${n}</span><b>${fmt(score)}</b></li>`).join('')}</ol>`
      : '';
    return `<div class="result-card">
      <div class="hd"><b>${esc(name)}</b><span class="sc">${total}</span></div>
      ${st?.exam_number || st?.identity_review ? `<div class="hint">准考证号 ${esc(st.exam_number || '—')}${st.identity_review ? ' · 身份待核对' : ''}</div>` : ''}
      <button type="button" class="sm" data-identity="${studentIndex}">${st?.identity_review ? '核对考生信息' : '修改考生信息'}</button>
      ${subquestions}
      ${subscoreNote ? `<div class="hint">小题分待核对 · ${esc(subscoreNote)}</div>
        <button type="button" class="sm" data-subscores="${esc(items[0].id)}">补录小题分</button>` : ''}
      ${items.map(r => {
        const transcript = r.transcript || '';
        const remarks = r.deductions?.length ? r.deductions.join('；') : (selected ? r.comment : '');
        return `
        <div class="local-result-question">
          ${selected ? '' : `<div class="local-result-score">
            <span>第 ${r.question_index} 题</span><b>${r.error ? '未评分' : fmt(r.score)}</b>
          </div>`}
          ${r.error ? `<div class="tx" style="color:var(--red)">${esc(r.error)}</div>` : ''}
          ${transcript ? `<div class="tx">${esc(selected ? transcript : transcript.slice(0, 160))}</div>` : ''}
          ${remarks ? `<div class="cm">${esc(remarks)}</div>` : ''}
          ${r.manual ? '<div class="cm">已人工修改</div>' : (r.needs_review ? `<div class="cm" style="color:var(--amber)">${
            (r.raw?.double_pass_disagreement ?? (Number.isFinite(r.raw?.gap) && r.raw.gap > 0))
              ? '双评结果不一致，建议复核' : '评分待复核'}</div>` : '')}
        </div>`;
      }).join('')}
    </div>`;
  }).join('');
}

function bindSubscoreEditor() {
  const dialog = $('#subscoreDialog'), form = $('#subscoreForm');
  const fields = $('#subscoreFields'), status = $('#subscoreStatus'), save = $('#btnSaveSubscores');
  const close = $('#btnCloseSubscores');
  let selected;
  $('#resultCards').addEventListener('click', event => {
    // == 2026-12-10 新增（验收者 vf-2511 连续三轮指出）：人工确认身份入口 ==
    //
    // 之前桌面只能「查看」姓名与考号，没有提交入口 —— 后端确认接口虽然可用，
    // 但界面上做不了，等于人工确认这个功能对用户不存在。
    //
    // 这里加一个简单流程：点按钮 -> 弹输入框填姓名/考号 -> 提交时带上
    // 项目当前的 paper_generation / group_version 作为凭证。
    //   428 = 没带凭证（不该发生，我们自己带）
    //   409 = 凭证过期（换卷或重新归类了）-> 提示刷新重来，不自动重发
    const idBtn = event.target.closest('[data-identity]');
    if (idBtn && S.project) {
      const studentIndex = Number(idBtn.dataset.identity);
      const st = (S.summary?.students || []).find(s => s.index === studentIndex);
      const currentName = st?.name || '';
      const currentNumber = st?.exam_number || '';
      const name = window.prompt('请输入考生姓名（不能留空）', currentName);
      if (name === null) return;
      const trimmed = String(name).trim();
      if (!trimmed) { toast('姓名不能为空。'); return; }
      const number = window.prompt('请输入准考证号（可留空）', currentNumber);
      if (number === null) return;
      const project = S.project;
      fetch(`/api/projects/${project.id}/identity/${studentIndex}`, {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          student: trimmed,
          exam_number: String(number).trim(),
          paper_generation: project.paper_generation ?? 0,
          group_version: project.group_version ?? 0,
        }),
      }).then(async response => {
        if (response.ok) {
          const saved = await response.json().catch(() => ({}));
          toast(saved.updated > 0
            ? `已保存：${trimmed}${saved.exam_number ? ' / ' + saved.exam_number : ''}`
            : `已记录：${trimmed}（批阅后会自动套用）`);
          await selectProject(project.id, curQ()?.id);
          return;
        }
        const error = await response.json().catch(() => null);
        const detail = error?.detail || `HTTP ${response.status}`;
        if (response.status === 409) {
          toast(`卷子分组或答题卡刚变过，请刷新后重新确认。${detail}`, 8000);
          await selectProject(project.id, curQ()?.id);
        } else {
          toast(`保存失败：${detail}`, 6000);
        }
      }).catch(() => toast('保存失败，请重试。'));
      return;
    }
    const button = event.target.closest('[data-subscores]');
    if (!button || !S.project) return;
    const item = S.results.find(result => result.id === button.dataset.subscores);
    const question = item && S.project.questions.find(q => q.id === item.question_id);
    if (!question) return;
    selected = {project: S.project, item};
    $('#subscoreTotal').textContent = `已保存总分 ${fmt(item.score)} 分`;
    fields.replaceChildren(...Array.from({length:question.sub_count}, (_, index) => {
      const label = document.createElement('label');
      label.className = 'field';
      label.textContent = `第 ${index + 1} 小题`;
      const input = document.createElement('input');
      input.type = 'number';
      input.min = 0;
      input.max = item.score;
      input.step = 'any';
      input.required = true;
      const saved = item.dimensions.filter(part => Number(part.number) === index + 1);
      if (saved.length && saved.every(part => typeof part.score === 'number')) {
        input.value = Number(saved.reduce((sum, part) => sum + part.score, 0).toFixed(4));
      }
      label.append(input);
      return label;
    }));
    status.textContent = '';
    dialog.showModal();
  });
  close.onclick = () => dialog.close();
  dialog.addEventListener('cancel', event => { if (save.disabled) event.preventDefault(); });
  form.onsubmit = async event => {
    event.preventDefault();
    const {project, item} = selected;
    if (S.project !== project) return dialog.close();
    save.disabled = close.disabled = true;
    try {
      await api(`/api/projects/${project.id}/results/${item.id}`, {method:'PUT', body:{
        recorded_total:item.score, sub_scores:[...fields.querySelectorAll('input')].map(input => input.valueAsNumber),
      }});
      dialog.close();
      if (S.project === project) await loadResults();
      toast('已保存小题分');
    } catch (error) {
      status.textContent = error.message;
    } finally {
      save.disabled = close.disabled = false;
    }
  };
}

async function loadOnlineReport(refreshList = false) {
  const report = S.onlineReport;
  const current = ++report.request;
  const select = $('#onlineReportBatch');
  try {
    if (refreshList) {
      const runs = await api('/api/rpa/reports');
      if (current !== report.request) return;
      const id = runs.find(run => run.id === report.id)?.id ?? runs[0]?.id ?? null;
      if (id !== report.id) report.page = 1;
      report.id = id;
      const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' });
      select.replaceChildren(...runs.map(run => new Option(
        `${date.format(run.started * 1000)} · ${run.grade}${run.subject} · ${run.question_type}`, run.id,
      )));
      select.disabled = id === null;
      if (id === null) {
        select.add(new Option('暂无批次', ''));
        $('#onlineReportStatus').textContent = '进行一轮批量网阅后，就可以在这里查看逐份得分。';
        $('#onlineReportData').hidden = true;
        return;
      }
      select.value = id;
    }
    if (report.id === null) return;
    const detail = await api(`/api/rpa/reports/${report.id}?page=${report.page}`);
    if (current !== report.request) return;
    report.page = detail.page;
    renderOnlineReport(detail);
  } catch (e) {
    if (current === report.request) $('#onlineReportStatus').textContent = `读取网阅统计失败。${e.message}`;
  }
}

function renderOnlineSubquestions(subquestions, subCount, confirmed) {
  const hasScores = subquestions.length > 0;
  $('#onlineSubquestions').hidden = subCount <= 1 && !hasScores;
  $('#onlineSubquestionTable').hidden = !hasScores;
  setText($('#onlineSubquestionCoverage'), hasScores
    ? `${subquestions[0].samples} / ${confirmed} 份已确认答卷有小题分`
    : `本批次设有 ${subCount} 小题，暂无已确认的小题得分。`);
  $('#onlineSubquestionRows').innerHTML = subquestions.map(part => {
    const rate = part.full === null ? '—' : confidenceLabel.format(part.average / part.full);
    return `<tr>
      <td>第 ${part.position} 小题</td><td class="num">${part.full === null ? '—' : fmt(part.full)}</td>
      <td class="num">${fmt(part.average)}</td><td class="num">${rate}</td><td class="num">${part.zero}</td>
    </tr>`;
  }).join('');
}

function renderOnlineScoreDetails(row, open) {
  if (!row.parts?.length) return '';
  const scores = row.parts.map(part => `<div>
    <dt>第 ${part.position} 小题</dt>
    <dd>${fmt(part.score)}${part.full === null ? '' : ` / ${fmt(part.full)}`}</dd>
  </div>`).join('');
  return `<details class="report-score-detail" data-number="${row.number}"${open ? ' open' : ''}>
    <summary>小题分</summary><dl>${scores}</dl>
  </details>`;
}

function renderOnlineReport({run, stats, scores, subquestions = [], last_recognized = 0, page, pages}) {
  const state = {
    running: '阅卷中', review: '已暂停', completed: '已完成',
    stopped: '已停止', interrupted: '已中断',
  }[run.state] || '状态未知';
  const progress = run.batch_limit === null ? '不限份数' : `计划 ${run.batch_limit} 份`;
  const pending = stats.unconfirmed ? ` · ${stats.unconfirmed} 份提交待核对` : '';
  setText($('#onlineReportStatus'), `${state} · 满分 ${fmt(run.full)} 分 · ${progress}${pending}`);
  S.onlineReport.recognition = last_recognized > 0 ? {id: run.id, last: last_recognized} : null;
  $('#btnOnlineRecognition').hidden = !S.onlineReport.recognition;
  for (const [id, value] of [
    ['onlineReportCount', stats.confirmed], ['onlineReportAvg', stats.average],
    ['onlineReportMax', stats.highest], ['onlineReportMin', stats.lowest],
  ]) {
    setText($('#' + id), value === null ? '—' : fmt(value));
  }
  renderOnlineSubquestions(subquestions, run.sub_count ?? 0, stats.confirmed);
  const tbody = $('#onlineReportTable tbody');
  const runId = String(run.id);
  const expanded = tbody.dataset.run === runId
    ? new Set(Array.from(tbody.querySelectorAll('details[open]'), element => Number(element.dataset.number)))
    : new Set();
  tbody.dataset.run = runId;
  tbody.innerHTML = scores.length ? scores.map(row => {
    const label = row.number === 0 ? '试运行卷' : `第 ${row.number} 份`;
    const status = row.confirmed ? '已确认' : '待核对';
    const flags = [row.blank && '空白卷', row.reviewed && '人工复核'].filter(Boolean);
    return `<tr class="${row.confirmed ? '' : 'review'}">
      <td>${label}</td><td class="num">${fmt(row.score)}${renderOnlineScoreDetails(row, expanded.has(row.number))}</td>
      <td class="num">${confidenceLabel.format(row.confidence)}</td>
      <td>${[status, ...flags].join(' · ')}</td></tr>`;
  }).join('') : '<tr><td colspan="4" class="table-empty">本轮暂无提交记录。</td></tr>';
  $('#onlineReportPages').hidden = pages <= 1;
  setText($('#onlineReportPage'), `第 ${page} / ${pages} 页`);
  $('#btnOnlineReportPrev').disabled = page <= 1;
  $('#btnOnlineReportNext').disabled = page >= pages;
  $('#onlineReportData').hidden = false;
}

function showReportSource(source) {
  S.reportSource = source;
  for (const button of $$('[data-report-source]')) {
    const selected = button.dataset.reportSource === source;
    button.classList.toggle('active', selected);
    button.setAttribute('aria-pressed', selected);
  }
  const online = source === 'online';
  $('#onlineReport').hidden = !online;
  $('#localReport').hidden = online;
  $('#projectSidebar').hidden = online;
  if (!online) {
    renderQuestions();
    renderReport();
  }
  syncDesktopLayout('report', !matchMedia('(prefers-reduced-motion: reduce)').matches);
  if (online) loadOnlineReport(true);
  else loadSummary();
}

function bindReports() {
  for (const button of $$('[data-report-source]')) {
    button.onclick = () => showReportSource(button.dataset.reportSource);
  }
  $('#btnRefreshOnlineReport').onclick = () => loadOnlineReport(true);
  const dialog = $('#onlineRecognitionDialog');
  const panel = $('#rpaResult').cloneNode(true);
  panel.querySelector('#btnRpaResultClose').remove();
  panel.removeAttribute('id');
  for (const element of panel.querySelectorAll('[id]')) element.removeAttribute('id');
  panel.hidden = false;
  dialog.append(panel);
  const history = bindRecognitionHistory(panel, (result, note) => paintRpaResult(panel, result, note, true));
  dialog.querySelector('.dialog-close').onclick = () => dialog.close();
  dialog.onclose = () => history.reset();
  $('#btnOnlineRecognition').onclick = () => {
    const saved = S.onlineReport.recognition;
    if (!saved || saved.id !== S.onlineReport.id) return;
    for (const element of panel.querySelectorAll('[data-result]')) element.replaceChildren();
    history.update(saved.id, saved.last);
    dialog.showModal();
    history.select(saved.last);
  };
  $('#onlineReportBatch').onchange = (event) => {
    S.onlineReport.id = Number(event.target.value);
    S.onlineReport.page = 1;
    loadOnlineReport();
  };
  $('#btnOnlineReportPrev').onclick = () => {
    S.onlineReport.page = Math.max(1, S.onlineReport.page - 1);
    loadOnlineReport();
  };
  $('#btnOnlineReportNext').onclick = () => {
    S.onlineReport.page += 1;
    loadOnlineReport();
  };
}

/* ---------------- 网阅模式 ---------------- */

const ONLINE_FIELDS = {
  onlineGrade: 'grade', onlineSubject: 'subject', onlineType: 'question_type',
  onlineSub: 'sub_count', onlineFull: 'full_score', onlineStep: 'step',
  onlinePrompt: 'prompt', onlineReference: 'reference', onlineRubric: 'rubric',
};

let onlineRubricMotion = null;

function setOnlineRubricExpanded(expanded, animate = false) {
  const rubric = $('#onlineRubric');
  const button = $('#btnRpaRubricToggle');
  const start = rubric.offsetHeight;
  onlineRubricMotion?.animation.cancel();
  onlineRubricMotion = null;
  rubric.toggleAttribute('data-expanded', expanded);
  button.setAttribute('aria-expanded', String(expanded));
  setText(button, expanded ? '收起规则' : '展开规则');
  rubric.scrollTop = 0;
  const end = rubric.offsetHeight;
  if (animate && start && end && start !== end && !reduceMotion()) {
    const finalHeight = rubric.getBoundingClientRect().height;
    const keyframe = (size) => ({height:`${size}px`, minHeight:0, maxHeight:'none'});
    const animation = rubric.animate([keyframe(start),keyframe(end)],
      {duration:200, easing:'cubic-bezier(.33,1,.68,1)', fill:'both'});
    onlineRubricMotion = {animation, finalHeight};
    animation.finished.then(() => {
      if (onlineRubricMotion?.animation !== animation) return;
      animation.cancel();
      onlineRubricMotion = null;
      updateOnlineRubricToggle();
      syncRpaResultSpace();
    }, () => {});
  } else {
    updateOnlineRubricToggle();
  }
  if (animate) syncRpaResultSpace(true);
}

function syncRpaDensity() {
  const mode = rpaWindowMode();
  // Keep the setup density when measuring the form from the smaller batch window.
  let height = innerHeight;
  if (desktopMode && (onlineRubricMotion || mode === 'marked' || (mode === 'result' && S.rpa.capture))) height = setupHeight;
  else if (mode === 'result' && rpaResultSpace?.mode === 'result') height = Math.min(height, setupHeight);
  const root = document.documentElement;
  const short = height <= 560 || innerWidth <= 350;
  root.toggleAttribute('data-rpa-short', short);
  root.toggleAttribute('data-rpa-dense', height <= 470 || innerWidth <= 350);
  return short;
}

function updateOnlineRubricToggle() {
  if (onlineRubricMotion) return;
  const rubric = $('#onlineRubric');
  const button = $('#btnRpaRubricToggle');
  // The setup fit observer watches hidden attributes, so only change the attribute when needed.
  if (document.documentElement.hasAttribute('data-rpa-short') && $('#onlineType').value === BUBBLE_TYPE && !$('#onlineTextRules').hidden) {
    button.removeAttribute('hidden');
    return;
  }
  if (!rubric.clientWidth) {
    button.toggleAttribute('hidden', true);
    return;
  }
  const canExpand = rubric.scrollHeight > rubric.clientHeight;
  button.toggleAttribute('hidden', !canExpand && !rubric.hasAttribute('data-expanded'));
}

let onlineOriginal = { prompt_pages: [], drawing_required: false };
let onlineMenu;
let onlineSave = Promise.resolve();
function saveOnlineEdits(question) {
  const current = onlineMenu.current;
  onlineSave = onlineSave.catch(() => {}).then(() => api('/api/rpa/question?current=' + current,
    {method:'PUT', body:question}));
  return onlineSave;
}

function fillOnlineQuestion(question) {
  onlineOriginal = { prompt_pages: question.prompt_pages || [],
                     drawing_required: Boolean(question.drawing_required) };
  for (const [id, key] of Object.entries(ONLINE_FIELDS)) {
    const field = $('#' + id);
    if (id === 'onlineType') fillTypeChoices(field, question.subject, question.question_type);
    else if (field.dataset.choice) setChoice(field, question[key]);
    else field.value = key === 'full_score' ? formatScore(question[key]) : question[key];
  }
  if (question.extra?.trim()) $('#onlineRubric').value = [question.rubric, question.extra].filter(Boolean).join('\n');
  fillBubble('online', question.bubble);
  showBubble('online');
  setOnlineRubricExpanded(false);
  updateOnlineRubricToggle();
}

function readOnlineQuestion() {
  if (!$('#rpaQuestionForm').reportValidity()) return null;
  const question = {};
  for (const [id, key] of Object.entries(ONLINE_FIELDS)) {
    const field = $('#' + id);
    question[key] = field.type === 'number' ? field.valueAsNumber : field.value.trim();
  }
  if (!question.subject || !question.question_type) {
    toast('请填写科目和题型');
    return null;
  }
  if (question.step > question.full_score) {
    toast('分度值不能超过满分');
    return null;
  }
  question.extra = '';
  question.bubble = readBubble('online');
  if (question.prompt && ![BUBBLE_TYPE, '选择题'].includes(question.question_type)) {
    question.prompt_pages = onlineOriginal.prompt_pages;
    question.drawing_required = onlineOriginal.drawing_required;
  }
  return question;
}

async function loadOnlineConfig() {
  const data = await api('/api/rpa/config');
  onlineMenu = data;
  fillOnlineQuestion(data.question);
  S.rpa.options = data.batch;
  renderRpaControls();
}

function setOnlineBusy(busy) {
  S.rpa.busy = busy;
  renderRpaControls();
}

function bindOnlineEditor() {
  const form = $('#rpaQuestionForm');
  const rubric = $('#onlineRubric');
  form.oninput = (event) => {
    if (event.target.id !== 'rpaSpeed') invalidateRpaTrial();
  };
  rubric.addEventListener('input', updateOnlineRubricToggle);
  new ResizeObserver(updateOnlineRubricToggle).observe(rubric);
  $('#btnRpaRubricToggle').onclick = () => setOnlineRubricExpanded(!rubric.hasAttribute('data-expanded'), true);
  $('#onlineType').addEventListener('change', invalidateRpaTrial);
  $('#onlineSubject').addEventListener('change', () => {
    const type = $('#onlineType');
    const subject = $('#onlineSubject').value;
    const selected = type.value;
    const oldPreset = questionTypes(type.dataset.subject).includes(selected);
    const keep = !oldPreset || questionTypes(subject).includes(selected);
    fillTypeChoices(type, subject, keep ? selected : '');
    invalidateRpaTrial();
  });
  form.onsubmit = event => event.preventDefault();
  form.addEventListener('change', event => {
    if (event.target.id === 'rpaSpeed' || !onlineMenu || !form.checkValidity()) return;
    const question = readOnlineQuestion();
    if (question) saveOnlineEdits(question).catch(e => toast(e.message));
  });
  const menu = $('#questionMenu'), toggle = $('#btnRpaSave');
  function closeMenu() {
    menu.hidden = true;
    toggle.setAttribute('aria-expanded','false');
  }
  async function changeQuestion(action,target = '') {
    // == 2026-12-11 修正（验收者 vf-278 用真实无头浏览器实测指出）==
    //
    // 原来这里是 `if (S.rpa.busy || S.rpa.job?.running || !onlineMenu) return;`
    // —— 只要在批阅就 early-return，**连请求都不发**。
    //
    // 后果：换题暂停的提示让老师「切换并核对本题的题干」，但下拉菜单点了没反应、
    // 也不会有任何提示。我上一版只放开了后端 /questions/change 的 409，
    // 前端这层根本没走过 —— 老师照提示操作仍然是死路。
    //
    // 修法：暂停状态（pause_state === 'paused'）时允许换题。
    // 其它 running 场景（真正在批、正在取数）仍然拦住。
    const paused = S.rpa.job?.pause_state === 'paused';
    if (S.rpa.busy || (S.rpa.job?.running && !paused) || !onlineMenu) return;
    if (action === 'delete' && !confirm('删除题目 ' + target + '？')) return;
    const deletingCurrent = action === 'delete' && target === onlineMenu.current;
    const question = deletingCurrent ? null : readOnlineQuestion();
    if (!question && !deletingCurrent) return;
    closeMenu();
    setOnlineBusy(true);
    try {
      await onlineSave.catch(() => {});
      const previous = onlineMenu.current;
      onlineMenu = await api('/api/rpa/questions/change', {method:'POST', body:{action,target,current:previous,question}});
      if (onlineMenu.current !== previous) {
        onlineQuestionVersion++;
        fillOnlineQuestion(onlineMenu.question);
        clearRpaCapture();
      }
    } catch (e) { toast(e.message); }
    finally { setOnlineBusy(false); }
  }
  $('#btnRpaNew').onclick = () => changeQuestion('new');
  toggle.onclick = () => {
    if (!menu.hidden) return closeMenu();
    menu.replaceChildren();
    for (const item of onlineMenu.questions) {
      const row = document.createElement('div'), select = document.createElement('button'), del = document.createElement('button');
      select.type = del.type = 'button';
      const active = item.id === onlineMenu.current;
      select.textContent = active ? '✓ 题目 ' + item.id + ' · ' + ($('#onlinePrompt').value.trim().slice(0,24) || $('#onlineType').value) : item.label;
      select.setAttribute('aria-current', String(active));
      select.onclick = () => active ? closeMenu() : changeQuestion('switch',item.id);
      del.textContent = '删除';
      del.onclick = () => changeQuestion('delete',item.id);
      row.append(select,del);
      menu.append(row);
    }
    menu.hidden = false;
    toggle.setAttribute('aria-expanded','true');
  };
  document.addEventListener('click', e => { if (!menu.hidden && e.target !== toggle && !menu.contains(e.target)) closeMenu(); });
  form.addEventListener('keydown', e => { if (e.key === 'Escape' && !menu.hidden) { closeMenu(); toggle.focus(); } });
  $('#btnRpaDraft').onclick = () => openRubricChat(readOnlineRubricChat, (draft) => {
    if ($('#onlineType').value === BUBBLE_TYPE) return fillDraftKey('online', draft);
    rubric.value = draft;
    rubric.dispatchEvent(new Event('change', {bubbles:true}));
    setOnlineRubricExpanded(false);
    updateOnlineRubricToggle();
    invalidateRpaTrial();
  });

}

/* ---------------- 评分规则助手 ---------------- */

let rubricChat = null;
let onlineQuestionVersion = 0;

function fillDraftKey(scope, draft) {
  const field = $(`#${scope}BubbleRules [data-bubble="answer_key"]`);
  field.value = draft;
  field.dispatchEvent(new Event('input', { bubbles: true }));
  if (scope === 'online') field.dispatchEvent(new Event('change', { bubbles: true }));
}

function rubricChatContext(mode, question, grade, subject) {
  return {
    mode, title: question.title || '', grade, subject, question_type: question.question_type,
    sub_count: question.sub_count, full_score: question.full_score, step: question.step,
    prompt: question.prompt || '', reference: question.reference || '',
    rubric: question.rubric || '', extra: question.extra || '',
    ...(question.question_type === BUBBLE_TYPE ? {
      option_count: question.bubble?.option_count ?? 4, answer_key: question.bubble?.answer_key || '',
    } : {}),
  };
}

function readLocalRubricChat() {
  const project = S.project;
  const q = curQ();
  if (!q || document.body.dataset.view !== 'local' || $('#btnDraft').hidden) return null;
  const question = { ...q, question_type: q.question_type || project.question_type };
  return {
    key: `${project.id}/${q.id}`,
    context: rubricChatContext('本地阅卷', question, project.grade, project.subject),
  };
}

function readOnlineRubricChat() {
  if (document.body.dataset.view !== 'rpa' || S.rpa.job?.running || S.rpa.busy ||
      $('#btnRpaDraft').hidden) return null;
  const q = readOnlineQuestion();
  return q && {
    key: `online/${onlineQuestionVersion}`,
    context: rubricChatContext('网阅', q, q.grade, q.subject),
  };
}

function sameRubricContext(a, b) {
  return b && a.key === b.key && JSON.stringify(a.context) === JSON.stringify(b.context);
}

function closeRubricChat() {
  if (!rubricChat) return;
  const session = rubricChat;
  rubricChat = null;
  if (session.popup) session.popup.close();
  else {
    $('#rubricChatDialog').close();
    $('#rubricChatFrame').removeAttribute('src');
  }
}

function chatWindowFeatures() {
  const availableLeft = screen.availLeft ?? 0;
  const availableTop = screen.availTop ?? 0;
  const width = Math.min(575, screen.availWidth);
  const height = Math.min(665, screen.availHeight);
  const right = availableLeft + screen.availWidth;
  const leftOfApp = window.screenX - width - 8;
  const rightOfApp = window.screenX + window.outerWidth + 8;
  const left = leftOfApp >= availableLeft ? leftOfApp : Math.min(right - width, rightOfApp);
  const top = Math.max(availableTop, Math.min(window.screenY, availableTop + screen.availHeight - height));
  return `popup=yes,width=${width},height=${height},left=${Math.max(availableLeft, left)},top=${top}`;
}

function openRubricChat(read, apply) {
  const state = read();
  if (!state) return;
  if (rubricChat && sameRubricContext(rubricChat, state)) {
    if (rubricChat.popup && !rubricChat.popup.closed) {
      rubricChat.popup.focus();
      return;
    }
    if (!rubricChat.popup && $('#rubricChatDialog').open) return;
  }
  closeRubricChat();
  const id = crypto.randomUUID();
  const url = `rubric-chat.html?session=${id}`;
  const popup = window.open(url, `rubric-chat-${id}`, chatWindowFeatures());
  const frame = $('#rubricChatFrame');
  rubricChat = { ...state, id, popup, source: popup || frame.contentWindow, read, apply };
  if (!popup) {
    frame.src = url;
    $('#rubricChatDialog').showModal();
  }
}

function bindRubricChat() {
  const dialog = $('#rubricChatDialog');
  dialog.addEventListener('close', () => {
    if (rubricChat && !rubricChat.popup && !dialog.open) closeRubricChat();
  });
  window.addEventListener('message', (event) => {
    const session = rubricChat;
    const data = event.data;
    if (!session || event.origin !== location.origin || event.source !== session.source ||
        data?.feature !== 'rubric-chat' || data.session !== session.id) return;
    const send = (type, fields) => session.source.postMessage({
      feature: 'rubric-chat', session: session.id, type, ...fields,
    }, location.origin);
    if (data.type === 'ready') send('context', { context: session.context });
    if (data.type === 'close') closeRubricChat();
    if (data.type !== 'apply') return;
    const draft = typeof data.draft === 'string' ? data.draft.trim() : '';
    if (!draft || draft.length > 30000) return send('applied', { ok: false, error: '草稿为空或太长。' });
    if (!sameRubricContext(session, session.read())) {
      return send('applied', { ok: false, error: '主窗口的题目或规则已有改动。请从当前题目重新打开助手。' });
    }
    session.apply(draft);
    session.context = session.read().context;
    send('applied', { ok: true });
    toast(session.context.question_type === BUBBLE_TYPE ? '草稿已填入标准答案' : '草稿已填入评分规则');
  });
}

function bindBatchOptions() {
  const dialog = $('#rpaOptionsDialog');
  const limitEnabled = $('#rpaLimitEnabled');
  const limitInput = $('#rpaLimit');
  const scoreMode = $('#rpaOptionsForm').elements.namedItem('rpaScoreMode');
  const submitMode = $('#rpaKey');
  limitEnabled.onchange = () => {
    limitInput.disabled = !limitEnabled.checked;
  };
  $('#btnRpaOptions').onclick = () => {
    const rpa = S.rpa;
    submitMode.value = rpa.options.key;
    limitEnabled.checked = rpa.options.limit_enabled;
    limitInput.value = rpa.options.limit;
    limitInput.disabled = !limitEnabled.checked;
    $('#rpaWait').value = rpa.options.wait_seconds;
    $('#rpaDouble').checked = rpa.options.double_pass;
    scoreMode.value = rpa.options.score_mode || 'total';
    $('#rpaOutputMethod').value = rpa.options.output_method || 'field';
    dialog.showModal();
  };
  $('#btnRpaOptionsClose').onclick = $('#btnRpaOptionsCancel').onclick = () => dialog.close();
  $('#rpaOptionsForm').onsubmit = async (event) => {
    event.preventDefault();
    const rpa = S.rpa;
    if (rpa.takeoverSave && !await rpa.takeoverSave) return;
    const before = rpa.options;
    const limit = limitInput.valueAsNumber;
    if (limitEnabled.checked && !Number.isSafeInteger(limit)) {
      return toast('请输入有效的整数份数');
    }
    const body = {
      ...before,
      score_mode: scoreMode.value,
      output_method: $('#rpaOutputMethod').value,
      key: $('#rpaKey').value, limit_enabled: limitEnabled.checked,
      limit: Number.isSafeInteger(limit) && limit > 0 ? limit : before.limit,
      wait_seconds: $('#rpaWait').valueAsNumber, double_pass: $('#rpaDouble').checked,
    };
    if (S.rpa.busy || S.rpa.job?.running) return;
    const submit = event.submitter;
    if (submit) submit.disabled = true;
    S.rpa.activity = 'options';
    setOnlineBusy(true);
    try {
      S.rpa.options = await api('/api/rpa/options', { method: 'PUT', body });
      if ((before.score_mode || 'total') !== body.score_mode || (before.output_method || 'field') !== body.output_method) clearRpaCapture(true);
      else if (before.key !== body.key || before.double_pass !== body.double_pass) invalidateRpaTrial();
      renderRpaControls();
      dialog.close();
      toast('批量设置已保存');
    } catch (e) { toast(e.message); }
    finally {
      if (submit) submit.disabled = false;
      S.rpa.activity = '';
      setOnlineBusy(false);
    }
  };

  const speedControl = $('#rpaSpeed');
  speedControl.onchange = async () => {
    const rpa = S.rpa;
    if (rpa.takeoverSave && !await rpa.takeoverSave) {
      speedControl.value = rpa.options.speed;
      return;
    }
    if (!rpa.options || rpa.busy || rpa.job?.running) return;
    const before = rpa.options;
    const speed = speedControl.value;
    if (speed === before.speed) return;
    const body = { ...before, speed };
    rpa.options = body;
    setOnlineBusy(true);
    try {
      rpa.options = await api('/api/rpa/options', { method: 'PUT', body });
      const hadTrial = Boolean(rpa.token);
      invalidateRpaTrial();
      toast(hadTrial ? '阅卷速度已切换，请重新试运行' : '阅卷速度已切换');
    } catch (e) {
      rpa.options = before;
      toast(e.message);
    } finally {
      setOnlineBusy(false);
    }
  };
  const takeover = $('#rpaAiTakeover');
  takeover.onchange = () => {
    const rpa = S.rpa;
    if (rpa.takeoverSave || rpa.busy || rpa.job?.running || !rpa.options) {
      takeover.checked = Boolean(rpa.options?.ai_takeover);
      return;
    }
    const before = rpa.options;
    const body = { ...before, ai_takeover: takeover.checked };
    rpa.options = body;
    // Persist the switch without triggering form-wide busy state or window sizing.
    rpa.takeoverSave = api('/api/rpa/options', { method: 'PUT', body }).then(options => {
      rpa.options = options;
      return true;
    }).catch(e => {
      rpa.options = before;
      takeover.checked = before.ai_takeover;
      toast(e.message);
      return false;
    }).finally(() => { rpa.takeoverSave = null; });
  };
}

function clearRpaCapture(keepSpace = false) {
  const rpa = S.rpa;
  const section = $('#btnShot').closest('.grading-section');
  if (keepSpace === true && desktopMode && rpa.capture) section.style.minHeight = section.offsetHeight + 'px';
  else if (keepSpace !== true) section.style.minHeight = '';
  const id = rpa.capture;
  rpa.capture = rpa.answer = rpa.identity = rpa.score = rpa.submit = null;
  rpa.scorePoints = [];
  $('#rpaWin').textContent = '—';
  $('#rpaWin').title = '';
  if (id) api(`/api/rpa/capture/${id}`, { method: 'DELETE' }).catch(() => {});
  invalidateRpaTrial();
}

function invalidateRpaTrial() {
  S.rpa.token = null;
  rpaHistory.reset();
  showRpaResult(false);
  $('#btnRpaResult').hidden = true;
  renderRpaControls();
}

function renderRpaMarks(marks, ready) {
  $('#rpaMarkRow').dataset.ready = String(ready);
  setText($('#rpaMarkStatus'), ready ? '区域已选齐' : '区域待补选');
  for (const [id, label, selected, visible = true] of marks) {
    const badge = $('#' + id);
    badge.hidden = !visible;
    if (!visible) continue;
    badge.dataset.selected = String(Boolean(selected));
    setText(badge.querySelector('.rpa-mark-name'), label);
    const state = badge.querySelector('.rpa-mark-state');
    setText(state, selected ? '已选' : '未选');
    state.classList.toggle('sr-only', Boolean(selected));
  }
}

function renderRpaControls() {
  const rpa = S.rpa;
  const running = Boolean(rpa.job?.running);
  const reviewing = running && Boolean(rpa.job.review);
  // == 2026-12-11 修正（验收者 vf-278 实测）==
  //
  // 「换题暂停」要老师去改题干/答案/规则，所以暂停时**不能锁**题目设置区。
  // 原来 `locked` 只看 running，暂停时整块设置都是 disabled —— 老师照着
  // 提示去操作，看到的全是灰的，什么也改不了。
  //
  // 只放开「暂停中」这一种情况：真正在批阅、正在取数时仍然锁。
  // 注意 `paused` 在下面（原 2803 行）已有定义，这里直接用，不要重复声明。
  const isPaused = running && rpa.job.pause_state === 'paused';
  const locked = rpa.busy || (running && !isPaused) || !rpa.options;
  const monitor = rpa.activity === 'start' || (running && rpa.job.report_id != null) || rpa.summary;
  document.body.classList.toggle('rpa-summary', rpa.summary);
  // == 2026-12-11 新增（验收者 vf-278 实测）==
  //
  // 暂停中要让题目设置区显示出来（换题暂停要求老师改题干/答案/规则）。
  // style.css 里 `body.rpa-monitor.rpa-paused .rpa-setup { display:block }`
  // 靠的就是这个类。
  document.body.classList.toggle('rpa-paused', isPaused);
  $('#btnRpaBack').hidden = !rpa.summary;
  const monitorChanged = document.body.classList.contains('rpa-monitor') !== monitor;
  if (monitorChanged) {
    document.body.classList.toggle('rpa-monitor', monitor);
    if (monitor) {
      rpaClosingResult = false;
      $('#rpaResult').removeAttribute('data-placing');
      $('#rpaResult').removeAttribute('data-docked');
      if (!$('#btnRpaResult').hidden) $('#rpaResult').hidden = false;
    }
  }
  const split = rpa.options?.score_mode === 'parts';
  const partsReady = rpa.scorePoints.length === $('#onlineSub').valueAsNumber;
  const needsButton = ['', 'button_enter'].includes(rpa.options?.key);
  const submitReady = Boolean(rpa.options && (split ? partsReady : rpa.score) && (!needsButton || rpa.submit));
  const state = reviewing ? 'review' : running ? 'running' : rpa.busy || !rpa.options ? 'busy' : rpa.token ? 'ready' : 'idle';
  $('.rpa-panel').dataset.state = state;
  const activity = { trial: 'AI 正在评分…', capture: '正在框选答案区域…',
    auto: '正在识别网阅区域…', start: '正在启动批量阅卷…' }[rpa.activity];
  const waitingRetry = running && Boolean(rpa.job.retry_token);
  const waitingDuplicate = running && Boolean(rpa.job.duplicate_wait);
  const waitingOperator = running && Boolean(rpa.job.operator_wait);
  const paused = running && rpa.job.pause_state === 'paused';
  const pausing = running && rpa.job.pause_state === 'requested';
  const status = waitingOperator ? '已暂停 · 等待移动窗口' : waitingDuplicate ? '已暂停 · 等待新答题卡' : waitingRetry ? '已暂停 · 等待重试当前份' : reviewing ? '已暂停 · 等待复核' : running ? '正在批量阅卷 · 按 F8 可停止'
    : !rpa.options ? '正在加载设置…' : rpa.busy ? activity || '正在保存设置…'
    : rpa.token && needsButton && !rpa.submit ? '请标记提交按钮，再试运行'
    : rpa.token ? '试运行完成，可以开始批量阅卷' : '';
  const statusLine = $('#rpaState');
  if (!['auto','options'].includes(rpa.activity)) {
    setText(statusLine, status);
    statusLine.hidden = !status || rpa.activity === 'trial';
    // Announce readiness without inserting a row between the controls during the reveal.
    statusLine.classList.toggle('sr-only', state === 'ready' && (!needsButton || rpa.submit));
  }
  const speed = rpa.options?.speed === 'fast' ? 'fast' : 'standard';
  const speedControl = $('#rpaSpeed');
  speedControl.value = speed;
  speedControl.dataset.speed = speed;
  speedControl.disabled = locked;
  const takeover = $('#rpaAiTakeover');
  takeover.checked = Boolean(rpa.options?.ai_takeover);
  takeover.disabled = locked;
  const batch = running || rpa.summary ? rpa.job : null;
  const confirmed = batch?.confirmed ?? 0;
  const canResume = paused || reviewing || waitingRetry;
  const batchLabel = canResume || waitingOperator || waitingDuplicate ? '批量已暂停' : running ? '批量阅卷中' : batch ? '本轮已结束' : '开始批量阅卷';
  const configuredLimit = rpa.options?.limit_enabled ? rpa.options.limit : null;
  const limit = batch ? batch.limit : configuredLimit;
  const count = Number.isFinite(limit) && limit > 0 ? `${confirmed} / ${limit}` : String(confirmed);
  for (const [id, activityName, idle, busy] of [
    ['btnDry', 'trial', '试运行（不提交）', 'AI 评分中…'],
    ['btnRpaBatch', 'start', `${batchLabel} · 已完成 ${count} 份`, '正在启动批量阅卷…'],
  ]) {
    const button = $('#' + id);
    const loading = rpa.busy && rpa.activity === activityName;
    button.classList.toggle('is-loading', loading);
    button.setAttribute('aria-busy', String(loading));
    setText(button, loading ? busy : idle);
  }
  $('#btnShot').disabled = $('#btnAutoRegions').disabled = locked;
  const autoButton = $('#btnAutoRegions');
  if (rpa.activity === 'auto' && !autoButton.style.width) autoButton.style.width = autoButton.offsetWidth + 'px';
  if (rpa.activity !== 'auto') autoButton.style.width = '';
  setText(autoButton, rpa.activity === 'auto' ? '识别中…' : '自动识别区域');
  $('#btnRpaOptions').disabled = locked;
  $('#btnDry').hidden = monitor;
  $('#btnDry').disabled = locked || !rpa.capture || !rpa.answer || (split && !partsReady);
  const pause = $('#btnRpaPause');
  pause.hidden = !monitor || rpa.summary;
  pause.disabled = !running || rpa.job.report_id == null || rpa.commandPending || pausing || waitingDuplicate;
  pause.type = reviewing ? 'submit' : 'button';
  if (reviewing) pause.setAttribute('form', 'rpaReview');
  else pause.removeAttribute('form');
  setText(pause, waitingDuplicate ? '等待新答题卡' : pausing ? '正在暂停…' : canResume ? '继续阅卷' : '暂停阅卷');
  pause.classList.toggle('emphasis', canResume);
  $('#btnRpaBatch').disabled = locked || !rpa.token || !submitReady;
  $('#btnRpaStop').hidden = !running;
  $('#btnRpaStop').disabled = rpa.commandPending;
  for (const field of $$('#rpaQuestionForm input, #rpaQuestionForm select, #rpaQuestionForm button:not(#btnRpaRubricToggle), #rpaQuestionForm textarea')) {
    field.disabled = locked;
  }
  showBubble('online');
  for (const id of ['rpaTarget', 'rpaMarkRow', 'btnClearRpa']) $('#' + id).hidden = !rpa.capture;
  const verb = rpa.capture ? '重新' : '直接';
  const buttons = rpa.options?.output_method === 'buttons';
  const areas = buttons ? (split ? `答案区，按小题顺序框选 ${$('#onlineSub').value} 组打分按钮` : '答案区域、打分按钮区')
    : split ? `答案区，按顺序点选 ${$('#onlineSub').value} 个小题得分框` : '答案区域、得分框';
  setText($('#btnShot'), `${verb}框选${areas}${needsButton ? '、提交按钮' : ''}`);
  $('#btnClearRpa').disabled = $('#btnAdjustRpa').disabled = locked;
  const scoreMark = split
    ? `${buttons ? '小题按钮组' : '小题得分框'} ${rpa.scorePoints.length}/${$('#onlineSub').value}`
    : buttons ? '打分按钮区' : '得分框';
  renderRpaMarks([
    ['rpaMarkAnswer', '答案区', rpa.answer],
    ['rpaMarkScore', scoreMark, split ? partsReady : rpa.score],
    ['rpaMarkSubmit', '提交框', rpa.submit, needsButton || Boolean(rpa.submit)],
    ['rpaMarkIdentity', '换卷标识', rpa.identity, Boolean(rpa.identity)],
  ], Boolean(rpa.answer && submitReady));
  if (monitorChanged) {
    placeRpaResult();
    $('.rpa-main').scrollTop = 0;
    fitRpaSetup();
    syncRpaResultSpace();
  }
}

const confidenceLabel = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 2 });

const desktopMode = new URLSearchParams(location.search).get('desktop') === '1';
let rpaResultSpace = null;
let rpaResizeRequest = null;
let rpaInlineHistory = null;
let rpaClosingResult = false;
let rpaResultScrollTop = 0;
let setupZoom = '';
let setupHeight = 576;
const TRIAL_RESULT_HEIGHT = 238;
const reduceMotion = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

function contentWindowHeight(mode) {
  if (!mode) return null;
  const main = $('.rpa-main');
  const frame = $('.rpa-panel');
  const actions = main.querySelector('.grading-actions').getBoundingClientRect();
  const result = $('#rpaResult');
  const bounds = main.getBoundingClientRect();
  const scale = bounds.height / (main.offsetHeight || 1);
  let bottom = actions.bottom;
  if (mode === 'monitor' && !result.hidden) {
    const body = $('#rpaResultScroll');
    bottom = body.getBoundingClientRect().top + body.scrollHeight;
  } else if (mode !== 'monitor' && onlineRubricMotion) {
    bottom += onlineRubricMotion.finalHeight - $('#onlineRubric').getBoundingClientRect().height;
  }
  const target = bottom + main.scrollTop * scale
    + parseFloat(getComputedStyle(main).paddingBottom) * scale
    + innerHeight - frame.getBoundingClientRect().bottom;
  const chrome = Math.max(0, outerHeight - innerHeight);
  return Math.min(16384, Math.ceil(Math.max(mode === 'monitor' ? 130 : setupHeight, target + 2)
    + chrome + (mode === 'result' ? TRIAL_RESULT_HEIGHT : 0)));
}

function fitRpaSetup() {
  const main = $('.rpa-main');
  const expandedRules = !$('#onlineTextRules').hidden && $('#onlineRubric').hasAttribute('data-expanded');
  if (desktopMode && (expandedRules || onlineRubricMotion || S.rpa.capture ||
      $('#btnShot').closest('.grading-section').style.minHeight) && !document.body.classList.contains('rpa-monitor')) {
    main.style.zoom = setupZoom;
    return;
  }
  main.style.zoom = '';
  const bubble = $('#onlineBubbleDetails');
  const expanded = $('#onlineMaterials').open || expandedRules || (!bubble.hidden && bubble.open);
  if (expanded || document.body.classList.contains('rpa-monitor') || !main.clientHeight) return;
  const result = $('#rpaResult');
  const inline = result.parentElement === main && result.offsetHeight > 0;
  const content = inline
    ? Math.ceil(main.querySelector('.grading-actions').getBoundingClientRect().bottom - main.getBoundingClientRect().top
      + main.scrollTop + parseFloat(getComputedStyle(main).paddingBottom))
    : main.scrollHeight;
  if (content > main.clientHeight) {
    // A high-DPI window can fit more rows while keeping the actual text size readable.
    const minimum = devicePixelRatio >= 1.5 && main.clientHeight < 360 ? .72 : .8;
    const scale = Math.floor((main.clientHeight - 3) / content * 100) / 100;
    main.style.zoom = Math.max(minimum, scale);
  }
  if (desktopMode && !rpaResultSpace && !S.rpa.capture && result.hidden && document.body.dataset.view === 'rpa') {
    setupZoom = main.style.zoom;
    setupHeight = innerHeight;
  }
}

function bindRpaSetupFit() {
  const main = $('.rpa-main');
  let frame = 0;
  function measure() {
    frame = 0;
    fitRpaSetup();
    if (desktopMode && (['monitor', 'marked'].includes(rpaWindowMode()) || rpaResultSpace?.mode === 'marked')) syncRpaResultSpace();
  }
  const schedule = () => { if (!frame) frame = requestAnimationFrame(measure); };
  const observer = new MutationObserver(schedule);
  observer.observe(main, {subtree:true, childList:true, attributes:true, attributeFilter:['hidden','open','data-expanded']});
  observer.observe(document.body, {attributes:true, attributeFilter:['class','data-view']});
  main.addEventListener('input', schedule);
  window.addEventListener('resize', schedule);
  const bubble = $('#onlineBubbleDetails');
  bubble.addEventListener('invalid', () => { bubble.open = true; }, true);
  syncRpaDensity();
  updateOnlineRubricToggle();
  schedule();
}

function rpaWindowMode() {
  if (document.body.dataset.view !== 'rpa') return null;
  if (document.body.classList.contains('rpa-monitor')) return 'monitor';
  if (!$('#rpaResult').hidden && !rpaClosingResult && !rpaInlineHistory) return 'result';
  const expandedRules = !$('#onlineTextRules').hidden && $('#onlineRubric').hasAttribute('data-expanded');
  return expandedRules || S.rpa.capture || $('#btnShot').closest('.grading-section').style.minHeight ? 'marked' : null;
}

function placeRpaResult() {
  syncRpaDensity();
  const panel = $('#rpaResult');
  const main = $('.rpa-main');
  const container = panel.hasAttribute('data-docked') ? $('.rpa-panel') : main;
  if (panel.parentElement !== container) container.append(panel);
}

function syncRpaResultSpace(waitForResize = false) {
  const settled = () => {
    const mode = rpaWindowMode();
    return mode === (rpaResultSpace?.mode ?? null) &&
      contentWindowHeight(mode) === (rpaResultSpace?.target ?? null);
  };
  if (!desktopMode || document.hidden ||
      (!waitForResize && settled())) return;
  if (rpaResizeRequest) {
    return waitForResize ? rpaResizeRequest.then(() => syncRpaResultSpace()) : rpaResizeRequest;
  }
  rpaResizeRequest = withWindowMarker('阅卷工坊窗口-', async (marker) => {
    if (settled()) return;
    const resize = options => api('/api/desktop/result-space', {method: 'POST', body: {marker, ...options,
      animate: !reduceMotion()}});
    const currentMode = rpaWindowMode();
    const target = contentWindowHeight(currentMode);
    const previous = rpaResultSpace?.heights;
    const result = $('#rpaResult');
    if (target == null) {
      if (previous) await resize({restore:previous});
      rpaResultSpace = null;
      return;
    }
    const options = {monitor_height:target};
    if (currentMode === 'result') {
      const frame = $('.rpa-panel');
      const setupFloor = frame.clientHeight + contentWindowHeight('marked') - outerHeight;
      options.avoid = [S.rpa.answer, S.rpa.identity, S.rpa.score, ...S.rpa.scorePoints, S.rpa.submit].filter(Boolean);
      frame.style.setProperty('--rpa-setup-space', `${setupFloor}px`);
      result.setAttribute('data-docked', '');
      placeRpaResult();
      result.removeAttribute('data-placing');
    }
    const {heights} = await resize(options);
    rpaResultSpace = {mode:currentMode, target, heights:heights ? [previous?.[0] ?? heights[0], heights[1]] : previous};
    if (currentMode === 'result') {
      // Process the final native size before deciding whether a short screen needs inline scrolling.
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      if (rpaWindowMode() === 'result' && result.getBoundingClientRect().height < 100) {
        result.removeAttribute('data-docked');
        placeRpaResult();
      }
    }
  }).then(() => {
    requestAnimationFrame(() => {
      if (!settled() && ['marked','monitor'].includes(rpaWindowMode())) syncRpaResultSpace();
    });
  }).catch(() => {}).finally(() => {
    rpaResizeRequest = null;
  });
  return rpaResizeRequest;
}

function showRpaResult(open, {inlineHistory = false, userClose = false} = {}) {
  const result = $('#rpaResult');
  if (rpaClosingResult || (open && (rpaInlineHistory || !result.hidden))) return;
  const main = $('.rpa-main');
  if (!open && rpaInlineHistory) {
    const {scrollTop} = rpaInlineHistory;
    rpaInlineHistory = null;
    result.hidden = true;
    main.scrollTo({top:scrollTop, behavior:'instant'});
    return;
  }
  const wasHidden = result.hidden;
  if (open && wasHidden && inlineHistory) {
    const history = {scrollTop:main.scrollTop};
    rpaInlineHistory = history;
    placeRpaResult();
    result.hidden = false;
    // An immediate click after returning to setup may still be waiting on the native restore.
    return windowAction.then(() => requestAnimationFrame(() => {
      if (rpaInlineHistory !== history || document.body.dataset.view !== 'rpa') return;
      const behavior = reduceMotion() ? 'instant' : 'smooth';
      main.scrollTo({top:main.scrollHeight, behavior});
    }));
  }
  if (!open && result.hasAttribute('data-docked')) {
    rpaClosingResult = true;
    return Promise.resolve(syncRpaResultSpace(true)).then(() => {
      if (!rpaClosingResult) return;
      rpaClosingResult = false;
      result.hidden = true;
      result.removeAttribute('data-docked');
      placeRpaResult();
    });
  }
  if (!open && userClose && !result.hidden && !reduceMotion() && rpaWindowMode() === 'result') {
    rpaClosingResult = true;
    const height = result.offsetHeight;
    const animation = result.animate([{height:`${height}px`, opacity:1}, {height:'0px', opacity:0}],
      {duration:180, easing:'ease-out'});
    main.scrollTo({top:rpaResultScrollTop, behavior:'smooth'});
    return animation.finished.then(() => {
      if (!rpaClosingResult) return;
      rpaClosingResult = false;
      result.hidden = true;
      main.scrollTop = rpaResultScrollTop;
      syncRpaResultSpace();
    });
  }
  if (open) rpaResultScrollTop = main.scrollTop;
  result.hidden = !open;
  if (!open && userClose && !document.body.classList.contains('rpa-monitor')) main.scrollTop = rpaResultScrollTop;
  const trialResult = open && rpaWindowMode() === 'result';
  // Keep the form still while Windows decides how much it can extend the window.
  result.toggleAttribute('data-placing', trialResult && wasHidden && desktopMode && !document.hidden);
  placeRpaResult();
  const resize = syncRpaResultSpace(true);
  if (!trialResult) return resize;
  return Promise.resolve(resize).then(() => {
    result.removeAttribute('data-placing');
    if (rpaResultSpace?.mode !== 'result' && result.hasAttribute('data-docked') && !rpaClosingResult) {
      result.removeAttribute('data-docked');
      placeRpaResult();
    }
    if (rpaWindowMode() === 'result' && result.parentElement.classList.contains('rpa-main')) {
      fitRpaSetup();
      requestAnimationFrame(() => {
        if (!result.hidden && result.parentElement.classList.contains('rpa-main') && rpaWindowMode() === 'result') {
          const trialTop = $('#btnDry').getBoundingClientRect().top;
          const offset = trialTop - main.getBoundingClientRect().top - 8;
          if (offset > 0) main.scrollBy({top:offset,behavior:reduceMotion() ? 'instant' : 'smooth'});
        }
      });
    }
  });
}

function paintRpaResult(panel, result, note, newSheet) {
  const field = (name) => panel.querySelector(`[data-result="${name}"]`);
  const parts = result.parts || [];
  const confidence = Number.isFinite(result.confidence) ? `置信度 ${confidenceLabel.format(result.confidence)}` : '';
  const time = result.elapsed > 0 ? `AI 评分 ${result.elapsed.toFixed(1)} 秒` : '';
  const detected = (result.button_labels || []).map((values, i, groups) =>
    `${groups.length > 1 ? '第 ' + (i + 1) + ' 组' : ''}已识别按钮：${values.join('、')} 分`);
  field('score').textContent = result.score;
  field('full').textContent = `/ ${result.full} 分`;
  field('note').textContent = [note, confidence, time].filter(Boolean).join(' · ');
  const transcript = field('transcript');
  transcript.hidden = Boolean(parts.length && !parts[0].position);
  transcript.textContent = result.transcript || (result.blank ? '确认空白，未作答' : '未识别到作答内容');
  const comment = field('comment');
  comment.textContent = [...detected, result.comment].filter(Boolean).join('\n');
  comment.hidden = !comment.textContent;
  const breakdown = field('parts');
  breakdown.hidden = !parts.length;
  breakdown.replaceChildren(...parts.map(part => {
    const item = document.createElement('li');
    item.textContent = [part.name, `${part.score}${part.max == null ? '' : '/' + part.max} 分`, part.reason].filter(Boolean).join(' · ');
    return item;
  }));
  if (newSheet) {
    panel.querySelector('.rpa-result-scroll').scrollTop = 0;
    animateResult(panel.querySelector('.rpa-score-line'));
  }
}

function renderRpaResult(result, note, newSheet = true) {
  paintRpaResult($('#rpaResult'), result, note, newSheet);
  const button = $('#btnRpaResult');
  const first = button.hidden;
  button.hidden = false;
  if (first) showRpaResult(true);
}

function recognitionNote(result) {
  const sheet = result.number === 0 ? '试运行答卷' : `第 ${result.number} 份`;
  return `${sheet} · ${result.reviewed ? '已人工确认得分' : '识别结果'}`;
}

function bindRecognitionHistory(panel, render) {
  const nav = panel.querySelector('.rpa-recognition-nav');
  const input = nav.querySelector('input');
  const prev = nav.querySelector('[data-direction="-1"]');
  const next = nav.querySelector('[data-direction="1"]');
  const count = nav.querySelector('.rpa-recognition-count');
  let runId = null, last = 0, shown = null, live = null;
  let following = true, loading = false, editing = false, request = 0;

  function sync(force = false) {
    const number = shown?.number ?? last;
    nav.hidden = last === 0;
    prev.disabled = loading || number <= 1;
    next.disabled = loading || number >= last;
    input.disabled = loading;
    input.max = last;
    if (force) editing = false;
    if (!editing) input.value = number || '';
    setText(count, `/ ${last}`);
  }

  function show(result) {
    render(result, recognitionNote(result), shown?.number !== result.number);
    shown = result;
  }

  function follow() {
    if (following && !loading && live && JSON.stringify(live) !== JSON.stringify(shown)) show(live);
  }

  function reset() {
    request++;
    runId = null;
    last = 0;
    shown = live = null;
    following = true;
    loading = false;
    sync(true);
  }

  function update(id, latest, preview = null) {
    if (runId !== id) reset();
    runId = id;
    last = latest;
    live = preview;
    follow();
    sync();
  }

  async function select(number) {
    if (loading || !Number.isInteger(number) || number < 1 || number > last || number === shown?.number) {
      sync(true);
      return;
    }
    const current = ++request;
    loading = true;
    sync();
    try {
      const result = number === live?.number ? live : await api(`/api/rpa/reports/${runId}/recognition/${number}`);
      if (current !== request) return;
      following = number === last;
      show(result);
    } catch (error) {
      if (current === request) toast(error.message);
    } finally {
      if (current === request) {
        loading = false;
        follow();
        sync(true);
      }
    }
  }

  prev.onclick = () => select((shown?.number ?? last) - 1);
  next.onclick = () => select((shown?.number ?? last) + 1);
  input.oninput = () => { editing = true; };
  input.onchange = () => select(input.valueAsNumber);
  input.onblur = () => sync(true);
  input.onkeydown = (event) => {
    if (event.key === 'Enter') select(input.valueAsNumber);
  };
  return {reset, update, select};
}

let rpaHistory;

function renderRpaJob(job) {
  const rpa = S.rpa;
  const previous = rpa.job;
  rpa.job = job;
  const finished = Boolean(previous?.running && !job.running && job.report_id != null
    && previous.report_id === job.report_id);
  if (finished) rpa.summary = true;
  const preview = job.preview;
  const review = job.running ? job.review : null;
  const paused = job.running && job.pause_state === 'paused';
  const pausing = job.running && job.pause_state === 'requested';
  const sheet = preview?.number === 0 ? '试运行答卷' : `第 ${preview?.number} 份`;
  if ((job.running || rpa.summary) && job.report_id != null) {
    rpaHistory.update(job.report_id, preview?.number ?? 0, preview);
  } else if ((job.running || rpa.summary) && preview &&
      (JSON.stringify(preview) !== JSON.stringify(previous?.preview) || $('#btnRpaResult').hidden)) {
    renderRpaResult(preview, recognitionNote(preview), preview.number !== previous?.preview?.number);
  }
  if (preview && (finished || (paused && previous?.pause_state !== 'paused')
      || (review && review.token !== previous?.review?.token))) showRpaResult(true);
  $('#rpaReview').hidden = !review;
  if (review && preview && review.token !== previous?.review?.token) {
    setText($('#rpaReviewMessage'), review.diagram ? `${sheet}的画图题待复核。请核对关键画法和得分。`
      : review.unreadable ? `${sheet}有无法确认的作答。请核对原卷和得分。`
      : `${sheet}置信度 ${confidenceLabel.format(preview.confidence)}，低于 ${review.threshold}%。请核对得分后继续阅卷。`);
    const input = $('#rpaReviewScore');
    const fields = $('#rpaReviewParts');
    const split = Boolean(preview.parts?.[0]?.position);
    fields.replaceChildren();
    fields.hidden = !split;
    input.readOnly = split;
    if (split) {
      for (const part of preview.parts) {
        const label = document.createElement('label');
        label.textContent = `第 ${part.position} 题`;
        const field = document.createElement('input');
        Object.assign(field, {type:'number', min:'0', max:part.max ?? preview.full, step:'any', required:true, value:part.score});
        label.append(field);
        fields.append(label);
      }
      fields.oninput = () => {
        const sum = [...fields.querySelectorAll('input')].reduce((n, f) => n + f.valueAsNumber, 0);
        input.value = Number.isFinite(sum) ? Number(sum.toFixed(4)) : '';
      };
    }
    input.max = preview.full;
    input.value = formatScore(preview.score);
  }
  const status = $('#rpaJob');
  // 只有 note 没有 message 时状态栏也要显示（否则提示被整个藏掉）
  status.hidden = (!job.message && !job.note) || (!job.running && !rpa.summary);
  const confirmed = Math.max(0, Number(job.confirmed) || 0);
  const hasLimit = Number.isFinite(job.limit) && job.limit > 0;
  const complete = !job.running && hasLimit && confirmed >= job.limit && !job.pending;
  const title = job.duplicate_wait && !job.operator_wait ? '已暂停，等待新答题卡' : review ? '等待人工复核' : job.retry_token ? '已暂停，等待重新识别' :
    paused ? '阅卷已暂停' : pausing ? '即将暂停' : job.operator_wait ? '已暂停，等待窗口移开' :
    job.running ? '正在批量阅卷' : complete ? '本轮已完成' : '批量已停止';
  setText($('#rpaJobTitle'), title);
  setText($('#rpaCount'), hasLimit ? `${confirmed} / ${job.limit} 份` : `已确认 ${confirmed} 份`);
  // == 2026-12-11 再修正（验收者 vf-276 实测指出）==
  //
  // 原来这里写的是：
  //   job.duplicate_wait ? job.message : paused ? '核对答卷后可继续本轮阅卷。' : ...
  //
  // 只要 paused 为真就把 message 换成固定文案。这本来是给「老师主动暂停」
  // 用的——那种场景确实没必要显示内部状态。
  //
  // 但「疑似错答其他题目」引起的暂停用的也是 pause_state='paused'，
  // 而它的**原因全在 message 里**（「已暂停：第 N 份的作答内容疑似属于
  // 另一道题（依据…）。请先切换并核对…」）。被替换成通用文案后，
  // 老师只知道停了，**不知道为什么要停、该改什么** —— 暂停功能的价值就没了。
  //
  // 判据：message 里带「疑似」这类具体原因时就显示 message，否则用通用文案。
  // 这样主动暂停仍然是原来那句，换题暂停能把原因说清楚。
  const pauseHasReason = paused && /疑似|另一道题/.test(job.message || '');
  setText($('#rpaJobMessage'),
    job.duplicate_wait ? job.message
      : pauseHasReason ? job.message
      : paused ? '核对答卷后可继续本轮阅卷。'
      : pausing && job.pending ? '当前份正在提交或确认换卷，完成后暂停。'
      : job.message);
  // == 2026-12-11 追加（验收者 vf-275 实测指出：提示会被瞬间覆盖）==
  //
  // 空白卷提示原来写在 job.message 里，但 _run 紧接着就用「正在批阅第 N 份」
  // 覆盖了它，而这里每 550ms 才轮询一次 —— 老师**根本看不到**。
  //
  // 现在后端把它放在独立的 job.note 上（不随状态更新被覆盖），
  // 这里单独显示：它和 message 并列，不抢 message 的位置。
  const noteEl = $('#rpaJobNote');
  if (noteEl) {
    const note = (job.note || '').trim();
    noteEl.hidden = !note;
    if (note) noteEl.textContent = note;
  }
  if (!job.running && previous?.running && !rpa.summary && !complete && job.message) toast(job.message);
  const trialState = {
    submitted: '上一份答卷已发出提交',
    confirmed: '上一份答卷已提交并换卷',
  }[job.trial_state];
  setText($('#rpaJobDetail'), [trialState, `已发出提交 ${job.submitted} 份`].filter(Boolean).join(' · '));
  const progress = $('#rpaProgress');
  progress.hidden = !hasLimit;
  if (hasLimit) {
    const value = Math.min(confirmed, job.limit);
    const percentage = `${value / job.limit * 100}%`;
    if ($('#rpaProgressFill').style.width !== percentage) $('#rpaProgressFill').style.width = percentage;
    for (const [name, attributeValue] of Object.entries({ 'aria-valuemax': job.limit, 'aria-valuenow': value,
      'aria-valuetext': `已确认 ${confirmed} 份，共 ${job.limit} 份` })) {
      if (progress.getAttribute(name) !== String(attributeValue)) progress.setAttribute(name, attributeValue);
    }
  }
  const reviewChanged = Boolean(previous?.review) !== Boolean(review) || previous?.retry_token !== job.retry_token ||
    previous?.operator_wait !== job.operator_wait || previous?.duplicate_wait !== job.duplicate_wait || previous?.pause_state !== job.pause_state;
  if (!previous || Boolean(previous.running) !== Boolean(job.running) || previous.confirmed !== job.confirmed
      || previous.limit !== job.limit || previous.report_id !== job.report_id || reviewChanged) renderRpaControls();
  if (document.body.dataset.view === 'report' && S.reportSource === 'online' &&
      job.report_id && job.report_id === S.onlineReport.id &&
      (reviewChanged || preview?.number !== previous?.preview?.number ||
       ['confirmed', 'submitted', 'trial_state', 'pending', 'running'].some(key => previous?.[key] !== job[key]))) {
    loadOnlineReport();
  }
}

function pollRpaJob() {
  clearTimeout(S.rpa.pollTimer);
  const generation = ++S.rpa.pollGeneration;
  async function check() {
    try {
      const job = await api('/api/rpa/job');
      if (generation !== S.rpa.pollGeneration) return;
      renderRpaJob(job);
      if (job.running) S.rpa.pollTimer = setTimeout(check, 550);
    } catch (e) {
      if (generation === S.rpa.pollGeneration && S.rpa.job?.running) S.rpa.pollTimer = setTimeout(check, 1200);
    }
  }
  check();
}

let windowAction = Promise.resolve();

function withWindowMarker(prefix, action) {
  const request = windowAction.then(async () => {
    const title = document.title;
    const marker = prefix + crypto.randomUUID().replaceAll('-', '');
    document.title = `${title} · ${marker}`;
    try {
      return await action(marker);
    } finally {
      document.title = title;
    }
  });
  windowAction = request.catch(() => {});
  return request;
}

function bindRpa() {
  rpaHistory = bindRecognitionHistory($('#rpaResult'), renderRpaResult);
  bindRpaSetupFit();
  $('#btnRpaBack').onclick = () => {
    S.rpa.summary = false;
    $('#rpaJob').hidden = true;
    $('#onlineMaterials').open = false;
    $('#onlineBubbleDetails').open = false;
    setOnlineRubricExpanded(false);
    $('#rpaResult').hidden = true;
    renderRpaControls();
    $('.rpa-main').scrollTop = 0;
    $('#onlineGrade').focus({preventScroll:true});
  };
  $('#btnRpaResult').onclick = () => {
    const {job, summary} = S.rpa;
    showRpaResult(true, {inlineHistory: !summary && job?.running === false && job.report_id != null});
  };
  $('#btnRpaResultClose').onclick = () => {
    showRpaResult(false, {userClose:true});
    $('#btnRpaResult').focus({preventScroll:true});
  };
  window.addEventListener('resize', placeRpaResult);
  bindOnlineEditor();
  bindBatchOptions();
  $('#btnClearRpa').onclick = clearRpaCapture;
  async function captureRegions(automatic, adjust = false) {
    const rpa = S.rpa;
    if (rpa.options.score_mode === 'parts' && !$('#onlineSub').reportValidity()) return;
    rpa.busy = true;
    rpa.activity = automatic ? 'auto' : 'capture';
    renderRpaControls();
    try {
      const data = await withWindowMarker('阅卷工坊框选-', (marker) =>
        api(automatic ? '/api/rpa/capture/auto' : '/api/rpa/capture', {
          method: 'POST', body: {
            marker, capture_id: adjust ? rpa.capture : null,
            sub_count: rpa.options.score_mode === 'parts' ? $('#onlineSub').valueAsNumber : 1,
          },
        })
      );
      if (data.cancelled) {
        toast('已退出框选');
        return;
      }
      rpa.capture = data.id;
      $('#btnShot').closest('.grading-section').style.minHeight = '';
      rpa.answer = data.marks.answer;
      rpa.identity = data.marks.identity;
      rpa.score = data.marks.score;
      rpa.scorePoints = data.marks.score_points || [];
      rpa.submit = data.marks.submit;
      $('#rpaWin').textContent = data.title || '无标题窗口';
      $('#rpaWin').title = data.title || '';
      invalidateRpaTrial();
      toast('已保存网阅区域');
    } catch (e) { toast(e.message); }
    finally {
      rpa.busy = false;
      rpa.activity = '';
      renderRpaControls();
    }
  }
  $('#btnShot').onclick = () => captureRegions(false);
  $('#btnAdjustRpa').onclick = () => captureRegions(false, true);
  $('#btnAutoRegions').onclick = () => captureRegions(true);

  $('#btnDry').onclick = async () => {
    const rpa = S.rpa;
    if (rpa.takeoverSave && !await rpa.takeoverSave) return;
    if (rpa.busy || rpa.job?.running) return;
    const question = readOnlineQuestion();
    if (!question || !rpa.answer || !rpa.capture) return;
    const isBubble = question.question_type === BUBBLE_TYPE;
    const structured = isBubble && question.bubble.answer_key;
    if (!structured && (!question.rubric || question.rubric.includes('【待填写'))) {
      if (isBubble) {
        $('#onlineBubbleRules textarea').focus();
        return toast('请按顺序填写标准答案，例如 A, B, AB, CD');
      }
      $('#onlineRubric').focus();
      return toast('请填写评分规则，并把模板中的占位内容换成实际答案和分值');
    }
    const key = rpa.options.key;
    const body = {
      capture_id: rpa.capture, answer: rpa.answer, identity: rpa.identity,
      score: rpa.score, score_points: rpa.scorePoints, key, submit: rpa.submit,
    };
    rpa.busy = true;
    rpa.activity = 'trial';
    clearTimeout(rpa.pollTimer);
    rpa.pollGeneration++;
    rpa.job = null;
    if (rpaInlineHistory) showRpaResult(false);
    rpaHistory.reset();
    $('#rpaJob').hidden = true;
    rpa.token = null;
    const previous = !$('#btnRpaResult').hidden;
    const resultNote = $('#rpaResultNote');
    const previousNote = resultNote.textContent.replace(/^本次试评失败 · /, '');
    if (previous) resultNote.textContent = '上次试评 · 本次评分中…';
    renderRpaControls();
    let result;
    try {
      await api('/api/rpa/question', { method: 'PUT', body: question });
      result = await api('/api/rpa/trial', { method: 'POST', body });
      rpa.token = result.token;
    } catch (e) {
      if (previous) resultNote.textContent = '本次试评失败 · ' + previousNote;
      toast(e.message);
    }
    finally { rpa.busy = false; rpa.activity = ''; renderRpaControls(); }
    if (!result) return;
    const note = result.mock ? '离线模拟分数，仅用于试运行'
      : `${result.speed === 'fast' ? '快速' : '标准'}档试评结果`;
    const review = rpa.options.ai_takeover ? '' : result.review ? ' · 画图题待复核'
      : result.unreadable_review ? ' · 字迹待复核' : '';
    renderRpaResult(result, note + review);
    if ($('#rpaResult').hidden) showRpaResult(true);
  };

  $('#btnRpaBatch').onclick = async () => {
    const rpa = S.rpa;
    if (rpa.takeoverSave && !await rpa.takeoverSave) return;
    const token = rpa.token;
    if (!token || rpa.busy || rpa.job?.running) return;
    const limit = rpa.options.limit_enabled ? rpa.options.limit : null;
    const wait_seconds = rpa.options.wait_seconds;
    rpa.busy = true;
    rpa.activity = 'start';
    // Keep the status card in the first measurement so the batch window doesn't shrink twice.
    setText($('#rpaJobTitle'), '正在启动批量阅卷');
    setText($('#rpaCount'), limit ? `0 / ${limit} 份` : '已确认 0 份');
    setText($('#rpaJobMessage'), '正在读取当前答卷（F8 停止）');
    setText($('#rpaJobDetail'), '已发出提交 0 份');
    $('#rpaProgressFill').style.width = '0%';
    $('#rpaProgress').hidden = !limit;
    $('#rpaJob').hidden = false;
    renderRpaControls();
    try {
      await syncRpaResultSpace(true);
      const job = await withWindowMarker('阅卷工坊提交-', (operator_marker) => api('/api/rpa/start', {
        method: 'POST', body: { token, limit, batch: true, wait_seconds, operator_marker },
      }));
      rpa.token = null;
      rpa.job = null;
      rpa.summary = false;
      renderRpaJob(job);
      pollRpaJob();
    } catch (e) {
      $('#rpaJob').hidden = true;
      invalidateRpaTrial();
      toast(e.message);
    }
    finally { rpa.busy = false; rpa.activity = ''; renderRpaControls(); }
  };

  async function batchCommand(path, body) {
    const rpa = S.rpa;
    if (rpa.commandPending || !rpa.job?.running) return;
    rpa.commandPending = true;
    clearTimeout(rpa.pollTimer);
    rpa.pollGeneration++;
    renderRpaControls();
    try {
      renderRpaJob(await api('/api/rpa/' + path, {method: 'POST', body}));
    } catch (e) { toast(e.message); }
    finally {
      rpa.commandPending = false;
      renderRpaControls();
      pollRpaJob();
    }
  }
  $('#btnRpaPause').onclick = () => {
    const job = S.rpa.job;
    if (!job?.running || job.review || job.duplicate_wait || job.report_id == null || job.pause_state === 'requested') return;
    if (job.retry_token) return batchCommand('retry/' + encodeURIComponent(job.retry_token));
    return batchCommand('pause', {report_id: job.report_id, paused: job.pause_state !== 'paused'});
  };
  $('#rpaReview').onsubmit = (event) => {
    event.preventDefault();
    const review = S.rpa.job?.review;
    if (review) return batchCommand('review', {
      token: review.token, score: $('#rpaReviewScore').valueAsNumber,
      part_scores: $('#rpaReviewParts').hidden ? null : $$('#rpaReviewParts input').map(f => f.valueAsNumber),
    });
  };
  $('#btnRpaStop').onclick = () => batchCommand('stop');
  renderRpaControls();
  pollRpaJob();
}

/* ---------------- 设置 ---------------- */

function bindModelSettings() {
  const modal = $('#settingsModal'), form = $('#settingsForm'), selector = $('#s-profile');
  const detail = $('#modelTestResult'), suggestions = $('#s-models');
  const modelFields = {
    '#s-base': ['base_url', ''], '#s-model': ['model', ''], '#s-key': ['api_key', ''],
    '#s-conc': ['concurrency', 2], '#s-timeout': ['timeout', 180], '#s-maxtok': ['max_tokens', 4096],
  };
  let profiles = [];
  let testRevision = 0;

  function clearModelTest() {
    ++testRevision;
    detail.textContent = '';
    suggestions.replaceChildren();
  }

  function showProfile() {
    const profile = profiles.find(item => item.id === selector.value);
    $('#s-profile-name').value = profile?.name || '';
    for (const [id, [key, fallback]] of Object.entries(modelFields)) {
      $(id).value = profile?.model[key] ?? fallback;
    }
    clearModelTest();
  }

  function readModel() {
    const saved = profiles.find(item => item.id === selector.value)?.model;
    const model = {temperature: saved?.temperature ?? 0.2};
    for (const [id, [key, fallback]] of Object.entries(modelFields)) {
      const input = $(id);
      model[key] = input.type === 'number' ? (input.valueAsNumber || fallback) : input.value.trim();
    }
    model.api_key ||= 'local';
    return model;
  }

  $('#btnSettings').onclick = async () => {
    try {
      const settings = await api('/api/settings');
      S.settings = settings;
      profiles = settings.model_profiles || [];
      const current = profiles.find(item => item.id === settings.active_model_profile);
      const active = {...current, id: current?.id || crypto.randomUUID(), model: settings.model};
      profiles = current ? profiles.map(item => item === current ? active : item) : [...profiles, active];
      const items = profiles.map(item => {
        const name = item.name || item.model.model || '离线模拟';
        return new Option(item === active ? name + '（使用中）' : name, item.id);
      });
      selector.replaceChildren(...items, new Option('＋ 新增模型配置', ''));
      selector.value = active.id;
      $('#s-dpi').value = settings.grading.dpi || 200;
      showProfile();
      modal.classList.add('show');
      selector.focus();
      refreshConcurrencyHint();
    } catch (e) { toast('读取模型设置失败：' + e.message); }
  };
  selector.onchange = showProfile;
  // 并发数由内嵌 Hub 的真实容量决定：超出部分只会被 Hub 拒掉，批量阅卷会失败。
  async function refreshConcurrencyHint() {
    const hint = $('#s-conc-hint');
    if (!hint) return;
    hint.textContent = '正在读取可用并发…';
    try {
      const info = await api('/api/hub/concurrency');
      if (info.source !== 'hub') {
        hint.textContent = '当前无法确定可用并发（' + (info.error || '网关不可用') + '），批量阅卷按 1 路进行。';
        return;
      }
      // 一根账号、一把 Key 都没有：还没扫码接入，容量为 0 只是“没配”，不是“只有 1 路”。
      if (info.unauthorized) {
        hint.textContent = '尚未接入模型：点「扫码接入」后会按账号实际能力自动设置并发。';
        return;
      }
      const detail = `Key 上限 ${info.key_limit} 路、账号可用 ${info.account_capacity} 路`;
      if (info.mismatch) {
        hint.textContent = `当前填写的 ${info.configured} 路超出可用范围（${detail}），批量阅卷会自动收敛到 ${info.effective} 路。`;
      } else {
        hint.textContent = `可用 ${info.effective} 路（${detail}）。`;
      }
    } catch (e) {
      hint.textContent = '';
    }
  }
  $('#btnCloseSettings').onclick = () => {
    clearModelTest();
    modal.classList.remove('show');
  };
  for (const id of ['#s-base', '#s-key']) $(id).addEventListener('input', clearModelTest);
  bindScanAuth(clearModelTest);
  $('#btnTestModel').onclick = async () => {
    const revision = ++testRevision;
    detail.textContent = '测试中…';
    try {
      const result = await api('/api/model/ping', {method: 'POST', body: readModel()});
      if (revision !== testRevision) return;
      suggestions.replaceChildren(...(result.models || []).map(name => new Option(name)));
      detail.textContent = (result.ok ? '✓ ' : '✕ ') + result.detail;
    } catch (e) {
      if (revision === testRevision) detail.textContent = '连接失败：' + e.message;
    }
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    const model = readModel();
    const id = selector.value || crypto.randomUUID();
    const profile = {id, name: $('#s-profile-name').value.trim(), model};
    const saved = profiles.some(item => item.id === id)
      ? profiles.map(item => item.id === id ? profile : item)
      : [...profiles, profile];
    const modelChanged = Object.entries(model).some(([key, value]) => value !== S.settings.model[key]);
    form.inert = true;
    try {
      S.settings = await api('/api/settings', {
        method: 'POST',
        body: {model, model_profiles: saved, active_model_profile: id,
          grading: {dpi: $('#s-dpi').valueAsNumber || 200}},
      });
      if (modelChanged && S.rpa.token) invalidateRpaTrial();
      modal.classList.remove('show');
      refreshModelPill();
      toast('正在使用' + (model.base_url ? '「' + (profile.name || model.model) + '」' : '离线模拟'));
    } catch (e) { toast('保存模型设置失败：' + e.message); }
    finally { form.inert = false; }
  };
}

let modelProbeRevision = 0;

/* 扫码接入 WorkBuddy：拉二维码 → 轮询授权 → 自动写入模型设置 */
function bindScanAuth(clearModelTest) {
  const modal = $('#scanModal'), qr = $('#scanQr'), status = $('#scanStatus');
  const pick = $('#scanPick'), select = $('#scanModel'), confirm = $('#btnConfirmScan');
  let timer = null, loginId = null, pending = null;

  const stop = () => {
    if (timer) { clearInterval(timer); timer = null; }
    modal.classList.remove('show');
    qr.style.display = 'none';
    pick.style.display = 'none';
    confirm.style.display = 'none';
  };

  async function poll() {
    try {
      const result = await api('/api/hub/oauth/poll', {method: 'POST', body: {login_id: loginId}});
      if (!result.done) return;
      clearInterval(timer); timer = null;
      pending = result;
      const models = result.models || [];
      if (!models.length) {
        status.textContent = '授权成功，但该账号没有支持图片的模型，无法用于阅卷。';
        return;
      }
      status.textContent = '授权成功，请选择阅卷要用的模型。';
      select.replaceChildren(...models.map(name => new Option(name)));
      pick.style.display = '';
      confirm.style.display = '';
      // 后端按「只保留最新账号」清理了旧账号时，界面上说一句，免得用户以为账号丢了
      const prune = result.account_prune || {};
      if ((prune.removed || []).length) {
        const names = prune.removed.map((a) => a.name || ('#' + a.id)).join('、');
        toast(`已按「只保留最新账号」删除旧账号：${names}`);
      } else if ((prune.disabled || []).length) {
        const names = prune.disabled.map((a) => a.name || ('#' + a.id)).join('、');
        toast(`旧账号已停用：${names}`);
      }
      confirm.onclick = () => {
        const model = select.value;
        $('#s-base').value = pending.base_url;
        $('#s-key').value = pending.key;
        $('#s-model').value = model;
        clearModelTest();
        stop();
        toast('已接入 WorkBuddy，模型：' + model);
      };
    } catch (e) {
      clearInterval(timer); timer = null;
      status.textContent = '授权失败：' + e.message;
    }
  }

  $('#btnScanAuth').onclick = async () => {
    modal.classList.add('show');
    qr.style.display = 'none';
    pick.style.display = 'none';
    confirm.style.display = 'none';
    status.textContent = '正在获取二维码…';
    try {
      const probe = await api('/api/hub/status');
      if (!probe.available) {
        status.textContent = probe.error || '内嵌网关不可用';
        return;
      }
      const data = await api('/api/hub/oauth/start', {method: 'POST', body: {}});
      loginId = data.login_id;
      qr.src = data.qr;
      qr.style.display = '';
      status.textContent = '请用 WorkBuddy 手机客户端扫码授权';
      timer = setInterval(poll, 2500);
    } catch (e) {
      status.textContent = '获取二维码失败：' + e.message;
    }
  };
  $('#btnCancelScan').onclick = stop;
}

async function refreshModelPill(quiet = false) {
  const revision = ++modelProbeRevision;
  const pill = $('#modelPill');
  const label = pill.querySelector('.model-name');
  const connection = pill.querySelector('.model-connection');
  const show = (name, state, detail = state) => {
    if (revision !== modelProbeRevision) return;
    pill.className = state === '连接正常' ? 'pill ok' : 'pill warn';
    label.textContent = name;
    connection.textContent = state;
    pill.title = name + ' · ' + detail;
    pill.setAttribute('aria-label', pill.title);
  };
  if (!quiet) show(S.settings?.model?.model || label.textContent, '检测中');
  try {
    const result = await api('/api/model/ping');
    if (result.mock) show('离线模拟模式', '连接异常', '未连接真实模型');
    else show(result.model || '模型', result.ok ? '连接正常' : '连接异常');
  } catch {
    show(label.textContent, '连接异常', '连接状态无法获取');
  }
}

/* ---------------- 工具 ---------------- */

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (m) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));
}
function formatScore(score) {
  return Number.isInteger(score) ? score.toFixed(1) : String(score);
}

function bindScoreSteppers() {
  for (const stepper of $$('.score-stepper')) {
    const field = stepper.querySelector('input');
    const format = field.hasAttribute('data-score-format') ? formatScore : String;
    const min = Number(field.min);
    const max = field.max ? Number(field.max) : Infinity;
    const increment = Number(stepper.querySelector('button').dataset.delta);
    function adjust(delta) {
      if (field.disabled || field.validity.badInput) return;
      const next = Number(((field.valueAsNumber || 0) + delta).toPrecision(15));
      if (next < min || next > max) return;
      field.value = format(next);
      field.dispatchEvent(new Event('input', { bubbles: true }));
      field.dispatchEvent(new Event('change', { bubbles: true }));
    }

    for (const button of stepper.querySelectorAll('button')) {
      button.onclick = () => adjust(Number(button.dataset.delta));
    }
    field.addEventListener('keydown', (event) => {
      if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
      event.preventDefault();
      adjust(event.key === 'ArrowUp' ? increment : -increment);
    });
    field.addEventListener('blur', () => {
      const score = field.valueAsNumber;
      if (Number.isFinite(score)) field.value = format(score);
    });
  }
}

function fmt(v) { const n = Number(v); return Number.isFinite(n) ? String(Number(n.toFixed(4))) : '—'; }

/* ---------------- 初始化 ---------------- */

let desktopLayout = null;
let pendingDesktopLayout = null;

function syncDesktopLayout(view, animate = false, expandPaper = false) {
  if (!desktopMode || document.hidden) return;
  const compact = view === 'rpa' || (view === 'report' && S.reportSource === 'online');
  const layout = compact ? 'compact' : 'wide';
  const target = expandPaper ? 'paper' : layout;
  if (pendingDesktopLayout?.target === target) return;
  if (!expandPaper && !pendingDesktopLayout && desktopLayout === layout) {
    if (view === 'rpa') syncRpaResultSpace();
    return;
  }

  // Dropping the old marker stops an animation superseded by another tab.
  if (pendingDesktopLayout?.marker) {
    document.title = document.title.replace(' · ' + pendingDesktopLayout.marker, '');
    desktopLayout = null;
  }
  const request = { target, marker: null };
  pendingDesktopLayout = request;
  document.body.classList.add('desktop-resizing');
  withWindowMarker('阅卷工坊窗口-', async (marker) => {
    if (pendingDesktopLayout !== request || document.hidden || (!expandPaper && desktopLayout === layout)) return;
    request.marker = marker;
    const paperImage = $('#pageImg');
    if (target === 'paper' && paperImage.src) await paperImage.decode().catch(() => {});
    if (pendingDesktopLayout !== request) return;
    const result = await api('/api/desktop/layout', {
      method: 'POST',
      body: {
        marker, view: target, animate,
        paper_ratio: target === 'paper' && paperImage.naturalHeight ? Math.min(30, paperImage.naturalWidth / paperImage.naturalHeight) : .70,
        viewport: compact ? {width: innerWidth, height: innerHeight, scale: devicePixelRatio} : null,
      },
    });
    if (pendingDesktopLayout === request) desktopLayout = result.resized ? layout : null;
  }).catch(() => {
    if (pendingDesktopLayout === request) desktopLayout = null;
  }).finally(() => {
    if (pendingDesktopLayout !== request) return;
    pendingDesktopLayout = null;
    document.body.classList.remove('desktop-resizing');
    requestAnimationFrame(fitCanvas);
    if (desktopLayout === 'compact' && document.body.dataset.view === 'rpa') syncRpaResultSpace();
  });
}

function switchView(button, { expandPaper = false } = {}) {
  const animate = !matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (button.classList.contains('active')) {
    if (expandPaper) syncDesktopLayout('local', animate, true);
    return;
  }
  const previous = document.body.dataset.view;
  const view = button.dataset.view;
  for (const tab of $$('.tab[data-view]')) {
    tab.classList.toggle('active', tab === button);
    if (tab === button) tab.setAttribute('aria-current', 'page');
    else tab.removeAttribute('aria-current');
  }

  $('.view.active').classList.remove('active');
  $('#view-' + view).classList.add('active');
  document.body.dataset.view = view;
  if (previous === 'rpa') syncRpaResultSpace();
  if (previous === 'rpa' || view === 'rpa') placeRpaResult();
  if (view === 'report') {
    S.onlineReport.id = null;
    S.onlineReport.page = 1;
    showReportSource(previous === 'rpa' ? 'online' : 'local');
    return;
  }
  $('#projectSidebar').hidden = view === 'rpa';
  renderQuestions();
  // The preview may have loaded while its tab was hidden, including in ordinary browsers.
  if (view === 'local') requestAnimationFrame(fitCanvas);
  syncDesktopLayout(view, animate, expandPaper || (view === 'local' && Boolean(S.project?.paper_file)));
}

function bindDeletion() {
  const dialog = $('#deleteDialog'), confirm = $('#confirmDelete');
  const cancel = $('#cancelDelete');
  cancel.onclick = () => dialog.close();
  dialog.addEventListener('cancel', event => { if (confirm.disabled) event.preventDefault(); });

  function open(questionOnly) {
    const project = S.project, q = curQ();
    if (!project || (questionOnly && !q) || S.job?.running) return;
    const title = questionOnly ? '删除题目' : '删除考试';
    $('#deleteTitle').textContent = title;
    $('#deleteDescription').textContent = questionOnly
      ? `删除「${project.name}」中的「${q.title || '第' + q.index + '题'}」及该题的批阅成绩？其他题目和答题卡会保留。`
      : `删除考试「${project.name}」及全部题目、已导入的答题卡和批阅成绩？此操作无法撤销。`;
    confirm.onclick = async () => {
      confirm.disabled = cancel.disabled = true;
      try {
        await flushSave();
        const root = '/api/projects/' + encodeURIComponent(project.id);
        await api(questionOnly ? root + '/questions/' + encodeURIComponent(q.id) : root, {method: 'DELETE'});
        const list = questionOnly ? project.questions : S.projects;
        const i = list.findIndex(item => item.id === (questionOnly ? q.id : project.id));
        const next = list[i + 1] || list[i - 1];
        await loadProjects();
        if (questionOnly) await selectProject(project.id, next?.id);
        else if (S.projects.length) await selectProject(S.projects.find(p => p.id === next?.id)?.id || S.projects[0].id);
        else {
          ++S.selectionRequest;
          clearInterval(S.pollTimer);
          Object.assign(S, {project: null, qi: 0, page: 0, selecting: false, job: null, results: [], summary: null});
          renderQuestions(); fillEditor(); renderPage(); renderExam(); renderReport();
          renderJob({done: 0, total: 0}); setBusy(false);
        }
        toast(questionOnly ? '题目已删除' : '考试已删除');
      } catch (e) { toast(e.message); }
      finally { confirm.disabled = cancel.disabled = false; dialog.close(); }
    };
    dialog.showModal();
    cancel.focus();
  }
  $('#btnDeleteQuestion').onclick = () => open(true);
  $('#btnDeleteProject').onclick = () => open(false);
}

function bindGlobal() {
  bindDeletion();
  bindReports();
  window.addEventListener('focus', () => syncDesktopLayout($('.tab.active').dataset.view));
  for (const button of $$('.tab[data-view]')) {
    button.onclick = () => switchView(button);
  }
  for (const id of ['f-grade', 'newGrade', 'onlineGrade']) {
    $('#' + id).replaceChildren(...GRADES.map((grade) => new Option(grade, grade)));
  }
  bindChoices();
  bindScoreSteppers();
  bindImport();
  $('#btnTrial').onclick = trialGrade;
  $('#btnCloseTrial').onclick = () => $('#trialDialog').close();

  $('#btnGrade').onclick = () => startGrade();
  bindSubscoreEditor();
  $('#btnRetryFailed').onclick = () => startGrade(true);
  $('#btnCancel').onclick = async () => {
    // == 停止批阅 ==
    // 后端是「协作式停止」：置一个取消标记，正在跑的题目跑完当前这道才停，
    // 所以点完不会立刻停。这里给出明确反馈，避免用户以为没生效而重复点。
    const btn = $('#btnCancel');
    btn.disabled = true;
    try {
      await api(`/api/projects/${S.project.id}/cancel`, { method: 'POST' });
      toast('已请求停止，正在结束当前这道题…');
      // 轮询几次，看到真的停了再恢复按钮
      for (let i = 0; i < 30; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        try {
          const st = await api(`/api/projects/${S.project.id}/job`);
          const job = st.job || st;
          if (!job.running) {
            toast('已停止');
            setBusy(false);
            await loadResults();
            return;
          }
        } catch (e) { /* 忽略单次查询失败 */ }
      }
      toast('停止请求已发出，但任务仍在收尾，可稍后点「刷新数据」查看');
    } catch (e) {
      toast('停止失败：' + e.message);
    } finally {
      btn.disabled = false;
    }
  };
  $('#btnRefresh').onclick = loadResults;

  $('#btnExportPdf').onclick = () => {
    if (!S.project) return;
    window.open(`/api/projects/${S.project.id}/export/pdf`, '_blank');
  };
  $('#btnExportXlsx').onclick = () => {
    if (!S.project) return;
    window.open(`/api/projects/${S.project.id}/export/xlsx`, '_blank');
  };

  bindModelSettings();
}

async function boot() {
  bindGlobal();
  bindRubricChat();
  bindImageRules();
  bindAnswerTools();
  bindBubble();
  bindEditor();
  bindCanvas();
  bindCardLayout();
  bindCardPairing();
  bindRpa();
  const tab = new URLSearchParams(location.search).get('tab');
  if (!tab || tab === 'rpa') syncDesktopLayout('rpa');
  refreshModelPill();
  window.setInterval(() => {
    if (!document.hidden) refreshModelPill(true);
  }, 30_000);
  await loadOnlineConfig();
  await loadProjects();
  if (S.projects.length) await selectProject(S.projects[0].id);
  else { renderQuestions(); fillEditor(); renderPage(); renderExam(); }
  if (tab) {
    const button = $$('.tab[data-view]').find((item) => item.dataset.view === tab);
    if (button) switchView(button);
  }
  syncDesktopLayout($('.tab.active').dataset.view);
}

boot().catch((e) => toast('启动失败：' + e.message));
