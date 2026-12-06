"""Compiler from `SigerProgram` (`SIGER-DSL`) to Executable SOLIDWORKS MCP Feature Units (v5.1).

Strictly aligned 100% with `cad-engine` C# contracts (`EntityRef`, `EntityFilter.body`,
`EntityFilter.parallelTo`, `feature_shell.removeFaces`, `feature_pattern_*.features: string[]`,
`SketchEntity` camelCase & `rounded_rectangle` expansion) and includes Kinematic Auto-Seating
so bottle/gallon caps and neck handles NEVER sink to `y = 0`.
"""
from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from typing import Any

from .curved_link import expand_curved_eye_link

from .parametric_macros import (
    expand_triangular_gusset,
    expand_ergonomic_loft_body,
    expand_fitted_cap_or_lid,
    expand_hole_pattern,
    expand_hollow_revolve_vessel,
    expand_neck_collar_handle,
    expand_open_u_slot_cut,
    expand_plate_or_flange_base,
    expand_stepped_profile_extrude,
    expand_stepped_revolve_shaft,
    expand_sweep_cable_or_tube,
    expand_tangent_lug_or_ear,
    expand_through_slot_or_groove,
    expand_upright_tab_or_web,
    expand_vertical_cylindrical_hub,
)

_VALID_CSHARP_SKETCH_KINDS = frozenset(
    {"line", "centerline", "polyline", "rectangle", "circle", "arc", "slot", "polygon", "ellipse", "spline", "point", "text"}
)

_CAP_NAME_RE = re.compile(r"(?:tutup|cap|lid|penutup|stopper|plug_top)", re.IGNORECASE)

_SKETCH_ENTITY_KEY_MAP: dict[str, str] = {
    "width_mm": "widthMm",
    "height_mm": "heightMm",
    "diameter_mm": "diameterMm",
    "radius_mm": "radiusMm",
    "start_deg": "startDeg",
    "end_deg": "endDeg",
    "major_mm": "majorMm",
    "minor_mm": "minorMm",
    "angle_deg": "angleDeg",
    "corner_radius_mm": "cornerRadiusMm",
    "length_mm": "lengthMm",
    "font_mm": "heightMm",
}


@dataclass
class CompiledFeatureUnit:
    node_id: str
    op: str
    label: str
    steps: list[dict[str, Any]]
    appearance: dict[str, Any] | None = None
    source_node: dict[str, Any] = field(default_factory=dict)


@dataclass
class CompiledComponentPlan:
    doc_name: str
    quantity: int
    units: list[CompiledFeatureUnit]
    appearances: list[dict[str, Any]]
    material: str | None = None
    envelope_mm: dict[str, float] | None = None


@dataclass
class CompiledExecutionPlan:
    title: str
    summary: str
    mode: str
    assumptions: list[str]
    components: list[CompiledComponentPlan]
    assembly: dict[str, Any] | None = None


def _sanitize_entity_filter_dict(raw_where: dict[str, Any]) -> dict[str, Any]:
    """Ensure every field inside `EntityRef.where` matches `SolidWorksMcp.Core.Model.EntityFilter`."""
    out: dict[str, Any] = {}
    for k, v in raw_where.items():
        dst_k = k
        if k == "ofBody":
            dst_k = "body"
        elif k == "parallel":
            dst_k = "parallelTo"
        if dst_k == "body" and isinstance(v, str) and v.strip().startswith("@"):
            token = v.strip()[1:].split(".", 1)[0]
            out[dst_k] = {"$sym_body": token}
        else:
            out[dst_k] = copy.deepcopy(v)
    return out


def compile_symbolic_selector(ref: Any, default_kind: str = "edge") -> Any:
    """Translate symbolic `@node.selector` strings/dicts into 100% C#-valid `EntityRef` descriptors."""
    if isinstance(ref, list):
        out_list: list[Any] = []
        for item in ref:
            compiled = compile_symbolic_selector(item, default_kind=default_kind)
            if isinstance(compiled, list):
                out_list.extend(compiled)
            elif compiled not in (None, {}):
                out_list.append(compiled)
        return out_list

    if isinstance(ref, dict):
        # Unwrap common LLM wrapper hallucinations like {"ofFace": "@pelat.top_face"} or {"face": "@a.top_face"}
        if len(ref) == 1:
            only_k, only_v = next(iter(ref.items()))
            if only_k in {"ofFace", "face", "target", "plane", "on", "edge", "body"} and isinstance(only_v, str) and only_v.strip().startswith("@"):
                return compile_symbolic_selector(only_v, default_kind=default_kind)
            if only_k == "name" and isinstance(only_v, str) and only_v.strip().startswith("@"):
                return compile_symbolic_selector(only_v, default_kind=default_kind)
        copied = copy.deepcopy(ref)
        if isinstance(copied.get("where"), dict):
            copied["where"] = _sanitize_entity_filter_dict(copied["where"])
        # Remove invalid top-level EntityRef keys that C# rejects
        for bad_k in ("ofFace", "ofBody"):
            if bad_k in copied:
                val = copied.pop(bad_k)
                if isinstance(val, str) and val.strip().startswith("@"):
                    return compile_symbolic_selector(val, default_kind=default_kind)
        return copied

    text = str(ref or "").strip()
    if not text.startswith("@"):
        if default_kind == "feature_name":
            return {"$sym_feature_name": text} if text else ""
        if default_kind == "plane":
            return {"name": text or "front"}
        return {"name": text} if text else {}

    token = text[1:]
    if "." in token:
        node_ref, attr = token.split(".", 1)
    else:
        node_ref, attr = token, "feature_name" if default_kind == "feature_name" else "body"
    attr = attr.strip().lower()

    if default_kind == "feature_name":
        return {"$sym_feature_name": node_ref}
    if attr in {"body", "solid"}:
        return {"$sym_body": node_ref}
    if attr == "feature":
        return {"$sym_feature": node_ref}
    if attr in {"top_face", "upper_face"}:
        return {"where": {"surface": "plane", "extreme": "+y", "body": {"$sym_body": node_ref}}, "expect": 1}
    if attr in {"bottom_face", "lower_face"}:
        return {"where": {"surface": "plane", "extreme": "-y", "body": {"$sym_body": node_ref}}, "expect": 1}
    if attr in {"front_face"}:
        return {"where": {"surface": "plane", "extreme": "+z", "body": {"$sym_body": node_ref}}, "expect": 1}
    if attr in {"back_face"}:
        return {"where": {"surface": "plane", "extreme": "-z", "body": {"$sym_body": node_ref}}, "expect": 1}
    if attr in {"right_face"}:
        return {"where": {"surface": "plane", "extreme": "+x", "body": {"$sym_body": node_ref}}, "expect": 1}
    if attr in {"left_face"}:
        return {"where": {"surface": "plane", "extreme": "-x", "body": {"$sym_body": node_ref}}, "expect": 1}
    if attr in {"cylindrical_face", "outer_cylinder"}:
        return {"where": {"surface": "cylinder", "body": {"$sym_body": node_ref}}}
    if attr in {"circular_edges", "outer_circular_edges", "round_edges"}:
        return [{"where": {"curve": "circle", "body": {"$sym_body": node_ref}}}]
    if attr in {"top_edges"}:
        return [{"where": {"extreme": "+y", "body": {"$sym_body": node_ref}}}]
    if attr in {"bottom_edges"}:
        return [{"where": {"extreme": "-y", "body": {"$sym_body": node_ref}}}]
    if attr in {"vertical_edges"}:
        return [{"where": {"curve": "line", "parallelTo": "y", "body": {"$sym_body": node_ref}}}]
    if attr in {"horizontal_edges_x", "x_edges"}:
        return [{"where": {"curve": "line", "parallelTo": "x", "body": {"$sym_body": node_ref}}}]
    if attr in {"horizontal_edges_z", "z_edges"}:
        return [{"where": {"curve": "line", "parallelTo": "z", "body": {"$sym_body": node_ref}}}]
    if attr in {"all_edges", "edges"}:
        return [{"where": {"body": {"$sym_body": node_ref}}}]
    if default_kind == "edge":
        raise ValueError(f"Selector edge '@{node_ref}.{attr}' tidak dikenal; gunakan titik 3D aktual atau selector edge yang didukung, bukan nama edge rekaan.")
    return {"$sym_body": node_ref}


def _expand_rounded_rectangle_entity(ent: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand pseudo-kind `rounded_rectangle` into 4 tangent lines + 4 corner arcs valid for C# `sketch_add`."""
    w = max(1.0, float(ent.get("widthMm", ent.get("width_mm", 40.0))))
    h = max(1.0, float(ent.get("heightMm", ent.get("height_mm", 30.0))))
    if "center" in ent and isinstance(ent["center"], (list, tuple)) and len(ent["center"]) >= 2:
        cx, cy = float(ent["center"][0]), float(ent["center"][1])
    elif "x" in ent and "y" in ent:
        cx, cy = float(ent["x"]) + w * 0.5, float(ent["y"]) + h * 0.5
    else:
        cx, cy = 0.0, 0.0
    r = float(ent.get("cornerRadiusMm", ent.get("corner_radius_mm", ent.get("radiusMm", ent.get("radius_mm", 4.0)))))
    hw, hh = w * 0.5, h * 0.5
    r = max(0.0, min(r, hw - 0.25, hh - 0.25))
    if r <= 0.2:
        return [{"kind": "rectangle", "center": [round(cx, 4), round(cy, 4)], "widthMm": round(w, 4), "heightMm": round(h, 4)}]
    r = round(r, 4)
    return [
        {"kind": "line", "from": [round(cx - hw + r, 4), round(cy - hh, 4)], "to": [round(cx + hw - r, 4), round(cy - hh, 4)]},
        {"kind": "arc", "center": [round(cx + hw - r, 4), round(cy - hh + r, 4)], "radiusMm": r, "startDeg": 270.0, "endDeg": 360.0},
        {"kind": "line", "from": [round(cx + hw, 4), round(cy - hh + r, 4)], "to": [round(cx + hw, 4), round(cy + hh - r, 4)]},
        {"kind": "arc", "center": [round(cx + hw - r, 4), round(cy + hh - r, 4)], "radiusMm": r, "startDeg": 0.0, "endDeg": 90.0},
        {"kind": "line", "from": [round(cx + hw - r, 4), round(cy + hh, 4)], "to": [round(cx - hw + r, 4), round(cy + hh, 4)]},
        {"kind": "arc", "center": [round(cx - hw + r, 4), round(cy + hh - r, 4)], "radiusMm": r, "startDeg": 90.0, "endDeg": 180.0},
        {"kind": "line", "from": [round(cx - hw, 4), round(cy + hh - r, 4)], "to": [round(cx - hw, 4), round(cy - hh + r, 4)]},
        {"kind": "arc", "center": [round(cx - hw + r, 4), round(cy - hh + r, 4)], "radiusMm": r, "startDeg": 180.0, "endDeg": 270.0},
    ]


def normalize_sketch_entities(raw_entities: list[Any]) -> list[dict[str, Any]]:
    """Normalize raw LLM `sketch_add` entities to strict C# `SketchEntity` schema & expand `rounded_rectangle`."""
    normalized: list[dict[str, Any]] = []
    for item in raw_entities or []:
        if not isinstance(item, dict):
            continue
        ent: dict[str, Any] = {}
        for k, v in item.items():
            dst_k = _SKETCH_ENTITY_KEY_MAP.get(k, k)
            ent[dst_k] = copy.deepcopy(v)
        kind = str(ent.get("kind") or "").strip().lower()
        ent["kind"] = kind

        if kind == "rounded_rectangle":
            normalized.extend(_expand_rounded_rectangle_entity(ent))
            continue

        if kind == "rectangle":
            if isinstance(ent.get("corners"), list) and len(ent["corners"]) > 2:
                xs_r = [float(pt[0]) for pt in ent["corners"] if isinstance(pt, (list, tuple)) and len(pt) >= 2]
                ys_r = [float(pt[1]) for pt in ent["corners"] if isinstance(pt, (list, tuple)) and len(pt) >= 2]
                if xs_r and ys_r:
                    ent["corners"] = [[round(min(xs_r), 4), round(min(ys_r), 4)], [round(max(xs_r), 4), round(max(ys_r), 4)]]
            if "corners" not in ent and "center" not in ent and "x" in ent and "y" in ent:
                rx = float(ent.pop("x"))
                ry = float(ent.pop("y"))
                rw = float(ent.pop("widthMm", 10.0))
                rh = float(ent.pop("heightMm", 10.0))
                ent["corners"] = [[round(rx, 4), round(ry, 4)], [round(rx + rw, 4), round(ry + rh, 4)]]
            else:
                ent.pop("x", None)
                ent.pop("y", None)

        elif kind in {"circle", "arc", "polygon", "ellipse"}:
            if "center" not in ent and "x" in ent and "y" in ent:
                ent["center"] = [round(float(ent.pop("x")), 4), round(float(ent.pop("y")), 4)]
            else:
                ent.pop("x", None)
                ent.pop("y", None)
            if kind == "circle" and "diameterMm" not in ent and "radiusMm" in ent:
                ent["diameterMm"] = round(float(ent.pop("radiusMm")) * 2.0, 4)

        elif kind in {"line", "centerline", "slot"}:
            if "from" not in ent and "x1" in ent and "y1" in ent:
                ent["from"] = [round(float(ent.pop("x1")), 4), round(float(ent.pop("y1")), 4)]
            if "to" not in ent and "x2" in ent and "y2" in ent:
                ent["to"] = [round(float(ent.pop("x2")), 4), round(float(ent.pop("y2")), 4)]

        if kind == "slot" and ("from" not in ent or "to" not in ent) and "center" in ent:
            c = ent.pop("center")
            cx, cy = float(c[0]), float(c[1])
            w_val = float(ent.get("widthMm") or 0.0)
            h_val = float(ent.pop("heightMm", 0.0) or 0.0)
            r_val = float(ent.pop("radiusMm", 0.0) or 0.0)
            explicit_c2c = ent.pop("lengthMm", ent.pop("centerToCenterMm", ent.pop("center_to_center_mm", None)))
            if explicit_c2c is not None:
                c2c = max(0.5, float(explicit_c2c))
                ang = math.radians(float(ent.pop("angleDeg", 0.0)))
                dx, dy = (c2c * 0.5) * math.cos(ang), (c2c * 0.5) * math.sin(ang)
                if w_val <= 0.0 and r_val > 0.0:
                    ent["widthMm"] = round(r_val * 2.0, 4)
            elif h_val > 0.0 and w_val > 0.0:
                if h_val > w_val:
                    # Vertical slot (e.g. width=19, height=25 -> vertical center-to-center = 6)
                    c2c = max(0.5, h_val - w_val)
                    dx, dy = 0.0, c2c * 0.5
                    ent["widthMm"] = round(w_val, 4)
                else:
                    # Horizontal slot (width > height -> horizontal center-to-center = width - height)
                    c2c = max(0.5, w_val - h_val)
                    dx, dy = c2c * 0.5, 0.0
                    ent["widthMm"] = round(h_val, 4)
            else:
                c2c = max(0.5, w_val if w_val > 0 else 20.0)
                ang = math.radians(float(ent.pop("angleDeg", 0.0)))
                dx, dy = (c2c * 0.5) * math.cos(ang), (c2c * 0.5) * math.sin(ang)
                if w_val <= 0.0 and r_val > 0.0:
                    ent["widthMm"] = round(r_val * 2.0, 4)
            ent["from"] = [round(cx - dx, 4), round(cy - dy, 4)]
            ent["to"] = [round(cx + dx, 4), round(cy + dy, 4)]
        elif kind == "slot":
            ent.pop("heightMm", None)
            ent.pop("radiusMm", None)
            ent.pop("angleDeg", None)

        elif kind == "polyline" and isinstance(ent.get("points"), list):
            clean_pts: list[list[float]] = []
            for pt in ent["points"]:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    p2 = [round(float(pt[0]), 5), round(float(pt[1]), 5)]
                    if not clean_pts or math.hypot(p2[0] - clean_pts[-1][0], p2[1] - clean_pts[-1][1]) > 1e-4:
                        clean_pts.append(p2)
            if ent.get("closed") is not False and len(clean_pts) >= 3:
                if math.hypot(clean_pts[-1][0] - clean_pts[0][0], clean_pts[-1][1] - clean_pts[0][1]) <= 1e-4:
                    clean_pts.pop()
                # Iteratively prune cyclic colinear midpoints & 180° zero-area fold-back spikes (e.g. [-17.5,6]->[-32.5,6]->[-2.5,6] -> EntXEnt!)
                changed = True
                while changed and len(clean_pts) >= 3:
                    changed = False
                    m_pts = len(clean_pts)
                    for idx_p in range(m_pts):
                        pa = clean_pts[(idx_p - 1) % m_pts]
                        pb = clean_pts[idx_p]
                        pc = clean_pts[(idx_p + 1) % m_pts]
                        ux, uy = pb[0] - pa[0], pb[1] - pa[1]
                        vx, vy = pc[0] - pb[0], pc[1] - pb[1]
                        lu, lv = math.hypot(ux, uy), math.hypot(vx, vy)
                        if lu <= 1e-4 or lv <= 1e-4 or abs(ux * vy - uy * vx) <= 1e-5 * lu * lv:
                            clean_pts.pop(idx_p)
                            changed = True
                            break
            ent["points"] = clean_pts

        # Strip helper keys not belonging to C# `SketchEntity`
        ent.pop("cornerRadiusMm", None)
        ent.pop("lengthMm", None)
        normalized.append(ent)
    return normalized


def _extract_entity_y_bounds(entities: list[dict[str, Any]]) -> tuple[float, float] | None:
    ys: list[float] = []
    for ent in entities:
        if ent.get("kind") == "centerline":
            continue
        for key in ("from", "to", "start", "mid", "end", "center", "at"):
            val = ent.get(key)
            if isinstance(val, (list, tuple)) and len(val) >= 2 and isinstance(val[1], (int, float)):
                ys.append(float(val[1]))
        for key in ("points", "corners"):
            pts = ent.get(key)
            if isinstance(pts, list):
                for pt in pts:
                    if isinstance(pt, (list, tuple)) and len(pt) >= 2 and isinstance(pt[1], (int, float)):
                        ys.append(float(pt[1]))
    return (min(ys), max(ys)) if ys else None


def _shift_entity_y(entities: list[dict[str, Any]], dy: float) -> list[dict[str, Any]]:
    shifted = copy.deepcopy(entities)
    for ent in shifted:
        for key in ("from", "to", "start", "mid", "end", "center", "at"):
            val = ent.get(key)
            if isinstance(val, list) and len(val) >= 2 and isinstance(val[1], (int, float)):
                val[1] = round(float(val[1]) + dy, 4)
        for key in ("points", "corners"):
            pts = ent.get(key)
            if isinstance(pts, list):
                for pt in pts:
                    if isinstance(pt, list) and len(pt) >= 2 and isinstance(pt[1], (int, float)):
                        pt[1] = round(float(pt[1]) + dy, 4)
    return shifted


def _auto_seat_cap_and_accessories(features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Kinematic auto-seating pass: ensures caps & neck handles seat on the vessel rim instead of y=0."""
    out = copy.deepcopy(features)
    vessel_rim_r: float | None = None
    vessel_rim_y: float | None = None

    for node in out:
        op = node.get("op")
        params = node.get("params") or {}
        if op == "hollow_revolve_vessel":
            pts = params.get("outer_points") or params.get("profile_points") or []
            if isinstance(pts, list) and pts:
                last_pt = pts[-1]
                if isinstance(last_pt, dict):
                    vessel_rim_r = float(last_pt.get("x", last_pt.get("r", 18.0)))
                    vessel_rim_y = float(last_pt.get("y", 200.0))
                elif isinstance(last_pt, (list, tuple)) and len(last_pt) >= 2:
                    vessel_rim_r = float(last_pt[0])
                    vessel_rim_y = float(last_pt[1])
            continue

        if vessel_rim_y is None or vessel_rim_r is None or vessel_rim_y < 30.0:
            continue

        if op == "fitted_cap_or_lid":
            cur_seat = params.get("seat_y_mm", params.get("mount_y_mm"))
            if not isinstance(cur_seat, (int, float)) or float(cur_seat) < vessel_rim_y * 0.45:
                params["seat_y_mm"] = round(vessel_rim_y, 3)
            if "neck_outer_diameter_mm" not in params and "neck_outer_radius_mm" not in params:
                params["neck_outer_radius_mm"] = round(vessel_rim_r, 3)
            node["params"] = params

        elif op == "neck_collar_handle":
            cur_collar_y = params.get("collar_y_mm", params.get("seat_y_mm"))
            if not isinstance(cur_collar_y, (int, float)) or float(cur_collar_y) < vessel_rim_y * 0.45:
                params["collar_y_mm"] = round(max(10.0, vessel_rim_y - 16.0), 3)
            if "neck_outer_diameter_mm" not in params and "neck_outer_radius_mm" not in params:
                params["neck_outer_radius_mm"] = round(vessel_rim_r, 3)
            cur_top_y = params.get("handle_top_y_mm")
            if not isinstance(cur_top_y, (int, float)) or float(cur_top_y) <= vessel_rim_y + 15.0:
                params["handle_top_y_mm"] = round(vessel_rim_y + 56.0, 3)
            node["params"] = params

        elif op == "revolve" and _CAP_NAME_RE.search(f"{node.get('id', '')} {node.get('label', '')}"):
            ents = params.get("entities") or []
            bounds = _extract_entity_y_bounds(ents)
            if bounds is not None:
                min_y, max_y = bounds
                cap_h = max(4.0, max_y - min_y)
                if max_y < vessel_rim_y * 0.55:
                    overlap = min(14.0, cap_h * 0.45)
                    target_bot = vessel_rim_y - overlap
                    params["entities"] = _shift_entity_y(ents, target_bot - min_y)
                    node["params"] = params
                    if node.get("merge") is None:
                        node["merge"] = False

    return out


def _vec3_norm(v: Any) -> list[float] | None:
    if not isinstance(v, (list, tuple)) or len(v) < 3:
        return None
    x, y, z = float(v[0]), float(v[1]), float(v[2])
    m = math.sqrt(x * x + y * y + z * z)
    if not math.isfinite(m) or m < 1e-9:
        return None
    return [x / m, y / m, z / m]


def _vec3_cross(a: list[float], b: list[float]) -> list[float]:
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _resolve_custom_3d_plane_frame(params: dict[str, Any]) -> dict[str, list[float]] | None:
    """Resolve optional 3D datum plane frame (`plane_origin_3d` + `plane_u_axis_3d`/`plane_v_axis_3d` or `plane_normal_3d`)."""
    raw_o = params.get("plane_origin_3d")
    if not isinstance(raw_o, (list, tuple)) or len(raw_o) < 3:
        return None
    origin = [float(raw_o[0]), float(raw_o[1]), float(raw_o[2])]
    u_hat = _vec3_norm(params.get("plane_u_axis_3d"))
    v_raw = params.get("plane_v_axis_3d")
    n_hat = _vec3_norm(params.get("plane_normal_3d"))
    if u_hat is not None and isinstance(v_raw, (list, tuple)) and len(v_raw) >= 3:
        v_vec = [float(v_raw[0]), float(v_raw[1]), float(v_raw[2])]
        n_calc = _vec3_norm(_vec3_cross(u_hat, v_vec))
        if n_calc is not None:
            if n_hat is not None and (n_calc[0] * n_hat[0] + n_calc[1] * n_hat[1] + n_calc[2] * n_hat[2]) < 0:
                n_calc = [-n_calc[0], -n_calc[1], -n_calc[2]]
            v_hat = _vec3_norm(_vec3_cross(n_calc, u_hat))
            if v_hat is not None:
                return {"origin": origin, "u_axis": u_hat, "v_axis": v_hat, "normal": n_calc}
    if n_hat is not None:
        if u_hat is None or abs(u_hat[0] * n_hat[0] + u_hat[1] * n_hat[1] + u_hat[2] * n_hat[2]) > 0.95:
            up_ref = [0.0, 1.0, 0.0] if abs(n_hat[1]) < 0.9 else [0.0, 0.0, -1.0]
            u_hat = _vec3_norm(_vec3_cross(up_ref, n_hat)) or [1.0, 0.0, 0.0]
        else:
            dot_un = u_hat[0] * n_hat[0] + u_hat[1] * n_hat[1] + u_hat[2] * n_hat[2]
            u_hat = _vec3_norm([u_hat[0] - dot_un * n_hat[0], u_hat[1] - dot_un * n_hat[1], u_hat[2] - dot_un * n_hat[2]]) or [1.0, 0.0, 0.0]
        v_hat = _vec3_norm(_vec3_cross(n_hat, u_hat))
        if v_hat is not None:
            return {"origin": origin, "u_axis": u_hat, "v_axis": v_hat, "normal": n_hat}
    return None


def _compile_sketch_target(params: dict[str, Any], node_id: str) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, list[float]] | None]:
    """Build optional offset or 3-point angled `ref_plane` + `on` selector for sketch-based operations."""
    custom_frame = _resolve_custom_3d_plane_frame(params)
    if custom_frame is not None:
        pl_placeholder = f"$angled_plane_{node_id}"
        o = custom_frame["origin"]
        u = custom_frame["u_axis"]
        v = custom_frame["v_axis"]
        span = 25.0
        p1 = [round(o[0], 5), round(o[1], 5), round(o[2], 5)]
        p2 = [round(o[0] + span * u[0], 5), round(o[1] + span * u[1], 5), round(o[2] + span * u[2], 5)]
        p3 = [round(o[0] + span * v[0], 5), round(o[1] + span * v[1], 5), round(o[2] + span * v[2], 5)]
        return (
            [
                {
                    "tool": "ref_plane",
                    "args": {
                        "kind": "three_points",
                        "points": [p1, p2, p3],
                        "name": f"Pln_{node_id}",
                    },
                    "_bind_plane": pl_placeholder,
                }
            ],
            {"name": pl_placeholder},
            custom_frame,
        )

    on_raw = params.get("on", params.get("plane", "front"))
    offset_mm = params.get("offset_plane_mm", params.get("plane_offset_mm"))
    pre_steps: list[dict[str, Any]] = []

    if isinstance(on_raw, dict):
        base_sel = compile_symbolic_selector(on_raw, default_kind="face")
        if isinstance(base_sel, list) and base_sel:
            base_sel = base_sel[0]
    elif isinstance(on_raw, str) and on_raw.strip().startswith("@"):
        base_sel = compile_symbolic_selector(on_raw, default_kind="face")
        if isinstance(base_sel, list) and base_sel:
            base_sel = base_sel[0]
    else:
        base_sel = {"name": str(on_raw or "front").strip().lower()}

    if isinstance(offset_mm, (int, float)) and abs(float(offset_mm)) > 1e-4:
        pl_placeholder = f"$offset_plane_{node_id}"
        off_val = float(offset_mm)
        pre_steps.append(
            {
                "tool": "ref_plane",
                "args": {
                    "kind": "offset",
                    "base": base_sel,
                    "offsetMm": round(abs(off_val), 4),
                    **({"flip": True} if off_val < 0 else {}),
                    "name": f"Pln_{node_id}",
                },
                "_bind_plane": pl_placeholder,
            }
        )
        return pre_steps, {"name": pl_placeholder}, None
    return pre_steps, base_sel, None


def _normalize_direction_axis(raw_dir: Any, default: str = "+x") -> str:
    if isinstance(raw_dir, dict):
        raw_dir = raw_dir.get("axis") or raw_dir.get("direction") or default
    s = str(raw_dir or default).strip().lower()
    if s in {"x", "y", "z"}:
        return f"+{s}"
    if s in {"+x", "-x", "+y", "-y", "+z", "-z"}:
        return s
    return default


def _compile_raw_feature_node(node: dict[str, Any]) -> list[dict[str, Any]]:
    op = node["op"]
    node_id = node["id"]
    params = node["params"]

    if op in {"extrude", "cut_extrude"}:
        is_cut = op == "cut_extrude" or bool(params.get("cut", False))
        pre_steps, on_sel, custom_frame = _compile_sketch_target(params, node_id)
        raw_ents = params.get("entities") or params.get("sketch_entities") or params.get("profile") or []
        if isinstance(raw_ents, dict):
            raw_ents = [raw_ents]
        entities = normalize_sketch_entities(raw_ents)
        if not entities:
            if isinstance(params.get("circle"), dict):
                entities = normalize_sketch_entities([{"kind": "circle", **params["circle"]}])
            elif isinstance(params.get("circles"), list) and params["circles"]:
                entities = normalize_sketch_entities([{"kind": "circle", **c} for c in params["circles"] if isinstance(c, dict)])
            elif isinstance(params.get("rectangle"), dict):
                entities = normalize_sketch_entities([{"kind": "rectangle", **params["rectangle"]}])
            elif isinstance(params.get("slot"), dict):
                entities = normalize_sketch_entities([{"kind": "slot", **params["slot"]}])
            elif isinstance(params.get("slots"), list) and params["slots"]:
                entities = normalize_sketch_entities([{"kind": "slot", **s} for s in params["slots"] if isinstance(s, dict)])
            elif "diameter_mm" in params or "diameterMm" in params or "radius_mm" in params or "radiusMm" in params:
                center = params.get("center", [0.0, 0.0])
                diam = float(
                    params.get(
                        "diameter_mm",
                        params.get("diameterMm", float(params.get("radius_mm", params.get("radiusMm", 5.0))) * 2.0),
                    )
                )
                entities = [{"kind": "circle", "center": center, "diameterMm": round(diam, 4)}]
            elif ("width_mm" in params or "widthMm" in params) and ("height_mm" in params or "heightMm" in params):
                rect_raw: dict[str, Any] = {
                    "kind": "rectangle",
                    "widthMm": float(params.get("width_mm", params.get("widthMm"))),
                    "heightMm": float(params.get("height_mm", params.get("heightMm"))),
                }
                if "center" in params:
                    rect_raw["center"] = params["center"]
                elif "x" in params and "y" in params:
                    rect_raw["x"] = params["x"]
                    rect_raw["y"] = params["y"]
                else:
                    rect_raw["center"] = [0.0, 0.0]
                entities = normalize_sketch_entities([rect_raw])
            elif isinstance(params.get("points"), list) and len(params["points"]) >= 3:
                entities = [{"kind": "polyline", "closed": True, "points": copy.deepcopy(params["points"])}]
        # Auto-round sharp `rectangle` entities inside `extrude`/`cut_extrude` when `corner_radius_mm > 0` is given on `params`!
        cr_param = params.get("corner_radius_mm", params.get("cornerRadiusMm"))
        if isinstance(cr_param, (int, float)) and float(cr_param) > 0.2 and entities:
            r_cr = round(float(cr_param), 4)
            rounded_ents: list[dict[str, Any]] = []
            for ent in entities:
                if ent.get("kind") == "rectangle":
                    if "corners" in ent and len(ent["corners"]) >= 2:
                        (x0, y0), (x1, y1) = ent["corners"][0], ent["corners"][1]
                        lx, ux = min(float(x0), float(x1)), max(float(x0), float(x1))
                        ly, uy = min(float(y0), float(y1)), max(float(y0), float(y1))
                    else:
                        rcx, rcy = ent.get("center") or [0.0, 0.0]
                        rw = float(ent.get("widthMm", 10.0))
                        rh = float(ent.get("heightMm", 10.0))
                        lx, ux = float(rcx) - rw * 0.5, float(rcx) + rw * 0.5
                        ly, uy = float(rcy) - rh * 0.5, float(rcy) + rh * 0.5
                    if r_cr < 0.5 * min(ux - lx, uy - ly) - 1e-4:
                        rounded_ents.extend(
                            [
                                {"kind": "line", "from": [round(lx + r_cr, 4), round(ly, 4)], "to": [round(ux - r_cr, 4), round(ly, 4)]},
                                {"kind": "arc", "center": [round(ux - r_cr, 4), round(ly + r_cr, 4)], "radiusMm": r_cr, "startDeg": 270.0, "endDeg": 360.0},
                                {"kind": "line", "from": [round(ux, 4), round(ly + r_cr, 4)], "to": [round(ux, 4), round(uy - r_cr, 4)]},
                                {"kind": "arc", "center": [round(ux - r_cr, 4), round(uy - r_cr, 4)], "radiusMm": r_cr, "startDeg": 0.0, "endDeg": 90.0},
                                {"kind": "line", "from": [round(ux - r_cr, 4), round(uy, 4)], "to": [round(lx + r_cr, 4), round(uy, 4)]},
                                {"kind": "arc", "center": [round(lx + r_cr, 4), round(uy - r_cr, 4)], "radiusMm": r_cr, "startDeg": 90.0, "endDeg": 180.0},
                                {"kind": "line", "from": [round(lx, 4), round(uy - r_cr, 4)], "to": [round(lx, 4), round(ly + r_cr, 4)]},
                                {"kind": "arc", "center": [round(lx + r_cr, 4), round(ly + r_cr, 4)], "radiusMm": r_cr, "startDeg": 180.0, "endDeg": 270.0},
                            ]
                        )
                        continue
                rounded_ents.append(ent)
            entities = rounded_ents

        # Angled circular cylinder / bore on custom 3D plane (`custom_frame` + single `circle`):
        # C# `FeatureService.ExtrudeIntent` requires a planar cap/floor face at `depthMm` for `blind` extrudes, which
        # fails whenever an angled branch pipe or angled bore terminates inside a curved hub or internal bore!
        # Compiling to a straight 2-point `feature_sweep(circularProfileDiameterMm=D)` builds the exact cylinder with 0 cap-face failure.
        raw_end_pre = str(params.get("end") or ("through_all_both" if is_cut and "depth_mm" not in params and "depthMm" not in params else "blind")).strip().lower()
        dep_pre = params.get("depth_mm", params.get("depthMm"))
        if (
            custom_frame is not None
            and len(entities) == 1
            and entities[0].get("kind") == "circle"
            and isinstance(dep_pre, (int, float))
            and float(dep_pre) > 0.5
        ):
            cc_a = entities[0].get("center") or [0.0, 0.0]
            d_cyl = float(entities[0].get("diameterMm", 10.0))
            r_cyl = d_cyl * 0.5
            o_f, u_f, v_f, n_f = custom_frame["origin"], custom_frame["u_axis"], custom_frame["v_axis"], custom_frame["normal"]
            p0 = [
                o_f[0] + float(cc_a[0]) * u_f[0] + float(cc_a[1]) * v_f[0],
                o_f[1] + float(cc_a[0]) * u_f[1] + float(cc_a[1]) * v_f[1],
                o_f[2] + float(cc_a[0]) * u_f[2] + float(cc_a[1]) * v_f[2],
            ]
            rev_flag = str(params.get("direction") or "").strip().lower() == "reverse" or bool(params.get("reverse", False))
            d_vec = [-n_f[0], -n_f[1], -n_f[2]] if rev_flag else [n_f[0], n_f[1], n_f[2]]
            seg_len = float(dep_pre)
            # Guard downward angled pipes/bores against gouging below Y = 0 base datum, while ensuring
            # angled branch pipes embed cleanly into the base plate (no V-notch gap at Y = base_thickness)
            # and angled bore cuts start +12 mm outside any coplanar outward flange so the flange face opens cleanly!
            if d_vec[1] < -0.1 and p0[1] > 5.0:
                y_rad_proj = r_cyl * math.sqrt(max(0.0, 1.0 - d_vec[1] * d_vec[1]))
                min_safe_y = 2.0 if is_cut else 1.2
                max_safe_len = (p0[1] - y_rad_proj - min_safe_y) / (-d_vec[1])
                if max_safe_len > 2.0:
                    if not is_cut and seg_len < max_safe_len and (p0[1] + seg_len * d_vec[1] - y_rad_proj) < 9.5:
                        seg_len = max_safe_len
                    else:
                        seg_len = min(seg_len, max_safe_len)
            p1 = [p0[0] + seg_len * d_vec[0], p0[1] + seg_len * d_vec[1], p0[2] + seg_len * d_vec[2]]
            if is_cut:
                overcut_out = 12.0
                p0 = [p0[0] - overcut_out * d_vec[0], p0[1] - overcut_out * d_vec[1], p0[2] - overcut_out * d_vec[2]]
            sw_path_ph = f"$angled_cyl_path_{node_id}"
            sw_args: dict[str, Any] = {
                "path": {"name": sw_path_ph},
                "circularProfileDiameterMm": round(d_cyl, 4),
                "name": node_id,
            }
            if is_cut:
                sw_args["cut"] = True
            elif node.get("merge") is not None:
                sw_args["merge"] = bool(node["merge"])
            if abs(p0[2]) < 1e-4 and abs(p1[2]) < 1e-4:
                return [
                    {"tool": "sketch_start", "args": {"on": {"name": "front"}}, "_bind_sketch": sw_path_ph},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "line", "from": [round(p0[0], 4), round(p0[1], 4)], "to": [round(p1[0], 4), round(p1[1], 4)]}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "feature_sweep", "args": sw_args, "_records_node": node_id},
                ]
            if abs(p0[0]) < 1e-4 and abs(p1[0]) < 1e-4:
                return [
                    {"tool": "sketch_start", "args": {"on": {"name": "right"}}, "_bind_sketch": sw_path_ph},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "line", "from": [round(-p0[2], 4), round(p0[1], 4)], "to": [round(-p1[2], 4), round(p1[1], 4)]}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "feature_sweep", "args": sw_args, "_records_node": node_id},
                ]

        # A solid extrusion requires closed profiles. Omitted closed flags on polygonal
        # profiles are unambiguous; explicit open profiles must be repaired before CAD.
        for entity in entities:
            if entity.get("kind") == "polyline":
                composite = any(e is not entity and e.get("kind") in {"line", "arc", "polyline", "spline"} for e in entities)
                if composite:
                    # An open polyline can be one side of a closed loop completed by arcs.
                    entity.setdefault("closed", False)
                    continue
                if entity.get("closed") is False:
                    raise ValueError(f"Node '{node_id}': profil solid polyline terbuka; gunakan closed=true.")
                points = entity.get("points") or []
                if len(points) < 3:
                    raise ValueError(f"Node '{node_id}': profil polyline memerlukan minimal tiga titik.")
                entity["closed"] = True
                area = sum(a[0]*b[1]-b[0]*a[1] for a,b in zip(points, points[1:]+points[:1]))/2
                if not math.isfinite(area) or abs(area) < 1e-8:
                    raise ValueError(f"Node '{node_id}': profil polyline memiliki luas nol.")
        ext_args: dict[str, Any] = {"cut": is_cut, "name": node_id}
        is_mid_plane = bool(params.get("mid_plane", params.get("midPlane", False)))
        raw_end = str(params.get("end") or ("through_all_both" if is_cut and "depth_mm" not in params and "depthMm" not in params else "blind")).strip().lower()
        if is_mid_plane and raw_end in {"blind", "mid_plane", ""}:
            ext_args["end"] = "mid_plane"
        else:
            ext_args["end"] = raw_end
        depth = params.get("depth_mm", params.get("depthMm"))
        if isinstance(depth, (int, float)) and float(depth) > 0:
            ext_args["depthMm"] = round(float(depth), 4)
        raw_dir = params.get("direction")
        if isinstance(raw_dir, str) and raw_dir.strip():
            ext_args["direction"] = raw_dir.strip().lower()
        elif bool(params.get("reverse", False)):
            ext_args["direction"] = "reverse"
        if isinstance(params.get("draft_deg", params.get("draftDeg")), (int, float)):
            ext_args["draftDeg"] = float(params.get("draft_deg", params.get("draftDeg")))
        if not is_cut and node.get("merge") is not None:
            ext_args["merge"] = bool(node["merge"])
        sk_start_step: dict[str, Any] = {"tool": "sketch_start", "args": {"on": on_sel}}
        sk_add_step: dict[str, Any] = {"tool": "sketch_add", "args": {"entities": entities}}
        ext_step: dict[str, Any] = {"tool": "feature_extrude", "args": ext_args, "_records_node": node_id}
        if custom_frame is not None:
            sk_start_step["_desired_frame"] = custom_frame
            sk_add_step["_desired_frame"] = custom_frame
            ext_step["_desired_frame"] = custom_frame
        return [
            *pre_steps,
            sk_start_step,
            sk_add_step,
            {"tool": "sketch_finish", "args": {}},
            ext_step,
        ]

    if op in {"revolve", "cut_revolve"}:
        is_cut = op == "cut_revolve" or bool(params.get("cut", False))
        pre_steps, on_sel, custom_frame = _compile_sketch_target(params, node_id)
        entities = normalize_sketch_entities(params.get("entities") or [])
        non_cl_ents = [e for e in entities if e.get("kind") != "centerline"]
        if not non_cl_ents:
            fallback_pts = params.get("points") or params.get("profile_points") or params.get("outer_points")
            if isinstance(fallback_pts, list) and len(fallback_pts) >= 3:
                entities.extend(normalize_sketch_entities([{"kind": "polyline", "closed": True, "points": copy.deepcopy(fallback_pts)}]))
        has_cl = any(e.get("kind") == "centerline" for e in entities)
        if not has_cl:
            y_b = _extract_entity_y_bounds(entities) or (0.0, 20.0)
            entities.insert(0, {"kind": "centerline", "from": [0.0, round(y_b[0] - 2.0, 4)], "to": [0.0, round(y_b[1] + 2.0, 4)]})
        # Auto-convert full `circle` or 360° `arc` centered ON the revolve axis into a valid closed half-circle (sphere)!
        cl_e = next((e for e in entities if e.get("kind") == "centerline" and "from" in e and "to" in e), None)
        if cl_e is not None:
            dx_c = abs(float(cl_e["to"][0]) - float(cl_e["from"][0]))
            dy_c = abs(float(cl_e["to"][1]) - float(cl_e["from"][1]))
            horiz_cl = dx_c > dy_c
            cl_coord = 0.5 * (float(cl_e["from"][1]) + float(cl_e["to"][1])) if horiz_cl else 0.5 * (float(cl_e["from"][0]) + float(cl_e["to"][0]))
            fixed_rev_ents: list[dict[str, Any]] = []
            for ent in entities:
                ek = ent.get("kind")
                is_full_circle_on_axis = False
                r_sph = 0.0
                cx_s, cy_s = 0.0, 0.0
                if ek == "circle" and isinstance(ent.get("center"), (list, tuple)):
                    cx_s, cy_s = float(ent["center"][0]), float(ent["center"][1])
                    r_sph = float(ent.get("diameterMm", 0.0)) * 0.5
                    is_full_circle_on_axis = r_sph > 0.2 and abs((cy_s if horiz_cl else cx_s) - cl_coord) < 1e-3
                elif ek == "arc" and isinstance(ent.get("center"), (list, tuple)) and "startDeg" in ent and "endDeg" in ent:
                    span_deg = abs(float(ent["endDeg"]) - float(ent["startDeg"]))
                    cx_s, cy_s = float(ent["center"][0]), float(ent["center"][1])
                    r_sph = float(ent.get("radiusMm", 0.0))
                    is_full_circle_on_axis = r_sph > 0.2 and span_deg >= 359.5 and abs((cy_s if horiz_cl else cx_s) - cl_coord) < 1e-3
                if is_full_circle_on_axis:
                    if horiz_cl:
                        fixed_rev_ents.append({"kind": "arc", "start": [round(cx_s - r_sph, 4), round(cy_s, 4)], "mid": [round(cx_s, 4), round(cy_s + r_sph, 4)], "end": [round(cx_s + r_sph, 4), round(cy_s, 4)]})
                        fixed_rev_ents.append({"kind": "line", "from": [round(cx_s + r_sph, 4), round(cy_s, 4)], "to": [round(cx_s - r_sph, 4), round(cy_s, 4)]})
                    else:
                        fixed_rev_ents.append({"kind": "arc", "start": [round(cx_s, 4), round(cy_s - r_sph, 4)], "mid": [round(cx_s + r_sph, 4), round(cy_s, 4)], "end": [round(cx_s, 4), round(cy_s + r_sph, 4)]})
                        fixed_rev_ents.append({"kind": "line", "from": [round(cx_s, 4), round(cy_s + r_sph, 4)], "to": [round(cx_s, 4), round(cy_s - r_sph, 4)]})
                    continue
                fixed_rev_ents.append(ent)
            entities = fixed_rev_ents
        rev_args: dict[str, Any] = {
            "angleDeg": float(params.get("angle_deg", params.get("angleDeg", 360.0))),
            "cut": is_cut,
            "name": node_id,
        }
        if not is_cut and node.get("merge") is not None:
            rev_args["merge"] = bool(node["merge"])
        sk_start_step = {"tool": "sketch_start", "args": {"on": on_sel}}
        sk_add_step = {"tool": "sketch_add", "args": {"entities": entities}}
        if custom_frame is not None:
            sk_start_step["_desired_frame"] = custom_frame
            sk_add_step["_desired_frame"] = custom_frame
        return [
            *pre_steps,
            sk_start_step,
            sk_add_step,
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_revolve", "args": rev_args, "_records_node": node_id},
        ]

    if op == "fillet":
        edges_raw = params.get("edges", params.get("target", "@all_edges"))
        edges = compile_symbolic_selector(edges_raw, default_kind="edge")
        if isinstance(edges, dict):
            edges = [edges]
        f_args: dict[str, Any] = {"edges": edges, "name": node_id}
        kind = str(params.get("kind") or "constant").lower()
        if kind != "constant":
            f_args["kind"] = kind
        r_mm = params.get("radius_mm", params.get("radiusMm"))
        if isinstance(r_mm, (int, float)):
            f_args["radiusMm"] = round(float(r_mm), 4)
        if isinstance(params.get("radii_mm", params.get("radiiMm")), list):
            f_args["radiiMm"] = params.get("radii_mm", params.get("radiiMm"))
        if isinstance(params.get("propagate"), bool):
            f_args["propagate"] = params["propagate"]
        return [{"tool": "feature_fillet", "args": f_args, "_records_node": node_id}]

    if op == "chamfer":
        edges_raw = params.get("edges", params.get("target", "@top_edges"))
        edges = compile_symbolic_selector(edges_raw, default_kind="edge")
        if isinstance(edges, dict):
            edges = [edges]
        c_args: dict[str, Any] = {
            "edges": edges,
            "distanceMm": round(float(params.get("distance_mm", params.get("distanceMm", 1.0))), 4),
            "name": node_id,
        }
        if isinstance(params.get("angle_deg", params.get("angleDeg")), (int, float)):
            c_args["angleDeg"] = float(params.get("angle_deg", params.get("angleDeg")))
        return [{"tool": "feature_chamfer", "args": c_args, "_records_node": node_id}]

    if op == "shell":
        faces_raw = params.get(
            "remove_faces",
            params.get("removeFaces", params.get("open_faces", params.get("faces", [{"where": {"surface": "plane", "extreme": "+y"}, "expect": 1}]))),
        )
        faces = compile_symbolic_selector(faces_raw, default_kind="face")
        if isinstance(faces, dict):
            faces = [faces]
        return [
            {
                "tool": "feature_shell",
                "args": {
                    "thicknessMm": round(float(params.get("thickness_mm", params.get("thicknessMm", 2.0))), 4),
                    "removeFaces": faces,
                    "outward": bool(params.get("outward", False)),
                    "name": node_id,
                },
                "_records_node": node_id,
            }
        ]

    if op == "hole":
        if isinstance(params.get("plane_origin_3d"), (list, tuple)) and not params.get("points_3d") and not params.get("pcd_mm"):
            c_list: list[list[float]] = []
            if isinstance(params.get("center"), (list, tuple)) and len(params["center"]) >= 2:
                c_list = [[float(params["center"][0]), float(params["center"][1])]]
            elif isinstance(params.get("centers"), list):
                c_list = [[float(c[0]), float(c[1])] for c in params["centers"] if isinstance(c, (list, tuple)) and len(c) >= 2]
            if c_list:
                diam = float(params.get("diameter_mm", params.get("diameterMm", float(params.get("radius_mm", 2.0)) * 2.0)))
                conv_params = {
                    **params,
                    "entities": [{"kind": "circle", "center": c, "diameterMm": round(diam, 4)} for c in c_list],
                }
                return _compile_raw_feature_node({**node, "op": "cut_extrude", "params": conv_params})
        return expand_hole_pattern(node)

    if op in {"thread", "thread_cosmetic"}:
        tool_name = "feature_thread_cosmetic" if op == "thread_cosmetic" else "feature_thread"
        raw_edge = params.get("edge")
        if raw_edge is None and isinstance(params.get("edges"), list) and params["edges"]:
            raw_edge = params["edges"][0]
        elif raw_edge is None and isinstance(params.get("at"), (list, tuple)) and len(params["at"]) >= 3:
            raw_edge = {"type": "edge", "at": [round(float(v), 4) for v in params["at"][:3]]}
        if raw_edge is None:
            where_f: dict[str, Any] = {"curve": "circle"}
            d_th = params.get("diameter_mm", params.get("diameterMm"))
            if not isinstance(d_th, (int, float)) and isinstance(params.get("size"), str):
                m_sz = re.match(r"^[Mm]\s*(\d+(?:\.\d+)?)", params["size"].strip())
                if m_sz:
                    d_th = float(m_sz.group(1))
            if isinstance(d_th, (int, float)) and float(d_th) > 0:
                where_f["radiusMm"] = round(float(d_th) * 0.5, 4)
            ax_th = str(params.get("axis_direction") or params.get("direction") or "").strip().lower()
            if ax_th in {"-x", "x"} or "inlet" in node_id.lower():
                where_f["extreme"] = "-x"
            elif ax_th in {"+y", "y"}:
                where_f["extreme"] = "+y"
            raw_edge = {"where": where_f, "expect": 1}
        edge_sel = compile_symbolic_selector(raw_edge, default_kind="edge")
        if isinstance(edge_sel, list) and edge_sel:
            edge_sel = edge_sel[0]
        t_args: dict[str, Any] = {"edge": edge_sel, "name": node_id}
        if "size" in params:
            t_args["size"] = str(params["size"])
        dep_th = params.get("depth_mm", params.get("depthMm", params.get("length_mm", params.get("lengthMm"))))
        if isinstance(dep_th, (int, float)) and float(dep_th) > 0:
            t_args["depthMm"] = round(float(dep_th), 4)
        elif tool_name == "feature_thread_cosmetic":
            t_args["throughAll"] = True
        else:
            t_args["depthMm"] = 10.0
        if tool_name == "feature_thread":
            raw_method = str(params.get("method") or "cut").strip().lower()
            t_args["method"] = "extrude" if raw_method == "extrude" else "cut"
        elif "diameter_mm" in params or "diameterMm" in params:
            t_args["diameterMm"] = float(params.get("diameter_mm", params.get("diameterMm")))
        return [{"tool": tool_name, "args": t_args, "_records_node": node_id}]

    if op == "pattern_circular":
        feats = [compile_symbolic_selector(f, default_kind="feature_name") for f in (params.get("features") or [])]
        rot_ax = str(params.get("rotation_axis") or (params.get("axis") if isinstance(params.get("axis"), str) and not str(params.get("axis")).startswith("@") else "")).strip().lower().lstrip("+-")
        pre_ax_steps: list[dict[str, Any]] = []
        if rot_ax in {"x", "y", "z"}:
            ax_ph = f"$pat_axis_{node_id}"
            plane_pair = (
                [{"name": "front"}, {"name": "right"}]
                if rot_ax == "y"
                else ([{"name": "top"}, {"name": "right"}] if rot_ax == "x" else [{"name": "front"}, {"name": "top"}])
            )
            pre_ax_steps.append(
                {
                    "tool": "ref_axis",
                    "args": {"kind": "two_planes", "entities": plane_pair, "name": f"Ax_{node_id}"},
                    "_bind_plane": ax_ph,
                }
            )
            axis_sel: Any = {"name": ax_ph}
        else:
            raw_axis = params.get("axis", {"where": {"surface": "cylinder"}})
            axis_sel = compile_symbolic_selector(raw_axis, default_kind="face")
            if isinstance(axis_sel, list) and axis_sel:
                axis_sel = axis_sel[0]
        p_args: dict[str, Any] = {
            "features": feats,
            "axis": axis_sel,
            "count": int(params.get("count", 4)),
            "totalAngleDeg": float(params.get("total_angle_deg", params.get("totalAngleDeg", params.get("spacing_deg", 360.0)))),
            "equalSpacing": bool(params.get("equal_spacing", params.get("equalSpacing", True))),
            "name": node_id,
        }
        return [*pre_ax_steps, {"tool": "feature_pattern_circular", "args": p_args, "_records_node": node_id}]

    if op == "pattern_linear":
        feats = [compile_symbolic_selector(f, default_kind="feature_name") for f in (params.get("features") or [])]
        p_args = {
            "features": feats,
            "direction": _normalize_direction_axis(params.get("direction", params.get("dir1", "+x")), "+x"),
            "count": int(params.get("count", params.get("count1", 2))),
            "spacingMm": float(params.get("spacing_mm", params.get("spacing1_mm", params.get("spacingMm", 20.0)))),
            "name": node_id,
        }
        if "count2" in params:
            p_args["direction2"] = _normalize_direction_axis(params.get("direction2", params.get("dir2", "+z")), "+z")
            p_args["count2"] = int(params["count2"])
            p_args["spacing2Mm"] = float(params.get("spacing2_mm", params.get("spacing2Mm", 20.0)))
        return [{"tool": "feature_pattern_linear", "args": p_args, "_records_node": node_id}]

    if op == "mirror":
        feats = [compile_symbolic_selector(f, default_kind="feature_name") for f in (params.get("features") or [])]
        plane_sel = compile_symbolic_selector(params.get("plane", "right"), default_kind="plane")
        if isinstance(plane_sel, list) and plane_sel:
            plane_sel = plane_sel[0]
        m_args: dict[str, Any] = {
            "features": feats,
            "plane": plane_sel,
            "name": node_id,
        }
        return [{"tool": "feature_mirror", "args": m_args, "_records_node": node_id}]

    if op == "deform":
        kind = str(params.get("kind") or "dome").lower()
        if kind == "wrap" and params.get("entities"):
            pre_steps, on_sel, custom_frame = _compile_sketch_target(params, node_id)
            sk_ph = f"$wrap_sketch_{node_id}"
            raw_faces = params.get("faces", params.get("face", [{"where": {"surface": "cylinder"}}]))
            faces_sel = compile_symbolic_selector(raw_faces, default_kind="face")
            if isinstance(faces_sel, dict):
                faces_sel = [faces_sel]
            wrap_args = {
                "kind": "wrap",
                "type": str(params.get("type") or "emboss").lower(),
                "sketch": sk_ph,
                "faces": faces_sel,
                "depthMm": float(params.get("depth_mm", params.get("depthMm", 0.8))),
                "name": node_id,
            }
            sk_start_w: dict[str, Any] = {"tool": "sketch_start", "args": {"on": on_sel}, "_bind_sketch": sk_ph}
            sk_add_w: dict[str, Any] = {"tool": "sketch_add", "args": {"entities": normalize_sketch_entities(params["entities"])}}
            if custom_frame is not None:
                sk_start_w["_desired_frame"] = custom_frame
                sk_add_w["_desired_frame"] = custom_frame
            return [
                *pre_steps,
                sk_start_w,
                sk_add_w,
                {"tool": "sketch_finish", "args": {}},
                {"tool": "feature_deform", "args": wrap_args, "_records_node": node_id},
            ]
        d_args = copy.deepcopy(params)
        if "face" in d_args and "faces" not in d_args:
            f_sel = compile_symbolic_selector(d_args.pop("face"), default_kind="face")
            d_args["faces"] = [f_sel] if isinstance(f_sel, dict) else f_sel
        elif "faces" in d_args:
            f_sel = compile_symbolic_selector(d_args["faces"], default_kind="face")
            d_args["faces"] = [f_sel] if isinstance(f_sel, dict) else f_sel
        if "depth_mm" in d_args and "depthMm" not in d_args:
            d_args["depthMm"] = float(d_args.pop("depth_mm"))
        d_args.setdefault("name", node_id)
        return [{"tool": "feature_deform", "args": d_args, "_records_node": node_id}]

    tool_map = {
        "loft": "feature_loft",
        "sweep": "feature_sweep",
        "rib": "feature_rib",
        "draft": "feature_draft",
    }
    direct_args = copy.deepcopy(params)
    direct_args.setdefault("name", node_id)
    return [{"tool": tool_map[op], "args": direct_args, "_records_node": node_id}]


def compile_feature_node(node: dict[str, Any]) -> CompiledFeatureUnit:
    """Compile a single normalized `SigerFeatureNode` into a `CompiledFeatureUnit`."""
    op = node["op"]
    if op == "triangular_gusset":
        steps = expand_triangular_gusset(node)
    elif op == "curved_eye_link":
        steps = expand_curved_eye_link(node)
    elif op == "hollow_revolve_vessel":
        steps = expand_hollow_revolve_vessel(node)
    elif op == "fitted_cap_or_lid":
        steps = expand_fitted_cap_or_lid(node)
    elif op == "neck_collar_handle":
        steps = expand_neck_collar_handle(node)
    elif op == "ergonomic_loft_body":
        steps = expand_ergonomic_loft_body(node)
    elif op == "stepped_revolve_shaft":
        steps = expand_stepped_revolve_shaft(node)
    elif op == "plate_or_flange_base":
        steps = expand_plate_or_flange_base(node)
    elif op == "stepped_profile_extrude":
        steps = expand_stepped_profile_extrude(node)
    elif op == "upright_tab_or_web":
        steps = expand_upright_tab_or_web(node)
    elif op == "tangent_lug_or_ear":
        steps = expand_tangent_lug_or_ear(node)
    elif op == "vertical_cylindrical_hub":
        steps = expand_vertical_cylindrical_hub(node)
    elif op == "open_u_slot_cut":
        steps = expand_open_u_slot_cut(node)
    elif op == "through_slot_or_groove":
        steps = expand_through_slot_or_groove(node)
    elif op == "hole_pattern":
        steps = expand_hole_pattern(node)
    elif op == "sweep_cable_or_tube" or (
        op == "sweep"
        and any(k in node.get("params", {}) for k in ("path_entities", "path_points", "entities", "points"))
        and any(k in node.get("params", {}) for k in ("diameter_mm", "outer_diameter_mm", "circularProfileDiameterMm"))
    ):
        steps = expand_sweep_cable_or_tube(node)
    else:
        steps = _compile_raw_feature_node(node)

    # Macro expanders produce the same sketch/plane contracts as raw operations.
    # Resolve symbolic targets here too, including nodes generated by surgical repair.
    for step in steps:
        target_key = {"sketch_start": "on", "ref_plane": "base"}.get(step["tool"])
        if target_key and target_key in step.get("args", {}):
            value = step["args"][target_key]
            if isinstance(value, dict) or (isinstance(value,str) and value.strip().startswith("@")):
                step["args"][target_key] = compile_symbolic_selector(value, default_kind="face")

    return CompiledFeatureUnit(
        node_id=node["id"],
        op=op,
        label=node["label"],
        steps=steps,
        appearance=copy.deepcopy(node.get("appearance")),
        source_node=copy.deepcopy(node),
    )


def validate_compiled_unit(unit: CompiledFeatureUnit) -> None:
    """Static pre-execution guard preventing empty `sketch_add` or malformed entities from ever reaching SOLIDWORKS."""
    for s_idx, step in enumerate(unit.steps):
        tool = step.get("tool")
        args = step.get("args") or {}
        def unresolved_reference(value):
            if isinstance(value,str):
                return value.strip().startswith("@")
            if isinstance(value,dict):
                return any(unresolved_reference(v) for v in value.values())
            if isinstance(value,list):
                return any(unresolved_reference(v) for v in value)
            return False
        target_key = {"sketch_start":"on", "ref_plane":"base"}.get(tool)
        if target_key and unresolved_reference(args.get(target_key)):
            raise ValueError(f"Node '{unit.node_id}': referensi simbolik {tool}.{target_key} belum dikompilasi.")
        if tool in {"feature_pattern_circular", "feature_pattern_linear", "feature_mirror"}:
            if not args.get("features") and not args.get("bodies"):
                raise ValueError(f"Node '{unit.node_id}' ({tool}) wajib mencantumkan minimal 1 fitur target pada `features` (tidak boleh kosong).")
        if tool == "sketch_add":
            ents = args.get("entities")
            if not isinstance(ents, list) or len(ents) == 0:
                raise ValueError(
                    f"Node '{unit.node_id}' ({unit.op}) menghasilkan `sketch_add` kosong (entities=[]). "
                    "Sertakan entitas sketsa yang lengkap (`entities: [...]`) atau gunakan makro parametrik."
                )
            next_feat_for_sk = next((s["tool"] for s in unit.steps[s_idx+1:] if s["tool"].startswith("feature_")), None)
            if next_feat_for_sk in {"feature_extrude", "feature_revolve"}:
                if not any(str((e or {}).get("kind") or "").lower() != "centerline" for e in ents):
                    raise ValueError(
                        f"Node '{unit.node_id}' ({unit.op}) hanya berisi `centerline` tanpa kontur profil tertutup! "
                        "Wajib sertakan `polyline` tertutup (atau `rectangle`/`circle`/`line`+`arc`) di dalam `entities`."
                    )
            for e_i, ent in enumerate(ents):
                kind = str((ent or {}).get("kind") or "").lower()
                if kind not in _VALID_CSHARP_SKETCH_KINDS:
                    raise ValueError(
                        f"Node '{unit.node_id}': entities[{e_i}] memakai kind='{kind}' yang tidak didukung C# `sketch_add`."
                    )
                if kind in {"polyline", "spline"} and len(ent.get("points") or []) < 2:
                    raise ValueError(f"Node '{unit.node_id}': entities[{e_i}] ({kind}) memerlukan minimal 2 titik `points`.")
                next_feature = next((s["tool"] for s in unit.steps[s_idx+1:] if s["tool"].startswith("feature_")), None)
                if kind == "polyline" and next_feature in {"feature_extrude", "feature_revolve"} and ent.get("closed"):
                    points = ent.get("points") or []
                    area = sum(a[0]*b[1]-b[0]*a[1] for a,b in zip(points, points[1:]+points[:1]))/2
                    if len(points) < 3 or not math.isfinite(area) or abs(area) < 1e-8:
                        raise ValueError(f"Node '{unit.node_id}': kontur ekstrusi polyline harus tertutup dan memiliki luas positif.")
                    n_poly = len(points)
                    def _segs_cross_or_overlap(p1, p2, q1, q2) -> bool:
                        def _ccw(a, b, c) -> float:
                            return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
                        def _on_seg(a, b, c) -> bool:
                            return (
                                min(a[0], b[0]) - 1e-6 <= c[0] <= max(a[0], b[0]) + 1e-6
                                and min(a[1], b[1]) - 1e-6 <= c[1] <= max(a[1], b[1]) + 1e-6
                            )
                        d1 = _ccw(p1, p2, q1)
                        d2 = _ccw(p1, p2, q2)
                        d3 = _ccw(q1, q2, p1)
                        d4 = _ccw(q1, q2, p2)
                        if ((d1 > 1e-6 and d2 < -1e-6) or (d1 < -1e-6 and d2 > 1e-6)) and (
                            (d3 > 1e-6 and d4 < -1e-6) or (d3 < -1e-6 and d4 > 1e-6)
                        ):
                            return True
                        if abs(d1) <= 1e-6 and _on_seg(p1, p2, q1): return True
                        if abs(d2) <= 1e-6 and _on_seg(p1, p2, q2): return True
                        if abs(d3) <= 1e-6 and _on_seg(q1, q2, p1): return True
                        if abs(d4) <= 1e-6 and _on_seg(q1, q2, p2): return True
                        return False
                    for i_e in range(n_poly):
                        a1, a2 = points[i_e], points[(i_e + 1) % n_poly]
                        for j_e in range(i_e + 2, n_poly):
                            if i_e == 0 and j_e == n_poly - 1:
                                continue
                            b1, b2 = points[j_e], points[(j_e + 1) % n_poly]
                            if _segs_cross_or_overlap(a1, a2, b1, b2):
                                raise ValueError(
                                    f"Node '{unit.node_id}': kontur polyline memotong/menumpuk dirinya sendiri (EntXEnt) "
                                    f"antara segmen [{a1}->{a2}] dan [{b1}->{b2}]. Pastikan urutan titik mengelilingi batas luar tanpa menyilang!"
                                )
                if kind == "rectangle" and "center" not in ent and "corners" not in ent:
                    raise ValueError(f"Node '{unit.node_id}': entities[{e_i}] (rectangle) wajib memiliki `center` atau `corners`.")
                if kind == "circle" and not (isinstance(ent.get("diameterMm"), (int, float)) and float(ent["diameterMm"]) > 0):
                    raise ValueError(f"Node '{unit.node_id}': entities[{e_i}] (circle) wajib memiliki `diameterMm > 0`.")
                if kind in {"line", "centerline", "slot"} and ("from" not in ent or "to" not in ent):
                    raise ValueError(f"Node '{unit.node_id}': entities[{e_i}] ({kind}) wajib memiliki `from` dan `to`.")
            if next((s["tool"] for s in unit.steps[s_idx+1:] if s["tool"].startswith("feature_")), None) == "feature_extrude":
                endpoints = []
                for ent in ents:
                    kind = ent.get("kind")
                    if kind == "line": endpoints.extend([ent["from"], ent["to"]])
                    elif kind in {"polyline", "spline"} and not ent.get("closed"):
                        endpoints.extend([ent["points"][0], ent["points"][-1]])
                    elif kind == "arc":
                        if "start" in ent and "end" in ent:
                            endpoints.extend([ent["start"], ent["end"]])
                        elif all(k in ent for k in ("center", "radiusMm", "startDeg", "endDeg")):
                            endpoints.extend([[ent["center"][0]+ent["radiusMm"]*math.cos(math.radians(ent[a])),
                                               ent["center"][1]+ent["radiusMm"]*math.sin(math.radians(ent[a]))]
                                              for a in ("startDeg", "endDeg")])
                clusters = []
                for point in endpoints:
                    for cluster in clusters:
                        if math.dist(point, cluster[0]) < 0.0003:
                            cluster.append(point); break
                    else: clusters.append([point])
                if any(len(cluster) != 2 for cluster in clusters):
                    raise ValueError(f"Node '{unit.node_id}': segmen garis/busur tidak membentuk kontur tertutup tanpa cabang.")
        elif tool == "feature_hole":
            pts = args.get("points")
            if not isinstance(pts, list) or len(pts) == 0:
                raise ValueError(f"Node '{unit.node_id}' (feature_hole) tidak memiliki titik koordinat `points`.")
        elif tool in {"feature_fillet", "feature_chamfer"}:
            edges = args.get("edges")
            if not isinstance(edges, list) or len(edges) == 0:
                raise ValueError(f"Node '{unit.node_id}' ({tool}) tidak memiliki target `edges`.")
            for e_i, e_ref in enumerate(edges):
                if not isinstance(e_ref, dict) or "$sym_body" in e_ref:
                    raise ValueError(
                        f"Node '{unit.node_id}' ({tool}): edges[{e_i}] bukan `EntityRef` valid (gunakan titik 3D `{{type:'edge', at:[x,y,z]}}` atau selector valid)."
                    )


def validate_compiled_plan(plan: CompiledExecutionPlan) -> None:
    """Validate every compiled unit across all components before sending any call to SOLIDWORKS."""
    for comp in plan.components:
        for unit in comp.units:
            validate_compiled_unit(unit)


def preflight_program_geometry(program: dict[str, Any]) -> None:
    """Report all independent node defects in one repair round, before any CAD call."""
    errors = []
    for comp in program["components"]:
        nodes = _resolve_symbolic_root_edges(
            _preserve_coaxial_lug_bores(
                _order_cuts_after_merged_additives(
                    _order_hub_cuts_after_merged_bases(
                        _auto_seat_cap_and_accessories(comp["features"]),
                        program["mode"],
                    ),
                    program["mode"],
                ),
                program["mode"],
            )
        )
        for node in nodes:
            try:
                validate_compiled_unit(compile_feature_node(node))
            except (ValueError, TypeError, KeyError, IndexError) as exc:
                errors.append(f"{node['id']}: {exc}")
        # A rectangular additive step wholly inside a rectangular base cannot change
        # geometry. Detect it before native extrusion, where it otherwise fails late.
        if nodes and nodes[0]["op"] == "plate_or_flange_base":
            base = nodes[0]["params"]
            if (base.get("plane", "top") == "top" and not base.get("center_bore_diameter_mm")
                    and not base.get("corner_radius_mm") and "width_mm" in base and "depth_2d_mm" in base):
                w, d, t = float(base["width_mm"]), float(base["depth_2d_mm"]), float(base.get("thickness_mm",10))
                for node in nodes[1:]:
                    p = node["params"]
                    points = p.get("points") or []
                    if node["op"] != "stepped_profile_extrude" or p.get("cut") or p.get("plane") != "right" or not points:
                        continue
                    depth = float(p.get("depth_mm",0))
                    offset = float(p.get("offset_plane_mm",0))
                    xmin = offset-depth/2 if p.get("mid_plane",True) else offset
                    xmax = xmin+depth
                    if (xmin >= -w/2-1e-6 and xmax <= w/2+1e-6 and
                            min(x[0] for x in points) >= -d/2 and max(x[0] for x in points) <= d/2 and
                            min(x[1] for x in points) >= 0 and max(x[1] for x in points) <= t):
                        errors.append(f"{node['id']}: boss seluruhnya berada di dalam alas dan tidak menambah volume. "
                                      "Jika step menurunkan tebal lokal, buat cut pada bagian atas alas, bukan menambah boss yang tertanam.")
    if errors:
        raise ValueError("Perbaiki seluruh profil/parameter berikut sebelum CAD: " + "; ".join(errors))


def anchor_technical_bases(program: dict[str, Any]) -> dict[str, Any]:
    """Canonical drawings place the first top-plane base at Y=0, even with mid-plane extrusion."""
    out = copy.deepcopy(program)
    for comp in out["components"]:
        if not comp["features"]:
            continue
        node = comp["features"][0]
        params = node["params"]
        if (node["op"] == "plate_or_flange_base" and params.get("plane", "top") == "top"
                and params.get("mid_plane") and "offset_plane_mm" not in params and "plane_offset_mm" not in params):
            thickness = params.get("thickness_mm", params.get("depth_mm"))
            if type(thickness) in (int, float) and thickness > 0:
                params["offset_plane_mm"] = thickness/2
    return out


def _order_hub_cuts_after_merged_bases(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Ensure merged additive bases run BEFORE `vertical_cylindrical_hub` so base bosses never refill hub bores/keyways."""
    if mode != "unified" or len(features) < 2:
        return features
    hub_indices = [
        i
        for i, f in enumerate(features)
        if f.get("op") == "vertical_cylindrical_hub"
        and any((f.get("params") or {}).get(k) for k in ("bore_diameter_mm", "top_counterbore", "bottom_counterbore", "keyway"))
    ]
    if not hub_indices:
        return features
    first_hub_idx = hub_indices[0]
    trailing_bases = [
        i
        for i in range(first_hub_idx + 1, len(features))
        if features[i].get("op") in {"stepped_profile_extrude", "plate_or_flange_base"}
        and not bool((features[i].get("params") or {}).get("cut", False))
        and features[i].get("merge") is not False
    ]
    if not trailing_bases:
        return features

    base_set = set(trailing_bases)
    moved_bases = [copy.deepcopy(features[i]) for i in trailing_bases]
    rest = [copy.deepcopy(features[i]) for i in range(len(features)) if i not in base_set]
    for b in moved_bases:
        b["merge"] = True
    for node in rest:
        if node.get("op") == "vertical_cylindrical_hub":
            node["merge"] = True
    return [*rest[:first_hub_idx], *moved_bases, *rest[first_hub_idx:]]


def _order_cuts_after_merged_additives(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """In unified single-body parts, defer standalone holes/cuts until after merged additive webs/ribs/bosses so bosses never plug holes."""
    if mode != "unified" or len(features) < 3:
        return features
    # Do not reorder if any pattern/mirror/symbolic reference depends on a cut feature
    referenced_ids: set[str] = set()
    for node in features:
        p = node.get("params") or {}
        for f_ref in p.get("features") or []:
            s = str(f_ref or "").strip().lstrip("@").split(".", 1)[0].casefold()
            if s:
                referenced_ids.add(s)
        for v in p.values():
            if isinstance(v, str) and v.strip().startswith("@"):
                referenced_ids.add(v.strip()[1:].split(".", 1)[0].casefold())

    additive_ops = {
        "plate_or_flange_base",
        "upright_tab_or_web",
        "tangent_lug_or_ear",
        "triangular_gusset",
        "extrude",
        "revolve",
        "hollow_revolve_vessel",
        "stepped_profile_extrude",
        "stepped_revolve_shaft",
        "sweep",
        "sweep_cable_or_tube",
        "loft",
        "ergonomic_loft_body",
        "pattern_circular",
        "pattern_linear",
        "mirror",
    }
    deferred_cut_ops = {"hole", "hole_pattern", "through_slot_or_groove", "open_u_slot_cut"}

    last_additive_idx = -1
    for i, f in enumerate(features):
        if f.get("op") in additive_ops and f.get("merge") is not False and not bool((f.get("params") or {}).get("cut", False)):
            last_additive_idx = i
    if last_additive_idx <= 0:
        return features

    early_cuts: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for i, f in enumerate(features):
        fid = str(f.get("id") or "").casefold()
        if i < last_additive_idx and f.get("op") in deferred_cut_ops and fid not in referenced_ids:
            early_cuts.append(copy.deepcopy(f))
        else:
            kept.append(copy.deepcopy(f))
    if not early_cuts:
        return features

    # Insert deferred cuts right after the last additive feature (before trailing 3D fillets/chamfers)
    insert_at = 0
    for i, f in enumerate(kept):
        if f.get("op") in additive_ops and f.get("merge") is not False and not bool((f.get("params") or {}).get("cut", False)):
            insert_at = i + 1
    return [*kept[:insert_at], *early_cuts, *kept[insert_at:]]


def _extract_node_max_y(node: dict[str, Any]) -> float:
    """Conservative upper Y bound of an additive node so bore deduplication never skips a cut that pierces a tall rib/base."""
    op = node.get("op")
    p = node.get("params") or {}
    if op == "plate_or_flange_base" and str(p.get("plane") or "top").strip().lower() == "top":
        off = float(p.get("offset_plane_mm", p.get("plane_offset_mm", 0.0)) or 0.0)
        th = float(p.get("thickness_mm", p.get("depth_mm", 10.0)) or 10.0)
        return off + (th * 0.5 if p.get("mid_plane") else th)
    if op == "triangular_gusset":
        if type(p.get("top_v_mm")) in (int, float):
            return float(p["top_v_mm"])
        if type(p.get("base_v_mm")) in (int, float) and type(p.get("height_mm")) in (int, float):
            return float(p["base_v_mm"]) + float(p["height_mm"])
    return float("inf")


def _match_single_through_bore_cut(node: dict[str, Any]) -> tuple[str, float, float, float] | None:
    """If `node` is a single-circle through-all cut on `front` or `right`, return `(plane, u, v, diameter_mm)`."""
    op = node.get("op")
    p = node.get("params") or {}
    if op in {"hole", "hole_pattern"}:
        end_s = str(p.get("end") or "through_all").strip().lower()
        if end_s not in {"through_all", "through_all_both", "thru"}:
            return None
        diam = float(p.get("diameter_mm", p.get("diameterMm", 0.0)) or 0.0)
        if diam <= 0.2:
            return None
        if not p.get("points_3d") and not p.get("pcd_mm"):
            pl = str(p.get("on") or p.get("plane") or "").strip().lower()
            if pl in {"front", "right"}:
                if isinstance(p.get("center"), (list, tuple)) and len(p["center"]) >= 2:
                    return (pl, float(p["center"][0]), float(p["center"][1]), diam)
                if isinstance(p.get("centers"), list) and len(p["centers"]) == 1 and len(p["centers"][0]) >= 2:
                    return (pl, float(p["centers"][0][0]), float(p["centers"][0][1]), diam)
                if type(p.get("center_u_mm")) in (int, float) and type(p.get("center_v_mm")) in (int, float):
                    return (pl, float(p["center_u_mm"]), float(p["center_v_mm"]), diam)
        pts3 = p.get("points_3d")
        axis = str(p.get("normal_axis") or "").strip().lower().lstrip("+-")
        if isinstance(pts3, list) and len(pts3) == 1 and len(pts3[0]) >= 3 and axis in {"z", "x"}:
            pt = pts3[0]
            return ("front", float(pt[0]), float(pt[1]), diam) if axis == "z" else ("right", -float(pt[2]), float(pt[1]), diam)
    elif op == "cut_extrude" or (op == "extrude" and bool(p.get("cut", False))):
        end_s = str(p.get("end") or ("through_all_both" if "depth_mm" not in p and "depthMm" not in p else "blind")).strip().lower()
        if end_s not in {"through_all", "through_all_both", "thru"}:
            return None
        pl = str(p.get("on") or p.get("plane") or "").strip().lower()
        ents = p.get("entities") or []
        if pl in {"front", "right"} and isinstance(ents, list) and len(ents) == 1 and ents[0].get("kind") == "circle":
            c0 = ents[0]
            cpt = c0.get("center") or []
            diam = float(c0.get("diameterMm", c0.get("diameter_mm", 0.0)) or 0.0)
            if len(cpt) >= 2 and diam > 0.2:
                return (pl, float(cpt[0]), float(cpt[1]), diam)
    return None


def _preserve_coaxial_lug_bores(features: list[dict[str, Any]], mode: str, *, deduplicate_cuts: bool = True) -> list[dict[str, Any]]:
    """Prevent solid circular head-shoulder bosses from plugging coaxial lug bores, and drop provably empty duplicate bore cuts."""
    if mode != "unified" or len(features) < 2:
        return features
    out = copy.deepcopy(features)
    referenced_ids: set[str] = set()
    for node in out:
        p = node.get("params") or {}
        for f_ref in p.get("features") or []:
            s = str(f_ref or "").strip().lstrip("@").split(".", 1)[0].casefold()
            if s:
                referenced_ids.add(s)
        for v in p.values():
            if isinstance(v, str) and v.strip().startswith("@"):
                referenced_ids.add(v.strip()[1:].split(".", 1)[0].casefold())

    # Map `(plane, cu, cv)` -> `(bore_diam, bore_Owner_ids)`
    lug_bores: list[tuple[str, float, float, float, set[str]]] = []
    for node in out:
        op = node.get("op")
        p = node.get("params") or {}
        nid = str(node.get("id") or "")
        if op in {"tangent_lug_or_ear", "upright_tab_or_web"}:
            hd = float(p.get("hole_diameter_mm") or 0.0)
            if hd > 0.2:
                pl = str(p.get("plane") or p.get("on") or "front").strip().lower()
                cu = float(p.get("hole_center_u_mm", p.get("center_u_mm", 0.0)))
                cv = float(p.get("hole_center_v_mm", p.get("center_v_mm", 0.0)))
                lug_bores.append((pl, cu, cv, hd, {nid}))
        elif op == "extrude" and node.get("merge") is not False and not bool(p.get("cut", False)) and lug_bores:
            pl = str(p.get("on") or p.get("plane") or "front").strip().lower()
            ents = p.get("entities")
            if isinstance(ents, list) and ents and all(e.get("kind") == "circle" for e in ents):
                c0 = max(ents, key=lambda e: float(e.get("diameterMm", e.get("diameter_mm", 0.0)) or 0.0))
                cpt = c0.get("center") or [0.0, 0.0]
                cdiam = float(c0.get("diameterMm", c0.get("diameter_mm", 0.0)) or 0.0)
                if len(cpt) >= 2 and cdiam > 0.5:
                    for b_pl, b_u, b_v, b_d, owners in lug_bores:
                        if pl == b_pl and math.hypot(float(cpt[0]) - b_u, float(cpt[1]) - b_v) < 0.05 and cdiam > b_d + 0.5:
                            if len(ents) == 1:
                                ents.append({"kind": "circle", "center": [round(b_u, 4), round(b_v, 4)], "diameterMm": round(b_d, 4)})
                                owners.add(nid)
                            elif any(
                                math.hypot(float((e.get("center") or [0, 0])[0]) - b_u, float((e.get("center") or [0, 0])[1]) - b_v) < 0.05
                                and float(e.get("diameterMm", e.get("diameter_mm", 0.0)) or 0.0) >= b_d - 1e-3
                                for e in ents
                                if e is not c0
                            ):
                                owners.add(nid)
                            break

    if not lug_bores or not deduplicate_cuts:
        return out

    additive_ops = {
        "plate_or_flange_base",
        "upright_tab_or_web",
        "tangent_lug_or_ear",
        "triangular_gusset",
        "extrude",
        "revolve",
        "stepped_profile_extrude",
        "stepped_revolve_shaft",
        "vertical_cylindrical_hub",
        "sweep_cable_or_tube",
    }
    filtered: list[dict[str, Any]] = []
    for node in out:
        nid = str(node.get("id") or "")
        if nid.casefold() not in referenced_ids:
            cut_sig = _match_single_through_bore_cut(node)
            if cut_sig is not None:
                c_pl, c_u, c_v, c_d = cut_sig
                is_empty_air = False
                for b_pl, b_u, b_v, b_d, owners in lug_bores:
                    if c_pl == b_pl and math.hypot(c_u - b_u, c_v - b_v) < 0.05 and c_d <= b_d + 1e-3:
                        bore_bottom_y = c_v - c_d * 0.5
                        other_additives_clear = all(
                            _extract_node_max_y(other) <= bore_bottom_y + 1e-3
                            for other in out
                            if other.get("op") in additive_ops
                            and not bool((other.get("params") or {}).get("cut", False))
                            and str(other.get("id") or "") not in owners
                        )
                        if other_additives_clear:
                            is_empty_air = True
                            break
                if is_empty_air:
                    continue
        filtered.append(node)
    return filtered


def _resolve_symbolic_root_edges(features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expand `@<upright_tab>.root_edges` / `junction_edges` / `base_edges` into exact 3D junction edge points."""
    out = copy.deepcopy(features)
    tabs_by_id: dict[str, dict[str, Any]] = {}
    for node in out:
        if node.get("op") == "upright_tab_or_web":
            tabs_by_id[str(node.get("id") or "").casefold()] = node

    for node in out:
        if node.get("op") not in {"fillet", "chamfer"}:
            continue
        params = node.get("params") or {}
        raw_edges = params.get("edges")
        if not isinstance(raw_edges, str):
            continue
        txt = raw_edges.strip()
        if not txt.startswith("@") or "." not in txt:
            continue
        ref_id, ref_attr = txt[1:].split(".", 1)
        if ref_attr.strip().lower() not in {"root_edges", "junction_edges", "base_edges", "foot_edges"}:
            continue
        tab = tabs_by_id.get(ref_id.strip().casefold())
        if not tab:
            continue
        tp = tab.get("params") or {}
        plane = str(tp.get("plane") or tp.get("on") or "right").strip().lower()
        if plane not in {"right", "front"}:
            continue
        off_val = float(tp.get("offset_plane_mm", tp.get("plane_offset_mm", 0.0)) or 0.0)
        thickness = max(0.5, float(tp.get("thickness_mm", tp.get("depth_mm", 20.0))))
        mid_plane = bool(tp.get("mid_plane", False))
        reverse = bool(tp.get("reverse", False))
        width = max(1.0, float(tp.get("width_mm", 44.0)))
        hw = width * 0.5
        center_u = float(tp.get("center_u_mm", 0.0))
        base_v = float(tp.get("base_v_mm", 15.0))
        if mid_plane:
            a0, a1 = off_val - thickness * 0.5, off_val + thickness * 0.5
        elif reverse:
            a0, a1 = off_val - thickness, off_val
        else:
            a0, a1 = off_val, off_val + thickness
        a_mid = round((a0 + a1) * 0.5, 4)
        if plane == "right":
            z_mid = round(-center_u, 4)
            params["edges"] = [
                {"type": "edge", "at": [round(a0, 4), round(base_v, 4), z_mid]},
                {"type": "edge", "at": [round(a1, 4), round(base_v, 4), z_mid]},
                {"type": "edge", "at": [a_mid, round(base_v, 4), round(z_mid - hw, 4)]},
                {"type": "edge", "at": [a_mid, round(base_v, 4), round(z_mid + hw, 4)]},
            ]
        else:
            x_mid = round(center_u, 4)
            params["edges"] = [
                {"type": "edge", "at": [x_mid, round(base_v, 4), round(a0, 4)]},
                {"type": "edge", "at": [x_mid, round(base_v, 4), round(a1, 4)]},
                {"type": "edge", "at": [round(x_mid - hw, 4), round(base_v, 4), a_mid]},
                {"type": "edge", "at": [round(x_mid + hw, 4), round(base_v, 4), a_mid]},
            ]
        node["params"] = params
    return out


def _deduplicate_already_rounded_plate_corners(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Drop redundant 3D `fillet` nodes that re-target footprint corners already rounded in 2D by `plate_or_flange_base`."""
    if mode != "unified" or len(features) < 2:
        return features
    plates: list[tuple[str, float, float, float, float, float, float, float, float]] = []
    for node in features:
        if node.get("op") != "plate_or_flange_base":
            continue
        p = node.get("params") or {}
        if str(p.get("plane") or "top").strip().lower() != "top":
            continue
        front_r = float(p.get("front_corner_radius_mm") or 0.0)
        corner_r = float(p.get("corner_radius_mm") or 0.0)
        if front_r <= 0.2 and corner_r <= 0.2:
            continue
        w = float(p.get("width_mm", p.get("length_mm", 0.0)) or 0.0)
        d = float(p.get("depth_2d_mm", p.get("height_mm", 0.0)) or 0.0)
        th = float(p.get("thickness_mm", p.get("depth_mm", 10.0)) or 10.0)
        if w <= 0 or d <= 0:
            continue
        c_raw = p.get("center")
        if isinstance(c_raw, (list, tuple)) and len(c_raw) >= 2:
            cx, cz = float(c_raw[0]), -float(c_raw[1])
        else:
            cx = float(p.get("center_x_mm", 0.0) or 0.0)
            cz = float(p.get("center_z_mm", 0.0) or 0.0)
        off = float(p.get("offset_plane_mm", p.get("plane_offset_mm", 0.0)) or 0.0)
        y0 = off - th * 0.5 if p.get("mid_plane") else (off - th if p.get("reverse") else off)
        y1 = y0 + th
        plates.append((str(node.get("id") or "").casefold(), cx, cz, w * 0.5, d * 0.5, y0, y1, front_r, corner_r))

    if not plates:
        return features

    out: list[dict[str, Any]] = []
    for node in features:
        if node.get("op") == "fillet":
            p = node.get("params") or {}
            fr = float(p.get("radius_mm", p.get("radiusMm", 0.0)) or 0.0)
            edges = p.get("edges")
            redundant = False
            for pid, cx, cz, hw, hh, y0, y1, front_r, corner_r in plates:
                if corner_r > 0.2 and math.isclose(fr, corner_r, abs_tol=0.05):
                    if isinstance(edges, str) and edges.strip().lower() == f"@{pid}.vertical_edges":
                        redundant = True
                        break
                    if isinstance(edges, list) and edges and all(
                        isinstance(e, dict)
                        and isinstance(e.get("at"), (list, tuple))
                        and len(e["at"]) >= 3
                        and (y0 - 0.5 <= float(e["at"][1]) <= y1 + 0.5)
                        and abs(float(e["at"][0]) - cx) >= hw - corner_r - 0.5
                        and abs(float(e["at"][2]) - cz) >= hh - corner_r - 0.5
                        for e in edges
                    ):
                        redundant = True
                        break
                if front_r > 0.2 and math.isclose(fr, front_r, abs_tol=0.05):
                    if isinstance(edges, list) and edges and all(
                        isinstance(e, dict)
                        and isinstance(e.get("at"), (list, tuple))
                        and len(e["at"]) >= 3
                        and (y0 - 0.5 <= float(e["at"][1]) <= y1 + 0.5)
                        and abs(float(e["at"][0]) - cx) >= hw - front_r - 0.5
                        and (cz - hh - 0.5 <= float(e["at"][2]) <= cz - hh + front_r + 0.5)
                        for e in edges
                    ):
                        redundant = True
                        break
            if redundant:
                continue
        out.append(node)
    return out


def _guard_elevated_patterned_cuts(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Prevent patterned `cut_extrude` slots placed on an elevated `offset_plane_mm > 0` above a base from using `through_all_both` downward and slicing the base into multiple bodies."""
    if mode != "unified" or len(features) < 2:
        return features
    out = copy.deepcopy(features)
    patterned_ids: set[str] = set()
    for node in out:
        if node.get("op") in {"pattern_circular", "pattern_linear", "mirror"}:
            for f_ref in (node.get("params") or {}).get("features") or []:
                tok = str(f_ref or "").strip().lstrip("@").split(".", 1)[0].casefold()
                if tok:
                    patterned_ids.add(tok)
    if not patterned_ids:
        return out
    for node in out:
        if str(node.get("id") or "").casefold() not in patterned_ids:
            continue
        if node.get("op") != "cut_extrude":
            continue
        p = node.get("params") or {}
        pl = str(p.get("on") or p.get("plane") or "").strip().lower()
        off = p.get("offset_plane_mm", p.get("plane_offset_mm"))
        end_s = str(p.get("end") or "").strip().lower()
        if pl == "top" and type(off) in (int, float) and float(off) > 0.5 and end_s in {"through_all_both", "through_all", "blind"}:
            cur_dir = str(p.get("direction") or "").strip().lower()
            if end_s in {"through_all_both", "through_all"} or cur_dir in {"", "normal", "+y"}:
                p["end"] = "through_all"
                p.pop("depth_mm", None)
                p.pop("depthMm", None)
                if cur_dir in {"", "auto", "through_all_both"}:
                    p["direction"] = "normal"
    return out


def _fix_inverted_coaxial_counterbores(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Ensure coaxial through-hole + blind-counterbore pairs never swap diameters (counterbore MUST be larger than through-hole)."""
    if mode != "unified" or len(features) < 2:
        return features
    out = copy.deepcopy(features)
    hole_nodes = [n for n in out if n.get("op") in {"hole", "hole_pattern"}]
    for i in range(len(hole_nodes)):
        for j in range(i + 1, len(hole_nodes)):
            n1, n2 = hole_nodes[i], hole_nodes[j]
            p1, p2 = n1.get("params") or {}, n2.get("params") or {}
            e1 = str(p1.get("end") or "through_all").strip().lower()
            e2 = str(p2.get("end") or "through_all").strip().lower()
            is_1_thru = e1 in {"through_all", "through_all_both", "thru"}
            is_2_thru = e2 in {"through_all", "through_all_both", "thru"}
            if is_1_thru == is_2_thru:
                continue
            thru_p, blind_p = (p1, p2) if is_1_thru else (p2, p1)
            d_thru = thru_p.get("diameter_mm", thru_p.get("diameterMm"))
            d_blind = blind_p.get("diameter_mm", blind_p.get("diameterMm"))
            if not (type(d_thru) in (int, float) and type(d_blind) in (int, float) and float(d_thru) > float(d_blind) + 1e-3):
                continue
            same_coaxial = False
            if p1.get("pcd_mm") and p2.get("pcd_mm"):
                if (
                    math.isclose(float(p1["pcd_mm"]), float(p2["pcd_mm"]), abs_tol=1e-2)
                    and int(p1.get("count", 4)) == int(p2.get("count", 4))
                    and math.isclose(float(p1.get("start_angle_deg", 0.0)), float(p2.get("start_angle_deg", 0.0)), abs_tol=1e-2)
                ):
                    same_coaxial = True
            elif isinstance(p1.get("points_3d"), list) and isinstance(p2.get("points_3d"), list) and len(p1["points_3d"]) == len(p2["points_3d"]) and p1["points_3d"]:
                ax = str(p1.get("normal_axis") or "y").strip().lower().lstrip("+-")
                ai = {"x": 0, "y": 1, "z": 2}.get(ax, 1)
                if all(
                    all(math.isclose(float(a[k]), float(b[k]), abs_tol=1e-2) for k in range(3) if k != ai)
                    for a, b in zip(p1["points_3d"], p2["points_3d"])
                ):
                    same_coaxial = True
            if same_coaxial:
                thru_p["diameter_mm"], blind_p["diameter_mm"] = float(d_blind), float(d_thru)
    return out


def _pattern_unpatterned_radial_lobe_cuts(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Ensure chordal transverse pin-holes/cuts drilled across a radially patterned lobe/clevis seed are also circularly patterned around Y when omitted from `pattern_circular`."""
    if mode != "unified" or len(features) < 3:
        return features
    out = copy.deepcopy(features)
    patterned_ids: set[str] = set()
    lobe_patterns: list[tuple[int, float, float, float, float, float]] = []
    by_id = {str(n.get("id") or ""): n for n in out}
    for node in out:
        if node.get("op") in {"pattern_circular", "pattern_linear", "mirror"}:
            for f_ref in (node.get("params") or {}).get("features") or []:
                tok = str(f_ref or "").strip().lstrip("@").split(".", 1)[0].casefold()
                if tok:
                    patterned_ids.add(tok)
        if node.get("op") == "pattern_circular":
            pp = node.get("params") or {}
            cnt = int(pp.get("count", 0) or 0)
            tot_deg = float(pp.get("total_angle_deg", pp.get("totalAngleDeg", 360.0)) or 360.0)
            rot_ax = str(pp.get("rotation_axis") or "y").strip().lower().lstrip("+-")
            if cnt >= 3 and math.isclose(tot_deg, 360.0, abs_tol=1.0) and rot_ax == "y":
                for f_ref in pp.get("features") or []:
                    seed_id = str(f_ref or "").strip().lstrip("@").split(".", 1)[0]
                    seed = by_id.get(seed_id)
                    if not seed or seed.get("op") != "extrude" or bool((seed.get("params") or {}).get("cut", False)):
                        continue
                    sp = seed.get("params") or {}
                    if str(sp.get("on", sp.get("plane", ""))).strip().lower() != "top":
                        continue
                    y_lo = float(sp.get("offset_plane_mm", sp.get("plane_offset_mm", 0.0)) or 0.0)
                    dep = float(sp.get("depth_mm", sp.get("depthMm", 0.0)) or 0.0)
                    if dep <= 0.5:
                        continue
                    y_hi = y_lo + dep
                    pts_2d: list[tuple[float, float]] = []
                    for ent in sp.get("entities") or []:
                        for pt in (ent.get("points") or ent.get("corners") or []):
                            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                                pts_2d.append((float(pt[0]), float(pt[1])))
                    if pts_2d:
                        cx = sum(u for u, _ in pts_2d) / len(pts_2d)
                        cz = -sum(v for _, v in pts_2d) / len(pts_2d)
                        if math.hypot(cx, cz) > 3.0:
                            lobe_patterns.append((cnt, tot_deg, y_lo, y_hi, cx, cz))
    if not lobe_patterns:
        return out

    expanded: list[dict[str, Any]] = []
    for node in out:
        expanded.append(node)
        nid = str(node.get("id") or "")
        if not nid or nid.casefold() in patterned_ids:
            continue
        if node.get("op") not in {"hole", "cut_extrude"}:
            continue
        hp = node.get("params") or {}
        pl = str(hp.get("on", hp.get("plane", ""))).strip().lower()
        if pl not in {"right", "front"}:
            continue
        end_s = str(hp.get("end") or "through_all").strip().lower()
        if end_s not in {"through_all", "through_all_both", "thru"}:
            continue
        c2: list[float] | None = None
        if isinstance(hp.get("center"), (list, tuple)) and len(hp["center"]) >= 2:
            c2 = [float(hp["center"][0]), float(hp["center"][1])]
        elif isinstance(hp.get("centers"), list) and len(hp["centers"]) == 1 and isinstance(hp["centers"][0], (list, tuple)):
            c2 = [float(hp["centers"][0][0]), float(hp["centers"][0][1])]
        elif isinstance(hp.get("entities"), list):
            circs = [e for e in hp["entities"] if isinstance(e, dict) and e.get("kind") == "circle" and isinstance(e.get("center"), (list, tuple))]
            if len(circs) == 1:
                c2 = [float(circs[0]["center"][0]), float(circs[0]["center"][1])]
        if not c2:
            continue
        cu, cv = c2[0], c2[1]
        if abs(cu) <= 5.0:
            continue
        for cnt, tot_deg, y_lo, y_hi, cx, cz in lobe_patterns:
            if not (y_lo + 0.5 < cv < y_hi - 0.5):
                continue
            # On 'right', u = -Z -> Z_hole = -cu; on 'front', u = X -> X_hole = cu.
            lobe_coord = cz if pl == "right" else cx
            hole_coord = (-cu) if pl == "right" else cu
            if abs(lobe_coord) > 2.0 and (lobe_coord * hole_coord) > 0:
                expanded.append(
                    {
                        "id": f"{nid}_pattern",
                        "op": "pattern_circular",
                        "label": f"Pola melingkar {node.get('label') or nid}",
                        "merge": True,
                        "params": {
                            "features": [nid],
                            "rotation_axis": "y",
                            "count": cnt,
                            "total_angle_deg": tot_deg,
                            "equal_spacing": True,
                        },
                        "appearance": None,
                    }
                )
                patterned_ids.add(nid.casefold())
                break
    return expanded


def _ensure_cylindrical_envelope_trim(features: list[dict[str, Any]], mode: str, envelope_mm: dict[str, float] | None) -> list[dict[str, Any]]:
    """If a unified rotational part (envelope X == Z == D) has radial `top`-plane extrusions sticking past R = D/2 OR a top-outer-rim 45° chamfer across split clevis walls, synthesize a deterministic `cut_revolve` trim (+ optional conical bevel)."""
    if mode != "unified" or not envelope_mm or len(features) < 2:
        return features
    ex, ey, ez = float(envelope_mm.get("x", 0.0)), float(envelope_mm.get("y", 0.0)), float(envelope_mm.get("z", 0.0))
    if ex <= 0 or ey <= 0 or not math.isclose(ex, ez, abs_tol=0.05):
        return features
    r_env = round(ex * 0.5, 4)
    has_y_revolve = any(
        n.get("op") in {"revolve", "stepped_revolve_shaft"}
        and str((n.get("params") or {}).get("on", (n.get("params") or {}).get("plane", "front"))).strip().lower() in {"front", "right"}
        for n in features
    )
    if not has_y_revolve:
        return features
    has_outer_cut_rev = any(n.get("op") == "cut_revolve" for n in features)
    if has_outer_cut_rev:
        return features

    max_corner_r = 0.0
    min_arm_y = ey
    for n in features:
        if n.get("op") != "extrude" or bool((n.get("params") or {}).get("cut", False)):
            continue
        p = n.get("params") or {}
        if str(p.get("on", p.get("plane", ""))).strip().lower() != "top":
            continue
        off_y = float(p.get("offset_plane_mm", p.get("plane_offset_mm", 0.0)) or 0.0)
        for ent in p.get("entities") or []:
            pts = ent.get("points") or ent.get("corners") or []
            for pt in pts:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    max_corner_r = max(max_corner_r, math.hypot(float(pt[0]), float(pt[1])))
                    min_arm_y = min(min_arm_y, off_y)

    # Detect outer-top-rim 45° chamfer (e.g. 3×45° on split clevis arms where [0, ey, r_env] falls in a slot air gap)
    bevel_dist = 0.0
    absorbed_chamfer_ids: set[str] = set()
    for n in features:
        if n.get("op") != "chamfer":
            continue
        cp = n.get("params") or {}
        c_dist = float(cp.get("distance_mm", cp.get("distanceMm", 0.0)) or 0.0)
        c_ang = float(cp.get("angle_deg", cp.get("angleDeg", 45.0)) or 45.0)
        edges = cp.get("edges")
        if (
            0.2 < c_dist < min(r_env * 0.45, max(2.0, ey - min_arm_y - 1.0) if min_arm_y < ey else ey * 0.45)
            and math.isclose(c_ang, 45.0, abs_tol=0.5)
            and isinstance(edges, list)
            and len(edges) >= 2
        ):
            all_top_outer = True
            for e in edges:
                at = e.get("at") if isinstance(e, dict) else None
                if not (isinstance(at, (list, tuple)) and len(at) >= 3):
                    all_top_outer = False
                    break
                rxz = math.hypot(float(at[0]), float(at[2]))
                vy = float(at[1])
                if abs(vy - ey) > 2.0 or not (r_env - c_dist - 2.5 <= rxz <= max(r_env, max_corner_r) + 2.5):
                    all_top_outer = False
                    break
            if all_top_outer:
                bevel_dist = round(c_dist, 4)
                absorbed_chamfer_ids.add(str(n.get("id") or ""))
                break

    needs_trim = max_corner_r > r_env + 0.15
    if not needs_trim and bevel_dist <= 0.0:
        return features

    out = [copy.deepcopy(n) for n in features if str(n.get("id") or "") not in absorbed_chamfer_ids]
    r_outer_pad = round(max(r_env, max_corner_r) + 3.0, 3)
    y_bot = round(max(0.0, (min_arm_y - 0.5) if needs_trim else (ey - bevel_dist - 1.0)), 3)
    y_top = round(ey + 1.0, 3)
    if bevel_dist > 0.0:
        poly_points = [
            [r_env, y_bot],
            [r_outer_pad, y_bot],
            [r_outer_pad, y_top],
            [round(r_env - bevel_dist, 4), y_top],
            [round(r_env - bevel_dist, 4), round(ey, 4)],
            [r_env, round(ey - bevel_dist, 4)],
        ]
        trim_label = f"Trim silinder luar Ø{ex:g} mm dan chamfer atas {bevel_dist:g}×45°"
    else:
        poly_points = [
            [r_env, y_bot],
            [r_outer_pad, y_bot],
            [r_outer_pad, y_top],
            [r_env, y_top],
        ]
        trim_label = f"Trim silinder luar Ø{ex:g} mm"

    trim_node = {
        "id": "auto_outer_cylinder_trim",
        "op": "cut_revolve",
        "label": trim_label,
        "merge": True,
        "params": {
            "on": "front",
            "entities": [
                {"kind": "centerline", "from": [0.0, 0.0], "to": [0.0, y_top]},
                {
                    "kind": "polyline",
                    "closed": True,
                    "points": poly_points,
                },
            ],
        },
        "appearance": None,
    }
    # Insert right before trailing fillets/chamfers so edge blends run on the trimmed cylinder
    ins_idx = len(out)
    while ins_idx > 0 and out[ins_idx - 1].get("op") in {"fillet", "chamfer"}:
        ins_idx -= 1
    out.insert(ins_idx, trim_node)
    return out


def _axis_aligned_rect_bbox(ent: dict[str, Any]) -> tuple[float, float, float, float] | None:
    if not isinstance(ent, dict):
        return None
    kind = str(ent.get("kind") or "").strip().lower()
    if kind == "rectangle":
        corners = ent.get("corners")
        if isinstance(corners, list) and len(corners) >= 2 and all(isinstance(c, (list, tuple)) and len(c) >= 2 for c in corners[:2]):
            u1, u2 = sorted([float(corners[0][0]), float(corners[1][0])])
            v1, v2 = sorted([float(corners[0][1]), float(corners[1][1])])
            if u2 > u1 + 1e-4 and v2 > v1 + 1e-4:
                return (u1, v1, u2, v2)
        w = ent.get("widthMm", ent.get("width_mm"))
        h = ent.get("heightMm", ent.get("height_mm"))
        if type(w) in (int, float) and type(h) in (int, float) and float(w) > 1e-4 and float(h) > 1e-4:
            c = ent.get("center") or [0.0, 0.0]
            cx, cy = float(c[0]), float(c[1])
            return (cx - 0.5 * float(w), cy - 0.5 * float(h), cx + 0.5 * float(w), cy + 0.5 * float(h))
        return None
    if kind == "polyline" and ent.get("closed") is not False:
        pts = [p for p in (ent.get("points") or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
        if len(pts) >= 4:
            us = sorted({round(float(p[0]), 4) for p in pts})
            vs = sorted({round(float(p[1]), 4) for p in pts})
            if len(us) == 2 and len(vs) == 2 and us[1] > us[0] + 1e-4 and vs[1] > vs[0] + 1e-4:
                return (us[0], vs[0], us[1], vs[1])
    return None


def _split_colinear_nested_extrude_loops(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Split additive `extrude` sketches containing 2 nested axis-aligned rectangles that share colinear boundary edges into solid `extrude` + companion `cut_extrude` (avoiding SOLIDWORKS `ThreeEnts` colinear overlap)."""
    if mode != "unified" or not features:
        return features
    out: list[dict[str, Any]] = []
    split_companions: dict[str, str] = {}
    existing_ids = {str(n.get("id") or "").casefold() for n in features}

    for raw_node in features:
        node = copy.deepcopy(raw_node)
        if node.get("op") == "extrude" and not bool((node.get("params") or {}).get("cut", False)):
            p = node.get("params") or {}
            ents = p.get("entities")
            if isinstance(ents, list) and len(ents) == 2:
                b0 = _axis_aligned_rect_bbox(ents[0])
                b1 = _axis_aligned_rect_bbox(ents[1])
                if b0 is not None and b1 is not None:
                    a0 = (b0[2] - b0[0]) * (b0[3] - b0[1])
                    a1 = (b1[2] - b1[0]) * (b1[3] - b1[1])
                    if abs(a0 - a1) > 1e-2:
                        outer_idx, inner_idx = (0, 1) if a0 > a1 else (1, 0)
                        bo = b0 if outer_idx == 0 else b1
                        bi = b1 if outer_idx == 0 else b0
                        narrow_u = bo[0] + 0.1 <= bi[0] and bi[2] <= bo[2] - 0.1
                        narrow_v = bo[1] + 0.1 <= bi[1] and bi[3] <= bo[3] - 0.1
                        overlap_u = min(bo[2], bi[2]) - max(bo[0], bi[0]) > 0.5
                        overlap_v = min(bo[3], bi[3]) - max(bo[1], bi[1]) > 0.5
                        touches_or_crosses_v = bi[1] <= bo[1] + 1e-2 or bi[3] >= bo[3] - 1e-2
                        touches_or_crosses_u = bi[0] <= bo[0] + 1e-2 or bi[2] >= bo[2] - 1e-2
                        is_slot_cutout = (narrow_u and overlap_v and touches_or_crosses_v) or (
                            narrow_v and overlap_u and touches_or_crosses_u
                        )
                        if is_slot_cutout:
                            p["entities"] = [ents[outer_idx]]
                            nid = str(node.get("id") or "extrude")
                            slot_id = f"{nid}_slot_cut"
                            sfx = 2
                            while slot_id.casefold() in existing_ids:
                                slot_id = f"{nid}_slot_cut_{sfx}"
                                sfx += 1
                            existing_ids.add(slot_id.casefold())
                            su1 = round(min(bi[0], bo[0] - 0.5) if bi[0] <= bo[0] + 1e-2 else bi[0], 4)
                            sv1 = round(min(bi[1], bo[1] - 0.5) if bi[1] <= bo[1] + 1e-2 else bi[1], 4)
                            su2 = round(max(bi[2], bo[2] + 0.5) if bi[2] >= bo[2] - 1e-2 else bi[2], 4)
                            sv2 = round(max(bi[3], bo[3] + 0.5) if bi[3] >= bo[3] - 1e-2 else bi[3], 4)
                            cut_params: dict[str, Any] = {
                                "on": p.get("on", p.get("plane", "top")),
                                "entities": [
                                    {
                                        "kind": "polyline",
                                        "closed": True,
                                        "points": [[su1, sv1], [su2, sv1], [su2, sv2], [su1, sv2]],
                                    }
                                ],
                                # Full-depth slot through an additive boss reaches open air at its cap, so C# ExtrudeIntent
                                # requires single-direction `through_all` (NOT `blind`, which demands a solid floor face at depthMm!).
                                "end": "through_all",
                                "direction": p.get("direction", "normal"),
                            }
                            for k_opt in ("offset_plane_mm", "plane_offset_mm", "plane_origin_3d", "plane_u_axis_3d", "plane_v_axis_3d", "plane_normal_3d"):
                                if k_opt in p:
                                    cut_params[k_opt] = copy.deepcopy(p[k_opt])
                            out.append(node)
                            out.append(
                                {
                                    "id": slot_id,
                                    "op": "cut_extrude",
                                    "label": f"Celah dalam {node.get('label') or nid}",
                                    "merge": True,
                                    "params": cut_params,
                                    "appearance": None,
                                }
                            )
                            split_companions[nid.casefold()] = slot_id
                            continue
        out.append(node)

    if split_companions:
        for node in out:
            if node.get("op") in {"pattern_circular", "pattern_linear", "mirror"}:
                pp = node.get("params") or {}
                f_list = pp.get("features")
                if isinstance(f_list, list) and f_list:
                    new_f: list[Any] = []
                    seen_cf = {str(x or "").strip().lstrip("@").split(".", 1)[0].casefold() for x in f_list}
                    for item in f_list:
                        new_f.append(item)
                        tok = str(item or "").strip().lstrip("@").split(".", 1)[0].casefold()
                        comp_id = split_companions.get(tok)
                        if comp_id and comp_id.casefold() not in seen_cf:
                            new_f.append(comp_id)
                            seen_cf.add(comp_id.casefold())
                    pp["features"] = new_f
    return out


def _normalize_open_cap_blind_cuts(features: list[dict[str, Any]], mode: str, envelope_mm: dict[str, float] | None) -> list[dict[str, Any]]:
    """Convert upward `blind` cuts that exit through the top envelope `Y = ey` into single-sided `through_all`, and fix central vertical cavity cuts accidentally placed on `front`/`right` at `offset_plane_mm == ey`."""
    if mode != "unified" or not envelope_mm:
        return features
    ex, ey, ez = float(envelope_mm.get("x", 0.0)), float(envelope_mm.get("y", 0.0)), float(envelope_mm.get("z", 0.0))
    if ey <= 0:
        return features
    out = copy.deepcopy(features)

    # Detect base central Y-bore diameter (if any) and outer cylindrical `cut_revolve` trim radius
    base_bore_d = 0.0
    has_outer_rev_trim = False
    r_env = round(ex * 0.5, 4) if (ex > 0 and math.isclose(ex, ez, abs_tol=0.05)) else 0.0
    for n in out:
        np = n.get("params") or {}
        if n.get("op") == "revolve" and str(np.get("on", np.get("plane", "front"))).strip().lower() in {"front", "right"}:
            rv = [abs(float(pt[0])) for ent in (np.get("entities") or []) if ent.get("kind") == "polyline" for pt in (ent.get("points") or []) if isinstance(pt, (list, tuple)) and len(pt) >= 2]
            if rv and min(rv) >= 2.0:
                base_bore_d = max(base_bore_d, round(min(rv) * 2.0, 4))
        elif n.get("op") == "cut_revolve" and r_env > 0:
            rv = [abs(float(pt[0])) for ent in (np.get("entities") or []) if ent.get("kind") == "polyline" for pt in (ent.get("points") or []) if isinstance(pt, (list, tuple)) and len(pt) >= 2]
            if rv and min(rv) >= r_env * 0.55 and max(rv) >= r_env - 0.1:
                has_outer_rev_trim = True

    # If an outer `cut_revolve` trims/bevels radial `top`-plane arms at `r_env`, ensure radial arms & companion slots reach `r_env + 2` (never stopping short in air inside the bevel!)
    if has_outer_rev_trim and r_env > 5.0:
        for n in out:
            if n.get("op") not in {"extrude", "cut_extrude"}:
                continue
            np = n.get("params") or {}
            if str(np.get("on", np.get("plane", ""))).strip().lower() != "top":
                continue
            off_n = float(np.get("offset_plane_mm", np.get("plane_offset_mm", 0.0)) or 0.0)
            if off_n < 0.5:
                continue
            for ent in np.get("entities") or []:
                if ent.get("kind") == "polyline" and isinstance(ent.get("points"), list) and len(ent["points"]) == 4:
                    us = [float(pt[0]) for pt in ent["points"]]
                    vs = [float(pt[1]) for pt in ent["points"]]
                    # Radial arm extending along -v (+Z: max_v ≈ 0, min_v < 0) or +v (-Z: min_v ≈ 0, max_v > 0)
                    if abs(max(vs)) < 2.0 and -(r_env + 0.5) < min(vs) <= -(r_env * 0.65):
                        v_target = round(-(r_env + 2.0 if n.get("op") == "extrude" else r_env + 3.0), 4)
                        v_old_min = min(vs)
                        ent["points"] = [[pt[0], v_target if math.isclose(float(pt[1]), v_old_min, abs_tol=1e-2) else pt[1]] for pt in ent["points"]]
                    elif abs(min(vs)) < 2.0 and (r_env * 0.65) <= max(vs) < (r_env + 0.5):
                        v_target = round(r_env + 2.0 if n.get("op") == "extrude" else r_env + 3.0, 4)
                        v_old_max = max(vs)
                        ent["points"] = [[pt[0], v_target if math.isclose(float(pt[1]), v_old_max, abs_tol=1e-2) else pt[1]] for pt in ent["points"]]

    for node in out:
        if node.get("op") != "cut_extrude":
            continue
        p = node.get("params") or {}
        pl = str(p.get("on", p.get("plane", ""))).strip().lower()
        off = p.get("offset_plane_mm", p.get("plane_offset_mm"))
        dep = p.get("depth_mm", p.get("depthMm"))
        cur_dir = str(p.get("direction") or "").strip().lower()
        # Fix vertical central cavity mistakenly placed on 'front'/'right' with offset == ey > half_span
        if pl in {"front", "right"} and type(off) in (int, float):
            half_lim = (ez * 0.5) if pl == "front" else (ex * 0.5)
            ents = p.get("entities") or []
            if (
                half_lim > 0
                and float(off) > half_lim + 0.25
                and math.isclose(float(off), ey, abs_tol=0.5)
                and len(ents) == 1
                and ents[0].get("kind") == "circle"
                and math.hypot(float((ents[0].get("center") or [0, 0])[0]), float((ents[0].get("center") or [0, 0])[1])) < 0.5
            ):
                p["on"] = "top"
                if "plane" in p:
                    p["plane"] = "top"
                pl = "top"
                if cur_dir not in {"reverse", "-y"}:
                    p["direction"] = "reverse"
                    cur_dir = "reverse"
        # Upward blind cut reaching or exceeding Y = ey exits into open air -> must use single-sided `through_all`
        if pl == "top" and str(p.get("end") or "").strip().lower() == "blind" and type(dep) in (int, float):
            off_v = float(off) if type(off) in (int, float) else 0.0
            if cur_dir in {"", "normal", "+y"} and (off_v + float(dep)) >= ey - 0.05:
                p["end"] = "through_all"
                p["direction"] = "normal"
                p.pop("depth_mm", None)
                p.pop("depthMm", None)
            # Downward central blind cut whose diameter <= existing coaxial through-bore breaks into empty bore air (no floor face!)
            elif cur_dir in {"reverse", "-y"} and base_bore_d >= 4.0:
                ents = p.get("entities") or []
                if len(ents) == 1 and ents[0].get("kind") == "circle":
                    cd = float(ents[0].get("diameterMm", ents[0].get("diameter_mm", float(ents[0].get("radiusMm", 0.0) or 0.0) * 2.0)) or 0.0)
                    cc = ents[0].get("center") or [0.0, 0.0]
                    if 0.5 < cd <= base_bore_d + 0.4 and math.hypot(float(cc[0]), float(cc[1])) < 0.5:
                        p["end"] = "through_all"
                        p["direction"] = "reverse"
                        p.pop("depth_mm", None)
                        p.pop("depthMm", None)
    return out


def _preserve_central_revolve_bore(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Ensure radial `top`-plane extrusions starting at (0,0) on a hollow revolved/bored flange never plug the central Y-axis bore when no central coaxial relief cut was synthesized."""
    if mode != "unified" or len(features) < 2:
        return features
    bore_d = 0.0
    base_idx = -1
    for idx, n in enumerate(features):
        op = n.get("op")
        p = n.get("params") or {}
        if op == "revolve":
            if str(p.get("on", p.get("plane", "front"))).strip().lower() not in {"front", "right"}:
                continue
            r_vals: list[float] = []
            for ent in p.get("entities") or []:
                if ent.get("kind") == "polyline":
                    r_vals.extend(abs(float(pt[0])) for pt in (ent.get("points") or []) if isinstance(pt, (list, tuple)) and len(pt) >= 2)
            if r_vals and min(r_vals) >= 2.0:
                bore_d = round(min(r_vals) * 2.0, 4)
                base_idx = idx
                break
        elif op == "stepped_revolve_shaft":
            bd = float(p.get("bore_diameter_mm") or 0.0)
            if bd >= 4.0 and str(p.get("axis_direction", "y")).strip().lower() == "y":
                bore_d = round(bd, 4)
                base_idx = idx
                break
    if bore_d < 4.0 or base_idx < 0:
        return features

    r_bore = bore_d * 0.5
    plug_idx = -1
    for idx in range(base_idx + 1, len(features)):
        n = features[idx]
        if n.get("op") != "extrude" or bool((n.get("params") or {}).get("cut", False)):
            continue
        p = n.get("params") or {}
        if str(p.get("on", p.get("plane", ""))).strip().lower() != "top":
            continue
        for ent in p.get("entities") or []:
            pts = ent.get("points") or ent.get("corners") or []
            valid_pts = [(float(pt[0]), float(pt[1])) for pt in pts if isinstance(pt, (list, tuple)) and len(pt) >= 2]
            if len(valid_pts) >= 3:
                us = [u for u, _ in valid_pts]
                vs = [v for _, v in valid_pts]
                if min(us) <= r_bore * 0.5 and max(us) >= -r_bore * 0.5 and min(vs) <= r_bore * 0.5 and max(vs) >= -r_bore * 0.5:
                    plug_idx = idx
                    break

    if plug_idx < 0:
        return features

    for idx in range(plug_idx + 1, len(features)):
        n = features[idx]
        p = n.get("params") or {}
        if n.get("op") in {"cut_extrude", "hole"} and str(p.get("on", p.get("plane", "top"))).strip().lower() == "top":
            d_cand = float(p.get("diameter_mm", p.get("diameterMm", 0.0)) or 0.0)
            c_cand = p.get("center")
            if d_cand >= bore_d - 0.1 and (not c_cand or (isinstance(c_cand, (list, tuple)) and math.hypot(float(c_cand[0]), float(c_cand[1])) < 1.0)):
                return features
            for ent in p.get("entities") or []:
                if ent.get("kind") == "circle":
                    cd = float(ent.get("diameterMm", ent.get("diameter_mm", float(ent.get("radiusMm", ent.get("radius_mm", 0.0)) or 0.0) * 2.0)) or 0.0)
                    cc = ent.get("center") or [0.0, 0.0]
                    if cd >= bore_d - 0.1 and math.hypot(float(cc[0]), float(cc[1])) < 1.0:
                        return features

    out = copy.deepcopy(features)
    out.append(
        {
            "id": "auto_preserve_central_bore",
            "op": "cut_extrude",
            "label": f"Bukaan tembus bore pusat Ø{bore_d:g} mm",
            "merge": True,
            "params": {
                "on": "top",
                "entities": [{"kind": "circle", "center": [0.0, 0.0], "diameterMm": bore_d}],
                "end": "through_all_both",
            },
            "appearance": None,
        }
    )
    return out


def _absorb_angled_flange_bolt_holes(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Absorb or deduplicate through-all bolt `hole_pattern`/`hole` nodes targeting a thin 3D inclined flange (`plane_origin_3d`) so bolt holes pierce ONLY the flange perpendicular to its face (never shooting diagonally into the base plate!)."""
    if mode != "unified" or len(features) < 2:
        return features
    out = copy.deepcopy(features)
    flange_indices = [
        i
        for i, n in enumerate(out)
        if n.get("op") == "extrude"
        and _resolve_custom_3d_plane_frame(n.get("params") or {}) is not None
        and any((e or {}).get("kind") in {"rectangle", "polyline", "line"} for e in ((n.get("params") or {}).get("entities") or []))
    ]
    if not flange_indices:
        return features
    drop_indices: set[int] = set()
    for fi in flange_indices:
        fp = out[fi]["params"]
        ff = _resolve_custom_3d_plane_frame(fp)
        if ff is None:
            continue
        o_f, u_f, v_f, n_f = ff["origin"], ff["u_axis"], ff["v_axis"], ff["normal"]
        existing_circles = [
            e for e in (fp.get("entities") or []) if (e or {}).get("kind") == "circle" and isinstance(e.get("center"), (list, tuple))
        ]
        for hi in range(fi + 1, len(out)):
            hn = out[hi]
            if hn.get("op") not in {"hole_pattern", "hole"}:
                continue
            hp = hn.get("params") or {}
            if str(hp.get("hole_type") or "drill").strip().lower() not in {"drill", "simple"}:
                continue
            hd = float(hp.get("diameter_mm", hp.get("diameterMm", 0.0)) or 0.0)
            if hd <= 0.4:
                continue
            same_diam_existing = [e for e in existing_circles if math.isclose(float(e.get("diameterMm", 0.0)), hd, abs_tol=0.2)]
            if (
                len(same_diam_existing) >= 2
                and isinstance(hp.get("points_3d"), list)
                and len(hp["points_3d"]) == len(same_diam_existing)
                and (
                    re.search(r"flange|flensa", f"{hn.get('id', '')} {hn.get('label', '')}", re.I)
                    or all(
                        float(p[1]) > 14.0
                        and math.sqrt((float(p[0]) - o_f[0]) ** 2 + (float(p[1]) - o_f[1]) ** 2 + (float(p[2]) - o_f[2]) ** 2) <= 32.0
                        for p in hp["points_3d"]
                    )
                )
            ):
                drop_indices.add(hi)
                continue
            # Check if this hole_pattern either specifies a matching angled plane OR its 3D points lie near the inclined flange plane
            hf = _resolve_custom_3d_plane_frame(hp)
            cand_uv: list[list[float]] = []
            if hf is not None:
                dot_nn = abs(n_f[0] * hf["normal"][0] + n_f[1] * hf["normal"][1] + n_f[2] * hf["normal"][2])
                if dot_nn < 0.96:
                    continue
                if isinstance(hp.get("centers"), list) and hp["centers"]:
                    cand_uv = [[round(float(c[0]), 4), round(float(c[1]), 4)] for c in hp["centers"] if len(c) >= 2]
                elif isinstance(hp.get("points_3d"), list) and hp["points_3d"]:
                    for p in hp["points_3d"]:
                        dx, dy, dz = float(p[0]) - o_f[0], float(p[1]) - o_f[1], float(p[2]) - o_f[2]
                        cand_uv.append([round(dx * u_f[0] + dy * u_f[1] + dz * u_f[2], 4), round(dx * v_f[0] + dy * v_f[1] + dz * v_f[2], 4)])
            elif isinstance(hp.get("points_3d"), list) and len(hp["points_3d"]) >= 2:
                pts3 = hp["points_3d"]
                fl_thick = float(fp.get("depth_mm", fp.get("depthMm", 6.0)) or 6.0)
                if all(
                    abs((float(p[0]) - o_f[0]) * n_f[0] + (float(p[1]) - o_f[1]) * n_f[1] + (float(p[2]) - o_f[2]) * n_f[2]) <= fl_thick + 3.0
                    for p in pts3
                ):
                    for p in pts3:
                        dx, dy, dz = float(p[0]) - o_f[0], float(p[1]) - o_f[1], float(p[2]) - o_f[2]
                        cand_uv.append([round(dx * u_f[0] + dy * u_f[1] + dz * u_f[2], 4), round(dx * v_f[0] + dy * v_f[1] + dz * v_f[2], 4)])
            if not cand_uv:
                continue
            # If the flange sketch ALREADY contains matching circles of diameter `hd`, simply drop the duplicate node!
            same_diam_existing = [e for e in existing_circles if math.isclose(float(e.get("diameterMm", 0.0)), hd, abs_tol=0.2)]
            if len(same_diam_existing) >= len(cand_uv):
                drop_indices.add(hi)
                continue
            # Otherwise inject each non-duplicate circle directly into the flange extrude sketch!
            for uv in cand_uv:
                if not any(
                    math.hypot(float(e["center"][0]) - uv[0], float(e["center"][1]) - uv[1]) < hd * 0.8
                    for e in existing_circles
                ):
                    new_c = {"kind": "circle", "center": uv, "diameterMm": round(hd, 4)}
                    fp.setdefault("entities", []).append(new_c)
                    existing_circles.append(new_c)
            drop_indices.add(hi)
    if not drop_indices:
        return features
    return [n for idx, n in enumerate(out) if idx not in drop_indices]


def _preserve_vertical_hub_bores(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Re-open `vertical_cylindrical_hub` through-bores if a subsequent merged branch pipe/sweep/extrude runs after the hub and intrudes into its vertical bore."""
    if mode != "unified" or len(features) < 2:
        return features
    hubs: list[tuple[int, float, float, float]] = []
    for idx, n in enumerate(features):
        if n.get("op") == "vertical_cylindrical_hub":
            hp = n.get("params") or {}
            bd = float(hp.get("bore_diameter_mm") or 0.0)
            od = float(hp.get("outer_diameter_mm", hp.get("diameter_mm", 0.0)) or 0.0)
            by = float(hp.get("base_y_mm", 0.0) or 0.0)
            # Only base-mounted through-collars (by <= 15.0, not elevated valve stem glands at Y=90 above a closed chamber!)
            if bd > 0.5 and bd < od - 0.5 and by <= 15.0:
                cx = float(hp.get("center_x_mm", 0.0) or 0.0)
                cz = float(hp.get("center_z_mm", 0.0) or 0.0)
                hubs.append((idx, cx, cz, bd))
    if not hubs:
        return features
    out = copy.deepcopy(features)
    recuts: list[dict[str, Any]] = []
    for h_idx, cx, cz, bd in hubs:
        has_later_additive = any(
            out[j].get("op") in {"extrude", "sweep", "sweep_cable_or_tube", "stepped_profile_extrude", "upright_tab_or_web", "triangular_gusset"}
            and out[j].get("merge") is not False
            and not bool((out[j].get("params") or {}).get("cut", False))
            for j in range(h_idx + 1, len(out))
        )
        if not has_later_additive:
            continue
        already_recut = any(
            out[j].get("op") in {"cut_extrude", "hole", "hole_pattern"}
            and str((out[j].get("params") or {}).get("on", (out[j].get("params") or {}).get("plane", ""))).strip().lower() == "top"
            and not _resolve_custom_3d_plane_frame(out[j].get("params") or {})
            for j in range(h_idx + 1, len(out))
        )
        if not already_recut:
            recuts.append(
                {
                    "id": f"auto_reopen_hub_bore_{len(recuts)+1}",
                    "op": "cut_extrude",
                    "label": f"Bersihkan jalur bore vertikal Ø{bd:g} mm",
                    "merge": True,
                    "params": {
                        "on": "top",
                        "entities": [{"kind": "circle", "center": [round(cx, 4), round(-cz, 4)], "diameterMm": round(bd, 4)}],
                        "end": "through_all_both",
                    },
                    "appearance": None,
                }
            )
    if not recuts:
        return features
    insert_at = len(out)
    while insert_at > 0 and out[insert_at - 1].get("op") in {"fillet", "chamfer"}:
        insert_at -= 1
    return [*out[:insert_at], *recuts, *out[insert_at:]]


def _guard_stepped_vertical_through_holes(features: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    """Convert vertical `drill` + `through_all` `hole_pattern` nodes to 2D `top`-plane circular `through_all_both` cuts whenever any hole [x, y, z] sits underneath a higher stepped boss/shelf/upright (preventing `HoleWzd` `No face within 1 mm of [x, y, z]` on stepped bases!)."""
    if mode != "unified" or len(features) < 2:
        return features
    # Collect (x_min, x_max, z_min, z_max, y_max) boxes of additive features above base
    step_boxes: list[tuple[float, float, float, float, float]] = []
    for n in features:
        op = n.get("op")
        np = n.get("params") or {}
        if n.get("merge") is False or bool(np.get("cut", False)):
            continue
        pl = str(np.get("plane", np.get("on", "front"))).strip().lower()
        off = float(np.get("offset_plane_mm", np.get("plane_offset_mm", 0.0)) or 0.0)
        if op == "stepped_profile_extrude" and isinstance(np.get("points"), list) and np["points"]:
            us = [float(pt[0]) for pt in np["points"] if len(pt) >= 2]
            vs = [float(pt[1]) for pt in np["points"] if len(pt) >= 2]
            dep = float(np.get("depth_mm", np.get("depthMm", np.get("thickness_mm", 10.0))) or 10.0)
            mid = bool(np.get("mid_plane", np.get("midPlane", True)))
            rev = str(np.get("direction") or "").strip().lower() == "reverse" or bool(np.get("reverse", False))
            a0, a1 = (off - 0.5 * dep, off + 0.5 * dep) if mid else ((off - dep, off) if rev else (off, off + dep))
            if pl == "front" and us and vs:
                step_boxes.append((min(us), max(us), min(a0, a1), max(a0, a1), max(vs)))
            elif pl == "right" and us and vs:
                step_boxes.append((min(a0, a1), max(a0, a1), -max(us), -min(us), max(vs)))
        elif op == "upright_tab_or_web":
            dep = float(np.get("thickness_mm", np.get("depth_mm", 10.0)) or 10.0)
            mid = bool(np.get("mid_plane", False))
            rev = str(np.get("direction") or "").strip().lower() == "reverse" or bool(np.get("reverse", False))
            a0, a1 = (off - 0.5 * dep, off + 0.5 * dep) if mid else ((off - dep, off) if rev else (off, off + dep))
            w_u = float(np.get("width_mm", 20.0) or 20.0)
            c_u = float(np.get("center_u_mm", 0.0) or 0.0)
            u0, u1 = (float(np["u1_mm"]), float(np["u2_mm"])) if ("u1_mm" in np and "u2_mm" in np) else (c_u - 0.5 * w_u, c_u + 0.5 * w_u)
            tv = float(np.get("top_v_mm", 20.0) or 20.0)
            if pl == "front":
                step_boxes.append((min(u0, u1), max(u0, u1), min(a0, a1), max(a0, a1), tv))
            elif pl == "right":
                step_boxes.append((min(a0, a1), max(a0, a1), -max(u0, u1), -min(u0, u1), tv))
        elif op == "extrude" and pl == "top" and not _resolve_custom_3d_plane_frame(np):
            dep = float(np.get("depth_mm", np.get("depthMm", 0.0)) or 0.0)
            if dep > 0 and off + dep > 0.5:
                us_e, vs_e = [], []
                for ent in np.get("entities") or []:
                    if ent.get("kind") == "polyline":
                        for pt in ent.get("points") or []:
                            if len(pt) >= 2:
                                us_e.append(float(pt[0])); vs_e.append(float(pt[1]))
                    elif ent.get("kind") == "rectangle" and len(ent.get("corners") or []) >= 2:
                        for pt in ent["corners"][:2]:
                            us_e.append(float(pt[0])); vs_e.append(float(pt[1]))
                if us_e and vs_e:
                    step_boxes.append((min(us_e), max(us_e), -max(vs_e), -min(vs_e), off + dep))

    if not step_boxes:
        return features

    out = copy.deepcopy(features)
    for node in out:
        if node.get("op") not in {"hole_pattern", "hole"}:
            continue
        hp = node.get("params") or {}
        if _resolve_custom_3d_plane_frame(hp) is not None or hp.get("on_face"):
            continue
        ax = str(hp.get("normal_axis") or "y").strip().lower().lstrip("+-")
        ht = str(hp.get("hole_type") or "drill").strip().lower()
        end_h = str(hp.get("end") or "through_all").strip().lower()
        pts3 = hp.get("points_3d")
        diam = hp.get("diameter_mm", hp.get("diameterMm"))
        if ax != "y" or ht not in {"drill", "simple"} or end_h not in {"through_all", "through_all_both", "thru"}:
            continue
        if not (isinstance(pts3, list) and pts3 and isinstance(diam, (int, float)) and float(diam) > 0):
            continue
        buried_under_step = any(
            bx0 - 0.5 <= float(p[0]) <= bx1 + 0.5
            and bz0 - 0.5 <= float(p[2]) <= bz1 + 0.5
            and by_max > float(p[1]) + 0.8
            for p in pts3
            if isinstance(p, (list, tuple)) and len(p) >= 3
            for (bx0, bx1, bz0, bz1, by_max) in step_boxes
        )
        if buried_under_step:
            centers_top: list[list[float]] = []
            for p in pts3:
                if isinstance(p, (list, tuple)) and len(p) >= 3:
                    c2 = [round(float(p[0]), 4), round(-float(p[2]), 4)]
                    if not any(math.isclose(c2[0], q[0], abs_tol=1e-3) and math.isclose(c2[1], q[1], abs_tol=1e-3) for q in centers_top):
                        centers_top.append(c2)
            node["params"] = {
                "on": "top",
                "centers": centers_top,
                "diameter_mm": round(float(diam), 4),
                "end": "through_all_both",
            }
    return out


def compile_siger_program(program: dict[str, Any]) -> CompiledExecutionPlan:
    """Compile an entire normalized `SigerProgram` into a deterministic `CompiledExecutionPlan`."""
    comp_plans: list[CompiledComponentPlan] = []
    for comp in program["components"]:
        seated_features = _guard_stepped_vertical_through_holes(
            _absorb_angled_flange_bolt_holes(
                _normalize_open_cap_blind_cuts(
                    _split_colinear_nested_extrude_loops(
                        _auto_seat_cap_and_accessories(comp["features"]),
                        program["mode"],
                    ),
                    program["mode"],
                    comp.get("envelope_mm"),
                ),
                program["mode"],
            ),
            program["mode"],
        )
        ordered_features = _preserve_vertical_hub_bores(
            _preserve_central_revolve_bore(
            _ensure_cylindrical_envelope_trim(
                _pattern_unpatterned_radial_lobe_cuts(
                    _deduplicate_already_rounded_plate_corners(
                        _preserve_coaxial_lug_bores(
                            _order_cuts_after_merged_additives(
                                _order_hub_cuts_after_merged_bases(
                                    _guard_elevated_patterned_cuts(
                                        _fix_inverted_coaxial_counterbores(seated_features, program["mode"]),
                                        program["mode"],
                                    ),
                                    program["mode"],
                                ),
                                program["mode"],
                            ),
                            program["mode"],
                        ),
                        program["mode"],
                    ),
                    program["mode"],
                ),
                program["mode"],
                comp.get("envelope_mm"),
            ),
            program["mode"],
        ),
            program["mode"],
        )
        resolved_features = _resolve_symbolic_root_edges(ordered_features)
        units = [compile_feature_node(node) for node in resolved_features]
        comp_plans.append(
            CompiledComponentPlan(
                doc_name=comp["doc_name"],
                quantity=comp.get("quantity", 1),
                units=units,
                appearances=copy.deepcopy(comp.get("appearances") or []),
                material=comp.get("material"),
                envelope_mm=copy.deepcopy(comp.get("envelope_mm")),
            )
        )
    return CompiledExecutionPlan(
        title=program["title"],
        summary=program["summary"],
        mode=program["mode"],
        assumptions=list(program.get("assumptions") or []),
        components=comp_plans,
        assembly=copy.deepcopy(program.get("assembly")),
    )
