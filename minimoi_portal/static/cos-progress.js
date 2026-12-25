// Owner-initiated reads only. Never treat a report as verification.
const anchor = document.querySelector('#tab-flight .fl-main [data-wc]');
if (anchor && !document.querySelector('#review-progress')) {
  const panel = document.createElement('section');
  panel.className = 'wc';
  panel.id = 'review-progress';
  panel.innerHTML = `<h2>Handoff progress</h2>
    <button class="fl-btn" data-recent>Recent MC handoffs</button>
    <section data-recent-results aria-live="polite"></section>
    <form><label>MC request ID <input required maxlength="42" placeholder="r-…" autocomplete="off"></label>
    <button class="fl-btn">Check request</button></form>
    <p role="status"></p>
    <h3>Workshop history</h3>
    <button type="button" class="fl-btn">Check Workshop reviews</button>
    <div role="status"></div>`;
  anchor.after(panel);
  const form = panel.querySelector('form');
  const input = panel.querySelector('input');
  const check = panel.querySelector('button[type=button]');
  const labels = {'needs owner':'Waiting for your reply', queued:'Recorded, awaiting pickup', acknowledged:'Picked up', returned:'Report returned (agent-reported)', 'answer incomplete':'Report only acknowledged the assignment'};
  const recent = panel.querySelector('[data-recent]');
  recent.onclick = async () => {
    const target = panel.querySelector('[data-recent-results]');
    recent.disabled = true;
    target.textContent = 'Checking…';
    try {
      const res = await fetch('/app/cos/review-progress?recent=1',
        {cache:'no-store', redirect:'error', signal:AbortSignal.timeout(9000)});
      if (!res.ok) throw Error();
      const {requests} = await res.json();
      target.textContent = requests.length ? '' : 'No accessible MC handoffs in recent history.';
      for (const item of requests) {
        const row = document.createElement('p');
        row.style.cssText = 'padding:10px 0;border-bottom:1px solid #aaa6;overflow-wrap:anywhere';
        const label = document.createElement('strong');
        label.textContent = item.recipient+' · '+(labels[item.state] || item.state);
        const link = document.createElement('a');
        link.textContent = item.state === 'needs owner' ? 'Open MC to reply' : 'Open MC conversation';
        link.href = '/guild-next/guild/build?c='+encodeURIComponent(item.conversation);
        row.append(label, document.createElement('br'), new Date(item.recorded).toLocaleString()+' · '+item.id,
          document.createElement('br'), link);
        target.append(row);
      }
    } catch {
      target.textContent = 'Recent handoffs unavailable. Try again.';
    } finally {
      recent.disabled = false;
    }
  };
  async function read(button, output, id) {
    button.disabled = true;
    output.textContent = 'Checking…';
    try {
      const res = await fetch('/app/cos/review-progress' + (id ? '?request=' + encodeURIComponent(id) : ''),
                              {cache:'no-store', redirect:'error', signal:AbortSignal.timeout(9000)});
      if (res.status === 404 && id) {
        output.textContent = 'No accessible request with that ID.';
        return;
      }
      if (!res.ok) throw Error();
      const data = await res.json();
      if (id) {
        output.textContent = [data.id, data.recipient, labels[data.state] || data.state,
                              'Recorded ' + new Date(data.recorded).toLocaleString()].join(' · ');
        return;
      }
      const date = data.as_of ? new Date(data.as_of).toLocaleString() : 'unknown';
      output.textContent = 'Workshop snapshot · Last event ' + date + '. Historical only. Current activity is unknown. ' +
        (data.total ? 'Showing ' + data.reviews.length + ' of ' + data.total + ' reviews.' : 'No review requests in this snapshot.');
      for (const review of data.reviews) {
        const line = document.createElement('p');
        line.textContent = [review.request_id, review.state, ...Object.entries(review.recipients)
          .map(([name,state]) => name + ' — ' + state)].join(' · ');
        output.append(line);
      }
    } catch {
      output.textContent = 'Progress is unavailable. Try again.';
    } finally {
      button.disabled = false;
    }
  }
  form.addEventListener('submit', e => {
    e.preventDefault();
    if (input.value.trim()) read(form.querySelector('button'), form.nextElementSibling, input.value.trim());
  });
  check.onclick = () => read(check, check.nextElementSibling);
}
