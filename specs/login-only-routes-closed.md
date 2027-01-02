```
Initiative:   INIT-2027-0001 Multi-user MiniMoi
Serves:       ARCHITECTURE_MULTI_USER_AND_INSTALLATION.md design 0.2 (draft), M7.1 inventory v0.1
Purpose:      Make every portal route that forwards to Curator, and three German routes that reach the installation's own accounts, require the right to what is behind them and not only a sign-in, so the account rules the initiative will build on are true today.
Departs:      Nothing
Supersedes:   None
Status:       reviewed by Grok on 1 January 2027 (ready with changes; changes made, see Review)   Claude Code   1 January 2027
```

# Routes that needed only a sign-in are closed

**Why.** A review of the code for INIT-2027-0001 found routes where being signed in was the whole check. The portal already had the right rule for each workspace; these routes did not ask it.

**Goal.** One rule per workspace, asked by every route that leads into it.

**How we know it worked.** The attack tests in `tests/test_login_only_routes_closed.py` fail on the code before this change (72 of 116) and pass after it. The existing portal and German tests pass unchanged.

## What was built

### Curator

The portal forwards some top-level URLs to the Curator backend (`/api/…`, `/research/…`, `/feedback`, `/interests/…` and five page names), because Curator pages build some links in script that the proxy cannot rewrite. These now go through one function, `_curator_passthrough` in `minimoi_portal/app.py`, which applies the same rule as `/app/curator/…`:

- the account must have Curator workspace access, otherwise 403;
- a guest gets only the guest paths, otherwise 403.

The guest paths are three pages matched by their whole name (`briefing`, `curator_briefing.html`, `curator_library.html`) and two folders (`interests/`, `static/`). Both doors ask one function, `_curator_guest_path_allowed`. They differ only in how they refuse a guest: `/app/curator/…` sends the guest back to the briefing, as before; the top-level URLs answer 403, because script calls them.

Two small changes for guests under `/app/curator/…` follow from using one list: `curator_briefing.html` (the briefing under its other name) is now allowed there, and a name that only begins like `briefing` or `curator_library` is no longer forwarded.

### German

- The guest list for `/app/german/…` still opens `api/`, which the practice pages need. Four prefixes under it are now refused to guests at the portal: `api/google/`, `api/whereby-join`, `api/tutor-brief/`, `api/send-to-telegram`.
- The German backend refuses five routes unless the portal says the caller is the owner: the Drive transcript export, the video room join, the tutor brief suggestion and generation, and the send to Telegram (which goes to the owner's chat through the installation's bot, whoever asks). A request with no tier header is refused too. This follows the rule already used for the reading refresh.
- The Portuguese backend refuses its two sends to Telegram (`api/pt/send-telegram`, `api/pt/send-prompt-telegram`) unless the caller is the owner, for the same reason and by the same rule. The Portuguese proxy in the portal is unchanged.

The public tutor brief page (`/tutor-brief/<token>`) is unchanged.

## What this does not cover

- **Other tiers keep what they had.** A family or admin account still has the full Curator workspace, as the workspace rule says today. Curator has one library and one preference profile for the whole installation; giving each member their own is initiative work, not this change.
- **The Curator backend still checks no identity itself.** The portal is its only gate. The German and Portuguese backends trust the tier and identity headers the portal sends, which are not signed.
- **The Google sign-in routes on the German backend** (`api/google/status`, `auth`, `callback`) are refused to guests at the portal but not owner-gated in the backend, because the sign-in returns to the backend directly, without the portal. For these the portal is the only gate, and a family or admin account still reaches them. A test pins this so the gap cannot close or widen unnoticed.
- **Running the German app without the portal** no longer serves the five owner routes, since no tier header is present.
- **The owner's buttons still show for a family account** on the German conversation page (tutor brief, Drive transcript, Telegram) and now answer with an error. Hiding them is a page change, not done here.
- **The owner's buttons still show for a family account in Portuguese** (the two sends to Telegram) and now answer with an error.
- **The guest briefing still shows research actions** (investigate, follow a thread, leanings, topics). They call top-level Curator data routes, which now answer 403 for a guest. Through `/app/curator/…` they were already turned away. Hiding them is a page change, not done here.
- **A guest does not reach saved scans.** Files under `interests/` are forwarded, but the backend answers the scans index and each scan page with a redirect to pages outside the guest paths, so the guest lands on the briefing. That was so before this change. Whether guests should see scans is a product question.
- **A guest's library page** asks `/api/library` for its contents and is refused, as it already was through `/app/curator/…`. What a guest's library should show is a product question for the initiative.

## Proof

| Case | Expected | Test |
|---|---|---|
| Guest, or a one-domain link user, calls any top-level Curator URL | 403, nothing forwarded | `test_curator_doors_refuse_guests_and_link_users` |
| Owner or family calls the same URLs | forwarded as before | `test_curator_doors_still_open_to_curator_members` |
| Guest opens the guest pages and a file under `interests/` | forwarded | `test_guest_is_forwarded_for_the_guest_paths_only` |
| Guest asks for a name that only begins like a guest page, or a page outside the list | not forwarded | `test_guest_page_names_are_matched_whole` |
| Link user opens any Curator page | 403 | `test_link_user_gets_no_curator_page_at_all` |
| Guest calls the German installation routes through the portal | 403, nothing forwarded | `test_german_guest_refused_installation_routes_at_the_portal` |
| Guest calls a practice route | forwarded | `test_german_guest_keeps_practice_api` |
| Guest, family, admin or no header calls the five routes on the backend | 403, no data read, nothing sent | `test_german_backend_refuses_everyone_but_the_owner` |
| Guest header calls the Google sign-in status on the backend | answered (the stated gap) | `test_german_backend_leaves_google_sign_in_status_ungated` |
| Family opens the Google sign-in through the portal | forwarded (the stated gap) | `test_german_family_is_still_forwarded_to_google_sign_in` |
| Owner calls each owner route through the portal | forwarded | `test_german_owner_is_forwarded_for_every_owner_route` |
| Link account opens anything in German | 403, nothing forwarded | `test_link_user_reaches_nothing_in_german` |
| Guest, family, admin or no header calls the Portuguese sends to Telegram | 403, nothing sent | `test_portuguese_backend_sends_to_telegram_for_the_owner_only` |
| Owner calls the Portuguese sends to Telegram | sent | `test_portuguese_backend_lets_the_owner_send` |
| Owner calls them | served | `test_german_backend_lets_the_owner_through`, `test_german_owner_reaches_installation_routes` |

Not tested: the owner's success on tutor brief generation and on the Drive transcript (both need the installation's own accounts).

## Review

Grok read the diff and the surrounding routes on 1 January 2027, read-only, and answered **ready with changes**. It could not break the main claims: it found no forwarding route left outside the gate, and path tricks with `..` or encodings are stopped by the proxy before the backend.

| Finding | What changed |
|---|---|
| A portal comment said the backend gates all the Google routes; it gates one | Comment corrected; the gap is in "What this does not cover" and pinned by a test |
| Spec and test said guests keep saved scans; the backend redirects them away | Claim withdrawn; test renamed and made to say what is true |
| The send to Telegram was forwarded for guests and served to family | Refused to guests at the portal; owner only in the backend |
| Guest pages matched by prefix | Matched by whole name |
| The two Curator doors refuse a guest differently, and the spec said they were the same | Spec and comment corrected |
| Doors and cases missing from the tests | Added: two more pages, `/research`, two more data routes, POST where the page sends POST |
| Owner buttons shown to family now answer with an error | Stated in "What this does not cover" |

Checked on staging with made-up guest, link and family accounts at the first reviewed head and again at the head after the first review.

Grok read the change a second time on 2 January 2027, at the head after the first review, as the first real run of the review route then being built. Five findings:

| Finding | What changed |
|---|---|
| The Google sign-in routes have no owner check in the backend | Already stated above as a gap; unchanged. Closing it needs the sign-in's return to come through the portal, which is its own change |
| The test pinning that gap accepted any answer but 403 | Now requires the answer itself; a second test pins that family is still forwarded |
| The guest briefing shows research actions that now answer 403 | Stated in "What this does not cover" |
| The Portuguese sends to Telegram had the same hole as the German one | Owner only in the backend, with tests |
| Owner success and the link account were untested on some German routes | Tests added |

The changes after the second review were put on staging on 2 January 2027 and rechecked: through the portal with made-up guest, link and family accounts, and on the Portuguese backend by tier (guest, family, admin and no tier refused; the owner passes the gate). The owner's own path through the portal is not checked.
