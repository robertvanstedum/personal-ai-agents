"""The emulated provider. Keeps its own ledger in its own schema, written only by this code.
Slice 1 script: accept everything. Rejections, lost answers and 'cannot say' are slice 2."""
import psycopg
from psycopg.rows import dict_row

from . import common


class ScriptedProvider:
    def __init__(self):
        self.conn = psycopg.connect(common.DSN, autocommit=True, row_factory=dict_row)

    def send(self, key, channel, recipient, body):
        dup = self.conn.execute("SELECT 1 FROM provider.messages WHERE idem_key=%s", (key,)).fetchone() is not None
        row = self.conn.execute(
            "INSERT INTO provider.messages (idem_key, channel, recipient, body, duplicate) VALUES (%s,%s,%s,%s,%s) RETURNING id",
            (key, channel, recipient, body, dup)).fetchone()
        return {"status": "accepted", "ref": f"P-{row['id']}", "duplicate": dup}

    def close(self):
        self.conn.close()
