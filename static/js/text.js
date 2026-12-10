// Text tools: read the text in the picture, click one to change it, and the typography of text layers.
import { state, on, emit, setActive } from './state.js';
import { $, h, clear, svg, button, opButton, field, hint, group, segmented, slider, color, chips, toast } from './ui.js';
import { runOp, loadFonts } from './core.js';
import { register, live, rerender } from './panels.js';

/* ---------- font picker ---------- */

/** A searchable font list with a live sample. opts: { auto: label of the "no choice" entry, sample: () => text, k } */
export function fontPicker(value, onchange, opts = {}) {
  const img = h('img', { alt: '', hidden: true });
  const filter = h('input', { type: 'text', placeholder: `搜尋字型（共 ${state.fonts.length} 種）`, spellcheck: 'false' });
  const list = h('select', { 'data-k': opts.k });
  const show = () => {
    img.hidden = !list.value;
    if (!list.value) return;
    const text = (opts.sample && opts.sample()) || '';
    img.src = `/api/fonts/sample?key=${encodeURIComponent(list.value)}&text=${encodeURIComponent(text.split('\n')[0])}`;
  };
  const fill = (keep) => {
    const q = filter.value.trim().toLowerCase();
    const hits = state.fonts.filter((f) => !q || f.label.toLowerCase().includes(q) || (f.family || '').toLowerCase().includes(q) || f.key === keep);
    const opt = (f) => h('option', { value: f.key, text: f.label });
    clear(list);
    if (opts.auto) list.append(h('option', { value: '', text: opts.auto }));
    const cjk = hits.filter((f) => f.cjk);
    const rest = hits.filter((f) => !f.cjk);
    if (cjk.length) list.append(h('optgroup', { label: `中文字型（${cjk.length}）` }, cjk.map(opt)));
    if (rest.length) list.append(h('optgroup', { label: `英數字型（${rest.length}）` }, rest.map(opt)));
    if (keep && !hits.some((f) => f.key === keep)) list.append(h('option', { value: keep, text: keep }));
    list.value = keep || '';
    if (list.selectedIndex < 0 && list.options.length) list.selectedIndex = 0;
  };
  filter.addEventListener('input', () => { fill(list.value); show(); });
  filter.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); if (list.value !== value) { value = list.value; if (onchange) onchange(value); } } });
  list.addEventListener('change', () => { value = list.value; show(); if (onchange) onchange(value); });
  fill(value || '');
  show();
  const el = h('div', { class: 'fontpick' }, filter, list, img);
  Object.defineProperty(el, 'value', { get: () => list.value, set: (v) => { value = v || ''; filter.value = ''; fill(value); show(); } });
  el.refresh = show;
  return el;
}

/* ---------- typography of a text layer (shown in the 屬性 tab) ---------- */

export function textEditor(l) {
  const t = l.text || {};
  const send = (props) => runOp('text_update', { layer: l.id, props }, { quiet: true });
  const content = h('textarea', { 'data-k': 'content', rows: 3, spellcheck: 'false',
    onchange: () => {
      if (!content.value.trim()) { toast('文字內容不可以是空白（要拿掉請刪除圖層）', 'warn'); content.value = t.content || ''; return; }
      if (content.value !== t.content) send({ content: content.value });
    } });
  content.value = t.content || '';
  const size = h('input', { type: 'number', min: 4, max: 2000, step: 1, value: Math.round((t.size || 0) * 10) / 10, 'data-k': 'size', class: 'op',
    onchange: () => { const v = Number(size.value); if (v >= 4) send({ size: v }); else size.value = t.size; } });
  const strokeW = h('input', { type: 'number', min: 0, max: 60, step: 1, value: Math.round(t.stroke_width || 0), 'data-k': 'stroke_width', class: 'op',
    onchange: () => send({ stroke_width: Math.max(0, Number(strokeW.value) || 0) }) });
  const range = (key, min, max, step, fmt, fallback) => slider({ min, max, step, value: t[key] ?? fallback, fmt, onchange: (v) => send({ [key]: v }) });
  return h('div', { class: 'group' }, h('h4', { text: '文字' }),
    t.pixel_exact && hint('這個文字層目前沿用原圖的像素。改內容、字型或字級後，會改用真實字型重新排版。'),
    field('內容', content, '按 Enter 換行，改完點別處就會套用'),
    field('字型', fontPicker(t.font, (key) => send({ font: key }), { sample: () => content.value, k: 'font' })),
    h('div', { class: 'grid2' }, field('字級（像素）', size), field('顏色', color(t.color || '#000000', (v) => send({ color: v })))),
    field('對齊', segmented([['left', '靠左'], ['center', '置中'], ['right', '靠右']], t.align || 'center', (v) => send({ align: v }))),
    field('字距', range('spacing', -0.1, 0.6, 0.01, (v) => v.toFixed(2), 0)),
    field('字寬', range('stretch', 0.5, 1.6, 0.01, (v) => `${Math.round(v * 100)}%`, 1), '弧形文字不套用字寬'),
    field('行距', range('line_height', 0.8, 2.4, 0.05, (v) => v.toFixed(2), 1.2)),
    h('div', { class: 'grid2' },
      field('外框顏色', color(t.stroke_color || '#FFFFFF', (v) => send({ stroke_color: v }))),
      field('外框粗細（像素）', strokeW)),
    field('弧度', range('curve', -100, 100, 1, (v) => (Math.abs(v) < 1 ? '直' : `${v}°`), 0), '正值向上拱（彩虹），負值向下彎（微笑）'));
}

/* ---------- detected text: list, quads on the canvas, edit card ---------- */

let marks = null;                 // <g> inside #overlay
let stamp = '';                   // document state the detection belongs to
let card = null;                  // { id, text, mode, font, color, matches }
let last = null;                  // result of the last replacement

const docStamp = () => {
  const d = state.doc;
  return d ? `${state.pid}:${d.cursor}:${d.history.length}:${(d.history[d.cursor] || {}).time}` : '';
};
const fresh = () => stamp === docStamp();
const current = () => state.texts.items.find((it) => it.id === state.texts.current) || null;

function drawQuads() {
  if (!marks) return;
  marks.replaceChildren();
  if (state.panel !== '文字' || !state.doc || !fresh()) return;
  for (const it of state.texts.items) {
    const quad = svg('polygon', {
      class: `quad${it.id === state.texts.current ? ' on' : ''}`, points: it.quad.map((p) => p.join(',')).join(' '),
      onpointerdown: (e) => { if (e.button === 0) { e.stopPropagation(); e.preventDefault(); pick(it.id); } },
    });
    const title = svg('title');
    title.textContent = it.text;
    quad.append(title);
    marks.append(quad);
  }
}

function pick(id) {
  const it = state.texts.items.find((x) => x.id === id);
  if (!it) return;
  state.texts.current = id;
  card = { id, text: it.text, mode: 'font', font: '', color: '', matches: null };
  emit('texts');
}

async function detect(quiet = false) {
  const r = await runOp('text_detect', {}, { quiet });
  if (!r) return false;
  state.texts = { items: r.items || [], layers: r.layers || [], current: null };
  stamp = docStamp();
  card = null;
  emit('texts');
  if (!quiet && !state.texts.items.length && !state.texts.layers.length) toast('畫面中沒有讀到文字', 'warn');
  return true;
}

async function replace() {
  const it = current();
  if (!it || !card) return;
  const text = card.text.trim();
  if (!text) { toast('請輸入新的文字', 'warn'); return; }
  if (text === it.text && !card.font && !card.color) { toast('文字沒有改變：改一下內容，或選一個字型、顏色', 'warn'); return; }
  const r = await runOp('text_replace', { id: it.id, new: text, mode: card.mode, font: card.font, color: card.color }, { quiet: true });
  if (!r) return;
  last = { ...r, from: it.text };
  toast(r.message, r.verified === false ? 'warn' : 'ok', 7000);
  if (r.layer) setActive(r.layer);
  await detect(true);
}

async function convert(ids) {
  const r = await runOp('text_convert', { ids });
  if (!r) return;
  if (r.layers && r.layers.length) setActive(r.layers[r.layers.length - 1]);
  await detect(true);
}

async function matchFonts() {
  const r = await runOp('text_match', { id: card.id }, { quiet: true });
  if (!r || !card) return;
  card.matches = r.fonts || [];
  if (!card.matches.length) toast('沒有找到相近的字型', 'warn');
  emit('texts');
}

function editCard(it) {
  const input = h('textarea', { rows: 2, spellcheck: 'false', oninput: () => { card.text = input.value; } });
  input.value = card.text;
  const picker = fontPicker(card.font, (key) => { card.font = key; }, { auto: '自動比對原本的字型', sample: () => card.text });
  const matches = card.matches && card.matches.map((f) => h('div', {
    class: `match${card.font === f.key ? ' on' : ''}`, title: `相似度 ${Math.round(f.score * 100)}%`,
    onclick: () => { card.font = f.key; emit('texts'); },
  }, h('img', { src: `/api/fonts/sample?key=${encodeURIComponent(f.key)}&text=${encodeURIComponent(card.text.split('\n')[0])}`, alt: '' }), h('span', { text: f.label })));
  const scene = card.mode === 'scene';
  return h('div', { class: 'card-edit' },
    field('新文字', input, `原文：${it.text}`),
    field('做法', segmented([['font', '字型重排', '移除原字後用真實字型重排：中英文皆可，字一定正確'],
      ['scene', '場景融合', '交給 AI 在場景裡重畫：保留立體與光影，僅適用英文與數字']], card.mode, (v) => { card.mode = v; emit('texts'); })),
    scene
      ? hint('場景融合只適用英文與數字；AI 寫錯時會自動改用字型重排。', 'warn')
      : [field('字型', picker),
        matches && matches.length ? field('最相近的字型（點一下選用）', h('div', null, matches)) : button('找出最相近的字型', matchFonts, 'op small'),
        field('顏色', color(card.color, (v) => { card.color = v; }, true), '留空 = 沿用原本的顏色')],
    opButton('套用改字', replace),
    h('div', { style: { height: '6px' } }),
    button('只轉成可編輯文字層（外觀不變）', () => convert([it.id]), 'op ghost small'));
}

function resultBox() {
  if (!last) return null;
  const ok = last.verified !== false;
  const flat = (s) => String(s || '').replace(/\s+/g, '').toLowerCase();
  const read = String(last.read || '').split(' / ').map(flat);   // one entry per text block OCR read around the spot
  const extra = ok && last.read && !read.includes(flat(last.text));   // found only inside a longer reading
  const title = !ok ? '⚠ OCR 複核沒有讀到一樣的字，請放大檢查'
    : extra ? '✓ OCR 複核讀到這段字，但旁邊多讀到其他筆畫，請放大確認' : '✓ OCR 複核通過';
  return h('div', { class: 'result' },
    h('b', { style: { color: ok && !extra ? 'var(--ok)' : 'var(--warn)' }, text: title }),
    h('div', { text: `「${last.from}」→「${last.text}」${last.font ? `，字型 ${last.font}` : ''}` }),
    last.read && h('div', { text: `複核讀到：${[].concat(last.read).join('、')}` }),
    (last.notes || []).map((n) => h('div', { text: n })),
    h('div', { class: 'hint', text: last.mode === 'scene'
      ? '字已直接畫進圖片（不是文字層）。不滿意可以按「復原」，或改用「字型重排」得到可以繼續調整的文字層。'
      : '新的字已成為文字層，可在右側「屬性」繼續調整字型、大小、顏色與弧度。' }));
}

function textList() {
  const { items, layers } = state.texts;
  if (stamp && !fresh()) return [resultBox(), hint('畫面已經變動，請再按一次「偵測文字」。', 'warn')];
  if (!stamp) return hint('按「偵測文字」後，畫面上的字會出現黃框：點黃框或下面的清單就能改字。');
  return [
    resultBox(),
    items.map((it) => [
      h('div', { class: `titem${it.id === state.texts.current ? ' on' : ''}`, onclick: () => pick(it.id) },
        h('b', { text: it.text }), h('span', { text: `${Math.round((it.score || 0) * 100)}%` })),
      it.id === state.texts.current && card ? editCard(it) : null]),
    !items.length && hint(layers.length ? '圖片裡沒有其他寫死的字。' : '畫面中沒有讀到文字。'),
    items.length > 1 && button(`全部轉成可編輯文字層（${items.length} 段）`, () => convert(items.map((it) => it.id)), 'op small'),
    layers.length ? h('div', { style: { marginTop: '10px' } }, h('div', { class: 'hint', text: '已經可以編輯的文字層：' }),
      layers.map((l) => h('div', { class: `titem${l.id === state.active ? ' on' : ''}`, onclick: () => emit('edit-text', l.id) },
        h('b', { text: l.text }), h('span', { text: '文字層' })))) : null,
  ];
}

/* ---------- panel ---------- */

const LANGS = ['英文', '日文', '韓文', '繁體中文', '簡體中文', '法文', '西班牙文', '德文', '泰文', '越南文'];
const draft = { add: '', addFont: '', addColor: '', addSize: '', lang: '', styleFont: '', styleColor: '', styleText: '' };

function build() {
  const lang = h('input', { type: 'text', placeholder: '例如：英文、日文、泰文', value: draft.lang, oninput: () => { draft.lang = lang.value; } });
  const translate = () => {
    if (!lang.value.trim()) { toast('請輸入要翻成哪一種語言', 'warn'); return; }
    runOp('translate', { language: lang.value.trim() }).then((r) => { if (r) detect(true); });
  };
  const add = h('textarea', { rows: 2, placeholder: '要加上的文字', spellcheck: 'false', oninput: () => { draft.add = add.value; addFont.refresh(); } });
  add.value = draft.add;
  const addFont = fontPicker(draft.addFont, (k) => { draft.addFont = k; }, { auto: '自動（依內容與品牌設定）', sample: () => draft.add });
  const addSize = h('input', { type: 'number', min: 4, max: 2000, placeholder: '自動', value: draft.addSize, oninput: () => { draft.addSize = addSize.value; } });
  const addText = async () => {
    if (!draft.add.trim()) { toast('請輸入要加上的文字', 'warn'); return; }
    const r = await runOp('text_add', { content: draft.add, font: draft.addFont, color: draft.addColor, size: draft.addSize ? Number(draft.addSize) : undefined });
    if (r && r.layer) { setActive(r.layer); emit('edit-text', r.layer); }
  };
  const styleText = h('input', { type: 'text', placeholder: '留空 = 全部文字', value: draft.styleText, oninput: () => { draft.styleText = styleText.value; } });
  const restyle = () => {
    if (!draft.styleFont && !draft.styleColor) { toast('請先選字型或顏色', 'warn'); return; }
    runOp('text_style', { font: draft.styleFont, color: draft.styleColor, text: draft.styleText.trim() }).then((r) => { if (r) detect(true); });
  };
  return [
    group('改圖片裡的字',
      opButton('偵測文字', () => detect()),
      h('div', { style: { height: '8px' } }),
      live('texts doc active', textList)),
    group('翻譯畫面上的文字',
      field('翻成', lang),
      chips(LANGS, (v) => { lang.value = v; draft.lang = v; }),
      h('div', { style: { height: '8px' } }),
      opButton('翻譯全部文字', translate),
      hint('位置與大小不變，用真實字型排版，中日韓文也不會寫錯。')),
    group('加文字',
      field('內容', add),
      field('字型', addFont),
      h('div', { class: 'grid2' }, field('字級（像素）', addSize), field('顏色', color(draft.addColor, (v) => { draft.addColor = v; }, true))),
      opButton('加到畫布中央', addText)),
    group('全部換字型／顏色',
      field('字型', fontPicker(draft.styleFont, (k) => { draft.styleFont = k; }, { auto: '不換字型' })),
      field('顏色', color(draft.styleColor, (v) => { draft.styleColor = v; }, true)),
      field('只改這段文字', styleText),
      opButton('套用到文字', restyle)),
    group('字型庫',
      hint(`目前可用 ${state.fonts.length} 種字型。要用新的字型：把 ttf / otf 檔放進 PeelStudio 的 fonts 資料夾，再按下面的按鈕。`),
      button('重新整理字型', async () => {
        try { const r = await loadFonts(true); toast(r.message || `已載入 ${state.fonts.length} 種字型`, 'ok'); rerender(); } catch (e) { toast(e.message, 'error'); }
      }, 'op')),
  ];
}

register('文字', {
  desc: '改掉圖片裡的字（也能修正生圖寫錯的字）、翻譯、加字、換字型。中文一律用真實字型排版，不會出現錯字。',
  build,
  enter: drawQuads,
  leave: () => { if (marks) marks.replaceChildren(); },
});

export function initText() {
  marks = svg('g');
  $('#overlay').append(marks);
  on('texts', drawQuads);
  on('doc', drawQuads);
  on('panel', drawQuads);
  on('project', () => { stamp = ''; card = null; last = null; drawQuads(); });
  on('fonts', () => { if (state.panel === '文字') rerender(); });
}
