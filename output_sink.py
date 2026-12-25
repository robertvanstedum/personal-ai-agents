"""Local host adapter for sealed, text-only output calls."""
from threading import Lock
from bound_outputs import begin


class OutputSink:
    def __init__(self, outputs, bindings, history, permitted):
        self.outputs, self.bindings = outputs, bindings
        self.history, self.permitted = history, permitted
        self._lock = Lock()
        self._open = {}

    def start(self, host_turn_id):
        with self._lock:
            if host_turn_id in self._open:
                raise PermissionError
            self._open[host_turn_id] = None

    def write(self, binding, sealed, args):
        if set(args) != {'name', 'text'} or type(args['text']) is not str or not args['text']:
            raise ValueError
        data = args['text'].encode('utf-8')
        if type(args['name']) is not str or not args['name'].lower().endswith(('.md','.txt','.csv')):
            raise ValueError
        if binding.run_id != sealed['run_id']:
            raise PermissionError
        key = binding.turn_id
        call = sealed['tool_call_id']
        with self._lock:
            if key not in self._open:
                raise PermissionError
            if self._open[key] is None:
                batch = begin(self.outputs, self.bindings, sealed, history=self.history, permitted=self.permitted)
                self._open[key] = (binding, batch, set(), set())
            original, batch, calls, names = self._open[key]
            if binding != original or call in calls or args['name'] in names:
                raise PermissionError
            calls.add(call)
            batch.write(args['name'], data)
            names.add(args['name'])

    def finish(self, host_turn_id, *, publish):
        if type(publish) is not bool:
            raise ValueError
        with self._lock:
            entry = self._open.pop(host_turn_id, None)
        if not entry:
            return []
        batch = entry[1]
        if not publish:
            return batch.discard()
        try:
            return batch.publish()
        except Exception:
            batch.discard()
            raise

    def recover(self):
        """Run after scheduler epoch rollover and History.recover, before admitting work.
        Only discard a retired batch with matching terminal failure evidence.
        """
        from uuid import UUID
        import json
        if self.history.environment != 'dev' or self.bindings.environment != 'dev':
            raise PermissionError
        removed = 0
        with self.history._locked(), self.bindings._tx() as bindings, self.outputs._tx() as db:
            epoch = self.bindings._state(bindings, 'epoch')
            if not epoch:
                raise PermissionError
            rows = db.execute("""SELECT id,owner,chat,turn FROM turns
                                 WHERE state IN ('open','published')""").fetchall()
            for batch, owner, chat, key in rows:
                b = bindings.execute("""SELECT source_ref FROM bindings
                    WHERE turn_id=? AND principal=? AND environment='dev' AND origin='owner'
                    AND scope='owner' AND agent_entry='cos-agent-a' AND revoked IS NOT NULL
                    AND epoch<>?""", (key, owner, epoch)).fetchone()
                if b is None:
                    continue
                try:
                    source = json.loads(b['source_ref'])
                    tid = key if key.startswith('t-') else 't-' + UUID(key).hex
                except (TypeError, ValueError):
                    continue
                if not isinstance(source,dict) or (source.get('conversation_id'),source.get('turn_id')) != (chat,tid):
                    continue
                turn = self.history.turn(chat,tid)
                if (not turn or turn.get('status')!='failed' or turn.get('conversation_id')!=chat
                        or turn.get('turn_id')!=tid or turn.get('channel') not in ('web','voice')):
                    continue
                db.execute("UPDATE turns SET state='stopped' WHERE id=?", (batch,))
                db.execute('DELETE FROM files WHERE batch=?', (batch,))
                removed += 1
        return removed
