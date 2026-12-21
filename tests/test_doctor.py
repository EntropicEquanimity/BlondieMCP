from pathlib import Path

from blondie_mcp import doctor

FIXTURE = Path(__file__).parent / "fixtures" / "TowerDefense"


def test_doctor_ok(capsys):
    assert doctor.run(str(FIXTURE)) == 0
    out = capsys.readouterr().out
    assert "indexed" in out and "uvx" in out


def test_doctor_bad_path(capsys, tmp_path):
    assert doctor.run(str(tmp_path)) == 1
