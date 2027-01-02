"""Production admission stays off unless every production flag matches."""
import os
import unittest
from unittest.mock import patch

from core.assurance_host import command_surface_on, cos_environment_allowed, host_kind
from core import assurance_commands as commands
from services.assurance.autonomous import DevTransport, RejectedInput


STAGING = {
    "MINIMOI_ASSURANCE": "1",
    "MINIMOI_ENV": "staging",
    "MINIMOI_ROLE": "standby",
    "BASE_URL": "https://dev.minimoi.ai",
}
PRODUCTION = {
    "MINIMOI_ASSURANCE": "1",
    "MINIMOI_ENV": "prod",
    "MINIMOI_ROLE": "production",
    "BASE_URL": "https://minimoi.ai",
}


class ProductionHost(unittest.TestCase):
    def test_staging_and_production_need_every_matching_flag(self):
        self.assertEqual(host_kind(STAGING), "staging")
        self.assertEqual(host_kind(PRODUCTION), "production")
        self.assertTrue(command_surface_on(PRODUCTION))
        mixed = dict(PRODUCTION, MINIMOI_ENV="staging")
        self.assertIsNone(host_kind(mixed))
        missing = dict(PRODUCTION)
        missing.pop("MINIMOI_ASSURANCE")
        self.assertIsNone(host_kind(missing))
        self.assertTrue(cos_environment_allowed("prod", PRODUCTION))
        self.assertFalse(cos_environment_allowed("dev", PRODUCTION))
        self.assertTrue(cos_environment_allowed("dev", STAGING))

    def test_production_command_surface_accepts_owner_and_refuses_other_host(self):
        env = dict(PRODUCTION, MINIMOI_ASSURANCE_OWNER="robert", MINIMOI_ASSURANCE_SOCKET="fixture")
        with patch.object(commands, "_send", return_value={"ok": True, "request_id": "a" * 32, "status": "queued"}):
            with patch.dict(os.environ, env, clear=False):
                self.assertTrue(commands.active())
                reply = commands.command("MC", "robert", "c", "t", "Run SA39-LIVE")
                self.assertNotEqual(reply, commands.OFF_LIVE)
        with patch.dict(os.environ, dict(PRODUCTION, BASE_URL="https://dev.minimoi.ai"), clear=False):
            self.assertFalse(commands.active())

    def test_autonomous_adapter_allows_production_only_when_host_matches(self):
        class Prod:
            base_url = "https://minimoi.ai"

            def ask(self, *a):
                return {}

        with patch.dict(os.environ, PRODUCTION, clear=False):
            transport = DevTransport(Prod())
            self.assertEqual(transport.session.base_url, "https://minimoi.ai")
        with patch.dict(os.environ, STAGING, clear=False):
            with self.assertRaises(RejectedInput):
                DevTransport(Prod())


if __name__ == "__main__":
    unittest.main()
