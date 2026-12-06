"""2-Pass Orthographic Technical Drawing Reader & Canonical Coordinate Ledger (`siger_v5` v5.3).

Enforces:
1. 3-View Orthographic Projection Axis Correspondence (`Top: X,Z <-> Front: X,Y <-> Side: Z,Y`)
   so upright lug width vs thickness (e.g. 44 mm along Z vs 24.51 mm along X in Drawing 30)
   is NEVER swapped by 90 degrees.
2. ONE Universal Canonical Origin (`X ∈ [-X/2, +X/2]`, `Y ∈ [0, Y]`, `Z ∈ [-Z/2, +Z/2]`)
   matching `plate_or_flange_base`, `upright_tab_or_web`, `through_slot_or_groove`, and SOLIDWORKS planes.
3. Chained Edge-Offset + Groove-Width reading (`15` solid margin + `5` groove width -> `X ∈ [-35, -30]`)
   and Through-All depth vs partial cut verification, plus `symmetry_axes` & `detail_checklist`.
4. Pure-Python additive chain-sum arithmetic verification (`20 + 100 + 80 = 200 mm`).
"""
from __future__ import annotations

import math
import json
import re
import hashlib
from typing import Any

from .curved_link import solve_curved_link
from .ribbed_bracket import FIELDS as BRACKET_FIELDS, build_ribbed_bracket
from .tapered_bracket import READ_FIELDS as TAPERED_FIELDS, DATUM_FLAGS as TAPERED_FLAGS, build_tapered_bracket, source_parameters
from .dsl_schema import TECHNICAL_DSL_TOOL_SPEC, sanitize_identifier


if "BlueprintNeedsClarification" not in globals():
    class BlueprintNeedsClarification(ValueError):
        def __init__(self, questions, suggestions=None):
            self.questions = questions
            self.suggestions = suggestions or []
            super().__init__("; ".join(questions))


def clarification_rows(error):
    """Stable IDs and source-based choices, also accepting old string-only ledgers."""
    suggestions = {re.sub(r"\W+", " ", str(r.get("question", ""))).casefold().strip(): r
                   for r in error.suggestions if isinstance(r, dict)}
    rows = []
    for question in error.questions:
        normalized = re.sub(r"\W+", " ", question).casefold().strip()
        row = suggestions.get(normalized, {})
        if row.get("critical") is False or row.get("resolution") in {"printed", "derived", "confirmed"}:
            continue
        identity = f"{row.get('feature', '')}:{row.get('parameter', '')}" if row.get("feature") and row.get("parameter") else normalized
        qid = "dimension_" + hashlib.sha256(identity.encode()).hexdigest()[:16]
        if any(r["id"] == qid for r in rows):
            continue
        options = [o for o in row.get("options", []) if isinstance(o, dict) and
                   isinstance(o.get("value"), str) and o["value"].strip()]
        rows.append({"id": qid, "question": str(row.get("short_question") or question),
                     "type": "text", "recommended_answer": str(row.get("recommended_answer") or ""),
                     "recommendation_reason": str(row.get("reason") or ""),
                     "why_needed": str(row.get("why_needed") or row.get("reason") or ""), "options": options[:3]})
    return rows[:3]

BLUEPRINT_LEDGER_SYSTEM_PROMPT = """Baca hanya GAMBAR TEKNIK AKTIF dan jawaban pengguna. Anda engineer drafting.
Jangan membuat CAD. Jangan memakai ukuran default, contoh, gambar lama, atau mengisi field keluarga tidak relevan dengan nol.
Semua penjelasan dalam Bahasa Indonesia, singkat. Panggil extract_orthographic_blueprint_ledger sekali.

ACUAN: X horizontal, Y tinggi dari dasar paling bawah Y=0, Z kedalaman berpusat FOOTPRINT alas.
Sisi depan=-Z, belakang=+Z. Sketsa front=(X,Y); top=(X,-Z); right=(-Z,Y).
Titik points_3d tetap (X,Y,Z), bukan koordinat sketsa. Jangan otomatis menaruh semua pusat pada Z=0.
Telusuri kedua ujung garis ekstensi: pusat kepala, puncak, tebal lokal dan ukuran total berbeda.
Dimensi pusat dari dasar bawah tidak ditambah tebal alas. Jangan menjumlah rantai yang bertumpang tindih.
Potongan menentukan tebal BATANG dan KEPALA secara TERPISAH. Bila muka depannya segaris,
kepala lebih tebal menonjol ke belakang; tebal batang bukan setback dari belakang alas.
Radius sudut alas yang konsentris dengan lubang menentukan jarak pusat ke tepi depan dan samping.
Cocokkan (lebar alas - jarak antarpusat)/2 dengan radius. Ini derivasi geometri, bukan radius kosmetik.
Tinggi rusuk tercetak di atas alas adalah rise, bukan elevasi dunia. Tentukan bidang dari semua tampak:
usuk depan-belakang ada di bidang Z-Y, tebal arah X; jangan ubah menjadi rusuk kiri-kanan.

KLASIFIKASI: pilih keluarga terstruktur di bawah bila SEMUA ciri dan datum sesuai.
- tapered_lug_bracket: satu alas dua sudut depan membulat konsentris dengan dua lubang dan counterbore;
satu dinding yang sisinya MIRING menyinggung kepala lingkaran; satu rusuk tengah dari tepi depan alas
ke muka depan dinding. Belakang batang segaris belakang alas, depan kepala segaris depan batang,
tebal kepala lebih besar daripada batang. Isi tapered_lug_bracket dengan callout/derivasi:
base_width_mm, base_depth_mm, base_thickness_mm, mount_spacing_mm,
mount_diameter_mm, counterbore_diameter_mm, counterbore_depth_mm, eye_center_height_mm,
head_radius_mm, eye_diameter_mm, head_thickness_mm, stem_thickness_mm,
rib_thickness_mm, rib_height_mm, front_corner_radius_mm; ketiga datum flags sesuai bukti.
Untuk bentuk yang cocok ini WAJIB memakai tapered_lug_bracket, bukan general atau ribbed_lug_bracket.
- ribbed_lug_bracket: alas dua sudut depan konsentris, TANPA counterbore, dinding bersisi TEGAK,
dua busur radius akar, kepala lebih tebal dari batang, step rendah belakang dan satu rusuk.
Belakang kepala segaris belakang alas, depan batang segaris depan kepala. Isi ribbed_lug_bracket.
- curved_eye_link: dua mata sejajar yang dihubungkan dua rusuk busur, dengan bukaan lengkung tengah.
Isi curved_eye_link dari callout dan datum saja.
- general: bentuk lain; features_coordinate_table lengkap, id fitur konsisten, operasi DSL valid.
Pisahkan fitur yang tebal/datum berbeda. Sisi miring tangen memakai tangent_lug_or_ear;
parameter center_v_mm adalah tinggi pusat, outer_radius_mm radius, base_width_mm lebar kaki.
Pada sudut depan yang konsentris, jarak pusat ke tepi depan SAMA dengan radius sudut.
Jangan baca ulang atau tebak jarak itu dari posisi label: Python menurunkannya dari tangensi.
Plate: depth_2d_mm=footprint Z, thickness_mm=tebal Y. Lubang tembus dan pocket counterbore adalah fitur terpisah.

Untuk ketiga keluarga terstruktur, features_coordinate_table=[]; Python menghitung koordinat,
tangensi dan amplop. Jangan menyalin ulang perhitungan menjadi rencana manual.
Simpan dimension_evidence dengan parameter tepat, value, view, evidence menyebut angka dan datum,
meaning singkat, status printed/derived/confirmed/uncertain. Setiap dimensi keluarga punya bukti;
operand derivasi berasal dari callout. confirmed hanya bila pengguna sudah menjawab.
Kosongkan clarification_questions jika ukuran dapat dibaca atau diturunkan. Jangan tanyakan
lubang tembus yang jelas pada potongan, datum yang jelas, warna, atau fillet kosmetik tanpa callout.
Catat detail kosmetik tak berdimensi di detail_checklist, tanpa angka rekaan atau status uncertain.
Hanya ambiguitas KRITIS yang benar-benar tidak dapat diselesaikan dari semua tampak menjadi pertanyaan:
question singkat, feature, parameter, critical=true, resolution=unresolved, why_needed,
options dua atau tiga usulan spesifik, recommended_answer dan reason. Usulan tidak menjadi ukuran
terverifikasi sebelum disetujui. Jangan ulangi pertanyaan yang sudah dijawab pengguna.
"""

BLUEPRINT_LEDGER_TOOL_SPEC: dict[str, Any] = {
    "name": "extract_orthographic_blueprint_ledger",
    "description": (
        "Ekstrak seluruh angka dimensi tercetak, pemetaan sumbu proyeksi 3-tampak, rantai penjumlahan X/Y/Z, "
        "dan tabel koordinat fitur pada Origin Kanonik Terpusat sebelum sintesis SIGER-DSL."
    ),
    "parameters": {
        "type": "object",
        "required": [
            "geometry_family",
            "part_title",
            "units",
            "views_detected",
            "view_axis_mapping",
            "x_total_mm",
            "y_total_mm",
            "z_total_mm",
            "origin_convention",
            "features_coordinate_table",
            "dimension_evidence",
            "unresolved_dimensions",
            "clarification_suggestions",
        ],
        "properties": {
            "dimension_evidence": {"type": "array", "items": {"type": "object",
                "required": ["feature", "parameter", "view", "evidence", "meaning", "status"],
                "properties": {**{k: {"type": "string"} for k in
                    ("feature", "parameter", "view", "evidence", "meaning")},
                    "value": {"type": "number"},
                    "status": {"type": "string", "enum": ["printed", "derived", "uncertain", "confirmed"]}}}},
            "unresolved_dimensions": {"type": "array", "items": {"type": "string"}},
            "clarification_suggestions": {"type": "array", "items": {"type": "object",
                "required": ["question", "recommended_answer", "reason", "feature", "parameter", "critical", "resolution", "why_needed", "short_question", "options"],
                "properties": {**{k: {"type": "string"} for k in ("question", "short_question", "recommended_answer", "reason", "feature", "parameter", "why_needed")},
                    "critical": {"type": "boolean"},
                    "resolution": {"type": "string", "enum": ["unresolved", "printed", "derived", "confirmed"]},
                    "options": {"type": "array", "items": {"type": "object", "required": ["label", "value", "reason", "recommended"],
                        "properties": {"label": {"type": "string"}, "value": {"type": "string"}, "reason": {"type": "string"}, "recommended": {"type": "boolean"}}}}}}},
            "geometry_family": {"type":"string", "enum":["general","curved_eye_link","ribbed_lug_bracket","tapered_lug_bracket"],
                                "description":"Klasifikasi geometri gambar saat ini. ribbed_lug_bracket untuk bracket kuping belakang berpengaku dengan datum sesuai definisi; curved_eye_link untuk link dua mata; lainnya general."},
            "curved_eye_link": {
                "type": "object",
                "description": "WAJIB untuk link dua mata dengan dua rusuk busur dan bukaan tengah; abaikan untuk jenis part lain. Semua nilai dari callout, bukan perkiraan piksel.",
                "required": ["center_distance_mm", "left_outer_diameter_mm", "right_outer_diameter_mm", "left_bore_diameter_mm", "right_bore_diameter_mm", "upper_radius_mm", "lower_radius_mm", "web_width_mm", "opening_fillet_mm", "eye_thickness_mm", "web_thickness_mm"],
                "properties": {
                    **{key: {"type": "number"} for key in (
                        "center_distance_mm", "left_outer_diameter_mm", "right_outer_diameter_mm",
                        "left_bore_diameter_mm", "right_bore_diameter_mm", "upper_radius_mm", "lower_radius_mm",
                        "web_width_mm", "opening_fillet_mm", "eye_thickness_mm", "web_thickness_mm")},
                    "keyway": {"type":"object", "properties": {
                        "width_mm":{"type":"number"}, "across_bore_mm":{"type":"number"},
                        "direction":{"type":"string","enum":["+z","-z"]}}},
                    "thickness_fillet_radius_mm":{"type":"number"},
                    "thickness_fillet_count":{"type":"integer"},
                },
            },
            "part_title": {"type": "string", "description": "Nama part dari kepala gambar / jenis komponen."},
            "units": {"type": "string", "enum": ["mm", "inch"]},
            "views_detected": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Daftar tampak pada gambar (mis. ['top', 'front', 'right', 'isometric']).",
            },
            "view_axis_mapping": {
                "type": "object",
                "description": "Verifikasi eksplisit sumbu apa yang muncul pada tiap tampak ortogonal.",
                "properties": {
                    "top_view": {"type": "string", "description": "Mis. 'horizontal=X (100 mm), vertikal=Z (50 mm)'"},
                    "front_view": {"type": "string", "description": "Mis. 'horizontal=X (100 mm), vertikal=Y (70 mm); tebal kuping 24.51 sepanjang X'"},
                    "side_view": {"type": "string", "description": "Mis. 'horizontal=Z (50 mm), vertikal=Y (70 mm); profil kuping 44 mm + 2-R10 + Ø20 di Right Plane (YZ)'"},
                },
            },
            "x_chain_mm": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Deret segmen panjang berurutan sepanjang sumbu X (mis. [20, 100, 80]).",
            },
            "x_total_mm": {"type": "number", "description": "Panjang total sumbu X dalam mm."},
            "y_chain_mm": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Deret segmen tinggi berurutan sepanjang sumbu Y (mis. [15, 40, 15]).",
            },
            "y_total_mm": {"type": "number", "description": "Tinggi total sumbu Y dalam mm."},
            "z_chain_mm": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Deret segmen lebar berurutan sepanjang sumbu Z (mis. [10, 30, 10]).",
            },
            "z_total_mm": {"type": "number", "description": "Lebar/kedalaman total sumbu Z dalam mm."},
            "origin_convention": {
                "type": "string",
                "description": "Wajib Origin Kanonik Terpusat: 'X ∈ [-X/2, +X/2] pusat horizontal, Y ∈ [0, Y] alas terbawah, Z ∈ [-Z/2, +Z/2] pusat lebar'.",
            },
            "features_coordinate_table": {
                "type": "array",
                "description": "Daftar setiap fitur geometri beserta koordinat dunia kanonik (terpusat di X=0, Z=0, alas Y=0) & makro SIGER-DSL.",
                "items": {
                    "type": "object",
                    "required": ["name", "recommended_op", "exact_coordinates"],
                    "properties": {
                        "name": {"type": "string"},
                        "recommended_op": {"type": "string", "enum": ["triangular_gusset", "plate_or_flange_base", "upright_tab_or_web", "stepped_profile_extrude", "hole_pattern", "hole", "extrude", "cut_extrude", "fillet", "curved_eye_link", "vertical_cylindrical_hub", "open_u_slot_cut", "through_slot_or_groove", "tangent_lug_or_ear", "revolve", "cut_revolve", "hollow_revolve_vessel", "stepped_revolve_shaft", "sweep_cable_or_tube", "sweep", "loft", "pattern_linear", "pattern_circular", "mirror", "chamfer", "shell", "rib"]},
                        "plane": {"type": "string"},
                        "exact_coordinates": {"type": "string"},
                        "dimensions_used": {"type": "string"},
                        "locked_params": {"type": "object", "description": "Parameter makro yang dibuktikan callout, dalam unit sumber. Jangan masukkan perkiraan."},
                    },
                },
            },
            "printed_notes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Catatan khusus pada gambar (mis. '4-R10', '2-Ø8', '2-R3', 'Ø20').",
            },
            "symmetry_axes": {
                "type": "array",
                "items": {"type": "string", "enum": ["X=0", "Z=0"]},
                "description": "Bidang simetri geometris part pada Origin Kanonik (mis. ['Z=0'] bila simetris depan-belakang).",
            },
            "detail_checklist": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Daftar cek setiap detail mikro wajib beserta posisi & kedalaman eksaknya "
                    "(mis. 'Alur bawah 5x5 mm di X=[-35,-30], Y=[0,5], tembus penuh Z=[-25,+25]')."
                ),
            },
        },
    },
}


# New providers keep questions and answer alternatives together. Old saved ledgers remain readable.
BLUEPRINT_LEDGER_TOOL_SPEC["parameters"]["properties"]["clarification_questions"] = (
    BLUEPRINT_LEDGER_TOOL_SPEC["parameters"]["properties"]["clarification_suggestions"]
)
_required = BLUEPRINT_LEDGER_TOOL_SPEC["parameters"]["required"]
_required.remove("unresolved_dimensions")
_required.remove("clarification_suggestions")
_required.append("clarification_questions")
BLUEPRINT_LEDGER_TOOL_SPEC["parameters"]["properties"]["ribbed_lug_bracket"] = {
    "type":"object", "required":[*BRACKET_FIELDS,"head_rear_flush_with_base","stem_front_flush_with_head","front_corners_concentric"],
    "properties":{**{k:{"type":"number"} for k in BRACKET_FIELDS},
        **{k:{"type":"boolean","enum":[True]} for k in ("head_rear_flush_with_base","stem_front_flush_with_head","front_corners_concentric")}}}
_geometry_params = TECHNICAL_DSL_TOOL_SPEC["parameters"]["properties"]["components"]["items"]["properties"]["features"]["items"]["properties"]["params"]["properties"]
BLUEPRINT_LEDGER_TOOL_SPEC['parameters']['properties']['tapered_lug_bracket'] = {
    'type':'object', 'required':[*TAPERED_FIELDS,*TAPERED_FLAGS],
    'properties':{**{k:{'type':'number'} for k in TAPERED_FIELDS},
                  **{k:{'type':'boolean'} for k in TAPERED_FLAGS}}}
_feature_properties = BLUEPRINT_LEDGER_TOOL_SPEC["parameters"]["properties"]["features_coordinate_table"]["items"]["properties"]
_feature_properties.pop("locked_params", None)
_feature_properties["locked_dimensions"] = {"type":"array", "description":"Hanya dimensi fitur yang benar-benar terbukti. Jangan mengisi parameter lain dengan nol/default.",
    "items":{"type":"object", "required":["parameter","value"], "properties":{
        "parameter":{"type":"string","enum":[k for k,v in _geometry_params.items() if v.get("type")=="number"]},
        "value":{"type":"number"}}}}


def _remove_example_dimensions(schema):
    if isinstance(schema, dict):
        description = schema.get("description", "")
        if re.search(r"mis\.|misal|misalnya", description, re.I) and re.search(r"\d", description):
            schema.pop("description", None)
        for value in schema.values():
            _remove_example_dimensions(value)
    elif isinstance(schema, list):
        for value in schema:
            _remove_example_dimensions(value)


_remove_example_dimensions(BLUEPRINT_LEDGER_TOOL_SPEC["parameters"])


def _clean_pos_list(vals: Any, scale: float) -> list[float]:
    out: list[float] = []
    if not isinstance(vals, list):
        return out
    for v in vals:
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) and float(v) > 0:
            out.append(round(float(v) * scale, 4))
    return out


def validate_and_format_blueprint_ledger(raw_ledger: dict[str, Any], *, confirmed_questions=None) -> tuple[dict[str, Any], str]:
    """Verify additive chain sums in pure Python and format a locked canonical-origin prompt block for Pass 2."""
    if not isinstance(raw_ledger, dict):
        raise ValueError("Ledger gambar teknik harus objek JSON.")
    units = str(raw_ledger.get("units") or "mm").strip().lower()
    if units not in {"mm", "inch"}:
        raise ValueError("Unit gambar harus mm atau inch.")
    scale = 25.4 if units == "inch" else 1.0
    if "clarification_questions" in raw_ledger:
        records = raw_ledger["clarification_questions"]
        if not isinstance(records, list) or any(not isinstance(r, dict) or not r.get("question") for r in records):
            raise ValueError("clarification_questions harus daftar objek pertanyaan lengkap.")
        raw_ledger = {**raw_ledger, "unresolved_dimensions": [r["question"] for r in records],
                      "clarification_suggestions": records}
    questions = [str(q).strip() for q in raw_ledger.get("unresolved_dimensions", []) if str(q).strip()]
    evidence = raw_ledger.get("dimension_evidence", [])
    if not isinstance(evidence, list):
        raise ValueError("dimension_evidence harus daftar bukti dimensi.")
    for evidence_index, row in enumerate(evidence):
        if not isinstance(row, dict):
            raise ValueError("Bukti dimensi harus objek.")
        # Repair only a missing annotation when the record already explicitly quotes
        # the exact numeric callout. No dimension or interpretation is guessed here.
        if not row.get("status") and type(row.get("value")) in (int, float) and row.get("evidence") and row.get("meaning"):
            quoted = re.search(r"(?:callout|angka|dimensi)\s+(?:[Øø⌀Rr]\s*)?(\d+(?:[.,]\d+)?)", str(row["evidence"]), re.I)
            if quoted and math.isclose(float(quoted[1].replace(",", ".")), row["value"], abs_tol=1e-9):
                row["status"] = "printed"
        if row.get("status") == "uncertain":
            questions.append(f"Berapa {row.get('meaning') or row.get('parameter')} pada fitur {row.get('feature')} (tampak {row.get('view')})?")
        elif row.get("status") not in {"printed", "derived", "confirmed"} or not row.get("evidence") or not row.get("meaning"):
            raise ValueError(f"dimension_evidence[{evidence_index}] {row.get('feature')}.{row.get('parameter')}: status={row.get('status')!r}, evidence dan meaning wajib terisi. Gunakan printed/derived/uncertain/confirmed.")
        elif type(row.get("value")) not in (float, int) or not math.isfinite(row["value"]):
            raise ValueError("Nilai bukti dimensi harus angka terbatas.")
    if questions:
        proven = {(r.get("feature"), r.get("parameter")) for r in evidence
                  if r.get("status") in {"printed", "derived", "confirmed"}}
        suggestions = [dict(r) for r in (raw_ledger.get("clarification_suggestions") or []) if isinstance(r, dict)]
        for suggestion in suggestions:
            if (suggestion.get("feature"), suggestion.get("parameter")) in proven:
                suggestion["resolution"] = "derived"
        error = BlueprintNeedsClarification(list(dict.fromkeys(questions)), suggestions)
        eligible = clarification_rows(error)
        if eligible:
            normalize = lambda text: re.sub(r"\W+", " ", str(text)).casefold().strip()
            known = {normalize(q) for q in (confirmed_questions or [])}
            if any(normalize(row["question"]) in known for row in eligible):
                raise ValueError("Pertanyaan sudah dijawab pengguna. Terapkan jawaban terkonfirmasi pada ledger sebelum melanjutkan.")
            raise error
        # Suppressed questions still require complete, proven dimensions below.
        if any(row.get("status") == "uncertain" for row in evidence):
            raise ValueError("Ketidakpastian nonkritis harus diselesaikan dari bukti atau dikeluarkan dari parameter wajib.")

    def _resolve_axis(chain_key: str, total_key: str) -> tuple[list[float], float, str | None]:
        chain = _clean_pos_list(raw_ledger.get(chain_key), scale)
        raw_tot = raw_ledger.get(total_key)
        tot = round(float(raw_tot) * scale, 4) if isinstance(raw_tot, (int, float)) and float(raw_tot) > 0 else 0.0
        note: str | None = None
        if len(chain) >= 2:
            chain_sum = round(sum(chain), 4)
            if tot > 0 and abs(chain_sum - tot) > 0.5 and evidence:
                if any(r.get("status") in {"printed", "confirmed", "derived"} and type(r.get("value")) in (int, float)
                       and math.isclose(r["value"] * scale, tot, abs_tol=0.05) for r in evidence):
                    return [], tot, "Rantai tumpang tindih/parsial diabaikan; ukuran total terverifikasi dipertahankan."
                if tot > chain_sum + 0.5 and abs(tot - round(tot)) > 1e-3:
                    return [], tot, "Rantai parsial diabaikan; ukuran total proyeksi trigonometri dipertahankan."
                raise BlueprintNeedsClarification([f"Rantai {chain_key} berjumlah {chain_sum:g} mm tetapi ukuran total {tot:g} mm. Berapa ukuran yang benar pada gambar?"])
            if tot <= 0.0 or abs(chain_sum - tot) > 0.5:
                note = f"Koreksi aritmatika otomatis: {' + '.join(f'{c:g}' for c in chain)} = {chain_sum:g} mm (menggantikan {tot:g} mm)."
                tot = chain_sum
        return chain, tot, note

    x_chain, x_tot, x_note = _resolve_axis("x_chain_mm", "x_total_mm")
    y_chain, y_tot, y_note = _resolve_axis("y_chain_mm", "y_total_mm")
    z_chain, z_tot, z_note = _resolve_axis("z_chain_mm", "z_total_mm")
    # Pure-Python bounding-span check: if a base plate defines depth_2d_mm = D (Z in [-D/2, +D/2])
    # and a front-plane boss extrudes in +Z to offset_plane_mm + thickness_mm > D/2, widen z_tot to match.
    if raw_ledger.get("geometry_family") in (None, "general") and isinstance(raw_ledger.get("features_coordinate_table"), list):
        base_d = None
        max_z_ext = None
        for f_row in raw_ledger["features_coordinate_table"]:
            if not isinstance(f_row, dict):
                continue
            r_locks = ({d["parameter"]: d["value"] * scale for d in f_row.get("locked_dimensions", []) if isinstance(d, dict) and "parameter" in d and type(d.get("value")) in (int, float)}
                       if "locked_dimensions" in f_row else {})
            if f_row.get("recommended_op") == "plate_or_flange_base" and type(r_locks.get("depth_2d_mm")) in (int, float):
                base_d = float(r_locks["depth_2d_mm"])
            if str(f_row.get("plane") or "").strip().lower().startswith("front") and f_row.get("recommended_op") in {"extrude", "tangent_lug_or_ear", "upright_tab_or_web"}:
                off_z = r_locks.get("offset_plane_mm")
                th_z = r_locks.get("thickness_mm", r_locks.get("depth_mm"))
                if type(off_z) in (int, float) and type(th_z) in (int, float) and th_z > 0:
                    z_end = float(off_z) + float(th_z)
                    max_z_ext = z_end if max_z_ext is None else max(max_z_ext, z_end)
        if base_d and max_z_ext is not None and max_z_ext > base_d * 0.5 + 1e-3:
            implied_z = round((base_d * 0.5) + max_z_ext, 4)
            if abs(z_tot - base_d) < 0.05 and implied_z > z_tot:
                z_tot = implied_z
                z_chain = []
    if raw_ledger.get("geometry_family") == "tapered_lug_bracket":
        dims={k:(v*scale if k.endswith('_mm') and type(v) in (int,float) else v)
              for k,v in (raw_ledger.get('tapered_lug_bracket') or {}).items()}
        solved=build_tapered_bracket(dims)['components'][0]['envelope_mm']
        x_tot,y_tot,z_tot=solved['x'],solved['y'],solved['z']
        x_chain,y_chain,z_chain=[],[],[]
    if raw_ledger.get("geometry_family") == "ribbed_lug_bracket" and isinstance(raw_ledger.get("ribbed_lug_bracket"),dict):
        dims={k:(v*scale if k.endswith("_mm") and type(v) in (int,float) else v)
              for k,v in raw_ledger["ribbed_lug_bracket"].items()}
        solved=build_ribbed_bracket(dims)["components"][0]["envelope_mm"]
        # The envelope is derived from the confirmed feature sizes; do not ask the
        # model to repeat a head-centre-plus-radius calculation in another API call.
        x_tot,y_tot,z_tot=solved["x"],solved["y"],solved["z"]
        if x_chain and abs(sum(x_chain)-x_tot)>0.05: x_chain=[]
        if y_chain and abs(sum(y_chain)-y_tot)>0.05: y_chain=[]
        if z_chain and abs(sum(z_chain)-z_tot)>0.05: z_chain=[]

    view_map = raw_ledger.get("view_axis_mapping") if isinstance(raw_ledger.get("view_axis_mapping"), dict) else {}
    hx = round(x_tot * 0.5, 4)
    hz = round(z_tot * 0.5, 4)

    normalized = {
        "height_datum_audit": raw_ledger.get("height_datum_audit"),
        "dimension_evidence": evidence,
        "unresolved_dimensions": [],
        "part_title": str(raw_ledger.get("part_title") or "Part_Gambar_Teknik").strip(),
        "units": "mm",
        "source_units": units,
        "views_detected": [str(v).strip() for v in (raw_ledger.get("views_detected") or []) if str(v).strip()],
        "view_axis_mapping": {str(k): str(v).strip() for k, v in view_map.items() if str(v).strip()},
        "x_chain_mm": x_chain,
        "x_total_mm": x_tot,
        "y_chain_mm": y_chain,
        "y_total_mm": y_tot,
        "z_chain_mm": z_chain,
        "z_total_mm": z_tot,
        "origin_convention": str(
            raw_ledger.get("origin_convention")
            or f"Origin Kanonik Terpusat: X ∈ [{-hx:g}, +{hx:g}], Y ∈ [0, {y_tot:g}], Z ∈ [{-hz:g}, +{hz:g}]"
        ).strip(),
        "features_coordinate_table": [
            f for f in (raw_ledger.get("features_coordinate_table") or []) if isinstance(f, dict)
        ],
        "printed_notes": [str(n).strip() for n in (raw_ledger.get("printed_notes") or []) if str(n).strip()],
        "symmetry_axes": [
            str(ax).strip().upper()
            for ax in (raw_ledger.get("symmetry_axes") or [])
            if str(ax).strip().upper() in {"X=0", "Z=0"}
        ],
        "detail_checklist": [
            str(item).strip() for item in (raw_ledger.get("detail_checklist") or []) if str(item).strip()
        ],
    }
    normalized["features_coordinate_table"] = json.loads(json.dumps(normalized["features_coordinate_table"]))
    for row in normalized["features_coordinate_table"]:
        fop_row = str(row.get("recommended_op") or "").strip().lower()
        if "locked_dimensions" in row and isinstance(row["locked_dimensions"], list):
            locks: dict[str, Any] = {}
            diam_vals: list[float] = []
            for d in row["locked_dimensions"]:
                if not (isinstance(d, dict) and "parameter" in d and "value" in d):
                    continue
                pk, pv = str(d["parameter"]), d["value"]
                if pk == "diameter_mm" and type(pv) in (int, float):
                    diam_vals.append(float(pv))
                locks[pk] = pv
            if len(diam_vals) > 1:
                locks["outer_diameter_mm"] = max(diam_vals)
                locks["diameter_mm"] = max(diam_vals)
                if fop_row in {"revolve", "stepped_revolve_shaft"} and min(diam_vals) > 0:
                    locks["bore_diameter_mm"] = min(diam_vals)
        else:
            locks = dict(row.get("locked_params") or {})
        if fop_row in {"revolve", "stepped_revolve_shaft"}:
            od_est = float(locks.get("outer_diameter_mm") or locks.get("diameter_mm") or 0.0)
            if od_est > 0 and type(locks.get("radius_mm")) in (int, float) and float(locks["radius_mm"]) < od_est * 0.25:
                locks.pop("radius_mm", None)
        if fop_row in {"extrude", "cut_extrude", "revolve", "cut_revolve"}:
            for incompat_k in ("root_profile_radius_mm", "root_fillet_radius_mm", "spacing_mm", "start_v_mm", "height_v_mm", "start_u_mm", "width_u_mm"):
                locks.pop(incompat_k, None)
            if fop_row in {"extrude", "revolve"}:
                locks.pop("count", None)
        row["locked_params"] = {k: (v * scale if k.endswith("_mm") and type(v) in (int, float) else v)
                                for k, v in locks.items() if k.endswith("_mm") or k in {
                                    "plane", "normal_axis", "count", "mid_plane", "direction", "end"}}

    lines: list[str] = [
        "[TABEL DIMENSI & KOORDINAT TERKUNCI — PASS 1 GAMBAR TEKNIK v5.3]",
        f"- Part: {normalized['part_title']} | Tampak terbaca: {', '.join(normalized['views_detected']) or 'ortogonal'}",
        f"- Amplop Terverifikasi (X × Y × Z): **{x_tot:g} × {y_tot:g} × {z_tot:g} mm**",
    ]
    if x_chain:
        lines.append(f"  - Rantai X: {' + '.join(f'{c:g}' for c in x_chain)} = {x_tot:g} mm" + (f" ({x_note})" if x_note else ""))
    if y_chain:
        lines.append(f"  - Rantai Y: {' + '.join(f'{c:g}' for c in y_chain)} = {y_tot:g} mm" + (f" ({y_note})" if y_note else ""))
    if z_chain:
        lines.append(f"  - Rantai Z: {' + '.join(f'{c:g}' for c in z_chain)} = {z_tot:g} mm" + (f" ({z_note})" if z_note else ""))

    if normalized["view_axis_mapping"]:
        lines.append("- Korespondensi Sumbu Proyeksi 3-Tampak:")
        for vk, vv in normalized["view_axis_mapping"].items():
            lines.append(f"  - `{vk}`: {vv}")

    lines.extend(
        [
            f"- **KONVENSI ORIGIN KANONIK & PENEMPATAN ALAS (`plate_or_flange_base`):**",
            f"  - **`X ∈ [{-hx:g}, +{hx:g}] mm`** (Tepi kiri = `{-hx:g}`, Tepi kanan = `+{hx:g}`).",
            f"  - **`Y ∈ [0, {y_tot:g}] mm`** (Bidang alas terbawah = `0`, puncak tertinggi = `{y_tot:g}`).",
            f"  - **`Z` berpusat pada pelat alas utama**: jika `plate_or_flange_base` memiliki `depth_2d_mm = D_alas` di pusat `(0,0)`, maka alas berada di `Z ∈ [-D_alas/2, +D_alas/2]` (depan = `-D_alas/2`, belakang = `+D_alas/2`). Bila ada boss/bahu belakang menonjol `+ΔZ` melewati belakang alas, boss tersebut berada di `Z ∈ [+D_alas/2, +D_alas/2 + ΔZ]` sehingga total bentang `Z` tepat `D_alas + ΔZ = {z_tot:g} mm`! Jangan menggeser kuping belakang ke tengah alas!",
        ]
    )

    if normalized["features_coordinate_table"]:
        lines.append("- Daftar Fitur & Koordinat Wajib:")
        for idx, feat in enumerate(normalized["features_coordinate_table"], start=1):
            fname = feat.get("name") or f"fitur_{idx}"
            fop = feat.get("recommended_op") or ""
            fpl = feat.get("plane") or ""
            fcoords = feat.get("exact_coordinates") or ""
            fdims = feat.get("dimensions_used") or ""
            if feat.get("locked_params"):
                lines.append(f"  Parameter terkunci untuk id={fname}: " + json.dumps(feat["locked_params"], ensure_ascii=False))
            lines.append(f"  {idx}. `{fname}` ({fop} di `{fpl}`): {fcoords}" + (f" [Ukuran: {fdims}]" if fdims else ""))

    if normalized["printed_notes"]:
        lines.append("- Catatan Tercetak: " + "; ".join(normalized["printed_notes"]))
    if normalized["symmetry_axes"]:
        lines.append("- Simetri Wajib Part: " + ", ".join(normalized["symmetry_axes"]) + " (semua fitur potong tembus wajib menjaga kesimetrian ini!).")
    if normalized["detail_checklist"]:
        lines.append("- Daftar Cek Detail Mikro Wajib (0 Detail Boleh Hilang/Salah Posisi):")
        for d_idx, item in enumerate(normalized["detail_checklist"], start=1):
            lines.append(f"  {d_idx}. {item}")

    lines.extend([
        "Bidang SOLIDWORKS: front=(X,Y), top=(X,-Z), right=(-Z,Y). Ekstrusi masing-masing +Z,+Y,+X.",
        "Gunakan makro sesuai fitur: vertical_cylindrical_hub untuk silinder Y, upright_tab_or_web untuk kuping;",
        "open_u_slot_cut untuk slot U terbuka, through_slot_or_groove untuk alur tembus, stepped_profile_extrude untuk profil tertutup.",
        "Tidak ada ukuran contoh/default. Setiap ukuran dan datum berasal dari ledger di atas.",
    ])

    raw_link = raw_ledger.get("curved_eye_link")
    family = raw_ledger.get("geometry_family")
    # Older providers may emit optional objects even when they do not apply.
    # A bracket's own feature evidence must never activate the link-specific rules.
    bracket_evidence = re.search(r"bracket|kuping\s+tegak|upright", normalized["part_title"],re.I) or any(
        f.get("recommended_op") in {"upright_tab_or_web","tangent_lug_or_ear"}
        for f in normalized["features_coordinate_table"])
    if family in {"general","ribbed_lug_bracket","tapered_lug_bracket"} or (family is None and bracket_evidence):
        raw_link = None
    elif family not in (None,"curved_eye_link"):
        raise ValueError("geometry_family gambar tidak dikenal; gunakan general atau curved_eye_link.")
    if family == "curved_eye_link" and not isinstance(raw_link,dict):
        raise ValueError("Keluarga curved_eye_link memerlukan dimensi sumber curved_eye_link.")
    normalized["geometry_family"] = family or ("curved_eye_link" if isinstance(raw_link,dict) else "general")
    if family == 'tapered_lug_bracket':
        raw_bracket=source_parameters(raw_ledger.get('tapered_lug_bracket') or {})
        bracket={k:(v*scale if k.endswith('_mm') and type(v) in (int,float) else v) for k,v in raw_bracket.items()}
        build_tapered_bracket(bracket)
        normalized['tapered_lug_bracket']=bracket
    if family == "ribbed_lug_bracket":
        raw_bracket = raw_ledger.get("ribbed_lug_bracket")
        if not isinstance(raw_bracket,dict):
            raise ValueError("Parameter sumber ribbed_lug_bracket wajib terisi.")
        bracket = {k: (v*scale if k.endswith("_mm") and type(v) in (int,float) else v) for k,v in raw_bracket.items()}
        reference = build_ribbed_bracket(bracket)
        envelope = reference["components"][0]["envelope_mm"]
        if any(not math.isclose(normalized[f"{a}_total_mm"],v,abs_tol=0.05) for a,v in envelope.items()):
            raise ValueError(f"Amplop bracket harus sesuai dimensi pusat dan kepala: {envelope}.")
        normalized["ribbed_lug_bracket"] = bracket

    if re.search(r"connecting\s+link|twin[ -]eye|link\s+dua\s+mata", normalized["part_title"], re.I) and not isinstance(raw_link,dict):
        raise ValueError("Link dua mata memerlukan curved_eye_link dengan dimensi sumber terstruktur; baca ulang gambar.")
    if isinstance(raw_link, dict):
        link = {k: (float(v)*scale if type(v) in (int,float) and k.endswith("_mm") else v)
                for k,v in raw_link.items()}
        if isinstance(link.get("keyway"),dict):
            link["keyway"] = {k:(float(v)*scale if type(v) in (int,float) and k.endswith("_mm") else v)
                              for k,v in link["keyway"].items()}
        for note in normalized["printed_notes"]:
            for count,radius in re.findall(r"(\d+)\s*[-×x]\s*R\s*(\d+(?:\.\d+)?)",note,re.I):
                radius = float(radius)*scale
                if int(count)==4 and math.isclose(radius,link.get("opening_fillet_mm",0)):
                    continue
                if link.get("thickness_fillet_radius_mm") not in (None,radius) or link.get("thickness_fillet_count") not in (None,int(count)):
                    raise ValueError("Callout fillet tercetak bertentangan dengan ledger link.")
                link["thickness_fillet_radius_mm"],link["thickness_fillet_count"] = radius,int(count)
        geometry = solve_curved_link(link)
        normalized["curved_eye_link"] = link
        normalized["derived_link_geometry"] = {k:v for k,v in geometry.items() if not k.endswith("entities")}
        for axis,value in geometry["envelope_mm"].items():
            normalized[f"{axis}_total_mm"] = value
            normalized[f"{axis}_chain_mm"] = []
        normalized["origin_convention"] = "X dan Z terpusat amplop busur tangen; Y=0 di alas mata."
        normalized["symmetry_axes"] = []
        # Replace the generic coordinate text: its earlier numbers came from the unverified LLM ledger.
        lines = ["[LEDGER LINK DUA MATA — DIMENSI SUMBER & HASIL ANALITIK TERKUNCI]",
                 json.dumps({"curved_eye_link":link,"derived_geometry":normalized["derived_link_geometry"]},ensure_ascii=False),
                 "Gunakan SATU node curved_eye_link dengan params persis curved_eye_link, mode unified. "
                 "Makro membentuk busur R atas/bawah, dua rusuk, 4 fillet bukaan, mata, bore dan keyway. "
                 "Jangan pakai spline, silinder terpisah, atau menebak kedalaman keyway. "
                 "Fillet transisi ketebalan (mis. 6-R2) harus menjadi node fillet terpisah dengan target edge yang sesuai tampak; "
                 "Pilih target dari transition_edge_candidates_mm sesuai callout sumber, memakai {type:'edge',at:[x,y,z]}. "
                 "DILARANG mengarang @link.transition_edge_01 atau nama bernomor lain; kandidat bukan perintah membulatkan semuanya. "
                 "jangan menganggap sudah dibuat oleh makro profil. Jangan deklarasi simetri Z=0 untuk kontur asimetris."]
    if any(not math.isfinite(normalized[f"{a}_total_mm"]) or normalized[f"{a}_total_mm"]<=0 for a in "xyz"):
        # Pure-Python axisymmetric envelope recovery when 2 circular axes equal D > 0 and axial height was recorded in evidence
        pos_axes = [a for a in "xyz" if math.isfinite(normalized[f"{a}_total_mm"]) and normalized[f"{a}_total_mm"] > 0]
        zero_axes = [a for a in "xyz" if not (math.isfinite(normalized[f"{a}_total_mm"]) and normalized[f"{a}_total_mm"] > 0)]
        if len(pos_axes) == 2 and len(zero_axes) == 1 and math.isclose(normalized[f"{pos_axes[0]}_total_mm"], normalized[f"{pos_axes[1]}_total_mm"], abs_tol=1e-2):
            axial_cands = [
                float(ev["value"])
                for ev in normalized["dimension_evidence"]
                if isinstance(ev.get("value"), (int, float))
                and float(ev["value"]) > 0
                and str(ev.get("parameter") or "") in {"height_mm", "length_mm", "depth_mm", "thickness_mm", "total_height_mm"}
                and re.search(r"total|keseluruhan|overall|aksial", f"{ev.get('meaning','')} {ev.get('evidence','')}", re.I)
            ]
            if axial_cands:
                ax_val = max(axial_cands)
                z_ax = zero_axes[0]
                normalized[f"{z_ax}_total_mm"] = ax_val
    if any(not math.isfinite(normalized[f"{a}_total_mm"]) or normalized[f"{a}_total_mm"]<=0 for a in "xyz"):
        raise ValueError("Amplop gambar teknik X/Y/Z belum terbaca sebagai ukuran positif finite.")
    return normalized, "\n".join(lines)


def validate_program_against_blueprint(program: dict[str, Any], ledger: dict[str, Any] | None) -> None:
    """Enforce source geometry before execution and again after visual refinement."""
    if ledger and (ledger.get("ribbed_lug_bracket") or ledger.get('tapered_lug_bracket')):
        reference=(build_tapered_bracket(ledger['tapered_lug_bracket']) if ledger.get('tapered_lug_bracket')
                   else build_ribbed_bracket(ledger["ribbed_lug_bracket"]))
        expected=reference["components"][0]["features"]
        actual=[n for c in program["components"] for n in c["features"]]
        if program["mode"]!="unified" or len(program["components"])!=1 or len(expected)!=len(actual):
            raise ValueError("Bracket parametrik wajib satu part dengan seluruh fitur sumber.")
        for want,got in zip(expected,actual):
            if want["id"]!=got["id"] or want["op"]!=got["op"] or want["params"]!=got["params"]:
                raise ValueError(f"Geometri bracket terkunci: {want['id']} harus mempertahankan dimensi dan datum sumber.")
        return
    if ledger:
        nodes = [n for c in program["components"] for n in c["features"]]
        if len(program["components"]) == 1 and not ledger.get("curved_eye_link"):
            envelope = program["components"][0].get("envelope_mm") or program.get("overall_envelope_mm") or {}
            for axis in ("x", "y", "z"):
                expected = ledger.get(f"{axis}_total_mm")
                if expected and (type(envelope.get(axis)) not in (float, int) or
                                 not math.isclose(envelope[axis], expected, abs_tol=0.01)):
                    raise ValueError(f"Amplop sumber sumbu {axis.upper()} harus {expected:g} mm.")
        dimension_errors = []
        for feature in ledger.get("features_coordinate_table", []):
            locks = feature.get("locked_params") or {}
            rec_op = str(feature.get("recommended_op") or "").strip().lower()
            require_presence = bool(locks) or rec_op in {
                "cut_extrude",
                "hole",
                "hole_pattern",
                "open_u_slot_cut",
                "through_slot_or_groove",
            }
            if not require_presence:
                continue
            matches = [n for n in nodes if n["id"].casefold() == sanitize_identifier(feature["name"]).casefold()]
            if not locks:
                if not matches:
                    dimension_errors.append(
                        f"Fitur pemotong/rongga sumber '{feature['name']}' ({rec_op}) pada features_coordinate_table wajib disertakan dalam program."
                    )
                continue
            if not matches and feature.get("recommended_op") == "fillet":
                radius = locks.get("radius_mm")
                if type(radius) in (int, float) and set(locks) <= {"radius_mm", "count"}:
                    if re.search(r"root|akar|kaki", feature["name"], re.I) and locks.get("count", 2) == 2:
                        if any(n["op"] == "upright_tab_or_web" and n["params"].get("root_profile_radius_mm") == radius for n in nodes):
                            continue
                    if re.search(r"corner|sudut", f"{feature['name']} {feature.get('exact_coordinates', '')}", re.I):
                        if any(
                            n["op"] == "plate_or_flange_base"
                            and (
                                math.isclose(float(n["params"].get("front_corner_radius_mm") or 0.0), float(radius), abs_tol=1e-3)
                                or math.isclose(float(n["params"].get("corner_radius_mm") or 0.0), float(radius), abs_tol=1e-3)
                            )
                            for n in nodes
                        ):
                            continue
            if not matches and rec_op in {"hole", "hole_pattern"}:
                want_d = locks.get("diameter_mm", locks.get("hole_diameter_mm"))
                want_cnt = int(locks["count"]) if type(locks.get("count")) in (int, float) else None
                if type(want_d) in (int, float) and set(locks) <= {"diameter_mm", "hole_diameter_mm", "count"}:
                    if any(
                        n["op"] == "extrude"
                        and sum(
                            1
                            for e in (n["params"].get("entities") or [])
                            if (e or {}).get("kind") == "circle" and math.isclose(float(e.get("diameterMm", 0.0)), float(want_d), abs_tol=1e-3)
                        )
                        >= (want_cnt or 1)
                        for n in nodes
                    ):
                        continue
            if len(matches) != 1:
                dimension_errors.append(f"Fitur sumber '{feature['name']}' wajib hadir tepat satu kali dengan id yang sama.")
                continue
            node = matches[0]
            # recommended_op is a construction suggestion, not a printed dimension.
            # Equivalent raw extrusions and macros may legitimately build the same profile.
            actual_params = dict(node["params"])
            if node["op"] in {"hole", "hole_pattern"}:
                actual_params.setdefault("hole_diameter_mm", actual_params.get("diameter_mm"))
                c2_first = (
                    actual_params["center"]
                    if isinstance(actual_params.get("center"), (list, tuple)) and len(actual_params["center"]) >= 2
                    else (
                        actual_params["centers"][0]
                        if isinstance(actual_params.get("centers"), list) and actual_params["centers"] and len(actual_params["centers"][0]) >= 2
                        else None
                    )
                )
                if c2_first is not None:
                    u_val = float(c2_first[0])
                    v_val = float(c2_first[1])
                    if type(locks.get("center_u_mm")) in (int, float) and math.isclose(abs(u_val), float(locks["center_u_mm"]), abs_tol=1e-3):
                        actual_params.setdefault("center_u_mm", float(locks["center_u_mm"]))
                    else:
                        actual_params.setdefault("center_u_mm", u_val)
                    if type(locks.get("hole_center_u_mm")) in (int, float) and math.isclose(abs(u_val), float(locks["hole_center_u_mm"]), abs_tol=1e-3):
                        actual_params.setdefault("hole_center_u_mm", float(locks["hole_center_u_mm"]))
                    else:
                        actual_params.setdefault("hole_center_u_mm", u_val)
                    for dist_k in ("center_depth_v_mm", "distance_mm", "radial_distance_mm", "offset_mm"):
                        if type(locks.get(dist_k)) in (int, float):
                            if math.isclose(abs(u_val), float(locks[dist_k]), abs_tol=1e-3) or math.isclose(abs(v_val), float(locks[dist_k]), abs_tol=1e-3):
                                actual_params.setdefault(dist_k, float(locks[dist_k]))
                    actual_params.setdefault("center_v_mm", v_val)
                    actual_params.setdefault("hole_center_v_mm", v_val)
                    if "count" not in actual_params and type(locks.get("count")) in (int, float):
                        seed_n = len(actual_params["centers"]) if isinstance(actual_params.get("centers"), list) and actual_params["centers"] else 1
                        pat_mult = 1
                        nid_cf = str(node.get("id") or "").casefold()
                        for other_n in nodes:
                            if other_n.get("op") in {"pattern_circular", "pattern_linear", "mirror"}:
                                op_p = other_n.get("params") or {}
                                refs_cf = {str(r or "").strip().lstrip("@").split(".", 1)[0].casefold() for r in (op_p.get("features") or [])}
                                if nid_cf in refs_cf:
                                    pat_mult *= (2 if other_n.get("op") == "mirror" else int(op_p.get("count", 1) or 1))
                        want_cnt = int(locks["count"])
                        if want_cnt in {seed_n * pat_mult, 2 * seed_n * pat_mult}:
                            actual_params["count"] = want_cnt
                pts3 = actual_params.get("points_3d")
                zs_world: list[float] = []
                if isinstance(pts3, list) and pts3:
                    actual_params.setdefault("count", len(pts3))
                    xs = [float(p[0]) for p in pts3 if isinstance(p, (list, tuple)) and len(p) >= 3]
                    ys_world = [float(p[1]) for p in pts3 if isinstance(p, (list, tuple)) and len(p) >= 3]
                    zs_world = [float(p[2]) for p in pts3 if isinstance(p, (list, tuple)) and len(p) >= 3]
                    if ys_world and (max(ys_world) - min(ys_world)) < 1e-3:
                        actual_params.setdefault("center_v_mm", round(ys_world[0], 4))
                        actual_params.setdefault("hole_center_v_mm", round(ys_world[0], 4))
                    if len(xs) >= 2 and "hole_center_u_mm" not in actual_params:
                        span_x = round(max(xs) - min(xs), 4)
                        half_x = round(abs(xs[0]), 4)
                        lock_u = locks.get("hole_center_u_mm")
                        if type(lock_u) in (int, float) and math.isclose(lock_u, span_x, abs_tol=1e-3):
                            actual_params["hole_center_u_mm"] = span_x
                        elif type(lock_u) in (int, float) and math.isclose(lock_u, half_x, abs_tol=1e-3):
                            actual_params["hole_center_u_mm"] = half_x
                elif str(actual_params.get("on", actual_params.get("plane")) or "").strip().lower() == "top":
                    c2_list = actual_params.get("centers") or ([actual_params["center"]] if isinstance(actual_params.get("center"), (list, tuple)) else [])
                    zs_world = [-float(c[1]) for c in c2_list if isinstance(c, (list, tuple)) and len(c) >= 2]
                if zs_world and (max(zs_world) - min(zs_world)) < 1e-3:
                    actual_params.setdefault("center_z_mm", round(zs_world[0], 4))
                    coord_txt = str(feature.get("exact_coordinates") or "")
                    z_matches = re.findall(r"(?<![A-Za-z0-9_±])Z\s*=\s*([+-]?\d+(?:\.\d+)?)(?!\s*\.\.)", coord_txt)
                    if z_matches and "Z=±" not in coord_txt.replace(" ", "") and "Z=+/-" not in coord_txt.replace(" ", ""):
                        z_vals = {round(float(z_s), 4) for z_s in z_matches}
                        if len(z_vals) == 1:
                            z_exp = next(iter(z_vals))
                            if abs(z_exp) > 1e-3 and math.isclose(zs_world[0], -z_exp, abs_tol=1e-3):
                                dimension_errors.append(
                                    f"Koordinat Z '{feature['name']}' terbalik tanda: ledger menetapkan Z={z_exp:g}, didapat Z={zs_world[0]:g} "
                                    "(ingat points_3d memakai koordinat dunia 3D [X, Y, Z] murni; konvensi v=-Z HANYA untuk sketsa 2D pada plane='top'!)."
                                )
                if str(actual_params.get("end") or "through_all").lower() in {"through_all", "through_all_both"}:
                    if "depth_mm" not in actual_params and type(actual_params.get("face_elevation_mm")) in (int, float):
                        actual_params["depth_mm"] = actual_params["face_elevation_mm"]
                if actual_params.get("end") == "blind" and actual_params.get("hole_type", "drill") in {"drill", "simple"}:
                    actual_params.setdefault("cbore_diameter_mm", actual_params.get("diameter_mm"))
                    actual_params.setdefault("cbore_depth_mm", actual_params.get("depth_mm"))
            if isinstance(actual_params.get("plane_origin_3d"), (list, tuple)) and len(actual_params["plane_origin_3d"]) >= 3:
                po3 = [float(v) for v in actual_params["plane_origin_3d"][:3]]
                actual_params.setdefault("center_x_mm", round(po3[0], 4))
                actual_params.setdefault("center_v_mm", round(po3[1], 4))
                actual_params.setdefault("center_z_mm", round(po3[2], 4))
            if node["op"] == "upright_tab_or_web":
                actual_params.setdefault("diameter_mm", actual_params.get("hole_diameter_mm"))
                actual_params.setdefault("bore_diameter_mm", actual_params.get("hole_diameter_mm"))
                actual_params.setdefault("radius_mm", actual_params.get("top_corner_radius_mm"))
                actual_params.setdefault("outer_radius_mm", actual_params.get("top_corner_radius_mm"))
                actual_params.setdefault("depth_mm", actual_params.get("thickness_mm"))
                actual_params.setdefault("depth_2d_mm", actual_params.get("thickness_mm"))
                if type(actual_params.get("top_v_mm")) in (int, float):
                    bv = float(actual_params.get("base_v_mm", 0.0) or 0.0)
                    tv = float(actual_params["top_v_mm"])
                    if type(locks.get("height_mm")) in (int, float) and math.isclose(float(locks["height_mm"]), tv, abs_tol=1e-3):
                        actual_params.setdefault("height_mm", round(tv, 4))
                    else:
                        actual_params.setdefault("height_mm", round(tv - bv, 4))
            if node["op"] == "tangent_lug_or_ear":
                actual_params.setdefault("radius_mm", actual_params.get("outer_radius_mm"))
                actual_params.setdefault("top_corner_radius_mm", actual_params.get("outer_radius_mm"))
                actual_params.setdefault("outer_diameter_mm", float(actual_params["outer_radius_mm"]) * 2.0 if type(actual_params.get("outer_radius_mm")) in (int, float) else None)
                actual_params.setdefault("bore_diameter_mm", actual_params.get("hole_diameter_mm"))
                actual_params.setdefault("diameter_mm", actual_params.get("hole_diameter_mm"))
                actual_params.setdefault("hole_center_v_mm", actual_params.get("center_v_mm"))
                actual_params.setdefault("hole_center_u_mm", actual_params.get("center_u_mm", 0.0))
                actual_params.setdefault("center_x_mm", actual_params.get("center_u_mm", 0.0))
                actual_params.setdefault("width_mm", actual_params.get("base_width_mm"))
                actual_params.setdefault("depth_mm", actual_params.get("thickness_mm"))
            if node["op"] == "vertical_cylindrical_hub":
                actual_params.setdefault("diameter_mm", actual_params.get("outer_diameter_mm"))
                actual_params.setdefault("hole_diameter_mm", actual_params.get("bore_diameter_mm"))
                actual_params.setdefault("depth_mm", actual_params.get("height_mm"))
                actual_params.setdefault("width_mm", actual_params.get("slot_width_mm"))
                actual_params.setdefault("slot_width_mm", actual_params.get("width_mm"))
                if type(actual_params.get("base_y_mm")) in (int, float) and type(actual_params.get("height_mm")) in (int, float):
                    top_hub_y = round(float(actual_params["base_y_mm"]) + float(actual_params["height_mm"]), 4)
                    actual_params.setdefault("top_v_mm", top_hub_y)
                    if type(locks.get("height_mm")) in (int, float) and math.isclose(float(locks["height_mm"]), top_hub_y, abs_tol=1e-3):
                        actual_params["height_mm"] = top_hub_y
            if node["op"] == "open_u_slot_cut":
                actual_params.setdefault("width_mm", actual_params.get("slot_width_mm"))
                actual_params.setdefault("slot_width_mm", actual_params.get("width_mm"))
                tv_u = actual_params.get("open_edge_v_mm", actual_params.get("top_v_mm"))
                bv_u = actual_params.get("base_v_mm", actual_params.get("bottom_v_mm"))
                dv_u = actual_params.get(
                    "total_depth_v_mm",
                    actual_params.get(
                        "depth_v_mm",
                        actual_params.get(
                            "slot_depth_mm",
                            actual_params.get("depth_mm", actual_params.get("height_mm", actual_params.get("cut_depth_mm"))),
                        ),
                    ),
                )
                if type(dv_u) not in (int, float) and type(tv_u) in (int, float) and type(bv_u) in (int, float):
                    dv_u = round(abs(float(tv_u) - float(bv_u)), 4)
                if type(dv_u) in (int, float):
                    actual_params.setdefault("height_mm", float(dv_u))
                    actual_params.setdefault("depth_mm", float(dv_u))
                    actual_params.setdefault("depth_v_mm", float(dv_u))
                    actual_params.setdefault("cut_depth_mm", float(dv_u))
            if node["op"] == "through_slot_or_groove":
                w_ts = actual_params.get("width_mm", actual_params.get("width_u_mm", actual_params.get("slot_width_mm")))
                if type(w_ts) not in (int, float) and type(actual_params.get("u1_mm")) in (int, float) and type(actual_params.get("u2_mm")) in (int, float):
                    w_ts = round(abs(float(actual_params["u2_mm"]) - float(actual_params["u1_mm"])), 4)
                if type(w_ts) in (int, float):
                    actual_params.setdefault("width_mm", float(w_ts))
                    actual_params.setdefault("width_u_mm", float(w_ts))
                h_ts = actual_params.get("height_mm", actual_params.get("height_v_mm", actual_params.get("depth_v_mm", actual_params.get("slot_height_mm", actual_params.get("cut_depth_mm")))))
                if type(h_ts) not in (int, float) and type(actual_params.get("v1_mm")) in (int, float) and type(actual_params.get("v2_mm")) in (int, float):
                    h_ts = round(abs(float(actual_params["v2_mm"]) - float(actual_params["v1_mm"])), 4)
                if type(h_ts) in (int, float):
                    actual_params.setdefault("height_mm", float(h_ts))
                    actual_params.setdefault("depth_mm", float(h_ts))
                    actual_params.setdefault("depth_v_mm", float(h_ts))
                    actual_params.setdefault("cut_depth_mm", float(h_ts))
            if node["op"] in {"sweep_cable_or_tube", "sweep", "hollow_revolve_vessel"}:
                actual_params.setdefault("diameter_mm", actual_params.get("outer_diameter_mm"))
                actual_params.setdefault("outer_diameter_mm", actual_params.get("diameter_mm"))
                actual_params.setdefault("bore_diameter_mm", actual_params.get("inner_diameter_mm"))
                actual_params.setdefault("inner_diameter_mm", actual_params.get("bore_diameter_mm"))
                actual_params.setdefault("thin_wall_mm", actual_params.get("wall_mm"))
                actual_params.setdefault("wall_mm", actual_params.get("thin_wall_mm"))
                for pe in actual_params.get("path_entities") or actual_params.get("entities") or []:
                    if isinstance(pe, dict) and pe.get("kind") == "arc":
                        pr_mm = pe.get("radiusMm", pe.get("radius_mm"))
                        if type(pr_mm) not in (int, float) and all(isinstance(pe.get(k), (list, tuple)) and len(pe[k]) >= 2 for k in ("start", "mid", "end")):
                            p_s, p_m, p_e = pe["start"], pe["mid"], pe["end"]
                            la = math.hypot(float(p_m[0]) - float(p_s[0]), float(p_m[1]) - float(p_s[1]))
                            lb = math.hypot(float(p_e[0]) - float(p_m[0]), float(p_e[1]) - float(p_m[1]))
                            lc = math.hypot(float(p_s[0]) - float(p_e[0]), float(p_s[1]) - float(p_e[1]))
                            dbl_area = abs((float(p_m[0]) - float(p_s[0])) * (float(p_e[1]) - float(p_s[1])) - (float(p_m[1]) - float(p_s[1])) * (float(p_e[0]) - float(p_s[0])))
                            if dbl_area > 1e-4:
                                pr_mm = (la * lb * lc) / (2.0 * dbl_area)
                        if type(pr_mm) in (int, float) and float(pr_mm) > 0:
                            actual_params.setdefault("radius_mm", round(float(pr_mm), 2))
            if node["op"] == "stepped_profile_extrude":
                actual_params.setdefault("thickness_mm", actual_params.get("depth_mm"))
                sp_pts = [p for p in (actual_params.get("points") or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
                if sp_pts:
                    sp_vs = [float(p[1]) for p in sp_pts]
                    sp_us = [float(p[0]) for p in sp_pts]
                    actual_params.setdefault("width_mm", round(max(sp_us) - min(sp_us), 4))
                    actual_params.setdefault("top_v_mm", round(max(sp_vs), 4))
                    actual_params.setdefault("base_v_mm", round(min(sp_vs), 4))
                    if type(locks.get("height_mm")) in (int, float) and math.isclose(float(locks["height_mm"]), max(sp_vs), abs_tol=1e-3):
                        actual_params.setdefault("height_mm", round(max(sp_vs), 4))
                    else:
                        actual_params.setdefault("height_mm", round(max(sp_vs) - min(sp_vs), 4))
                ic_list = [c for c in (actual_params.get("inner_circles") or []) if isinstance(c, dict)]
                if ic_list and "hole_diameter_mm" not in actual_params:
                    d_ic = ic_list[0].get("diameter_mm", ic_list[0].get("diameterMm"))
                    if type(d_ic) in (int, float):
                        actual_params["hole_diameter_mm"] = float(d_ic)
                if "hole_diameter_mm" not in actual_params and type(locks.get("hole_diameter_mm")) in (int, float):
                    want_hd = float(locks["hole_diameter_mm"])
                    pl_sp = str(actual_params.get("plane", actual_params.get("on", "front"))).strip().lower()
                    if any(
                        other["op"] in {"hole", "hole_pattern", "cut_extrude"}
                        and str(other["params"].get("on", other["params"].get("plane", ""))).strip().lower() == pl_sp
                        and (
                            math.isclose(float(other["params"].get("diameter_mm") or 0.0), want_hd, abs_tol=1e-3)
                            or any(
                                (e or {}).get("kind") == "circle" and math.isclose(float(e.get("diameterMm") or 0.0), want_hd, abs_tol=1e-3)
                                for e in (other["params"].get("entities") or [])
                            )
                        )
                        for other in nodes
                    ):
                        actual_params["hole_diameter_mm"] = want_hd
            if node["op"] == "plate_or_flange_base":
                actual_params.setdefault("bore_diameter_mm", actual_params.get("center_bore_diameter_mm"))
                actual_params.setdefault("hole_diameter_mm", actual_params.get("center_bore_diameter_mm"))
                actual_params.setdefault("radius_mm", actual_params.get("corner_radius_mm") or actual_params.get("front_corner_radius_mm"))
                actual_params.setdefault("corner_radius_mm", actual_params.get("front_corner_radius_mm"))
                actual_params.setdefault("front_corner_radius_mm", actual_params.get("corner_radius_mm"))
            if node["op"] == "triangular_gusset":
                actual_params.setdefault("width_mm", actual_params.get("thickness_mm"))
                t_u = actual_params.get("toe_u_mm", -actual_params["toe_z_mm"] if type(actual_params.get("toe_z_mm")) in (int, float) else None)
                w_u = actual_params.get("wall_u_mm", -actual_params["wall_z_mm"] if type(actual_params.get("wall_z_mm")) in (int, float) else None)
                if all(type(v) in (int,float) for v in (t_u, w_u, actual_params.get("angle_deg"), actual_params.get("base_v_mm"))):
                    rise=abs(t_u-w_u)*math.tan(math.radians(actual_params["angle_deg"]))
                    actual_params.setdefault("height_mm", round(rise,4))
                    actual_params.setdefault("top_v_mm", round(actual_params["base_v_mm"]+rise,4))
                elif all(type(actual_params.get(k)) in (int,float) for k in ("base_v_mm","top_v_mm")):
                    actual_params.setdefault("height_mm", round(actual_params["top_v_mm"]-actual_params["base_v_mm"],4))
                elif all(type(actual_params.get(k)) in (int,float) for k in ("base_v_mm","height_mm")):
                    actual_params.setdefault("top_v_mm", round(actual_params["base_v_mm"]+actual_params["height_mm"],4))
            if node["op"] == "plate_or_flange_base":
                actual_params.setdefault("depth_mm", actual_params.get("thickness_mm"))
            if node["op"] == "stepped_profile_extrude":
                actual_params.setdefault("thickness_mm", actual_params.get("depth_mm"))
            if node["op"] == "stepped_revolve_shaft":
                segs = [s for s in (actual_params.get("segments") or []) if isinstance(s, dict)]
                if segs:
                    max_sd = max(float(s.get("diameter_mm", 0.0) or 0.0) for s in segs)
                    tot_sl = sum(float(s.get("length_mm", 0.0) or 0.0) for s in segs)
                    if max_sd > 0:
                        actual_params.setdefault("diameter_mm", max_sd)
                        actual_params.setdefault("outer_diameter_mm", max_sd)
                        actual_params.setdefault("radius_mm", max_sd * 0.5)
                    if tot_sl > 0:
                        actual_params.setdefault("height_mm", round(tot_sl, 4))
                        actual_params.setdefault("length_mm", round(tot_sl, 4))
                        actual_params.setdefault("depth_mm", round(tot_sl, 4))
                actual_params.setdefault("hole_diameter_mm", actual_params.get("bore_diameter_mm"))
            if node["op"] in {"revolve", "cut_revolve"}:
                r_pts: list[list[float]] = []
                cl_ent = None
                for ent in actual_params.get("entities", []):
                    kind_e = ent.get("kind")
                    if kind_e == "centerline":
                        cl_ent = ent
                    elif kind_e == "polyline":
                        r_pts.extend(ent.get("points") or [])
                    elif kind_e == "rectangle":
                        r_pts.extend(ent.get("corners") or [])
                    elif kind_e == "line":
                        if "from" in ent:
                            r_pts.append(ent["from"])
                        if "to" in ent:
                            r_pts.append(ent["to"])
                    elif kind_e == "arc":
                        for ak in ("start", "mid", "end"):
                            if ak in ent:
                                r_pts.append(ent[ak])
                        r_arc_v = ent.get("radiusMm", ent.get("radius_mm"))
                        if type(r_arc_v) in (int, float) and float(r_arc_v) > 0:
                            actual_params.setdefault("radius_mm", round(float(r_arc_v), 4))
                            actual_params.setdefault("outer_radius_mm", round(float(r_arc_v), 4))
                            actual_params.setdefault("diameter_mm", round(float(r_arc_v) * 2.0, 4))
                            actual_params.setdefault("outer_diameter_mm", round(float(r_arc_v) * 2.0, 4))
                    elif kind_e == "circle":
                        d_cir_v = ent.get("diameterMm", ent.get("diameter_mm"))
                        if type(d_cir_v) in (int, float) and float(d_cir_v) > 0:
                            actual_params.setdefault("diameter_mm", round(float(d_cir_v), 4))
                            actual_params.setdefault("outer_diameter_mm", round(float(d_cir_v), 4))
                            actual_params.setdefault("radius_mm", round(float(d_cir_v) * 0.5, 4))
                            actual_params.setdefault("outer_radius_mm", round(float(d_cir_v) * 0.5, 4))
                if r_pts:
                    horiz_axis = False
                    cl_ref = 0.0
                    if cl_ent and isinstance(cl_ent.get("from"), (list, tuple)) and isinstance(cl_ent.get("to"), (list, tuple)):
                        dx_cl = abs(float(cl_ent["to"][0]) - float(cl_ent["from"][0]))
                        dy_cl = abs(float(cl_ent["to"][1]) - float(cl_ent["from"][1]))
                        horiz_axis = dx_cl > dy_cl
                        cl_ref = 0.5 * (float(cl_ent["from"][1]) + float(cl_ent["to"][1])) if horiz_axis else 0.5 * (float(cl_ent["from"][0]) + float(cl_ent["to"][0]))
                    rad_vals = [abs(float(p[1] if horiz_axis else p[0]) - cl_ref) for p in r_pts if len(p) >= 2]
                    ax_vals = [float(p[0] if horiz_axis else p[1]) for p in r_pts if len(p) >= 2]
                    if rad_vals:
                        max_r = max(rad_vals)
                        min_r = min(rad_vals)
                        actual_params.setdefault("diameter_mm", round(max_r * 2.0, 4))
                        actual_params.setdefault("outer_diameter_mm", round(max_r * 2.0, 4))
                        actual_params.setdefault("radius_mm", round(max_r, 4))
                        actual_params.setdefault("outer_radius_mm", round(max_r, 4))
                        if min_r > 0.1:
                            actual_params.setdefault("bore_diameter_mm", round(min_r * 2.0, 4))
                            actual_params.setdefault("hole_diameter_mm", round(min_r * 2.0, 4))
                    if ax_vals:
                        ax_span = round(max(ax_vals) - min(ax_vals), 4)
                        actual_params.setdefault("height_mm", ax_span)
                        actual_params.setdefault("length_mm", ax_span)
                        actual_params.setdefault("height_v_mm", ax_span)
                        actual_params.setdefault("start_v_mm", round(min(ax_vals), 4))
                        actual_params.setdefault("thickness_mm", ax_span)
                        actual_params.setdefault("depth_mm", ax_span)
                        if horiz_axis:
                            actual_params.setdefault("width_mm", ax_span)
                    if node["op"] == "cut_revolve" and len(r_pts) >= 3:
                        bevel_legs: list[float] = []
                        cyc_pts = r_pts + [r_pts[0]]
                        for pa, pb in zip(cyc_pts, cyc_pts[1:]):
                            if len(pa) >= 2 and len(pb) >= 2:
                                du = abs(float(pb[0]) - float(pa[0]))
                                dv = abs(float(pb[1]) - float(pa[1]))
                                if du > 0.15 and dv > 0.15:
                                    bevel_legs.append(round(min(du, dv), 4))
                        if bevel_legs:
                            actual_params.setdefault("distance_mm", bevel_legs[0])
                            actual_params.setdefault("chamfer_mm", bevel_legs[0])
                            actual_params.setdefault("size_mm", bevel_legs[0])
                            if type(locks.get("depth_mm")) in (int, float) and math.isclose(float(locks["depth_mm"]), bevel_legs[0], abs_tol=1e-3):
                                actual_params["depth_mm"] = bevel_legs[0]
            if node["op"] in {"fillet", "chamfer"}:
                if isinstance(actual_params.get("edges"), list) and actual_params["edges"]:
                    actual_params.setdefault("count", len(actual_params["edges"]))
            if node["op"] == "chamfer":
                actual_params.setdefault("chamfer_mm", actual_params.get("distance_mm"))
                actual_params.setdefault("size_mm", actual_params.get("distance_mm"))
            if node["op"] == "pattern_circular":
                actual_params.setdefault("angle_deg", actual_params.get("total_angle_deg", 360.0))
            if node["op"] in {"extrude", "cut_extrude"}:
                points = []
                circles = []
                arc_radii: list[float] = []
                for ent in actual_params.get("entities", []):
                    ek = ent.get("kind")
                    if ek == "rectangle":
                        if isinstance(ent.get("corners"), list) and len(ent["corners"]) >= 2:
                            points.extend(ent["corners"])
                        else:
                            w_r = ent.get("widthMm", ent.get("width_mm"))
                            h_r = ent.get("heightMm", ent.get("height_mm"))
                            c_r = ent.get("center") or [0.0, 0.0]
                            if type(w_r) in (int, float) and type(h_r) in (int, float):
                                points.extend([[float(c_r[0]) - 0.5 * float(w_r), float(c_r[1]) - 0.5 * float(h_r)], [float(c_r[0]) + 0.5 * float(w_r), float(c_r[1]) + 0.5 * float(h_r)]])
                    elif ek == "rounded_rectangle":
                        w_rr = ent.get("widthMm", ent.get("width_mm"))
                        h_rr = ent.get("heightMm", ent.get("height_mm"))
                        r_rr = ent.get("cornerRadiusMm", ent.get("corner_radius_mm", ent.get("radiusMm", ent.get("radius_mm"))))
                        c_rr = ent.get("center") or [0.0, 0.0]
                        if type(w_rr) in (int, float) and type(h_rr) in (int, float):
                            points.extend([[float(c_rr[0]) - 0.5 * float(w_rr), float(c_rr[1]) - 0.5 * float(h_rr)], [float(c_rr[0]) + 0.5 * float(w_rr), float(c_rr[1]) + 0.5 * float(h_rr)]])
                        if type(r_rr) in (int, float) and float(r_rr) > 0:
                            arc_radii.append(float(r_rr))
                    elif ek == "polyline":
                        points.extend(ent.get("points") or [])
                    elif ek == "line":
                        if isinstance(ent.get("from"), (list, tuple)) and len(ent["from"]) >= 2:
                            points.append(ent["from"])
                        if isinstance(ent.get("to"), (list, tuple)) and len(ent["to"]) >= 2:
                            points.append(ent["to"])
                    elif ek == "arc":
                        for ak in ("start", "mid", "end"):
                            if isinstance(ent.get(ak), (list, tuple)) and len(ent[ak]) >= 2:
                                points.append(ent[ak])
                        r_a = ent.get("radiusMm", ent.get("radius_mm"))
                        if type(r_a) in (int, float) and float(r_a) > 0:
                            arc_radii.append(float(r_a))
                            if isinstance(ent.get("center"), (list, tuple)) and len(ent["center"]) >= 2 and not any(ak in ent for ak in ("start", "mid", "end")):
                                cx_a, cy_a = float(ent["center"][0]), float(ent["center"][1])
                                points.extend([[cx_a - float(r_a), cy_a - float(r_a)], [cx_a + float(r_a), cy_a + float(r_a)]])
                    elif ek == "circle":
                        circles.append(ent)
                if arc_radii:
                    actual_params.setdefault("corner_radius_mm", round(arc_radii[0], 4))
                    actual_params.setdefault("radius_mm", round(arc_radii[0], 4))
                if circles:
                    actual_params.setdefault("count", len(circles))
                    diams = []
                    for c_ent in circles:
                        d_val = c_ent.get("diameterMm", c_ent.get("diameter_mm"))
                        if type(d_val) not in (int, float) and type(c_ent.get("radiusMm", c_ent.get("radius_mm"))) in (int, float):
                            d_val = float(c_ent.get("radiusMm", c_ent.get("radius_mm"))) * 2.0
                        if type(d_val) in (int, float):
                            diams.append((float(d_val), c_ent))
                    if diams:
                        diams.sort(key=lambda item: item[0], reverse=True)
                        max_d, outer_c = diams[0]
                        if points:
                            # Outer profile is polygonal / rounded_rectangle -> ALL circles are interior bores/holes!
                            actual_params.setdefault("bore_diameter_mm", max_d)
                            actual_params.setdefault("center_bore_diameter_mm", max_d)
                            actual_params.setdefault("hole_diameter_mm", diams[-1][0])
                            actual_params.setdefault("diameter_mm", max_d)
                        else:
                            actual_params.setdefault("diameter_mm", max_d)
                            actual_params.setdefault("outer_diameter_mm", max_d)
                            actual_params.setdefault("radius_mm", max_d * 0.5)
                            actual_params.setdefault("outer_radius_mm", max_d * 0.5)
                            if len(diams) >= 2:
                                actual_params.setdefault("hole_diameter_mm", diams[-1][0])
                                actual_params.setdefault("bore_diameter_mm", diams[-1][0])
                            else:
                                actual_params.setdefault("bore_diameter_mm", max_d)
                                actual_params.setdefault("hole_diameter_mm", max_d)
                        c_pt = outer_c.get("center")
                        if isinstance(c_pt, (list, tuple)) and len(c_pt) >= 2:
                            actual_params.setdefault("center_u_mm", float(c_pt[0]))
                            actual_params.setdefault("center_x_mm", float(c_pt[0]))
                            actual_params.setdefault("center_v_mm", float(c_pt[1]))
                            actual_params.setdefault("hole_center_v_mm", float(c_pt[1]))
                pl_norm = str(actual_params.get("on", actual_params.get("plane")) or "front").strip().lower()
                if points:
                    span_u = round(max(float(p[0]) for p in points) - min(float(p[0]) for p in points), 4)
                    span_v = round(max(float(p[1]) for p in points) - min(float(p[1]) for p in points), 4)
                    actual_params.setdefault("width_mm", span_u)
                    if pl_norm == "top" or actual_params.get("plane_origin_3d"):
                        actual_params.setdefault("depth_2d_mm", span_v)
                    if pl_norm != "top":
                        actual_params.setdefault("height_mm", span_v)
                        actual_params.setdefault("top_v_mm", round(max(float(p[1]) for p in points), 4))
                if pl_norm == "top" and "depth_mm" in actual_params and type(actual_params["depth_mm"]) in (int, float):
                    off_y = float(actual_params.get("offset_plane_mm", actual_params.get("plane_offset_mm", 0.0)) or 0.0)
                    dep_y = float(actual_params["depth_mm"])
                    if str(actual_params.get("direction") or "").strip().lower() in {"reverse", "-y"}:
                        y_lo, y_hi = off_y - dep_y, off_y
                    elif actual_params.get("mid_plane"):
                        y_lo, y_hi = off_y - 0.5 * dep_y, off_y + 0.5 * dep_y
                    else:
                        y_lo, y_hi = off_y, off_y + dep_y
                    if type(locks.get("height_mm")) in (int, float) and math.isclose(float(locks["height_mm"]), y_hi, abs_tol=1e-3):
                        actual_params.setdefault("height_mm", round(y_hi, 4))
                    else:
                        actual_params.setdefault("height_mm", actual_params["depth_mm"])
                    actual_params.setdefault("height_v_mm", actual_params["depth_mm"])
                    actual_params.setdefault("base_v_mm", round(y_lo, 4))
                    actual_params.setdefault("base_y_mm", round(y_lo, 4))
                    actual_params.setdefault("start_v_mm", round(y_lo, 4))
                    actual_params.setdefault("top_v_mm", round(y_hi, 4))
                if "depth_mm" in actual_params:
                    actual_params.setdefault("thickness_mm", actual_params["depth_mm"])
                    actual_params.setdefault("cut_depth_mm", actual_params["depth_mm"])
                elif node["op"] == "cut_extrude" and str(actual_params.get("end") or "").lower() in {"through_all", "through_all_both"}:
                    for dk in ("depth_mm", "cut_depth_mm"):
                        if type(locks.get(dk)) in (int, float):
                            actual_params.setdefault(dk, float(locks[dk]))
            for key, expected in locks.items():
                actual = actual_params.get(key)
                equal = (type(actual) in (int, float) and math.isclose(actual, expected, abs_tol=1e-3)) if type(expected) in (int, float) else actual == expected
                if not equal:
                    dimension_errors.append(f"Dimensi sumber terkunci: {feature['name']}.{key} harus {expected}, didapat {actual}.")
        if dimension_errors:
            raise ValueError("\n".join(dimension_errors))
    if not ledger or not ledger.get("curved_eye_link"):
        return
    expected = ledger["curved_eye_link"]
    comps = program["components"]
    nodes = [n for c in comps for n in c["features"]]
    extras = [n["id"] for n in nodes if n["op"] not in {"curved_eye_link", "fillet"}]
    if extras:
        raise ValueError(f"Link terkunci sudah mencakup bore dan keyway internal. Fitur tambahan {extras} tidak diizinkan: jangan menambahkan kanal tembus yang membelah dinding mata.")
    links = [n for n in nodes if n["op"] == "curved_eye_link"]
    if program["mode"] != "unified" or len(comps) != 1 or len(links) != 1:
        raise ValueError("Link gambar teknik wajib satu solid unified dan satu makro curved_eye_link, bukan spline/multibody.")
    params = links[0]["params"]
    for key,value in expected.items():
        if key.startswith("thickness_fillet_"):
            continue
        actual = params.get(key)
        if isinstance(value,dict):
            if not isinstance(actual,dict) or any(actual.get(k) != v for k,v in value.items()):
                raise ValueError(f"Dimensi sumber terkunci: curved_eye_link.{key} harus {value}.")
        elif type(value) in (int,float) and (type(actual) not in (int,float) or not math.isclose(value,actual,abs_tol=1e-6)):
            raise ValueError(f"Dimensi sumber terkunci: curved_eye_link.{key} harus {value}.")
    if links[0].get("merge") is False:
        raise ValueError("Link harus menyatu (merge=true).")
    envelope = solve_curved_link(expected)["envelope_mm"]
    target = comps[0].get("envelope_mm")
    if not target or any(not math.isclose(target[a],v,abs_tol=0.01) for a,v in envelope.items()):
        raise ValueError(f"Amplop harus dihitung dari tangensi busur: {envelope}, bukan dimensi keyway.")
    radius = expected.get("thickness_fillet_radius_mm")
    count = expected.get("thickness_fillet_count",0)
    if radius and count:
        targets = [json.dumps(e,sort_keys=True) for n in nodes
                   if n["op"] == "fillet" and n["params"].get("radius_mm") == radius
                   for e in (n["params"].get("edges") or [])]
        edges = len(set(targets))
        if edges != count:
            raise ValueError(f"Callout {count}-R{radius:g} memerlukan {count} target edge fillet eksplisit, ditemukan {edges}.")
