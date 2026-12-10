// Settings dialog: which LLM the assistant and the language steps use, and the state of ComfyUI.
import * as api from './api.js';
import { state } from './state.js';
import { h, button, field, hint, group, row, dialog, toast, confirmBox } from './ui.js';
import { loadLights } from './core.js';

let comfyTimer = null;

/** Ask the server to start ComfyUI with the user's own start script, then watch the light until it is online. */
export async function startComfy() {
  try {
    const r = await api.post('/api/comfy/start');
    toast(r.message, r.online ? 'ok' : 'info');
  } catch (e) {
    toast(e.message, 'error');
    return;
  }
  clearInterval(comfyTimer);
  let tries = 0;
  comfyTimer = setInterval(async () => {
    tries += 1;
    const lights = await loadLights(true);
    if (lights.comfy) { clearInterval(comfyTimer); toast('ComfyUI 已上線', 'ok'); }
    else if (!lights.comfy_starting || tries > 90) clearInterval(comfyTimer);
  }, 5000);
  loadLights(true);
}

function comfyLine() {
  const l = state.lights || {};
  if (l.offline) return hint('連不上 PeelStudio 伺服器。', 'bad');
  if (l.comfy) return hint('ComfyUI 在線上：生成、AI 編輯、深度分析、放大都可以用。', 'ok');
  if (l.comfy_starting) return hint('ComfyUI 啟動中，通常需要 1 到 5 分鐘。', 'warn');
  return hint('ComfyUI 沒有在執行：生成、AI 編輯、重打光、放大會無法使用（去背、選取、補洞、改字、匯出不受影響）。', 'warn');
}

/** A click on a dark status light: offer to start ComfyUI, or open the settings for the language model. */
export async function lightAction(light) {
  if (light.key !== 'comfy') { openSettings(); return; }
  if (await confirmBox('ComfyUI 沒有在執行。\n要現在啟動嗎？通常需要 1 到 5 分鐘。', '啟動')) startComfy();
}

/** The two folders the teacher may move: exports, and the pictures students made. Empty input = the default. */
function folderGroup(folders) {
  const own = (key) => (folders[`${key}_dir`] === folders[`${key}_default`] ? '' : folders[`${key}_dir`]);
  const input = (key) => h('input', { type: 'text', value: own(key), spellcheck: 'false', placeholder: `預設：${folders[`${key}_default`]}` });
  const exportsDir = input('exports');
  const galleryDir = input('gallery');
  const note = hint('留白表示使用預設資料夾。請填完整路徑，例如 D:\\課堂作品；資料夾不存在時會自動建立。');
  const save = async () => {
    try {
      const r = await api.put('/api/classroom/folders', { exports_dir: exportsDir.value.trim(), gallery_dir: galleryDir.value.trim() });
      state.meta.exports_dir = r.exports_dir;
      note.className = 'hint ok';
      note.textContent = `${r.message}。匯出：${r.exports_dir}　學員作品：${r.gallery_dir}`;
    } catch (e) {
      note.className = 'hint bad';
      note.textContent = e.message;
    }
  };
  return group('資料夾',
    field('匯出資料夾', exportsDir),
    field('學員作品資料夾（課堂分享時，學員做出的圖片另存在這裡）', galleryDir),
    row(button('儲存資料夾', save)),
    note);
}

export async function openSettings() {
  let saved;
  let folders;
  try {
    [saved, folders] = await Promise.all([api.get('/api/settings'), api.get('/api/classroom/folders'), loadLights(true)]);
  } catch (e) {
    toast(e.message, 'error');
    return;
  }
  dialog((close) => {
    const base = h('input', { type: 'text', value: saved.base_url || '', placeholder: 'http://主機:埠/v1', spellcheck: 'false' });
    const key = h('input', { type: 'password', autocomplete: 'off',
      placeholder: saved.key_set ? `已儲存（${saved.key_hint}），留空表示沿用` : '貼上 API Key' });
    const list = h('datalist', { id: 'model-list' });
    const model = h('input', { type: 'text', value: saved.model || '', list: 'model-list', spellcheck: 'false' });
    const note = hint('', '');
    const form = () => ({ base_url: base.value.trim(), api_key: key.value.trim(), model: model.value.trim() });
    const say = (text, kind = '') => { note.className = `hint ${kind}`; note.textContent = text; };
    const call = async (label, path, done) => {
      say(`${label}中…`);
      try {
        done(await api.post(path, form()));
      } catch (e) {
        say(e.message, 'bad');
      }
    };
    const fill = (names) => list.replaceChildren(...names.map((n) => h('option', { value: n })));
    const listModels = () => call('讀取模型清單', '/api/settings/models', (r) => {
      fill(r.models);
      say(r.models.length ? `找到 ${r.models.length} 個模型：${r.models.slice(0, 12).join('、')}${r.models.length > 12 ? '…' : ''}` : '這個端點沒有列出任何模型', r.models.length ? 'ok' : 'warn');
    });
    const test = () => call('測試連線', '/api/settings/test', (r) => { fill(r.models || []); say(r.message, r.vision ? 'ok' : 'warn'); });
    const save = () => call('儲存', '/api/settings', async () => {
      await loadLights(true);
      toast('已儲存 LLM 設定', 'ok');
      close();
    });
    const comfy = h('div', null, comfyLine());
    return h('div', null,
      h('h3', { text: '設定' }),
      group('語言模型（AI 助理、文字描述選取、翻譯、命名）',
        hint('任何 OpenAI 相容的端點都可以。模型需要支援影像輸入，助理才看得到畫面。'),
        field('Base URL', base),
        field('API Key', key, 'Key 只存在這台電腦的 config.json，畫面與 API 都不會顯示完整內容'),
        field('Model', h('div', null, model, list)),
        row(button('列出模型', listModels), button('測試連線', test)),
        note),
      group('ComfyUI（生成與 AI 編輯的引擎）',
        comfy,
        !(state.lights || {}).comfy && button('啟動 ComfyUI', async () => { await startComfy(); comfy.replaceChildren(comfyLine()); })),
      folderGroup(folders),
      hint(`PeelStudio ${state.meta.version}（${state.meta.build}）`),
      h('div', { class: 'actions' }, button('關閉', close), button('儲存模型設定', save, 'accent')));
  }, true);
}
