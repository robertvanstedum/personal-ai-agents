#!/usr/bin/env python3
"""Stand-in for the Grok Build meeting program. No network, no model.

FAKE_GROK_BUILD_MODE:
  ok          one JSON result with text
  tools       JSON that lists a tool call (the runner must refuse)
  slow        sleeps until killed
  signed_out  unused here; the runner checks the sign-in file itself
"""
import json
import os
import sys
import time

mode = os.environ.get("FAKE_GROK_BUILD_MODE", "ok")
if sys.argv[1:2] == ["--version"]:
    print("grok-build-meeting 0.0-test")
    sys.exit(0)
if mode == "slow":
    time.sleep(30)
    sys.exit(0)
if mode == "tools":
    print(json.dumps({"result": "I used a tool.", "tools": ["write"], "usage": {"input_tokens": 4, "output_tokens": 4}}))
    sys.exit(0)
print(json.dumps({"result": "A short useful point from Grok Build.",
                  "usage": {"input_tokens": 20, "output_tokens": 8}}))
