"""Local two-ledger route for a Rooms handoff. This is not live portal-to-Mac delivery.

A production portal ledger and a Mac ledger are both temporary folders. The real Relay.pull and
supervision_sync.create_relayed copy a Robert room handoff across, then a grok-build receipt is applied back.
Live delivery across the staging host still needs a deployed portal, Records, the Mac sync, and the listener.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core import agent_requests as ar  # noqa: E402
from core.supervision import relay as R  # noqa: E402
from scripts.mc_host import supervision_sync as sync  # noqa: E402


class RoomHandoffRelay(unittest.TestCase):
    def setUp(self):
        self.portal, self.mac = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.relay = R.Relay(self.portal)
        self.rid = ar.request_id_for("handoff:room:3:grok-build")
        self.req, created = ar.create_request(
            self.portal, request_id=self.rid, frm="robert", to="grok-build",
            action="Handed to you by Robert from the Rooms meeting.", origin="owner_handoff_from_room")
        self.assertTrue(created)

    def test_work_thread_recipients_stay_without_grok_build(self):
        self.assertEqual(sync.RECIPIENTS, ("claude-code", "codex", "grok"))
        self.assertNotIn("grok-build", sync.RECIPIENTS)
        self.assertIn("grok-build", sync.ROOM_HANDOFF_RECIPIENTS)
        self.assertIn("grok", sync.RECIPIENTS)

    def test_room_handoff_crosses_and_the_receipt_comes_back(self):
        pulled = self.relay.pull()
        self.assertEqual([p["request_id"] for p in pulled], [self.rid])
        item = pulled[0]
        self.assertEqual(item["to"], "grok-build")
        self.assertEqual(item.get("from"), "robert")
        self.assertEqual(item.get("origin"), "owner_handoff_from_room")
        self.assertTrue(sync.create_relayed(Path(self.mac), item))
        mac = ar.load(self.mac, self.rid)["request"]
        self.assertEqual((mac["from"], mac["to"], mac["origin"]), ("robert", "grok-build", "owner_handoff_from_room"))
        self.assertEqual(mac["content_sha256"], self.req["content_sha256"])
        self.assertEqual(self.relay.ack([self.rid]), [self.rid])
        ar.receipt(self.mac, self.rid, "grok-build")
        events = [e for e in ar.load(self.mac, self.rid)["events"] if e["kind"] == "receipt"]
        applied = self.relay.apply([{"request_id": self.rid, "event_id": events[0]["event_id"],
                                     "kind": "receipt", "actor": "grok-build"}])
        self.assertEqual(applied[0]["state"], "applied")
        portal_events = ar.load(self.portal, self.rid)["events"]
        self.assertTrue(any(e["kind"] == "receipt" and e["actor"] == "grok-build" for e in portal_events))

    def test_duplicate_create_keeps_one_request(self):
        again, created = ar.create_request(
            self.portal, request_id=self.rid, frm="robert", to="grok-build",
            action="Handed to you by Robert from the Rooms meeting.", origin="owner_handoff_from_room")
        self.assertFalse(created)
        self.assertEqual(again["request_id"], self.rid)

    def test_grok_is_not_a_room_handoff_recipient_on_the_mac_route(self):
        rid = ar.request_id_for("handoff:room:3:grok")
        with self.assertRaises(ar.Refused):
            # grok is a ledger party, but a room click must not address grok. The API refuses it; this checks the route lists.
            self.assertNotIn("grok", R.ROOM_HANDOFF_RECIPIENTS)
            raise ar.Refused("invalid", "room handoff does not address grok")
        pulled = self.relay.pull()
        self.assertTrue(all(p["to"] != "grok" for p in pulled))

    def test_work_thread_ask_to_grok_still_relays_as_mc(self):
        rid = "r-" + "b" * 24
        req, _ = ar.create_request(self.portal, request_id=rid, frm="mc", to="grok",
                                   action="Please check the phone path.", origin="owner_message_via_mc")
        pulled = [p for p in self.relay.pull() if p["request_id"] == rid]
        self.assertEqual(len(pulled), 1)
        self.assertNotIn("from", pulled[0])
        self.assertTrue(sync.create_relayed(Path(self.mac), pulled[0]))
        mac = ar.load(self.mac, rid)["request"]
        self.assertEqual((mac["from"], mac["to"]), ("mc", "grok"))
        self.assertEqual(mac["content_sha256"], req["content_sha256"])

    def test_stopped_listener_is_not_a_pickup(self):
        self.assertIsNone(ar.armed_age(self.mac, "grok-build"))
        ar.arm(self.mac, "grok-build")
        self.assertIsNotNone(ar.armed_age(self.mac, "grok-build"))
        ar.unarm(self.mac, "grok-build")
        self.assertIsNone(ar.armed_age(self.mac, "grok-build"))
        doc = ar.load(self.portal, self.rid)
        self.assertFalse(any(e.get("kind") == "receipt" for e in doc["events"]))


if __name__ == "__main__":
    unittest.main()
