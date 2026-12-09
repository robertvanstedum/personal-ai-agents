"""The owner is told who really does a card's work: a simulated worker is never reported as a build (chain break 8, 9 Dec)."""
from services.partnership_tasks.find_work import worker_words


def test_a_simulated_worker_is_said_plainly():
    card = {"workers": {"builder": {"actor": "fakework", "route": "fakework"}}}
    words = worker_words(card)
    assert "simulated" in words and "nothing is built" in words and "claude" not in words.lower()


def test_a_real_worker_names_actor_and_route():
    assert worker_words({"workers": {"reviewer": {"actor": "claude-code", "route": "claude-code.subscription"}}}) \
        == "reviewer: claude-code on claude-code.subscription"


def test_no_card_says_nothing():
    assert worker_words(None) is None and worker_words({}) is None and worker_words({"workers": "x"}) is None
