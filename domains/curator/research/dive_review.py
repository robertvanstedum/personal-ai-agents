"""The challenger review of a Dive, which says when it did not complete.

Serves the Dive generator. Uses the shared ChallengerService unchanged; the calls,
prompts and models are its own. This module only reads the replies more tolerantly
and records whether the review was finished.
"""
import json
import logging

from domains.guild.services.challenger import ChallengerService

log = logging.getLogger("challenger")

RETRY_NOTE = ("\n\nYour previous reply could not be read as JSON. Return only the JSON object, with every "
              "quotation mark and line break inside a string escaped.")


def read_json(raw: str, opening: str):
    """The first JSON value that begins with `opening`, or None. Words or fences around it and raw line breaks
    inside its strings are accepted: a long essay inside a JSON string often comes with them."""
    start = (raw or '').find(opening)
    if start < 0:
        return None
    try:
        return json.JSONDecoder(strict=False).raw_decode(raw, start)[0]
    except ValueError:
        return None


def is_decided(data, n_points: int) -> bool:
    """True when a final reply holds a text and, if points were raised, a decision on at least one of them."""
    if not isinstance(data, dict) or not isinstance(data.get('final'), str) or not data['final'].strip():
        return False
    decisions = data.get('decisions')
    if n_points == 0:
        return True
    return (isinstance(decisions, list)
            and all(isinstance(d, dict) and isinstance(d.get('challenge_index'), int) for d in decisions)
            and any(0 <= d['challenge_index'] < n_points for d in decisions))


class DiveReview(ChallengerService):
    """Runs the challenger exchange. The result carries `review_complete`: False means the text returned is the
    first draft and no point was accepted or rejected, whatever the counts say. At most one extra paid call is
    made, and only when the final reply cannot be read."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._last_request = None
        self._decided = False

    def run(self, *args, **kwargs):
        self._decided = False
        result = super().run(*args, **kwargs)
        result.review_complete = bool(result.enabled and not result.error and self._decided)
        return result

    def _call_anthropic(self, model: str, prompt: str, max_tokens: int = 4000) -> str:
        self._last_request = (model, prompt, max_tokens)
        return super()._call_anthropic(model, prompt, max_tokens=max_tokens)

    def _parse_challenge_points(self, raw: str) -> list[dict]:
        points = read_json(raw, '[')
        if not isinstance(points, list):
            # The shared service would carry on with no points and pay for a review of nothing.
            raise ValueError("the challenger's points could not be read")
        return super()._parse_challenge_points(json.dumps(points))

    def _parse_final(self, result) -> None:
        n_points = len(result.challenge_points)
        data = read_json(result.final_raw, '{')
        if not is_decided(data, n_points):
            log.warning("The final review could not be read; asking once more")
            model, prompt, max_tokens = self._last_request
            result.final_raw = self._call_anthropic(model, prompt + RETRY_NOTE, max_tokens=max_tokens)
            data = read_json(result.final_raw, '{')
        if not is_decided(data, n_points):
            log.warning("The final review could not be read twice; the first draft stands, unreviewed")
            result.final = result.first_pass
            return
        result.final_raw = json.dumps(data)
        super()._parse_final(result)
        self._decided = True
