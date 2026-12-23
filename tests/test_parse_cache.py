"""The fast document builder and the between-calls parse cache must not change any answer."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from blondie_mcp import yamlparse
from blondie_mcp.index import ProjectIndex
from blondie_mcp.paths import safe_path, safe_paths
from blondie_mcp.tools import find_references

FIXTURES = Path(__file__).parent / "fixtures"

BODIES = [
    "A:\n  m_Name: On\n  b: Off\n  c: null\n  d: 007\n  e: 0x1F\n  f: -12\n  g: +3\n  h: 1.50\n  i: .nan\n  j: 1_000",
    "A:\n  m_Name: 007\n  x: 0\n  y: 1:30\n  z: =\n  w: <<\n  t: 2020-01-01\n  u: ~\n  v: ''\n  k: -0\n  l: 09",
    "A:\n  m_Name: null\n  m_Modifications:\n  - {propertyPath: m_Name, value: 1.50}\n  - {propertyPath: x, value: 007}",
    'A:\n  m_Name: "\\uD83D\\uDE00"\n  lone: "\\uD800"\n  "\\uD83D\\uDE00": 1\n  empty:\n  seq: []\n  map: {}',
    "A:\n  m_Name: {a: 1}\n  value: [1, 2]\n  dup: 1\n  dup: 2\n  1: int key\n  : null key",
    "A:\n  a: !!str 5\n  b: !!int '12'\n  c: !!float 3\n  d: !!null x\n  e: !!bool yes\n  f: !!binary aGk=",
    "A:\n  s: !!set {a, b}\n  t: !!timestamp 2020-01-01\n  o: !!omap [a: 1]\n  p: !!pairs [a: 1]",
    "A:\n  base: {x: 1}\n  !!merge <<: {y: 2}",
    "A:\n  !!value =: 3",
    "A:\n  a: !custom 1",
    "A:\n  a: !!int not-a-number",
    "A:\n  a: !!str [1]",
    "A:\n  ? [1, 2]\n  : unhashable",
    "A:\n  a: [unclosed",
    "- just\n- a list",
    "plain scalar",
    "# only a comment",
    "A:\n  deep: " + "[" * 2000 + "]" * 2000,
]


def _outcome(load):
    try:
        return repr(load())  # repr tells 1 from 1.0 and "1", and keeps key order
    except Exception as exc:
        return type(exc).__name__


@pytest.mark.parametrize("body", BODIES, ids=range(len(BODIES)))
def test_fast_load_matches_the_loader(body):
    assert _outcome(lambda: yamlparse._load(body)) == _outcome(lambda: yaml.load(body, Loader=yamlparse._Loader))


def test_fast_load_matches_the_loader_on_the_fixtures():
    bodies = [
        body
        for path in FIXTURES.rglob("*")
        if path.is_file()
        for *_, body in yamlparse.split_unity_docs(path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert bodies
    for body in bodies:
        assert _outcome(lambda: yamlparse._load(body)) == _outcome(lambda: yaml.load(body, Loader=yamlparse._Loader))


@pytest.fixture
def empty_cache(monkeypatch):
    monkeypatch.setattr(yamlparse, "_cache", type(yamlparse._cache)())
    monkeypatch.setattr(yamlparse, "_cache_bytes", 0)


def _asset(path: Path, name: str) -> None:
    path.write_text(f"%YAML 1.1\n--- !u!114 &11400000\nMonoBehaviour:\n  m_Name: {name}\n", encoding="utf-8")


def _name(path: Path) -> str:
    return yamlparse.parse_unity_file(path)[0].data["m_Name"]


def test_unchanged_file_is_not_parsed_again_and_callers_get_their_own_copy(tmp_path, monkeypatch, empty_cache):
    path = tmp_path / "a.asset"
    _asset(path, "one")
    first = yamlparse.parse_unity_file(path)
    monkeypatch.setattr(yamlparse, "parse_unity_yaml", lambda text: pytest.fail("parsed again"))
    second = yamlparse.parse_unity_file(path)
    assert second == first
    second[0].data["m_Name"] = "edited by a caller"
    assert _name(path) == "one"


@pytest.mark.parametrize("new_name", ["two, and longer", "two"])
def test_changed_file_is_parsed_again(tmp_path, empty_cache, new_name):
    path = tmp_path / "a.asset"
    _asset(path, "one")
    assert _name(path) == "one"
    before = path.stat()
    _asset(path, new_name)  # "two" keeps the size, so only the time tells
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 10_000_000))
    assert _name(path) == new_name


def test_deleted_file_is_not_answered_from_the_cache(tmp_path, empty_cache):
    path = tmp_path / "a.asset"
    _asset(path, "one")
    _name(path)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        yamlparse.parse_unity_file(path)


def test_cache_stays_within_its_size(tmp_path, monkeypatch, empty_cache):
    paths = [tmp_path / f"{i}.asset" for i in range(20)]
    for path in paths:
        _asset(path, path.stem)
    _name(paths[0])
    limit = yamlparse._cache_bytes * 3
    monkeypatch.setattr(yamlparse, "_CACHE_MAX_BYTES", limit)
    for path in paths:
        assert _name(path) == path.stem
        assert yamlparse._cache_bytes <= limit
    assert yamlparse._cache_bytes == sum(len(blob) for _, blob in yamlparse._cache.values())
    assert str(paths[-1]) in yamlparse._cache and str(paths[0]) not in yamlparse._cache


def test_find_references_sees_a_scene_edited_between_calls(tmp_path, empty_cache):
    guid = "a" * 32
    for folder in ("Assets", "ProjectSettings"):
        (tmp_path / folder).mkdir()
    scene = tmp_path / "Assets" / "s.unity"
    (tmp_path / "Assets" / "s.unity.meta").write_text("guid: " + "b" * 32 + "\n", encoding="utf-8")

    def write(name):
        scene.write_text(
            f"%YAML 1.1\n--- !u!1 &1\nGameObject:\n  m_Name: {name}\n"
            f"--- !u!23 &2\nMeshRenderer:\n  m_GameObject: {{fileID: 1}}\n"
            f"  mat: {{fileID: 1, guid: {guid}, type: 2}}\n",
            encoding="utf-8",
        )

    write("Before")
    index = ProjectIndex(tmp_path)
    assert find_references(index, guid)["references"][0]["game_objects"] == ["Before"]
    write("Afterwards")
    assert find_references(index, guid)["references"][0]["game_objects"] == ["Afterwards"]


def test_safe_paths_applies_the_same_rules_to_every_file(tmp_path):
    for folder in ("project/Assets/sub", "project/ProjectSettings", "outside"):
        (tmp_path / folder).mkdir(parents=True)
    root = tmp_path / "project"
    (root / "Assets" / "sub" / "a.asset").write_text("a", encoding="utf-8")
    (tmp_path / "outside" / "secret").write_text("s", encoding="utf-8")
    check = safe_paths(root)
    for rel in ("Assets/sub/a.asset", "Assets/sub/b.asset", "Assets/sub/a.asset", "Assets"):
        assert check(rel) == safe_path(root, rel)
    for rel in ("../outside/secret", "Assets/sub/../../../outside/secret", str(tmp_path / "outside" / "secret")):
        with pytest.raises(PermissionError):
            check(rel)


@pytest.mark.parametrize("warm", [False, True], ids=["folder unseen", "folder already checked"])
def test_safe_paths_refuses_a_link_out_of_the_project(tmp_path, warm):
    for folder in ("project/Assets", "project/ProjectSettings", "outside"):
        (tmp_path / folder).mkdir(parents=True)
    root = tmp_path / "project"
    (tmp_path / "outside" / "secret").write_text("s", encoding="utf-8")
    (root / "Assets" / "plain").write_text("p", encoding="utf-8")
    check = safe_paths(root)
    if warm:
        check("Assets/plain")
    link = root / "Assets" / "link"
    if os.name == "nt":  # a junction needs no special rights, unlike a symlink
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(tmp_path / "outside")], check=True, capture_output=True)
    else:
        link.symlink_to(tmp_path / "outside")
    with pytest.raises(PermissionError):
        check("Assets/link/secret")
    with pytest.raises(PermissionError):
        check("Assets/link")
