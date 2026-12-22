import json
import subprocess
import unittest
from pathlib import Path

import alias_check

SNAPSHOT = Path(__file__).resolve().parent / "fixtures" / "litellm.prod.yaml"
FIXTURE = """
model_list:
  - model_name: minimoi-xai-strong
    litellm_params: &xai-strong
      model: xai/grok-4.7
  - model_name: minimoi-cos-agent
    litellm_params: {<<: *xai-strong, timeout: 120}
  - model_name: minimoi-missing-hop
    litellm_params: {<<: *not-a-tier, timeout: 30}
"""


class AliasCases(unittest.TestCase):
    def test_main_snapshot_flags_only_the_fast_alias(self):
        rows = alias_check.classify(SNAPSHOT.read_text())
        by_alias = {row["alias"]: row for row in rows}
        fast = by_alias["minimoi-cos-agent-xai-fast"]
        self.assertEqual(fast["model"], "anthropic/claude-opus-5-5")
        self.assertEqual(fast["reason"], "mismatch")
        self.assertEqual(by_alias["minimoi-cos-agent"]["reason"], "neutral")
        self.assertEqual(by_alias["minimoi-cos-agent"]["model"], "xai/grok-4.7")
        self.assertEqual(by_alias["minimoi-cos-agent-anthropic"]["reason"], "match")
        mismatches = [row["alias"] for row in rows if row["reason"] == "mismatch"]
        self.assertEqual(mismatches, ["minimoi-cos-agent-xai-fast"])
        self.assertTrue(all(set(row) == {"alias", "model", "reason", "source_digest"} for row in rows))
        self.assertNotIn("api_key", json.dumps(rows))
        self.assertEqual(rows[0]["source_digest"], "e004b58087965eef9b0ddba91a0be532e856700a")

    def test_fixture_distinguishes_neutral_and_missing(self):
        rows = {row["alias"]: row for row in alias_check.classify(FIXTURE)}
        self.assertEqual(rows["minimoi-cos-agent"]["reason"], "neutral")
        self.assertEqual(rows["minimoi-xai-strong"]["reason"], "match")
        self.assertEqual(rows["minimoi-missing-hop"]["reason"], "missing_target")
        self.assertEqual(rows["minimoi-missing-hop"]["model"], "missing")

    def test_stdin_matches_the_file(self):
        completed = subprocess.run(
            ["python3", "alias_check.py", "-"],
            input=SNAPSHOT.read_text(),
            text=True,
            capture_output=True,
            check=True,
            cwd=Path(__file__).resolve().parent,
        )
        self.assertEqual(json.loads(completed.stdout), alias_check.classify(SNAPSHOT.read_text()))


if __name__ == "__main__":
    unittest.main()
