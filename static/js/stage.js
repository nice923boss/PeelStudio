// The canvas area: layers as positioned images, zoom and pan, the move tool with its transform handles,
// and the pointer dispatch other tools plug into.
import { state, on, emit, setActive, activeLayer } from './state.js';
import { $, h, isTyping } from './ui.js';
import { runOp } from './core.js';

const stage = $('#stage');
const world = $('#world');
const layersEl = $('#layers');
const frame = $('#frame');
const nodes = new Map();   // layer id -> <img>
const decoded = new Set(); // asset urls the browser has loaded and decoded
let loading = 0;           // bumps with every preload, so only the latest one renders
const tools = {};          // name -> { down(event, point) -> { move, up } | null, cursor }
let drag = null;
let space = false;
let sizeKey = '';
let fitted = false;        // the view is the one fit() chose, so a resized stage fits again
let seen = { w: 0, h: 0 }; // stage size at the last resize
const touches = new Map(); // touch pointer id -> latest client point, for two-finger zoom and pan on phones
let pinch = null;          // { dist, mx, my } while two fingers are on the canvas

/** A tool gets pointer-down on the canvas and may return { move(e, pt), up(e, pt) } to follow the drag. */
export function registerTool(name, tool) {
  tools[name] = tool;
}

/** Pointer position in document pixels. */
export function toWorld(e) {
  const r = stage.getBoundingClientRect();
  return [(e.clientX - r.left - state.view.x) / state.view.zoom, (e.clientY - r.top - state.view.y) / state.view.zoom];
}

export const inCanvas = ([x, y]) => Boolean(state.doc) && x >= 0 && y >= 0 && x < state.doc.width && y < state.doc.height;

// ---- layers ----------------------------------------------------------------------------------------

function styleLayer(img, l) {
  Object.assign(img.style, {
    left: `${l.x}px`, top: `${l.y}px`, width: `${l.w}px`, height: `${l.h}px`,
    transform: l.rot ? `rotate(${l.rot}deg)` : '', opacity: String(l.opacity ?? 1), display: l.visible === false ? 'none' : '',
  });
}

function renderLayers() {
  const doc = state.doc;
  if (!doc) {
    layersEl.replaceChildren();
    nodes.clear();
    return;
  }
  // a split or an edit swaps several layers at once: keep the old picture until every new image can show
  // together, otherwise the canvas flashes half-loaded layers on a transparent ground
  const missing = doc.layers.map((l) => `/api/p/${state.pid}/asset/${l.asset}`).filter((s) => !decoded.has(s));
  if (missing.length) {
    const token = ++loading;
    Promise.all(missing.map((s) => {
      const im = new Image();
      im.src = s;
      return im.decode().catch(() => {}).then(() => decoded.add(s));
    })).then(() => { if (token === loading && state.doc === doc) renderLayers(); });
    if (layersEl.children.length && sizeKey.startsWith(`${state.pid}:`)) return;
  }
  world.style.width = `${doc.width}px`;
  world.style.height = `${doc.height}px`;
  $('#overlay').setAttribute('viewBox', `0 0 ${doc.width} ${doc.height}`);
  const seen = new Set();
  doc.layers.forEach((l, i) => {
    let img = nodes.get(l.id);
    if (!img) {
      img = h('img', { alt: '', draggable: 'false' });
      nodes.set(l.id, img);
    }
    const src = `/api/p/${state.pid}/asset/${l.asset}`;
    if (img.dataset.src !== src) {
      img.dataset.src = src;
      img.src = src;
    }
    styleLayer(img, l);
    if (layersEl.children[i] !== img) layersEl.insertBefore(img, layersEl.children[i] || null);
    seen.add(l.id);
  });
  for (const [id, img] of nodes) {
    if (!seen.has(id)) {
      img.remove();
      nodes.delete(id);
    }
  }
}

// ---- view ------------------------------------------------------------------------------------------

function applyView() {
  const { zoom, x, y } = state.view;
  world.style.transform = `translate(${x}px, ${y}px) scale(${zoom})`;
  $('#zoom-label').textContent = `${Math.round(zoom * 100)}%`;
  placeFrame();
  emit('view', state.view);
}

function zoomAt(factor, cx, cy) {
  const zoom = Math.min(16, Math.max(0.05, state.view.zoom * factor));
  const k = zoom / state.view.zoom;
  state.view = { zoom, x: cx - (cx - state.view.x) * k, y: cy - (cy - state.view.y) * k };
  fitted = false;
  applyView();
}

function zoomCentre(factor) {
  const r = stage.getBoundingClientRect();
  zoomAt(factor, r.width / 2, r.height / 2);
}

export function fit(actual = false) {
  if (!state.doc) return;
  const r = stage.getBoundingClientRect();
  const { width, height } = state.doc;
  const zoom = actual ? 1 : Math.max(0.05, Math.min((r.width - 48) / width, (r.height - 48) / height, 1));
  state.view = { zoom, x: (r.width - width * zoom) / 2, y: (r.height - height * zoom) / 2 };
  fitted = !actual;
  applyView();
}

/** The stage changed size (window resized, assistant opened): fit again, or keep the same spot in the middle. */
function resized() {
  const r = stage.getBoundingClientRect();
  const [dw, dh] = [r.width - seen.w, r.height - seen.h];
  seen = { w: r.width, h: r.height };
  if (!state.doc || !r.width || (!dw && !dh)) return;
  if (fitted) {
    fit();
    return;
  }
  state.view = { ...state.view, x: state.view.x + dw / 2, y: state.view.y + dh / 2 };
  applyView();
}

// ---- frame of the active layer ---------------------------------------------------------------------

function placeFrame(shown) {
  const l = shown || activeLayer();
  if (!l || l.visible === false || state.tool !== 'move') {
    frame.hidden = true;
    return;
  }
  const { zoom, x, y } = state.view;
  frame.hidden = false;
  frame.classList.toggle('locked', Boolean(l.locked));
  Object.assign(frame.style, {
    left: `${x + l.x * zoom}px`, top: `${y + l.y * zoom}px`, width: `${l.w * zoom}px`, height: `${l.h * zoom}px`,
    transform: `rotate(${l.rot || 0}deg)`,
  });
}

/** Show a layer as it would be, before the server has it (while dragging). */
function live(l) {
  const img = nodes.get(l.id);
  if (img) styleLayer(img, l);
  placeFrame(l);
}

const setProps = (l, value) => runOp('layer', { action: 'props', layer: l.id, value }, { quiet: true });

// ---- hit testing -----------------------------------------------------------------------------------

/** A document point in the layer's own, unrotated box (0..w, 0..h). */
function toLayer(l, [px, py]) {
  const a = (-(l.rot || 0) * Math.PI) / 180;
  const dx = px - (l.x + l.w / 2);
  const dy = py - (l.y + l.h / 2);
  return [dx * Math.cos(a) - dy * Math.sin(a) + l.w / 2, dx * Math.sin(a) + dy * Math.cos(a) + l.h / 2];
}

const probe = document.createElement('canvas');
probe.width = probe.height = 1;
const probeCtx = probe.getContext('2d', { willReadFrequently: true });

function opaqueAt(l, u, v) {
  const img = nodes.get(l.id);
  if (!img || !img.complete || !img.naturalWidth) return true;
  probeCtx.clearRect(0, 0, 1, 1);
  probeCtx.drawImage(img, Math.floor((u / l.w) * img.naturalWidth), Math.floor((v / l.h) * img.naturalHeight), 1, 1, 0, 0, 1, 1);
  return probeCtx.getImageData(0, 0, 1, 1).data[3] > 10;
}

function inBox(l, pt) {
  const [u, v] = toLayer(l, pt);
  return u >= 0 && v >= 0 && u < l.w && v < l.h ? [u, v] : null;
}

/** Topmost visible, unlocked layer with something drawn under the point. */
export function layerAt(pt) {
  const layers = state.doc ? state.doc.layers : [];
  for (let i = layers.length - 1; i >= 0; i -= 1) {
    const l = layers[i];
    if (l.visible === false || l.locked) continue;
    const uv = inBox(l, pt);
    if (uv && (l.kind === 'text' || opaqueAt(l, uv[0], uv[1]))) return l;
  }
  return null;
}

// ---- move tool and handles -------------------------------------------------------------------------

registerTool('move', {
  down(e, pt) {
    if (e.button !== 0) return null;
    const cur = activeLayer();
    const l = layerAt(pt) || (cur && !cur.locked && cur.visible !== false && inBox(cur, pt) ? cur : null);
    if (!l) return null;
    setActive(l.id);
    let next = null;
    return {
      move(ev, p) {
        if (!next && Math.hypot(ev.clientX - e.clientX, ev.clientY - e.clientY) < 4) return;
        next = { ...l, x: Math.round(l.x + p[0] - pt[0]), y: Math.round(l.y + p[1] - pt[1]) };
        live(next);
      },
      up() {
        if (next) setProps(l, { x: next.x, y: next.y });
      },
    };
  },
});

function rotateDrag(l) {
  const cx = l.x + l.w / 2;
  const cy = l.y + l.h / 2;
  let next = null;
  return {
    move(ev, p) {
      let deg = (Math.atan2(p[1] - cy, p[0] - cx) * 180) / Math.PI + 90;
      if (ev.shiftKey) deg = Math.round(deg / 15) * 15;
      deg = ((((deg + 180) % 360) + 360) % 360) - 180;
      next = { ...l, rot: Math.round(deg * 100) / 100 };
      live(next);
    },
    up() {
      if (next) setProps(l, { rot: next.rot });
    },
  };
}

/** Resize from a corner: the opposite corner stays where it is, also on a rotated layer. */
function resizeDrag(l, corner) {
  const th = ((l.rot || 0) * Math.PI) / 180;
  const cos = Math.cos(th);
  const sin = Math.sin(th);
  const sx = corner.includes('e') ? 1 : -1;
  const sy = corner.includes('s') ? 1 : -1;
  const cx = l.x + l.w / 2;
  const cy = l.y + l.h / 2;
  const ax = cx + (-sx * l.w / 2) * cos - (-sy * l.h / 2) * sin;
  const ay = cy + (-sx * l.w / 2) * sin + (-sy * l.h / 2) * cos;
  let next = null;
  return {
    move(ev, p) {
      const dx = p[0] - ax;
      const dy = p[1] - ay;
      let w = Math.max(4, (dx * cos + dy * sin) * sx);
      let hgt = Math.max(4, (-dx * sin + dy * cos) * sy);
      if (!(ev.shiftKey && l.kind !== 'text')) {
        const k = Math.max(w / l.w, hgt / l.h);
        w = l.w * k;
        hgt = l.h * k;
      }
      const ncx = ax + (sx * w / 2) * cos - (sy * hgt / 2) * sin;
      const ncy = ay + (sx * w / 2) * sin + (sy * hgt / 2) * cos;
      next = { ...l, x: Math.round(ncx - w / 2), y: Math.round(ncy - hgt / 2), w: Math.round(w), h: Math.round(hgt) };
      live(next);
    },
    up() {
      if (next) setProps(l, { x: next.x, y: next.y, w: next.w, h: next.h });
    },
  };
}

function panDrag(e) {
  const { x, y } = state.view;
  stage.style.cursor = 'grabbing';
  return {
    move(ev) {
      state.view = { ...state.view, x: x + ev.clientX - e.clientX, y: y + ev.clientY - e.clientY };
      fitted = false;
      applyView();
    },
    up: setCursor,
  };
}

/** Move the active layer by a few pixels (arrow keys). */
export function nudge(dx, dy) {
  const l = activeLayer();
  if (l && !l.locked && !state.busy) setProps(l, { x: l.x + dx, y: l.y + dy });
}

// ---- pointer dispatch ------------------------------------------------------------------------------

function setCursor() {
  stage.style.cursor = space ? 'grab' : (tools[state.tool] && tools[state.tool].cursor) || '';
}

/** A second finger turns the touch into zoom and pan: what the first finger started is dropped, not applied. */
function pinchStart() {
  drag = null;
  renderLayers();
  placeFrame();
  for (const n of $('#overlay').querySelectorAll('.draft')) n.remove();
  const [a, b] = [...touches.values()];
  pinch = { dist: Math.hypot(a.x - b.x, a.y - b.y) || 1, mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2 };
}

function pinchMove() {
  const [a, b] = [...touches.values()];
  const r = stage.getBoundingClientRect();
  const dist = Math.hypot(a.x - b.x, a.y - b.y) || 1;
  const [mx, my] = [(a.x + b.x) / 2, (a.y + b.y) / 2];
  state.view = { ...state.view, x: state.view.x + mx - pinch.mx, y: state.view.y + my - pinch.my };
  zoomAt(dist / pinch.dist, mx - r.left, my - r.top);
  pinch = { dist, mx, my };
}

function pointerDown(e) {
  if (!state.doc || e.target.closest('#jobcard')) return;
  stage.setPointerCapture(e.pointerId);
  if (e.pointerType === 'touch') {
    touches.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (touches.size === 2) pinchStart();
    if (touches.size > 1) return;
  }
  if (e.button === 1 || (e.button === 0 && space)) {
    e.preventDefault();
    drag = panDrag(e);
    return;
  }
  if (state.busy) return;
  const handle = e.target.closest('.hd');
  if (handle) {
    const l = activeLayer();
    if (e.button === 0 && l && !l.locked) drag = handle.dataset.h === 'rot' ? rotateDrag(l) : resizeDrag(l, handle.dataset.h);
    return;
  }
  const tool = tools[state.tool];
  drag = (tool && tool.down && tool.down(e, toWorld(e))) || null;
}

function pointerMove(e) {
  if (touches.has(e.pointerId)) {
    touches.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pinch) {
      if (touches.size === 2) pinchMove();
      return;
    }
  }
  if (drag && drag.move) drag.move(e, toWorld(e));
}

function pointerUp(e) {
  touches.delete(e.pointerId);
  if (pinch) {
    if (!touches.size) pinch = null;
    return;
  }
  const d = drag;
  drag = null;
  if (d && d.up) d.up(e, toWorld(e));
}

export function initStage() {
  stage.addEventListener('pointerdown', pointerDown);
  stage.addEventListener('pointermove', pointerMove);
  stage.addEventListener('pointerup', pointerUp);
  stage.addEventListener('pointercancel', pointerUp);
  stage.addEventListener('contextmenu', (e) => e.preventDefault());
  stage.addEventListener('wheel', (e) => {
    e.preventDefault();
    if (!state.doc) return;
    const r = stage.getBoundingClientRect();
    zoomAt(e.deltaY < 0 ? 1.1 : 1 / 1.1, e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });
  stage.addEventListener('dblclick', (e) => {
    if (state.tool !== 'move' || state.busy || !state.doc) return;
    const l = layerAt(toWorld(e));
    if (l && l.kind === 'text') emit('edit-text', l.id);
  });

  window.addEventListener('keydown', (e) => {
    if (e.code !== 'Space' || isTyping()) return;
    e.preventDefault();
    space = true;
    setCursor();
  });
  window.addEventListener('keyup', (e) => {
    if (e.code !== 'Space') return;
    space = false;
    if (!drag) setCursor();
  });

  $('#zoom-out').addEventListener('click', () => zoomCentre(1 / 1.25));
  $('#zoom-in').addEventListener('click', () => zoomCentre(1.25));
  $('#zoom-fit').addEventListener('click', () => fit());
  $('#zoom-100').addEventListener('click', () => fit(true));
  new ResizeObserver(resized).observe(stage);

  on('doc', (doc) => {
    renderLayers();
    const key = `${state.pid}:${doc.width}x${doc.height}`;
    if (key !== sizeKey) {
      sizeKey = key;
      fit();
    } else {
      placeFrame();
    }
  });
  on('project', (pid) => {
    if (pid) return;
    sizeKey = '';
    renderLayers();
    frame.hidden = true;
  });
  on('active', () => placeFrame());
  on('tool', () => {
    placeFrame();
    setCursor();
  });
}
