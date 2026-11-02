import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "locales"
SRC = ROOT / "frontend" / "src"
PLACEHOLDER = re.compile(r"\{(\w+)\}")
BLOCK_COMMENT = re.compile(r"/\*|\*/")
JSX_COMMENT = re.compile(r"\{/\*")


def flatten(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        else:
            out[key] = v
    return out


@pytest.fixture(scope="module")
def dicts():
    files = sorted(LOCALES.glob("*.json"))
    out = {f.stem: flatten(json.loads(f.read_text(encoding="utf-8"))) for f in files}
    assert {"tr", "en"} <= set(out)
    return out


def _sources():
    files = list(SRC.rglob("*.ts")) + list(SRC.rglob("*.tsx"))
    assert files, "frontend sources not found"
    return {f: f.read_text(encoding="utf-8") for f in files}


def test_same_key_sets(dicts):
    en = set(dicts["en"])
    for lang, d in dicts.items():
        keys = set(d)
        assert keys - en == set(), f"only in {lang}.json: {sorted(keys - en)}"
        assert en - keys == set(), f"missing in {lang}.json: {sorted(en - keys)}"


def test_no_empty_values(dicts):
    for lang, d in dicts.items():
        empty = [k for k, v in d.items() if not isinstance(v, str) or not v.strip()]
        assert not empty, f"{lang}: empty values {empty}"


def test_same_placeholders(dicts):
    for lang, d in dicts.items():
        for key, en_val in dicts["en"].items():
            assert set(PLACEHOLDER.findall(en_val)) == set(PLACEHOLDER.findall(d[key])), f"{lang}:{key}"


def test_no_html_in_translations(dicts):
    for lang, d in dicts.items():
        for k, v in d.items():
            assert not re.search(r"<[a-zA-Z/!]", v), f"{lang}:{k} looks like HTML"


def test_turkish_is_actually_translated(dicts):
    identical = [k for k, v in dicts["tr"].items() if v == dicts["en"][k]]
    assert len(identical) < len(dicts["en"]) * 0.2, identical


def test_every_used_key_exists(dicts):
    namespaces = {k.split(".")[0] for k in dicts["en"]}
    key_re = re.compile(r"[\"']((?:%s)\.[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)[\"']" % "|".join(sorted(namespaces)))
    used = set()
    for text in _sources().values():
        used.update(key_re.findall(text))
    assert len(used) > 100, "key extraction looks broken"
    for lang in dicts:
        missing = sorted(k for k in used if k not in dicts[lang])
        assert not missing, f"{lang}.json is missing keys used in code: {missing}"


def test_no_stale_keys(dicts):
    sources = "\n".join(_sources().values())
    allowed_groups = ("csv.", "lang.")
    unused = [k for k in dicts["en"] if not k.startswith(allowed_groups) and f'"{k}"' not in sources]
    assert not unused, unused


def test_no_dynamic_translation_keys():
    for path, text in _sources().items():
        assert not re.search(r"\bt\(\s*`", text), f"template literal key in {path.name}"
        assert not re.search(r"\bt\(\s*[\"'][^\"']*[\"']\s*\+", text), f"concatenated key in {path.name}"


def test_no_hardcoded_jsx_text():
    jsx_text = re.compile(r">[ \t]*([^<>{}\n;=()]+?)[ \t]*<")
    allowed = re.compile(r"^[\s·•–—→:,.()/%+\-|]*$")
    offenders = []
    for path, text in _sources().items():
        if path.suffix != ".tsx":
            continue
        for m in jsx_text.finditer(text):
            s = m.group(1).strip()
            if re.fullmatch(r"[\w$]+(\.[\w$]+)+", s):
                continue
            if s and not allowed.match(s) and re.search(r"[A-Za-zÇĞİÖŞÜçğıöşü]", s):
                offenders.append(f"{path.name}: {s[:60]}")
    assert not offenders, offenders


def test_no_inner_html():
    for path, text in _sources().items():
        assert "dangerouslySetInnerHTML" not in text, path.name
        assert ".innerHTML" not in text, path.name


def test_reject_codes_have_labels(dicts):
    codes = ["bad_topic", "too_large", "bad_json", "not_object", "missing_field", "unknown_field", "bad_field",
             "future_ts", "id_mismatch", "negative_latency", "storage_error"]
    labels = (SRC / "lib" / "labels.ts").read_text(encoding="utf-8")
    for code in codes:
        assert f'{code}: "reject.{code}"' in labels
        for lang in dicts:
            assert f"reject.{code}" in dicts[lang]


def test_tsx_and_css_have_no_comments():
    for path in list(SRC.rglob("*.tsx")) + list(SRC.rglob("*.css")) + list(SRC.rglob("*.ts")):
        text = path.read_text(encoding="utf-8")
        assert not BLOCK_COMMENT.search(text), path.name
        assert not JSX_COMMENT.search(text), path.name
        if path.suffix != ".css":
            for line in text.splitlines():
                assert not line.lstrip().startswith("//"), f"{path.name}: {line}"


def test_no_v1_concepts_left():
    pattern = re.compile(r"archiver|\bbridge\b|laptop|api/ingest(?!/status)|INGEST_TOKEN|continuous", re.I)
    files = list(_sources()) + list(LOCALES.glob("*.json")) + list((ROOT / "app").glob("*.py"))
    for path in files:
        assert not pattern.search(path.read_text(encoding="utf-8")), path.name
