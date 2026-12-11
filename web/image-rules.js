function bindImageRules() {
  const dialog = $('#imageRulesDialog'), error = $('#imageStatus');
  const cards = [...dialog.querySelectorAll('[data-role]')];
  const status = $('#materialImportStatus');
  const submitButton = $('#submitMaterials'), draftButton = $('#draftMaterials');
  let scope, activeRole, slots, busy = false, questionKey, hasSavedMaterials = false, choice = false;
  let needsCheck = false;

  function current() {
    const online = scope === 'online';
    if (document.body.dataset.view !== (online ? 'rpa' : 'local')) return null;
    if (online ? S.rpa.busy || S.rpa.job?.running : S.job?.running) return null;
    const q = online ? readOnlineQuestion() : curQ();
    if (!q) return null;
    const project = online ? q : S.project;
    return {
      key: online ? onlineQuestionVersion : project.id + '/' + q.id,
      context: rubricChatContext(online ? '网阅' : '本地阅卷',
        {...q, question_type:q.question_type || project.question_type}, project.grade, project.subject),
    };
  }

  function renderAiSplit() {
    const view = $('#aiSplitView');
    if (!view) return;
    // 只在「本地阅卷」且题目已有题干或参考答案时展示
    const q = scope === 'online' ? null : curQ();
    const project = S.project;
    if (!q || !project) { view.hidden = true; return; }
    const hasPrompt = Boolean((q.prompt || '').trim());
    const hasRef = Boolean((q.reference || '').trim());
    if (!hasPrompt && !hasRef) { view.hidden = true; return; }

    view.hidden = false;
    const source = project.answer_source === 'ai'
      ? '来源：AI 依据上传的试卷生成 · 请核对'
      : project.answer_source === 'document'
        ? '来源：上传的答案解析文档'
        : '来源：手动填写';
    $('#aiSplitSource').textContent = source;
    $('#aiSplitPrompt').value = (q.prompt || '').trim();
    $('#aiSplitRef').value = (q.reference || '').trim();
    $('#aiSplitHint').textContent = project.answer_source === 'ai'
      ? '以上内容由 AI 依据试卷推导，务必核对后再用于批改。需要修改请直接编辑右侧字段。'
      : '以上内容来自已导入的题干与答案，此处只读。需要修改请直接编辑右侧字段。';
  }

  function render() {
    $('#imageClose').disabled = busy;
    renderAiSplit();
    const pendingImages = pendingRoles().length > 0;
    submitButton.disabled = busy || !pendingImages;
    draftButton.disabled = busy || !(pendingImages || hasSavedMaterials);
    for (const card of cards) {
      const slot = slots[card.dataset.role];
      card.hidden = !slot;
      if (!slot) continue;
      card.querySelector('.material-state').textContent = slot.saved ? '✓ 已提交' : slot.pending ? '提交中…' : '';
      for (const button of card.querySelectorAll('[data-action]')) {
        button.disabled = busy || slot.photos.length >= 3;
      }
      const thumbs = card.querySelector('.material-thumbs');
      thumbs.replaceChildren(...slot.photos.map((src, index) => {
        const remove = document.createElement('button'), img = new Image();
        remove.type = 'button';
        remove.title = remove.ariaLabel = '移除第 ' + (index+1) + ' 张图片';
        remove.disabled = busy;
        img.src = src;
        img.alt = '';
        remove.append(img);
        remove.onclick = () => { slot.photos.splice(index,1); slot.saved = false; setStatus(''); render(); };
        return remove;
      }));
    }
  }

  function pendingRoles() {
    return Object.keys(slots).filter(role => slots[role].photos.length && !slots[role].saved);
  }

  function setStatus(message) {
    status.textContent = message;
    status.hidden = !message;
  }

  async function run(action) {
    if (busy) return;
    busy = true;
    error.hidden = true;
    render();
    try { await action(); }
    catch (e) { error.hidden = false; error.textContent = e.message || '操作失败，请重试'; }
    finally { busy = false; render(); }
  }

  async function asPhoto(url) {
    const image = new Image();
    image.src = url;
    try { await image.decode(); } catch { throw Error('图片无法打开，请重新选择'); }
    const ratio = Math.min(1, 2400 / Math.max(image.naturalWidth, image.naturalHeight));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(image.naturalWidth * ratio));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * ratio));
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff'; ctx.fillRect(0,0,canvas.width,canvas.height);
    ctx.drawImage(image,0,0,canvas.width,canvas.height);
    return canvas.toDataURL('image/jpeg',.90);
  }
  function addFiles(role, files) {
    return run(async () => {
      const slot = slots[role];
      if (!slot) return;
      if (slot.photos.length + files.length > 3) throw Error('每栏最多添加 3 张图片');
      const photos = [];
      for (const file of files) {
        if (file.size > 40 * 1024 * 1024) throw Error('图片超过 40 MB，请截取本题');
        const url = URL.createObjectURL(file);
        try { photos.push(await asPhoto(url)); } finally { URL.revokeObjectURL(url); }
      }
      slot.photos.push(...photos);
      slot.saved = false;
      setStatus('');
    });
  }

  function localTarget() {
    if (current()?.key !== questionKey) throw Error('当前题目已变更，请重新打开导入窗口');
    return {project_id:S.project.id, question_id:curQ().id};
  }

  function applyLocalQuestion({question, grade, subject}) {
    localTarget();
    Object.assign(curQ(), question);
    Object.assign(S.project, {grade, subject});
    const entry = S.projects.find(p => p.id === S.project.id);
    if (entry) Object.assign(entry, {grade, subject});
    fillEditor();
    renderQuestions();
    renderExam();
  }

  function getOnlineQuestion() {
    if (current()?.key !== questionKey) throw Error('当前题目已变更，请重新打开导入窗口');
    return readOnlineQuestion();
  }

  async function saveOnlineQuestion(previous, next) {
    if (JSON.stringify(getOnlineQuestion()) !== JSON.stringify(previous)) {
      throw Error('题目设置已变更，请重新提交');
    }
    const saved = await saveOnlineEdits(next);
    if (current()?.key !== questionKey) throw Error('当前题目已变更，请重新打开截图导入');
    fillOnlineQuestion(saved);
    invalidateRpaTrial();
    return saved;
  }

  async function importMaterials() {
    const roles = pendingRoles();
    if (!roles.length) return;
    for (const role of roles) slots[role].pending = true;
    setStatus('');
    render();
    try {
      const pickPhotos = role => roles.includes(role) ? slots[role].photos : [];
      const images = {
        prompt_images:pickPhotos('prompt'), answer_images:pickPhotos('answer'),
      };
      let settings;
      if (scope === 'local') {
        await flushSave();
        const saved = await api('/api/rubric/images/local', {method:'POST', body:{...localTarget(), ...images}});
        applyLocalQuestion(saved);
        settings = saved.settings;
      } else {
        settings = await importOnlineMaterials(images);
      }
      for (const role of roles) slots[role].saved = true;
      needsCheck = !choice && (settings.sub_count == null || settings.full_score == null);
      hasSavedMaterials = true;
      if (roles.includes('prompt')) {
        const labels = {grade:'年级', subject:'科目', question_type:'题型', sub_count:'小题数', full_score:'满分', step:'分度值'};
        const fields = Object.keys(settings).map(key => labels[key]);
        setStatus(fields.length ? '已填写题目设置 · ' + fields.join('、') : '题目设置沿用当前值');
      }
    } finally {
      for (const role of roles) slots[role].pending = false;
      render();
    }
  }

  async function importOnlineMaterials(images) {
    const previous = getOnlineQuestion();
    const {materials, settings} = await api('/api/rubric/images/online', {method:'POST', body:{
      context:rubricChatContext('网阅', previous, previous.grade, previous.subject), ...images,
    }});
    const {answer_key, ...textMaterials} = materials;
    const next = {...previous, ...textMaterials, ...settings, bubble:{...previous.bubble}};
    if (!choice && settings.step == null) next.step = 1;
    if (answer_key !== undefined) next.bubble.answer_key = answer_key;
    if (next.step > next.full_score) {
      delete settings.step;
      next.step = previous.step;
    }
    next.step = Math.min(next.step, next.full_score);
    if (next.sub_count !== previous.sub_count) next.bubble.answer_key = '';
    if (next.sub_count !== previous.sub_count || next.full_score !== previous.full_score) next.bubble.weights = '';
    await saveOnlineQuestion(previous, next);
    if (next.step !== previous.step) settings.step = next.step;
    return settings;
  }

  async function draftOnline() {
    const q = getOnlineQuestion();
    const context = rubricChatContext('网阅', q, q.grade, q.subject);
    const result = await api('/api/rubric/chat', {method:'POST', body:{context, from_materials:true, messages:[
      {role:'user', content:'请按当前题型，根据题干与参考答案起草可直接用于阅卷的完整规则。以本次参考答案中的给分要求为准。'},
    ]}});
    if (!result.draft?.trim()) throw Error(result.reply || '资料不足，未能起草评分规则');
    const next = q.question_type === BUBBLE_TYPE
      ? {...q, bubble:{...q.bubble, answer_key:result.draft}}
      : {...q, rubric:result.draft};
    await saveOnlineQuestion(q, next);
    return q.question_type;
  }

  // == 2026-12-11 新增（用户要求）==
  //
  // 用户原话：「在截图导入中，提交截图后，全部显示小题数，满分，分度值的核对框」。
  //
  // 原来的行为：只有点「起草评分规则」才会弹 materialCheck 核对框
  // （见 draftButton.onclick 里那段），而且只在 needsCheck 为真时弹。
  // 而点「提交题干和答案」时**完全不弹**，用户看不到识别出来的
  // 小题数/满分/分度值，直接就进了下一步。
  //
  // 现在抽成一个函数，两个入口都调用：
  //   · 提交题干和答案后 -> 弹核对框（让用户先确认这三个值）
  //   · 起草评分规则前 -> 如果还没核对过，也弹
  //
  // 返回值：'ok' 表示用户确认（并已写入），'' 表示用户取消。
  async function checkSettings({force = false} = {}) {
    // choice（选择题）不需要分度值，跳过
    if (choice) return 'ok';
    // 只在「还没核对过」或强制时才弹
    if (!force && !needsCheck) return 'ok';

    // == 2026-12-11 修正：不要依赖 current() ==
    //
    // 原来用 `const ctx = current()?.context`，但 current() 在
    // 「批阅正在运行」或「视图已切换」时会返回 null（见它开头的守卫），
    // 于是核对框直接不弹、用户什么都看不到 —— 表现为「点了没反应」。
    //
    // 现在改为直接从当前题目取三个值：
    //   · 在线（网阅）-> readOnlineQuestion()
    //   · 本地阅卷   -> curQ()
    // 这样即使 current() 为 null，核对框照样能弹出来。
    let src = null;
    try {
      src = scope === 'online' ? readOnlineQuestion() : curQ();
    } catch { src = null; }
    if (!src) {
      setStatus('无法读取当前题目设置，请关闭窗口后重新打开截图导入');
      return '';
    }

    const check = $('#materialCheck');
    $('#checkCount').value = src.sub_count ?? '';
    $('#checkFull').value = src.full_score ?? '';
    $('#checkStep').value = src.step ?? '';
    const limitStep = () => {
      // 分度值不能大于满分
      const full = $('#checkFull').valueAsNumber;
      if (Number.isFinite(full) && full > 0) $('#checkStep').max = full;
    };
    $('#checkFull').oninput = limitStep;
    limitStep();
    check.returnValue = '';
    const closed = new Promise(resolve => check.addEventListener('close', resolve, {once:true}));
    check.showModal();
    await closed;
    if (check.returnValue !== 'ok') return '';

    const values = {sub_count:$('#checkCount').valueAsNumber,
                    full_score:$('#checkFull').valueAsNumber,
                    step:$('#checkStep').valueAsNumber};
    if (scope === 'online') {
      const q = getOnlineQuestion();
      await saveOnlineQuestion(q, {...q, ...values});
    } else {
      localTarget();
      Object.assign(curQ(), values);
      fillEditor();
      renderQuestions();
      saveProject();
      await flushSave();
    }
    needsCheck = false;
    return 'ok';
  }

  submitButton.onclick = () => run(async () => {
    await importMaterials();
    // 提交截图后立即让用户核对识别出来的三个关键值
    if (!choice && pendingRoles().length === 0) {
      const r = await checkSettings({ force: true });
      if (r === 'ok') setStatus('已核对题目设置，可以继续起草评分规则');
    }
  });
  draftButton.onclick = () => run(async () => {
    // == 2026-12-11 按用户要求：点「提交并生成评分规则」后**必须**弹核对框 ==
    //
    // 用户原话：「点这个提交并生成评分规则后，要提示核对框」。
    //
    // 原来这里调 checkSettings() 不带 force，而它内部是
    // `if (!force && !needsCheck) return 'ok'` —— 只要之前核对过一次，
    // 之后再点就不弹了，用户看不到识别出来的小题数/满分/分度值。
    //
    // 现在每次都 force:true，确保每次提交都能核对这三个值。
    // 这一步很关键：这三个值错了，后面整批评分都是错的。
    await importMaterials();
    const r = await checkSettings({ force: true });
    if (r !== 'ok') return;              // 用户取消核对 -> 不继续起草
    setStatus('正在起草评分规则…');
    try {
      let type;
      if (scope === 'local') {
        await flushSave();
        const saved = await api('/api/rubric/images/local/draft', {method:'POST', body:localTarget()});
        applyLocalQuestion(saved);
        type = saved.question.question_type || S.project.question_type;
      } else {
        type = await draftOnline();
      }
      setStatus(type === BUBBLE_TYPE ? '✓ 已写入标准答案' : '✓ 已写入评分规则');
    } catch (e) {
      setStatus('');
      throw e;
    }
  });

  for (const card of cards) {
    const role = card.dataset.role, input = card.querySelector('input[type=file]');
    card.onfocusin = card.onpointerdown = () => { if (slots?.[role]) activeRole = role; };
    card.querySelector('[data-action=file]').onclick = () => input.click();
    input.onchange = () => { const list = [...input.files]; input.value = ''; if (list.length) addFiles(role,list); };
    card.querySelector('[data-action=shot]').onclick = () => run(async () => {
      if (!slots[role]) return;
      const result = await withWindowMarker('阅卷工坊框选-', marker =>
        api('/api/rpa/capture',{method:'POST',body:{marker,material:true}}));
      if (result.image) {
        slots[role].photos.push(await asPhoto(result.image));
        slots[role].saved = false;
        setStatus('');
      }
    });
  }
  for (const mode of ['local','online']) {
    $('#' + mode + 'ImageRules').onclick = () => {
      scope = mode;
      const state = current();
      if (!state) return;
      questionKey = state.key;
      choice = ['选择题', BUBBLE_TYPE].includes(state.context.question_type);
      needsCheck = false;
      slots = {answer:{photos:[],saved:false}};
      if (!choice) slots = {prompt:{photos:[],saved:false}, ...slots};
      hasSavedMaterials = Boolean(state.context.prompt || state.context.reference || state.context.answer_key);
      activeRole = choice ? 'answer' : 'prompt';
      $('#imageRulesTitle').textContent = choice ? '导入答案' : '截图导入';
      submitButton.textContent = choice ? '识别并填入答案' : '提交题干和答案';
      submitButton.hidden = !choice;
      draftButton.hidden = choice;
      error.hidden = true;
      setStatus('');
      render();
      dialog.showModal();
    };
  }
  dialog.addEventListener('paste', e => {
    const files = [...e.clipboardData.files].filter(f => f.type.startsWith('image/'));
    if (slots?.[activeRole] && files.length) { e.preventDefault(); addFiles(activeRole,files); }
  });
  $('#imageClose').onclick = () => dialog.close();
  dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
  dialog.onclose = () => { slots = null; for (const card of cards) card.querySelector('.material-thumbs').replaceChildren(); };
}
