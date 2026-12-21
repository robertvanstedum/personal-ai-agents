"""How the server is started: one process per caller, speaking newline-delimited MCP on its standard streams.

Implements spec v0.1 section 5 point 1 for a local session ("a local session on the owner's Mac may connect
directly") and point 2 (the caller is fixed by whoever starts the process). Standard output carries protocol
messages only; anything for a person goes to standard error.
"""
import argparse
import os
import select
import sys
import time

from .library import Library, Refused
from .protocol import Session, SessionEnded, encode, error, parse
from .record import Record

MAX_FRAME = 16384         # the largest valid request is a few hundred bytes; more is a mistake or an attack
FRAME_SECONDS = 5         # a frame that has started must finish in this time; between frames a caller may wait


def serve(session, input_fd=0, output_fd=1):
    """Read frames and answer them until the caller closes its end.

    Guarantees: frames are answered strictly in order, one at a time. Refuses, by ending the session, a frame over
    MAX_FRAME, a frame left unfinished for FRAME_SECONDS, and a caller that stops reading its answers.
    A caller must not assume a time limit between calls: an agent may think for a long time, and the session
    lives as long as its input stays open.
    """
    buffer = bytearray()
    deadline = None       # set at the first byte of a frame, cleared when its newline arrives; None between frames
    # Non-blocking, so a peer that withholds a newline or never reads cannot hold this process for ever.
    os.set_blocking(input_fd, False)
    os.set_blocking(output_fd, False)
    while True:
        if b'\n' not in buffer:
            if len(buffer) > MAX_FRAME:
                return
            if buffer and deadline is None:
                deadline = time.monotonic() + FRAME_SECONDS
            # One deadline for the whole frame. It is not renewed by each fragment: a peer sending one byte at a
            # time would otherwise hold the session open for as long as it liked.
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return
            if not select.select([input_fd], [], [], remaining)[0]:
                return
            chunk = os.read(input_fd, 4096)
            if not chunk:
                return
            buffer.extend(chunk)
            continue
        raw, _, rest = buffer.partition(b'\n')
        buffer = bytearray(rest)
        deadline = None   # the next frame, even one already begun in the buffer, gets its own full time
        if len(raw) > MAX_FRAME:
            return
        if not raw.strip():
            continue
        try:
            message = parse(raw)
        except (ValueError, UnicodeError, RecursionError):
            response = error(None, -32700, 'Parse error')
        else:
            try:
                response = session.handle(message)
            except SessionEnded:
                return
        if response is None:
            continue
        data = encode(response) + b'\n'
        end = time.monotonic() + FRAME_SECONDS
        while data:
            remaining = end - time.monotonic()
            if remaining <= 0 or not select.select([], [output_fd], [], remaining)[1]:
                return
            try:
                written = os.write(output_fd, data)
            except BlockingIOError:
                continue
            data = data[written:]


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='python -m services.private_server',
        description='MiniMoi private server, step 1: serves the process library, read-only, over MCP stdio.')
    # All three are fixed by the operator in the start command. None can be set or changed by a model: the
    # protocol has no message that reaches them.
    parser.add_argument('--processes', required=True, help='folder of process folders, each holding SKILL.md')
    parser.add_argument('--caller', required=True, help='name written to the record for every call of this session')
    parser.add_argument('--record', required=True, help='file the call record is appended to')
    args = parser.parse_args(argv)
    try:
        # The library and the record are opened before the first frame is read: a server that cannot serve the
        # reviewed text, or cannot record, must fail to start, not fail at the first call.
        session = Session(Library(args.processes), Record(args.record), args.caller)
    except (Refused, OSError) as problem:
        # A fixed word only (see library.Refused); an operating-system error is not echoed.
        reason = str(problem) if isinstance(problem, Refused) else 'record_unavailable'
        print(f'private server not started: {reason}', file=sys.stderr)
        return 1
    try:
        serve(session)
    except (OSError, ValueError):
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
