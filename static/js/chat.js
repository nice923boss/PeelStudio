// AI chat: type what you want, the assistant picks operations from the catalogue and runs them.
import * as api from './api.js';
import { state, on } from './state.js';
import { $, h, clear, button, toast, fmtTime, confirmBox } from './ui.js';
import { track, refresh, openProject, jumpHistory } from './core.js';

const CHIPS = ['把背景去掉', '拆成圖層', '把圖裡的字列出來', '改成黃昏的光線', '做成貼紙', '匯出 4K', '你可以做什麼？'];

let messages = [];
let pending = null; // { text, note } while a turn is running
let log;
let input;

const visible = () => !$('#chat').hidden;

function links(m) {
  const urls = m.urls || [];
  if (!urls.length) return null;
  return h('div', { class: 'links' }, urls.map((u, i) => h('a', { href: u, download: '', text: `下載 ${String((m.files || [])[i] || '檔案').split(/[\\/]/).pop()}` })));
}

function undoLink(m, last) {
  if (!last || m.cursor_before === null || m.cursor_before === undefined || m.cursor_before === m.cursor_after) return null;
  if (!state.doc || state.doc.cursor !== m.cursor_after) return null;
  return h('div', { class: 'links' }, h('a', { href: '#', text: '復原這一輪的修改',
    onclick: async (e) => { e.preventDefault(); await jumpHistory(m.cursor_before); draw(); } }));
}

function bubble(m, last) {
  if (m.role === 'user') return h('div', { class: 'msg user', title: fmtTime(m.time), text: m.text });
  return h('div', { class: 'msg assistant', title: fmtTime(m.time) },
    m.reply && h('div', { text: m.reply }),
    (m.actions || []).map((a) => h('div', { class: `act${a.ok ? '' : ' fail'}` },
      h('b', { text: `${a.ok ? '✓' : '✗'} ${a.title || a.op}` }), a.message ? `：${a.message}` : '')),
    links(m),
    m.error && h('div', { class: 'err', text: m.error }),
    m.cancelled && h('div', { class: 'err', text: '這一輪已取消' }),
    undoLink(m, last));
}

function draw() {
  if (!log) return;
  clear(log);
  if (!state.pid) {
    log.append(h('div', { class: 'empty', text: '先開啟圖片或建立專案，就能用打字的方式修圖。' }));
    return;
  }
  if (!messages.length && !pending) {
    log.append(h('div', { class: 'empty', text: '直接說想要的結果，例如「把茶杯換成玻璃材質」、「把 OPEN 改成 CLOSED」、「做一張 16:9 的夜市小吃海報」。助理會自己選操作並執行，每一步都能復原。' }));
  }
  const lastAssistant = messages.map((m) => m.role).lastIndexOf('assistant');
  messages.forEach((m, i) => log.append(bubble(m, i === lastAssistant)));
  if (pending) {
    log.append(h('div', { class: 'msg user', text: pending.text }));
    pending.note = h('div', { class: 'msg assistant pending', text: '助理思考中…' });
    log.append(pending.note);
  }
  log.scrollTop = log.scrollHeight;
}

async function load() {
  messages = [];
  if (state.pid) {
    try {
      messages = (await api.get(`/api/p/${state.pid}/chat`)).messages || [];
    } catch (e) {
      toast(e.message, 'error');
    }
  }
  draw();
}

async function send(text) {
  const said = String(text || '').trim();
  if (!said) return;
  if (!state.pid) { toast('請先開啟圖片或建立專案', 'warn'); return; }
  if (state.busy) { toast('目前有工作在進行，請等它完成', 'warn'); return; }
  const pid = state.pid;
  input.value = '';
  pending = { text: said, note: null };
  draw();
  let reply = null;
  try {
    const job = await track('AI 助理', false, () => api.post(`/api/p/${pid}/chat?wait=0`, { text: said, layer: state.active }));
    reply = job && job.result;
  } catch (e) {
    toast(e.status === 409 ? '已取消' : e.message, e.status === 409 ? 'warn' : 'error');
  }
  pending = null;
  if (reply && reply.project && reply.project !== pid) {
    await openProject(reply.project).catch((e) => toast(e.message, 'error'));
    toast('結果在新專案，已切換過去', 'ok');
  } else {
    await refresh().catch(() => {});
    await load();
  }
  input.focus();
}

async function wipe() {
  if (!state.pid || !messages.length) return;
  if (!(await confirmBox('清除這個專案的對話紀錄？圖片與圖層不會受影響。', '清除'))) return;
  try {
    await api.del(`/api/p/${state.pid}/chat`);
    await load();
  } catch (e) {
    toast(e.message, 'error');
  }
}

export function toggleChat(show) {
  const box = $('#chat');
  box.hidden = show === undefined ? !box.hidden : !show;
  $('#btn-chat').classList.toggle('on', !box.hidden);
  localStorage.setItem('peel.chat', box.hidden ? '0' : '1');
  if (!box.hidden) { draw(); input.focus(); }
}

export function initChat() {
  const box = $('#chat');
  log = h('div', { id: 'chat-log' });
  input = h('textarea', { rows: 3, placeholder: '輸入想要的修改，Enter 送出，Shift+Enter 換行',
    onkeydown: (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(input.value); }
    } });
  box.append(
    h('div', { class: 'chat-head' }, h('b', { text: 'AI 助理' }), h('span', { class: 'grow' }),
      button('清除', wipe, 'ghost small'), button('✕', () => toggleChat(false), 'ghost small')),
    log,
    h('div', { class: 'chat-chips' }, CHIPS.map((c) => h('button', { class: 'chip', text: c, onclick: () => send(c) }))),
    h('div', { class: 'chat-box' }, input, button('送出', () => send(input.value), 'accent')));
  on('project', load);
  on('chat', () => { if (!pending) load(); }); // the assistant answered a request sent by another program (sync.js)
  on('doc', () => { if (visible() && !pending) draw(); });
  on('busy', (b) => {
    if (pending && pending.note && b) pending.note.textContent = b.message ? `${b.message}…` : '助理思考中…';
  });
  if (localStorage.getItem('peel.chat') === '1') toggleChat(true);
}
