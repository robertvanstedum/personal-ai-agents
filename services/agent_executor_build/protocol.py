"""Pinned MCP 2025-06-18 tools subset. Only standard-library dependencies."""
import json
import signal
from contextlib import contextmanager

from .tree import Refused
from .tools import Tools

VERSION='2025-06-18'
MAX_RESULT=24576


def schema(properties,required=()):
    return {'type':'object','properties':properties,'required':list(required),'additionalProperties':False}


PATH={'type':'string','maxLength':4096,'description':'Relative isolated task path; no .git or traversal.'}
TEXT={'type':'string','maxLength':8192}
SHA={'type':'string','maxLength':64}
TOOLS=[
 {'name':'build_read','description':'Read bounded UTF-8 text and current digest.',
  'inputSchema':schema({'path':PATH,'offset':{'type':'integer','minimum':0},'length':{'type':'integer','minimum':1,'maximum':2048}},('path','offset','length'))},
 {'name':'build_list','description':'List at most128 entries in one task directory.',
  'inputSchema':schema({'path':PATH},('path',))},
 {'name':'build_write','description':'Replace/create a bounded file only at exact expected digest (absent for new).',
  'inputSchema':schema({'path':PATH,'text':TEXT,'expected_sha256':SHA},('path','text','expected_sha256'))},
 {'name':'build_replace','description':'Replace one unique exact string, guarded by whole-file digest.',
  'inputSchema':schema({'path':PATH,'old':TEXT,'new':TEXT,'expected_sha256':SHA},('path','old','new','expected_sha256'))},
 {'name':'build_delete','description':'Delete one regular task file at exact digest.',
  'inputSchema':schema({'path':PATH,'expected_sha256':SHA},('path','expected_sha256'))},
 {'name':'build_mkdir','description':'Create one directory under an existing task parent.',
  'inputSchema':schema({'path':PATH},('path',))},
 {'name':'build_test_start','description':'Start one registered isolated pytest profile; feedback is provisional, not quality approval.',
  'inputSchema':schema({'name':{'type':'string','maxLength':64}},('name',))},
 {'name':'build_test_status','description':'Read bounded provisional test feedback; does not prove descendant stop.',
  'inputSchema':schema({'run':{'type':'string','maxLength':16},'offset':{'type':'integer','minimum':0,'maximum':1048576}},('run','offset'))},
]
for tool in TOOLS:
 tool['annotations']={'readOnlyHint':tool['name'] in ('build_read','build_list','build_test_status'),
  'destructiveHint':tool['name'] in ('build_write','build_replace','build_delete'),
  'idempotentHint':tool['name'] in ('build_read','build_list','build_test_status'),'openWorldHint':False}


def encode(value):return json.dumps(value,ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('ascii')


def parse(data):
    def unique(pairs):
        out={}
        for key,value in pairs:
            if key in out:raise ValueError('duplicate key')
            out[key]=value
        return out
    return json.loads(data.decode('utf-8'),object_pairs_hook=unique,
                      parse_constant=lambda _:(_ for _ in ()).throw(ValueError('nonfinite')))


def error(identifier,code,message):
    return {'jsonrpc':'2.0','id':identifier,'error':{'code':code,'message':message}}


@contextmanager
def deadline():
    def expired(*_):raise Refused('time_limit')
    previous=signal.signal(signal.SIGALRM,expired)
    signal.setitimer(signal.ITIMER_REAL,2)
    try:yield
    finally:
        signal.setitimer(signal.ITIMER_REAL,0);signal.signal(signal.SIGALRM,previous)


class Session:
    def __init__(self,checkout):
        if type(checkout) is not Tools:raise Refused('fixed_build_tools_required')
        self.checkout=checkout;self.state='new';self.ids=set()

    def handle(self,message):
        if type(message) is not dict:return error(None,-32600,'Invalid request')
        identifier=message.get('id');notification='id' not in message
        if (message.get('jsonrpc')!='2.0' or type(message.get('method')) is not str
                or set(message)-{'jsonrpc','id','method','params'}):
            return None if notification else error(None,-32600,'Invalid request')
        params=message.get('params',{})
        if type(params) is not dict:return None if notification else error(identifier,-32602,'Invalid params')
        method=message['method']
        if notification:
            if method=='notifications/initialized' and self.state=='initializing':self.state='ready'
            # This serial bounded server has no in-flight operation when reading
            # the next notification. Unknown/completed cancellation is ignored.
            return None
        if not ((type(identifier) is int and abs(identifier)<=9007199254740991)
                or (type(identifier) is str and 0<len(identifier)<=128)):
            return error(None,-32600,'Invalid request ID')
        if identifier in self.ids:return error(identifier,-32600,'Duplicate request ID')
        if len(self.ids)>=256:raise Refused('session_limit')
        self.ids.add(identifier)
        if method=='ping':return {'jsonrpc':'2.0','id':identifier,'result':{}}
        if method=='initialize':
            if (self.state!='new' or type(params.get('protocolVersion')) is not str
                    or type(params.get('capabilities')) is not dict or type(params.get('clientInfo')) is not dict
                    or not all(type(params['clientInfo'].get(k)) is str for k in ('name','version'))):
                return error(identifier,-32602,'Invalid initialization')
            self.state='initializing'
            return {'jsonrpc':'2.0','id':identifier,'result':{'protocolVersion':VERSION,
                'capabilities':{'tools':{'listChanged':False}},
                'serverInfo':{'name':'minimoi-build-tools','version':'1.0.0'}}}
        if self.state!='ready':return error(identifier,-32600,'Session not initialized')
        if method=='tools/list':
            if set(params)-{'_meta'}:return error(identifier,-32602,'Invalid params')
            return {'jsonrpc':'2.0','id':identifier,'result':{'tools':TOOLS}}
        if method!='tools/call':return error(identifier,-32601,'Method not found')
        if (set(params)-{'name','arguments','_meta'} or type(params.get('name')) is not str
                or params.get('name') not in {t['name'] for t in TOOLS}
                or type(params.get('arguments',{})) is not dict):
            return error(identifier,-32602,'Invalid tool call')
        try:
            with deadline():
                result=self.checkout.call(params['name'],params.get('arguments',{}))
                payload=encode(result)
                if len(payload)>MAX_RESULT:raise Refused('output_limit')
            result={'content':[{'type':'text','text':payload.decode('ascii')}],'isError':False}
        except (Refused,OSError,UnicodeError) as exc:
            # Fixed vocabulary only; no host paths, OS errors or content echoed.
            code=str(exc) if isinstance(exc,Refused) else 'entry_unavailable'
            result={'content':[{'type':'text','text':code}],'isError':True}
        return {'jsonrpc':'2.0','id':identifier,'result':result}
