// Right panel: the layer list, the properties of the active layer, and the history.
import { state, on, setActive, activeLayer } from './state.js';
import { $, h, clear, button, slider, field, hint, fmtTime, toast, confirmBox } from './ui.js';
import { runOp, jumpHistory } from './core.js';
import { textEditor } from './text.js';

let tab = 'layers';
let dragged = null;

const layerOp = (action, id, value, quiet = true) =>
  runOp('layer', { action, layer: id, value }, { quiet });

const setProps = (id, value) => layerOp('props', id, value);

/* ---------- layer list ---------- */

function reorder(fromId, toId) {
  const ids = state.doc.layers.map((l) => l.id);          // bottom -> top
  const from = ids.indexOf(fromId);
  const to = ids.indexOf(toId);
  if (from < 0 || to < 0 || from === to) return;
  ids.splice(from, 1);
  ids.splice(to, 0, fromId);                              // takes the slot of the row it was dropped on
  runOp('layer', { action: 'order', value: ids }, { quiet: true });
}

function rename(l, nameEl) {
  const input = h('input', { type: 'text', value: l.name, maxlength: 40 });
  const done = (save) => {
    const v = input.value.trim();
    if (save && v && v !== l.name) layerOp('rename', l.id, v);
    else render();
  };
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') input.blur();
    if (e.key === 'Escape') { input.value = l.name; input.blur(); }
    e.stopPropagation();
  });
  input.addEventListener('blur', () => done(true));
  input.addEventListener('click', (e) => e.stopPropagation());
  clear(nameEl).append(input);
  input.select();
}

function layerRow(l) {
  const name = h('div', { class: 'name', title: '點兩下改名' }, l.name,
    l.kind === 'text' && h('span', { class: 'badge', text: '文字' }),
    h('small', { text: `${l.w} × ${l.h}${l.opacity < 1 ? `，${Math.round(l.opacity * 100)}%` : ''}` }));
  name.addEventListener('dblclick', (e) => { e.stopPropagation(); rename(l, name); });
  const el = h('div', {
    class: `layer${l.id === state.active ? ' on' : ''}${l.visible ? '' : ' hidden'}`, draggable: 'true',
    onclick: () => setActive(l.id),
    ondragstart: (e) => { dragged = l.id; e.dataTransfer.effectAllowed = 'move'; },
    ondragover: (e) => { if (dragged && dragged !== l.id) { e.preventDefault(); el.classList.add('over'); } },
    ondragleave: () => el.classList.remove('over'),
    ondrop: (e) => { e.preventDefault(); el.classList.remove('over'); if (dragged) reorder(dragged, l.id); dragged = null; },
    ondragend: () => { dragged = null; },
  },
  h('button', { class: `ico op${l.visible ? '' : ' off'}`, title: l.visible ? '隱藏' : '顯示', type: 'button',
    onclick: (e) => { e.stopPropagation(); layerOp(l.visible ? 'hide' : 'show', l.id); } }, '👁'),
  h('img', { class: 'thumb', src: `/api/p/${state.pid}/asset/${l.asset}`, alt: '', draggable: 'false' }),
  name,
  h('button', { class: `ico op${l.locked ? '' : ' off'}`, title: l.locked ? '解除鎖定' : '鎖定（畫布上不能拖動）', type: 'button',
    onclick: (e) => { e.stopPropagation(); setProps(l.id, { locked: !l.locked }); } }, '🔒'));
  return el;
}

async function removeLayer() {
  const l = activeLayer();
  if (!l) return;
  if (state.doc.layers.length <= 1 && !await confirmBox('這是最後一個圖層，刪除後畫布會是空的。確定刪除？', '刪除')) return;
  layerOp('delete', l.id, undefined, false);
}

function layersTab() {
  const doc = state.doc;
  if (!doc.layers.length) {
    return h('div', { class: 'empty' }, '還沒有圖層', h('br'), '把圖片拖進來，或按上方「開啟圖片」');
  }
  const l = activeLayer();
  const act = (label, action, title, cls = '') => h('button', {
    class: `op ${cls}`, type: 'button', title, disabled: !l && action !== 'flatten',
    onclick: () => (action === 'delete' ? removeLayer() : layerOp(action, l && l.id, undefined, action !== 'up' && action !== 'down' ? false : true)),
  }, label);
  return h('div', null,
    [...doc.layers].reverse().map(layerRow),
    l && field('不透明度', slider({ min: 0, max: 100, step: 1, value: Math.round(l.opacity * 100), fmt: (v) => `${v}%`,
      onchange: (v) => setProps(l.id, { opacity: v / 100 }) })),
    h('div', { class: 'tools' },
      act('上移', 'up', '往上移一層'), act('下移', 'down', '往下移一層'), act('複製', 'duplicate', '複製這個圖層'),
      act('向下合併', 'merge', '和下面那一層合成一張'), act('合併可見', 'flatten', '把所有看得到的圖層合成一張'),
      act('刪除', 'delete', '刪除這個圖層（Delete）', 'danger'),
      l && l.kind === 'text' && act('轉成圖片', 'rasterise', '文字層轉成一般圖層，之後不能再改字'),
      button('加入圖片', () => $('#file-open').click(), 'op')),
    hint('拖曳圖層可以調整上下順序。點一下選取，點兩下名稱可以改名。'));
}

/* ---------- properties ---------- */

function number(l, key, label, step = 1) {
  const input = h('input', { type: 'number', step, value: l[key], 'data-k': key, class: 'op',
    onchange: () => {
      const v = Number(input.value);
      if (!Number.isFinite(v)) { input.value = l[key]; return; }
      if ((key === 'w' || key === 'h') && v < 1) { toast('寬高至少要 1', 'warn'); input.value = l[key]; return; }
      setProps(l.id, { [key]: v });
    } });
  return field(label, input);
}

function propsTab() {
  const l = activeLayer();
  if (!l) return h('div', { class: 'empty' }, '先在「圖層」分頁或畫布上點選一個圖層');
  const name = h('input', { type: 'text', value: l.name, maxlength: 40, 'data-k': 'name',
    onchange: () => { const v = name.value.trim(); if (v && v !== l.name) setProps(l.id, { name: v }); else name.value = l.name; } });
  const ratio = l.w / Math.max(1, l.h);
  const fitBtn = (label, title, value) => h('button', { class: 'op small', type: 'button', title, onclick: () => setProps(l.id, value()) }, label);
  return h('div', null,
    field('名稱', name),
    h('div', { class: 'grid2' },
      number(l, 'x', '位置 X'), number(l, 'y', '位置 Y'),
      number(l, 'w', '寬'), number(l, 'h', '高'),
      number(l, 'rot', '旋轉（度）', 0.5),
      field('不透明度', slider({ min: 0, max: 100, step: 1, value: Math.round(l.opacity * 100), fmt: (v) => `${v}%`,
        onchange: (v) => setProps(l.id, { opacity: v / 100 }) }))),
    h('div', { class: 'wrap', style: { marginBottom: '10px' } },
      fitBtn('水平置中', '移到畫布左右正中間', () => ({ x: Math.round((state.doc.width - l.w) / 2) })),
      fitBtn('垂直置中', '移到畫布上下正中間', () => ({ y: Math.round((state.doc.height - l.h) / 2) })),
      fitBtn('填滿畫布', '等比例放大到蓋滿畫布', () => {
        const s = Math.max(state.doc.width / l.w, state.doc.height / l.h);
        const w = Math.round(l.w * s);
        const hh = Math.round(w / ratio);
        return { w, h: hh, x: Math.round((state.doc.width - w) / 2), y: Math.round((state.doc.height - hh) / 2) };
      }),
      fitBtn('旋轉歸零', '把旋轉角度設回 0', () => ({ rot: 0 }))),
    l.kind === 'text'
      ? textEditor(l)
      : hint('這是一般圖層。要改裡面的字，請到左側「文字」面板按「偵測文字」。'));
}

/* ---------- history ---------- */

function historyTab() {
  const doc = state.doc;
  const items = doc.history.map((entry, i) => h('div', {
    class: `hist${i === doc.cursor ? ' on' : ''}${i > doc.cursor ? ' future' : ''}`,
    title: i === doc.cursor ? '目前的狀態' : '回到這一步', onclick: () => { if (i !== doc.cursor) jumpHistory(i); },
  }, entry.label, h('span', { text: fmtTime(entry.time) })));
  return h('div', null, items.reverse(),
    hint('點任何一步就能回到當時的畫面。回到過去後再做新操作，灰色的步驟會被取代。'));
}

/* ---------- shell ---------- */

function render() {
  const body = $('#right-body');
  if (!state.doc) {
    clear(body).append(h('div', { class: 'empty' }, '尚未開啟專案'));
    return;
  }
  const focus = body.contains(document.activeElement) ? document.activeElement.dataset.k : null;
  const top = body.scrollTop;
  clear(body).append(tab === 'layers' ? layersTab() : tab === 'props' ? propsTab() : historyTab());
  body.scrollTop = top;
  if (focus) {
    const el = body.querySelector(`[data-k="${focus}"]`);
    if (el) el.focus();
  }
}

export function showTab(name) {
  tab = name;
  for (const b of $('#right-tabs').children) b.classList.toggle('on', b.dataset.tab === name);
  render();
}

export function initRight() {
  for (const b of $('#right-tabs').children) b.addEventListener('click', () => showTab(b.dataset.tab));
  on('doc', render);
  on('active', render);
  on('project', (pid) => { if (!pid) render(); });
  on('fonts', () => { if (tab === 'props') render(); });
  on('edit-text', (id) => {
    setActive(id);
    showTab('props');
    const box = $('#right-body [data-k="content"]');
    if (box) { box.focus(); box.select(); }
  });
  render();
}
