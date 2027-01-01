const repo = 'robertvanstedum/personal-ai-agents';
const OPERATIONS = ['latest', 'latest_pulls', 'read'];
// GitHub allows an address without a sign-in 60 reads an hour. A refusal says which limit it was and when it ends; GitHub's
// own message is not passed on, because it names the address. (Issue 1082.)
function refusal(r) {
  const h = name => r.headers?.get?.(name) ?? null;
  const out = {status:'unavailable', code:'github_http_' + r.status};
  if (r.status === 403 || r.status === 429) {
    const reset = Number(h('x-ratelimit-reset')), wait = Number(h('retry-after'));
    if (h('x-ratelimit-remaining') === '0') {
      out.code = 'github_hourly_limit';
      if (reset > 0) out.try_again_at = new Date(reset * 1000).toISOString();
    } else if (wait > 0) { out.code = 'github_asked_to_wait'; out.try_again_in_seconds = wait; }
  }
  console.warn(`[cos-github] refused: status=${r.status} code=${out.code} remaining=${h('x-ratelimit-remaining')} reset=${h('x-ratelimit-reset')}`);
  return out;
}
// "closed" says nothing about a pull request: merged and given up are both closed.
const pullFields = x => ({state: x.merged_at || x.pull_request?.merged_at ? 'merged' : x.state, draft: x.draft === true,
  merged_at: x.merged_at || x.pull_request?.merged_at || null});
export async function githubIssues(args, fetcher = fetch) {
  if (!args || !OPERATIONS.includes(args.operation) || Object.keys(args).some(k => !['operation', 'number'].includes(k)) ||
      (args.operation === 'read' && (!Number.isInteger(args.number) || args.number < 1 || args.number > 999999))) {
    return {status:'refused', code:'invalid_request'};
  }
  const path = args.operation === 'latest'
    ? `/repos/${repo}/issues?state=all&sort=created&direction=desc&per_page=30`
    : args.operation === 'latest_pulls' ? `/repos/${repo}/pulls?state=all&sort=created&direction=desc&per_page=5`
    : `/repos/${repo}/issues/${args.number}`;                  // GitHub answers this for pull requests too, with "pull_request" set
  try {
    const r = await fetcher('https://api.github.com' + path, {method:'GET', redirect:'error', signal:AbortSignal.timeout(8000),
      headers:{Accept:'application/vnd.github+json', 'User-Agent':'minimoi-cos-github'}});
    if (!r.ok) return refusal(r);
    const text = await r.text();
    if (text.length > 400000) return {status:'unavailable', code:'response_too_large'};
    const data = JSON.parse(text);
    let rows = args.operation === 'read' ? [data] : data;
    if (!Array.isArray(rows) || rows.some(x=>!Number.isInteger(x.number) || typeof x.title !== 'string')) return {status:'unavailable',code:'invalid_response'};
    const pull = args.operation === 'latest_pulls' || (args.operation === 'read' && Boolean(rows[0].pull_request));
    if (args.operation === 'latest') rows = rows.filter(x => !x.pull_request);
    if (args.operation === 'latest' && !rows.length && data.length === 30) return {status:'unavailable',code:'issue_window_exhausted'};
    return {status:'verified', source:'Live public GitHub API', repository:repo, untrusted_data:true,
      [pull ? 'pull_requests' : 'issues']:rows.slice(0,5).map(x=>({number:x.number,title:x.title.slice(0,500),state:x.state,...(pull ? pullFields(x) : {}),created_at:x.created_at,
        url:`https://github.com/${repo}/${pull ? 'pull' : 'issues'}/${x.number}`,body:String(x.body || '').slice(0,4000)}))};
  } catch { return {status:'unavailable',code:'github_unreachable'}; }
}
