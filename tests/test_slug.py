import pytest

from app import normalize_slug


@pytest.mark.parametrize("raw,expected", [
    ("Hello World", "hello-world"),
    ("  Trim me  ", "trim-me"),
    ("Café crème", "cafe-creme"),
    ("Straße über Köln", "strasse-uber-koln"),
    ("a   b---c", "a-b-c"),
    ("!!!", "post"),
    ("", ""),
    (None, ""),
])
def test_normalize_slug(raw, expected):
    assert normalize_slug(raw) == expected
