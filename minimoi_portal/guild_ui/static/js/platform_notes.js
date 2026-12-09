// Read back platform-authored cards during a turn. No action is replayed here.
// Each sweep starts at the newest page again: sequence ids can commit out of
// order, so advancing a permanent high-water cursor could lose a late commit.
export function platformNotes({ after, fetchPage, current, insert, kinds = ['platform'] }) {
  const seen = new Set();
  let inFlight = null;
  let high = after;                 // the newest id a complete sweep has read past: safe to start a later reader from
  async function sweep() {
    let before;
    let newest = after;
    const notes = [];
    for (let pages = 0; pages < 5; pages += 1) {
      if (!current()) return false;
      const r = await fetchPage(before);
      if (!current() || !r?.ok || !Array.isArray(r.body?.notes)) return false;
      const rows = r.body.notes;
      if (rows.some((n) => !Number.isSafeInteger(n.id) || n.id <= 0)) return false;
      if (before === undefined && rows.length) newest = Math.max(...rows.map((n) => n.id));
      notes.push(...rows.filter((n) => n.id > after && kinds.includes(n.author_kind)));
      const oldest = rows.length ? Math.min(...rows.map((n) => n.id)) : 0;
      const complete = !r.body.more || oldest <= after;
      // A malformed/repeating page must not loop. Fetches and work are bounded.
      if (!complete && (!oldest || (before !== undefined && oldest >= before))) return false;
      if (complete) {
        for (const n of notes.sort((a, b) => a.id - b.id)) {
          if (!current()) return false;
          if (!seen.has(n.id)) { insert(n); seen.add(n.id); }
        }
        high = Math.max(high, newest);
        return true;
      }
      before = oldest;
    }
    return false; // no partial sweep presented as a complete read-back
  }
  return {
    refresh() {
      if (!inFlight) inFlight = sweep().catch(() => false).finally(() => { inFlight = null; });
      return inFlight;
    },
    high: () => high,
  };
}

export const confirmedStop = (ev) => ev.status === 'stopped' && ev.failure_class === 'stopped'
  && ev.stop_acknowledged === true && ev.tool_admission !== 'unconfirmed';

// One read at a time, a fresh read after completion, then bounded retries.
// A longer outage sleeps until wake() (online/visible), without replaying work.
export function noteWatch({ refresh, schedule = setTimeout, cancel = clearTimeout, onDispose = () => {} }) {
  let disposed = false, timer, finished = false, ending = false, ticking = null, retries = 0;
  const dispose = () => {
    if (disposed) return;
    disposed = true; cancel(timer); onDispose();
  };
  const tick = () => {
    if (disposed || ending) return Promise.resolve();
    if (!ticking) ticking = (async () => {
      cancel(timer);
      const ok = await refresh();
      if (disposed || ending) return;
      if (finished && ok) { dispose(); return; }
      if (finished && ++retries >= 3) return;
      timer = schedule(tick, finished ? 2000 : 1000);
    })().finally(() => { ticking = null; });
    return ticking;
  };
  return {
    wake() { retries = 0; return tick(); },
    dispose,
    async finish() {
      ending = true; cancel(timer);
      // A read started before completion is not the final read-back.
      if (ticking) await ticking;
      ending = false; finished = true;
      if (!disposed) await tick();
    },
  };
}

// After work ends on this page (a job or an agent's report), Master Craftsman may speak up by itself a little later (its
// wake, mc_wake.py, runs every 15 s and then takes a turn). The page polls nothing once the work is closed, so the wake post
// was seen only after a reload (chain break 51, 9 Dec). follow() reads new notes every `every` ms for `forMs`, and each later
// end extends the window; reads are bounded and never replay anything. `refresh` is a platformNotes reader's refresh.
export function newsFollow({ refresh, schedule = (fn, ms) => setTimeout(fn, ms), cancel = (t) => clearTimeout(t),
  now = () => Date.now(), every = 10000, forMs = 180000 }) {
  let timer = null;
  let until = 0;
  function tick() {
    timer = null;
    void Promise.resolve(refresh()).catch(() => false).finally(() => {
      if (!timer && now() < until) timer = schedule(tick, every);
    });
  }
  return {
    follow() {
      until = now() + forMs;
      if (!timer) timer = schedule(tick, every);
    },
    stop() { until = 0; if (timer) { cancel(timer); timer = null; } },
  };
}
