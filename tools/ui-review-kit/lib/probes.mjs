// lib/probes.mjs - ONE self-contained function that Playwright serialises and runs inside the page.
// Everything it needs is defined inside it (page.evaluate cannot see module scope).
// modes: 'layout' (overflow, touch targets, names, clipped text), 'expected' (tab-reachable controls), 'active' (focused element),
//        'input' (first visible text field: after focus, does it fit the shortened viewport and stay unobscured?)
export function probe(opts) {
  const INTERACTIVE = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=tab],[role=checkbox],[role=radio],[role=switch],[role=menuitem],[role=option],[contenteditable=""],[contenteditable=true],[tabindex]';
  const txt = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const cssPath = (el) => {
    const parts = [];
    for (let e = el; e && e.nodeType === 1 && e !== document.documentElement; e = e.parentElement) {
      let s = e.localName;
      if (e.id && document.querySelectorAll('#' + CSS.escape(e.id)).length === 1) { parts.unshift('#' + CSS.escape(e.id)); break; }
      const p = e.parentElement;
      if (p) { const same = [...p.children].filter((c) => c.localName === e.localName); if (same.length > 1) s += ':nth-of-type(' + (same.indexOf(e) + 1) + ')'; }
      parts.unshift(s);
    }
    return parts.join(' > ');
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none') return false;
    return !el.closest('[hidden],[inert],[aria-hidden=true]');
  };
  // While a modal <dialog> is open the page behind it is inert by design: only the dialog's own controls are expected to be reachable.
  const controls = () => {
    const modal = [...document.querySelectorAll('dialog[open]')].find((d) => d.matches(':modal'));
    return [...document.querySelectorAll(INTERACTIVE)].filter((el) => !el.disabled && visible(el) && (!modal || modal.contains(el)));
  };
  const tabbable = (el) => !(el.tabIndex < 0) && !(el.localName === 'input' && el.type === 'hidden');
  const keyOf = (el) => (el.localName === 'input' && el.type === 'radio' && el.name)
    ? 'radio:' + (el.form ? [...document.forms].indexOf(el.form) : -1) + ':' + el.name : cssPath(el);
  const nameOf = (el) => {
    if (txt(el.getAttribute('aria-label'))) return txt(el.getAttribute('aria-label'));
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = txt(lb.split(/\s+/).map((id) => document.getElementById(id)?.textContent || '').join(' ')); if (t) return t; }
    if (el.labels && el.labels.length) { const t = txt([...el.labels].map((l) => l.textContent).join(' ')); if (t) return t; }
    const tag = el.localName, type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && ['submit', 'button', 'reset'].includes(type)) return txt(el.value) || (type === 'submit' ? 'Submit' : type === 'reset' ? 'Reset' : '');
    if (tag === 'input' && type === 'image') return txt(el.getAttribute('alt'));
    if (!['input', 'select', 'textarea'].includes(tag)) {
      const t = txt(el.textContent); if (t) return t;
      const img = el.querySelector('img[alt]:not([alt=""])'); if (img) return txt(img.getAttribute('alt'));
      const svgT = el.querySelector('svg title'); if (svgT && txt(svgT.textContent)) return txt(svgT.textContent);
    }
    return txt(el.getAttribute('title'));
  };

  if (opts.mode === 'expected') {
    const seen = new Set(), out = [];
    for (const el of controls()) { if (!tabbable(el)) continue; const key = keyOf(el); if (seen.has(key)) continue; seen.add(key); out.push({ selector: cssPath(el), key }); }
    return out;
  }
  if (opts.mode === 'active') {
    const el = document.activeElement;
    if (!el || el === document.body || el === document.documentElement) return { selector: 'body', key: null };
    return { selector: cssPath(el), key: keyOf(el) };
  }
  if (opts.mode === 'input') {
    const el = [...document.querySelectorAll('textarea,input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]),[contenteditable=""],[contenteditable=true]')].find((e) => !e.disabled && visible(e));
    if (!el) return { found: false };
    if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
    window.scrollTo(0, 0);
    el.focus();
    const view = (e) => { const r = e.getBoundingClientRect(); return r.top >= 0 && r.bottom <= window.innerHeight && r.left >= 0 && r.right <= window.innerWidth; };
    const inViewAtOnce = view(el);
    if (!inViewAtOnce) el.scrollIntoView({ block: 'center' });
    const r = el.getBoundingClientRect();
    const top = document.elementFromPoint(Math.min(Math.max(r.left + r.width / 2, 0), window.innerWidth - 1), Math.min(Math.max(r.top + r.height / 2, 0), window.innerHeight - 1));
    const unobscured = !!top && (top === el || el.contains(top) || top.contains(el));
    const fits = view(el);
    return { found: true, selector: cssPath(el), visible: fits && unobscured, inViewAtOnce, fits, unobscured };
  }

  // layout
  const doc = document.documentElement;
  const overflow = doc.scrollWidth > window.innerWidth + 1 || document.body.scrollWidth > window.innerWidth + 1;
  const culprits = [];
  if (overflow) for (const el of document.body.querySelectorAll('*')) {
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.right > window.innerWidth + 1 && culprits.length < 5) culprits.push({ selector: cssPath(el), right: Math.round(r.right) });
  }
  const small = [], missing = [];
  const all = controls();
  for (const el of all) {
    if (opts.minTouch > 0 && tabbable(el)) {
      let r = el.getBoundingClientRect();
      if (el.localName === 'input' && (el.type === 'checkbox' || el.type === 'radio')) {
        const lab = el.closest('label') || (el.labels && el.labels[0]);
        if (lab) { const lr = lab.getBoundingClientRect(); if (lr.width * lr.height > r.width * r.height) r = lr; }
      }
      const cs = getComputedStyle(el);
      const inlineInText = el.localName === 'a' && cs.display === 'inline' && txt(el.parentElement?.textContent).length > txt(el.textContent).length;
      if (!inlineInText && (r.width < opts.minTouch - 0.5 || r.height < opts.minTouch - 0.5))
        small.push({ selector: cssPath(el), width: Math.round(r.width * 10) / 10, height: Math.round(r.height * 10) / 10, text: txt(el.textContent).slice(0, 40) });
    }
    if (!nameOf(el)) missing.push({ selector: cssPath(el), role: el.getAttribute('role') || el.localName });
  }
  for (const img of document.querySelectorAll('img')) {
    if (visible(img) && !img.hasAttribute('alt') && !['presentation', 'none'].includes(img.getAttribute('role'))) missing.push({ selector: cssPath(img), role: 'img (no alt attribute)' });
  }
  const clipped = [];
  if (opts.longText) for (const el of document.body.querySelectorAll('*')) {
    if (!visible(el) || el.scrollWidth <= el.clientWidth + 1 || el.clientWidth === 0) continue;
    const cs = getComputedStyle(el);
    if (['hidden', 'clip'].includes(cs.overflowX) && txt(el.textContent) && clipped.length < 10) clipped.push({ selector: cssPath(el), text: txt(el.textContent).slice(0, 50) });
  }
  return { scrollWidth: doc.scrollWidth, innerWidth: window.innerWidth, noHorizontalOverflow: !overflow, overflowCulprits: culprits,
    interactiveCount: all.length, smallTouchTargets: small, missingAccessibleNames: missing, clippedText: clipped };
}
