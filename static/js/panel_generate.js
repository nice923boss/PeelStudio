// The 生圖 panel, the first stop of the rail: describe a picture, get it on the canvas,
// then carry on with every other tool (select, split into layers, fix the text, relight, ...).
import { state, on, engines } from './state.js';
import { h, button, opButton, field, hint, group, select, segmented, chips, toast } from './ui.js';
import { runOp } from './core.js';
import { register, live, rerender, showPanel } from './panels.js';
import { textArea, gap, ratios, hasLayers, fromScratch } from './panels_make.js';

const NAME = '生圖';
const IDEAS = ['一隻戴著紅圍巾的柴犬坐在雪地裡，電影感光線', '復古平面插畫風茶館海報，青綠配磚紅，上方留白',
  '手搖茶杯商品照，杯身寫著 "BOBA"，冰塊，攝影棚打光', '傍晚的騎樓，掛著紅燈籠，磨石子地板，暖色燈光'];
const STYLES = [['', '不指定'], ['寫實攝影，自然光，細節清晰', '寫實攝影'], ['手繪插畫，柔和色彩', '插畫'],
  ['3D 立體渲染，柔光，圓潤造型', '3D 立體'], ['水彩手繪，紙張紋理', '水彩'], ['扁平向量插畫，簡潔色塊', '扁平向量'],
  ['動漫風格，乾淨線條', '動漫'], ['電影感，淺景深，戲劇光線', '電影感']];
const NEXT = [['選取', '圈出要改的東西'], ['拆圖層', '拆成可以各自移動的圖層'], ['去背', '變成透明背景'],
  ['文字', '改圖上寫錯的字、加標題'], ['編輯', '一句話修改、換材質、指定色碼'], ['打光', '遠近分層調整光線'],
  ['畫質', '放大到 2K、4K、8K'], ['貼紙', '做成模切貼紙'], ['匯出', '存成圖檔、分層檔或向量檔']];

// place: null = not chosen (a picture this panel made is replaced, anything else is left alone in its own project)
const g = { prompt: '', style: '', ratio: '1:1', engine: null, place: null, last: null, made: null };
let making = false;

const place = () => g.place || (g.made === state.pid ? 'replace' : 'new');
// a lone character is nearly always a misread shape (a nose, a button), not lettering
const seen = () => ((g.last && g.last.texts) || []).filter((s) => String(s).trim().length > 1);

async function generate() {
  const said = g.prompt.trim();
  if (!said) { toast('請描述想要的畫面', 'warn'); return; }
  const where = hasLayers() ? place() : 'layer'; // an empty canvas simply takes the picture
  making = true;
  try {
    const r = await fromScratch(said, state.meta.ratios[g.ratio], () => runOp('generate', {
      prompt: g.style ? `${said}，${g.style}` : said, ratio: g.ratio, engine: g.engine || engines()[0][0],
      new_project: where === 'new', replace: where === 'replace' || undefined }));
    if (!r) return;
    g.last = r;
    g.made = state.pid;
  } finally {
    making = false;
  }
  rerender();
}

function panel() {
  const prompt = textArea(g, 'prompt', '描述想要的畫面，中英文都可以', 5);
  return [
    group('1. 描述畫面',
      prompt,
      chips(IDEAS.map((s) => [s, `${s.slice(0, 12)}…`]), (v) => { prompt.value = v; g.prompt = v; }),
      field('風格（選填）', select(STYLES, g.style, (v) => { g.style = v; })),
      field('比例', select(ratios(), g.ratio, (v) => { g.ratio = v; })),
      field('生成方式', select(engines(), g.engine || engines()[0][0], (v) => { g.engine = v; })),
      live('doc', () => (hasLayers()
        ? field('放在哪裡', segmented([['replace', '取代這張', '不滿意就重來一張，上一張可以用「復原」找回'],
          ['new', '新專案', '目前的畫布不動'], ['layer', '新圖層', '沿用目前畫布的比例']], place(), (v) => { g.place = v; }),
        '「取代」會換掉畫布上所有圖層，按「復原」可以回到上一張') : null)),
      gap(),
      opButton('生成圖片', generate),
      hint('需要繪圖引擎，每張約 20 到 40 秒。要出現在圖上的英文字請用引號括起來；中文字建議生成後到「文字」加上，不會寫錯。')),
    g.last && g.made === state.pid && seen().length > 0 && h('div', { class: 'result' },
      h('div', { text: `圖上讀到的文字：${seen().slice(0, 8).map((s) => `「${s}」`).join('、')}` }),
      hint('有寫錯的字可以直接改：到「文字」按「偵測文字」，點一下要改的字。'),
      button('去改字', () => showPanel('文字'), 'small')),
    live('doc', () => (hasLayers() ? group('2. 接著微調',
      hint('圖已經在畫布上，左邊每一格工具都能直接接著用；也可以打開右上角的「AI 助理」用說的。'),
      h('div', { class: 'next' }, NEXT.flatMap(([name, what]) => [
        button(name, () => showPanel(name), 'small'), h('span', { text: what })]))) : null)),
  ];
}

register(NAME, {
  free: true,
  desc: '從一句話開始：先生成一張圖，再用其他工具選取、拆圖層、改字、換材質、打光，一路修到滿意。',
  build: panel,
});

/** From the start screen: one line of text straight to a picture. */
export function quickGenerate(prompt) {
  g.prompt = prompt;
  showPanel(NAME);
  rerender();
  return generate();
}

// A picture opened from a file or from the project list is there to be edited: move on to the selection tools.
on('project', (pid) => {
  if (making) return;
  g.place = null;
  // after the event: the document of the new project is loaded by then
  if (pid && state.panel === NAME) queueMicrotask(() => { if (state.pid === pid && state.panel === NAME) showPanel('選取'); });
});
