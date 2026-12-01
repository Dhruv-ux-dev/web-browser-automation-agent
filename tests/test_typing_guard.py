import pytest

from browser_agent.runner import SENSITIVE_WORDS, redacted, typed_fields


@pytest.mark.parametrize(
    ("description", "sensitive"),
    [
        ("Password field", True), ("Enter your PIN", True), ("One-time code", True), ("OTP", True),
        ("Card number", True), ("CVV", True), ("Security code", True), ("Passphrase", True),
        ("Search box", False), ("Username", False), ("Spinach quantity", False), ("Pinterest link", False),
        ("Email address", False), ("Topic", False),
    ],
)
def test_sensitive_descriptions(description, sensitive):
    assert bool(SENSITIVE_WORDS.search(description)) is sensitive


def test_typed_fields():
    assert typed_fields("browser_type", {"target": "e1", "text": "x"}) == [{"target": "e1", "text": "x"}]
    form = {"fields": [{"target": "e1", "type": "textbox", "value": "a"}, {"target": "e2", "type": "checkbox"},
                       "junk"]}
    assert typed_fields("browser_fill_form", form) == [{"target": "e1", "type": "textbox", "value": "a"}]
    assert typed_fields("browser_click", {"target": "e1"}) == []


def test_redacted_hides_typed_values():
    assert redacted("browser_type", {"target": "e1", "text": "secret"})["text"] == "••••••"
    form = redacted("browser_fill_form", {"fields": [{"target": "e1", "value": "secret"}]})
    assert form["fields"][0]["value"] == "••••••"
    assert redacted("browser_click", {"target": "e1"}) == {"target": "e1"}
