"""A builder in a meeting reads the owner's planning files: only those, only cleaned, only while both partners may."""
import threading
from types import SimpleNamespace

import pytest

from core.occurrences import meeting_files as F
from core.occurrences.meeting_files import CLOSED, GAP, Files
from minimoi_portal.guild_ui import meeting_work
from tests.shared_files.test_working_files import env_for, run, view, world  # noqa: F401  (world is a fixture)

PLAN = "initiatives/INIT-2026-0038-cube/PLAN.md"


@pytest.fixture
def files(world):  # noqa: F811
    world[0].put(PLAN, "# The Cube plan\nThe zebra step waits for the drill.\nRobert's interview is on Friday.\nThen we ship.\n")
    world[0].put("initiatives/INIT-2026-0003-x/career-review-zebra.md", "zebra")
    world[0].put("initiatives/INIT-2026-0003-x/notes_career_zebra.md", "zebra")
    world[0].put("initiatives/INIT-2026-0003-x/people.md", "\n".join(["recruiter zebra call"] * 30))
    world[0].put("operations/OPS-1/only-hidden.md", "work\nsalary giraffe\nwork")
    run(world)
    return Files(SimpleNamespace(view=view(world), allowed=lambda actor, owner: owner == "robert"), "robert")


def test_a_file_is_found_and_opened_without_its_private_line(files):
    found = files.find(["zebra"])
    assert PLAN in found and "The zebra step waits" in found
    whole = files.open(PLAN)
    assert f"waits for the drill.\n{GAP}\nThen we ship." in whole and "interview" not in whole and "Friday" not in whole
    assert files.open(F.REF.search(found).group()) == whole


def test_career_files_and_files_full_of_it_stay_closed_and_unnamed(files):
    found = files.find(["zebra"])
    assert "INIT-2026-0003" not in found
    for name in ("career-review-zebra.md", "notes_career_zebra.md", "people.md"):
        assert files.open("initiatives/INIT-2026-0003-x/" + name) == CLOSED
    assert "none found" in files.find(["giraffe"])          # it stands only in a private line: the name is not given either


def test_the_excerpt_is_where_the_words_meet_last():
    low = "zebra " + "x" * 900 + " zebra step " + "y" * 900 + " the zebra step now " + "z" * 900 + " step"
    assert low[F.best_place(low, ["zebra", "step"]):].find("the zebra step now") in range(0, 90)
    assert F.best_place("nothing", ["zebra"]) == 0


def test_nothing_outside_the_copy_and_no_made_up_name(files):
    for bad in ("../../etc/passwd", "/etc/passwd", "initiatives/none.md", "wf1-" + "0" * 24):
        assert "no such planning file" in files.open(bad), bad


def test_withdrawing_it_from_one_partner_ends_it_for_builders(files):
    for left in ("MC", "CoS"):
        files.working.allowed = lambda actor, owner, left=left: actor == left
        assert "not open to you now" in files.find(["zebra"]) and "not open to you now" in files.open(PLAN)


def test_a_search_answers_in_time_and_says_how_far_it_came(files, monkeypatch):
    files.look_s = -1                                                     # no time for any text: names only, and said so
    by_name = files.find(["cube", "plan"])
    assert PLAN in by_name and "only the newest 0 of" in by_name
    assert "what the older ones hold is unknown" in files.find(["drill"])
    files.look_s = 5
    assert PLAN in files.find(["drill"]) and "unknown" not in files.find(["drill"])
    files.working.view.look = lambda *a: 1 / 0
    assert "unknown, not nothing" in files.find(["drill"])


def test_most_of_the_words_are_enough_and_the_best_comes_first(files):
    found = files.find(["cube", "zebra", "guests"])
    assert PLAN in found and "none found" in files.find(["zebra", "guests", "lions"])


def test_reading_ahead_happens_once_and_not_without_the_right(files, monkeypatch):
    calls = []
    files.working.view.look = lambda *a: calls.append(a) or {"read": 1, "texts": 1}
    monkeypatch.setattr(F, "_warmed", [float("-inf")])
    for allowed, seen in ((False, 0), (True, 1), (True, 1)):
        files.working.allowed = lambda *a, allowed=allowed: allowed
        files.warm()
        for t in threading.enumerate():
            if t.name == "meeting-files-warm":
                t.join(5)
        assert len(calls) == seen


def test_a_long_file_opens_with_its_beginning_and_its_latest_part(world):  # noqa: F811
    world[0].put(PLAN, "OLDEST " + "a" * (4 * F.PAGE) + " LATEST")
    run(world)
    text = Files(SimpleNamespace(view=view(world), allowed=lambda *a: True), "robert").open(PLAN)
    assert "OLDEST" in text and text.endswith("LATEST") and "may be long out of date" in text and len(text) < F.PAGE + 600


def test_long_files_come_in_parts(world):  # noqa: F811
    world[0].put(PLAN, "a" * F.PAGE + "THE END")
    run(world)
    files = Files(SimpleNamespace(view=view(world), allowed=lambda *a: True), "robert")
    assert f"offset {F.PAGE}" in files.open(PLAN) and files.open(PLAN, F.PAGE).endswith("THE END")


def test_the_switch_and_the_register_decide(world, tmp_path):  # noqa: F811
    world[0].put(PLAN, "zebra")
    run(world)
    env = env_for(world, tmp_path)
    assert meeting_work.planning_files(env) is None
    assert meeting_work.planning_files({"MINIMOI_MEETING_FILES": "1"}) is None                      # on, but this host has no copy
    env["MINIMOI_MEETING_FILES"] = "1"
    assert "zebra" in meeting_work.planning_files(env, "fixture").open(PLAN)
    assert "not open to you now" in meeting_work.planning_files(env, "someone").open(PLAN)          # another owner's meeting
