"""Multi-pass internal vision pipeline for technical drawings (autonomous v4.0.22+).

Pass 1: Detect view layout & smart original-pixel high-res crops.
Pass 2: Strict OCR-first dimension table extraction (zero invented assumptions).
Pass 3: Deterministic mathematical/geometric chain validation + 1x targeted crop re-read.
Pass 4: Lock dimension table into CAD Feature Plan & verify native model before saving.
"""
from __future__ import annotations

import copy
import math
import re
from pathlib import PureWindowsPath
from typing import Any

from drawing_regions import VIEW_ROLES

DIMENSION_KINDS = ("linear", "diameter", "radius", "angle", "thread", "count", "chamfer")
DIMENSION_ROLES = (
    "outer_diameter",
    "boss_diameter",
    "inner_diameter",
    "counterbore_diameter",
    "pcd",
    "hole_diameter",
    "envelope_length",
    "envelope_width",
    "envelope_height",
    "step_length",
    "depth",
    "thickness",
    "feature_size",
)
MIN_KEY_CONFIDENCE = 0.78

ISO_COARSE_PITCH_MM: dict[float, float] = {
    2.0: 0.4, 2.5: 0.45, 3.0: 0.5, 4.0: 0.7, 5.0: 0.8, 6.0: 1.0,
    8.0: 1.25, 10.0: 1.5, 12.0: 1.75, 14.0: 2.0, 16.0: 2.0, 18.0: 2.5,
    20.0: 2.5, 22.0: 2.5, 24.0: 3.0, 27.0: 3.0, 30.0: 3.5, 33.0: 3.5,
    36.0: 4.0, 42.0: 4.5, 48.0: 5.0,
}

_FORBIDDEN_ASSUMPTION_RE = re.compile(
    r"\b(?:asumsi|assumed?|kira[- ]?kira|estimasi|estimate[ds]?|approx(?:imately)?|"
    r"tidak\s+terbaca|unreadable|unknown|tebakan|guess(?:ed)?)\b|\?{1,}",
    re.I,
)
_PCD_RE = re.compile(r"\b(?:pcd|bcd|pitch\s*circle|bolt\s*circle|lingkaran\s*jarak)\b", re.I)
_THRU_RE = re.compile(r"\b(?:thru|through(?:\s*all)?|tembus|sepanjang)\b", re.I)
_BLIND_NEG_RE = re.compile(r"\b(?:not\s+thru|not\s+through|tidak\s+tembus|blind|buntu)\b", re.I)
_EQUI_SP_RE = re.compile(
    r"equ[il1][\s._\-–—]*sp(?:aced)?|equal(?:ly)?[\s._\-]*spac(?:ed)?|eq\.?\s*sp\.?|jarak\s+sama",
    re.I,
)

# ---------------------------------------------------------------------------
# Pass 1 Schema & Prompt — View Layout Detection
# ---------------------------------------------------------------------------

DETECT_VIEWS_SPEC: dict[str, Any] = {
    "name": "detect_drawing_views",
    "description": (
        "Pass 1 Vision: classify image and map bounding boxes of every drawing view, section, "
        "detail callout, hole/thread note block, parts list, and title block before reading numbers."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "image_kind": {"type": "string", "enum": ["technical_drawing", "photo", "unknown"]},
            "source_units": {"type": "string", "enum": ["mm", "inch"]},
            "title_block": {
                "type": "object",
                "properties": {
                    "part_title": {"type": "string"},
                    "scale": {"type": "string"},
                    "projection": {
                        "type": "string",
                        "description": "Standar proyeksi gambar teknik bila terlihat: 'first_angle' (ISO/Eropa), 'third_angle' (ASME/US), atau 'unknown'.",
                    },
                },
            },
            "photo_analysis": {
                "type": ["object", "null"],
                "description": (
                    "Khusus untuk image_kind='photo' (foto produk, render 3D, atau sketsa konsep tanpa garis ukur): "
                    "tentukan topologi bentuk 3D dan sudut kamera sebelum pemodelan."
                ),
                "properties": {
                    "topology": {
                        "type": "string",
                        "enum": ["rotational", "lofted_ergonomic", "prismatic_enclosure", "swept_tubular", "multi_part_product"],
                    },
                    "camera_angle": {
                        "type": "string",
                        "enum": ["ortho_front", "ortho_side", "three_quarter_perspective", "top_down", "multi_angle"],
                    },
                    "is_concept_sketch": {"type": "boolean"},
                    "key_visual_features": {"type": "array", "items": {"type": "string"}},
                },
            },
            "regions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "role": {"type": "string", "enum": list(VIEW_ROLES)},
                        "view_name": {"type": "string"},
                        "source_image": {"type": "integer"},
                        "bbox": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 4,
                            "maxItems": 4,
                            "description": "Normalized [x1, y1, x2, y2] in 0.0..1.0 covering the view AND all its dimension callouts.",
                        },
                        "has_dense_dimensions": {"type": "boolean"},
                        "circular_callouts": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Diameter callouts (e.g. 'Ø50', 'Ø38') whose geometry appears as a TRUE CIRCLE (end-on) in this view, not side-on/section.",
                        },
                        "notes_summary": {"type": "string"},
                    },
                    "required": ["id", "role", "view_name", "source_image", "bbox", "has_dense_dimensions"],
                },
            },
        },
        "required": ["image_kind", "source_units", "regions"],
    },
}

DETECT_VIEWS_PROMPT = """PASS 1 — DETEKSI AREA TAMPAK, PROYEKSI & TOPOLOGI GAMBAR:
1. Tentukan `image_kind`:
   - `technical_drawing`: gambar teknik 2D / blueprint yang memuat proyeksi ortografi/section/detail DENGAN garis ukur atau angka dimensi teknik.
   - `photo`: foto objek fisik, render 3D produk, ATAU sketsa konsep industrial design tanpa garis ukur teknik.
   - `unknown`: gambar kosong atau tidak dapat dikenali.
2. Untuk `photo`: isi `photo_analysis` (topology: `rotational` untuk botol/gelas/tumbler bundar; `lofted_ergonomic` untuk mouse/botol pipih-persegi/parfum/gadget berkontur; `prismatic_enclosure` untuk casing/stopkontak; `swept_tubular` untuk gagang/pipa/kursi tubular; `multi_part_product` untuk produk rakitan; camera_angle: `ortho_front` / `ortho_side` / `three_quarter_perspective` / `top_down` / `multi_angle`; is_concept_sketch; key_visual_features) dan biarkan `regions=[]`.
3. Untuk `technical_drawing`:
   - Identifikasi standar proyeksi pada title block atau susunan tampak (`title_block.projection`: `'first_angle'` bila simbol ISO/Eropa atau tampak atas di bawah depan; `'third_angle'` bila simbol ASME atau tampak atas di atas depan; `'unknown'` bila tidak jelas).
   - Petakan SETIAP area pada halaman ke `regions` dengan `bbox` ternormalisasi `[x1, y1, x2, y2]` (rentang `0.0` s/d `1.0`):
     `front_view`, `top_view`, `side_view`, `section_view` (mis. SECTION A-A), `detail_view`, `isometric_view`, `hole_thread_notes` (catatan ulir/lubang/EQUI-SP/THRU), `parts_list`, dan `title_block`.
   - `bbox` WAJIB mencakup seluruh garis extension dan teks angka dimensi di sekeliling tampak tersebut agar simbol kecil (`Ø`, `R`, `M`, `×`, desimal, `PCD`, `THRU`, `EQUI-SP`) tidak terpotong saat di-crop.
   - Tandai `has_dense_dimensions=true` pada tampak atau blok catatan yang memuat callout ukuran.
   - Isi `circular_callouts` pada setiap tampak dengan callout diameter (`Ø...`) yang BENAR-BENAR terlihat sebagai lingkaran bundar (end-on) di tampak tersebut, agar arah normal bidang proyeksi (`XY`/`XZ`/`YZ`) tidak tertukar dengan tampak potongan/samping.
4. Jangan menebak rencana CAD pada tahap ini. Panggil `detect_drawing_views` saja.
"""

# ---------------------------------------------------------------------------
# Pass 2 Schema & Prompt — Strict OCR-First Dimension Extraction
# ---------------------------------------------------------------------------

DIMENSION_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "component": {"type": "string"},
        "raw_text": {
            "type": "string",
            "description": "Exact literal callout printed on the drawing (e.g. 'Ø75', 'R12', 'M30×2.5', '3x Ø6 THRU EQUI-SP', 'PCD Ø50', '32'). NEVER invent assumptions.",
        },
        "kind": {"type": "string", "enum": list(DIMENSION_KINDS)},
        "value_mm": {"type": ["number", "null"]},
        "value_deg": {"type": ["number", "null"]},
        "pitch_mm": {"type": ["number", "null"]},
        "count": {"type": ["integer", "null"]},
        "view_origin": {"type": "string"},
        "target_feature": {"type": "string"},
        "role": {"type": "string", "enum": list(DIMENSION_ROLES)},
        "axis": {"type": "string", "enum": ["x", "y", "z", "radial", "axial", "none"]},
        "parent_feature": {"type": ["string", "null"]},
        "confidence": {"type": "number", "description": "Visual OCR confidence from 0.0 to 1.0."},
    },
    "required": ["id", "raw_text", "kind", "value_mm", "view_origin", "target_feature", "confidence"],
}

EXTRACT_DIMENSIONS_SPEC: dict[str, Any] = {
    "name": "extract_dimension_table",
    "description": (
        "Pass 2 OCR-First: transcribe every visible dimension callout verbatim from the sheet and "
        "high-res crops BEFORE any 3D CAD planning. Do NOT invent assumed dimensions."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "source_units": {"type": "string", "enum": ["mm", "inch"]},
            "components": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "quantity": {"type": "integer"},
                    },
                    "required": ["name", "quantity"],
                },
            },
            "views_detected": {"type": "array", "items": {"type": "string"}},
            "dimensions": {"type": "array", "items": DIMENSION_ITEM_SCHEMA},
            "segment_chains": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "component": {"type": "string"},
                        "axis": {"type": "string", "enum": ["x", "y", "z", "axial", "height", "length"]},
                        "total_id": {"type": "string"},
                        "segment_ids": {"type": "array", "items": {"type": "string"}},
                        "complete": {"type": "boolean"},
                    },
                    "required": ["total_id", "segment_ids", "complete"],
                },
            },
            "envelope_bindings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "component": {"type": "string"},
                        "length_mm": {"type": ["number", "null"]},
                        "width_mm": {"type": ["number", "null"]},
                        "height_mm": {"type": ["number", "null"]},
                        "dimension_ids": {
                            "type": "object",
                            "properties": {
                                "length": {"type": ["string", "null"]},
                                "width": {"type": ["string", "null"]},
                                "height": {"type": ["string", "null"]},
                            },
                        },
                    },
                    "required": ["component"],
                },
            },
            "critical_unknowns": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Kosongkan ([]) jika seluruh dimensi utama terbaca jelas. Isi HANYA jika ada ukuran/tampak "
                    "kritis yang benar-benar buram, terpotong, atau tidak tertera sama sekali sehingga wajib "
                    "dikonfirmasi pengguna pada mode Smart Hybrid."
                ),
            },
            "clarification_suggestions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"},
                        "options": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "label": {"type": "string"},
                                    "value": {"type": "string"},
                                    "description": {"type": "string"},
                                    "recommended": {"type": "boolean"},
                                },
                                "required": ["label", "value", "description", "recommended"],
                            },
                        },
                    },
                    "required": ["question", "options"],
                },
            },
        },
        "required": ["source_units", "components", "views_detected", "dimensions"],
    },
}

EXTRACT_DIMENSIONS_PROMPT = """PASS 2 — EKSTRAKSI TABEL DIMENSI KETAT (OCR-FIRST, TANPA ASUMSI):
Tugas Anda HANYA menyalin seluruh angka & simbol ukuran yang BENAR-BENAR TERLIHAT pada gambar asli dan crop resolusi tinggi.
ATURAN KERAS:
1. DILARANG mengarang ukuran asumsi pada tahap ini! Jika suatu ketebalan/radius tidak tertulis di gambar, JANGAN buat baris palsu di `dimensions` (biarkan sumbu terkait `null` pada `envelope_bindings`).
2. Salin teks callout persis apa adanya ke `raw_text` (contoh: `"Ø75"`, `"R15"`, `"M30×2.5"`, `"3x Ø6 THRU EQUI-SP"`, `"PCD Ø50"`, `"2×45°"`, `"40"`).
3. Pemetaan `kind` & nilai:
   - `diameter`: callout berlabel `Ø`/`DIA` (termasuk `PCD Ø50` dengan `role="pcd"`, `center_bore` dengan `role="inner_diameter"`, `counterbore` dengan `role="counterbore_diameter"`, boss/flensa luar dengan `role="outer_diameter"`/`"boss_diameter"`). Pada `"4x Ø8"`, diameter adalah `8` (BUKAN `4`), sedangkan jumlah `4` dicatat sebagai `count=4` atau baris `kind="count"` terpisah.
   - `radius`: callout berlabel `R` (contoh `"R12"` -> `kind="radius"`, `value_mm=12`, BUKAN `diameter`!).
   - `thread`: callout ulir metric `M` (contoh `"M30×2.5"` -> `kind="thread"`, `value_mm=30`, `pitch_mm=2.5`).
   - `chamfer`: contoh `"C2"` atau `"2×45°"` -> `kind="chamfer"`, `value_mm=2`, `value_deg=45`.
   - `angle`: sudut murni (contoh `"60°"` -> `kind="angle"`, `value_mm=null`, `value_deg=60`).
   - `count`: jumlah instance pola/lubang (contoh `"3x Ø6 EQUI-SP"` -> `kind="count"`, `value_mm=null`, `count=3`).
   - `linear`: panjang, lebar, tinggi, jarak pusat, kedalaman, tebal step/flensa.
4. Isi `segment_chains` HANYA untuk segmen-segmen berurutan (contiguous/seri) yang dijumlahkan menjadi panjang/tinggi total (`complete=true` bila seluruh segmen lengkap, `complete=false` bila sebagian segmen belum diberi angka). JANGAN memasukkan dua dimensi baseline yang berawal dari garis datum yang sama sebagai rantai penjumlahan!
5. Isi `confidence` jujur (`0.0`–`1.0`): beri `< 0.78` jika angka kecil/buram/rapat sehingga perlu verifikasi zoom ulang.
6. Mode Smart Hybrid: kosongkan `critical_unknowns: []` jika seluruh ukuran utama terbaca jelas. Isi `critical_unknowns` (+ `clarification_suggestions`) HANYA jika dimensi kritis benar-benar buram/terpotong/hilang. Jika pengguna sudah memberikan jawaban klarifikasi di riwayat chat, terapkan angka pengguna tersebut dengan `view_origin="jawaban pengguna"`, `confidence=1.0`, dan kosongkan `critical_unknowns`.
7. Jangan memanggil tool CAD. Panggil `extract_dimension_table` saja.
"""

# ---------------------------------------------------------------------------
# Pass 3 Schema — Targeted Self-Verification Re-Read
# ---------------------------------------------------------------------------

TARGETED_REREAD_SPEC: dict[str, Any] = {
    "name": "reread_targeted_dimensions",
    "description": (
        "Pass 3 Self-Verification: re-read specific conflicting or low-confidence dimensions on "
        "the zoomed original-pixel crop and return corrected OCR entries."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "updated_dimensions": {"type": "array", "items": DIMENSION_ITEM_SCHEMA},
            "removed_ids": {"type": "array", "items": {"type": "string"}},
            "segment_chains": EXTRACT_DIMENSIONS_SPEC["parameters"]["properties"]["segment_chains"],
            "envelope_bindings": EXTRACT_DIMENSIONS_SPEC["parameters"]["properties"]["envelope_bindings"],
            "critical_unknowns": EXTRACT_DIMENSIONS_SPEC["parameters"]["properties"]["critical_unknowns"],
            "clarification_suggestions": EXTRACT_DIMENSIONS_SPEC["parameters"]["properties"]["clarification_suggestions"],
            "verification_notes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["updated_dimensions", "verification_notes"],
    },
}


# ---------------------------------------------------------------------------
# Deterministic Symbol & Callout Parser
# ---------------------------------------------------------------------------

def _doc_key(value: Any) -> str:
    path = PureWindowsPath(str(value or "").strip())
    return (path.stem if path.suffix.casefold() in {".sldprt", ".sldasm"} else path.name).casefold()


def _finite_pos(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def parse_callout_symbols(raw_text: str, kind: str | None = None, source_units: str = "mm") -> dict[str, Any]:
    """Deterministically parse CAD symbols, counts, threads, tolerances, and units from literal OCR text."""
    raw = str(raw_text or "").strip()
    normalized = raw.replace("−", "-").replace("–", "-")
    # Strip bilateral/symmetric tolerances (±0.1, +0.05/-0.02) and ISO fit codes (H7, g6, js9) before number extraction.
    without_tol = re.split(r"±|\+\s*\d+(?:[.,]\d+)?\s*/\s*-\s*\d+", normalized, maxsplit=1)[0]
    without_tol = re.sub(r"(?<=\d)\s*[A-Za-z]{1,2}\d{1,2}\b", "", without_tol)
    dot_text = re.sub(r"(?<=\d),(?=\d)", ".", without_tol)

    has_dia = bool(re.search(r"[Ø⌀φ]|\bDIA(?:METER)?\b", dot_text, re.I))
    # Radius token: standalone/prefix R followed by a digit (excluding THRU/THREAD/DRILL).
    has_rad = bool(re.search(r"(?<![A-Za-z])R\s*(?:\d|\.\d)", dot_text, re.I))
    is_pcd = bool(_PCD_RE.search(dot_text))
    through = bool(_THRU_RE.search(dot_text)) and not bool(_BLIND_NEG_RE.search(dot_text))
    equally_spaced = bool(_EQUI_SP_RE.search(dot_text))

    # Chamfer pattern: "C2", "C 1.5", or "2 x 45°" / "2×45 deg"
    chamfer_c = re.search(r"(?<![A-Za-z])C\s*(\d+(?:\.\d+)?)", dot_text, re.I)
    chamfer_bevel = re.search(
        r"(?<![A-Za-z\d.])(\d+(?:\.\d+)?)\s*[x×X]\s*(\d+(?:\.\d+)?)\s*(?:°|deg(?:rees?)?)",
        dot_text,
        re.I,
    )
    chamfer_mm: float | None = None
    angle_deg: float | None = None
    if chamfer_bevel:
        chamfer_mm = float(chamfer_bevel.group(1))
        angle_deg = float(chamfer_bevel.group(2))
    elif chamfer_c:
        chamfer_mm = float(chamfer_c.group(1))
        angle_deg = 45.0

    deg_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:°|deg(?:rees?)?)", dot_text, re.I)
    if deg_match and angle_deg is None:
        angle_deg = float(deg_match.group(1))

    # Metric thread pattern: "M30×2.5", "M8 x 1.25", "M12"
    thread_match = re.search(
        r"(?<![A-Za-z])M\s*(\d+(?:\.\d+)?)(?:\s*[x×X]\s*(\d+(?:\.\d+)?))?",
        dot_text,
        re.I,
    )
    thread_diameter_mm: float | None = None
    thread_pitch_mm: float | None = None
    explicit_pitch = False
    if thread_match:
        thread_diameter_mm = float(thread_match.group(1))
        if thread_match.group(2) is not None:
            thread_pitch_mm = float(thread_match.group(2))
            explicit_pitch = True
        else:
            thread_pitch_mm = ISO_COARSE_PITCH_MM.get(thread_diameter_mm)

    # Instance count pattern: "4x Ø8", "6 × M8", "3 HOLES DIA 6", "4 PLACES" (but NOT "2x45°" chamfer!).
    count: int | None = None
    if not chamfer_bevel:
        count_prefix = re.search(
            r"(?:^|(?<!M)\b)(\d+)\s*(?:[x×X]\s*(?=[Ø⌀φMR\d]|DIA\b)|HOLES?\b|PLACES?\b|BUAH\b|LUBANG\b)",
            dot_text,
            re.I,
        )
        if count_prefix:
            # Guard against matching the diameter inside "M30x2.5": check prefix isn't preceded by M.
            start = count_prefix.start(1)
            prefix_char = dot_text[:start].rstrip()[-1:] if start > 0 else ""
            if prefix_char.upper() != "M":
                count = int(count_prefix.group(1))
        elif kind == "count" and re.fullmatch(r"\s*\d+\s*", dot_text):
            count = int(dot_text.strip())

    # Unit factor (metric M threads stay in mm).
    has_mm = bool(re.search(r"\bmm\b", dot_text, re.I))
    has_inch = bool(re.search(r'\bin(?:ch(?:es)?)?\b|["″]', dot_text, re.I))
    factor = 1.0 if has_mm else 25.4 if (has_inch or source_units == "inch") else 1.0

    # Strip multiplicity prefix ("4x ") before extracting geometric size numbers so "4" isn't confused with "8" in "4x Ø8".
    size_scan_text = dot_text
    if count is not None and not (kind == "count"):
        size_scan_text = re.sub(
            r"(?:^|\b)" + str(count) + r"\s*(?:[x×X]|HOLES?\b|PLACES?\b|BUAH\b|LUBANG\b)\s*",
            " ",
            size_scan_text,
            count=1,
            flags=re.I,
        )

    literal_num = r"((?:\d+\s+)?\d+\s*/\s*\d+|\d+(?:\.\d+)?)"
    targeted = None
    if kind == "diameter" and has_dia:
        targeted = re.search(r"(?:[Ø⌀φ]|\bDIA(?:METER)?)\s*" + literal_num, size_scan_text, re.I)
    elif kind == "radius" and has_rad:
        targeted = re.search(r"(?<![A-Za-z])R\s*" + literal_num, size_scan_text, re.I)
    if targeted:
        size_scan_text = targeted.group(1)

    numbers_mm: list[float] = []
    fractions = re.findall(r"(?<![\w.])(?:(\d+)\s+)?(\d+)\s*/\s*(\d+)", size_scan_text)
    if fractions:
        for whole, num, den in fractions:
            if float(den) != 0:
                numbers_mm.append((float(whole or 0) + float(num) / float(den)) * factor)
    else:
        for token in re.findall(r"(?<![\d.])\d+(?:\.\d+)?", size_scan_text):
            numbers_mm.append(float(token) * factor)

    if chamfer_mm is not None and factor != 1.0:
        chamfer_mm *= factor

    return {
        "raw_text": raw,
        "has_diameter_symbol": has_dia,
        "has_radius_symbol": has_rad and not has_dia,
        "is_pcd": is_pcd,
        "through": through,
        "equally_spaced": equally_spaced,
        "count": count,
        "thread_diameter_mm": thread_diameter_mm,
        "thread_pitch_mm": thread_pitch_mm,
        "explicit_pitch": explicit_pitch,
        "chamfer_mm": chamfer_mm,
        "angle_deg": angle_deg,
        "numbers_mm": numbers_mm,
        "unit_factor": factor,
    }


def _infer_role(row: dict[str, Any], parsed: dict[str, Any]) -> str:
    explicit = str(row.get("role") or "").strip().lower()
    if explicit in DIMENSION_ROLES:
        return explicit
    target = str(row.get("target_feature") or "").lower()
    kind = row.get("kind")
    if parsed["is_pcd"] or re.search(r"\b(?:pcd|bcd|bolt_circle|pitch_circle)\b", target):
        return "pcd"
    if kind == "diameter":
        if re.search(r"counterbore|cbore|countersink|csink|recess", target):
            return "counterbore_diameter"
        if re.search(r"\b(?:bolt_hole|mounting_hole|pattern_hole|pin_hole|lubang_baut|hole_pattern)\b", target) or (parsed["count"] or 0) >= 2:
            return "hole_diameter"
        if re.search(r"\b(?:bore|center_hole|central_hole|inner|thru_hole|lubang_tengah|lubang_utama|id)\b", target):
            return "inner_diameter"
        if re.search(r"\b(?:boss|hub|collar|neck|shoulder|step)\b", target):
            return "boss_diameter"
        if re.search(r"\b(?:outer|flange|od|external|luar|body|base|disc|disk)\b", target):
            return "outer_diameter"
    if kind == "linear":
        if re.search(r"\b(?:overall_length|total_length|total_axial|panjang_total|envelope_length)\b", target):
            return "envelope_length"
        if re.search(r"\b(?:overall_height|total_height|tinggi_total|envelope_height)\b", target):
            return "envelope_height"
        if re.search(r"\b(?:overall_width|total_width|lebar_total|envelope_width)\b", target):
            return "envelope_width"
        if re.search(r"\b(?:step|segment|segmen|shoulder_length|hub_length|shaft_step)\b", target):
            return "step_length"
        if re.search(r"\b(?:depth|kedalaman|blind)\b", target):
            return "depth"
        if re.search(r"\b(?:thick|tebal|web|plate|flange_thickness)\b", target):
            return "thickness"
    return "feature_size"


def normalize_detected_views(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Pass 1 belum menghasilkan pemetaan tampak berupa objek JSON.")
    image_kind = raw.get("image_kind")
    if image_kind not in {"technical_drawing", "photo", "unknown"}:
        raise ValueError("image_kind pada Pass 1 harus technical_drawing, photo, atau unknown.")
    units = raw.get("source_units") if raw.get("source_units") in {"mm", "inch"} else "mm"
    regions = []
    for idx, item in enumerate(raw.get("regions") or [], 1):
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "front_view").strip().lower()
        if role not in VIEW_ROLES:
            role = "front_view"
        view_name = str(item.get("view_name") or role).strip()
        bbox = item.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4:
            continue
        regions.append({
            "id": str(item.get("id") or f"V{idx}"),
            "role": role,
            "view_name": view_name,
            "source_image": int(item.get("source_image") or 1),
            "bbox": bbox,
            "has_dense_dimensions": bool(item.get("has_dense_dimensions", role != "title_block")),
            "circular_callouts": [
                str(c).strip() for c in (item.get("circular_callouts") or []) if str(c).strip()
            ],
            "notes_summary": str(item.get("notes_summary") or "").strip(),
        })
    photo_analysis = None
    raw_pa = raw.get("photo_analysis")
    if isinstance(raw_pa, dict):
        topo = str(raw_pa.get("topology") or "").strip().lower()
        cam = str(raw_pa.get("camera_angle") or "").strip().lower()
        photo_analysis = {
            "topology": topo if topo in {"rotational", "lofted_ergonomic", "prismatic_enclosure", "swept_tubular", "multi_part_product"} else "rotational",
            "camera_angle": cam if cam in {"ortho_front", "ortho_side", "three_quarter_perspective", "top_down", "multi_angle"} else "ortho_front",
            "is_concept_sketch": bool(raw_pa.get("is_concept_sketch")),
            "key_visual_features": [
                str(f).strip() for f in (raw_pa.get("key_visual_features") or []) if str(f).strip()
            ],
        }
    return {
        "image_kind": image_kind,
        "source_units": units,
        "title_block": raw.get("title_block") if isinstance(raw.get("title_block"), dict) else {},
        "photo_analysis": photo_analysis,
        "regions": regions,
    }


def validate_ocr_dimension_table(raw_table: Any) -> dict[str, Any]:
    """Validate Pass 2 OCR-first dimension table schema and literal symbol fidelity (no assumptions)."""
    if not isinstance(raw_table, dict):
        raise ValueError("Tabel dimensi harus berupa objek JSON.")
    source_units = raw_table.get("source_units")
    if source_units not in {"mm", "inch"}:
        raise ValueError("source_units harus 'mm' atau 'inch'.")
    raw_components = raw_table.get("components")
    if not isinstance(raw_components, list) or not raw_components:
        raise ValueError("components wajib berisi minimal 1 komponen.")
    components: list[dict[str, Any]] = []
    comp_keys: dict[str, str] = {}
    for item in raw_components:
        if not isinstance(item, dict):
            raise ValueError("Setiap item components harus berupa objek.")
        name = str(item.get("name") or "").strip()
        qty = item.get("quantity", 1)
        if not name or type(qty) is not int or qty < 1:
            raise ValueError("Setiap komponen wajib memiliki name dan quantity integer >= 1.")
        key = _doc_key(name)
        if key in comp_keys:
            raise ValueError(f"Komponen duplikat '{name}'; gabungkan menggunakan quantity.")
        comp_keys[key] = name
        components.append({"name": name, "quantity": qty})
    default_component = components[0]["name"]

    views_detected = [str(v).strip() for v in (raw_table.get("views_detected") or []) if str(v).strip()]
    if not views_detected:
        raise ValueError("views_detected wajib mencantumkan tampak sumber gambar.")

    raw_dims = raw_table.get("dimensions")
    if not isinstance(raw_dims, list) or not raw_dims:
        raise ValueError("dimensions pada gambar teknik tidak boleh kosong.")

    seen_ids: set[str] = set()
    normalized_dims: list[dict[str, Any]] = []
    for idx, row in enumerate(raw_dims, 1):
        if not isinstance(row, dict):
            raise ValueError(f"Baris dimensi #{idx} harus berupa objek.")
        ident = str(row.get("id") or f"D{idx}").strip()
        if not ident or ident in seen_ids:
            raise ValueError(f"ID dimensi '{ident}' tidak valid atau duplikat.")
        seen_ids.add(ident)

        comp_raw = str(row.get("component") or default_component).strip()
        comp_key = _doc_key(comp_raw)
        if comp_key not in comp_keys:
            if len(components) == 1:
                comp_name = default_component
            else:
                raise ValueError(f"{ident}: component '{comp_raw}' tidak cocok dengan daftar components.")
        else:
            comp_name = comp_keys[comp_key]

        raw_text = str(row.get("raw_text") or "").strip()
        if not raw_text:
            raise ValueError(f"{ident}: raw_text wajib menyalin teks callout asli dari gambar.")
        if _FORBIDDEN_ASSUMPTION_RE.search(raw_text):
            raise ValueError(
                f"{ident}: dilarang memasukkan ukuran asumsi/perkiraan ('{raw_text}') pada tahap ekstraksi OCR Pass 2."
            )

        kind = str(row.get("kind") or "").strip().lower()
        if kind not in DIMENSION_KINDS:
            raise ValueError(f"{ident}: kind '{kind}' harus salah satu dari {', '.join(DIMENSION_KINDS)}.")

        view_origin = str(row.get("view_origin") or "").strip()
        target_feature = str(row.get("target_feature") or "").strip()
        if not view_origin or not target_feature:
            raise ValueError(f"{ident}: view_origin dan target_feature wajib diisi.")
        if view_origin not in views_detected:
            views_detected.append(view_origin)

        conf = row.get("confidence")
        if type(conf) not in (int, float) or not math.isfinite(conf) or not (0.0 <= float(conf) <= 1.0):
            raise ValueError(f"{ident}: confidence harus angka 0.0 s/d 1.0.")
        confidence = round(float(conf), 3)

        parsed = parse_callout_symbols(raw_text, kind=kind, source_units=source_units)
        value_mm = row.get("value_mm")
        value_deg = row.get("value_deg")
        pitch_mm = row.get("pitch_mm")
        count_val = row.get("count")

        # Strict symbol-vs-kind & literal number verification
        if kind == "diameter":
            if parsed["has_radius_symbol"] and not parsed["has_diameter_symbol"]:
                raise ValueError(
                    f"{ident}: callout '{raw_text}' adalah radius R, bukan diameter; gunakan kind='radius' dengan nilai jari-jari aslinya."
                )
            if not _finite_pos(value_mm):
                raise ValueError(f"{ident}: diameter wajib memiliki value_mm positif.")
            if not any(abs(n - float(value_mm)) <= 0.05 for n in parsed["numbers_mm"]):
                raise ValueError(
                    f"{ident}: value_mm={value_mm} tidak cocok dengan angka diameter pada raw_text '{raw_text}' (jangan tertukar jumlah pola atau toleransi)."
                )
            if count_val is None and parsed["count"] is not None:
                count_val = parsed["count"]
        elif kind == "radius":
            if parsed["has_diameter_symbol"] and not parsed["has_radius_symbol"]:
                raise ValueError(f"{ident}: callout '{raw_text}' berlabel diameter Ø, bukan radius.")
            if not _finite_pos(value_mm):
                raise ValueError(f"{ident}: radius wajib memiliki value_mm positif.")
            if not any(abs(n - float(value_mm)) <= 0.05 for n in parsed["numbers_mm"]):
                raise ValueError(f"{ident}: value_mm={value_mm} tidak cocok dengan raw_text '{raw_text}'.")
        elif kind == "linear":
            if not _finite_pos(value_mm):
                raise ValueError(f"{ident}: dimensi linear wajib memiliki value_mm positif.")
            if not any(abs(n - float(value_mm)) <= 0.05 for n in parsed["numbers_mm"]):
                raise ValueError(f"{ident}: value_mm={value_mm} tidak cocok dengan raw_text '{raw_text}'.")
        elif kind == "thread":
            if parsed["thread_diameter_mm"] is None:
                raise ValueError(f"{ident}: kind='thread' memerlukan notasi ulir (mis. M10 atau M30×2.5) pada raw_text '{raw_text}'.")
            if not _finite_pos(value_mm) or abs(float(value_mm) - parsed["thread_diameter_mm"]) > 0.05:
                raise ValueError(
                    f"{ident}: diameter nominal ulir value_mm={value_mm} tidak cocok dengan '{raw_text}' (seharusnya {parsed['thread_diameter_mm']:g} mm)."
                )
            if pitch_mm is None:
                pitch_mm = parsed["thread_pitch_mm"]
            elif not _finite_pos(pitch_mm):
                raise ValueError(f"{ident}: pitch_mm ulir harus positif.")
            elif parsed["explicit_pitch"] and parsed["thread_pitch_mm"] is not None and abs(float(pitch_mm) - parsed["thread_pitch_mm"]) > 0.02:
                raise ValueError(
                    f"{ident}: pitch_mm={pitch_mm} bertentangan dengan callout '{raw_text}' (seharusnya {parsed['thread_pitch_mm']:g} mm)."
                )
            if count_val is None and parsed["count"] is not None:
                count_val = parsed["count"]
        elif kind == "chamfer":
            expected_c = parsed["chamfer_mm"]
            if not _finite_pos(value_mm):
                raise ValueError(f"{ident}: chamfer wajib memiliki value_mm positif.")
            if expected_c is not None and abs(float(value_mm) - expected_c) > 0.05:
                raise ValueError(f"{ident}: ukuran chamfer value_mm={value_mm} tidak cocok dengan '{raw_text}'.")
            elif expected_c is None and not any(abs(n - float(value_mm)) <= 0.05 for n in parsed["numbers_mm"]):
                raise ValueError(f"{ident}: ukuran chamfer value_mm={value_mm} tidak ditemukan pada '{raw_text}'.")
            if value_deg is None:
                value_deg = parsed["angle_deg"] or 45.0
        elif kind == "angle":
            deg = value_deg if _finite_pos(value_deg) else value_mm
            if not _finite_pos(deg) or float(deg) > 360.0:
                raise ValueError(f"{ident}: sudut harus berada pada rentang (0, 360] derajat.")
            expected_deg = parsed["angle_deg"]
            if expected_deg is not None and abs(float(deg) - expected_deg) > 0.05:
                raise ValueError(f"{ident}: sudut {deg} tidak cocok dengan raw_text '{raw_text}'.")
            elif expected_deg is None and not any(abs(n - float(deg)) <= 0.05 for n in parsed["numbers_mm"]):
                raise ValueError(f"{ident}: sudut {deg} tidak cocok dengan raw_text '{raw_text}'.")
            value_deg = float(deg)
            value_mm = None
        elif kind == "count":
            cnt = count_val if count_val is not None else value_mm
            if type(cnt) not in (int, float) or not float(cnt).is_integer() or int(cnt) < 1:
                raise ValueError(f"{ident}: count harus bilangan bulat >= 1.")
            cnt_int = int(cnt)
            if parsed["count"] is not None and cnt_int != parsed["count"]:
                raise ValueError(f"{ident}: count={cnt_int} tidak cocok dengan '{raw_text}' (terbaca {parsed['count']}).")
            count_val = cnt_int
            value_mm = None

        role = _infer_role(row, parsed)
        axis = str(row.get("axis") or "none").strip().lower()
        if axis not in {"x", "y", "z", "radial", "axial", "none"}:
            axis = "none"
        parent_feature = str(row["parent_feature"]).strip() if isinstance(row.get("parent_feature"), str) and row["parent_feature"].strip() else None

        normalized_dims.append({
            "id": ident,
            "component": comp_name,
            "raw_text": raw_text,
            "kind": kind,
            "value_mm": round(float(value_mm), 4) if _finite_pos(value_mm) else None,
            "value_deg": round(float(value_deg), 4) if _finite_pos(value_deg) else None,
            "pitch_mm": round(float(pitch_mm), 4) if _finite_pos(pitch_mm) else None,
            "count": int(count_val) if isinstance(count_val, (int, float)) and float(count_val).is_integer() and int(count_val) >= 1 else None,
            "through": parsed["through"],
            "equally_spaced": parsed["equally_spaced"],
            "is_pcd": parsed["is_pcd"] or role == "pcd",
            "view_origin": view_origin,
            "target_feature": target_feature,
            "role": role,
            "axis": axis,
            "parent_feature": parent_feature,
            "confidence": confidence,
        })

    chains = []
    for chain in raw_table.get("segment_chains") or []:
        if not isinstance(chain, dict):
            continue
        total_id = str(chain.get("total_id") or "").strip()
        seg_ids = [str(s).strip() for s in (chain.get("segment_ids") or []) if str(s).strip()]
        if total_id and seg_ids:
            chains.append({
                "component": comp_keys.get(_doc_key(chain.get("component") or default_component), default_component),
                "axis": str(chain.get("axis") or "axial").strip().lower(),
                "total_id": total_id,
                "segment_ids": seg_ids,
                "complete": bool(chain.get("complete", True)),
            })

    envelopes = []
    for env in raw_table.get("envelope_bindings") or []:
        if not isinstance(env, dict):
            continue
        cname = comp_keys.get(_doc_key(env.get("component") or default_component), default_component)
        envelopes.append({
            "component": cname,
            "length_mm": float(env["length_mm"]) if _finite_pos(env.get("length_mm")) else None,
            "width_mm": float(env["width_mm"]) if _finite_pos(env.get("width_mm")) else None,
            "height_mm": float(env["height_mm"]) if _finite_pos(env.get("height_mm")) else None,
            "dimension_ids": dict(env.get("dimension_ids") or {}),
        })

    critical_unknowns = [
        str(u).strip() for u in (raw_table.get("critical_unknowns") or []) if isinstance(u, str) and u.strip()
    ]
    clarification_suggestions = [
        item for item in (raw_table.get("clarification_suggestions") or []) if isinstance(item, dict)
    ]

    return {
        "source_units": source_units,
        "components": components,
        "views_detected": views_detected,
        "dimensions": normalized_dims,
        "segment_chains": chains,
        "envelope_bindings": envelopes,
        "critical_unknowns": critical_unknowns,
        "clarification_suggestions": clarification_suggestions,
    }


# ---------------------------------------------------------------------------
# Pass 3 — Deterministic Mathematical & Geometric Chain Validation
# ---------------------------------------------------------------------------

def validate_dimension_chains(
    table: dict[str, Any],
    *,
    min_confidence: float = MIN_KEY_CONFIDENCE,
) -> dict[str, Any]:
    """Check geometric/mathematical rules across extracted dimensions and flag reread targets."""
    dims = table.get("dimensions") or []
    by_id = {row["id"]: row for row in dims}
    conflicts: list[dict[str, Any]] = []
    low_confidence: list[dict[str, Any]] = []

    def add_conflict(code: str, ids: list[str], message: str) -> None:
        views = list(dict.fromkeys(by_id[i]["view_origin"] for i in ids if i in by_id))
        conflicts.append({"code": code, "dimension_ids": ids, "views": views, "message": message})

    # Group dimensions per component
    by_comp: dict[str, list[dict[str, Any]]] = {}
    for row in dims:
        by_comp.setdefault(row["component"], []).append(row)
        if row["confidence"] < min_confidence:
            low_confidence.append({
                "id": row["id"],
                "raw_text": row["raw_text"],
                "view_origin": row["view_origin"],
                "target_feature": row["target_feature"],
                "confidence": row["confidence"],
            })

    for comp, rows in by_comp.items():
        # Cross-view consistency for identical (target_feature, kind)
        seen_feature_kind: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            val = row["value_mm"] if row["value_mm"] is not None else row["value_deg"]
            if val is None:
                continue
            fkey = (row["target_feature"].strip().casefold(), row["kind"])
            prev = seen_feature_kind.get(fkey)
            if prev and prev["view_origin"] != row["view_origin"] and abs(prev["val"] - val) > 0.05:
                add_conflict(
                    "CROSS_VIEW_CONFLICT",
                    [prev["id"], row["id"]],
                    f"{comp}: ukuran '{row['target_feature']}' ({row['kind']}) bertentangan antar tampak "
                    f"({prev['id']}={prev['val']:g} pada '{prev['view_origin']}' vs {row['id']}={val:g} pada '{row['view_origin']}').",
                )
            else:
                seen_feature_kind[fkey] = {"id": row["id"], "val": val, "view_origin": row["view_origin"]}

        # Identify radial roles for concentric/boss/flange & PCD validation
        outer_rows = [r for r in rows if r["kind"] == "diameter" and r["role"] in {"outer_diameter", "boss_diameter"}]
        if not outer_rows:
            # Fallback: non-hole/non-pcd diameters when clearly named as body/flange/cylinder
            outer_rows = [
                r for r in rows
                if r["kind"] == "diameter" and not r["is_pcd"]
                and r["role"] not in {"inner_diameter", "counterbore_diameter", "hole_diameter", "pcd"}
            ]
        max_outer_row = max(outer_rows, key=lambda r: r["value_mm"] or 0.0) if outer_rows else None
        feature_outer_map: dict[str, dict[str, Any]] = {
            r["target_feature"].strip().casefold(): r for r in outer_rows
        }

        bore_rows = [r for r in rows if r["kind"] == "diameter" and r["role"] == "inner_diameter"]
        cbore_rows = [r for r in rows if r["kind"] == "diameter" and r["role"] == "counterbore_diameter"]
        hole_rows = [r for r in rows if r["kind"] == "diameter" and r["role"] == "hole_diameter"]
        pcd_rows = [r for r in rows if r["kind"] == "diameter" and (r["is_pcd"] or r["role"] == "pcd")]

        # 1. Inner bore & counterbore must be strictly smaller than outer boss/flange diameter
        for inner in [*bore_rows, *cbore_rows, *hole_rows]:
            host = None
            if inner.get("parent_feature"):
                pf_raw = inner["parent_feature"].strip()
                host = feature_outer_map.get(pf_raw.casefold())
                if host is None and pf_raw in by_id:
                    cand = by_id[pf_raw]
                    if cand["kind"] == "diameter" and cand["role"] in {"outer_diameter", "boss_diameter"}:
                        host = cand
            host = host or max_outer_row
            if host and inner["value_mm"] is not None and host["value_mm"] is not None:
                if inner["value_mm"] >= host["value_mm"] - 1e-6:
                    add_conflict(
                        "DIAMETER_HIERARCHY_CONFLICT",
                        [inner["id"], host["id"]],
                        f"{comp}: diameter lubang/counterbore {inner['id']} ({inner['raw_text']} = {inner['value_mm']:g} mm) "
                        f"harus lebih kecil dari diameter luar boss/flensa {host['id']} ({host['raw_text']} = {host['value_mm']:g} mm).",
                    )

        # Counterbore outer diameter must also exceed its matching inner bore diameter
        for cbore in cbore_rows:
            linked_bore = None
            if cbore.get("parent_feature"):
                pf = cbore["parent_feature"].strip().casefold()
                linked_bore = next(
                    (b for b in [*bore_rows, *hole_rows] if b["id"].casefold() == pf or b["target_feature"].strip().casefold() == pf),
                    None,
                )
            if linked_bore is None and len(bore_rows) == 1 and not hole_rows:
                linked_bore = bore_rows[0]
            elif linked_bore is None and len(hole_rows) == 1 and cbore.get("count") == hole_rows[0].get("count"):
                linked_bore = hole_rows[0]
            if linked_bore and cbore["value_mm"] <= linked_bore["value_mm"] + 1e-6:
                add_conflict(
                    "COUNTERBORE_SMALLER_THAN_BORE",
                    [cbore["id"], linked_bore["id"]],
                    f"{comp}: diameter counterbore {cbore['id']} ({cbore['value_mm']:g} mm) harus lebih besar dari diameter "
                    f"lubang tembusnya {linked_bore['id']} ({linked_bore['value_mm']:g} mm).",
                )

        # 2. PCD bounds: D_center + d_bolt < PCD < D_outer - d_bolt (radial: R_center + r_bolt < R_pcd < R_outer - r_bolt)
        center_bore_row = max(bore_rows, key=lambda r: r["value_mm"] or 0.0) if bore_rows else None
        bolt_hole_row = hole_rows[0] if hole_rows else None
        for pcd in pcd_rows:
            pcd_d = pcd["value_mm"] or 0.0
            bolt_d = (bolt_hole_row["value_mm"] or 0.0) if bolt_hole_row else 0.0
            bolt_r = bolt_d / 2.0
            if center_bore_row and center_bore_row["value_mm"] is not None:
                center_d = center_bore_row["value_mm"]
                min_pcd = center_d + bolt_d
                if pcd_d <= center_d + 1e-6 or pcd_d <= min_pcd + 1e-6:
                    ids = [pcd["id"], center_bore_row["id"]] + ([bolt_hole_row["id"]] if bolt_hole_row else [])
                    add_conflict(
                        "PCD_INNER_COLLISION",
                        ids,
                        f"{comp}: PCD {pcd['id']} ({pcd_d:g} mm) terlalu kecil terhadap lubang tengah "
                        f"{center_bore_row['id']} ({center_d:g} mm)"
                        + (f" dengan lubang baut {bolt_hole_row['id']} (Ø{bolt_d:g}, r={bolt_r:g} mm); minimal > {min_pcd:g} mm." if bolt_d else "."),
                    )
            if max_outer_row and max_outer_row["value_mm"] is not None:
                outer_d = max_outer_row["value_mm"]
                # Radial outer edge minus bolt hole radius: R_pcd < R_outer - r_bolt  <=>  D_pcd < D_outer - 2*r_bolt,
                # and also strictly < D_outer - r_bolt when bolt_d == 0.
                max_pcd_physical = outer_d - (2.0 * bolt_r if bolt_r > 0 else 0.0)
                if pcd_d >= max_pcd_physical - 1e-6:
                    ids = [pcd["id"], max_outer_row["id"]] + ([bolt_hole_row["id"]] if bolt_hole_row else [])
                    add_conflict(
                        "PCD_OUTER_BREAKTHROUGH",
                        ids,
                        f"{comp}: PCD {pcd['id']} ({pcd_d:g} mm, R_pcd={pcd_d / 2:g} mm) melampaui batas aman tepi luar "
                        f"{max_outer_row['id']} (Ø{outer_d:g} mm, R_luar={outer_d / 2:g} mm) dikurangi jari-jari lubang baut "
                        f"(r={bolt_r:g} mm -> batas PCD < {max_pcd_physical:g} mm).",
                    )

        # 3. Stepped length/height segment chains vs total envelope
        explicit_chain_axes: set[str] = set()
        for chain in table.get("segment_chains") or []:
            if _doc_key(chain.get("component")) != _doc_key(comp):
                continue
            total_row = by_id.get(chain["total_id"])
            seg_rows = [by_id[sid] for sid in chain["segment_ids"] if sid in by_id]
            if not total_row or total_row["value_mm"] is None or not seg_rows or any(r["value_mm"] is None for r in seg_rows):
                add_conflict(
                    "INVALID_SEGMENT_CHAIN_REF",
                    [chain["total_id"], *chain["segment_ids"]],
                    f"{comp}: rantai segmen merujuk ID dimensi yang tidak ditemukan atau bukan ukuran mm.",
                )
                continue
            explicit_chain_axes.add(chain["axis"])
            seg_sum = sum(r["value_mm"] for r in seg_rows)
            total_mm = total_row["value_mm"]
            ids = [total_row["id"], *[r["id"] for r in seg_rows]]
            if chain.get("complete", True):
                if abs(seg_sum - total_mm) > 0.05:
                    parts_txt = " + ".join(f"{r['id']}({r['value_mm']:g})" for r in seg_rows)
                    add_conflict(
                        "SEGMENT_SUM_MISMATCH",
                        ids,
                        f"{comp}: jumlah segmen bertingkat ({parts_txt} = {seg_sum:g} mm) tidak konsisten dengan "
                        f"dimensi total {total_row['id']} ({total_mm:g} mm).",
                    )
            else:
                if seg_sum >= total_mm - 0.05:
                    parts_txt = " + ".join(f"{r['id']}({r['value_mm']:g})" for r in seg_rows)
                    add_conflict(
                        "PARTIAL_SEGMENTS_EXCEED_TOTAL",
                        ids,
                        f"{comp}: jumlah segmen parsial ({parts_txt} = {seg_sum:g} mm) >= dimensi total "
                        f"{total_row['id']} ({total_mm:g} mm); periksa apakah garis ukur adalah baseline dari datum yang sama.",
                    )

        # Auto-check axis envelope vs step_length/depth even if segment_chains wasn't explicitly populated
        axis_totals: dict[str, dict[str, Any]] = {}
        for r in rows:
            if r["value_mm"] is None:
                continue
            if r["role"] == "envelope_length":
                axis_totals[r["axis"] if r["axis"] in {"x", "y", "z", "axial"} else "axial"] = r
            elif r["role"] == "envelope_height":
                axis_totals[r["axis"] if r["axis"] in {"x", "y", "z"} else "y"] = r
            elif r["role"] == "envelope_width":
                axis_totals[r["axis"] if r["axis"] in {"x", "y", "z"} else "x"] = r

        for axis_name, total_row in axis_totals.items():
            total_mm = total_row["value_mm"]
            matching_steps = [
                r for r in rows
                if r["id"] != total_row["id"]
                and r["value_mm"] is not None
                and r["role"] == "step_length"
                and (r["axis"] == axis_name or (axis_name == "axial" and r["axis"] in {"axial", "none"}))
            ]
            for step_r in matching_steps:
                if step_r["value_mm"] > total_mm + 0.05:
                    add_conflict(
                        "STEP_EXCEEDS_TOTAL",
                        [step_r["id"], total_row["id"]],
                        f"{comp}: panjang segmen {step_r['id']} ({step_r['value_mm']:g} mm) melebihi dimensi total "
                        f"{total_row['id']} ({total_mm:g} mm).",
                    )
            if axis_name not in explicit_chain_axes and len(matching_steps) >= 2:
                seg_sum = sum(r["value_mm"] for r in matching_steps)
                # Contiguous step_length partition of at least 2 steps must not exceed total, and if named step_1..step_n check sum!
                numbered = all(re.search(r"step[_\s-]?\d+|segmen[_\s-]?\d+", r["target_feature"], re.I) for r in matching_steps)
                if numbered and abs(seg_sum - total_mm) > 0.05:
                    parts_txt = " + ".join(f"{r['id']}({r['value_mm']:g})" for r in matching_steps)
                    add_conflict(
                        "SEGMENT_SUM_MISMATCH",
                        [total_row["id"], *[r["id"] for r in matching_steps]],
                        f"{comp}: jumlah segmen bertingkat ({parts_txt} = {seg_sum:g} mm) tidak cocok dengan total "
                        f"{total_row['id']} ({total_mm:g} mm).",
                    )
                elif seg_sum > total_mm + 0.05:
                    parts_txt = " + ".join(f"{r['id']}({r['value_mm']:g})" for r in matching_steps)
                    add_conflict(
                        "SEGMENT_SUM_MISMATCH",
                        [total_row["id"], *[r["id"] for r in matching_steps]],
                        f"{comp}: jumlah segmen ({parts_txt} = {seg_sum:g} mm) melebihi total {total_row['id']} ({total_mm:g} mm).",
                    )

    problematic_views = list(dict.fromkeys([
        *(v for c in conflicts for v in c["views"]),
        *(item["view_origin"] for item in low_confidence),
    ]))
    return {
        "valid": len(conflicts) == 0,
        "needs_reread": bool(conflicts or low_confidence),
        "conflicts": conflicts,
        "low_confidence": low_confidence,
        "problematic_views": problematic_views,
    }


def build_targeted_reread_prompt(table: dict[str, Any], validation: dict[str, Any]) -> str:
    """Build focused Pass 3 self-verification prompt highlighting exact numeric conflicts & low-confidence rows."""
    lines = [
        "PASS 3 — VERIFIKASI ULANG TERARAH PADA CROP AREA BERMASALAH:",
        "Validator matematis mendeteksi konflik angka atau confidence rendah pada pembacaan dimensi sebelumnya.",
        "Periksa kembali piksel asli pada CROP TAJAM tampak terkait di bawah ini (perhatikan angka kecil, titik desimal, Ø vs R, M×pitch, PCD, garis extension, dan baseline vs segmen seri).",
        "DILARANG mengarang asumsi; perbaiki hanya berdasarkan angka yang benar-benar tertulis di gambar.",
    ]
    if validation.get("conflicts"):
        lines.append("\nKONFLIK GEOMETRIS / MATEMATIKA YANG HARUS DISELESAIKAN:")
        for idx, conflict in enumerate(validation["conflicts"], 1):
            lines.append(f"  {idx}. [{conflict['code']}] (ID: {', '.join(conflict['dimension_ids'])}, tampak: {', '.join(conflict['views'])}): {conflict['message']}")
    if validation.get("low_confidence"):
        lines.append("\nDIMENSI CONFIDENCE RENDAH YANG HARUS DIVERIFIKASI ULANG:")
        for item in validation["low_confidence"]:
            lines.append(
                f"  - {item['id']} ('{item['raw_text']}', fitur '{item['target_feature']}', tampak '{item['view_origin']}', confidence={item['confidence']})"
            )
    lines.append(
        "\nPanggil `reread_targeted_dimensions` dengan `updated_dimensions` berisi baris yang diperbaiki/dikonfirmasi ulang "
        "(gunakan ID yang sama untuk memperbaiki baris lama, atau `removed_ids` bila baris sebelumnya salah baca artefak garis)."
    )
    return "\n".join(lines)


def apply_targeted_reread_patch(table: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Merge targeted Pass 3 re-read updates into the Pass 2 table and re-validate OCR rules."""
    if not isinstance(patch, dict):
        raise ValueError("Hasil verifikasi ulang Pass 3 bukan objek JSON yang valid.")
    merged = copy.deepcopy(table)
    removed = {str(i).strip() for i in (patch.get("removed_ids") or []) if str(i).strip()}
    existing = [row for row in merged["dimensions"] if row["id"] not in removed]
    by_id = {row["id"]: idx for idx, row in enumerate(existing)}
    for updated in patch.get("updated_dimensions") or []:
        if not isinstance(updated, dict):
            continue
        ident = str(updated.get("id") or "").strip()
        if ident in by_id:
            base = dict(existing[by_id[ident]])
            base.update({k: v for k, v in updated.items() if v is not None or k in {"value_mm", "value_deg", "pitch_mm", "count", "parent_feature"}})
            existing[by_id[ident]] = base
        else:
            existing.append(updated)
    merged["dimensions"] = existing
    if isinstance(patch.get("segment_chains"), list):
        merged["segment_chains"] = patch["segment_chains"]
    if isinstance(patch.get("envelope_bindings"), list):
        merged["envelope_bindings"] = patch["envelope_bindings"]
    if isinstance(patch.get("critical_unknowns"), list):
        merged["critical_unknowns"] = patch["critical_unknowns"]
    if isinstance(patch.get("clarification_suggestions"), list):
        merged["clarification_suggestions"] = patch["clarification_suggestions"]
    validated = validate_ocr_dimension_table(merged)
    validated["verification_notes"] = [
        str(n).strip() for n in (patch.get("verification_notes") or []) if str(n).strip()
    ]
    return validated


def build_hybrid_drawing_clarification(
    table: dict[str, Any],
    chain_validation: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build a concise Smart Hybrid clarification card ONLY when critical unknowns or unresolved conflicts remain."""
    unknowns = [
        str(u).strip()
        for u in (table.get("critical_unknowns") or [])
        if isinstance(u, str) and u.strip()
    ]
    conflicts = [
        str(c.get("message") or "").strip()
        for c in ((chain_validation or {}).get("conflicts") or [])
        if isinstance(c, dict) and str(c.get("message") or "").strip()
    ]
    combined = list(dict.fromkeys([*unknowns, *conflicts]))
    if not combined:
        return None

    suggestions = table.get("clarification_suggestions")
    suggestions = suggestions if isinstance(suggestions, list) else []
    questions: list[dict[str, Any]] = []
    for idx, q_text in enumerate(combined[:3]):
        matched = next(
            (item for item in suggestions if isinstance(item, dict) and str(item.get("question") or "").strip() == q_text),
            {},
        )
        options: list[dict[str, Any]] = []
        for opt in (matched.get("options") or [])[:3] if isinstance(matched.get("options"), list) else []:
            if not isinstance(opt, dict):
                continue
            label = str(opt.get("label") or "").strip()
            val = str(opt.get("value") or label).strip()
            desc = str(opt.get("description") or "").strip()
            if label and val:
                options.append({
                    "label": label,
                    "value": val,
                    "description": desc or "Usulan interpretasi teknik berbasis gambar.",
                    "recommended": bool(opt.get("recommended", False)),
                })
        if not options:
            options = [
                {
                    "label": "Gunakan asumsi teknik standar",
                    "value": f"Lanjutkan dengan asumsi teknik paling masuk akal untuk: {q_text}",
                    "description": "AI memilih nilai proporsional standar industri agar pemodelan langsung berjalan.",
                    "recommended": True,
                },
                {
                    "label": "Isi angka ukuran pasti (Detail lainnya)",
                    "value": f"Saya akan memasukkan nilai dimensi pasti untuk: {q_text}",
                    "description": "Ketik angka ukuran yang benar dari gambar teknik asli pada kolom kustom.",
                    "recommended": False,
                },
            ]
        rec_idx = next((i for i, o in enumerate(options) if o.get("recommended")), 0)
        for i, o in enumerate(options):
            o["recommended"] = i == rec_idx
        questions.append({
            "id": f"hybrid_drawing_{idx}",
            "question": q_text,
            "allow_custom": True,
            "options": options,
        })
    return {
        "intro": "Sebagian dimensi kritis gambar teknik tampak buram/konflik setelah verifikasi zoom. Mohon konfirmasi singkat agar eksekusi 3D akurat:",
        "questions": questions,
    }


# ---------------------------------------------------------------------------
# Pass 4 — Locking Dimension Table & Enforcing CAD Plan + Final Model Checks
# ---------------------------------------------------------------------------

def lock_dimension_table(
    table: dict[str, Any],
    *,
    reread_performed: bool = False,
) -> dict[str, Any]:
    """Finalize and lock a validated dimension table as the single source of truth for CAD planning."""
    ocr_checked = validate_ocr_dimension_table(table)
    chain_check = validate_dimension_chains(ocr_checked)
    if not chain_check["valid"]:
        details = "; ".join(c["message"] for c in chain_check["conflicts"])
        raise ValueError(f"Tabel dimensi belum dapat dikunci karena masih ada konflik matematis: {details}")

    locked = copy.deepcopy(ocr_checked)
    dims = locked["dimensions"]

    # Summarize locked threads & patterns & envelopes per component
    threads: list[dict[str, Any]] = []
    patterns: list[dict[str, Any]] = []
    by_comp: dict[str, list[dict[str, Any]]] = {}
    for row in dims:
        by_comp.setdefault(row["component"], []).append(row)

    for comp, rows in by_comp.items():
        # Threads: pair M-thread row with explicit thread length if present on same target_feature
        for r in rows:
            if r["kind"] != "thread":
                continue
            tf = r["target_feature"].strip().casefold()
            length_row = next(
                (
                    lr for lr in rows
                    if lr["kind"] == "linear" and lr["value_mm"] is not None
                    and (lr["target_feature"].strip().casefold() == tf
                         or (lr.get("parent_feature") or "").strip().casefold() in {tf, r["id"].casefold()}
                         or ("thread" in lr["target_feature"].lower() or "ulir" in lr["target_feature"].lower()))
                ),
                None,
            )
            threads.append({
                "id": r["id"],
                "component": comp,
                "raw_text": r["raw_text"],
                "diameter_mm": r["value_mm"],
                "pitch_mm": r["pitch_mm"],
                "length_mm": length_row["value_mm"] if length_row else None,
                "size": f"M{r['value_mm']:g}x{r['pitch_mm']:g}" if r["pitch_mm"] else f"M{r['value_mm']:g}",
            })

        # Patterns: pair count >= 2 with hole diameter and PCD / spacing
        pcd_row = next((pr for pr in rows if pr["kind"] == "diameter" and (pr["is_pcd"] or pr["role"] == "pcd")), None)
        hole_rows = [hr for hr in rows if hr["kind"] == "diameter" and hr["role"] == "hole_diameter"]
        count_rows = [cr for cr in rows if cr["kind"] == "count" and (cr["count"] or 0) >= 2]
        handled_hole_ids: set[str] = set()
        for cr in count_rows:
            matched_hole = next(
                (hr for hr in hole_rows if hr["count"] == cr["count"] or hr["view_origin"] == cr["view_origin"]),
                hole_rows[0] if len(hole_rows) == 1 else None,
            )
            if matched_hole:
                handled_hole_ids.add(matched_hole["id"])
            patterns.append({
                "id": cr["id"],
                "component": comp,
                "count": cr["count"],
                "hole_diameter_mm": matched_hole["value_mm"] if matched_hole else None,
                "pcd_mm": pcd_row["value_mm"] if pcd_row else None,
                "equally_spaced": bool(cr["equally_spaced"] or (matched_hole and matched_hole["equally_spaced"])),
                "target_feature": cr["target_feature"],
            })
        for hr in hole_rows:
            if hr["id"] not in handled_hole_ids and (hr["count"] or 0) >= 2:
                patterns.append({
                    "id": hr["id"],
                    "component": comp,
                    "count": hr["count"],
                    "hole_diameter_mm": hr["value_mm"],
                    "pcd_mm": pcd_row["value_mm"] if pcd_row else None,
                    "equally_spaced": bool(hr["equally_spaced"]),
                    "target_feature": hr["target_feature"],
                })

    locked["locked"] = True
    locked["reread_performed"] = reread_performed
    locked["locked_threads"] = threads
    locked["locked_patterns"] = patterns
    locked["allowed_values_mm"] = _compute_allowed_values_by_component(locked)
    return locked


def _compute_allowed_values_by_component(locked: dict[str, Any]) -> dict[str, list[float]]:
    """Compute exact locked mm values and direct geometric derivatives (D/2, 2R, a±b) per component."""
    result: dict[str, set[float]] = {}
    for row in locked.get("dimensions") or []:
        comp = _doc_key(row["component"])
        bucket = result.setdefault(comp, set())
        val = row.get("value_mm")
        if _finite_pos(val):
            bucket.add(round(float(val), 4))
            if row["kind"] in {"diameter", "linear"}:
                bucket.add(round(float(val) / 2.0, 4))
            elif row["kind"] == "radius":
                bucket.add(round(float(val) * 2.0, 4))
        if _finite_pos(row.get("pitch_mm")):
            bucket.add(round(float(row["pitch_mm"]), 4))
    for env in locked.get("envelope_bindings") or []:
        comp = _doc_key(env.get("component"))
        bucket = result.setdefault(comp, set())
        for key in ("length_mm", "width_mm", "height_mm"):
            if _finite_pos(env.get(key)):
                bucket.add(round(float(env[key]), 4))
                bucket.add(round(float(env[key]) / 2.0, 4))
    for comp, base_vals in list(result.items()):
        base_list = sorted(base_vals)
        derived = set(base_vals)
        for i, a in enumerate(base_list):
            for b in base_list[i:]:
                derived.add(round(a + b, 4))
                if b - a > 1e-4:
                    derived.add(round(b - a, 4))
                    derived.add(round((b - a) / 2.0, 4))
                derived.add(round((a + b) / 4.0, 4))
        result[comp] = sorted(derived)
    return {k: v for k, v in result.items()}


def format_locked_dimensions_prompt(locked_table: dict[str, Any]) -> str:
    """Format the locked dimension table for injection into CAD planner & executor prompts."""
    lines = [
        "\nTABEL DIMENSI TERKUNCI (LOCKED SOURCE OF TRUTH — DILARANG MENYIMPANG):",
        f"Satuan sumber: {locked_table.get('source_units', 'mm')} | Tampak terdeteksi: {', '.join(locked_table.get('views_detected', []))}",
    ]
    for row in locked_table.get("dimensions") or []:
        if row["kind"] == "angle":
            val_str = f"{row['value_deg']:g}°"
        elif row["kind"] == "count":
            val_str = f"{row['count']}x" + (" EQUI-SP" if row.get("equally_spaced") else "")
        elif row["kind"] == "thread":
            val_str = f"M{row['value_mm']:g}" + (f"×{row['pitch_mm']:g}" if row.get("pitch_mm") else "")
        else:
            val_str = f"{row['value_mm']:g} mm" + (" THRU" if row.get("through") else "")
        lines.append(
            f"  - [{row['id']}] {row['component']}.{row['target_feature']} ({row['kind']}, {row['role']}, tampak {row['view_origin']}): "
            f"'{row['raw_text']}' => {val_str}"
        )
    for env in locked_table.get("envelope_bindings") or []:
        axes = [f"{k}={env[k]:g} mm" for k in ("length_mm", "width_mm", "height_mm") if _finite_pos(env.get(k))]
        if axes:
            lines.append(f"  - Envelope terkunci {env['component']}: {', '.join(axes)}")
    lines.append(
        "ATURAN PENGUNCIAN: Semua parameter fitur rencana CAD WAJIB memakai angka dari tabel terkunci di atas "
        "(atau turunan aritmetika pastinya). Hanya detail yang benar-benar tidak ada di tabel yang boleh diisi "
        "sebagai asumsi teknik rasional dan WAJIB ditulis eksplisit di `assumptions`."
    )
    return "\n".join(lines)


def validate_plan_against_locked_table(plan: dict[str, Any], locked_table: dict[str, Any] | None) -> None:
    """Reject any Feature Plan or Blueprint whose dimensions deviate from the locked dimension table."""
    if not locked_table or not isinstance(locked_table, dict) or not locked_table.get("locked"):
        return
    if not isinstance(plan, dict):
        raise ValueError("Rencana CAD tidak valid untuk diperiksa terhadap tabel dimensi terkunci.")

    dims = locked_table.get("dimensions") or []
    by_id = {row["id"]: row for row in dims}
    locked_comps = {_doc_key(c["name"]) for c in locked_table.get("components") or []}
    allowed_map = locked_table.get("allowed_values_mm") or _compute_allowed_values_by_component(locked_table)
    assumptions = [str(a).strip() for a in (plan.get("assumptions") or []) if str(a).strip()]

    # Determine whether `plan` is a `submit_feature_plan` payload (`features`) or a `blueprint` payload (`feature_sequence`).
    is_feature_plan = isinstance(plan.get("features"), list)
    sequence = plan.get("features") if is_feature_plan else plan.get("feature_sequence") or []

    # 1. Check locked envelope bindings on blueprint payloads
    env_by_comp = {_doc_key(e["component"]): e for e in locked_table.get("envelope_bindings") or []}
    if not is_feature_plan and isinstance(plan.get("component_dimensions_mm"), list):
        for comp_env in plan["component_dimensions_mm"]:
            ckey = _doc_key(comp_env.get("component"))
            if locked_comps and ckey not in locked_comps:
                raise ValueError(f"Komponen '{comp_env.get('component')}' tidak ada pada tabel dimensi terkunci.")
            locked_env = env_by_comp.get(ckey)
            if locked_env:
                known_locked = sorted(
                    float(locked_env[k]) for k in ("length_mm", "width_mm", "height_mm") if _finite_pos(locked_env.get(k))
                )
                actual_sorted = sorted(float(comp_env[k]) for k in ("length", "width", "height") if _finite_pos(comp_env.get(k)))
                for req_val in known_locked:
                    if not any(abs(a - req_val) <= 0.1 for a in actual_sorted):
                        raise ValueError(
                            f"Envelope rencana untuk '{comp_env.get('component')}' ({actual_sorted} mm) menyimpang dari "
                            f"ukuran envelope tabel terkunci ({req_val:g} mm)."
                        )

    # Max locked outer envelope bound per component (only when all 3 envelope axes are locked)
    max_envelope_by_comp: dict[str, float] = {}
    for ckey, env in env_by_comp.items():
        vals = [float(env[k]) for k in ("length_mm", "width_mm", "height_mm") if _finite_pos(env.get(k))]
        if len(vals) == 3:
            max_envelope_by_comp[ckey] = max(vals)

    # 2. Check each feature step against locked IDs, threads, patterns, and allowed numeric values
    planned_numbers_by_comp: dict[str, list[float]] = {}
    planned_threads: list[tuple[str, float, float | None, float | None]] = []
    planned_pattern_counts: list[tuple[str, int]] = []

    for step_item in sequence:
        if not isinstance(step_item, dict):
            continue
        comp_name = step_item.get("component") or plan.get("part_name") or (locked_table["components"][0]["name"] if locked_table.get("components") else "")
        ckey = _doc_key(comp_name)
        if locked_comps and ckey not in locked_comps:
            raise ValueError(f"Tahap '{step_item.get('id') or step_item.get('feature')}' memakai komponen '{comp_name}' di luar tabel dimensi terkunci.")

        step_dims = step_item.get("dimensions") if is_feature_plan else step_item.get("key_dimensions")
        step_dims = step_dims if isinstance(step_dims, dict) else {}
        step_label = str(step_item.get("id") or step_item.get("cad_name") or step_item.get("feature") or f"step #{step_item.get('step')}")
        op = str(step_item.get("operation") or step_item.get("operation_type") or "").lower()

        # Check explicit dimension_refs / dimension_bindings if provided
        refs = step_item.get("dimension_refs") or step_item.get("dimension_bindings") or {}
        if isinstance(refs, dict):
            for param_key, ref_id in refs.items():
                if ref_id not in by_id:
                    raise ValueError(f"{step_label}: referensi dimensi '{ref_id}' tidak ada di tabel terkunci.")
                locked_row = by_id[ref_id]
                actual_val = step_dims.get(param_key)
                if not isinstance(actual_val, (int, float)):
                    continue
                expected_candidates: list[float] = []
                if locked_row["value_mm"] is not None:
                    expected_candidates.append(locked_row["value_mm"])
                    if any(tok in param_key.lower() for tok in ("radius", "offset", "half")) and locked_row["kind"] == "diameter":
                        expected_candidates.append(locked_row["value_mm"] / 2.0)
                    elif "diameter" in param_key.lower() and locked_row["kind"] == "radius":
                        expected_candidates.append(locked_row["value_mm"] * 2.0)
                if locked_row["value_deg"] is not None:
                    expected_candidates.append(locked_row["value_deg"])
                if locked_row["count"] is not None:
                    expected_candidates.append(float(locked_row["count"]))
                if locked_row["pitch_mm"] is not None and "pitch" in param_key.lower():
                    expected_candidates.append(locked_row["pitch_mm"])
                if expected_candidates and not any(abs(float(actual_val) - exp) <= 0.05 for exp in expected_candidates):
                    raise ValueError(
                        f"{step_label}: parameter {param_key}={actual_val:g} menyimpang dari dimensi terkunci "
                        f"{ref_id} ('{locked_row['raw_text']}' => {expected_candidates[0]:g})."
                    )

        # Record threads & patterns for coverage and exactness check
        if op == "thread" or isinstance(step_item.get("thread"), dict):
            if is_feature_plan:
                tdia = step_dims.get("diameterMm")
                tpitch = step_dims.get("pitchMm")
                tlen = step_dims.get("lengthMm", step_dims.get("depthMm"))
            else:
                tspec = step_item.get("thread") or {}
                m = re.search(r"M\s*(\d+(?:\.\d+)?)(?:\s*[x×X]\s*(\d+(?:\.\d+)?))?", str(tspec.get("size") or ""), re.I)
                tdia = float(m.group(1)) if m else step_dims.get("diameterMm")
                tpitch = float(m.group(2)) if (m and m.group(2)) else step_dims.get("pitchMm")
                tlen = tspec.get("depthMm", step_dims.get("depthMm", step_dims.get("lengthMm")))
            if _finite_pos(tdia):
                planned_threads.append((ckey, float(tdia), float(tpitch) if _finite_pos(tpitch) else None, float(tlen) if _finite_pos(tlen) else None))

        if op in {"pattern_circular", "pattern_linear"} or "count" in step_dims:
            cnt = step_dims.get("count")
            if isinstance(cnt, (int, float)) and int(cnt) >= 2:
                planned_pattern_counts.append((ckey, int(cnt)))
        elif op == "mirror":
            planned_pattern_counts.append((ckey, 2))
        elif op in {"hole", "cut_extrude"}:
            desc_blob = f"{step_item.get('description') or ''} {step_item.get('feature') or ''}"
            if re.search(
                r"\b(?:2\s*[x×\-]|dua\b|two\b|both\b|sepasang\b|pair(?:ed)?\b|simetris\b|koaksial\b|coaxial\b|through_all_both\b)",
                desc_blob,
                re.I,
            ):
                planned_pattern_counts.append((ckey, 2))

        # Numeric parameter check against component allowed values & max envelope
        allowed_vals = allowed_map.get(ckey, [])
        max_env = max_envelope_by_comp.get(ckey)
        comp_rows = [r for r in dims if _doc_key(r["component"]) == ckey]

        assumptions_blob = " ".join(assumptions)

        def _cited_in_assumptions(num: float) -> bool:
            if not assumptions_blob:
                return False
            token = f"{num:g}".replace(".", r"[.,]")
            return bool(re.search(rf"(?<![\d.,]){token}(?![\d.,])", assumptions_blob))

        for param_key, val in step_dims.items():
            if type(val) not in (int, float) or not math.isfinite(val):
                continue
            fval = float(val)
            if param_key == "count":
                locked_counts = [r["count"] for r in comp_rows if r["count"] is not None]
                if locked_counts and int(round(fval)) not in locked_counts:
                    raise ValueError(
                        f"{step_label}: jumlah pola count={int(round(fval))} menyimpang dari tabel dimensi terkunci ({locked_counts})."
                    )
                continue
            if param_key.endswith("Deg"):
                locked_angles = [r["value_deg"] for r in comp_rows if r["value_deg"] is not None]
                equi_angles = [360.0 / p["count"] for p in locked_table.get("locked_patterns", []) if _doc_key(p["component"]) == ckey and p.get("equally_spaced") and p.get("count")]
                valid_angles = [*locked_angles, *equi_angles, 360.0]
                if locked_angles and op not in {"pattern_circular", "revolve", "cut_revolve"} and not any(abs(fval - a) <= 0.1 for a in valid_angles):
                    raise ValueError(
                        f"{step_label}: sudut {param_key}={fval:g}° menyimpang dari tabel dimensi terkunci ({locked_angles})."
                    )
                continue
            if not (param_key.endswith("Mm") or param_key in {"length", "width", "height", "depth", "diameter", "radius", "thickness"}):
                continue

            planned_numbers_by_comp.setdefault(ckey, []).append(fval)
            if max_env is not None and param_key not in {"centerOffsetMm"} and fval > max_env + 0.5:
                raise ValueError(
                    f"{step_label}: parameter {param_key}={fval:g} mm melebihi batas envelope terkunci ({max_env:g} mm)."
                )

            # Strict kind-specific checks first (so linear sums like 20+2=22 or R3=3 never excuse wrong diameter/pitch)
            pkey_lower = param_key.lower()
            if "pitch" in pkey_lower:
                locked_pitches = [r["pitch_mm"] for r in comp_rows if r["pitch_mm"] is not None]
                if locked_pitches and not any(abs(fval - p) <= 0.03 for p in locked_pitches):
                    raise ValueError(
                        f"{step_label}: pitch {param_key}={fval:g} mm menyimpang dari pitch ulir terkunci ({locked_pitches} mm)."
                    )
                continue
            if "diameter" in pkey_lower:
                locked_dias = [
                    *(r["value_mm"] for r in comp_rows if r["kind"] in {"diameter", "thread"} and r["value_mm"] is not None),
                    *(r["value_mm"] * 2.0 for r in comp_rows if r["kind"] == "radius" and r["value_mm"] is not None),
                ]
                if locked_dias and not any(abs(fval - d) <= 0.06 for d in locked_dias) and not _cited_in_assumptions(fval):
                    raise ValueError(
                        f"{step_label}: diameter {param_key}={fval:g} mm menyimpang dari diameter tabel dimensi terkunci ({locked_dias} mm)."
                    )
                continue
            if op == "fillet" and "radius" in pkey_lower:
                locked_radii = [r["value_mm"] for r in comp_rows if r["kind"] == "radius" and r["value_mm"] is not None]
                if locked_radii and not any(abs(fval - rad) <= 0.06 for rad in locked_radii) and not _cited_in_assumptions(fval):
                    raise ValueError(
                        f"{step_label}: radius fillet {fval:g} mm menyimpang dari radius tabel dimensi terkunci ({locked_radii} mm)."
                    )
                continue
            if op == "chamfer":
                locked_chamfers = [r["value_mm"] for r in comp_rows if r["kind"] == "chamfer" and r["value_mm"] is not None]
                if locked_chamfers and not any(abs(fval - ch) <= 0.06 for ch in locked_chamfers) and not _cited_in_assumptions(fval):
                    raise ValueError(
                        f"{step_label}: chamfer {fval:g} mm menyimpang dari tabel dimensi terkunci ({locked_chamfers} mm)."
                    )
                continue

            if allowed_vals and not any(abs(fval - a) <= 0.06 for a in allowed_vals) and not _cited_in_assumptions(fval):
                raise ValueError(
                    f"{step_label}: ukuran {param_key}={fval:g} mm tidak ditemukan pada tabel dimensi terkunci; "
                    "gunakan angka terkunci atau cantumkan angka asumsi eksplisit pada `assumptions` bila memang tidak tertera di gambar."
                )

    # 3. Verify locked threads match planned threads when threads exist in the plan or full feature plan
    for lthread in locked_table.get("locked_threads") or []:
        tcomp = _doc_key(lthread["component"])
        comp_threads = [pt for pt in planned_threads if pt[0] == tcomp]
        if is_feature_plan or comp_threads:
            matched = next(
                (
                    pt for pt in comp_threads
                    if abs(pt[1] - lthread["diameter_mm"]) <= 0.05
                    and (lthread["pitch_mm"] is None or pt[2] is None or abs(pt[2] - lthread["pitch_mm"]) <= 0.05)
                    and (lthread["length_mm"] is None or pt[3] is None or abs(pt[3] - lthread["length_mm"]) <= 0.1)
                ),
                None,
            )
            if matched is None:
                raise ValueError(
                    f"Rencana CAD menyimpang atau melewatkan ulir terkunci {lthread['id']} "
                    f"('{lthread['raw_text']}' => {lthread['size']}"
                    + (f", panjang {lthread['length_mm']:g} mm" if lthread["length_mm"] else "")
                    + f") pada komponen {lthread['component']}."
                )

    # 4. Verify locked patterns are respected in full `submit_feature_plan`
    if is_feature_plan:
        for lpat in locked_table.get("locked_patterns") or []:
            pcomp = _doc_key(lpat["component"])
            if not any(pc == pcomp and cnt == lpat["count"] for pc, cnt in planned_pattern_counts):
                raise ValueError(
                    f"Rencana fitur belum mencakup atau mengubah jumlah pola terkunci {lpat['id']} "
                    f"({lpat['count']}x pada '{lpat['target_feature']}', komponen {lpat['component']})."
                )

    # 5. Verify maximum outer diameter of each component is realized (not shrunk/altered) in full `submit_feature_plan`
    if is_feature_plan:
        for comp in locked_table.get("components") or []:
            ckey = _doc_key(comp["name"])
            outer_dias = [
                r["value_mm"] for r in dims
                if _doc_key(r["component"]) == ckey and r["kind"] == "diameter"
                and r["role"] == "outer_diameter" and r["value_mm"] is not None
            ]
            if outer_dias:
                req_od = max(outer_dias)
                nums = planned_numbers_by_comp.get(ckey, [])
                if not any(abs(n - req_od) <= 0.1 or abs(n - req_od / 2.0) <= 0.05 for n in nums):
                    raise ValueError(
                        f"Diameter luar utama terkunci Ø{req_od:g} mm pada komponen '{comp['name']}' belum direalisasikan atau angkanya berubah pada rencana fitur."
                    )
