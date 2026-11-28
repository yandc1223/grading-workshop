const byId = (id) => document.getElementById(id);
const owner = window.opener || (window.parent !== window ? window.parent : null);
const id = new URLSearchParams(location.search).get('session');
const messages = [];
const defaultStatus = '对话使用阅卷工坊当前配置的模型。';
let context = null;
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
  byId('chatReview').disabled = disabled || !(keyMode() ? context.answer_key : context?.rubric);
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
  button.onclick = () => {
    if (pendingApply) return;
    if (!owner || owner.closed) {
      byId('chatStatus').textContent = '主窗口已关闭，请从题目设置重新打开助手。';
      return;
    }
    pendingApply = { button, text };
    button.disabled = true;
    tellOwner('apply', { draft: text });
  };
  card.append(title, body, button);
  byId('chatMessages').append(card);
  scrollToLatest();
}

window.addEventListener('message', (event) => {
  const data = event.data;
  if (event.origin !== location.origin || event.source !== owner || data?.feature !== 'rubric-chat'
      || data.session !== id) return;
  if (data.type === 'context' && !context) {
    context = data.context;
    if (keyMode()) {
      document.title = '阅卷工坊 · 标准答案助手';
      document.querySelector('.chat-head h1').textContent = '标准答案助手';
      byId('chatReview').textContent = '检查当前答案';
      document.querySelector('.chat-input-label').textContent = '输入原题和选项，或粘贴教师答案';
    }
    byId('chatTopic').textContent =
      `${context.mode} · ${context.grade} ${context.subject} · ${context.question_type} · ${context.sub_count} 小题 · 满分 ${context.full_score} 分 · 步长 ${context.step} 分`;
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
      if (keyMode()) context.answer_key = text;
      else context.rubric = text;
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
    if (data.draft) appendDraft(data.draft);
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

