from pathlib import Path

import pytest

from agri_exp import cli

EXPERIMENTS = Path(__file__).resolve().parents[1]
GOLDEN = Path(__file__).resolve().parent / "dry_run"


def dry_run_text(name, data, detail="3", env="env.example.yml"):
    lines = []
    code = cli.main([str(EXPERIMENTS / "matrices" / f"{name}.yml"), "--dry-run", "--detail", detail, "--data", str(data), "--env", str(EXPERIMENTS / env)], out=lines.append)
    text = "\n".join(lines) + "\n"
    text = text.replace(str(data), "<data>").replace("<data>" + chr(92), "<data>/")
    return f"exit {code}\n{text}"


@pytest.mark.parametrize("name", ["full", "sync", "procml"])
def test_virtual_dry_run_is_byte_for_byte_the_output_of_main(tmp_path, name):
    expected = (GOLDEN / f"{name}.txt").read_bytes().replace(b"\r\n", b"\n")
    assert dry_run_text(name, tmp_path).encode() == expected
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name", ["field-f1", "field-f2"])
def test_field_dry_run_is_byte_for_byte_the_output_of_main(tmp_path, name):
    expected = (GOLDEN / f"{name}.txt").read_bytes().replace(b"\r\n", b"\n")
    assert dry_run_text(name, tmp_path, "all", "env-field.example.yml").encode() == expected
    assert not list(tmp_path.iterdir())


def test_field_options_are_refused_for_virtual_matrices(tmp_path, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main([str(EXPERIMENTS / "matrices" / "full.yml"), "--dry-run", "--operator-last", "--data", str(tmp_path)])
    assert stop.value.code == 2
    assert "unrecognized arguments: --operator-last" in capsys.readouterr().err
