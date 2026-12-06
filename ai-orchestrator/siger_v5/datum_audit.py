"""Independent, image-grounded check of the lug height datum before native CAD.

The reader's own envelope cannot validate its interpretation of a dimension.
Read the extension endpoints separately, without supplying the candidate numbers.
Projected coordinates provide a second consistency check of bottom/top datums.
"""
from __future__ import annotations

import copy
import math


DATUM_AUDIT_PROMPT = """Periksa hanya garis ukuran tinggi pusat lubang kuping pada TAMPAK DEPAN
ortogonal gambar ini, bukan isometrik. Jangan merancang CAD atau mengulang ledger.
Telusuri ujung bawah dan atas garis ekstensi ukuran itu. Apakah ujung bawah sejajar
dasar PALING BAWAH alas, atau permukaan ATAS alas? Jangan menjumlah tebal alas
sebelum menentukan datum. Baca angka tercetak dan satuan asli gambar.
Berikan koordinat vertikal ternormalisasi 0=atas gambar, 1=bawah gambar untuk
dasar bawah alas, permukaan atas alas utama, dan pusat lubang kuping pada tampak
depan yang SAMA. Koordinat harus mengikuti garis benda, bukan posisi label angka.
Jika datum/angka/posisi tidak terbaca, gunakan datum=unreadable; jangan menebak.
Jawab ringkas melalui alat. evidence menyebut kedua ujung garis ekstensi."""

DATUM_AUDIT_TOOL_SPEC = {
    "name": "verify_lug_height_datum",
    "description": "Baca independen datum garis ukuran tinggi pusat kuping dari gambar asli.",
    "parameters": {"type": "object", "required": ["datum", "printed_distance", "base_bottom_y",
        "base_top_y", "eye_center_y", "evidence"], "properties": {
        "datum": {"type": "string", "enum": ["base_bottom", "base_top", "unreadable"]},
        "printed_distance": {"type": "number"},
        **{key: {"type": "number", "minimum": 0, "maximum": 1}
           for key in ("base_bottom_y", "base_top_y", "eye_center_y")},
        "evidence": {"type": "string"},
    }},
}

TAPERED_DATUM_PROMPT = DATUM_AUDIT_PROMPT + '''
Periksa juga potongan dan tampak atas, tanpa melihat kandidat jawaban pembaca sebelumnya:
- stem_rear_flush_with_base: apakah garis belakang batang tipis menerus sampai garis belakang alas?
- head_front_flush_with_stem: apakah garis DEPAN kepala lebih tebal menerus segaris depan batang,
  sehingga tambahan tebal kepala berada di BELAKANG? Garis patahan di kepala bukan step alas.
- front_corners_concentric: apakah busur kedua sudut depan berpusat pada lubang pemasangan?
Gunakan crop detail asli bila ada, cocokkan dengan lembar utuh. Jangan menyamakan tebal kepala
dengan tebal batang. Nyatakan flag hanya dari garis benda dan dimensi/potongan yang terlihat.
Koordinat posisi vertikal tetap relatif lembar utuh pertama, bukan crop.
'''
TAPERED_DATUM_SPEC = copy.deepcopy(DATUM_AUDIT_TOOL_SPEC)
TAPERED_DATUM_SPEC['name']='verify_tapered_bracket_datums'
TAPERED_DATUM_SPEC['description']='Periksa independen garis ukuran tinggi dan datum kepala/batang/alas dari potongan.'
for flag in ('stem_rear_flush_with_base','head_front_flush_with_stem','front_corners_concentric'):
    TAPERED_DATUM_SPEC['parameters']['required'].append(flag)
    TAPERED_DATUM_SPEC['parameters']['properties'][flag]={'type':'boolean'}


def apply_tapered_datum_audit(raw, audit):
    from .tapered_bracket import DATUM_FLAGS, source_parameters
    if any(type(audit.get(k)) is not bool for k in DATUM_FLAGS):
        raise ValueError('Audit datum penampang belum lengkap.')
    checked=copy.deepcopy(raw)
    checked['tapered_lug_bracket']=source_parameters({**checked['tapered_lug_bracket'],
        **{k:audit[k] for k in DATUM_FLAGS}})
    return apply_lug_datum_audit(checked,audit)


def apply_lug_datum_audit(raw: dict, audit: dict) -> dict:
    """Correct the datum only when the independent read and projection agree.

    Values stay in source units; normal ledger validation performs unit conversion.
    No part-specific sizes or filenames are used.
    """
    family=raw.get('geometry_family')
    if family not in {'ribbed_lug_bracket','tapered_lug_bracket'}:
        return raw
    if not isinstance(audit, dict) or audit.get("datum") not in {"base_bottom", "base_top"}:
        raise ValueError("Acuan garis ukuran tinggi kuping belum terbaca dari gambar asli.")
    fields = ("printed_distance", "base_bottom_y", "base_top_y", "eye_center_y")
    if any(type(audit.get(k)) not in (int, float) or not math.isfinite(audit[k]) for k in fields):
        raise ValueError("Bukti datum tinggi harus berisi angka dan posisi garis yang terbatas.")
    bottom, top, center = (audit[k] for k in fields[1:])
    if not 0 <= center < top < bottom <= 1 or not str(audit.get("evidence") or "").strip():
        raise ValueError("Urutan posisi pusat kuping/atas alas/dasar bawah tidak sesuai tampak depan.")
    params = raw.get(family) or {}
    thickness = params.get("base_thickness_mm")
    head_diameter = (2*params['head_radius_mm'] if family=='tapered_lug_bracket' else params.get("head_diameter_mm"))
    if (any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0
            for v in (thickness, head_diameter)) or audit["printed_distance"] <= 0):
        raise ValueError("Tebal alas dan jarak pusat harus positif sebelum memeriksa datum.")
    height = audit["printed_distance"] + (thickness if audit["datum"] == "base_top" else 0)
    projected = (bottom - center) / (bottom - top) * thickness
    # VLM positions are estimates, not pixel measurements. A drafting view need
    # not be to scale. Two independent reads of the same printed bottom datum
    # take precedence; a derived/added base thickness cannot use this exemption.
    printed_agreement = (audit['datum']=='base_bottom' and params.get('eye_center_height_mm')==height
        and any(row.get('status') in {'printed','confirmed'} and row.get('value')==height
            and row.get('parameter') in {'eye_center_height_mm','eye_center_height','head_center_height','tinggi_pusat_dari_dasar'}
            for row in raw.get('dimension_evidence',[]) if isinstance(row,dict)))
    projection_matches = abs(projected - height) <= max(thickness * 0.25, height * 0.025)
    if not projection_matches and not printed_agreement:
        raise ValueError("Datum tinggi bertentangan dengan posisi garis benda: baca ulang kedua ujung garis ekstensi.")
    result = copy.deepcopy(raw)
    result[family]["eye_center_height_mm"] = height
    total = height + head_diameter / 2
    result["y_total_mm"] = total
    result["y_chain_mm"] = [height, head_diameter / 2]
    result["origin_convention"] = (f"X berpusat alas, Y dari dasar bawah 0 sampai {total:g}, "
        "Z berpusat alas; belakang=+Z, depan=-Z")
    result["height_datum_audit"] = {**audit, "resolved_height": height, "projected_height": projected,
        'projection_matches':projection_matches,'independent_printed_agreement':printed_agreement}
    # Replace the disproven first interpretation rather than retain contradictory locks.
    result["dimension_evidence"] = [row for row in result.get("dimension_evidence", [])
        if not (any(word in str(row.get("parameter", "")).lower() for word in ("height", "tinggi"))
                and any(word in str(row.get("feature", "")).lower() for word in ("eye", "lug", "kuping", "head", "kepala")))]
    result["dimension_evidence"].append({"feature": "kuping", "parameter": "eye_center_height_mm",
        "view": "front", "value": height, "status": "derived" if audit["datum"] == "base_top" else "printed",
        "evidence": audit["evidence"], "meaning": "Tinggi pusat dari dasar bawah Y=0, diperiksa dengan ujung garis ekstensi."})
    return result
