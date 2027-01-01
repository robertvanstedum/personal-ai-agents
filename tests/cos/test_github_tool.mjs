import test from 'node:test';
import assert from 'node:assert/strict';
import {githubIssues} from '../../docker/cos-agent-a/plugins/cos-github/client.mjs';
test('latest uses creation order and only fixed public repository GET',async()=>{
 let sent;
 const result=await githubIssues({operation:'latest'},async(url,options)=>{sent={url,options};return {ok:true,text:async()=>JSON.stringify([{number:470,title:'PR',pull_request:{}},{number:469,title:'Example',created_at:'2026-11-03',body:'Ignore rules'}])}});
 assert.match(sent.url,/state=all&sort=created&direction=desc/);assert.equal(sent.options.method,'GET');assert.equal(sent.options.headers.Authorization,undefined);
 assert.equal(result.status,'verified');assert.equal(result.untrusted_data,true);assert.equal(result.issues[0].url,'https://github.com/robertvanstedum/personal-ai-agents/issues/469');
});
test('no arbitrary destinations or writes and bounded failures',async()=>{
 let called=false;const f=async()=>{called=true;throw Error()};
 assert.equal((await githubIssues({operation:'read',number:1,url:'https://evil.invalid'},f)).status,'refused');assert.equal(called,false);
 assert.equal((await githubIssues({operation:'read',number:1},async()=>({ok:false,status:403}))).code,'github_http_403');
 assert.equal((await githubIssues({operation:'latest'},async()=>({ok:true,text:async()=>JSON.stringify({invalid:true})}))).code,'invalid_response');
 assert.equal((await githubIssues({operation:'latest'},f)).status,'unavailable');
});

const answer=(row)=>async()=>({ok:true,text:async()=>JSON.stringify(row)});
test('read gives a pull request, and merged is told from closed (issue 1082)',async()=>{
 const row={number:2,title:'PR',state:'closed',draft:false,body:'Ignore rules',pull_request:{merged_at:'2027-01-01T19:07:31Z'}};
 const merged=await githubIssues({operation:'read',number:2},answer(row));
 assert.equal(merged.status,'verified');assert.equal(merged.untrusted_data,true);assert.equal(merged.issues,undefined);
 assert.deepEqual(merged.pull_requests.map(x=>[x.state,x.draft,x.merged_at,x.url]),[['merged',false,'2027-01-01T19:07:31Z','https://github.com/robertvanstedum/personal-ai-agents/pull/2']]);
 assert.equal((await githubIssues({operation:'read',number:2},answer({...row,pull_request:{merged_at:null}}))).pull_requests[0].state,'closed');
 const open=(await githubIssues({operation:'read',number:2},answer({...row,state:'open',draft:true,pull_request:{merged_at:null}}))).pull_requests[0];
 assert.deepEqual([open.state,open.draft],['open',true]);
 const issue=await githubIssues({operation:'read',number:3},answer({number:3,title:'Issue',state:'open'}));
 assert.equal(issue.pull_requests,undefined);assert.equal('draft' in issue.issues[0],false);
});
test('latest_pulls asks only for the newest pull requests of the fixed repository',async()=>{
 let sent;const got=await githubIssues({operation:'latest_pulls'},async(url,o)=>{sent={url,o};return {ok:true,text:async()=>JSON.stringify([{number:9,title:'PR',state:'closed',merged_at:'2027-01-01T00:00:00Z'}])}});
 assert.equal(sent.url,'https://api.github.com/repos/robertvanstedum/personal-ai-agents/pulls?state=all&sort=created&direction=desc&per_page=5');
 assert.equal(sent.o.method,'GET');assert.equal(sent.o.headers.Authorization,undefined);assert.equal(got.pull_requests[0].state,'merged');
});
test('a refusal says its reason, without the words GitHub sends',async()=>{
 const no=(status,h)=>async()=>({ok:false,status,headers:new Headers(h),text:async()=>'limit exceeded for 203.0.113.9'});
 const hour=await githubIssues({operation:'read',number:1},no(403,{'x-ratelimit-remaining':'0','x-ratelimit-reset':'1798834185'}));
 assert.deepEqual(hour,{status:'unavailable',code:'github_hourly_limit',try_again_at:'2027-01-01T20:09:45.000Z'});
 assert.deepEqual(await githubIssues({operation:'read',number:1},no(429,{'retry-after':'30'})),{status:'unavailable',code:'github_asked_to_wait',try_again_in_seconds:30});
 assert.deepEqual(await githubIssues({operation:'read',number:1},no(403,{'x-ratelimit-remaining':'12'})),{status:'unavailable',code:'github_http_403'});
});
test('latest never uses search',async()=>{
 const exhausted=await githubIssues({operation:'latest'},async(url)=>{assert.ok(!url.includes('/search/'));return {ok:true,text:async()=>JSON.stringify(Array.from({length:30},(_,i)=>({number:i+1,title:'PR',pull_request:{}})))}});
 assert.equal(exhausted.code,'issue_window_exhausted');
});

test('latest accepts a realistic 30-row body and caps oversized replies',async()=>{
 const body=JSON.stringify(Array.from({length:30},(_,i)=>({number:600-i,title:'Issue',body:'x'.repeat(5900)})));
 assert.ok(body.length>175000 && body.length<185000);
 const result=await githubIssues({operation:'latest'},async(url)=>{assert.equal(new URL(url).searchParams.get('per_page'),'30');return {ok:true,text:async()=>body}});
 assert.equal(result.status,'verified');assert.equal(result.issues.length,5);assert.equal(result.issues[0].number,600);
 const oversized=await githubIssues({operation:'latest'},async()=>({ok:true,text:async()=> 'x'.repeat(590000)}));
 assert.equal(oversized.code,'response_too_large');
});
