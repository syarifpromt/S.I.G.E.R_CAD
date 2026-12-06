"""Deterministic B-Rep & Spatial Topology Predicate Verifier (`CADTest` v5.1).

Evaluates compiled SOLIDWORKS geometry mathematically in <1ms using native `model_info`,
`doc_rebuild`, and per-body `body_list` bounding boxes — detecting zero-volume solids,
rebuild errors, envelope drift, AND buried caps / misplaced top handles before finishing.
"""
from __future__ import annotations

import re
import math
from dataclasses import dataclass, field
from typing import Any

from .compiler import CompiledComponentPlan
from .executor import ComponentExecutionReceipt

_TOP_ACCESSORY_RE = re.compile(
    r"(?:tutup|cap|lid|penutup|stopper|pegangan|handle|tangkai|carry_?loop)",
    re.IGNORECASE,
)


@dataclass
class CadTestReport:
    passed: bool
    hard_failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    measured_box_mm: list[float] | None = None
    body_count: int = 0
    volume_mm3: float = 0.0
    spatial_failed_node_id: str | None = None


def _extract_box_size(model_info: dict[str, Any]) -> list[float] | None:
    for container in (model_info, model_info.get("model") if isinstance(model_info.get("model"), dict) else {}):
        if not isinstance(container, dict):
            continue
        box = container.get("box") or container.get("boundingBoxMm")
        if isinstance(box, dict) and isinstance(box.get("size"), list) and len(box["size"]) == 3:
            try:
                return [round(float(v), 3) for v in box["size"]]
            except (TypeError, ValueError):
                pass
    return None


def _extract_body_count(model_info: dict[str, Any], fallback: int = 0) -> int:
    bodies = model_info.get("bodies")
    if isinstance(bodies, list):
        return len(bodies)
    if isinstance(bodies, (int, float)):
        return int(bodies)
    model_sub = model_info.get("model")
    if isinstance(model_sub, dict) and isinstance(model_sub.get("bodies"), (int, float)):
        return int(model_sub["bodies"])
    return fallback


def _extract_valid_min_max(box: Any) -> tuple[list[float], list[float]] | None:
    if not isinstance(box, dict):
        return None
    bmin, bmax = box.get("min"), box.get("max")
    if isinstance(bmin, list) and isinstance(bmax, list) and len(bmin) == 3 and len(bmax) == 3:
        try:
            return ([float(v) for v in bmin], [float(v) for v in bmax])
        except (TypeError, ValueError):
            return None
    return None


def verify_component_execution(
    comp_plan: CompiledComponentPlan,
    receipt: ComponentExecutionReceipt,
    *,
    mode: str = "unified",
    strict_envelope: bool = False,
    tolerance_ratio: float = 0.12,
    symmetry_axes: list[str] | None = None,
) -> CadTestReport:
    """Run deterministic `CADTest` B-Rep and multi-body spatial predicates on a finished SOLIDWORKS part."""
    hard_failures: list[str] = []
    warnings: list[str] = []
    spatial_failed_node_id: str | None = None

    if receipt.failed_unit is not None:
        hard_failures.append(
            f"Node '{receipt.failed_unit.node_id}' gagal pada `{receipt.failed_unit.failed_tool}`: {receipt.failed_unit.error_text}"
        )

    if receipt.rebuild_errors:
        hard_failures.append("Rebuild SOLIDWORKS melaporkan error: " + "; ".join(receipt.rebuild_errors))
    missing_nodes = [u.node_id for u in comp_plan.units if u.node_id not in receipt.completed_node_ids]
    if strict_envelope and missing_nodes:
        hard_failures.append("Fitur belum selesai: " + ", ".join(missing_nodes))

    info = receipt.model_info or {}
    box_mm = _extract_box_size(info)
    body_count = _extract_body_count(info, fallback=len(receipt.symbols.known_body_ids))
    vol_raw = info.get("volumeMm3", (info.get("model") or {}).get("volumeMm3") if isinstance(info.get("model"), dict) else 0.0)
    volume_mm3 = float(vol_raw) if isinstance(vol_raw, (int, float)) else 0.0

    has_live_telemetry = bool(info and ("bodies" in info or "volumeMm3" in info or "box" in info))
    if strict_envelope and (not box_mm or "volumeMm3" not in info or "bodies" not in info):
        hard_failures.append("Telemetri ukuran, volume, atau body belum lengkap; model belum terverifikasi.")
    if has_live_telemetry:
        if body_count < 1:
            hard_failures.append(f"Part '{comp_plan.doc_name}' tidak menghasilkan solid body (bodies=0).")
        elif mode == "unified" and body_count > 1:
            (hard_failures if strict_envelope else warnings).append(f"Mode unified menghasilkan {body_count} body terpisah.")

        if (not math.isfinite(volume_mm3) or volume_mm3 <= 0.0) and "volumeMm3" in info:
            hard_failures.append(f"Volume solid '{comp_plan.doc_name}' tidak valid ({volume_mm3} mm³).")

        if box_mm and comp_plan.envelope_mm:
            has_angled_or_swept = any(
                u.op in {"sweep", "sweep_cable_or_tube", "loft", "ergonomic_loft_body"}
                or any(isinstance(st, dict) and st.get("_desired_frame") for st in u.steps)
                for u in comp_plan.units
            )
            eff_tol = (0.35 if has_angled_or_swept else min(tolerance_ratio, 0.06)) if strict_envelope else tolerance_ratio
            expected_sorted = [comp_plan.envelope_mm[a] for a in ("x", "y", "z")]
            actual_sorted = box_mm
            if not strict_envelope:
                expected_sorted, actual_sorted = sorted(expected_sorted), sorted(actual_sorted)
            if not all(math.isfinite(v) and v > 0 for v in actual_sorted):
                hard_failures.append("Ukuran terukur tidak valid.")
            diffs = [abs(a - e) / max(e, 1.0) for a, e in zip(actual_sorted, expected_sorted)]
            if max(diffs) > eff_tol:
                msg = (
                    f"Ukuran terukur {box_mm} mm menyimpang dari target "
                    f"[{comp_plan.envelope_mm['x']:g}, {comp_plan.envelope_mm['y']:g}, {comp_plan.envelope_mm['z']:g}] mm."
                )
                if strict_envelope:
                    hard_failures.append(msg)
                else:
                    warnings.append(msg)
            elif strict_envelope and has_angled_or_swept and max(diffs) > 0.06:
                warnings.append(
                    f"Overhang trigonometri fitur miring/lengkung: terukur {box_mm} mm vs nominal [{comp_plan.envelope_mm['x']:g}, {comp_plan.envelope_mm['y']:g}, {comp_plan.envelope_mm['z']:g}] mm."
                )

    # Spatial Multi-Body Sanity Predicate: detect buried caps or top handles stuck at the bottom of a vessel
    vessel_unit = next((u for u in comp_plan.units if u.op == "hollow_revolve_vessel"), None)
    if vessel_unit is not None and receipt.symbols.body_boxes:
        v_bid = receipt.symbols.node_bodies.get(vessel_unit.node_id.casefold())
        v_mm = _extract_valid_min_max(receipt.symbols.body_boxes.get(v_bid or ""))
        if v_mm is not None:
            v_min, v_max = v_mm
            v_h = v_max[1] - v_min[1]
            if v_h >= 50.0:
                for unit in comp_plan.units:
                    if unit.node_id == vessel_unit.node_id:
                        continue
                    is_top_acc = unit.op in {"fitted_cap_or_lid", "neck_collar_handle"} or bool(
                        _TOP_ACCESSORY_RE.search(f"{unit.node_id} {unit.label}")
                    )
                    if not is_top_acc:
                        continue
                    u_bid = receipt.symbols.node_bodies.get(unit.node_id.casefold())
                    if not u_bid or u_bid == v_bid:
                        continue
                    u_mm = _extract_valid_min_max(receipt.symbols.body_boxes.get(u_bid))
                    if u_mm is None:
                        continue
                    u_min, u_max = u_mm
                    if u_max[1] < v_min[1] + 0.65 * v_h:
                        spatial_failed_node_id = unit.node_id
                        hard_failures.append(
                            f"Komponen atas '{unit.node_id}' ({u_bid}) berada pada elevasi y=[{u_min[1]:g}..{u_max[1]:g}] mm "
                            f"(tenggelam di dasar wadah; puncak leher wadah y={v_max[1]:g} mm)."
                        )
                        break

    # Symmetry Predicate (v5.3): detect asymmetric cuts/notches when blueprint declares X=0 or Z=0 symmetry
    com_raw = info.get("centerOfMassMm")
    if (
        symmetry_axes
        and isinstance(com_raw, list)
        and len(com_raw) == 3
        and all(isinstance(v, (int, float)) for v in com_raw)
    ):
        com_x, _, com_z = float(com_raw[0]), float(com_raw[1]), float(com_raw[2])
        sx = float(box_mm[0]) if box_mm and len(box_mm) == 3 else 100.0
        sz = float(box_mm[2]) if box_mm and len(box_mm) == 3 else 50.0
        for ax in symmetry_axes:
            ax_u = str(ax).strip().upper()
            if ax_u == "Z=0":
                tol_z = max(0.02, min(0.08, 0.001 * sz))
                if abs(com_z) > tol_z:
                    warnings.append(
                        f"Asimetri Z terdeteksi: centerOfMass.z={com_z:+.3f} mm melampaui batas simetri ±{tol_z:.3f} mm "
                        "(periksa apakah ada alur/takik atau lubang yang terpotong blind hanya di satu sisi Z)."
                    )
            elif ax_u == "X=0":
                tol_x = max(0.02, min(0.08, 0.001 * sx))
                if abs(com_x) > tol_x:
                    warnings.append(
                        f"Asimetri X terdeteksi: centerOfMass.x={com_x:+.3f} mm melampaui batas simetri ±{tol_x:.3f} mm."
                    )

    # Cut Feature Volume-Delta Sanity (v5.3): flag cut operations that cut empty air (volumeDelta == 0)
    cut_ops = {"cut_extrude", "cut_revolve", "through_slot_or_groove", "hole", "hole_pattern"}
    for unit in comp_plan.units:
        if unit.op in cut_ops and unit.node_id in receipt.feature_volume_deltas:
            vd = float(receipt.feature_volume_deltas[unit.node_id])
            if vd >= -1e-3:
                warnings.append(
                    f"Fitur potong '{unit.node_id}' ({unit.op}) memiliki volumeDelta={vd:g} mm³ "
                    "(kemungkinan memotong di ruang kosong atau arah potong terbalik)."
                )

    return CadTestReport(
        passed=(len(hard_failures) == 0),
        hard_failures=hard_failures,
        warnings=warnings,
        measured_box_mm=box_mm,
        body_count=body_count,
        volume_mm3=volume_mm3,
        spatial_failed_node_id=spatial_failed_node_id,
    )
