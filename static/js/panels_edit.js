// Panels that work on what is already in the picture: 選取, 拆圖層, 去背, 編輯, 畫質.
import { state, hasSelection, activeLayer, setActive, setTool, fills, fillValue, allowed } from './state.js';
import { h, button, opButton, field, hint, group, row, select, segmented, check, slider, color, chips, fileList, toast } from './ui.js';
import { runOp, scope } from './core.js';
import { pickLevel, selectWith, setCombine } from './seltools.js';
import { register, live, rerender } from './panels.js';

const MODES = [['fast', '快速（約 1 到 3 分鐘）'], ['peel', '逐件剝離（補出被擋住的部分，每件 1 分鐘以上）']];
const QUALITIES = [['fast', '快速放大（約 20 到 40 秒）'], ['quality', '細緻：分塊重繪細節（約 5 分鐘）']];
const QUALITY = [['fine', '精細（髮絲、毛邊）'], ['fast', '快速']];

/** What the next operation will act on, kept up to date. */
const scopeLine = () => live('doc active sel', () => {
  if (hasSelection()) return hint('作用在：選取範圍', 'ok');
  const l = activeLayer();
  return hint(l ? `作用在：圖層「${l.name}」。只想改一部分？先到「選取」圈出來，或在下面用文字指定。` : '沒有圖層');
});

/** A described target wins over the selection; otherwise the selection, otherwise the active layer. */
const aim = (target) => (target && target.trim() ? { target: target.trim() } : scope());

const textInput = (store, key, placeholder) => {
  const el = h('input', { type: 'text', placeholder, value: store[key] || '', oninput: () => { store[key] = el.value; } });
  return el;
};

const textArea = (store, key, placeholder, rows = 3) => {
  const el = h('textarea', { rows, placeholder, oninput: () => { store[key] = el.value; } });
  el.value = store[key] || '';
  return el;
};

/* ---------- 選取 ---------- */

const sel = { fill: 'auto', quality: 'fine', describe: '' };

const TOOL_HINT = {
  click: '左鍵點一下要選的東西。Shift + 點：多給一個點；右鍵（或 Alt + 點）：排除不要的部分。',
  box: '拖出一個框，會自動貼合框裡的主體。',
  lasso: '按住拖曳描出範圍，放開就完成。',
};

function toolBox() {
  const s = state.sel;
  const tool = state.tool === 'move' ? 'click' : state.tool;
  const sizes = ['小', '中', '大'].slice(0, s.levels).map((label, i) => [String(i), label]);
  return [
    field('工具', segmented([['click', '點選'], ['box', '框選'], ['lasso', '套索']], tool, setTool)),
    field('與現有選取', segmented([['replace', '新選取'], ['add', '加選'], ['subtract', '減選']], s.combine, setCombine)),
    tool === 'lasso' && check('貼齊物件邊緣', s.snap, (v) => { state.sel = { ...state.sel, snap: v }; }),
    tool === 'click' && s.combine === 'replace' && sizes.length > 1
      && field('選到的範圍', segmented(sizes, String(s.level ?? ''), (v) => pickLevel(Number(v))), '同一個點可以是零件、物件或整組：切換看看'),
    hint(TOOL_HINT[tool]),
  ];
}

async function extract(mode, target) {
  const r = await runOp('extract', { mode, fill: sel.fill, quality: sel.quality, ...(target ? { target } : {}) });
  if (r && r.layer) setActive(r.layer);
  return r;
}

function selActions() {
  if (!hasSelection()) {
    return hint('還沒有選取範圍。選好之後，這裡可以把它拆成圖層、複製或移除；「編輯」「去背」「貼紙」也只會作用在選取範圍。');
  }
  return [
    field('挖空處怎麼補', select(fills(), sel.fill, (v) => { sel.fill = v; })),
    field('邊緣品質', segmented(QUALITY, sel.quality, (v) => { sel.quality = v; })),
    opButton('拆成圖層（原處補上背景）', () => extract('cut')),
    h('div', { style: { height: '6px' } }),
    row(button('複製成圖層', () => extract('copy'), 'op'),
      button('移除並補背景', () => runOp('remove', { fill_engine: sel.fill }), 'op danger')),
  ];
}

function describeSelect() {
  if (!sel.describe.trim()) { toast('請描述要選的東西，例如：左邊的杯子', 'warn'); return; }
  selectWith({ mode: 'text', description: sel.describe.trim(), combine: state.sel.combine }, false);
}

register('選取', {
  desc: '圈出要處理的東西：點一下、框起來、用套索描，或直接用文字描述。之後的操作只會作用在選取範圍。',
  build: () => {
    const describe = textInput(sel, 'describe', '例如：左邊的杯子、後面的山');
    describe.addEventListener('keydown', (e) => { if (e.key === 'Enter') describeSelect(); });
    return [
      group('選取工具', live('tool sel', toolBox)),
      group('用文字描述', describe, h('div', { style: { height: '6px' } }),
        button('依描述選取', describeSelect, 'op'), hint('由 AI 助理看圖定位，約 15 到 20 秒。')),
      group('快速選取',
        row(button('全選', () => selectWith({ mode: 'all' }), 'op'), button('反選', () => selectWith({ mode: 'invert' }), 'op'),
          button('清除', () => selectWith({ mode: 'clear' }), 'op')),
        h('div', { style: { height: '6px' } }),
        button('選取目前圖層的內容', () => (state.active ? selectWith({ mode: 'layer', layer: state.active }) : null), 'op')),
      group('選取範圍可以做的事', live('doc', selActions)),
    ];
  },
});

/* ---------- 拆圖層 ---------- */

const dec = { mode: 'fast', max: 5, fill: null, text: true, shadows: true, finish: true, only: 'all', target: '' };
const decFill = () => dec.fill || fillValue(2);          // AI fill (clears shadows too) unless the user picked the quick one
const redraws = () => decFill() === fillValue(2);
const modes = () => allowed('decompose.mode', MODES);

async function decompose() {
  const one = dec.only === 'layer' && state.doc.layers.length > 1;
  const r = await runOp('decompose', {
    mode: dec.mode, max_objects: dec.max, fill_engine: decFill(), text_layer: dec.text,
    shadows: dec.mode === 'peel' && redraws() ? dec.shadows : undefined, finish: dec.mode === 'fast' ? dec.finish : undefined,
    layer: one ? state.active : undefined,
  });
  if (r && r.layers && r.layers.length) setActive(r.layers[r.layers.length - 1]);
}

function oneByName(kind) {
  if (!dec.target.trim()) { toast('請輸入要拆出的東西，例如：桌上的檯燈', 'warn'); return; }
  if (kind === 'remove') runOp('remove', { fill_engine: sel.fill, target: dec.target.trim() });
  else extract('cut', dec.target.trim());
}

register('拆圖層', {
  desc: '把一張圖拆成背景（挖空處由 AI 補完）、各個物件（透明底、留在原位）與文字層，之後每一層都能單獨移動、縮放、修改。',
  build: () => [
    group('自動拆成圖層',
      modes().length > 1 && field('方式', select(modes(), dec.mode, (v) => { dec.mode = v; rerender(); })),
      field('最多拆出幾個物件', slider({ min: 1, max: 8, step: 1, value: dec.max, fmt: (v) => `${v} 個`, oninput: (v) => { dec.max = v; } })),
      field('背景怎麼補', select(fills().slice(1, 3), decFill(), (v) => { dec.fill = v; rerender(); })),
      check('把平面文字拆成可編輯的文字層', dec.text, (v) => { dec.text = v; }),
      dec.mode === 'peel' && redraws() && check('物件圖層帶著自己的影子', dec.shadows, (v) => { dec.shadows = v; }),
      dec.mode === 'fast' && check('補完被擋住的物件（AI，每件約 1 分鐘）', dec.finish, (v) => { dec.finish = v; }),
      live('doc', () => (state.doc.layers.length > 1
        ? field('對象', segmented([['all', '整張畫面'], ['layer', '只拆目前圖層']], dec.only, (v) => { dec.only = v; }),
          '整張畫面：目前可見的圖層會換成拆好的圖層（可以復原）') : null)),
      h('div', { style: { height: '8px' } }),
      opButton('開始拆圖層', decompose),
      dec.mode === 'peel'
        ? hint('逐件剝離會由前往後一件一件移除再補背景：6 件大約 8 分鐘，被擋住的地方比較完整。')
        : hint('快速模式一次找出所有物件，被擋住的物件由 AI 補完（沒有 ComfyUI 時保留原樣）；只有少數物件被擋住時最快。')),
    group('用說的拆一件',
      field('要拆出什麼', textInput(dec, 'target', '例如：桌上的檯燈、右邊的椅子')),
      row(button('拆成圖層', () => oneByName('cut'), 'op'), button('移除並補背景', () => oneByName('remove'), 'op danger')),
      hint('也可以先到「選取」圈出東西，再按那裡的「拆成圖層」。')),
  ],
});

/* ---------- 去背 ---------- */

const cut = { quality: 'fine', target: '', complete: true };

register('去背', {
  desc: '把圖層變成透明背景：有選取範圍就保留選取的東西，沒有就自動找主體。',
  build: () => [
    group('去背',
      scopeLine(),
      field('邊緣品質', segmented(QUALITY, cut.quality, (v) => { cut.quality = v; })),
      field('只保留（選填）', textInput(cut, 'target', '例如：穿紅衣服的人'), '留空 = 用選取範圍，沒有選取就自動找主體'),
      check('主體被擋住的部分由 AI 補完（約 1 分鐘）', cut.complete, (v) => { cut.complete = v; }),
      opButton('去背', () => runOp('cutout', { quality: cut.quality, complete: cut.complete, ...aim(cut.target) })),
      hint('去背後背景是透明的：到「匯出」存成 PNG 就能直接貼到別的地方，或到「貼紙」加白邊。')),
  ],
});

/* ---------- 編輯 ---------- */

const ed = { target: '', prompt: '', protect: '', whole: false, material: '', hex: '#2F6F62', recolor: null, shadow: true, note: '' };

const PROTECT = [['', '自動：選取範圍加上跟著變的部分（變大的物件、影子、反光）'], ['mask', '只改選取範圍內（新東西比較大時邊緣會被切掉）'], ['none', '整張採用 AI 的結果']];
const IDEAS = ['改成黃昏的光線', '加上一隻橘貓', '把背景換成海邊', '改成下雪的冬天', '變成水彩畫風格'];

function applyEdit() {
  if (!ed.prompt.trim()) { toast('請輸入修改指令', 'warn'); return; }
  const whole = ed.whole && state.doc.layers.length > 1;
  runOp('edit', { prompt: ed.prompt.trim(), protect: ed.protect, whole: whole || undefined, ...(whole ? {} : aim(ed.target)) });
}

function applyMaterial() {
  if (!ed.material.trim()) { toast('請選一種材質，或自己輸入', 'warn'); return; }
  runOp('material', { material: ed.material.trim(), ...aim(ed.target) });
}

async function applyColor(hex) {
  const r = await runOp('recolor', { hex, ...aim(ed.target) }, { quiet: true });
  if (!r) return;
function applyHarmonize() {
  const layers = state.doc.layers.filter((l) => l.visible && l.kind !== 'text');
  if (layers.length < 2) { toast('先加入要融入的圖片（至少兩個圖層）', 'warn'); return; }
  const cur = activeLayer();
  const layer = cur && cur.id !== state.doc.layers[0].id && cur.kind !== 'text' ? cur.id : undefined;
  runOp('harmonize', { layer, shadow: ed.shadow, note: ed.note.trim() || undefined });
}

  ed.recolor = r;
  toast(r.message, 'ok');
  rerender();
}

const swatch = (hex) => h('span', { style: { display: 'inline-block', width: '14px', height: '14px', background: hex, border: '1px solid var(--line)', borderRadius: '3px', verticalAlign: '-2px', marginRight: '4px' } });

register('編輯', {
  desc: '用一句話改圖、換材質、指定精確色碼。沒提到的地方保持原樣，可以一輪一輪接著改，每一步都能復原。',
  build: () => {
    const prompt = textArea(ed, 'prompt', '例如：把沙發換成深綠色絲絨');
    const material = textInput(ed, 'material', '例如：霧面黑色金屬');
    const picker = color(ed.hex, (v) => { ed.hex = v; });
    return [
      group('要改哪裡',
        scopeLine(),
        field('或用文字指定（選填）', textInput(ed, 'target', '例如：左邊的杯子'), '有填就由 AI 助理先定位這個東西，再進行修改')),
      group('指令修改',
        prompt,
        chips(IDEAS, (v) => { prompt.value = v; ed.prompt = v; }),
        field('保護範圍', select(PROTECT, ed.protect, (v) => { ed.protect = v; })),
        live('doc', () => (state.doc.layers.length > 1
          ? check('以整張畫面為對象（結果放在最上面的新圖層）', ed.whole, (v) => { ed.whole = v; }) : null)),
        h('div', { style: { height: '8px' } }),
        opButton('套用修改', applyEdit),
        hint('需要繪圖引擎，每次約 1 分鐘。')),
      group('換材質',
        chips(state.meta.materials, (v) => { material.value = v; ed.material = v; }),
        h('div', { style: { height: '6px' } }),
        material,
        h('div', { style: { height: '8px' } }),
        opButton('換材質', applyMaterial),
        hint('形狀與位置不變，反光與影子會跟著更新。')),
      group('指定色碼',
      group('融入場景',
        hint('貼進來的角色或物件像「貼上去的」時使用：光線、色調、畫風跟著背景，地上補影子，形狀與位置不變。'),
        live('active doc', () => {
          const cur = activeLayer();
          const ok = cur && state.doc.layers.length > 1 && cur.id !== state.doc.layers[0].id && cur.kind !== 'text';
          return hint(ok ? `對象：目前圖層「${cur.name}」` : '對象：最上層的圖片圖層（可先在圖層面板點選要融入的圖層）');
        }),
        check('在地上補影子', ed.shadow, (v) => { ed.shadow = v; }),
        textInput(ed, 'note', '補充指示（選填），例如：影子往左下'),
        h('div', { style: { height: '8px' } }),
        opButton('融入場景', applyHarmonize),
        hint('需要繪圖引擎，約 1 分鐘。結果放在最上層的新圖層，原圖層保留。')),
        picker,
        h('div', { style: { height: '8px' } }),
        opButton('套用色碼', () => applyColor(picker.value)),
        ed.recolor && h('div', { class: 'result' },
          h('div', null, swatch(ed.recolor.target), `目標 ${ed.recolor.target}`),
          h('div', null, swatch(ed.recolor.measured), `實測 ${ed.recolor.measured}（各色版最大誤差 ${ed.recolor.error}）`)),
        hint('保留明暗層次，只換顏色。文字層是真實字型重排，色碼完全一致。')),
    ];
  },
});

/* ---------- 畫質 ---------- */

const up = { tier: '4K', quality: 'fast', apply: 'export', result: null };

async function upscale() {
  const r = await runOp('upscale', { tier: up.tier, quality: up.quality, apply: up.apply });
  if (!r) return;
  up.result = r;
  rerender();
}

register('畫質', {
  desc: '把畫面放大（長邊 2K 以上）。可以匯出成高畫質檔，或把整份畫布連同每個圖層一起放大。',
  build: () => {
    const tiers = allowed('upscale.tier', Object.entries(state.meta.tiers).map(([name, px]) => [name, `${name}（${px}）`]));
    const ways = allowed('upscale.quality', QUALITIES);
    if (!tiers.some(([name]) => name === up.tier)) up.tier = tiers[tiers.length - 1][0];
    return [
      group('提升畫質',
        live('doc', () => hint(`目前畫布：${state.doc.width} × ${state.doc.height} 像素`)),
        field('目標（長邊像素）', segmented(tiers, up.tier, (v) => { up.tier = v; rerender(); })),
        ways.length > 1 && field('方式', select(ways, up.quality, (v) => { up.quality = v; })),
        field('結果', select([['export', '匯出成檔案（畫布不變）'], ['document', '放大整份畫布與每個圖層']], up.apply, (v) => { up.apply = v; rerender(); })),
        up.apply === 'document' && up.tier === '8K' && hint('8K 畫布之後每一步編輯都會變慢：只是要輸出大圖的話，建議選「匯出成檔案」。', 'warn'),
        h('div', { style: { height: '8px' } }),
        opButton('開始', upscale),
        hint(`需要繪圖引擎。${tiers.some(([name]) => name === '8K') ? '8K 屬於放大補細節，不是原生 8K 生成。' : ''}`)),
      up.result && h('div', { class: 'result' }, h('div', { text: up.result.message }), fileList(up.result)),
    ];
  },
});
