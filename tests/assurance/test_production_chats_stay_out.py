"""Production test chats are marked and stay out of the Vault."""
import unittest

from core.assurance_discussions import vault_chat_allowed


class ProductionTestChatsStayOut(unittest.TestCase):
    def test_marked_production_chats_stay_out_of_the_vault(self):
        self.assertFalse(vault_chat_allowed(
            marked=True, title="uat-abcd SA39-LIVE", instance="production", environment="prod"))
        self.assertFalse(vault_chat_allowed(
            marked=True, title="uat-abcd SA39-D1", instance="production", environment="prod"))
        self.assertTrue(vault_chat_allowed(
            marked=False, title="ordinary owner chat", instance="production", environment="prod"))
        self.assertFalse(vault_chat_allowed(
            marked=True, title="uat-abcd SA39-LIVE", instance="dev", environment="dev"))
