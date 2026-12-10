// Live sync of the teacher's page with work that other programs (Claude Code, tools/peel_client.py, curl)
// send to the open project: their jobs show in the job card, and the picture, layers and history reload
// when such a job ends, or when the project changed without a job to see (undo, layer edits and other
// instant operations). The checks pause while the tab is hidden and while this page has work of its own.
import * as api from './api.js';
import { state, emit, on } from './state.js';
import { toast } from './ui.js';
import { refresh, openProject, closeProject, adopt, docGen } from './core.js';

const FAST = 700;  // ms between checks while a job of another program runs on the open project
const SLOW = 1500; // ms between checks otherwise: a change shows within about 2 seconds

const seen = new Map(); // id -> last view of a job of another program on the open project
let held = false;       // a pointer is down: reloading the document now would break a drag on the stage
let timer = null;
let running = false;

const title = (job) => `外部操作：${job.label || job.kind}`;
const quiet = () => !state.pid || state.busy || api.ownPending() || held;

/** The job card shows the first job of another program that is not instant (instant ones end too fast to see). */
function present() {
  const slow = [...seen.values()].filter((j) => !j.light);
  const job = slow.find((j) => j.status === 'running') || slow[0];
  const next = job ? {
    id: job.id, label: title(job), progress: job.progress || 0, more: slow.length - 1,
    message: job.status === 'queued' && job.ahead ? `排隊中，前面還有 ${job.ahead} 個工作` : job.message || '',
  } : null;
  if (JSON.stringify(next) === JSON.stringify(state.remote)) return;
  state.remote = next;
  emit('remote', next);
}

/** What changed in a document that moved on without a job to see. */
function describe(prev, next) {
  const was = prev && prev.history ? prev.history[prev.cursor] : null;
  const now = next.history ? next.history[next.cursor] : null;
  const old = prev && prev.history && prev.history.length === next.history.length ? prev.history[next.cursor] : null;
  if (now && old && old.time === now.time && next.cursor !== prev.cursor) {
    return `外部操作：${next.cursor < prev.cursor ? '復原' : '重做'}到「${now.label}」`;
  }
  if (now && (!was || was.time !== now.time)) return `外部操作：${now.label}`;
  return '外部操作更新了這個專案';
}

/** Jobs of another program that left the list of running jobs: say how they ended and show the result. */
async function finish(pid, ids) {
  let moved = null;
  let chat = false;
  for (const id of ids) {
    let job = seen.get(id);
    seen.delete(id);
    try {
      job = await api.peek(`/api/jobs/${id}`);
    } catch {
      // the server keeps the last 200 finished jobs: an older one is reported by its last view
    }
    const name = job.label || job.kind;
    const result = job.result || {};
    chat = chat || job.kind === 'chat';
    if (job.status === 'error') toast(`外部操作失敗：${name}\n${job.error || job.message || ''}`.trim(), 'error');
    else if (job.status === 'cancelled') toast(`外部操作已取消：${name}`, 'warn');
    else if (job.status === 'done') {
      toast(result.message ? `外部操作完成：${name}\n${result.message}` : `外部操作完成：${name}`, 'ok');
      if (result.project && result.project !== pid) moved = result.project;
    }
  }
  if (pid !== state.pid) return;
  if (moved) {
    await openProject(moved);
    toast('外部操作的結果在新專案，已切換過去', 'ok');
  } else {
    await refresh();
    if (chat) emit('chat');
  }
}

async function check() {
  const pid = state.pid;
  if (quiet()) return;
  const since = docGen();
  const [list, doc] = await Promise.all([api.peek('/api/jobs'), api.peek(`/api/p/${pid}`).catch((e) => e)]);
  // This page started work of its own or showed a newer document meanwhile: its jobs are not claimed yet.
  if (pid !== state.pid || quiet() || since !== docGen()) return;
  if (doc instanceof Error) {
    if (doc.status !== 404) throw doc;
    toast('這個專案已在別處刪除', 'warn');
    closeProject();
    return;
  }
  const live = new Set();
  for (const job of list.jobs || []) {
    if (job.project !== pid || api.isMine(job.id)) continue;
    live.add(job.id);
    seen.set(job.id, job);
  }
  const ended = [...seen.keys()].filter((id) => !live.has(id));
  if (ended.length) {
    await finish(pid, ended);
  } else {
    const before = state.doc;
    // A job of another program still runs: the picture follows it, the toast waits for its end.
    if (adopt(doc, since) && !seen.size) toast(describe(before, doc), 'info');
  }
  present();
}

async function tick() {
  timer = null;
  if (running || document.hidden) return; // a hidden tab resumes on visibilitychange
  running = true;
  try {
    await check();
  } catch {
    // The server did not answer: the status lights in the footer already say so; try again next time.
  } finally {
    running = false;
    schedule();
  }
}

function schedule(ms) {
  clearTimeout(timer);
  timer = setTimeout(tick, ms ?? (seen.size ? FAST : SLOW));
}

/** Teacher's page only: the classroom page of a student never shows the teacher's own work. */
export function initSync() {
  window.addEventListener('pointerdown', () => { held = true; }, true);
  for (const type of ['pointerup', 'pointercancel']) window.addEventListener(type, () => { held = false; }, true);
  window.addEventListener('blur', () => { held = false; });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) schedule(0); });
  on('project', () => {
    seen.clear();
    present();
  });
  schedule();
}
