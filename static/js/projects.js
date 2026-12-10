// Projects: the start screen, the project list, new blank canvases, rename and delete.
import * as api from './api.js';
import { state, on } from './state.js';
import { $, h, clear, button, field, dialog, toast, fmtTime, confirmBox, promptBox } from './ui.js';
import { openProject, closeProject, newProject, addImage, refresh } from './core.js';
import { quickGenerate } from './panel_generate.js';

const SIZES = [['1024 × 1024', 1024, 1024], ['896 × 1152（3:4）', 896, 1152], ['1360 × 768（16:9）', 1360, 768], ['768 × 1360（9:16）', 768, 1360]];

async function fetchList() {
  try {
    return (await api.get('/api/projects')).projects || [];
  } catch (e) {
    toast(e.message, 'error');
    return [];
  }
}

export async function renameProject(pid, current) {
  const name = await promptBox('專案名稱', current, '改名');
  if (!name || name === current) return false;
  try {
    await api.put(`/api/p/${pid}`, { name });
    if (pid === state.pid) await refresh();
    return true;
  } catch (e) {
    toast(e.message, 'error');
    return false;
  }
}

async function removeProject(p) {
  if (!(await confirmBox(`刪除專案「${p.name}」？\n圖層與歷史紀錄會一起刪除，無法復原；已匯出的檔案不受影響。`, '刪除'))) return false;
  try {
    await api.del(`/api/p/${p.id}`);
    if (p.id === state.pid) closeProject();
    toast('已刪除專案', 'ok');
    return true;
  } catch (e) {
    toast(e.message, 'error');
    return false;
  }
}

/** One project as a card. after() runs when the list changed. */
function card(p, pick, after) {
  return h('div', { class: 'card', title: p.name, onclick: () => pick(p) },
    h('img', { src: `/api/p/${p.id}/thumb?v=${p.modified}`, alt: '', loading: 'lazy' }),
    h('div', { class: 'meta' }, h('b', { text: p.name }),
      h('span', { text: `${p.width} × ${p.height}　${p.layers} 層　${fmtTime(p.modified)}` })),
    h('button', { class: 'x', text: '✕', title: '刪除專案',
      onclick: async (e) => { e.stopPropagation(); if (await removeProject(p)) after(); } }));
}

export function newBlank() {
  dialog((close) => {
    const name = h('input', { type: 'text', value: '未命名', placeholder: '專案名稱' });
    const w = h('input', { type: 'number', min: 16, max: state.meta.max_side, value: 1024 });
    const ht = h('input', { type: 'number', min: 16, max: state.meta.max_side, value: 1024 });
    const create = async () => {
      try {
        await newProject(name.value.trim() || '未命名', Number(w.value), Number(ht.value));
        close();
      } catch (e) {
        toast(e.message, 'error');
      }
    };
    return h('div', null,
      h('h3', { text: '新增空白畫布' }),
      field('名稱', name),
      h('div', { class: 'grid2' }, field('寬（像素）', w), field('高（像素）', ht)),
      h('div', { class: 'wrap' }, SIZES.map(([label, sw, sh]) => h('button', { class: 'chip', text: label, onclick: () => { w.value = sw; ht.value = sh; } }))),
      h('div', { class: 'actions' }, button('取消', close), button('建立', create, 'accent')));
  });
}

export async function showProjects() {
  const list = await fetchList();
  dialog((close) => {
    const pick = async (p) => {
      try {
        await openProject(p.id);
        close();
      } catch (e) {
        toast(e.message, 'error');
      }
    };
    return h('div', null,
      h('h3', { text: `專案（${list.length}）` }),
      list.length ? h('div', { class: 'cards', style: { width: '100%', maxHeight: '62vh', overflowY: 'auto' } }, list.map((p) => card(p, pick, showProjects)))
        : h('div', { class: 'empty', text: '還沒有專案。' }),
      h('div', { class: 'actions' },
        h('span', { class: 'left' }, button('新增空白畫布', newBlank)),
        state.pid && button('改名目前專案', async () => { await renameProject(state.pid, state.doc.name); showProjects(); }),
        state.pid && button('回到開始畫面', () => { closeProject(); close(); }),
        button('關閉', close, 'accent')));
  }, true);
}

/* ---------- start screen ---------- */

async function drawStart() {
  const box = $('#start');
  box.hidden = Boolean(state.pid);
  $('#zoombar').hidden = !state.pid;
  if (state.pid) return;
  const list = await fetchList();
  if (state.pid) return; // a project was opened while the list loaded
  const prompt = h('input', { type: 'text', placeholder: '或者用一句話生成一張圖，例如：一隻戴紅圍巾的柴犬坐在雪地裡',
    onkeydown: (e) => { if (e.key === 'Enter' && !e.isComposing) make(); } });
  const make = () => {
    if (!prompt.value.trim()) { toast('請先描述想要的畫面', 'warn'); prompt.focus(); return; }
    quickGenerate(prompt.value.trim());
  };
  const drop = h('div', { class: 'drop', onclick: () => $('#file-open').click() },
    h('strong', { text: '把圖片拖到這裡，或點一下選擇檔案' }), h('br'),
    'PNG、JPG、WEBP，也可以直接 Ctrl+V 貼上');
  clear(box).append(
    h('h1', null, 'Peel', h('span', { text: 'Studio' })),
    h('p', { class: 'lead', text: '把一張圖拆成圖層、改字、換材質、重打光、做貼紙，或直接跟 AI 助理說想要的結果。' }),
    drop,
    h('div', { class: 'start-make' }, prompt, h('button', { class: 'accent op', text: '用文字生成', onclick: make })),
    button('新增空白畫布', newBlank, 'ghost'),
    ...(list.length ? [h('p', { class: 'lead', text: '最近的專案' }),
      h('div', { class: 'cards' }, list.slice(0, 24).map((p) => card(p, (q) => openProject(q.id).catch((e) => toast(e.message, 'error')), drawStart)))] : []));
}

/** Images dropped on the window or pasted: a new project when none is open, otherwise a new layer. */
function wireDropPaste() {
  const picture = (items) => [...(items || [])].find((f) => /^image\//.test(f.type || ''));
  let depth = 0;
  const mark = (flag) => { const d = $('#start .drop'); if (d) d.classList.toggle('over', flag); };
  window.addEventListener('dragenter', (e) => { e.preventDefault(); depth += 1; mark(true); });
  window.addEventListener('dragleave', () => { depth = Math.max(0, depth - 1); if (!depth) mark(false); });
  window.addEventListener('dragover', (e) => e.preventDefault());
  window.addEventListener('drop', (e) => {
    e.preventDefault();
    depth = 0;
    mark(false);
    const file = picture(e.dataTransfer && e.dataTransfer.files);
    if (file) addImage(file);
    else toast('請拖入 PNG、JPG 或 WEBP 圖片', 'warn');
  });
  window.addEventListener('paste', (e) => {
    const file = picture(e.clipboardData && e.clipboardData.files);
    if (!file) return; // ordinary text paste into a field
    e.preventDefault();
    addImage(file);
  });
}

export function initProjects() {
  on('project', drawStart);
  wireDropPaste();
  drawStart();
}
