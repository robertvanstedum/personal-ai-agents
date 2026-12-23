const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync('domains/cos/static/cos-history-ui.js','utf8');
const fn=source.slice(source.indexOf('  function stopButton('),source.indexOf('  async function reload('));
(async()=>{
 let result={stop_requested:true},fail=false,calls=[],reloads=0;
 const ctx={document:{createElement:()=>({disabled:false,isConnected:true,dataset:{}})},state:{},signature:'old',encodeURIComponent,
 cid:'cosc-test',generation:1,refreshList(){},stoppedTurns:new Set(),
 api:async(path,body)=>{calls.push([path,body]);if(fail)throw Error('not yet begun');return result;},reload:async()=>{reloads++}};
 vm.createContext(ctx);vm.runInContext(fn,ctx);
 let b=ctx.stopButton('cosc-test','t-test');let pending=b.onclick();assert.equal(b.disabled,true);await pending;
 assert.equal(calls[0][0],'history/conversations/cosc-test/turns/t-test/stop');assert.equal(b.textContent,'Stop requested');assert.equal(reloads,1);
 assert.equal(ctx.stoppedTurns.has('t-test'),true);
 fail=true;b=ctx.stopButton('cosc-test','t-test');await b.onclick();assert.equal(b.disabled,false);assert.match(ctx.state.textContent,/not confirmed/);
 fail=false;result={stop_requested:false};await b.onclick();assert.equal(b.textContent,'Answer already saved');
 const stale=ctx.replyState({turn_id:'t-test',status:'pending',failure_code:null,reply_text:null});
 assert.equal(stale.kind,'stop');assert.match(stale.text,/Stop requested/);
 const working=ctx.replyState({turn_id:'t-other',status:'pending',failure_code:null,reply_text:null});
 assert.equal(working.kind,'pending');
 const saved=ctx.replyState({turn_id:'t-test',status:'failed',failure_code:'owner_stop',reply_text:null});
 assert.equal(saved.kind,'stop');
 console.log('Stop exact identity, acknowledgement, and retryable failure pass');
})().catch(e=>{console.error(e);process.exitCode=1});
