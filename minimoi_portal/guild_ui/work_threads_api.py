"""The thread page and its two calls (Spec 60 step 1). Owner only; the record itself is work_threads.py."""
from __future__ import annotations

import logging

from flask import abort, jsonify, render_template, request

from . import work_threads
from .security import check_write, csrf_token, json_error


def _ready():
    """(api, service, conversation, refusal) for the signed-in owner of this conversation."""
    from . import agent_ask, saved_handoff
    api = agent_ask._api()
    svc = agent_ask.service()
    cid = (request.view_args or {}).get("cid")
    if svc is None or not work_threads.enabled():
        return api, None, None, json_error("work_threads_off", "Work threads are not switched on here.", 409)
    if api._principal() != saved_handoff.owner():
        return api, svc, None, json_error("forbidden", "Only the owner reads a work thread here.", 403)
    conv, refusal = api._conversation(cid)
    return api, svc, conv, refusal


def _question(api, svc, conv, view):
    """Prepare a single, displayed owner question. No client-selected recipient."""
    import os
    from . import handoff_continuity as hc
    from .payment_scrub import scrub
    wt = work_threads
    if (os.getenv('MINIMOI_ENV') != 'staging' or os.getenv('MINIMOI_THREAD_RECHECK') != '1'
            or not hc.enabled() or conv.get('archived') or conv.get('record_mode') not in (None, 'on_record')
            or not conv.get('principal') or conv['principal'] != api._principal() or conv.get('unfiled')
            or not conv.get('notes_floor') or (view.get('thread') or {}).get('state') != 'open'):
        return None
    waiting = view.get('waiting', [])
    if len(waiting) != 1:
        return None
    ask = waiting[0]
    who, no = ask['to'], ask['no']
    if who not in ('codex', 'claude-code') or wt.release.refusal(who):
        return None
    cid = conv['id']
    store = wt.client()
    work = wt.find(cid, store)
    rid, doc = wt._current(svc.root, wt.request_id(work, no, who))
    if not doc or doc['closed'] or not doc['needs_you']:
        return None
    q = doc['needs_you']
    event = q['event_id']
    req = hc.current_question(svc.root, cid, rid, event)
    if req['to'] != who or wt.chat_held(req):
        return None
    thread, messages = wt._all(store, work)
    if thread['state'] != 'open' or thread['head'] != view['thread']['head']:
        return None
    text = scrub(q['text'])
    if text != q['text'] or svc.scrub(text) != text:
        return None
    question = f"About message {no}, I need something first:\n" + text
    if (len(question) > wt.BODY_MAX or not any(
            m['kind']=='note' and m['author']==who and m['no']>no and m['body']==question
            for m in messages)):
        return None
    prefix = wt._continue_text(rid, event)
    if any(m['author']==wt.LEAD and m.get('reply_no')==no and m['body'].startswith(prefix)
           for m in messages):
        return None
    note_id = f'reqnu-{rid}-{event}'
    notes = [(body, author) for key, body, author in svc._notes_for(doc) if key == note_id]
    if len(notes) != 1:
        return None
    body, author = notes[0]
    if body != f"**{wt.NAMES[who]} needs you:** {text}" or scrub(body) != body or svc.scrub(body) != body:
        return None
    floor = api._conv_floor(conv)
    row = floor.get_note(note_id)

    def matches(note):
        return (note and note.get('text') == body and note.get('request_id') == note_id and note.get('record_mode') == 'on_record'
                and note.get('author_kind') == 'agent' and note.get('who') == who.replace('-', '_'))

    if row is not None and not matches(row):
        return None

    def read_question(*_):
        # Called only by a guarded reply POST, after thread_reply validates the answer.
        if row is not None:
            return [row]
        hc.require(hc.current_question(svc.root, cid, rid, event)['to'] == who and not wt.chat_held(req))
        saved = floor.add_note(note_id, body, author)
        hc.require(saved.outcome == 'kept' and matches(saved.value))
        return [saved.value]

    token = hc.digest([cid, str(work), no, who, rid, event, thread['head'], text])
    return dict(token=token, who=who, name=wt.NAMES[who], question=text, no=no), who, read_question


def _answer(api, svc, conv, body):
    from .saved_handoff import lock, require
    if set(body) != {'reply', 'answer'} or not isinstance(body['answer'], str):
        return json_error('invalid', 'Use the reply form for a short answer.', 422)
    cid = conv['id']
    try:
        with lock(svc.root):
            # Work uses check_write's explicit on-record intent, not an MC chat turn.
            fresh, refusal = api._conversation(cid)
            require(not refusal and fresh and all(fresh.get(k) == conv.get(k)
                    for k in ('id','principal','notes_floor','scope')))
            ready = _question(api, svc, fresh, work_threads.view(svc, cid))
            require(ready and ready[0]['token'] == body['reply'])
            prompt, who, read_question = ready
            text = 'reply to ' + prompt['name'] + ': ' + body['answer'].strip()
            # The on-record question row also pins thread_reply to this event.
            result = work_threads.thread_reply(svc, read_question, cid,
                'work-answer-' + prompt['token'], text, [who], record=True)
            return jsonify(ok=True, queued=True, no=result['owner_no'], paused=result['paused'])
    except ValueError:
        return json_error('question_unavailable', 'Check the current question and use a short answer without new instructions.', 409)
    except Exception as exc:
        logging.getLogger(__name__).warning('Work reply unconfirmed (%s)', type(exc).__name__)
        return json_error('unavailable', 'Delivery unconfirmed. Refresh the thread before trying again.', 503)


def read(cid):
    api, svc, conv, refusal = _ready()
    if refusal is not None:
        return refusal
    try:
        after = max(0, int(request.args.get("after", "0")))
    except ValueError:
        return json_error("invalid", "Bad position.", 422)
    try:
        view = work_threads.view(svc, conv["id"], after)
        try:
            ready = _question(api, svc, conv, view)
            if ready:
                view['reply'] = ready[0]
        except Exception as exc:
            logging.getLogger(__name__).warning('Work question unavailable (%s)', type(exc).__name__)
        return jsonify(view)
    except Exception as exc:
        logging.getLogger(__name__).warning("thread read failed (%s)", type(exc).__name__)
        return json_error("unavailable", "The thread could not be read just now.", 503)


def note(cid):
    refusal = check_write(_base_url())
    if refusal is not None:
        return refusal
    api, svc, conv, refusal = _ready()
    if refusal is not None:
        return refusal
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return json_error('invalid', 'Invalid note.', 422)
    if 'reply' in body or 'answer' in body:
        return _answer(api, svc, conv, body)
    text, note_id = body.get("text"), body.get("id")
    if not isinstance(text, str) or not text.strip() or len(text) > work_threads.BODY_MAX \
            or not isinstance(note_id, str) or not 8 <= len(note_id) <= 64:
        return json_error("invalid", "Write something first (up to 16,000 characters).", 422)
    if conv.get("archived") or conv.get("record_mode", "on_record") != "on_record":
        return json_error("unavailable", "This conversation takes no new words.", 409)
    try:
        posted = work_threads.add_note(svc, conv["id"], text.strip(), note_id)
    except Exception as exc:
        logging.getLogger(__name__).warning("thread note failed (%s)", type(exc).__name__)
        return json_error("unavailable", "I could not confirm the note was added. Check the thread before sending again.", 503)
    if posted is None:
        return json_error("not_found", "This conversation has no work thread yet.", 404)
    return jsonify({"ok": True, "no": posted["no"]})


def seen(cid):
    """How far the owner's page has shown him, while it is in front."""
    refusal = check_write(_base_url())
    if refusal is not None:
        return refusal
    _, svc, conv, refusal = _ready()
    if refusal is not None:
        return refusal
    if conv.get("archived") or conv.get("record_mode", "on_record") != "on_record":
        return json_error("unavailable", "This conversation takes no new writes.", 409)
    through = (request.get_json(silent=True) or {}).get("through")
    if type(through) is not int or through < 1:
        return json_error("invalid", "Bad position.", 422)
    try:
        done = work_threads.read_to(svc, conv["id"], through)
    except Exception as exc:
        logging.getLogger(__name__).warning("thread position not recorded (%s)", type(exc).__name__)
        return json_error("unavailable", "Not recorded.", 503)
    return jsonify({"ok": done is not None})


def _command():
    """The signed-in owner's write on this conversation, with the id that makes a repeat harmless."""
    refusal = check_write(_base_url())
    if refusal is not None:
        return None, None, None, refusal
    _, svc, conv, refusal = _ready()
    if refusal is not None:
        return None, None, None, refusal
    command_id = (request.get_json(silent=True) or {}).get("id")
    if not isinstance(command_id, str) or not 8 <= len(command_id) <= 64:
        return None, None, None, json_error("invalid", "Bad request.", 422)
    return svc, conv, command_id, None


def stop(cid):
    """Stop works whatever the conversation's recording mode: it only holds things back."""
    svc, conv, command_id, refusal = _command()
    if refusal is not None:
        return refusal
    try:
        done = work_threads.stop(svc, conv["id"], command_id)
    except Exception as exc:
        logging.getLogger(__name__).warning("thread stop failed (%s)", type(exc).__name__)
        return json_error("unavailable", "I could not confirm the stop. Press Stop again.", 503)
    if done is None:
        return json_error("not_found", "This conversation has no work thread yet.", 404)
    return jsonify({"ok": True, **done})


def resume(cid):
    svc, conv, command_id, refusal = _command()
    if refusal is not None:
        return refusal
    if conv.get("archived") or conv.get("record_mode", "on_record") != "on_record":
        return json_error("unavailable", "This conversation takes no new writes.", 409)
    try:
        done = work_threads.resume(conv["id"], command_id)
    except Exception as exc:
        logging.getLogger(__name__).warning("thread resume failed (%s)", type(exc).__name__)
        return json_error("unavailable", "I could not confirm the resume. Check the thread.", 503)
    if done is None:
        return json_error("not_found", "This conversation has no work thread yet.", 404)
    return jsonify({"ok": True, **done})


def decide(cid):
    """The owner's yes or no. This is the only way anything gets approved, and only his signed-in browser reaches it."""
    svc, conv, command_id, refusal = _command()
    if refusal is not None:
        return refusal
    if conv.get("archived") or conv.get("record_mode", "on_record") != "on_record":
        return json_error("unavailable", "This conversation takes no new writes.", 409)
    body = request.get_json(silent=True) or {}
    number, digest, yes = body.get("no"), body.get("digest"), body.get("yes")
    if type(number) is not int or number < 1 or not isinstance(digest, str) or len(digest) != 64 or type(yes) is not bool:
        return json_error("invalid", "Bad request.", 422)
    try:
        done = work_threads.decide(svc, conv["id"], command_id, number, digest, yes)
    except Exception as exc:
        logging.getLogger(__name__).warning("thread decision failed (%s)", type(exc).__name__)
        return json_error("unavailable", "I could not confirm that. Check the thread before pressing again.", 503)
    if done is None:
        return json_error("not_found", "This conversation has no work thread yet.", 404)
    if done.get("refused"):
        return json_error("refused", done["refused"], 409)
    return jsonify({"ok": True})


def conclude(cid):
    svc, conv, command_id, refusal = _command()
    if refusal is not None:
        return refusal
    if conv.get("archived") or conv.get("record_mode", "on_record") != "on_record":
        return json_error("unavailable", "This conversation takes no new writes.", 409)
    body = request.get_json(silent=True) or {}
    number, yes, words = body.get("no"), body.get("yes"), body.get("words", "")
    if (number is not None and (type(number) is not int or number < 1)) or type(yes) is not bool \
            or not isinstance(words, str) or len(words) > 2000:
        return json_error("invalid", "Bad request.", 422)
    try:
        done = work_threads.conclude(conv["id"], command_id, number, yes, words, svc.scrub)
    except Exception as exc:
        logging.getLogger(__name__).warning("thread conclusion failed (%s)", type(exc).__name__)
        return json_error("unavailable", "I could not confirm that. Check the thread before pressing again.", 503)
    return _settled(done)


def reopen(cid):
    svc, conv, command_id, refusal = _command()
    if refusal is not None:
        return refusal
    if conv.get("archived") or conv.get("record_mode", "on_record") != "on_record":
        return json_error("unavailable", "This conversation takes no new writes.", 409)
    reason = (request.get_json(silent=True) or {}).get("reason")
    if not isinstance(reason, str) or len(reason) > 500:
        return json_error("invalid", "Say why it is reopened.", 422)
    try:
        done = work_threads.reopen(conv["id"], command_id, reason, svc.scrub, root=svc.root)
    except Exception as exc:
        logging.getLogger(__name__).warning("thread reopen failed (%s)", type(exc).__name__)
        return json_error("unavailable", "I could not confirm that. Check the thread.", 503)
    return _settled(done)


def _settled(done):
    if done is None:
        return json_error("not_found", "This conversation has no work thread yet.", 404)
    if done.get("refused"):
        return json_error("refused", done["refused"], 409)
    return jsonify({"ok": True})


def _filters():
    """The list's own query string, cleaned: only what the page offers, so a pasted address cannot carry anything else."""
    a = request.args
    f = {"q": (a.get("q") or "").strip()[:100], "state": a.get("state", ""), "since": a.get("since", ""),
         "until": a.get("until", ""), "agent": a.get("agent", ""), "waiting": "1" if a.get("waiting") == "1" else ""}
    try:
        page = max(1, int(a.get("page", "1")))
    except ValueError:
        page = 1
    return f, page


def nav_state():
    """What every Guild page needs to draw the All work link: whether it shows, and how many threads wait for the owner."""
    from . import agent_ask, saved_handoff
    try:
        if not work_threads.enabled() or agent_ask.service() is None or agent_ask._api()._principal() != saved_handoff.owner():
            return {"on": False, "waiting": None}
        return {"on": True, "waiting": work_threads.waiting_count(root=agent_ask.service().root)}
    except Exception as exc:
        logging.getLogger(__name__).warning("work link state unavailable (%s)", type(exc).__name__)
        return {"on": False, "waiting": None}


def work_list():
    """The page that lists all work, open and finished: waiting for the owner first, then paged, searchable, filterable."""
    from . import agent_ask, saved_handoff
    from .pages import _context
    api = agent_ask._api()
    if not work_threads.enabled() or agent_ask.service() is None or api._principal() != saved_handoff.owner():
        abort(404)
    filters, page = _filters()
    try:
        result = work_threads.page_of(root=agent_ask.service().root, page=page, size=work_threads.PAGE_SIZE,
                                      **{k: (v == "1") if k == "waiting" else v for k, v in filters.items()})
    except Exception as exc:
        logging.getLogger(__name__).warning("work list failed (%s)", type(exc).__name__)
        result = None
    from . import escalations
    return render_template("guild_floor/work_list.html", result=result, filters=filters,
                           escalations=escalations.shown(), csrf=csrf_token(),
                           qs={k: v for k, v in filters.items() if v},
                           **_context("work", "Work", "All work", page_open=True))


def _base_url():
    from . import agent_ask
    return agent_ask._api().cfg()["base_url"]


def page(cid):
    from . import agent_ask, saved_handoff
    api = agent_ask._api()
    if not work_threads.enabled() or agent_ask.service() is None or api._principal() != saved_handoff.owner():
        abort(404)
    conv, refusal = api._conversation(cid)
    if refusal is not None:
        return refusal
    from .pages import _context
    from . import work_delegation
    return render_template("guild_floor/work_thread.html", thread_cid=conv["id"], csrf=csrf_token(),
                           delegation=work_delegation.on(),
                           **_context("work_thread", "Work", "Work thread", page_open=True))
