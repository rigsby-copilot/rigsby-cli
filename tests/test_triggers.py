import json

import pytest

from rigsby_client.watch import triggers as tr
from rigsby_client.watch.triggers import DEFAULT_TRIGGERS, TriggerMatcher, extract_code


def matcher():
    return TriggerMatcher(DEFAULT_TRIGGERS), None


@pytest.mark.parametrize("url", [
    "https://signin.aws.amazon.com/signin?redirect_uri=https%3A%2F%2Fconsole.aws.amazon.com",
    "https://acme-prod.signin.aws.amazon.com/console",
    "https://d-1234567890.awsapps.com/start/#/",
    "https://us-east-1.signin.aws/platform/login",
    "https://ap-southeast-2.signin.aws.amazon.com/oauth?client_id=arn%3Aaws%3Asignin",
])
def test_aws_sign_in_pages_match(url):
    m, _ = matcher()
    match = m.observe(url)
    assert match is not None and match.trigger.name == "aws"


@pytest.mark.parametrize("url", [
    "https://console.aws.amazon.com/ec2/home",
    "https://aws.amazon.com/",
    "https://evil.com/signin.aws.amazon.com",
    "https://signin.aws.amazon.com.evil.com/",
    None,
    "about:blank",
])
def test_other_pages_do_not_match(url):
    m, _ = matcher()
    assert m.observe(url) is None


def test_one_offer_per_visit():
    m, _ = matcher()
    login = "https://signin.aws.amazon.com/signin"
    assert m.observe(login) is not None
    assert m.observe(login + "?step=mfa") is None      # same visit
    assert m.observe("https://ap-southeast-2.signin.aws.amazon.com/oauth") is None  # redirect, same visit
    assert m.observe(None) is None                     # switched to another app and back
    assert m.observe(login) is None
    m.observe("https://console.aws.amazon.com")
    assert m.observe(login) is not None                # signed out and came back: offered again


def test_account_hint_from_alias():
    m, _ = matcher()
    match = m.observe("https://acme-prod.signin.aws.amazon.com/console")
    assert "acme-prod" in match.objective
    plain = matcher()[0].observe("https://signin.aws.amazon.com/signin")
    assert "looks like" not in plain.objective and "AWS" in plain.objective


@pytest.mark.parametrize("text,code", [
    ("Amazon Web Services (rahul@acme): 482 913", "482913"),
    ("AWS (acme-prod): 482913", "482913"),
    ("GitHub (Rahul-Baradol): 123-456", "123456"),
    ("Code 12345678 for Okta", "12345678"),
    ("Opened Authenticator but found no AWS entry", None),
])
def test_extract_code(text, code):
    assert extract_code(text) == code


def test_custom_triggers_file(tmp_path, monkeypatch):
    path = tmp_path / "triggers.json"
    path.write_text(json.dumps([{
        "name": "github", "hosts": ["github.com"], "title": "GitHub 2FA",
        "question": "Get your GitHub code?", "objective": "Get my GitHub code from Microsoft Authenticator{account_hint}",
    }]))
    monkeypatch.setattr(tr, "triggers_path", lambda: path)
    names = [t.name for t in tr.load_triggers()]
    assert names == ["aws", "github"]


def test_region_is_not_an_account_hint():
    m, _ = matcher()
    match = m.observe("https://ap-southeast-2.signin.aws.amazon.com/oauth")
    assert match is not None and "looks like" not in match.objective
    assert "us-gov-west-1" not in matcher()[0].observe("https://us-gov-west-1.signin.aws.amazon.com/").objective
