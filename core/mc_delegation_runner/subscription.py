"""Claude subscription research protocol. No invoice cap or containment attestation."""
import json
import os
import selectors
import signal
import sys
import time
from pathlib import Path
import subprocess

ROUTE='claude-code.subscription'
UNIT='minutes'
MAX_MINUTES=30
# Native tools execute beside CLI credentials and must stay disabled. The fixed
# relay connects to an independently isolated, credential-free research service.
MCP_CONFIG='{"mcpServers":{"research":{"command":"/opt/executor-tools/stdio-relay","args":[]}}}'
FLAGS=('--output-format','json','--permission-mode','dontAsk','--tools','',
       '--allowedTools','mcp__research__research_read','mcp__research__research_list','mcp__research__research_search',
       '--disallowedTools','Read','Grep','Glob','Bash','Edit','Write','Agent','Task','WebFetch','WebSearch',
       '--strict-mcp-config','--mcp-config',MCP_CONFIG,'--setting-sources','',
       '--settings','{"disableAllHooks":true}', '--no-session-persistence','--max-turns','8')


def argv(binary, prompt):
    if not isinstance(binary,str) or not Path(binary).is_absolute():
        raise ValueError('subscription_binary_not_absolute')
    return [binary,'-p',prompt,*FLAGS]


def _object(pairs):
    out={}
    for key,value in pairs:
        if key in out: raise ValueError('duplicate_json_field')
        out[key]=value
    return out


def document(raw,maximum):
    if not isinstance(raw,bytes) or len(raw)>maximum: raise ValueError('protocol_output_bound')
    value=json.loads(raw.decode('utf-8'),object_pairs_hook=_object,
                     parse_constant=lambda _:(_ for _ in ()).throw(ValueError('nonfinite_json')))
    if type(value) is not dict: raise ValueError('protocol_object_required')
    return value


def auth_status(raw):
    doc=document(raw,16384)
    if doc.get('loggedIn') is not True or doc.get('authMethod')!='claude.ai':
        raise ValueError('subscription_auth_required')
    # Never return email/account/token or infer an API fallback from an error.
    return {'auth_method':'claude.ai','subscription_only':True}


def invocation_qualified():
    """Closed until exact executor credential/containment proof is integrated.

    Neither a CLI allowlist nor an opt-in flag qualifies the shared-UID credential
    boundary. No caller assertion or environment variable can open this gate.
    """
    return False


def environment_ready(env):
    if sys.platform!='linux' or os.geteuid()==0 or env.get('HOME')!='/home/executor':
        raise ValueError('dedicated_linux_executor_required')


def probe_auth(binary, env):
    proc=subprocess.Popen([binary,'auth','status'],env=env,stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True)
    data=bytearray();deadline=time.monotonic()+10
    try:
        with selectors.DefaultSelector() as poll:
            poll.register(proc.stdout,selectors.EVENT_READ)
            while poll.get_map():
                if time.monotonic()>=deadline: raise ValueError('subscription_auth_timeout')
                for key,_ in poll.select(min(.1,max(0,deadline-time.monotonic()))):
                    chunk=os.read(key.fd,min(4096,16385-len(data)))
                    if not chunk: poll.unregister(key.fileobj);break
                    data.extend(chunk)
                    if len(data)>16384: raise ValueError('subscription_auth_output_bound')

    finally:
        # Signal before reaping: never signal a potentially reused process ID.
        # This is not a claim about escaped descendants.
        try: os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError: pass
        except PermissionError:
            # Darwin reports EPERM for a group containing only an exited zombie.
            # Accept only kernel-confirmed leader exit, never infer containment.
            got=os.waitid(os.P_PID,proc.pid,os.WEXITED|os.WNOHANG|os.WNOWAIT)
            if got is None or got.si_code not in (os.CLD_EXITED,os.CLD_KILLED,os.CLD_DUMPED):
                raise
        finally:
            try: proc.wait(timeout=2)
            finally: proc.stdout.close()
    if proc.returncode!=0:
        raise ValueError("subscription_auth_required")
    return auth_status(bytes(data))


def terminal(raw, exit_code):
    doc=document(raw,2*1024*1024)
    if doc.get('type')!='result' or type(doc.get('is_error')) is not bool or not isinstance(doc.get('subtype'),str):
        raise ValueError('subscription_result_invalid')
    if exit_code!=0 or doc['is_error'] or doc['subtype']!='success':
        return {'status':'failed','code':'subscription_cli_error','answer':None}
    if not isinstance(doc.get('result'),str) or not doc['result'].strip():
        raise ValueError('subscription_answer_missing')
    # total_cost_usd is a client estimate, NOT subscription billable USD. Do not
    # settle it into a USD ledger or silently convert it to time usage.
    return {'status':'completed','code':None,'answer':doc['result'],
            'usage_unit':UNIT,'usage_amount':None,'children_stopped':False}
