// The Work page's escalations: Seen and Close (specs/mm13-path2.md section 9). The page is read again after a change.
const root = document.getElementById('escalations');
const said = document.getElementById('escalations-said');
if (root) root.addEventListener('click', async event => {
  const button = event.target.closest('button[data-escalation]');
  if (!button) return;
  button.disabled = true;
  let words = 'I could not confirm the change. Try again.';
  try {
    const res = await fetch(button.dataset.escalation, {
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRF-Token': root.dataset.csrf, 'X-Record-Mode': 'on_record' },
      body: JSON.stringify({ state: button.dataset.state }),
    });
    if (res.ok) { location.reload(); return; }
    words = (await res.json()).message || words;
  } catch { /* the words above say it */ }
  said.textContent = words;
  button.disabled = false;
});
