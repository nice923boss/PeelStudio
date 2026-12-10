// Pieces the teacher's classroom panel and the student's page share: the queue list, a floating box, copy buttons.
import { h, button, toast } from './ui.js';

const waited = (s) => (s < 60 ? `等候 ${Math.round(s)} 秒` : `等候 ${Math.floor(s / 60)} 分 ${Math.round(s % 60)} 秒`);
const share = (r) => Math.round(Math.min(1, Math.max(0, r.progress || 0)) * 100);

/** Everybody's long jobs in the order they will run. Rows that carry an id get a cancel button. */
export function queueList(rows, onCancel) {
  if (!rows.length) return h('div', { class: 'hint', text: '目前沒有工作在排隊。' });
  return h('ol', { class: 'queue' }, rows.map((r) => h('li', { class: `${r.status}${r.mine ? ' mine' : ''}` },
    h('b', { text: String(r.position) }),
    h('div', { class: 'what' }, h('span', { text: `${r.who}${r.mine ? '（我）' : ''}` }), h('small', { text: r.title })),
    h('span', { class: 'how', text: r.status === 'running' ? `處理中 ${share(r)}%` : waited(r.waited || 0) }),
    r.id && onCancel && button('取消', () => onCancel(r), 'mini'),
    r.status === 'running' && h('div', { class: 'bar' }, h('i', { style: { width: `${share(r)}%` } })))));
}

/** A floating box under the top bar. onOpen runs each time it is shown. */
export function pop(title, onOpen) {
  const body = h('div', { class: 'pop-body' });
  const box = h('div', { class: 'pop', hidden: true },
    h('div', { class: 'pop-head' }, h('b', { text: title }), button('×', () => { box.hidden = true; }, 'mini')), body);
  document.body.append(box);
  return {
    body,
    isOpen: () => !box.hidden,
    toggle: () => { box.hidden = !box.hidden; if (!box.hidden && onOpen) onOpen(); },
  };
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('已複製', 'ok', 1800);
  } catch {
    toast('這個瀏覽器不允許自動複製，請手動選取文字再按 Ctrl+C', 'warn');
  }
}

/** A read-only field with a copy button beside it. */
export function copyField(text, area = false) {
  const box = area ? h('textarea', { readonly: true, rows: 7, spellcheck: 'false' }) : h('input', { type: 'text', readonly: true });
  box.value = text;
  box.addEventListener('focus', () => box.select());
  return h('div', { class: area ? 'copy tall' : 'copy' }, box, button('複製', () => copyText(box.value)));
}
