// The selection: its tint on the canvas, and the click / box / lasso tools that make one.
import { state, on, emit } from './state.js';
import { $, svg, toast } from './ui.js';
import { runOp } from './core.js';
import { registerTool, inCanvas } from './stage.js';

const canvas = $('#sel-canvas');
const overlay = $('#overlay');
const marks = svg('g');
let shown = '';
let seen = { pid: null, rev: '', v: null };
let filled = false;

// ---- the tint --------------------------------------------------------------------------------------

function wipe() {
  shown = '';
  canvas.width = canvas.height = 1;
}

/** A new selection is tinted. A project just opened, or a picture that changed since, shows the outline only,
 *  so the tint never colours what the user is judging. */
function track(doc) {
  const step = doc.history && doc.history[doc.cursor];
  const now = { pid: state.pid, rev: `${doc.cursor}:${step ? step.time : ''}`, v: doc.selection ? doc.selection.v : null };
  if (seen.pid !== now.pid || seen.rev !== now.rev) filled = false;
  else if (seen.v !== now.v) filled = true;
  seen = now;
}

async function drawSelection() {
  const doc = state.doc;
  if (doc) track(doc);
  if (!doc || !doc.selection || !doc.selection.active) {
    wipe();
    return;
  }
  const fill = filled ? 0.35 : 0;
  const key = `${state.pid}:${doc.selection.v}:${doc.width}x${doc.height}:${fill}`;
  if (key === shown) return;
  shown = key;
  const img = new Image();
  img.src = `/api/p/${state.pid}/selection.png?v=${doc.selection.v}`;
  try {
    await img.decode();
  } catch {
    if (shown === key) wipe();
    return;
  }
  if (shown !== key) return;
  const k = Math.min(1, 1536 / Math.max(doc.width, doc.height));
  const w = Math.max(1, Math.round(doc.width * k));
  const hgt = Math.max(1, Math.round(doc.height * k));
  canvas.width = w;
  canvas.height = hgt;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(img, 0, 0, w, hgt);
  const data = ctx.getImageData(0, 0, w, hgt);
  const d = data.data;
  const lum = new Uint8Array(w * hgt);
  for (let i = 0; i < lum.length; i += 1) lum[i] = d[i * 4];
  for (let y = 0; y < hgt; y += 1) {
    for (let x = 0; x < w; x += 1) {
      const i = y * w + x;
      const inside = lum[i] >= 128;
      const edge = (x > 0 && lum[i - 1] >= 128 !== inside) || (x < w - 1 && lum[i + 1] >= 128 !== inside)
        || (y > 0 && lum[i - w] >= 128 !== inside) || (y < hgt - 1 && lum[i + w] >= 128 !== inside);
      const o = i * 4;
      d[o] = edge ? 30 : 56;
      d[o + 1] = edge ? 110 : 132;
      d[o + 2] = 255;
      d[o + 3] = edge ? 255 : Math.round(lum[i] * fill);
    }
  }
  ctx.putImageData(data, 0, 0);
  if (!fill) {  // outline only: thicken it to 3 px so it stays visible when zoomed out
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) ctx.drawImage(canvas, dx, dy);
  }
}

// ---- click points ----------------------------------------------------------------------------------

function drawPoints() {
  marks.replaceChildren();
  if (state.tool !== 'click') return;
  const r = 5 / state.view.zoom;
  for (const [x, y, keep] of state.sel.points) {
    marks.append(svg('circle', { class: `pt ${keep ? 'pos' : 'neg'}`, cx: x, cy: y, r, 'stroke-width': 2 / state.view.zoom }));
  }
}

function setSel(patch) {
  state.sel = { ...state.sel, ...patch };
  emit('sel', state.sel);
}

const noPoints = { points: [], levels: 0, level: null };

async function runClick(points, level) {
  const combine = state.sel.combine;
  const r = await runOp('select', { mode: 'click', points, combine, level }, { quiet: true });
  if (!r) return;
  setSel(combine === 'replace' ? { points, levels: r.levels || 0, level: r.level ?? null } : noPoints);
}

function clickSelect(pt, exclude, more) {
  const p = [Math.round(pt[0]), Math.round(pt[1]), exclude ? 0 : 1];
  const sel = state.sel;
  if (sel.combine !== 'replace') {
    runClick([[p[0], p[1], 1]], null);
  } else if (exclude && !sel.points.length) {
    toast('先用左鍵點一下要選的東西，再用右鍵排除不要的部分', 'warn');
  } else {
    runClick(exclude || more ? [...sel.points, p] : [p], null);
  }
}

/** Same click points, another size of the object (0 small, 1 medium, 2 large). */
export function pickLevel(level) {
  if (state.sel.points.length) runClick(state.sel.points, level);
}

/** Any other way of selecting (text, all, invert, clear, layer): the click points no longer describe it. */
export async function selectWith(params, quiet = true) {
  const r = await runOp('select', params, { quiet });
  if (r) setSel(noPoints);
  return r;
}

export function setCombine(combine) {
  setSel({ combine, ...noPoints });
}

// ---- tools -----------------------------------------------------------------------------------------

const clamp = (v, max) => Math.min(max, Math.max(0, Math.round(v)));

registerTool('click', {
  cursor: 'crosshair',
  down(e, pt) {
    if ((e.button === 0 || e.button === 2) && inCanvas(pt)) clickSelect(pt, e.button === 2 || e.altKey, e.shiftKey);
    return null;
  },
});

registerTool('box', {
  cursor: 'crosshair',
  down(e, pt) {
    if (e.button !== 0) return null;
    const rect = svg('rect', { class: 'draft' });
    marks.append(rect);
    let end = pt;
    return {
      move(ev, p) {
        end = p;
        rect.setAttribute('x', Math.min(pt[0], end[0]));
        rect.setAttribute('y', Math.min(pt[1], end[1]));
        rect.setAttribute('width', Math.abs(end[0] - pt[0]));
        rect.setAttribute('height', Math.abs(end[1] - pt[1]));
      },
      up() {
        rect.remove();
        const { width, height } = state.doc;
        const box = [clamp(Math.min(pt[0], end[0]), width), clamp(Math.min(pt[1], end[1]), height),
          clamp(Math.max(pt[0], end[0]), width), clamp(Math.max(pt[1], end[1]), height)];
        if (box[2] - box[0] < 3 || box[3] - box[1] < 3) return;
        selectWith({ mode: 'box', box, combine: state.sel.combine });
      },
    };
  },
});

registerTool('lasso', {
  cursor: 'crosshair',
  down(e, pt) {
    if (e.button !== 0) return null;
    const path = svg('path', { class: 'draft' });
    marks.append(path);
    const pts = [pt];
    return {
      move(ev, p) {
        const last = pts[pts.length - 1];
        if (Math.hypot(p[0] - last[0], p[1] - last[1]) * state.view.zoom < 3) return;
        pts.push(p);
        path.setAttribute('d', `M${pts.map((q) => `${q[0].toFixed(1)} ${q[1].toFixed(1)}`).join('L')}Z`);
      },
      up() {
        path.remove();
        if (pts.length < 3) return;
        const step = Math.ceil(pts.length / 200);
        const { width, height } = state.doc;
        const points = pts.filter((_, i) => i % step === 0).map(([x, y]) => [clamp(x, width), clamp(y, height)]);
        selectWith({ mode: 'lasso', points, combine: state.sel.combine, snap: state.sel.snap });
      },
    };
  },
});

export function initSelection() {
  overlay.append(marks);
  on('doc', () => {
    drawSelection();
    if (!state.doc.selection || !state.doc.selection.active) {
      if (state.sel.points.length) setSel(noPoints);
    }
  });
  on('project', (pid) => {
    if (!pid) wipe();
    marks.replaceChildren();
  });
  on('sel', drawPoints);
  on('view', drawPoints);
  on('tool', drawPoints);
}
