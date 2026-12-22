"""Project-wide GUID index and asset lists."""

from __future__ import annotations

import json
import os
import re
import time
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
    _meta_cache: dict[str, tuple] = field(default_factory=dict)  # key -> (mtime, size, guid, source, rel_asset)
    _last_refresh: float = 0.0
    _packages_scanned: bool = False
    _reads: int = 0
    # Folder assets: resolvable as reference targets, but not listed or counted as assets.
    folders: set[str] = field(default_factory=set)
    # model.py: asset path -> (mtime, size, root entry as written in that file) of source prefabs
    source_roots: dict[str, tuple] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.project_root = self.project_root.resolve()
        loaded = self._load_disk_cache()
        self._reads = 0
        self.refresh(force=not loaded, packages=True)
        if self._reads or not loaded:
            self._save_disk_cache()

    def refresh(self, *, force: bool = False, packages: bool | None = None, min_interval: float = 0.0) -> None:
        """Rescan .meta files; reuse cached GUIDs when mtime+size unchanged.

        ``packages``: also rescan Library/PackageCache (thousands of files, rarely changes). Defaults to
        True only for a forced/first scan. ``min_interval``: skip the rescan if one finished that recently.
        """
        if not force and min_interval and (time.monotonic() - self._last_refresh) < min_interval:
            return
        if packages is None:
            packages = force or not self._packages_scanned
        if force:
            self.guid_to_path.clear()
            self.path_to_guid.clear()
            self.guid_source.clear()
            self._meta_cache.clear()
            self._packages_scanned = False

        seen_paths: set[str] = set()
        folders: set[str] = set()

        for root in (self.project_root / "Assets", self.project_root / "Packages"):
            if not root.is_dir():
                continue
            # Only an embedded package's own Library (Packages/<name>/Library) is Unity's cache.
            library_depth = 1 if root.name == "Packages" else None
            for meta_path, st, asset_kind in _walk_metas(root, library_depth=library_depth):
                if not asset_kind:
                    continue
                asset_path = meta_path.with_suffix("")
                rel = _relative(self.project_root, asset_path)
                seen_paths.add(rel)
                if asset_kind == "folder":
                    folders.add(rel)
                self._ingest_meta(meta_path, rel, source="project", force=force, st=st)

        # Local "file:" packages are under active development, so rescan them every time.
        for name, pkg_root in self.local_packages():
            for meta_path, st, asset_kind in _walk_metas(pkg_root, skip_dirs={".git"}, library_depth=0):
                if not asset_kind:
                    continue
                inner = meta_path.relative_to(pkg_root).with_suffix("").as_posix()
                rel = f"Packages/{name}/{inner}"
                seen_paths.add(rel)
                if asset_kind == "folder":
                    folders.add(rel)
                self._ingest_meta(meta_path, rel, source="package", force=force, st=st)

        pkg_cache = self.project_root / "Library" / "PackageCache"
        if packages and pkg_cache.is_dir():
            for meta_path, st, asset_kind in _walk_metas(pkg_cache):
                rel_meta = _relative(self.project_root, meta_path)
                seen_paths.add(rel_meta)
                if asset_kind == "file":
                    rel_asset = _relative(self.project_root, meta_path.with_suffix(""))
                    seen_paths.add(rel_asset)
                    self._ingest_meta(meta_path, rel_asset, source="package", force=force, st=st)
                else:
                    self._ingest_meta_orphan(meta_path, force=force, st=st)
            self._packages_scanned = True
        elif not packages:
            # keep cached package entries alive
            seen_paths.update(p for p in self._meta_cache if p.startswith("Library/PackageCache/"))

        stale = [p for p in self._meta_cache if p not in seen_paths]
        for p in stale:
            del self._meta_cache[p]
            g = self.path_to_guid.pop(p, None)
            if g:
                self.guid_to_path.pop(g, None)
                self.guid_source.pop(g, None)

        self.folders = folders
        self._rebuild_type_lists()
        self._last_refresh = time.monotonic()

    # -- optional on-disk cache, stored OUTSIDE the project (the project is never written to) --

    def _cache_file(self) -> Path | None:
        base = os.environ.get("BLONDIE_CACHE_DIR")
        if base == "":
            return None  # caching disabled
        if base:
            d = Path(base)
        elif os.name == "nt":
            d = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "blondie-mcp"
        else:
            d = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "blondie-mcp"
        d = d.resolve()
        if d == self.project_root or self.project_root in d.parents:
            return None  # never write inside the project
        import hashlib

        key = hashlib.sha1(str(self.project_root).lower().encode("utf-8")).hexdigest()[:16]
        return d / f"{key}.json"

    def _load_disk_cache(self) -> bool:
        f = self._cache_file()
        if not f or not f.is_file():
            return False
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if data.get("version") != 1:
                return False
            for key, (mtime, size, guid, source, rel_asset) in data["entries"].items():
                self._meta_cache[key] = (mtime, size, guid, source, rel_asset)
                self.guid_to_path[guid] = rel_asset
                self.path_to_guid[rel_asset] = guid
                self.guid_source[guid] = source
            self._packages_scanned = True
            return True
        except (OSError, ValueError, KeyError, TypeError):
            self._meta_cache.clear()
            self.guid_to_path.clear()
            self.path_to_guid.clear()
            self.guid_source.clear()
            return False

    def _save_disk_cache(self) -> None:
        f = self._cache_file()
        if not f:
            return
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "entries": self._meta_cache}), encoding="utf-8")
            tmp.replace(f)
        except OSError:
            pass  # cache is an optimisation only

    def local_packages(self) -> list[tuple[str, Path]]:
        """``file:`` package folders from the manifest that live outside Assets/ and Packages/.

        This is the one place the server looks outside the project, and it only reads .meta files there.
        A folder qualifies only if it holds a package.json, so a manifest cannot point it at a whole drive.
        """
        packages_dir = self.project_root / "Packages"
        walked = (self.project_root / "Assets", packages_dir)
        found: list[tuple[str, Path]] = []
        for name, spec in self.read_manifest().items():
            if not spec.startswith("file:"):
                continue
            try:
                root = (packages_dir / spec[len("file:"):]).resolve()
                if not (root / "package.json").is_file():
                    continue  # missing folder, tarball, or not a package
            except (OSError, ValueError):
                continue
            if any(root == w or w in root.parents for w in walked):
                continue  # already indexed as part of the project
            found.append((name, root))
        return found

    def packages_warning(self) -> str | None:
        """Explain false "missing" results on a project Unity has not opened (no Library/PackageCache)."""
        if (self.project_root / "Library" / "PackageCache").is_dir():
            return None
        needed = [
            name
            for name, spec in self.read_manifest().items()
            if not spec.startswith("file:") and not name.startswith("com.unity.modules.")
        ]
        if not needed:
            return None
        return (
            f"Packages are not downloaded (no Library/PackageCache; {len(needed)} packages in the manifest). "
            "References to package assets will look missing even if they are fine. Open the project in Unity "
            "once, then run this again."
        )

    def project_path_to_guid_items(self) -> list[tuple[str, str]]:
        """Paths/guids for project assets only (excludes PackageCache)."""
        return [
            (path, guid)
            for path, guid in sorted(self.path_to_guid.items())
            if self.guid_source.get(guid, "project") == "project" and path not in self.folders
        ]

    def _ingest_meta(
        self, meta_path: Path, rel_asset: str, *, source: GuidSource, force: bool, st: os.stat_result | None = None
    ) -> None:
        try:
            stat = st or meta_path.stat()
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
        self._meta_cache[cache_key] = (stat.st_mtime, stat.st_size, guid, source, cache_key)
        self._reads += 1

    def _ingest_meta_orphan(self, meta_path: Path, *, force: bool, st: os.stat_result | None = None) -> None:
        """Index a PackageCache .meta when the paired asset file is absent."""
        try:
            stat = st or meta_path.stat()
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
        self._meta_cache[rel_meta] = (stat.st_mtime, stat.st_size, guid, "package", rel_asset)
        self._reads += 1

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
    # Fast path: paths produced by _walk_metas are already under the resolved root (it never follows symlinks),
    # so avoid the per-file realpath syscalls that made big projects slow on Windows.
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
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

def _walk_metas(root: Path, skip_dirs: set[str] | None = None, library_depth: int | None = None):
    """Yield (meta_path, stat, "file" | "folder" | None for the paired asset) using scandir.

    ``skip_dirs`` are skipped at any depth; a folder named Library only at ``library_depth`` (0: directly
    in ``root``). scandir gives the stat for free on Windows.

    Does not follow directory symlinks/junctions, so the walk can never leave the project folder.
    """
    stack = [(str(root), 0)]
    while stack:
        d, depth = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError:
            continue
        kinds: dict[str, str] = {}
        for e in entries:
            if e.is_file(follow_symlinks=False):
                kinds[e.name] = "file"
            elif e.is_dir(follow_symlinks=False):
                kinds[e.name] = "folder"
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if skip_dirs and e.name in skip_dirs:
                        continue
                    if e.name == "Library" and depth == library_depth:
                        continue
                    stack.append((e.path, depth + 1))
                elif e.name.endswith(".meta"):
                    yield Path(e.path), e.stat(), kinds.get(e.name[:-5])
            except OSError:
                continue
