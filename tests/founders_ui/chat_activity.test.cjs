const assert = require('node:assert/strict');
global.window = {};
require('../../core/founders_ui/static/chat-sidebar.js');
const {activityLabel, activityByConversation} = window.MiniMoiChatSidebar;
const row = (conversation_id, id) => ({conversation_id, id});
const queue = [row('a', 1), row('a', 2), row('a', 2), row('b', 1), null, row('', 2), row('c', NaN)];
assert.deepEqual([...activityByConversation([row('a','1')], queue)],
  [['a','Pending · 1 queued'], ['b','1 queued']]);
assert.equal(activityByConversation([], []).size, 0);
assert.equal(activityLabel(undefined, -1), '');
assert.equal(activityLabel(1, 0), 'Pending');
assert.equal(activityLabel(0, 2), '2 queued');
