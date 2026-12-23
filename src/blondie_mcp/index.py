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
_GUID_REF = re.compile(r"\bfileID:\s*-?\d+,\s*guid:\s*([0-9a-f]{32})\b", re.IGNORECASE)
_PKG_CACHE_PREFIX = "Library/PackageCache/"
_JUNCTION_TAG = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT; other reparse points (OneDrive) are ordinary folders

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
    # key -> (mtime, size, guid, source, rel_asset, other guids the .meta references). The maps above derive from it.
    _meta_cache: dict[str, tuple] = field(default_factory=dict)
    _package_stamp: tuple = ()  # manifest.json / packages-lock.json when PackageCache was last scanned
    _last_refresh: float = 0.0
    _packages_scanned: bool = False
    _reads: int = 0
    # Folder assets: resolvable as reference targets, but not listed or counted as assets.
    folders: set[str] = field(default_factory=set)
    # Links under Assets/, Packages/ and local packages that lead outside and so are not read.
    skipped_links: list[str] = field(default_factory=list)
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
        stamp = self._stamp_packages()
        packages = packages or stamp != self._package_stamp
        if force:
            self._meta_cache.clear()
            self._packages_scanned = False

        seen_paths: set[str] = set()
        folders: set[str] = set()
        inside = (self.project_root,)
        skipped_links: list[str] = []

        for root in (self.project_root / "Assets", self.project_root / "Packages"):
            if not root.is_dir():
                continue
            # Only an embedded package's own Library (Packages/<name>/Library) is Unity's cache.
            library_depth = 1 if root.name == "Packages" else None
            links: list[str] = []
            for meta_path, st, asset_kind in _walk_metas(root, inside, library_depth=library_depth, skipped=links):
                if not asset_kind:
                    continue
                asset_path = meta_path.with_suffix("")
                rel = _relative(self.project_root, asset_path)
                seen_paths.add(rel)
                if asset_kind == "folder":
                    folders.add(rel)
                self._ingest_meta(meta_path, rel, rel, source="project", force=force, st=st)
            skipped_links.extend(Path(p).relative_to(self.project_root).as_posix() for p in links)

        # Local "file:" packages are under active development, so rescan them every time.
        for name, pkg_root in self.local_packages():
            links = []
            for meta_path, st, asset_kind in _walk_metas(pkg_root, (pkg_root, *inside), library_depth=0, skipped=links):
                if not asset_kind:
                    continue
                inner = meta_path.relative_to(pkg_root).with_suffix("").as_posix()
                rel = f"Packages/{name}/{inner}"
                seen_paths.add(rel)
                if asset_kind == "folder":
                    folders.add(rel)
                self._ingest_meta(meta_path, rel, rel, source="package", force=force, st=st)
            skipped_links.extend(f"Packages/{name}/{Path(p).relative_to(pkg_root).as_posix()}" for p in links)

        pkg_cache = self.project_root / "Library" / "PackageCache"
        if packages and pkg_cache.is_dir():
            for meta_path, st, asset_kind in _walk_metas(pkg_cache, inside):
                rel_meta = _relative(self.project_root, meta_path)
                rel_asset = rel_meta.removesuffix(".meta")
                # A .meta whose paired asset file is absent is keyed by its own path.
                key = rel_asset if asset_kind == "file" else rel_meta
                seen_paths.add(key)
                self._ingest_meta(meta_path, key, rel_asset, source="package", force=force, st=st)
            self._packages_scanned = True
            self._package_stamp = stamp
        elif not packages:
            # keep cached package entries alive
            seen_paths.update(p for p in self._meta_cache if p.startswith(_PKG_CACHE_PREFIX))

        stale = [p for p in self._meta_cache if p not in seen_paths]
        for p in stale:
            del self._meta_cache[p]
            self._reads += 1

        self._rebuild_maps()
        self.folders = folders
        self.skipped_links = sorted(skipped_links)
        self._rebuild_type_lists()
        self._last_refresh = time.monotonic()

    def _rebuild_maps(self) -> None:
        """Derive the guid maps from the cache, so moves and deletions cannot leave them out of step.

        A package copy of a project guid is ignored: it never takes the project file's place.
        """
        guid_to_path: dict[str, str] = {}
        path_to_guid: dict[str, str] = {}
        guid_source: dict[str, GuidSource] = {}
        entries = self._meta_cache.values()
        in_project = {e[2] for e in entries if e[3] == "project"}
        for _, _, guid, source, rel_asset, _ in entries:
            if source != "project" and guid in in_project:
                continue
            guid_to_path[guid] = rel_asset
            path_to_guid[rel_asset] = guid
            guid_source[guid] = source
        self.guid_to_path, self.path_to_guid, self.guid_source = guid_to_path, path_to_guid, guid_source

    def meta_references(self):
        """(asset path, source, guids) for each .meta outside PackageCache that references other assets."""
        for key, (_, _, _, source, rel_asset, refs) in self._meta_cache.items():
            if refs and not key.startswith(_PKG_CACHE_PREFIX):
                yield rel_asset, source, refs

    def _stamp_packages(self) -> tuple:
        stamp = []
        for name in ("manifest.json", "packages-lock.json"):
            try:
                st = (self.project_root / "Packages" / name).stat()
                stamp.append((st.st_mtime_ns, st.st_size))
            except OSError:
                stamp.append(None)
        return tuple(stamp)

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
            if data.get("version") != 2:
                return False
            for key, (mtime, size, guid, source, rel_asset, refs) in data["entries"].items():
                if not all(isinstance(s, str) for s in (guid, source, rel_asset, *refs)):
                    raise ValueError("bad cache entry")
                self._meta_cache[key] = (mtime, size, guid, source, rel_asset, tuple(refs))
            self._packages_scanned = True
            return True
        except Exception:  # a damaged cache file only costs a rescan
            self._meta_cache.clear()
            return False

    def _save_disk_cache(self) -> None:
        f = self._cache_file()
        if not f:
            return
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 2, "entries": self._meta_cache}), encoding="utf-8")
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
        cache = self.project_root / "Library" / "PackageCache"
        if cache.is_dir():
            if not _within(os.path.realpath(cache), (self.project_root,)):
                return (
                    "Library/PackageCache links to a folder outside the project, so it is not read. "
                    "References to package assets will look missing even if they are fine."
                )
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

    def links_warning(self) -> str | None:
        """Explain false "missing" results caused by links that are not followed."""
        links = self.skipped_links
        if not links:
            return None
        shown = ", ".join(p if len(p) <= 80 else "..." + p[-77:] for p in links[:3])
        more = f" and {len(links) - 3} more" if len(links) > 3 else ""
        return (
            f"Not read, because they link to outside the project: {shown}{more}. "
            "References to assets behind them will look missing even if they are fine."
        )

    def missing_warning(self) -> str | None:
        """Every known reason a "missing" result may be false."""
        return " ".join(filter(None, (self.packages_warning(), self.links_warning()))) or None

    def project_path_to_guid_items(self) -> list[tuple[str, str]]:
        """Paths/guids for project assets only (excludes PackageCache)."""
        return [
            (path, guid)
            for path, guid in sorted(self.path_to_guid.items())
            if self.guid_source.get(guid, "project") == "project" and path not in self.folders
        ]

    def _ingest_meta(
        self,
        meta_path: Path,
        key: str,
        rel_asset: str,
        *,
        source: GuidSource,
        force: bool,
        st: os.stat_result | None = None,
    ) -> None:
        try:
            stat = st or meta_path.stat()
        except OSError:
            return
        fingerprint = (stat.st_mtime, stat.st_size)
        cached = self._meta_cache.get(key)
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
        refs = {g.lower() for g in _GUID_REF.findall(text)} - {guid, "0" * 32}
        self._meta_cache[key] = (*fingerprint, guid, source, rel_asset, tuple(sorted(refs)))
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
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            return {}
        deps = data.get("dependencies") if isinstance(data, dict) else None
        if not isinstance(deps, dict):
            return {}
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
    # Comparing the strings first: relative_to costs much more, and this runs for every .meta on every call.
    text, prefix = str(path), str(root) + os.sep
    if text.startswith(prefix):
        return text[len(prefix):].replace(os.sep, "/")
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

def _within(real: str, roots: tuple[Path, ...]) -> bool:
    path = Path(real)
    return any(path == r or r in path.parents for r in roots)


def _walk_metas(
    root: Path, allowed: tuple[Path, ...], library_depth: int | None = None, skipped: list[str] | None = None
):
    """Yield (meta_path, stat, "file" | "folder" | None for the paired asset) using scandir.

    Folders Unity ignores (``.x``, ``x~``) are skipped, and a folder named Library at ``library_depth``
    (0: directly in ``root``). scandir gives the stat for free on Windows.

    Directory symlinks are not followed. A junction or file link is read only if it resolves inside
    ``allowed``, and each folder is walked once, so a junction cycle ends. Links leading outside
    ``allowed`` are added to ``skipped``.
    """
    real_root = os.path.realpath(root)
    skipped = [] if skipped is None else skipped
    if not _within(real_root, allowed):
        skipped.append(str(root))
        return
    stack = [(str(root), 0, real_root)]
    junctions: list[tuple[str, int, str]] = []  # walked last, so real paths are preferred
    visited: set[str] = set()
    while stack or junctions:
        d, depth, real = stack.pop() if stack else junctions.pop()
        key = os.path.normcase(real)
        if key in visited:
            continue
        visited.add(key)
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
                    if _unity_ignores(e.name) or (e.name == "Library" and depth == library_depth):
                        continue
                    if getattr(e.stat(follow_symlinks=False), "st_reparse_tag", 0) == _JUNCTION_TAG:
                        target = os.path.realpath(e.path)
                        if _within(target, allowed):
                            junctions.append((e.path, depth + 1, target))
                        else:
                            skipped.append(e.path)
                        continue
                    stack.append((e.path, depth + 1, os.path.join(real, e.name)))
                    continue
                if e.is_symlink() and not _unity_ignores(e.name) and not _within(os.path.realpath(e.path), allowed):
                    skipped.append(e.path)
                    continue
                if e.name.endswith(".meta") and not _unity_ignores(e.name[:-5]):
                    yield Path(e.path), e.stat(), kinds.get(e.name[:-5])
            except OSError:
                continue


def _unity_ignores(name: str) -> bool:
    return name.startswith(".") or name.endswith("~")
