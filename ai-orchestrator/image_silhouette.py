"""Ekstraktor kontur multi-topologi, supresi bayangan & zona warna untuk Image-to-Model CAD universal.

Mendukung foto produk tampak lurus maupun perspektif 3/4, sketsa/render konsep, objek simetri putar
(botol/tumbler) maupun objek ergonomis/asimetris (mouse, botol persegi/pipih, gadget, casing), serta multi-foto.
"""

from __future__ import annotations

import io
from statistics import median
from typing import Any

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]


def _color_dist(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> int:
    return abs(c1[0] - c2[0]) + abs(c1[1] - c2[1]) + abs(c1[2] - c2[2])


def detect_uploaded_image_kind(image_bytes: bytes) -> str:
    """Fast deterministic pixel classifier: `'technical_drawing'` vs `'product_photo'`.

    Separates 2D orthographic engineering drawings (even those containing a colored 3D isometric
    inset) from studio product photos / concept renders (even those with white studio backgrounds
    or promotional text banners) in <30 ms using thin drafting-stroke density & straight ink runs.
    """
    if Image is None or not image_bytes:
        return "product_photo"
    try:
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception:
        return "product_photo"

    img.thumbnail((640, 640))
    w, h = img.size
    if w < 24 or h < 24:
        return "product_photo"

    px = img.load()
    total = max(1, (w - 2) * (h - 2))
    white = 0
    thin_ink = 0
    solid_dark = 0
    colored = 0
    h_lines = 0
    v_lines = 0

    def _is_white(x: int, y: int) -> bool:
        r, g, b = px[x, y]
        return (r + g + b) > 705 and (max(r, g, b) - min(r, g, b)) < 20

    def _is_ink(x: int, y: int) -> bool:
        r, g, b = px[x, y]
        return (r + g + b) < 625 and (max(r, g, b) - min(r, g, b)) < 35

    min_h_run = max(40, int(w * 0.28))
    min_v_run = max(40, int(h * 0.25))

    for y in range(1, h - 1):
        run = 0
        max_r = 0
        for x in range(1, w - 1):
            r, g, b = px[x, y]
            sat = max(r, g, b) - min(r, g, b)
            s = r + g + b
            if s > 705 and sat < 20:
                white += 1
                run = 0
            elif s < 625 and sat < 35:
                run += 1
                if run > max_r:
                    max_r = run
                has_white_near = (
                    (y >= 4 and _is_white(x, y - 4))
                    or (y + 4 < h and _is_white(x, y + 4))
                    or (x >= 4 and _is_white(x - 4, y))
                    or (x + 4 < w and _is_white(x + 4, y))
                )
                if has_white_near:
                    thin_ink += 1
                else:
                    solid_dark += 1
            elif sat >= 25:
                run = 0
                flanked_by_white = (
                    (y >= 3 and y + 3 < h and _is_white(x, y - 3) and _is_white(x, y + 3))
                    or (x >= 3 and x + 3 < w and _is_white(x - 3, y) and _is_white(x + 3, y))
                )
                if flanked_by_white:
                    thin_ink += 1
                else:
                    colored += 1
            else:
                run = 0
        if max_r >= min_h_run:
            h_lines += 1

    # Sample vertical ink runs across 2-px column pairs so 1-px sheet borders on even OR odd x are never skipped
    for x in range(1, w - 1, 2):
        run = 0
        max_r = 0
        x_next = x + 1 if (x + 1) < (w - 1) else x
        for y in range(1, h - 1):
            if _is_ink(x, y) or _is_ink(x_next, y):
                run += 1
                if run > max_r:
                    max_r = run
            else:
                run = 0
        if max_r >= min_v_run:
            v_lines += 1

    white_ratio = white / total
    thin_ink_ratio = thin_ink / total
    solid_dark_ratio = solid_dark / total
    color_ratio = colored / total

    # Signature 1: Formal CAD drawing sheet (border / title block / orthogonal projection lines)
    if white_ratio >= 0.55 and h_lines >= 2 and v_lines >= 1 and thin_ink_ratio >= 0.012:
        return "technical_drawing"
    # Signature 2: Borderless black-on-white orthographic blueprint / schematic
    if (
        white_ratio >= 0.65
        and thin_ink_ratio >= 0.010
        and thin_ink_ratio > solid_dark_ratio
        and color_ratio <= 0.08
        and thin_ink_ratio >= color_ratio * 0.5
    ):
        return "technical_drawing"
    return "product_photo"


def _describe_rgb(rgb: tuple[int, int, int]) -> str:
    r, g, b = rgb
    mx, mn = max(r, g, b), min(r, g, b)
    if mx < 55:
        return f"hitam/gelap rgb({r},{g},{b})"
    if mn > 205 and (mx - mn) < 25:
        return f"putih/bening rgb({r},{g},{b})"
    if (mx - mn) < 22:
        return f"abu-abu rgb({r},{g},{b})"
    if r >= g + 35 and r >= b + 35:
        return f"merah/oranye rgb({r},{g},{b})"
    if b >= r + 20 and b >= g:
        return f"biru/biru-muda rgb({r},{g},{b})"
    if g >= r + 20 and g >= b + 20:
        return f"hijau rgb({r},{g},{b})"
    if r > 180 and g > 150 and b < 110:
        return f"kuning/emas rgb({r},{g},{b})"
    return f"rgb({r},{g},{b})"


def _find_edge_background(pixels: Any, w: int, h: int) -> tuple[tuple[int, int, int], int]:
    samples: list[tuple[int, int, int]] = []
    for x in range(0, w, max(1, w // 24)):
        samples.append(pixels[x, 0][:3])
        samples.append(pixels[x, min(h - 1, max(0, h // 10))][:3])
    for y in range(0, int(h * 0.75), max(1, h // 24)):
        samples.append(pixels[0, y][:3])
        samples.append(pixels[w - 1, y][:3])
    if not samples:
        return (255, 255, 255), 0
    bg = (
        int(median(c[0] for c in samples)),
        int(median(c[1] for c in samples)),
        int(median(c[2] for c in samples)),
    )
    dists = sorted(_color_dist(c, bg) for c in samples)
    spread = dists[int(len(dists) * 0.75)] if dists else 0
    return bg, int(spread)


def _is_soft_drop_shadow(
    rgb: tuple[int, int, int],
    bg: tuple[int, int, int],
    y: int,
    y_bot_lim: int,
    h: int,
) -> bool:
    """Detect soft neutral studio cast shadows near the bottom edge so they don't bloat base width."""
    if min(bg) < 185 or y < y_bot_lim - max(4, int(h * 0.12)):
        return False
    chroma = max(rgb) - min(rgb)
    if chroma > 18:
        return False
    bg_luma = (bg[0] + bg[1] + bg[2]) / 3.0
    px_luma = (rgb[0] + rgb[1] + rgb[2]) / 3.0
    return 10.0 <= (bg_luma - px_luma) <= 58.0 and px_luma >= 145.0


def _trim_edge_banners(pixels: Any, w: int, h: int, bg: tuple[int, int, int]) -> tuple[int, int]:
    """Potong banner promosi horizontal di bagian bawah/atas (mis. bar kuning '15 LITER')."""
    y_top = 0
    y_bottom = h - 1

    def _is_banner_row(y: int) -> bool:
        step = max(1, w // 32)
        total = 0
        non_bg = 0
        for x in range(0, w, step):
            total += 1
            if _color_dist(pixels[x, y][:3], bg) > 35:
                non_bg += 1
        left_fg = _color_dist(pixels[2, y][:3], bg) > 35
        right_fg = _color_dist(pixels[w - 3, y][:3], bg) > 35
        return (left_fg and right_fg) or (total > 0 and non_bg / total >= 0.72)

    banner_start = None
    for y in range(h - 1, int(h * 0.55), -1):
        if _is_banner_row(y):
            banner_start = y
        elif banner_start is not None:
            y_bottom = max(0, banner_start - 4)
            break

    banner_end = None
    for y in range(0, int(h * 0.25)):
        if _is_banner_row(y):
            banner_end = y
        elif banner_end is not None:
            y_top = min(h - 1, banner_end + 4)
            break

    if y_bottom - y_top < max(20, int(h * 0.35)):
        return 0, h - 1
    return y_top, y_bottom


def _detect_inflection_zones(profile_points: list[dict[str, float]]) -> list[str]:
    """Identify smooth waist pinches, belly bulges, and shoulder tapers along the silhouette."""
    if len(profile_points) < 7:
        return []
    zones: list[str] = []
    rs = [p["w_over_Wmax"] for p in profile_points]
    # Check local minima (waist pinch) in mid-zone (0.20..0.75)
    mid_slice = profile_points[4:16]
    min_mid = min(mid_slice, key=lambda p: p["w_over_Wmax"])
    max_below = max((p["w_over_Wmax"] for p in profile_points[:profile_points.index(min_mid)] or [0.0]), default=0.0)
    max_above = max((p["w_over_Wmax"] for p in profile_points[profile_points.index(min_mid) + 1:17] or [0.0]), default=0.0)
    if max_below - min_mid["w_over_Wmax"] >= 0.08 and max_above - min_mid["w_over_Wmax"] >= 0.06:
        zones.append(f"lekukan pinggang di y≈{min_mid['y_norm']:.2f}H (lebar {min_mid['w_over_Wmax']:.2f}×W_max)")
    # Check smooth shoulder taper in upper third (0.65..0.90)
    if rs[13] > 0.70 and rs[17] < rs[13] - 0.22:
        zones.append("transisi bahu menyempit halus di y≈0.65..0.85H")
    # Check tapered lower base (foot inset)
    if rs[0] < rs[3] - 0.08:
        zones.append("alas mengecil/ber-fillet di y≈0.00..0.15H")
    return zones


def extract_image_silhouette_data(image_bytes: bytes) -> dict[str, Any] | None:
    """Ekstrak profil kontur kiri/kanan, simetri, topologi, zona infleksi & warna dominan dari gambar."""
    if Image is None or not image_bytes:
        return None
    try:
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception:
        return None

    max_dim = 320
    scale = min(1.0, max_dim / max(img.width, img.height))
    if scale < 1.0:
        img = img.resize(
            (max(16, int(img.width * scale)), max(16, int(img.height * scale))),
            Image.Resampling.BILINEAR,
        )

    w, h = img.size
    pixels = img.load()
    bg, bg_spread = _find_edge_background(pixels, w, h)
    y_top_lim, y_bot_lim = _trim_edge_banners(pixels, w, h, bg)

    # Adaptive background threshold (handles slight studio gradient without losing translucent PET edges)
    threshold = max(18, min(48, int(18 + bg_spread * 1.15)))
    row_spans: dict[int, tuple[int, int]] = {}
    for y in range(y_top_lim, y_bot_lim + 1):
        xs: list[int] = []
        for x in range(w):
            rgb = pixels[x, y][:3]
            if _color_dist(rgb, bg) > threshold and not _is_soft_drop_shadow(rgb, bg, y, y_bot_lim, h):
                xs.append(x)
        if len(xs) >= 3:
            x_min = xs[1] if (xs[1] - xs[0] > 4) else xs[0]
            x_max = xs[-2] if (xs[-1] - xs[-2] > 4) else xs[-1]
            if x_max - x_min >= 3:
                row_spans[y] = (x_min, x_max)

    if len(row_spans) < 12:
        return None

    # Ambil komponen vertikal terbesar yang terhubung
    sorted_ys = sorted(row_spans.keys())
    groups: list[list[int]] = [[sorted_ys[0]]]
    for y in sorted_ys[1:]:
        if y - groups[-1][-1] <= 3:
            groups[-1].append(y)
        else:
            groups.append([y])
    main_group = max(groups, key=len)
    row_spans = {y: row_spans[y] for y in main_group}

    obj_y_min = min(row_spans.keys())
    obj_y_max = max(row_spans.keys())
    obj_h = max(1, obj_y_max - obj_y_min + 1)
    obj_x_min = min(s[0] for s in row_spans.values())
    obj_x_max = max(s[1] for s in row_spans.values())
    obj_w_bbox = max(1, obj_x_max - obj_x_min + 1)

    widths_by_y: dict[int, float] = {}
    lefts_by_y: dict[int, float] = {}
    rights_by_y: dict[int, float] = {}
    for y in range(obj_y_min, obj_y_max + 1):
        nbr_spans = [row_spans[ny] for ny in (y - 1, y, y + 1) if ny in row_spans]
        if nbr_spans:
            l_med = float(median(s[0] for s in nbr_spans))
            r_med = float(median(s[1] for s in nbr_spans))
            lefts_by_y[y] = l_med
            rights_by_y[y] = r_med
            widths_by_y[y] = max(1.0, r_med - l_med + 1.0)

    if not widths_by_y:
        return None

    max_w = max(widths_by_y.values())
    if max_w < 5:
        return None

    # Sampling 21 titik dari bawah (y_norm=0.00) ke atas (y_norm=1.00)
    profile_points: list[dict[str, float]] = []
    for i in range(21):
        y_norm = i / 20.0
        y_px = int(round(obj_y_max - y_norm * (obj_h - 1)))
        local_ys = [ny for ny in (y_px - 1, y_px, y_px + 1) if ny in widths_by_y]
        cur_w = sum(widths_by_y[ny] for ny in local_ys) / len(local_ys) if local_ys else 0.0
        cur_l = sum(lefts_by_y[ny] for ny in local_ys) / len(local_ys) if local_ys else float(obj_x_min)
        cur_r = sum(rights_by_y[ny] for ny in local_ys) / len(local_ys) if local_ys else float(obj_x_max)
        x_l_norm = (cur_l - obj_x_min) / obj_w_bbox
        x_r_norm = (cur_r - obj_x_min) / obj_w_bbox
        profile_points.append(
            {
                "y_norm": round(y_norm, 2),
                "r_over_H": round((cur_w / 2.0) / obj_h, 4),
                "w_over_Wmax": round(cur_w / max_w, 3),
                "x_left_norm": round(max(0.0, min(1.0, x_l_norm)), 3),
                "x_right_norm": round(max(0.0, min(1.0, x_r_norm)), 3),
                "x_center_norm": round(max(0.0, min(1.0, (x_l_norm + x_r_norm) / 2.0)), 3),
            }
        )

    def _zone_colors(y_frac_start: float, y_frac_end: float) -> list[str]:
        buckets: dict[tuple[int, int, int], int] = {}
        y_a = int(obj_y_max - y_frac_end * (obj_h - 1))
        y_b = int(obj_y_max - y_frac_start * (obj_h - 1))
        for y in range(max(obj_y_min, y_a), min(obj_y_max, y_b) + 1, 2):
            span = row_spans.get(y)
            if not span:
                continue
            for x in range(span[0], span[1] + 1, 3):
                rgb = pixels[x, y][:3]
                if _color_dist(rgb, bg) <= max(24, threshold):
                    continue
                q = (rgb[0] // 32 * 32 + 16, rgb[1] // 32 * 32 + 16, rgb[2] // 32 * 32 + 16)
                buckets[q] = buckets.get(q, 0) + 1
        top = sorted(buckets.items(), key=lambda kv: kv[1], reverse=True)[:3]
        return [_describe_rgb(rgb) for rgb, _ in top]

    # Deteksi leher (penyempitan minimum di zona atas y_norm 0.65..0.88)
    neck_candidates = [p for p in profile_points if 0.65 <= p["y_norm"] <= 0.88]
    neck_point = min(neck_candidates, key=lambda p: p["r_over_H"]) if neck_candidates else None

    # Deteksi simetri kiri-kanan & tonjolan asimetris
    asym_ratios: list[float] = []
    center_x_mid = (obj_x_min + obj_x_max) / 2.0
    for y in range(obj_y_min, obj_y_max + 1):
        span = row_spans.get(y)
        if not span:
            continue
        left_r = max(0.0, center_x_mid - span[0])
        right_r = max(0.0, span[1] - center_x_mid)
        denom = max(1.0, left_r + right_r)
        asym_ratios.append(abs(left_r - right_r) / denom)
    asymmetric_protrusion = bool(asym_ratios and max(asym_ratios) >= 0.22)
    symmetry_score = round(
        max(0.0, min(1.0, 1.0 - (sum(asym_ratios) / len(asym_ratios) if asym_ratios else 0.0))),
        3,
    )

    aspect = round(max_w / obj_h, 3)
    if asymmetric_protrusion or symmetry_score < 0.85 or aspect > 1.05:
        silhouette_topology = "asymmetric_or_ergonomic"
    elif aspect <= 0.85:
        silhouette_topology = "axisymmetric_vessel"
    else:
        silhouette_topology = "compact_product"

    return {
        "aspect_ratio_w_h": aspect,
        "symmetry_score": symmetry_score,
        "silhouette_topology": silhouette_topology,
        "inflection_zones": _detect_inflection_zones(profile_points),
        "neck_y_norm": neck_point["y_norm"] if neck_point else None,
        "neck_r_over_H": neck_point["r_over_H"] if neck_point else None,
        "asymmetric_protrusion": asymmetric_protrusion,
        "profile_bottom_to_top": profile_points,
        "top_zone_colors": _zone_colors(0.82, 1.00),
        "body_zone_colors": _zone_colors(0.15, 0.80),
        "bottom_zone_colors": _zone_colors(0.00, 0.15),
    }


def format_image_silhouette_prompt(
    image_parts: list[Any],
    *,
    photo_analysis: dict[str, Any] | None = None,
) -> str:
    """Format hasil ukur siluet multi-topologi menjadi panduan terstruktur untuk prompt LLM."""
    pa = photo_analysis if isinstance(photo_analysis, dict) else {}
    pa_topology = str(pa.get("topology") or "").strip().lower()
    pa_camera = str(pa.get("camera_angle") or "").strip().lower()
    is_concept = bool(pa.get("is_concept_sketch"))

    blocks: list[str] = []
    valid_count = 0
    for idx, part in enumerate(image_parts, start=1):
        inline = getattr(part, "inline_data", None)
        data = getattr(inline, "data", None) if inline is not None else None
        if not isinstance(data, (bytes, bytearray)):
            continue
        info = extract_image_silhouette_data(bytes(data))
        if not info:
            continue
        valid_count += 1

        # Determine effective topology: Pass 1 semantic vision overrides raw 2D pixel heuristic when present.
        if pa_topology in {"lofted_ergonomic", "prismatic_enclosure", "swept_tubular"}:
            eff_topology = pa_topology
        elif pa_topology == "rotational":
            eff_topology = "rotational"
        elif info["silhouette_topology"] == "axisymmetric_vessel":
            eff_topology = "rotational"
        else:
            eff_topology = info["silhouette_topology"]

        is_rotational = eff_topology == "rotational"
        inflection_note = (
            f"- Zona kontur khas terdeteksi: {'; '.join(info['inflection_zones'])}.\n"
            if info.get("inflection_zones")
            else ""
        )
        perspective_note = ""
        if pa_camera == "three_quarter_perspective":
            perspective_note = (
                "- KOMPENSASI PERSPEKTIF 3/4: Foto diambil dari sudut miring/perspektif. "
                "Tepi mulut, tutup, atau alas yang tampak elips pada foto adalah lingkaran/bidang datar sejati di 3D — "
                "JANGAN memodelkan elips perspektif sebagai kubah miring atau alas lonjong!\n"
            )
        elif is_concept:
            perspective_note = (
                "- SKETSA/RENDER KONSEP: Terjemahkan garis desain & shading konsep menjadi permukaan B-Rep mulus "
                "(`spline` + `feature_loft`/`feature_revolve` + `feature_fillet`), bukan balok kasar.\n"
            )

        if is_rotational:
            pts_text = ", ".join(
                f"(y={p['y_norm']:.2f}H -> r={p['r_over_H']:.3f}H)"
                for p in info["profile_bottom_to_top"]
            )
            neck_note = ""
            if info.get("neck_y_norm") is not None:
                neck_note = (
                    f"- Zona penyempitan atas (leher/transisi): y≈{info['neck_y_norm']:.2f}H (r≈{info['neck_r_over_H']:.3f}H). "
                    f"Di bawah y={info['neck_y_norm']:.2f}H adalah bodi utama (alas, badan, pinggang, bahu); "
                    f"di atasnya adalah collar/leher dan tutup/puncak.\n"
                )
            asym_note = (
                "- Terdeteksi tonjolan samping asimetris (kemungkinan pegangan/handle/spout) — modelkan menyatu/menempel rapi pada bodi atau collar, jangan melayang.\n"
                if info.get("asymmetric_protrusion")
                else "- Siluet tampak simetris tanpa pegangan samping menonjol — jangan menambahkan handle yang tidak ada di foto.\n"
            )
            geom_instructions = (
                "1. Gunakan `spline` dan tangent `arc` (DILARANG `polyline` garis lurus patah/chamfer kaku!) pada `feature_revolve` "
                "untuk meniru kurva bahu, lekukan pinggang, gelombang rib grip, dan kontur alas secara mulus sesuai titik profil di atas.\n"
                "2. Pisahkan bagian yang berbeda warna/fungsi pada produk (mis. bodi utama berongga vs tutup vs ring collar/label/tombol) "
                "sebagai solid body terpisah (`merge: false`) dalam 1 `.SLDPRT` (`multibody`) agar proporsi & posisinya presisi.\n"
                "3. Jika pada foto terlihat panel label atau logo/teks brand timbul di badan botol, buat zona silinder/datar khusus lalu terapkan `feature_deform(kind='wrap')` atau `feature_split_line`.\n"
                "4. Setelah semua body terbentuk, panggil `body_list` lalu WAJIB panggil `appearance_set` pada setiap body "
                "(`target: {\"id\":\"B1\"}` dst.) sesuai warna foto di atas (gunakan `transparency` ~0.55–0.65 untuk plastik/kaca bening)."
            )
            profile_line = f"- Profil setengah-lebar ternormalisasi dari alas (y=0.00H) hingga puncak (y=1.00H): {pts_text}\n"
        else:
            # Asymmetric / ergonomic / non-rotational product (mouse, flat/square bottle, gadget, 3/4 shot)
            pts_text = ", ".join(
                f"(y={p['y_norm']:.2f}H: x=[{p['x_left_norm']:.2f}..{p['x_right_norm']:.2f}]W, w={p['w_over_Wmax']:.2f})"
                for p in info["profile_bottom_to_top"][::2]
            )
            neck_note = ""
            asym_note = (
                f"- Topologi non-putar / ergonomis terdeteksi (simetri={info['symmetry_score']:.2f}, rasio W/H={info['aspect_ratio_w_h']:.2f}, mode='{eff_topology}'). "
                "JANGAN paksakan `feature_revolve` simetris jika penampang asli berbentuk pipih, oval, persegi membulat, atau asimetris!\n"
            )
            profile_line = f"- Kontur batas kiri–kanan ternormalisasi dari bawah (y=0.00H) ke atas (y=1.00H): {pts_text}\n"
            geom_instructions = (
                "1. Bangun bentuk 3D organik menggunakan **`feature_loft` multi-penampang `spline` tertutup (`closed: true`)** "
                "pada bidang paralel (`startTangency='normal'`, `endTangency='normal'`) dalam 1 `cad_batch_execute` "
                "(memakai `$plane_1..$plane_N` dan `$sketch_1..$sketch_N`), ATAU kombinasi planform `spline` + pahatan profil samping + `feature_deform(kind='dome')` + `feature_fillet` (`constant`/`variable`/`full_round`).\n"
                "2. Untuk produk berongga/casing persegi membulat atau botol pipih, gunakan `feature_loft` penampang rounded/spline atau `feature_shell`, lalu tambahkan detail fungsional (slot, celah tombol, roda gulir, tutup, handle) sebagai body terpisah (`merge: false`).\n"
                "3. Setelah semua body terbentuk, panggil `body_list` lalu WAJIB panggil `appearance_set` pada setiap body sesuai palet warna foto di atas."
            )

        blocks.append(
            f"[HASIL UKUR SILUET PIKSEL OTOMATIS — Gambar #{idx}]\n"
            f"- Rasio lebar maksimum terhadap tinggi total gambar objek (W_max / H_total): {info['aspect_ratio_w_h']:.3f} | Skor simetri kiri-kanan: {info['symmetry_score']:.2f}\n"
            f"{perspective_note}"
            f"{neck_note}"
            f"{asym_note}"
            f"{inflection_note}"
            f"{profile_line}"
            f"- Warna terdeteksi zona atas (tutup/puncak): {', '.join(info['top_zone_colors']) or '-'}\n"
            f"- Warna terdeteksi zona badan: {', '.join(info['body_zone_colors']) or '-'}\n"
            f"- Warna terdeteksi zona alas: {', '.join(info['bottom_zone_colors']) or '-'}\n"
            "INSTRUKSI WAJIB REKONSTRUKSI FOTO:\n"
            f"{geom_instructions}"
        )

    if valid_count >= 2:
        blocks.insert(
            0,
            f"[MULTI-FOTO TERDETEKSI ({valid_count} GAMBAR REFERENSI)]: "
            "Gabungkan proporsi lebar/tinggi dan kedalaman/profil samping dari seluruh foto di atas menjadi SATU model 3D yang konsisten antar sudut pandang (mis. tampak depan untuk lebar & bahu, tampak samping untuk kelengkungan punuk/kedalaman).",
        )
    return "\n\n".join(blocks)
