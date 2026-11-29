"""Each profile's memory, rooms and jobs are kept apart on a laptop, and kept after sign-out."""

import json

import pytest

from rigsby_client import profile_store
from rigsby_client.jobs import jobs_dir
from rigsby_client.memory_repo import MemoryRepo, repo_path
from rigsby_client.rooms import rooms_dir
from rigsby_client.server_link import forget_settings, save_settings
from rigsby_core import config

ASHA, BEN = "asha@example.com", "ben@example.com"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("RIGSBY_HOME", str(tmp_path))
    return tmp_path


def sign_in(email):
    save_settings("wss://rigsby.example", b"k" * 32, email, "someone")


def test_signed_out_uses_a_local_folder():
    assert repo_path() == profile_store.profiles_dir() / "local" / "memory"


def test_another_profile_starts_fresh_and_the_first_comes_back():
    sign_in(ASHA)
    assert repo_path().parent == profile_store.profiles_dir() / profile_store.slug(ASHA)
    assert {repo_path().name, rooms_dir().name, jobs_dir().name} == {"memory", "rooms", "jobs"}
    MemoryRepo().ensure().add_note("Asha's note")
    forget_settings()                              # sign out: nothing is deleted
    assert profile_store.saved(ASHA)

    sign_in(BEN)
    assert MemoryRepo().ensure().notes() == []     # a fresh memory for Ben
    MemoryRepo().add_note("Ben's note")
    forget_settings()

    sign_in(ASHA)
    assert MemoryRepo().notes() == ["Asha's note"]  # Asha's, kept as a backup, is back
    assert profile_store.saved(BEN) and not profile_store.saved("carol@example.com")


def test_a_folder_owned_by_another_email_is_never_used():
    sign_in(ASHA)
    owner = profile_store.root() / "owner.json"
    owner.write_text(json.dumps({"email": BEN}))
    with pytest.raises(profile_store.ProfileMismatch):
        repo_path()


def test_data_from_before_goes_to_whoever_was_signed_in():
    legacy = config.config_dir() / "memory"
    legacy.mkdir(parents=True)
    (legacy / "memory.md").write_text("- old note\n")
    sign_in(ASHA)
    assert (repo_path() / "memory.md").read_text() == "- old note\n"
    assert not legacy.exists()


def test_data_from_before_with_nobody_signed_in_is_kept_but_never_handed_on():
    legacy = config.config_dir() / "memory"
    legacy.mkdir(parents=True)
    (legacy / "memory.md").write_text("- someone's note\n")
    repo_path()                                     # signed out
    kept = [p for p in profile_store.profiles_dir().iterdir() if p.name.startswith("unclaimed-")]
    assert len(kept) == 1 and (kept[0] / "memory" / "memory.md").exists()
    sign_in(BEN)
    assert not (repo_path() / "memory.md").exists()
