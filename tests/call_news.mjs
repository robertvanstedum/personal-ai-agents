// The chat note and the open call use the same words. No provider, microphone, or network.
import assert from 'node:assert/strict';
import { plainNews, spokenNews, sayOnCall, newsInstruction, SPOKEN_MAX } from '../minimoi_portal/guild_ui/static/js/call_news.js';
import { rig, flush } from './js_helpers/direct_voice_rig.mjs';

const report = "**Claude Code's report** (agent-authored; not a verification and not an approval)\n\nThe voice on Dev is on.";
const news = spokenNews({ id: 9, request_id: 'reqres-r1', text: report });
assert.equal(news.key, 'reqres-r1');
assert.equal(news.say, "Claude Code's report (agent-authored; not a verification and not an approval) The voice on Dev is on.");
assert.equal(news.instruction, newsInstruction(news.say));
assert.equal(spokenNews({ id: 3, text: '   ' }), null);
assert.equal(sayOnCall({ id: 9, request_id: 'reqres-r1', text: report }, { hidden: false }), null);
assert.equal(sayOnCall({ id: 9, request_id: 'reqres-r1', text: report }, { hidden: true }).key, 'reqres-r1');
assert.ok(plainNews('x'.repeat(SPOKEN_MAX + 40)).endsWith(' The rest is in the chat.'));
assert.equal(plainNews('x'.repeat(SPOKEN_MAX + 40)).length, SPOKEN_MAX + ' The rest is in the chat.'.length);

const live = rig();
await live.s.start('openai');
await flush();
assert.equal(live.s.state(), 'live');
const line = news.instruction;
assert.equal(live.s.news('reqres-r1', line), true);
assert.equal(live.s.news('reqres-r1', line), false);
assert.deepEqual(live.c.instructions, [line]);
assert.equal(live.s.news('reqres-r2', newsInstruction('Codex picked up the request.')), true);
live.c.options.onAssistantTurn('The voice on Dev is on.');
await flush();
assert.equal(live.c.instructions.length, 2);
assert.equal(live.c.ended.length, 0);
assert.equal(live.s.state(), 'live');

const idle = rig();
assert.equal(idle.s.news('reqres-r1', line), false);
assert.deepEqual(idle.c?.instructions || [], []);

const closed = rig();
await closed.s.start('openai');
await flush();
closed.s.end('user_ended');
await flush();
assert.equal(closed.s.news('reqres-r1', line), false);
assert.ok(!closed.c.instructions.some((item) => item === line));

console.log('call news passed; no provider and no microphone.');
