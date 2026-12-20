import shutil
from pathlib import Path

from blondie_mcp.index import ProjectIndex

FIX = Path(__file__).parent / "fixtures" / "TowerDefense"


def test_disk_cache_roundtrip_and_stays_outside_project(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    shutil.copytree(FIX, proj)
    cache = tmp_path / "cache"
    monkeypatch.setenv("BLONDIE_CACHE_DIR", str(cache))
    before = sorted(p.relative_to(proj) for p in proj.rglob("*"))

    first = ProjectIndex(proj)
    assert first._reads > 0 or first.guid_to_path
    assert list(cache.glob("*.json")), "cache file should be written"

    second = ProjectIndex(proj)
    assert second._reads == 0, "unchanged project must not re-read .meta files"
    assert second.guid_to_path == first.guid_to_path
    assert sorted(p.relative_to(proj) for p in proj.rglob("*")) == before  # project untouched


def test_changed_meta_is_reread(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    shutil.copytree(FIX, proj)
    monkeypatch.setenv("BLONDIE_CACHE_DIR", str(tmp_path / "cache"))
    ProjectIndex(proj)
    meta = next((proj / "Assets").rglob("*.meta"))
    text = meta.read_text(encoding="utf-8")
    meta.write_text(text + "\n# touched\n", encoding="utf-8")
    again = ProjectIndex(proj)
    assert again._reads == 1


def test_cache_disabled_and_never_inside_project(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    shutil.copytree(FIX, proj)
    monkeypatch.setenv("BLONDIE_CACHE_DIR", str(proj / "cache_inside"))
    ProjectIndex(proj)
    assert not (proj / "cache_inside").exists()
    monkeypatch.setenv("BLONDIE_CACHE_DIR", "")
    ProjectIndex(proj)
