// Panels that make something new or take the work out: 生成, 貼紙, 匯出. (Plain text-to-image is panel_generate.js.)
import * as api from './api.js';
import { state, on, setActive, isTeacher } from './state.js';
import { $, h, button, opButton, field, hint, group, row, select, segmented, check, slider, color, chips, fileList, toast, fmtSize, fmtTime } from './ui.js';
import { runOp, scope, newProject, openProject, closeProject, refresh } from './core.js';
import { register, live, rerender } from './panels.js';
import { fontPicker } from './text.js';

const textInput = (store, key, placeholder) => {
  const el = h('input', { type: 'text', placeholder, value: store[key] || '', oninput: () => { store[key] = el.value; } });
  return el;
};

export const textArea = (store, key, placeholder, rows = 4) => {
  const el = h('textarea', { rows, placeholder, oninput: () => { store[key] = el.value; } });
  el.value = store[key] || '';
  return el;
};

export const gap = (px = 8) => h('div', { style: { height: `${px}px` } });
export const ratios = () => Object.entries(state.meta.ratios).map(([name, [w, ht]]) => [name, `${name}（${w} × ${ht}）`]);
export const hasLayers = () => Boolean(state.doc && state.doc.layers.length);
const needPicture = (what) => h('div', { class: 'empty' }, what, gap(), button('開啟圖片', () => $('#file-open').click()));

/** Whole canvas or only the active layer, asked only when there is more than one layer. */
const sourcePick = (store, label = '來源') => live('doc', () => (state.doc && state.doc.layers.length > 1
  ? field(label, segmented([['all', '整張畫面'], ['layer', '只用目前圖層']], store.only, (v) => { store.only = v; })) : null));

const oneLayer = (store) => (store.only === 'layer' && state.doc.layers.length > 1 ? state.active : undefined);

/** Run an operation that can start from nothing: without a project a blank one is made for it,
 *  and thrown away again when the operation fails or puts its result into another project. */
export async function fromScratch(name, size, run) {
  if (state.pid) return run();
  let temp;
  try {
    temp = await newProject((name || '新作品').slice(0, 30), size[0], size[1]);
  } catch (e) {
    toast(e.message, 'error');
    return null;
  }
  const r = await run();
  if (!r || state.pid !== temp) {
    await api.del(`/api/p/${temp}`).catch(() => {});
    if (state.pid === temp) closeProject();
  }
  return r;
}

/* ---------- 生成 ---------- */

const gen = {
  tab: 'bo',
  bo: { prompt: '', strength: 0.85, mode: 'depth', only: 'all' },
  cs: { prompt: '', subject: '', ratio: '', fresh: true, only: 'all' },
  brand: { name: '', brief: '', palette: [], font: '', kit: null },
  comic: { notes: '', panels: 4, style: '' },
};

const TABS = [['bo', '白模轉寫實'], ['cs', '角色一致'], ['brand', '品牌套件'], ['comic', '漫畫']];

async function blockout() {
  const b = gen.bo;
  const r = await runOp('blockout', { prompt: b.prompt.trim(), strength: b.strength, mode: b.mode, layer: oneLayer(b) });
  if (r && r.layer) setActive(r.layer);
}

function blockoutTab() {
  const b = gen.bo;
  if (!hasLayers()) return needPicture('請先開啟白模、3D 草稿截圖或線稿');
  return group('白模轉寫實',
    hint('構圖與每個物體的位置不變，只換上材質與光線。結果是新圖層，原本的白模保留在下方。'),
    field('想要的樣子（選填）', textArea(b, 'prompt', '例如：台南老街的木造茶攤車，紅燈籠，傍晚暖光', 3)),
    field('依據', segmented([['depth', '遠近深度', '白模、3D 草稿'], ['canny', '線條', '線稿、草圖']], b.mode, (v) => { b.mode = v; })),
    field('貼合原構圖的程度', slider({ min: 0.5, max: 1, step: 0.05, value: b.strength, fmt: (v) => v.toFixed(2), oninput: (v) => { b.strength = v; } }),
      '數值越高越貼近原本的形狀，越低越自由'),
    sourcePick(b),
    gap(),
    opButton('渲染成寫實畫面', blockout),
    hint('需要繪圖引擎，約 40 到 60 秒。'));
}

function consistent() {
  const c = gen.cs;
  if (!c.prompt.trim()) { toast('請描述新的場景', 'warn'); return; }
  runOp('consistent', { prompt: c.prompt.trim(), subject: c.subject.trim(), ratio: c.fresh ? c.ratio : undefined,
    new_project: c.fresh, layer: oneLayer(c) });
}

function consistentTab() {
  const c = gen.cs;
  if (!hasLayers()) return needPicture('請先開啟（或生成）有角色或商品的圖');
  return group('角色／商品一致',
    hint('讓目前畫面裡的角色或商品出現在新的場景：長相、配色、畫風保持一致。'),
    field('新的場景與動作', textArea(c, 'prompt', '例如：在騎樓下的板凳上打盹；放在竹編托盤上，窗邊晨光', 3)),
    field('主角是什麼（選填）', textInput(c, 'subject', '例如：橘貓、茶葉罐'), '留空 = 畫面的主體'),
    sourcePick(c, '參考來源'),
    field('放在哪裡', segmented([['new', '另開新專案'], ['layer', '目前畫布的新圖層']], c.fresh ? 'new' : 'layer',
      (v) => { c.fresh = v === 'new'; rerender(); })),
    c.fresh && field('比例', select([['', '和目前畫布相同'], ...ratios()], c.ratio, (v) => { c.ratio = v; })),
    gap(),
    opButton('生成新場景', consistent),
    hint('需要繪圖引擎，約 40 到 50 秒。'));
}

async function brand() {
  const b = gen.brand;
  if (!b.name.trim()) { toast('請輸入品牌名稱', 'warn'); return; }
  const face = state.fonts.find((f) => f.key === b.font);
  const r = await fromScratch(b.name, [1024, 1024], () => runOp('brand', { name: b.name.trim(), brief: b.brief.trim(),
    palette: b.palette.length ? b.palette : undefined, font: face ? face.label : undefined }));
  if (!r) return;
  b.kit = r;
  rerender();
}

const swatch = (hex) => h('span', { title: hex, style: { display: 'inline-block', width: '18px', height: '18px', background: hex, border: '1px solid var(--line)', borderRadius: '3px', marginRight: '4px', verticalAlign: '-4px' } });

function brandTab() {
  const b = gen.brand;
  const setColor = (i, v) => { b.palette = b.palette.map((c, j) => (j === i ? v : c)); };
  return [
    group('品牌套件',
      hint('一次做出海報、專輯封面、社群圖三件素材：共用色票、字型與畫風，標題是可編輯的文字層。各自存成一個專案。'),
      field('品牌或活動名稱', textInput(b, 'name', '例如：巷仔內貓茶館')),
      field('品牌簡述', textArea(b, 'brief', '做什麼的、想要的感覺。例如：台南老屋茶館，懷舊、手作感、青綠配磚紅', 3)),
      field('指定色票（選填，最多 5 色）', h('div', null,
        b.palette.map((c, i) => row(color(c, (v) => setColor(i, v)),
          button('移除', () => { b.palette = b.palette.filter((_, j) => j !== i); rerender(); }, 'small fit'))),
        b.palette.length < 5 && button('加一個顏色', () => { b.palette = [...b.palette, '#1F3A2E']; rerender(); }, 'small')),
        '不指定就由 AI 配色'),
      field('標題字型（選填）', fontPicker(b.font, (v) => { b.font = v; }, { auto: '依風格自動選', sample: () => b.name || 'Brand 品牌' })),
      gap(),
      opButton('製作品牌套件', brand),
      hint('需要繪圖引擎，三張圖約 2 到 3 分鐘。')),
    b.kit && h('div', { class: 'result' },
      h('div', null, b.kit.palette.map(swatch), ` 標題字型：${b.kit.font}`),
      gap(6),
      b.kit.projects.map((p) => button(p.name, () => openProject(p.id).catch((e) => toast(e.message, 'error')), 'small')),
      hint('點名稱切換到那一件素材。')),
  ];
}

async function comic() {
  const c = gen.comic;
  if (!c.notes.trim()) { toast('請輸入故事或筆記內容', 'warn'); return; }
  const blank = !state.pid;
  const r = await fromScratch('漫畫', [1024, 1024], () => runOp('comic', { notes: c.notes.trim(), panels: c.panels, style: c.style.trim() }));
  if (r && blank && r.title && r.project === state.pid) {
    await api.put(`/api/p/${state.pid}`, { name: r.title }).then(refresh).catch((e) => toast(e.message, 'error'));
  }
}

function comicTab() {
  const c = gen.comic;
  const style = textInput(c, 'style', '留空 = 自動決定');
  return group('漫畫',
    hint('把一段筆記或故事畫成多格漫畫：每格一張圖、同一組角色，對白與旁白是可編輯的文字層，中文不會寫錯。'),
    field('故事或筆記', textArea(c, 'notes', '例如：小明第一次學做菜，把鹽當成糖，結果全家人都說好吃', 6)),
    field('格數', slider({ min: 1, max: state.meta.caps['comic.panels'] || 8, step: 1, value: Math.min(c.panels, state.meta.caps['comic.panels'] || 8), fmt: (v) => `${v} 格`, oninput: (v) => { c.panels = v; } })),
    field('畫風', style),
    chips(['日系黑白漫畫', '美式彩色漫畫', '可愛四格', '水彩繪本'], (v) => { style.value = v; c.style = v; }),
    gap(),
    opButton('畫成漫畫', comic),
    hint('需要繪圖引擎，每格約 30 到 50 秒。畫布已經有內容時，漫畫會另開新專案。'));
}

const TAB_BUILD = { bo: blockoutTab, cs: consistentTab, brand: brandTab, comic: comicTab };

register('生成', {
  free: true,
  desc: '進階生成：白模轉寫實、同一個角色換場景、整套品牌素材、多格漫畫。單純用文字做一張圖請到第一格「生圖」。',
  build: () => [
    h('div', { class: 'subtabs' }, TABS.map(([key, label]) =>
      button(label, () => { gen.tab = key; rerender(); }, gen.tab === key ? 'on' : ''))),
    TAB_BUILD[gen.tab](),
  ],
});

// two tabs say "open a picture first": redraw them when the canvas gets its first layer or loses its last
let hadLayers = false;
on('doc', () => {
  const now = hasLayers();
  if (now !== hadLayers && state.panel === '生成') rerender();
  hadLayers = now;
});
on('project', (pid) => { if (!pid) hadLayers = false; });

/* ---------- 貼紙 ---------- */

const stk = {
  border: 3.5, color: '#FFFFFF', shadow: true, only: 'layer', target: '',
  surface: '安全帽', custom: '', mocks: [],
  kind: 'png', paper: 'A4', width: 60, dpi: 300, gap: 4, cut: true, files: null,
};

async function makeSticker(asLayer) {
  const target = stk.target.trim();
  const where = target ? { target } : (stk.only === 'layer' && state.doc.layers.length > 1 ? scope() : {});
  await runOp('sticker_make', { border: stk.border / 100, color: stk.color, shadow: stk.shadow, as_layer: asLayer || undefined, ...where });
}

async function mockup() {
  const surface = stk.custom.trim() || stk.surface;
  const r = await runOp('sticker_mockup', { surface, new_project: true }, { stay: true });
  if (!r) return;
  stk.mocks = [{ pid: r.project, surface, from: state.pid }, ...stk.mocks].slice(0, 6);
  rerender();
}

async function exportSticker() {
  const sheet = stk.kind === 'sheet';
  const r = await runOp('sticker_export', { kind: stk.kind,
    ...(sheet ? { paper: stk.paper, width_mm: stk.width, dpi: stk.dpi, gap_mm: stk.gap, cut_line: stk.cut } : {}) });
  if (!r) return;
  stk.files = { pid: state.pid, ...r };
  rerender();
}

const number = (store, key, min, max, step = 1) => {
  const el = h('input', { type: 'number', min, max, step, value: store[key],
    onchange: () => { store[key] = Math.min(max, Math.max(min, Number(el.value) || store[key])); el.value = store[key]; } });
  return el;
};

function stickerPanel() {
  const custom = textInput(stk, 'custom', '或自己描述，例如：吉他琴身');
  const mocks = stk.mocks.filter((m) => m.from === state.pid);
  const papers = Object.entries(state.meta.sticker.papers).map(([name, [w, ht]]) => [name, `${name}（${w} × ${ht} mm）`]);
  return [
    group('1. 做成模切貼紙',
      hint('自動去背、加上外框與影子。有選取範圍就用選取的東西，否則自動找主體。'),
      sourcePick(stk),
      field('或用文字指定主體（選填）', textInput(stk, 'target', '例如：中間的橘貓')),
      field('外框寬度', slider({ min: 0.5, max: 10, step: 0.5, value: stk.border, fmt: (v) => `${v}%`, oninput: (v) => { stk.border = v; } })),
      field('外框顏色', color(stk.color, (v) => { stk.color = v; })),
      check('加上柔和的影子', stk.shadow, (v) => { stk.shadow = v; }),
      gap(),
      opButton('製作貼紙', () => makeSticker(false)),
      // state.doc.sticker is set by the server once this project has a sticker, whoever made it (panel or assistant)
      live('doc', () => (state.doc.sticker ? [
        h('div', { class: 'result' }, h('img', { src: `/api/p/${state.pid}/cache/sticker.png?v=${state.doc.sticker}`, alt: '貼紙預覽' })),
        button('把貼紙放進畫布成為圖層', () => makeSticker(true), 'op'),
      ] : null))),
    group('2. 貼到實物上看效果',
      h('div', { class: 'wrap' }, state.meta.sticker.surfaces.map((s) => h('span', {
        class: `chip${!stk.custom.trim() && stk.surface === s ? ' on' : ''}`,
        onclick: () => { stk.surface = s; stk.custom = ''; rerender(); },
      }, s))),
      gap(6),
      custom,
      gap(),
      opButton('合成實物照片', mockup),
      hint('AI 合成的照片，圖案可能有細微差異。每張另存成一個專案，約 40 到 50 秒；還沒做貼紙會先自動製作。'),
      mocks.map((m) => h('div', { class: 'result' },
        h('img', { src: `/api/p/${m.pid}/render?long=512&fmt=jpg`, alt: m.surface }),
        row(h('span', { text: m.surface }), button('開啟', () => openProject(m.pid).catch((e) => toast(e.message, 'error')), 'small fit'))))),
    group('3. 匯出貼紙',
      field('格式', segmented([['png', '透明 PNG'], ['svg', 'SVG 含刀線'], ['sheet', '列印排版']], stk.kind, (v) => { stk.kind = v; rerender(); })),
      stk.kind === 'sheet' && [
        field('紙張', select(papers, stk.paper, (v) => { stk.paper = v; })),
        row(field('每張寬度（mm）', number(stk, 'width', 10, 300)), field('間距（mm）', number(stk, 'gap', 0, 30))),
        field('解析度（dpi）', select([['150', '150'], ['300', '300'], ['600', '600']], String(stk.dpi), (v) => { stk.dpi = Number(v); })),
        check('印出洋紅色刀線', stk.cut, (v) => { stk.cut = v; }),
      ],
      gap(),
      opButton('匯出貼紙', exportSticker),
      stk.kind === 'svg' && hint('SVG 的刀線是名為 CutContour 的專色路徑，割字機與印刷廠常用的命名。'),
      stk.files && stk.files.pid === state.pid && h('div', { class: 'result' }, h('div', { text: stk.files.message }), fileList(stk.files))),
  ];
}

register('貼紙', {
  desc: '把主體做成模切貼紙，貼到實物上預覽，再匯出成 PNG、含刀線的 SVG 或列印排版檔。',
  build: stickerPanel,
});

/* ---------- 匯出 ---------- */

const ex = { format: 'png', long: '', raster: 'embed', colors: 16, text: 'real', seconds: 6, amount: 0.03, result: null, recent: null };
const FLAT = ['png', 'jpg', 'webp'];

async function loadRecent() {
  try {
    ex.recent = (await api.get('/api/exports')).files;
  } catch (e) {
    ex.recent = [];
    toast(e.message, 'error');
  }
  if (state.panel === '匯出') rerender();
}

async function doExport() {
  const flat = FLAT.includes(ex.format);
  const r = await runOp('export', {
    format: ex.format,
    ...(flat ? { long_side: Number(ex.long) || undefined } : {}),
    ...(ex.format === 'svg' ? { raster: ex.raster, colors: ex.raster === 'trace' ? ex.colors : undefined, text: ex.text } : {}),
    ...(ex.format === 'mp4' ? { seconds: ex.seconds, amount: ex.amount } : {}),
  });
  if (!r) return;
  ex.result = { pid: state.pid, ...r };
  await loadRecent();
}

const reveal = () => api.post('/api/reveal', {}).catch((e) => toast(e.message, 'error'));

const FORMAT_NOTE = {
  zip: '每個圖層一張 PNG，加上一份記錄位置與順序的說明檔。',
  ora: 'OpenRaster：GIMP、Krita 可以開啟的分層檔。',
  psd: '文字層在 PSD 裡是點陣圖層。',
  mp4: '依圖層前後順序做出視差鏡頭。只有一個圖層時只有輕微擺動，建議先「拆圖層」。',
};

function exportPanel() {
  const formats = Object.entries(state.meta.formats);
  const flat = FLAT.includes(ex.format);
  const long = h('input', { type: 'number', min: 64, max: state.meta.max_side, step: 1, placeholder: '原尺寸', value: ex.long, oninput: () => { ex.long = long.value; } });
  return [
    group('匯出作品',
      field('格式', select(formats, ex.format, (v) => { ex.format = v; rerender(); })),
      flat && field('長邊像素上限（選填）', long, '留空 = 畫布原尺寸。要更大的圖請到「畫質」。'),
      ex.format === 'svg' && [
        field('點陣圖層', select([['embed', '原樣嵌入'], ['trace', '描成色塊向量（可無限放大）']], ex.raster, (v) => { ex.raster = v; rerender(); })),
        ex.raster === 'trace' && field('色塊顏色數', slider({ min: 4, max: 32, step: 1, value: ex.colors, fmt: (v) => `${v} 色`, oninput: (v) => { ex.colors = v; } }),
          '漸層會變成色階，適合標誌、插畫、貼紙'),
        field('文字層', select([['real', '可編輯文字（開啟的電腦要有同一個字型）'], ['outline', '轉成外框']], ex.text, (v) => { ex.text = v; })),
      ],
      ex.format === 'mp4' && [
        field('影片長度', slider({ min: 2, max: 20, step: 1, value: ex.seconds, fmt: (v) => `${v} 秒`, oninput: (v) => { ex.seconds = v; } })),
        field('視差幅度', slider({ min: 0.01, max: 0.08, step: 0.005, value: ex.amount, fmt: (v) => `${(v * 100).toFixed(1)}%`, oninput: (v) => { ex.amount = v; } })),
      ],
      FORMAT_NOTE[ex.format] && hint(FORMAT_NOTE[ex.format]),
      gap(),
      opButton('匯出', doExport),
      ex.result && ex.result.pid === state.pid && h('div', { class: 'result' }, h('div', { text: ex.result.message }), fileList(ex.result))),
    group(isTeacher() ? '匯出資料夾' : '最近匯出',
      isTeacher() ? hint(state.meta.exports_dir) : hint('點檔名下載到自己的電腦，課堂結束後就無法再下載。'),
      isTeacher() && button('開啟匯出資料夾', reveal),
      ex.recent && ex.recent.length > 0 && h('ul', { class: 'files' }, ex.recent.slice(0, 8).map((f) => h('li', null,
        h('a', { href: f.url, download: f.name, text: f.name, title: f.path || f.name }),
        h('span', { class: 'hint', text: `　${fmtSize(f.size)}　${fmtTime(f.modified)}` })))),
      ex.recent && ex.recent.length === 0 && hint('還沒有匯出過檔案。')),
  ];
}

register('匯出', {
  desc: '存成平面圖、分層檔、向量檔或視差動態影片。',
  build: exportPanel,
  enter: loadRecent,
});
