```
Initiative:   INIT-2027-0001 Multi-user MiniMoi
Serves:       ARCHITECTURE_MULTI_USER_AND_INSTALLATION.md design 0.2 (draft), M7.1 inventory v0.1
Purpose:      Make every portal route that forwards to Curator, and three German routes that reach the installation's own accounts, require the right to what is behind them and not only a sign-in, so the account rules the initiative will build on are true today.
Departs:      Nothing
Supersedes:   None
Status:       draft, not yet reviewed   Claude Code   1 January 2027
```

# Routes that needed only a sign-in are closed

**Why.** A review of the code for INIT-2027-0001 found routes where being signed in was the whole check. The portal already had the right rule for each workspace; these routes did not ask it.

**Goal.** One rule per workspace, asked by every route that leads into it.

**How we know it worked.** The attack tests in `tests/test_login_only_routes_closed.py` fail on the code before this change (39 of 59) and pass after it. The existing portal and German tests pass unchanged.

## What was built

### Curator

The portal forwards some top-level URLs to the Curator backend (`/api/…`, `/research/…`, `/feedback`, `/interests/…` and five page names), because Curator pages build some links in script that the proxy cannot rewrite. These now go through one function, `_curator_passthrough` in `minimoi_portal/app.py`, which applies the same rule as `/app/curator/…`:

- the account must have Curator workspace access, otherwise 403;
- a guest gets only the guest paths (briefing, library page, saved scans, static assets), otherwise 403.

The guest path list now exists once (`_CURATOR_GUEST_PATHS`) and both doors use it.

### German

- The guest list for `/app/german/…` still opens `api/`, which the practice pages need. Three prefixes under it are now refused to guests at the portal: `api/google/`, `api/whereby-join`, `api/tutor-brief/`.
- The German backend refuses four routes unless the portal says the caller is the owner: the Drive transcript export, the video room join, and the tutor brief suggestion and generation. A request with no tier header is refused too. This follows the rule already used for the reading refresh.

The public tutor brief page (`/tutor-brief/<token>`) is unchanged.

## What this does not cover

- **Other tiers keep what they had.** A family or admin account still has the full Curator workspace, as the workspace rule says today. Curator has one library and one preference profile for the whole installation; giving each member their own is initiative work, not this change.
- **The Curator backend still checks no identity itself.** The portal is its only gate. The German and Portuguese backends trust the tier and identity headers the portal sends, which are not signed.
- **The Google sign-in routes on the German backend** (`api/google/status`, `auth`, `callback`) are refused to guests at the portal but not owner-gated in the backend, because the sign-in returns to the backend directly, without the portal.
- **Running the German app without the portal** no longer serves the four owner routes, since no tier header is present.
- **A guest's library page** asks `/api/library` for its contents and is refused, as it already was through `/app/curator/…`. What a guest's library should show is a product question for the initiative.

## Proof

| Case | Expected | Test |
|---|---|---|
| Guest, or a one-domain link user, calls any top-level Curator URL | 403, nothing forwarded | `test_curator_doors_refuse_guests_and_link_users` |
| Owner or family calls the same URLs | forwarded as before | `test_curator_doors_still_open_to_curator_members` |
| Guest opens saved scans and the library page | forwarded | `test_guest_keeps_saved_scans_and_library_page` |
| Link user opens any Curator page | 403 | `test_link_user_gets_no_curator_page_at_all` |
| Guest calls the German installation routes through the portal | 403, nothing forwarded | `test_german_guest_refused_installation_routes_at_the_portal` |
| Guest calls a practice route | forwarded | `test_german_guest_keeps_practice_api` |
| Guest, family, admin or no header calls the four routes on the backend | 403, no data read | `test_german_backend_refuses_everyone_but_the_owner` |
| Owner calls them | served | `test_german_backend_lets_the_owner_through`, `test_german_owner_reaches_installation_routes` |

Not yet done: a check on staging with a real guest account, and a second reader's review of the diff.
