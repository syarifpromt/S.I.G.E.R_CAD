"""Plain-language work receipts, derived from successful CAD operations only."""
from __future__ import annotations
import re

WORK = {
    "feature_extrude": "Membentuk atau memotong badan model dengan ekstrusi.",
    "feature_revolve": "Membentuk profil putar pada model.",
    "feature_sweep": "Membuat bentuk mengikuti jalur.",
    "feature_loft": "Membentuk transisi antarprofil.",
    "feature_hole": "Membuat lubang pada model.",
    "feature_fillet": "Membulatkan tepi model.",
    "feature_chamfer": "Membuat chamfer pada tepi model.",
    "feature_shell": "Membuat rongga dan ketebalan dinding.",
    "feature_rib": "Menambahkan rusuk penguat.",
    "feature_draft": "Membuat kemiringan dinding.",
    "feature_thread": "Membuat ulir pada model.",
    "feature_thread_cosmetic": "Menambahkan penanda ulir kosmetik.",
    "feature_mirror": "Membuat salinan fitur secara simetris.",
    "feature_helix": "Membuat jalur heliks atau spiral.",
    "feature_deform": "Membentuk ulang geometri model.",
    "feature_split_line": "Membagi bidang permukaan model.",
    "body_combine": "Menggabungkan atau memotong badan model.",
    "body_split": "Memisahkan badan model.",
    "asm_insert": "Memasukkan komponen ke dokumen assembly.",
    "asm_mate_add": "Memasang hubungan posisi atau gerak antar komponen.",
    "asm_component_move": "Mengatur posisi komponen dalam assembly.",
    "asm_fastener": "Memasang komponen pengikat.",
    "asm_bom": "Menyusun daftar komponen (BOM).",
    "asm_explode": "Menyiapkan tampilan komponen terurai (exploded view).",
    "appearance_set": "Mengatur warna atau tampilan model.",
    "material_set": "Menetapkan material model.",
    "drw_note_add": "Menambahkan catatan pada drawing.",
    "drw_sheet_setup": "Menyiapkan lembar drawing teknik.",
    "drw_sheet_add": "Menambahkan lembar drawing teknik.",
    "drw_annotation_add": "Menambahkan anotasi pada drawing.",
    "drw_table_add": "Menambahkan tabel pada drawing.",
    "drw_bom_add": "Menambahkan daftar komponen pada drawing.",
    "drw_dimension_add": "Menambahkan ukuran pada drawing.",
    "drw_dimensions_auto": "Menambahkan dimensi otomatis pada drawing.",
    "model_export": "Mengekspor model ke format yang diminta.",
    "model_export_all": "Mengekspor dokumen model.",
    "weldment_member": "Membuat profil struktural rangka.",
    "weldment_finish": "Menyelesaikan sambungan atau ujung rangka.",
    "hardware_part": "Membuat komponen perangkat keras standar.",
    "mold_split": "Membuat pemisahan geometri cetakan.",
}


def build_completion_feedback(events: list[dict], done: dict) -> dict | None:
    if done.get("status") != "completed":
        return None
    starts = {e.get("data", {}).get("step"): e.get("data", {}) for e in events if e.get("event") == "tool_start"}
    items, documents = [], []
    for event in events:
        if event.get("event") != "tool_end":
            continue
        data = event.get("data") or {}
        if data.get("is_error") is not False:
            continue
        start = starts.get(data.get("step"), {})
        tool = data.get("tool") or start.get("tool") or ""
        args = start.get("args") or start.get("arguments") or {}
        if tool == "doc_new" and args.get("name"):
            documents.append(str(args["name"])[:180])
        label = WORK.get(tool)
        if tool == "feature_extrude" and args.get("cut"):
            label = "Membuat potongan atau rongga pada badan model."
        if tool.startswith("feature_pattern_") or tool == "asm_pattern":
            label = "Membuat pola pengulangan fitur atau komponen."
        elif tool.startswith("surface_"):
            label = "Mengerjakan permukaan pembentuk model."
        elif tool.startswith("sheetmetal_"):
            label = "Mengerjakan fitur pelat atau pola bentang sheet metal."
        elif tool.startswith("drw_view") or tool == "drw_views_standard":
            label = "Membuat atau mengatur tampak pada drawing teknik."
        if label and label not in items:
            items.append(label)
    if not items:
        return None
    assumptions = []
    plans = [e for e in events if e.get('event') == 'blueprint_analysis'] or [
        e for e in events if e.get('event') == 'component_analysis']
    for event in plans[-1:]:
        for assumption in (event.get('data') or {}).get('assumptions', []):
            if isinstance(assumption, str):
                assumption = re.sub(r'^\s*asumsi(?:\s+ai)?\s*:\s*', '', assumption, flags=re.I).strip()
                if assumption and assumption not in assumptions:
                    assumptions.append(assumption)
    items.extend('Asumsi AI: ' + assumption for assumption in assumptions)
    saved = done.get("saved_part") or {}
    return {"title": "Yang telah dikerjakan", "items": items,
            "documents": list(dict.fromkeys(documents)), "saved_path": saved.get("path")}
