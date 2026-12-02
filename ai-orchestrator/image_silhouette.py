"""Ekstraktor siluet piksel & zona warna otomatis untuk meningkatkan akurasi pembacaan foto CAD."""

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


def _find_edge_background(pixels: Any, w: int, h: int) -> tuple[int, int, int]:
    samples: list[tuple[int, int, int]] = []
    for x in range(0, w, max(1, w // 24)):
        samples.append(pixels[x, 0][:3])
        samples.append(pixels[x, min(h - 1, max(0, h // 10))][:3])
    for y in range(0, int(h * 0.75), max(1, h // 24)):
        samples.append(pixels[0, y][:3])
        samples.append(pixels[w - 1, y][:3])
    if not samples:
        return (255, 255, 255)
    return (
        int(median(c[0] for c in samples)),
        int(median(c[1] for c in samples)),
        int(median(c[2] for c in samples)),
    )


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

    # Deteksi banner bawah: baris yang penuh warna non-background dari tepi kiri ke tepi kanan.
    banner_start = None
    for y in range(h - 1, int(h * 0.55), -1):
        if _is_banner_row(y):
            banner_start = y
        elif banner_start is not None:
            y_bottom = max(0, banner_start - 4)
            break

    # Deteksi banner atas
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


def extract_image_silhouette_data(image_bytes: bytes) -> dict[str, Any] | None:
    """Ekstrak profil siluet 2D ternormalisasi (r/H terhadap y/H) dan zona warna dari gambar."""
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
    bg = _find_edge_background(pixels, w, h)
    y_top_lim, y_bot_lim = _trim_edge_banners(pixels, w, h, bg)

    # Cari batas kiri-kanan objek per baris
    row_spans: dict[int, tuple[int, int]] = {}
    threshold = 18
    for y in range(y_top_lim, y_bot_lim + 1):
        xs: list[int] = []
        for x in range(w):
            if _color_dist(pixels[x, y][:3], bg) > threshold:
                xs.append(x)
        if len(xs) >= 3:
            # Saring noise piksel tunggal di tepi luar
            x_min = xs[1] if (xs[1] - xs[0] > 4) else xs[0]
            x_max = xs[-2] if (xs[-1] - xs[-2] > 4) else xs[-1]
            if x_max - x_min >= 3:
                row_spans[y] = (x_min, x_max)

    if len(row_spans) < 12:
        return None

    # Ambil komponen vertikal terbesar yang terhubung (hindari sisa teks/garis terpisah)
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

    # Haluskan lebar per baris dengan median filter 3-baris
    widths_by_y: dict[int, float] = {}
    for y in range(obj_y_min, obj_y_max + 1):
        nbrs = [
            row_spans[ny][1] - row_spans[ny][0] + 1
            for ny in (y - 1, y, y + 1)
            if ny in row_spans
        ]
        if nbrs:
            widths_by_y[y] = float(median(nbrs))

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
        # Ambil rata-rata lokal +-1 px
        local_ws = [widths_by_y[ny] for ny in (y_px - 1, y_px, y_px + 1) if ny in widths_by_y]
        cur_w = sum(local_ws) / len(local_ws) if local_ws else 0.0
        profile_points.append(
            {
                "y_norm": round(y_norm, 2),
                "r_over_H": round((cur_w / 2.0) / obj_h, 4),
                "w_over_Wmax": round(cur_w / max_w, 3),
            }
        )

    # Deteksi warna dominan non-background di zona atas (top 18%) dan zona badan (20%-75%)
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
                if _color_dist(rgb, bg) <= 24:
                    continue
                q = (rgb[0] // 32 * 32 + 16, rgb[1] // 32 * 32 + 16, rgb[2] // 32 * 32 + 16)
                buckets[q] = buckets.get(q, 0) + 1
        top = sorted(buckets.items(), key=lambda kv: kv[1], reverse=True)[:3]
        return [_describe_rgb(rgb) for rgb, _ in top]

    # Deteksi leher (penyempitan minimum di zona atas y_norm 0.65..0.88) untuk memisahkan Badan vs Tutup/Handle
    neck_candidates = [
        p for p in profile_points if 0.65 <= p["y_norm"] <= 0.88
    ]
    neck_point = min(neck_candidates, key=lambda p: p["r_over_H"]) if neck_candidates else None

    return {
        "aspect_ratio_w_h": round(max_w / obj_h, 3),
        "neck_y_norm": neck_point["y_norm"] if neck_point else None,
        "neck_r_over_H": neck_point["r_over_H"] if neck_point else None,
        "profile_bottom_to_top": profile_points,
        "top_zone_colors": _zone_colors(0.82, 1.00),
        "body_zone_colors": _zone_colors(0.15, 0.80),
        "bottom_zone_colors": _zone_colors(0.00, 0.15),
    }


def format_image_silhouette_prompt(image_parts: list[Any]) -> str:
    """Format hasil ukur siluet piksel menjadi teks terstruktur untuk disisipkan ke prompt LLM."""
    blocks: list[str] = []
    for idx, part in enumerate(image_parts, start=1):
        inline = getattr(part, "inline_data", None)
        data = getattr(inline, "data", None) if inline is not None else None
        if not isinstance(data, (bytes, bytearray)):
            continue
        info = extract_image_silhouette_data(bytes(data))
        if not info:
            continue
        pts_text = ", ".join(
            f"(y={p['y_norm']:.2f}H -> r={p['r_over_H']:.3f}H)"
            for p in info["profile_bottom_to_top"]
        )
        neck_note = ""
        if info.get("neck_y_norm") is not None:
            neck_note = (
                f"- Zona Leher (penyempitan): y≈{info['neck_y_norm']:.2f}H (r≈{info['neck_r_over_H']:.3f}H). "
                f"Di bawah y={info['neck_y_norm']:.2f}H adalah BADAN UTAMA; di atasnya adalah COLLAR, TUTUP, dan HANDLE.\n"
            )
        blocks.append(
            f"[HASIL UKUR SILUET PIKSEL OTOMATIS — Gambar #{idx}]\n"
            f"- Rasio lebar maksimum terhadap tinggi total gambar objek (W_max / H_total): {info['aspect_ratio_w_h']:.3f}\n"
            f"{neck_note}"
            f"- Profil setengah-lebar ternormalisasi dari alas (y=0.00H) hingga puncak (y=1.00H): {pts_text}\n"
            f"- Warna terdeteksi zona atas (tutup/handle): {', '.join(info['top_zone_colors']) or '-'}\n"
            f"- Warna terdeteksi zona badan: {', '.join(info['body_zone_colors']) or '-'}\n"
            f"- Warna terdeteksi zona alas: {', '.join(info['bottom_zone_colors']) or '-'}\n"
            "INSTRUKSI WAJIB:\n"
            "1. Gunakan `spline` (BUKAN `polyline` garis lurus patah-patah!) untuk menggambar lengkung badan, gelombang/rib halus, dan bahu cembung pada sketsa `feature_revolve`.\n"
            "2. Pisahkan 3 komponen utama menjadi body terpisah (`merge: false`): (a) Badan Galon berongga (y=0..y_leher), (b) Tutup (di atas leher), (c) Collar + Handle U-Frame yang menempel/menyatu di collar leher (JANGAN melayang).\n"
            "3. Setelah semua body jadi, panggil `body_list` lalu WAJIB panggil `appearance_set` pada setiap body (`target: {\"id\":\"B1\"}` dst.) sesuai warna di atas (termasuk `transparency: 0.55` untuk bodi plastik bening/biru muda)."
        )
    return "\n\n".join(blocks)
