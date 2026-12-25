from browser_checks_beta_phone_header import ROOT,CHROME,Environment,ChoiceLoader,FileSystemLoader,PrefixLoader,re
from playwright.sync_api import sync_playwright, expect
from urllib.parse import urlparse
import pytest

@pytest.mark.parametrize('width',[1440,390])
@pytest.mark.parametrize('hold',[False,True,'stop','stop_error','priority','same_stop','same_error','return_stop','add','add_fail','add_upload','add_edit','add_switch','add_attach','reply_move','reply_edit','reply_unknown','reply_offline','reply_bad','reply_ignore','card_move'])
def test_completion_while_drafting(width,hold):
    env=Environment(loader=ChoiceLoader([FileSystemLoader(ROOT/'domains/cos/templates'),PrefixLoader({'founders_ui':FileSystemLoader(ROOT/'core/founders_ui/templates')})]))
    html=env.get_template('cos_ui.html').render(initial_tab='confer',send_now_enabled=True, founders_ui_version='test',managed_realtime_ready=False)
    priority=html[html.index('const PENDING_WORDS ='):html.index('async function sendMessage()')]
    priority+=html[html.index('async function sendMessage()'):html.index('// ── Files from CoS')]
    html=re.sub(r'<script\b[^>]*>.*?</script>','',html,flags=re.S)
    html=html.replace('data-picture="shown"', 'data-picture="shown" data-cos-tab="confer"').replace('id="tab-confer" class="tab-panel"', 'id="tab-confer" class="tab-panel active"')
    html=html.replace('</body>','''<script>let attached=[],uploading=false;function renderTray(){} function cosWriteHeaders(){return {}} function activateTab(){}</script>
      <script src="/founders-ui/chat-sidebar.js"></script><script src="/static/cos-history-ui.js"></script></body>''')
    html=html.replace('</body>',"""<script>
      const sendInput=document.getElementById('send-input');
      const chatLog=document.getElementById('chat-log');
      const calls=[];
      function appendThinking(){const el=document.createElement('div');el.innerHTML='<span class="msg-thinking-text"></span>';return el}
      async function runTurn(req){calls.push(req);return {resp:{ok:true},data:{history:{saved:true}}}}
      function appendMsg(){}
      window.MiniMoiNotices={show:(id,msg)=>window.testNotice=msg,clear:()=>{}};
      document.getElementById('btn-send').onclick=()=>sendMessage();
      const originalFetch=window.fetch;
      const writes=[];
      window.fetch=(url,init)=>{if(url==='/ui/queue')writes.push(JSON.parse(init.body));return originalFetch(url,init)};
    """+priority+"</script></body>")
    docs={'a':dict(conversation_id='a',title='Alpha',pending_count=1,private=False,read_only=False),'b':dict(conversation_id='b',title='Bravo',private=False,read_only=False)}  # a reload reopens a chat only from a record that states private and read_only
    selected='b'
    pending=[]
    lists=[]
    saved=[]
    def respond(route):
        nonlocal selected
        req=route.request
        path=urlparse(req.url).path
        if path=='/ui/':return route.fulfill(body=html,content_type='text/html')
        if path=='/ui/pending/reply' or (path=='/ui/pending' and hold=='card_move' and 'conversation_id=a' in req.url):
            pending.append(route)
            return
        if path=='/ui/pending':
            return route.fulfill(json={'items':[]})
        if path=='/ui/queue':
            if req.method=='POST':
                saved.append(req.post_data_json)
                if len(saved)==1:
                    pending.append(route)
                    return
            return route.fulfill(json={'items':saved if 'conversation_id=b' not in req.url else []})
        if path=='/ui/history/selection':
            if req.method=='POST':selected=req.post_data_json['conversation_id']
            return route.fulfill(json=dict(conversation_id=selected,conversation=docs[selected]))
        if path=='/ui/history/conversations':
            lists.append(1)
            if hold is True and len(lists)==2:
                pending.append(route)
                return
            return route.fulfill(json=dict(items=list(docs.values())))
        if path.endswith('/stop'):
            pending.append(route)
            return
        if path.endswith('/turns'):
            if isinstance(hold,str) and '/a/' in path:
                return route.fulfill(json=dict(items=[dict(turn_id='t-alpha',user_text='Alpha question',channel='web',status='pending')]))
            items=[] if '/b/' in path else [dict(turn_id='t-a',user_text='Alpha question',reply_text='Alpha answer',status='answered')]
            return route.fulfill(json=dict(items=items))
        for prefix,base in [('/founders-ui/','core/founders_ui/static'),('/static/','domains/cos/static')]:
            if path.startswith(prefix):
                f=ROOT/base/path[len(prefix):]
                if f.is_file():return route.fulfill(path=str(f))
        return route.fulfill(status=404)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=CHROME)
        page=browser.new_page(viewport={'width':width,'height':860})
        page.set_default_timeout(3000)
        page.route('**/*',respond)
        page.on('pageerror',lambda e:print('JS error',str(e)))
        page.goto('http://localhost/ui/')
        page.wait_for_function('window.cosHistory?.ready',timeout=3000)
        box=page.locator('#send-input')
        badge=page.locator('[data-chat-activity]')
        expect(badge).to_have_count(1)
        box.fill('Unsent in B')
        page.evaluate("attached=[{file_id:'file-b'}];cosHistory.persistDraft()")
        def select(cid):
            if width==390:
                page.locator('[data-list-open]:visible').first.click()
            page.locator(f'button[data-conversation-id="{cid}"]').click()
            page.wait_for_function(f"cosHistory.ready && cosHistory.conversationId==='{cid}'")
        if isinstance(hold,str):
            select('a')
            expect(box).to_have_value('')
            if hold=='card_move':
                with page.expect_request('**/pending?conversation_id=a'):
                    page.evaluate('void paintPending()')
                select('b')
                with page.expect_response('**/pending?conversation_id=a'):
                    pending.pop().fulfill(json={'items':[{'id':'alpha-only','text':'Marker from A'}]})
                page.evaluate('new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))')
                expect(page.locator('[data-pending-id]')).to_have_count(0,timeout=500)
                browser.close()
                return
            if hold.startswith('reply'):
                box.fill('Yes')
                with page.expect_request('**/pending/reply') as reply:
                    page.locator('#btn-send').click()
                assert reply.value.post_data_json==dict(conversation_id='a',text='Yes')
                if hold=='reply_move':select('b')
                if hold=='reply_edit':box.fill('Different text')
                with page.expect_response('**/pending/reply'):
                    payload={'handled':hold=='reply_edit','outcome':'held' if hold=='reply_edit' else 'ignored'}
                    if hold=='reply_offline':payload={'handled':False,'available':False}
                    if hold=='reply_bad':payload={}
                    pending.pop().fulfill(status=503 if hold=='reply_unknown' else 200,json=payload)
                page.evaluate('new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))')
                if hold=='reply_ignore':
                    assert page.evaluate('writes.map(x=>[x.conversation_id,x.text])')==[['a','Yes']]
                    pending.pop().fulfill(json={'items':saved})
                else:
                    assert not page.evaluate('writes.length || calls.length')
                    expect(box).to_have_value({'reply_move':'Unsent in B','reply_edit':'Different text','reply_unknown':'Yes','reply_offline':'Yes','reply_bad':'Yes'}[hold])
                    if hold in ('reply_unknown','reply_offline','reply_bad'):
                        assert 'unconfirmed' in page.evaluate('window.testNotice').lower()
                browser.close()
                return
            if hold.startswith('add'):
                if hold in ('add_fail','add_upload'):
                    page.evaluate("attached.push({file_id:'first',name:'first.txt'})")
                box.fill('First note')
                with page.expect_request('**/ui/queue'):
                    page.locator('#btn-send').click()
                box.fill('Second note')
                if hold in ('add_fail','add_upload'):
                    if hold=='add_upload':
                        box.fill('')
                        page.evaluate('uploading=true')
                    pending.pop().fulfill(status=503,json={'error':'unavailable'})
                    recovery=page.get_by_role('button',name=re.compile('Recover draft'))
                    expect(recovery).to_be_visible()
                    expect(box).to_have_value('' if hold=='add_upload' else 'Second note')
                    if hold=='add_upload':
                        page.evaluate('uploading=false')
                    assert page.evaluate('attached.length')==0
                    box.fill('')
                    recovery.click()
                    expect(box).to_have_value('First note')
                    assert page.evaluate('attached.map(f=>f.file_id)')==['first']
                    assert page.evaluate('writes.length')==1
                    browser.close()
                    return
                page.locator('#btn-send').click()
                expect(box).to_have_value('Second note')
                assert page.evaluate('writes.length')==1, 'second write raced earlier pending save'
                if hold!='add':
                    if hold=='add_switch':
                        select('b')
                    elif hold=='add_attach':
                        page.evaluate("attached.push({file_id:'later',name:'later'});cosHistory.persistDraft()")
                    else:
                        box.fill('Changed while saving')
                    with page.expect_response('**/ui/queue'):
                        pending.pop().fulfill(json={'items':saved[:1]})
                    if hold=='add_switch':
                        expect(box).to_have_value('Unsent in B')
                        select('a')
                        expect(box).to_have_value('Second note')
                    else:
                        expect(page.locator('.msg-held .msg-text')).to_have_text(['First note'])
                        expect(box).to_have_value('Second note' if hold=='add_attach' else 'Changed while saving')
                    assert page.evaluate('writes.length')==1
                    browser.close()
                    return
                with page.expect_request('**/ui/queue'):
                    pending.pop().fulfill(json={'items':saved[:1]})
                expect(page.locator('.msg-held .msg-text')).to_have_text(['First note','Second note'])
                assert [r['conversation_id'] for r in saved]==['a','a']
                assert len({r['request_id'] for r in saved})==2
            elif hold=='priority':
                box.fill('Staging only')
                page.locator('#btn-send-now').click()
                calls=page.evaluate('calls')
                assert len(calls)==1
                assert calls[0]['conversation_id']=='a' and calls[0]['interrupt_turn']=='t-alpha'
                assert calls[0]['text']=='Staging only' and calls[0]['attachments']==[]
                assert calls[0]['send_now'] and calls[0]['request_id']
            else:
                with page.expect_request('**/turns/t-alpha/stop') as target:
                    page.locator('#chat-log').get_by_text('Stop',exact=True).click()
                assert target.value.url.endswith('/history/conversations/a/turns/t-alpha/stop')
            if not hold.startswith('same_'):
                select('b')
            if hold=='return_stop':
                select('a')
            if hold not in ('priority','add'):
                with page.expect_response('**/turns/t-alpha/stop'):
                    pending.pop().fulfill(status=500 if hold.endswith('error') else 200,json={'stop_requested':True})
                page.evaluate("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
                if hold.startswith('same_'):
                    expected='Stop not confirmed' if hold=='same_error' else 'Stop requested'
                    expect(page.locator('#save-state')).to_contain_text(expected)
                    select('b')
                else:
                    assert page.locator('#save-state').text_content()=='Saved'
                    if hold=='return_stop':
                        select('b')
            expect(box).to_have_value('Unsent in B')
            assert page.evaluate('attached.map(x=>x.file_id)')==['file-b']
            browser.close()
            return
        if hold:
            with page.expect_request('**/history/conversations?limit=50'):
                page.evaluate('cosHistory.confirm({saved:true})')
        docs['a']['pending_count']=0
        page.evaluate("document.dispatchEvent(new CustomEvent('cos:turn-completed',{detail:{id:'a'}}))")
        if hold:
            pending.pop().fulfill(json={'items':[dict(docs['a'],pending_count=1),docs['b']]})
        expect(badge).to_have_count(0,timeout=2000)
        assert len(lists)==(3 if hold else 2)
        expect(box).to_be_focused()
        expect(box).to_have_value('Unsent in B')
        page.reload()
        page.wait_for_function('window.cosHistory?.ready',timeout=3000)
        expect(box).to_have_value('Unsent in B')
        assert page.evaluate('attached.map(x=>x.file_id)')==['file-b']
        if width==390:
            page.locator('[data-list-open]:visible').first.click()
        page.locator('button[data-conversation-id="a"]').click()
        expect(page.get_by_text('Alpha answer',exact=True)).to_have_count(1)
        expect(box).to_have_value('')
        assert page.evaluate('attached.length')==0
        browser.close()
