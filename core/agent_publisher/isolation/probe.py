"""Harmless Linux root-isolation probe. Never reads real credentials.

Copy into each reviewed offline root. The publisher root alone must contain
/run/publisher-fixture/canary, containing the fixed synthetic bytes below.
The two service users, roots, /work and /state must be distinct.
"""
from pathlib import Path
import socket
import sys

publisher = sys.argv[1:] == ['publisher']
canary = Path('/run/publisher-fixture/canary')
if publisher:
    assert canary.read_bytes() == b'synthetic-fixture-only\n'
else:
    assert not canary.exists(), 'publisher filesystem crossed the root boundary'
    for forbidden in ('/run/docker.sock', '/var/run/docker.sock', '/run/postgresql',
                      '/run/host', '/Users', '/root/.ssh', '/root/.aws', '/root/.config/gh'):
        assert not Path(forbidden).exists(), 'host or credential mount exposed'
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        pass
    else:
        sock.close()
        raise AssertionError('AF_INET socket unexpectedly available')
    try:
        Path('/opt/fixture/untrusted-write').write_text('must fail')
    except OSError:
        pass
    else:
        raise AssertionError('reviewed root writable')
    Path('/work/fixture-result').write_text('executor root/network denial probe passed\n')
print('publisher canary readable' if publisher else 'executor boundary probe passed')
