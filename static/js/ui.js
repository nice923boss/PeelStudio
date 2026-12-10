// Small DOM helpers and form controls shared by every panel.

export const $ = (sel, root = document) => root.querySelector(sel);

/** h('div', {class: 'x', onclick: fn}, child, 'text', [more]) -> element */
export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k === 'style') Object.assign(el.style, v);
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value' || k === 'checked' || k === 'disabled' || k === 'hidden') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat(3)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

export function clear(el) {
  el.replaceChildren();
  return el;
}

const SVG_NS = 'http://www.w3.org/2000/svg';

/** An SVG element (the overlay on the stage). */
export function svg(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined) el.setAttribute(k, v);
  }
  return el;
}

/** True while the keyboard belongs to a form control (shortcuts must stay out of the way). */
export function isTyping() {
  const el = document.activeElement;
  return Boolean(el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName)));
}

export function toast(message, kind = 'info', ms = 4500) {
  if (!message) return;
  const el = h('div', { class: `toast ${kind}`, text: message });
  $('#toasts').append(el);
  setTimeout(() => el.remove(), kind === 'error' ? Math.max(ms, 8000) : ms);
}

export const field = (label, control, hint) =>
  h('div', { class: 'field' }, label && h('label', { text: label }), control, hint && h('div', { class: 'hint', text: hint }));

export const hint = (text, kind = '') => h('div', { class: `hint ${kind}`, text });
export const group = (title, ...kids) => h('div', { class: 'group' }, h('h4', { text: title }), ...kids);
export const row = (...kids) => h('div', { class: 'row' }, ...kids);

export function button(label, onclick, cls = '') {
  return h('button', { class: cls, type: 'button', onclick }, label);
}

/** A button that starts an operation: greyed out while a job runs. */
export const opButton = (label, onclick, cls = 'primary') => button(label, onclick, `op ${cls}`);

/** options: ['a', 'b'] or [['a', 'label'], ...] */
export function select(options, value, onchange) {
  const el = h('select', { onchange: () => onchange && onchange(el.value) },
    options.map((o) => (Array.isArray(o) ? h('option', { value: o[0], text: o[1] }) : h('option', { value: o, text: o }))));
  if (value !== undefined && value !== null) el.value = value;
  return el;
}

export function segmented(options, value, onchange) {
  const el = h('div', { class: 'seg' });
  const set = (v) => {
    el.dataset.value = v;
    for (const b of el.children) b.classList.toggle('on', b.dataset.value === String(v));
  };
  for (const o of options) {
    const [val, label, title] = Array.isArray(o) ? o : [o, o];
    el.append(h('button', { type: 'button', 'data-value': val, title, onclick: () => { set(val); if (onchange) onchange(val); } }, label));
  }
  set(value);
  el.set = set;
  Object.defineProperty(el, 'value', { get: () => el.dataset.value });
  return el;
}

export function check(label, checked, onchange) {
  const box = h('input', { type: 'checkbox', checked: Boolean(checked), onchange: () => onchange && onchange(box.checked) });
  const el = h('label', { class: 'check' }, box, label);
  Object.defineProperty(el, 'value', { get: () => box.checked, set: (v) => { box.checked = Boolean(v); } });
  return el;
}

/** Range with a read-out. opts: {min, max, step, value, fmt, oninput, onchange} */
export function slider(opts) {
  const fmt = opts.fmt || ((v) => String(v));
  const out = h('output', { text: fmt(opts.value) });
  const input = h('input', {
    type: 'range', min: opts.min, max: opts.max, step: opts.step || 1,
    oninput: () => { out.textContent = fmt(Number(input.value)); if (opts.oninput) opts.oninput(Number(input.value)); },
    onchange: () => opts.onchange && opts.onchange(Number(input.value)),
  });
  input.value = opts.value;
  const el = h('div', { class: 'slider' }, input, out);
  Object.defineProperty(el, 'value', {
    get: () => Number(input.value),
    set: (v) => { input.value = v; out.textContent = fmt(Number(input.value)); },
  });
  return el;
}

const HEX = /^#?[0-9a-fA-F]{6}$/;

/** Colour swatch plus a hex box that stay in step. value '' = not set (when `optional`). */
export function color(value, onchange, optional = false) {
  const norm = (v) => (HEX.test(v) ? (v.startsWith('#') ? v : `#${v}`).toUpperCase() : null);
  const swatch = h('input', { type: 'color', value: norm(value || '') || '#888888' });
  const text = h('input', { type: 'text', value: value || '', placeholder: optional ? '自動' : '#RRGGBB', maxlength: 7, spellcheck: 'false' });
  const fire = () => onchange && onchange(el.value);
  swatch.addEventListener('input', () => { text.value = swatch.value.toUpperCase(); });
  swatch.addEventListener('change', fire);
  text.addEventListener('change', () => {
    const v = norm(text.value.trim());
    if (v) { text.value = v; swatch.value = v; } else if (!(optional && !text.value.trim())) { text.value = swatch.value.toUpperCase(); }
    fire();
  });
  const el = h('div', { class: 'color' }, swatch, text);
  Object.defineProperty(el, 'value', {
    get: () => norm(text.value.trim()) || (optional ? '' : swatch.value.toUpperCase()),
    set: (v) => { text.value = v || ''; if (norm(v || '')) swatch.value = norm(v); },
  });
  return el;
}

export function chips(items, onpick) {
  return h('div', { class: 'wrap' }, items.map((it) => {
    const [value, label] = Array.isArray(it) ? it : [it, it];
    return h('span', { class: 'chip', onclick: () => onpick(value) }, label);
  }));
}

/** Download links of an operation result ({files, urls}). */
export function fileList(result) {
  const files = (result && result.files) || [];
  const urls = (result && result.urls) || [];
  return h('ul', { class: 'files' }, files.map((f, i) => {
    const name = String(f).split(/[\\/]/).pop();
    return h('li', null, urls[i] ? h('a', { href: urls[i], download: name, text: name, title: f }) : h('span', { text: name }));
  }));
}

export function debounce(fn, ms) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

export function fmtTime(epoch) {
  if (!epoch) return '';
  const d = new Date(epoch * 1000);
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function fmtSize(bytes) {
  if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/** Modal dialog: build(close) returns the content. */
export function dialog(build, wide = false) {
  const dlg = $('#dlg');
  dlg.className = wide ? 'wide' : '';
  const close = () => dlg.close();
  clear(dlg).append(build(close));
  if (!dlg.open) dlg.showModal();
  return close;
}

export function confirmBox(message, okLabel = '確定') {
  return new Promise((resolve) => {
    let answer = false;
    const dlg = $('#dlg');
    dialog((close) => h('div', null, h('p', { text: message, style: { lineHeight: '1.7', whiteSpace: 'pre-wrap' } }),
      h('div', { class: 'actions' }, button('取消', close), button(okLabel, () => { answer = true; close(); }, 'accent'))));
    dlg.addEventListener('close', () => resolve(answer), { once: true });
  });
}

export function promptBox(title, value = '', okLabel = '確定') {
  return new Promise((resolve) => {
    let answer = null;
    const dlg = $('#dlg');
    const input = h('input', { type: 'text', value });
    const done = (close) => { answer = input.value.trim(); close(); };
    dialog((close) => {
      input.addEventListener('keydown', (e) => { if (e.key === 'Enter') done(close); });
      return h('div', null, h('h3', { text: title }), input,
        h('div', { class: 'actions' }, button('取消', close), button(okLabel, () => done(close), 'accent')));
    });
    input.select();
    dlg.addEventListener('close', () => resolve(answer), { once: true });
  });
}
