// Entry point: loads the catalogue, wires the top bar, the job card, the status lights and the keyboard.
import * as api from './api.js';
import { state, on, hasSelection } from './state.js';
import { $, h, clear, toast, isTyping } from './ui.js';
import { runOp, openProject, addImage, cancelJob, loadFonts, loadLights } from './core.js';
import { initStage, nudge } from './stage.js';
import { initSelection, selectWith } from './seltools.js';
import { initRight } from './layers.js';
import { initPanels, showPanel } from './panels.js';
import { initText } from './text.js';
import './panels_edit.js';
import './relight.js';
import './panels_make.js';
import './panel_generate.js';
import { initChat, toggleChat } from './chat.js';
import { initProjects, showProjects, renameProject } from './projects.js';
import { initSync } from './sync.js';
import { initMobile } from './mobile.js';

/** The job card follows this page's own job first, otherwise a job another program sent (sync.js). */
function wireJobCard() {
  const card = $('#jobcard');
  const draw = () => {
    const own = state.busy;
    const job = own && !own.light ? own : state.remote;
    const label = own ? own.label : job && job.label;
    $('#status-text').textContent = label ? `${label}中…` : '就緒';
    card.hidden = !job;
    card.classList.toggle('remote', Boolean(job) && job === state.remote);
    if (!job) return;
    const share = job.progress > 1 ? job.progress / 100 : job.progress;
    $('#job-label').textContent = job.more ? `${job.label}（另有 ${job.more} 個工作）` : job.label;
    $('#job-message').textContent = job.message || '準備中';
    $('#job-bar').style.width = `${Math.round(Math.min(1, Math.max(0, share)) * 100)}%`;
  };
  on('busy', draw);
  on('remote', draw);
  $('#job-cancel').addEventListener('click', async () => {
    if (!card.classList.contains('remote') || !state.remote) {
      cancelJob();
      return;
    }
    try {
      toast((await api.cancel(state.remote.id)).message, 'warn');
    } catch (e) {
      toast(e.message, 'error');
    }
  });
}

/** The status lights, drawn from what the server lists. act(light): what a click on a dark light does (teacher only). */
function wireLights(act) {
  const box = $('#lights');
  const light = (x) => {
    const fix = Boolean(act && x.key && !x.on && !x.starting);
    return h('span', { class: `light ${x.on ? 'on' : x.starting ? 'wait' : 'off'}${fix ? '' : ' still'}`,
      title: `${x.hint || ''}${fix ? '（點一下處理）' : ''}`, onclick: fix && (() => act(x)) }, h('i'), x.label);
  };
  on('lights', (l) => {
    const list = l.offline ? [{ label: '連線', on: false, hint: '連不上 PeelStudio' }] : l.lights || [];
    clear(box).append(...list.map(light));
  });
  loadLights(true);
  setInterval(() => { if (!document.hidden) loadLights(); }, 15000);
}

function wireTopBar() {
  const file = $('#file-open');
  $('#btn-projects').addEventListener('click', showProjects);
  $('#btn-open').addEventListener('click', () => file.click());
  file.addEventListener('change', () => {
    const picked = file.files && file.files[0];
    file.value = '';
    if (picked) addImage(picked);
  });
  $('#btn-undo').addEventListener('click', () => runOp('undo'));
  $('#btn-redo').addEventListener('click', () => runOp('redo'));
  $('#btn-export').addEventListener('click', () => showPanel('匯出'));
  $('#btn-chat').addEventListener('click', () => toggleChat());
  $('#doc-name').addEventListener('dblclick', () => { if (state.pid) renameProject(state.pid, state.doc.name); });

  const head = () => {
    const doc = state.pid ? state.doc : null;
    $('#doc-name').textContent = doc ? doc.name : '';
    $('#doc-size').textContent = doc ? `${doc.width} × ${doc.height}` : '';
    $('#btn-undo').disabled = !doc || doc.cursor <= 0;
    $('#btn-redo').disabled = !doc || doc.cursor >= doc.history.length - 1;
    document.title = doc ? `${doc.name}：PeelStudio` : 'PeelStudio';
  };
  on('doc', head);
  on('project', head);
  head();
}

const ARROWS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };

function wireKeyboard() {
  window.addEventListener('keydown', (e) => {
    if (isTyping() || $('#dlg').open || !state.doc) return;
    const ctrl = e.ctrlKey || e.metaKey;
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (ctrl && key === 'z') { e.preventDefault(); if (!state.busy) runOp(e.shiftKey ? 'redo' : 'undo'); return; }
    if (ctrl && key === 'y') { e.preventDefault(); if (!state.busy) runOp('redo'); return; }
    if (ctrl && key === 'a') { e.preventDefault(); if (!state.busy) selectWith({ mode: 'all' }); return; }
    if (ctrl && key === 'd') { e.preventDefault(); if (!state.busy && hasSelection()) selectWith({ mode: 'clear' }); return; }
    if (ctrl || e.altKey) return;
    if (key === 'Escape' && hasSelection() && !state.busy) { selectWith({ mode: 'clear' }); return; }
    if ((key === 'Delete' || key === 'Backspace') && state.active && !state.busy) {
      e.preventDefault();
      runOp('layer', { action: 'delete', layer: state.active });
      return;
    }
    if (ARROWS[key] && state.tool === 'move') {
      e.preventDefault();
      const step = e.shiftKey ? 10 : 1;
      nudge(ARROWS[key][0] * step, ARROWS[key][1] * step);
    }
  });
}

async function boot() {
  try {
    const [meta, ops] = await Promise.all([api.get('/api/meta'), api.get('/api/ops')]);
    state.meta = meta;
    state.ops = Object.fromEntries(ops.ops.map((o) => [o.name, o]));
  } catch (e) {
    toast(`PeelStudio 啟動失敗：${e.message}`, 'error', 60000);
    return;
  }
  let side;
  try {
    // Teacher and student get different extras; the student module resolves once the student has joined.
    const role = await import(state.meta.role === 'teacher' ? './classroom.js' : './student.js');
    side = await role.enter();
  } catch (e) {
    toast(`PeelStudio 啟動失敗：${e.message}`, 'error', 60000);
    return;
  }
  initStage();
  initSelection();
  initRight();
  initText();
  initPanels();
  initChat();
  initMobile();
  wireJobCard();
  wireTopBar();
  wireKeyboard();
  wireLights(side.light);
  initProjects();
  loadFonts().catch((e) => toast(`字型清單讀取失敗：${e.message}`, 'warn'));

  const last = localStorage.getItem('peel.pid');
  if (last) {
    try {
      await openProject(last);
    } catch {
      localStorage.removeItem('peel.pid'); // deleted since the last visit: the start screen stays
    }
  }
  if (state.meta.role === 'teacher') initSync();
}

boot();
