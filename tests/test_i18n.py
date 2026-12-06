import json
from pathlib import Path

LOCALES = Path(__file__).resolve().parent.parent / "locales"


def _keys(data, prefix=""):
    out = set()
    for k, v in data.items():
        path = f"{prefix}{k}"
        if isinstance(v, dict):
            out |= _keys(v, path + ".")
        else:
            out.add(path)
    return out


def _load(lang):
    return json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))


def test_locales_have_same_keys_as_english():
    en = _keys(_load("en"))
    for lang in ("fr", "de"):
        other = _keys(_load(lang))
        assert not en - other, f"{lang}.json is missing: {sorted(en - other)[:10]}"
        assert not other - en, f"{lang}.json has extra keys: {sorted(other - en)[:10]}"
