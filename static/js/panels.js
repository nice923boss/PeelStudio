// The tool rail and the panel beside it. Panels register themselves; the rail lists them in a fixed order
// (the same names as the groups of the operation catalogue).
import { state, on, emit, setTool } from './state.js';
import { $, h, clear } from './ui.js';

const ORDER = ['生圖', '選取', '拆圖層', '去背', '文字', '編輯', '打光', '畫質', '生成', '貼紙', '匯出'];
const panels = {};
let regions = [];
let shown = null;        // project the panel was built for
let selTool = 'click';   // last selection tool, restored when the 選取 panel comes back

/** panel: { desc, build() -> element(s), enter?(), leave?(), free? (usable without a project) } */
export function register(name, panel) {
  panels[name] = panel;
}

const nodes = (out) => [out].flat(3).filter(Boolean);

/** A part of a panel that is drawn again when one of the events fires ('doc active sel ...'). */
export function live(events, render) {
  const el = h('div');
  const draw = () => clear(el).append(...nodes(render()));
  regions.push({ el, events: events.split(' '), draw });
  draw();
  return el;
}

function fire(event) {
  regions = regions.filter((r) => r.el.isConnected);
  for (const r of [...regions]) if (r.events.includes(event) && r.el.isConnected) r.draw();
}

function draw() {
  const root = $('#panel');
  const p = panels[state.panel];
  const top = root.scrollTop;
  regions = [];
  shown = state.doc ? state.pid : null;
  clear(root);
  if (!p) return;
  root.append(h('h2', { class: 'panel-title', text: p.title || state.panel }));
  if (p.desc) root.append(h('p', { class: 'panel-desc', text: p.desc }));
  if (!state.doc && !p.free) root.append(h('div', { class: 'empty' }, '請先開啟圖片，或到「生圖」用文字做一張'));
  else root.append(...nodes(p.build()));
  root.scrollTop = top;
}

/** Build the current panel again (its own state changed). */
export const rerender = () => draw();

export function showPanel(name) {
  if (!panels[name]) return;
  const prev = panels[state.panel];
  if (prev && prev.leave && name !== state.panel) prev.leave();
  state.panel = name;
  for (const b of $('#rail').children) b.classList.toggle('on', b.dataset.panel === name);
  setTool(name === '選取' ? selTool : 'move');
  $('#panel').scrollTop = 0;
  draw();
  if (panels[name].enter) panels[name].enter();
  emit('panel', name);
}

export function initPanels() {
  clear($('#rail')).append(...ORDER.filter((n) => panels[n]).map((n) =>
    h('button', { type: 'button', 'data-panel': n, title: panels[n].desc || n, onclick: () => showPanel(n) }, n)));
  on('tool', (t) => { if (t !== 'move') selTool = t; fire('tool'); });
  for (const ev of ['active', 'sel', 'texts', 'busy', 'lights', 'fonts']) on(ev, () => fire(ev));
  on('doc', () => (shown !== state.pid ? draw() : fire('doc')));
  on('project', (pid) => { if (!pid) draw(); });
  showPanel(panels[state.panel] ? state.panel : ORDER.find((n) => panels[n]));
}
