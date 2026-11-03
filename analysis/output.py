from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

LATEX_ESCAPE = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
                "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}


def format_value(value: Any, digits: int = 4) -> str:
    if value is None:
        return ""
    if isinstance(value, (bool, np.bool_)):
        return "true" if value else "false"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    if isinstance(value, (float, np.floating)):
        number = float(value)
        if not math.isfinite(number):
            return ""
        if number == int(number) and abs(number) < 1e12:
            return str(int(number))
        return f"{number:.{digits}g}"
    text = str(value)
    return "" if text in ("nan", "None", "<NA>") else text


def latex_escape(text: str) -> str:
    return "".join(LATEX_ESCAPE.get(char, char) for char in text)


def to_markdown(frame: pd.DataFrame, description: str) -> str:
    columns = [str(column) for column in frame.columns]
    lines = [description, "", "| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
    for row in frame.itertuples(index=False):
        lines.append("| " + " | ".join(format_value(value).replace("|", "\\|") for value in row) + " |")
    return "\n".join(lines) + "\n"


def to_latex(frame: pd.DataFrame, description: str, label: str) -> str:
    columns = [str(column) for column in frame.columns]
    lines = [r"\begin{table}[htbp]", r"\centering", r"\small", r"\caption{" + latex_escape(description) + "}",
             r"\label{tab:" + label + "}", r"\begin{tabular}{" + "l" * len(columns) + "}", r"\toprule",
             " & ".join(latex_escape(column) for column in columns) + r" \\", r"\midrule"]
    for row in frame.itertuples(index=False):
        lines.append(" & ".join(latex_escape(format_value(value)) for value in row) + r" \\")
    lines += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    return "\n".join(lines) + "\n"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


def dumps_stable(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"


class Output:
    def __init__(self, root: Path):
        self.root = root
        self.entries: list[dict[str, Any]] = []
        root.mkdir(parents=True, exist_ok=True)

    def register(self, path: Path, group: str, description: str) -> None:
        self.entries.append({"path": path.relative_to(self.root).as_posix(), "input_group": group,
                             "description": description})

    def table(self, folder: str, name: str, frame: pd.DataFrame, *, group: str, description: str) -> None:
        base = self.root / folder if folder else self.root
        base.mkdir(parents=True, exist_ok=True)
        frame = frame.reset_index(drop=True)
        csv_path = base / f"{name}.csv"
        frame.to_csv(csv_path, index=False, lineterminator="\n", float_format="%.10g", encoding="utf-8")
        self.register(csv_path, group, description)
        for suffix, text in ((".md", to_markdown(frame, description)), (".tex", to_latex(frame, description, name))):
            path = base / "tables" / f"{name}{suffix}"
            write_text(path, text)
            self.register(path, group, description)

    def text(self, relative: str, text: str, *, group: str, description: str) -> None:
        path = self.root / relative
        write_text(path, text)
        self.register(path, group, description)

    def manifest(self, fields: dict[str, Any], input_groups: dict[str, Iterable[str]], data_root: Path) -> Path:
        groups = {name: sorted(set(files)) for name, files in sorted(input_groups.items())}
        for entry in self.entries:
            groups.setdefault(entry["input_group"], [])
        names = sorted({relative for files in groups.values() for relative in files})
        input_files = {}
        for relative in names:
            path = data_root / relative
            input_files[relative] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}
        outputs = []
        for entry in sorted(self.entries, key=lambda item: item["path"]):
            path = self.root / entry["path"]
            outputs.append({**entry, "sha256": sha256_file(path), "bytes": path.stat().st_size})
        target = self.root / "manifest.json"
        write_text(target, dumps_stable({**fields, "input_files": input_files, "input_groups": groups, "outputs": outputs}))
        return target
