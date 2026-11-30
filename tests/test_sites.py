import pytest

from rigsby_client import sites
from rigsby_client.memory_repo import MemoryRepo


@pytest.fixture
def repo(tmp_path):
    return MemoryRepo(tmp_path / "memory").ensure()


def do(repo, text, url=None, opened=None):
    return sites.handle(text, lambda: repo, current_url=lambda: url,
                        open_url=lambda u: (opened.append(u) if opened is not None else None) or True)


@pytest.mark.parametrize("text", ["remember this site as Grafana", "Remember this site as Grafana in the memory.md.",
                                  "please save the current page as \"Grafana\"", "bookmark this tab as <Grafana>"])
def test_remembers_the_open_site(repo, text):
    assert do(repo, text, "https://g.example.com/d/1?orgId=2").ok
    assert repo.notes() == ["Site: Grafana is https://g.example.com/d/1?orgId=2"]


def test_a_second_time_updates_it_and_keeps_other_notes(repo):
    repo.add_note("I like tea")
    do(repo, "remember this site as grafana", "https://old.example.com")
    assert "Updated" in do(repo, "remember https://new.example.com/x as Grafana").message
    assert repo.notes() == ["I like tea", "Site: Grafana is https://new.example.com/x"]


@pytest.mark.parametrize("text", ["open grafana", "Open Grafana.", "can you open the graf ana site please", "go to grafana",
                                  "show me grafana", "where is grafana?", "what's grafana", "grafana", "pull up grafana in my browser"])
def test_asking_for_it_opens_it(repo, text):
    do(repo, "remember this site as Grafana", "https://g.example.com/")
    opened = []
    assert do(repo, text, opened=opened).ok and opened == ["https://g.example.com/"]


@pytest.mark.parametrize("text", ["fix the bug in grafana", "open grafana on my phone", "open slack", "remember I like tea",
                                  "remember this site", "tell Priya grafana is down"])
def test_anything_else_is_for_the_agent(repo, text):
    do(repo, "remember this site as Grafana", "https://g.example.com/")
    opened = []
    assert do(repo, text, opened=opened) is None and opened == []


def test_no_browser_in_front(repo):
    outcome = do(repo, "remember this site as grafana", None)
    assert not outcome.ok and repo.notes() == []


def test_credentials_in_links_are_left_out(repo):
    outcome = do(repo, "remember this site as x", "https://u:p@e.com/a?tab=1&access_token=SECRET&q=a%20b#id_token=SECRET")
    assert repo.notes() == ["Site: x is https://e.com/a?tab=1&q=a%20b"] and "credential" in outcome.message
    do(repo, "remember this site as y", "https://e.com/#/board/2")
    assert repo.notes()[-1] == "Site: y is https://e.com/#/board/2"


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "chrome://settings", "https://e.com/" + "x" * 600])
def test_unsuitable_links_are_refused(repo, url):
    assert not do(repo, "remember this site as x", url).ok and repo.notes() == []


def test_only_web_links_in_notes_are_opened(repo):
    repo.add_note("Site: evil is file:///Applications/Calculator.app")
    assert do(repo, "open evil") is None
