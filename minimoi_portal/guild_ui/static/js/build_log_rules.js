// The Build Log's stage and condition rules (Build Log item 177), kept apart
// from the page so they can be tested on their own. No DOM, no imports.
//
// The queue file stores blocked and rework as a status, with trouble_from
// holding the stage. The page shows them as a condition next to the stage
// ("in build · blocked"). A Save sends:
//   * a condition: to = the condition, stage = the chosen stage (it becomes
//     trouble_from, so a stage change in the same Save is kept);
//   * no condition: to = the chosen stage (this clears any condition).
// A Save that changes nothing is not sent; a missing stage is never filled in
// with a default: the owner is asked to choose one.

export const TROUBLE = ['blocked', 'rework'];
export const STAGE_ORDER = ['idea', 'design', 'backlog', 'spec_ready', 'in_build', 'done', 'deferred', 'cancelled', 'superseded'];

// The stage the row is in: under a condition, the stage it holds ('' when
// that was never recorded); otherwise its status.
export function stageOf(r) {
  if (!r) return '';
  if (r.condition) return r.condition_from || '';
  return r.status || '';
}

// The stages to offer, in path order, from the statuses the server knows.
export function stagesFrom(statuses) {
  const known = (statuses || []).filter((s) => !TROUBLE.includes(s));
  return STAGE_ORDER.filter((s) => known.includes(s)).concat(known.filter((s) => !STAGE_ORDER.includes(s)));
}

// What a Save of the drawer's form should send.
// Returns { error } (nothing is sent), { unchanged: true } (nothing is sent),
// or { to, stage, note } for saveStatus.
export function planStatusSave(r, { stage = '', condition = '', reason = '' } = {}) {
  const chosen = stage || '';
  const why = (reason || '').trim();
  if (condition) {
    if (!TROUBLE.includes(condition)) return { error: 'That condition is not one the queue knows. Nothing was saved.' };
    if (!why) return { error: 'Blocked and Rework need a reason. Nothing was saved.' };
    const same = condition === r.status && why === (r.trouble_reason || '') && chosen === (r.condition_from || '');
    if (same) return { unchanged: true };
    return { to: condition, stage: chosen || null, note: why };
  }
  if (!chosen) {
    return { error: r.condition
      ? `Choose a stage: the stage before ${r.condition} was never recorded. Nothing was saved.`
      : 'Choose a stage: this item has no stage the page knows. Nothing was saved.' };
  }
  if (chosen === r.status) return { unchanged: true };
  return { to: chosen, stage: null, note: null };
}

// Whether a row passes the Stage column filter: a stage matches rows held at
// that stage by a condition too; blocked or rework match the condition.
export function stageFilterPasses(r, value) {
  if (!value) return true;
  if (value === 'unknown') return !r.status_known;
  if (TROUBLE.includes(value)) return r.condition === value;
  return stageOf(r) === value;
}

// The Stage label: "in build · blocked", or "blocked" alone when the stage
// was never recorded.
export function stageLabel(r) {
  const nice = (s) => (s || '').replace(/_/g, ' ');
  const stage = stageOf(r);
  if (r.condition) return stage ? `${nice(stage)} · ${r.condition}` : r.condition;
  return nice(stage);
}

// Search keeps every field it already matches, including the stored status
// label ("blocked"), and also matches the Stage label the row shows
// ("in build · blocked"). The shown label is checked on its own, so a query
// still matches across the fields it matched before.
export function searchMatches(r, query) {
  if (!query) return true;
  const q = String(query).toLowerCase();
  const hay = [r.id, r.title, r.summary, r.notes, r.spec_author, r.status_label, r.trouble_reason, r.priority]
    .join(' ').toLowerCase();
  if (hay.includes(q)) return true;
  return !!(r.status_known && stageLabel(r).toLowerCase().includes(q));
}

// The GitHub column filter matches what the column shows ("#41", from the
// server's github_link) and the stored value (41, "41", a full URL, text).
export function githubFilterPasses(r, value) {
  const want = String(value || '').trim().toLowerCase();
  if (!want) return true;
  const shown = r.github_link && r.github_link.label ? String(r.github_link.label) : '';
  const raw = r.github_issue == null ? '' : String(r.github_issue);
  return shown.toLowerCase().includes(want) || raw.toLowerCase().includes(want);
}

// The saved views, by the stage an item holds (an item blocked in build is in
// "In progress" and in "Trouble"), the same way the Stage filter reads it.
export const VIEWS = {
  next: (r) => !!r.owner_rank,
  ready: (r) => stageOf(r) === 'spec_ready',
  progress: (r) => ['design', 'in_build'].includes(stageOf(r)),
  trouble: (r) => TROUBLE.includes(r.condition || r.status),
  roadmap: (r) => ['idea', 'backlog', 'deferred'].includes(stageOf(r)),
  unassigned: (r) => !r.release,
  all: () => true,
};
