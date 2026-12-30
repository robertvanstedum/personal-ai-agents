```
Initiative:   None assigned · Curator · a fault the owner raised on 30 December 2026
Serves:       handoff-claude-code-scan-reads-content-2026-12-30.md, in the owner's words below. No design file names this rule
Purpose:      A Scan and a Deeper Dive read the article before they analyse it, or are not made, so that what the owner reads about an article comes from the article
Departs:      From the build of 29 December 2026, which analysed an unread article from its feed summary and said so. The owner replaced that on 30 December
Supersedes:   The Scan reading added in commit 246e0d330
Status:       built, not yet proved on any host · Claude Code · 30 December 2026
```

# A Scan reads the article, or is not made

**The owner's rule, 30 December 2026.** "A Scan is a brief view on what the article is about, but it can't guess, it
needs to read it. A Deeper Dive is further analysis because I have an interest."

It has worked when every Scan carries a record of what was read, and when an article that cannot be read gives one plain
sentence and nothing else: no Scan, no file and no charge.

**How the reading was lost.**

1. In February 2026 a script, `deep_dive.py`, read the page, up to 15,000 characters.
2. The button on the web page, from spring, used the feed's text from the server's own store, cut at 1,000 characters.
3. Commit ad7a83143 of 28 July took the article from the browser, which sent no summary. Scans then saw a headline.
4. Commit 246e0d330 of 29 December fetched the page, but still analysed unread pages and still trusted the browser.

## For the owner

Press **Scan** as before. One of two things happens.

- **The article was read.** The Scan opens. Its first line says what was read, for example "Read for this scan: the
  article's own text (8,214 characters)." If the article was longer than 12,000 characters, it says that only the first
  part was read.
- **It could not be read.** You see one sentence, for example "Scan not made: the article could not be read (only a
  subscription notice)." Nothing was saved and no model was called. The button stays, so you can try again.

Older Scans that did not read their article are kept. In the Library they are marked **View scan (not read)**, with
**Create scan** beside them. A new Scan is saved beside the old one and becomes the one that opens.

A **Deeper Dive** follows the same rule: it reads the article again, and is not made when it cannot.

## How it works

| Step | What happens | Where |
| --- | --- | --- |
| Request | Only `hash_id`, `interest` and `focus` are read. An unknown ID is refused with 404 | `api_research_generate_scan`, `research_routes.py` |
| Resolve | The article is looked up by its ID in Curator's own files. The ID must fit the stored address | `article_store.py` |
| Read | The page is fetched and judged | `article_reader.py` |
| Refuse or write | An unread article raises `NotRead` before any model call | `generate_scan`, `curator_feedback.py` |
| Show | The job's last line is its result; the status route passes the sentence on | `scan_job.py`, `api_research_generate_scan_status` |

**The stores, in order:** today's briefing (`curator_latest.json`), the radar list (`curator_radar.json`), the article
cache (`curator_cache/<id>.json`), the history (`curator_history.json`). The briefing comes first because every host has
it. The ID is the first five characters of the MD5 of the address. A stored address that does not fit is not used.

**Reading a page.** The reader follows at most five redirects and takes at most 5 MB and 30 seconds. It keeps running
text and drops menus, link lists and short notices. The first 12,000 characters go to the model.

**Only public addresses.** Only http and https are allowed. Before each hop the name is looked up, and every address it
gives must be public. The connection then goes to that same address, so a second lookup cannot lead elsewhere.

**X posts.** The post's own text, from the briefing store, is the content, and the record says `post`. If the stored text
names an article, that article is read instead. X's own pages are never opened, and `t.co` links are not followed.

**The prompt.** The model gets the text, the title, the source and the date. The feed's summary is not sent. The model is
told to say only what the text says and to write "Not stated in the text." for anything else.

## The record in a saved Scan

These lines stand in the head of the file, after `Hash ID`. `read_record` in `scan_documents.py` reads them back.

| Line | Example |
| --- | --- |
| Read | `article` or `post` |
| Read characters | `8214` |
| Read truncated | `no` |
| Read from | the final address, after redirects |
| Read at | `2026-12-30T18:31:15Z` |
| Read sha256 | of the text exactly as the model received it |
| Resolved from | `curator_latest` |

A Scan of 29 December has only the sentence "Read for this scan: the article's own text (N characters)". That still counts
as read. Anything else counts as not read.

**File names.** A Scan is saved as `<id>-<title>.md`. If that name is taken, `-read` is added. A file already on disk is
never overwritten. The lists and the page show one Scan for each article: the latest that read it, else the unread one.

## Why a page is refused

| Shown in the sentence | When |
| --- | --- |
| HTTP 403 (or another code) | The site refused |
| timed out; could not connect; the site was not found; the secure connection failed | The page did not arrive |
| too many redirects | More than five |
| address not allowed; address not valid | Not http or https, not public, or it carries a password |
| not a web page but application/pdf (or another type) | The address is not a page |
| only a subscription notice; only the opening and a subscription notice | A closed article under 3,000 characters |
| the page asks for a sign-in; needs JavaScript; asks for a check that a person is reading; only a cookie or consent notice | No article on the page |
| too little text to be the article, N characters | Under 600 characters |
| no running text on the page | Fewer than three sentences |
| only the feed's summary again | A short page that adds almost nothing to the stored summary |
| the post's own text is not in the briefing store; the address leads to X, whose pages are not read | X |

The limits of 600 and 3,000 characters are judgements, not measurements. They stand at the top of `article_reader.py`.

## Deeper Dive

- **From one Scan.** The job reads the article again, from the store or from the address the Scan saved, if that fits the
  ID. If it cannot be read now, no Dive is made, even when the Scan did read it.
- **From a Scan that did not read.** A Dive is made if the Dive's own reading succeeds. The old analysis is left out of
  what the model gets, because it was a guess. A new Scan first would cost more and add nothing the Dive needs.
- **From research sessions.** Sessions made from a Scan that did not read are left out, and the Dive's head says how many.
- **After a refusal,** a second try continues in the same research thread.

## What was removed

| Before | Now |
| --- | --- |
| `_article_text` in `curator_feedback.py` | Deleted. `article_reader.read_article` is the one reader |
| `fetch_destination_text` in `curator_utils.py` | Kept for X bookmarks in the briefing only; the option added for Scans is gone |
| `resolve_article_reference` | Deleted. `article_store.resolve` is the one resolver |
| `curator_feedback.py bookmark <id>` | Deleted. Only the route below called it |
| `GET /deepdive`, `trigger_deepdive`, and the portal's passthrough | Deleted. The generated briefing page now uses the one route |
| `POST /guest/deep-dive`, the old guest page and its template | Deleted. No page has shown them since guests got the ordinary briefing |
| `deep_dive.py`, `curator_deepdive.py`, `flag_article.py` | Deleted. Nothing ran them |
| The `article` object the two pages sent | Deleted |

## Limits

- Closed sources refuse. Curator has no subscriptions of its own.
- Sites that build the page with JavaScript refuse.
- A long opening of a closed article, over 3,000 characters, can pass as the article.
- An arXiv address gives the abstract, which is what the feed already has, so it refuses.
- Nothing is tried again automatically.
- An article that is in none of the four stores cannot be scanned. This concerns radar articles of earlier days, and saved
  links that never stood in a briefing.
- Briefing pages archived before this change still call the removed route. Their Deep Dive button fails.

## Proof on staging

Each Scan that succeeds is a paid model call. Use one.

1. **A readable article.** Take one from today's briefing and note its ID. Press Scan. Expect a Scan whose file has all
   seven record lines, with `Read: article` and `Resolved from: curator_latest`. Take three named facts from the Scan and
   find each in the article.
2. **An unreadable article.** Choose one behind a subscription. Expect the refusal sentence, no new file in
   `interests/2026/scans`, and no new charge.
3. **A forged browser.** For an ID that has no Scan and that will refuse, post
   `{"hash_id": "<id>", "interest": "test", "article": {"title": "FORGED", "url": "https://example.com"}}` to
   `/api/research/generate-scan`. Expect the same refusal as in step 2. `scan_jobs/<id>.json` must hold only the ID, the
   interest and the focus.
4. **An unknown ID.** Post an ID that is in no store. Expect 404 and "This article is not in Curator's stored briefings."

## Rollback

Deploy the previous curator and portal images. Scans made by this version stay readable there: the older code ignores the
new lines. Nothing is migrated and no file is moved.
