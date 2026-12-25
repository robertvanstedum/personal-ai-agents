"""With spending reserved, the portal still gets Master Craftsman's run id before the rest of the reply.

Tools bind to the run id in the relay's first line. On staging (22 to 23 December 2026) the spend step read the
whole streamed reply looking for a cost, so that line arrived when the reply ended and every tool call was refused."""
import requests

from minimoi_portal.guild_ui.mc.openclaw import OpenClawMasterCraftsman


class _Relay:
    """A relay stream that gives one line a read and notes how far it has been read."""

    def __init__(self, lines):
        self.lines, self.given = list(lines), 0

    def read(self, size=-1):
        if not self.lines:
            return b""
        self.given += 1
        return self.lines.pop(0)


def test_the_run_line_is_not_read_by_the_spend_step(tmp_path, monkeypatch):
    for name, value in {"MINIMOI_TURN_SPEND": "1", "MINIMOI_TURN_SPEND_ROOT": str(tmp_path / "spend"),
                        "MINIMOI_TURN_SPEND_DAILY_CAP": "1", "MINIMOI_TURN_SPEND_BOUND_USD": "0.4",
                        "MINIMOI_TURN_SPEND_TASK_CAP": "1"}.items():
        monkeypatch.setenv(name, value)
    relay = _Relay([b'{"t":"run","id":"chatcmpl_1"}\n', b'{"t":"delta","text":"first"}\n'])

    def post(url, **kwargs):
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/x-ndjson; charset=utf-8"
        response.raw = relay
        return response

    backend = OpenClawMasterCraftsman("http://relay:1/v1", "t", http_get=lambda *a, **k: None, http_post=post)
    response = backend._post_completion("http://relay:1/v1/chat/completions", work_ref="w", route_ref="r",
                                        data=b"{}", headers={}, stream=True)
    assert relay.given == 0                        # nothing read before the portal's own reader starts
    assert next(response.iter_lines()) == b'{"t":"run","id":"chatcmpl_1"}'
    assert relay.lines                             # the rest of the reply is still to come
