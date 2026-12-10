// HTTP access to the PeelStudio API. Every write carries the X-Peel header the server asks for.

export class ApiError extends Error {
  constructor(message, status, data) {
    super(message);
    this.status = status;
    this.data = data || null;
  }
}

async function failure(res) {
  let data = null;
  try { data = await res.json(); } catch { /* not JSON */ }
  return new ApiError((data && data.error) || `伺服器沒有回應（HTTP ${res.status}）`, res.status, data);
}

// What this page itself is doing, so that live sync (sync.js) can tell its own work from work sent by other programs.
const mine = new Set(); // ids of the jobs this page started
let own = 0;            // requests of this page in flight that may change or reload a document

/** Remember the job a response describes (a queued or finished job, or an error that carries one). */
function claim(data) {
  const job = data && (data.job || data);
  if (job && typeof job.id === 'string' && job.kind && job.status) mine.add(job.id);
}

// Writes, and reads of a document or a job: the status lights and the classroom panel are left out.
const counted = (method, path) => method !== 'GET' || /^\/api\/(p|jobs)\//.test(path);

async function request(method, path, body, raw, quiet = false) {
  const headers = {};
  let payload;
  if (method !== 'GET') headers['X-Peel'] = '1';
  if (body instanceof Blob) {
    payload = body;
    headers['Content-Type'] = 'application/octet-stream';
  } else if (body !== undefined) {
    payload = JSON.stringify(body);
    headers['Content-Type'] = 'application/json';
  }
  const count = !quiet && counted(method, path);
  if (count) own += 1;
  try {
    let res;
    try {
      res = await fetch(path, { method, headers, body: payload });
    } catch {
      throw new ApiError('連不上 PeelStudio 伺服器：請確認程式還在執行', 0);
    }
    if (!res.ok) {
      if (denied && (res.status === 401 || res.status === 403)) denied(res.status);
      const err = await failure(res);
      if (!quiet) claim(err.data);
      throw err;
    }
    if (raw) return res;
    const data = await res.json();
    if (!quiet) claim(data);
    return data;
  } finally {
    if (count) own -= 1;
  }
}

/** A background read for live sync: it neither counts as this page's own work nor claims the jobs it sees. */
export const peek = (path) => request('GET', path, undefined, false, true);
/** Whether this page has a request in flight that may change or reload a document. */
export const ownPending = () => own > 0;
/** Whether this page started the job with this id. */
export const isMine = (id) => mine.has(id);

let denied = null;
/** Called with the status when the server turns a request away (401: not joined, 403: sharing is over). */
export const onDenied = (fn) => { denied = fn; };

export const get = (path) => request('GET', path);
export const post = (path, body = {}) => request('POST', path, body);
export const put = (path, body = {}) => request('PUT', path, body);
export const del = (path) => request('DELETE', path);
export const postRaw = (path, body = {}) => request('POST', path, body, true);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const LIVE = new Set(['queued', 'running']);

/** Follow a job until it is over -> the finished job view. An error or a cancel is thrown as ApiError. */
export async function follow(job, onProgress) {
  let view = job;
  while (LIVE.has(view.status)) {
    if (onProgress) onProgress(view);
    await sleep(350);
    view = await get(`/api/jobs/${view.id}`);
  }
  if (onProgress) onProgress(view);
  if (view.status === 'error') throw new ApiError(view.error || '操作失敗', view.fault ? 500 : 400, { job: view });
  if (view.status === 'cancelled') throw new ApiError('已取消', 409, { job: view });
  return view;
}

export const cancel = (jobId) => post(`/api/jobs/${jobId}/cancel`);
