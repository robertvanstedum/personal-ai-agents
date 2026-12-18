"""Scope v0.6 staging exclusions. Transport presence is independent of eligibility."""
import os


def restricted():
    return os.environ.get("MINIMOI_ENV") == "staging"


def refusal(agent):
    if restricted() and agent == "grok":
        return "Grok runtime is disabled for staging 1.3. No new request was sent."
    return ""
