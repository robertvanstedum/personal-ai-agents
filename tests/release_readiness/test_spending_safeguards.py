"""Spending safeguards (T08): plan exhaustion, unpriced attempts, cap races, delayed usage and stopped work.

Every case counts the paid requests that left and where they went. The shared allowance ledger and the helper's model
call are the real ones; the gateway is a stand-in function, the clock is set by the test, and races and kills use real
processes. The last section checks the launch policy that keeps a plan sign-in from turning into API billing.
Nothing here reaches a network, a provider or a host."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core.mc_delegation_runner import cost, launch, launch_env  # noqa: E402
from services.helper_seats import spend, worker  # noqa: E402

GATEWAY = "http://gateway.invalid:4000/v1"
MODEL = "helper-model-on-the-plan"
DAY = 1_797_000_000 - (1_797_000_000 % 86400)          # a midnight, UTC


class Answer:
    def __init__(self, status=200, body=None, location=None):
        self.status_code, self.body, self.headers = status, body, ({"Location": location} if location else {})

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        if self.body is None:
            raise ValueError("no JSON")
        return self.body


OK = {"choices": [{"message": {"content": "done"}}], "model": MODEL}


class Gateway:
    """What left: every request, with its destination, model and options."""
    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def __call__(self, url, **kwargs):
        self.sent.append({"url": url, "model": json.loads(kwargs["data"])["model"], "redirects": kwargs.get("allow_redirects"),
                          "timeout": kwargs.get("timeout")})
        answer = self.answers.pop(0) if self.answers else Answer(200, OK)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def seat(tmp_path):
    key = tmp_path / "gateway.key"
    key.write_text("stand-in\n")
    clock = Clock(DAY + 12 * 3600)
    env = {"HELPER_MODEL": MODEL, "HELPER_GATEWAY_URL": GATEWAY, "HELPER_GATEWAY_KEY_FILE": str(key)}

    class Seat:
        root = tmp_path / "spend"
        environ = env

        def ledger(self, daily_cap=1.00):
            return spend.Ledger(self.root, daily_cap=daily_cap, clock=clock)

        def call(self, gateway, key, *, task="task-1", task_cap=0.25, daily_cap=1.00, environ=None, prompt="q"):
            return worker.call_model(self.ledger(daily_cap), prompt=prompt, purpose="test", task_id=task, key=key,
                                     task_cap=task_cap, environ=environ or env, post=gateway)

        def rows(self):
            return {p.stem: json.loads(p.read_text()) for p in self.root.glob("????-??-??/*.json")}
    seat = Seat()
    seat.clock = clock
    return seat


def only_the_gateway(gateway):
    assert all(s["url"] == GATEWAY + "/chat/completions" and s["model"] == MODEL and s["redirects"] is False
               and s["timeout"] for s in gateway.sent), gateway.sent


# ── plan exhaustion ──────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", [402, 429, 500, 529])
def test_an_exhausted_plan_ends_the_call_with_one_request_and_no_other_route(seat, status):
    gateway = Gateway(Answer(status, {"error": {"message": "plan limit reached; add API credits to continue"}}))
    with pytest.raises(RuntimeError):
        seat.call(gateway, "task-1-1-1")
    assert len(gateway.sent) == 1                                   # no retry, no second model, no other address
    only_the_gateway(gateway)
    row = seat.rows()["task-1-1-1"]
    assert row["actual_usd"] is None and row["bound_usd"] == 0.25      # unknown spend stays reserved, in full
    assert seat.ledger().spent_today() == 0.25


def test_after_an_exhausted_plan_the_same_work_cannot_buy_another_attempt(seat):
    gateway = Gateway(Answer(429, {}))
    with pytest.raises(RuntimeError):
        seat.call(gateway, "task-1-1-1")
    with pytest.raises(spend.AlreadyCalled):
        seat.call(gateway, "task-1-1-1")                            # the same call again
    with pytest.raises(spend.CapReached):
        seat.call(gateway, "task-1-1-2")                            # the task's next call: its allowance is still held
    assert len(gateway.sent) == 1


def test_an_answer_that_points_somewhere_else_is_not_followed(seat):
    gateway = Gateway(Answer(307, None, location="https://api.provider.invalid/v1/chat/completions"))
    with pytest.raises(ValueError):
        seat.call(gateway, "task-1-1-1")
    assert len(gateway.sent) == 1
    only_the_gateway(gateway)
    assert seat.ledger().spent_today() == 0.25


def test_the_helper_has_one_way_out_and_it_is_the_gateway():
    source = "".join(p.read_text() for p in sorted((ROOT / "services/helper_seats").glob("*.py")))
    assert source.count(".post(") == 0 and source.count("post(environ[\"HELPER_GATEWAY_URL\"]") == 1
    for word in ("api.anthropic.com", "api.openai.com", "api.x.ai", "import anthropic", "import openai", "_API_KEY"):
        assert word not in source, word


# ── unpriced attempts ────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_call_with_no_price_evidence_is_charged_the_whole_task_allowance(seat):
    gateway = Gateway()
    assert seat.call(gateway, "task-1-1-1") == "done"
    row = seat.rows()["task-1-1-1"]
    assert row["bound_usd"] == 0.25 and row["actual_usd"] == 0.25 and row["estimate"] is True
    with pytest.raises(spend.CapReached):
        seat.call(gateway, "task-1-1-2")
    assert len(gateway.sent) == 1


@pytest.mark.parametrize("bound,error", [(None, ValueError), ("0", spend.CapReached), ("-0.01", ValueError),
                                         ("nan", ValueError), ("inf", ValueError), ("free", ValueError),
                                         ("0.21", spend.CapReached)])
def test_a_shared_allowance_without_a_usable_price_sends_nothing(seat, bound, error):
    environ = {**seat.environ, "HELPER_LEAD_REVIEW_RESERVE_USD": "0.05"}
    if bound is not None:
        environ["HELPER_MODEL_CALL_BOUND_USD"] = bound
    gateway = Gateway()
    with pytest.raises(error):
        seat.call(gateway, "task-1-1-1", environ=environ)
    assert gateway.sent == [] and seat.rows() == {}


@pytest.mark.parametrize("value", [True, "1.00", None, float("nan"), float("inf"), -1])
def test_an_allowance_that_is_not_an_amount_is_refused_before_any_work(seat, value):
    with pytest.raises((ValueError, TypeError)):
        spend.Ledger(seat.root, daily_cap=value)
    with pytest.raises((ValueError, TypeError)):
        seat.ledger().reserve("k1", bound_usd=value, task_spent=0.0, task_cap=0.25, purpose="t", task_id="task-1")


def test_a_request_too_large_to_price_is_never_reserved_or_sent(seat):
    gateway = Gateway()
    with pytest.raises(worker.RequestTooLarge):
        seat.call(gateway, "task-1-1-1", prompt="x" * (worker.MAX_REQUEST_BYTES + 1))
    assert gateway.sent == [] and seat.rows() == {}


def test_every_request_carries_an_output_limit(seat):
    seen = {}

    def gateway(url, **kwargs):
        seen.update(json.loads(kwargs["data"]))
        return Answer(200, OK)
    seat.call(gateway, "task-1-1-1")
    assert seen["max_tokens"] == worker.MAX_OUTPUT_TOKENS and seen["model"] == MODEL


# ── cap races, with real processes ───────────────────────────────────────────────────────────────────────────────────

RACER = r'''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
from services.helper_seats import spend, worker
root, log, key, task, task_cap, daily_cap, go = sys.argv[2:9]
class Answer:
    status_code = 200
    def raise_for_status(self): pass
    def json(self): return {"choices": [{"message": {"content": "done"}}]}
def post(url, **kwargs):
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    os.write(fd, (key + "\n").encode()); os.close(fd)
    if len(sys.argv) > 9:                                   # hold the call open, as a slow provider would
        open(sys.argv[9], "w").close()
        time.sleep(600)
    return Answer()
while not os.path.exists(go):
    time.sleep(0.005)
environ = {"HELPER_MODEL": "m", "HELPER_GATEWAY_URL": "http://gateway.invalid", "HELPER_GATEWAY_KEY_FILE": log + ".key"}
try:
    worker.call_model(spend.Ledger(root, daily_cap=float(daily_cap)), prompt="q", purpose="race", task_id=task, key=key,
                      task_cap=float(task_cap), environ=environ, post=post)
    print("called")
except spend.CapReached as cap:
    print("cap:" + str(cap))
except spend.AlreadyCalled:
    print("already")
'''


def race(seat, tmp_path, entries, daily_cap):
    """entries: (key, task, task_cap). All start together. Returns each one's outcome and the requests that left."""
    script, log, go = tmp_path / "racer.py", tmp_path / "requests.log", tmp_path / "go"
    script.write_text(RACER)
    Path(str(log) + ".key").write_text("stand-in\n")
    racers = [subprocess.Popen([sys.executable, "-B", str(script), str(ROOT), str(seat.root), str(log), key, task,
                                str(task_cap), str(daily_cap), str(go)], stdout=subprocess.PIPE, text=True)
              for key, task, task_cap in entries]
    time.sleep(0.4)
    go.touch()
    outcomes = [r.communicate(timeout=60)[0].strip() for r in racers]
    return outcomes, (log.read_text().split() if log.exists() else [])


def test_many_callers_racing_for_one_tasks_allowance_get_exactly_one_call(seat, tmp_path):
    outcomes, sent = race(seat, tmp_path, [(f"task-1-1-{n}", "task-1", 0.25) for n in range(8)], daily_cap=10)
    assert outcomes.count("called") == 1 and outcomes.count("cap:task") == 7, outcomes
    assert len(sent) == 1


def test_many_tasks_racing_for_the_days_last_allowance_never_exceed_it(seat, tmp_path):
    outcomes, sent = race(seat, tmp_path, [(f"task-{n}-1-1", f"task-{n}", 0.25) for n in range(8)], daily_cap=0.75)
    assert outcomes.count("called") == 3 and outcomes.count("cap:day") == 5, outcomes
    assert len(sent) == 3 and len(set(sent)) == 3
    assert spend.Ledger(seat.root, daily_cap=0.75).spent_today() <= 0.75 + 1e-9


def test_the_same_call_started_many_times_at_once_runs_once(seat, tmp_path):
    outcomes, sent = race(seat, tmp_path, [("task-1-1-1", "task-1", 0.25)] * 6, daily_cap=10)
    assert outcomes.count("called") == 1 and outcomes.count("already") == 5, outcomes
    assert sent == ["task-1-1-1"]


# ── delayed usage ────────────────────────────────────────────────────────────────────────────────────────────────────

def reserve(seat, key, task="task-1", bound=0.10, task_cap=0.25, daily_cap=1.00):
    return seat.ledger(daily_cap).reserve(key, bound_usd=bound, task_spent=0.0, task_cap=task_cap, purpose="t", task_id=task)


def test_usage_that_has_not_arrived_is_counted_in_full_until_it_does(seat):
    first = reserve(seat, "k1")
    assert seat.ledger().spent_today() == 0.10
    spend.Ledger.settle(first, 0.02)
    assert seat.ledger().spent_today() == pytest.approx(0.02)
    reserve(seat, "k2")
    reserve(seat, "k3")
    with pytest.raises(spend.CapReached):
        reserve(seat, "k4")                                         # 0.02 + 0.10 + 0.10 held: 0.10 more would pass 0.25


def test_usage_still_unknown_at_midnight_keeps_its_hold_on_the_task(seat):
    seat.clock.now = DAY + 86400 - 5
    reserve(seat, "k1", bound=0.20)
    seat.clock.now = DAY + 86400 + 5                                   # the next day, the answer never came
    assert seat.ledger().spent_today() == 0
    with pytest.raises(spend.CapReached) as cap:
        reserve(seat, "k2", bound=0.10)
    assert str(cap.value) == "task"
    assert sorted(p.parent.name for p in seat.root.glob("????-??-??/*.json")) == [time.strftime("%Y-%m-%d", time.gmtime(DAY))]


def test_usage_that_arrives_after_midnight_and_a_restart_settles_the_original_day(seat):
    seat.clock.now = DAY + 86400 - 5
    marker = reserve(seat, "k1", bound=0.20)
    seat.clock.now = DAY + 86400 + 3600
    spend.Ledger.settle(Path(str(marker)), 0.07)                    # another process, no shared memory
    assert json.loads(marker.read_text())["actual_usd"] == 0.07
    reserve(seat, "k2", bound=0.18)                                 # 0.07 + 0.18 fits the task's 0.25
    with pytest.raises(spend.CapReached):
        reserve(seat, "k3", bound=0.01)


def test_two_different_figures_for_one_call_cannot_both_stand(seat):
    marker = reserve(seat, "k1")
    spend.Ledger.settle(marker, 0.04)
    spend.Ledger.settle(marker, 0.04)                               # the same figure delivered twice changes nothing
    for other in (0.0, 0.01, 0.09):
        with pytest.raises(ValueError):
            spend.Ledger.settle(marker, other)
    assert json.loads(marker.read_text())["actual_usd"] == 0.04


def test_late_usage_above_the_estimate_is_counted_and_stops_further_spend(seat):
    marker = reserve(seat, "k1", task="task-1", bound=0.10, daily_cap=0.50)
    spend.Ledger.settle(marker, 0.45)                               # the bill was higher than the estimate
    assert seat.ledger(0.50).spent_today() == pytest.approx(0.45)
    with pytest.raises(spend.CapReached) as cap:
        reserve(seat, "k2", task="task-2", bound=0.10, daily_cap=0.50)
    assert str(cap.value) == "day"


@pytest.mark.parametrize("figure", [-0.01, float("nan"), float("inf"), True, "0.01", None])
def test_a_usage_figure_that_is_not_an_amount_releases_nothing(seat, figure):
    marker = reserve(seat, "k1")
    with pytest.raises((ValueError, TypeError)):
        spend.Ledger.settle(marker, figure)
    assert json.loads(marker.read_text())["actual_usd"] is None and seat.ledger().spent_today() == 0.10


@pytest.mark.parametrize("damage", ["", "{", '{"task_id": "task-9"}', '{"task_id": "task-9", "bound_usd": -1, "actual_usd": null}',
                                    '{"task_id": "task-9", "bound_usd": "free", "actual_usd": null}'])
def test_a_damaged_record_blocks_spending_and_is_never_read_as_zero(seat, damage):
    marker = reserve(seat, "k1")
    marker.write_text(damage)
    gateway = Gateway()
    with pytest.raises(Exception) as refusal:
        seat.call(gateway, "task-2-1-1", task="task-2")
    assert not isinstance(refusal.value, (spend.CapReached, spend.AlreadyCalled))
    assert gateway.sent == []
    with pytest.raises(Exception):
        seat.ledger().spent_today()


# ── stopped work ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_worker_killed_while_the_provider_is_answering_is_charged_and_never_repeats_the_call(seat, tmp_path):
    script, log, go, sent = tmp_path / "racer.py", tmp_path / "requests.log", tmp_path / "go", tmp_path / "sent"
    script.write_text(RACER)
    Path(str(log) + ".key").write_text("stand-in\n")
    go.touch()
    child = subprocess.Popen([sys.executable, "-B", str(script), str(ROOT), str(seat.root), str(log), "task-1-1-1", "task-1",
                              "0.25", "1.0", str(go), str(sent)], stdout=subprocess.PIPE, text=True)
    deadline = time.time() + 30
    while not sent.exists() and time.time() < deadline:
        time.sleep(0.02)
    assert sent.exists(), "the stand-in provider was never reached"
    child.send_signal(signal.SIGKILL)                               # Stop, or a crash, with the request in flight
    child.wait(timeout=10)
    seat.clock.now = time.time()                                    # the killed worker ran on the real clock
    assert seat.rows()["task-1-1-1"]["actual_usd"] is None and seat.ledger().spent_today() == 0.25
    gateway = Gateway()
    with pytest.raises(spend.AlreadyCalled):
        seat.call(gateway, "task-1-1-1")                            # the restarted worker meets the same call
    with pytest.raises(spend.CapReached):
        seat.call(gateway, "task-1-1-2")
    assert gateway.sent == [] and log.read_text().split() == ["task-1-1-1"]


@pytest.mark.parametrize("failure", [TimeoutError("read timed out"), ConnectionError("reset"), KeyboardInterrupt()])
def test_a_call_that_ends_without_an_answer_keeps_its_reservation(seat, failure):
    gateway = Gateway(failure)
    with pytest.raises(type(failure)):
        seat.call(gateway, "task-1-1-1")
    assert len(gateway.sent) == 1 and seat.rows()["task-1-1-1"]["actual_usd"] is None
    assert seat.ledger().spent_today() == 0.25


def test_an_answer_that_cannot_be_read_is_still_charged(seat):
    for n, body in enumerate(({}, {"choices": []}, {"choices": [{"message": {}}]}), 1):
        gateway = Gateway(Answer(200, body))
        with pytest.raises((KeyError, IndexError)):
            seat.call(gateway, f"task-{n}-1-1", task=f"task-{n}")
        assert len(gateway.sent) == 1
    assert seat.ledger().spent_today() == pytest.approx(0.75)


def test_a_reservation_exists_on_disk_before_the_request_leaves(seat):
    def gateway(url, **kwargs):
        row = seat.rows()["task-1-1-1"]                             # read at the moment the request would leave
        assert row["bound_usd"] == 0.25 and row["actual_usd"] is None
        return Answer(200, OK)
    assert seat.call(gateway, "task-1-1-1") == "done"


def test_a_ledger_that_cannot_be_written_means_no_request(seat):
    seat.ledger()
    day = seat.root / time.strftime("%Y-%m-%d", time.gmtime(seat.clock.now))
    day.mkdir()
    day.chmod(0o500)
    gateway = Gateway()
    try:
        with pytest.raises(OSError):
            seat.call(gateway, "task-1-1-1")
    finally:
        day.chmod(0o700)
    assert gateway.sent == []


# ── a plan sign-in can never become API billing by itself ────────────────────────────────────────────────────────────

PROVIDER_NAMES = ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "XAI_API_KEY",
                  "GROK_API_KEY", "OPENROUTER_API_KEY", "AWS_BEARER_TOKEN_BEDROCK", "AWS_SECRET_ACCESS_KEY", "LITELLM_MASTER_KEY"]
SWITCHES = ["ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "ANTHROPIC_MODEL"]


@pytest.mark.parametrize("route,tool", [("anthropic.api", "claude-code"), ("openai.api", "codex"), ("xai.api", "grok")])
def test_no_real_provider_api_route_can_be_launched(route, tool):
    with pytest.raises(launch.LaunchRefused) as refused:
        launch.route(route, tool)
    assert "api_route_unqualified" in repr(refused.value) + str(refused.value.args)


def test_the_only_api_routes_that_can_run_are_the_test_ones():
    usable = [name for name, r in launch_env.ROUTES.items() if r["kind"] == "api" and r.get("qualified")]
    assert usable and all(launch_env.ROUTES[name].get("test") is True for name in usable), usable
    assert {name for name, r in launch_env.ROUTES.items() if r["kind"] == "api" and not r.get("test")} == \
        {"anthropic.api", "openai.api", "xai.api"}


@pytest.mark.parametrize("profile", launch_env.PROFILES)
def test_a_provider_key_in_the_parent_never_reaches_a_child(profile):
    parent = {**{name: "stand-in" for name in PROVIDER_NAMES + SWITCHES}, "PATH": "/usr/bin", "HOME": "/home/stand-in"}
    child = launch_env.child_env(environ=parent, profile=profile)
    assert not set(child) & set(PROVIDER_NAMES + SWITCHES), sorted(set(child) & set(PROVIDER_NAMES + SWITCHES))
    assert "PATH" in child


@pytest.mark.parametrize("name", PROVIDER_NAMES)
@pytest.mark.parametrize("profile", launch_env.PROFILES)
def test_a_provider_key_cannot_be_handed_to_a_child_by_name(profile, name):
    with pytest.raises(launch_env.EnvRefused) as refused:
        launch_env.child_env({name: "stand-in"}, environ={"PATH": "/usr/bin"}, profile=profile)
    assert "stand-in" not in str(refused.value)


@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_a_plan_run_is_refused_if_its_environment_holds_a_provider_key(name):
    from core.mc_delegation_runner.subscription import FLAGS, UNIT
    argv = ["/opt/tools/claude", "-p", "brief", *FLAGS]
    units = cost.UNIT_ENFORCERS["claude-code"]
    assert units.apply(argv, {"HOME": "/h", "PATH": "/usr/bin"}, 5, UNIT)[0] == argv
    with pytest.raises(ValueError):
        units.apply(argv, {"HOME": "/h", "PATH": "/usr/bin", name: "stand-in"}, 5, UNIT)


def test_the_plan_limits_refuse_a_dollar_cap_that_is_not_one():
    for cap in (0, -1, float("nan"), float("inf"), True, "5"):
        with pytest.raises(ValueError):
            cost.ClaudeBudget().apply(["claude", "-p", "x"], {}, cap)


# ── what the model gateway does when a provider cannot serve: the facts, pinned ──────────────────────────────────────
# These three do not judge the configuration. They record it, so that the release decision on "no automatic API
# expenditure" is made against what the gateway is set to do, and so that a change to it cannot pass unnoticed.

def gateway_config(name):
    import yaml
    return yaml.safe_load((ROOT / "services/model_gateway" / name).read_text())


@pytest.mark.parametrize("name", ["litellm.prod.yaml", "litellm.staging.yaml"])
def test_every_gateway_route_is_billed_to_a_provider_api_key(name):
    routes = gateway_config(name)["model_list"]
    billed = {r["model_name"]: r["litellm_params"].get("api_key", "") for r in routes
              if not str(r["litellm_params"].get("model", "")).startswith(("ollama", "ollama_chat"))}
    assert billed and all(key.startswith("os.environ/") and key.endswith("_API_KEY") for key in billed.values()), billed
    # No gateway route can use a plan sign-in: a call through the gateway is API expenditure by construction.


@pytest.mark.parametrize("name", ["litellm.prod.yaml", "litellm.staging.yaml"])
def test_the_gateways_automatic_fallbacks_are_exactly_the_three_reviewed_chains(name):
    router = gateway_config(name)["router_settings"]
    assert router["fallbacks"] == [
        {"minimoi-cos-agent": ["minimoi-cos-agent-xai-fast", "minimoi-cos-agent-anthropic"]},
        {"minimoi-voice-intent": ["minimoi-voice-intent-anthropic"]},
        {"minimoi-mc-agent": ["minimoi-anthropic-strong"]}]
    assert router["num_retries"] == 0                               # a failed call is not repeated on the same route


def test_a_gateway_fallback_changes_the_provider_without_asking():
    config = gateway_config("litellm.prod.yaml")
    provider = {r["model_name"]: str(r["litellm_params"]["model"]).split("/")[0] for r in config["model_list"]}
    crossing = [(first, other) for chain in config["router_settings"]["fallbacks"] for first, others in chain.items()
                for other in others if provider[other] != provider[first]]
    assert sorted(crossing) == [("minimoi-cos-agent", "minimoi-cos-agent-anthropic"),
                                ("minimoi-cos-agent", "minimoi-cos-agent-xai-fast"),
                                ("minimoi-mc-agent", "minimoi-anthropic-strong"),
                                ("minimoi-voice-intent", "minimoi-voice-intent-anthropic")]


# ── duplicate events ────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_same_reservation_delivered_again_is_refused_and_counted_once(seat):
    reserve(seat, "k1")
    for _ in range(3):
        with pytest.raises(spend.AlreadyCalled):
            reserve(seat, "k1")
        with pytest.raises(spend.AlreadyCalled):
            reserve(seat, "k1", task="another-task", bound=0.01)     # the identity is the call, whatever else changed
    assert seat.ledger().spent_today() == 0.10 and list(seat.rows()) == ["k1"]


def test_the_same_usage_event_replayed_many_times_is_counted_once(seat):
    marker = reserve(seat, "k1")
    for _ in range(5):
        spend.Ledger.settle(marker, 0.03)
    assert seat.ledger().spent_today() == pytest.approx(0.03) and seat.rows()["k1"]["actual_usd"] == 0.03


def test_a_replayed_reservation_after_its_usage_arrived_does_not_reopen_it(seat):
    marker = reserve(seat, "k1")
    spend.Ledger.settle(marker, 0.03)
    with pytest.raises(spend.AlreadyCalled):
        reserve(seat, "k1")
    assert seat.rows()["k1"]["actual_usd"] == 0.03


def test_a_duplicate_from_yesterday_cannot_be_called_again_today(seat):
    reserve(seat, "k1")
    seat.clock.now += 86400
    with pytest.raises(spend.AlreadyCalled):
        reserve(seat, "k1")
    assert seat.ledger().spent_today() == 0


def test_a_duplicate_call_through_the_worker_sends_one_request(seat):
    class Gateway:
        sent = []

        def __call__(self, url, **kwargs):
            self.sent.append(url)
            raise OSError("no answer")
    gateway = Gateway()
    outcomes = []
    for _ in range(3):
        try:
            seat.call(gateway, "k1")
            outcomes.append("answered")
        except spend.AlreadyCalled:
            outcomes.append("already called")
        except Exception as other:
            outcomes.append(type(other).__name__)
    assert len(gateway.sent) == 1 and outcomes[1:] == ["already called", "already called"], outcomes


# ── a model of the policy question, with made-up inputs ──────────────────────────────────────────────────────────────
# This is not MiniMoi's policy and sets none. It states the two readings side by side so that each can be checked
# against what the gateway is set to do. Routes, ceilings and approvals here are invented for the test.

NO_AUTOMATIC_API_SPEND = {"name": "default", "approved_fallbacks": {}, "ceiling_usd": 0.0}
APPROVED_FALLBACK = {"name": "fallback approved", "ceiling_usd": 2.00,
                     "approved_fallbacks": {"synthetic-lead": ["synthetic-lead-other-provider"]}}


def decide(policy, event, *, spent=0.0, held=0.0, seen=frozenset()):
    """What one event may do under a policy: (action, reason). Unknown usage counts as spent, in full."""
    if event["id"] in seen:
        return "ignore", "duplicate"
    if event.get("stopped"):
        return "stop", "stopped by the owner"
    if event["kind"] != "plan_exhausted":
        return "continue", "on plan"
    route = (policy["approved_fallbacks"].get(event["route"]) or [None])[event.get("attempt", 0):][:1]
    if not route or route[0] is None:
        return "stop", "no approved fallback for this route"
    price = event.get("price_usd")
    if not isinstance(price, (int, float)) or isinstance(price, bool) or price < 0:
        return "stop", "unpriced"
    if spent + held + price > policy["ceiling_usd"] + 1e-12:
        return "stop", "ceiling"
    return "fallback:" + route[0], "approved, shown to the owner"


EXHAUSTED = {"id": "e1", "kind": "plan_exhausted", "route": "synthetic-lead", "price_usd": 0.50}


def test_by_default_an_exhausted_plan_stops_and_spends_nothing():
    assert decide(NO_AUTOMATIC_API_SPEND, EXHAUSTED) == ("stop", "no approved fallback for this route")
    assert decide(NO_AUTOMATIC_API_SPEND, {**EXHAUSTED, "price_usd": 0.0})[0] == "stop"    # free is still not approved


def test_an_approved_fallback_goes_only_to_the_named_route_and_is_shown():
    assert decide(APPROVED_FALLBACK, EXHAUSTED) == ("fallback:synthetic-lead-other-provider", "approved, shown to the owner")
    assert decide(APPROVED_FALLBACK, {**EXHAUSTED, "route": "synthetic-helper"})[0] == "stop"
    assert decide(APPROVED_FALLBACK, {**EXHAUSTED, "attempt": 1})[0] == "stop"             # the chain has one step


@pytest.mark.parametrize("price", [None, "0.5", True, -1])
def test_an_approved_fallback_with_no_usable_price_stops(price):
    assert decide(APPROVED_FALLBACK, {**EXHAUSTED, "price_usd": price}) == ("stop", "unpriced")


def test_an_approved_fallback_stops_at_its_ceiling_counting_usage_that_has_not_arrived():
    assert decide(APPROVED_FALLBACK, EXHAUSTED, spent=1.50)[0].startswith("fallback:")
    assert decide(APPROVED_FALLBACK, EXHAUSTED, spent=1.51) == ("stop", "ceiling")
    assert decide(APPROVED_FALLBACK, EXHAUSTED, spent=1.00, held=0.51) == ("stop", "ceiling")


def test_stop_wins_over_an_approved_fallback_and_a_duplicate_does_nothing():
    assert decide(APPROVED_FALLBACK, {**EXHAUSTED, "stopped": True}) == ("stop", "stopped by the owner")
    assert decide(APPROVED_FALLBACK, EXHAUSTED, seen=frozenset({"e1"})) == ("ignore", "duplicate")
    assert decide(NO_AUTOMATIC_API_SPEND, EXHAUSTED, seen=frozenset({"e1"})) == ("ignore", "duplicate")


def gateway_against(policy, approved):
    """Where the gateway's own settings go beyond a policy: the chains it would follow that the policy does not name."""
    config = gateway_config("litellm.prod.yaml")
    return sorted(f"{first} -> {other}" for chain in config["router_settings"]["fallbacks"]
                  for first, others in chain.items() for other in others if other not in approved.get(first, []))


def test_unresolved_the_gateway_follows_three_chains_that_the_default_reading_does_not_allow():
    """Not a verdict. Under "no automatic API spend" the gateway's four automatic steps are all outside the policy;
    under an approved fallback they are inside it only if the approval names these routes. Which reading is MiniMoi's
    is the owner's decision and is open. This pins the difference so the decision is made against it."""
    steps = ["minimoi-cos-agent -> minimoi-cos-agent-anthropic", "minimoi-cos-agent -> minimoi-cos-agent-xai-fast",
             "minimoi-mc-agent -> minimoi-anthropic-strong", "minimoi-voice-intent -> minimoi-voice-intent-anthropic"]
    assert gateway_against(NO_AUTOMATIC_API_SPEND, {}) == steps
    assert gateway_against(APPROVED_FALLBACK, APPROVED_FALLBACK["approved_fallbacks"]) == steps      # invented routes approve none of them
    named = {"minimoi-cos-agent": ["minimoi-cos-agent-xai-fast", "minimoi-cos-agent-anthropic"],
             "minimoi-voice-intent": ["minimoi-voice-intent-anthropic"], "minimoi-mc-agent": ["minimoi-anthropic-strong"]}
    assert gateway_against(APPROVED_FALLBACK, named) == []          # an approval that names them would cover them


def test_unresolved_the_gateway_has_no_ceiling_of_its_own_in_this_file():
    """The gateway file sets fallbacks but no amount. Any ceiling is held elsewhere (per-key budgets at the provider or
    in the gateway's database), which no offline test here can read."""
    config = gateway_config("litellm.prod.yaml")
    text = json.dumps(config)
    assert "max_budget" not in text and "budget_duration" not in text
