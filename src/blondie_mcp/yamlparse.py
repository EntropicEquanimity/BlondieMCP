"""Unity YAML document splitting and parsing."""

from __future__ import annotations

import pickle
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_LARGE_FILE_BYTES = 20 * 1024 * 1024

_DOC_HEADER = re.compile(
    r"^--- !u!(\d+) &(-?\d+)( stripped)?\s*$",
    re.MULTILINE,
)

# The single top-level key of a document ("MeshCollider:"): its class name.
_TYPE_KEY = re.compile(r"([A-Za-z_]\w{0,63}):[ \t]*\r?(?:\n|$)")

_LFS_PREFIX = b"version https://git-lfs.github.com/spec/"

_SURROGATE = re.compile("[\ud800-\udfff]")

# Parsed documents are kept between calls as pickles: exactly sized, fast to load, and each caller gets its own copy.
_CACHE_MAX_BYTES = 128 * 1024 * 1024
_cache: OrderedDict[str, tuple[tuple[int, int], bytes]] = OrderedDict()  # path -> ((mtime_ns, size), pickled docs)
_cache_bytes = 0
_cache_lock = threading.Lock()


def clean_text(text: str) -> str:
    """Join UTF-16 surrogate pairs (how Unity writes emoji) and replace lone ones, which cannot be encoded."""
    if not _SURROGATE.search(text):
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _unity_loader(base: type) -> type:
    """A safe loader that keeps Unity's plain strings as strings.

    Unity writes bools as 0/1, so names like On, Off, Yes or No are text; ``=`` and ``<<`` are text too.
    """

    class UnityLoader(base):  # type: ignore[misc, valid-type]
        def construct_scalar(self, node: Any) -> Any:
            if isinstance(node, yaml.ScalarNode):
                node.value = clean_text(node.value)
            return super().construct_scalar(node)

        def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
            mapping = super().construct_mapping(node, deep)
            # Names stay as written, so objects called null, 007 or 1.50 are not converted.
            raw = {
                k.value: v.value
                for k, v in node.value
                if k.value in ("m_Name", "propertyPath", "value") and isinstance(v, yaml.ScalarNode)
            }
            if "m_Name" in raw:
                mapping["m_Name"] = raw["m_Name"]
            if raw.get("propertyPath") == "m_Name" and "value" in raw:
                mapping["value"] = raw["value"]
            return mapping

    UnityLoader.yaml_implicit_resolvers = {
        first: [(tag, rx) for tag, rx in resolvers if not tag.endswith((":bool", ":timestamp", ":value", ":merge"))]
        for first, resolvers in base.yaml_implicit_resolvers.items()
    }
    # Unity writes none of these tags; keep them to types that can be printed as JSON.
    for tag in ("binary", "timestamp"):
        UnityLoader.add_constructor(f"tag:yaml.org,2002:{tag}", UnityLoader.construct_scalar)
    UnityLoader.add_constructor(
        "tag:yaml.org,2002:set", lambda loader, node: list(loader.construct_mapping(node, deep=True))
    )
    return UnityLoader


_SafeLoader = _unity_loader(yaml.SafeLoader)
_Loader = _unity_loader(yaml.CSafeLoader) if hasattr(yaml, "CSafeLoader") else _SafeLoader

_TAG = "tag:yaml.org,2002:"
_STR, _INT, _FLOAT, _NULL, _MAP, _SEQ = (_TAG + name for name in ("str", "int", "float", "null", "map", "seq"))


def _build(loader: Any, node: Any) -> Any:
    """What the loader's constructor makes of *node*, in about a fifth of the time; raises on anything unusual."""
    kind, tag = node.__class__, node.tag
    if kind is yaml.ScalarNode:
        value = node.value
        if _SURROGATE.search(value):
            node.value = value = clean_text(value)
        if tag == _STR:
            return value
        if tag == _INT:
            if value.isdigit() and (value[0] != "0" or len(value) == 1):
                return int(value)
            return loader.construct_yaml_int(node)
        if tag == _NULL:
            return None
        if tag == _FLOAT:
            return loader.construct_yaml_float(node)
    elif kind is yaml.MappingNode and tag == _MAP:
        mapping: dict[Any, Any] = {}
        raw: dict[str, str] = {}
        for key_node, value_node in node.value:
            key = _build(loader, key_node)
            mapping[key] = _build(loader, value_node)
            name = key_node.value
            if name in ("m_Name", "propertyPath", "value") and value_node.__class__ is yaml.ScalarNode:
                raw[name] = value_node.value
        # Same as UnityLoader.construct_mapping: names stay as written.
        if "m_Name" in raw:
            mapping["m_Name"] = raw["m_Name"]
        if raw.get("propertyPath") == "m_Name" and "value" in raw:
            mapping["value"] = raw["value"]
        return mapping
    elif kind is yaml.SequenceNode and tag == _SEQ:
        return [_build(loader, item) for item in node.value]
    raise ValueError("leave this node to the loader")


def _load(body: str) -> Any:
    """``yaml.load(body, Loader=_Loader)``, faster for the plain documents Unity writes."""
    try:
        loader = _Loader(body)
        try:
            node = loader.get_single_node()
            return None if node is None else _build(loader, node)
        finally:
            loader.dispose()
    except Exception:  # the loader itself decides what it returns or raises
        return yaml.load(body, Loader=_Loader)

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
    type_name: str = ""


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
    if raw.startswith(_LFS_PREFIX):
        return {
            "error": "git_lfs_pointer",
            "hint": "This file is a Git LFS pointer; its content is not downloaded. Run `git lfs pull`.",
        }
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


def _reject_aliases(body: str, loader: type) -> None:
    """Unity writes no YAML aliases, and they can expand without bound or contain themselves."""
    if "&" in body and "*" in body:  # an alias needs both an anchor and a *name
        if any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(body, Loader=loader)):
            raise ValueError("YAML aliases are not supported")


def parse_doc_body(body: str) -> dict[str, Any]:
    """Parse a single document body (starts with e.g. ``GameObject:``)."""
    if not body.strip():
        return {}
    try:
        _reject_aliases(body, _Loader)
        parsed = _load(body)
    except yaml.YAMLError:
        _reject_aliases(body, _SafeLoader)
        parsed = yaml.load(body, Loader=_SafeLoader)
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
        key = _TYPE_KEY.match(body)
        result.append(
            Doc(class_id=class_id, file_id=file_id, stripped=stripped, data=data, type_name=key[1] if key else "")
        )
    return result


def parse_unity_file(path: Path) -> list[Doc] | dict[str, str]:
    """Read and parse a Unity asset path; a file unchanged since last time is not parsed again."""
    global _cache_bytes
    stat = path.stat()
    key, stamp = str(path), (stat.st_mtime_ns, stat.st_size)
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] == stamp:
            _cache.move_to_end(key)
        else:
            cached = None
    if cached:
        return pickle.loads(cached[1])

    result = _parse_unity_file(path)
    if isinstance(result, list):  # problems are looked at afresh each time
        try:
            blob = pickle.dumps(result, pickle.HIGHEST_PROTOCOL)
        except RecursionError:  # very deeply nested data is simply not kept
            return result
        with _cache_lock:
            old = _cache.pop(key, None)
            if old:
                _cache_bytes -= len(old[1])
            if len(blob) <= _CACHE_MAX_BYTES:
                _cache[key] = (stamp, blob)
                _cache_bytes += len(blob)
                while _cache_bytes > _CACHE_MAX_BYTES:
                    _cache_bytes -= len(_cache.popitem(last=False)[1][1])
    return result


def _parse_unity_file(path: Path) -> list[Doc] | dict[str, str]:
    content = read_unity_file(path)
    if isinstance(content, dict):
        return content
    try:
        return parse_unity_yaml(content)
    except Exception as exc:  # one bad file must not fail a whole-project tool
        return {"error": "parse_error", "hint": f"Could not parse {path.name}: {type(exc).__name__}"}