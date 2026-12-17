import {test} from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
class Element {
  constructor(tag) { this.tag=tag; this.children=[]; this.dataset={}; this.attrs={}; this.events={}; this.hidden=false; }
  set textContent(value) { this.text=String(value); this.children=[]; }
  get textContent() { return (this.text||'')+this.children.map(x=>x.textContent).join(''); }
  append(...nodes) { for(const n of nodes){ n.parent=this; this.children.push(n); } }
  remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);}
  setAttribute(k,v){this.attrs[k]=v;}
  addEventListener(k,v){this.events[k]=v;}
}
function page(file) {
 const document={body:new Element('body'), createElement:t=>new Element(t),createTextNode:t=>{const e=new Element('#text');e.textContent=t;return e;}};
 const window={};vm.runInNewContext(fs.readFileSync(new URL('../../core/founders_ui/static/'+file,import.meta.url),'utf8'),{document,window});return {document,window};
}
test('notices stay absent until needed, dedupe, preserve unrelated failures and clear on recovery',()=>{
 const {document,window}=page('notices.js'),api=window.MiniMoiNotices;
 assert.equal(document.body.children.length,0);
 api.show('voice','Voice unavailable');api.show('voice','Voice unavailable');api.show('chat:1','Delivery unconfirmed');
 const region=document.body.children[0];assert.equal(region.children.length,2);
 api.clear('chat:2');assert.equal(region.children.length,2);
 api.clear('chat:1');assert.equal(region.children.length,1);
 api.show('voice','Microphone permission denied');assert.equal(region.children.length,1);
 assert.match(region.textContent,/Microphone permission denied/);
 region.children[0].children[1].events.click();assert.equal(region.hidden,true);
});
test('allowance is concise and provider text is not HTML',()=>{
 const {document,window}=page('notices.js');window.MiniMoiNotices.show('voice',"Today's voice allowance is used up ($15.10 of $20.00 reserved; details)");
 const region=document.body.children[0];assert.doesNotMatch(region.textContent,/15\.10/);assert.match(region.textContent,/another session/);
 window.MiniMoiNotices.show('voice','<img src=x onerror=alert(1)>');assert.match(region.textContent,/<img/);
 assert.equal(region.children[0].children[0].children[1].children.length,0);
});
function walk(node, tag) {
 const found = [];
 for (const child of node.children || []) {
  if (child.tag === tag) found.push(child);
  found.push(...walk(child, tag));
 }
 return found;
}
test('agent formatting supports emphasis and code without evaluating markup',()=>{
 const {document,window}=page('message-text.js'),el=document.createElement('p');
 window.MiniMoiMessageText.render(el,'Saved **record** at `/path` <script>alert(1)</script>');
 assert.equal(el.textContent,'Saved record at /path <script>alert(1)</script>');
 assert.equal(el.children.filter(x=>x.tag==='strong').length,1);assert.equal(el.children.filter(x=>x.tag==='code').length,1);
 assert.equal(el.children.filter(x=>x.tag==='script').length,0);
 window.MiniMoiMessageText.render(el,'Use **`Board`** and ```token```.');
 assert.equal(el.textContent,'Use Board and token.');
 assert.equal(walk(el,'code').length,2);
 assert.equal(walk(el,'code').every(node => !node.textContent.includes('`')), true);
 assert.equal(el.children.filter(x=>x.tag==='script').length,0);
 window.MiniMoiMessageText.render(el,'A lone `tick stays, and\n```\nfenced\n```\nstays.');
 assert.match(el.textContent, /`tick/);
 assert.match(el.textContent, /```/);
 window.MiniMoiMessageText.render(el,'Replacement');assert.equal(el.textContent,'Replacement');
});
test('a bare http(s) address becomes a new-tab link; code, punctuation and other schemes do not',()=>{
 const {document,window}=page('message-text.js'),el=document.createElement('p');
 window.MiniMoiMessageText.render(el,'Open https://jobs.example/a/123. Or (https://x.example/a_(b)), not `https://code.example` or javascript:alert(1).');
 const links=walk(el,'a');
 assert.deepEqual(links.map(a=>a.attrs.href),['https://jobs.example/a/123','https://x.example/a_(b)']);
 assert.equal(links.every(a=>a.attrs.target==='_blank'&&a.attrs.rel==='noopener noreferrer'),true);
 assert.equal(el.textContent,'Open https://jobs.example/a/123. Or (https://x.example/a_(b)), not https://code.example or javascript:alert(1).');
 window.MiniMoiMessageText.render(el,'**See https://bold.example** now');
 assert.deepEqual(walk(el,'a').map(a=>a.attrs.href),['https://bold.example']);
 window.MiniMoiMessageText.render(el,'No links here.');assert.equal(walk(el,'a').length,0);assert.equal(el.textContent,'No links here.');
});
test('a simple Markdown table becomes a real table whose cells are text, never HTML',()=>{
 const {document,window}=page('message-text.js'),el=document.createElement('p');
 window.MiniMoiMessageText.render(el,'Two jobs:\n\n| Job | **State** | Due |\n|---|:---:|--:|\n| `rooms` | ok | 04:40 |\n| x \\| y | <img src=x onerror=alert(1)> |\n\nThat is all.');
 const [table]=walk(el,'table');
 assert.ok(table);assert.equal(table.className,'mm-md-table');
 assert.deepEqual(walk(table,'th').map(n=>n.textContent),['Job','State','Due']);
 assert.equal(walk(walk(table,'th')[1],'strong').length,1);
 assert.equal(walk(table,'th')[1].attrs['data-align'],'center');assert.equal(walk(table,'td')[2].attrs['data-align'],'right');
 const rows=walk(table,'tr');assert.equal(rows.length,3);
 assert.deepEqual(rows[1].children.map(n=>n.textContent),['rooms','ok','04:40']);
 assert.equal(walk(rows[1],'code').length,1);
 assert.deepEqual(rows[2].children.map(n=>n.textContent),['x | y','<img src=x onerror=alert(1)>','']);   // padded to the header
 assert.equal(walk(el,'img').length,0);
 assert.equal(el.children[0].textContent,'Two jobs:');assert.equal(el.children.at(-1).textContent,'That is all.');
});
test('pipes that are not a table stay text, and a fenced table stays code text',()=>{
 const {document,window}=page('message-text.js'),el=document.createElement('p');
 for (const text of ['a | b\nno dashes here','| a | b |\n|---|\n| c | d |','Total: 5 | 6\n---','```\n| a | b |\n|---|---|\n```']) {
  window.MiniMoiMessageText.render(el,text);
  assert.equal(walk(el,'table').length,0,text);assert.equal(el.textContent,text.replace(/```/g,'```'));
 }
});
test('a [words](address) link is a new-tab link for http(s) and the platform\'s own pages, and words alone for anything else',()=>{
 const {document,window}=page('message-text.js'),el=document.createElement('p');
 window.MiniMoiMessageText.render(el,'| Where | Link |\n|---|---|\n| chat | [MC chat](/guild-next/guild/build?c=c-1de24f3aad6d) |');
 const [a]=walk(el,'a');
 assert.equal(a.attrs.href,'/guild-next/guild/build?c=c-1de24f3aad6d');assert.equal(a.attrs.target,'_blank');
 assert.equal(a.attrs.rel,'noopener noreferrer');assert.equal(a.textContent,'MC chat');
 assert.equal(walk(el,'td')[1].textContent,'MC chat');
 window.MiniMoiMessageText.render(el,'See [the docs](https://dev.minimoi.ai/health), then **[bold](/app/cos)**, [MC](/guild-next/guild/build) and [note](/guild-next/guild/board?note=12).');
 assert.deepEqual(walk(el,'a').map(n=>n.attrs.href),['https://dev.minimoi.ai/health','/app/cos','/guild-next/guild/build','/guild-next/guild/board?note=12']);
 assert.equal(el.textContent,'See the docs, then bold, MC and note.');
 for (const bad of ['javascript:alert(1)','data:text/html,x','//evil.example/x','/\\\\evil','vbscript:x','/logout','/x',
   '/guild-next/api/v1/notes','/guild-next/guild/build?c=x&delete=1','/guild-next/guild/build/queue','/guild-next/guild/build?paused=1',
   '/app/cos/api','/app/cos#x','/APP/COS','//app/cos','/guild-next/guild/board?note=0']) {
  window.MiniMoiMessageText.render(el,`Go [here](${bad}) now`);
  assert.equal(walk(el,'a').length,0,bad);assert.equal(el.textContent,'Go here now',bad);
 }
 for (const plain of ['a [b] c','[x](no close','[x]\n(/y)','`[x](/y)`','arr[0] and f(x)']) {
  window.MiniMoiMessageText.render(el,plain);
  assert.equal(walk(el,'a').length,0,plain);assert.equal(el.textContent,plain.replace(/`/g,''),plain);
 }
 window.MiniMoiMessageText.render(el,'[<img src=x onerror=alert(1)>](/app/cos)');
 assert.equal(walk(el,'img').length,0);assert.equal(walk(el,'a')[0].textContent,'<img src=x onerror=alert(1)>');
});

test('only the exact read-only agent report path becomes a link',()=>{
 const {document,window}=page('message-text.js'),el=document.createElement('p');
 const href='/guild-next/api/v1/conversations/c-0123456789ab/agent-requests/r-0123456789abcdef01234567/report';
 window.MiniMoiMessageText.render(el,'[Full report]('+href+')');
 assert.equal(walk(el,'a')[0].attrs.href,href);
 for (const bad of [href+'?next=/logout',href.replace('/report','/sync'),href.replace('c-0123456789ab','c-1')]) {
  window.MiniMoiMessageText.render(el,'[Full report]('+bad+')');
  assert.equal(walk(el,'a').length,0,bad);
 }
});
