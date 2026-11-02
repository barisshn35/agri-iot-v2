import pytest

from agri_infra import chrony

CSV_OK = ("0A14000A,10.20.0.10,4,1760000000.123456789,-0.000012345,0.000003210,"
          "0.000020000,-12.345,0.001,0.050,0.000300000,0.000150000,64.2,Normal\n")
CSV_BAD = CSV_OK.replace("-0.000012345", "0.002500000")

HUMAN = """Reference ID    : 0A14000A (10.20.0.10)
Stratum         : 4
Ref time (UTC)  : Wed Oct 14 10:00:00 2026
System time     : 0.000250000 seconds slow of NTP time
Last offset     : +0.000012000 seconds
RMS offset      : 0.000030000 seconds
Frequency       : 3.210 ppm slow
Residual freq   : +0.001 ppm
Skew            : 0.050 ppm
Root delay      : 0.000400000 seconds
Root dispersion : 0.000200000 seconds
Update interval : 64.5 seconds
Leap status     : Normal
"""

UNSYNC = HUMAN.replace("Stratum         : 4", "Stratum         : 0").replace(
    "Leap status     : Normal", "Leap status     : Not synchronised")


def test_parse_csv():
    t = chrony.parse(CSV_OK)
    assert t.stratum == 4 and t.leap == "Normal"
    assert t.system_s == pytest.approx(-0.000012345)
    s = chrony.summarize(t, 1.0, "edge1")
    assert s.status == "PASS"
    assert s.offset_ms == pytest.approx(0.0123, abs=1e-4)
    assert s.max_error_ms == pytest.approx(0.012345 + 0.15 + 0.15, abs=1e-3)


def test_parse_human():
    t = chrony.parse(HUMAN)
    assert t.system_s == pytest.approx(-0.00025)
    assert t.freq_ppm == pytest.approx(-3.21)
    s = chrony.summarize(t, 1.0, "fog")
    assert s.status == "PASS" and s.offset_ms == pytest.approx(0.25)


def test_over_threshold_fails():
    s = chrony.summarize(chrony.parse(CSV_BAD), 1.0, "cloud")
    assert s.status == "FAIL" and "2.500 ms" in s.reason
    assert chrony.summarize(chrony.parse(CSV_BAD), 5.0).status == "PASS"


def test_unsynchronised_fails():
    s = chrony.summarize(chrony.parse(UNSYNC), 1.0)
    assert s.status == "FAIL" and "not synchronised" in s.reason


def test_garbage_rejected():
    with pytest.raises(ValueError):
        chrony.parse("506 Cannot talk to daemon")


def test_cli_stdin_and_csv(monkeypatch, tmp_path, capsys):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(CSV_OK))
    out = tmp_path / "skew.csv"
    assert chrony.main(["--stdin", "--csv", str(out), "--host", "edge1"]) == 0
    assert "edge1: PASS" in capsys.readouterr().out
    lines = out.read_text().splitlines()
    assert lines[0].startswith("host,ts,ref") and len(lines) == 2
