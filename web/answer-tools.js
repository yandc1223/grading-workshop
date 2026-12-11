/* 本地阅卷：试卷 / 答案解析 / AI 生成答案 三个按钮
 *
 * 用户规则：
 *   ① 上传试卷        → 保存题干文件，供 ③ 推导答案
 *   ② 上传答案解析    → 提取现成答案与评分规则（权威；用过之后 ③ 禁用）
 *   ③ AI生成答案      → 依据 ① 的试卷推导；② 用过则禁用
 */
function bindAnswerTools() {
  const examInput = document.createElement('input');
  examInput.type = 'file';
  // == 不再接受 .doc ==
  // .doc 是 Word 97-2003 二进制格式，与本机解析器不兼容；
  // 之前把它列在 accept 里，用户选中后只会得到「文件损坏」的误导提示。
  // 现在只用 .docx / .pdf / 图片，并在选中 .doc 时给出明确指引。
  examInput.accept = '.pdf,.docx,image/*';
  examInput.hidden = true;
  document.body.append(examInput);

  const answersInput = document.createElement('input');
  answersInput.type = 'file';
  answersInput.accept = '.pdf,.docx,image/*';
  answersInput.multiple = true;
  answersInput.hidden = true;
  document.body.append(answersInput);

  // .doc 的兜底提示：即使系统选择框允许「所有文件」，也要拦住
  function rejectLegacyDoc(file) {
    if (/\.doc$/i.test(file.name)) {
      toast('不支持 .doc 旧版格式。请用 Word 打开后「另存为」.docx 或 .pdf 再上传。');
      return true;
    }
    return false;
  }

  let busy = false;
  let refreshTimer = null;
  let lastKey = '';

  function setBusy(on) {
    busy = on;
    for (const id of ['#btnUploadExam', '#btnUploadAnswers']) {
      const btn = $(id);
      if (btn) btn.disabled = on || !S.project;
    }
    const aiBtn = $('#btnAiAnswers');
    if (aiBtn) aiBtn.disabled = on || aiBtn.dataset.blocked === '1';
  }

  async function refreshState() {
    const project = S.project;
    if (!project) return;
    let state = { ai_generate_enabled: false, reason: '请先选择考试项目' };
    try {
      state = await api(`/api/projects/${project.id}/answer-state`);
    } catch (e) { /* 保持默认 */ }
    const aiBtn = $('#btnAiAnswers');
    if (aiBtn) {
      aiBtn.dataset.blocked = state.ai_generate_enabled ? '0' : '1';
      aiBtn.disabled = busy || !state.ai_generate_enabled;
      aiBtn.title = state.ai_generate_enabled
        ? '依据已上传的试卷推导答案并写入评分规则（不处理选择题）'
        : (state.reason || '暂不可用');
    }
  }

  // 供 app.js 的 renderRegion 调用：renderRegion 触发很频繁，
  // 这里做 150ms 防抖 + 同项目同状态不重复请求，避免刷接口。
  window.refreshAnswerTools = function refreshAnswerTools() {
    const project = S.project;
    if (!project) return;
    const key = project.id + '|' + (project.exam_file ? '1' : '0') + '|'
              + (project.answer_source || '') + '|' + (busy ? '1' : '0');
    if (key === lastKey && refreshTimer === null) return;
    lastKey = key;
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => { refreshTimer = null; refreshState(); }, 150);
  };

  // ---- ① 上传试卷 ----
  $('#btnUploadExam').onclick = () => {
    if (busy || !S.project) return;
    examInput.value = '';
    examInput.onchange = async () => {
      const file = examInput.files?.[0];
      if (!file) return;
      if (rejectLegacyDoc(file)) { examInput.value = ''; return; }
      setBusy(true);
      const isWord = /\.docx$/i.test(file.name);
      toast(isWord ? '正在转换 Word 并上传试卷（页数多时需要几秒）…' : '正在上传试卷…');
      try {
        const form = new FormData();
        form.append('file', file);
        const res = await fetch(`/api/projects/${S.project.id}/exam`, { method: 'POST', body: form });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        toast(`试卷已上传（${data.pages} 页），可以点「③ AI生成答案并写入评分规则」`);
        // 上传试卷会改变页数与 exam_file，界面要拉最新详情
        const keepId = S.project.id;
        const keepQid = curQ()?.id;
        await loadProjects();
        await selectProject(keepId, keepQid);
        await refreshState();
      } catch (e) {
        toast('上传失败：' + e.message);
      } finally {
        setBusy(false);
      }
    };
    examInput.click();
  };

  // ---- ② 上传答案解析 ----
  $('#btnUploadAnswers').onclick = () => {
    if (busy || !S.project) return;
    if (S.project.answer_source === 'document') {
      const ok = confirm('本项目已导入过答案解析。重新导入会覆盖现有答案与评分规则，继续？');
      if (!ok) return;
    }
    answersInput.value = '';
    answersInput.onchange = async () => {
      const files = [...(answersInput.files || [])];
      if (!files.length) return;
      const legacy = files.find((f) => rejectLegacyDoc(f));
      if (legacy) { answersInput.value = ''; return; }
      setBusy(true);
      const hasWord = files.some(f => /\.docx$/i.test(f.name));
      toast(hasWord ? '正在转换 Word 并解析答案…' : '正在解析答案文档…');
      try {
        const form = new FormData();
        for (const f of files) form.append('files', f);
        const res = await fetch(`/api/projects/${S.project.id}/answers/import`, {
          method: 'POST', body: form,
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

        // == ② 也改为草稿层核对（与 ③ 一致）==
        //
        // 用户反馈：① 和 ③ 都会弹草稿核对，只有 ② 直接写入，
        // 想核对却没机会。现在 ② 解析后先弹草稿，确认后才落库。
        if (data.mode === 'draft') {
          if (!(data.drafts || []).length) {
            toast(data.notice || '没有解析出可用内容');
            return;
          }
          draftDialog(data.drafts, data, async (payloadDrafts) => {
            // 确认走独立的 JSON 接口：只传 token 与用户编辑后的草稿，
            // 不重传文件、不重新解析（实测同一文档连续解析结果会变）
            const r2 = await api(
              `/api/projects/${S.project.id}/answers/import/confirm`,
              { method: 'POST', body: { token: data.token, drafts: payloadDrafts } });
            const keepId = S.project.id;
            const keepQid = curQ()?.id;
            await loadProjects();
            await selectProject(keepId, keepQid);
            await refreshState();
            toast(`已写入 ${r2.applied?.length || 0} 道题。`);
          }, 2);
          return;
        }

        // 兼容旧响应（直接写入）
        const keepId = S.project.id;
        const keepQid = curQ()?.id;
        await loadProjects();
        await selectProject(keepId, keepQid);
        await refreshState();
        const applied = data.applied?.length || 0;
        toast(`已导入 ${applied} 道题的答案` +
              (data.missing?.length ? `，未找到第 ${data.missing.join('、')} 题` : ''));
      } catch (e) {
        toast('导入失败：' + e.message);
      } finally {
        setBusy(false);
      }
    };
    answersInput.click();
  };

  // ---- ③ AI 生成答案（两段式：草稿 -> 人工确认 -> 写入）----
  //
  // == 为什么改成两段式（2026-12-07）==
  //
  // 旧实现生成后直接覆盖正式评分规则，实测多次造成数据损坏：
  //   · Q28 被写成「各小问各0分，合计0分」
  //   · Q26 两套互相冲突的规则被拼在一起
  //   · Q27 reference 同时保存了错误的「约10%」和原卷答案 13.3%
  // 这些内容一旦写入就被用于批卷，直接产生错误分数。
  //
  // 现在后端默认只返回草稿（mode=draft），不改任何数据；
  // 由这里展示逐题差异，用户核对并勾选后才带 confirm=true 写入。

  function draftDialog(drafts, meta, onConfirm, source = 3) {
    const old = document.getElementById('aiDraftDialog');
    if (old) old.remove();

    const mx = document.createElement('div');
    mx.className = 'modal-mask';
    mx.id = 'aiDraftDialog';
    mx.style.cssText = 'position:fixed;inset:0;background:#0006;z-index:9999;'
      + 'display:flex;align-items:center;justify-content:center;';

    const box = document.createElement('div');
    box.style.cssText = 'background:#fff;border-radius:10px;width:min(1000px,94vw);'
      + 'max-height:90vh;display:flex;flex-direction:column;overflow:hidden;';

    const head = document.createElement('div');
    head.style.cssText = 'padding:14px 18px;border-bottom:1px solid #e3e6ec;'
      + 'display:flex;justify-content:space-between;align-items:center;';
    head.innerHTML = source === 2
      ? '<strong>答案解析导入 · 草稿核对</strong>'
      : '<strong>AI 生成结果 · 草稿核对</strong>';
    const closeBtn = document.createElement('button');
    closeBtn.className = 'sm ghost';
    closeBtn.textContent = '关闭';
    closeBtn.onclick = () => mx.remove();
    head.append(closeBtn);

    const body = document.createElement('div');
    body.style.cssText = 'padding:14px 18px;overflow:auto;flex:1;';

    const tip = document.createElement('div');
    tip.style.cssText = 'background:#fff8e6;border:1px solid #f0d68a;border-radius:8px;'
      + 'padding:10px 12px;margin-bottom:12px;font-size:13px;line-height:1.6;';
    tip.textContent = meta.notice
      || '以下内容尚未写入正式配置。请逐题核对后再确认。';
    body.append(tip);

    const boxes = [];
    for (const d of drafts) {
      const card = document.createElement('div');
      card.style.cssText = 'border:1px solid #e3e6ec;border-radius:8px;'
        + 'padding:10px 12px;margin-bottom:10px;';

      const srcTag = d.from_text_layer
        ? '<span style="background:#e6f4ea;color:#1e7e34;padding:1px 6px;'
          + 'border-radius:4px;font-size:12px;">文本层精确提取</span>'
        : '<span style="background:#fdecea;color:#b3261e;padding:1px 6px;'
          + 'border-radius:4px;font-size:12px;">AI 读图（可能不准）</span>';

      const pts = d.sub_points && Object.keys(d.sub_points).length
        ? Object.entries(d.sub_points)
            .map(([n, p]) => `(${n})${p}分`).join(' ')
        : '（未识别到分项分值）';

      const head2 = document.createElement('div');
      head2.style.cssText = 'display:flex;align-items:center;gap:8px;margin-bottom:8px;';
      head2.innerHTML = `<strong>第 ${d.index} 题</strong> ${srcTag}`
        + `<span style="color:#5b6472;font-size:12px;">分值 ${pts}</span>`;

      const chk = document.createElement('input');
      chk.type = 'checkbox';
      chk.checked = source === 2 ? true : (Boolean(d.points_ok) && !(d.warnings || []).length);
      chk.style.marginLeft = 'auto';
      const lbl = document.createElement('label');
      lbl.style.cssText = 'font-size:13px;display:flex;align-items:center;gap:4px;';
      lbl.append(chk, document.createTextNode('采用'));
      head2.append(lbl);
      card.append(head2);

      if ((d.warnings || []).length) {
        const warn = document.createElement('div');
        warn.style.cssText = 'background:#fdecea;color:#b3261e;border-radius:6px;'
          + 'padding:6px 10px;font-size:12px;margin-bottom:8px;line-height:1.6;';
        warn.textContent = '⚠ ' + d.warnings.join('；');
        card.append(warn);
      }

      const fieldDefs = [['题干', d.prompt, 3], ['参考答案', d.reference, 3], ['评分细则', d.rubric, 6]];
      // 选择题答案键（② 从 Word 表格读出的）也要能在草稿里核对与修改
      if (d.answer_key !== undefined) fieldDefs.push(['选择题答案', d.answer_key, 3]);
      for (const [label, val, rows] of fieldDefs) {
        const wrap = document.createElement('div');
        wrap.style.cssText = 'margin-bottom:6px;';
        const t = document.createElement('div');
        t.style.cssText = 'font-size:12px;color:#5b6472;margin-bottom:2px;';
        t.textContent = `${label}（${(val || '').length} 字）`;
        const ta = document.createElement('textarea');
        ta.value = val || '';
        ta.rows = rows;
        ta.style.cssText = 'width:100%;box-sizing:border-box;font-size:13px;'
          + 'font-family:inherit;border:1px solid #e3e6ec;border-radius:6px;padding:6px;';
        ta.dataset.field = label;
        ta.dataset.index = String(d.index);
        wrap.append(t, ta);
        card.append(wrap);
      }

      boxes.push({ index: d.index, chk });
      body.append(card);
    }

    const foot = document.createElement('div');
    foot.style.cssText = 'padding:12px 18px;border-top:1px solid #e3e6ec;'
      + 'display:flex;gap:10px;justify-content:flex-end;align-items:center;';
    const hint = document.createElement('div');
    hint.style.cssText = 'margin-right:auto;font-size:12px;color:#5b6472;';
    hint.textContent = '未勾选的题目不会被写入。';
    const cancel = document.createElement('button');
    cancel.className = 'sm outline';
    cancel.textContent = '取消（不写入）';
    cancel.onclick = () => mx.remove();
    const okBtn = document.createElement('button');
    okBtn.className = 'sm emphasis';
    okBtn.textContent = '确认写入勾选的题目';
    okBtn.onclick = async () => {
      const picked = boxes.filter((b) => b.chk.checked).map((b) => b.index);
      if (!picked.length) { toast('没有勾选任何题目'); return; }
      okBtn.disabled = true;
      try {
        // == round56：提交的是「用户核对过（甚至编辑过）的内容」==
        //
        // 旧实现只传 confirm/only，后端会**重新跑一次模型**，
        // 用户核对的是草案 A、实际写入的是重新生成的 B，核对就白做了。
        // 现在把界面上现在的文本（含用户的编辑）原样回传，
        // 后端只做完整性校验并写入，不再调用模型。
        const payloadDrafts = picked.map((idx) => {
          const get = (field) => {
            const el = body.querySelector(
              `textarea[data-index="${idx}"][data-field="${field}"]`);
            return el ? el.value : '';
          };
          return {
            index: idx,
            prompt: get('题干'),
            reference: get('参考答案'),
            rubric: get('评分细则'),
            ...(body.querySelector(`textarea[data-index="${idx}"][data-field="选择题答案"]`)
              ? { answer_key: get('选择题答案') } : {}),
          };
        });
        await onConfirm(payloadDrafts);
        mx.remove();
      } catch (e) {
        okBtn.disabled = false;
        toast('写入失败：' + e.message);
      }
    };
    foot.append(hint, cancel, okBtn);

    box.append(head, body, foot);
    mx.append(box);
    document.body.append(mx);
  }

  $('#btnAiAnswers').onclick = async () => {
    if (busy || !S.project) return;
    const ok = confirm(
      '将依据上传的试卷，生成每道题的参考答案与评分规则草案。\n\n' +
      '注意：\n' +
      '· 这次只生成草稿，不会改动现有配置\n' +
      '· 你核对并确认后才会写入\n' +
      '· 选择题依赖配图，AI 推导不可靠，会被跳过\n\n' +
      '继续？');
    if (!ok) return;
    setBusy(true);
    toast('正在提取试卷并生成草稿…');
    try {
      const data = await api(`/api/projects/${S.project.id}/answer/generate`, {
        method: 'POST', body: {},
      });

      if (data.mode === 'draft') {
        if (!(data.drafts || []).length) {
          let why = data.note || '没有生成任何草稿';
          if (data.missing?.length) why += `（未覆盖第 ${data.missing.join('、')} 题）`;
          toast(why);
          return;
        }
        draftDialog(data.drafts, data, async (payloadDrafts) => {
          // 回传用户核对/编辑后的确切内容，后端只校验并写入，不再调模型
          const r = await api(`/api/projects/${S.project.id}/answer/generate`, {
            method: 'POST',
            body: { confirm: true, drafts: payloadDrafts },
          });
          // == 必须用 selectProject 重新拉详情，不能只 loadProjects ==
          //
          // 实测问题（用户反馈 2026-12-07）：点 ③ 写入成功、提示也弹了，
          // 但题干/参考答案/评分规则在界面上仍是空的，**必须刷新页面**才出现。
          //
          // 根因：loadProjects() 只更新项目列表（S.projects），
          // 不更新当前项目的详情（S.project）；而 renderQuestions/fillEditor
          // 读的是 S.project，所以显示的还是写入前的旧数据。
          // selectProject(id) 才会 api(`/api/projects/${id}`) 拉取最新详情。
          const keepId = S.project.id;
          const keepQid = curQ()?.id;
          await loadProjects();
          await selectProject(keepId, keepQid);
          await refreshState();
          toast(r.notice || `已写入 ${r.applied?.length || 0} 道题。`);
        });
        return;
      }

      // 兼容旧响应（直接写入）
      await loadProjects();
      renderQuestions();
      fillEditor();
      await refreshState();
      toast(`已为 ${data.applied?.length || 0} 道题生成答案。请核对后再批改。`);
    } catch (e) {
      toast('生成失败：' + e.message);
    } finally {
      setBusy(false);
    }
  };
}
