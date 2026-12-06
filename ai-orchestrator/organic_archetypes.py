"""Parametric industrial-design curve generators and B-Rep recipes for organic & branded Text-to-3D products.

Produces smooth, non-self-intersecting SOLIDWORKS sketch coordinates (G1/G2 spline profiles,
analytical cylindrical label panels compatible with `feature_deform(kind="wrap")`, and
aligned multi-section closed-spline loft stations) so consumer products never degrade into
stiff polyhedra or twisted lofts.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

_BRANDED_BOTTLE_RE = re.compile(
    r"\b(brand(?:ed)?|merek|merk|logo|emboss(?:ed)?|deboss(?:ed)?|parfum|perfume|"
    r"aqua|le\s*minerale|coca\s*cola|pocari|evian|fiji|hydro\s*flask|stanley|corkcicle|tupperware|skincare|kosmetik)\b",
    re.IGNORECASE,
)
_BOTTLE_RE = re.compile(
    r"\b(botol|bottle|aqua|tumbler|galon|gallon|flask|termos|thermos|canteen|parfum|perfume|minuman)\b",
    re.IGNORECASE,
)
_VESSEL_BOWL_RE = re.compile(
    r"\b(mangkok|mangkuk|mankok|bowl|piring|plate|baskom|basin|wajan|wok|panci)\b",
    re.IGNORECASE,
)
_VESSEL_CUP_VASE_RE = re.compile(
    r"\b(gelas|mug|cangkir|cup|vas|vase|guci|toples|jar|teko|pitcher|ceret)\b",
    re.IGNORECASE,
)
_MOUSE_RE = re.compile(r"\b(mouse|mause|tikus\s+komputer)\b", re.IGNORECASE)
_MODERN_STYLE_RE = re.compile(
    r"\b(modern|moderen|minimalis|minimalist|futuristis|premium|elegan|elegant|ergonomis|estetik|aesthetic|stylish|sleek)\b",
    re.IGNORECASE,
)

# Known commercial brand names to extract verbatim when user names one.
_KNOWN_BRAND_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\baqua\b", "AQUA"),
    (r"\ble\s*minerale\b", "LE MINERALE"),
    (r"\bcoca\s*cola\b", "COCA-COLA"),
    (r"\bpocari\b", "POCARI"),
    (r"\bevian\b", "EVIAN"),
    (r"\bfiji\b", "FIJI"),
    (r"\bhydro\s*flask\b", "HYDRO"),
    (r"\bstanley\b", "STANLEY"),
    (r"\bcorkcicle\b", "CORKCICLE"),
)


def extract_brand_label(prompt: str) -> str:
    """Extract an explicit brand name from the prompt or default to a clean showcase brand mark."""
    text = str(prompt or "").strip()
    for pat, canonical in _KNOWN_BRAND_PATTERNS:
        if re.search(pat, text, re.IGNORECASE):
            return canonical
    # Look for explicit "brand <NAME>" or "merek <NAME>" (excluding generic style adjectives).
    match = re.search(r"\b(?:brand|merek|merk|logo)\s+([A-Za-z0-9][A-Za-z0-9\-]{1,14})\b", text, re.IGNORECASE)
    if match:
        cand = match.group(1).strip()
        if not re.fullmatch(r"(modern|moderen|minimalis|premium|elegan|botol|air|minum|keren|bagus|terkenal)", cand, re.I):
            return cand.upper()
    return "SIGER"


def detect_organic_sub_archetype(prompt: str) -> str | None:
    """Identify high-demand organic industrial design sub-archetypes for parametric curve guidance."""
    text = str(prompt or "").strip()
    if not text:
        return None
    if _MOUSE_RE.search(text):
        return "ergonomic_mouse"
    if _BOTTLE_RE.search(text):
        if _BRANDED_BOTTLE_RE.search(text):
            return "branded_bottle"
        return "modern_bottle"
    if _VESSEL_BOWL_RE.search(text):
        return "bowl_vessel"
    if _VESSEL_CUP_VASE_RE.search(text):
        return "cup_vase_vessel"
    return None


def _r(val: float) -> float:
    return round(float(val), 2)


def generate_bottle_revolve_guide(
    *,
    height_mm: float = 230.0,
    diameter_mm: float = 72.0,
    wall_mm: float = 2.2,
    branded: bool = False,
    brand_label: str = "SIGER",
) -> dict[str, Any]:
    """Generate a guaranteed non-self-intersecting hollow bottle half-profile on Front Plane (XY, axis +Y).

    Design highlight:
    - Lower base & belly: smooth G2 spline with recessed punt base (anti-rocking foot ring).
    - Mid-body label zone: true analytical cylindrical segment (constant r_label) smoothly framed by
      upper/lower spline curves so SOLIDWORKS `feature_deform(kind="wrap", type="emboss")` works
      analytically without b-spline wrap failures!
    - Upper shoulder: smooth S-curve spline into neck finish + tamper collar + separate ribbed cap.
    """
    H = max(120.0, min(420.0, float(height_mm)))
    R_max = max(24.0, min(90.0, float(diameter_mm) / 2.0))
    wall = max(1.6, min(3.5, float(wall_mm)))

    r_foot = R_max * 0.84
    r_belly_low = R_max * 1.00
    r_label = R_max * (0.93 if branded else 0.95)
    r_shoulder_mid = R_max * 0.98
    r_neck = max(12.0, min(20.0, R_max * 0.42))
    r_lip = r_neck + 1.8

    y_punt = H * 0.022
    y_foot = 0.0
    y_belly_low = H * 0.16
    y_label_bot = H * 0.28
    y_label_top = H * 0.60
    y_shoulder_start = H * 0.66
    y_shoulder_inflect = H * 0.76
    y_neck_bot = H * 0.855
    y_neck_top = H * 0.925
    y_cap_top = H

    # Lower outer spline: from foot edge -> lower belly bulge -> smooth entry into label panel
    lower_outer_spline = [
        [_r(r_foot), _r(y_foot)],
        [_r(R_max * 0.96), _r(H * 0.045)],
        [_r(r_belly_low), _r(y_belly_low)],
        [_r(R_max * 0.975), _r(H * 0.225)],
        [_r(r_label), _r(y_label_bot)],
    ]
    # Analytical cylindrical label panel (exact vertical line so Wrap Emboss/Deboss works reliably!)
    label_panel_line = {
        "from": [_r(r_label), _r(y_label_bot)],
        "to": [_r(r_label), _r(y_label_top)],
    }
    # Upper outer S-curve spline: label top -> shoulder dome -> smooth tangent into neck base
    upper_outer_spline = [
        [_r(r_label), _r(y_label_top)],
        [_r(r_shoulder_mid), _r(y_shoulder_start)],
        [_r(R_max * 0.84), _r(y_shoulder_inflect)],
        [_r(R_max * 0.58), _r(H * 0.815)],
        [_r(r_neck), _r(y_neck_bot)],
    ]
    # Neck + mouth rim polyline (outer neck -> rim top -> inner neck)
    neck_rim_polyline = [
        [_r(r_neck), _r(y_neck_bot)],
        [_r(r_neck), _r(y_neck_top - 2.0)],
        [_r(r_lip), _r(y_neck_top - 1.2)],
        [_r(r_lip), _r(y_neck_top)],
        [_r(r_neck - wall), _r(y_neck_top)],
        [_r(r_neck - wall), _r(y_neck_bot - 1.0)],
    ]
    # Inner hollow wall spline (strictly offset inward by `wall`, zero crossings!)
    inner_wall_spline = [
        [_r(r_neck - wall), _r(y_neck_bot - 1.0)],
        [_r(R_max * 0.58 - wall), _r(H * 0.805)],
        [_r(R_max * 0.84 - wall), _r(y_shoulder_inflect - 1.2)],
        [_r(r_shoulder_mid - wall), _r(y_shoulder_start)],
        [_r(r_label - wall), _r(y_label_top)],
        [_r(r_label - wall), _r(y_label_bot)],
        [_r(r_belly_low - wall), _r(y_belly_low)],
        [_r(r_foot - wall), _r(y_punt + wall + 2.5)],
        [0.0, _r(y_punt + wall + 1.0)],
    ]
    # Bottom axis + punt curve closing exact loop back to lower_outer_spline[0]
    bottom_axis_line = {"from": [0.0, _r(y_punt + wall + 1.0)], "to": [0.0, _r(y_punt)]}
    bottom_punt_spline = [
        [0.0, _r(y_punt)],
        [_r(r_foot * 0.45), _r(y_punt * 0.85)],
        [_r(r_foot * 0.78), _r(y_punt * 0.25)],
        [_r(r_foot), _r(y_foot)],
    ]

    # Separate body specs (merge=false)
    collar_spec = {
        "y_bottom_mm": _r(y_neck_bot + 1.5),
        "y_top_mm": _r(y_neck_bot + 6.5),
        "inner_r_mm": _r(r_neck + 0.15),
        "outer_r_mm": _r(r_neck + 3.2),
    }
    cap_spec = {
        "y_bottom_mm": _r(y_neck_bot + 7.0),
        "y_top_mm": _r(y_cap_top),
        "outer_r_mm": _r(r_neck + 3.4),
        "inner_r_mm": _r(r_neck + 0.25),
        "rib_count": 24,
    }
    wrap_spec = {
        "brand_label": brand_label,
        "tangent_plane_base": "front",
        "tangent_plane_offset_mm": _r(r_label + 2.0),
        "text_at_xy_mm": [_r(-len(brand_label) * 3.8), _r((y_label_bot + y_label_top) / 2.0 - 4.5)],
        "text_height_mm": 9.0,
        "target_face_hint": f"Permukaan silinder panel label pada radius r={_r(r_label)} mm, Y={_r(y_label_bot)}..{_r(y_label_top)} mm",
        "wrap_type": "emboss",
        "wrap_depth_mm": 0.65,
    }

    palette = (
        [
            {"target": "Body_Botol", "color_rgb": [205, 232, 248], "transparency": 0.58, "finish_note": "PET/Kaca premium jernih kebiruan"},
            {"target": "Neck_Collar", "color_rgb": [20, 72, 168], "transparency": 0.0, "finish_note": "Ring pengaman biru brand"},
            {"target": "Tutup_Botol", "color_rgb": [18, 66, 158], "transparency": 0.0, "finish_note": "Tutup ulir ber-rib matte/satin"},
        ]
        if branded
        else [
            {"target": "Body_Botol", "color_rgb": [42, 62, 78], "transparency": 0.0, "finish_note": "Matte slate modern insulated/frosted"},
            {"target": "Neck_Collar", "color_rgb": [195, 202, 210], "transparency": 0.0, "finish_note": "Brushed stainless steel accent ring"},
            {"target": "Tutup_Botol", "color_rgb": [28, 32, 36], "transparency": 0.0, "finish_note": "Matte charcoal minimalist cap"},
        ]
    )

    return {
        "sub_archetype": "branded_bottle" if branded else "modern_bottle",
        "overall_dimensions_mm": {"length": _r(diameter_mm), "width": _r(diameter_mm), "height": _r(H)},
        "centerline": {"from": [0.0, 0.0], "to": [0.0, _r(H + 10.0)]},
        "revolve_entities": [
            {"kind": "centerline", "from": [0.0, 0.0], "to": [0.0, _r(H + 10.0)]},
            {"kind": "spline", "points": lower_outer_spline},
            {"kind": "line", **label_panel_line},
            {"kind": "spline", "points": upper_outer_spline},
            {"kind": "polyline", "points": neck_rim_polyline},
            {"kind": "spline", "points": inner_wall_spline},
            {"kind": "line", **bottom_axis_line},
            {"kind": "spline", "points": bottom_punt_spline},
        ],
        "neck_collar": collar_spec,
        "cap": cap_spec,
        "brand_wrap": wrap_spec if branded else None,
        "appearance_palette": palette,
    }


def generate_ergonomic_mouse_loft_guide(
    *,
    length_mm: float = 114.0,
    width_mm: float = 64.0,
    height_mm: float = 38.0,
) -> dict[str, Any]:
    """Generate 4 aligned closed-spline cross-sections along +X for a smooth anti-twist SOLIDWORKS loft.

    Plane convention:
    - Base sketch on `Right Plane` (YZ, normal +X; sketch x = -model Z, sketch y = +model Y).
    - Offset `ref_plane`s from `right` at x_stations = [0, 32, 68, 104] mm (scaled to length_mm).
    - Every closed spline has 8 points in IDENTICAL clockwise order starting at the top ridge
      (0, top_y) so SOLIDWORKS loft connectors align cleanly with zero twist!
    """
    L = max(85.0, min(140.0, float(length_mm)))
    W = max(50.0, min(80.0, float(width_mm)))
    H = max(26.0, min(48.0, float(height_mm)))

    # 4 longitudinal stations along +X: front nose, click deck, palm hump (58% L), rear tail
    station_specs = [
        # (name, x_frac, half_w_left_frac, half_w_right_frac, top_h_frac, side_shoulder_h_frac, bottom_r_frac)
        ("S1_FrontNose", 0.00, 0.34, 0.34, 0.38, 0.22, 0.26),
        ("S2_ClickDeck", 0.28, 0.45, 0.46, 0.78, 0.50, 0.38),
        ("S3_PalmHump", 0.60, 0.48, 0.52, 1.00, 0.64, 0.41),  # subtle ergonomic asymmetry
        ("S4_RearTail", 0.92, 0.34, 0.34, 0.46, 0.28, 0.25),
    ]

    stations: list[dict[str, Any]] = []
    for label, xf, wl_f, wr_f, th_f, sh_f, br_f in station_specs:
        x_mm = _r(L * xf)
        wl = W * wl_f
        wr = W * wr_f
        top_y = H * th_f
        sh_y = H * sh_f
        bot_w_l = W * br_f
        bot_w_r = W * br_f
        # 8-point closed spline in Right-Plane sketch coordinates [u, v] (u = width axis, v = +Y height):
        # Strictly clockwise starting from top center (0, top_y)
        pts = [
            [0.0, _r(top_y)],
            [_r(wr * 0.66), _r(top_y * 0.89)],
            [_r(wr), _r(sh_y)],
            [_r(bot_w_r), 2.0],
            [0.0, 0.0],
            [_r(-bot_w_l), 2.0],
            [_r(-wl), _r(sh_y)],
            [_r(-wl * 0.66), _r(top_y * 0.89)],
        ]
        stations.append({
            "label": label,
            "offset_from_right_mm": x_mm,
            "plane_ref": {"name": "right"} if x_mm == 0 else None,
            "sketch_entity": {"kind": "spline", "closed": True, "points": pts},
        })

    scroll_x = _r(L * 0.22)
    scroll_y = _r(H * 0.60)
    return {
        "sub_archetype": "ergonomic_mouse",
        "overall_dimensions_mm": {"length": _r(L), "width": _r(W), "height": _r(H)},
        "loft_stations": stations,
        "loft_params": {"startTangency": "normal", "endTangency": "normal", "tangentScale": 0.75},
        "functional_details": {
            "wheel_slot": {
                "center_x_mm": scroll_x,
                "length_x_mm": 22.0,
                "width_z_mm": 8.5,
                "cut_from_top_plane_y_mm": _r(H + 6.0),
                "cut_depth_mm": _r(H * 0.45),
            },
            "button_split_groove": {
                "from_x_mm": -2.0,
                "to_x_mm": _r(L * 0.42),
                "width_z_mm": 1.2,
                "depth_from_top_mm": 2.2,
            },
            "scroll_wheel_body": {
                "merge": False,
                "center_xyz_mm": [scroll_x, scroll_y, 0.0],
                "diameter_mm": 19.0,
                "thickness_z_mm": 6.4,
            },
            "dpi_button_body": {
                "merge": False,
                "center_x_mm": _r(L * 0.36),
                "length_mm": 7.5,
                "width_mm": 4.2,
                "height_mm": 2.0,
            },
            "bottom_fillet_mm": 2.5,
        },
        "appearance_palette": [
            {"target": "Bodi_Mouse", "color_rgb": [42, 46, 52], "transparency": 0.0, "finish_note": "Matte charcoal ergonomic shell"},
            {"target": "Scroll_Wheel", "color_rgb": [20, 22, 26], "transparency": 0.0, "finish_note": "Rubberized dark grip wheel"},
            {"target": "Tombol_DPI", "color_rgb": [176, 184, 192], "transparency": 0.0, "finish_note": "Brushed metallic accent"},
        ],
    }


def generate_vessel_revolve_guide(
    *,
    kind: str = "bowl",
    rim_diameter_mm: float | None = None,
    height_mm: float | None = None,
    wall_mm: float = 3.2,
) -> dict[str, Any]:
    """Generate a guaranteed smooth, non-axis-crossing hollow revolve recipe for bowls, cups, mugs, and vases.

    Geometry guarantee:
    - Uses OPEN outer `spline` + rounded 3-point lip `arc` + OPEN inner `spline` + vertical axis `line` on x=0
      + 1 `centerline` (NEVER a single `closed:true` periodic spline touching x=0, which overshoots x<0!).
    - Every spline point stays strictly at x >= 0 and inner wall stays strictly inside outer wall by >= wall_mm.
    - Contrasting `Alas_Cincin` (`merge: false`) seats flush into the vessel underside with zero floating gap.
    """
    is_bowl = kind == "bowl"
    D = float(rim_diameter_mm) if rim_diameter_mm is not None else (180.0 if is_bowl else 84.0)
    H = float(height_mm) if height_mm is not None else (75.0 if is_bowl else 104.0)
    R = max(25.0, min(140.0, D / 2.0))
    H = max(35.0, min(260.0, H))
    wall = max(2.2, min(5.0, float(wall_mm)))
    lip_r = round(wall / 2.0, 2)

    if is_bowl:
        y_base_out = 5.0
        y_base_in = _r(y_base_out + max(4.5, wall + 1.5))
        y_lip_center = _r(H - lip_r)
        outer_spline = [
            [0.0, _r(y_base_out)],
            [_r(R * 0.24), _r(y_base_out)],
            [_r(R * 0.46), _r(y_base_out + 0.6)],
            [_r(R * 0.62), _r(y_base_out + (H - y_base_out) * 0.09)],
            [_r(R * 0.77), _r(y_base_out + (H - y_base_out) * 0.24)],
            [_r(R * 0.88), _r(y_base_out + (H - y_base_out) * 0.46)],
            [_r(R * 0.955), _r(y_base_out + (H - y_base_out) * 0.70)],
            [_r(R * 0.992), _r(y_base_out + (H - y_base_out) * 0.88)],
            [_r(R), y_lip_center],
        ]
        lip_arc = {
            "kind": "arc",
            "start": [_r(R), y_lip_center],
            "mid": [_r(R - lip_r), _r(H)],
            "end": [_r(R - wall), y_lip_center],
        }
        inner_spline = [
            [_r(R - wall), y_lip_center],
            [_r(R * 0.992 - wall), _r(y_base_out + (H - y_base_out) * 0.87)],
            [_r(R * 0.955 - wall), _r(y_base_out + (H - y_base_out) * 0.69)],
            [_r(R * 0.88 - wall), _r(y_base_out + (H - y_base_out) * 0.47)],
            [_r(R * 0.77 - wall), _r(y_base_out + (H - y_base_out) * 0.27)],
            [_r(R * 0.62 - wall), _r(y_base_in + (H - y_base_in) * 0.11)],
            [_r(R * 0.42), _r(y_base_in + 1.8)],
            [_r(R * 0.20), _r(y_base_in + 0.3)],
            [0.0, y_base_in],
        ]
        foot_r_in = _r(R * 0.38)
        foot_r_out = _r(R * 0.48)
        foot_y_top = _r(y_base_out + 1.2)
        foot_entities = [
            {"kind": "centerline", "from": [0.0, -2.0], "to": [0.0, _r(foot_y_top + 4.0)]},
            {"kind": "polyline", "closed": True, "points": [
                [foot_r_in, 0.0],
                [foot_r_out, 0.0],
                [foot_r_out, foot_y_top],
                [foot_r_in, foot_y_top],
            ]},
        ]
        palette = [
            {"target": "Badan_Mangkok", "color_rgb": [235, 224, 201], "transparency": 0.0, "finish_note": "Keramik glasir krem hangat satin"},
            {"target": "Alas_Cincin", "color_rgb": [82, 66, 52], "transparency": 0.0, "finish_note": "Cincin alas antiselip cokelat gelap matte"},
        ]
        body_name = "Badan_Mangkok"
    else:
        y_base_out = 4.0
        y_base_in = _r(y_base_out + max(4.5, wall + 1.5))
        y_lip_center = _r(H - lip_r)
        r_bot = R * 0.76
        outer_spline = [
            [0.0, _r(y_base_out)],
            [_r(r_bot * 0.62), _r(y_base_out)],
            [_r(r_bot), _r(y_base_out + 1.0)],
            [_r(R * 0.85), _r(y_base_out + (H - y_base_out) * 0.18)],
            [_r(R * 0.91), _r(y_base_out + (H - y_base_out) * 0.45)],
            [_r(R * 0.96), _r(y_base_out + (H - y_base_out) * 0.74)],
            [_r(R), y_lip_center],
        ]
        lip_arc = {
            "kind": "arc",
            "start": [_r(R), y_lip_center],
            "mid": [_r(R - lip_r), _r(H)],
            "end": [_r(R - wall), y_lip_center],
        }
        inner_spline = [
            [_r(R - wall), y_lip_center],
            [_r(R * 0.96 - wall), _r(y_base_out + (H - y_base_out) * 0.74)],
            [_r(R * 0.91 - wall), _r(y_base_out + (H - y_base_out) * 0.45)],
            [_r(R * 0.85 - wall), _r(y_base_out + (H - y_base_out) * 0.19)],
            [_r(r_bot - wall), _r(y_base_in + 2.0)],
            [_r(r_bot * 0.45), _r(y_base_in + 0.3)],
            [0.0, y_base_in],
        ]
        foot_r_in = _r(r_bot * 0.72)
        foot_r_out = _r(r_bot * 0.96)
        foot_y_top = _r(y_base_out + 1.2)
        foot_entities = [
            {"kind": "centerline", "from": [0.0, -2.0], "to": [0.0, _r(foot_y_top + 4.0)]},
            {"kind": "polyline", "closed": True, "points": [
                [foot_r_in, 0.0],
                [foot_r_out, 0.0],
                [foot_r_out, foot_y_top],
                [foot_r_in, foot_y_top],
            ]},
        ]
        palette = [
            {"target": "Badan_Wadah", "color_rgb": [230, 234, 238], "transparency": 0.0, "finish_note": "Keramik/porselen putih satin"},
            {"target": "Alas_Cincin", "color_rgb": [76, 82, 90], "transparency": 0.0, "finish_note": "Alas silikon/matte abu gelap"},
        ]
        body_name = "Badan_Wadah"

    revolve_entities = [
        {"kind": "centerline", "from": [0.0, -2.0], "to": [0.0, _r(H + 8.0)]},
        {"kind": "spline", "points": outer_spline},
        lip_arc,
        {"kind": "spline", "points": inner_spline},
        {"kind": "line", "from": [0.0, y_base_in], "to": [0.0, _r(y_base_out)]},
    ]

    return {
        "sub_archetype": "bowl_vessel" if is_bowl else "cup_vase_vessel",
        "body_name": body_name,
        "overall_dimensions_mm": {"length": _r(R * 2.0), "width": _r(R * 2.0), "height": _r(H)},
        "revolve_entities": revolve_entities,
        "foot_ring_entities": foot_entities,
        "foot_ring_spec": {
            "inner_r_mm": foot_r_in,
            "outer_r_mm": foot_r_out,
            "height_mm": foot_y_top,
        },
        "appearance_palette": palette,
    }


def build_organic_craft_guidance(prompt: str) -> str:
    """Return concrete, parametric curve/loft coordinates & build recipe for detected Text-to-3D archetypes."""
    sub = detect_organic_sub_archetype(prompt)
    if sub in {"modern_bottle", "branded_bottle"}:
        branded = sub == "branded_bottle"
        brand_label = extract_brand_label(prompt)
        guide = generate_bottle_revolve_guide(branded=branded, brand_label=brand_label)
        brand_block = ""
        if branded and guide["brand_wrap"]:
            ws = guide["brand_wrap"]
            brand_block = (
                f"\n- **DETAIL BRANDING WAJIB (`{ws['brand_label']}`):**\n"
                f"  1. Karena zona panel label pada profil revolve di atas adalah **silinder analitik sejati** "
                f"(`r={guide['revolve_entities'][2]['from'][0]} mm`, `Y={guide['revolve_entities'][2]['from'][1]}..{guide['revolve_entities'][2]['to'][1]} mm`), "
                f"buat `ref_plane` (`kind='offset'`, `base={{'name':'front'}}`, `offsetMm={ws['tangent_plane_offset_mm']}`), "
                f"gambar `sketch_add` dengan `{{\"kind\":\"text\",\"text\":\"{ws['brand_label']}\",\"at\":{ws['text_at_xy_mm']},\"heightMm\":{ws['text_height_mm']}}}` "
                f"(atau emblem bingkai tertutup), lalu panggil `feature_deform(kind='wrap', type='emboss', depthMm={ws['wrap_depth_mm']}, faces=[<ID face silinder panel label dari face_list>])`!\n"
                f"  2. Jika wrap teks mengalami kendala font, gunakan kontur bingkai logo/pita brand tertutup pada `feature_deform(kind='wrap')` atau `feature_split_line` pada zona label agar identitas brand tetap tampak menonjol."
            )
        return (
            f"\nRESEP KURVA PARAMETRIK INDUSTRIAL DESIGN ({'BOTOL BRAND KOMERSIAL' if branded else 'BOTOL MODERN'} — GUNAKAN LANGSUNG SEBAGAI REFERENSI KOORDINAT MULUS):\n"
            f"- **Tahap 1 — Bodi Botol Berongga 1-Fitur (`feature_revolve` pada `Front Plane`):**\n"
            f"  Gunakan kombinasi `spline` + segmen panel label silindris berikut (dijamin tertutup, berongga tebal 2.2 mm, bebas *self-intersection*, bahu & alas mulus tanpa chamfer patah):\n"
            f"  `entities = {json.dumps(guide['revolve_entities'], separators=(',', ':'))}`\n"
            f"- **Tahap 2 — Neck Collar (`merge: false`) & Tutup Ulir Ber-Rib (`merge: false` + `feature_pattern_circular`):**\n"
            f"  Neck collar: `Y={guide['neck_collar']['y_bottom_mm']}..{guide['neck_collar']['y_top_mm']} mm`, `r={guide['neck_collar']['inner_r_mm']}..{guide['neck_collar']['outer_r_mm']} mm`.\n"
            f"  Tutup botol: `Y={guide['cap']['y_bottom_mm']}..{guide['cap']['y_top_mm']} mm`, `r_luar={guide['cap']['outer_r_mm']} mm`, tambah fillet puncak `R2.0` + 1 alur grip vertikal (`cut_extrude`) + `feature_pattern_circular(count={guide['cap']['rib_count']})`."
            f"{brand_block}\n"
            f"- **Tahap Akhir — Warna & Material Visual (`appearance_set` per body dari `body_list`):**\n"
            f"  Palet: `{json.dumps(guide['appearance_palette'], ensure_ascii=False, separators=(',', ':'))}`\n"
            f"  Ambil `view_screenshot` pada `view='front'` DAN `view='iso'` untuk pemeriksaan siluet."
        )

    if sub == "ergonomic_mouse":
        guide = generate_ergonomic_mouse_loft_guide()
        stations_compact = [
            {
                "label": s["label"],
                "offset_from_right_mm": s["offset_from_right_mm"],
                "entity": s["sketch_entity"],
            }
            for s in guide["loft_stations"]
        ]
        return (
            "\nRESEP KURVA PARAMETRIK INDUSTRIAL DESIGN (MOUSE ERGONOMIS — MULTI-SECTION CLOSED SPLINE LOFT):\n"
            "- **Tahap 1 — Bodi Utama Ergonomis dalam 1 `cad_batch_execute` (`feature_loft` 4 Penampang Selaras):**\n"
            "  Gambar 4 sketsa `spline` tertutup (`closed: true`) pada `Right Plane` (`offset=0`) dan 3 `ref_plane` offset dari `right` "
            "(`$plane_1`, `$plane_2`, `$plane_3`), lalu panggil `feature_loft(profiles=[{'name':'$sketch_1'},{'name':'$sketch_2'},{'name':'$sketch_3'},{'name':'$sketch_4'}], "
            "startTangency='normal', endTangency='normal', tangentScale=0.75)`.\n"
            f"  Koordinat 4 penampang (urutan searah jarum jam dari punggung atas — anti-twist):\n"
            f"  `stations = {json.dumps(stations_compact, separators=(',', ':'))}`\n"
            "- **Tahap 2 — Potongan Fungsional:**\n"
            f"  Buat `ref_plane` di atas puncak (`base={{'name':'top'}}`, `offsetMm={guide['functional_details']['wheel_slot']['cut_from_top_plane_y_mm']}`): "
            f"potong slot roda gulir (`center_x={guide['functional_details']['wheel_slot']['center_x_mm']}`, `22 × 8.5 mm`, dalam `{guide['functional_details']['wheel_slot']['cut_depth_mm']} mm`) "
            f"dan celah pemisah tombol kiri-kanan (`lebar 1.2 mm` dari moncong ke `X={guide['functional_details']['button_split_groove']['to_x_mm']} mm`).\n"
            "- **Tahap 3 — Komponen Multi-Body (`merge: false`):**\n"
            f"  Buat roda gulir di dalam slot (`merge: false`, `center={guide['functional_details']['scroll_wheel_body']['center_xyz_mm']}`, `Ø19 mm`, tebal `6.4 mm`, `mid_plane`) + tombol DPI di belakang slot + cekungan sensor optik di alas.\n"
            "- **Tahap 4 — Finishing & Warna:**\n"
            f"  `feature_fillet` keliling alas (`R2.5 mm`) & tepi slot (`R1.0 mm`), lalu `body_list` + `appearance_set` per body: "
            f"`{json.dumps(guide['appearance_palette'], ensure_ascii=False, separators=(',', ':'))}`.\n"
            "  Ambil `view_screenshot` pada `view='right'` DAN `view='iso'` untuk pemeriksaan kontur punuk ergonomis."
        )

    if sub in {"bowl_vessel", "cup_vase_vessel"}:
        is_bowl = sub == "bowl_vessel"
        guide = generate_vessel_revolve_guide(kind="bowl" if is_bowl else "cup_vase")
        mug_note = (
            "\n- **Pegangan C-Handle (Khusus Mug/Cangkir/Teko):** tambahkan `feature_sweep` penampang elips/lingkaran "
            "mengikuti path `spline` halus menempel di sisi luar badan wadah (pastikan kedua ujung masuk ke dinding)."
            if (not is_bowl and re.search(r"\b(mug|cangkir|teko|pitcher|ceret)\b", prompt, re.I))
            else ""
        )
        return (
            f"\nRESEP KURVA PARAMETRIK INDUSTRIAL DESIGN ({'MANGKOK / BOWL KERAMIK HALUS' if is_bowl else 'GELAS / MUG / VAS HALUS'} — LANGSUNG MULUS DI PERCOBAAN PERTAMA):\n"
            f"- **ATURAN WAJIB ANTI-BERUNDAK:** DILARANG keras memakai `polyline` lurus banyak titik untuk dinding melengkung, "
            f"dan DILARANG memakai 1 `spline` `closed:true` yang menyentuh x=0. Gunakan `spline` terbuka luar + `arc` bibir bulat + `spline` terbuka dalam + `line` vertikal di x=0 + 1 `centerline`.\n"
            f"- **Tahap 1 & 2 (GABUNG DALAM 1 `cad_batch_execute`!):**\n"
            f"  1. `{guide['body_name']}` (`feature_revolve`, `angleDeg: 360`, `merge: true`, **hilangkan argumen `axis`** agar otomatis memakai centerline tunggal!):\n"
            f"     `entities = {json.dumps(guide['revolve_entities'], separators=(',', ':'))}`\n"
            f"  2. `Alas_Cincin` (`feature_revolve`, `angleDeg: 360`, `merge: false`, menempel presisi di bawah dasar tanpa celah melayang):\n"
            f"     `entities = {json.dumps(guide['foot_ring_entities'], separators=(',', ':'))}`\n"
            f"  3. Akhiri Batch 1 dengan `edge_list` (untuk tepi luar alas) dan `body_list`.\n"
            f"{mug_note}"
            f"- **Tahap 3 (GABUNG DALAM 1 `cad_batch_execute` FINISHING & VERIFIKASI):**\n"
            f"  `feature_fillet` (`R1.2 mm` pada tepi bawah `Alas_Cincin`) + `appearance_set` untuk SEMUA body sesuai palet "
            f"`{json.dumps(guide['appearance_palette'], ensure_ascii=False, separators=(',', ':'))}` "
            f"+ `doc_cleanup` + `doc_rebuild` + `model_info` + `feature_list` + `view_screenshot` (`view='front'` dan `view='iso'`)."
        )

    return ""
