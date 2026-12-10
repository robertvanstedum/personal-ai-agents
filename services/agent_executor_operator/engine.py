"""Frozen v1 typed trusted adapter surface; no Docker implementation or RPC."""
from typing import Literal,Protocol,TypedDict,NotRequired

MCP_CONFIG='{"mcpServers":{"research":{"command":"/opt/executor-tools/stdio-relay","args":[]}}}'

CLI_ARGV=('/opt/claude/claude','--print','--output-format','json','--permission-mode','dontAsk','--tools','',
    '--allowedTools','mcp__research__research_read','mcp__research__research_list','mcp__research__research_search',
    '--disallowedTools','Read','Grep','Glob','Bash','Edit','Write','Agent','Task','WebFetch','WebSearch',
    '--strict-mcp-config','--mcp-config',MCP_CONFIG,'--setting-sources','',
    '--settings','{"disableAllHooks":true}','--no-session-persistence','--max-turns','8')
TOOLS_ARGV=('/usr/local/bin/python3','-P','-m','services.agent_executor_tools','--checkout','/checkout')
# Root image closure installs immutable /app/services/{__init__,agent_executor_tools/*}.
# Engine sets exactly this Python import configuration; never inherit host/task env.
TOOLS_PYTHON_ENV={'PYTHONPATH':'/app','PYTHONSAFEPATH':'1','PYTHONDONTWRITEBYTECODE':'1'}


class Plan(TypedDict):
    name:str
    role:Literal['cli','tools']
    labels:dict[str,str]
    image:str
    uid:int
    readonly_root:bool
    privileged:bool
    cap_drop:list[str]
    no_new_privileges:bool
    restart:Literal['no']
    pid_mode:Literal['private']
    ipc:Literal['none']
    pids_limit:int
    memory_bytes:int
    memory_swap_bytes:int
    nano_cpus:int
    docker_socket:bool
    host_home:bool
    relay_ref:str
    code_digest:str
    config_digest:str
    network:Literal['none','qualified-subscription-egress']
    checkout_ref:str|None
    auth_ref:str|None
    command_profile:Literal['research-tools-v1','claude-subscription-research-v1','build-tools-v1',
                            'claude-subscription-build-v1','review-tools-v1','claude-subscription-review-v1']
    checkout_readonly:NotRequired[bool]
    egress_digest:NotRequired[str]


class Inspection(TypedDict):
    id:str
    spec:Plan
    stopped:bool
    exit_code:int|None
    descendants_empty:bool


class Engine(Protocol):
    def create(self,plan:Plan)->str: ...
    def find(self,name:str)->dict|None: ...
    def inspect(self,container_id:str)->Inspection: ...
    def start(self,container_id:str,brief:str|None)->None: ...
    def close_input(self,container_id:str)->None: ...
    def stop(self,container_id:str)->None: ...
    def logs(self,container_id:str,limit:int)->tuple[bytes,bytes,bool,bool]: ...
