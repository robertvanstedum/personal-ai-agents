"""Fresh observation-only transactions. No authority constructors or migrations."""
from contextlib import contextmanager
from .agent_work_journal import Unavailable


class CurrentPin:
    def __init__(self,connect,*,installation,environment,epoch,principal):
        if not callable(connect) or not all(isinstance(v,str) and v for v in (installation,environment,epoch,principal)):
            raise ValueError('trusted connection and pin required')
        self.connect=connect
        self.pin=(installation,environment,epoch,principal)

    def check(self,cur,scope):
        if (scope.installation,scope.environment,scope.epoch,scope.principal)!=self.pin:
            raise Unavailable('scope_unavailable')
        cur.execute('''SELECT restore_epoch::text FROM guild.mc_installations
            WHERE installation=%s AND environment=%s''',self.pin[:2])
        if cur.fetchone()!=(scope.epoch,):raise Unavailable('scope_unavailable')

    @contextmanager
    def transaction(self,scope):
        conn=None
        try:
            conn=self.connect()
            # Factory must return a fresh dedicated connection; never borrow a writer.
            conn.set_session(readonly=True,isolation_level='READ COMMITTED',autocommit=False)
            with conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout='1000ms'")
                cur.execute("SET LOCAL lock_timeout='250ms'")
                self.check(cur,scope)
                yield cur
                self.check(cur,scope)
        finally:
            if conn is not None:
                try:conn.rollback()
                finally:conn.close()

    def __call__(self,scope):
        try:
            with self.transaction(scope):pass
            return True
        except Exception:return False
