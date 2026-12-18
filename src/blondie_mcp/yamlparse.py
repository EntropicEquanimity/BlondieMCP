"""Unity YAML document splitting and parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_LARGE_FILE_BYTES = 20 * 1024 * 1024

_DOC_HEADER = re.compile(
    r"^--- !u!(\d+) &(-?\d+)( stripped)?\s*$",
    re.MULTILINE,
)

_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

CLASS_NAMES: dict[int, str] = {
    1: "GameObject",
    4: "Transform",
    21: "Material",
    20: "Camera",
    23: "MeshRenderer",
    28: "Texture2D",
    33: "MeshFilter",
    50: "Rigidbody2D",
    54: "Rigidbody",
    58: "CircleCollider2D",
    61: "BoxCollider2D",
    65: "BoxCollider",
    74: "AnimationClip",
    82: "AudioSource",
    91: "AnimatorController",
    95: "Animator",
    108: "Light",
    114: "MonoBehaviour",
    115: "MonoScript",
    212: "SpriteRenderer",
    19719996: "TilemapCollider2D",
    60: "PolygonCollider2D",
    66: "CompositeCollider2D",
    68: "EdgeCollider2D",
    70: "CapsuleCollider2D",
    81: "AudioListener",
    96: "TrailRenderer",
    111: "Animation",
    120: "LineRenderer",
    135: "SphereCollider",
    136: "CapsuleCollider",
    156049354: "Grid",
    198: "ParticleSystem",
    199: "ParticleSystemRenderer",
    210: "SortingGroup",
    222: "CanvasRenderer",
    223: "Canvas",
    225: "CanvasGroup",
    320: "PlayableDirector",
    483693784: "TilemapRenderer",
    1839735485: "Tilemap",
    224: "RectTransform",
    1001: "PrefabInstance",
    1660057539: "SceneRoots",
}


@dataclass(frozen=True, slots=True)
class Doc:
    class_id: int
    file_id: int
    stripped: bool
    data: dict[str, Any]


def is_text_serialization(content: bytes | str) -> bool:
    if isinstance(content, bytes):
        return content.startswith(b"%YAML")
    return content.startswith("%YAML")


def read_unity_file(path: Path) -> str | dict[str, str]:
    """
    Read a Unity asset file.

    Returns YAML text, or ``{"unsupported": "binary serialization"}`` for binary assets,
    or ``{"error": "...", "note": "..."}`` when too large.
    """
    stat = path.stat()
    if stat.st_size > _LARGE_FILE_BYTES:
        return {
            "error": "file_too_large",
            "note": f"File exceeds {_LARGE_FILE_BYTES} bytes",
        }
    raw = path.read_bytes()
    if not is_text_serialization(raw):
        return {"unsupported": "binary serialization"}
    return raw.decode("utf-8", errors="replace")


def split_unity_docs(text: str) -> list[tuple[int, int, bool, str]]:
    """Return (class_id, file_id, stripped, body_text) for each document."""
    matches = list(_DOC_HEADER.finditer(text))
    if not matches:
        return []

    docs: list[tuple[int, int, bool, str]] = []
    for i, match in enumerate(matches):
        class_id = int(match.group(1))
        file_id = int(match.group(2))
        stripped = bool(match.group(3))
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].strip("\n")
        docs.append((class_id, file_id, stripped, body))
    return docs


def parse_doc_body(body: str) -> dict[str, Any]:
    """Parse a single document body (starts with e.g. ``GameObject:``)."""
    if not body.strip():
        return {}
    try:
        parsed = yaml.load(body, Loader=_Loader)
    except yaml.YAMLError:
        parsed = yaml.load(body, Loader=yaml.SafeLoader)
    if parsed is None:
        return {}
    if isinstance(parsed, dict):
        if len(parsed) == 1:
            inner = next(iter(parsed.values()))
            if isinstance(inner, dict):
                return inner
        return parsed
    return {}


def parse_unity_yaml(text: str) -> list[Doc]:
    """Parse full Unity YAML text into Doc objects."""
    result: list[Doc] = []
    for class_id, file_id, stripped, body in split_unity_docs(text):
        data = parse_doc_body(body)
        result.append(
            Doc(class_id=class_id, file_id=file_id, stripped=stripped, data=data)
        )
    return result


def parse_unity_file(path: Path) -> list[Doc] | dict[str, str]:
    """Read and parse a Unity asset path."""
    content = read_unity_file(path)
    if isinstance(content, dict):
        return content
    return parse_unity_yaml(content)