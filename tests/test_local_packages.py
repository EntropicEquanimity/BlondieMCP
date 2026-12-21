import json

from blondie_mcp.index import ProjectIndex, is_resolvable_guid

GUID = "a" * 32
OUTSIDE = "b" * 32


def _meta(path, guid):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    path.with_name(path.name + ".meta").write_text(f"fileFormatVersion: 2\nguid: {guid}\n", encoding="utf-8")


def test_file_packages_are_indexed(tmp_path):
    proj = tmp_path / "game"
    (proj / "Assets").mkdir(parents=True)
    (proj / "ProjectSettings").mkdir()
    (proj / "Packages").mkdir()
    pkg = tmp_path / "utils" / "com.me.cam"
    _meta(pkg / "Cam.cs", GUID)
    (pkg / "package.json").write_text("{}", encoding="utf-8")
    _meta(tmp_path / "notapackage" / "Secret.cs", OUTSIDE)
    deps = {"com.me.cam": "file:../../utils/com.me.cam", "bad": "file:../../notapackage"}
    (proj / "Packages" / "manifest.json").write_text(json.dumps({"dependencies": deps}), encoding="utf-8")

    index = ProjectIndex(proj)

    assert index.guid_to_path[GUID] == "Packages/com.me.cam/Cam.cs"
    assert is_resolvable_guid(GUID, index)
    assert not is_resolvable_guid(OUTSIDE, index)  # no package.json, so never walked
    assert not index.assets_by_type["script"]  # packages stay out of project listings

    _meta(pkg / "New.cs", "c" * 32)
    index.refresh()
    assert is_resolvable_guid("c" * 32, index)  # picked up without a restart


def test_warns_when_packages_not_downloaded(tmp_path):
    from blondie_mcp import tools as T

    (tmp_path / "Assets").mkdir()
    (tmp_path / "ProjectSettings").mkdir()
    (tmp_path / "Packages").mkdir()
    deps = {"com.unity.ugui": "2.0.0", "com.unity.modules.ai": "1.0.0"}
    (tmp_path / "Packages" / "manifest.json").write_text(json.dumps({"dependencies": deps}), encoding="utf-8")

    index = ProjectIndex(tmp_path)
    assert "1 packages" in T.missing_references(index)["warning"]

    (tmp_path / "Library" / "PackageCache").mkdir(parents=True)
    assert "warning" not in T.missing_references(index)
