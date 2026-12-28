// Actions while the Action Log is on (specs/action-log.md): the list is the portal's own page, framed in this tab. It is
// loaded when the tab first opens, and asked for a fresh list each time the tab opens again and when a chat reply lands,
// because CoS saves actions from the chat. This script holds no rows and sends no change.
const PANEL = document.getElementById('tab-flight');
const FRAME = document.getElementById('cos-actions');
let visible = false;

function refresh() {
  if (!FRAME.getAttribute('src')) FRAME.src = FRAME.dataset.actionsSrc;
  else FRAME.contentWindow.postMessage('minimoi:actions-refresh', window.location.origin);
}

function shownNow() {
  const on = PANEL.classList.contains('active');
  document.body.classList.toggle('show-cos-flight', on);
  if (on && !visible) refresh();
  visible = on;
}

new MutationObserver(shownNow).observe(PANEL, { attributes: true, attributeFilter: ['class'] });
document.addEventListener('cos:chat-rendered', () => { if (visible) refresh(); });
if (typeof INITIAL_TAB !== 'undefined' && INITIAL_TAB === 'flight' && typeof activateTab === 'function') activateTab('flight', false);
shownNow();
