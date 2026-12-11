"""Capture the Guild and Chief of Staff screens for the public Look Inside page.

The screens are the real ones, opened on Dev with the capture session. Before
each picture is taken the page's own content is swapped, in the browser only,
for demo content: neutral chat titles, board notes, actions and meeting names.
The signed-in first name and the page artwork stay as they are. Nothing is written to Dev and nothing here reaches production.

    python -m scripts.tools.tour_capture.look_inside_demo --out <private dir>

Every picture is one viewport: 1440x900 at 2x on desktop (2880x1800), and
390x844 at 3x on a phone (1170x2532). Promotion into
``minimoi_portal/static/tour/`` stays a separate reviewed change.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .auth import ensure_authenticated, storage_state_path
from .imaging import optimize_png
from .runner import CAPTURE_STYLE, validate_base_url

DEMO_NAME = ""  # empty keeps the signed-in first name
PROFILES = {
    "desktop": {"width": 1440, "height": 900, "scale": 2, "mobile": False},
    "mobile": {"width": 390, "height": 844, "scale": 3, "mobile": True},
}

GUILD_CHATS = [
    "Update issue 723 to cover MC Files as well",
    "What shipped in Release 1.2?",
    "Plan the weekly backup restore test",
    "Why did last night's Curator run take longer?",
    "Draft a design for saved reading errors",
    "Add a health check for the scheduler",
    "Review the Build Log before Friday",
    "Which jobs run on staging?",
    "Tidy the Board: done notes to the bin",
    "Phone layout: what is left for the chat header?",
]

# The sign-off is the 1 December production exchange already published in
# docs/figures/release-1.2; the opening request is demo wording.
SIGNOFF_THREAD = [
    {"who": "owner", "html": "<p>Issue 723 only covers MC Actions. Please update it "
                             "so it covers MC Files as well, using CoS as the reference.</p>"},
    {"who": "mc", "steps": "Ran 2 commands",
     "html": "<p>Prepared #723 to cover <strong>both MC Actions and MC Files</strong>, "
             "using CoS as the reference. Nothing changes until you reply "
             "<strong>yes P-PG8Q</strong>.</p><p>Captured 1 correction pairs.</p>"
             "<details><summary>Learning note</summary></details>",
     "foot": "Done in 34s · 905 output tokens"},
    {"who": "owner", "html": "<p>yes P-PG8Q</p>"},
    {"who": "mc",
     "html": "<p><a href=\"#\">Issue #723</a> is updated to cover both "
             "<strong>MC Actions and MC Files</strong>, using CoS as the reference.</p>",
     "foot": "Done in 7.0s"},
]

GUILD_NOTES = [
    "Backups checked this morning: last night's copy restores cleanly.",
    "Friday: release notes for 1.2",
    "Release 1.2: Guildhall, Records and sign-offs are live. Next: phone polish.",
    "The Board reads best on the phone. Keep notes short.",
    "The Chief of Staff should see this Board too",
    "Add a restore test to the weekly jobs",
    "Save open to-dos at the end of each chat",
    "Docs day: Thursday",
    "Let helpers hand finished drafts straight to the Master Craftsman",
    "Four slow chat answers last week. Check the gateway timeout.",
    "Polish the chat header and the Board controls.",
    "A bin to drag notes into would make tidying easier.",
    "Lab idea: a small status light for each domain",
    "Ask in Guildhall: phrasebook or reading list first?",
]

MEETINGS = [
    None,  # the open meeting keeps its own title
    "Release 1.2 check-in",
    "Backup and restore review",
    "Phone layout walk-through",
    "What to build next month",
    "Curator sources review",
    "Helpers: the first week",
    "Docs before the release",
    "Cost check: models and plans",
    "Monday planning",
]

COS_CHATS = [
    None,  # the open chat keeps its own title
    "Priorities for the next release",
    "Should French be the next language?",
    "Weekly review: what moved, what stalled",
    "A reading plan for the winter",
    "How to split work between the two agents",
    "Notes from Monday planning",
    "Three goals for the quarter",
    "Set up a weekly review",
    "What to bring to the next Guildhall meeting",
    "German: three sessions a week",
    "Ideas for the Prototype Lab",
]

COS_NOTES = [
    "Weekly review every Sunday evening",
    "Keep it to three goals at a time",
    "German: three sessions a week",
    "Ask the Master Craftsman about the phone layout",
    "Decide the next language by the end of the month",
    "Bring the reading plan to Guildhall",
]

COS_ACTIONS = [
    None,  # the task saved in the open chat
    {"title": "Set up the weekly review", "who": "CoS"},
    {"title": "Read the Release 1.2 notes", "who": "CoS",
     "comment": "CoS: Done; summary saved to Files."},
    {"title": "Decide the next language domain", "who": "you"},
    {"title": "Plan next month's build with the Master Craftsman", "who": "CoS"},
    {"title": "Tidy the Board", "who": "you"},
]

# Runs in every frame after the page has settled.
OVERLAY_JS = r"""
(demo) => {
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const account = document.querySelector(".portal-nav-account");
  const real = (demo.realName || (account && account.textContent.trim()) || "").trim();
  const setText = (el, text) => { if (el) el.textContent = text; };
  const all = (sel) => Array.from(document.querySelectorAll(sel));

  // Guild chat list and open chat
  const chatRows = all(".fh-list .fh-row");
  chatRows.forEach((row, i) => {
    if (i >= demo.guildChats.length) { row.remove(); return; }
    setText(row.querySelector(".fh-title"), demo.guildChats[i]);
    row.toggleAttribute("aria-current", i === 0);
    if (i === 0) row.setAttribute("aria-current", "true");
  });
  const thread = document.querySelector(".calm-craft-chat .mc-thread");
  if (thread && demo.scene === "craft") {
    all("[data-conv-current-title]").forEach((el) => setText(el, demo.guildChats[0]));
    const clock = ["04:36 PM", "04:37 PM", "04:37 PM", "04:38 PM"];
    thread.innerHTML = demo.thread.map((m, i) => {
      const owner = m.who === "owner";
      const steps = m.steps
        ? `<details class="msg-steps"><summary>${m.steps}</summary></details>` : "";
      const foot = m.foot ? `<p class="msg-foot"><span>${m.foot}</span></p>` : "";
      return `<li class="msg msg-note" data-author-kind="${owner ? "owner" : "agent"}" data-kind="note">
        <p class="msg-meta"><span class="msg-label">${owner ? demo.name : "Master Craftsman"}</span> · <span>${clock[i]}</span><span class="msg-extra"> · Build · kept as a note</span></p>
        ${steps}<div class="msg-text msg-md">${m.html}</div>${foot}</li>`;
    }).join("");
    thread.scrollTop = 0;
    const scroller = thread.closest(".calm-craft-chat");
    if (scroller) scroller.scrollTop = 0;
  }

  // Boards (Guild, and the Chief of Staff board in its frame)
  const notes = all(".bd-note");
  if (notes.length) {
    const texts = demo.scene === "cos-board" ? demo.cosNotes : demo.guildNotes;
    let used = 0;
    notes.forEach((note) => {
      const body = note.querySelector(".bd-text");
      if (!body || note.querySelector("img")) {
        // A pinned picture: the Guild's is site artwork, the other is a photo.
        if (demo.scene === "cos-board") note.remove();
        return;
      }
      if (used >= texts.length) { note.remove(); return; }
      body.textContent = texts[used++];
      note.setAttribute("aria-label", "Note: " + body.textContent);
      const more = note.querySelector(".bd-more");
      if (more) more.hidden = true;
    });
    const active = document.querySelector("[data-bd-view='active']");
    if (active) active.textContent = "Active " + all(".bd-note").length;
    const bin = document.querySelector("[data-bd-view='trash']");
    if (bin) bin.textContent = "Bin 2";
    const done = document.querySelector("[data-bd-view='done']");
    if (done) done.textContent = "Done 3";
  }

  // Build Log: tracked work as it is, without test markers
  const rows = all(".bl-matrix tbody tr[data-bl-row]");
  if (rows.length) {
    let cut = 0;
    rows.forEach((row) => {
      if (/\b(UAT|TEST|E2E)\b/i.test(row.textContent)) { row.remove(); cut += 1; }
    });
    all(".bl-matrix tbody tr.bl-group").forEach((head) => {
      let n = 0;
      for (let r = head.nextElementSibling; r && !r.classList.contains("bl-group"); r = r.nextElementSibling) n += 1;
      if (n) head.querySelector("span").textContent = ` · ${n}`;
      else head.remove();
    });
    const left = rows.length - cut;
    const count = document.querySelector(".bl-count strong");
    if (count) count.textContent = `${left} of ${left}`;
    const view = document.querySelector(".bl-view[aria-pressed='true'] .bl-view-n");
    if (view) view.textContent = String(left);
  }

  // Guildhall meeting list
  all(".rm-rooms > li").forEach((li, i) => {
    if (i >= demo.meetings.length) { li.remove(); return; }
    if (demo.meetings[i]) setText(li.querySelector(".rm-row-t"), demo.meetings[i]);
  });
  if (demo.name) all(".rm-face-initials, .rm-av[data-kind='human']").forEach(
    (el) => setText(el, demo.name.slice(0, 2).toUpperCase()));

  // Chief of Staff actions
  const actionRows = all(".fl-table tbody tr[data-fl-row]");
  actionRows.forEach((row, i) => {
    if (i >= demo.cosActions.length) { row.remove(); return; }
    const item = demo.cosActions[i];
    if (!item) return;
    const cells = row.querySelectorAll("td");
    setText(row.querySelector("td.ti"), item.title);
    if (cells[2]) cells[2].textContent = "Action";
    if (cells[3]) cells[3].textContent = item.who;
    const comment = row.querySelector("td.cm");
    if (comment && comment.querySelector(".add") === null) {
      comment.textContent = item.comment || "";
    }
  });

  // The signed-in name, wherever the page prints it
  if (demo.name && real && real !== demo.name) {
    const word = new RegExp("\\b" + esc(real) + "\\b", "g");
    const lower = new RegExp("\\b" + esc(real.toLowerCase()) + "\\b", "g");
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const found = [];
    while (walker.nextNode()) found.push(walker.currentNode);
    found.forEach((node) => {
      const parent = node.parentElement;
      if (parent && /^(SCRIPT|STYLE)$/.test(parent.tagName)) return;
      if (word.test(node.nodeValue) || lower.test(node.nodeValue)) {
        node.nodeValue = node.nodeValue.replace(word, demo.name)
          .replace(lower, demo.name.toLowerCase());
      }
    });
  }
  return real;
}
"""


def _demo(scene: str, real_name: str = "") -> dict:
    return {
        "scene": scene, "name": DEMO_NAME, "realName": real_name,
        "guildChats": GUILD_CHATS, "thread": SIGNOFF_THREAD,
        "guildNotes": GUILD_NOTES, "meetings": MEETINGS,
        "cosNotes": COS_NOTES, "cosActions": COS_ACTIONS,
    }


class Capture:
    def __init__(self, page, base_url: str, out: Path, profile: str):
        self.page, self.base, self.out, self.profile = page, base_url, out, profile
        self.real_name = ""
        self.shots: list[Path] = []

    def go(self, path: str) -> None:
        self.page.goto(self.base + path, wait_until="domcontentloaded")
        self.settle()

    def settle(self) -> None:
        try:
            self.page.wait_for_load_state("networkidle", timeout=12_000)
        except Exception:
            pass
        self.page.wait_for_timeout(900)

    def shot(self, name: str, scene: str) -> None:
        self.settle()
        for frame in self.page.frames:
            try:
                frame.add_style_tag(content=CAPTURE_STYLE)
            except Exception:
                pass  # a strict content policy may refuse the style; harmless
            if not frame.url.startswith(self.base):
                continue
            real = frame.evaluate(OVERLAY_JS, _demo(scene, self.real_name))
            self.real_name = self.real_name or real
        self.page.wait_for_timeout(250)
        raw = self.out / "raw" / f"{name}-{self.profile}.png"
        raw.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(raw))
        self.shots.append(raw)
        print(f"captured {raw.name}")


def _cos_routes(context) -> None:
    """Serve demo titles to the Chief of Staff pages."""

    def conversations(route):
        response = route.fetch()
        data = response.json()
        items = data.get("items", [])[: len(COS_CHATS)]
        for item, title in zip(items, COS_CHATS):
            if title:
                item["title"] = title
        data["items"], data["next"] = items, None
        route.fulfill(response=response, body=json.dumps(data))

    context.route("**/app/cos/ui/history/conversations?*", conversations)
    context.route(
        "**/app/cos/work-cards",
        lambda route: route.fulfill(
            content_type="application/json", body=json.dumps({"admissions": []})
        ),
    )


def run_profile(playwright, base_url: str, out: Path, profile: str, channel: str | None):
    spec = PROFILES[profile]
    repo_root = Path(__file__).resolve().parents[3]
    state = storage_state_path(repo_root, "owner_session")
    launch = {"headless": True}
    if channel:
        launch["channel"] = channel
    browser = playwright.chromium.launch(**launch)
    args = {
        "viewport": {"width": spec["width"], "height": spec["height"]},
        "device_scale_factor": spec["scale"],
        "locale": "en-US", "color_scheme": "light", "reduced_motion": "reduce",
        "is_mobile": spec["mobile"], "has_touch": spec["mobile"],
    }
    if state.exists():
        args["storage_state"] = str(state)
    context = browser.new_context(**args)
    _cos_routes(context)
    page = context.new_page()
    ensure_authenticated(page, context, base_url, "/guild", "owner_session", state)
    cap = Capture(page, base_url, out, profile)
    desktop = profile == "desktop"

    cap.go("/guild-next/")
    cap.shot("guild-01-landing", "landing")
    cap.go("/guild-next/guild/build")
    cap.shot("guild-02-craft-signoff", "craft")
    cap.go("/guild-next/guild/board")
    cap.shot("guild-03-board", "board")
    cap.go("/guild-next/guild/build/log")
    page.locator(".bl-view", has_text="In progress").first.click()
    cap.shot("guild-04-build-log", "log")
    cap.go("/guild-next/guild/rooms")
    cap.shot("guild-05-guildhall", "rooms")
    if desktop:
        page.locator(".rm-rooms a").first.click()
    else:
        page.evaluate("document.querySelector('.rm-rooms a').click()")
    cap.shot("guild-06-meeting", "rooms")
    if desktop:
        page.locator(".rm-panel-btn").first.click()
        cap.shot("guild-07-meeting-panel", "rooms")

    cap.go("/app/cos/ui/home")
    cap.shot("cos-01-landing", "cos")
    cap.go("/app/cos/ui/confer")
    page.evaluate("document.querySelector('.cos-list-row').click()")
    cap.shot("cos-02-confer", "cos")
    page.evaluate(
        "Array.from(document.querySelectorAll('.tab-btn'))"
        ".find(b => b.textContent.trim() === 'Board').click()"
    )
    page.frame_locator("#cos-board").locator(".bd-note").first.wait_for()
    cap.shot("cos-03-board", "cos-board")
    page.evaluate(
        "Array.from(document.querySelectorAll('.tab-btn'))"
        ".find(b => b.textContent.trim() === 'Actions').click()"
    )
    cap.shot("cos-04-actions", "cos")
    browser.close()

    size = (spec["width"] * spec["scale"], spec["height"] * spec["scale"])
    for raw in cap.shots:
        optimize_png(raw, out / "optimized", size, quality=90)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--base-url", default="https://dev.minimoi.ai")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--profile", choices=[*PROFILES, "all"], default="all")
    parser.add_argument("--browser-channel", default=None)
    args = parser.parse_args()
    base_url = validate_base_url(args.base_url)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        for profile in PROFILES if args.profile == "all" else [args.profile]:
            run_profile(playwright, base_url, args.out, profile, args.browser_channel)


if __name__ == "__main__":
    main()
