"""What both leads share when they write a private working document: the host-kept conversation source, how a new
document is named, and what a refused save tells the model."""
from core.canonical_json import digest
from core.workshop_journal import artifacts
from services.partnership_tasks.client import command


NEW = 'new'


def without_new(args):
    """The save arguments with artifact_id "new" left out. A model that fills every field needs a true value for "no
    document yet"; both forms must be one request before any operation id is made from them. Nothing else is changed:
    an invented id stays, and the store refuses it."""
    return {k: v for k, v in args.items() if not (k == 'artifact_id' and v == NEW)}


def save_refusal(saved, *, expected_revision, save, read):
    """What to send instead after a definite save refusal, or None for a refusal with no words here. ``save`` and
    ``read`` are the lead's own names for the two steps."""
    create = (f'For a new document, call {save} again now with the same title, content and unresolved questions, '
              f'expected_revision 0 and artifact_id left out (or "{NEW}"); MiniMoi makes the id.')
    reason = saved.get('reason')
    if reason == 'artifact_id_unknown':
        return (f'Nothing was saved: no working document has that artifact_id. Never make an id up. {create} '
                f'To revise a saved document, find it with {read} and send its own artifact_id and current revision.')
    if reason == 'artifact_id_missing':
        return ('Nothing was saved: expected_revision names a saved revision, but no artifact_id was sent. '
                f'{create} To revise a saved document, find it with {read} and send its artifact_id too.')
    if reason == 'artifact_revision_conflict':
        current = (saved.get('evidence') or {}).get('current_revision')
        words = (f'Nothing was saved: that artifact_id is a saved document, now at revision {current}, not '
                 f'{expected_revision}. ')
        if expected_revision == 0:
            words += f'{create} '
        return words + (f'To revise that document, first read it with {read}, bring your text together with what it '
                        'holds now, then save with the revision you read. Never overwrite text you have not read.')
    return None


def prepare_source(*, source, words, environment, scope):
    if source.get('store') not in ('mc-floor', 'cos-history', 'cos-meeting-owner') or not isinstance(words, str) or not words.strip():
        raise ValueError('kept owner source required')
    key = digest([source, words])[7:39]
    sid = 'SE-work-' + key
    # Scrub before truncation so a cut credential cannot evade recognition.
    kept = artifacts.prepare(words.encode(), source_class='conversation').data.decode()
    content = kept[:7800] + '\n[Full canonical source sha256: ' + digest(words) + ']'
    return sid, command('source_event.record', 'source_event', sid,
                        {'source': source, 'content': content, 'correction_of': None},
                        command_id='cmd-work-source-' + key, environment=environment, scope=scope)
