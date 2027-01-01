import time

import pytest

from kellerlicht.engine import Show
from kellerlicht.fixtures import Library


@pytest.fixture
def show(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    s.execute('Patch Fixture 1 Thru 2 Type "Dimmer" Address 1.1')
    s.execute("Fixture 1 At 100")
    s.execute("Store Sequence 5 Cue 1")
    s.execute("Fixture 1 At 50")
    s.execute('Store Sequence 5 Cue 2 Fade 4')
    s.execute("Fixture 2 At 100")
    s.execute("Store Sequence 6 Cue 1")
    return s


def test_lists_only_running_sequences(show):
    assert show.state()["running"] == []
    show.execute("Go Sequence 5")
    show.execute("Go Sequence 6")
    assert [(r["sequence"], r["cue"]) for r in show.running_state()] == [(5, 1), (6, 1)]
    show.execute("Off Sequence 5")
    assert [r["sequence"] for r in show.running_state()] == [6]
    show.execute("Off")
    assert show.running_state() == []


def test_next_cue_wraps_like_go(show):
    show.execute("Go Sequence 5")
    r = show.running_state()[0]
    assert (r["next"], r["first"]) == (2, True)
    show.execute("Go Sequence 5")
    r = show.running_state()[0]
    assert (r["cue"], r["next"], r["first"]) == (2, 1, False)
    show.execute("Go Sequence 6")
    assert show.running_state()[1]["next"] is None        # nur eine Cue


def test_fade_and_elapsed(show):
    show.execute("Go Sequence 5")
    show.execute("Go Sequence 5")
    start = show.sequences[5].fade_start
    r = show.running_state(start + 1)[0]
    assert (r["elapsed"], r["fade"], r["fade_left"]) == (1, 4, 3)
    r = show.running_state(start + 60)[0]
    assert (r["elapsed"], r["fade_left"]) == (60, 0)


def test_executors_on_other_pages_and_without(show):
    show.execute("Assign Sequence 5 Executor 2.210")
    show.execute("Delete Executor 202")
    show.execute("Go Sequence 5")
    show.execute("Go Sequence 6")
    assert [r["executors"] for r in show.running_state(time.monotonic())] == [["1.201", "2.210"], []]


def test_output_shows_swap(show):
    show.execute("Go Sequence 5")
    show.press_sequence(6, "swap", True)
    assert [(r["sequence"], r["output"], r["flash"]) for r in show.running_state()] == [(5, 0, False), (6, 100, True)]
    show.press_sequence(6, "swap", False)
    assert [(r["sequence"], r["output"]) for r in show.running_state()] == [(5, 100)]
