"""A scripted stand-in for an agent: starts the private server and walks it through one whole session, no model.

Serves the emulated test of INIT-2026-0034 step 1 (spec v0.1 section 8, and acceptance point 8: every call in the
test appears in the record). It is evidence tooling, not part of the server: it runs wherever the package and a
`processes/` folder are, and needs only the standard library.

    python3 -B tests/private_server/run_stand_in.py --processes processes --record /path/calls.jsonl

Prints one line per step and the record lines written, then exits 0 only if every check held.
"""
import argparse
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--processes', required=True)
    parser.add_argument('--record', required=True)
    parser.add_argument('--caller', default='stand-in')
    args = parser.parse_args(argv)
    # Only lines this run adds are judged, so the record may already hold earlier sessions.
    before = sum(1 for _ in open(args.record)) if os.path.exists(args.record) else 0
    server = subprocess.Popen(
        [sys.executable, '-B', '-m', 'services.private_server', '--processes', args.processes,
         '--caller', args.caller, '--record', args.record],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=ROOT)
    counter = iter(range(1, 1000))
    failures = []

    def ask(method, params=None, notify=False):
        message = {'jsonrpc': '2.0', 'method': method}
        if params is not None:
            message['params'] = params
        if not notify:
            message['id'] = next(counter)
        server.stdin.write(json.dumps(message).encode() + b'\n')
        server.stdin.flush()
        return None if notify else json.loads(server.stdout.readline())

    def check(label, held, detail=''):
        print(f"{'ok  ' if held else 'FAIL'} {label}{' · ' + detail if detail else ''}")
        if not held:
            failures.append(label)

    first = ask('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                               'clientInfo': {'name': 'stand-in', 'version': '0'}})['result']
    check('initialize', first['capabilities'] == {'tools': {'listChanged': False}} and bool(first['instructions']),
          f"{first['serverInfo']['name']} {first['serverInfo']['version']}, protocol {first['protocolVersion']}")
    ask('notifications/initialized', notify=True)
    tools = [tool['name'] for tool in ask('tools/list')['result']['tools']]
    check('tools/list', tools == ['process_list', 'process_read'], ', '.join(tools))
    listed = ask('tools/call', {'name': 'process_list', 'arguments': {}})['result']
    processes = json.loads(listed['content'][0]['text'])['processes']
    check('process_list', not listed['isError'] and len(processes) > 0,
          ', '.join(f"{p['name']} ({p['status']}, {p['version']})" for p in processes))
    texts = {}
    for process in processes:
        text, offset = '', 0
        while True:                                   # follow `more`, as an agent is told to
            result = ask('tools/call', {'name': 'process_read',
                                        'arguments': {'name': process['name'], 'offset': offset}})['result']
            facts = json.loads(result['content'][0]['text'])
            text += result['content'][1]['text']
            offset = len(text)
            if not facts['more']:
                break
        texts[process['name']] = text
        check(f"process_read {process['name']}", len(text) == process['length'] == facts['total']
              and facts['version'] == process['version'], f"{len(text)} characters, source: {facts['source']}")
    marker = ask('tools/call', {'name': 'process_read', 'arguments': {'name': 'marker-not-a-process'}})['result']
    check('refused: a well-formed name that is not a process', marker['content'][0]['text'] == 'process_unknown')
    refused = ask('tools/call', {'name': 'process_read', 'arguments': {'name': '../../etc/passwd'}})['result']
    check('refused: a path as a name', refused == {'content': [{'type': 'text', 'text': 'process_unknown'}],
                                                    'isError': True}, refused['content'][0]['text'])
    other = ask('tools/call', {'name': 'shell', 'arguments': {'command': 'id'}})['result']
    check('refused: a tool that is not served', other['isError'] and other['content'][0]['text'] == 'call_invalid',
          other['content'][0]['text'])
    missing = ask('resources/list')
    check('refused: a capability that is not served', missing.get('error', {}).get('code') == -32601)
    server.stdin.close()
    check('server ended cleanly at end of input', server.wait(timeout=10) == 0)
    with open(args.record) as handle:
        written = handle.read().splitlines()[before:]
    calls = 1 + len(processes) + 3                    # tools/list and resources/list are not calls
    check('one record line per call', len(written) == calls, f'{len(written)} lines for {calls} calls')
    # Field by field: a record line may hold only the six known fields, a target that is a listed process or
    # nothing, an outcome from the fixed words, and no stretch of any process text.
    names = {process['name'] for process in processes}
    words = {'ok', 'process_unknown', 'range_invalid', 'call_invalid'}
    parsed = [json.loads(line) for line in written]
    check('record fields are the six known ones', all(
        set(line) == {'at', 'caller', 'tool', 'target', 'outcome', 'version'} for line in parsed))
    check('record targets are listed processes or empty', all(
        line['target'] is None or line['target'] in names for line in parsed))
    check('record outcomes are fixed words', all(line['outcome'] in words for line in parsed))
    check('record callers are the operator\'s name', all(line['caller'] == args.caller for line in parsed))
    samples = [text[start:start + 40] for text in texts.values() for start in range(0, max(1, len(text) - 40), 40)]
    check('record holds no name that is not a process', not any('marker-not-a-process' in line for line in written))
    check('record holds no process text', not any(sample in line for sample in samples for line in written))
    print('record lines written by this run:')
    for line in written:
        print('  ' + line)
    print('RESULT: ' + ('all checks held' if not failures else 'FAILED: ' + '; '.join(failures)))
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
