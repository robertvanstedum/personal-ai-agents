// The Action Log framed in Chief of Staff's Actions tab (specs/action-log.md): the Guild page's own script, started here.
// The page around it asks for a fresh list when the tab opens and when a chat reply lands (cos-action-log.js).
import { configureApi } from './api.js';
import { initActionLog } from './action_log.js';

configureApi(JSON.parse(document.getElementById('guild-page').textContent));
const list = initActionLog();
window.addEventListener('message', (e) => {
  if (list && e.origin === window.location.origin && e.data === 'minimoi:actions-refresh') list.refresh();
});
