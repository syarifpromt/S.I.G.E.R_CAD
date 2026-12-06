"""Design archetype classification, geometry richness gates, craft recipes, and universal visual critic.

Prevents degenerate 1-feature primitive bricks/pucks on consumer products and real photos while
preserving strict 2D engineering blueprint fidelity and fast-path simple primitive modeling.
"""
from __future__ import annotations

import io
import json
import math
import re
from typing import Any

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

ARCHETYPES = (
    "technical_drawing",
    "product_photo",
    "consumer_product",
    "mechanical_part",
    "simple_primitive",
)

# Consumer / industrial / ergonomic products (Indonesian + English + common typos).
_CONSUMER_PRODUCT_RE = re.compile(
    r"\b("
    r"mouse|mause|tikus\s+komputer|"
    r"botol|bottle|aqua|tumbler|galon|gallon|flask|termos|thermos|canteen|"
    r"stop\s*kontak|sop\s*kontak|power\s*strip|socket|soket|colokan|steker|plug|saklar|switch|terminal\s+listrik|"
    r"casing|case|enclosure|housing|bodi|cover|penutup|"
    r"headphone|headset|earphone|earbud|speaker|mikrofon|microphone|"
    r"gamepad|controller|joystick|stik|"
    r"keyboard|laptop|laptob|labtop|phone|smartphone|hp\b|tablet|stand|holder|dock|charger|adaptor|adapter|"
    r"lampu|lamp|senter|flashlight|lentera|"
    r"kursi|chair|meja|table|rak|shelf|lemari|cabinet|laci|drawer|sofa|bangku|stool|"
    r"gelas|mug|cangkir|cup|mangkuk|mangkok|mankok|bowl|piring|plate|vas|vase|guci|toples|jar|baskom|basin|wajan|wok|panci|teko|kettle|ceret|sendok|spoon|garpu|fork|pisau|knife|"
    r"helm|helmet|kacamata|glasses|jam\s*tangan|watch|kipas|fan|drone|kamera|camera|"
    r"sendal|sandal|sepatu|shoe|tas|bag|koper|suitcase|"
    r"mobil|car|sepeda\s*motor|motorcycle|sepeda|bike|pesawat|airplane|kapal|boat|robot"
    r")\b",
    re.IGNORECASE,
)

# Mechanical / workshop parts (non-primitive).
_MECHANICAL_PART_RE = re.compile(
    r"\b("
    r"kunci\s*(?:pas|ring|inggris|kombinasi|l)|wrench|spanner|"
    r"bracket|braket|dudukan|mounting|mount|"
    r"flange|flensa|flens|"
    r"gear|roda\s*gigi|sprocket|pulley|puli|"
    r"bearing|laher|bantalan|"
    r"shaft|poros|spindle|crankshaft|camshaft|"
    r"valve|katup|impeller|propeller|baling|turbin|turbine|"
    r"piston|connecting\s*rod|stang\s*seher|coupling|kopling|"
    r"bolt|baut|nut|mur|screw|sekrup|washer|fastener|clevis|knuckle|"
    r"pillow\s*block|hinge|engsel|clamp|klem|vise|ragum|manifold|nozzle|heatsink|heat\s*sink|"
    r"gearbox|transmisi|reducer|pompa|pump|kompresor|compressor"
    r")\b",
    re.IGNORECASE,
)

# Explicit geometric primitives where a 1-2 feature build is completely legitimate.
_SIMPLE_PRIMITIVE_RE = re.compile(
    r"\b("
    r"kubus|cube|balok|block|kotak|box|silinder|cylinder|tabung|tube|"
    r"bola|sphere|kerucut|cone|prisma|prism|piramida|pyramid|"
    r"pelat|plat|plate|batang|rod|bar|cakram|disc|disk|cincin|ring|pipa\s+lurus"
    r")\b",
    re.IGNORECASE,
)

_TECHNICAL_DRAWING_PROMPT_RE = re.compile(
    r"\b(gambar\s+teknik|blueprint|engineering\s+drawing|orthographic|ortografi|proyeksi|gamtek)\b",
    re.IGNORECASE,
)

_PHOTO_PROMPT_RE = re.compile(
    r"\b(foto|photo|seperti\s+aslinya|produk\s+ini|model\s+aslinya|botol|aqua|galon|mouse|mause)\b",
    re.IGNORECASE,
)

# Tiny auxiliary parts that legitimately only need 1-2 features in an assembly.
_AUXILIARY_SIMPLE_PART_RE = re.compile(
    r"(?:^|[_\-\s])(pin|kontak_pin|pin_steker|baut|bolt|sekrup|screw|mur|nut|washer|ring|"
    r"poros|axle|as|pad|kaki|foot|feet|grommet|bushing|spacer|seal|o_?ring|led|indikator|"
    r"kontak_stopkontak|kontak_listrik|klip|clip|pegas|spring|tombol_dpi|dpi_button|tombol)(?:$|[_\-\s\d])",
    re.IGNORECASE,
)

_PRIMARY_BODY_PART_RE = re.compile(
    r"(bodi|body|housing|casing|shell|badan|botol|bottle|mouse|mause|penutup|cover|faceplate|"
    r"steker|plug|colokan|stop\s*kontak|sop\s*kontak|enclosure|wadah|galon|tumbler|mug|gelas|"
    r"mangkok|mangkuk|mankok|bowl|piring|vas|vase|guci|toples|teko|panci|wajan|"
    r"lampu|kursi|meja|rak|helm|frame|rangka|handle|pegangan)",
    re.IGNORECASE,
)

_PERFORATED_EXPECTATION_RE = re.compile(
    r"\b(lubang|hole|slot|soket|socket|stop\s*kontak|sop\s*kontak|penutup\s*muka|faceplate|colokan|berlubang|rongga)\b",
    re.IGNORECASE,
)

_CABLE_PART_RE = re.compile(r"(kabel|cable|cord|wire|selang|hose)", re.IGNORECASE)
_BOTTLE_PROMPT_RE = re.compile(r"\b(botol|bottle|aqua|tumbler|galon|gallon|flask|termos|parfum|perfume)\b", re.IGNORECASE)
_VESSEL_PROMPT_RE = re.compile(
    r"\b(mangkok|mangkuk|mankok|bowl|gelas|mug|cangkir|cup|piring|plate|vas|vase|guci|toples|jar|baskom|wajan|panci|teko|ceret)\b",
    re.IGNORECASE,
)
_BRANDED_PRODUCT_RE = re.compile(
    r"\b(brand(?:ed)?|merek|merk|logo|emboss(?:ed)?|deboss(?:ed)?|parfum|perfume|skincare|kosmetik)\b",
    re.IGNORECASE,
)
_MOUSE_PROMPT_RE = re.compile(r"\b(mouse|mause|tikus\s+komputer)\b", re.IGNORECASE)
_INTEGRATED_PRODUCT_RE = re.compile(
    r"\b(mouse|mause|botol|bottle|aqua|tumbler|galon|gallon|flask|termos|mug|gelas|cangkir|"
    r"mangkok|mangkuk|mankok|bowl|piring|vas|vase|guci|toples|teko|ceret|"
    r"lampu|senter|helm|headphone|speaker|kamera|botol\s+minum)\b",
    re.IGNORECASE,
)
_EXPLICIT_ASSEMBLY_RE = re.compile(
    r"\b(assembly|assemblies|rakitan|perakitan|terpisah|part\s+terpisah|komponen\s+terpisah|"
    r"exploded|bom\b|sldasm|lengkap\s+dengan\s+(?:kabel|cable|colokan|steker|baut|mur|bearing|poros)|"
    r"stop\s*kontak|sop\s*kontak|gearbox|transmisi)\b",
    re.IGNORECASE,
)

_SUBTRACTIVE_OPS = frozenset({"cut_extrude", "cut_revolve", "hole", "shell"})
_ORGANIC_OPS = frozenset({"loft", "revolve", "sweep", "deform", "draft", "surface"})
_FINISHING_OPS = frozenset({"fillet", "chamfer", "shell", "draft", "deform"})

_SCULPTING_AND_APPEARANCE_TOOLS = frozenset({
    "feature_loft",
    "feature_sweep",
    "feature_deform",
    "feature_split_line",
    "feature_draft",
    "feature_rib",
    "feature_shell",
    "feature_fillet",
    "feature_chamfer",
    "feature_pattern_linear",
    "feature_pattern_circular",
    "feature_mirror",
    "ref_plane",
    "ref_axis",
    "body_combine",
    "body_list",
    "face_list",
    "edge_list",
    "appearance_set",
})


def sculpting_tool_names() -> frozenset[str]:
    """Core sculpting, pattern, and visual appearance tools for rich product modeling."""
    return _SCULPTING_AND_APPEARANCE_TOOLS


def classify_design_archetype(
    prompt: str,
    *,
    image_kind: str | None = None,
    component_analysis: dict[str, Any] | None = None,
    has_images: bool = False,
) -> str:
    """Classify the modeling request into one of the 5 CAD design archetypes."""
    analysis = component_analysis if isinstance(component_analysis, dict) else {}
    effective_kind = str(image_kind or analysis.get("image_kind") or "").strip().lower()
    text = str(prompt or "").strip()

    if analysis.get("locked_dimension_table"):
        return "technical_drawing"
    if effective_kind == "technical_drawing":
        return "technical_drawing"
    if effective_kind == "photo":
        return "product_photo"
    if has_images:
        if _TECHNICAL_DRAWING_PROMPT_RE.search(text):
            return "technical_drawing"
        if _PHOTO_PROMPT_RE.search(text):
            return "product_photo"
        return "technical_drawing"

    if _CONSUMER_PRODUCT_RE.search(text):
        return "consumer_product"
    if _MECHANICAL_PART_RE.search(text):
        return "mechanical_part"
    if _SIMPLE_PRIMITIVE_RE.search(text):
        # Multi-component requests or explicit detailed/ergonomic requests are not bare primitives.
        comp_count = int(analysis.get("component_count") or 0)
        if comp_count >= 2 or re.search(r"\b(ergonomis|modern|minimalis|realistis|detail|lengkap)\b", text, re.I):
            return "consumer_product"
        return "simple_primitive"
    if re.search(r"\b(ergonomis|modern|minimalis|realistis|detail|bagus|estetik|lengkap|produk)\b", text, re.I):
        return "consumer_product"
    if int(analysis.get("component_count") or 0) >= 2:
        return "consumer_product"
    return "mechanical_part"


def prefers_multibody_mode(prompt: str, *, image_kind: str | None = None) -> bool:
    """True when an autonomous integrated product is best modeled as 1 multi-body .SLDPRT."""
    text = str(prompt or "").strip()
    if _EXPLICIT_ASSEMBLY_RE.search(text):
        return False
    if str(image_kind or "").strip().lower() == "photo":
        return True
    return bool(_INTEGRATED_PRODUCT_RE.search(text))


def design_brief_schema() -> dict[str, Any]:
    """Schema fragment embedded in plan_autonomous_design for rich pre-CAD product design."""
    return {
        "type": "object",
        "description": (
            "Spesifikasi desain industri ringkas sebelum pemodelan (wajib diisi untuk produk konsumer, "
            "foto produk, atau rakitan nyata; boleh kosong untuk primitif sederhana)."
        ),
        "properties": {
            "overall_dimensions_mm": {
                "type": "object",
                "properties": {
                    "length": {"type": "number"},
                    "width": {"type": "number"},
                    "height": {"type": "number"},
                },
                "required": ["length", "width", "height"],
            },
            "form_strategy": {
                "type": "string",
                "description": (
                    "Strategi bentuk 3D utama (mis. multi-section feature_loft, spline feature_revolve berongga, "
                    "shelled rounded enclosure + feature_sweep kabel, side-arch sculpted cut + elliptical dome)."
                ),
            },
            "required_details": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Checklist minimal 4 fitur visual/fungsional nyata yang wajib tampak di model 3D.",
            },
            "appearance_palette": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "target": {"type": "string"},
                        "color_rgb": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "minItems": 3,
                            "maxItems": 3,
                        },
                        "transparency": {"type": "number"},
                        "finish_note": {"type": "string"},
                    },
                    "required": ["target", "color_rgb"],
                },
            },
            "mating_interfaces": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Khusus assembly: tabel koordinat datum XYZ, rongga/slot pasangan, dan clearance 0.2-0.5 mm "
                    "agar tidak ada komponen tenggelam atau bertabrakan."
                ),
            },
        },
        "required": ["overall_dimensions_mm", "form_strategy", "required_details"],
    }


def normalize_design_brief(raw: Any) -> dict[str, Any] | None:
    """Normalize an optional design_brief payload from plan_autonomous_design."""
    if not isinstance(raw, dict):
        return None
    dims = raw.get("overall_dimensions_mm")
    clean_dims = None
    if isinstance(dims, dict):
        try:
            vals = {k: float(dims[k]) for k in ("length", "width", "height")}
            if all(v > 0 for v in vals.values()):
                clean_dims = vals
        except (KeyError, TypeError, ValueError):
            clean_dims = None
    strategy = str(raw.get("form_strategy") or "").strip()
    details = [str(d).strip() for d in (raw.get("required_details") or []) if str(d).strip()]
    palette: list[dict[str, Any]] = []
    for item in raw.get("appearance_palette") or []:
        if not isinstance(item, dict):
            continue
        target = str(item.get("target") or "").strip()
        rgb = item.get("color_rgb")
        if target and isinstance(rgb, list) and len(rgb) == 3:
            try:
                rgb_clean = [max(0, min(255, int(c))) for c in rgb]
            except (TypeError, ValueError):
                continue
            entry: dict[str, Any] = {"target": target, "color_rgb": rgb_clean}
            if isinstance(item.get("transparency"), (int, float)):
                entry["transparency"] = max(0.0, min(0.95, float(item["transparency"])))
            if item.get("finish_note"):
                entry["finish_note"] = str(item["finish_note"]).strip()
            palette.append(entry)
    matings = [str(m).strip() for m in (raw.get("mating_interfaces") or []) if str(m).strip()]
    if not (clean_dims or strategy or details):
        return None
    return {
        **({"overall_dimensions_mm": clean_dims} if clean_dims else {}),
        **({"form_strategy": strategy} if strategy else {}),
        "required_details": details,
        "appearance_palette": palette,
        "mating_interfaces": matings,
    }


def format_design_brief_prompt(brief: dict[str, Any] | None) -> str:
    """Format a validated design_brief for injection into the CAD system prompt."""
    if not isinstance(brief, dict):
        return ""
    lines = ["DESIGN BRIEF INDUSTRI (WAJIB DIWUJUDKAN SECARA NYATA DI GEOMETRI 3D):"]
    dims = brief.get("overall_dimensions_mm")
    if isinstance(dims, dict):
        lines.append(
            f"- Target proporsi/envelope: {dims['length']:g} × {dims['width']:g} × {dims['height']:g} mm."
        )
    if brief.get("form_strategy"):
        lines.append(f"- Strategi bentuk 3D: {brief['form_strategy']}.")
    details = brief.get("required_details") or []
    if details:
        lines.append("- Checklist fitur wajib (JANGAN dilewati / disederhanakan jadi balok polos):")
        for idx, item in enumerate(details, 1):
            lines.append(f"  {idx}. {item}")
    palette = brief.get("appearance_palette") or []
    if palette:
        lines.append("- Palet tampilan `appearance_set` (panggil `body_list` lalu warnai tiap body/part):")
        for item in palette:
            trans = f", transparency={item['transparency']}" if "transparency" in item else ""
            lines.append(f"  * {item['target']}: colorRgb={item['color_rgb']}{trans}")
    matings = brief.get("mating_interfaces") or []
    if matings:
        lines.append("- Kontrak antarmuka perakitan (clearance positif, ZERO overlap):")
        for item in matings:
            lines.append(f"  * {item}")
    return "\n".join(lines)


INDUSTRIAL_DESIGN_CRAFT_PROMPT = """
STANDAR KUALITAS INDUSTRIAL DESIGN 3D (WAJIB UNTUK PRODUK NON-BLUEPRINT 2D):
DILARANG KERAS menghasilkan model primitif polos (keping oval datar, balok 6-face tanpa lubang/rongga,
atau silinder chamfer garis patah). Gunakan kapabilitas penuh SOLIDWORKS agar hasil tampak profesional:

1. Produk Ergonomis / Casing Organik (contoh: mouse laptop, gamepad, handheld, casing):
   - DILARANG hanya `extrude` 1 elips/kotak datar!
   - Gunakan salah satu teknik bentuk organik berikut:
     (a) `feature_loft` minimal 3–4 penampang `spline`/`arc` pada `Right Plane` + offset `ref_plane` (ujung depan rendah, punuk telapak tangan tinggi di ~60% panjang, ekor meruncing halus); ATAU
     (b) Base planform `spline`/`sketch_rounded_polyline` yang langsung dipahat profil samping ergonomisnya memakai `cut_extrude` (`through_all_both`) + lengkung kubah `feature_deform(kind="dome", elliptical=True)` + `feature_fillet` besar pada tepi atas (`R6–R12`) dan tepi bawah (`R2–R3`).
   - Tambahkan detail fungsional nyata: slot cekung untuk roda gulir (dari `ref_plane` di atas puncak), celah pemisah tombol kiri/kanan (`1.0–1.5 mm` mid-plane spline cut), roda gulir sebagai **body terpisah (`merge: false`)** menonjol bersih di dalam slot (TIDAK tenggelam/tabrakan!), tombol DPI, serta cekungan sensor optik & pad alas di bagian bawah.
   - Beri warna kontras realistis per body dengan `appearance_set` (mis. bodi matte dark gray `[48,52,58]`, roda karet `[22,22,25]`, aksen/tombol `[170,178,186]`).

2. Botol / Wadah Putar (contoh: botol AQUA, tumbler, termos, galon):
   - DILARANG menggambar bahu/badan dengan garis lurus patah/chamfer kaku!
   - Bangun profil setengah badan dalam 1 `feature_revolve` memakai **`{"kind":"spline","points":[...]}`** dan tangent `arc` untuk kurva bahu kubah, lekukan pinggang, gelombang rib grip horizontal, dan kontur alas (kaki/cekung bawah).
   - Buat dinding berongga (`2.0 mm` langsung di profil revolve tertutup atau `feature_shell` sebelum detail kecil).
   - Buat ring pengaman leher (`neck collar`) dan tutup ulir ber-rib (`feature_pattern_circular`) sebagai **body terpisah (`merge: false`)**.
   - Terapkan `appearance_set` per body sesuai tampilan produk (mis. PET bening kebiruan `[195,228,250]` `transparency: 0.60`, tutup biru `[22,78,178]` `transparency: 0`).

3. Enclosure & Rakitan Listrik / Mekanis (contoh: stopkontak 4 lubang + kabel + steker):
   - Casing utama WAJIB rounded-corner (`sketch_rounded_polyline` atau `feature_fillet` `R6–R8`), berongga (`feature_shell`), punya **4 sumur soket melingkar** (`Ø40 mm`, dalam `12–15 mm` via `feature_pattern_linear`) lengkap dengan **2 lubang pin `Ø4.8 mm` (jarak 19 mm)** + celah klip arde di tiap sumur, bezel & tombol saklar daya merah, serta grommet keluar kabel.
   - Kabel WAJIB memakai **`feature_sweep`** dengan `circularProfileDiameterMm` (mis. `6.5–7.5 mm`) mengikuti path `spline` halus yang melengkung alami (BUKAN batang lurus kaku!).
   - Steker memiliki bodi pegangan ber-fillet + cekungan jari samping + 2 pin kuningan `Ø4.8 × 19 mm`.
   - Pada mode `assembly`, pastikan setiap part memiliki dimensi & rongga mating yang serasi (`asm_interference` WAJIB `count=0`).

4. Verifikasi Visual Multi-Sudut & Finishing Wajib:
   - Sebelum selesai pada produk konsumer/foto, ambil `view_screenshot` pada tampak **`iso`** DAN tampak profil kunci (`front` untuk botol/objek vertikal, `right` untuk mouse/objek profil samping) agar Visual Quality Critic dapat menilai siluet dan detail secara menyeluruh.
   - Jangan memanggil `material_set` kecuali pengguna meminta material fisik tertentu; namun **WAJIB** gunakan `appearance_set` untuk memberi warna/transparansi realistis pada produk konsumer & foto produk.
"""


TEXT_DESIGN_VISUAL_CRITIC_PROMPT = """Anda adalah Senior Industrial Designer & CAD Quality Critic untuk SOLIDWORKS.
Evaluasi screenshot model 3D SOLIDWORKS yang dihasilkan terhadap permintaan pengguna dan DESIGN BRIEF.
Fokus HANYA pada **cacat geometri & kelengkapan struktural nyata** — jangan menghambat model yang sudah mulus, proporsional, dan lengkap hanya karena efek pencahayaan viewport!

Kriteria evaluasi wajib:
1. **Bentuk & Proporsi Realistis (Anti-Balok / Anti-Keping Polos / Anti-Faceted)**:
   - Apakah siluet dan kontur 3D benar-benar menyerupai objek yang diminta (mis. mouse ergonomis punya punuk melengkung & moncong meruncing, bukan keping oval datar; botol/mangkok/gelas punya kurva halus & rongga terbuka, bukan silinder pejal atau segmen patah-patah; stopkontak punya casing rounded + 4 sumur soket berlubang + saklar + kabel melengkung + steker)?
2. **Kelengkapan Fitur Fungsional**:
   - Apakah bagian fungsional utama yang diminta pengguna (rongga wadah terbuka, slot & roda gulir, lubang soket, tutup/kaki tumpuan) benar-benar terbentuk?
3. **Kualitas Perakitan & Ketiadaan Cacat Geometri**:
   - Apakah tidak ada komponen yang melayang terpisah, tertimbun/tenggelam di dalam bodi solid, menembus dinding secara tidak wajar, atau sketch/plane yang tertinggal terlihat?
4. **BATASAN WAJIB ANTI-NITPICK REALVIEW SOLIDWORKS (SANGAT PENTING)**:
   - **DILARANG mengembalikan `match=false`** karena pencahayaan studio SOLIDWORKS RealView membuat warna terang (putih gading, krem, kaca) tampak keabu-abuan, berbayang, atau memiliki pantulan reflektif/mengkilap di dinding/lantai viewport!
   - **DILARANG meminta penyesuaian glossiness, roughness, satin, matte, doff, atau pencahayaan** karena tool `appearance_set` hanya menerima warna `colorRgb` dan `transparency`. Jika `appearance_count > 0` dan warna dasar sudah diterapkan, JANGAN menolak model karena nuansa pencahayaan/refleksi!
   - **DILARANG mengembalikan `match=false`** hanya untuk saran estetika kecil bila bentuk utama sudah mulus, berongga, proporsional, dan bebas error rebuild.

Kembalikan JSON SAJA dengan format:
{"match": true|false, "critical_issues": ["..."], "fix_instruction": "..."}
- Jika geometri sudah rapi, halus, proporsional, lengkap, dan bebas cacat struktural: WAJIB `match=true`, `critical_issues=[]`, `fix_instruction=""`.
- Jika ada cacat geometri nyata (polos/kaku/faceted, rongga tertutup, komponen melayang/hilang, salah proporsi berat): `match=false`, tulis daftar cacat geometris spesifik di `critical_issues`, dan berikan `fix_instruction` yang konkret menyebut fitur SOLIDWORKS yang harus diperbaiki dalam 1 batch.
"""


def is_auxiliary_simple_part(name: str) -> bool:
    """True for small hardware/pins/pads that legitimately only need 1-2 features."""
    return bool(_AUXILIARY_SIMPLE_PART_RE.search(str(name or "").strip()))


def _is_primary_part(name: str, total_components: int) -> bool:
    if total_components <= 1:
        return True
    if is_auxiliary_simple_part(name):
        return False
    return bool(_PRIMARY_BODY_PART_RE.search(str(name or "").strip()))


def evaluate_plan_richness(
    plan: dict[str, Any],
    *,
    archetype: str,
    prompt: str = "",
    component_analysis: dict[str, Any] | None = None,
) -> str | None:
    """Reject degenerate 1-feature brick/puck feature plans for rich consumer/photo products.

    Returns an actionable Indonesian correction string, or None when the plan has adequate depth.
    """
    if archetype not in {"consumer_product", "product_photo"}:
        return None
    if not isinstance(plan, dict):
        return None
    if plan.get("existing_features"):
        # Revision plans that add incremental features to an existing model are allowed to be short.
        return None

    features = [f for f in (plan.get("features") or []) if isinstance(f, dict)]
    if not features:
        return None

    by_comp: dict[str, list[dict[str, Any]]] = {}
    for feat in features:
        comp = str(feat.get("component") or "Part1").strip() or "Part1"
        by_comp.setdefault(comp, []).append(feat)

    total_comps = len(by_comp)
    all_ops = {str(f.get("operation") or "").lower() for f in features}
    issues: list[str] = []

    for comp, comp_feats in by_comp.items():
        ops = [str(f.get("operation") or "").lower() for f in comp_feats]
        op_set = set(ops)
        n = len(comp_feats)
        is_primary = _is_primary_part(comp, total_comps)

        is_smooth_vessel_plan = bool(
            (_VESSEL_PROMPT_RE.search(prompt) or _VESSEL_PROMPT_RE.search(comp))
            and (op_set & {"revolve", "loft"})
        )
        min_primary_steps = 2 if is_smooth_vessel_plan else 3
        if is_primary and n < min_primary_steps:
            issues.append(
                f"Komponen utama '{comp}' baru merencanakan {n} tahap fitur ({', '.join(ops)}). "
                f"Produk ini harus memiliki minimal {min_primary_steps} tahap terstruktur: bentuk 3D berkontur "
                "(loft/revolve spline/base + pahatan profil), detail/potongan fungsional, dan finishing fillet/chamfer."
            )
            continue

        if _PERFORATED_EXPECTATION_RE.search(comp) or (is_primary and _PERFORATED_EXPECTATION_RE.search(prompt)):
            if not (op_set & _SUBTRACTIVE_OPS) and not _BOTTLE_PROMPT_RE.search(prompt):
                issues.append(
                    f"Komponen '{comp}' memerlukan potongan/lubang/rongga fungsional (cut_extrude/hole/shell), "
                    "tetapi rencana belum memiliki fitur pemotongan sama sekali."
                )

        if _MOUSE_PROMPT_RE.search(prompt) and is_primary and not _AUXILIARY_SIMPLE_PART_RE.search(comp):
            has_sculpting = bool(op_set & ({"loft", "deform", "revolve", "draft", "fillet"} | _SUBTRACTIVE_OPS))
            if not has_sculpting or n < 4:
                issues.append(
                    f"Bodi mouse '{comp}' belum cukup ergonomis ({n} tahap: {', '.join(ops)}). "
                    "Rencanakan minimal 4 tahap: kontur lengkung atas (loft / side-arch cut / dome), "
                    "slot roda gulir + celah tombol L/R, roda gulir/detail tambahan, dan fillet tepi."
                )

        if (_BOTTLE_PROMPT_RE.search(prompt) or archetype == "product_photo") and _BOTTLE_PROMPT_RE.search(prompt) and is_primary:
            if not (op_set & {"revolve", "loft"}):
                issues.append(
                    f"Botol '{comp}' harus menggunakan `revolve` profil spline halus (atau `loft`), bukan sekadar ekstrusi balok/silinder datar."
                )
            elif _BRANDED_PRODUCT_RE.search(prompt) and not (op_set & {"deform", "split_line", "cut_revolve", "pattern_circular"}):
                issues.append(
                    f"Botol brand '{comp}' harus menyertakan detail identitas komersial nyata "
                    "(mis. panel label cekung/wrap emboss `deform` atau `split_line`, serta tutup ber-rib `pattern_circular`)."
                )

        if _CABLE_PART_RE.search(comp) and "sweep" not in op_set:
            issues.append(
                f"Komponen kabel '{comp}' sebaiknya memakai `sweep` mengikuti path spline melengkung agar terlihat realistis, bukan batang ekstrusi kaku."
            )

    if not issues and archetype == "consumer_product":
        if not (all_ops & (_FINISHING_OPS | _ORGANIC_OPS)):
            issues.append(
                "Seluruh rencana masih berupa ekstrusi siku tajam tanpa lengkungan atau finishing. "
                "Tambahkan bentuk berkontur (`loft`/`revolve`/`sweep`/`deform`) dan/atau pembulatan tepi (`fillet`/`chamfer`)."
            )

    if not issues:
        return None
    return (
        "Rencana fitur terlalu sederhana dan akan menghasilkan model kaku/polos: "
        + " ".join(issues)
        + " Perkaya rencana lalu kirim ulang `submit_feature_plan`."
    )


def evaluate_component_richness(
    doc_name: str | None,
    component_features: list[dict[str, Any]],
    model_info: dict[str, Any] | None,
    *,
    archetype: str,
    prompt: str = "",
    appearance_count: int = 0,
    appearance_available: bool = False,
    assembly_mode: str | None = None,
    is_final_part: bool = False,
    total_components: int = 1,
) -> str | None:
    """Gate before doc_save or finalization to prevent saving raw 1-feature bricks/pucks."""
    if archetype not in {"consumer_product", "product_photo"}:
        return None

    name = str(doc_name or "").strip() or "Part"
    if not is_final_part and is_auxiliary_simple_part(name):
        return None

    is_primary = _is_primary_part(name, total_components)
    feats = [f for f in (component_features or []) if isinstance(f, dict)]
    n_feats = len(feats)
    tools = [str(f.get("tool") or "").lower() for f in feats]
    has_cut_or_hole = any(
        bool(f.get("is_cut")) or str(f.get("tool") or "").lower() in {"feature_hole", "feature_shell"}
        for f in feats
    )
    has_organic_or_finish = any(
        str(f.get("tool") or "").lower() in {
            "feature_loft", "feature_revolve", "feature_sweep", "feature_deform",
            "feature_fillet", "feature_chamfer", "feature_shell", "feature_draft",
        }
        for f in feats
    )

    face_count: int | None = None
    if isinstance(model_info, dict):
        bodies = model_info.get("bodies")
        if isinstance(bodies, list) and bodies:
            counts = [int(b["faces"]) for b in bodies if isinstance(b, dict) and isinstance(b.get("faces"), (int, float))]
            if counts:
                face_count = sum(counts)

    reasons: list[str] = []

    is_smooth_vessel_part = bool(
        (_VESSEL_PROMPT_RE.search(prompt) or _VESSEL_PROMPT_RE.search(name))
        and any(
            str(f.get("tool") or "").lower() in {"feature_revolve", "feature_loft"}
            and f.get("has_smooth_curve") is not False
            for f in feats
        )
    )
    min_final_feats = 2 if is_smooth_vessel_part else 3
    if is_primary and n_feats <= 1 and all(t == "feature_extrude" for t in tools):
        face_note = f" ({face_count} faces)" if face_count is not None else ""
        reasons.append(
            f"Part '{name}' baru berupa 1 ekstrusi dasar polos{face_note}. "
            "Jangan simpan bentuk balok/keping datar: tambahkan pahatan kontur ergonomis/loft/dome, "
            "potongan fungsional (lubang/slot/shell), dan fillet tepi terlebih dahulu."
        )
    elif is_primary and is_final_part and n_feats < min_final_feats:
        reasons.append(
            f"Model '{name}' baru memiliki {n_feats} fitur geometri. Tambahkan fitur detail fungsional "
            "(slot/lubang/rongga/tutup/rib) dan finishing fillet/chamfer sebelum finalisasi."
        )

    if (
        (_PERFORATED_EXPECTATION_RE.search(name) or (is_primary and _PERFORATED_EXPECTATION_RE.search(prompt)))
        and not _BOTTLE_PROMPT_RE.search(prompt)
        and not has_cut_or_hole
    ):
        reasons.append(
            f"Part '{name}' belum memiliki lubang/slot/rongga (`feature_hole`, `feature_extrude cut=true`, atau `feature_shell`). "
            "Potong lubang/rongga fungsional terlebih dahulu sebelum menyimpan."
        )

    if is_primary and _MOUSE_PROMPT_RE.search(prompt) and not (has_organic_or_finish and has_cut_or_hole):
        reasons.append(
            f"Bodi mouse '{name}' belum lengkap: wajib memiliki bentuk berkontur/fillet SERTA potongan slot roda gulir/celah tombol."
        )

    if is_primary and (_BOTTLE_PROMPT_RE.search(prompt) or _VESSEL_PROMPT_RE.search(prompt)):
        revolve_feats = [f for f in feats if str(f.get("tool") or "").lower() == "feature_revolve" and not f.get("is_cut")]
        if revolve_feats and all(f.get("has_smooth_curve") is False for f in revolve_feats):
            reasons.append(
                f"Profil revolve wadah '{name}' hanya menggunakan garis lurus/polyline kaku tanpa kurva `spline` atau `arc` tangen. "
                "Gunakan `spline` terbuka dinding luar + `arc`/`line` bibir + `spline` terbuka dinding dalam agar permukaan benar-benar mulus."
            )
        if is_final_part and _BOTTLE_PROMPT_RE.search(prompt) and _BRANDED_PRODUCT_RE.search(prompt):
            has_brand_detail = any(
                str(f.get("tool") or "").lower() in {"feature_deform", "feature_split_line", "feature_pattern_circular"}
                or (str(f.get("tool") or "").lower() == "feature_revolve" and bool(f.get("is_cut")))
                for f in feats
            )
            if not has_brand_detail:
                reasons.append(
                    f"Botol brand '{name}' belum memiliki detail komersial/branding (`feature_deform` wrap emboss/deboss, "
                    "`feature_split_line` panel label, atau tutup ber-rib `feature_pattern_circular`)."
                )

    if (
        is_final_part
        and appearance_available
        and appearance_count == 0
        and (archetype == "product_photo" or assembly_mode == "multibody")
    ):
        reasons.append(
            "Warna/tampilan realistis belum diterapkan: panggil `body_list` lalu `appearance_set` "
            "pada tiap solid body sesuai palet produk sebelum mengambil screenshot akhir."
        )

    if not reasons:
        return None
    return "Pemeriksaan kualitas geometri menolak penyimpanan/finalisasi dini: " + " ".join(reasons)


def is_real_rendered_screenshot(image_parts: list[Any], *, min_dim: int = 64) -> bool:
    """True when at least one screenshot is a real viewport render (>= 64x64 px), not a tiny mock PNG."""
    if not image_parts or Image is None:
        return False
    for part in image_parts:
        inline = getattr(part, "inline_data", None)
        data = getattr(inline, "data", None) if inline is not None else None
        if not isinstance(data, (bytes, bytearray)) or len(data) < 200:
            continue
        try:
            with Image.open(io.BytesIO(bytes(data))) as img:
                if img.width >= min_dim and img.height >= min_dim:
                    return True
        except Exception:
            continue
    return False


def recommended_critic_views(
    archetype: str,
    prompt: str = "",
    *,
    detected_views: dict[str, Any] | None = None,
) -> list[str]:
    """Recommend complementary orthographic + isometric views for visual self-critique."""
    if archetype == "technical_drawing":
        dv = detected_views if isinstance(detected_views, dict) else {}
        roles = {str(r.get("role") or "").lower() for r in (dv.get("regions") or []) if isinstance(r, dict)}
        views: list[str] = []
        if "front_view" in roles or "section_view" in roles or not roles:
            views.append("front")
        if "top_view" in roles:
            views.append("top")
        if "side_view" in roles:
            views.append("right")
        if not views:
            views = ["front", "top", "right"]
        elif len(views) == 1:
            views.extend(["top", "right"])
        views.append("iso")
        return list(dict.fromkeys(views))[:4]
    if archetype == "product_photo":
        pa = (detected_views or {}).get("photo_analysis") if isinstance(detected_views, dict) else None
        if isinstance(pa, dict):
            topo = str(pa.get("topology") or "").lower()
            cam = str(pa.get("camera_angle") or "").lower()
            if topo != "rotational" or cam == "three_quarter_perspective":
                return ["front", "right", "iso"]
        return ["front", "iso"]
    if archetype != "consumer_product":
        return ["iso"]
    if _MOUSE_PROMPT_RE.search(prompt):
        return ["right", "iso"]
    if _BOTTLE_PROMPT_RE.search(prompt) or _VESSEL_PROMPT_RE.search(prompt):
        return ["front", "iso"]
    return ["iso"]


def check_organic_profile_smoothness(
    entities: Any,
    *,
    archetype: str,
    prompt: str = "",
    next_feature_tool: str | None = None,
) -> str | None:
    """Pre-execution smoothness & axis-safety check BEFORE SolidWorks draws a sketch.

    Blocks two concrete failure modes seen in live CAD turns:
    1. Faceted curve-approximating polylines (>= 7 points with >= 4 oblique chords and >= 3 gentle turns)
       on organic consumer products / product photos — stops stiff stepped rings before Pass 1 is ever built.
    2. Single `closed: true` periodic spline touching the revolve axis (x=0) — prevents cubic spline overshoot
       into x < 0 that fails SOLIDWORKS `FeatureRevolve2` and triggers draw-delete-redraw loops.
    """
    if not isinstance(entities, list) or not entities:
        return None

    has_centerline = any(
        isinstance(ent, dict) and str(ent.get("kind") or "").strip().lower() == "centerline"
        for ent in entities
    )
    is_revolve_context = (str(next_feature_tool or "").strip().lower() == "feature_revolve") or has_centerline

    for ent in entities:
        if not isinstance(ent, dict):
            continue
        kind = str(ent.get("kind") or "").strip().lower()
        pts = ent.get("points")
        if not isinstance(pts, list):
            continue

        # 1. Prevent periodic closed spline overshoot across x=0 on revolve sketches (all archetypes).
        if kind == "spline" and bool(ent.get("closed")) and is_revolve_context:
            coords = [
                (float(p[0]), float(p[1]))
                for p in pts
                if isinstance(p, (list, tuple)) and len(p) >= 2
                and isinstance(p[0], (int, float)) and isinstance(p[1], (int, float))
            ]
            if len(coords) >= 5:
                on_axis = [c for c in coords if abs(c[0]) <= 0.5]
                max_x = max(c[0] for c in coords)
                min_x = min(c[0] for c in coords)
                if len(on_axis) >= 2 and max_x > 2.0 and min_x >= -0.5:
                    return (
                        "Pre-check revolve menolak satu `spline` tunggal dengan `closed: true` yang menyentuh sumbu putar x=0 "
                        "karena spline periodik akan melengkung melewati x<0 dan gagal di SOLIDWORKS. "
                        "Pecah menjadi `spline` terbuka dinding luar + `arc`/`line` bibir + `spline` terbuka dinding dalam + "
                        "`line` vertikal penutup di x=0 + 1 `centerline`."
                    )

        # 2. Prevent faceted multi-segment straight polyline mimicking curves on organic consumer products / photos.
        if kind == "polyline" and archetype in {"consumer_product", "product_photo"} and len(pts) >= 7:
            coords = [
                (float(p[0]), float(p[1]))
                for p in pts
                if isinstance(p, (list, tuple)) and len(p) >= 2
                and isinstance(p[0], (int, float)) and isinstance(p[1], (int, float))
            ]
            if len(coords) < 7:
                continue
            vecs: list[tuple[float, float]] = []
            for i in range(len(coords) - 1):
                dx = coords[i + 1][0] - coords[i][0]
                dy = coords[i + 1][1] - coords[i][1]
                if math.hypot(dx, dy) > 1e-4:
                    vecs.append((dx, dy))
            oblique_count = sum(1 for dx, dy in vecs if abs(dx) > 0.05 and abs(dy) > 0.05)
            gentle_turn_count = 0
            for i in range(len(vecs) - 1):
                ax, ay = vecs[i]
                bx, by = vecs[i + 1]
                la, lb = math.hypot(ax, ay), math.hypot(bx, by)
                if la <= 1e-6 or lb <= 1e-6:
                    continue
                cos_t = max(-1.0, min(1.0, (ax * bx + ay * by) / (la * lb)))
                deg = math.degrees(math.acos(cos_t))
                if 2.5 <= deg <= 55.0:
                    gentle_turn_count += 1
            if oblique_count >= 4 and gentle_turn_count >= 3:
                return (
                    f"Pre-check kehalusan profil menolak `polyline` lurus {len(coords)} titik ({oblique_count} segmen miring) "
                    "yang meniru kurva lengkung karena akan menghasilkan permukaan kaku/berundak di SOLIDWORKS. "
                    "Gunakan kurva `spline` mulus (terbuka dinding luar + `arc`/`line` bibir + `spline` terbuka dinding dalam + "
                    "`line` penutup di x=0) atau `sketch_rounded_polyline` langsung sejak percobaan pertama."
                )

    return None


def build_text_critic_context(
    *,
    user_prompt: str,
    archetype: str,
    design_brief: dict[str, Any] | None,
    component_analysis: dict[str, Any] | None,
    native_model_info: dict[str, Any] | None,
    rebuild_errors: list[str],
    executed_features: list[dict[str, Any]],
    appearance_count: int,
    review_scope: str,
    task_plan: list[dict[str, str]],
) -> str:
    """Serialize concise structured evidence for the Text-to-CAD Visual Quality Critic."""
    payload = {
        "user_request": str(user_prompt or "")[:500],
        "archetype": archetype,
        "design_brief": design_brief,
        "components": (component_analysis or {}).get("components", []),
        "assembly_mode": (component_analysis or {}).get("assembly_mode"),
        "executed_features_summary": [
            {k: f[k] for k in ("doc", "tool", "name", "is_cut") if k in f and f[k] is not None}
            for f in executed_features[-24:]
        ],
        "appearance_set_count": appearance_count,
        "native_model_info": native_model_info,
        "native_rebuild_errors": rebuild_errors,
        "review_scope": review_scope,
        "task_plan": task_plan,
    }
    return "SPESIFIKASI DESAIN & DATA MODEL SOLIDWORKS:\n" + json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    )
