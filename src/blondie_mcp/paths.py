"""Project root detection and safe path resolution."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

_REQUIRED_MARKERS = ("Assets", "ProjectSettings")


def find_project_root(start: Path | str | None = None) -> Path:
    """Walk parents from *start* (or cwd) until Assets/ and ProjectSettings/ exist."""
    current = Path(start or os.getcwd()).resolve()
    for directory in (current, *current.parents):
        if all((directory / marker).is_dir() for marker in _REQUIRED_MARKERS):
            return directory
    raise ValueError(
        f"Not a Unity project root (need {_REQUIRED_MARKERS}): {current}"
    )


ENV_VARS = ("BLONDIE_PROJECT", "UNITY_PROJECT")


def resolve_project(explicit: str | None = None) -> tuple[Path | None, str]:
    """Pick the Unity project: --project, then env vars, then the working directory.

    Returns (root, source). An explicit/env path that is not a project raises
    ValueError; a missing cwd project returns (None, "none").
    """
    if explicit:
        return find_project_root(explicit), "--project"
    for name in ENV_VARS:
        value = os.environ.get(name)
        if value:
            return find_project_root(value), name
    try:
        return find_project_root(), "working directory"
    except ValueError:
        return None, "none"


def safe_path(project_root: Path | str, relative_or_absolute: Path | str) -> Path:
    """
    Resolve *relative_or_absolute* and ensure the result is inside *project_root*.

    Rejects paths that escape via ``..``, absolute paths outside the root, and
    symlink/junction hops that leave the root (checked at each path component).
    """
    return _inside(_checked_root(project_root), relative_or_absolute, set())


def safe_paths(project_root: Path | str) -> Callable[[Path | str], Path]:
    """:func:`safe_path` for one pass over many files: the root and each folder are checked once, not per file."""
    root: Path | None = None
    plain: set[Path] = set()

    def check(relative_or_absolute: Path | str) -> Path:
        nonlocal root
        if root is None:
            root = _checked_root(project_root)
        return _inside(root, relative_or_absolute, plain)

    return check


def _checked_root(project_root: Path | str) -> Path:
    root = Path(project_root).resolve()
    if not all((root / marker).is_dir() for marker in _REQUIRED_MARKERS):
        raise ValueError(f"Invalid Unity project root: {root}")
    return root


def _inside(root: Path, relative_or_absolute: Path | str, plain: set[Path]) -> Path:
    """The path resolved and confined to *root*; *plain* holds folders whose components already passed."""
    raw = Path(relative_or_absolute)
    try:
        candidate = (root / raw).resolve() if not raw.is_absolute() else raw.resolve()
    except OSError as exc:  # e.g. a name too long for the file system
        raise ValueError(f"Invalid path: {exc.strerror}") from exc

    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise PermissionError(
            f"Path outside project root: {relative_or_absolute}"
        ) from exc

    # Reject symlink/junction components that resolve outside root.
    rel = candidate.relative_to(root)
    folder = candidate.parent
    seen = folder in plain
    part = folder if seen else root
    for segment in rel.parts[-1:] if seen else rel.parts:
        part = part / segment
        try:
            linked = part.is_symlink()
        except OSError as exc:
            raise ValueError(f"Invalid path: {exc.strerror}") from exc
        if linked:
            resolved_link = part.resolve()
            try:
                resolved_link.relative_to(root)
            except ValueError as exc:
                raise PermissionError(
                    f"Symlink escapes project root: {part}"
                ) from exc

    plain.add(folder)
    return candidate


def is_inside_project(project_root: Path, path: Path) -> bool:
    """Return True if *path* resolves to a location under *project_root*."""
    root = project_root.resolve()
    try:
        path.resolve().relative_to(root)
        return True
    except ValueError:
        return False