// Shared state of the page and a small publish / subscribe hub.
// Events: project (another project opened or closed), doc (document reloaded), active (active layer),
// tool (stage tool), busy (a job started, moved on or ended), view (zoom / pan), sel (selection tool state),
// texts (detected texts), panel (tool panel switched), lights (engine status),
// remote (a job sent by another program started, moved on or ended), chat (the assistant answered such a job).

export const state = {
  meta: null,          // GET /api/meta
  ops: {},             // name -> catalogue entry
  fonts: [],           // GET /api/fonts
  lights: {},          // GET /api/status
  pid: null,
  doc: null,
  active: null,        // id of the active layer
  tool: 'move',        // move | click | box | lasso
  panel: '生圖',
  busy: null,          // { label, light, id, progress, message }
  remote: null,        // a job on the open project sent by another program: { id, label, progress, message, more }
  view: { zoom: 1, x: 0, y: 0 },
  sel: { combine: 'replace', snap: true, points: [], levels: 0, level: null },
  texts: { items: [], layers: [], current: null },
};

const subs = {};

export function on(event, fn) {
  (subs[event] = subs[event] || []).push(fn);
}

export function emit(event, data) {
  for (const fn of subs[event] || []) {
    try {
      fn(data);
    } catch (e) {
      console.error(`handler of "${event}" failed`, e);
    }
  }
}

// Choice lists come from the server as [value, label]: the values differ by role, the positions do not.
export const engines = () => state.meta.engines.map((e) => [e.value, e.label]);
export const fills = () => state.meta.fills.map((f) => [f.value, f.label]); // auto, quick, redraw, none
export const fillValue = (i) => state.meta.fills[i].value;
export const isTeacher = () => state.meta.role === 'teacher';

/** The options this role may pick for `key` (the classroom narrows some lists). */
export function allowed(key, options) {
  const only = state.meta.caps[key];
  return only ? options.filter((o) => only.includes(Array.isArray(o) ? o[0] : o)) : options;
}

export const activeLayer = () => (state.doc ? state.doc.layers.find((l) => l.id === state.active) || null : null);
export const hasSelection = () => Boolean(state.doc && state.doc.selection && state.doc.selection.active);

export function setActive(id) {
  if (state.active === id) return;
  state.active = id;
  emit('active', id);
}

export function setTool(tool) {
  if (state.tool === tool) return;
  state.tool = tool;
  emit('tool', tool);
}
