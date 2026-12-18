"""Project-wide GUID index and asset lists."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

AssetType = Literal[
    "scene",
    "prefab",
    "scriptableobject",
    "material",
    "script",
    "texture",
    "audio",
    "animation",
    "other",
]

_GUID_LINE = re.compile(r"^guid:\s*([0-9a-f]{32})\s*$", re.MULTILINE | re.IGNORECASE)

# Unity built-in resource guids (never reported as missing).
BUILTIN_GUIDS: frozenset[str] = frozenset(
    {
        "0000000000000000d000000000000000",
        "0000000000000000e000000000000000",
        "0000000000000000f000000000000000",
    }
)

GuidSource = Literal["project", "package"]


@dataclass
class ProjectIndex:
    project_root: Path
    guid_to_path: dict[str, str] = field(default_factory=dict)
    path_to_guid: dict[str, str] = field(default_factory=dict)
    guid_source: dict[str, GuidSource] = field(default_factory=dict)
    assets_by_type: dict[AssetType, list[str]] = field(default_factory=dict)
    _meta_cache: dict[str, tuple[float, int, str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.project_root = self.project_root.resolve()
        self.refresh(force=True)

    def refresh(self, *, force: bool = False) -> None:
        """Rescan .meta files; reuse cached GUIDs when mtime+size unchanged."""
        if force:
            self.guid_to_path.clear()
            self.path_to_guid.clear()
            self.guid_source.clear()
            self._meta_cache.clear()

        seen_paths: set[str] = set()

        for root in (self.project_root / "Assets", self.project_root / "Packages"):
            if not root.is_dir():
                continue
            for meta_path in root.rglob("*.meta"):
                if "Library" in meta_path.parts:
                    continue
                asset_path = meta_path.with_suffix("")
                if not asset_path.is_file():
                    continue
                rel = _relative(self.project_root, asset_path)
                seen_paths.add(rel)
                self._ingest_meta(meta_path, rel, source="project", force=force)

        pkg_cache = self.project_root / "Library" / "PackageCache"
        if pkg_cache.is_dir():
            for meta_path in pkg_cache.rglob("*.meta"):
                rel_meta = _relative(self.project_root, meta_path)
                seen_paths.add(rel_meta)
                asset_path = meta_path.with_suffix("")
                if asset_path.is_file():
                    rel_asset = _relative(self.project_root, asset_path)
                    seen_paths.add(rel_asset)
                    self._ingest_meta(meta_path, rel_asset, source="package", force=force)
                else:
                    self._ingest_meta_orphan(meta_path, force=force)

        stale = [p for p in self._meta_cache if p not in seen_paths]
        for p in stale:
            del self._meta_cache[p]
            g = self.path_to_guid.pop(p, None)
            if g:
                self.guid_to_path.pop(g, None)
                self.guid_source.pop(g, None)

        self._rebuild_type_lists()

    def project_path_to_guid_items(self) -> list[tuple[str, str]]:
        """Paths/guids for project assets only (excludes PackageCache)."""
        return [
            (path, guid)
            for path, guid in sorted(self.path_to_guid.items())
            if self.guid_source.get(guid, "project") == "project"
        ]

    def _ingest_meta(
        self, meta_path: Path, rel_asset: str, *, source: GuidSource, force: bool
    ) -> None:
        try:
            stat = meta_path.stat()
        except OSError:
            return
        cache_key = rel_asset.replace("\\", "/")
        fingerprint = (stat.st_mtime, stat.st_size)
        cached = self._meta_cache.get(cache_key)
        if not force and cached and cached[0:2] == fingerprint:
            return

        try:
            text = meta_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        m = _GUID_LINE.search(text)
        if not m:
            return
        guid = m.group(1).lower()
        old_guid = self.path_to_guid.get(cache_key)
        if old_guid and old_guid != guid:
            self.guid_to_path.pop(old_guid, None)

        self.guid_to_path[guid] = cache_key
        self.path_to_guid[cache_key] = guid
        self.guid_source[guid] = source
        self._meta_cache[cache_key] = (stat.st_mtime, stat.st_size, guid)

    def _ingest_meta_orphan(self, meta_path: Path, *, force: bool) -> None:
        """Index a PackageCache .meta when the paired asset file is absent."""
        try:
            stat = meta_path.stat()
        except OSError:
            return
        rel_meta = _relative(self.project_root, meta_path).replace("\\", "/")
        fingerprint = (stat.st_mtime, stat.st_size)
        cached = self._meta_cache.get(rel_meta)
        if not force and cached and cached[0:2] == fingerprint:
            return
        try:
            text = meta_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        m = _GUID_LINE.search(text)
        if not m:
            return
        guid = m.group(1).lower()
        old = self.guid_to_path.get(guid)
        if old and old != rel_meta.removesuffix(".meta"):
            self.path_to_guid.pop(old, None)
        rel_asset = rel_meta.removesuffix(".meta")
        self.guid_to_path[guid] = rel_asset
        self.path_to_guid[rel_asset] = guid
        self.guid_source[guid] = "package"
        self._meta_cache[rel_meta] = (stat.st_mtime, stat.st_size, guid)

    def _rebuild_type_lists(self) -> None:
        by_type: dict[AssetType, list[str]] = {
            "scene": [],
            "prefab": [],
            "scriptableobject": [],
            "material": [],
            "script": [],
            "texture": [],
            "audio": [],
            "animation": [],
            "other": [],
        }
        for path, guid in self.project_path_to_guid_items():
            by_type[_classify(path)].append(path)
        self.assets_by_type = by_type

    def read_manifest(self) -> dict[str, str]:
        path = self.project_root / "Packages" / "manifest.json"
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        deps = data.get("dependencies", {})
        return {str(k): str(v) for k, v in deps.items()}

    def unity_version(self) -> str | None:
        path = self.project_root / "ProjectSettings" / "ProjectVersion.txt"
        if not path.is_file():
            return None
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("m_EditorVersion:"):
                return line.split(":", 1)[1].strip()
        return None


def is_resolvable_guid(guid: str, index: ProjectIndex) -> bool:
    """True if guid is in the index or is a Unity built-in."""
    g = guid.lower()
    return g in BUILTIN_GUIDS or g in index.guid_to_path


def _relative(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _classify(path: str) -> AssetType:
    lower = path.lower()
    if lower.endswith(".unity"):
        return "scene"
    if lower.endswith(".prefab"):
        return "prefab"
    if lower.endswith(".cs"):
        return "script"
    if lower.endswith(".mat"):
        return "material"
    if lower.endswith((".png", ".jpg", ".jpeg", ".tga", ".psd", ".tif", ".texture")):
        return "texture"
    if lower.endswith((".wav", ".mp3", ".ogg", ".aiff")):
        return "audio"
    if lower.endswith((".anim", ".controller", ".overridecontroller")):
        return "animation"
    if lower.endswith(".asset"):
        return "scriptableobject"
    return "other"