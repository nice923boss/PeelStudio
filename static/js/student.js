// Student side of a shared class: join with a nickname, watch the queue and one's own place in it,
// and the how-to for driving the teacher's PeelStudio from the student's own Claude Code.
import * as api from './api.js';
import { $, h, clear, button, hint, dialog } from './ui.js';
import { queueList, pop, copyField } from './queue.js';

let me = null;        // GET /api/classroom/me
let over = false;     // the class has ended: stop asking the server
let misses = 0;

function cover(...kids) {
  const el = h('div', { class: 'cover' }, h('div', { class: 'card' }, ...kids));
  document.body.append(el);
  return el;
}

/** Ask for a nickname until the server lets the student in -> the student. */
function join() {
  return new Promise((resolve) => {
    const name = h('input', { type: 'text', maxlength: 12, placeholder: '暱稱（1 到 12 個字）', value: localStorage.getItem('peel.nick') || '' });
    const code = h('input', { type: 'text', inputmode: 'numeric', maxlength: 6, class: 'code', placeholder: '課堂代碼（6 位數）',
      value: new URLSearchParams(location.search).get('c') || '' });
    const note = hint('', 'bad');
    const go = async () => {
      note.textContent = '';
      try {
        await api.post('/api/classroom/join', { name: name.value, code: code.value });
        localStorage.setItem('peel.nick', name.value.trim());
        const mine = await api.get('/api/classroom/me');
        box.remove();
        resolve(mine);
      } catch (e) {
        note.textContent = e.message;
      }
    };
    for (const el of [name, code]) el.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
    const box = cover(
      h('div', { class: 'brand' }, 'Peel', h('span', { text: 'Studio' }), h('small', { text: '　課堂體驗' })),
      h('p', { text: '輸入暱稱就能開始。不必安裝任何東西，所有運算都在老師的電腦上進行。' }),
      h('div', { class: 'row' }, name, code, button('加入', go, 'accent fit')),
      note,
      hint('課堂代碼在老師的畫面上，每堂課不同；掃 QR Code 進來的話已經自動填好。'),
      h('ul', { class: 'notes' },
        h('li', { text: '你送出的工作會跟全班一起排隊，畫面上方可以看到自己排在第幾位。' }),
        h('li', { text: '你做出的圖片會另存一份在老師的電腦；你輸入的文字與提示詞只用來處理，不會存檔。' }),
        h('li', { text: '課堂結束後，這裡的專案、對話與匯出檔都會清除，需要的檔案請先下載。' })),
      h('div', { class: 'credit', text: '製作者：黃政文' }));
    name.focus();
  });
}

function ended(text) {
  if (over) return;
  over = true;
  const dlg = $('#dlg');
  if (dlg.open) dlg.close();
  cover(h('h3', { text: '課堂已結束' }), h('p', { text }),
    h('div', { class: 'actions' }, button('重新連線', () => location.reload(), 'accent')));
}

/* ---------- queue ---------- */

const mine = () => me.queue.filter((r) => r.mine);

// phones drop the 我的工作： prefix so the whole top bar still fits on one screen width
const phone = matchMedia('(max-width: 760px)');

function queueLabel() {
  const own = mine();
  const lead = phone.matches ? '' : '我的工作：';
  const running = own.find((r) => r.status === 'running');
  if (running) return `${lead}處理中 ${Math.round((running.progress || 0) * 100)}%`;
  if (own.length) return `${lead}第 ${own[0].position} 位`;
  return `排隊 ${me.queue.length}`;
}

function queueBody() {
  const own = mine().length;
  return [
    hint(`全班目前有 ${me.queue.length} 個工作。你有 ${own} 個（每人同時最多 ${me.limits.jobs} 個）。`),
    queueList(me.queue, (r) => api.cancel(r.id).then(poll).catch(() => {})),
    hint('一次只處理一個工作，依送出的順序輪流。看板只顯示暱稱與操作種類，不會顯示任何人輸入的文字。'),
  ];
}

/* ---------- Claude Code how-to ---------- */

function claudeHelp() {
  const prompt = [
    '請幫我操作老師電腦上的 PeelStudio（課堂分享）。',
    `1. 先讀這份說明：${me.base}/api/classroom/guide`,
    `2. 課堂網址：${me.base}`,
    `3. 我的連線權杖：${me.token}（只在這堂課有效）`,
    `4. 可以下載 ${me.base}/static/peel_class.py 來用（先執行 python peel_class.py use ${me.base} ${me.token}），或照說明直接呼叫 API。`,
    '我要做的事：（寫在這裡，例如：把 photo.jpg 去背，存成透明背景的 PNG 下載回來）',
  ].join('\n');
  dialog((close) => h('div', { class: 'help' },
    h('h3', { text: '用 Claude Code 操作' }),
    h('p', { text: '你電腦上的 Claude Code 可以直接指揮老師這台 PeelStudio：上傳圖片、拆圖層、去背、改字、生成、匯出，'
      + '跟你在這個網頁上操作一樣，會進同一個排隊，也只看得到你自己的專案。' }),
    h('h4', { text: '步驟 1：把這段話貼給 Claude Code（最後一行換成你要做的事）' }),
    copyField(prompt, true),
    h('h4', { text: '步驟 2（選用）：下載小工具' }),
    h('p', null, h('a', { href: '/static/peel_class.py', download: 'peel_class.py', text: '下載 peel_class.py' }),
      '　只需要 Python，不必安裝套件。Claude Code 會用它上傳圖片、送出操作、下載成品；沒有它也可以，Claude Code 會照說明自己發請求。'),
    h('h4', { text: '你的連線資料' }),
    h('label', { text: '課堂網址' }), copyField(me.base),
    h('label', { text: '連線權杖' }), copyField(me.token),
    h('label', { text: 'API 說明（給 Claude Code 讀的）' }), copyField(`${me.base}/api/classroom/guide`),
    h('h4', { text: '可以這樣說' }),
    h('ul', { class: 'notes' },
      h('li', { text: '「把桌面上的 product.jpg 上傳，去背後存成透明 PNG 下載回來」' }),
      h('li', { text: '「生成一張 16:9 的咖啡店海報，再把標題改成『秋季新品』，匯出 PNG」' }),
      h('li', { text: '「把這張圖拆成圖層，告訴我拆出了哪些，再把背景那層單獨存下來」' })),
    h('h4', { text: '注意' }),
    h('ul', { class: 'notes' },
      h('li', { text: '權杖等於你在這堂課的身分，只在這堂課有效，請不要貼到公開的地方。' }),
      h('li', { text: `Claude Code 送出的工作一樣要排隊，每人同時最多 ${me.limits.jobs} 個；專案最多保留 ${me.limits.projects} 個。` }),
      h('li', { text: '做出的圖片會另存一份在老師的電腦；老師關閉課堂分享後就連不上，成品請先下載。' })),
    h('div', { class: 'actions' }, button('關閉', close))), true);
}

/* ---------- top bar ---------- */

let queueButton = null;
let panel = null;

function draw() {
  queueButton.textContent = queueLabel();
  queueButton.classList.toggle('accent', mine().length > 0);
  if (panel.isOpen()) clear(panel.body).append(...queueBody());
}

async function poll() {
  if (over) return;
  try {
    me = await api.get('/api/classroom/me');
    misses = 0;
    draw();
  } catch (e) {
    // 401 and 403 are handled by the hook below; anything else (a closed tunnel answers 502 or 530) is a miss
    if (e.status === 401 || e.status === 403) return;
    misses += 1;
    if (misses >= 4) ended('連不上老師的電腦：老師可能已經關閉課堂分享，或是網路中斷。');
  }
}

/** Runs before the editor starts: resolves once the student is in the class. */
export async function enter() {
  try {
    me = await api.get('/api/classroom/me');
  } catch (e) {
    if (e.status !== 401) throw e;
    me = await join();
  }
  api.onDenied((status) => ended(status === 401
    ? '你的連線已經失效（老師可能重新開了一堂課）。重新連線後再輸入暱稱加入。'
    : '老師已經關閉課堂分享。'));
  panel = pop('排隊', draw);
  queueButton = button('', () => panel.toggle());
  queueButton.title = '全班的排隊順序，以及你自己的進度';
  $('#role-tools').append(
    h('span', { class: 'chip', title: '你在這堂課的暱稱', text: me.name }),
    queueButton,
    h('button', { class: 'claude-help', type: 'button', title: '用 Claude Code 操作', onclick: claudeHelp }, h('span', { class: 'long', text: '用 ' }), 'Claude Code', h('span', { class: 'long', text: ' 操作' })));
  draw();
  setInterval(() => { if (!document.hidden) poll(); }, 3000);
  return { light: null };
}
