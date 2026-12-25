"""Notifier: clean text before it is posted to Discord.

Run:  python -m pytest tests/test_notifier_sanitise.py
"""
from regtrace.pipeline.notifier import sanitise


def test_normal_text_is_unchanged():
    text = "calculate_fine() changed days_late > 0 to days_late > 1, so 1 day late is no longer fined."
    assert sanitise(text) == text


def test_removes_everyone_and_here():
    out = sanitise("Hey @everyone and @here, look! @EVERYONE")
    assert "@everyone" not in out.lower() and "@here" not in out.lower()
    assert "Hey" in out and "look!" in out


def test_removes_user_role_and_channel_mentions():
    out = sanitise("Ask <@123456789012345678>, <@!123456789012345678> or <@&987654321098765432> in <#111111111111111111>.")
    assert "<@" not in out and "<#" not in out
    assert out.startswith("Ask")


def test_replaces_links():
    out = sanitise("See https://evil.example/login?x=1 and http://a.b/c then www.bad.example now")
    assert "http" not in out and "www." not in out
    assert out.count("[link removed]") == 3
    assert out.endswith("now")


def test_cuts_long_text():
    out = sanitise("a" * 3000)
    assert len(out) <= 1500 and out.endswith("...")


def test_empty_and_none():
    assert sanitise("") == ""
    assert sanitise(None) == ""
