// Teacher side: the classroom sharing switch (off when the app starts), the public link and its QR code,
// who is connected, the queue, and the folder the students' pictures go to. Served to the teacher only.
import * as api from './api.js';
import { state, on } from './state.js';
import { $, h, clear, button, hint, dialog, toast, confirmBox } from './ui.js';
import { queueList, pop, copyField } from './queue.js';
import { openSettings, lightAction } from './settings.js';

let cls = null;       // GET /api/classroom
let panel = null;
let topButton = null;
let parts = null;     // { top, link, people, queue, folder }: redrawn separately so the QR code does not flicker
let linkKey = '';
let timer = null;

const STATE = {
  off: '關閉中：外面連不進來，只有這台電腦能用。',
  starting: '正在開啟：建立對外通道，大約需要 10 到 20 秒…',
  on: '已開啟：學員用下面的網址或 QR Code 就能連進來。',
  closing: '正在關閉…',
};

const elapsed = (since) => {
  const m = Math.max(0, Math.floor((Date.now() / 1000 - since) / 60));
  return m < 60 ? `${m} 分鐘` : `${Math.floor(m / 60)} 小時 ${m % 60} 分鐘`;
};

async function load() {
  try {
    cls = await api.get('/api/classroom');
  } catch {
    return;   // the status lights already tell that the server is away
  }
  draw();
}

function schedule() {
  clearTimeout(timer);
  const busy = panel.isOpen() || (cls && cls.status !== 'off');
  timer = setTimeout(async () => { if (!document.hidden) await load(); schedule(); }, busy ? 2500 : 20000);
}

async function flip(want) {
  if (!want && cls.status === 'starting') {
    await api.post('/api/classroom/close').catch((e) => toast(e.message, 'error'));
  } else if (want) {
    try {
      toast((await api.post('/api/classroom/open')).message, 'info');
    } catch (e) {
      toast(e.message, 'error');
    }
  } else {
    const n = cls.students.length;
    const ok = await confirmBox(`要關閉課堂分享嗎？\n${n ? `目前連線的 ${n} 位學員會立刻斷線，` : ''}學員的專案與對話會清除；已經另存到學員作品資料夾的圖片會保留。`, '關閉分享');
    if (ok) {
      try {
        toast((await api.post('/api/classroom/close')).message, 'ok');
      } catch (e) {
        toast(e.message, 'error');
      }
    }
  }
  await load();
  schedule();
}

function bigCode() {
  dialog((close) => h('div', { class: 'bigcode' },
    h('h3', { text: '掃描 QR Code 加入課堂' }),
    h('img', { src: `/api/classroom/qr.png?t=${cls.since}`, alt: '課堂網址的 QR Code' }),
    h('div', { class: 'url', text: cls.url }),
    h('div', { class: 'classcode', text: `課堂代碼 ${cls.code}` }),
    hint('掃 QR Code 或用瀏覽器開啟網址，輸入暱稱就能使用，不必安裝。自己輸入網址的人要再填課堂代碼。'),
    h('div', { class: 'actions' }, button('關閉', close))), true);
}

const reveal = () => api.post('/api/classroom/reveal', {}).then((r) => toast(r.message, 'ok')).catch((e) => toast(e.message, 'error'));
const cancel = (r) => api.cancel(r.id).then(load).catch((e) => toast(e.message, 'error'));

function drawTop() {
  const on = cls.status === 'on' || cls.status === 'starting';
  const box = h('input', { type: 'checkbox', checked: on, disabled: cls.status === 'closing',
    onchange: () => flip(box.checked) });
  clear(parts.top).append(...[
    h('label', { class: 'switch' }, box, h('i'), h('span', { text: '讓學員連線' })),
    hint(cls.status === 'on' ? `${STATE.on}（已開啟 ${elapsed(cls.since)}）` : STATE[cls.status], cls.status === 'on' ? 'ok' : ''),
    cls.status === 'starting' && cls.note && hint(cls.note, 'warn'),
    cls.error && hint(cls.error, 'bad'),
    cls.warning && hint(cls.warning, 'warn')].filter(Boolean));
}

function drawLink() {
  const key = cls.status === 'on' ? `${cls.url}|${cls.since}` : '';
  if (key === linkKey) return;
  linkKey = key;
  clear(parts.link);
  if (!key) return;
  parts.link.append(
    h('h4', { text: '學員連線網址' }),
    copyField(cls.link),
    h('div', { class: 'classcode', title: '自己輸入網址的學員要填這個代碼；用上面的連結或 QR Code 則不用', text: `課堂代碼 ${cls.code}` }),
    h('div', { class: 'qr' },
      h('img', { src: `/api/classroom/qr.png?t=${cls.since}`, alt: '課堂網址的 QR Code' }),
      h('div', null,
        button('放大顯示（投影用）', bigCode),
        h('a', { href: cls.local_link, target: '_blank', rel: 'noopener', text: '預覽學員畫面' }),
        hint(cls.fixed
          ? '網址固定不變，關閉後就連不上；課堂代碼每次開啟都會換，知道網址的外人沒有代碼進不來。'
          : '網址與課堂代碼每次開啟都不一樣，關閉後立刻失效。'))));
}

function drawPeople() {
  clear(parts.people);
  if (cls.status === 'off') return;
  parts.people.append(h('h4', { text: `學員（${cls.students.length} / ${cls.max_students}）` }),
    cls.students.length
      ? h('ul', { class: 'people' }, cls.students.map((s) => h('li', null, h('span', { text: s.name }),
        h('small', { text: `專案 ${s.projects}　排隊中 ${s.jobs}` }))))
      : hint('還沒有人連進來。'));
}

function drawQueue() {
  clear(parts.queue).append(h('h4', { text: `排隊（${cls.queue.length}）` }), queueList(cls.queue, cancel));
}

function drawFolder() {
  clear(parts.folder).append(
    h('h4', { text: '學員作品資料夾' }),
    h('div', { class: 'path', text: cls.folders.gallery_dir }),
    h('div', { class: 'row' }, button('開啟資料夾', reveal), button('更改…', openSettings)),
    hint('學員做出的圖片會依日期與暱稱另存在這裡。學員輸入的文字與提示詞不會存在這台電腦；關閉分享後，學員的專案與對話會清除。'));
}

function draw() {
  const live = cls.status !== 'off';
  topButton.replaceChildren(h('i', { class: `dot ${cls.status}` }),
    `課堂分享${live ? `・${cls.students.length} 人` : ''}${cls.queue.length ? `・排隊 ${cls.queue.length}` : ''}`);
  if (!panel.isOpen()) return;
  drawTop();
  drawLink();
  drawPeople();
  drawQueue();
  drawFolder();
}

/** Runs before the editor starts: the settings button and the classroom button of the top bar. */
export async function enter() {
  const settings = $('#btn-settings');
  settings.hidden = false;
  settings.addEventListener('click', openSettings);

  panel = pop('課堂分享', () => { load(); schedule(); });
  parts = { top: h('div'), link: h('div'), people: h('div'), queue: h('div'), folder: h('div') };
  panel.body.append(parts.top, parts.link, parts.people, parts.queue, parts.folder);
  topButton = button('課堂分享', () => panel.toggle());
  topButton.title = '開啟後，沒有安裝的學員可以用網址連進來試用';
  $('#role-tools').append(topButton);
  // a job of this page or of another program starting or ending changes the queue count on the button at once
  let working = false;
  const follow = () => {
    const now = Boolean(state.busy || state.remote);
    if (now !== working) { working = now; load(); }
  };
  on('busy', follow);
  on('remote', follow);
  await load();
  schedule();
  return { light: lightAction };
}
