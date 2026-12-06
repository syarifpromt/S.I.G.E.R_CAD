"""Post-Build Multi-View Visual Diff Critic (`siger_v5` v5.3).

Renders a labeled 2x2 SOLIDWORKS contact sheet (`ISO`, `FRONT`, `TOP`, `RIGHT`) and compares it
directly against the user's reference blueprint or product photo in ONE structured VLM audit call,
catching micro-detail defects (missing/wrong underside grooves, swapped axes, missing fillets,
misaligned holes, or incomplete product caps/handles) that bounding-box checks alone cannot see.
"""
from __future__ import annotations

import io
import json
import math
from typing import Any

from google.genai import types
from PIL import Image, ImageDraw, ImageOps

_VIEW_ORDER = ("iso", "front", "top", "right")
_VIEW_LABELS = {
    "iso": "RENDER 3D: ISO",
    "front": "RENDER 3D: FRONT (X-Y)",
    "top": "RENDER 3D: TOP (X-Z)",
    "right": "RENDER 3D: RIGHT (Z-Y)",
}
_CANONICAL_VIEW_LABELS = {
    "iso": "RENDER 3D: ISO (kamera +X,+Y,+Z sisi belakang +Z)",
    "front": "RENDER 3D: FRONT (+X kanan, +Y atas, dari depan -Z)",
    "top": "RENDER 3D: TOP (+X kanan, +Z belakang atas, -Z depan bawah)",
    "right": "RENDER 3D: SIDE (-Z depan kiri, +Z belakang kanan, +Y atas)",
}

VISUAL_CRITIC_SYSTEM_PROMPT = """Untuk gambar teknik kanonik (depan = -Z, belakang = +Z, kanan = +X, atas = +Y):
- Kolase menampilkan 3 tampak garis ortogonal presisi (`hidden_removed`):
  1. `FRONT`: melihat dari sisi depan `-Z` (+X ke kanan, +Y ke atas).
  2. `TOP`: melihat dari atas `+Y` (+X ke kanan, +Z sisi belakang di ATAS gambar, -Z sisi depan di BAWAH gambar).
  3. `SIDE`: melihat dari samping (-Z sisi depan di KIRI, +Z sisi belakang di KANAN, +Y ke atas).
- ATURAN GARIS SINGGUNG SOLIDWORKS (PENTING): SOLIDWORKS tetap menggambar garis batas singgung tipis (tangent edge) antara bidang datar dan busur sudut/fillet (mis. dua garis vertikal tipis pada alas tampak `FRONT`/`SIDE` akibat sudut depan `2-R14`, atau garis batas mahkota tangen `R19`), sedangkan gambar teknik 2D standar ISO sering menyembunyikan garis singgung halus! JANGAN PERNAH menganggap garis singgung (tangent edge) pada `FRONT`/`SIDE` sebagai cacat geometri bila `TOP`/`FRONT` sudah membuktikan bentuk busurnya benar!
- ATURAN PROYEKSI RUSUK SEGITIGA DI TAMPAK ATAS (`TOP`): Rusuk miring segitiga di tengah (`toe_z` di tepi depan alas ke `wall_z` di muka depan dinding tegak) secara proyeksi ortogonal WAJIB tampak di `TOP` sebagai dua garis sejajar selebar tebal rusuk dari tepi depan alas hingga menyentuh garis muka depan dinding tegak! Itu adalah proyeksi muka miring rusuk yang 100% benar, BUKAN rusuk yang membelah alas!
- Bahu kepala belakang yang menonjol melewati dinding belakang tampak sebagai tonjolan kecil di sisi atas panel `TOP` dan sisi kanan panel `SIDE`. Jangan menghapus bahu berdimensi.
- DILARANG KERAS meminta perubahan pada parameter yang sudah dikunci di `locked_params` pada `blueprint_features_coordinate_table`! Jika menyarankan perbaikan posisi pada fitur tak-terkunci, wajib gunakan koordinat dunia 3D murni `points_3d: [X, Y, Z]` (depan = -Z negatif, belakang = +Z positif).
- Bedakan rusuk padat dari slot: potongan berarsir dan isometrik menentukan apakah ada material.
Anda adalah **Auditor Presisi Visual CAD 3D (Multi-View Diff Critic)** untuk S.I.G.E.R. CAD v5.3.
Anda menerima:
1. **Gambar Referensi Asli Pengguna** (gambar teknik ortogonal 2D atau foto produk).
2. **Kolase Render 3D SOLIDWORKS 2×2** (`ISO`, `FRONT (X-Y)`, `TOP (X-Z)`, `RIGHT (Z-Y)`) dari model yang baru saja dibuat.
3. **Program `SIGER-DSL` saat ini**, tabel dimensi/detail wajib (`detail_checklist`), `model_info` (termasuk `box` & `centerOfMassMm`), serta peringatan `CADTest` bila ada.

TUGAS AUDIT KETAT (FOKUS PADA DETAIL MIKRO GEOMETRI):
1. Bandingkan **setiap tampak** (`FRONT`, `TOP`, `RIGHT`, `ISO`) terhadap gambar referensi:
   - **Alur / Takik / Slot (`through_slot_or_groove`):** Apakah alur bawah / takik tepi ada di posisi yang tepat (cek jarak dari tepi vs lebar alur!), kedalaman tinggi/lebar benar, dan **tembus penuh** hingga terlihat di `FRONT` dan `ISO` (bukan terpotong `blind` tersembunyi di belakang)?
   - **Lubang & Pola Baut:** Apakah jumlah, diameter, orientasi, dan jarak terhadap tepi cocok?
   - **Fillet & Chamfer:** Apakah radius sudut pelat (`4-R10`), puncak kuping (`2-R10`), dan fillet pertemuan kaki (`2-R3`) hadir pada sisi yang benar tanpa fillet/chamfer liar tambahan?
   - **Orientasi & Proporsi:** Apakah lebar vs ketebalan kuping/flensa cocok di `TOP`, `FRONT`, dan `RIGHT`?
   - **Kelengkapan Foto Produk:** Untuk botol/galon/produk, apakah tutup, pegangan, lekukan bodi, dan proporsi sesuai foto?
2. **Aturan Anti-False-Alarm (SANGAT PENTING):**
   - Abaikan perbedaan kecil pencahayaan/bayangan/warna shading minor SOLIDWORKS serta label garis bantu referensi biru seperti `Ax_*` atau `Pln_*`.
   - Set `is_accurate: false` **HANYA** jika ada cacat geometri nyata yang terlihat jelas atau melanggar dimensi/simetri gambar (mis. takik hilang/salah posisi/tidak tembus, lubang hilang/salah jumlah, sudut membulat hilang, tutup/pegangan melenceng).
   - Jika seluruh fitur utama DAN detail mikro sudah akurat (`fidelity_score >= 92` dan tidak ada cacat geometri nyata), WAJIB kembalikan `is_accurate: true` dan `discrepancies: []`!
3. Bila `is_accurate: false`, tulis `targeted_fix_instructions` yang sangat spesifik dan presisi (koordinat exact dalam Origin Kanonik, nama node yang diperbaiki, dan makro yang tepat seperti `through_slot_or_groove` dengan `end: "through_all_both"`), sambil menegaskan agar node yang sudah benar **DIPERTAHANKAN UTUH**.
4. Panggil HANYA tool `audit_cad_visual_fidelity`.
"""

VISUAL_CRITIC_TOOL_SPEC: dict[str, Any] = {
    "name": "audit_cad_visual_fidelity",
    "description": (
        "Laporkan hasil audit perbandingan visual antara gambar referensi asli pengguna dan "
        "kolase 4-tampak hasil render 3D SOLIDWORKS."
    ),
    "parameters": {
        "type": "object",
        "required": ["is_accurate", "fidelity_score", "discrepancies", "targeted_fix_instructions"],
        "properties": {
            "is_accurate": {
                "type": "boolean",
                "description": "True bila seluruh fitur utama dan detail mikro sudah akurat terhadap referensi; False bila ada detail cacat/hilang yang perlu diperbaiki.",
            },
            "fidelity_score": {
                "type": "integer",
                "description": "Skor akurasi geometri visual 0–100 (92–100 = lulus akurat).",
            },
            "discrepancies": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Daftar singkat namun spesifik setiap detail geometri yang meleset/hilang (kosongkan jika is_accurate=true).",
            },
            "targeted_fix_instructions": {
                "type": "string",
                "description": (
                    "Instruksi perbaikan presisi tinggi untuk memperbarui SIGER-DSL (sebutkan ID node, koordinat eksak, "
                    "dan makro yang wajib dipakai sambil mempertahankan node lain yang sudah akurat)."
                ),
            },
        },
    },
}


def compose_multiview_contact_sheet(
    views: dict[str, bytes],
    *,
    cell_size: tuple[int, int] = (540, 420),
    min_dim_px: int = 32,
    canonical_front: bool = False,
) -> bytes | None:
    """Compose up to 4 labeled SOLIDWORKS viewport screenshots into a single crisp 2x2 PNG grid."""
    ordered_items: list[tuple[str, Image.Image]] = []
    view_seq = ("front", "top", "right") if canonical_front else _VIEW_ORDER
    for key in view_seq:
        raw = views.get(key)
        if not raw:
            continue
        try:
            with Image.open(io.BytesIO(raw)) as img:
                if img.width < min_dim_px or img.height < min_dim_px:
                    continue
                ordered_items.append((key, img.convert("RGB")))
        except Exception:
            continue

    if not ordered_items:
        return None

    cw, ch = int(cell_size[0]), int(cell_size[1])
    header_h = 26
    pad = 4
    cols = 1 if len(ordered_items) == 1 else 2
    rows = 1 if len(ordered_items) <= 2 else 2

    canvas_w = cols * cw + (cols + 1) * pad
    canvas_h = rows * (ch + header_h) + (rows + 1) * pad
    sheet = Image.new("RGB", (canvas_w, canvas_h), (242, 244, 248))
    draw = ImageDraw.Draw(sheet)

    for idx, (v_key, im) in enumerate(ordered_items[:4]):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (cw + pad)
        y0 = pad + r * (ch + header_h + pad)

        # Header bar
        draw.rectangle([x0, y0, x0 + cw - 1, y0 + header_h - 1], fill=(28, 34, 46))
        labels_map = _CANONICAL_VIEW_LABELS if canonical_front else _VIEW_LABELS
        label = labels_map.get(v_key, f"RENDER 3D: {v_key.upper()}")
        draw.text((x0 + 10, y0 + 7), label, fill=(245, 247, 250))

        # Fit viewport image preserving aspect ratio inside cell
        fitted = ImageOps.contain(im, (cw - 2, ch - 2), method=Image.Resampling.LANCZOS)
        cell_bg = Image.new("RGB", (cw, ch), (255, 255, 255))
        ox = (cw - fitted.width) // 2
        oy = (ch - fitted.height) // 2
        cell_bg.paste(fitted, (ox, oy))
        sheet.paste(cell_bg, (x0, y0 + header_h))
        draw.rectangle([x0, y0, x0 + cw - 1, y0 + header_h + ch - 1], outline=(160, 170, 185), width=1)

    buf = io.BytesIO()
    sheet.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def normalize_visual_audit(raw_audit: dict[str, Any]) -> dict[str, Any]:
    """Normalize structured output from `audit_cad_visual_fidelity` safely."""
    if (not isinstance(raw_audit,dict) or type(raw_audit.get('is_accurate')) is not bool
            or type(raw_audit.get('fidelity_score')) not in (int,float)
            or not math.isfinite(raw_audit['fidelity_score'])
            or not isinstance(raw_audit.get('discrepancies'),list)):
        return {'is_accurate':False,'fidelity_score':0,
                'discrepancies':['Respons audit visual tidak lengkap atau tidak valid.'],
                'targeted_fix_instructions':''}
    raw_disc = raw_audit.get("discrepancies")
    discrepancies = [
        str(item).strip()
        for item in (raw_disc if isinstance(raw_disc, list) else [])
        if str(item).strip()
    ]
    raw_score = raw_audit.get("fidelity_score", 95 if not discrepancies else 75)
    try:
        score = max(0, min(100, int(round(float(raw_score)))))
    except (TypeError, ValueError):
        score = 95 if not discrepancies else 75
    fix_instr = str(raw_audit.get("targeted_fix_instructions") or "").strip()
    explicit_acc = raw_audit.get("is_accurate")
    if explicit_acc is False and not discrepancies and fix_instr:
        discrepancies = [fix_instr]
    if explicit_acc is True and score >= 92:
        is_acc = True
    elif explicit_acc is False:
        is_acc = False
    else:
        is_acc = len(discrepancies) == 0 and score >= 92
    return {
        "is_accurate": is_acc,
        "fidelity_score": score,
        "discrepancies": discrepancies,
        "targeted_fix_instructions": fix_instr,
    }


def should_trigger_visual_refinement(audit: dict[str, Any]) -> bool:
    """Trigger a single 1-shot precision refinement whenever real geometric defects are flagged."""
    if not isinstance(audit, dict):
        return False
    if bool(audit.get("is_accurate", True)):
        return False
    discrepancies = audit.get("discrepancies") or []
    score = int(audit.get("fidelity_score", 100))
    return bool(discrepancies) and (score < 92 or audit.get("is_accurate") is False)


def build_visual_critic_contents(
    *,
    reference_image_parts: list[Any],
    contact_sheet_png: bytes,
    program: dict[str, Any],
    model_info: dict[str, Any],
    cadtest_warnings: list[str],
    blueprint_ledger: dict[str, Any] | None = None,
    user_prompt: str = "",
) -> list[types.Content]:
    """Assemble multimodal prompt parts `[reference_images, 2x2_render_grid, diagnostic_json]`."""
    parts: list[types.Part] = []
    parts.append(
        types.Part.from_text(
            text=(
                "GAMBAR 1 adalah referensi asli dari pengguna. "
                "GAMBAR TERAKHIR adalah kolase 2×2 render 3D SOLIDWORKS (`ISO`, `FRONT`, `TOP`, `RIGHT`) dari model saat ini."
            )
        )
    )
    for img_p in reference_image_parts[:2]:
        parts.append(img_p)
    parts.append(types.Part.from_bytes(data=contact_sheet_png, mime_type="image/png"))

    telemetry: dict[str, Any] = {
        "user_prompt": (user_prompt or "").strip(),
        "measured_model_info": {
            "box": model_info.get("box"),
            "volumeMm3": model_info.get("volumeMm3"),
            "centerOfMassMm": model_info.get("centerOfMassMm"),
            "bodies": len(model_info.get("bodies") or []) if isinstance(model_info.get("bodies"), list) else model_info.get("bodies"),
        },
        "cadtest_warnings": list(cadtest_warnings or []),
        "current_v5_program": program,
    }
    if blueprint_ledger:
        telemetry["blueprint_origin_convention"] = blueprint_ledger.get("origin_convention") or ""
        telemetry["blueprint_features_coordinate_table"] = [
            {
                "name": f.get("name"),
                "recommended_op": f.get("recommended_op"),
                "exact_coordinates": f.get("exact_coordinates"),
                "locked_params": f.get("locked_params") or {},
            }
            for f in (blueprint_ledger.get("features_coordinate_table") or [])
            if isinstance(f, dict)
        ]
        telemetry["blueprint_detail_checklist"] = blueprint_ledger.get("detail_checklist") or []
        telemetry["blueprint_symmetry_axes"] = blueprint_ledger.get("symmetry_axes") or []
        telemetry["blueprint_printed_notes"] = blueprint_ledger.get("printed_notes") or []

    parts.append(
        types.Part.from_text(
            text="DATA GEOMETRI & PROGRAM SAAT INI:\n" + json.dumps(telemetry, ensure_ascii=False, indent=2)[:9000]
        )
    )
    return [types.Content(role="user", parts=parts)]


def build_visual_refinement_contents(
    *,
    base_history: list[types.Content],
    contact_sheet_png: bytes,
    current_program: dict[str, Any],
    audit: dict[str, Any],
    blueprint_ledger: dict[str, Any] | None = None,
) -> list[types.Content]:
    """Construct targeted refinement contents preserving all accurate nodes while fixing critic discrepancies."""
    refined_history = list(base_history)
    disc_lines = "\n".join(f"- {d}" for d in (audit.get("discrepancies") or []))
    locks_block = ""
    if blueprint_ledger and blueprint_ledger.get("features_coordinate_table"):
        lock_rows = [
            f"  - id={f.get('name')}: locked_params={json.dumps(f.get('locked_params') or {}, ensure_ascii=False)}"
            for f in blueprint_ledger["features_coordinate_table"]
            if isinstance(f, dict) and f.get("locked_params")
        ]
        if lock_rows:
            locks_block = (
                "PARAMETER SUMBER TERKUNCI PASS 1 (DILARANG KERAS DIUBAH NILAINYA ATAU DIHAPUS ID-NYA!):\n"
                + "\n".join(lock_rows)
                + "\n\n"
            )
    fix_text = (
        "MODE PENYEMPURNAAN PRESISI DETAIL (HASIL AUDIT VISUAL 4-TAMPAK v5.3):\n"
        f"Skor saat ini: {audit.get('fidelity_score', 0)}/100.\n"
        "Gambar lampiran di bawah adalah kolase 4-tampak (`ISO`, `FRONT`, `TOP`, `SIDE`) dari model saat ini.\n"
        f"Detail kecil yang meleset ditemukan:\n{disc_lines}\n\n"
        f"Instruksi koreksi presisi:\n{audit.get('targeted_fix_instructions') or 'Perbaiki seluruh detail di atas dengan akurat.'}\n\n"
        + locks_block
        + "ATURAN WAJIB:\n"
        "1. PERTAHANKAN UTUH semua node/fitur, semua `id`, dan SEMUA nilai `locked_params` Pass 1 pada program JSON saat ini (DILARANG mengubah parameter yang terkunci!).\n"
        "2. Perbaiki HANYA fitur yang disebut pada daftar temuan di atas. Ingat `points_3d` SELALU memakai koordinat dunia 3D murni `[X, Y, Z]` (depan = `-Z`, belakang = `+Z`; JANGAN membalik tanda Z menjadi `-Z` pada `points_3d`!).\n"
        "3. Kembalikan program `SIGER-DSL` lengkap yang telah disempurnakan melalui `synthesize_siger_program`.\n\n"
        "PROGRAM SAAT INI:\n"
        + json.dumps(current_program, ensure_ascii=False)[:7000]
    )
    refined_history.append(
        types.Content(
            role="user",
            parts=[
                types.Part.from_text(text=fix_text),
                types.Part.from_bytes(data=contact_sheet_png, mime_type="image/png"),
            ],
        )
    )
    return refined_history
