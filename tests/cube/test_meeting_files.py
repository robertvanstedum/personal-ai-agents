"""A builder in a meeting reads the owner's planning files: only those, only cleaned, only while both partners may."""
import threading
from types import SimpleNamespace

import pytest

from core.occurrences import meeting_files as F
from core.occurrences.meeting_files import CLOSED, GAP, SLOW, Files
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
    assert "none that you may read" in files.find(["giraffe"])          # it stands only in a private line: the name is not given either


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


def test_a_slow_search_is_unknown_not_nothing_and_goes_on(files):
    hold, done = threading.Event(), threading.Event()
    real = files.working.view.find

    def slow(*a):
        hold.wait(5)
        try:
            return real(*a)
        finally:
            done.set()
    files.working.view.find, files.wait_s = slow, 0.05
    assert files.find(["zebra"]) == SLOW
    assert files.find(["zebra"]) == SLOW                                # waits for the one that runs, starts no second reading
    hold.set()
    assert done.wait(5)
    files.wait_s = 5
    assert PLAN in files.find(["zebra"])


def test_warming_reads_once_and_not_without_the_right(files, monkeypatch):
    read = threading.Event()
    calls = []
    files.working.view.find = lambda *a: (calls.append(a), read.set())
    monkeypatch.setattr(F, "_searched", [float("-inf")])
    files.working.allowed = lambda *a: False
    files.warm()
    assert not read.wait(0.2)
    files.working.allowed = lambda *a: True
    files.warm()
    assert read.wait(5)
    with F._ONE:
        pass
    files.warm()
    assert len(calls) == 1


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
