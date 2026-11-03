import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import check_no_comments as checker


def findings_for(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return checker.file_findings(path)


@pytest.mark.parametrize("name,text", [
    ("a.py", "x = 1  # note\n"),
    ("b.py", "def f():\n    \"\"\"doc\"\"\"\n    return 1\n"),
    ("c.sh", "#!/usr/bin/env bash\n# note\necho hi\n"),
    ("d.sh", "echo hi # note\n"),
    ("e.yml", "a: 1 # note\n"),
    ("f.ts", "const a = 1; // note\n"),
    ("g.cpp", "/* note */\nint a;\n"),
    ("Dockerfile", "# note\nFROM x\n"),
])
def test_comments_are_reported(tmp_path, name, text):
    assert findings_for(tmp_path, name, text)


@pytest.mark.parametrize("name,text", [
    ("a.py", "#!/usr/bin/env python3\nx = '# text'\n"),
    ("b.py", "import x  # noqa\n"),
    ("c.sh", "#!/usr/bin/env bash\necho \"#tag\" '# t' ${#a}\n"),
    ("d.yml", "a: \"x # y\"\nb: http://h/#f\n"),
    ("e.ts", "const u = 'http://x'; // eslint-disable-line\n"),
    ("f.tsx", "const u = \"https://x\";\n"),
    ("Dockerfile", "# syntax=docker/dockerfile:1\nFROM x\n"),
    ("g.md", "# heading\n"),
])
def test_allowed_lines_pass(tmp_path, name, text):
    assert findings_for(tmp_path, name, text) == []
