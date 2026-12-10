// Phone layout: below 760 px wide the editor shows one view at a time, picked from a bar at the bottom.
// The bar is always built; style.css only shows it (and the views) inside its narrow-screen media query.
import { $, h } from './ui.js';
import { fit } from './stage.js';
import { toggleChat } from './chat.js';

const VIEWS = [['stage', '畫布'], ['tools', '工具'], ['layers', '圖層'], ['chat', 'AI 助理']];

function show(view) {
  const was = document.body.dataset.view;
  document.body.dataset.view = view;
  for (const b of $('#mnav').children) b.classList.toggle('on', b.dataset.view === view);
  if (view === 'chat' && $('#chat').hidden) toggleChat(true);
  if (was === 'chat' && view !== 'chat') requestAnimationFrame(() => fit()); // the canvas was hidden: centre it again
}

export function initMobile() {
  const nav = h('nav', { id: 'mnav' }, VIEWS.map(([view, label]) =>
    h('button', { 'data-view': view, onclick: () => show(view) }, label)));
  document.body.insertBefore(nav, $('#statusbar'));
  show('stage');
  // The top-bar AI button and the chat's own close button also switch the view on a phone.
  const narrow = window.matchMedia('(max-width: 760px)');
  new MutationObserver(() => {
    if (!narrow.matches) return;
    const open = !$('#chat').hidden;
    if (open && document.body.dataset.view !== 'chat') show('chat');
    if (!open && document.body.dataset.view === 'chat') show('stage');
  }).observe($('#chat'), { attributes: true, attributeFilter: ['hidden'] });
}
