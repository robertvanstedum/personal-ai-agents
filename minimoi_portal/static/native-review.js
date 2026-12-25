(() => {
  const panel = document.querySelector('[data-native-review]');
  if (!panel) return;
  const status = panel.querySelector('[data-review-status]');
  const prefix = ['native-review', panel.dataset.sessionPartition, panel.dataset.actionUrl].join(':');
  const pending = (pendingKey) => {
    try { return JSON.parse(sessionStorage.getItem(pendingKey)); }
    catch (_) { return null; }
  };
  const requestKey = prefix + ':request';
  const unresolved = pending(requestKey);
  if (unresolved && [...panel.querySelectorAll('[data-request-command]')]
    .some((row) => row.dataset.requestCommand === unresolved.command)) {
    sessionStorage.removeItem(requestKey);
  }
  let submitting = false;
  panel.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (submitting) return;
    const form = event.target;
    const intent = {action: form.dataset.action, revision: Number(form.dataset.revision)};
    if (form.dataset.case) intent.case = form.dataset.case;
    new FormData(form).forEach((value, key) => { intent[key] = value; });
    const fingerprint = Array.from(new Uint8Array(await crypto.subtle.digest(
      'SHA-256', new TextEncoder().encode(JSON.stringify(intent)),
    )), (byte) => byte.toString(16).padStart(2, '0')).join('');
    if (submitting) return;
    const pendingKey = intent.case
      ? [prefix, intent.case, intent.action, intent.revision].join(':')
      : requestKey;
    const saved = pending(pendingKey);
    if (saved && saved.fingerprint !== fingerprint) {
      status.textContent = 'Retry the previous action with the same inputs before starting another.';
      return;
    }
    const command = saved?.command || crypto.randomUUID();
    sessionStorage.setItem(pendingKey, JSON.stringify({fingerprint, command}));
    submitting = true;
    event.submitter.disabled = true;
    try {
      const response = await fetch(panel.dataset.actionUrl, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': panel.dataset.csrf, 'X-Record-Mode': 'on_record'},
        body: JSON.stringify({...intent, command}),
      });
      const result = await response.json();
      if (response.status >= 500) throw new Error();
      sessionStorage.removeItem(pendingKey);
      if (response.ok) location.reload();
      else status.textContent = result.error || 'The review could not be updated.';
    } catch (_) {
      status.textContent = 'The result is uncertain. Retry this action with the same inputs.';
    } finally {
      submitting = false;
      event.submitter.disabled = false;
    }
  });
})();
