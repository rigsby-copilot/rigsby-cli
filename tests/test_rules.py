"""Browser rules in memory.md (watch/rules.py)."""
import pytest

from rigsby_client.watch.browser import BrowserWatcher
from rigsby_client.watch.rules import MemoryRules, RuleMatcher, extract_code, parse_rule, parse_rules

AWS = ("If the site opened is these, https://signin.aws.amazon.com, *.awsapps.com, "
       "then prompt to open the microsoft authenticator")


def matches(note, url):
    return RuleMatcher([parse_rule(note)]).observe(url) is not None


@pytest.mark.parametrize("note", [
    AWS,
    f'"{AWS}"',
    "When I open signin.aws.amazon.com or acme.awsapps.com, ask me to open the microsoft authenticator.",
    "whenever the url is `signin.aws.amazon.com` (or awsapps.com) offer to open the microsoft authenticator",
])
def test_wordings(note):
    rule = parse_rule(note)
    assert rule is not None and len(rule.sites) == 2
    assert rule.action == "open the microsoft authenticator"


@pytest.mark.parametrize("note", [
    "AWS: the authenticator profile for signin.aws.amazon.com is Mac-M5-Office",
    "If I say company, I mean Alaiy",
    "If I say company, prompt me to pick one",                        # no site
    "If someone writes to me@example.com, ask to reply",              # an address, not a site
    "If the site is github.com, don't do anything",
    "Remember: if the site is github.com then prompt to open Okta",   # not at the start
])
def test_other_notes_are_not_rules(note):
    assert parse_rule(note) is None


def test_memory_text_headings_and_comments():
    rules = parse_rules(f"# Sites\n\n- {AWS}\n<!-- if x.com prompt to y -->\n- Slack: use Acme\n* If the url is okta.com, prompt to open Okta\n")
    assert [r.action for r in rules] == ["open the microsoft authenticator", "open Okta"]


@pytest.mark.parametrize("url", [
    "https://signin.aws.amazon.com/signin?redirect_uri=https%3A%2F%2Fconsole.aws.amazon.com",
    "https://acme-prod.signin.aws.amazon.com/console",
    "https://d-1234567890.awsapps.com/start/#/",
    "https://SIGNIN.AWS.AMAZON.COM/",
])
def test_sites_and_subdomains_match(url):
    assert matches(AWS, url)


@pytest.mark.parametrize("url", [
    "https://console.aws.amazon.com/ec2/home",
    "https://awsapps.com/",                         # *. means subdomains only
    "https://evil.com/signin.aws.amazon.com",
    "https://evil.com/?u=https://signin.aws.amazon.com",
    "https://signin.aws.amazon.com.evil.com/",
    "https://notsignin.aws.amazon.com/",
    "https://signin.aws.amazon.com@evil.com/",
    "file:///signin.aws.amazon.com",
    "about:blank", "https://[bad", "https://signin.aws.amazon.com:bad/", "", None,
])
def test_other_pages_do_not_match(url):
    assert not matches(AWS, url)


def test_paths_and_ports():
    note = "If the site is github.com/login, or http://localhost:3000/mfa/, then prompt to open Okta"
    assert matches(note, "https://github.com/login")
    assert matches(note, "https://github.com/login/oauth?x=1")
    assert not matches(note, "https://github.com/loginx")
    assert not matches(note, "https://github.com/")
    assert matches(note, "http://localhost:3000/mfa")
    assert not matches(note, "http://localhost:4000/mfa")


ACCESS = "If the site opened is https://github.com/*/settings/access, then prompt to open Microsoft Authenticator"


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/rigsby-copilot/rigsby-cli/settings/access", True),
    ("https://github.com/rigsby-copilot/rigsby-cli/settings/access/new?x=1", True),
    ("https://github.com/rigsby-copilot/rigsby-cli/settings/access?query=a#b", True),
    ("https://github.com/rigsby-copilot/rigsby-cli/settings", False),
    ("https://github.com/rigsby-copilot/rigsby-cli/settings/accessx", False),
    ("https://github.com/settings/access", False),             # * is at least one character
    ("https://github.com/a/b?next=/c/settings/access", False),  # only the path counts
    ("https://evil.com/github.com/a/b/settings/access", False),
])
def test_wildcards_in_a_path(url, expected):
    assert matches(ACCESS, url) is expected


def test_several_wildcards_and_special_characters():
    note = "If the site is x.com/a.b/*/c/*/d, prompt to open Okta"
    assert matches(note, "https://x.com/a.b/1/c/2/3/d") and matches(note, "https://x.com/a.b/1/c/c/d/d")
    assert not matches(note, "https://x.com/aXb/1/c/2/d") and not matches(note, "https://x.com/a.b/1/c/d")
    assert matches("If the site is github.com/settings/*, prompt to open Okta", "https://github.com/settings/keys")
    slow = "If the site is x.com/*a*a*a*a*a*b, prompt to open Okta"
    assert not matches(slow, "https://x.com/" + "a" * 20_000)


def test_one_offer_per_visit():
    m = RuleMatcher([parse_rule(AWS)])
    login = "https://signin.aws.amazon.com/signin"
    assert m.observe(login) is not None
    assert m.observe(login + "?step=mfa") is None
    assert m.observe("https://ap-southeast-2.signin.aws.amazon.com/oauth") is None  # redirect, same visit
    assert m.observe(None) is None                                                  # another app and back
    assert m.observe(login) is None
    m.observe("https://console.aws.amazon.com")
    assert m.observe(login) is not None


def test_the_objective_has_the_host_but_not_the_rest_of_the_address():
    match = RuleMatcher([parse_rule(AWS)]).observe("https://acme.signin.aws.amazon.com/x?token=secret#frag")
    assert match.rule.question == "Open the microsoft authenticator?"
    assert match.objective.startswith("Open the microsoft authenticator.")
    assert "acme.signin.aws.amazon.com" in match.objective
    assert "secret" not in match.objective and "/x" not in match.objective


def test_rules_follow_the_file(tmp_path):
    path, log = tmp_path / "memory.md", []
    rules = MemoryRules(lambda: path, log=log.append)
    assert rules.current() == [] and "isn't watched" in log[-1]
    path.write_text(f"- {AWS}\n")
    assert len(rules.current()) == 1 and "signin.aws.amazon.com" in log[-1]
    path.write_text(f"- {AWS}\n- Slack: use Acme\n")
    assert len(rules.current()) == 1 and len(log) == 2  # the rules are the same: nothing to say
    path.unlink()
    assert rules.current() == []


def test_an_edit_doesnt_offer_again_on_the_same_visit():
    m = RuleMatcher(parse_rules(AWS))
    assert m.observe("https://signin.aws.amazon.com/")
    m.rules = parse_rules(f"- If the site is okta.com prompt to open Okta\n- {AWS}")
    assert m.observe("https://signin.aws.amazon.com/") is None


def test_without_rules_the_browser_is_not_read(monkeypatch):
    watcher = BrowserWatcher(on_url=lambda url: None, wanted=lambda: False)
    monkeypatch.setattr(watcher, "current_url", lambda: pytest.fail("read the browser"))
    watcher.poll()


@pytest.mark.parametrize("text,code", [
    ("Amazon Web Services (rahul@acme): 482 913", "482913"),
    ("AWS (acme-prod): 482913", "482913"),
    ("GitHub (Rahul-Baradol): 123-456", "123456"),
    ("Code 12345678 for Okta", "12345678"),
    ("Opened Authenticator but found no AWS entry", None),
])
def test_extract_code(text, code):
    assert extract_code(text) == code
