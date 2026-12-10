// 打光 panel: the picture is split by depth into far / middle / near, each graded on its own, with a live preview.
import * as api from './api.js';
import { state, on } from './state.js';
import { $, h, button, opButton, field, hint, group, select, segmented, check, slider, color, debounce } from './ui.js';
import { runOp } from './core.js';
import { register, rerender } from './panels.js';

const PANEL = '打光';
const BANDS = ['遠景', '中景', '近景'];
const clone = (s) => ({ ...s, cuts: [...s.cuts], bands: s.bands.map((b) => ({ ...b })) });

const rl = { preset: '原圖', s: null, custom: false, band: 0, split: false, note: null };
let seq = 0;
let shownUrl = null;

const settings = () => {
  if (!rl.s) rl.s = clone(state.meta.relight.presets['原圖']);
  return rl.s;
};

const moods = () => state.meta.relight.moods;
const usesAi = (s) => Boolean(s.mood) && s.bands.some((b) => b.ai > 0);
const flat = (b, mood) => b.exposure === 0 && b.temperature === 0 && b.tint === 0 && b.saturation === 1
  && b.contrast === 1 && b.wash_amount === 0 && (!mood || b.ai === 0);
const untouched = (s) => s.bands.every((b) => flat(b, s.mood));

function hidePreview() {
  seq += 1;
  const img = $('#preview');
  img.hidden = true;
  img.removeAttribute('src');
  if (shownUrl) URL.revokeObjectURL(shownUrl);
  shownUrl = null;
}

function say(text, kind = '') {
  if (!rl.note) return;
  rl.note.className = `hint ${kind}`;
  rl.note.textContent = text;
}

async function preview() {
  if (!state.pid || !state.doc || state.panel !== PANEL || state.busy) return;
  const s = settings();
  const mine = ++seq;
  let res;
  try {
    res = await api.postRaw(`/api/p/${state.pid}/relight/preview?long=768`, { settings: s });
  } catch (e) {
    if (mine !== seq) return;
    hidePreview();
    say(e.status === 400 ? '還沒有深度資料：先按「分析深度」，之後拖動滑桿就能即時預覽。' : e.message, e.status === 400 ? 'warn' : 'bad');
    return;
  }
  const blob = await res.blob();
  if (mine !== seq || state.panel !== PANEL) return;
  if (untouched(s)) {
    hidePreview();
    say('深度已備妥。選一個預設，或調整下方各段的滑桿。', 'ok');
    return;
  }
  const img = $('#preview');
  const old = shownUrl;
  shownUrl = URL.createObjectURL(blob);
  img.src = shownUrl;
  img.hidden = false;
  if (old) URL.revokeObjectURL(old);
  if (res.headers.get('X-Peel-AI-Missing') === '1') {
    say('AI 氣氛的版本還沒算好，預覽暫時只有調色的部分：按「分析深度」把它算出來（約 40 秒）。直接套用也會自動計算。', 'warn');
  } else {
    say('畫面上是預覽，按「套用打光」才會寫進圖層。', '');
  }
}

const later = debounce(preview, 140);

function change(next) {
  rl.s = next;
  later();
}

const setBand = (i, key, v) => change({ ...settings(), bands: settings().bands.map((b, j) => (j === i ? { ...b, [key]: v } : b)) });

function setCut(i, v) {
  const s = settings();
  const cuts = s.cuts.map((c, j) => (j === i ? v : c));
  change({ ...s, cuts: [Math.min(cuts[0], cuts[1] - 0.04), Math.max(cuts[1], cuts[0] + 0.04)] });
}

function loadPreset(name) {
  rl.preset = name;
  rl.custom = false;
  rl.s = clone(state.meta.relight.presets[name]);
  rerender();
  preview();
}

function setMood(value) {
  const s = settings();
  rl.custom = value === 'custom';
  if (!value || rl.custom) {
    rl.s = { ...s, mood: null };
  } else {
    // a mood with no band using it would change nothing: turn it on everywhere
    rl.s = { ...s, mood: value, bands: s.bands.some((b) => b.ai > 0) ? s.bands : s.bands.map((b) => ({ ...b, ai: 1 })) };
  }
  rerender();
  preview();
}

function setCustomMood(text) {
  const s = settings();
  const mood = text.trim() || null;
  rl.s = { ...s, mood, bands: mood && !s.bands.some((b) => b.ai > 0) ? s.bands.map((b) => ({ ...b, ai: 1 })) : s.bands };
  rerender();
  preview();
}

async function prepare() {
  hidePreview();
  const s = settings();
  const r = await runOp('relight_prepare', { mood: usesAi(s) ? s.mood : undefined }, { quiet: true });
  if (r) preview();
}

async function apply() {
  const s = settings();
  if (untouched(s)) { say('目前和原圖一樣：先選一個預設或調整滑桿。', 'warn'); return; }
  hidePreview();
  const r = await runOp('relight', { settings: s, split: rl.split || undefined });
  if (!r) { preview(); return; }
  // the grade is now part of the picture: start again from neutral so it is not applied twice
  rl.preset = '原圖';
  rl.custom = false;
  rl.s = clone(state.meta.relight.presets['原圖']);
  rerender();
}

const pct = (v) => `${Math.round(v * 100)}%`;
const signed = (v) => `${v > 0 ? '+' : ''}${v.toFixed(2)}`;

function bandControls(i) {
  const b = settings().bands[i];
  const s = (key, min, max, step, fmt) => slider({ min, max, step, value: b[key], fmt, oninput: (v) => setBand(i, key, v) });
  return [
    field('曝光（級）', s('exposure', -3, 3, 0.05, signed)),
    field('色溫（冷 ↔ 暖）', s('temperature', -1, 1, 0.02, signed)),
    field('色調（綠 ↔ 洋紅）', s('tint', -1, 1, 0.02, signed)),
    field('飽和度', s('saturation', 0, 2, 0.02, pct)),
    field('對比', s('contrast', 0.5, 1.6, 0.02, pct)),
    field('染色', color(b.wash, (v) => setBand(i, 'wash', v))),
    field('染色強度', s('wash_amount', 0, 0.8, 0.02, pct)),
    settings().mood && field('AI 氣氛的比例', s('ai', 0, 1, 0.05, pct), '0% = 保留原本的光線，100% = 完全採用 AI 重打光'),
  ];
}

function build() {
  const s = settings();
  const choice = rl.custom ? 'custom' : (s.mood && moods()[s.mood] ? s.mood : (s.mood ? 'custom' : ''));
  const custom = h('input', { type: 'text', placeholder: '例如：燭光晚餐、暴風雨前的天色', value: choice === 'custom' ? s.mood || '' : '',
    onchange: () => setCustomMood(custom.value), onkeydown: (e) => { if (e.key === 'Enter') custom.blur(); } });
  rl.note = hint('', '');
  return [
    group('1. 分析深度',
      hint('先算出畫面的遠近，才能把遠景、中景、近景分開打光。畫面內容改變後要重新分析。'),
      opButton('分析深度', prepare),
      rl.note),
    group('2. 選預設或氣氛',
      field('預設', select(Object.keys(state.meta.relight.presets), rl.preset, loadPreset)),
      field('AI 氣氛', select([['', '不用 AI，只做調色'], ...Object.entries(moods()), ['custom', '自己描述…']], choice, setMood),
        '由 AI 把整張圖重新打光（光源、影子、天空都會變），再依各段的比例混回來'),
      choice === 'custom' && field('描述想要的光線', custom, '輸入後按 Enter，再按「分析深度」算出 AI 版本')),
    group('3. 分段與微調',
      field('遠景／中景的分界', slider({ min: 0.05, max: 0.9, step: 0.01, value: s.cuts[0], fmt: pct, oninput: (v) => setCut(0, v) }),
        '畫面最遠的幾成算遠景'),
      field('中景／近景的分界', slider({ min: 0.1, max: 0.95, step: 0.01, value: s.cuts[1], fmt: pct, oninput: (v) => setCut(1, v) })),
      field('交界的柔和度', slider({ min: 0.02, max: 0.4, step: 0.01, value: s.soft, fmt: pct, oninput: (v) => change({ ...settings(), soft: v }) })),
      segmented(BANDS.map((name, i) => [String(i), name]), String(rl.band), (v) => { rl.band = Number(v); rerender(); later(); }),
      h('div', { style: { height: '8px' } }),
      bandControls(rl.band)),
    group('4. 套用',
      check('拆成遠景、中景、近景三個圖層', rl.split, (v) => { rl.split = v; }),
      h('div', { style: { height: '8px' } }),
      opButton('套用打光', apply),
      button('全部重設', () => loadPreset('原圖'))),
  ];
}

register(PANEL, {
  desc: '依遠近把畫面分成三段，各自調整光線：可以遠景入夜、近景留光。拖動滑桿即時預覽。',
  build,
  enter: preview,
  leave: hidePreview,
});

// another picture, an undo or a finished job: the preview on screen no longer matches
on('doc', () => { if (state.panel === PANEL) { hidePreview(); later(); } });
on('project', () => { hidePreview(); rl.s = null; rl.preset = '原圖'; rl.custom = false; });
