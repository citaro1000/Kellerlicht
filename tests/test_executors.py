import pytest

from kellerlicht.engine import Show
from kellerlicht.fixtures import Library
from kellerlicht.parser import ParseError


@pytest.fixture
def show(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    s.execute('Patch Fixture 1 Thru 2 Type "Dimmer" Address 1.1')
    return s


def test_store_auto_assigns_first_free_executor(show):
    show.execute("Fixture 1 At 100")
    show.execute("Store Sequence 5 Cue 1")
    show.execute("Fixture 2 At 100")
    show.execute("Store Sequence 6 Cue 1")
    assert show.pages[1] == {201: 5, 202: 6}
    show.execute("Fixture 2 At 50")
    show.execute("Store Sequence 6 Cue 2")     # schon zugewiesen: kein zweiter Executor
    assert show.pages[1] == {201: 5, 202: 6}


def test_executor_go_off_and_fader(show):
    show.execute("Fixture 1 At 100")
    show.execute("Store Sequence 5 Cue 1")
    show.execute("Go Executor 201")
    assert show.render()[1][0] == 255
    show.execute("Executor 201 At 40")
    assert show.render()[1][0] == 102
    show.execute("Off Executor 201")
    assert show.render()[1][0] == 0


def test_assign_pages_and_persistence(show, tmp_path):
    show.execute("Fixture 1 At 100")
    show.execute("Store Sequence 5 Cue 1")
    show.execute("Assign Sequence 5 Executor 2.210")
    show.execute("Page 2")
    show.execute("Go Executor 210")
    assert show.sequences[5].current == 1
    state = show.state()
    assert state["page"] == 2
    assert next(e for e in state["executors"] if e["number"] == 210)["sequence"] == 5
    show.execute("Page -")
    assert show.current_page == 1
    with pytest.raises(ParseError):
        show.execute("Page -")
    reloaded = Show(show.library, tmp_path / "show.json")
    assert reloaded.pages[2][210] == 5


def test_empty_executor_and_unassign(show):
    with pytest.raises(ParseError):
        show.execute("Go Executor 215")
    show.execute("Fixture 1 At 100")
    show.execute("Store Sequence 5 Cue 1")
    show.execute("Delete Executor 201")
    assert 201 not in show.pages[1]
    with pytest.raises(ParseError):
        show.execute("Assign Sequence 99 Executor 201")


def test_delete_sequence_frees_executor(show):
    show.execute("Fixture 1 At 100")
    show.execute("Store Sequence 5 Cue 1")
    show.execute("Delete Sequence 5")
    assert show.pages[1] == {}
