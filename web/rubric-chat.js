const byId = (id) => document.getElementById(id);
const owner = window.opener || (window.parent !== window ? window.parent : null);
const id = new URLSearchParams(location.search).get('session');
const messages = [];
const defaultStatus = '对话使用阅卷工坊当前配置的模型。';
let context = null;
// == 2026-12-11：本窗口内已知的最新规则/答案 ==
//
// 与 context 分开维护：context 是「主窗口当前的值」，
// currentRule 是「对话里已经产出的最新值」。
// 两者在「填入成功」后对齐，但填入之前 currentRule 可能更新。
const currentRule = { rubric: '', answer_key: '' };
let busy = false;
let pendingApply = null;
const keyMode = () => context?.question_type === '选择题（填涂型）';
const draftName = () => keyMode() ? '标准答案' : '评分规则';

function tellOwner(type, data = {}) {
  if (owner && id) owner.postMessage({ feature: 'rubric-chat', session: id, type, ...data }, location.origin);
}

function scrollToLatest() {
  const list = byId('chatMessages');
  list.scrollTop = list.scrollHeight;
}

function appendMessage(kind, text) {
  const message = document.createElement('div');
  message.className = 'chat-message ' + kind;
  message.textContent = text;
  byId('chatMessages').append(message);
  scrollToLatest();
}

function renderControls() {
  const disabled = !context || busy;
  byId('chatInput').disabled = disabled;
  byId('chatDraft').disabled = disabled;
  // 「检查当前规则」：只要有内容（主窗口带来的或对话里产出的）就能点
  byId('chatReview').disabled = disabled || !(keyMode()
    ? (currentRule.answer_key || context?.answer_key)
    : (currentRule.rubric || context?.rubric));
  byId('chatSend').disabled = disabled || !byId('chatInput').value.trim();
}

function appendDraft(text) {
  const card = document.createElement('article');
  card.className = 'chat-card';
  const title = document.createElement('h2');
  title.textContent = draftName() + '草稿';
  const body = document.createElement('p');
  body.textContent = text;
  const button = document.createElement('button');
  button.className = 'sm primary';
  button.type = 'button';
  button.textContent = '填入' + draftName();
  button.onclick = () => applyText(button, text);
  card.append(title, body, button);
  byId('chatMessages').append(card);
  scrollToLatest();
}

// == 2026-12-11 新增（用户要求：每一步修改后都显示「填入评分规则」按钮）==
//
// 用户原话：「在修改评分规则情况下，评分规则助手界面里每一步修改后都显示
//   填入评分规则按钮」。
//
// 原来的问题：只有模型返回了 data.draft 才 appendDraft，才有按钮。
// 而当用户说「把第(2)题改成 4 分」「检查一下」这类**修改/确认**指令时，
// 模型往往只回一段文字说明、不带 draft 字段，于是这一步没有按钮，
// 用户得再发一句「给我完整规则」才能拿到可填入的内容。
//
// 现在改为：**每条助手回复都带一个填入按钮**。
//   · 有 draft -> 填入 draft（最新规则）
//   · 没有 draft -> 填入「当前已知的最新规则」：
//       优先用上一条 draft，其次用 context 里原有的 rubric
//   这样用户在任何一步都能直接把当前状态填进主窗口，
//   不必再多轮对话去凑一个 draft。
function latestRuleText() {
  if (!context) return '';
  // currentRule 是本窗口内「已知的最新规则」：
  //   · 初始值来自主窗口传来的 context
  //   · 每次模型返回 draft 就更新它
  //   · 用户点「填入」成功后也更新（与主窗口保持一致）
  // 用单独变量而不是直接读 context，是因为 context 只在
  // 「填入成功」时才同步；而用户可能在填入之前就想要最新草稿。
  if (keyMode()) return currentRule.answer_key || '';
  return currentRule.rubric || '';
}

function appendFillable(text) {
  // text 为要填入的内容；为空时按钮禁用并说明原因
  const card = document.createElement('article');
  card.className = 'chat-card';
  const title = document.createElement('h2');
  title.textContent = draftName();
  const body = document.createElement('p');
  body.textContent = text || '（当前还没有可填入的内容）';
  const button = document.createElement('button');
  button.className = 'sm primary';
  button.type = 'button';
  button.textContent = '填入' + draftName();
  if (!text) {
    button.disabled = true;
  } else {
    button.onclick = () => applyText(button, text);
  }
  card.append(title, body, button);
  byId('chatMessages').append(card);
  scrollToLatest();
}

function applyText(button, text) {
  if (pendingApply) return;
  if (!owner || owner.closed) {
    byId('chatStatus').textContent = '主窗口已关闭，请从题目设置重新打开助手。';
    return;
  }
  pendingApply = { button, text };
  button.disabled = true;
  tellOwner('apply', { draft: text });
}

window.addEventListener('message', (event) => {
  const data = event.data;
  if (event.origin !== location.origin || event.source !== owner || data?.feature !== 'rubric-chat'
      || data.session !== id) return;
  if (data.type === 'context' && !context) {
    context = data.context;
    // 初始化 currentRule（对话里「已知的最新值」的起点）
    currentRule.rubric = context.rubric || '';
    currentRule.answer_key = context.answer_key || '';
    if (keyMode()) {
      document.title = '阅卷工坊 · 标准答案助手';
      document.querySelector('.chat-head h1').textContent = '标准答案助手';
      byId('chatReview').textContent = '检查当前答案';
      document.querySelector('.chat-input-label').textContent = '输入原题和选项，或粘贴教师答案';
    }
    byId('chatTopic').textContent =
      `${context.mode} · ${context.grade} ${context.subject} · ${context.question_type} · ${context.sub_count} 小题 · 满分 ${context.full_score} 分 · 分度值 ${context.step}`;
    appendMessage('assistant', keyMode() ? '可以把教师答案发给我整理，也可以提供完整原题和选项让我拟答。核对后，点「填入标准答案」。' : context.reference || context.prompt
      ? '我已读取当前题目信息。可以按现有资料起草，也可以先告诉我各小题的分值和给分要求。'
      : '我已读取当前题目设置。请发一下题干或参考答案，以及每个小题或得分点各值几分。也可以发已有规则，我们一起改。');
    renderControls();
    byId('chatInput').focus();
  } else if (data.type === 'applied' && pendingApply) {
    const {button, text} = pendingApply;
    pendingApply = null;
    button.disabled = false;
    if (data.ok) {
      // 填入成功后，主窗口与本地都更新为这份内容
      if (keyMode()) { context.answer_key = text; currentRule.answer_key = text; }
      else { context.rubric = text; currentRule.rubric = text; }
      button.textContent = '已填入，可再次填入';
      byId('chatStatus').textContent = '草稿已填入主窗口，可以继续编辑。';
    } else {
      byId('chatStatus').textContent = data.error;
    }
    renderControls();
  }
});

async function send(content) {
  if (busy || !context || !content) return;
  busy = true;
  appendMessage('user', content);
  byId('chatInput').value = '';
  byId('chatStatus').textContent = 'AI 正在回复…';
  renderControls();
  const turn = { role: 'user', content };
  try {
    const response = await fetch('/api/rubric/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ context, messages: [...messages, turn].slice(-21) }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请检查题目设置后重试');
    appendMessage('assistant', data.reply);
    // == 2026-12-11 按用户要求：**每一步**都给「填入」按钮 ==
    //
    // 原来只有 data.draft 存在时才 appendDraft（才带按钮）。
    // 用户反馈：修改过程中很多步（例如「把第2小题改成4分」「检查一下」）
    // 模型只回文字、不带 draft，那一步就没有按钮，无法直接填入。
    //
    // 现在改为：只要有草稿就显示草稿（带按钮），
    // 没有草稿也显示一个「当前规则」（带按钮），内容取最新的已知规则。
    // 这样任何一步都能一键填入主窗口。
    if (data.draft) {
      appendDraft(data.draft);
      // 记录为最新规则，供后续没有 draft 的步骤复用
      // 注意：要同时更新 currentRule（本窗口的最新值），
      // 不能只更新 context（那是「主窗口当前值」，只在填入后同步）。
      if (keyMode()) {
        context.answer_key = data.draft;
        currentRule.answer_key = data.draft;
      } else {
        context.rubric = data.draft;
        currentRule.rubric = data.draft;
      }
    } else {
      appendFillable(latestRuleText());
    }
    const answer = data.draft ? `${data.reply}\n\n${draftName()}草稿\n${data.draft}` : data.reply;
    messages.push(turn, { role: 'assistant', content: answer.slice(0, 32000) });
    byId('chatStatus').textContent = defaultStatus;
  } catch (e) {
    byId('chatInput').value = content;
    appendMessage('notice', e.message || '模型未能回复，请重试。');
    byId('chatStatus').textContent = '消息已留在输入框，可以重试。';
  } finally {
    busy = false;
    renderControls();
    byId('chatInput').focus();
  }
}

byId('chatForm').onsubmit = (event) => {
  event.preventDefault();
  send(byId('chatInput').value.trim());
};
byId('chatInput').addEventListener('input', renderControls);
byId('chatInput').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    byId('chatForm').requestSubmit();
  }
});
byId('chatDraft').onclick = () => send('请根据当前题目信息和已有材料起草' + draftName() + '。');
byId('chatReview').onclick = () => send('请检查当前' + draftName() + '，指出具体问题和需要确认的内容。');
byId('chatClose').onclick = () => {
  tellOwner('close');
  if (window.opener) window.close();
};

if (owner && id) tellOwner('ready');
else byId('chatTopic').textContent = '请从阅卷工坊的「起草评分规则」打开此窗口。';

