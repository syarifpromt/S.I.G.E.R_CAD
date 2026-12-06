"""Normalisasi argumen tool MCP agar toleran terhadap variasi format LLM."""

from __future__ import annotations

from typing import Any

_OPTIONAL_STR_ARG_KEYS = frozenset({
    "doc",
    "template",
    "name",
    "label",
    "feature",
    "body",
    "ofFace",
    "loop",
    "component",
    "sketch",
    "units",
    "type",
    "surface",
    "curve",
    "normal",
    "parallelTo",
    "extreme",
    "id",
})

_ENTITY_REF_KEYS = frozenset({
    "a", "b", "c", "d",  # assembly mate entities
    "on",
    "base",
    "axis",
    "second",
    "plane",
    "face",
    "body",
    "directionRef",
    "section",
})


def _coerce_entity_ref_value(value: Any) -> Any:
    """Konversi string singkat (mis. 'front', 'Sketch1') menjadi EntityRef {'name': ...}."""
    if isinstance(value, str):
        text = value.strip()
        if text:
            return {"name": text}
        return None
    if isinstance(value, dict):
        return _clean_entity_ref_dict(value)
    return value


def _clean_entity_filter_dict(raw_filter: dict[str, Any]) -> dict[str, Any]:
    """Buang field kosong hasil strict-schema padding (\"\", [], 0 pada ukuran filter) dan normalisasi ofFace."""
    cleaned: dict[str, Any] = {}
    for k, v in raw_filter.items():
        if k in {"reason", "explanation", "comment", "description"}:
            continue
        if v is None or v == "" or v == []:
            continue
        if (
            k in ("radiusMm", "lengthMm", "withinMm", "angleTolDeg", "radiusTolMm")
            and isinstance(v, (int, float))
            and v <= 0
        ):
            continue
        if k == "ofFace" and isinstance(v, dict):
            face_ref = v.get("id") or v.get("name")
            if isinstance(face_ref, str) and face_ref.strip():
                cleaned[k] = face_ref.strip()
            continue
        cleaned[k] = v
    return cleaned


def _clean_sketch_entity_dict(raw_entity: dict[str, Any]) -> dict[str, Any]:
    """Normalisasi alias argumen sketch_add umum (mis. point -> from, start/end -> from/to)."""
    entity = dict(raw_entity)
    kind = str(entity.get("kind") or "").strip().lower()
    if kind in ("line", "centerline", "slot"):
        if "from" not in entity or entity.get("from") in (None, "", []):
            if entity.get("point") not in (None, "", []):
                entity["from"] = entity.pop("point")
            elif entity.get("start") not in (None, "", []):
                entity["from"] = entity.pop("start")
        if (
            ("to" not in entity or entity.get("to") in (None, "", []))
            and entity.get("end") not in (None, "", [])
        ):
            entity["to"] = entity.pop("end")
    elif kind in ("circle", "arc", "rectangle", "polygon", "ellipse"):
        if "center" not in entity or entity.get("center") in (None, "", []):
            if entity.get("point") not in (None, "", []):
                entity["center"] = entity.pop("point")
            elif entity.get("at") not in (None, "", []):
                entity["center"] = entity.pop("at")
    elif kind == "point":
        if (
            ("at" not in entity or entity.get("at") in (None, "", []))
            and entity.get("point") not in (None, "", [])
        ):
            entity["at"] = entity.pop("point")
    return _clean_strict_mcp_args(entity)


def _clean_entity_ref_dict(raw_ref: dict[str, Any]) -> dict[str, Any]:
    """Bersihkan EntityRef dari string kosong atau filter kosong."""
    cleaned: dict[str, Any] = {}
    for k, v in raw_ref.items():
        if k in {"reason", "explanation", "comment", "description"}:
            continue
        if v is None or v == "" or v == []:
            continue
        if k == "expect" and isinstance(v, (int, float)) and v <= 0:
            continue
        if k == "tolMm" and isinstance(v, (int, float)) and v <= 0:
            continue
        if k == "where" and isinstance(v, dict):
            sub = _clean_entity_filter_dict(v)
            if sub:
                cleaned[k] = sub
            continue
        cleaned[k] = v
    return cleaned


def _clean_strict_mcp_args(
    func_args: dict[str, Any],
    *,
    tool_name: str | None = None,
) -> dict[str, Any]:
    """Normalisasi argumen MCP agar sentinel strict-mode & alias umum LLM tidak memicu error."""
    if not isinstance(func_args, dict):
        return {}

    working = dict(func_args)
    normalized_tool = (tool_name or "").strip().lower()
    if normalized_tool == "feature_thread" and isinstance(working.get("size"), str):
        working["size"] = working["size"].replace("×", "x")

    if normalized_tool == "asm_insert" and isinstance(working.get("rotation"), dict):
        rotation = dict(working["rotation"])
        if rotation.get("angleDeg") == 0:
            # Strict-mode fillers sometimes send axis=null and an unsupported
            # pivot for a zero-angle rotation; the complete transform is a no-op.
            working.pop("rotation")
        elif rotation.get("pointMm") == [0, 0, 0]:
            rotation.pop("pointMm")  # asm_insert already rotates about its origin.
            working["rotation"] = rotation

    if normalized_tool == "sketch_start":
        if "on" not in working or working.get("on") in (None, "", {}):
            if working.get("plane") not in (None, "", {}):
                working["on"] = working.pop("plane")
            elif working.get("face") not in (None, "", {}):
                working["on"] = working.pop("face")
        if isinstance(working.get("on"), str):
            coerced = _coerce_entity_ref_value(working["on"])
            if coerced:
                working["on"] = coerced

    elif normalized_tool == "ref_plane":
        if isinstance(working.get("base"), str):
            coerced = _coerce_entity_ref_value(working["base"])
            if coerced:
                working["base"] = coerced

    elif normalized_tool == "feature_loft":
        for list_key in ("profiles", "guides"):
            if isinstance(working.get(list_key), list):
                working[list_key] = [
                    _coerce_entity_ref_value(p) if isinstance(p, str) else p
                    for p in working[list_key]
                    if p not in (None, "")
                ]

    elif normalized_tool == "feature_deform":
        if isinstance(working.get("faces"), list):
            working["faces"] = [
                _coerce_entity_ref_value(f) if isinstance(f, str) else f
                for f in working["faces"]
                if f not in (None, "")
            ]
        for ref_key in ("body", "tool"):
            if isinstance(working.get(ref_key), str):
                coerced = _coerce_entity_ref_value(working[ref_key])
                if coerced:
                    working[ref_key] = coerced

    elif normalized_tool == "feature_revolve":
        axis_val = working.get("axis")
        axis_name = ""
        if isinstance(axis_val, str):
            axis_name = axis_val.strip().lower().replace("-", "_").replace(" ", "_")
        elif isinstance(axis_val, dict) and set(axis_val.keys()) <= {"name", "type"}:
            axis_name = str(axis_val.get("name") or "").strip().lower().replace("-", "_").replace(" ", "_")
        if axis_name in {"auto", "centerline", "$centerline", "revolve_axis", "sumbu", "sumbu_putar"}:
            working.pop("axis", None)

    cleaned: dict[str, Any] = {}
    for k, v in working.items():
        if k in _OPTIONAL_STR_ARG_KEYS and v == "":
            continue
        if k in ("near", "at") and v == []:
            continue
        if k == "where" and isinstance(v, dict):
            sub = _clean_entity_filter_dict(v)
            if sub:
                cleaned[k] = sub
            continue
        if k in _ENTITY_REF_KEYS:
            if isinstance(v, str):
                sub = _coerce_entity_ref_value(v)
                if sub:
                    cleaned[k] = sub
                continue
            if isinstance(v, dict):
                sub = _clean_entity_ref_dict(v)
                if sub:
                    cleaned[k] = sub
                continue
        if isinstance(v, list):
            new_items = []
            for item in v:
                if isinstance(item, dict):
                    if k == "entities" or "kind" in item:
                        item_clean = _clean_sketch_entity_dict(item)
                    elif any(rk in item for rk in ("id", "at", "where", "name", "type")):
                        item_clean = _clean_entity_ref_dict(item)
                    else:
                        item_clean = _clean_strict_mcp_args(item)
                    new_items.append(item_clean)
                else:
                    new_items.append(item)
            cleaned[k] = new_items
            continue
        cleaned[k] = v
    return cleaned
