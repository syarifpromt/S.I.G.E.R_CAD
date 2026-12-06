"""JSON Feature Plan: validated before geometry, then executed one step per cycle."""
from __future__ import annotations

import copy
import math
import re
from typing import Any

from cad_state import is_geometry_tool
from model_quality import evaluate_plan_richness
from vision_pipeline import validate_plan_against_locked_table

MAX_PLAN_FEATURES = 64

OPERATION_TOOLS: dict[str, frozenset[str]] = {
    "extrude": frozenset({"feature_extrude"}),
    "cut_extrude": frozenset({"feature_extrude"}),
    "revolve": frozenset({"feature_revolve"}),
    "cut_revolve": frozenset({"feature_revolve"}),
    "hole": frozenset({"feature_hole", "feature_extrude"}),
    "fillet": frozenset({"feature_fillet"}),
    "chamfer": frozenset({"feature_chamfer"}),
    "shell": frozenset({"feature_shell"}),
    "pattern_linear": frozenset({"feature_pattern_linear"}),
    "pattern_circular": frozenset({"feature_pattern_circular"}),
    "pattern_other": frozenset({"feature_pattern_curve", "feature_pattern_fill"}),
    "mirror": frozenset({"feature_mirror"}),
    "thread": frozenset({"feature_thread", "feature_thread_cosmetic"}),
    "sweep": frozenset({"feature_sweep"}),
    "loft": frozenset({"feature_loft"}),
    "rib": frozenset({"feature_rib"}),
    "draft": frozenset({"feature_draft"}),
    "deform": frozenset({"feature_deform"}),
    "helix": frozenset({"feature_helix"}),
    "split_line": frozenset({"feature_split_line"}),
    "sheet_metal": frozenset({"sheetmetal_base_flange", "sheetmetal_edge_flange", "sheetmetal_miter_flange",
                              "sheetmetal_hem", "sheetmetal_bend"}),
    "weldment": frozenset({"weldment_member", "weldment_finish"}),
    "body": frozenset({"body_combine", "body_split", "body_move", "body_delete", "face_edit", "part_derive"}),
    "surface": frozenset({"surface_extrude", "surface_revolve", "surface_planar", "surface_offset", "surface_knit",
                          "surface_thicken", "surface_fill", "surface_trim"}),
    "other": frozenset(),  # any plan-feature tool, used sparingly for unsupported families
}
OPERATIONS = tuple(OPERATION_TOOLS)
BASE_OPERATIONS = frozenset({"extrude", "revolve", "sweep", "loft", "sheet_metal", "weldment", "surface", "other"})
ADDITIVE_OPERATIONS = BASE_OPERATIONS | {"rib"}
SKETCH_OPERATIONS = frozenset({"extrude", "cut_extrude", "revolve", "cut_revolve", "sweep", "loft", "rib",
                               "hole", "deform", "split_line", "sheet_metal", "surface", "other"})
REFERENCE_KINDS = ("plane", "face", "edge", "axis", "feature", "sketch")
OPERATION_REFERENCES = {
    "extrude": {"plane", "face", "sketch"}, "cut_extrude": {"plane", "face", "sketch"},
    "revolve": {"plane", "face", "sketch"}, "cut_revolve": {"plane", "face", "sketch"},
    "hole": {"face", "plane"}, "fillet": {"edge", "face", "feature"}, "chamfer": {"edge", "face", "feature"},
    "draft": {"face", "feature", "plane"}, "shell": {"face", "feature"},
    "pattern_linear": {"feature", "edge", "axis"}, "pattern_circular": {"feature", "axis", "edge"},
    "mirror": {"plane", "face"}, "thread": {"face", "edge"},
    "loft": {"sketch", "plane", "face"}, "sweep": {"sketch", "edge", "axis", "feature", "plane"},
    "deform": {"face", "feature", "sketch"}, "rib": {"plane", "face", "sketch"},
    "split_line": {"face", "sketch", "plane"},
}
REQUIRED_DIMENSIONS = {
    "extrude": ("depthMm",), "hole": ("diameterMm",), "fillet": ("radiusMm",), "shell": ("thicknessMm",),
    "pattern_linear": ("count", "spacingMm"), "pattern_circular": ("count",),
    "thread": ("diameterMm", "pitchMm", "lengthMm"),
}
PROFILE_KEYS = ("widthMm", "heightMm", "lengthMm", "diameterMm", "radiusMm", "outerDiameterMm", "innerDiameterMm")
# Plan dimension names that are checked against identically named tool args.
CHECKED_ARGUMENTS = ("depthMm", "radiusMm", "diameterMm", "thicknessMm", "distanceMm", "angleDeg", "count",
                     "spacingMm", "pitchMm")
_THROUGH = re.compile(r"\b(?:through|tembus|thru|through_all)\b", re.I)
_FIX_NAME_RE = re.compile(r"Fix_[A-Za-z0-9_]+_Axis[XYZ]$")
_AXIS_DEFAULT_PLANE = {"x": "right", "y": "top", "z": "front"}
_SKETCH_CONSUMER_TOOLS = frozenset({
    "feature_extrude", "feature_revolve", "feature_sweep", "feature_loft", "feature_rib",
    "sheetmetal_base_flange", "surface_extrude", "surface_revolve",
})
_TOPOLOGY_SELECTOR_KEYS: dict[str, tuple[str, ...]] = {
    "feature_fillet": ("edges", "faces", "faces2", "centerFaces"),
    "feature_chamfer": ("edges", "faces"),
    "feature_shell": ("removeFaces",),
    "feature_draft": ("faces",),
    "feature_thread": ("edge", "face", "edges", "faces"),
}

FEATURE_PLAN_SPEC = {
    "name": "submit_feature_plan",
    "description": (
        "WAJIB sebelum tool pembuat geometri (sketch_start, feature_*, body_*, sheetmetal_*). Kirim rencana fitur "
        "terstruktur berurutan induk→turunan: step, id unik, component (nama dokumen part), operation, parent (id fitur "
        "induk / null untuk base), reference (plane/face/edge/axis/feature acuan), dimensions (target angka dalam mm/deg/count) "
        "dan description. Sistem memvalidasi skema & logika ukuran, lalu mengeksekusi SATU tahap per siklus. "
        "Untuk model yang sudah ada, isi existing_features dan gunakan namanya sebagai parent."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "features": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "step": {"type": "integer"},
                        "id": {"type": "string"},
                        "component": {"type": "string"},
                        "operation": {"type": "string", "enum": list(OPERATIONS)},
                        "parent": {"type": ["string", "null"]},
                        "reference": {
                            "type": "object",
                            "properties": {"kind": {"type": "string", "enum": list(REFERENCE_KINDS)},
                                           "name": {"type": "string"}},
                            "required": ["kind", "name"],
                        },
                        "dimensions": {"type": "object", "additionalProperties": {"type": "number"}},
                        "dimension_refs": {"type": "object", "additionalProperties": {"type": "string"}},
                        "description": {"type": "string"},
                    },
                    "required": ["step", "id", "component", "operation", "parent", "reference", "dimensions", "description"],
                },
            },
            "existing_features": {"type": "array", "items": {"type": "string"}},
            "assumptions": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["features", "assumptions"],
    },
}


def is_plan_feature_tool(name: str) -> bool:
    """Geometry tools governed by plan steps; reference geometry is auxiliary."""
    name = (name or "").lower()
    return is_geometry_tool(name) and not name.startswith("ref_")


def _finite(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _size_values(dimensions: dict[str, Any]) -> list[float]:
    return [float(v) for k, v in dimensions.items() if k.endswith("Mm") and _finite(v) and v > 0]


def validate_feature_plan(raw: Any, *, richness_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate schema, parent/child order and dimensional logic. Raises ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("Rencana fitur harus berupa objek JSON.")
    features = raw.get("features")
    if not isinstance(features, list) or not 1 <= len(features) <= MAX_PLAN_FEATURES:
        raise ValueError(f"features harus berisi 1–{MAX_PLAN_FEATURES} tahap fitur.")
    existing = raw.get("existing_features", [])
    if not isinstance(existing, list) or not all(isinstance(item, str) and item.strip() for item in existing):
        raise ValueError("existing_features harus berupa daftar nama fitur yang sudah ada di model.")
    existing_names = {item.strip() for item in existing}
    assumptions = raw.get("assumptions", [])
    if not isinstance(assumptions, list) or not all(isinstance(item, str) for item in assumptions):
        raise ValueError("assumptions harus berupa daftar teks.")

    normalized: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    previous_step = 0
    finished_components: list[str] = []
    component_has_base: dict[str, bool] = {}
    for index, item in enumerate(features, 1):
        where = f"Tahap #{index}"
        if not isinstance(item, dict):
            raise ValueError(f"{where}: setiap tahap harus berupa objek.")
        step, ident, component = item.get("step"), item.get("id"), item.get("component")
        operation, parent = item.get("operation"), item.get("parent")
        reference, dimensions = item.get("reference"), item.get("dimensions")
        description = item.get("description")
        if type(step) is not int or step <= previous_step:
            raise ValueError(f"{where}: step harus bilangan bulat positif, unik dan meningkat.")
        previous_step = step
        if not isinstance(ident, str) or not ident.strip() or ident.strip() in by_id or ident.strip() in existing_names:
            raise ValueError(f"{where}: id fitur wajib unik dan tidak boleh sama dengan existing_features.")
        ident = ident.strip()
        if not isinstance(component, str) or not component.strip():
            raise ValueError(f"{where} ({ident}): component (nama dokumen part) wajib diisi.")
        component = component.strip()
        if operation not in OPERATION_TOOLS:
            raise ValueError(f"{where} ({ident}): operation harus salah satu dari {', '.join(OPERATIONS)}.")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"{where} ({ident}): description wajib menjelaskan bentuk fitur.")
        if (not isinstance(reference, dict) or reference.get("kind") not in REFERENCE_KINDS
                or not isinstance(reference.get("name"), str) or not reference["name"].strip()):
            raise ValueError(f"{where} ({ident}): reference wajib berisi kind ({'/'.join(REFERENCE_KINDS)}) dan name.")
        allowed_refs = OPERATION_REFERENCES.get(operation)
        if allowed_refs and reference["kind"] not in allowed_refs:
            raise ValueError(f"{where} ({ident}): operation {operation} harus mengacu ke {'/'.join(sorted(allowed_refs))}, "
                             f"bukan {reference['kind']}.")
        if not isinstance(dimensions, dict):
            raise ValueError(f"{where} ({ident}): dimensions harus objek angka.")
        for key, value in dimensions.items():
            if not _finite(value):
                raise ValueError(f"{where} ({ident}): dimensi {key} harus angka finite, bukan teks/objek.")
            if key.endswith("Mm") and value <= 0:
                raise ValueError(f"{where} ({ident}): dimensi {key}={value} harus > 0 mm.")
            if key.endswith("Deg") and not 0 < value <= 360:
                raise ValueError(f"{where} ({ident}): sudut {key}={value} harus di rentang 0–360°.")
            if key == "count" and (type(value) is not int and not float(value).is_integer() or value < 1):
                raise ValueError(f"{where} ({ident}): count harus bilangan bulat ≥ 1.")
        missing = [key for key in REQUIRED_DIMENSIONS.get(operation, ()) if key not in dimensions]
        if operation == "fillet" and "radiusMm" in missing:
            is_variable_or_full_round = (
                bool(re.search(r"\b(?:full[_\s-]?round|variable)\b", description, re.I))
                or bool({"radiusStartMm", "radiusEndMm", "minRadiusMm", "maxRadiusMm"} & dimensions.keys())
            )
            if is_variable_or_full_round:
                missing.remove("radiusMm")
        if operation == "cut_extrude" and "depthMm" not in dimensions and not _THROUGH.search(description):
            missing.append("depthMm (atau nyatakan through/tembus pada description)")
        if operation == "chamfer" and not ({"distanceMm", "lengthMm"} & dimensions.keys()):
            missing.append("distanceMm")
        if operation in {"extrude", "cut_extrude", "revolve", "cut_revolve"} and not (set(PROFILE_KEYS) & dimensions.keys()):
            missing.append("dimensi profil sketch (widthMm/heightMm/diameterMm/radiusMm/lengthMm)")
        if missing:
            raise ValueError(f"{where} ({ident}): target dimensi untuk {operation} belum lengkap: {', '.join(missing)}.")

        # Parent-child topology and component ordering.
        if component in finished_components:
            raise ValueError(f"{where} ({ident}): selesaikan seluruh fitur komponen {component} secara berurutan; "
                             "jangan kembali ke komponen yang sudah ditinggalkan.")
        if normalized and normalized[-1]["component"] != component:
            finished_components.append(normalized[-1]["component"])
        parent_node = None
        if parent is not None:
            if not isinstance(parent, str) or not parent.strip():
                raise ValueError(f"{where} ({ident}): parent harus id fitur atau null.")
            parent = parent.strip()
            if parent in by_id:
                parent_node = by_id[parent]
                if parent_node["component"] != component:
                    raise ValueError(f"{where} ({ident}): parent {parent} berada di komponen lain.")
            elif parent not in existing_names:
                raise ValueError(f"{where} ({ident}): parent {parent} harus dibuat lebih dahulu (tahap sebelumnya) "
                                 "atau terdaftar di existing_features.")
        has_base = component_has_base.get(component, False) or (parent is not None and parent in existing_names)
        if not has_base:
            if operation not in BASE_OPERATIONS:
                raise ValueError(f"{where} ({ident}): fitur pertama komponen {component} harus fitur dasar additive "
                                 f"(extrude/revolve/sweep/loft), bukan {operation}.")
            if parent is not None and parent not in existing_names:
                raise ValueError(f"{where} ({ident}): fitur dasar tidak boleh memiliki parent.")
        elif parent is None and not (operation in ADDITIVE_OPERATIONS and reference["kind"] == "plane"):
            raise ValueError(f"{where} ({ident}): operation {operation} memerlukan parent (fitur induk) karena "
                             "bergantung pada solid yang sudah ada.")
        component_has_base[component] = True

        # Dimensional logic against the parent feature.
        parent_sizes = _size_values(parent_node["dimensions"]) if parent_node else []
        if parent_sizes:
            smallest, largest = min(parent_sizes), max(parent_sizes)
            radius = dimensions.get("radiusMm")
            if operation == "fillet" and _finite(radius) and radius >= smallest:
                raise ValueError(f"{where} ({ident}): radius fillet {radius:g} mm tidak muat pada induk "
                                 f"{parent_node['id']} (ukuran terkecil {smallest:g} mm).")
            distance = dimensions.get("distanceMm", dimensions.get("lengthMm"))
            if operation == "chamfer" and _finite(distance) and distance >= smallest:
                raise ValueError(f"{where} ({ident}): chamfer {distance:g} mm melebihi ukuran terkecil induk {smallest:g} mm.")
            thickness = dimensions.get("thicknessMm")
            if operation == "shell" and _finite(thickness) and thickness * 2 >= smallest:
                raise ValueError(f"{where} ({ident}): tebal shell {thickness:g} mm terlalu besar untuk induk ({smallest:g} mm).")
            if operation in {"hole", "cut_revolve"}:
                for key in ("diameterMm", "widthMm", "heightMm"):
                    value = dimensions.get(key)
                    if _finite(value) and value >= largest:
                        raise ValueError(f"{where} ({ident}): potongan {key}={value:g} mm sama/lebih besar dari induk "
                                         f"{parent_node['id']} ({largest:g} mm); potongan akan menghapus seluruh solid.")
            elif operation == "cut_extrude":
                diam = dimensions.get("diameterMm")
                if _finite(diam) and diam >= largest:
                    raise ValueError(f"{where} ({ident}): potongan diameterMm={diam:g} mm sama/lebih besar dari induk "
                                     f"{parent_node['id']} ({largest:g} mm); potongan akan menghapus seluruh solid.")
                cut_w, cut_h = dimensions.get("widthMm"), dimensions.get("heightMm")
                if _finite(cut_w) and _finite(cut_h) and cut_w >= largest and cut_h >= largest:
                    raise ValueError(f"{where} ({ident}): potongan widthMm={cut_w:g} × heightMm={cut_h:g} mm sama/lebih besar dari induk "
                                     f"{parent_node['id']} ({largest:g} mm); potongan akan menghapus seluruh solid.")
        if operation in {"pattern_linear", "pattern_circular"} and dimensions.get("count", 0) < 2:
            raise ValueError(f"{where} ({ident}): pola memerlukan count ≥ 2.")
        if operation == "thread" and dimensions.get("pitchMm", 0) >= dimensions.get("diameterMm", 0):
            raise ValueError(f"{where} ({ident}): pitch ulir harus lebih kecil dari diameter nominal.")

        dim_refs = item.get("dimension_refs")
        if dim_refs is not None and (not isinstance(dim_refs, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in dim_refs.items())):
            raise ValueError(f"{where} ({ident}): dimension_refs harus objek pasangan parameter -> ID dimensi terkunci.")
        node = {"step": step, "id": ident, "component": component, "operation": operation, "parent": parent,
                "reference": {"kind": reference["kind"], "name": reference["name"].strip()},
                "dimensions": copy.deepcopy(dimensions), "description": description.strip(), "status": "pending"}
        if isinstance(dim_refs, dict) and dim_refs:
            node["dimension_refs"] = dict(dim_refs)
        normalized.append(node)
        by_id[ident] = node
    result = {"features": normalized, "existing_features": sorted(existing_names), "assumptions": list(assumptions)}
    if isinstance(richness_context, dict) and richness_context.get("archetype"):
        richness_error = evaluate_plan_richness(
            result,
            archetype=str(richness_context["archetype"]),
            prompt=str(richness_context.get("prompt") or ""),
            component_analysis=richness_context.get("component_analysis"),
        )
        if richness_error:
            raise ValueError(richness_error)
    return result


def feature_plan_from_blueprint(blueprint: dict[str, Any]) -> dict[str, Any]:
    """Deterministically compile a validated spatial blueprint into a FeaturePlanExecutor plan (id == cad_name)."""
    if not isinstance(blueprint, dict):
        return {"features": [], "existing_features": [], "assumptions": [], "seeded_from_blueprint": True}
    raw_seq = blueprint.get("feature_sequence") or []
    default_comp = str(blueprint.get("part_name") or "Part1").strip() or "Part1"
    assumptions = [str(a).strip() for a in (blueprint.get("assumptions") or []) if str(a).strip()]
    paired_names = {
        str(name).strip()
        for layout in (blueprint.get("paired_layouts") or [])
        if isinstance(layout, dict)
        for name in (layout.get("feature_names") or [])
        if str(name).strip()
    }
    nodes: list[dict[str, Any]] = []
    last_by_comp: dict[str, str] = {}
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_seq, 1):
        if not isinstance(item, dict):
            continue
        base_id = str(item.get("cad_name") or f"Step_{idx}").strip() or f"Step_{idx}"
        ident = base_id if base_id not in seen_ids else f"{base_id}_{idx}"
        seen_ids.add(ident)
        comp = str(item.get("component") or default_comp).strip() or default_comp
        parent = last_by_comp.get(comp)
        desc = str(item.get("feature") or ident).strip()
        op_type = str(item.get("operation_type") or "extrude").strip().lower()
        t_spec = item.get("thread") if isinstance(item.get("thread"), dict) and item["thread"].get("modelled") is not False else None
        if t_spec and re.search(r"\bM\s*\d+", str(t_spec.get("size") or ""), re.I):
            operation = "thread"
        elif op_type in OPERATION_TOOLS:
            operation = op_type
        else:
            operation = "other"

        axis = str(item.get("axis") or "none").strip().lower()
        plane_name = _AXIS_DEFAULT_PLANE.get(axis)
        ref_mode = str(item.get("reference_mode") or "").strip().lower()
        start_coord = item.get("start_coord_mm")
        has_start_coord = _finite(start_coord)
        extrude_dir = str(item.get("extrude_direction") or "").strip().lower()
        if operation == "thread":
            reference = {"kind": "face", "name": f"{parent or ident}_cylindrical_face"}
        elif plane_name and has_start_coord and (ref_mode in {"parent_face", "offset_plane"} or abs(float(start_coord)) > 1e-4):
            ref_kind = "face" if ref_mode == "parent_face" else "plane"
            reference = {"kind": ref_kind, "name": f"{parent or plane_name}_at_{axis.upper()}={float(start_coord):g}mm"}
        elif plane_name:
            reference = {"kind": "plane", "name": plane_name}
        else:
            reference = {"kind": "feature" if parent else "plane", "name": parent or "front"}

        raw_dims = item.get("key_dimensions") if isinstance(item.get("key_dimensions"), dict) else {}
        dims: dict[str, float | int] = {}
        for k, v in raw_dims.items():
            if _finite(v):
                dims[k] = v
        if ident in paired_names and operation == "extrude" and _finite(raw_dims.get("localThicknessMm")):
            dims.setdefault("depthMm", float(raw_dims["localThicknessMm"]))

        node_entry: dict[str, Any] = {
            "step": idx,
            "id": ident,
            "component": comp,
            "operation": operation,
            "parent": parent,
            "reference": reference,
            "dimensions": dims,
            "description": desc,
            "status": "pending",
            "allow_symmetric_pair": ident in paired_names,
        }
        if axis in {"x", "y", "z"}:
            node_entry["axis"] = axis
        if has_start_coord:
            node_entry["start_coord_mm"] = float(start_coord)
        if ref_mode in {"datum_plane", "parent_face", "offset_plane"}:
            node_entry["reference_mode"] = ref_mode
        if extrude_dir and extrude_dir != "none":
            node_entry["extrude_direction"] = extrude_dir
        nodes.append(node_entry)
        last_by_comp[comp] = ident

    return {
        "features": nodes,
        "existing_features": [],
        "assumptions": assumptions,
        "seeded_from_blueprint": True,
    }


class FeaturePlanExecutor:
    """Cursor over a validated plan; authorises one plan step per LLM cycle."""

    def __init__(self, locked_table: dict[str, Any] | None = None) -> None:
        self.plan: dict[str, Any] | None = None
        self.index = 0
        self.cycle: int | None = None
        self.completed_cycle: int | None = None
        self.locked_table: dict[str, Any] | None = locked_table
        self.richness_context: dict[str, Any] | None = None
        self.allow_post_plan_finishing: bool = False
        self.visual_revision_active: bool = False

    def set_locked_table(self, locked_table: dict[str, Any] | None) -> None:
        self.locked_table = locked_table

    def set_richness_context(self, context: dict[str, Any] | None) -> None:
        self.richness_context = dict(context) if isinstance(context, dict) else None

    def accept(self, raw: Any) -> dict[str, Any]:
        validated = validate_feature_plan(raw, richness_context=self.richness_context)
        if self.locked_table:
            validate_plan_against_locked_table(validated, self.locked_table)
        self.plan = validated
        self.index = 0
        self.completed_cycle = None
        if self.plan["features"]:
            self.plan["features"][0]["status"] = "in_progress"
        return self.plan

    def seed_from_blueprint(self, blueprint: dict[str, Any]) -> dict[str, Any] | None:
        """Auto-seed plan cursor from an already-validated spatial blueprint so id == cad_name."""
        compiled = feature_plan_from_blueprint(blueprint)
        if not compiled.get("features"):
            return None
        self.plan = compiled
        self.index = 0
        self.completed_cycle = None
        self.plan["features"][0]["status"] = "in_progress"
        return self.plan

    def _prev_step(self) -> dict[str, Any] | None:
        if not self.plan or self.index <= 0 or self.index - 1 >= len(self.plan["features"]):
            return None
        return self.plan["features"][self.index - 1]

    def _is_auxiliary_or_twin(self, tool: str, args: dict[str, Any]) -> bool:
        """True for Fix_* corrections, visual revisions, post-plan finishing, or blueprint blends."""
        if not self.plan:
            return False
        feat_name = str(args.get("name") or "").strip()
        if feat_name and _FIX_NAME_RE.fullmatch(feat_name):
            return True
        if self.visual_revision_active:
            return True
        if self.allow_post_plan_finishing and self.active is None:
            if tool in {"feature_fillet", "feature_chamfer", "feature_deform", "feature_mirror"}:
                return True
        prev = self._prev_step()
        if prev and prev.get("allow_symmetric_pair"):
            if tool == "feature_mirror":
                return True
            if feat_name and feat_name.startswith(prev["id"] + "_"):
                return True
        if self.plan.get("seeded_from_blueprint"):
            active = self.active
            if tool in {"feature_mirror", "feature_fillet", "feature_chamfer"} and (
                active is None or active["operation"] not in {"mirror", "fillet", "chamfer"}
            ):
                return True
        return False

    def _matching_seeded_future_index(self, tool: str, args: dict[str, Any]) -> int | None:
        """On blueprint-seeded plans, align cursor if LLM explicitly names a later step on the same part."""
        if not self.plan or not self.plan.get("seeded_from_blueprint"):
            return None
        feat_name = str(args.get("name") or "").strip()
        if not feat_name:
            return None
        cur_comp = self.active["component"] if self.active else None
        for idx in range(self.index + 1, len(self.plan["features"])):
            cand = self.plan["features"][idx]
            if cur_comp and cand["component"] != cur_comp:
                break
            if feat_name == cand["id"] or feat_name.startswith(cand["id"] + "_"):
                expected = OPERATION_TOOLS[cand["operation"]]
                if not expected or tool in expected:
                    return idx
        return None

    @property
    def active(self) -> dict[str, Any] | None:
        if not self.plan or self.index >= len(self.plan["features"]):
            return None
        return self.plan["features"][self.index]

    @property
    def complete(self) -> bool:
        return bool(self.plan) and self.active is None

    def begin_cycle(self, cycle: int) -> None:
        self.cycle = cycle

    def _micro_loop_block(self) -> str | None:
        if self.completed_cycle is not None and self.completed_cycle == self.cycle:
            done = self.plan["features"][self.index - 1]
            nxt = self.active
            return (f"Micro-loop: tahap #{done['step']} '{done['id']}' sudah selesai pada siklus ini. Periksa hasilnya "
                    + (f"lalu kerjakan tahap #{nxt['step']} '{nxt['id']}' ({nxt['operation']}) pada respons berikutnya."
                       if nxt else "lalu lanjutkan verifikasi akhir pada respons berikutnya."))
        return None

    def complete_visual_revision(self) -> None:
        """Close out visual revision mode once Visual Critic approves the model so revision plans cannot deadlock."""
        was_revising = self.visual_revision_active
        self.visual_revision_active = False
        if was_revising and self.plan and self.active is not None:
            for feat in self.plan["features"][self.index:]:
                feat["status"] = "done"
            self.index = len(self.plan["features"])

    def _matches_step(self, active: dict[str, Any], tool: str, args: dict[str, Any]) -> str | None:
        """Validate tool & args against a single planned feature step; return None when satisfied."""
        operation = active["operation"]
        expected = OPERATION_TOOLS[operation]
        label = f"Tahap aktif #{active['step']} '{active['id']}' ({operation})"
        if expected and tool not in expected:
            return (f"{label} memerlukan {', '.join(sorted(expected))}, bukan {tool}. Kerjakan tahap sesuai urutan "
                    "induk→turunan; jangan melompat ke fitur lain.")
        if not expected and not is_plan_feature_tool(tool):
            return f"{label} memerlukan tool fitur geometri."
        cut = bool(args.get("cut"))
        if tool == "feature_extrude" and operation in {"cut_extrude", "hole"} and not cut:
            return f"{label} adalah potongan: panggil feature_extrude dengan cut=true."
        if tool == "feature_revolve" and operation == "cut_revolve" and not cut:
            return f"{label} adalah potongan revolve: gunakan cut=true."
        if tool in {"feature_extrude", "feature_revolve"} and operation in {"extrude", "revolve"} and cut:
            return f"{label} adalah fitur additive; jangan memakai cut=true."
        is_through_cut = (
            operation in {"cut_extrude", "hole"}
            and (str(args.get("end") or "").lower() in {"through_all", "through_all_both"} or bool(_THROUGH.search(active.get("description", ""))))
        )
        tol = 0.5 if self.plan and self.plan.get("seeded_from_blueprint") else 1e-3
        is_special_fillet = operation == "fillet" and str(args.get("kind") or "constant").strip().lower() in {"variable", "full_round"}
        for key in CHECKED_ARGUMENTS:
            planned, actual = active["dimensions"].get(key), args.get(key)
            if _finite(planned) and _finite(actual):
                if is_special_fillet and key == "radiusMm":
                    continue
                if key == "depthMm" and is_through_cut and float(actual) >= float(planned) - 0.5:
                    continue
                if operation in {"fillet", "chamfer"} and key in {"radiusMm", "distanceMm"} and 0 < float(actual) <= float(planned) + tol:
                    continue
                if abs(float(planned) - float(actual)) > tol:
                    return (f"{label}: argumen {key}={actual:g} berbeda dari target rencana {planned:g}. Gunakan ukuran rencana "
                            "atau kirim submit_feature_plan revisi bila rencananya keliru.")
        return None

    def check_sketch_start(self, *, in_batch: bool = False) -> str | None:
        if not self.plan:
            return None
        if self.visual_revision_active:
            return None
        if not in_batch:
            blocked = self._micro_loop_block()
            if blocked:
                return blocked
        active = self.active
        prev = self._prev_step()
        if active is None:
            if (prev and prev.get("allow_symmetric_pair")) or self.plan.get("seeded_from_blueprint"):
                return None
            return ("Semua tahap rencana fitur sudah selesai. Untuk fitur tambahan/koreksi, kirim submit_feature_plan "
                    "revisi dengan existing_features berisi fitur yang sudah ada.")
        if active["operation"] not in SKETCH_OPERATIONS:
            if prev and prev.get("allow_symmetric_pair"):
                return None
            return (f"Tahap aktif #{active['step']} '{active['id']}' ({active['operation']}) tidak memerlukan sketch baru; "
                    f"gunakan {', '.join(sorted(OPERATION_TOOLS[active['operation']]))} pada referensi "
                    f"{active['reference']['kind']} '{active['reference']['name']}'.")
        return None

    def check(self, tool: str, args: dict | None, *, in_batch: bool = False) -> str | None:
        """Pre-check a plan feature tool against the active step."""
        if not self.plan or not is_plan_feature_tool(tool):
            return None
        args = args if isinstance(args, dict) else {}
        if self._is_auxiliary_or_twin(tool, args):
            return None
        if not in_batch:
            blocked = self._micro_loop_block()
            if blocked:
                return blocked
        future_idx = self._matching_seeded_future_index(tool, args)
        active = self.plan["features"][future_idx] if future_idx is not None else self.active
        if active is None:
            return ("Semua tahap rencana fitur sudah selesai. Untuk fitur tambahan/koreksi, kirim submit_feature_plan "
                    "revisi dengan existing_features berisi fitur yang sudah ada.")
        return self._matches_step(active, tool, args)

    def record(self, tool: str, args: dict | None, ok: bool, *, in_batch: bool = False) -> dict[str, Any] | None:
        """Advance the cursor after a successful tool that satisfies the active step."""
        args_dict = args if isinstance(args, dict) else {}
        if not ok or not self.plan or not is_plan_feature_tool(tool):
            return None
        # During visual revision, if the executed tool explicitly satisfies an active revision plan step
        # (e.g. 'seat_bowl'), advance the cursor instead of leaving the step stuck at 0/1!
        active_step = self.active
        if active_step is not None and self._matches_step(active_step, tool, args_dict) is None:
            if self.visual_revision_active or not self._is_auxiliary_or_twin(tool, args_dict):
                active_step["status"] = "done"
                self.index += 1
                self.completed_cycle = self.cycle
                if self.active:
                    self.active["status"] = "in_progress"
                return active_step
        if self.check(tool, args_dict, in_batch=in_batch):
            return None
        if self._is_auxiliary_or_twin(tool, args_dict):
            return None
        future_idx = self._matching_seeded_future_index(tool, args_dict)
        if future_idx is not None:
            for skipped_idx in range(self.index, future_idx):
                self.plan["features"][skipped_idx]["status"] = "done"
            self.index = future_idx
        done = self.active
        if done is None:
            return None
        done["status"] = "done"
        self.index += 1
        self.completed_cycle = self.cycle
        if self.active:
            self.active["status"] = "in_progress"
        return done

    def batch_issue(self, steps: list[dict]) -> str | None:
        """Validate a deterministic cad_batch_execute sequence against the feature plan.

        Supports:
        - Single planned feature (including multi-sketch loft/sweep/deform with `$plane_N`/`$sketch_N`).
        - Sequential multi-feature deterministic batching (multiple consecutive in-order planned steps
          when each sketch consumer has its own `sketch_start..sketch_finish` block and any topology
          feature such as `feature_fillet`/`feature_chamfer`/`feature_shell` carries explicit selectors).
        Rejects out-of-order jumps or uninspected topology features missing `edges`/`faces` selectors.
        """
        if not self.plan:
            return None
        tools = [step.get("tool", "") if isinstance(step, dict) else "" for step in steps]
        positions = [index for index, tool in enumerate(tools) if is_plan_feature_tool(tool)]
        if len(positions) > 1:
            if self.visual_revision_active:
                return None
            blocked = self._micro_loop_block()
            if blocked:
                return blocked
            sim_idx = self.index
            prev_pos = -1
            for feat_num, pos in enumerate(positions):
                step_tool = tools[pos]
                raw_args = steps[pos].get("args") if isinstance(steps[pos], dict) else {}
                step_args = raw_args if isinstance(raw_args, dict) else {}
                # Auxiliary/Fix steps do not consume a planned feature cursor slot.
                feat_name = str(step_args.get("name") or "").strip()
                if feat_name and _FIX_NAME_RE.fullmatch(feat_name):
                    prev_pos = pos
                    continue
                if sim_idx >= len(self.plan["features"]):
                    return (
                        f"Micro-loop: batch berisi {len(positions)} tool fitur geometri, melebihi sisa tahap "
                        "rencana fitur. Eksekusi sesuai jumlah tahap yang tersisa."
                    )
                planned = self.plan["features"][sim_idx]
                if feat_num >= 1:
                    selector_keys = _TOPOLOGY_SELECTOR_KEYS.get(step_tool)
                    if selector_keys and not any(step_args.get(k) for k in selector_keys):
                        return (
                            f"Micro-loop: batch berisi {len(positions)} tool fitur geometri; tahap #{planned['step']} "
                            f"'{planned['id']}' ({step_tool}) memerlukan seleksi entitas (edge/face) eksplisit atau "
                            "dijalankan pada respons berikutnya setelah inspeksi edge_list/face_list."
                        )
                    if step_tool in _SKETCH_CONSUMER_TOOLS and planned["operation"] in SKETCH_OPERATIONS:
                        between = tools[prev_pos + 1:pos]
                        if not any(t in {"sketch_start", "sketch_edit"} for t in between):
                            return (
                                f"Micro-loop: batch berisi {len(positions)} tool fitur geometri; tahap #{planned['step']} "
                                f"'{planned['id']}' ({step_tool}) memerlukan sketch_start..sketch_finish sendiri sebelum fitur."
                            )
                mismatch = self._matches_step(planned, step_tool, step_args)
                if mismatch:
                    return f"Micro-loop: batch berisi {len(positions)} tool fitur geometri — {mismatch}"
                sim_idx += 1
                prev_pos = pos
            if any(tool in {"sketch_start", "sketch_edit"} for tool in tools[positions[-1] + 1:]):
                return ("Micro-loop: jangan membuka sketch tahap berikutnya setelah fitur terakhir dalam batch yang sama; "
                        "lanjutkan pada respons berikutnya.")
            return None
        if positions:
            if any(tool in {"sketch_start", "sketch_edit"} for tool in tools[positions[0] + 1:]):
                return ("Micro-loop: jangan membuka sketch tahap berikutnya setelah fitur tahap aktif dalam batch yang sama; "
                        "periksa hasil fitur lalu lanjutkan pada respons berikutnya.")
            if any(tool in {"sketch_start", "sketch_edit"} for tool in tools[:positions[0]]):
                blocked = self.check_sketch_start()
                if blocked:
                    return blocked
            step = steps[positions[0]]
            return self.check(step["tool"], step.get("args"))
        if any(step.get("tool") in {"sketch_start", "sketch_edit"} for step in steps):
            return self.check_sketch_start()
        return None

    def brief(self) -> dict[str, Any] | None:
        if not self.plan:
            return None
        total = len(self.plan["features"])
        active = self.active
        brief: dict[str, Any] = {"done": self.index, "total": total}
        if active:
            brief["active_step"] = {key: active[key] for key in ("step", "id", "component", "operation", "parent",
                                                                 "reference", "dimensions")}
        return brief

    def directive(self) -> str:
        active = self.active
        if not self.plan:
            return ""
        if active is None:
            return "RENCANA FITUR SELESAI: lanjutkan cleanup, rebuild, model_info dan screenshot verifikasi."
        tools = ", ".join(sorted(OPERATION_TOOLS[active["operation"]])) or "tool fitur sesuai"
        elev_note = ""
        if active.get("axis") in {"x", "y", "z"} and _finite(active.get("start_coord_mm")):
            ax = str(active["axis"]).upper()
            sc = float(active["start_coord_mm"])
            rm = active.get("reference_mode") or ("parent_face" if abs(sc) > 1e-4 else "datum_plane")
            ed = active.get("extrude_direction")
            base_pl = _AXIS_DEFAULT_PLANE.get(active["axis"], "front")
            elev_note = (
                f" ELEVASI WAJIB: mulai pada {ax}={sc:g} mm ({rm}"
                + (f", arah {ed}" if ed else "")
                + (f"; JANGAN mulai dari plane dasar '{base_pl}' {ax}=0!" if abs(sc) > 1e-4 else "")
                + ")."
            )
        return (f"TAHAP AKTIF {self.index + 1}/{len(self.plan['features'])}: #{active['step']} '{active['id']}' "
                f"({active['operation']}) pada {active['component']}, acuan {active['reference']['kind']} "
                f"'{active['reference']['name']}', parent {active['parent'] or '-'}, target {active['dimensions']}.{elev_note} "
                f"Gunakan {tools}. Satu tahap per siklus.")

    def pending_issue(self) -> str | None:
        active = self.active
        if not self.plan or active is None:
            return None
        return (f"Rencana fitur belum selesai ({self.index}/{len(self.plan['features'])}): tahap #{active['step']} "
                f"'{active['id']}' ({active['operation']}) belum dieksekusi")
