"""Locate-then-Infill 1-Shot Surgical Patcher (`siger_v5` — inspired by Microsoft CAD-Editor).

When a single `CompiledFeatureUnit` fails in SOLIDWORKS (e.g. fillet radius too large
or cut direction inverted), repairs ONLY that failed node without discarding or
regenerating any previously completed solid features.
"""
from __future__ import annotations

import json
import math
from typing import Any, Callable, Coroutine

from .compiler import CompiledComponentPlan, CompiledFeatureUnit, compile_feature_node, validate_compiled_unit
from .dsl_schema import SIGER_DSL_PATCH_TOOL_SPEC, validate_and_normalize_node
from .executor import ComponentExecutionReceipt

SURGICAL_PATCH_SYSTEM_PROMPT = """Anda adalah mesin perbaikan geometri CAD presisi tinggi (Locate-then-Infill Surgical Patcher) untuk SOLIDWORKS.
Satu node fitur pada program SIGER-DSL gagal dieksekusi di SOLIDWORKS, sementara fitur-fitur sebelumnya SUDAH BERHASIL terbentuk di dokumen aktif.

ATURAN WAJIB:
1. JANGAN mengulang fitur yang sudah berhasil (`completed_nodes`).
2. Analisis pesan error SOLIDWORKS dan ukuran body/fitur induk saat ini:
   - Jika `sketch_start` gagal pada seleksi wajah (`on`), gunakan string simbolik sederhana `"on": "@<parent_id>.top_face"` atau bidang dasar `"on": "top"` / `"front"` / `"right"` dengan `"offset_plane_mm"` (JANGAN membungkus dengan `{"ofFace": ...}`).
   - Jika `sketch_add` gagal pada entitas, gunakan makro tingkat tinggi (`fitted_cap_or_lid`, `neck_collar_handle`, `vertical_cylindrical_hub`, `open_u_slot_cut`, `through_slot_or_groove`, `upright_tab_or_web`, `tangent_lug_or_ear`, `stepped_profile_extrude`) atau `polyline` / `line` / `arc` / `circle` / `slot` / `spline` dengan key camelCase (`widthMm`, `heightMm`, `diameterMm`).
   - Jika `feature_fillet` atau `feature_chamfer` gagal karena `No body 'B...'`, `ENTITY_AMBIGUOUS`, radius terlalu besar, atau edge tidak ditemukan: JANGAN mengulangi filter `body` usang! Pilih edge menggunakan titik 3D eksak `{"type": "edge", "at": [x, y, z]}` (tanpa filter `body` pada part 1-body) atau kecilkan `radius_mm`/`distance_mm`.
   - Jika `hollow_revolve_vessel` atau `revolve` gagal kontur, pastikan semua koordinat `r >= 0` dan `wall_mm` lebih kecil dari radius minimum.
   - Jika `cut_extrude` tidak memotong solid atau arahnya terbalik, gunakan `"end": "through_all_both"` atau tentukan `"direction": "+x"|"-x"|"+y"|"-y"|"+z"|"-z"`.
   - Jika fitur gagal adalah hiasan opsional murni yang tidak esensial dan tidak muat secara topologi, Anda boleh mengembalikan `replacement_nodes: []`.
    - Jika `feature_hole` gagal karena `No face within 1 mm` (mis. titik 3D berada di bawah step alas yang lebih tinggi `Y=15 > Y=6`, di ruang kosong celah garpu, atau di permukaan silinder lengkung): untuk lubang tembus vertikal sepanjang sumbu Y, ganti dengan `op: "hole"` pada `"on": "top"`, `"centers": [[x1, -z1], [x2, -z2], ...]`, `"diameter_mm": d`, `"end": "through_all_both"`; untuk lubang horizontal, gunakan `"on": "right"` atau `"front"`, `"center": [u, v]`, `"diameter_mm": d`, `"end": "through_all_both"` (dan bila berpola melingkar kembalikan 2 node: `hole` seed + `pattern_circular`).
    - Bila `live_solidworks_edges` tersedia pada data diagnosis, WAJIB salin koordinat eksak `pickMm` dari edge yang sesuai (`{"type": "edge", "at": [x, y, z]}`) tanpa filter `body` (JANGAN pernah menebak koordinat edge di luar daftar `live_solidworks_edges`!).
3. Panggil HANYA tool `patch_siger_feature_node`.
"""


def build_surgical_patch_prompt(
    comp: CompiledComponentPlan,
    receipt: ComponentExecutionReceipt,
    *,
    live_edges: list[dict[str, Any]] | None = None,
) -> str:
    assert receipt.failed_unit is not None
    failed_idx = receipt.failed_unit.unit_index
    failed_unit = comp.units[failed_idx]
    completed_summary = [
        {
            "id": comp.units[i].node_id,
            "op": comp.units[i].op,
            "body_id": receipt.symbols.node_bodies.get(comp.units[i].node_id.casefold()),
            "feature_name": receipt.symbols.node_features.get(comp.units[i].node_id.casefold()),
        }
        for i in range(failed_idx)
    ]
    payload: dict[str, Any] = {
        "doc_name": comp.doc_name,
        "completed_nodes": completed_summary,
        "known_body_ids": receipt.symbols.known_body_ids,
        "failed_node": failed_unit.source_node,
        "failed_mcp_tool": receipt.failed_unit.failed_tool,
        "solidworks_error": receipt.failed_unit.error_text,
    }
    if live_edges:
        target_pts: list[list[float]] = []
        raw_edges = ((failed_unit.source_node.get("params") or {}).get("edges")) or []
        if isinstance(raw_edges, list):
            for re_item in raw_edges:
                if isinstance(re_item, dict) and isinstance(re_item.get("at"), (list, tuple)) and len(re_item["at"]) >= 3:
                    target_pts.append([float(re_item["at"][0]), float(re_item["at"][1]), float(re_item["at"][2])])

        def _edge_sort_key(ed: dict[str, Any]) -> float:
            pk = ed.get("pickMm")
            if target_pts and isinstance(pk, (list, tuple)) and len(pk) >= 3:
                return min(math.dist([float(pk[0]), float(pk[1]), float(pk[2])], tp) for tp in target_pts)
            return 0.0

        compact_edges = [
            {
                k: ed[k]
                for k in ("id", "curve", "radiusMm", "lengthMm", "pickMm")
                if k in ed and ed[k] is not None
            }
            for ed in sorted(
                [e for e in live_edges if isinstance(e, dict) and e.get("pickMm")],
                key=_edge_sort_key,
            )[:95]
        ]
        if compact_edges:
            payload["live_solidworks_edges"] = compact_edges
    return "DATA DIAGNOSIS KEGAGALAN NODE FITUR:\n" + json.dumps(payload, ensure_ascii=False, indent=2)


def apply_patch_to_component_plan(
    comp: CompiledComponentPlan,
    failed_unit_index: int,
    patch_payload: dict[str, Any],
) -> CompiledComponentPlan:
    """Splice validated `replacement_nodes` in place of `comp.units[failed_unit_index]`."""
    raw_replacements = patch_payload.get("replacement_nodes")
    if not isinstance(raw_replacements, list):
        raise ValueError("patch_siger_feature_node harus menyertakan list `replacement_nodes`.")

    seen_ids = {
        comp.units[i].node_id.casefold()
        for i in range(len(comp.units))
        if i != failed_unit_index
    }
    orig_node_id = comp.units[failed_unit_index].node_id
    compiled_replacements: list[CompiledFeatureUnit] = []
    for idx, raw_node in enumerate(raw_replacements, start=1):
        if len(raw_replacements) == 1 and isinstance(raw_node, dict):
            raw_node = {**raw_node, "id": orig_node_id}
        norm_node = validate_and_normalize_node(raw_node, failed_unit_index + idx, seen_ids)
        compiled_unit = compile_feature_node(norm_node)
        validate_compiled_unit(compiled_unit)
        compiled_replacements.append(compiled_unit)

    new_units = [
        *comp.units[:failed_unit_index],
        *compiled_replacements,
        *comp.units[failed_unit_index + 1 :],
    ]
    return CompiledComponentPlan(
        doc_name=comp.doc_name,
        quantity=comp.quantity,
        units=new_units,
        appearances=comp.appearances,
        material=comp.material,
        envelope_mm=comp.envelope_mm,
    )


async def request_surgical_patch(
    comp: CompiledComponentPlan,
    receipt: ComponentExecutionReceipt,
    llm_structured_caller: Callable[[str, str, dict[str, Any]], Coroutine[Any, Any, dict[str, Any]]],
    *,
    live_edges: list[dict[str, Any]] | None = None,
) -> CompiledComponentPlan:
    """Invoke `llm_structured_caller` once to repair `receipt.failed_unit` and splice the plan."""
    assert receipt.failed_unit is not None
    user_prompt = build_surgical_patch_prompt(comp, receipt, live_edges=live_edges)
    patch_data = await llm_structured_caller(
        SURGICAL_PATCH_SYSTEM_PROMPT,
        user_prompt,
        SIGER_DSL_PATCH_TOOL_SPEC,
    )
    return apply_patch_to_component_plan(comp, receipt.failed_unit.unit_index, patch_data)
