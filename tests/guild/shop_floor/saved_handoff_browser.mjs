/* Run from repository root with playwright-core installed and a Chromium executable as argv[2]. All routes are synthetic. */
import {chromium} from 'playwright-core'
import assert from 'node:assert/strict'
import fs from 'node:fs'
const b=await chromium.launch({executablePath:process.argv[2]})
try {
for(const width of [390,1280]){
 const p=await b.newPage({viewport:{width,height:800},isMobile:width===390})
 p.setDefaultTimeout(5000)
 p.on('pageerror',e=>console.error(e))
 const calls=[],body='a'.repeat(64000)+'<img onerror="alert(1)">'
 await p.context().route('**/*',async route=>{
  const req=route.request(), path=new URL(req.url()).pathname
  if(path==='/')return route.fulfill({contentType:'text/html',body:`<meta name="viewport" content="width=device-width"><div id="thread"></div><script type="module">
  import {configureApi} from '/api.js'
  import {initAgentRequests} from '/agent_requests.js'
  const page={urls:{api:'/guild-next/api/v1'},csrf_token:'test',conversation:{id:'c-abc'},agent_requests:{enabled:true}}
  configureApi(page)
  initAgentRequests({page,thread:document.querySelector('#thread')})
  </script>`})
  if(/^\/[a-z_]+\.js$/.test(path))return route.fulfill({contentType:'text/javascript',body:fs.readFileSync('minimoi_portal/guild_ui/static/js'+path)})
  if(path.endsWith('/report'))return route.fulfill({contentType:'text/plain',body:'Report marker'})
  if(path.endsWith('/sync'))return route.fulfill({json:{notes:[],outstanding:0,custody:[{to:'codex',request_id:'r-test',state:'report returned',recorded:'UTC',returned:'UTC'}],preview_cards:calls.includes('approve')?[]:['S-TEST']}})
  if(!path.endsWith('/card'))return route.abort()
  const {op,ticket,code}=req.postDataJSON()
  assert.equal(code,'S-TEST')
  if(op!=='preview')assert.equal(ticket,'ticket')
  calls.push(op)
  return route.fulfill({json:op==='preview'?{ticket:'ticket',binding:{owner:'test',to:'codex',purpose:'read',env:'dev',text:'Read.',expires:1e10,document:{source:{title:'sample',revision:1},file:{name:'a.txt',bytes:body.length}}},body}:{state:op==='rendered'?'ready':'recorded',request_id:'r-test'}})
 })
 await p.goto('https://mock.invalid/')
 await p.locator('summary').click()
 const [tab]=await Promise.all([p.waitForEvent('popup'),p.locator('a').click()])
 await tab.waitForLoadState()
 assert.equal(await tab.locator('body').innerText(),'Report marker')
 await tab.close()
 await p.locator('section button').click()
 const preview=p.locator('dialog pre')
 assert.ok((await preview.textContent()).endsWith(body))
 assert.equal(await p.locator('img').count(),0)
 const field=p.locator('dialog input')
 await field.fill('yes')
 const submit=p.getByRole('button',{name:'Confirm command'})
 await submit.click()
 assert.deepEqual(calls,['preview','rendered'])
 await field.fill('yes S-TEST')
 await submit.click()
 await p.getByText(/Recorded r-test/).waitFor()
 assert.deepEqual(calls,['preview','rendered','approve'])
 console.log('PASS',width,'report, preview, inert content, bare yes denied, exact approval')
 await p.close()
}
} finally {await b.close()}
