/**
 * realtime-lesson-view.js: the model choice, the switch, the comparison and the measured numbers on a lesson page.
 * Serves specs/realtime-model-switching-2026-12-30.md. German and Portuguese pass their own words; everything else is here
 * once, so the two pages cannot drift apart. The models in the select come from the server, never from this file.
 */
export class LessonView {
  /** elements: {select, start, end, change, note, compare, results}; compare and results may be missing (measuring off).
   *  words: see either page. storageKey: where this browser remembers the choice. */
  constructor({ elements, words, storageKey }) {
    this._el = elements;
    this._words = words;
    this._key = storageKey;
    this._now = { phase: "idle" };
    this._lesson = null;
    this._rated = new Set();
    const { select, change, compare } = elements;
    try {                                            // storage may be blocked: the choice is then not remembered
      const saved = localStorage.getItem(storageKey);
      if (saved && [...select.options].some((option) => option.value === saved)) select.value = saved;
    } catch (_) { /* the server's default stays selected */ }
    if (compare) compare.checked = false;            // off at every load, also where the browser restores forms
    select?.addEventListener("change", () => {
      try { localStorage.setItem(this._key, select.value); } catch (_) { /* not remembered */ }
      this._render();
    });
    compare?.addEventListener("change", () => this._render());
    change?.addEventListener("click", () => {
      if (!this._lesson) return;
      if (this._now.phase === "live") this._lesson.requestSwitch(this.choice());
      else if (this._now.phase === "waiting") { this._select(this._now.active); this._lesson.cancelSwitch(); }
      else if (this._now.phase === "stopped") this._lesson.resume(this.choice());
    });
  }

  /** {provider, model, label} as selected, or null. */
  choice() {
    const { select } = this._el, option = select?.options[select.selectedIndex];
    return option?.dataset.provider ? { provider: option.dataset.provider, model: option.dataset.model, label: option.textContent.trim() } : null;
  }

  comparing() { return this._el.compare?.checked === true; }

  follow(lesson) { this._lesson = lesson; }

  _select(choice) {
    const { select } = this._el;
    const option = choice && [...select.options].find((one) => one.dataset.provider === choice.provider && one.dataset.model === choice.model);
    if (option) select.value = option.value;
  }

  show(phase) {
    this._now = phase;
    if (phase.phase === "stopped") this._select(phase.usable);      // the last model that worked is offered first
    this._render();
  }

  _render() {
    const { start, end, change, note, select, compare } = this._el, w = this._words, p = this._now;
    const resting = p.phase === "idle" || p.phase === "ended";
    start.style.display = resting ? "" : "none";
    end.style.display = resting ? "none" : "";
    select.disabled = ["starting", "switching", "waiting"].includes(p.phase);
    if (compare) compare.disabled = !resting;
    const chosen = this.choice();
    const other = !!(p.active && chosen && (chosen.provider !== p.active.provider || chosen.model !== p.active.model));
    const said = [];
    let action = "";
    if (p.phase === "live") {
      said.push(w.active(p.active.label));
      if (other) { action = w.change; said.push(this.comparing() ? w.restart : w.reconnect); }
    } else if (p.phase === "waiting") {
      said.push(w.active(p.active.label), w.waiting(p.next.label));
      action = w.cancel;
    } else if (p.phase === "switching" && p.next) said.push(w.switching(p.next.label));
    else if (p.phase === "stopped") {
      said.push(w.failed(p.failure?.choice?.label || "", this._why(p.failure)));
      action = w.resume(chosen.label);
    } else if (resting && this.comparing()) said.push(w.comparing);
    note.textContent = said.join(" ");
    change.textContent = action;
    change.style.display = action ? "" : "none";
  }

  _why(failure) {
    const w = this._words;
    if (failure?.status === 429) return w.too_many;
    if (failure?.reason === "not_released") return w.not_released;
    if (failure?.reason === "connection_timeout") return w.timed_out;
    return String(failure?.detail || failure?.reason || "").slice(0, 200);
  }

  /** The calls measured so far, and one optional rating for the newest one. */
  measured(calls) {
    const { results } = this._el, w = this._words;
    if (!results) return;
    results.replaceChildren();
    results.style.display = calls.length ? "" : "none";
    const line = (text) => { const p = document.createElement("div"); p.textContent = text; results.append(p); return p; };
    line(w.measured_heading);
    for (const call of calls) line(w.measured(call));
    const last = calls[calls.length - 1];
    if (!last?.connected || this._rated.has(last.id)) return;
    const row = line(w.rate(last.label) + " ");
    const pick = (label) => {
      const wrap = document.createElement("label"), select = document.createElement("select");
      for (const value of ["", "1", "2", "3", "4", "5"]) {
        const option = document.createElement("option");
        option.value = value; option.textContent = value || "–";
        select.append(option);
      }
      wrap.textContent = `${label} `;
      wrap.append(select);
      row.append(wrap, " ");
      return () => (select.value ? Number(select.value) : null);
    };
    const naturalness = pick(w.naturalness), delay = pick(w.delay);
    const button = (text, work) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "btn-delivery"; b.textContent = text;
      b.addEventListener("click", work);
      row.append(b, " ");
    };
    const lesson = this._lesson;
    button(w.save, () => { if (lesson.rate(last.id, { naturalness: naturalness(), delay: delay() })) { this._rated.add(last.id); row.textContent = w.thanks; } });
    button(w.skip, () => { this._rated.add(last.id); row.remove(); });
  }
}
