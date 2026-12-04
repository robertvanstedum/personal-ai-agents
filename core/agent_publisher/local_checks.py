"""Fixed offline verification commands; never a worker-selected shell command.

For disposable qualification only. No claim of OS isolation; production must run
this behind the separately qualified executor boundary. Entire artifact is stdin.
"""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from .contracts import Check, require, verify_bytes
from .retained import encoded


class LocalChecks:
    def __init__(self, commands, *, timeout=10):
        self.commands = dict(commands)
        require(0 < timeout <= 30, 'check_timeout')
        self.timeout = timeout
        for cmd in self.commands.values():
            require(type(cmd) is tuple and cmd and Path(cmd[0]).is_absolute(), 'check_command')

    def run(self, pub, artifact, identity, kept):
        verify_bytes(pub, artifact)
        require(set(self.commands) == set(pub.required_checks), 'check_profile_mismatch')
        checks = []
        for name, command in self.commands.items():
            with tempfile.TemporaryDirectory(prefix='publisher-check-') as root:
                env = {'PATH': '/usr/bin:/bin', 'HOME': root, 'LANG': 'C',
                       'PYTHONDONTWRITEBYTECODE': '1', 'GIT_CONFIG_NOSYSTEM': '1',
                       'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0'}
                with tempfile.TemporaryFile() as log:
                    # The exec wrapper applies a kernel-enforced output-file cap
                    # before the fixed command starts, including descendants.
                    wrapper = ('import os,resource,sys; '
                               'resource.setrlimit(resource.RLIMIT_FSIZE,(1048576,1048576)); '
                               'os.execv(sys.argv[1],sys.argv[1:])')
                    process = subprocess.Popen((sys.executable, '-I', '-c', wrapper, *command), stdin=subprocess.PIPE, stdout=log,
                        stderr=subprocess.STDOUT, cwd=root, env=env, start_new_session=True, close_fds=True)
                    try:
                        process.communicate(artifact, timeout=self.timeout)
                        code, status = process.returncode, 'passed' if process.returncode == 0 else 'failed'
                    except subprocess.TimeoutExpired:
                        code, status = None, 'timed_out'
                    finally:
                        # Contain surviving descendants even if parent exited.
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.wait()
                    log.seek(0)
                    raw = log.read(1024 * 1024 + 1)
                    # Exact cap can mean EFBIG was caught by the child; never
                    # accept a successful exit with potentially truncated proof.
                    if len(raw) >= 1024 * 1024:
                        status = 'output_limit'
                checks.append(Check(name, pub.artifact_sha256, kept.put(encoded({'command': command,
                    'environment': env, 'executable_sha256': __import__('hashlib').sha256(Path(command[0]).read_bytes()).hexdigest()})),
                    kept.put(raw or b'(empty output)'), command, code, status, identity))
        return tuple(checks)
