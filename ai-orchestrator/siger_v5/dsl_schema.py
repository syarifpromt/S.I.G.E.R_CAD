"""Declarative Parametric CAD Program Schema (`SIGER-DSL` / `SPCC`) for S.I.G.E.R. CAD v5.0.

Inspired by Zoo KCL, CAD-Coder, and CAD-Llama SPCC: allows any frontier or fast LLM
to emit a complete, editable SOLIDWORKS FeatureManager program (single part, multi-body
consumer product, or multi-part assembly) in ONE structured tool call.
"""
from __future__ import annotations

import copy
import math
import copy
import re
from typing import Any

SUPPORTED_MODES = ("unified", "multibody", "assembly")

MACRO_OPERATIONS = (
    "triangular_gusset",
    "curved_eye_link",
    "hollow_revolve_vessel",
    "fitted_cap_or_lid",
    "neck_collar_handle",
    "ergonomic_loft_body",
    "stepped_revolve_shaft",
    "plate_or_flange_base",
    "stepped_profile_extrude",
    "upright_tab_or_web",
    "tangent_lug_or_ear",
    "vertical_cylindrical_hub",
    "open_u_slot_cut",
    "through_slot_or_groove",
    "hole_pattern",
    "sweep_cable_or_tube",
)

RAW_FEATURE_OPERATIONS = (
    "extrude",
    "cut_extrude",
    "revolve",
    "cut_revolve",
    "loft",
    "sweep",
    "fillet",
    "chamfer",
    "shell",
    "hole",
    "thread",
    "thread_cosmetic",
    "pattern_circular",
    "pattern_linear",
    "mirror",
    "rib",
    "draft",
    "deform",
)

SUPPORTED_OPERATIONS = MACRO_OPERATIONS + RAW_FEATURE_OPERATIONS

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_]+")


def sanitize_identifier(raw: Any, fallback: str = "Part1") -> str:
    text = str(raw or "").strip()
    if text.lower().endswith((".sldprt", ".sldasm")):
        text = text[: -7]
    cleaned = _SAFE_ID_RE.sub("_", text).strip("_")
    if not cleaned:
        return fallback
    if cleaned[0].isdigit():
        cleaned = f"P_{cleaned}"
    return cleaned[:48]


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _clean_rgb(raw: Any, default: list[int] | None = None) -> list[int]:
    fallback = default or [200, 205, 212]
    if not isinstance(raw, (list, tuple)) or len(raw) < 3:
        return list(fallback)
    out: list[int] = []
    for item in raw[:3]:
        if not _is_num(item):
            return list(fallback)
        out.append(max(0, min(255, int(round(float(item))))))
    return out


def validate_and_normalize_node(raw_node: Any, index: int, seen_ids: set[str]) -> dict[str, Any]:
    if not isinstance(raw_node, dict):
        raise ValueError(f"Fitur #{index} harus berupa objek JSON.")
    op = str(raw_node.get("op") or raw_node.get("operation") or "").strip().lower()
    if op not in SUPPORTED_OPERATIONS:
        raise ValueError(
            f"Fitur #{index}: op '{op}' tidak dikenal. Gunakan salah satu dari: {', '.join(SUPPORTED_OPERATIONS)}."
        )
    base_id = sanitize_identifier(raw_node.get("id") or raw_node.get("name") or f"{op}_{index}", f"feat_{index}")
    node_id = base_id
    suffix = 2
    while node_id.casefold() in seen_ids:
        node_id = f"{base_id}_{suffix}"
        suffix += 1
    seen_ids.add(node_id.casefold())

    label = str(raw_node.get("label") or raw_node.get("description") or node_id.replace("_", " ")).strip()
    params = raw_node.get("params")
    if not isinstance(params, dict):
        # Allow flat node dicts where parameters sit directly on the node object
        reserved = {"id", "name", "op", "operation", "label", "description", "merge", "color_rgb", "transparency"}
        params = {k: copy.deepcopy(v) for k, v in raw_node.items() if k not in reserved}
    else:
        params = copy.deepcopy(params)

    merge_val = raw_node.get("merge", params.pop("merge", None))
    merge_flag = bool(merge_val) if isinstance(merge_val, bool) else None

    appearance: dict[str, Any] | None = None
    raw_rgb = raw_node.get("color_rgb", params.pop("color_rgb", params.pop("colorRgb", None)))
    raw_trans = raw_node.get("transparency", params.pop("transparency", None))
    if raw_rgb is not None:
        trans = float(raw_trans) if _is_num(raw_trans) else 0.0
        appearance = {
            "color_rgb": _clean_rgb(raw_rgb),
            "transparency": max(0.0, min(0.95, trans)),
        }

    # Operation-specific light sanity checks before compilation
    if op == "hollow_revolve_vessel":
        outer = params.get("outer_points") or params.get("profile_points") or params.get("points")
        if not isinstance(outer, list) or len(outer) < 3:
            raise ValueError(f"Fitur '{node_id}' (hollow_revolve_vessel) memerlukan minimal 3 titik outer_points [[r, y], ...].")
        wall = float(params.get("wall_mm", params.get("thin_wall_mm", 3.0)))
        if not _is_num(wall) or wall <= 0.2:
            raise ValueError(f"Fitur '{node_id}': wall_mm harus > 0.2 mm.")
    elif op == "ergonomic_loft_body":
        stations = params.get("stations")
        if not isinstance(stations, list) or len(stations) < 2:
            raise ValueError(f"Fitur '{node_id}' (ergonomic_loft_body) memerlukan minimal 2 penampang pada stations.")
    elif op == "stepped_revolve_shaft":
        segs = params.get("segments")
        if not isinstance(segs, list) or len(segs) < 1:
            raise ValueError(f"Fitur '{node_id}' (stepped_revolve_shaft) memerlukan minimal 1 segmen aksial.")
    elif op == "stepped_profile_extrude":
        pts = params.get("points")
        if not isinstance(pts, list) or len(pts) < 3:
            raise ValueError(f"Fitur '{node_id}' (stepped_profile_extrude) memerlukan minimal 3 titik pada `points`.")
    elif op == "upright_tab_or_web":
        w_mm = params.get("width_mm")
        if not (_is_num(w_mm) and float(w_mm) > 0.5):
            raise ValueError(f"Fitur '{node_id}' (upright_tab_or_web) memerlukan width_mm > 0.5 mm.")
    elif op == "tangent_lug_or_ear":
        r_out = params.get("outer_radius_mm", params.get("radius_mm"))
        if not (_is_num(r_out) and float(r_out) > 0.5):
            raise ValueError(f"Fitur '{node_id}' (tangent_lug_or_ear) memerlukan outer_radius_mm > 0.5 mm.")
    elif op == "vertical_cylindrical_hub":
        od = params.get("outer_diameter_mm", params.get("diameter_mm"))
        hh = params.get("height_mm", params.get("depth_mm"))
        if not (_is_num(od) and float(od) > 1.0 and _is_num(hh) and float(hh) > 0.5):
            raise ValueError(f"Fitur '{node_id}' (vertical_cylindrical_hub) memerlukan outer_diameter_mm > 1 dan height_mm > 0.5.")
    elif op == "open_u_slot_cut":
        sw = params.get("width_mm", params.get("slot_width_mm"))
        sd = params.get(
            "center_depth_v_mm",
            params.get(
                "total_depth_v_mm",
                params.get(
                    "depth_v_mm",
                    params.get(
                        "slot_depth_mm",
                        params.get(
                            "depth_mm",
                            params.get(
                                "height_mm",
                                params.get(
                                    "slot_height_mm",
                                    params.get("height_v_mm", params.get("cut_depth_mm", params.get("extrude_depth_mm"))),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )
        if not (_is_num(sd) and float(sd) > 0.5):
            tv_s = params.get("open_edge_v_mm", params.get("top_v_mm"))
            bv_s = params.get("base_v_mm", params.get("bottom_v_mm"))
            if _is_num(tv_s) and _is_num(bv_s) and abs(float(tv_s) - float(bv_s)) > 0.5:
                sd = round(abs(float(tv_s) - float(bv_s)), 4)
        if not (_is_num(sw) and float(sw) > 0.5 and _is_num(sd) and float(sd) > 0.5):
            raise ValueError(f"Fitur '{node_id}' (open_u_slot_cut) memerlukan width_mm > 0.5 dan center_depth_v_mm / depth_v_mm > 0.5.")
    elif op == "through_slot_or_groove":
        has_u = any(
            k in params
            for k in ("width_u_mm", "width_mm", "u2_mm", "x2_mm", "slot_width_mm")
        )
        has_v = any(
            k in params
            for k in ("height_v_mm", "height_mm", "v2_mm", "y2_mm", "depth_v_mm", "slot_height_mm")
        )
        if not (has_u and has_v):
            raise ValueError(
                f"Fitur '{node_id}' (through_slot_or_groove) memerlukan ukuran lebar & tinggi "
                "(`start_u_mm`/`width_u_mm` dan `start_v_mm`/`height_v_mm`)."
            )
    elif op == "fillet":
        r_mm = params.get("radius_mm", params.get("radiusMm"))
        radii = params.get("radii_mm", params.get("radiiMm"))
        kind = str(params.get("kind") or "constant").lower()
        if kind != "full_round" and not (_is_num(r_mm) and float(r_mm) > 0) and not (isinstance(radii, list) and len(radii) >= 2):
            raise ValueError(f"Fitur '{node_id}' (fillet) memerlukan radius_mm > 0.")
    elif op == "chamfer":
        d_mm = params.get("distance_mm", params.get("distanceMm"))
        if not (_is_num(d_mm) and float(d_mm) > 0):
            raise ValueError(f"Fitur '{node_id}' (chamfer) memerlukan distance_mm > 0.")
    elif op == "shell":
        t_mm = params.get("thickness_mm", params.get("thicknessMm"))
        if not (_is_num(t_mm) and float(t_mm) > 0):
            raise ValueError(f"Fitur '{node_id}' (shell) memerlukan thickness_mm > 0.")

    return {
        "id": node_id,
        "op": op,
        "label": label,
        "merge": merge_flag,
        "params": params,
        "appearance": appearance,
    }


def validate_and_normalize_program(raw: Any) -> dict[str, Any]:
    """Validate and normalize a raw LLM `SigerProgram` dictionary."""
    if not isinstance(raw, dict):
        raise ValueError("Program SIGER-DSL harus berupa objek JSON.")

    mode = str(raw.get("mode") or "unified").strip().lower()
    if mode not in SUPPORTED_MODES:
        mode = "multibody" if len(raw.get("components") or []) == 1 else "unified"

    title = str(raw.get("title") or "Model 3D Parametrik").strip()
    summary = str(raw.get("summary") or "").strip()
    assumptions = [
        str(item).strip()
        for item in (raw.get("assumptions") or [])
        if isinstance(item, str) and item.strip()
    ]

    raw_components = raw.get("components")
    # Convenience shorthand: if LLM put `features` at root for a single-part model, wrap into 1 component
    if not raw_components and isinstance(raw.get("features"), list):
        raw_components = [
            {
                "doc_name": raw.get("doc_name") or raw.get("part_name") or title,
                "quantity": 1,
                "features": raw["features"],
                "appearances": raw.get("appearances") or [],
                "material": raw.get("material"),
                "envelope_mm": raw.get("overall_envelope_mm") or raw.get("envelope_mm"),
            }
        ]

    if not isinstance(raw_components, list) or not raw_components:
        raise ValueError("Program SIGER-DSL wajib memiliki minimal 1 komponen di `components`.")

    if mode in {"unified", "multibody"} and len(raw_components) > 1:
        # Merge multiple body-components into a single .SLDPRT when mode is unified/multibody
        merged_features: list[Any] = []
        merged_apps: list[Any] = []
        primary_doc = sanitize_identifier(raw_components[0].get("doc_name") or raw_components[0].get("name") or title, "Model_3D")
        for comp_idx, comp in enumerate(raw_components):
            if not isinstance(comp, dict):
                continue
            comp_rgb = comp.get("color_rgb")
            for f_idx, f_item in enumerate(comp.get("features") or []):
                if isinstance(f_item, dict):
                    f_copy = copy.deepcopy(f_item)
                    if mode == "multibody" and comp_idx > 0 and f_idx == 0 and "merge" not in f_copy:
                        f_copy["merge"] = False
                    if comp_rgb and "color_rgb" not in f_copy and f_idx == 0:
                        f_copy["color_rgb"] = comp_rgb
                    merged_features.append(f_copy)
            merged_apps.extend(comp.get("appearances") or [])
        raw_components = [
            {
                "doc_name": primary_doc,
                "quantity": 1,
                "features": merged_features,
                "appearances": merged_apps,
                "material": raw_components[0].get("material"),
                "envelope_mm": raw.get("overall_envelope_mm") or raw_components[0].get("envelope_mm"),
            }
        ]

    normalized_components: list[dict[str, Any]] = []
    seen_docs: set[str] = set()
    for c_idx, comp in enumerate(raw_components, start=1):
        if not isinstance(comp, dict):
            raise ValueError(f"Komponen #{c_idx} harus berupa objek.")
        base_doc = sanitize_identifier(comp.get("doc_name") or comp.get("name") or f"Part_{c_idx}", f"Part_{c_idx}")
        doc_name = base_doc
        dup_n = 2
        while doc_name.casefold() in seen_docs:
            doc_name = f"{base_doc}_{dup_n}"
            dup_n += 1
        seen_docs.add(doc_name.casefold())

        qty_raw = comp.get("quantity", 1)
        quantity = int(qty_raw) if isinstance(qty_raw, int) and qty_raw >= 1 else 1

        raw_feats = comp.get("features")
        if not isinstance(raw_feats, list) or not raw_feats:
            raise ValueError(f"Komponen '{doc_name}' wajib memiliki minimal 1 fitur pada `features`.")

        seen_node_ids: set[str] = set()
        nodes = [
            validate_and_normalize_node(f_node, f_i, seen_node_ids)
            for f_i, f_node in enumerate(raw_feats, start=1)
        ]

        # Normalize explicit component-level appearances
        comp_appearances: list[dict[str, Any]] = []
        for app in comp.get("appearances") or []:
            if isinstance(app, dict) and app.get("color_rgb") is not None:
                comp_appearances.append(
                    {
                        "target": str(app.get("target") or "@part").strip(),
                        "color_rgb": _clean_rgb(app.get("color_rgb")),
                        "transparency": max(0.0, min(0.95, float(app.get("transparency") or 0.0)))
                        if _is_num(app.get("transparency"))
                        else 0.0,
                    }
                )

        env_raw = comp.get("envelope_mm") or (raw.get("overall_envelope_mm") if len(raw_components) == 1 else None)
        envelope_mm: dict[str, float] | None = None
        if isinstance(env_raw, dict):
            ex = env_raw.get("x", env_raw.get("length"))
            ey = env_raw.get("y", env_raw.get("height"))
            ez = env_raw.get("z", env_raw.get("width"))
            if _is_num(ex) and _is_num(ey) and _is_num(ez) and float(ex) > 0 and float(ey) > 0 and float(ez) > 0:
                envelope_mm = {"x": float(ex), "y": float(ey), "z": float(ez)}

        material = str(comp["material"]).strip() if isinstance(comp.get("material"), str) and comp["material"].strip() else None

        normalized_components.append(
            {
                "doc_name": doc_name,
                "quantity": quantity,
                "features": nodes,
                "appearances": comp_appearances,
                "material": material,
                "envelope_mm": envelope_mm,
            }
        )

    assembly_spec: dict[str, Any] | None = None
    if mode == "assembly":
        raw_asm = raw.get("assembly") if isinstance(raw.get("assembly"), dict) else {}
        asm_name = sanitize_identifier(raw_asm.get("doc_name") or raw_asm.get("name") or f"{sanitize_identifier(title, 'Rakitan')}_Asm", "Rakitan_Utama")
        mates = [m for m in (raw_asm.get("mates") or []) if isinstance(m, dict)]
        transforms = [t for t in (raw_asm.get("placements") or []) if isinstance(t, dict)]
        assembly_spec = {
            "doc_name": asm_name,
            "mates": mates,
            "placements": transforms,
        }

    return {
        "title": title,
        "summary": summary,
        "mode": mode,
        "units": "mmgs",
        "assumptions": assumptions,
        "components": normalized_components,
        "assembly": assembly_spec,
    }


SIGER_DSL_TOOL_SPEC: dict[str, Any] = {
    "name": "synthesize_siger_program",
    "description": (
        "Sintesis 1 program CAD parametrik lengkap (SIGER-DSL) untuk dieksekusi langsung menjadi Feature Tree native "
        "SOLIDWORKS (.SLDPRT / .SLDASM) beserta pewarnaan, rebuild, verifikasi matematis, dan autosave otomatis."
    ),
    "parameters": {
        "type": "object",
        "required": ["title", "summary", "mode", "assumptions", "components"],
        "properties": {
            "title": {"type": "string", "description": "Judul singkat model dalam Bahasa Indonesia."},
            "summary": {
                "type": "string",
                "description": (
                    "Penjelasan ringkas dan jelas dalam Bahasa Indonesia mengenai bentuk model, proporsi dimensi utama (mm), "
                    "fitur fungsional yang dibuat, dan pembagian warna/komponen untuk ditampilkan langsung kepada pengguna."
                ),
            },
            "mode": {
                "type": "string",
                "enum": list(SUPPORTED_MODES),
                "description": (
                    "'unified' untuk 1 solid body menyatu; 'multibody' untuk produk terintegrasi beberapa bagian/warna dalam "
                    "1 file .SLDPRT (mangkok+kaki, botol+tutup, mouse+scroll wheel); 'assembly' HANYA bila diminta rakitan .SLDASM multi-file."
                ),
            },
            "assumptions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Daftar asumsi dimensi/teknis yang digunakan bila tidak disebutkan pengguna.",
            },
            "overall_envelope_mm": {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "z": {"type": "number"},
                },
                "description": "Perkiraan ukuran bounding box keseluruhan dalam mm (X lebar, Y tinggi vertikal, Z kedalaman).",
            },
            "components": {
                "type": "array",
                "description": "Daftar komponen .SLDPRT (1 elemen untuk unified/multibody; >1 elemen untuk assembly).",
                "items": {
                    "type": "object",
                    "required": ["doc_name", "features"],
                    "properties": {
                        "doc_name": {"type": "string", "description": "Nama dokumen Part unik (mis. 'Mangkok_Keramik')."},
                        "quantity": {"type": "integer", "description": "Jumlah instance pada assembly (default 1)."},
                        "material": {
                            "type": "string",
                            "description": "Kosongkan kecuali pengguna meminta material fisik spesifik (mis. 'AISI 304').",
                        },
                        "envelope_mm": {
                            "type": "object",
                            "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "z": {"type": "number"}},
                        },
                        "features": {
                            "type": "array",
                            "description": "Urutan node fitur parametrik dari induk ke anak.",
                            "items": {
                                "type": "object",
                                "required": ["id", "op", "label", "params"],
                                "properties": {
                                    "id": {"type": "string", "description": "ID simbolik unik fitur (mis. 'badan_utama', 'kaki_cincin')."},
                                    "op": {"type": "string", "enum": list(SUPPORTED_OPERATIONS)},
                                    "label": {"type": "string", "description": "Judul tahap untuk UI Task Progress Bahasa Indonesia."},
                                    "merge": {
                                        "type": "boolean",
                                        "description": "Set false bila ingin membentuk solid body terpisah (multibody).",
                                    },
                                    "color_rgb": {
                                        "type": "array",
                                        "items": {"type": "integer"},
                                        "description": "Warna RGB [R, G, B] (0-255) otomatis dipasang ke body hasil fitur ini.",
                                    },
                                    "transparency": {"type": "number", "description": "Transparansi 0.0 (solid) s/d 0.85 (kaca/bening)."},
                                    "params": {
                                        "type": "object",
                                        "description": "Parameter geometri sesuai jenis `op` (satuan mm dan derajat).",
                                    },
                                },
                            },
                        },
                        "appearances": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["target", "color_rgb"],
                                "properties": {
                                    "target": {
                                        "type": "string",
                                        "description": "Referensi simbolik '@<feature_id>.body' atau '@part'.",
                                    },
                                    "color_rgb": {"type": "array", "items": {"type": "integer"}},
                                    "transparency": {"type": "number"},
                                },
                            },
                        },
                    },
                },
            },
            "assembly": {
                "type": "object",
                "description": "Spesifikasi perakitan .SLDASM (hanya diisi bila mode='assembly').",
                "properties": {
                    "doc_name": {"type": "string"},
                    "placements": {"type": "array", "items": {"type": "object"}},
                    "mates": {"type": "array", "items": {"type": "object"}},
                },
            },
        },
    },
}


SIGER_DSL_PATCH_TOOL_SPEC: dict[str, Any] = {
    "name": "patch_siger_feature_node",
    "description": (
        "Locate-then-Infill Surgical Patch: perbaiki HANYA node fitur yang gagal dieksekusi di SOLIDWORKS "
        "tanpa mengulang fitur sebelumnya yang sudah berhasil."
    ),
    "parameters": {
        "type": "object",
        "required": ["failed_node_id", "replacement_nodes", "reason"],
        "properties": {
            "failed_node_id": {"type": "string", "description": "ID node fitur yang diganti."},
            "reason": {"type": "string", "description": "Alasan singkat koreksi geometri."},
            "replacement_nodes": {
                "type": "array",
                "description": "1 atau 2 node pengganti yang valid (atau array kosong bila fitur opsional yang tidak muat dihapus).",
                "items": {
                    "type": "object",
                    "required": ["id", "op", "label", "params"],
                    "properties": {
                        "id": {"type": "string"},
                        "op": {"type": "string", "enum": list(SUPPORTED_OPERATIONS)},
                        "label": {"type": "string"},
                        "merge": {"type": "boolean"},
                        "color_rgb": {"type": "array", "items": {"type": "integer"}},
                        "transparency": {"type": "number"},
                        "params": {"type": "object"},
                    },
                },
            },
        },
    },
}


# Mechanical drawing synthesis gets a concrete vocabulary instead of a free-form params object.
TECHNICAL_DSL_TOOL_SPEC = copy.deepcopy(SIGER_DSL_TOOL_SPEC)
_pair = {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}
_entity = {"type": "object", "required": ["kind"], "properties": {
    "kind": {"type": "string", "enum": ["line", "centerline", "arc", "circle", "rectangle", "polyline", "slot", "spline", "polygon", "ellipse"]},
    **{k: _pair for k in ("from", "to", "center", "start", "mid", "end")},
    "points": {"type": "array", "items": _pair}, "corners": {"type": "array", "items": _pair},
    "closed": {"type": "boolean"}, "sides": {"type": "integer"},
    **{k: {"type": "number"} for k in ("diameterMm", "radiusMm", "widthMm", "heightMm", "startDeg", "endDeg", "majorMm", "minorMm")}}}
_vec3 = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
_params = TECHNICAL_DSL_TOOL_SPEC["parameters"]["properties"]["components"]["items"]["properties"]["features"]["items"]["properties"]["params"]
_params["properties"] = {
    **{k: {"type": "number"} for k in ("width_mm", "depth_2d_mm", "thickness_mm", "depth_mm", "offset_plane_mm",
        "base_v_mm", "bottom_v_mm", "top_v_mm", "center_u_mm", "top_corner_radius_mm", "hole_diameter_mm", "hole_center_u_mm",
        "hole_center_v_mm", "root_fillet_radius_mm", "root_profile_radius_mm", "diameter_mm", "radius_mm", "face_elevation_mm", "count",
        "outer_radius_mm", "outer_diameter_mm", "inner_radius_mm", "inner_diameter_mm", "bore_diameter_mm", "center_bore_diameter_mm", "corner_radius_mm",
        "height_mm", "base_y_mm", "center_x_mm", "center_z_mm",
        "toe_u_mm", "wall_u_mm", "toe_z_mm", "wall_z_mm", "angle_deg", "front_corner_radius_mm",
        "base_width_mm", "base_u1_mm", "base_u2_mm", "center_v_mm", "cbore_diameter_mm", "cbore_depth_mm",
        "distance_mm", "pcd_mm", "start_angle_deg", "total_angle_deg", "spacing_mm",
        "start_u_mm", "width_u_mm", "start_v_mm", "height_v_mm", "u1_mm", "u2_mm", "v1_mm", "v2_mm",
        "slot_width_mm", "slot_depth_mm", "slot_height_mm", "total_depth_v_mm",
        "cut_depth_mm", "open_edge_v_mm", "center_depth_v_mm", "depth_v_mm", "thin_wall_mm", "wall_mm", "start_offset_mm", "length_mm", "axis_y_mm", "center_y_mm")},
    "hole_type": {"type": "string", "enum": ["drill", "counterbore", "countersink", "tapped"]},
    "shape": {"type": "string", "enum": ["rectangle", "rounded_rectangle", "circle", "slot"]},
    "open_side": {"type": "string", "enum": ["+v", "-v"]},
    "axis_direction": {"type": "string", "enum": ["x", "y", "+x", "-x", "+y", "-y"]},
    "rotation_axis": {"type": "string", "enum": ["x", "y", "z", "+x", "+y", "+z", "-x", "-y", "-z"]},
    "size": {"type": "string"},
    "method": {"type": "string", "enum": ["cut", "extrude"]},
    **{k: {"type": "string"} for k in ("plane", "on")},
    "normal_axis": {"type": "string", "enum": ["auto", "x", "y", "z", "-x", "-y", "-z"]},
    "mid_plane": {"type": "boolean"}, "reverse": {"type": "boolean"}, "equal_spacing": {"type": "boolean"}, "cut": {"type": "boolean"},
    "direction": {"type": "string", "enum": ["auto", "normal", "reverse", "+x", "-x", "+y", "-y", "+z", "-z"]},
    "end": {"type": "string", "enum": ["blind", "mid_plane", "through_all", "through_all_both"]},
    "layout": {"type": "string", "enum": ["points", "pcd", "grid"]},
    "features": {"type": "array", "items": {"type": "string"}},
    "axis": {"type": "object"},
    "segments": {"type": "array", "items": {"type": "object", "required": ["diameter_mm", "length_mm"],
        "properties": {"diameter_mm": {"type": "number"}, "length_mm": {"type": "number"}}}},
    "plane_origin_3d": _vec3, "plane_normal_3d": _vec3, "plane_u_axis_3d": _vec3, "plane_v_axis_3d": _vec3,
    "points_3d": {"type": "array", "items": _vec3},
    "points": {"type": "array", "items": _pair}, "outer_points": {"type": "array", "items": _pair}, "profile_points": {"type": "array", "items": _pair}, "path_points": {"type": "array", "items": _pair},
    "entities": {"type": "array", "items": _entity}, "path_entities": {"type": "array", "items": _entity},
    "stations": {"type": "array", "items": {"type": "object"}},
    "center": _pair, "centers": {"type": "array", "items": _pair},
    "edge": {"type": "object", "properties": {"type": {"type": "string", "enum": ["edge"]}, "at": _vec3}},
    "edges": {"type": "array", "items": {"type": "object", "properties": {
        "type": {"type": "string", "enum": ["edge"]},
        "at": _vec3}}},
}
