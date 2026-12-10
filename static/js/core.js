// Running operations, loading documents and switching projects: what every panel goes through.
import * as api from './api.js';
import { state, emit, hasSelection } from './state.js';
import { toast } from './ui.js';

let shown = ''; // the last document read from the server, as text, to tell a real change from a re-read
let gen = 0;    // bumps with every document shown, so a background read started before it is dropped

function setDoc(doc) {
  shown = JSON.stringify(doc);
  gen += 1;
  state.doc = doc;
  if (!doc.layers.some((l) => l.id === state.active)) {
    state.active = doc.layers.length ? doc.layers[doc.layers.length - 1].id : null;
  }
  emit('doc', doc);
}

export async function refresh() {
  if (!state.pid) return;
  setDoc(await api.get(`/api/p/${state.pid}`));
}

/** Which document is on screen now: pass it back to adopt() with a document read in the background. */
export const docGen = () => gen;

/** Show a document that live sync read in the background -> whether it was shown. It is dropped when the
 *  project changed, a newer document was shown since the read began, this page has work of its own going,
 *  or nothing changed. */
export function adopt(doc, since) {
  if (!doc || doc.id !== state.pid || since !== gen || state.busy || api.ownPending()) return false;
  if (JSON.stringify(doc) === shown) return false;
  setDoc(doc);
  return true;
}

export async function openProject(pid) {
  const doc = await api.get(`/api/p/${pid}`);
  state.pid = pid;
  state.active = null;
  state.texts = { items: [], layers: [], current: null };
  state.sel = { ...state.sel, points: [], levels: 0, level: null };
  localStorage.setItem('peel.pid', pid);
  emit('project', pid);
  setDoc(doc);
}

export function closeProject() {
  state.pid = null;
  state.doc = null;
  state.active = null;
  localStorage.removeItem('peel.pid');
  emit('project', null);
}

function setBusy(busy) {
  state.busy = busy;
  document.body.classList.toggle('busy', Boolean(busy));
  emit('busy', busy);
}

/** Start a job and follow it to the end -> the finished job view. One job at a time from this page. */
export async function track(label, light, start) {
  if (state.busy) {
    toast('目前有工作在進行，請等它完成或按「取消」', 'warn');
    return null;
  }
  setBusy({ label, light, id: null, progress: 0, message: '' });
  try {
    const job = await start();
    return await api.follow(job, (j) => setBusy({ label, light, id: j.id, progress: j.progress || 0,
      message: j.status === 'queued' && j.ahead ? `排隊中，前面還有 ${j.ahead} 個工作` : j.message || '' }));
  } finally {
    setBusy(null);
  }
}

const tidy = (params) => Object.fromEntries(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== ''));

/** Run one operation of the catalogue on the open project -> its result, or null when it failed (a toast says why).
 *  opts: quiet (no success toast), stay (do not follow a result into its new project). */
export async function runOp(name, params = {}, opts = {}) {
  if (!state.pid) {
    toast('請先開啟圖片或建立專案', 'warn');
    return null;
  }
  const spec = state.ops[name] || { title: name, light: false };
  const pid = state.pid;
  try {
    const job = await track(spec.title, spec.light, () => api.post(`/api/p/${pid}/run/${name}`, tidy(params)));
    if (!job) return null;
    const result = job.result || {};
    if (result.project && result.project !== pid && !opts.stay) {
      await openProject(result.project);
      toast(`${result.message || '完成'}\n已切換到新專案`, 'ok');
    } else {
      await refresh();
      if (!opts.quiet) toast(result.message, 'ok');
    }
    return result;
  } catch (e) {
    toast(e.status === 409 ? '已取消' : e.message, e.status === 409 ? 'warn' : 'error');
    await refresh().catch(() => {});
    return null;
  }
}

/** Which layer an operation should act on: with a selection the server picks the layer under it,
 *  otherwise the active layer. */
export const scope = () => (hasSelection() || !state.active ? {} : { layer: state.active });

export async function cancelJob() {
  if (!state.busy || !state.busy.id) return;
  try {
    const r = await api.cancel(state.busy.id);
    toast(r.message, 'warn');
  } catch (e) {
    toast(e.message, 'error');
  }
}

const baseName = (file) => (file.name || '圖片').replace(/\.[^.]+$/, '').slice(0, 60) || '圖片';

/** An image file: a new project when none is open, otherwise a new layer. */
export async function addImage(file, asProject = false) {
  if (!file || !/^image\//.test(file.type || '')) {
    toast('請選擇 PNG、JPG 或 WEBP 圖片', 'warn');
    return;
  }
  const name = encodeURIComponent(baseName(file));
  try {
    if (!state.pid || asProject) {
      const r = await api.post(`/api/projects/upload?name=${name}`, file);
      await openProject(r.project.id);
      toast(r.note || '已開啟圖片', r.note ? 'warn' : 'ok');
    } else {
      const r = await api.post(`/api/p/${state.pid}/upload?name=${name}`, file);
      state.active = r.layer;
      await refresh();
      toast(r.note ? `${r.message}\n${r.note}` : r.message, 'ok');
    }
  } catch (e) {
    toast(e.message, 'error');
  }
}

export async function newProject(name, width, height) {
  const r = await api.post('/api/projects', { name, width, height });
  await openProject(r.project.id);
  return r.project.id;
}

export async function jumpHistory(cursor) {
  if (!state.pid || state.busy) return;
  try {
    await api.post(`/api/p/${state.pid}/history`, { cursor });
    await refresh();
  } catch (e) {
    toast(e.message, 'error');
  }
}

export async function loadFonts(refreshList = false) {
  const r = refreshList ? await api.post('/api/fonts/refresh') : await api.get('/api/fonts');
  state.fonts = r.fonts || [];
  emit('fonts', state.fonts);
  return r;
}

export async function loadLights(fresh = false) {
  try {
    state.lights = await api.get(`/api/status${fresh ? '?fresh=1' : ''}`);
  } catch {
    state.lights = { offline: true };
  }
  emit('lights', state.lights);
  return state.lights;
}
