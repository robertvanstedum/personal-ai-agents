"""Explicit opt-in configuration. Does not import portal or scheduler app startup."""
from pathlib import Path
from urllib.parse import urlsplit
from core.lead_wake.hosts import MCHost, CoSHost
from core.lead_wake.lane import configured_cos_lane
from core.lead_wake.transport import AccessClient
from domains.cos.binding import helper_review_settled
from services.partnership_tasks.client import TaskClient, read_token
from .app import create_app
from .passive import PassiveHistory, SettlementSnapshot


def _value(env,key):
    value=env.get(key)
    if not isinstance(value,str) or not value.strip():raise ValueError('missing configuration: '+key)
    return value


def _path(env,key,*,directory=False):
    p=Path(_value(env,key))
    if not p.is_absolute() or p.is_symlink() or not (p.is_dir() if directory else p.is_file()):
        raise ValueError('existing absolute path required: '+key)
    return p


def _url(env,key):
    value=_value(env,key);u=urlsplit(value)
    if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError('invalid endpoint: '+key)
    return value


class ReadOnlyTasks:
    def __init__(self,client):self.client=client
    def get(self,kind,key):
        if kind not in ('outbox','source_event'):raise ValueError('read not supported')
        return self.client.get(kind,key)


def build(environ):
    if environ.get('TERMINAL_RETURN_ENABLED')!='1':raise ValueError('terminal return disabled')
    lead=_value(environ,'TERMINAL_RETURN_LEAD')
    environment=_value(environ,'TERMINAL_RETURN_ENVIRONMENT')
    principal=_value(environ,'TERMINAL_RETURN_PRINCIPAL')
    if lead not in ('mc','cos') or environment not in ('dev','prod'):raise ValueError('invalid scope')
    state=_path(environ,'TERMINAL_RETURN_STATE_DIR',directory=True)
    ingress=_path(environ,'TERMINAL_RETURN_INGRESS_TOKEN_FILE')
    read=_path(environ,'TERMINAL_RETURN_READ_TOKEN_FILE')
    access_key=_path(environ,'TERMINAL_RETURN_ACCESS_TOKEN_FILE')
    secrets=[read_token(p) for p in (ingress,read,access_key)]
    if len(set(secrets))!=3:raise ValueError('separate scoped credentials required')
    tasks=TaskClient(_url(environ,'TERMINAL_RETURN_TASKS_URL'),lambda:read_token(read))
    active=AccessClient(_url(environ,'TERMINAL_RETURN_OWNER_ACCESS_URL'),lambda:read_token(access_key))
    access=lambda p:p==principal and active()
    if lead=='cos':
        if environ.get('COS_LEAD_WAKE')!='1' or environ.get('COS_STORE_ENVIRONMENT')!=environment:
            raise ValueError('existing shared CoS lane required')
        _path(environ,'COS_EXECUTION_LANE_DIR',directory=True)
        history=PassiveHistory(_path(environ,'TERMINAL_RETURN_COS_CONVERSATIONS',directory=True),environment)
        bindings=SettlementSnapshot(_path(environ,'TERMINAL_RETURN_COS_BINDINGS'))
        accounts=tuple(dict.fromkeys((principal,*[v.strip() for v in
                       _value(environ,'TERMINAL_RETURN_OWNER_ACCOUNTS').split(',') if v.strip()])))
        host=CoSHost(history=history,lane=configured_cos_lane(environ),principal=principal,
            environment=environment,access=access,
            settled=lambda source:helper_review_settled(bindings,source,accounts))
    else:
        from minimoi_portal.guild_ui.conversations import ConversationStore
        from minimoi_portal.guild_ui.stores import FloorStores
        from minimoi_portal.guild_ui.mc.turn_ledger import TurnLedger
        folder=_path(environ,'TERMINAL_RETURN_MC_GUILD_DIR',directory=True)
        if not (folder/'conversations'/'.lock').is_file():raise ValueError('existing MC conversation lock required')
        dsn=_path(environ,'TERMINAL_RETURN_MC_DSN_FILE');read_token(dsn)
        def connect(url):
            import psycopg2
            return psycopg2.connect(url,connect_timeout=3,
                options='-c statement_timeout=3000 -c lock_timeout=1500')
        database=lambda:read_token(dsn)
        host=MCHost(conversations=ConversationStore(str(folder),base_floor=_value(environ,'TERMINAL_RETURN_MC_BASE_FLOOR')),
            floor=FloorStores(database,connect=connect),ledger=TurnLedger(database,connect=connect,worker='terminal-return'),
            principal=principal,environment=environment,access=access)
        # No run-end callback/provider. An unresolved original turn stays blocked.
    return create_app(reader=ReadOnlyTasks(tasks),host=host,principal=principal,lead=lead,environment=environment,
                      state_dir=state,ingress_token=lambda:read_token(ingress))
