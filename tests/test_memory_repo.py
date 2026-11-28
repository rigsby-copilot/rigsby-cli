"""The device's memory repository: commits, bundles between devices, merges and conflicts."""
import pytest

from rigsby_client.memory_repo import MemoryConflict, MemoryRepo, MemoryRepoError, combine_additions


def repos(tmp_path, *names):
    return [MemoryRepo(tmp_path / n, name=n, email=f"{n}@x.io").ensure() for n in names]


def sync(source: MemoryRepo, target: MemoryRepo) -> str:
    """What the server does: bundle what the target lacks, apply it there."""
    bundle = source.bundle(target.commits())
    return "up_to_date" if bundle is None else target.apply(bundle)


def test_a_new_device_receives_the_whole_history(tmp_path):
    a, b = repos(tmp_path, "a", "b")
    a.add_note("Slack: use the Acme workspace")
    a.add_note("Home is Indiranagar")
    assert b.head() is None and b.commits() == []
    assert sync(a, b) == "fast_forward"
    assert b.read() == a.read() and b.head() == a.head()
    assert sync(a, b) == "up_to_date" and sync(b, a) == "up_to_date"   # idempotent


def test_fast_forward_both_ways(tmp_path):
    a, b = repos(tmp_path, "a", "b")
    a.add_note("one")
    sync(a, b)
    b.add_note("two")
    assert sync(b, a) == "fast_forward" and a.notes() == ["one", "two"]
    a.forget(1)
    assert sync(a, b) == "fast_forward" and b.notes() == ["two"]


def test_notes_added_on_both_devices_merge_with_both_parents(tmp_path):
    a, b = repos(tmp_path, "a", "b")
    a.add_note("base note")
    sync(a, b)
    a.add_note("from a")
    b.add_note("from b 1")
    b.add_note("from b 2")
    assert sync(a, b) == "merged"
    assert b.notes() == ["base note", "from b 1", "from b 2", "from a"]
    parents = b._out("rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    assert len(parents) == 2 and a.head() in parents
    assert sync(b, a) == "fast_forward" and a.head() == b.head() and a.read() == b.read()
    assert sync(a, b) == sync(b, a) == "up_to_date"


def test_edits_far_apart_merge_cleanly(tmp_path):
    a, b = repos(tmp_path, "a", "b")
    a.commit("# Memory\n\n- first\n- second\n- third\n- fourth\n- fifth\n", "start")
    sync(a, b)
    a.commit("# Memory\n\n- FIRST\n- second\n- third\n- fourth\n- fifth\n", "edit first")
    b.commit("# Memory\n\n- first\n- second\n- third\n- fourth\n- FIFTH\n", "edit fifth")
    assert sync(a, b) == "merged" and b.notes() == ["FIRST", "second", "third", "fourth", "FIFTH"]


def test_a_real_conflict_waits_for_the_user_and_keeps_both_histories(tmp_path):
    a, b = repos(tmp_path, "a", "b")
    a.add_note("Slack: use Acme")
    sync(a, b)
    a.commit("- Slack: use Acme Corp\n", "edit on a")
    b.commit("- Slack: use Globex\n", "edit on b")
    before = b.head()
    assert sync(a, b) == "conflict"
    assert b.head() == before and b.read() == "- Slack: use Globex\n"   # nothing discarded
    c = b.conflict()
    assert c.ours == "- Slack: use Globex\n" and c.theirs == "- Slack: use Acme Corp\n" and c.base == "- Slack: use Acme\n"
    assert "<<<<<<< this device" in c.merged and ">>>>>>> other device" in c.merged
    assert b.state()["conflict"] is True
    with pytest.raises(MemoryRepoError):
        b.add_note("blocked until resolved")
    b.resolve("- Slack: use Acme Corp for work, Globex for the side project\n")
    parents = b._out("rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    assert set(parents) == {before, a.head()} and b.conflict() is None
    assert sync(b, a) == "fast_forward" and a.read() == b.read()


def test_editor_saves_are_checked_against_what_was_loaded(tmp_path):
    (a,) = repos(tmp_path, "a")
    a.add_note("one")
    loaded = a.read()
    a.add_note("added by voice meanwhile")
    with pytest.raises(MemoryConflict):
        a.save(loaded + "- typed\n", base=loaded)
    a.save(a.read() + "- typed\n", base=a.read())
    assert a.notes() == ["one", "added by voice meanwhile", "typed"]


def test_hand_edits_are_committed_before_syncing(tmp_path):
    a, b = repos(tmp_path, "a", "b")
    a.add_note("one")
    (a.path / "memory.md").write_text("- one\n- typed in an editor\n")
    assert sync(a, b) == "fast_forward" and b.notes() == ["one", "typed in an editor"]


def test_combine_additions():
    both_added = "- base\n<<<<<<< ours\n- a\n||||||| base\n=======\n- b\n- a\n>>>>>>> theirs\n"
    assert combine_additions(both_added) == "- base\n- a\n- b\n"
    edited = "<<<<<<< ours\n- x\n||||||| base\n- old\n=======\n- y\n>>>>>>> theirs\n"
    assert combine_additions(edited) is None


def test_a_device_that_took_notes_before_its_first_sync_merges_them(tmp_path):
    a, b = repos(tmp_path, "a", "b")
    a.add_note("from a")
    b.add_note("from b, before ever syncing")
    assert sync(a, b) == "merged"
    assert b.notes() == ["from b, before ever syncing", "from a"]
    assert sync(b, a) == "fast_forward" and a.read() == b.read()


def test_notes_typed_into_a_new_memory_file_are_committed_and_shared(tmp_path):
    """memory.md written by hand before Rigsby ever committed: it must still reach other devices."""
    mine = MemoryRepo(tmp_path / "mine").ensure()
    (mine.path / "memory.md").write_text('- replace "father" with "pappa"\n')
    assert mine.head() is None
    data = mine.bundle([])
    assert data is not None and mine.head() is not None
    other = MemoryRepo(tmp_path / "other").ensure()
    assert other.apply(data) == "fast_forward"
    assert other.notes() == ['replace "father" with "pappa"']
