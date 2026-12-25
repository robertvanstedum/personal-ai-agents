const fs=require('node:fs'),vm=require('node:vm'),test=require('node:test'),assert=require('node:assert/strict');
const root=require('node:path').join(__dirname,'../../..');
const hist=fs.readFileSync(root+'/domains/cos/static/cos-history-ui.js','utf8'), html=fs.readFileSync(root+'/domains/cos/templates/cos_ui.html','utf8');
function fixture(){
 const polls=[],words={},h={append(b){this.b=b},querySelector(){return words}},c={document:{createElement:()=>({isConnected:true,remove(){this.isConnected=false},dataset:{}})},cid:'A',generation:1,window:{},state:{},stoppedTurns:new Set(),api:async()=>({stop_requested:true}),reload:async()=>{},refreshList(){},signature:'',sleep:()=>new Promise(done=>polls.push(done)),cosWriteHeaders:()=>({}),fetch:async url=>({status:202,json:async()=>url==='/ui/send'?{turn:'one'}:{state:'running',progress:'Stale progress'}})};
 vm.createContext(c);
 vm.runInContext(hist.slice(hist.indexOf('  function stopButton('),hist.indexOf('  async function reload('))+html.slice(html.indexOf('async function runTurn('),html.indexOf('const PENDING_WORDS')),c);
 c.window.cosHistory=c;c.runTurn({request_id:'1',conversation_id:'A'},h);return {c,h,polls,words}
}
const tick=()=>new Promise(r=>setImmediate(r));
for(const mode of ['confirmed','refused','failed','stale','unavailable'])test(mode,async()=>{
 const {c,h,polls,words}=fixture();await tick();polls.shift()();await tick();
 c.api=async()=>{if(mode==='failed')throw Error();if(mode==='unavailable')throw Error('history_unavailable');if(mode==='stale')c.generation++;return {stop_requested:mode!=='refused'}};
 await h.b.onclick();polls.shift()();await tick();
 if(mode==='confirmed'){assert.match(words.textContent,/stop/i);assert.doesNotMatch(words.textContent,/Stale progress/);assert.equal(polls.length,1);assert.match(c.state.textContent,/Stop requested/)}
 else {assert.equal(words.textContent,'Stale progress');if(mode==='unavailable')assert.match(c.state.textContent,/history is unavailable/i);else if(mode==='failed')assert.match(c.state.textContent,/Stop not confirmed/)}
});
