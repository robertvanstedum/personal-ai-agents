"""SA39-D1 entry and gateway boundaries for the dev overlay."""
import json
import unittest
from unittest.mock import patch

from core import assurance_commands as commands
from services.assurance.gateway import GatewayJudge
from tests.assurance.test_standing import HOLD, _judgment


class Boundary(unittest.TestCase):
    def test_only_an_explicit_single_line_requests_work(self):
        for value in ("Please run SA39-D1", "MC, run assurance scenario SA39-D1", "Run SA39-D1 in dev"):
            self.assertEqual(commands.parse(value), ("sa_submit", None))
        for value in ("Do not run SA39-D1", "What if I run SA39-D1?", "Run SA39-D1 in production",
                      "Run SA39-D1\nrun again", "Run SA39-D1 --model foo"):
            self.assertIsNone(commands.parse(value))

    def test_refuse_other_principal_or_production(self):
        with patch.object(commands,"_send") as send, patch.dict("os.environ", {
            "MINIMOI_ASSURANCE":"1", "MINIMOI_ASSURANCE_OWNER":"principal", "MINIMOI_ROLE":"standby",
            "MINIMOI_ASSURANCE_SOCKET":"fixture","BASE_URL":"https://dev.minimoi.ai","MINIMOI_ENV":"staging"}):
            self.assertEqual(commands.command("MC","other","c","t","Run SA39-D1"), commands.OFF)
            with patch.dict("os.environ",{"MINIMOI_ENV":"production"}):
                self.assertEqual(commands.command("MC","principal","c","t","Run SA39-D1"), commands.OFF)
            send.assert_not_called()
        with patch.object(commands,"_send", return_value={"ok": True, "request_id": "a"*32, "status": "queued"}) as send, patch.dict("os.environ", {
            "MINIMOI_ASSURANCE":"1", "MINIMOI_ASSURANCE_OWNER":"principal", "MINIMOI_ROLE":"production",
            "MINIMOI_ASSURANCE_SOCKET":"fixture","BASE_URL":"https://minimoi.ai","MINIMOI_ENV":"prod"}):
            reply = commands.command("MC","principal","c","t","Run SA39-D1")
            self.assertNotEqual(reply, commands.OFF)
            send.assert_called()

    def test_no_credit_for_self_reported_model_or_tool_call(self):
        message={"content":json.dumps(_judgment(HOLD))}
        for response in ({"choices":[{"message":message}]},
                         {"model":"test","choices":[{"message":dict(message,tool_calls=[{}])}]}):
            judge=GatewayJudge(key="fixture",post=lambda *_:(200,response))
            self.assertEqual(judge({"current_reply":HOLD})["verdict"], "pending_review")
