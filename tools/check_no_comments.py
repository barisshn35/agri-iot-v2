#!/usr/bin/env python3
import ast
import io
import re
import subprocess
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRAGMA = re.compile(r"#\s*(noqa|type:|pragma:|pylint:|ruff:|syntax=|escape=)")
SLASH_PRAGMA = re.compile(r"//\s*(eslint-|@ts-|NOLINT)")
HASH_SUFFIXES = {".sh", ".yml", ".yaml", ".conf", ".acl", ".tmpl", ".toml", ".ini", ".cfg", ".env", ".example", ".service", ".timer", ".tsv", ".txt"}
HASH_NAMES = {"Dockerfile", "Makefile", ".gitignore", ".gitattributes", ".dockerignore"}
SLASH_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".cpp", ".c", ".h", ".hpp", ".ino", ".css"}
SKIPPED_NAMES = {"package-lock.json"}
QUOTED = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`")


def python_findings(text):
    findings = []
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type != tokenize.COMMENT:
            continue
        if token.start[0] == 1 and token.string.startswith("#!"):
            continue
        if not PRAGMA.match(token.string):
            findings.append((token.start[0], token.string))
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                findings.append((node.body[0].lineno, "docstring"))
    return findings


def hash_findings(text):
    findings = []
    for number, line in enumerate(text.splitlines(), 1):
        if number == 1 and line.startswith("#!"):
            continue
        if PRAGMA.search(line):
            continue
        if re.search(r"(^|\s)#", QUOTED.sub('""', line)):
            findings.append((number, line.strip()))
    return findings


def slash_findings(text, css=False):
    findings = []
    in_block = False
    for number, line in enumerate(text.splitlines(), 1):
        visible = QUOTED.sub('""', line)
        if in_block:
            findings.append((number, line.strip()))
            in_block = "*/" not in visible
        elif "/*" in visible:
            findings.append((number, line.strip()))
            in_block = "*/" not in visible
        elif not css and re.search(r"(^|[^:])//", visible) and not SLASH_PRAGMA.search(line):
            findings.append((number, line.strip()))
    return findings


def file_findings(path):
    if path.name in SKIPPED_NAMES:
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []
    suffix = path.suffix.lower()
    if suffix == ".py":
        return python_findings(text)
    if suffix in SLASH_SUFFIXES:
        return slash_findings(text, css=suffix == ".css")
    if suffix in HASH_SUFFIXES or path.name in HASH_NAMES or path.name.startswith(("Dockerfile", ".env")):
        return hash_findings(text)
    return []


def repository_files():
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    return [ROOT / name for name in listed if (ROOT / name).is_file()]


def main(argv=None):
    paths = [Path(p) for p in (argv if argv is not None else sys.argv[1:])] or repository_files()
    failures = 0
    for path in paths:
        for number, snippet in file_findings(path):
            print(f"{path}:{number}: {snippet}")
            failures += 1
    if failures:
        print(f"{failures} comment(s) found")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
