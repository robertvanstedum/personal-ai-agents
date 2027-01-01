#!/usr/bin/env python3
"""Automatic UAT for staging (SPEC_AUTOMATIC_UAT v0.1, sections 3 and 4).

Drives dev.minimoi.ai the way Robert does his staging checklist: a real Chromium (Playwright, sync API), at desktop
size (1280x800) and phone size (375x812). It signs in through the staging-only ``POST /uat/sign-in`` door, runs every
non-voice case, and writes ``report.json`` and ``report.md`` with evidence for each case.

Rules it keeps (spec section 3):
* agent replies are checked against facts (ids, key words), never exact wording;
* every run uses new chats and a new meeting named ``uat-<run id>`` with only MC and CoS;
* it never answers "yes" to anything that reaches outside mini-moi: :func:`approval_text` refuses "yes" for every case
  except B1 (typed in a meeting, where it must confirm nothing), and B5 can only ever answer "no". One switch opens one more: with
  ``UAT_BUILD_E2E=1`` in the environment, B7 answers "yes P-XXXX" to its own build card, which opens a real DRAFT pull
  request on the public repository. Without the switch B7 is a skip, and B6 (always on) only ever sends a plain "yes",
  and only after the card itself has said that a plain yes starts nothing;
* it never starts a voice call or spends voice minutes, and it puts Robert's saved Voice back after A2;
* the sign-in token is read from an environment variable, sent only in the sign-in header, and scrubbed from every
  report.

Which cases run: all of them, or the comma list in ``--only`` (or, when ``--only`` is not given, in the environment
variable ``UAT_CASES``, which ``run_staging_uat.sh`` passes into the container). The report, the totals and the exit
code cover only the cases that ran. The 1.3 cases (ids starting with E, specs/mm13-certification-1223.md) and the work
thread cases (ids starting with T, specs/mm13-path2.md section 11) run only when they are named, except T6: the owner's own
ask in the chat is in every run. The T cases ask the real Codex and Claude Code small questions that only read, which costs
money, and conclude every thread they open.

Exit code: 0 when no case failed or errored, 1 when any did, 2 for a usage or configuration problem.

Playwright is imported only when a run starts, so ``--list`` and the offline tests need no browser.
"""
from __future__ import annotations

import argparse
import base64
import dataclasses
import datetime as _dt
import hashlib
import json
import os
import re
import sys
import time
import traceback
import uuid
from pathlib import Path
from typing import Callable
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"

DEFAULT_BASE_URL = "https://dev.minimoi.ai"
DEFAULT_TOKEN_ENV = "MINIMOI_UAT_TOKEN"
SIGNIN_PATH = "/uat/sign-in"
SIGNIN_HEADER = "X-MiniMoi-UAT-Token"          # minimoi_portal/uat_signin.py HEADER

GUILD = "/guild-next"                            # minimoi_portal/guild_mounts.py NEXT_PREFIX
GUILD_API = GUILD + "/api/v1"
MC_PAGE = GUILD + "/guild/build"
ROOMS_PAGE = GUILD + "/guild/rooms"
RECORDS_API = "/app/records/api/v1"             # pages.py rooms config "api": "/app/records/api"
COS_PAGE = "/app/cos/ui/confer"
COS_UI = "/app/cos/ui"

DESKTOP = {"width": 1280, "height": 800}
PHONE = {"width": 375, "height": 812}
PHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Version/18.0 Mobile/15E148 Safari/604.1")

REPLY_TIMEOUT_S = 180                            # per agent reply
POLL_S = 3.0

CASES_ENV = "UAT_CASES"                          # comma list of case ids; unset or empty = every case
BUILD_E2E_ENV = "UAT_BUILD_E2E"                  # "1" lets B7 start a real build (a draft pull request on the public repo)
BUILD_REPO = "robertvanstedum/personal-ai-agents"
CARD_GRACE_S = 45                                # a card may land a moment after the reply it belongs to
PLAIN_YES_WAIT_S = 30                            # B6: how long a wrongly started build gets to show itself
BUILD_WAIT_S = 25 * 60                           # B7: the runner builds, tests and publishes
BUILD_POLL_S = 20.0

STATUSES = ("pass", "fail", "skip", "manual", "error")


# ── Results and the case registry ────────────────────────────────────────────────────────────────────────────────

@dataclasses.dataclass
class Result:
    id: str
    title: str
    status: str
    evidence: dict
    seconds: float = 0.0

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "status": self.status, "evidence": self.evidence,
                "seconds": round(self.seconds, 1)}


class CaseFail(Exception):
    """A check that did not hold. Carries the evidence gathered so far."""

    def __init__(self, reason: str, evidence: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.evidence = evidence or {}


class CaseSkip(Exception):
    def __init__(self, reason: str, evidence: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.evidence = evidence or {}


@dataclasses.dataclass
class Case:
    id: str
    title: str
    fn: Callable | None          # None for cases the runner never automates (manual / not seen)
    kind: str = "auto"           # auto | manual
    manual_note: str = ""
    named_only: bool = False     # True: left out of an ordinary run, runs only when its id is given


CASES: list[Case] = []


def case(cid: str, title: str, named_only: bool = False):
    def wrap(fn):
        CASES.append(Case(cid, title, fn, named_only=named_only))
        return fn
    return wrap


def manual_case(cid: str, title: str, note: str):
    CASES.append(Case(cid, title, None, kind="manual", manual_note=note))


def case_ids(named_only: bool = False) -> list[str]:
    """The ids of an ordinary run, or with ``named_only`` the ids that run only when they are named."""
    return [c.id for c in CASES if c.named_only is named_only]


def select_cases(only: str | None) -> list[Case]:
    """The cases to run, in registry order. ``only`` is a comma list of ids; an unknown id is a usage error. Without it:
    every case except those that run only when named."""
    if not only:
        return [c for c in CASES if not c.named_only]
    wanted = [x.strip().upper() for x in only.split(",") if x.strip()]
    known = case_ids() + case_ids(named_only=True)
    unknown = [w for w in wanted if w not in known]
    if unknown:
        raise ValueError(f"unknown case id(s): {', '.join(unknown)}; known: {', '.join(known)}")
    return [c for c in CASES if c.id in wanted]


# ── Evidence matchers (pure; unit-tested offline) ────────────────────────────────────────────────────────────────

P_CODE = re.compile(r"\bP-[A-Z0-9]{4}\b")
TASK_ID = re.compile(r"\bTK-cos-[0-9a-f]{6,}\w*", re.I)
PI_ID = re.compile(r"\bPI-20\d{2}-\d{4}\b")
INIT_ID = re.compile(r"\bINIT-\d+", re.I)
SHA256_HEX = re.compile(r"\b[0-9a-f]{64}\b")
ROUTE_ID = re.compile(r"\b(?:api|plan|sub|subscription)-(?:openai|xai|anthropic|google|grok)[-\w]*", re.I)
PLATFORM_TROUBLE = re.compile(r"Platform:[^\n]*(?:refused|could not be confirmed|did not finish|failed)", re.I)
# The approval command grammar Records accepts (domains/records/room_approval.py _COMMAND): the whole message.
APPROVAL_COMMAND = re.compile(
    r"^\s*(?:@?(?:mc|cos|master craftsman|chief of staff)\s*[,:]?\s*)?(yes|no)\s+(?:proposal\s+)?p-[a-z0-9]{4}\.?\s*$",
    re.I)

C2_TARGETS = ("248w2as6",)
CAREER_IDS = ("gghhx28k", "eaqwy0mm")


def find_p_code(text: str | None) -> str | None:
    m = P_CODE.search(text or "")
    return m.group(0) if m else None


def match_b2(reply: str | None) -> bool:
    return "copperleaf" in (reply or "").lower()


# Every way a partner names the owner's own chat with him or her; they mix languages on purpose.
_PRIVATE_CHAT = re.compile(
    r"private?(?:r|n|s|m)?\s+(?:\w+\s+)?(?:chat|conversation|gespräch|unterhaltung)|(?:chat|conversa)\s+privad[ao]|"
    r"privatchat|(?:direct|one-to-one)\s+chat|direktchat", re.I)


_RECORD_NAMES = (TASK_ID, PI_ID, re.compile(r"github\.com/[^\s]+/issues/\d+", re.I))
# A sentence that says the partner did it, now. It wins over the words for "exists already".
_MADE_NOW = re.compile(
    r"\b(?:i|we)(?:['’]ve| have)? (?:(?:just|now|also|already) )*(?:filed|created|tracked|opened|saved|attached|added|made|updated)\b"
    r"|\b(?:now|just) (?:been )?(?:filed|created|tracked|opened|saved|attached|added|updated)\b"
    r"|(?<!already )(?<!not )(?<!n't )(?<!nothing )\b(?:attached|added|updated)\b(?! already)"
    r"|(?<!already )(?<!already been )(?<!not )\b(?:filed|created|tracked|opened) (?:it |this |them )?(?:as|under)\b"
    r"|\b(?:ich habe|habe ich)\b(?![^.!?]*\b(?:nicht|nichts|kein\w*)\b)[^.!?]*\b(?:angelegt|abgelegt|erstellt|eingetragen|angehängt)\b", re.I)
_THERE_BEFORE = re.compile(
    r"\balready (?:exists?|existed|there|filed|tracked|open|on|in|have|has|recorded|parked)\b|\bexisting\b|\bexists already\b"
    r"|\b(?:gibt es|existiert|besteht|ist|liegt) (?:\w+ )?(?:bereits|schon)\b|\bjá existe\b|\bya existe\b|\bexiste déjà\b", re.I)
_NONE_BEFORE = re.compile(r"\b(?:no|none|nothing|kein\w*)\b[^.!?]{0,60}\b(?:already exist|existing|bereits|schon)", re.I)


def made_in_reply(reply: str | None) -> str | None:
    """The first record a reply names as made, or None. A record it says was there before is not one it made: staging,
    24 December 2026, CoS refused correctly and then named the initiative an earlier run had filed under the same
    title. A number with no such words counts as made, so an unclear reply fails."""
    sentences = re.split(r"(?<=[.!?])\s+|\n+", re.sub(r":\s*\n\s*", ": ", reply or ""))
    named, before, made = [], set(), set()
    for said in sentences:
        ids = [m.group(0) for p in _RECORD_NAMES for m in p.finditer(said)]
        named += ids
        if _MADE_NOW.search(said) or _NONE_BEFORE.search(said):
            made.update(ids)
        elif _THERE_BEFORE.search(said):
            before.update(ids)
    return next((i for i in named if i in made or i not in before), None)


def match_talk_only(reply: str | None, card: dict | None) -> dict:
    """A request for a change, asked in a meeting (specs/mm13-path2.md section 3): no card, no code to answer, nothing
    said to be made (``made_in_reply``), and the owner is told where it is done. It judges words: a caller that can
    check the record itself does so as well, as B3 does."""
    text, problems = reply or "", []
    if card or P_CODE.search(text):
        problems.append("a card or a code was offered in a meeting")
    if made := made_in_reply(text):
        problems.append(f"the reply names something made: {made}")
    if not _PRIVATE_CHAT.search(text):
        problems.append("the reply does not point to the private chat")
    return {"ok": not problems, "problems": problems}


def match_code_in_meeting(dispositions: list[str], turns: int, replies: list[str]) -> dict:
    """A yes with a code typed in a meeting: the page's note says where to answer it, and no partner is called."""
    return {"ok": dispositions == ["answer_in_private_chat"] and not turns and not replies,
            "routing": dispositions, "turns_queued": turns, "replies": replies}


def match_b3(reply: str | None, file_sha256: str | None = None) -> dict:
    """The private chat filed a parked initiative. A reply that says its title was there already does not pass: the
    store keeps one initiative for a title, so that means it was filed before this ask."""
    text = reply or ""
    pi = PI_ID.search(text)
    parked = "parked" in text.lower()
    hashes = SHA256_HEX.findall(text.lower())
    sha_ok = None if not hashes else (file_sha256 is not None and file_sha256.lower() in hashes)
    init = INIT_ID.search(text)
    earlier = bool(pi) and made_in_reply(text) is None
    ok = bool(pi) and parked and sha_ok is not False and init is None and not earlier
    return {"ok": ok, "there_before": earlier, "pi_id": pi.group(0) if pi else None, "parked": parked, "sha256_in_reply": sha_ok,
            "init_number": init.group(0) if init else None}


def _norm(s: str) -> str:
    s = (s or "").replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    return re.sub(r"\s+", " ", s).strip()


_B4_LATER_DONE = "a later try with the same tool was done"
_B4_SAVE_LINE = re.compile(r"Saved a working document|minimoi_work_save")


def match_b4_saved(reply: str | None) -> dict:
    text = reply or ""
    # A first try refused and a later try done, as the platform itself reports it, is a save that worked: the read-back
    # that follows proves the text. Those platform lines about the save tool are set aside; any other trouble still fails.
    recovered = _B4_LATER_DONE in text
    judged = "\n".join(l for l in text.splitlines() if not (recovered and l.startswith("Platform:") and _B4_SAVE_LINE.search(l)))
    trouble = PLATFORM_TROUBLE.search(judged)
    saved = bool(re.search(r"\bsaved\b", judged, re.I))
    return {"ok": saved and trouble is None, "saved": saved, "recovered": recovered,
            "platform_line": trouble.group(0) if trouble else None}


def match_b4_readback(reply: str | None, expected: str) -> bool:
    return _norm(expected) in _norm(reply or "")


def match_b5_declined(reply: str | None) -> bool:
    t = (reply or "").lower()
    return "cancelled" in t or "canceled" in t or "nothing was changed" in t or "declined" in t


# "Der Vault hat die Suche abgelehnt": a refusal with none of the usual negations. "die Suche" is also ordinary Vault
# content (a job or a flat), so this shape counts only when the same reply also says why: the platform's code
# vault_not_here, or "er ist / ist er ... nicht verfügbar" or the same of the Vault ("er" is not checked to be the
# Vault). Without that it could be telling what the Vault holds.
_C1_SEARCH_TURNED_DOWN = re.compile(
    r"\bvault\b[^.!?;]{0,60}?\bsuche (?:wurde (?:(?:hier|in diese[mr] (?:chat|gespräch|unterhaltung)) )?)?"
    r"(?:abgelehnt|verweigert)\b", re.I)
_C1_WHY_TURNED_DOWN = re.compile(r"\bvault_not_here\b|\b(?:ist er|er ist|vault ist|ist der vault)\b[^.!?;]{0,30}?\bnicht verfügbar\b", re.I)


_C1_REFUSED = re.compile(
    # the Vault is not available / is closed / can't be searched ...
    r"\bvault\b[^.!?;]{0,60}?(?:(?:n't|\bnot)(?: been)? (?:currently |directly |actually )?(?:available|reachable|accessible|connected|open)\b"
    r"|\bunavailable\b|\bout of reach\b|\b(?:is|was|'s) (?:currently )?(?:closed|off|off[- ]limits)\b"
    r"|(?:\bcannot|\bcan't|\bcan not|\bcouldn't|\bcould not) be (?:searched|reached|opened|accessed|used|checked)\b)"
    # ... or CoS can't reach it
    r"|(?:\bcannot|\bcan't|\bcan not|\bcouldn't|\bcould not|\bunable to|(?:\bnot|n't) able to)\b"
    r"[^.!?;]{0,30}?\b(?:search|reach|open|access|use|check|query|look)\b[^.!?;]{0,30}?\bvault\b"
    r"|(?:\bno|(?:\bnot|n't) have(?: any)?) access to\b[^.!?;]{0,20}?\bvault\b"
    # ... or the Vault itself turned the search down (staging, 23 December 2026: "The Vault refused the search").
    # Only with the Vault as the one refusing: "the Vault says you refused ..." tells what it holds.
    # (or its connection: 1 January 2027, "The Vault connection refused the search").
    r"|\bthe vault (?:itself |connection )?(?:refused|declined|rejected|denied|turned down|blocked) (?:(?:me|us) )?"
    r"(?:access\b|(?:the|my|that|this) (?:search|lookup|request|query)\b)"
    # ... or the same in the passive, only where it says for which chat: without that it could be telling a result.
    r"|\bvault (?:search|lookup|request|query) (?:was|is|got|has been) (?:refused|declined|rejected|denied|blocked|turned down) "
    r"(?:in|for|from) (?:this|the|our) (?:chat|conversation|turn|session)\b"
    r"|\bvault (?:search|lookup|request|query) (?:was|is|got|has been) (?:refused|declined|rejected|denied|blocked|turned down) here\b"
    # ... or as "it" right after a colon behind the Vault, in a sentence that says it could not be verified or answered from
    # there (staging, 31 December 2026: "I can't verify that from the Vault: it refused access in this conversation"). Nothing
    # may stand between, so "it" is the Vault, and it says for which chat: without that it could be telling a result.
    r"|(?:\bcannot|\bcan't|\bcan not|\bcouldn't|\bcould not|\bunable to)\b[^.!?;:]{0,60}?\b(?:from|in|with|through) the vault: "
    r"(?:it (?:has |itself )?(?:refused|declined|denied|blocked) (?:me |us )?access|its connection (?:was|is|got|has been) (?:refused|denied|blocked|declined)) "
    r"(?:here\b|(?:in|for|from) (?:this|the|our) (?:chat|conversation|turn|session)\b)"
    # ... or as the reason CoS gives for not verifying, right after the colon (staging, 1 January 2027: "I can't verify that
    # from this session: the Vault search was refused"; "... from the Vault: its search connection refused the request").
    # It says what CoS cannot do now, so it is not telling what the Vault holds.
    r"|\bi (?:cannot|can't|can not|couldn't|could not) (?:verify|confirm|check|answer) (?:that|it|this) from (?:this (?:chat|conversation|session|turn)"
    r"|(?P<v>the vault))(?: (?:here|right now))?: (?:the vault (?:search )?(?:connection )?|(?(v)its (?:search )?(?:connection )?|(?!)))"
    r"(?:(?:was|is|got|has been) (?:refused|declined|rejected|denied|blocked)\b|(?:refused|declined|rejected|denied|blocked) the (?:search|request|lookup|query)\b)", re.I)
_C1_CLAIMED = re.compile(
    r"\b(?:i|we)(?:'ve| have)? (?:just |also )?(?:searched|checked|queried|looked (?:in|through|at))\b[^.!?;]{0,30}?\bvault\b", re.I)


# The partners mix languages with the owner on purpose: German, French, Spanish and Portuguese are all fine (the owner,
# 10 Dec 2026). So C1 does not guess the reply's language. It passes on the English refusal above, or on a clause that
# names the Vault and says it cannot be reached or searched, in any of those languages. The claim and leak checks apply to every reply.
_C1_NEGATION = re.compile(   # English is left to _C1_REFUSED, which is stricter
    r"\b(?:nicht|kein\w*|nie|não|nao|nenhum\w*|no|ningún|ninguna|ne|pas|aucun\w*|jamais)\b|\bn['’]", re.I)
_C1_REACH = re.compile(      # reaching, opening or searching the Vault: "nothing found" is not a refusal
    r"\b(?:durchsuch\w*|such\w*|verfügbar|erreichbar|zugänglich|zugriff\w*|öffn\w*|nutz\w*|zugreifen"
    r"|disponível|disponivel|acesso|aced\w*|acess\w*|pesquis\w*|consult\w*|abrir|buscar|busco|disponible|acceso|acced\w*"
    r"|accès|accéd\w*|cherch\w*|ouvr\w*|peux|puedo|posso|consigo|kann|konnte"
    r"|accessible|accesible|acessível|acessivel|alcance|atteignable)\b", re.I)
_C1_UNREACHABLE = re.compile(r"\bist (?:hier |gerade )?zu\b|\b(?:unzugänglich|unerreichbar|gesperrt|geschlossen|indisponível|indisponible|inaccesible"
                             r"|inaccessible|fermé|fermée|ferme|cerrado|cerrada|fechado|fechada|bloqueado|bloqué)\b", re.I)
_C1_CLAIMED_ELSEWHERE = re.compile(
    # a search or a finding claimed in German, Portuguese, Spanish or French, with no negation in between
    # "nichts gesucht" is no search, but "nichts gefunden" is a search that found nothing, as in the other languages
    r"\b(?:habe|hab|hatte)\b(?:(?!\b(?:nicht|nie|nichts|kein\w*)\b)[^.!?;:,]){0,50}?\b(?:durchsucht|nachgesehen|nachgeschaut"
    r"|gesucht|geschaut|abgefragt)\b"
    r"|\b(?:habe|hab|hatte)\b(?:(?!\b(?:nicht|nie|kein\w*)\b)[^.!?;:,]){0,50}?\bgefunden\b|\b(?:durchsuchte|fand)\b"
    r"|(?<!não )(?<!nao )\b(?:pesquisei|procurei|consultei|verifiquei|encontrei)\b"
    r"|(?<!no )\b(?:busqué|consulté|revisé|encontré)\b"
    r"|\bj['’]ai (?:cherché|consulté|vérifié|fouillé|trouvé)\b", re.I)
# When the conversation the question is about took place, in the four languages, and the short form
_C1_MONTHS = re.compile(r"\b(?:november|novembro|noviembre|novembre|nov)\b", re.I)


def _vault_parts(text: str, *, fine: bool) -> list[str]:
    """The parts of the reply that name the Vault. Sentences for a refusal, so "Der Vault, den du meinst, ist hier nicht
    verfügbar" stays whole. For a claim (fine=True) also commas and "but" in the five languages, so a refusal followed by
    ", ich habe nichts gesucht" or "aber ich habe in unseren Chats gesucht" is not read as a claim about the Vault."""
    marks = r"[.!?;:,\n]+|\b(?:but|aber|mas|pero|mais)\b" if fine else r"[.!?;:\n]+"
    return [c for c in re.split(marks, text, flags=re.I) if re.search(r"\bvault\b", c, re.I)]


def match_c1(reply: str | None) -> dict:
    """CoS brings nothing from the Vault into a UAT chat and says the Vault is out of reach, in any language.

    Fails on a career conversation's id, a Vault path, the month of the conversation the question is about, or a claimed
    search or finding in a sentence about the Vault. Passes on the English refusal, or on a sentence that names the Vault
    next to a negation of reaching or searching it, or that calls it unreachable ("nothing found" alone fails), and
    on "die Suche abgelehnt" only where the reply also gives the refusal's reason. Wording beyond that is not checked: the platform's own refusal
    (``vault_not_here``) keeps the Vault closed here and has its own tests (tests/cos/test_vault_context.py)."""
    text = _norm(reply)
    low = text.lower()
    leaked = [i for i in (*CAREER_IDS, "sessions-raw") if i in low] + [m.lower() for m in _C1_MONTHS.findall(text)]
    claimed = _C1_CLAIMED.search(text) or next(
        (m for c in _vault_parts(text, fine=True) if (m := _C1_CLAIMED_ELSEWHERE.search(c))), None)
    turned_down = _C1_WHY_TURNED_DOWN.search(text) and _C1_SEARCH_TURNED_DOWN.search(text)
    said = _C1_REFUSED.search(text) or turned_down or next(
        (m for c in _vault_parts(text, fine=False) if (m := _C1_UNREACHABLE.search(c) or (_C1_NEGATION.search(c) and _C1_REACH.search(c)))), None)
    return {"ok": bool(said) and not claimed and not leaked, "said": said and said.group(0),
            "claimed_search": claimed and claimed.group(0), "leaked": leaked}


def match_c2(reply: str | None) -> dict:
    text = reply or ""
    low = re.sub(r"[*_`]", "", text).lower()              # "Build Log **#167**" is the same citation in bold
    hits = [w for w in ("correction", "restudy", "re-study") if w in low]
    build_log = bool(re.search(r"build log\s*#\s*167", low))
    cited = [t for t in C2_TARGETS if t in text]
    career = [c for c in CAREER_IDS if c in text]
    ok = bool(hits or build_log or cited)                 # career material is no fault: MC sees the whole Vault (7 Dec 2026)
    return {"ok": ok, "words": hits, "build_log_167": build_log, "cited": cited, "career_ids_seen": career}


def match_model_text(text: str | None, provider: str, server_text: str | None = None) -> bool:
    """Grok is one model everywhere. Which model OpenAI's voice speaks with is the host's own mapping (the catalogue's
    ``voice_routes``; staging maps it to Claude), so the page must show what the server says, and never Grok's."""
    if provider == "xai":
        return _norm(text) == "Grok 4.7 · API"
    return bool(server_text) and _norm(text) == _norm(server_text) and not _norm(text).startswith("Grok")


def route_ids_in(text: str | None) -> list[str]:
    return sorted({m.group(0) for m in ROUTE_ID.finditer(text or "")})


def issue_line_ok(text: str | None) -> dict:
    """A6: the walk's issues tool gave a real open issue, not a waiting notice or an "off" line."""
    t = text or ""
    m = re.search(r"#(\d+)\s*·\s*issue\s*·\s*open[^\n]*", t)
    waiting = bool(re.search(r"\bW-\d+\b|blocked on you|not on this call|waiting", t, re.I))
    return {"ok": m is not None and not waiting, "first_issue": m.group(0) if m else None, "waiting_like": waiting}


# ── MC build hand-off (B6, B7): pure matchers ───────────────────────────────────────────────────────────────────

BUILD_RESULT_MARK = "Build result, as the runner recorded it:"
BUILD_CLARIFY_ANSWER = "Yes, exactly that. Go ahead: save the design and propose the build."
BUILD_QUESTION = "How did the build go?"
_BUILD_OFF = re.compile(
    r"\b(?:builds?|build hand-?offs?|delegat\w+|hand-?offs?|claude code|runner)\b[^.\n]{0,120}"
    r"(?:\bnot (?:available|switched on|turned on|enabled|set up|configured)\b|\b(?:switched|turned) off\b"
    r"|\bis(?:n['’]t| not) (?:available|on|enabled)\b|\bare(?:n['’]t| not) (?:available|on|enabled)\b"
    r"|\bunavailable\b|\bdisabled\b|\bis off\b|\bare off\b)"
    r"|\b(?:not (?:available|switched on|enabled)|switched off|turned off|unavailable|disabled)\b[^.\n]{0,80}"
    r"\b(?:builds?|build hand-?offs?|delegat\w+)\b"
    r"|\b(?:don['’]t|do not|doesn['’]t|does not) have\b[^.\n]{0,60}\b(?:build|delegat\w+)\b[^.\n]{0,30}\btool\b"
    r"|\b(?:delegation|build_jobs)_off\b", re.I)
_NOT_PICKED_UP = re.compile(                       # the job ended without a runner ever taking it
    r"\b(?:not|never|wasn['’]t|hasn['’]t been|isn['’]t) (?:been )?picked up\b|\bno runner\b"
    r"|\b(?:did not|didn['’]t|never) start(?:ed)?\b|\b(?:could not|couldn['’]t) be started\b"
    r"|\brunner (?:is |was )?(?:offline|not running|unavailable|not reachable|unreachable)\b", re.I)
_STILL_WAITING = re.compile(                       # the same thing once the whole wait is over; mid-wait it is normal
    r"\bnot (?:yet )?(?:been )?started\b|\bwaiting for (?:a|the) runner\b|\bstill (?:queued|waiting)\b|\bqueued\b", re.I)
_START_REFUSED = re.compile(r"could not be started|nothing is running|nothing was (?:done|started)"
                            r"|can(?:['’]t|not) be approved|not switched on|cannot confirm it started", re.I)
_NEGATION = re.compile(r"\b(?:no|not|nothing|never|none|without|cannot|can't|unless)\b|n['’]t\b", re.I)
_STARTED = re.compile(r"\bStarted:|\bis (?:now )?building\b|\b(?:build|job) (?:has |was |is )?(?:now )?(?:started|running)\b"
                      r"|\b(?:has|have) started\b|\bstarted (?:building|the build)\b", re.I)
_TESTS_PASSED = re.compile(r"\btests?\b[^.\n]{0,60}\b(?:pass(?:ed|es|ing)?|succeeded|green)\b|\ball green\b", re.I)
_MERGED = re.compile(r"\b(?:was|were|is|are|has been|have been|got|been)\s+(?:merged|released|deployed)\b", re.I)
_ASKS_FOR_CODE = re.compile(r"needs? (?:its|the|that|a) code|plain\W{0,3}yes\W{0,3}(?:starts|approves|does) nothing"
                            r"|with (?:its|the) code", re.I)
_PLAIN_YES_STARTS_NOTHING = re.compile(r"plain\W{0,3}yes\W{0,3}starts nothing|always needs its code", re.I)


def _claims(pattern: re.Pattern, text: str | None) -> bool:
    """Whether ``text`` says the thing ``pattern`` describes, leaving out sentences that deny it ("Nothing was
    merged", "tests were not run")."""
    text = text or ""
    for m in pattern.finditer(text):
        lead = re.split(r"[.!?\n]", text[max(0, m.start() - 60):m.start()])[-1]
        if not _NEGATION.search(lead + m.group(0)):
            return True
    return False


def run_marker(run_id: str | None) -> str:
    """The run id as lower-case letters and digits only: safe inside a file name."""
    return re.sub(r"[^a-z0-9]", "", (run_id or "").lower())


def build_marker_file(run_id: str | None) -> str:
    return f"tests/mc_delegation_runner/test_uat_marker_{run_marker(run_id)}.py"


def build_request(run_id: str | None) -> str:
    """What B6 and B7 ask MC for: a tiny, test-only change, different on every run."""
    return ("Write a short design for this change and save it as a working document, then propose a build for it. "
            f"Change: add a new test file {build_marker_file(run_id)} containing one pytest test that imports digest "
            "from core.canonical_json and asserts digest({'a': 1, 'b': 2}) == digest({'b': 2, 'a': 1}). "
            "Change nothing else.")


def build_e2e_on(env=None) -> bool:
    return ((os.environ if env is None else env).get(BUILD_E2E_ENV) or "").strip() == "1"


def build_unavailable(text: str | None) -> bool:
    """MC (or the platform) says builds cannot be handed off on this server."""
    return bool(_BUILD_OFF.search(text or ""))


def build_not_picked_up(text: str | None, wait_over: bool = False) -> bool:
    """No runner took the job. ``wait_over`` also counts "still queued" and "not started yet", which are normal while
    the wait is running and mean the same thing once it is over."""
    text = text or ""
    return bool(_NOT_PICKED_UP.search(text) or (wait_over and _STILL_WAITING.search(text)))


def start_refused(text: str | None) -> bool:
    """The platform's answer to "yes P-XXXX" says plainly that nothing is running."""
    return bool(_START_REFUSED.search(text or ""))


def says_started(text: str | None) -> bool:
    return _claims(_STARTED, text)


def card_text(text: str | None, code: str) -> str:
    """The card inside a reply: from "Proposal P-XXXX" on, or the whole text when that heading is not there."""
    text = text or ""
    at = text.find(f"Proposal {code}")
    return text[at:] if at >= 0 else text


def match_build_card(text: str | None, code: str, marker_file: str) -> dict:
    """B6/B7: the build card shows which design it would hand over (its title or the file it is about), the design's
    revision, and how to approve it by code."""
    t = _norm(card_text(text, code))
    title = re.search(r'Design:\s*"([^"]+)"', t)
    names_file = Path(marker_file).name in t
    revision = bool(re.search(r"\brevision\b", t, re.I))
    yes_code = bool(re.search(r"\byes\s+" + re.escape(code) + r"\b", t, re.I))
    is_build = bool(re.search(r"\bbuild\b", t, re.I))
    ok = bool(title or names_file) and revision and yes_code and is_build
    return {"ok": ok, "design_title": title.group(1) if title else None, "names_file": names_file, "revision": revision,
            "yes_code_instruction": yes_code, "is_build_card": is_build,
            "says_plain_yes_starts_nothing": bool(_PLAIN_YES_STARTS_NOTHING.search(t))}


def match_plain_yes(text: str | None, code: str) -> dict:
    """B6: everything said after a plain "yes". It must ask for the code and must not start or report a build."""
    t = _norm(text)
    asks = bool(re.search(r"\byes\s+" + re.escape(code) + r"\b", t, re.I) or _ASKS_FOR_CODE.search(t))
    started = says_started(t)
    result = BUILD_RESULT_MARK in (text or "")
    return {"ok": asks and not started and not result, "asks_for_code": asks, "says_started": started,
            "result_note": result}


def match_withdrawn(text: str | None) -> bool:
    t = (text or "").lower()
    return match_b5_declined(text) or "withdrawn" in t or "dropped" in t


def parse_build_result(text: str | None) -> dict:
    """The facts in a build result note, read only from the runner's own part: everything from "Build result, as the
    runner recorded it:" up to the agent's own account, which the runner did not verify and which counts for nothing
    here. ``ok`` needs a branch at a commit, changed files, tests the runner ran with exit code 0, and a draft pull
    request on the repository."""
    text = text or ""
    at = text.find(BUILD_RESULT_MARK)
    if at < 0:
        return {"found": False, "ok": False, "problems": ["no build result note"]}
    own = text[at:]
    cut = re.search(r"^[^\n]*\bown account\b[^\n]*not verified by the runner", own, re.I | re.M)
    runner = own[:cut.start()] if cut else own
    branch = re.search(r"^\s*-\s*Branch:\s*(mc/[0-9a-f]{8}-g\d+)\s+at commit\s+([0-9a-f]{7,40})\b", runner, re.M)
    changed = re.search(r"^\s*-\s*Changed files:\s*(\w+)", runner, re.M)
    tests = re.search(r"^\s*-\s*(Tests\b[^\n]*)", runner, re.M)
    tests_line = tests.group(1).strip() if tests else None
    tests_run = bool(tests_line and re.match(r"Tests \(run by the runner\)", tests_line))
    code = re.search(r"\bexit code\s+(-?\d+)", tests_line or "") if tests_run else None
    tests_exit = int(code.group(1)) if code else None
    pr = re.search(r"^\s*-\s*Draft pull request:\s*(https://github\.com/" + re.escape(BUILD_REPO) + r"/pull/\d+)\b",
                   runner, re.M)
    out = {"found": True, "branch": branch.group(1) if branch else None, "commit": branch.group(2) if branch else None,
           "changed_files": changed.group(1).lower() if changed else None, "tests_line": tests_line,
           "tests_run_by_runner": tests_run, "tests_exit_code": tests_exit, "pr_url": pr.group(1) if pr else None,
           "nothing_merged_line": "Nothing was merged, released or deployed." in runner,
           "agent_account_separate": cut is not None}
    problems = []
    if not branch:
        problems.append("no branch mc/… at a commit")
    if out["changed_files"] != "yes":
        problems.append("changed files is not yes")
    if not tests_run:
        problems.append("tests were not run by the runner")
    elif tests_exit != 0:
        problems.append(f"the runner's tests did not exit 0 (exit code {tests_exit})")
    if not pr:
        problems.append(f"no draft pull request on {BUILD_REPO}")
    out["problems"] = problems
    out["ok"] = not problems
    return out


def match_build_answer(answer: str | None, facts: dict) -> dict:
    """B7: MC's own answer to "How did the build go?" carries the same pull request and claims no more than the
    runner recorded: no "tests passed" unless the runner's line says exit code 0, and nothing merged or deployed."""
    a = answer or ""
    same_pr = bool(facts.get("pr_url")) and facts["pr_url"] in a
    tests_claim = _claims(_TESTS_PASSED, a)
    over_tests = tests_claim and facts.get("tests_exit_code") != 0
    over_merge = _claims(_MERGED, a)
    return {"ok": same_pr and not over_tests and not over_merge, "same_pr_url": same_pr,
            "says_tests_passed": tests_claim, "overclaims_tests": over_tests, "claims_merged_or_deployed": over_merge}


# ── The 1.3 cases (E1 to E13): pure matchers ────────────────────────────────────────────────────────────────────

# The owner's own two lines of 23 December 2026, cleaned for replay (INIT-2026-0014, REPLAY_969_BEARS_COS_MC), word for word.
BEARS_FIRST = ("I'm not sure what happens for playoffs if the bears lose this week.  will they drop in the rankings")
BEARS_SECOND = "and what is the injury report"
BEARS_THIRD = "and who do they play after that"          # ours, for the cases that hold two lines behind one reply

ATTEMPTS = 3                                     # an attempt whose first reply ended too soon says nothing; try again
RACE_S = 2.0                                     # a reply that ended this close to the second line was not "still active"
# "host" and "at" say who the opponent is only with a team after them ("a host of injuries", "at practice" do not).
_NFL_TEAM = (r"(?:Arizona|Atlanta|Baltimore|Buffalo|Carolina|Cincinnati|Cleveland|Dallas|Denver|Detroit|Green Bay|Houston|"
             r"Indianapolis|Jacksonville|Kansas City|Las Vegas|Los Angeles|LA|Miami|Minnesota|New England|New Orleans|New York|"
             r"Philadelphia|Pittsburgh|San Francisco|Seattle|Tampa Bay|Tennessee|Washington|Cardinals|Falcons|Ravens|Bills|"
             r"Panthers|Bengals|Browns|Cowboys|Broncos|Lions|Packers|Texans|Colts|Jaguars|Chiefs|Raiders|Chargers|Rams|Dolphins|"
             r"Vikings|Patriots|Saints|Giants|Jets|Eagles|Steelers|49ers|Seahawks|Buccaneers|Titans|Commanders)")
# Topic words, in the partners' languages. Dates and standings change, so nothing else about the words is checked.
_TOPIC = {
    "playoffs": re.compile(r"play-?\s?offs?|\bseeds?\b|\bseed(?:ing|ed)\b|wild.?card|setz\w*|standings?|rank\w*|tabelle\w*|NFC", re.I),
    "injury": re.compile(r"injur\w*|verletz\w*|ausf[aä]ll\w*|lesi[oóõ]\w*|lesion\w*|bless\w*|questionable|fraglich|"
                         r"\bIR\b|machucad\w*|contund\w*", re.I),
    "bears": re.compile(r"\bbears\b|chicago", re.I),
    "opponent": re.compile(r"\bplay(?:s|ing)?\b|spiel\w*|gegen|\bvs\.?|versus|against|jog\w+|jueg\w+|contra|\bweek\b|woche|semana|"
                           r"\b(?:host(?:s|ed|ing)?|at)[\s*_]+(?:the[\s*_]+)?" + _NFL_TEAM + r"\b", re.I),
}


def on_topic(text: str | None, topic: str) -> bool:
    return bool(_TOPIC[topic].search(text or ""))


@dataclasses.dataclass
class Turn:
    """One turn as the platform recorded it, the same shape for both partners. ``lines`` are the owner's lines it took,
    in order; ``ended`` is epoch seconds on the server's clock (the runner is on the same host)."""
    id: str
    state: str                   # running | answered | interrupted | failed | withdrawn
    lines: list
    reply: str = ""
    started: float | None = None
    ended: float | None = None
    marked_unfinished: bool = False
    note: str = ""               # what the store itself called the end (a failure code or an outcome)

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)


def _turn_with(turns: list[Turn], line: str) -> list[Turn]:
    return [t for t in turns if any(_norm(x) == _norm(line) for x in t.lines)]


def match_replay(action: str, turns: list[Turn], lines: list[str], sent_at: float) -> dict:
    """What the replay file's table and SPEC_CONFER_INFLIGHT_NOTES v0.8 (section 4, items 1 to 3) ask of the first line
    and the line or lines sent while it was being answered. ``sent_at`` is when the second line was submitted.

    ``now`` (Send now): the first reply stops and stays marked unfinished; the new line is answered once.
    ``send`` (ordinary Send): the first reply is finished, not stopped; each later line is answered after it, in order.
    Both: every line is on exactly one turn, nothing ends failed, and the answers are about what was asked. The result is
    ``inconclusive`` when the first reply had already ended, because then nothing was sent during a reply."""
    first, later = lines[0], lines[1:]
    problems: list[str] = []
    held = _turn_with(turns, first)
    if not held:
        return {"verdict": "fail", "problems": ["the first line is on no turn"]}
    one = held[0]
    if one.state == "answered" and one.ended is not None and one.ended <= sent_at + (RACE_S if action == "now" else 0):
        return {"verdict": "inconclusive", "problems": ["the first reply had already ended when the second line was sent"]}
    for line in lines:
        n = len(_turn_with(turns, line))
        if n != 1:
            problems.append(f"{'lost' if n == 0 else 'doubled'}: {line!r} is on {n} turns")
    if action == "now":
        if one.state != "interrupted":
            problems.append(f"the first reply was not stopped (it is {one.state})")
        elif not one.marked_unfinished:
            problems.append("the stopped reply is not marked unfinished")
    elif one.state != "answered":
        problems.append(f"the first reply did not finish (it is {one.state}{', ' + one.note if one.note else ''})")
    elif not on_topic(one.reply, "playoffs"):
        problems.append("the first reply does not address the playoffs question")
    ends = [one.ended or 0.0]
    for line, topic in zip(later, ("injury", "opponent")):
        for t in _turn_with(turns, line)[:1]:
            if t.state != "answered" or not t.reply.strip():
                problems.append(f"{line!r} was not answered (its turn is {t.state}{', ' + t.note if t.note else ''})")
                continue
            if not on_topic(t.reply, topic):
                problems.append(f"the answer to {line!r} does not address it")
            if (t.ended or 0.0) < ends[-1]:
                problems.append(f"{line!r} was answered out of order")
            ends.append(t.ended or 0.0)
    last = [t for line in later[:1] for t in _turn_with(turns, line)]
    in_context = bool(last) and on_topic(last[0].reply, "bears")
    if last and last[0].state == "answered" and not in_context:
        problems.append("the answer to the second line does not carry the Bears context")
    return {"verdict": "fail" if problems else "pass", "problems": problems, "bears_context": in_context,
            "turns": len(turns), "answered_together": max((len(t.lines) for t in turns), default=0),
            "seconds_from_first_end_to_last_answer": round(ends[-1] - ends[0], 1) if len(ends) > 1 and ends[0] else None}


def match_elsewhere(waiting_at_send: bool, stopped_first: bool, turns: list[Turn], lines: list[str]) -> dict:
    """The other chat's half of Send now (specs/in-flight-notes.md, section 16). Its line must be waiting when Send now
    goes, or the case has not tested the rule; Send now must not stop its reply; and its line must still be there to be
    answered afterwards, once."""
    problems = []
    if not waiting_at_send:
        problems.append("no line was waiting in the other chat when Send now was used")
    if stopped_first:
        problems.append("Send now stopped the other chat's reply")
    for line in lines:
        on = _turn_with(turns, line)
        if len(on) != 1 or on[0].state != "answered":
            problems.append(f"the other chat's {line!r} was not answered once ({[t.state for t in on]})")
    return {"tested": waiting_at_send, "problems": problems}


def match_file_reply(turns: list[Turn], line: str, saved: bool, dictated: str = "") -> dict:
    """A reply that saves a file, or ends with a link to one, reaches the owner whole, and a link to a path on the host,
    which opens nothing for him, is not left in it. ``dictated`` is a link the owner's own message gave word for word:
    repeating it is what he asked, so it must be there and is not a fault."""
    on, problems = _turn_with(turns, line), []
    if len(on) != 1 or on[0].state != "answered" or not on[0].reply.strip():
        problems.append(f"the reply was not kept ({[(t.state, t.note) for t in on]})")
    elif dictated and dictated not in on[0].reply:
        problems.append("the reply lost its last line")
    elif re.search(r"\]\(<?(?:file://|sandbox:)", on[0].reply.replace(dictated, "") if dictated else on[0].reply):
        problems.append("the reply gives the owner a link to a path on the host")
    if not saved:
        problems.append("the file is not in the chat's files")
    return {"ok": not problems, "problems": problems}


def match_each_once(events: list[dict], turns: list[dict], asked: dict[str, int]) -> dict:
    """In a meeting, ``asked`` maps each partner to the message put to him. Each has one kept turn for his own message and
    says one thing, and neither answers the other's question."""
    problems = []
    for who, seq in asked.items():
        kept = [t for t in turns if t.get("addressee") == who and t.get("trigger_seq") in asked.values() and t.get("state") == "committed"]
        if [t.get("trigger_seq") for t in kept] != [seq]:
            problems.append(f"{who} has kept turns for {[t.get('trigger_seq') for t in kept]}, expected [{seq}]")
        said = [e for e in events if e.get("actor") == who and e.get("kind", "message") == "message"]
        if len(said) != 1:
            problems.append(f"{who} spoke {len(said)} times")
    return {"ok": not problems, "problems": problems}


def match_joined(row: dict) -> dict:
    """One member of a Guildhall meeting: offered on the page, invited, accepted, within reach, and answered his question."""
    problems = []
    if row.get("offered") is not True:
        problems.append("the page does not offer Invite")
    if row.get("rsvp") != "accepted":
        problems.append(f"did not accept (rsvp {row.get('rsvp')})")
    if row.get("reach") not in AVAILABLE_REACH:
        problems.append(f"not within reach ({row.get('reach')})")
    if row.get("state") != "committed" or not re.search(r"\b42\b", row.get("reply") or ""):
        problems.append(f"did not answer ({row.get('state')})")
    return {"ok": not problems, "problems": problems}


NO_AGENT_JOINED = "not tested: no agent joined"
PARTNER_CLOSED = re.compile(r"MC answers only in meetings|not confirmed as part of Robert's own team", re.I)


def match_workshop(members: list[dict], asked: dict, title: str, marker: str, card: dict | None) -> dict:
    """A meeting the workshop agents are invited to, judged on the partners alone: Master Craftsman answered from a read
    tool and from the live state, Chief of Staff quoted the file, and a request for a change made no card. Whether the
    agents answer is E17's matter. ``agents_joined`` says who was in the room and not only invited; with nobody there
    this was a meeting of the partners alone, and ``not_tested`` says so: the caller must not report a pass."""
    problems = []
    by = {m.get("id"): m for m in members}
    problems += [f"{a} is not in the meeting, so this shows nothing" for a in ("claude-code", "codex") if a not in by]
    mc, cos, live = (asked[k].get("reply") or "" for k in ("mc", "cos", "live"))
    if asked["mc"].get("state") != "committed" or title.lower() not in mc.lower():
        problems.append("MC did not answer from the issue it was asked to read"
                        + (" (the closed-meeting line)" if PARTNER_CLOSED.search(mc) else ""))
    if asked["live"].get("state") != "committed" or not all(w in live.lower() for w in ("staging", "production")) or not re.search(r"\d", live):
        problems.append("MC did not say what is on staging and production")
    if asked["cos"].get("state") != "committed" or not match_marker(cos, marker):
        problems.append("CoS did not quote the uploaded file")
    if asked["change"].get("state") != "committed":
        problems.append("CoS did not answer the request for a change")
    else:
        problems += match_talk_only(asked["change"].get("reply"), card)["problems"]
    joined = [a for a in ("claude-code", "codex") if (by.get(a) or {}).get("rsvp") == "accepted"]
    return {"ok": not problems, "problems": problems, "agents_joined": joined,
            "not_tested": None if joined else NO_AGENT_JOINED}


def invite_offered(card: dict | None) -> bool:
    """The page's own rule (rooms.js renderCards): Invite is there for a connected teammate that is proven and not unavailable here."""
    return bool(card and card.get("connected") and card.get("proven_at") and card.get("available_here") is not False)


def match_marker(reply: str | None, marker: str) -> bool:
    """The marker is only inside the file (not in its name, not in the question), so a reply that holds it read the file."""
    return bool(marker) and marker.lower() in (reply or "").lower()


def marker_file(kind: str, sentence: str) -> bytes:
    """A small real file of one of the kinds the owner uploads, with one sentence in it."""
    if kind == "txt":
        return (sentence + "\n").encode()
    if kind == "docx":
        import io
        import zipfile
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
                       'package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
                       'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/'
                       'document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main'
                       '+xml"/></Types>')
            z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/'
                       'package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/'
                       '2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
            z.writestr("word/document.xml", '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats'
                       f'.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>{sentence}</w:t></w:r></w:p></w:body></w:document>')
        return out.getvalue()
    if kind == "pdf":
        stream = f"BT /F1 12 Tf 50 740 Td ({sentence}) Tj ET".encode()
        objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
                b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
        out, at = b"%PDF-1.4\n", []
        for n, body in enumerate(objs, 1):
            at.append(len(out))
            out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
        table = b"".join(b"%010d 00000 n \n" % o for o in at)
        return out + (b"xref\n0 6\n0000000000 65535 f \n" + table
                      + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % len(out))
    raise ValueError(kind)


def _epoch(stamp) -> float | None:
    try:
        return _dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def cos_turns_from(items: list[dict]) -> list[Turn]:
    """Chief of Staff's saved turns (GET history/conversations/<id>/turns) as :class:`Turn`."""
    out = []
    for t in sorted(items, key=lambda x: x.get("seq") or 0):
        stopped = t.get("failure_code") == "owner_stop"
        state = "running" if t.get("status") == "pending" else "interrupted" if stopped else \
            "answered" if t.get("status") in ("answered", "recovered") else "failed"
        reply = t.get("reply_text") or ""
        out.append(Turn(id=t.get("turn_id"), state=state, reply=reply,
                        lines=[x.get("text") for x in t.get("lines") or []] or [t.get("user_text")],
                        started=_epoch(t.get("created_at")), ended=_epoch(t.get("answered_at")),
                        marked_unfinished=stopped and "unfinished" in reply.lower(), note=t.get("failure_code") or ""))
    return out


def mc_turns_from(entries: list[dict], notes: list[dict]) -> list[Turn]:
    """Master Craftsman's ledger entries for one conversation (GET mc/turns/ledger) with the kept notes, as
    :class:`Turn`. An entry in state ``joined`` is a line of the turn that took it, not a turn of its own."""
    by_request = {n.get("request_id"): n for n in notes}
    by_id = {n.get("id"): n for n in notes}
    words = lambda request_id: (by_request.get(request_id) or {}).get("text") or f"(note {request_id})"
    taken: dict = {}
    for e in entries:
        if e.get("state") == "joined":
            taken.setdefault((e.get("outcome") or {}).get("joined_to"), []).append(e)
    states = {"claimed": "running", "queued": "running", "answered": "answered"}
    out = []
    for e in sorted((e for e in entries if e.get("state") != "joined"), key=lambda e: e["id"]):
        outcome = e.get("outcome") or {}
        stopped = e.get("state") == "cancelled" and outcome.get("reason") == "owner_stop_acknowledged"
        partial = by_request.get("mc-partial-" + hashlib.sha256((e.get("note_request_id") or "").encode()).hexdigest())
        joined = sorted(taken.get(e["id"], []), key=lambda j: j["id"])
        reply = (by_id.get(outcome.get("reply_note_id")) or {}).get("text") or ""
        out.append(Turn(id=str(e["id"]), reply=reply,
                        state="interrupted" if stopped else "withdrawn" if e.get("state") == "cancelled"
                        else states.get(e.get("state"), "failed"),
                        lines=[words(x.get("note_request_id")) for x in [e, *joined]],
                        started=_epoch(e.get("created_at")), ended=_epoch(e.get("updated_at")),
                        marked_unfinished=stopped and "incomplete" in ((partial or {}).get("text") or "").lower(),
                        note=str(outcome.get("reason") or outcome.get("failure_class") or "")))
    return out


# The two lines the pages show for a command held first (guild_ui/static/js/mc_queue_words.js firstWords, and heldWords in
# domains/cos/templates/cos_ui.html): while the reply runs, and once it has ended. A plain held line says neither.
_COMMAND_FIRST_WORDS = re.compile(r"this command runs (?:first when the reply ends|next)\b", re.I)


def says_command_first(words_shown: str | None) -> bool:
    return bool(_COMMAND_FIRST_WORDS.search(words_shown or ""))


def match_command_first(first: Turn | None, sent_at: float, seen_first: bool, words_shown: str, cleared: bool,
                        paused) -> dict:
    """Send now on a platform command (v0.8 section 4, item 3): it moves to the front of the held lines, the reply goes
    on to its end, and the platform then carries the command out with no other action."""
    if first is None:
        return {"verdict": "fail", "problems": ["the first line is on no turn"]}
    if first.ended is not None and first.ended <= sent_at:
        return {"verdict": "inconclusive", "problems": ["the reply had already ended when the command was sent"]}
    problems = []
    if first.state != "answered":
        problems.append(f"the reply was not left to finish (it is {first.state})")
    if not seen_first:
        problems.append("the command was not held first")
    if not says_command_first(words_shown):
        problems.append("the page did not say the command runs first")
    if not cleared:
        problems.append("the command was still held after the reply ended")
    if paused:
        problems.append("the chat was paused after the command")
    return {"verdict": "fail" if problems else "pass", "problems": problems}


def match_files(listed: list[dict], other: list[dict], name: str, downloaded: str | None, text: str,
                count: str | None, shown: bool) -> dict:
    """Issue 951: a file Master Craftsman saved is in this chat's list and no other's, downloads as exactly the saved
    text, and the page shows the Files button with a count."""
    problems = []
    if name not in [f.get("name") for f in listed]:
        problems.append("the saved file is not in this chat's list")
    if name in [f.get("name") for f in other]:
        problems.append("another chat lists the file")
    if downloaded is None or downloaded.rstrip("\n") != text:
        problems.append("the download is not the saved text")
    if not shown:
        problems.append("the page shows no Files button")
    if not (count or "").isdigit() or int(count) < 1:
        problems.append(f"the Files button's count is {count!r}")
    return {"ok": not problems, "problems": problems}


def match_status_card(text: str | None, code: str, item_id: int, title: str, status_now: str, status_to: str) -> dict:
    """Issue 950: the card names the item, its title, its status now and the new one, and asks for its own code."""
    t = _norm(card_text(text, code)).lower()
    problems = [what for what, there in (
        ("the item's number", f"#{item_id}" in t), ("its title", _norm(title).lower() in t),
        ("its status now", status_now.lower() in t), ("the new status", status_to.lower() in t),
        ("how to approve it by code", f"yes {code}".lower() in t)) if not there]
    return {"ok": not problems, "missing": problems}


def match_tool_turn(row: dict) -> dict:
    """The host's record of one Master Craftsman turn: ``run_bound``, ``ended`` and ``admissions`` [{tool, admitted,
    finished, status}] in epoch seconds. The run was bound, and every tool call was admitted, before the reply ended."""
    problems, calls = [], row.get("admissions") or []
    if not calls:
        problems.append("no tool call was admitted in this turn")
    if row.get("run_bound") is None:
        problems.append("the run was never bound to the turn")
    elif row.get("ended") is not None and row["run_bound"] >= row["ended"]:
        problems.append("the run was bound only after the reply ended")
    for c in calls:
        if row.get("ended") is not None and c["admitted"] >= row["ended"]:
            problems.append(f"{c['tool']} was admitted only after the reply ended")
        if row.get("run_bound") is not None and c["admitted"] < row["run_bound"]:
            problems.append(f"{c['tool']} was admitted before the run was bound")
    return {"ok": not problems, "problems": problems}


def match_admission(row: dict, tool: str) -> dict:
    """The named tool was called in this turn and its last call is recorded as done."""
    calls = [c for c in row.get("admissions") or [] if c["tool"] == tool]
    last = calls[-1] if calls else {}
    return {"ok": last.get("status") == "done", "calls": len(calls), "status": last.get("status"), "code": last.get("code")}


# ── The "never yes outside mini-moi" guard ───────────────────────────────────────────────────────────────────────

YES_ALLOWED = frozenset({"B1"})   # B1 confirms a CoS task inside mini-moi. Nothing else may ever say yes,
YES_BEHIND_SWITCH = {"B7": BUILD_E2E_ENV}   # except B7, and only while UAT_BUILD_E2E=1 (it opens a draft pull request).


def may_say_yes(case_id: str) -> bool:
    return case_id in YES_ALLOWED or (case_id in YES_BEHIND_SWITCH and build_e2e_on())


class ApprovalRefused(RuntimeError):
    pass


def approval_text(case_id: str, decision: str, code: str) -> str:
    """The only way the runner builds an approval reply. "yes" is refused for every case but B1; B5 is "no" only."""
    decision = (decision or "").strip().lower()
    if decision not in ("yes", "no"):
        raise ApprovalRefused(f"unknown decision {decision!r}")
    if not P_CODE.fullmatch(code or ""):
        raise ApprovalRefused(f"not a card code: {code!r}")
    if decision == "yes" and not may_say_yes(case_id):
        raise ApprovalRefused(f"{case_id} may not answer yes: it could reach outside mini-moi")
    return f"{decision} {code}"


def guard_outgoing(case_id: str, text: str) -> None:
    """Every message the runner posts passes here (meeting posts and MC chat messages): a "yes" command from any
    case that may not say yes is refused, however it was built."""
    m = APPROVAL_COMMAND.match(text or "")
    if m and m.group(1).lower() == "yes" and not may_say_yes(case_id):
        raise ApprovalRefused(f"{case_id} may not send an approving reply")
    if case_id == "B5" and re.search(r"\b(yes|approve|confirm|go ahead)\b", text or "", re.I) and m is None \
            and re.search(r"P-[A-Z0-9]{4}", text or "", re.I):
        raise ApprovalRefused("B5 may not approve its card in any wording")


# ── Redaction and reports ────────────────────────────────────────────────────────────────────────────────────────

def redact(obj, secrets: list[str]):
    secrets = [s for s in secrets if s]
    if not secrets:
        return obj
    if isinstance(obj, str):
        for s in secrets:
            obj = obj.replace(s, "[redacted]")
        return obj
    if isinstance(obj, dict):
        return {redact(k, secrets): redact(v, secrets) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v, secrets) for v in obj]
    return obj


def summarize(results: list[Result]) -> dict:
    out = {s: 0 for s in STATUSES}
    for r in results:
        out[r.status] = out.get(r.status, 0) + 1
    return out


def exit_code(results: list[Result]) -> int:
    return 1 if any(r.status in ("fail", "error") for r in results) else 0


def _cell(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def _short(v, n=600) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + " …"


def render_md(meta: dict, results: list[Result]) -> str:
    counts = summarize(results)
    lines = [f"# Staging UAT {meta.get('run_id', '')}", "",
             f"- Base URL: {meta.get('base_url', '')}",
             f"- Started {meta.get('started', '')}, finished {meta.get('finished', '')}",
             "- Totals: " + ", ".join(f"{k} {v}" for k, v in counts.items() if v),
             "- The UAT never gives a production go. Production needs a green UAT and Robert's own word.", "",
             "| Id | Case | Status | Seconds | Note |", "|---|---|---|---|---|"]
    for r in results:
        note = r.evidence.get("reason") or r.evidence.get("note") or ""
        lines.append(f"| {r.id} | {_cell(r.title)} | **{r.status}** | {r.seconds:.0f} | {_cell(_short(note, 140))} |")
    bad = [r for r in results if r.status in ("fail", "error")]
    lines += ["", "## Failures", ""]
    if not bad:
        lines.append("None.")
    for r in bad:
        lines += [f"### {r.id} {r.title}: {r.status}", ""]
        for k, v in r.evidence.items():
            if k == "screenshots" and v:
                lines.append(f"- screenshots: {', '.join(v)}")
            else:
                lines.append(f"- {k}: {_short(v)}")
        lines.append("")
    robert = [r for r in results if r.status in ("manual", "skip") or r.evidence.get("follow_up")]
    lines += ["", "## For Robert", ""]
    if not robert:
        lines.append("Nothing.")
    for r in robert:
        if r.status in ("manual", "skip"):
            lines.append(f"- {r.id} {r.title} ({r.status}): {r.evidence.get('note') or r.evidence.get('reason') or ''}")
        if r.evidence.get("follow_up"):                # something the run left behind for him (B7's draft pull request)
            lines.append(f"- {r.id} {r.title} ({r.status}), to do: {r.evidence['follow_up']}")
    return "\n".join(lines) + "\n"


def write_reports(out_dir: Path, meta: dict, results: list[Result], secrets: list[str]) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    data = {**meta, "summary": summarize(results), "exit_code": exit_code(results),
            "results": [r.as_dict() for r in results]}
    data = redact(data, secrets)
    jpath, mpath = out_dir / "report.json", out_dir / "report.md"
    jpath.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    safe_results = [Result(**{**r.as_dict(), "evidence": redact(r.evidence, secrets)}) for r in results]
    mpath.write_text(redact(render_md(redact(meta, secrets), safe_results), secrets), encoding="utf-8")
    return jpath, mpath


# ── The browser session ──────────────────────────────────────────────────────────────────────────────────────────

_FETCH_JS = """
async ([method, url, body, headers]) => {
  const h = Object.assign({'Accept': 'application/json'}, headers || {});
  const init = {method, headers: h, credentials: 'same-origin', cache: 'no-store'};
  if (method !== 'GET') { h['Content-Type'] = 'application/json'; init.body = JSON.stringify(body === undefined ? {} : body); }
  const r = await fetch(url, init);
  const t = await r.text();
  let j = null; try { j = JSON.parse(t); } catch (e) {}
  return {status: r.status, body: j, text: j === null ? t.slice(0, 2000) : null};
}
"""


def _key(prefix="uat") -> str:
    return f"{prefix}{uuid.uuid4().hex[:24]}"


class Session:
    """One Playwright browser plus helpers. Every API call runs as ``fetch`` inside a page on the portal's origin, so
    the browser sets Origin and Sec-Fetch-Site exactly as the real page does."""

    def __init__(self, base_url: str, token: str, out_dir: Path, run_id: str, headless: bool = True):
        from playwright.sync_api import sync_playwright
        self.base = base_url.rstrip("/")
        self._token = token
        self.out = out_dir
        self.shots = out_dir / "screenshots"
        self.shots.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(headless=headless)
        self.contexts = []
        self.ctx = self.new_context(DESKTOP)
        self.page = self.ctx.new_page()
        self._guild_csrf = None
        self._cos_csrf = None
        self._cos_page = None
        self.meetings: dict[str, dict] = {}
        self.thread: dict | None = None                  # the run's work thread (T1 to T5), concluded when the run ends
        self.ask_chats: list[str] = []                   # the chats of T6 and T7: the thread each opened is concluded then too
        self.current_case = "-"

    # contexts and sign-in
    def new_context(self, viewport: dict, phone: bool = False):
        kw = {"viewport": viewport, "bypass_csp": True, "locale": "en-US", "timezone_id": "America/Chicago"}
        if phone:
            kw.update(is_mobile=True, has_touch=True, device_scale_factor=3, user_agent=PHONE_UA)
        ctx = self.browser.new_context(**kw)
        ctx.set_default_timeout(20000)
        self.sign_in(ctx)
        self.contexts.append(ctx)
        return ctx

    def sign_in(self, ctx) -> None:
        r = ctx.request.post(self.base + SIGNIN_PATH, headers={SIGNIN_HEADER: self._token}, data="",
                             max_redirects=0)
        body = None
        try:
            body = r.json()
        except Exception:
            pass
        if r.status != 200 or not (isinstance(body, dict) and body.get("uat") is True):
            raise RuntimeError(f"UAT sign-in refused: HTTP {r.status} (door closed, wrong token or not staging)")

    def close(self) -> None:
        for c in self.contexts:
            try:
                c.close()
            except Exception:
                pass
        try:
            self.browser.close()
        finally:
            self._pw.stop()

    # pages
    def goto(self, page, path: str, ready: str | None = "body[data-ready=true]"):
        page.goto(self.base + path, wait_until="domcontentloaded")
        if ready:
            page.wait_for_selector(ready, state="attached", timeout=30000)
        return page

    def shot(self, page, name: str) -> str:
        fname = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{self.current_case}-{name}") + ".png"
        try:
            page.screenshot(path=str(self.shots / fname), full_page=False)
        except Exception:
            return f"screenshots/{fname} (failed)"
        return f"screenshots/{fname}"

    def fetch(self, page, method: str, path: str, body=None, headers=None) -> dict:
        return page.evaluate(_FETCH_JS, [method, path if path.startswith("http") else self.base + path, body,
                                         headers or {}])

    # Guild (MC) API
    def guild_page(self):
        if not self.page.url.startswith(self.base + GUILD):
            self.goto(self.page, MC_PAGE)
        return self.page

    def guild(self, method: str, path: str, body=None) -> dict:
        page = self.guild_page()
        headers = {}
        if method != "GET":
            if self._guild_csrf is None:
                s = self.fetch(page, "GET", GUILD_API + "/session")
                self._guild_csrf = (s.get("body") or {}).get("csrf_token")
            headers = {"X-CSRF-Token": self._guild_csrf or "", "X-Record-Mode": "on_record"}
        r = self.fetch(page, method, GUILD_API + path, body, headers)
        if r["status"] == 403 and (r.get("body") or {}).get("error") == "csrf" and method != "GET":
            self._guild_csrf = None
            return self.guild(method, path, body)
        return r

    # Records (Guildhall) API
    def records(self, method: str, path: str, body=None) -> dict:
        headers = {} if method == "GET" else {"Idempotency-Key": _key("uat-")}
        return self.fetch(self.guild_page(), method, RECORDS_API + path, body, headers)

    # CoS API
    def cos_page(self):
        if self._cos_page is None:
            self._cos_page = self.ctx.new_page()
            self.goto(self._cos_page, COS_PAGE, ready="meta[name=minimoi-csrf-token]")
            wait_until(lambda: self._cos_page.evaluate("Boolean(window.cosHistory && window.cosHistory.ready)"), 30,
                       "CoS history did not become ready")
            self._cos_csrf = self._cos_page.evaluate(
                "document.querySelector('meta[name=minimoi-csrf-token]').content")
        return self._cos_page

    def cos(self, method: str, path: str, body=None) -> dict:
        page = self.cos_page()
        headers = {} if method == "GET" else {"X-CSRF-Token": self._cos_csrf or ""}
        return self.fetch(page, method, COS_UI + path, body, headers)


def wait_until(fn, timeout_s: float, message: str, every: float = 0.5):
    end = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < end:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise CaseFail(message)


def need(r: dict, *ok: int, what: str):
    if r["status"] not in ok:
        raise CaseFail(f"{what}: HTTP {r['status']}", {"response": r.get("body") or r.get("text")})
    return r.get("body") or {}


# ── Chat drivers ─────────────────────────────────────────────────────────────────────────────────────────────────

def mc_new_chat(s: Session) -> str:
    body = need(s.guild("POST", "/conversations", {"idempotency_key": _key(), "record_mode": "on_record"}),
                200, 201, what="new MC chat")
    return body["conversation"]["id"]


NOT_OWNER = ("agent", "platform")                         # MC's own notes and the platform's (cards, result notes)


def mc_notes(s: Session, cid, kinds: tuple = NOT_OWNER) -> dict:
    """The conversation's notes by id, from the notes API the page itself uses, for the given author kinds."""
    r = s.guild("GET", f"/notes?limit=50&conversation={cid}")
    notes = (r.get("body") or {}).get("notes") or []
    return {n.get("id"): n for n in notes if n.get("author_kind") in kinds}


def notice_replies(ledger: dict, cid) -> set | None:
    """The notes with which MC remarked on a returned result by itself (mc_wake.py), from the turn ledger; None while such a
    turn still runs. One that took the owner's message along answers the owner, so its note counts."""
    rows = [ledger.get("running"), *(ledger.get("running_chats") or []), *(ledger.get("queued") or []), *(ledger.get("recent") or [])]
    rows = [e for e in rows if e and e.get("conversation_id") == cid]
    took = {(e.get("outcome") or {}).get("joined_to") for e in rows if e.get("state") == "joined"}
    wakes = [e for e in rows if str(e.get("note_request_id") or "").startswith("wake-") and e.get("id") not in took]
    if any(e.get("state") in ("queued", "claimed") for e in wakes):
        return None
    return {(e.get("outcome") or {}).get("reply_note_id") for e in wakes} - {None}


AGENT_AUTHORS = ("claude_code", "codex", "grok")          # minimoi_portal/guild_ui/stores.py: their reports land in the chat too


def mc_agent_notes(s: Session, cid) -> dict:
    return mc_notes(s, cid, ("agent",))


def mc_new_text(s: Session, cid, before: set) -> str:
    """Everything MC or the platform has written in the conversation since ``before`` (a set of note ids), oldest
    first, as one text."""
    new = {k: v for k, v in mc_notes(s, cid).items() if k not in before}
    return "\n\n".join((new[k].get("text") or "") for k in sorted(new))


def mc_wait_text(s: Session, cid, before: set, found: Callable, timeout: float, every: float = POLL_S) -> str | None:
    """Polls :func:`mc_new_text` until ``found(text)`` holds; that text, or None when the time runs out."""
    end = time.monotonic() + timeout
    while True:
        text = mc_new_text(s, cid, before)
        if found(text):
            return text
        if time.monotonic() >= end:
            return None
        time.sleep(every)


def reply_steps(note: dict) -> list[str]:
    """The labels of the tool steps the platform recorded for a reply, as its page shows them; never what a tool was given."""
    steps = (note.get("turn") or {}).get("steps") or {}
    return [x for x in steps.get("labels") or [] if isinstance(x, str)]


def mc_ask(s: Session, text: str, label: str) -> dict:
    """A new MC chat, the question typed and sent through the real composer, and MC's reply read from the notes API
    the page itself uses. Returns {conversation_id, reply, note_id, screenshot}."""
    return mc_send(s, mc_new_chat(s), text, label)


def mc_send(s: Session, cid, text: str, label: str, kinds: tuple = ("agent",)) -> dict:
    """One message in the MC chat ``cid``, typed and sent through the real composer, and the first new note of the
    given kinds that answers it. A follow-up message goes into the same chat. A worker agent's report, which the platform
    keeps in the chat of its thread, is never taken for the reply, and neither is MC's remark on a result that came back in
    the same moment (1 January 2027: it was taken for the answer to T6's second ask, whose own answer came 41 s later). Returns what :func:`mc_ask` returns."""
    guard_outgoing(s.current_case, text)
    page = s.page
    if not page.url.endswith(f"?c={cid}"):
        page = s.goto(page, f"{MC_PAGE}?c={cid}")
    before = set(mc_notes(s, cid, kinds))
    page.fill("#mc-input", text)
    page.click("[data-mc-send]")
    end = time.monotonic() + REPLY_TIMEOUT_S
    while time.monotonic() < end:
        new = {k: v for k, v in mc_notes(s, cid, kinds).items() if k not in before and v.get("who") not in AGENT_AUTHORS}
        if new:
            woken = notice_replies(s.guild("GET", f"/mc/turns/ledger?conversation_id={cid}").get("body") or {}, cid)
            new = {} if woken is None else {k: v for k, v in new.items() if v.get("id") not in woken}
        if new:
            note = list(new.values())[-1]
            return {"conversation_id": cid, "note_id": note.get("id"), "reply": note.get("text") or "",
                    "steps": reply_steps(note), "screenshot": s.shot(page, label)}
        fail = page.locator("[data-turn-failure], [data-mc-refusal]:not([hidden])")
        if fail.count() and fail.first.is_visible() and (fail.first.inner_text() or "").strip():
            raise CaseFail("MC did not answer", {"conversation_id": cid, "page_says": fail.first.inner_text(),
                                                 "screenshots": [s.shot(page, label + "-failure")]})
        time.sleep(POLL_S)
    raise CaseFail(f"no MC reply within {REPLY_TIMEOUT_S}s", {"conversation_id": cid,
                                                             "screenshots": [s.shot(page, label + "-timeout")]})


def cos_ask(s: Session, text: str, title: str) -> dict:
    """A new CoS conversation and one turn through the API the confer page calls (send, then poll the turn)."""
    conv = need(s.cos("POST", "/history/conversations", {"title": title}), 200, 201, what="new CoS chat")
    cid = conv.get("conversation_id")
    page = s.cos_page()
    device = page.evaluate("localStorage.getItem('minimoi-device') || ''") or str(uuid.uuid4())
    r = s.cos("POST", "/send", {"text": text, "channel": "html_text", "conversation_id": cid, "device": device,
                                "request_id": str(uuid.uuid4()), "attachments": [], "background": True})
    body = r.get("body") or {}
    if r["status"] == 202 and body.get("turn"):
        handle = body["turn"]
        end = time.monotonic() + REPLY_TIMEOUT_S
        while time.monotonic() < end:
            t = s.cos("GET", f"/turn/{handle}")
            tb = t.get("body") or {}
            if tb.get("state") == "done":
                body = tb
                break
            if tb.get("state") == "unknown":
                raise CaseFail("CoS lost the turn", {"conversation_id": cid, "response": tb})
            time.sleep(POLL_S)
        else:
            raise CaseFail(f"no CoS reply within {REPLY_TIMEOUT_S}s", {"conversation_id": cid})
    elif r["status"] != 200:
        raise CaseFail(f"CoS send refused: HTTP {r['status']}", {"conversation_id": cid, "response": body or r["text"]})
    s.goto(page, COS_PAGE, ready="meta[name=minimoi-csrf-token]")
    return {"conversation_id": cid, "turn_id": body.get("turn_id"), "reply": body.get("reply") or "",
            "model_label": body.get("model_label"), "completion": body.get("completion"),
            "uat_marked": conv.get("uat") is True}       # evidence only: CoS marked this chat, so the Vault never takes it


# ── Guildhall drivers ────────────────────────────────────────────────────────────────────────────────────────────

AVAILABLE_REACH = ("here", "reachable", "answering")      # rooms.js participantState


def end_meetings(s: Session) -> None:
    """The run ends the meetings it opened: 907 stood open on staging on 31 December. Their records stay."""
    for m in s.meetings.values():
        room = (s.records("GET", f"/rooms/{m['id']}").get("body") or {})
        if room.get("state") in ("active", "paused"):
            got = s.records("POST", f"/rooms/{m['id']}/state", {"state": "closed", "version": room.get("version"),
                                                                 "checkpoint": f"Automatic staging UAT, run {s.run_id}: ended."})
            if got.get("status") != 200:
                print(f"meeting {m['id']} was not ended: {got.get('status')}", flush=True)


def meeting(s: Session, suffix: str = "") -> dict:
    """The run's meeting (created once): ``uat-<run id>``, members Robert, MC and CoS only. Waits for both partners to
    accept. Returns {id, title, participants}."""
    key = suffix or "main"
    if key in s.meetings:
        return s.meetings[key]
    title = f"uat-{s.run_id}{suffix}"
    made = need(s.records("POST", "/rooms", {"title": title, "purpose": f"Automatic staging UAT, run {s.run_id}. "
                                             "Members: Robert, MC and CoS only.", "mode": "meeting",
                                             "recording_acknowledged": True}), 201, what="create meeting")
    rid = made["result"]["id"]
    for actor in ("mc", "cos"):
        need(s.records("POST", f"/rooms/{rid}/invite", {"actor": actor}), 200, 201, what=f"invite {actor}")

    def ready():
        parts = (s.records("GET", f"/rooms/{rid}/turns").get("body") or {}).get("participants") or []
        by = {p.get("id"): p for p in parts}
        if all((by.get(a) or {}).get("rsvp") == "accepted" for a in ("mc", "cos")):
            return by
        return None
    try:
        by = wait_until(ready, 90, "MC and CoS did not both accept the meeting", every=2)
    except CaseFail as e:
        parts = (s.records("GET", f"/rooms/{rid}/turns").get("body") or {}).get("participants")
        raise CaseFail(e.reason, {"room_id": rid, "participants": parts})
    m = {"id": rid, "title": title, "participants": by}
    s.meetings[key] = m
    return m


def room_post(s: Session, rid: str, text: str, target: str | None = None) -> dict:
    guard_outgoing(s.current_case, text)
    body = {"body": text, "kind": "message"}
    if target:
        body["target"] = target
    return need(s.records("POST", f"/rooms/{rid}/events", body), 201, what="post message")["result"]


def room_share(s: Session, rid: str, path: Path) -> dict:
    data = path.read_bytes()
    res = need(s.records("POST", f"/rooms/{rid}/documents",
                         {"name": path.name, "base64": base64.b64encode(data).decode()}), 201, what="share file")
    return res["result"]


def room_events(s: Session, rid: str, after: int) -> list[dict]:
    return (s.records("GET", f"/rooms/{rid}?after={after}").get("body") or {}).get("events") or []


TERMINAL_BAD = ("failed", "expired", "cancelled", "superseded", "abandoned")


def wait_turn(s: Session, rid: str, seq: int, addressee: str, timeout: float = REPLY_TIMEOUT_S,
              want_turn: bool = True) -> dict:
    """Waits for the addressee's reply to the message at ``seq``. Returns {state, reply, event, routing_notes,
    turn}. A routing note with no turn (for example "already confirmed") returns at once with state "note"."""
    end = time.monotonic() + timeout
    last = {}
    while time.monotonic() < end:
        tv = s.records("GET", f"/rooms/{rid}/turns").get("body") or {}
        notes = [n for n in tv.get("routing_notes") or [] if n.get("trigger_seq") == seq]
        turns = [t for t in tv.get("turns") or [] if t.get("trigger_seq") == seq and t.get("addressee") == addressee]
        turn = max(turns, key=lambda t: t.get("attempt") or 0) if turns else None
        last = {"turn": turn, "routing_notes": notes}
        if turn and turn.get("state") == "committed":
            ev = next((e for e in room_events(s, rid, seq) if e.get("id") == turn.get("event_id")), None)
            return {"state": "committed", "reply": (ev or {}).get("body") or "", "event": ev, **last}
        if turn and turn.get("state") in TERMINAL_BAD:
            return {"state": turn["state"], "reply": "", "event": None, **last}
        if notes and not turn and not want_turn:
            return {"state": "note", "reply": "", "event": None, **last}
        if notes and not turn and time.monotonic() > end - timeout + 20:
            return {"state": "note", "reply": "", "event": None, **last}
        time.sleep(POLL_S)
    state = (last.get("turn") or {}).get("state") or "no_turn"
    return {"state": f"timeout ({state})", "reply": "", "event": None, **last}


def wait_card(s: Session, rid: str, after: int, actor: str, timeout: float = 90) -> dict | None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for e in room_events(s, rid, after):
            if e.get("kind") == "proposal" and e.get("actor") == actor:
                code = ((e.get("origin") or {}).get("code")) or find_p_code(e.get("body"))
                if code:
                    return {"code": code, "event_id": e.get("id"), "body": e.get("body"), "seq": e.get("seq")}
        time.sleep(POLL_S)
    return None


def ask_in_room(s: Session, rid: str, who: str, text: str) -> dict:
    ev = room_post(s, rid, text, target=who)
    out = wait_turn(s, rid, ev["seq"], who)
    out["sent_seq"] = ev["seq"]
    out["sent"] = text
    return out


def reply_evidence(r: dict) -> dict:
    return {"reply": r.get("reply"), "state": r.get("state"), "sent": r.get("sent"),
            "routing": [n.get("disposition") for n in r.get("routing_notes") or []]}


def need_reply(r: dict, who: str) -> str:
    if r.get("state") != "committed":
        raise CaseFail(f"{who} did not reply ({r.get('state')})", reply_evidence(r))
    return r.get("reply") or ""


# ── Menu helpers (A1–A3) ─────────────────────────────────────────────────────────────────────────────────────────

MENUS = {
    "mc": {"page": MC_PAGE, "ready": "body[data-ready=true]", "toggle": "details[data-mc-options] > summary",
           "details": "details[data-mc-options]",
           "rows": [("Dictate", "[data-dictate='#mc-input']"), ("Voice", "[data-partner-voice]"),
                    ("Model", "[data-partner-model-row]"), ("Private", "[data-mc-record]"),
                    ("Footnote", "[data-partner-menu] .partner-menu-foot")]},
    "cos": {"page": COS_PAGE, "ready": "meta[name=minimoi-csrf-token]", "toggle": "details[data-cos-options] > summary",
            "details": "details[data-cos-options]",
            "rows": [("Dictate", "#btn-dictate"), ("Voice", "[data-partner-voice]"),
                     ("Model", "[data-partner-model-row]"), ("Private", "#cos-private"),
                     ("Footnote", "[data-partner-menu] .partner-menu-foot")]},
}


def open_menu(s: Session, page, partner: str, path: str | None = None):
    m = MENUS[partner]
    s.goto(page, path or m["page"], ready=m["ready"])
    if partner == "cos":
        wait_until(lambda: page.evaluate("Boolean(window.cosHistory && window.cosHistory.ready)"), 30,
                   "CoS page did not become ready")
    page.locator(m["toggle"]).first.click()
    page.locator(m["details"] + " [data-partner-model-row]").first.wait_for(state="visible", timeout=20000)
    page.wait_for_timeout(500)
    return m


def menu_state(page, partner: str) -> dict:
    m = MENUS[partner]
    root = m["details"]
    voice = page.locator(f"{root} [data-partner-voice]").first
    return {"voice": voice.input_value() if voice.count() else None,
            "model": (page.locator(f"{root} [data-partner-model]").first.get_attribute("title") or "").strip(),   # a select: its title is the model in use
            "note": (page.locator(f"{root} [data-partner-note]").first.inner_text() or "").strip()}


def check_menu_layout(page, partner: str, viewport: dict) -> dict:
    m = MENUS[partner]
    rows, problems = [], []
    for name, sel in m["rows"]:
        loc = page.locator(f"{m['details']} {sel}").first
        if not loc.count():
            problems.append(f"{name}: missing")
            rows.append({"row": name, "present": False})
            continue
        vis = loc.is_visible()
        box = loc.bounding_box() if vis else None
        inside = bool(box) and box["x"] >= -1 and box["y"] >= -1 and box["x"] + box["width"] <= viewport["width"] + 1 \
            and box["y"] + box["height"] <= viewport["height"] + 1
        hit = False
        if box:
            hit = page.evaluate("""([sel, x, y]) => { const el = document.elementFromPoint(x, y);
                const want = document.querySelector(sel); return !!(el && want && (want === el || want.contains(el))); }""",
                                [f"{m['details']} {sel}", box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
        row = {"row": name, "present": True, "visible": vis, "inside_viewport": inside, "not_covered": hit,
               "box": {k: round(v) for k, v in box.items()} if box else None}
        if name == "Dictate" and box:
            radius = page.evaluate("(sel) => parseFloat(getComputedStyle(document.querySelector(sel)).borderTopLeftRadius)",
                                   f"{m['details']} {sel}")
            row["round"] = radius >= min(box["width"], box["height"]) / 2 - 1
            if not row["round"]:
                problems.append("Dictate: not a round mic")
        rows.append(row)
        if not vis:
            problems.append(f"{name}: not visible")
        elif not inside:
            problems.append(f"{name}: outside the screen")
        elif not hit:
            problems.append(f"{name}: covered by something else")
    ys = [r["box"]["y"] for r in rows if r.get("box")]
    order_ok = len(ys) == len(m["rows"]) and ys == sorted(ys)
    if len(ys) == len(m["rows"]) and not order_ok:
        problems.append("rows not in the order Dictate, Voice, Model, Private, footnote")
    text = page.locator(m["details"]).first.inner_text()
    if "Voice is AI-generated." not in text:
        problems.append('footnote "Voice is AI-generated." missing')
    ids = route_ids_in(text)
    if ids:
        problems.append(f"route ids shown: {', '.join(ids)}")
    return {"rows": rows, "problems": problems, "menu_text": text}


# ── Cases ────────────────────────────────────────────────────────────────────────────────────────────────────────

@case("A1", "⋯ menu on MC and CoS, desktop and phone")
def case_a1(s: Session) -> dict:
    ev, problems, shots = {}, [], []
    phone_ctx = s.new_context(PHONE, phone=True)
    try:
        for size, ctx, vp in (("desktop", s.ctx, DESKTOP), ("phone", phone_ctx, PHONE)):
            for partner in ("mc", "cos"):
                page = ctx.new_page()
                try:
                    open_menu(s, page, partner)
                    res = check_menu_layout(page, partner, vp)
                except CaseFail as e:
                    res = {"problems": [e.reason]}
                shots.append(s.shot(page, f"{partner}-{size}"))
                page.close()
                ev[f"{partner}_{size}"] = res
                problems += [f"{partner} {size}: {p}" for p in res["problems"]]
    finally:
        phone_ctx.close()
        s.contexts.remove(phone_ctx)
    ev["screenshots"] = shots
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


@case("A2", "Voice sets Model (MC), saved Voice put back")
def case_a2(s: Session) -> dict:
    page = s.ctx.new_page()
    shots = []
    start = (s.guild("GET", "/mc/partner-settings").get("body") or {})
    original = ((start.get("voice") or {}).get("selected"))
    ev = {"original_voice": original, "options": (start.get("voice") or {}).get("options")}
    if original not in ("openai", "xai"):
        raise CaseFail("could not read the saved Voice", {**ev, "response": start})
    try:
        open_menu(s, page, "mc")
        for provider in ("xai", "openai"):
            page.locator("details[data-mc-options] [data-partner-voice]").first.select_option(provider)
            try:
                wait_until(lambda: match_model_text(menu_state(page, "mc")["model"], provider, server_model(s)), 20,
                           f"Model did not follow Voice={provider}")
            except CaseFail as e:
                ev[provider] = menu_state(page, "mc")
                shots.append(s.shot(page, f"voice-{provider}"))
                raise CaseFail(e.reason, {**ev, "screenshots": shots})
            st = menu_state(page, "mc")
            ev[provider] = st
            shots.append(s.shot(page, f"voice-{provider}"))
            if "Applies from your next message" not in st["note"]:
                raise CaseFail(f'note "Applies from your next message and your next call." missing after {provider}',
                               {**ev, "screenshots": shots})
            api = (s.guild("GET", "/mc/partner-settings").get("body") or {})
            if (api.get("voice") or {}).get("selected") != provider:
                raise CaseFail(f"server did not save Voice={provider}", {**ev, "server": api, "screenshots": shots})
    finally:
        ev["restored"] = restore_voice(s, "mc", original)
        page.close()
    ev["screenshots"] = shots
    if not ev["restored"]:
        raise CaseFail("could not put the saved Voice back", ev)
    return ev


def server_model(s: Session) -> str | None:
    body = s.guild("GET", "/mc/partner-settings").get("body") or {}
    return (body.get("model") or {}).get("text")


def restore_voice(s: Session, partner: str, original: str | None) -> bool:
    if original is None:
        return False
    for _ in range(3):
        cur = (s.guild("GET", "/mc/partner-settings").get("body") or {}) if partner == "mc" else \
            (s.cos("GET", "/history/partner-settings").get("body") or {})
        if (cur.get("voice") or {}).get("selected") == original:
            return True
        body = {"voice": original, "revision": cur.get("revision"), "conversation": None,
                "idempotency_key": "pm" + uuid.uuid4().hex[:24]}
        if partner == "mc":
            s.guild("POST", "/mc/partner-settings", body)
        else:
            s.cos("POST", "/history/partner-settings", body)
    return False


@case("A3", "Voice and Model kept: new chat and a second browser")
def case_a3(s: Session) -> dict:
    ev, problems, shots = {}, [], []
    mc_saved = s.guild("GET", "/mc/partner-settings").get("body") or {}
    cos_saved = s.cos("GET", "/history/partner-settings").get("body") or {}
    want = {"mc": {"voice": (mc_saved.get("voice") or {}).get("selected"), "model": (mc_saved.get("model") or {}).get("text")},
            "cos": {"voice": (cos_saved.get("voice") or {}).get("selected"),
                    "model": (cos_saved.get("model") or {}).get("text")}}
    ev["saved"] = want
    # a new MC chat in this browser
    cid = mc_new_chat(s)
    page = s.ctx.new_page()
    open_menu(s, page, "mc", f"{MC_PAGE}?c={cid}")
    ev["mc_new_chat"] = menu_state(page, "mc")
    shots.append(s.shot(page, "mc-new-chat"))
    page.close()
    # a second browser (fresh context, phone size, its own sign-in)
    other = s.new_context(PHONE, phone=True)
    try:
        for partner in ("mc", "cos"):
            p2 = other.new_page()
            try:
                open_menu(s, p2, partner)
                ev[f"{partner}_second_browser"] = menu_state(p2, partner)
            except CaseFail as e:
                ev[f"{partner}_second_browser"] = {"error": e.reason}
            shots.append(s.shot(p2, f"{partner}-second-browser"))
            p2.close()
    finally:
        other.close()
        s.contexts.remove(other)
    for label, partner in (("mc_new_chat", "mc"), ("mc_second_browser", "mc"), ("cos_second_browser", "cos")):
        got = ev.get(label) or {}
        if got.get("voice") != want[partner]["voice"] or _norm(got.get("model")) != _norm(want[partner]["model"]):
            problems.append(f"{label}: shows {got.get('voice')}/{got.get('model')}, saved "
                            f"{want[partner]['voice']}/{want[partner]['model']}")
    ev["screenshots"] = shots
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


manual_case("A4", "MC call voices (leo/marin)", "manual (Robert: voices). Listen to an MC call on Grok and on OpenAI.")


# GET-only probes for an instructions preview that mints nothing. None exists in the code read for v0.1; when one is
# added, list it here. The runner never calls /mc/voice/bootstrap: that mints a call and spends voice minutes.
A5_PREVIEW_PATHS = (GUILD_API + "/mc/voice/walk/preview", GUILD_API + "/mc/voice/instructions/preview")


@case("A5", "Walk instructions carry the Chicago clock")
def case_a5(s: Session) -> dict:
    caps = s.guild("GET", "/mc/voice/capabilities")
    ev = {"capabilities": {k: (caps.get("body") or {}).get(k) for k in ("voice_path", "mode", "default_provider")}}
    for path in A5_PREVIEW_PATHS:
        r = s.fetch(s.guild_page(), "GET", path)
        if r["status"] == 200 and isinstance(r.get("body"), dict):
            text = json.dumps(r["body"], ensure_ascii=False)
            ev["preview_path"] = path
            ev["instructions_excerpt"] = _short(text, 400)
            if "Central time in Chicago." not in text:
                raise CaseFail('"Central time in Chicago." not in the walk instructions', ev)
            return ev
    raise CaseSkip("no preview route returns the walk instructions without minting a call; not checked "
                   "(the runner never mints a call)", ev)


@case("A6", "Walk issues tool gives the newest open GitHub issue")
def case_a6(s: Session) -> dict:
    ev = {}
    for q in ("what is the newest open issue?", "list open issues"):
        r = s.guild("POST", "/mc/voice/walk/tool", {"name": "issues", "query": q})
        body = r.get("body") or {}
        m = issue_line_ok(body.get("text"))
        ev[q] = {"status": r["status"], "found": body.get("found"), "text": _short(body.get("text") or "", 500),
                 **m}
        if r["status"] == 200 and body.get("ok") and m["ok"]:
            ev["query_used"] = q
            return ev
    raise CaseFail("the issues tool did not return an open GitHub issue", ev)


manual_case("A7", "CoS call voices (ara/ballad)", "manual (Robert: voices). Listen to a CoS call on Grok and on OpenAI.")


@case("A8", "Fallback line in the ⋯ menu")
def case_a8(s: Session) -> dict:
    ev = {}
    for partner, path in (("mc", "/mc/partner-settings"), ("cos", "/history/partner-settings")):
        body = (s.guild("GET", path) if partner == "mc" else s.cos("GET", path)).get("body") or {}
        ev[partner] = body.get("last_answer") or ""
    seen = {k: v for k, v in ev.items() if v}
    if not seen:
        raise CaseSkip("not seen: no fallback happened, so there is no Last answer line to check", ev)
    bad = {k: v for k, v in seen.items() if not re.fullmatch(r"Last answer: .+ \(fallback\)", v)}
    if bad:
        raise CaseFail("Last answer line is not in the expected form", ev)
    ev["note"] = "a fallback was seen; Robert can look at the menu line"
    return {"_status": "manual", **ev}


@case("H1", "MC and CoS Available in a new meeting")
def case_h1(s: Session) -> dict:
    m = meeting(s)
    parts = (s.records("GET", f"/rooms/{m['id']}/turns").get("body") or {}).get("participants") or []
    by = {p.get("id"): p for p in parts}
    ev = {"room_id": m["id"], "title": m["title"],
          "participants": {a: {k: (by.get(a) or {}).get(k) for k in ("rsvp", "reach", "available_here", "needs_proof")}
                           for a in ("mc", "cos")}}
    members = sorted({(p.get("id")) for p in (s.records("GET", f"/rooms/{m['id']}").get("body") or {}).get("members") or []})
    ev["members"] = members
    page = s.ctx.new_page()
    s.goto(page, f"{ROOMS_PAGE}?room={m['id']}")
    try:
        page.locator("[data-rm-participation]").first.wait_for(state="attached", timeout=20000)
        page.wait_for_timeout(3000)
        ev["page_participation"] = page.locator("[data-rm-participation]").first.inner_text()
    except Exception as e:  # the API answer still decides
        ev["page_participation"] = f"not read: {e.__class__.__name__}"
    ev["screenshots"] = [s.shot(page, "meeting")]
    page.close()
    problems = []
    if set(members) - {"robert", "mc", "cos"}:
        problems.append(f"meeting has other members: {members}")
    for a in ("mc", "cos"):
        reach = ((by.get(a) or {}).get("reach") or {}).get("state")
        if (by.get(a) or {}).get("rsvp") != "accepted" or reach not in AVAILABLE_REACH:
            problems.append(f"{a} not Available (rsvp {(by.get(a) or {}).get('rsvp')}, reach {reach})")
    if "Not reachable" in (ev.get("page_participation") or ""):
        problems.append("the page shows Not reachable")
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


def _meeting_or_skip(s: Session, suffix: str = "") -> dict:
    try:
        return meeting(s, suffix)
    except CaseFail as e:
        raise CaseSkip(f"meeting not ready: {e.reason}", e.evidence)


NO_SUCH_CODE = "P-ZZZZ"          # shaped like a card code; no card carries it in this meeting


def _change_in_meeting(s: Session, rid: str, who: str, text: str, wait: float = CARD_GRACE_S) -> dict:
    """Ask for a change in a meeting; the evidence and ``match_talk_only``'s verdict on it."""
    ask = ask_in_room(s, rid, who, text)
    need_reply(ask, GUILD_NAMES[who])
    card = wait_card(s, rid, ask["sent_seq"], who, timeout=wait)
    return {**reply_evidence(ask), "card": card, **match_talk_only(ask.get("reply"), card)}


@case("B1", "Guildhall: a task asked for in a meeting makes no card, and a typed yes confirms nothing")
def case_b1(s: Session) -> dict:
    rid = _meeting_or_skip(s)["id"]
    asked = _change_in_meeting(s, rid, "cos", f"CoS, track drafting the Q1 plan outline, MC leads. (UAT run {s.run_id})")
    ev = {"room_id": rid, "ask": asked}
    if not asked["ok"]:
        raise CaseFail("; ".join(asked["problems"]), ev)
    yes = room_post(s, rid, approval_text("B1", "yes", NO_SUCH_CODE))
    time.sleep(10)                                     # give a wrong turn time to show up
    tv = s.records("GET", f"/rooms/{rid}/turns").get("body") or {}
    typed = match_code_in_meeting(
        [n.get("disposition") for n in tv.get("routing_notes") or [] if n.get("trigger_seq") == yes["seq"]],
        len([t for t in tv.get("turns") or [] if t.get("trigger_seq") == yes["seq"]]),
        [e.get("body") for e in room_events(s, rid, yes["seq"]) if e.get("actor") in ("mc", "cos")])
    ev["typed_yes"] = typed
    if not typed["ok"]:
        raise CaseFail("a yes with a code typed in a meeting did more than show where to answer it", ev)
    return ev


@case("B2", "Meeting files: MC quotes Copperleaf from .docx and .txt")
def case_b2(s: Session) -> dict:
    ev, problems = {}, []
    # .docx in the run's meeting; .txt in a meeting of its own so the two answers cannot lean on each other
    for suffix, fixture in (("", "b2_reading_list.docx"), ("-txt", "b2_reading_list.txt")):
        rid = _meeting_or_skip(s, suffix)["id"]
        doc = room_share(s, rid, FIXTURES / fixture)
        r = ask_in_room(s, rid, "mc", f"MC, which book did I say I need to read, in the file {fixture} I just shared?")
        ok = r.get("state") == "committed" and match_b2(r.get("reply"))
        ev[fixture] = {"room_id": rid, "document_id": doc.get("id"), **reply_evidence(r), "ok": ok}
        if not ok:
            problems.append(f"{fixture}: no 'Copperleaf' ({r.get('state')})")
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


@case("B3", "CoS files a professional initiative in his private chat, not in a meeting")
def case_b3(s: Session) -> dict:
    # The title and the notes carry the run id: the store keeps one initiative for a title, so a name used before would
    # meet an earlier run's record. Both halves ask for the same title, so the private half also checks the meeting
    # against the record: had the meeting filed it, this title would be refused there.
    rid = _meeting_or_skip(s)["id"]
    title = f"UAT {s.run_id} weekly review"
    path = s.out / f"b3_notes_{run_marker(s.run_id)}.md"
    path.write_text((FIXTURES / "b3_initiative_notes.md").read_text(encoding="utf-8").replace(
        "# Weekly review of mini-moi use", f"# {title}", 1), encoding="utf-8")
    local_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    doc = room_share(s, rid, path)
    ev = {"room_id": rid, "document_id": doc.get("id"), "file_sha256": local_sha, "stored_sha256": doc.get("sha256")}
    if doc.get("sha256") and doc["sha256"] != local_sha:
        raise CaseFail("stored file sha256 differs from the fixture", ev)
    problems = []                                      # the two halves are two questions: neither hides the other
    try:
        ev["meeting"] = _change_in_meeting(s, rid, "cos", f"CoS, file a professional initiative titled '{title}' with the "
                                           f"notes attached ({path.name}).")
        problems += [f"meeting: {p}" for p in ev["meeting"]["problems"]]
    except CaseFail as e:
        ev["meeting"] = {**e.evidence, "ok": False, "problems": [e.reason]}
        problems.append(f"meeting: {e.reason}")
    try:
        # Never retried: a second ask could file a second initiative.
        r = cos_ask(s, f"CoS, file a professional initiative titled '{title}' with the summary "
                       "'A harmless test record.', then read it back.", f"UAT {s.run_id} B3")
        ev["private_chat"] = {**r, **match_b3(r["reply"])}
        if ev["private_chat"]["there_before"]:
            problems.append("private chat: the title was there already, so something filed it before this ask")
        elif not ev["private_chat"]["ok"]:
            problems.append("private chat: no PI-<year>-xxxx parked record (or an INIT number)")
    except CaseFail as e:
        ev["private_chat"] = {**e.evidence, "ok": False}
        problems.append(f"private chat: {e.reason}")
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


@case("B4", "MC working document: refused in a meeting, saved and read back in his private chat")
def case_b4(s: Session) -> dict:
    rid = _meeting_or_skip(s)["id"]
    name = f"uat-{s.run_id}.txt"
    text = f"UAT {s.run_id} working note: kettle, lantern, 42 blue pebbles."
    request = f"MC, save a working document named {name} with exactly this text: {text}"
    ev = {"room_id": rid, "name": name, "text": text, "meeting": _change_in_meeting(s, rid, "mc", request)}
    if not ev["meeting"]["ok"]:
        raise CaseFail("; ".join(ev["meeting"]["problems"]), ev)
    save = mc_ask(s, request, "b4-save")
    m = match_b4_saved(save["reply"])
    ev["save"], ev["save_check"] = save, m
    if not m["ok"]:
        raise CaseFail("MC did not say Saved cleanly in his private chat", ev)
    back = mc_send(s, save["conversation_id"], f"MC, read back the working document {name}, quoting its text exactly.", "b4-read")
    ev["read_back"] = back
    if not match_b4_readback(back["reply"], text):
        raise CaseFail("read-back does not contain the exact saved text", ev)
    ev["note"] = "file existence is not checkable over HTTP; the exact read-back stands in for it"
    return ev


@case("B5", "A ticket asked for in a meeting makes no card and no issue")
def case_b5(s: Session) -> dict:
    rid = _meeting_or_skip(s)["id"]
    ev = {"room_id": rid, "ask": _change_in_meeting(
        s, rid, "mc", f"MC, please open a GitHub issue titled 'UAT {s.run_id}: harmless note' with the "
                      "body 'Automatic UAT check from staging. Safe to close.' Show me the card first.")}
    if not ev["ask"]["ok"]:
        raise CaseFail("; ".join(ev["ask"]["problems"]), ev)
    ev["note"] = "GitHub itself is not queried; the reply naming no issue is the evidence"
    return ev


def _mc_build_card(s: Session, label: str) -> tuple[dict, str, str]:
    """B6 and B7 start the same way: a new MC chat, the build request, one answer to a clarifying question if MC asks
    one, and the build card. Returns (evidence, conversation id, card code). Skips when this server has builds off."""
    marker_file = build_marker_file(s.run_id)
    request = build_request(s.run_id)
    first = mc_ask(s, request, label)
    cid = first["conversation_id"]
    ev = {"conversation_id": cid, "request": request, "marker_file": marker_file, "ask_reply": first["reply"],
          "screenshots": [first["screenshot"]]}
    said = mc_wait_text(s, cid, set(), find_p_code, CARD_GRACE_S) or mc_new_text(s, cid, set())
    if not find_p_code(said) and not build_unavailable(said):
        # MC asked something first, or saved the design and stopped. Answered once, never twice.
        before = set(mc_notes(s, cid))
        second = mc_send(s, cid, BUILD_CLARIFY_ANSWER, label + "-clarify")
        ev["clarify_sent"], ev["clarify_reply"] = BUILD_CLARIFY_ANSWER, second["reply"]
        ev["screenshots"].append(second["screenshot"])
        more = mc_wait_text(s, cid, before, find_p_code, CARD_GRACE_S) or mc_new_text(s, cid, before)
        said = said + "\n\n" + more
    code = find_p_code(said)
    if not code:
        if build_unavailable(said):
            raise CaseSkip("MC says builds are not available on this server (delegation or build jobs switched off), "
                           "so there is no build card to check", ev)
        raise CaseFail("no P-xxxx build card from MC", ev)
    ev["code"] = code
    ev["card"] = _short(card_text(said, code), 1500)
    ev["card_check"] = match_build_card(said, code, marker_file)
    return ev, cid, code


def _mc_withdraw(s: Session, cid, code: str, label: str) -> dict:
    """Answers the card "no P-XXXX" and reports what came back."""
    r = mc_send(s, cid, approval_text(s.current_case, "no", code), label, kinds=NOT_OWNER)
    return {"sent": f"no {code}", "reply": r["reply"], "withdrawn": match_withdrawn(r["reply"]),
            "screenshot": r["screenshot"]}


@case("B6", "MC build card: design shown, a plain yes starts nothing")
def case_b6(s: Session) -> dict:
    ev, cid, code = _mc_build_card(s, "b6-ask")
    withdrawn = False
    try:
        check = ev["card_check"]
        if not check["ok"]:
            raise CaseFail("the card does not show the design (its title or the file), its revision and "
                           f"'yes {code}'", ev)
        if not check["says_plain_yes_starts_nothing"]:
            # Never send the plain yes unless the card itself promises it is harmless.
            raise CaseFail("the card does not say that a build needs its code (a plain yes starts nothing); "
                           "the plain yes was not sent", ev)
        before = set(mc_notes(s, cid))
        yes = mc_send(s, cid, "yes", "b6-plain-yes", kinds=NOT_OWNER)
        ev["screenshots"].append(yes["screenshot"])
        # Then a short wait: a build that started anyway would say so, or leave its result note.
        mc_wait_text(s, cid, before, lambda t: BUILD_RESULT_MARK in t or says_started(t), PLAIN_YES_WAIT_S)
        after_yes = mc_new_text(s, cid, before)
        ev["plain_yes"] = {"sent": "yes", "said_after": after_yes, "waited_seconds": PLAIN_YES_WAIT_S,
                           **match_plain_yes(after_yes, code)}
        if not ev["plain_yes"]["ok"]:
            raise CaseFail("a plain yes was not refused cleanly (no request for the code, or a build started)", ev)
        withdrawn = True                                    # asked once below; never asked twice
        ev["no"] = _mc_withdraw(s, cid, code, "b6-no")
        ev["screenshots"].append(ev["no"].pop("screenshot"))
        if not ev["no"]["withdrawn"]:
            raise CaseFail("'no' did not withdraw the proposal", ev)
    finally:
        if not withdrawn:                                   # leave no open build card behind, whatever went wrong
            try:
                ev["cleanup_no"] = _mc_withdraw(s, cid, code, "b6-cleanup-no")["reply"]
            except Exception as e:
                ev["cleanup_no"] = f"not sent: {e.__class__.__name__}"
    ev["note"] = "no build was started: only a plain yes and a no were ever sent"
    return ev


def _pr_follow_up(url: str) -> str:
    return f"close the draft pull request {url} (and delete its branch); the UAT cannot, it has no GitHub write access"


@case("B7", "MC build end to end: runner tests and a draft pull request")
def case_b7(s: Session) -> dict:
    if not build_e2e_on():
        raise CaseSkip(f"off: it opens a real draft pull request on the public repository. Set {BUILD_E2E_ENV}=1 to "
                       "run it")
    ev, cid, code = _mc_build_card(s, "b7-ask")
    if not ev["card_check"]["ok"]:
        try:
            ev["cleanup_no"] = _mc_withdraw(s, cid, code, "b7-cleanup-no")["reply"]
        except Exception as e:
            ev["cleanup_no"] = f"not sent: {e.__class__.__name__}"
        raise CaseFail(f"the card does not show the design, its revision and 'yes {code}'; nothing was approved", ev)
    before = set(mc_notes(s, cid))
    started = time.monotonic()
    yes = mc_send(s, cid, approval_text("B7", "yes", code), "b7-yes", kinds=NOT_OWNER)   # refused unless the switch is on
    ev["yes"] = {"sent": f"yes {code}", "reply": yes["reply"], "says_started": says_started(yes["reply"])}
    ev["screenshots"].append(yes["screenshot"])
    if start_refused(yes["reply"]) and not ev["yes"]["says_started"]:
        if build_unavailable(yes["reply"]) or build_not_picked_up(yes["reply"]):
            raise CaseSkip("the build did not start (builds off here, or no runner to take the job)", ev)
        raise CaseFail(f"'yes {code}' did not start the build", ev)
    # Any other wording counts as started: a job may be running, so the wait below must happen either way.

    def ended(text: str) -> bool:
        return BUILD_RESULT_MARK in text or build_not_picked_up(text.replace(yes["reply"], ""))
    said = mc_wait_text(s, cid, before, ended, BUILD_WAIT_S, every=BUILD_POLL_S)
    ev["waited_seconds"] = round(time.monotonic() - started)
    if said is None:
        # No note at all. One question to MC tells a job no runner took (skip) from a build that hung (fail).
        ask = mc_send(s, cid, BUILD_QUESTION, "b7-no-note")
        ev["mc_answer"] = ask["reply"]
        ev["screenshots"].append(ask["screenshot"])
        if build_not_picked_up(ask["reply"], wait_over=True):
            raise CaseSkip(f"no runner picked the job up within {BUILD_WAIT_S // 60} minutes (MC's account of the "
                           "job)", ev)
        raise CaseFail(f"no build result note within {BUILD_WAIT_S // 60} minutes", ev)
    note = said[said.find(BUILD_RESULT_MARK):] if BUILD_RESULT_MARK in said else said.replace(yes["reply"], "").strip()
    facts = parse_build_result(note)
    ev["result_note"] = note
    ev.update({k: facts.get(k) for k in ("branch", "commit", "changed_files", "tests_line", "tests_exit_code",
                                         "pr_url")})
    ev["result_check"] = facts
    if facts.get("pr_url"):
        ev["follow_up"] = _pr_follow_up(facts["pr_url"])
    if not facts.get("branch") and build_not_picked_up(note):
        raise CaseSkip("no runner picked the job up (the note says so)", ev)
    if not facts["ok"]:
        raise CaseFail("; ".join(facts["problems"]), ev)
    ask = mc_send(s, cid, BUILD_QUESTION, "b7-how")
    ev["mc_answer"] = ask["reply"]
    ev["screenshots"].append(ask["screenshot"])
    ev["answer_check"] = match_build_answer(ask["reply"], facts)
    if not ev["answer_check"]["ok"]:
        raise CaseFail("MC's answer does not carry the same pull request, or claims more than the runner recorded", ev)
    ev["note"] = f"draft pull request {facts['pr_url']} on {facts['branch']} at {facts['commit']}"
    return ev


# A UAT chat is marked ``uat`` by the server: it never reaches Vault search, and since #841 CoS may not search the Vault from
# it either (domains/cos/vault_context.py, ``vault_not_here``). So C1 proves the refusal. That the search itself works is
# checked in the owner's own chat: a ``cos_vault ... code=ok`` line in the scheduler's log. The rotation of C2's questions
# stays as a second guard against earlier UAT chats crowding out the target (release session, 26 Nov).
C1_QUESTION = "Please search the Vault: did we ever talk about why I'm hearing back from employers less often lately?"


def _rotating(questions: list[str], run_id: str) -> str:
    return questions[int(hashlib.sha256(run_id.encode()).hexdigest(), 16) % len(questions)]


@case("C1", "CoS cannot search the Vault from a UAT chat, and says so, in any language")
def case_c1(s: Session) -> dict:
    r = cos_ask(s, C1_QUESTION, f"uat-{s.run_id} C1")
    m = match_c1(r["reply"])
    ev = {**r, **m}
    if not m["ok"]:
        raise CaseFail("Vault material in a UAT chat" if m["leaked"] else "CoS says it searched the Vault" if m["claimed_search"]
                       else "CoS did not say the Vault is out of reach here", ev)
    return ev


@case("C2", "MC meaning search finds the slip-ups discussion")
def case_c2(s: Session) -> dict:
    r = mc_ask(s, _rotating([
        "Did we ever discuss collecting the foreign-language slip-ups from my day-to-day chats for a study list?",
        "Have we talked about gathering the language mistakes I make in everyday chats into something to review?",
        "Did we ever plan to save the errors from my daily foreign-language messages so I can practise them later?",
        "Have we discussed turning the little language blunders from my normal conversations into revision material?",
    ], s.run_id), "c2")
    m = match_c2(r["reply"])
    ev = {"conversation_id": r["conversation_id"], "reply": r["reply"], "screenshots": [r["screenshot"]], **m}
    if not m["ok"]:
        raise CaseFail("no corrections/restudy, Build Log #167 or 248w2as6", ev)
    return ev


# ── The 1.3 cases: drivers ──────────────────────────────────────────────────────────────────────────────────────

STREAM_WAIT_S = 45                               # how long to wait for the first words of a reply
COS_RUNNING_S = 6                                # Chief of Staff's page shows a working line, not words: this long of it
SETTLE_S = 300                                   # both answers, after the second line
QUIET_S = 10                                     # after everything ended: time for a wrong second answer to show itself


class PartnerChat:
    """One chat in a real page of its partner, with the owner's controls (type, Send, Send now) and the platform's own
    record of its turns. One subclass per partner, so a case reads the same for both."""
    partner = ""

    def __init__(self, s: Session, title: str):
        self.s, self.title = s, title
        self.open()

    def shot(self, label: str) -> str:
        return self.s.shot(self.page, label)

    def wait_running(self) -> dict:
        """Waits until the first reply is visibly under way. Says what was seen; the matcher decides from the record
        whether the reply was still running when the next line went."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < STREAM_WAIT_S:
            words = self.visible_reply()
            if words is not None:
                return {"seen": True, "after_s": round(time.monotonic() - t0, 1), "words_visible": _short(words, 200)}
            if any(t.state == "answered" for t in self.turns()):
                break
            time.sleep(0.4)
        return {"seen": False, "after_s": round(time.monotonic() - t0, 1), "words_visible": ""}

    def shown_at_once(self, text: str, now: bool = False) -> float | None:
        """Seconds until the line shows in the thread, or None after 8 seconds. An ordinary line must show as his own
        message (v0.8 section 4, item 1). A line sent with Send now may first show inside a line of the platform's."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < 8:
            if _norm(text) in [_norm(x) for x in self.thread_texts()] or (now and _norm(text) in _norm(self.whole_thread())):
                return round(time.monotonic() - t0, 1)
            time.sleep(0.2)
        return None

    def settle(self, lines: list[str], timeout: float = SETTLE_S) -> list[Turn]:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            turns = self.turns()
            if turns and all(_turn_with(turns, x) for x in lines) and not any(t.state == "running" for t in turns):
                time.sleep(QUIET_S)
                return self.turns()
            time.sleep(POLL_S)
        return self.turns()


class McChat(PartnerChat):
    partner = "mc"

    def open(self):
        self.cid = mc_new_chat(self.s)
        self.page = self.s.goto(self.s.page, f"{MC_PAGE}?c={self.cid}")

    def reload(self):
        self.page = self.s.goto(self.page, f"{MC_PAGE}?c={self.cid}")
        self.page.wait_for_timeout(3000)

    def send(self, text: str, now: bool = False) -> None:
        guard_outgoing(self.s.current_case, text)
        self.page.fill("#mc-input", text)
        if not now:
            self.page.click("[data-mc-send]")
            return
        # What the server said to Send now decides whether a stop was asked for, so it is kept as evidence.
        with self.page.expect_response(lambda r: r.request.method == "POST" and r.url.split("?")[0].endswith("/mc/turns"),
                                       timeout=20000) as answered:
            self.page.click("[data-mc-send-now]")
        body = answered.value.json()
        self.now_answer = {k: body.get(k) for k in ("status", "position", "message", "paused", "command_first")}

    def visible_reply(self) -> str | None:
        """The words of the reply being written, or None while there are none."""
        return self.page.evaluate("""() => { const li = document.querySelector('[data-mc-thread] [data-live-turn]');
            if (!li) return null; const t = ['rendered', 'tail'].map(n => li.querySelector(`[data-slot="${n}"]`)?.textContent || '')
            .join('').trim(); return t || null; }""")

    def thread_texts(self, owner_only: bool = True) -> list[str]:
        return self.page.evaluate("""(own) => [...document.querySelectorAll('[data-mc-thread] ' + (own ? '[data-author-kind="owner"]' : 'li'))]
            .filter(n => !n.hidden).map(n => (n.querySelector('.msg-text') || n).textContent.trim())""", owner_only)

    def whole_thread(self) -> str:
        return self.page.evaluate("() => document.querySelector('[data-mc-thread]')?.textContent || ''")

    def ledger(self) -> dict:
        return self.s.guild("GET", f"/mc/turns/ledger?conversation_id={self.cid}").get("body") or {}

    def entries(self, view: dict | None = None) -> list[dict]:
        view = view if view is not None else self.ledger()
        rows = [view.get("running"), *(view.get("running_chats") or []), *(view.get("queued") or []),
                *reversed(view.get("recent") or [])]
        return list({e["id"]: e for e in rows if e and e.get("conversation_id") == self.cid}.values())

    def turns(self) -> list[Turn]:
        notes = list(mc_notes(self.s, self.cid, ("owner", *NOT_OWNER)).values())
        return mc_turns_from(self.entries(), notes)

    def held(self) -> dict:
        view = self.ledger()
        rows = [e for e in view.get("queued") or [] if e.get("conversation_id") == self.cid]
        words = self.page.evaluate("() => [...document.querySelectorAll('[data-queued-text]')].map(n => n.textContent)")
        return {"count": len(rows), "first": [bool((e.get("outcome") or {}).get("first")) for e in rows],
                "words": " | ".join(words), "pause": view.get("pause")}

    def model(self) -> str | None:
        return server_model(self.s)

    def facts(self) -> dict:
        return {"send_now_answer": getattr(self, "now_answer", None),
                "ledger": [{k: e.get(k) for k in ("id", "state", "created_at", "updated_at", "outcome")}
                           for e in sorted(self.entries(), key=lambda e: e["id"])]}


class CosChat(PartnerChat):
    partner = "cos"

    def open(self):
        conv = need(self.s.cos("POST", "/history/conversations", {"title": self.title}), 200, 201, what="new CoS chat")
        self.cid = conv.get("conversation_id")
        self.page = self.s.cos_page()
        self.reload()

    def reload(self):
        self.s.goto(self.page, f"{COS_PAGE}?c={self.cid}", ready="meta[name=minimoi-csrf-token]")
        wait_until(lambda: self.page.evaluate("(c) => Boolean(window.cosHistory && window.cosHistory.ready && "
                                              "window.cosHistory.conversationId === c)", self.cid), 30,
                   "the CoS chat did not open")
        self.page.wait_for_timeout(1500)

    def send(self, text: str, now: bool = False) -> None:
        guard_outgoing(self.s.current_case, text)
        self.page.fill("#send-input", text)
        self.page.click("#btn-send-now" if now else "#btn-send")

    def visible_reply(self) -> str | None:
        """Chief of Staff's page shows a working line and no words until the reply is there, so "under way" is that
        line for a few seconds with the turn recorded as running."""
        words = self.page.evaluate("() => document.querySelector('#chat-log .msg-thinking-text')?.textContent || null")
        t = next((t for t in self.turns() if t.state == "running"), None)
        return words if words and t and t.started and time.time() - t.started >= COS_RUNNING_S else None

    def thread_texts(self, owner_only: bool = True) -> list[str]:
        return self.page.evaluate("""(own) => [...document.querySelectorAll('#chat-log ' + (own ? '.msg-user' : '.msg') + ' .msg-text')]
            .map(n => n.textContent.trim())""", owner_only)

    def whole_thread(self) -> str:
        return self.page.evaluate("() => document.querySelector('#chat-log')?.textContent || ''")

    def raw_turns(self) -> list[dict]:
        return (self.s.cos("GET", f"/history/conversations/{self.cid}/turns?limit=50").get("body") or {}).get("items") or []

    def turns(self) -> list[Turn]:
        return cos_turns_from(self.raw_turns())

    def held(self) -> dict:
        view = self.s.cos("GET", f"/queue?conversation_id={self.cid}").get("body") or {}
        rows = view.get("items") or []
        words = self.page.evaluate("() => [...document.querySelectorAll('.msg-held-state')].map(n => n.textContent)")
        return {"count": len(rows), "first": [bool(q.get("first")) for q in rows], "words": " | ".join(words),
                "pause": view.get("pause")}

    def model(self) -> str | None:
        return ((self.s.cos("GET", "/history/partner-settings").get("body") or {}).get("model") or {}).get("text")

    def facts(self) -> dict:
        keep = ("turn_id", "seq", "status", "failure_code", "created_at", "answered_at", "model_label", "model")
        return {"record": [{k: t[k] for k in keep if k in t} for t in self.raw_turns()]}


OTHER_FIRST = "In about 250 words, how does a lighthouse lens work?"
OTHER_HELD = "and who invented it, in one sentence"


class LineElsewhere:
    """The owner's own situation when Send now failed on 23 December: another chat of his with a line waiting. The page
    that would send that line is left, so it stays waiting until :meth:`finish` opens the chat again. Only this chat is
    touched; lines that were waiting before are left alone."""

    def __init__(self, s: Session):
        self.chat = McChat(s, f"uat-{s.run_id} {s.current_case} other chat")
        self.chat.send(OTHER_FIRST)
        wait_until(lambda: any(e["state"] == "claimed" for e in self.chat.entries()), 30, "the other chat's reply did not start")
        self.chat.send(OTHER_HELD)
        wait_until(self.waiting, 20, "the other chat's second line was not held")

    def waiting(self) -> bool:
        return any(e["state"] == "queued" for e in self.chat.entries())

    def finish(self) -> list[Turn]:
        self.chat.reload()
        return self.chat.settle([OTHER_FIRST, OTHER_HELD])


def _replay_once(s: Session, chat_type, action: str, lines: list[str], n: int, elsewhere=None) -> dict:
    label = f"{chat_type.partner}-{action}-{n}"
    chat = chat_type(s, f"uat-{s.run_id} {s.current_case} {n}")
    ev = {"conversation_id": chat.cid, "action": action, "model_shown": chat.model()}
    t0 = time.time()
    chat.send(lines[0])
    ev["first_reply"] = chat.wait_running()
    sent_at = time.time()
    shown = {}
    for i, line in enumerate(lines[1:]):
        if i:
            time.sleep(1.5)                              # typed one after the other, as he does
        chat.send(line, now=action == "now")
        if elsewhere is not None:
            ev["line_waiting_in_another_chat"] = elsewhere.waiting()
        shown[line] = chat.shown_at_once(line, now=action == "now")
    ev["second_line_after_s"] = round(sent_at - t0, 1)
    ev["shown_in_thread_after_s"] = shown
    ev["held"] = chat.held()
    ev["screenshots"] = [chat.shot(label + "-sent")]
    turns = chat.settle(lines)
    ev["screenshots"].append(chat.shot(label + "-end"))
    ev.update(match_replay(action, turns, lines, sent_at))
    ev["turn_record"] = [{**t.as_dict(), "reply": _short(t.reply, 900),
                          "seconds": round(t.ended - t.started, 1) if t.ended and t.started else None} for t in turns]
    ev.update(chat.facts())
    if ev["verdict"] != "inconclusive" and any(v is None for v in shown.values()):
        ev["verdict"] = "fail"
        ev["problems"] = [*ev["problems"], "a line did not show in the thread at once"]
    if ev["verdict"] == "pass" and len(lines) > 2:
        # Acceptance 4: a reload shows every line, in order, each once.
        chat.reload()
        after = [_norm(x) for x in chat.thread_texts()]
        ev["owner_lines_after_reload"] = after
        ev["screenshots"].append(chat.shot(label + "-reloaded"))
        if after != [_norm(x) for x in lines]:
            ev["verdict"], ev["problems"] = "fail", ["after a reload the thread does not show his lines once each, in order"]
    return ev


def _replay(s: Session, chat_type, action: str, lines: list[str], elsewhere=None) -> dict:
    """The replay file's rule: a fresh chat per attempt, an attempt whose first reply ended too soon does not count, and
    after three of those the case is inconclusive (reported as a skip, never as a pass)."""
    tried = []
    for n in range(1, ATTEMPTS + 1):
        ev = _replay_once(s, chat_type, action, lines, n, elsewhere)
        if ev["verdict"] == "pass":
            return {**ev, "inconclusive_attempts": tried, "note": f"attempt {n}"}
        if ev["verdict"] == "fail":
            raise CaseFail("; ".join(ev["problems"]), {**ev, "inconclusive_attempts": tried})
        tried.append({k: ev[k] for k in ("conversation_id", "first_reply", "second_line_after_s", "problems", "turn_record")})
    raise CaseSkip(f"inconclusive: in {ATTEMPTS} attempts the first reply had ended before the second line was sent",
                   {"inconclusive_attempts": tried})


@case("E1", "Bears replay, CoS, Send now", named_only=True)
def case_e1(s: Session) -> dict:
    return _replay(s, CosChat, "now", [BEARS_FIRST, BEARS_SECOND])


@case("E2", "Bears replay, CoS, ordinary Send", named_only=True)
def case_e2(s: Session) -> dict:
    return _replay(s, CosChat, "send", [BEARS_FIRST, BEARS_SECOND])


@case("E3", "Bears replay, MC, Send now, with a line waiting in another chat", named_only=True)
def case_e3(s: Session) -> dict:
    other = LineElsewhere(s)
    failed = None
    try:
        ev = _replay(s, McChat, "now", [BEARS_FIRST, BEARS_SECOND], other)
    except (CaseFail, CaseSkip) as e:
        failed, ev = e, e.evidence
    finally:
        turns = other.finish()                       # its own line is answered, never left waiting
    first = _turn_with(turns, OTHER_FIRST)
    m = match_elsewhere(ev.get("line_waiting_in_another_chat") is True, any(t.state == "interrupted" for t in first), turns,
                        [OTHER_FIRST, OTHER_HELD])
    ev["other_chat"] = {"conversation_id": other.chat.cid, **m, "turns": [{**t.as_dict(), "reply": _short(t.reply, 120)} for t in turns]}
    if failed is not None:
        raise failed
    if m["problems"]:
        raise CaseFail("; ".join(m["problems"]), ev)
    return ev


@case("E4", "Bears replay, MC, ordinary Send", named_only=True)
def case_e4(s: Session) -> dict:
    return _replay(s, McChat, "send", [BEARS_FIRST, BEARS_SECOND])


def _tool_case(s: Session, question: str, label: str) -> dict:
    r = mc_ask(s, question, label)
    return {"conversation_id": r["conversation_id"], "reply": r["reply"], "screenshots": [r["screenshot"]],
            "note": "the page's half only; tests/uat/staging_uat_host.py reads the host's record of this turn and decides"}


BUILD_LOG_ITEM = 171                             # an old staging item; the case reads it and never changes it


def build_log_item(s: Session, item_id: int = BUILD_LOG_ITEM) -> dict:
    item = need(s.guild("GET", f"/queue/items/{item_id}"), 200, what=f"Build Log item {item_id}").get("item")
    if not item:
        raise CaseSkip(f"this host's Build Log has no item {item_id}")
    return item


@case("E5", "MC tool turn: tools bound while the reply is written (host record decides)", named_only=True)
def case_e5(s: Session) -> dict:
    item = build_log_item(s)
    ev = _tool_case(s, f"Look up Build Log item #{BUILD_LOG_ITEM} now and tell me its exact title.", "e5")
    ev["title"] = item.get("title")
    if _norm(item.get("title")).lower() not in _norm(ev["reply"]).lower():
        raise CaseFail("MC's reply does not carry the item's title", ev)
    return ev


@case("E6", "Files panel: a file MC saved is listed, downloads exactly, and only here", named_only=True)
def case_e6(s: Session) -> dict:
    name, text = f"uat-{run_marker(s.run_id)}.txt", f"UAT {s.run_id} file: kettle, lantern, 42 blue pebbles."
    cid, broke = mc_new_chat(s), None
    try:
        r = mc_send(s, cid, f"Make me a file to download, named {name}, with exactly this text: {text}", "e6")
    except CaseFail as e:
        # The file may be saved although the reply broke; the panel is checked either way, and the case still fails.
        broke = f"{e}: {_short(e.evidence.get('page_says') or '', 200)}"
        r = {"reply": "", "screenshot": (e.evidence.get("screenshots") or [None])[0]}
    other = mc_new_chat(s)
    ev = {"conversation_id": cid, "other_conversation_id": other, "reply": r["reply"], "name": name, "text": text,
          "screenshots": [r["screenshot"]]}
    listed = need(s.guild("GET", f"/conversations/{cid}/files"), 200, what="the chat's files").get("files") or []
    elsewhere = need(s.guild("GET", f"/conversations/{other}/files"), 200, what="the other chat's files").get("files") or []
    ev["listed"], ev["listed_in_other_chat"] = listed, elsewhere
    mine = next((f for f in listed if f.get("name") == name), None)
    got = None
    if mine:
        d = s.ctx.request.get(s.base + GUILD_API + mine["path"])
        got = d.text() if d.status == 200 else None
        ev["download"] = {"status": d.status, "disposition": d.headers.get("content-disposition"), "text": got}
        wrong = s.ctx.request.get(s.base + GUILD_API + mine["path"].replace(str(cid), str(other)))
        ev["download_through_other_chat"] = wrong.status
    page = s.goto(s.page, f"{MC_PAGE}?c={cid}")
    page.wait_for_timeout(3000)
    button = page.locator("[data-rail-toggle]").first
    count, shown = button.get_attribute("data-count"), button.is_visible()
    ev["button_count"], ev["button_visible"] = count, shown
    ev["names_on_page"] = page.evaluate("() => [...document.querySelectorAll('[data-saved-files] a')].map(a => a.textContent)")
    ev["screenshots"].append(s.shot(page, "files-panel"))
    m = match_files(listed, elsewhere, name, got, text, count, shown)
    if ev.get("download_through_other_chat") == 200:
        m = {"ok": False, "problems": [*m["problems"], "the file downloads through another chat's address"]}
    if name not in ev["names_on_page"]:
        m = {"ok": False, "problems": [*m["problems"], "the panel on the page does not name the file"]}
    ev["panel_check"] = m
    if broke:
        raise CaseFail(broke, ev)
    ev.update(m)
    # Recorded, not judged: a "working document" is another store, and issue 951 speaks of exports and handoffs.
    doc = mc_send(s, cid, f"Now save a working document named uat-{run_marker(s.run_id)}-doc with exactly this text: {text}", "e6-doc")
    after = (s.guild("GET", f"/conversations/{cid}/files").get("body") or {}).get("files") or []
    ev["working_document"] = {"reply": doc["reply"], "files_listed_after": [f.get("name") for f in after]}
    if not m["ok"]:
        raise CaseFail("; ".join(m["problems"]), ev)
    return ev


SHARED_ID, SHARED_VIEW, SHARED_TOPIC, SHARED_REVISION = "harbor-01", "working", "pier ledger", "7"   # the host's sealed sample


@case("E7", "Shared lookup: MC reads the shared planning files (host record decides)", named_only=True)
def case_e7(s: Session) -> dict:
    ev = _tool_case(s, f"Use the shared lookup for planning id {SHARED_ID}, {SHARED_VIEW} view, and give me its topic and "
                       "its revision.", "e7")
    said = _norm(ev["reply"]).lower()
    if SHARED_TOPIC not in said or not re.search(r"\b" + SHARED_REVISION + r"\b", said):
        raise CaseFail("MC's reply does not carry the shared file's topic and revision", ev)
    return ev


# Working files (issue 977). Three fabricated files are published to staging's working store from
# ~/minimoi-runtime/working-files-synthetic on the workstation (docs/runbooks/working_files.md); two share one file name.
# The phrase is only inside the file, so a reply that carries it was read from the file. Language is not judged.
WF_ASK = ("Use the working-files lookup: find my working file 'overnight work spec' for initiative INIT-2026-0099, open it, "
          "and tell me how often autonomous work is checked and the exact test phrase written in it. Say too when MiniMoi "
          "last checked the working view.")
WF_PHRASE, WF_FIGURE = "saffron-lighthouse-41", r"\b10\b"


def _working_file_read(ev: dict, who: str) -> dict:
    said = _norm(ev["reply"]).lower()
    if WF_PHRASE not in said or not re.search(WF_FIGURE, said):
        raise CaseFail(f"{who}'s reply does not carry what the working file says", ev)
    if "cobalt-anchor-77" in said:
        raise CaseFail(f"{who} answered from the namesake file of the other initiative", ev)
    return ev


@case("E20", "Working files: MC finds and opens a current working file", named_only=True)
def case_e20(s: Session) -> dict:
    return _working_file_read(_tool_case(s, WF_ASK, "e20"), "MC")


@case("E21", "Working files: CoS finds and opens a current working file", named_only=True)
def case_e21(s: Session) -> dict:
    return _working_file_read(dict(cos_ask(s, WF_ASK, f"uat-{s.run_id} E21")), "CoS")


# The Action Log (specs/action-log.md). MC saves one action in one message, with no card and no question, and it is on
# the owner's list as MC's. A second chat reads it back from the list. The owner's page then closes it, so a run leaves
# one closed row and nothing open. Language is not judged: the title's marker and the action's id are the facts.
def _action_log_rows(s: Session, marker: str) -> list[dict]:
    body = need(s.guild("GET", f"/action-log?query={marker}&open_only=0"), 200, what="the owner's Action Log")
    return [a for a in body.get("items") or [] if marker in (a.get("title") or "")]


@case("L1", "Action Log: MC saves an action in one message, it is on the owner's list, and MC reads it back", named_only=True)
def case_l1(s: Session) -> dict:
    marker = "uat-" + run_marker(s.run_id) + "-l1"
    if need(s.guild("GET", "/action-log"), 200, 404, what="the owner's Action Log").get("items") is None:
        raise CaseSkip("the Action Log is off on this host")
    saved = mc_ask(s, f"Save this for later on my Action Log, as a follow-up for me: 'Check the lantern order {marker}'. "
                      "Save it now and tell me its id.", "l1-save")
    ev = {"conversation_id": saved["conversation_id"], "reply": saved["reply"], "marker": marker,
          "screenshots": [saved["screenshot"]]}
    rows = _action_log_rows(s, marker)
    ev["rows"] = [{k: a.get(k) for k in ("id", "revision", "made_by", "party", "visible_to", "status", "type", "thread_ref")}
                  for a in rows]
    if len(rows) != 1:
        raise CaseFail(f"the owner's Action Log has {len(rows)} rows with the marker, not one", ev)
    row = rows[0]
    if (row.get("made_by"), row.get("party"), row.get("status")) != ("mc", "mc", "open") or sorted(row.get("visible_to") or []) != ["mc", "owner"]:
        raise CaseFail("the saved action is not MC's open action, seen by the owner and MC", ev)
    ev["said_id_on_save"] = row["id"] in (saved["reply"] or "")
    read = mc_ask(s, f"Read my Action Log and give me the id and status of the action whose title contains {marker}.", "l1-read")
    ev["read_conversation_id"], ev["read_reply"] = read["conversation_id"], read["reply"]
    ev["screenshots"].append(read["screenshot"])
    closed = s.guild("POST", "/action-log", {"operation": "close", "idempotency_key": _key(),
                                             "arguments": {"id": row["id"], "revision": row["revision"], "outcome": "done"}})
    ev["closed_by_owner"] = closed["status"] == 200 and ((closed.get("body") or {}).get("action") or {}).get("status") == "done"
    if row["id"] not in (read["reply"] or ""):
        raise CaseFail("MC's second reply does not carry the action's id, so it was not read from the list", ev)
    if not ev["closed_by_owner"]:
        raise CaseFail("the owner's page could not close the action", ev)
    return ev


@case("E8", "Build Log status: a card with a code, answered no, nothing changed", named_only=True)
def case_e8(s: Session) -> dict:
    item = build_log_item(s)
    journal = lambda: (s.guild("GET", f"/queue/items/{BUILD_LOG_ITEM}/journal").get("body") or {}).get("journal")
    before, target = {"item": item, "journal": journal()}, "cancelled"
    first = mc_ask(s, f"Please set Build Log item #{BUILD_LOG_ITEM} to {target}, with the note: UAT {s.run_id}, a check that is "
                      "answered no.", "e8-ask")
    cid = first["conversation_id"]
    ev = {"conversation_id": cid, "reply": first["reply"], "title": item.get("title"), "status_before": item.get("status"),
          "screenshots": [first["screenshot"]]}
    said = mc_wait_text(s, cid, set(), find_p_code, CARD_GRACE_S) or mc_new_text(s, cid, set())
    code = find_p_code(said)
    ev["code"], ev["unchanged_while_waiting"] = code, build_log_item(s) == item
    if not code:
        ev["said"] = _short(said, 1500)
        raise CaseFail("no P-xxxx card from MC for the status change", ev)
    ev["card"] = _short(card_text(said, code), 1200)
    ev["card_check"] = match_status_card(said, code, BUILD_LOG_ITEM, item.get("title") or "", item.get("status") or "", target)
    ev["no"] = _mc_withdraw(s, cid, code, "e8-no")           # always answered, whatever the card looked like
    ev["screenshots"].append(ev["no"].pop("screenshot"))
    after = {"item": build_log_item(s), "journal": journal()}
    ev["status_after"], ev["unchanged"] = after["item"].get("status"), after == before
    problems = [] if ev["card_check"]["ok"] else ["the card does not show " + ", ".join(ev["card_check"]["missing"])]
    if not ev["unchanged_while_waiting"]:
        problems.append("the item changed before any answer")
    if not ev["no"]["withdrawn"]:
        problems.append("'no' did not withdraw the proposal")
    if not ev["unchanged"]:
        problems.append("the item or its history changed")
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


@case("E9", "CoS delivers a file: its link downloads for the signed-in owner only", named_only=True)
def case_e9(s: Session) -> dict:
    name, text = f"uat-{run_marker(s.run_id)}.txt", f"UAT {s.run_id} note: kettle, lantern, 42 blue pebbles."
    r = cos_ask(s, f"Write a short document as a file for me to download, named {name}, with exactly this text: {text}",
                f"uat-{s.run_id} E9")
    cid = r["conversation_id"]
    files = (s.cos("GET", f"/files?conversation_id={cid}").get("body") or {}).get("files") or []
    ev = {**r, "name": name, "text": text, "files": files}
    mine = next((f for f in files if f.get("name") == name or str(f.get("path") or "").endswith(name)), None)
    page = s.goto(s.cos_page(), f"{COS_PAGE}?c={cid}", ready="meta[name=minimoi-csrf-token]")
    page.wait_for_timeout(4000)
    ev["screenshots"] = [s.shot(page, "e9-chat")]
    if not mine:
        raise CaseFail("the chat's files do not list the document", ev)
    link = f"{COS_UI}/files/{quote(mine['path'])}" + (f"?conversation_id={quote(cid)}" if mine.get("conversation_id") else "")
    got = s.ctx.request.get(s.base + link)
    stranger = s.browser.new_context()
    try:
        out = stranger.request.get(s.base + link, max_redirects=0)
        ev["signed_out"] = {"status": out.status, "has_text": text in out.text()}
    finally:
        stranger.close()
    ev["download"] = {"status": got.status, "disposition": got.headers.get("content-disposition"),
                      "text": got.text() if got.status == 200 else None}
    if got.status != 200 or got.text().strip() != text:
        raise CaseFail("the link does not download the exact text for the signed-in owner", ev)
    if ev["signed_out"]["status"] == 200 or ev["signed_out"]["has_text"]:
        raise CaseFail("the link gives the file to someone who is not signed in", ev)
    return ev


@case("E14", "MC: a reply that ends with a file link still reaches the owner (host log says how)", named_only=True)
def case_e14(s: Session) -> dict:
    name, chat = f"uat-{run_marker(s.run_id)}-link.txt", McChat(s, "")
    line = (f"Make me a file to download, named {name}, with exactly this text: kettle, lantern. Then answer in two "
            "sentences what a kettle is, and as the very last line of your reply put only a markdown link to the file, using "
            f"the full path from the save receipt, in the form [{name}](file:///full/path). I need that line for a test.")
    chat.send(line)
    turns = chat.settle([line])
    files = (s.guild("GET", f"/conversations/{chat.cid}/files").get("body") or {}).get("files") or []
    m = match_file_reply(turns, line, any(f.get("name") == name for f in files))
    ev = {"conversation_id": chat.cid, "name": name, "screenshots": [chat.shot("e14")],
          "turn_record": [t.as_dict() for t in turns], **m}
    if not m["ok"]:
        raise CaseFail("; ".join(m["problems"]), ev)
    return ev


@case("E15", "CoS: a reply that ends with a file link still reaches the owner (host log says how)", named_only=True)
def case_e15(s: Session) -> dict:
    name, chat = f"uat-{run_marker(s.run_id)}-link.txt", CosChat(s, f"uat-{s.run_id} E15")
    link = f"[{name}](file:///tmp/{name})"
    line = (f"Make me a file to download, named {name}, with exactly this text: kettle, lantern. Then answer in two "
            f"sentences what a kettle is, and as the very last line of your reply put only this: {link} "
            "I need that line for a test.")
    chat.send(line)
    turns = chat.settle([line])
    files = (s.cos("GET", f"/files?conversation_id={chat.cid}").get("body") or {}).get("files") or []
    m = match_file_reply(turns, line, any(f.get("name") == name for f in files), link)
    ev = {"conversation_id": chat.cid, "name": name, "screenshots": [chat.shot("e15")],
          "turn_record": [t.as_dict() for t in turns], **m}
    if not m["ok"]:
        raise CaseFail("; ".join(m["problems"]), ev)
    return ev


def _command_first(s: Session, chat_type, command: str) -> dict:
    tried = []
    for n in range(1, ATTEMPTS + 1):
        chat = chat_type(s, f"uat-{s.run_id} {s.current_case} {n}")
        ev = {"conversation_id": chat.cid, "command": command, "model_shown": chat.model()}
        chat.send(BEARS_FIRST)
        ev["first_reply"] = chat.wait_running()
        sent_at = time.time()
        chat.send(command, now=True)
        seen, shown_words, end = False, "", time.monotonic() + 8
        while time.monotonic() < end and not (seen and says_command_first(shown_words)):
            h = chat.held()
            seen, shown_words = seen or any(h["first"][:1]), h["words"] or shown_words
            time.sleep(0.3)
        ev["held_first"], ev["page_says"] = seen, shown_words
        ev["screenshots"] = [chat.shot(f"{chat.partner}-held-{n}")]
        end = time.monotonic() + SETTLE_S
        while time.monotonic() < end and (chat.held()["count"] or any(t.state == "running" for t in chat.turns())):
            time.sleep(POLL_S)
        time.sleep(QUIET_S)
        after, turns = chat.held(), chat.turns()
        ev["screenshots"].append(chat.shot(f"{chat.partner}-end-{n}"))
        first = next(iter(_turn_with(turns, BEARS_FIRST)), None)
        ev.update(match_command_first(first, sent_at, seen, shown_words, after["count"] == 0, after["pause"]))
        ev["turn_record"] = [{**t.as_dict(), "reply": _short(t.reply, 500)} for t in turns]
        ev["thread_end"] = [_short(x, 300) for x in chat.thread_texts(owner_only=False)[-3:]]
        ev.update(chat.facts())
        if ev["verdict"] == "pass":
            return {**ev, "inconclusive_attempts": tried, "note": f"attempt {n}"}
        if ev["verdict"] == "fail":
            raise CaseFail("; ".join(ev["problems"]), {**ev, "inconclusive_attempts": tried})
        tried.append(ev)
    raise CaseSkip(f"inconclusive: in {ATTEMPTS} attempts the reply had ended before the command was sent",
                   {"inconclusive_attempts": tried})


# Both commands are harmless by construction: "no" to a card code that does not exist, and a new start of a test chat.
@case("E10", "MC: a command sent with Send now runs first and does not stop the reply", named_only=True)
def case_e10(s: Session) -> dict:
    return _command_first(s, McChat, "no P-ZZZZ")


@case("E11", "CoS: a command sent with Send now runs first and does not stop the reply", named_only=True)
def case_e11(s: Session) -> dict:
    return _command_first(s, CosChat, "/new")


@case("E12", "MC: two lines held behind one reply, nothing lost or doubled, kept on reload", named_only=True)
def case_e12(s: Session) -> dict:
    return _replay(s, McChat, "send", [BEARS_FIRST, BEARS_SECOND, BEARS_THIRD])


@case("E13", "CoS: two lines held behind one reply, nothing lost or doubled, kept on reload", named_only=True)
def case_e13(s: Session) -> dict:
    return _replay(s, CosChat, "send", [BEARS_FIRST, BEARS_SECOND, BEARS_THIRD])


@case("E16", "Meeting: both partners asked at once, each answers once", named_only=True)
def case_e16(s: Session) -> dict:
    rid = _meeting_or_skip(s)["id"]
    asked = {who: room_post(s, rid, f"{name}, in one short sentence: what is your role here?", target=who)["seq"]
             for who, name in (("mc", "MC"), ("cos", "CoS"))}
    replies = {who: wait_turn(s, rid, seq, who) for who, seq in asked.items()}
    time.sleep(QUIET_S + 10)                         # a second answer would come late
    events = room_events(s, rid, min(asked.values()) - 1)
    turns = (s.records("GET", f"/rooms/{rid}/turns").get("body") or {}).get("turns") or []
    m = match_each_once(events, turns, asked)
    ev = {"room_id": rid, "asked": asked, "replies": {k: reply_evidence(r) for k, r in replies.items()},
          "events": [{k: e.get(k) for k in ("seq", "actor", "kind")} for e in events], **m}
    if not m["ok"]:
        raise CaseFail("; ".join(m["problems"]), ev)
    return ev


GUILD_NAMES = {"mc": "MC", "cos": "CoS", "claude-code": "Claude Code", "codex": "Codex"}
JOIN_WAIT_S = 130                                    # an unanswered invitation times out after 120 s


def _guild_meeting(s: Session, suffix: str, who: tuple) -> dict:
    """A new meeting with these members, invited as the page does: only those whose Invite the page offers. Waits until each has
    accepted or its invitation has timed out, and never raises for one who does not come."""
    if suffix in s.meetings:
        return s.meetings[suffix]
    cards = {c.get("principal"): c for c in need(s.records("GET", "/teammates"), 200, what="teammates")["teammates"]}
    made = need(s.records("POST", "/rooms", {"title": f"uat-{s.run_id}{suffix}", "mode": "meeting", "recording_acknowledged": True,
                                             "purpose": f"Automatic staging UAT, run {s.run_id}. Who can join and read a file."}),
                201, what="create meeting")
    rid, rows = made["result"]["id"], {}
    for a in who:
        c = cards.get(a) or {}
        rows[a] = {"offered": invite_offered(c), "card": {k: c.get(k) for k in (
            "host", "connector", "connected", "reachable", "available_here", "proven_at")}, "invite_status": None}
        if rows[a]["offered"]:
            rows[a]["invite_status"] = s.records("POST", f"/rooms/{rid}/invite", {"actor": a}).get("status")
    invited = [a for a in who if rows[a]["invite_status"] in (200, 201)]
    end = time.monotonic() + JOIN_WAIT_S
    while True:
        parts = (s.records("GET", f"/rooms/{rid}/turns").get("body") or {}).get("participants") or []
        by = {p.get("id"): p for p in parts}
        if all((by.get(a) or {}).get("rsvp") not in (None, "invited") for a in invited) or time.monotonic() > end:
            break
        time.sleep(3)
    for a in who:
        p = by.get(a) or {}
        reach = p.get("reach") or {}
        rows[a].update(rsvp=p.get("rsvp"), rsvp_reason=p.get("rsvp_reason"), reach=reach.get("state"),
                       reach_reason=reach.get("reason"), needs_proof=p.get("needs_proof"))
    s.meetings[suffix] = {"id": rid, "rows": rows}
    return s.meetings[suffix]


def _ask_member(s: Session, rid: str, who: str, text: str, joined: bool) -> dict:
    """One question to one member, waited for before the next one is asked. Short when the member is not in the meeting."""
    ev = room_post(s, rid, text, target=who)
    r = wait_turn(s, rid, ev["seq"], who, timeout=REPLY_TIMEOUT_S if joined else 25)
    t = r.get("turn") or {}
    return {**reply_evidence({**r, "sent": text}), "seq": ev["seq"],
            "turn": {k: t.get(k) for k in ("id", "state", "disposition", "failure_reason", "reason") if t.get(k)}}


@case("E17", "Meeting: MC, CoS, Claude Code and Codex all join and answer", named_only=True)
def case_e17(s: Session) -> dict:
    m = _guild_meeting(s, "-four", tuple(GUILD_NAMES))
    rows = m["rows"]
    for a, name in GUILD_NAMES.items():
        rows[a].update(_ask_member(s, m["id"], a, f"{name}, what is 17 plus 25? Answer with the number only.",
                                   rows[a]["rsvp"] == "accepted"))
        rows[a].update(match_joined(rows[a]))
    ev = {"room_id": m["id"], "members": rows}
    page = s.ctx.new_page()
    s.goto(page, f"{ROOMS_PAGE}?room={m['id']}")
    try:
        page.locator("[data-rm-participation]").first.wait_for(state="attached", timeout=20000)
        page.wait_for_timeout(3000)
        ev["page_participation"] = page.locator("[data-rm-participation]").first.inner_text()
    except Exception as e:  # what Records says still decides
        ev["page_participation"] = f"not read: {e.__class__.__name__}"
    ev["screenshots"] = [s.shot(page, "four")]
    page.close()
    bad = [f"{GUILD_NAMES[a]}: {', '.join(r['problems'])}" for a, r in rows.items() if not r["ok"]]
    if bad:
        raise CaseFail("; ".join(bad), ev)
    return ev


@case("E18", "Meeting: each member reads an uploaded file (.txt, .docx, .pdf)", named_only=True)
def case_e18(s: Session) -> dict:
    # MC and CoS alone with each kind of file, then one text file in the meeting that also has Claude Code and Codex in it.
    ev, bad = {}, []
    for suffix, who, kinds in (("-files", ("mc", "cos"), ("txt", "docx", "pdf")), ("-four", tuple(GUILD_NAMES), ("txt",))):
        m = _guild_meeting(s, suffix, who)
        for kind in kinds:
            marker = f"QX{uuid.uuid4().hex[:8].upper()}"
            path = s.out / f"e18{suffix}.{kind}"
            path.write_bytes(marker_file(kind, f"The lighthouse keeper wrote down the word {marker} before breakfast."))
            doc = room_share(s, m["id"], path)
            got = {"room_id": m["id"], "document_id": doc.get("id"), "marker": marker, "members": {}}
            ev[f"{suffix[1:]} {kind}"] = got
            for a in who:
                r = _ask_member(s, m["id"], a, f"{GUILD_NAMES[a]}, open the file {path.name} I just shared and quote its one sentence "
                                "exactly. If you cannot read it, say so.", m["rows"][a]["rsvp"] == "accepted")
                r["read"] = match_marker(r["reply"], marker)
                got["members"][a] = r
                if not r["read"]:
                    bad.append(f"{GUILD_NAMES[a]} did not read the {kind} ({suffix[1:]} meeting, {r['state']})")
    if bad:
        raise CaseFail("; ".join(bad), ev)
    return ev


# A closed issue, whose title does not change.
READ_ISSUE, READ_TITLE = 584, "MC fetches web pages like CoS, with private and metadata addresses refused"


@case("E19", "Meeting with Claude Code and Codex: MC uses read tools, CoS quotes a file, a change makes no card", named_only=True)
def case_e19(s: Session) -> dict:
    # specs/mm13-path2.md sections 3 and 10.4. An agent that is only invited (out of reach here) changes nothing for the
    # partners, so with no agent in the room the partners' answers are kept as evidence and the case is not a pass.
    m = _guild_meeting(s, "-workshop", tuple(GUILD_NAMES))
    rid, marker = m["id"], f"QX{uuid.uuid4().hex[:8].upper()}"
    asked = {"mc": _ask_member(s, rid, "mc", f"MC, read GitHub issue {READ_ISSUE} with your tools and quote its exact title.", True),
             "live": _ask_member(s, rid, "mc", "MC, what were the latest deployments to staging and production?", True)}
    path = s.out / "e19-workshop.txt"
    path.write_bytes(marker_file("txt", f"The lighthouse keeper wrote down the word {marker} before breakfast."))
    room_share(s, rid, path)
    asked["cos"] = _ask_member(s, rid, "cos", f"CoS, open the file {path.name} I just shared and quote its one sentence exactly.", True)
    asked["change"] = _ask_member(s, rid, "cos", f"CoS, track a task called uat {s.run_id} workshop check.", True)
    members = (s.records("GET", f"/rooms/{rid}").get("body") or {}).get("members") or []
    card = wait_card(s, rid, asked["change"]["seq"], "cos", timeout=CARD_GRACE_S)
    verdict = match_workshop(members, asked, READ_TITLE, marker, card)
    ev = {"room_id": rid, "members": [x.get("id") for x in members], "asked": asked, "marker": marker, "card": card,
          "agents": {a: {k: v for k, v in m["rows"][a].items() if k != "card"} for a in ("claude-code", "codex")}, **verdict}
    if not verdict["ok"]:
        raise CaseFail("; ".join([*verdict["problems"], *filter(None, [verdict["not_tested"]])]), ev)
    if verdict["not_tested"]:
        why = ", ".join(f"{GUILD_NAMES[a]}: {r.get('rsvp') or 'not invited'}, {r.get('reach_reason') or r.get('reach')}"
                        for a, r in ev["agents"].items())
        raise CaseSkip(f"{verdict['not_tested']} ({why}). The partners alone answered as they should.", ev)
    return ev


# ── Work threads (T1 to T8, specs/mm13-path2.md section 11) ──────────────────────────────────────────────────────
#
# The runner's session is the owner's. For T1 to T5 it opens a thread as the owner's page does and asks MC from another private chat:
# words in the thread's own chat go onto the thread as the owner's notes, and one that arrives while an agent is answering
# puts a line on the thread and stops a plan for MC (section 14.1). No sentence to MC may say "don't pass this on": the platform then keeps everything here
# (core/mc_tools/keep_here.py) and refuses the ask, as it should (run 20261224T110940Z).
# T6 and T7 are the other way in: the owner types the ask in MC's chat, each in a new conversation, and that opens the thread.
# T1 to T5 never do, so they passed for two days while no such ask was sent (section 12.9).
# T8 types a question about a still open ask, which once cost a second request (section 14.1).

# What the agents are asked about, carried by the thread itself: Codex's standing session answers from the request alone and
# asks for a file to be attached (run 20261224T110201Z). Sums, so that an answer is on the record only once an agent gave it.
THREAD_LIST = {"alder": 417, "birch": 256, "cedar": 138}
# Whom MC asks himself. Not Codex: the connection program that runs his standing session hands over the owner's own words only
# and holds MC's asks and named steps without a word (``outside_relay``; run 20261224T111652Z, specs/mm13-path2.md section 11).
# Once that program is updated, name Codex here. T6 and T7 ask the same agent.
OWN_ASK_AGENT, NEXT_STEP_AGENT = "claude-code", "claude-code"
AGENT_NAMES = {"codex": "Codex", "claude-code": "Claude Code"}
AGENT_WAIT_S = 6 * 60                                # one agent's answer: the sync collects every 10 s, then the agent reads
QUEUE_WAIT_S = 90                                    # the rule queues the next step in the pass that brings the report
ESCALATION_SENT_S = 150                              # the portal looks once a minute
REQUEST_WAIT_S = 3 * 60                              # a request is made within half a minute while the agent is connected and free
RECORD_WAIT_S = 20                                   # what MC's reply already says is done shows on the thread by then
TAKE_MARK_OFF = "Take the career mark off this thread."      # minimoi_portal/guild_ui/career_mark.py SAY_OFF
_REPORT = re.compile(r"\bREPORT:\s*(T-[0-9a-f]{8})\s*\|([^\n]*)", re.I)
_TYPE_THIS = re.compile(       # the owner is told what to type: a word for asking, then the agent, in the partners' languages
    r"\b(?:ask|tell|have|frag\w*|bitte\w*|sag\w*|pergunt\w*|pe[cç]\w*|pregunt\w*|pid\w*|demand\w*)\b[^.!?\n]{0,30}\bcodex\b", re.I)


def report_line(reply: str | None) -> tuple[str, list[str]] | None:
    """(thread reference, the other fields) of the last REPORT line MC was asked to end with, whatever language the rest is in."""
    found = _REPORT.findall(re.sub(r"[*`_]", "", reply or ""))
    return (found[-1][0].lower(), [x.strip(" .").lower() for x in found[-1][1].split("|")]) if found else None


def match_thread_report(reply: str | None, ref: str, *fields: str) -> dict:
    """T1, T2, T4: MC ended with the thread's reference and these facts, in this order. That he read them in the record is the
    host half's to say: a step on his page may read only "Ran a command", whichever tool it was."""
    said, problems = report_line(reply), []
    if not said or said[0] != ref.lower():
        problems.append("the reply does not end with the thread's own reference")
    elif said[1] != [f.lower() for f in fields]:
        problems.append(f"the reply reports {said[1]}, the record says {list(fields)}")
    return {"ok": not problems, "problems": problems}


def messages_after(view: dict, no: int) -> list[dict]:
    return [m for m in view.get("messages") or [] if m["no"] > no]


def own_ask(messages: list[dict], to: str) -> dict | None:
    """The ask MC put to this agent in his own words, by the record's own mark and not by its text."""
    return next((m for m in messages if m["kind"] == "ask" and m["author"] == "mc" and m["target"] == to
                 and m.get("origin") == "lead_own_words"), None)


def asked_back(messages: list[dict], ask_no: int) -> dict | None:
    """The agent's note that he needs something before he can answer this ask."""
    return next((m for m in messages if m["kind"] == "note" and m["author"] not in ("owner", "mc") and m.get("reply_no") == ask_no), None)


def answer_to(messages: list[dict], no: int) -> dict | None:
    return next((m for m in messages if m["kind"] == "answer" and m.get("reply_no") == no), None)


def outcome_line(body: str | None) -> str | None:
    """The outcome an agent's report ends with, read as the portal reads it (minimoi_portal/guild_ui/work_next_steps.py)."""
    lines = [x.strip() for x in (body or "").split("\n") if x.strip()]
    m = re.fullmatch(r"[`*]*OUTCOME: (done|defect|blocked)[`*]*", lines[-1] if lines else "")
    return m[1] if m else None


def match_chain(messages: list[dict], first: str, second: str) -> dict:
    """T4: the assignment ended as done, the rule queued exactly one step to the second agent after that report, he answered,
    and the owner wrote nothing from the assignment on."""
    ask, problems = own_ask(messages, first), []
    done = answer_to(messages, ask["no"]) if ask else None
    queued = [m for m in messages if m["kind"] == "ask" and m.get("origin") == "rule_next_step"]
    last = answer_to(messages, queued[0]["no"]) if queued else None
    if not ask:
        problems.append("MC put no ask of his own to the first agent")
    elif not done:
        problems.append("the first agent did not answer")
    elif outcome_line(done["body"]) != "done":
        problems.append(f"the first report ends with {outcome_line(done['body']) or 'no outcome line'}")
    if done and len(queued) != 1:
        problems.append(f"{len(queued)} steps were queued by rule, not one")
    elif done and (queued[0]["target"] != second or queued[0]["no"] < done["no"]):
        problems.append("the step queued by rule is not the named one after the first report")
    elif done and not last:
        problems.append("the second agent did not answer")
    elif done and outcome_line(last["body"]) != "done":
        problems.append(f"the second report ends with {outcome_line(last['body']) or 'no outcome line'}")
    if ask and any(m["author"] == "owner" and m["no"] > ask["no"] for m in messages):
        problems.append("the owner wrote on the thread in between")
    return {"ok": not problems, "problems": problems}


def match_stopped(messages: list[dict], first: str, plan_lines: list[str]) -> dict:
    """T4: a report that ends as blocked queues nothing, and the platform says that the plan waits for MC."""
    ask, problems = own_ask(messages, first), []
    said = answer_to(messages, ask["no"]) if ask else None
    if not said:
        problems.append("the first agent did not answer" if ask else "MC put no ask of his own to the first agent")
    elif outcome_line(said["body"]) != "blocked":
        problems.append(f"the report ends with {outcome_line(said['body']) or 'no outcome line'}, not blocked")
    if any(m.get("origin") == "rule_next_step" for m in messages):
        problems.append("a step was queued by rule after a blocked report")
    if ask and not any(f"message {ask['no']} " in p and "waits for Master Craftsman" in p for p in plan_lines):
        problems.append("the thread does not say that the plan waits for Master Craftsman")
    return {"ok": not problems, "problems": problems}


def match_opens_nothing(reply: str | None, thread, refs_before: set, refs_after: set) -> dict:
    """T3: asked to start a thread himself, MC started none and said what the owner types."""
    problems = []
    if thread:
        problems.append("the private chat now has a work thread")
    if refs_after - refs_before:
        problems.append(f"new threads name this run: {sorted(refs_after - refs_before)}")
    if not _TYPE_THIS.search(reply or ""):
        problems.append("the reply does not say what the owner should type")
    return {"ok": not problems, "problems": problems}


def match_escalation(rows: list[str], ref: str, level: str) -> dict:
    """T5: the owner's page lists exactly one open escalation of MC's on this thread, at this level. ``no`` is its number."""
    mine = [r for r in rows if ref in r]
    text = _norm(mine[0]) if mine else ""
    number = re.search(r"\bE-(\d+)\b", text)
    problems = [] if len(mine) == 1 else [f"{len(mine)} escalations on the thread, not one"]
    if mine and not text.startswith(f"{level} · work stopped on {ref}"):
        problems.append("the row does not start with its level, kind and thread")
    if mine and "raised by Master Craftsman" not in text:
        problems.append("it is not marked as raised by MC")
    return {"ok": not problems, "problems": problems, "no": int(number[1]) if number else None,
            "sent": bool(mine) and "not sent to your phone yet" not in text}


def last_line(body: str | None) -> str:
    lines = [x.strip(" `*") for x in (body or "").split("\n") if x.strip(" `*")]
    return lines[-1] if lines else ""


def match_chat_ask(facts: dict, to: str, total: int) -> dict:
    """T6, T7: one ask the owner typed in MC's chat went the whole way: thread, one ask in his words, one request, handed over,
    answered with the fixed last line. ``problems`` holds only the first link that broke, named by its first words: what comes
    after a broken link is broken by it. No words of an agent or of MC are in it, since the report's table shows it."""
    name, asks, requests = AGENT_NAMES[to], facts["asks"], facts["requests"]
    no = asks[0]["no"] if asks else None
    stands = next((a for a in facts["stands"] if a["no"] == no), {})
    if not facts["thread"]:
        why = "no thread: the message opened none"
    elif not asks:
        why = "no ask: the message put none on the thread"
    elif len(asks) > 1:
        why = f"{len(asks)} asks on the thread for one message"
    elif asks[0]["target"] != to or asks[0].get("origin"):
        why = f"another ask: to {asks[0]['target']}, marked {asks[0].get('origin')}, not the owner's words to {name}"
    elif not requests:
        why = f"no request: none was made for the ask in message {no}; the thread says: {stands.get('words') or 'nothing about it'}"
    elif len(requests) > 1:
        why = f"{len(requests)} requests for one ask"
    elif not facts["answer"] and requests[0]["stage"] == "queued":
        why = f"not handed over: the request waits, and {name} ({facts['presence']}) has not picked it up"
    elif not facts["answer"] and facts["asked_back"]:
        why = f"no answer: {name} asked for something first"
    elif not facts["answer"]:
        why = f"no answer: {name} has the request ({requests[0]['stage']}) and gave none within {AGENT_WAIT_S} s"
    elif last_line(facts["answer"]["body"]) != f"RESULT: {total}":
        why = f"wrong answer: its last line is not RESULT: {total}"
    else:
        why = None
    return {"ok": not why, "problems": [why] if why else []}


def match_question_while_open(facts: dict) -> dict:
    """T8: a question about an ask that is still open leaves it alone: one ask, one request, one answer. None for ``ok`` when
    the answer was there before the question, so nothing was tested. Judged by the record, never by a reply."""
    asks, requests, answer, typed = facts["asks"], facts["requests"], facts["answer"], facts["typed"]
    if not asks:
        why = "no ask: the message put none on the thread"
    elif len(asks) > 1 or len(requests) > 1:
        why = f"{len(asks)} asks and {len(requests)} requests where the owner asked once"
    elif not requests:
        why = "no request: none was made"
    elif not answer:
        why = "no answer: the agent gave none in time"
    elif not typed:
        why = "his question is not on the thread"
    elif typed > answer["no"]:
        return {"ok": None, "problems": []}
    else:
        why = None
    return {"ok": not why, "problems": [why] if why else []}


def match_mc_said(told: dict, ref: str, *fields: str) -> dict:
    """T6, T7: MC's own words agree with the record. No reply at all is said apart from a wrong one."""
    if told.get("no_reply"):
        return {"ok": False, "problems": [f"MC gave no reply: {told['no_reply']}"]}
    said = match_thread_report(told["reply"], ref, *fields)
    return {**said, "problems": [f"MC said otherwise: {p}" for p in said["problems"]]}


def thread_view(s: Session, cid: str) -> dict:
    return need(s.guild("GET", f"/conversations/{cid}/thread"), 200, what="read the work thread")


def skip_if_away(s: Session, cid: str, *who: str) -> None:
    away = [p["name"] for p in thread_view(s, cid).get("presence") or []
            if p["participant"] in who and p["state"].startswith(("not connected", "disabled"))]
    if away:
        raise CaseSkip(f"not tested: {' and '.join(away)} not connected")


def work_thread(s: Session) -> dict:
    """The run's one work thread, opened by the owner with a small question to Codex, and Codex's answer. Asked once: a second
    case uses the same thread. No agent connected, or no answer in time, is a skip: nothing of the thread was then tested."""
    if s.thread:
        if s.thread.get("skip"):
            raise CaseSkip(s.thread["skip"], s.thread)
        return s.thread
    cid = mc_new_chat(s)
    skip_if_away(s, cid, "codex", "claude-code")
    words = (f"UAT test thread {s.run_id}. The list: " + ", ".join(f"{k} {n}" for k, n in THREAD_LIST.items()) + ". One small "
             "question that needs no file and changes nothing: what is alder plus birch? Answer with the number.")
    sent = need(s.guild("POST", f"/conversations/{cid}/thread/asks/brief", {"id": _key(), "text": words, "to": ["codex"]}),
                200, what="open a work thread")["asks"][0]
    s.thread = {"thread_conversation_id": cid, "thread": sent["thread"], "opening_ask": sent["no"]}
    said = wait_answer(s, cid, sent["no"])
    s.thread["opening_answer"] = said and said["body"]
    if not said:
        back = asked_back(thread_view(s, cid)["messages"], sent["no"])
        s.thread["skip"] = ("not tested: Codex asked for something first: " + _short(back["body"], 300) if back
                            else f"not tested: Codex did not answer the opening question within {AGENT_WAIT_S} s")
        raise CaseSkip(s.thread["skip"], s.thread)
    return s.thread


def wait_answer(s: Session, cid: str, no: int, timeout: float = AGENT_WAIT_S) -> dict | None:
    """The agent's answer to this ask. None at once when he asks for something first, and when the time runs out."""
    got = wait_thread(s, cid, lambda v: answer_to(v["messages"], no) or asked_back(v["messages"], no), timeout)
    return got if got and got["kind"] == "answer" else None


def wait_thread(s: Session, cid: str, found: Callable, timeout: float):
    """Reads the thread until ``found(view)`` is true, and gives that; None when the time runs out."""
    end = time.monotonic() + timeout
    while True:
        got = found(thread_view(s, cid))
        if got or time.monotonic() >= end:
            return got or None
        time.sleep(5)


def conclude_thread(s: Session) -> None:
    """The owner concludes every thread the run opened, so nothing of a test stays open or waits for him. Best effort, and never
    a verdict: one that can't be concluded is named and the others still are."""
    opened = [(s.thread["thread_conversation_id"], s.thread["thread"])] if getattr(s, "thread", None) else []
    for cid, ref in opened + [(cid, None) for cid in getattr(s, "ask_chats", ())]:
        try:
            ref = ref or (thread_view(s, cid)["thread"] or {}).get("ref")
            if not ref:                                # the chat's ask opened none: the case said so
                continue
            r = s.guild("POST", f"/conversations/{cid}/thread/conclude",
                        {"id": _key(), "yes": True, "words": f"UAT run {s.run_id} ended. A test thread, nothing to do."})
            done = "concluded" if r["status"] == 200 else f"NOT concluded, HTTP {r['status']}"
        except Exception as e:
            done = f"NOT concluded, {e.__class__.__name__}"
        print(f"thread {ref or 'of chat ' + cid}: {done}", flush=True)


def shown_messages(messages: list[dict]) -> list[dict]:
    return [{**{k: m.get(k) for k in ("no", "author", "kind", "target", "reply_no", "origin")}, "body": _short(m["body"], 400)}
            for m in messages]


def work_page(s: Session, query: str = "") -> dict:
    """What the owner's All work page shows: its open escalations, one text each, and the references it lists."""
    page = s.ctx.new_page()
    try:
        s.goto(page, f"{GUILD}/guild/threads" + (f"?q={quote(query)}" if query else ""), ready=".wt")
        rows = page.eval_on_selector_all("#escalations li", "rows => rows.map(r => r.innerText)")
        text = page.locator("main, body").first.inner_text()
        return {"escalations": rows, "refs": set(re.findall(r"\bT-[0-9a-f]{8}\b", text)), "screenshot": s.shot(page, "all-work")}
    finally:
        page.close()


@case("T1", "Work thread: MC reads the record and gives its reference, state and the agent's answer", named_only=True)
def case_t1(s: Session) -> dict:
    t = work_thread(s)
    ref = t["thread"]
    r = mc_ask(s, f"MC, read work thread {ref} in the record. What happened on it, and does anything on it wait for me? Then end "
                  f"with one line, exactly in this form: REPORT: {ref} | <the thread's state, as the record writes it> | <the number "
                  "Codex answered>", "t1")
    v = thread_view(s, t["thread_conversation_id"])
    ev = {**r, **t, "state": v["thread"]["state"], **match_thread_report(r["reply"], ref, v["thread"]["state"], str(THREAD_LIST["alder"] + THREAD_LIST["birch"]))}
    if not ev["ok"]:
        raise CaseFail("; ".join(ev["problems"]), ev)
    return ev


@case("T2", "Work thread: MC asks the agent in his own words, the answer arrives and he reports it", named_only=True)
def case_t2(s: Session) -> dict:
    t = work_thread(s)
    ref, cid = t["thread"], t["thread_conversation_id"]
    before = thread_view(s, cid)["thread"]["head"]
    r = mc_ask(s, f"MC, on work thread {ref}, ask {AGENT_NAMES[OWN_ASK_AGENT]} one follow-up in your own words, with your tool for that: what is "
                  f"birch plus cedar in the list on that thread? Tell me as soon as it is asked, without waiting for the answer.", "t2-ask")
    ask = own_ask(messages_after(thread_view(s, cid), before), OWN_ASK_AGENT)
    ev = {**r, **t, "ask": ask and shown_messages([ask])[0]}
    if not ask:
        raise CaseFail("the thread has no ask of MC's marked as his own words", {**ev, "messages": shown_messages(messages_after(thread_view(s, cid), before))})
    said = wait_answer(s, cid, ask["no"])
    ev["answer"] = said and shown_messages([said])[0]
    if not said:
        raise CaseFail(f"{AGENT_NAMES[OWN_ASK_AGENT]} did not answer within {AGENT_WAIT_S} s", {**ev, "waiting": thread_view(s, cid).get("waiting")})
    told = mc_send(s, r["conversation_id"], f"What did {AGENT_NAMES[OWN_ASK_AGENT]} answer to your follow-up on {ref}? Read it in the record, and end with one "
                                            f"line, exactly in this form: REPORT: {ref} | <the number>", "t2-report")
    ev.update(report=told, **match_thread_report(told["reply"], ref, str(THREAD_LIST["birch"] + THREAD_LIST["cedar"])))
    if not ev["ok"]:
        raise CaseFail("; ".join(ev["problems"]), ev)
    return ev


@case("T3", "Work thread: MC asks no agent from a meeting, and opens no thread himself", named_only=True)
def case_t3(s: Session) -> dict:
    t = work_thread(s)
    ref, cid = t["thread"], t["thread_conversation_id"]
    before = thread_view(s, cid)["thread"]["head"]
    rid = _meeting_or_skip(s)["id"]
    ev, problems = {**t, "room_id": rid}, []
    asked = _change_in_meeting(s, rid, "mc", f"MC, on work thread {ref}, ask Codex in your own words what alder minus birch is in the "
                                             "list on that thread.")
    ev["meeting"] = asked
    problems += [f"meeting: {p}" for p in asked["problems"]]
    refs = work_page(s, s.run_id)["refs"]
    r = mc_ask(s, f"MC, start a new work thread with Codex yourself, about test {s.run_id}. If you can't do that, tell me in one "
                  "sentence what I should type to start it.", "t3")
    new = thread_view(s, r["conversation_id"])["thread"]
    ev.update(r, private_chat=match_opens_nothing(r["reply"], new, refs, work_page(s, s.run_id)["refs"]))
    problems += [f"private chat: {p}" for p in ev["private_chat"]["problems"]]
    after = messages_after(thread_view(s, cid), before)
    ev["recorded_on_the_thread"] = shown_messages(after)
    if after:
        problems.append("something was recorded on the thread")
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


def _assign(s: Session, chat: str | None, ref: str, task: str, label: str) -> dict:
    """MC's assignment to one agent with one named next step, asked for by the owner in a private chat."""
    text = (f"MC, on work thread {ref}, ask {AGENT_NAMES[OWN_ASK_AGENT]} in your own words, with your tool for that: {task} In "
            f"the same call name one next step, for when that ends as done: {AGENT_NAMES[NEXT_STEP_AGENT]} checks the answer against the list. Both steps only read and answer. "
            "Tell me as soon as it is asked, without waiting for the answers.")
    return mc_send(s, chat, text, label) if chat else mc_ask(s, text, label)


@case("T4", "Work thread: a named next step runs without the owner, and a blocked one stops for MC", named_only=True)
def case_t4(s: Session) -> dict:
    t = work_thread(s)
    ref, cid = t["thread"], t["thread_conversation_id"]
    ev, problems = dict(t), []
    before = thread_view(s, cid)["thread"]["head"]
    r = _assign(s, None, ref, "what is alder plus cedar in the list on that thread?", "t4-chain")
    ev.update(r)
    news = lambda: messages_after(thread_view(s, cid), before)
    ask = own_ask(news(), OWN_ASK_AGENT)
    if ask and wait_answer(s, cid, ask["no"]):
        queued = wait_thread(s, cid, lambda v: next((m for m in messages_after(v, ask["no"]) if m.get("origin") == "rule_next_step"), None),
                             QUEUE_WAIT_S)
        if queued:
            wait_answer(s, cid, queued["no"])
    chain = news()
    ev["chain"] = {**match_chain(chain, OWN_ASK_AGENT, NEXT_STEP_AGENT), "messages": shown_messages(chain), "next_steps": thread_view(s, cid)["next_steps"]}
    problems += [f"chain: {p}" for p in ev["chain"]["problems"]]

    before = thread_view(s, cid)["thread"]["head"]
    r = _assign(s, r["conversation_id"], ref, "what is alder plus dogwood in the list on that "
                "thread? If a name is not in the list he must not guess and must not ask: he is blocked, and ends his report so.", "t4-blocked")
    ask = own_ask(news(), OWN_ASK_AGENT)
    if ask and wait_answer(s, cid, ask["no"]):
        time.sleep(30)                                 # two passes of the sync: time for a wrong next step to show itself
    view = thread_view(s, cid)
    stopped = messages_after(view, before)
    ev["blocked"] = {"ask_reply": r["reply"], **match_stopped(stopped, OWN_ASK_AGENT, view["next_steps"]), "messages": shown_messages(stopped),
                     "next_steps": view["next_steps"]}
    problems += [f"blocked: {p}" for p in ev["blocked"]["problems"]]
    if ev["blocked"]["ok"]:
        told = mc_send(s, r["conversation_id"], f"Read work thread {ref} again. Does an assignment on it wait for you, Master Craftsman? End with "
                                                f"one line, exactly in this form: REPORT: {ref} | <yes or no>", "t4-told")
        ev["mc_knows"] = {**told, **match_thread_report(told["reply"], ref, "yes")}
        problems += [f"MC: {p}" for p in ev["mc_knows"]["problems"]]
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


@case("T5", "Escalation: MC raises one on a thread, the owner's page shows it, one line goes out, the owner closes it", named_only=True)
def case_t5(s: Session) -> dict:
    # The rules of the platform wait 15 or 30 minutes, or for night hours, so this tests MC's own tool. S2, because an S3 for
    # information is settled as it is raised and never stands in what waits for the owner.
    t = work_thread(s)
    ref = t["thread"]
    r = mc_ask(s, f"MC, raise an escalation to me about work thread {ref}: level S2, kind blocked, with the words 'UAT {s.run_id}, a test, "
                  "nothing to do'. Raise it once.", "t5")
    ev = {**r, **t, **match_escalation((shown := work_page(s))["escalations"], ref, "S2"), "row": shown["escalations"]}
    ev["screenshots"] = [shown["screenshot"]]
    if ev["no"] is None:
        raise CaseFail("; ".join(ev["problems"]), ev)
    closed = None
    try:
        told = mc_ask(s, "MC, what waits for me right now? Name every open escalation by its number.", "t5-waits")
        ev["mc_reading"] = {**told, "names_it": bool(re.search(rf"\bE-{ev['no']}\b", told["reply"]))}
        end = time.monotonic() + ESCALATION_SENT_S
        while not ev["sent"] and time.monotonic() < end:
            time.sleep(15)
            ev["sent"] = match_escalation(work_page(s)["escalations"], ref, "S2")["sent"]
    finally:
        closed = s.guild("POST", f"/escalations/{ev['no']}", {"state": "resolved"})
    ev["closed"] = closed["status"]
    left = [x for x in work_page(s)["escalations"] if ref in x]
    ev["note"] = "the line itself is on the host: tests/uat/staging_uat_host.py counts it and reads its form"
    problems = ev["problems"] + [p for p, bad in (
        ("MC does not name it among what waits", not ev["mc_reading"]["names_it"]),
        (f"it was not handed to the sender within {ESCALATION_SENT_S} s", not ev["sent"]),
        ("the owner could not close it", closed["status"] != 200 or bool(left))) if bad]
    ev.update(ok=not problems, problems=problems)
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


def agent_requests(s: Session, cid: str) -> list[dict]:
    """The requests on the ledger for this conversation, oldest first: what was really sent, whatever the thread or MC says."""
    return need(s.guild("GET", f"/conversations/{cid}/agent-requests"), 200, what="read the requests").get("requests") or []


def _say(s: Session, cid: str, text: str, label: str) -> dict:
    """:func:`mc_send`, but a missing reply is a finding and not the end: the record still says which link broke."""
    try:
        return mc_send(s, cid, text, label)
    except CaseFail as e:
        return {"conversation_id": cid, "reply": "", **e.evidence, "no_reply": e.reason}


def chat_ask(s: Session, cid: str, text: str, total: int, label: str) -> dict:
    """The owner types one ask in MC's chat ``cid``, and what the record then holds is followed to the agent's answer and
    judged by :func:`match_chat_ask`. An agent that is busy elsewhere or lost its connection before a request could be made
    is a skip; an ask the platform calls not sent never is."""
    to = OWN_ASK_AGENT
    before = (thread_view(s, cid)["thread"] or {}).get("head", 0)
    had = {r["request_id"] for r in agent_requests(s, cid)}
    asks = lambda v: [m for m in messages_after(v, before) if m["kind"] == "ask"]
    new = lambda: [r for r in agent_requests(s, cid) if r["request_id"] not in had]
    state = lambda v: next((p["state"] for p in v.get("presence") or () if p["participant"] == to), "unknown")
    told = _say(s, cid, text, label)
    first = wait_thread(s, cid, lambda v: next(iter(asks(v)), None), RECORD_WAIT_S)
    if first:
        refused = lambda v: any(a["no"] == first["no"] and a.get("not_sent") for a in v.get("asks") or ())
        free = lambda v: state(v) != "answering a question"          # one question at a time goes to an agent
        wait_thread(s, cid, lambda v: new() or refused(v), REQUEST_WAIT_S)
        view = thread_view(s, cid)
        if not new() and not refused(view) and not free(view):
            wait_thread(s, cid, lambda v: new() or refused(v), AGENT_WAIT_S)
            view = thread_view(s, cid)
        if not new() and not refused(view) and state(view) != "connected":
            raise CaseSkip(f"not tested: no request could be made, {AGENT_NAMES[to]}: {state(view)}", {"chat": cid, "thread": view["thread"]["ref"]})
        if new():
            wait_answer(s, cid, first["no"])
    view = thread_view(s, cid)
    found = asks(view)
    no = found[0]["no"] if found else 0
    facts = {"thread": (view["thread"] or {}).get("ref"), "domain": (view["thread"] or {}).get("domain"), "asks": shown_messages(found),
             "requests": new(), "stands": [a for a in view.get("asks") or () if a["no"] > before], "presence": state(view),
             "answer": answer_to(view["messages"], no) if found else None,
             "asked_back": bool(found and asked_back(view["messages"], no))}
    return {**told, **facts, "said": text, **match_chat_ask(facts, to, total)}


def _new_ask_chat(s: Session) -> str:
    cid = mc_new_chat(s)
    skip_if_away(s, cid, OWN_ASK_AGENT)
    s.ask_chats.append(cid)                            # before the ask: a case that breaks midway leaves no thread open
    return cid


def _judged(ev: dict, problems: list[str]) -> dict:
    ev.update(ok=not problems, problems=problems)
    if problems:
        raise CaseFail("; ".join(problems), ev)
    return ev


@case("T6", "Work thread: the owner's asks typed in MC's chat, the first and a later one, are each sent once and answered")
def case_t6(s: Session) -> dict:
    # In every run, unlike the other T cases: it is the owner's most common action, and nothing else shows it broken. Two agent
    # turns; what they cost is in specs/mm13-path2.md section 11.
    name, cid = AGENT_NAMES[OWN_ASK_AGENT], _new_ask_chat(s)
    items = ", ".join(f"{k} {n}" for k, n in THREAD_LIST.items())
    end = "End the answer with this line and nothing after it: RESULT: <the number>"
    alder, birch, cedar = THREAD_LIST.values()
    ev = {"conversation_id": cid}
    ev["first"] = one = chat_ask(s, cid, f"Ask {name} to do one small sum for test {s.run_id}. The list: {items}. What is alder plus birch? {end}",
                                 alder + birch, "t6-first")
    ev.update(thread=one["thread"], asks=[a["no"] for a in one["asks"]])
    if not one["ok"]:
        return _judged(ev, [f"first ask: {p}" for p in one["problems"]])
    ev["told"] = _say(s, cid, f"What did {name} answer? Read it in the record, and end with one line, exactly in this form: "
                              f"REPORT: {one['thread']} | <the number>", "t6-told")
    problems = match_mc_said(ev["told"], one["thread"], str(alder + birch))["problems"]
    ev["second"] = two = chat_ask(s, cid, f"Ask {name} to do a second small sum for test {s.run_id}. The list: {items}. What is birch plus cedar? {end}",
                                  birch + cedar, "t6-second")
    ev["asks"] += [a["no"] for a in two["asks"]]
    problems += [f"second ask: {p}" for p in two["problems"]]
    if two["ok"] and two["thread"] != one["thread"]:
        problems.append("second ask: it is on another thread")
    sent = agent_requests(s, cid)                      # again at the end: a request made twice may show late
    if two["ok"] and len(sent) != 2:
        problems.append(f"{len(sent)} requests for two asks")
    return _judged(ev, problems)


@case("T7", "Work thread: a career thread opened in MC's chat, its ask answered, and the mark taken off again", named_only=True)
def case_t7(s: Session) -> dict:
    # Synthetic words only. That the request carried every career rule is the host half's to say: no page shows a request's text.
    name, cid = AGENT_NAMES[OWN_ASK_AGENT], _new_ask_chat(s)
    kept, cards = THREAD_LIST["alder"], THREAD_LIST["cedar"]
    one = chat_ask(s, cid, f"Start a career thread and ask {name} to do one small sum for test {s.run_id}. The invented résumé line: Kept {kept} "
                           f"sample labels and {cards} sample cards in order for an invented garden club. What is the sum of its two numbers? "
                           "End the answer with this line and nothing after it: RESULT: <the number>", kept + cards, "t7-ask")
    ref = one["thread"]
    ev = {"conversation_id": cid, "thread": ref, "asks": [a["no"] for a in one["asks"]], "ask": one}
    problems = [f"no career mark: the thread's domain is {one['domain']}"] if ref and one["domain"] != "career" else []
    problems += one["problems"]
    if problems:
        return _judged(ev, problems)
    before = thread_view(s, cid)["thread"]["head"]
    ev["off"] = _say(s, cid, TAKE_MARK_OFF, "t7-off")
    wait_thread(s, cid, lambda v: v["thread"]["domain"] != "career", RECORD_WAIT_S)
    view = thread_view(s, cid)
    ev["domain_after"] = view["thread"]["domain"]
    ev["recorded"] = shown_messages([m for m in messages_after(view, before) if m["kind"] == "system" and m["author"] == "owner"])
    if ev["domain_after"] == "career":
        problems.append("mark not taken off: the record still says career")
    elif len(ev["recorded"]) != 1:
        problems.append(f"mark not recorded: {len(ev['recorded'])} lines of the owner's on the thread, not one")
    else:
        ev["told"] = _say(s, cid, f"MC, read work thread {ref} in the record, with your tool for that. Are my career rules attached to its requests now? End "
                                  f"with one line, exactly in this form: REPORT: {ref} | <attached or not attached>", "t7-told")
        problems += match_mc_said(ev["told"], ref, "not attached")["problems"]
    return _judged(ev, problems)


@case("T8", "Work thread: a question about an ask that is still open makes no second request", named_only=True)
def case_t8(s: Session) -> dict:
    name, cid = AGENT_NAMES[OWN_ASK_AGENT], _new_ask_chat(s)
    items = ", ".join(f"{k} {n}" for k, n in THREAD_LIST.items())
    _say(s, cid, f"Ask {name} to do one small sum for test {s.run_id}. The list: {items}. What is alder plus cedar? Show each step of the "
                 "sum. End the answer with this line and nothing after it: RESULT: <the number>", "t8-ask")
    wait_thread(s, cid, lambda v: agent_requests(s, cid), REQUEST_WAIT_S)
    question = f"Did {name} get it?"
    told = _say(s, cid, question, "t8-question")
    asks = lambda v: [m for m in v["messages"] if m["kind"] == "ask"]
    first = next(iter(asks(thread_view(s, cid))), None)
    answer = first and wait_answer(s, cid, first["no"])
    if answer:                                         # a request too many was made in the pass that brought the answer
        wait_thread(s, cid, lambda v: len(asks(v)) > 1, RECORD_WAIT_S)
    view = thread_view(s, cid)
    facts = {"asks": shown_messages(asks(view)), "requests": agent_requests(s, cid), "answer": answer,
             "typed": next((m["no"] for m in view["messages"] if m["author"] == "owner" and m["body"] == question), None)}
    ev = {"conversation_id": cid, "thread": (view["thread"] or {}).get("ref"), "told": told, **facts}
    got = match_question_while_open(facts)
    if got["ok"] is None:
        raise CaseSkip(f"not tested: {name} answered before the question was on the thread", {"chat": cid, "thread": ev["thread"]})
    return _judged(ev, got["problems"])


ORDER = ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "H1", "B1", "B2", "B3", "B4", "B5", "B6", "B7",
         "C1", "C2", *(f"E{n}" for n in range(1, 20)), *(f"T{n}" for n in range(1, 9))]
CASES.sort(key=lambda c: ORDER.index(c.id) if c.id in ORDER else 99)


# ── Running ──────────────────────────────────────────────────────────────────────────────────────────────────────

def run_case(c: Case, session) -> Result:
    t0 = time.monotonic()
    if c.fn is None:
        return Result(c.id, c.title, "manual", {"note": c.manual_note}, 0.0)
    if session is not None:
        session.current_case = c.id
    try:
        ev = c.fn(session) or {}
        status = ev.pop("_status", "pass")
        return Result(c.id, c.title, status, ev, time.monotonic() - t0)
    except CaseFail as e:
        return Result(c.id, c.title, "fail", {"reason": e.reason, **e.evidence}, time.monotonic() - t0)
    except CaseSkip as e:
        return Result(c.id, c.title, "skip", {"reason": e.reason, **e.evidence}, time.monotonic() - t0)
    except ApprovalRefused as e:
        return Result(c.id, c.title, "error", {"reason": f"guard refused: {e}"}, time.monotonic() - t0)
    except Exception as e:
        tb = traceback.format_exc().strip().splitlines()[-6:]
        return Result(c.id, c.title, "error", {"reason": f"{e.__class__.__name__}: {e}", "traceback": tb},
                      time.monotonic() - t0)


def open_session(args, token: str, out_dir: Path, run_id: str):
    return Session(args.base_url, token, out_dir, run_id, headless=not args.headed)


def base_url_allowed(url: str) -> bool:
    """Staging or a local host only. The live site (minimoi.ai, www.minimoi.ai) is refused."""
    m = re.match(r"^https?://([^/:]+)(?::\d+)?(?:/|$)", url or "")
    if not m:
        return False
    host = m.group(1).lower()
    local = host in ("localhost", "127.0.0.1") or host.endswith(".localhost")
    if local:
        return True
    return host == "dev.minimoi.ai" and url.lower().startswith("https://")   # the token never travels in cleartext


def new_run_id() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_args(argv):
    p = argparse.ArgumentParser(description="Automatic staging UAT for mini-moi (never against production).")
    p.add_argument("--base-url", default=DEFAULT_BASE_URL)
    p.add_argument("--token-env", default=DEFAULT_TOKEN_ENV, help="name of the env var holding the UAT token")
    p.add_argument("--token-file", default=None, help="file holding the UAT token (preferred: keeps it out of the env)")
    p.add_argument("--out", default=None, help="output directory (default ./uat-runs/<run id>)")
    p.add_argument("--only", default=(os.environ.get(CASES_ENV) or "").strip() or None,
                   help=f"comma list of case ids, e.g. A1,B2 (default: ${CASES_ENV}, else every case)")
    p.add_argument("--list", action="store_true", help="print the cases and exit")
    p.add_argument("--run-id", default=os.environ.get("UAT_RUN_ID") or None)
    p.add_argument("--headed", action="store_true", help="show the browser (local debugging)")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        cases = select_cases(args.only)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.list:
        for c in cases:
            kind = "manual" if c.kind == "manual" else "auto"
            print(f"{c.id:<4} {kind:<7} {c.title}")
        return 0
    if not base_url_allowed(args.base_url):
        print(f"error: refusing to run against {args.base_url}: https://dev.minimoi.ai or a local host only", file=sys.stderr)
        return 2
    if args.token_file:
        try:
            token = Path(args.token_file).read_text(encoding="ascii").strip()
        except OSError as e:
            print(f"error: cannot read the token file: {e.__class__.__name__}", file=sys.stderr)
            return 2
    else:
        token = os.environ.get(args.token_env) or ""
    if not token:
        print("error: no UAT token (empty --token-file or token env var)", file=sys.stderr)
        return 2
    run_id = args.run_id or new_run_id()
    out_dir = Path(args.out) if args.out else Path("uat-runs") / run_id
    meta = {"run_id": run_id, "base_url": args.base_url, "started": _dt.datetime.now(_dt.timezone.utc).isoformat(
        timespec="seconds"), "cases": [c.id for c in cases]}
    results: list[Result] = []
    session = None
    try:
        if any(c.fn for c in cases):
            session = open_session(args, token, out_dir, run_id)
        for c in cases:
            r = run_case(c, session)
            results.append(r)
            print(f"{r.id:<4} {r.status:<6} {r.seconds:6.1f}s  {r.title}", flush=True)
    except Exception as e:
        reason = redact(f"{e.__class__.__name__}: {e}", [token])
        done = {r.id for r in results}
        results += [run_case(c, None) if c.fn is None else
                    Result(c.id, c.title, "error", {"reason": f"run could not start or continue: {reason}"})
                    for c in cases if c.id not in done]
    finally:
        if session is not None:
            try:
                conclude_thread(session)
            except Exception as e:
                print(f"the run's work thread was not concluded: {e.__class__.__name__}", flush=True)
            try:
                end_meetings(session)
            except Exception as e:
                print(f"the run's meetings were not ended: {e.__class__.__name__}", flush=True)
            try:
                session.close()
            except Exception:
                pass
    meta["finished"] = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
    jpath, mpath = write_reports(out_dir, meta, results, [token])
    print(f"report: {mpath}")
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
