"""Execute the real queue controller with minimal DOM/HTTP seams; no provider."""
import json
import shutil
import subprocess
from pathlib import Path
import pytest
ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node unavailable")

def run(tmp_path, scenario):
    src = (ROOT / "minimoi_portal/guild_ui/static/js/mc_queue.js").read_text()
    (tmp_path / "queue.mjs").write_text(src.replace("'./dom.js'", "'./seams.mjs'").replace("'./api.js'", "'./seams.mjs'").replace("'./state.js'", "'./seams.mjs'").replace("'./mc_queue_words.js'", "'./words.mjs'"))
    (tmp_path / "words.mjs").write_text((ROOT / "minimoi_portal/guild_ui/static/js/mc_queue_words.js").read_text())
    (tmp_path / "seams.mjs").write_text("""
export const $ = key => globalThis.controls?.[key] ?? null, el = () => {throw Error('unexpected DOM mutation')}, announce = () => {};
export const live = {known:true,off:false};
export const onChange = () => {};
export const calls=[];
export let views=[];
export const setViews = v => {views=v.map(body=>body?.http || {ok:true,body})};
export const apiGet = async path => {calls.push(path);return await views.shift()};
export const apiPost = () => {throw Error('unexpected write')};
""")
    script = """
import {initQueue} from './queue.mjs';
import {live,calls,setViews} from './seams.mjs';
let timers=[], dispatches=0, readbacks=0;
globalThis.window={clearTimeout(){},setTimeout(fn,ms){timers.push({fn,ms});}};
globalThis.document={hidden:false,addEventListener(){}};
globalThis.CSS={escape:x=>x};
const thread={querySelector:()=>null,querySelectorAll:()=>[]};
const view=(running=null)=>({queued:[],recent:[],running,pause:null});
const flush=()=>new Promise(r=>setImmediate(r));
const boot=(readBack=async()=>{readbacks++;return true})=>initQueue({page:{conversation:{id:'c1'}},thread,readBack,dispatch:()=>{dispatches++;throw Error('must not replay')}});
SCENARIO
""".replace('SCENARIO', scenario)
    (tmp_path / "run.mjs").write_text(script)
    out = subprocess.run(['node',str(tmp_path / "run.mjs")],capture_output=True,text=True,timeout=10)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)

def test_reload_running_with_empty_queue_reads_final_answer_and_stops(tmp_path):
    assert run(tmp_path, """
setViews([view({conversation_id:'c1'}),view()]);boot();await flush();
const delays=timers.map(t=>t.ms);await timers.shift().fn();await flush();
console.log(JSON.stringify({calls,readbacks,dispatches,delays,left:timers.length}));
""") == {'calls':['/mc/turns/ledger?conversation_id=c1']*2,'readbacks':2,'dispatches':0,'delays':[2000],'left':0}

@pytest.mark.parametrize('state', ['live.off=true', 'live.known=false'])
def test_private_and_unknown_do_not_start_recovery_reads(tmp_path,state):
    assert run(tmp_path, state+";setViews([view()]);boot();await flush();console.log(JSON.stringify([calls,readbacks,dispatches,timers]));") == [[],0,0,[]]

def test_failed_final_readback_retries_without_dispatching(tmp_path):
    assert run(tmp_path, """
setViews([view(),view()]);boot(async()=>++readbacks>1);await flush();
const delay=timers[0].ms;await timers.shift().fn();await flush();
console.log(JSON.stringify([readbacks,dispatches,delay,timers.length]));
""") == [2,0,5000,0]


def test_hidden_idle_tab_stops_recovery_polling_after_initial_ledger_read(tmp_path):
    assert run(tmp_path, """
document.hidden=true;setViews([view({conversation_id:'c1'})]);boot();await flush();
await timers.shift().fn();await flush();
console.log(JSON.stringify([calls.length,dispatches,timers.length]));
""") == [1,0,0]


def test_backgrounding_does_not_strand_already_queued_owner_messages(tmp_path):
    assert run(tmp_path, """
document.hidden=true;setViews([{...view(),queued:[{id:1,note_request_id:'n1',conversation_id:'c1'}]},view()]);
initQueue({page:{conversation:{id:'c1'}},thread,dispatch:async()=>{dispatches++;return {error:null}}});
await flush();console.log(JSON.stringify([dispatches,calls.length,timers.length]));
""") == [1,2,0]


def test_signed_out_clears_controls_and_fences_late_readback(tmp_path):
    assert run(tmp_path, """
let resume, removed=0;
const delayed=new Promise(resolve=>{resume=resolve});
setViews([{...view(), queued:[{id:9,note_request_id:'req'}]}, {http:{ok:false,status:401}}]);
const q=boot(()=>delayed);
await flush();
thread.querySelectorAll=()=>[{remove(){removed++}}];
q.queued({});await flush();
resume(true);await flush();
console.log(JSON.stringify([q.view,removed,dispatches,timers.length]));
""") == [None,1,0,0]


def test_signed_out_after_enqueue_stops_refresh(tmp_path):
    assert run(tmp_path, """
setViews([view(), {http:{ok:false,status:401}}]);
const q=boot();await flush();
q.queued({});await flush();
console.log(JSON.stringify([q.view,calls.length,dispatches,timers.length]));
""") == [None,2,0,0]


def test_pair_reload_follows_own_chat_while_other_chat_is_paused(tmp_path):
    assert run(tmp_path, """
const other={id:1,conversation_id:'c2'}, here={id:2,conversation_id:'c1'};
const pause={reason:'unknown',ledger_id:3};
setViews([{...view(other),running_chats:[other,here],pause},
          {...view(),running_chats:[],pause}]);
const q=boot();await flush();
const id=q.view.running.id;
await timers.shift().fn();await flush();
console.log(JSON.stringify([id,readbacks,q.view.running,dispatches,timers.length]));
""") == [2, 2, None, 0, 0]


def test_pair_pump_respects_eligible_head(tmp_path):
    assert run(tmp_path, """
const here={id:2,conversation_id:'c1'}, head={id:5,conversation_id:'c2',note_request_id:'n2'};
const status={...view(here),running_chats:[here],queued:[head]};
setViews([{...status,ready_id:null},{...status,ready_id:5},view()]);
const sent=[];
initQueue({page:{conversation:{id:'c1'}},thread,dispatch:async item=>{sent.push(item.id);return {}}});
await flush();
const first=sent.length;
await timers.shift().fn();await flush();
console.log(JSON.stringify([first,sent]));
""") == [0,[5]]


def test_a_message_just_put_in_line_goes_after_one_look_at_the_queue_and_the_notes(tmp_path):
    """It used to wait for two of each, one after the other, before anything was sent."""
    assert run(tmp_path, """
const head={id:7,conversation_id:'c1',note_request_id:'n7'};
setViews([view(),{...view(),queued:[head]},view()]);
const before=[];
const q=initQueue({page:{conversation:{id:'c1'}},thread,readBack:async()=>{readbacks++;return true},
  dispatch:async item=>{before.push([item.id,calls.length,readbacks]);return {}}});
await flush();q.queued({});await flush();
console.log(JSON.stringify([before,calls.length,timers.length]));
""") == [[[7, 2, 2]], 3, 0]          # one read when the page opened, one for this message; the last is after its turn


@pytest.mark.parametrize("first", ["running:{id:3,conversation_id:'c1'}", "running_chats:[],ready_id:null"])
def test_a_first_look_that_says_not_yet_is_read_again_before_the_page_waits(tmp_path, first):
    assert run(tmp_path, """
const head={id:7,conversation_id:'c1',note_request_id:'n7'};
setViews([view(),{...view(),queued:[head],FIRST},{...view(),queued:[head]},view()]);
const sent=[];
const q=initQueue({page:{conversation:{id:'c1'}},thread,dispatch:async item=>{sent.push(item.id);return {}}});
await flush();q.queued({});await flush();
console.log(JSON.stringify([sent,calls.length,timers.length]));
""".replace("FIRST", first)) == [[7], 4, 0]


def test_a_paused_queue_sends_nothing_after_a_message_is_put_in_line(tmp_path):
    assert run(tmp_path, """
const paused={...view(),queued:[{id:7,conversation_id:'c1',note_request_id:'n7'}],pause:{reason:'unknown',ledger_id:3}};
setViews([view(),paused,paused]);
const q=boot();await flush();q.queued({});await flush();
console.log(JSON.stringify([dispatches,calls.length]));
""") == [0, 3]


@pytest.mark.parametrize("change, expected", [
    ("", 1), ("body.ledger_id=8", 2), ("body.request_id='other'", 2),
    ("body.note_request_id='other'", 2), ("head.conversation_id='c2'", 2),
    ("head.outcome={send_now:true}", 2), ("head.outcome={first:true}", 2),
    ("waiting.queued.push({...head,id:8,conversation_id:'c2'})", 2),
])
def test_only_the_just_saved_ready_head_can_defer_recovery(tmp_path, change, expected):
    """P2 startup. A second notes fetch must never hold the local ready turn or disappear after it."""
    assert run(tmp_path, """
const head={id:7,conversation_id:'c1',note_request_id:'n7',request_id:'r7'};
const body={status:'queued',ledger_id:7,request_id:'r7',note_request_id:'n7'};
const waiting={...view(),queued:[head],running_chats:[],ready_id:7};
CHANGE
setViews([view(),waiting,view()]);
const before=[];
const q=initQueue({page:{conversation:{id:'c1'}},thread,readBack:async()=>{readbacks++;return true},
  dispatch:async item=>{before.push([item.id,calls.length,readbacks]);return {}}});
await flush();q.queued(body);await flush();
console.log(JSON.stringify([before,calls.length,readbacks,timers.length]));
""".replace("CHANGE", change)) == [[[7, 2, expected]], 3, expected+1, 0]


@pytest.mark.parametrize("count", [1, 2])
def test_acknowledgement_removes_only_its_own_waiting_label(tmp_path, count):
    """The display follows confirmed receipt without changing which head the ledger names."""
    assert run(tmp_path, """
const bar={dataset:{}}, text={};
globalThis.controls={'[data-mc-queue-bar]':bar,'[data-mc-queue-text]':text,
 '[data-mc-queue-continue]':{dataset:{},addEventListener(){}}};
const queued=Array.from({length:COUNT},(_,i)=>({id:i+1,conversation_id:'c1',note_request_id:'n'+i}));
setViews([{...view(),queued},view()]);
let done;
const q=initQueue({page:{conversation:{id:'c1'}},thread,dispatch:()=>new Promise(resolve=>{done=resolve})});
await flush();
const before=text.textContent;
q.acknowledged(1,'wrong','c1');
const unrelated=text.textContent;
q.acknowledged(1,'n0','c1');
const after=[bar.hidden,text.textContent,q.view.queued.length];
done({});await flush();
console.log(JSON.stringify([before,unrelated,after,bar.hidden]));
""".replace("COUNT", str(count))) == [
        "1 message waiting" if count == 1 else "2 messages waiting",
        "1 message waiting" if count == 1 else "2 messages waiting",
        [count == 1, "" if count == 1 else "1 message waiting", count], True]
