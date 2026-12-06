"""Deterministic Parametric Geometry & Trigonometry Macros for S.I.G.E.R. CAD v5.0.

Eliminates LLM coordinate/arithmetic hallucinations by computing exact tangent arcs,
inward spline wall offsets, watertight shaft polygons, phase-aligned loft stations,
and 3D bolt-circle coordinates in pure Python before emitting SOLIDWORKS MCP steps.
"""
from __future__ import annotations

import copy
import math
from typing import Any


def _pt2(pt: Any) -> tuple[float, float]:
    if isinstance(pt, dict):
        return (round(float(pt.get("x", pt.get("r", 0.0))), 4), round(float(pt.get("y", 0.0)), 4))
    return (round(float(pt[0]), 4), round(float(pt[1]), 4))


def _pt3(pt: Any) -> list[float]:
    if isinstance(pt, dict):
        return [round(float(pt.get("x", 0.0)), 4), round(float(pt.get("y", 0.0)), 4), round(float(pt.get("z", 0.0)), 4)]
    return [round(float(pt[0]), 4), round(float(pt[1]), 4), round(float(pt[2]), 4)]


def compute_inward_meridian_offset(
    outer_pts: list[tuple[float, float]],
    wall_mm: float,
    floor_thickness_mm: float | None = None,
) -> list[tuple[float, float]]:
    """Compute a smooth, non-self-intersecting inner meridian curve for `r >= 0` revolve vessels.

    Given `outer_pts` ordered from bottom `(r_0 >= 0, y_0)` up to rim `(r_last > wall_mm, y_last)`:
    - Computes averaged unit normals pointing toward the interior (`-r`, `+y` for bowls/cups).
    - Guarantees monotonic-safe `r_in >= 0` and `y_in >= y_0 + floor_thickness_mm`.
    - Returns points ordered from inner rim `(r_in_top, y_last)` down to `(0.0, y_floor_in)`.
    """
    n = len(outer_pts)
    floor_t = float(floor_thickness_mm if floor_thickness_mm is not None else wall_mm)
    y_base = outer_pts[0][1]
    y_floor_in = round(y_base + floor_t, 4)

    normals: list[tuple[float, float]] = []
    for i in range(n):
        p_prev = outer_pts[max(0, i - 1)]
        p_next = outer_pts[min(n - 1, i + 1)]
        dr = p_next[0] - p_prev[0]
        dy = p_next[1] - p_prev[1]
        seg_len = math.hypot(dr, dy)
        if seg_len < 1e-6:
            normals.append((-1.0, 0.0))
        else:
            # Tangent goes bottom -> top; inward normal to the left of tangent is (-dy, +dr)
            normals.append((-dy / seg_len, dr / seg_len))

    inner_bottom_to_top: list[tuple[float, float]] = []
    for i, (r_out, y_out) in enumerate(outer_pts):
        if i == 0 and r_out <= wall_mm * 1.25:
            inner_bottom_to_top.append((0.0, y_floor_in))
            continue
        if i == n - 1:
            r_in = max(0.5, round(r_out - wall_mm, 4))
            inner_bottom_to_top.append((r_in, round(y_out, 4)))
            continue
        nr, ny = normals[i]
        r_cand = round(r_out + nr * wall_mm, 4)
        y_cand = round(max(y_floor_in, y_out + ny * wall_mm), 4)
        if r_cand <= 0.4:
            r_cand = 0.0
        inner_bottom_to_top.append((r_cand, y_cand))

    # Ensure first bottom point lands cleanly on the revolve axis x=0
    if inner_bottom_to_top[0][0] > 0.0:
        inner_bottom_to_top.insert(0, (0.0, y_floor_in))
    else:
        inner_bottom_to_top[0] = (0.0, max(y_floor_in, inner_bottom_to_top[0][1]))

    # Deduplicate near-coincident consecutive points to prevent spline kinks
    deduped: list[tuple[float, float]] = []
    for pt in inner_bottom_to_top:
        if not deduped or math.hypot(pt[0] - deduped[-1][0], pt[1] - deduped[-1][1]) >= 0.6:
            deduped.append(pt)
    if len(deduped) < 3 and len(inner_bottom_to_top) >= 2:
        p0, p1 = inner_bottom_to_top[0], inner_bottom_to_top[-1]
        mid = (round((p0[0] + p1[0]) * 0.5, 4), round((p0[1] + p1[1]) * 0.5, 4))
        deduped = [p0, mid, p1]

    return list(reversed(deduped))


def _interp_meridian_radius(outer_pts: list[tuple[float, float]], y_target: float) -> float:
    """Linearly interpolate radius `r(y)` along a bottom-to-top meridian polyline."""
    if not outer_pts:
        return 20.0
    if y_target <= outer_pts[0][1]:
        return outer_pts[0][0]
    for i in range(len(outer_pts) - 1):
        r0, y0 = outer_pts[i]
        r1, y1 = outer_pts[i + 1]
        if y0 <= y_target <= y1 or y1 <= y_target <= y0:
            dy = y1 - y0
            if abs(dy) < 1e-6:
                return max(r0, r1)
            t = max(0.0, min(1.0, (y_target - y0) / dy))
            return r0 + t * (r1 - r0)
    return outer_pts[-1][0]


def _apply_meridian_surface_features(
    outer_pts: list[tuple[float, float]],
    params: dict[str, Any],
    wall_mm: float,
) -> list[tuple[float, float]]:
    """Inject smooth circumferential `rib_grooves` and/or `recessed_label_band` into vessel meridian points."""
    ribs_raw = params.get("rib_grooves")
    band_raw = params.get("recessed_label_band")
    if not ribs_raw and not band_raw:
        return outer_pts

    rib_specs = [r for r in (ribs_raw if isinstance(ribs_raw, list) else [ribs_raw]) if isinstance(r, dict)]
    band_spec = band_raw if isinstance(band_raw, dict) else None
    y_min = outer_pts[0][1]
    y_max = outer_pts[-1][1]

    # Collect special Y sample elevations from ribs and label band
    extra_ys: list[float] = []
    for rb in rib_specs:
        cnt = max(1, min(12, int(rb.get("count", 4))))
        sy = max(y_min + 6.0, float(rb.get("start_y_mm", y_min + (y_max - y_min) * 0.45)))
        ey = min(y_max - 12.0, float(rb.get("end_y_mm", y_min + (y_max - y_min) * 0.80)))
        if ey <= sy + 4.0:
            continue
        pitch = (ey - sy) / cnt
        half_w = min(pitch * 0.38, max(2.0, float(rb.get("width_mm", pitch * 0.55)) * 0.5))
        for k in range(cnt):
            yc = sy + (k + 0.5) * pitch
            extra_ys.extend([round(yc - half_w, 3), round(yc, 3), round(yc + half_w, 3)])

    if band_spec:
        by1 = max(y_min + 4.0, float(band_spec.get("start_y_mm", y_min + (y_max - y_min) * 0.25)))
        by2 = min(y_max - 8.0, float(band_spec.get("end_y_mm", y_min + (y_max - y_min) * 0.48)))
        if by2 > by1 + 8.0:
            ramp = min(5.0, (by2 - by1) * 0.15)
            extra_ys.extend(
                [
                    round(by1 - ramp, 3),
                    round(by1, 3),
                    round(0.5 * (by1 + by2), 3),
                    round(by2, 3),
                    round(by2 + ramp, 3),
                ]
            )

    if not extra_ys:
        return outer_pts

    # Merge original Ys (excluding duplicate/too-close heights inside active bands) with extra_ys
    base_ys = sorted({round(y, 3) for _, y in outer_pts} | set(extra_ys))
    merged_ys: list[float] = []
    for yv in base_ys:
        if not merged_ys or abs(yv - merged_ys[-1]) >= 1.8:
            merged_ys.append(yv)
    if abs(merged_ys[-1] - y_max) > 0.2:
        merged_ys[-1] = round(y_max, 4)

    modulated: list[tuple[float, float]] = []
    for yv in merged_ys:
        r_val = _interp_meridian_radius(outer_pts, yv)
        delta = 0.0
        for rb in rib_specs:
            cnt = max(1, min(12, int(rb.get("count", 4))))
            sy = max(y_min + 6.0, float(rb.get("start_y_mm", y_min + (y_max - y_min) * 0.45)))
            ey = min(y_max - 12.0, float(rb.get("end_y_mm", y_min + (y_max - y_min) * 0.80)))
            if ey <= sy + 4.0 or yv < sy or yv > ey:
                continue
            depth = min(max(0.6, float(rb.get("depth_mm", 3.0))), max(0.8, r_val * 0.14))
            pitch = (ey - sy) / cnt
            half_w = min(pitch * 0.38, max(2.0, float(rb.get("width_mm", pitch * 0.55)) * 0.5))
            for k in range(cnt):
                yc = sy + (k + 0.5) * pitch
                dist = abs(yv - yc)
                if dist < half_w:
                    # Smooth raised-cosine groove profile
                    delta -= depth * 0.5 * (1.0 + math.cos(math.pi * dist / half_w))
        if band_spec:
            by1 = max(y_min + 4.0, float(band_spec.get("start_y_mm", y_min + (y_max - y_min) * 0.25)))
            by2 = min(y_max - 8.0, float(band_spec.get("end_y_mm", y_min + (y_max - y_min) * 0.48)))
            bdepth = min(max(0.5, float(band_spec.get("depth_mm", 2.0))), max(0.8, r_val * 0.10))
            ramp = min(5.0, max(2.0, (by2 - by1) * 0.15))
            if by1 <= yv <= by2:
                delta -= bdepth
            elif by1 - ramp < yv < by1:
                t = (yv - (by1 - ramp)) / ramp
                delta -= bdepth * 0.5 * (1.0 - math.cos(math.pi * t))
            elif by2 < yv < by2 + ramp:
                t = (by2 + ramp - yv) / ramp
                delta -= bdepth * 0.5 * (1.0 - math.cos(math.pi * t))
        if yv <= y_min + 0.05 and outer_pts[0][0] <= 1e-3:
            modulated.append((0.0, round(yv, 4)))
        else:
            r_final = max(wall_mm + 1.5 if yv > y_min + 1.0 else 0.0, r_val + delta)
            modulated.append((round(r_final, 4), round(yv, 4)))

    return modulated


def expand_hollow_revolve_vessel(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `hollow_revolve_vessel` into exact, non-self-intersecting SOLIDWORKS MCP steps."""
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or "front").strip().lower()
    wall_mm = max(0.8, float(params.get("wall_mm", params.get("thin_wall_mm", 3.0))))
    floor_mm = float(params.get("floor_mm", wall_mm))
    rim_rounded = bool(params.get("rim_rounded", True))

    raw_pts = [_pt2(p) for p in (params.get("outer_points") or params.get("profile_points") or params.get("points") or [])]
    # Clamp all r >= 0 so nothing ever crosses the revolve centerline x=0
    outer_pts = [(max(0.0, r), y) for r, y in raw_pts]
    # Ensure bottom point starts on x=0 if it's a closed-bottom vessel
    closed_bottom = bool(params.get("closed_bottom", True))
    if closed_bottom and outer_pts[0][0] > 1e-3:
        outer_pts.insert(0, (0.0, outer_pts[0][1]))

    outer_pts = _apply_meridian_surface_features(outer_pts, params, wall_mm)
    inner_top_to_bottom = compute_inward_meridian_offset(outer_pts, wall_mm, floor_thickness_mm=floor_mm)

    r_out_top, y_top = outer_pts[-1]
    r_in_top, _ = inner_top_to_bottom[0]
    half_wall = round((r_out_top - r_in_top) * 0.5, 4)
    r_mid_top = round((r_out_top + r_in_top) * 0.5, 4)

    entities: list[dict[str, Any]] = [
        {"kind": "spline", "points": [[r, y] for r, y in outer_pts]},
    ]
    if rim_rounded and half_wall >= 0.4:
        # 3-point tangent lip semicircle from outer rim -> crest -> inner rim
        entities.append(
            {
                "kind": "arc",
                "start": [r_out_top, y_top],
                "mid": [r_mid_top, round(y_top + half_wall, 4)],
                "end": [r_in_top, y_top],
            }
        )
    else:
        entities.append({"kind": "line", "from": [r_out_top, y_top], "to": [r_in_top, y_top]})

    entities.append({"kind": "spline", "points": [[r, y] for r, y in inner_top_to_bottom]})
    # Close inner floor to outer base right along the revolve axis x=0
    p_in_bot = inner_top_to_bottom[-1]
    p_out_bot = outer_pts[0]
    entities.append({"kind": "line", "from": [p_in_bot[0], p_in_bot[1]], "to": [p_out_bot[0], p_out_bot[1]]})

    y_min = min(y for _, y in outer_pts)
    y_max = max(y for _, y in outer_pts) + half_wall
    entities.append({"kind": "centerline", "from": [0.0, round(y_min - 5.0, 2)], "to": [0.0, round(y_max + 8.0, 2)]})

    revolve_args: dict[str, Any] = {"angleDeg": float(params.get("angle_deg", 360.0)), "name": node_id}
    if node.get("merge") is not None:
        revolve_args["merge"] = bool(node["merge"])

    steps: list[dict[str, Any]] = [
        {"tool": "sketch_start", "args": {"on": {"name": plane}}},
        {"tool": "sketch_add", "args": {"entities": entities}},
        {"tool": "sketch_finish", "args": {}},
        {"tool": "feature_revolve", "args": revolve_args, "_records_node": node_id},
    ]

    # Optional integrated foot_ring (e.g. ceramic bowl foot ring or cup base) in the same macro if specified
    foot = params.get("foot_ring")
    if isinstance(foot, dict):
        r_in_f = max(2.0, float(foot.get("inner_radius_mm", max(12.0, outer_pts[min(1, len(outer_pts) - 1)][0] * 0.7))))
        r_out_f = max(r_in_f + 2.0, float(foot.get("outer_radius_mm", r_in_f + 6.0)))
        y_bot_f = float(foot.get("bottom_y_mm", 0.0))
        y_top_f = float(foot.get("top_y_mm", max(y_min + 2.5, y_bot_f + 6.0)))
        foot_merge = bool(foot.get("merge", False))
        foot_name = f"{node_id}_FootRing"
        steps.extend(
            [
                {"tool": "sketch_start", "args": {"on": {"name": plane}}},
                {
                    "tool": "sketch_add",
                    "args": {
                        "entities": [
                            {
                                "kind": "polyline",
                                "closed": True,
                                "points": [
                                    [round(r_in_f, 3), round(y_bot_f, 3)],
                                    [round(r_out_f, 3), round(y_bot_f, 3)],
                                    [round(r_out_f, 3), round(y_top_f, 3)],
                                    [round(r_in_f, 3), round(y_top_f, 3)],
                                ],
                            },
                            {"kind": "centerline", "from": [0.0, round(y_bot_f - 4.0, 2)], "to": [0.0, round(y_top_f + 6.0, 2)]},
                        ]
                    },
                },
                {"tool": "sketch_finish", "args": {}},
                {
                    "tool": "feature_revolve",
                    "args": {"angleDeg": 360.0, "merge": foot_merge, "name": foot_name},
                    "_aux_body_color": foot.get("color_rgb"),
                },
            ]
        )

    # Optional contrasting metallic/silicone neck accent collar ring (modern bottles/tumblers)
    collar = params.get("accent_collar")
    if isinstance(collar, dict):
        c_height = max(2.5, min(20.0, float(collar.get("height_mm", 7.0))))
        c_thick = max(0.8, min(6.0, float(collar.get("thickness_mm", 1.8))))
        c_drop = max(0.5, float(collar.get("offset_below_rim_mm", c_height + 2.0)))
        y_c_bot = max(y_min + 5.0, y_top - c_drop)
        y_c_top = min(y_top - 0.5, y_c_bot + c_height)
        if y_c_top > y_c_bot + 1.5:
            r_neck_here = max(r_out_top, _interp_meridian_radius(outer_pts, 0.5 * (y_c_bot + y_c_top)))
            r_c_in = round(max(1.0, r_neck_here + 0.15), 3)
            r_c_out = round(r_c_in + c_thick, 3)
            steps.extend(
                [
                    {"tool": "sketch_start", "args": {"on": {"name": plane}}},
                    {
                        "tool": "sketch_add",
                        "args": {
                            "entities": [
                                {
                                    "kind": "polyline",
                                    "closed": True,
                                    "points": [
                                        [r_c_in, round(y_c_bot, 3)],
                                        [r_c_out, round(y_c_bot, 3)],
                                        [r_c_out, round(y_c_top, 3)],
                                        [r_c_in, round(y_c_top, 3)],
                                    ],
                                },
                                {
                                    "kind": "centerline",
                                    "from": [0.0, round(y_c_bot - 4.0, 2)],
                                    "to": [0.0, round(y_c_top + 4.0, 2)],
                                },
                            ]
                        },
                    },
                    {"tool": "sketch_finish", "args": {}},
                    {
                        "tool": "feature_revolve",
                        "args": {"angleDeg": 360.0, "merge": False, "name": f"{node_id}_AccentCollar"},
                        "_aux_body_color": collar.get("color_rgb") or [205, 198, 182],
                    },
                ]
            )
    return steps


def expand_fitted_cap_or_lid(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `fitted_cap_or_lid` into a true hollow-skirt cap seated at `seat_y_mm` + optional carry loop."""
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or "front").strip().lower()

    seat_y = float(params.get("seat_y_mm", params.get("mount_y_mm", 0.0)))
    neck_d = float(params.get("neck_outer_diameter_mm", 0.0))
    neck_r = float(params.get("neck_outer_radius_mm", neck_d * 0.5 if neck_d > 0 else 18.0))
    clearance = max(0.15, min(1.5, float(params.get("clearance_mm", 0.35))))
    wall_t = max(1.5, min(6.0, float(params.get("wall_mm", 2.8))))
    r_in = round(neck_r + clearance, 4)

    cap_d = float(params.get("cap_outer_diameter_mm", 0.0))
    r_out = round(max(r_in + 1.6, cap_d * 0.5 if cap_d > 0 else r_in + wall_t), 4)

    skirt_overlap = max(4.0, min(48.0, float(params.get("skirt_overlap_mm", params.get("height_mm", 18.0) * 0.65))))
    top_thick = max(2.2, min(22.0, float(params.get("top_thickness_mm", 6.5))))
    dome_rise = max(0.0, min(8.0, float(params.get("dome_rise_mm", 1.5))))
    chamfer_top = max(0.0, min(top_thick * 0.55, (r_out - r_in) * 0.85, float(params.get("chamfer_top_mm", 1.8))))
    tamper_ring = bool(params.get("tamper_ring", False))

    y_skirt_bot = round(seat_y - skirt_overlap, 4)
    y_inner_ceil = round(seat_y + clearance, 4)
    y_top = round(y_inner_ceil + top_thick, 4)
    y_crown = round(y_top + dome_rise, 4)

    entities: list[dict[str, Any]] = []
    # Trace outer + inner hollow skirt profile counter-clockwise (all r >= 0)
    poly_pts: list[list[float]] = [
        [0.0, y_inner_ceil],
        [r_in, y_inner_ceil],
        [r_in, y_skirt_bot],
    ]
    if tamper_ring:
        r_tamper = round(r_out + 1.4, 4)
        y_tamper_top = round(min(y_top - chamfer_top - 2.0, y_skirt_bot + 4.0), 4)
        poly_pts.extend(
            [
                [r_tamper, y_skirt_bot],
                [r_tamper, y_tamper_top],
                [r_out, y_tamper_top],
            ]
        )
    else:
        poly_pts.append([r_out, y_skirt_bot])

    if chamfer_top >= 0.35:
        poly_pts.append([r_out, round(y_top - chamfer_top, 4)])
        top_edge_r = round(max(1.5, r_out - chamfer_top), 4)
        poly_pts.append([top_edge_r, y_top])
    else:
        top_edge_r = r_out
        poly_pts.append([top_edge_r, y_top])

    if dome_rise >= 0.3:
        # Open polyline up to top shoulder, then tangent 3-pt crown arc + axis closure
        entities.append({"kind": "polyline", "closed": False, "points": poly_pts})
        entities.append(
            {
                "kind": "arc",
                "start": [top_edge_r, y_top],
                "mid": [round(top_edge_r * 0.5, 4), round(y_top + dome_rise * 0.75, 4)],
                "end": [0.0, y_crown],
            }
        )
        entities.append({"kind": "line", "from": [0.0, y_crown], "to": [0.0, y_inner_ceil]})
    else:
        poly_pts.append([0.0, y_top])
        entities.append({"kind": "polyline", "closed": True, "points": poly_pts})

    entities.append(
        {
            "kind": "centerline",
            "from": [0.0, round(y_skirt_bot - 5.0, 2)],
            "to": [0.0, round(y_crown + 6.0, 2)],
        }
    )

    cap_merge = bool(node["merge"]) if node.get("merge") is not None else False
    steps: list[dict[str, Any]] = [
        {"tool": "sketch_start", "args": {"on": {"name": plane}}},
        {"tool": "sketch_add", "args": {"entities": entities}},
        {"tool": "sketch_finish", "args": {}},
        {
            "tool": "feature_revolve",
            "args": {"angleDeg": 360.0, "merge": cap_merge, "name": node_id},
            "_records_node": node_id,
        },
    ]

    # Optional integrated hinged/molded carry loop on top of modern bottle cap
    loop_cfg = params.get("carry_loop")
    if isinstance(loop_cfg, dict):
        loop_w = max(r_out * 1.1, min(r_out * 2.2, float(loop_cfg.get("width_mm", r_out * 1.65))))
        loop_h = max(14.0, min(55.0, float(loop_cfg.get("height_mm", 24.0))))
        strap_w = max(3.0, min(8.0, float(loop_cfg.get("strap_width_mm", 4.8))))
        strap_d = max(3.5, min(10.0, float(loop_cfg.get("thickness_mm", 5.5))))
        hw_out = round(loop_w * 0.5, 3)
        hw_in = round(max(4.0, hw_out - strap_w), 3)
        # Anchor roots solidly into cap top deck (never touching bottle neck!)
        y_root = round(y_top - min(3.0, top_thick * 0.45), 3)
        y_arch_top = round(y_crown + loop_h, 3)
        y_arch_in_top = round(y_arch_top - strap_w, 3)
        foot_x_out = round(min(r_out - 0.8, hw_out), 3)
        foot_x_in = round(max(2.0, foot_x_out - strap_w), 3)

        # Single smooth closed inverted-U loop anchored at cap top shoulders
        loop_pts = [
            [-foot_x_out, y_root],
            [-hw_out, round(y_crown + loop_h * 0.45, 3)],
            [-round(hw_out * 0.72, 3), round(y_arch_top - 1.5, 3)],
            [0.0, y_arch_top],
            [round(hw_out * 0.72, 3), round(y_arch_top - 1.5, 3)],
            [hw_out, round(y_crown + loop_h * 0.45, 3)],
            [foot_x_out, y_root],
            [foot_x_in, y_root],
            [hw_in, round(y_crown + loop_h * 0.42, 3)],
            [round(hw_in * 0.68, 3), round(y_arch_in_top - 1.0, 3)],
            [0.0, y_arch_in_top],
            [-round(hw_in * 0.68, 3), round(y_arch_in_top - 1.0, 3)],
            [-hw_in, round(y_crown + loop_h * 0.42, 3)],
            [-foot_x_in, y_root],
        ]
        steps.extend(
            [
                {"tool": "sketch_start", "args": {"on": {"name": plane}}},
                {"tool": "sketch_add", "args": {"entities": [{"kind": "polyline", "closed": True, "points": loop_pts}]}},
                {"tool": "sketch_finish", "args": {}},
                {
                    "tool": "feature_extrude",
                    "args": {
                        "depthMm": round(strap_d, 3),
                        "end": "mid_plane",
                        "merge": True,
                        "name": f"{node_id}_CarryLoop",
                    },
                },
            ]
        )

    return steps


def expand_neck_collar_handle(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `neck_collar_handle` into a 360° open snap-collar around the neck + U-bail handle clearing the cap."""
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or "front").strip().lower()

    neck_d = float(params.get("neck_outer_diameter_mm", 0.0))
    neck_r = float(params.get("neck_outer_radius_mm", neck_d * 0.5 if neck_d > 0 else 24.0))
    clearance = max(0.25, float(params.get("clearance_mm", 0.45)))
    collar_t = max(2.5, min(10.0, float(params.get("collar_thickness_mm", 4.5))))
    collar_h = max(5.0, min(22.0, float(params.get("collar_height_mm", 11.0))))
    collar_y = float(params.get("collar_y_mm", params.get("seat_y_mm", 455.0)))

    r_in = round(neck_r + clearance, 4)
    r_out = round(r_in + collar_t, 4)
    r_embed = round(r_in + collar_t * 0.45, 4)  # U-feet anchor inside outer collar wall, NEVER crossing neck!

    handle_w = max(r_out * 2.0 + 18.0, float(params.get("handle_width_mm", r_out * 2.0 + 34.0)))
    hw = round(handle_w * 0.5, 4)
    strap_w = max(4.0, min(14.0, float(params.get("strap_width_mm", 7.5))))
    strap_d = max(4.0, min(14.0, float(params.get("strap_depth_mm", 8.5))))
    top_y = float(params.get("handle_top_y_mm", collar_y + collar_h + 68.0))
    top_y = max(collar_y + collar_h + strap_w + 18.0, top_y)
    corner_r = min(10.0, strap_w * 1.15, (hw - r_out) * 0.65)
    finger_grooves = bool(params.get("finger_grooves", True))

    y_bot_foot = round(collar_y + 1.0, 3)
    y_top_foot = round(collar_y + collar_h - 1.0, 3)
    y_in_top = round(top_y - strap_w, 3)

    # Inverted-U bail polygon strictly outside [-r_embed, +r_embed] at the bottom -> ZERO mouth obstruction!
    u_pts: list[list[float]] = [
        [-r_embed, y_bot_foot],
        [-hw, y_bot_foot],
        [-hw, round(top_y - corner_r, 3)],
        [round(-hw + corner_r, 3), round(top_y, 3)],
        [round(hw - corner_r, 3), round(top_y, 3)],
        [hw, round(top_y - corner_r, 3)],
        [hw, y_bot_foot],
        [r_embed, y_bot_foot],
        [r_embed, y_top_foot],
        [round(hw - strap_w, 3), y_top_foot],
        [round(hw - strap_w, 3), round(y_in_top - 2.0, 3)],
        [round(hw - strap_w - 3.0, 3), y_in_top],
    ]
    if finger_grooves and (hw - strap_w) > 20.0:
        span = (hw - strap_w - 6.0) * 2.0
        n_grooves = 3
        for gi in range(n_grooves):
            gx_r = (hw - strap_w - 6.0) - (gi / n_grooves) * span
            gx_m = (hw - strap_w - 6.0) - ((gi + 0.5) / n_grooves) * span
            gx_l = (hw - strap_w - 6.0) - ((gi + 1.0) / n_grooves) * span
            u_pts.append([round(gx_r, 3), y_in_top])
            u_pts.append([round(gx_m, 3), round(y_in_top - 2.2, 3)])
            if gi == n_grooves - 1:
                u_pts.append([round(gx_l, 3), y_in_top])
    u_pts.extend(
        [
            [round(-hw + strap_w + 3.0, 3), y_in_top],
            [round(-hw + strap_w, 3), round(y_in_top - 2.0, 3)],
            [round(-hw + strap_w, 3), y_top_foot],
            [-r_embed, y_top_foot],
        ]
    )

    return [
        # Step A: Open circular snap-collar around the neck (separate body)
        {"tool": "sketch_start", "args": {"on": {"name": plane}}},
        {
            "tool": "sketch_add",
            "args": {
                "entities": [
                    {
                        "kind": "polyline",
                        "closed": True,
                        "points": [
                            [r_in, round(collar_y, 3)],
                            [r_out, round(collar_y, 3)],
                            [r_out, round(collar_y + collar_h, 3)],
                            [r_in, round(collar_y + collar_h, 3)],
                        ],
                    },
                    {
                        "kind": "centerline",
                        "from": [0.0, round(collar_y - 4.0, 2)],
                        "to": [0.0, round(collar_y + collar_h + 4.0, 2)],
                    },
                ]
            },
        },
        {"tool": "sketch_finish", "args": {}},
        {
            "tool": "feature_revolve",
            "args": {"angleDeg": 360.0, "merge": False, "name": node_id},
            "_records_node": node_id,
        },
        # Step B: U-shaped bail handle arms anchored strictly to outer sides of the collar (merges ONLY with collar!)
        {"tool": "sketch_start", "args": {"on": {"name": plane}}},
        {"tool": "sketch_add", "args": {"entities": [{"kind": "polyline", "closed": True, "points": u_pts}]}},
        {"tool": "sketch_finish", "args": {}},
        {
            "tool": "feature_extrude",
            "args": {
                "depthMm": round(strap_d, 3),
                "end": "mid_plane",
                "merge": True,
                "name": f"{node_id}_BailArch",
            },
        },
    ]


def expand_tangent_lug_or_ear(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `tangent_lug_or_ear` using exact analytical tangency from base corners to top arc R + coaxial hole."""
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or params.get("on") or "right").strip().lower()
    offset_mm = params.get("offset_plane_mm", params.get("plane_offset_mm"))

    r_out = max(1.0, float(params.get("outer_radius_mm", params.get("radius_mm", 25.0))))
    uc = float(params.get("center_u_mm", 0.0))
    vc = float(params.get("center_v_mm", 60.0))
    base_v = float(params.get("base_v_mm", 20.0))
    base_w = float(params.get("base_width_mm", r_out * 4.0))
    u1 = float(params.get("base_u1_mm", uc - base_w * 0.5))
    u2 = float(params.get("base_u2_mm", uc + base_w * 0.5))
    if u1 > u2:
        u1, u2 = u2, u1
    hole_d = max(0.0, float(params.get("hole_diameter_mm", 0.0)))
    thickness = max(0.5, float(params.get("thickness_mm", params.get("depth_mm", 20.0))))
    mid_plane = bool(params.get("mid_plane", False))
    reverse = bool(params.get("reverse", False))

    # Compute exact outer tangent points from P_R=(u2, base_v) and P_L=(u1, base_v) to circle (uc, vc, r_out)
    wr_u, wr_v = u2 - uc, base_v - vc
    dr = math.hypot(wr_u, wr_v)
    if dr > r_out + 0.05:
        th_r = math.atan2(wr_v, wr_u) + math.acos(r_out / dr)
        tr = [round(uc + r_out * math.cos(th_r), 4), round(vc + r_out * math.sin(th_r), 4)]
    else:
        tr = [round(uc + r_out, 4), round(vc, 4)]

    wl_u, wl_v = u1 - uc, base_v - vc
    dl = math.hypot(wl_u, wl_v)
    if dl > r_out + 0.05:
        th_l = math.atan2(wl_v, wl_u) - math.acos(r_out / dl)
        tl = [round(uc + r_out * math.cos(th_l), 4), round(vc + r_out * math.sin(th_l), 4)]
    else:
        tl = [round(uc - r_out, 4), round(vc, 4)]

    p_l = [round(u1, 4), round(base_v, 4)]
    p_r = [round(u2, 4), round(base_v, 4)]
    crest = [round(uc, 4), round(vc + r_out, 4)]

    entities: list[dict[str, Any]] = [
        {"kind": "line", "from": p_l, "to": p_r},
        {"kind": "line", "from": p_r, "to": tr},
        {"kind": "arc", "start": tr, "mid": crest, "end": tl},
        {"kind": "line", "from": tl, "to": p_l},
    ]
    if hole_d > 0.2 and hole_d < r_out * 1.95:
        entities.append({"kind": "circle", "center": [round(uc, 4), round(vc, 4)], "diameterMm": round(hole_d, 4)})

    steps: list[dict[str, Any]] = []
    if isinstance(offset_mm, (int, float)) and abs(float(offset_mm)) > 1e-4:
        pl_ph = f"$lug_plane_{node_id}"
        off_v = float(offset_mm)
        steps.append(
            {
                "tool": "ref_plane",
                "args": {
                    "kind": "offset",
                    "base": {"name": plane},
                    "offsetMm": round(abs(off_v), 4),
                    **({"flip": True} if off_v < 0 else {}),
                    "name": f"Pln_{node_id}",
                },
                "_bind_plane": pl_ph,
            }
        )
        on_sel: dict[str, Any] = {"name": pl_ph}
    else:
        on_sel = {"name": plane}

    ext_args: dict[str, Any] = {
        "depthMm": round(thickness, 4),
        "end": "mid_plane" if mid_plane else "blind",
        "name": node_id,
    }
    if isinstance(params.get("direction"), str) and params["direction"].strip():
        ext_args["direction"] = params["direction"].strip().lower()
    elif reverse:
        ext_args["direction"] = "reverse"
    if node.get("merge") is not None:
        ext_args["merge"] = bool(node["merge"])

    steps.extend(
        [
            {"tool": "sketch_start", "args": {"on": on_sel}},
            {"tool": "sketch_add", "args": {"entities": entities}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_extrude", "args": ext_args, "_records_node": node_id},
        ]
    )
    return steps


def expand_triangular_gusset(node: dict[str, Any]) -> list[dict[str, Any]]:
    """A closed, nondegenerate rib triangle solved from its foot, wall, and either angle or top/height."""
    params = node["params"]
    plane = str(params.get("plane") or "right").strip().lower()
    raw_toe = params.get("toe_u_mm")
    raw_wall = params.get("wall_u_mm")
    if plane == "right":
        if raw_toe is None and type(params.get("toe_z_mm")) in (int, float) and math.isfinite(params["toe_z_mm"]):
            raw_toe = -float(params["toe_z_mm"])
        if raw_wall is None and type(params.get("wall_z_mm")) in (int, float) and math.isfinite(params["wall_z_mm"]):
            raw_wall = -float(params["wall_z_mm"])
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in (raw_toe, raw_wall, params.get("base_v_mm"), params.get("thickness_mm"))):
        raise ValueError(f"Node '{node['id']}': rusuk memerlukan (toe_z_mm & wall_z_mm) atau (toe_u_mm & wall_u_mm), base_v_mm, dan thickness_mm numerik.")
    toe, wall, base, thickness = float(raw_toe), float(raw_wall), float(params["base_v_mm"]), float(params["thickness_mm"])
    run = abs(wall - toe)
    if run < 1e-6 or thickness <= 0:
        raise ValueError(
            f"Node '{node['id']}': kaki rusuk toe dan wall tidak boleh berimpit (run={run:g} mm). "
            "Pada plane='right' (u=-Z), gunakan toe_z_mm=-D_alas/2 (tepi depan alas) dan wall_z_mm=Z_muka_depan_kuping (mis. +D_alas/2 - T_batang)."
        )
    has_angle = type(params.get("angle_deg")) in (int, float) and math.isfinite(params["angle_deg"])
    has_top = type(params.get("top_v_mm")) in (int, float) and math.isfinite(params["top_v_mm"])
    has_height = type(params.get("height_mm")) in (int, float) and math.isfinite(params["height_mm"])
    if has_top:
        rise = float(params["top_v_mm"]) - base
    elif has_height:
        rise = float(params["height_mm"])
    elif has_angle:
        angle = float(params["angle_deg"])
        if not 0 < angle < 89.9:
            raise ValueError(f"Node '{node['id']}': sudut rusuk harus di antara 0 dan 89.9 derajat.")
        rise = run * math.tan(math.radians(angle))
    else:
        raise ValueError(f"Node '{node['id']}': rusuk memerlukan angle_deg, top_v_mm, atau height_mm numerik.")
    if not math.isfinite(rise) or rise <= 0:
        raise ValueError(f"Node '{node['id']}': tinggi rusuk harus positif di atas permukaan alas.")
    converted = {**node, "params": {"plane": plane,
        "points": [[toe, base], [wall, base], [wall, base + rise]], "depth_mm": thickness,
        "offset_plane_mm": params.get("offset_plane_mm", 0), "mid_plane": params.get("mid_plane", True)}}
    return expand_stepped_profile_extrude(converted)


def expand_stepped_profile_extrude(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `stepped_profile_extrude` (closed 2D polygon + optional holes/slots) into one clean extrusion."""
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or params.get("on") or "front").strip().lower()
    offset_mm = params.get("offset_plane_mm", params.get("plane_offset_mm"))
    pts = [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in (params.get("points") or [])]

    entities: list[dict[str, Any]] = [{"kind": "polyline", "closed": True, "points": pts}]
    for circ in params.get("inner_circles") or []:
        if isinstance(circ, dict) and circ.get("center"):
            c = _pt2(circ["center"])
            d = float(circ.get("diameter_mm", circ.get("diameterMm", 10.0)))
            entities.append({"kind": "circle", "center": [c[0], c[1]], "diameterMm": round(d, 4)})
    hole_d_sp = params.get("hole_diameter_mm", params.get("holeDiameterMm"))
    if isinstance(hole_d_sp, (int, float)) and float(hole_d_sp) > 0.2:
        c_sp = params.get("center")
        if isinstance(c_sp, (list, tuple)) and len(c_sp) >= 2:
            hu_sp, hv_sp = round(float(c_sp[0]), 4), round(float(c_sp[1]), 4)
            entities.append({"kind": "circle", "center": [hu_sp, hv_sp], "diameterMm": round(float(hole_d_sp), 4)})
        elif "hole_center_u_mm" in params and "hole_center_v_mm" in params:
            hu_sp = round(float(params["hole_center_u_mm"]), 4)
            hv_sp = round(float(params["hole_center_v_mm"]), 4)
            entities.append({"kind": "circle", "center": [hu_sp, hv_sp], "diameterMm": round(float(hole_d_sp), 4)})
    for sl in params.get("inner_slots") or []:
        if isinstance(sl, dict) and sl.get("from") and sl.get("to"):
            p1, p2 = _pt2(sl["from"]), _pt2(sl["to"])
            w = float(sl.get("width_mm", sl.get("widthMm", 12.0)))
            entities.append({"kind": "slot", "from": [p1[0], p1[1]], "to": [p2[0], p2[1]], "widthMm": round(w, 4)})

    from .compiler import normalize_sketch_entities
    entities = normalize_sketch_entities(entities)

    steps: list[dict[str, Any]] = []
    if isinstance(offset_mm, (int, float)) and abs(float(offset_mm)) > 1e-4:
        pl_ph = f"$step_plane_{node_id}"
        off_v = float(offset_mm)
        steps.append(
            {
                "tool": "ref_plane",
                "args": {
                    "kind": "offset",
                    "base": {"name": plane},
                    "offsetMm": round(abs(off_v), 4),
                    **({"flip": True} if off_v < 0 else {}),
                    "name": f"Pln_{node_id}",
                },
                "_bind_plane": pl_ph,
            }
        )
        on_sel: dict[str, Any] = {"name": pl_ph}
    else:
        on_sel = {"name": plane}

    is_cut = bool(params.get("cut", False))
    use_mid_plane = bool(params.get("mid_plane", params.get("midPlane", True if not is_cut else False)))
    raw_end = str(params.get("end") or ("through_all_both" if is_cut and "depth_mm" not in params else "blind")).strip().lower()
    ext_args: dict[str, Any] = {
        "cut": is_cut,
        "end": "mid_plane" if (use_mid_plane and raw_end in {"blind", "mid_plane", ""}) else raw_end,
        "name": node_id,
    }
    depth = params.get("depth_mm", params.get("depthMm"))
    if isinstance(depth, (int, float)) and float(depth) > 0:
        ext_args["depthMm"] = round(float(depth), 4)
    if isinstance(params.get("direction"), str) and params["direction"].strip():
        ext_args["direction"] = params["direction"].strip().lower()
    elif bool(params.get("reverse", False)):
        ext_args["direction"] = "reverse"
    if not is_cut and node.get("merge") is not None:
        ext_args["merge"] = bool(node["merge"])

    steps.extend(
        [
            {"tool": "sketch_start", "args": {"on": on_sel}},
            {"tool": "sketch_add", "args": {"entities": entities}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_extrude", "args": ext_args, "_records_node": node_id},
        ]
    )
    return steps


def expand_upright_tab_or_web(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `upright_tab_or_web` into true-arc rounded upright lug/web + coaxial hole + optional root fillets."""
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or params.get("on") or "right").strip().lower()
    offset_mm = params.get("offset_plane_mm", params.get("plane_offset_mm"))
    off_val = float(offset_mm) if isinstance(offset_mm, (int, float)) else 0.0

    u1_explicit = params.get("u1_mm", params.get("base_u1_mm"))
    u2_explicit = params.get("u2_mm", params.get("base_u2_mm"))
    if isinstance(u1_explicit, (int, float)) and isinstance(u2_explicit, (int, float)):
        u1, u2 = sorted((round(float(u1_explicit), 4), round(float(u2_explicit), 4)))
        width = round(u2 - u1, 4)
        center_u = round(0.5 * (u1 + u2), 4)
    else:
        width = float(params.get("width_mm", 44.0))
        if not math.isfinite(width) or width <= 0:
            raise ValueError("Lebar kuping harus positif.")
        center_u = float(params.get("center_u_mm", 0.0))
        hw = width * 0.5
        u1, u2 = round(center_u - hw, 4), round(center_u + hw, 4)
    hw = width * 0.5
    base_v = float(params.get("base_v_mm", 15.0))
    top_v = float(params.get("top_v_mm", base_v + 50.0))
    if top_v <= base_v + 1.0:
        raise ValueError("Puncak kuping harus berada di atas alas; ukuran sumber tidak boleh diganti otomatis.")

    raw_r = float(params.get("top_corner_radius_mm", params.get("corner_radius_mm", 0.0)))
    if raw_r < 0 or raw_r > min(hw, (top_v-base_v)-0.5):
        raise ValueError("Radius kepala tidak muat dalam profil kuping.")
    r = raw_r

    entities: list[dict[str, Any]] = []
    if r >= hw - 0.05 and r > 0.2:
        # Full semicircle top cap (clevis/eye tab)
        v_tan = round(top_v - r, 4)
        entities.extend(
            [
                {"kind": "line", "from": [u1, round(base_v, 4)], "to": [u2, round(base_v, 4)]},
                {"kind": "line", "from": [u2, round(base_v, 4)], "to": [u2, v_tan]},
                {"kind": "arc", "start": [u2, v_tan], "mid": [round(center_u, 4), round(top_v, 4)], "end": [u1, v_tan]},
                {"kind": "line", "from": [u1, v_tan], "to": [u1, round(base_v, 4)]},
            ]
        )
    elif r > 0.2:
        # Flat-top upright tab with two exact tangent quarter-arcs (e.g. Drawing 30: width=44, 2-R10)
        r = round(r, 4)
        v_tan = round(top_v - r, 4)
        entities.extend(
            [
                {"kind": "line", "from": [u1, round(base_v, 4)], "to": [u2, round(base_v, 4)]},
                {"kind": "line", "from": [u2, round(base_v, 4)], "to": [u2, v_tan]},
                {"kind": "arc", "center": [round(u2 - r, 4), v_tan], "radiusMm": r, "startDeg": 0.0, "endDeg": 90.0},
                {"kind": "line", "from": [round(u2 - r, 4), round(top_v, 4)], "to": [round(u1 + r, 4), round(top_v, 4)]},
                {"kind": "arc", "center": [round(u1 + r, 4), v_tan], "radiusMm": r, "startDeg": 90.0, "endDeg": 180.0},
                {"kind": "line", "from": [u1, v_tan], "to": [u1, round(base_v, 4)]},
            ]
        )
    else:
        entities.append(
            {
                "kind": "polyline",
                "closed": True,
                "points": [[u1, round(base_v, 4)], [u2, round(base_v, 4)], [u2, round(top_v, 4)], [u1, round(top_v, 4)]],
            }
        )

    profile_root = float(params.get("root_profile_radius_mm", 0.0))
    if profile_root:
        if profile_root <= 0 or profile_root >= top_v-base_v-r:
            raise ValueError(f"Node '{node_id}': radius akar profil tidak muat di bawah kepala.")
        if entities[0].get("kind") == "polyline":
            raise ValueError("Akar profil memerlukan kuping dengan mahkota busur.")
        rr = profile_root
        # Replace the lower corners by two exact concave quarter-circle arcs.
        entities[0] = {"kind":"line", "from":[u1-rr,base_v], "to":[u2+rr,base_v]}
        entities[1]["from"] = [u2,base_v+rr]
        entities[-1]["to"] = [u1,base_v+rr]
        entities.insert(1, {"kind":"arc", "start":[u2+rr,base_v],
            "mid":[u2+rr-rr/math.sqrt(2),base_v+rr-rr/math.sqrt(2)], "end":[u2,base_v+rr]})
        entities.append({"kind":"arc", "start":[u1,base_v+rr],
            "mid":[u1-rr+rr/math.sqrt(2),base_v+rr-rr/math.sqrt(2)], "end":[u1-rr,base_v]})

    hole_d = max(0.0, float(params.get("hole_diameter_mm", 0.0)))
    if hole_d >= width or not math.isfinite(hole_d):
        raise ValueError("Diameter lubang tidak muat dalam kuping.")
    if hole_d > 0:
        hole_u = float(params.get("hole_center_u_mm", center_u))
        hole_v = float(params.get("hole_center_v_mm", top_v - max(r, hole_d * 0.75)))
        hole_radius = hole_d / 2
        clearance = min(hole_u-u1, u2-hole_u, hole_v-base_v, top_v-hole_v)
        # The top corners are circular arcs, so box containment alone is insufficient.
        if r > 0 and hole_v > top_v-r:
            corner_u = min(max(hole_u, u1+r), u2-r)
            clearance = min(clearance, r-math.hypot(hole_u-corner_u, hole_v-(top_v-r)))
        if clearance <= hole_radius + 1e-6:
            raise ValueError(
                f"Node '{node_id}': lubang ?{hole_d:g} di ({hole_u:g}, {hole_v:g}) "
                f"memotong/menyinggung kontur kuping. top_v_mm={top_v:g} adalah PUNCAK, "
                f"bukan pusat kepala. Kepala R{r:g} dengan pusat lubang {hole_v:g} "
                f"memerlukan puncak {hole_v+r:g} bila koaksial. Koreksi dari ledger; "
                "jangan menggeser lubang atau mengecilkan diameter sumber."
            )
        entities.append({"kind": "circle", "center": [round(hole_u, 4), round(hole_v, 4)], "diameterMm": round(hole_d, 4)})

    steps: list[dict[str, Any]] = []
    if abs(off_val) > 1e-4:
        pl_ph = f"$tab_plane_{node_id}"
        steps.append(
            {
                "tool": "ref_plane",
                "args": {
                    "kind": "offset",
                    "base": {"name": plane},
                    "offsetMm": round(abs(off_val), 4),
                    **({"flip": True} if off_val < 0 else {}),
                    "name": f"Pln_{node_id}",
                },
                "_bind_plane": pl_ph,
            }
        )
        on_sel: dict[str, Any] = {"name": pl_ph}
    else:
        on_sel = {"name": plane}

    thickness = max(0.5, float(params.get("thickness_mm", params.get("depth_mm", 20.0))))
    mid_plane = bool(params.get("mid_plane", False))
    reverse = bool(params.get("reverse", False))
    ext_args: dict[str, Any] = {
        "depthMm": round(thickness, 4),
        "end": "mid_plane" if mid_plane else "blind",
        "name": node_id,
    }
    if isinstance(params.get("direction"), str) and params["direction"].strip():
        ext_args["direction"] = params["direction"].strip().lower()
    elif reverse:
        ext_args["direction"] = "reverse"
    if node.get("merge") is not None:
        ext_args["merge"] = bool(node["merge"])

    steps.extend(
        [
            {"tool": "sketch_start", "args": {"on": on_sel}},
            {"tool": "sketch_add", "args": {"entities": entities}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_extrude", "args": ext_args, "_records_node": node_id},
        ]
    )

    # Optional exact 3D-point root junction fillets (e.g. Drawing 30: 2-R3 where upright web meets base top!)
    root_r = 0.0 if profile_root else float(params.get("root_fillet_radius_mm", 0.0))
    if root_r > 0.15 and plane in {"right", "front"}:
        root_sides = str(params.get("root_fillet_sides") or "all").strip().lower()
        if mid_plane:
            a0, a1 = off_val - thickness * 0.5, off_val + thickness * 0.5
        elif reverse:
            a0, a1 = off_val - thickness, off_val
        else:
            a0, a1 = off_val, off_val + thickness
        a_mid = round((a0 + a1) * 0.5, 4)
        root_edges: list[dict[str, Any]] = []
        if plane == "right":
            # Right Plane: sketch_u = -Z, sketch_v = +Y, extrude along +X
            z_mid = round(-center_u, 4)
            root_edges.extend(
                [
                    {"type": "edge", "at": [round(a0, 4), round(base_v, 4), z_mid]},
                    {"type": "edge", "at": [round(a1, 4), round(base_v, 4), z_mid]},
                ]
            )
            if root_sides == "all":
                root_edges.extend(
                    [
                        {"type": "edge", "at": [a_mid, round(base_v, 4), round(z_mid - hw, 4)]},
                        {"type": "edge", "at": [a_mid, round(base_v, 4), round(z_mid + hw, 4)]},
                    ]
                )
        else:
            # Front Plane: sketch_u = +X, sketch_v = +Y, extrude along +Z
            x_mid = round(center_u, 4)
            root_edges.extend(
                [
                    {"type": "edge", "at": [x_mid, round(base_v, 4), round(a0, 4)]},
                    {"type": "edge", "at": [x_mid, round(base_v, 4), round(a1, 4)]},
                ]
            )
            if root_sides == "all":
                root_edges.extend(
                    [
                        {"type": "edge", "at": [round(x_mid - hw, 4), round(base_v, 4), a_mid]},
                        {"type": "edge", "at": [round(x_mid + hw, 4), round(base_v, 4), a_mid]},
                    ]
                )
        steps.append(
            {
                "tool": "feature_fillet",
                "args": {
                    "edges": root_edges,
                    "radiusMm": round(root_r, 4),
                    "propagate": True,
                    "name": f"{node_id}_RootFillet",
                },
            }
        )

    return steps


def _sample_superellipse_station(
    cx: float,
    cy: float,
    rx: float,
    ry_top: float,
    ry_bot: float,
    num_pts: int = 12,
    exponent: float = 2.2,
) -> list[list[float]]:
    """Generate phase-aligned closed spline points starting at angle 0 (+X) counter-clockwise."""
    pts: list[list[float]] = []
    p = max(1.4, min(4.0, float(exponent)))
    for k in range(num_pts):
        theta = (2.0 * math.pi * k) / num_pts
        ct, st = math.cos(theta), math.sin(theta)
        sx = math.copysign(abs(ct) ** (2.0 / p), ct)
        sy = math.copysign(abs(st) ** (2.0 / p), st)
        ry = ry_top if sy >= 0 else ry_bot
        pts.append([round(cx + rx * sx, 4), round(cy + ry * sy, 4)])
    return pts


def expand_ergonomic_loft_body(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `ergonomic_loft_body` into aligned reference planes, closed-spline sketches, and `feature_loft`."""
    params = node["params"]
    node_id = node["id"]
    base_plane = str(params.get("base_plane") or "front").strip().lower()
    stations = params.get("stations") or []
    num_pts = max(8, int(params.get("points_per_station", 12)))

    steps: list[dict[str, Any]] = []
    sketch_refs: list[dict[str, str]] = []

    for idx, st in enumerate(stations):
        if not isinstance(st, dict):
            continue
        offset = float(st.get("offset_mm", idx * 30.0))
        flip = offset < 0
        abs_off = abs(offset)
        if abs_off < 1e-4:
            plane_target: dict[str, Any] = {"name": base_plane}
        else:
            plane_placeholder = f"$loft_plane_{node_id}_{idx}"
            steps.append(
                {
                    "tool": "ref_plane",
                    "args": {
                        "kind": "offset",
                        "base": {"name": base_plane},
                        "offsetMm": round(abs_off, 4),
                        **({"flip": True} if flip else {}),
                        "name": f"Pln_{node_id}_{idx + 1}",
                    },
                    "_bind_plane": plane_placeholder,
                }
            )
            plane_target = {"name": plane_placeholder}

        if isinstance(st.get("points"), list) and len(st["points"]) >= 3:
            pts = [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in st["points"]]
        else:
            w = max(4.0, float(st.get("width_mm", 50.0)))
            h_top = max(2.0, float(st.get("arch_height_mm", st.get("height_mm", 25.0))))
            h_bot = max(0.5, float(st.get("bottom_drop_mm", 2.0)))
            cx = float(st.get("center_x_mm", 0.0))
            cy = float(st.get("center_y_mm", h_bot))
            exp = float(st.get("roundness", 2.2))
            pts = _sample_superellipse_station(cx, cy, w * 0.5, h_top, h_bot, num_pts=num_pts, exponent=exp)

        sk_placeholder = f"$loft_sketch_{node_id}_{idx}"
        steps.extend(
            [
                {"tool": "sketch_start", "args": {"on": plane_target}, "_bind_sketch": sk_placeholder},
                {"tool": "sketch_add", "args": {"entities": [{"kind": "spline", "points": pts, "closed": True}]}},
                {"tool": "sketch_finish", "args": {}},
            ]
        )
        sketch_refs.append({"name": sk_placeholder})

    loft_args: dict[str, Any] = {
        "profiles": sketch_refs,
        "name": node_id,
    }
    if node.get("merge") is not None:
        loft_args["merge"] = bool(node["merge"])
    if params.get("start_tangency") in {"none", "normal"}:
        loft_args["startTangency"] = params["start_tangency"]
    if params.get("end_tangency") in {"none", "normal"}:
        loft_args["endTangency"] = params["end_tangency"]
    steps.append({"tool": "feature_loft", "args": loft_args, "_records_node": node_id})

    shell_mm = params.get("shell_mm")
    if isinstance(shell_mm, (int, float)) and float(shell_mm) > 0:
        steps.append(
            {
                "tool": "feature_shell",
                "args": {
                    "thicknessMm": round(float(shell_mm), 3),
                    "removeFaces": [{"where": {"surface": "plane", "extreme": "-y"}, "expect": 1}],
                    "name": f"{node_id}_Shell",
                },
            }
        )
    return steps


def expand_stepped_revolve_shaft(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Compile axial shaft/hub/flange segments `[{diameter_mm, length_mm}, ...]` + optional bore into 1 clean revolve."""
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or params.get("on") or "front").strip().lower()
    raw_ax_dir = params.get("axis_direction", params.get("rotation_axis", params.get("normal_axis")))
    if raw_ax_dir is None and isinstance(params.get("axis"), dict):
        raw_ax_dir = params["axis"].get("direction")
    axis_dir_raw = str(raw_ax_dir or "y").strip().lower()
    step_sign = -1.0 if axis_dir_raw.startswith("-") else 1.0
    axis_dir = "x" if axis_dir_raw.lstrip("+-") == "x" else "y"
    if axis_dir == "x" and plane == "right":
        plane = "front"
    bore_d = max(0.0, float(params.get("bore_diameter_mm", 0.0)))
    r_in = round(bore_d * 0.5, 4)

    segments = [s for s in (params.get("segments") or []) if isinstance(s, dict)]
    cur_pos = float(params.get("start_offset_mm", params.get("start_x_mm", 0.0) if axis_dir == "x" else params.get("base_y_mm", 0.0)))
    axis_offset = float(params.get("axis_y_mm", params.get("center_y_mm", params.get("base_y_mm", 0.0))) if axis_dir == "x" else params.get("center_x_mm", 0.0))
    pts_axial: list[tuple[float, float]] = []

    first_r = max(r_in + 0.5, round(float(segments[0].get("diameter_mm", 20.0)) * 0.5, 4))
    pts_axial.append((r_in, round(cur_pos, 4)))
    pts_axial.append((first_r, round(cur_pos, 4)))

    for idx, seg in enumerate(segments):
        r_seg = max(r_in + 0.5, round(float(seg.get("diameter_mm", 20.0)) * 0.5, 4))
        length = max(0.5, float(seg.get("length_mm", 10.0)))
        if idx > 0 and abs(r_seg - pts_axial[-1][0]) > 1e-4:
            pts_axial.append((r_seg, round(cur_pos, 4)))
        cur_pos += step_sign * length
        pts_axial.append((r_seg, round(cur_pos, 4)))

    pts_axial.append((r_in, round(cur_pos, 4)))

    ax_lo = min(pts_axial[0][1], cur_pos)
    ax_hi = max(pts_axial[0][1], cur_pos)
    if axis_dir == "x":
        poly_pts = [[ax, round(axis_offset + rad, 4)] for rad, ax in pts_axial]
        cl_from, cl_to = [round(ax_lo - 5.0, 2), round(axis_offset, 4)], [round(ax_hi + 5.0, 2), round(axis_offset, 4)]
    else:
        poly_pts = [[round(axis_offset + rad, 4), ax] for rad, ax in pts_axial]
        cl_from, cl_to = [round(axis_offset, 4), round(ax_lo - 5.0, 2)], [round(axis_offset, 4), round(ax_hi + 5.0, 2)]

    rev_args: dict[str, Any] = {"angleDeg": float(params.get("angle_deg", 360.0)), "name": node_id}
    if node.get("merge") is not None:
        rev_args["merge"] = bool(node["merge"])

    return [
        {"tool": "sketch_start", "args": {"on": {"name": plane}}},
        {
            "tool": "sketch_add",
            "args": {
                "entities": [
                    {"kind": "polyline", "closed": True, "points": poly_pts},
                    {"kind": "centerline", "from": cl_from, "to": cl_to},
                ]
            },
        },
        {"tool": "sketch_finish", "args": {}},
        {"tool": "feature_revolve", "args": rev_args, "_records_node": node_id},
    ]


def expand_plate_or_flange_base(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `plate_or_flange_base` (circle, rectangle, rounded_rectangle, or slot) + center bore."""
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or "top").strip().lower()
    shape = str(params.get("shape") or ("circle" if "diameter_mm" in params else "rounded_rectangle")).strip().lower()
    thickness = max(0.5, float(params.get("thickness_mm", params.get("depth_mm", 10.0))))
    mid_plane = bool(params.get("mid_plane", False))
    bore_d = float(params.get("center_bore_diameter_mm", 0.0))
    c_raw = params.get("center")
    if isinstance(c_raw, (list, tuple)) and len(c_raw) >= 2:
        cx, cy = (round(float(c_raw[0]), 4), round(float(c_raw[1]), 4))
    elif plane == "top" and ("center_x_mm" in params or "center_z_mm" in params):
        cx = round(float(params.get("center_x_mm", 0.0)), 4)
        cy = round(-float(params.get("center_z_mm", 0.0)), 4)
    else:
        cx, cy = (0.0, 0.0)

    steps: list[dict[str, Any]] = []
    custom_frame = None
    if isinstance(params.get("plane_origin_3d"), (list, tuple)) and len(params["plane_origin_3d"]) >= 3:
        from .compiler import _resolve_custom_3d_plane_frame
        custom_frame = _resolve_custom_3d_plane_frame(params)
    offset_mm = params.get("offset_plane_mm", params.get("plane_offset_mm"))
    if custom_frame is not None:
        pl_ph = f"$angled_plate_{node_id}"
        o, u, v = custom_frame["origin"], custom_frame["u_axis"], custom_frame["v_axis"]
        steps.append(
            {
                "tool": "ref_plane",
                "args": {
                    "kind": "three_points",
                    "points": [
                        [round(o[0], 5), round(o[1], 5), round(o[2], 5)],
                        [round(o[0] + 25.0 * u[0], 5), round(o[1] + 25.0 * u[1], 5), round(o[2] + 25.0 * u[2], 5)],
                        [round(o[0] + 25.0 * v[0], 5), round(o[1] + 25.0 * v[1], 5), round(o[2] + 25.0 * v[2], 5)],
                    ],
                    "name": f"Pln_{node_id}",
                },
                "_bind_plane": pl_ph,
            }
        )
        steps.append({"tool": "sketch_start", "args": {"on": {"name": pl_ph}}, "_desired_frame": custom_frame})
    elif isinstance(offset_mm, (int, float)) and abs(float(offset_mm)) > 1e-4:
        pl_ph = f"$plate_plane_{node_id}"
        off_v = float(offset_mm)
        steps.append(
            {
                "tool": "ref_plane",
                "args": {
                    "kind": "offset",
                    "base": {"name": plane},
                    "offsetMm": round(abs(off_v), 4),
                    **({"flip": True} if off_v < 0 else {}),
                    "name": f"Pln_{node_id}",
                },
                "_bind_plane": pl_ph,
            }
        )
        steps.append({"tool": "sketch_start", "args": {"on": {"name": pl_ph}}})
    else:
        steps.append({"tool": "sketch_start", "args": {"on": {"name": plane}}})

    entities: list[dict[str, Any]] = []

    if shape == "circle":
        diam = max(2.0, float(params.get("diameter_mm", 100.0)))
        entities.append({"kind": "circle", "center": [cx, cy], "diameterMm": round(diam, 4)})
    elif shape == "slot":
        c2c = max(2.0, float(params.get("center_to_center_mm", 60.0)))
        width = max(2.0, float(params.get("width_mm", 30.0)))
        half = round(c2c * 0.5, 4)
        entities.append({"kind": "slot", "from": [round(cx - half, 4), cy], "to": [round(cx + half, 4), cy], "widthMm": round(width, 4)})
    else:
        w = max(2.0, float(params.get("width_mm", params.get("length_mm", 100.0))))
        h = max(2.0, float(params.get("depth_2d_mm", params.get("height_mm", 60.0))))
        r_corner = float(params.get("corner_radius_mm", 0.0))
        hw, hh = round(w * 0.5, 4), round(h * 0.5, 4)
        front_r = float(params.get("front_corner_radius_mm", 0.0))
        if front_r > 0:
            if front_r >= min(w/2,h):
                raise ValueError("Radius sudut depan tidak muat pada footprint alas.")
            rr=front_r; ux=cx+hw; lx=cx-hw; top=cy-hh; bottom=cy+hh
            entities.extend([
                {"kind":"line","from":[lx,top],"to":[ux,top]},
                {"kind":"line","from":[ux,top],"to":[ux,bottom-rr]},
                {"kind":"arc","start":[ux,bottom-rr],"mid":[ux-rr+rr/math.sqrt(2),bottom-rr+rr/math.sqrt(2)],"end":[ux-rr,bottom]},
                {"kind":"line","from":[ux-rr,bottom],"to":[lx+rr,bottom]},
                {"kind":"arc","start":[lx+rr,bottom],"mid":[lx+rr-rr/math.sqrt(2),bottom-rr+rr/math.sqrt(2)],"end":[lx,bottom-rr]},
                {"kind":"line","from":[lx,bottom-rr],"to":[lx,top]},
            ])
        elif shape == "rounded_rectangle" and r_corner > 0.2 and r_corner < min(hw, hh):
            r = round(r_corner, 4)
            # Clean tangent-arc rounded rectangle (4 lines + 4 corner arcs, zero overlap!)
            entities.extend(
                [
                    {"kind": "line", "from": [round(cx - hw + r, 4), round(cy - hh, 4)], "to": [round(cx + hw - r, 4), round(cy - hh, 4)]},
                    {"kind": "arc", "center": [round(cx + hw - r, 4), round(cy - hh + r, 4)], "radiusMm": r, "startDeg": 270.0, "endDeg": 360.0},
                    {"kind": "line", "from": [round(cx + hw, 4), round(cy - hh + r, 4)], "to": [round(cx + hw, 4), round(cy + hh - r, 4)]},
                    {"kind": "arc", "center": [round(cx + hw - r, 4), round(cy + hh - r, 4)], "radiusMm": r, "startDeg": 0.0, "endDeg": 90.0},
                    {"kind": "line", "from": [round(cx + hw - r, 4), round(cy + hh, 4)], "to": [round(cx - hw + r, 4), round(cy + hh, 4)]},
                    {"kind": "arc", "center": [round(cx - hw + r, 4), round(cy + hh - r, 4)], "radiusMm": r, "startDeg": 90.0, "endDeg": 180.0},
                    {"kind": "line", "from": [round(cx - hw, 4), round(cy + hh - r, 4)], "to": [round(cx - hw, 4), round(cy - hh + r, 4)]},
                    {"kind": "arc", "center": [round(cx - hw + r, 4), round(cy - hh + r, 4)], "radiusMm": r, "startDeg": 180.0, "endDeg": 270.0},
                ]
            )
        else:
            entities.append({"kind": "rectangle", "center": [cx, cy], "widthMm": round(w, 4), "heightMm": round(h, 4)})

    if bore_d > 0.2:
        entities.append({"kind": "circle", "center": [cx, cy], "diameterMm": round(bore_d, 4)})

    sk_add_plate: dict[str, Any] = {"tool": "sketch_add", "args": {"entities": entities}}
    if custom_frame is not None:
        sk_add_plate["_desired_frame"] = custom_frame
    steps.append(sk_add_plate)
    steps.append({"tool": "sketch_finish", "args": {}})

    ext_args: dict[str, Any] = {
        "depthMm": round(thickness, 4),
        "end": "mid_plane" if mid_plane else "blind",
        "name": node_id,
    }
    if isinstance(params.get("direction"), str) and params["direction"].strip():
        ext_args["direction"] = params["direction"].strip().lower()
    elif bool(params.get("reverse", False)):
        ext_args["direction"] = "reverse"
    if node.get("merge") is not None:
        ext_args["merge"] = bool(node["merge"])
    ext_step_plate: dict[str, Any] = {"tool": "feature_extrude", "args": ext_args, "_records_node": node_id}
    if custom_frame is not None:
        ext_step_plate["_desired_frame"] = custom_frame
    steps.append(ext_step_plate)
    return steps


def expand_hole_pattern(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `hole_pattern` / `hole`: 2D plane+center -> circular `cut_extrude`; 3D `points_3d`/`pcd`/`grid` -> `feature_hole`."""
    params = node["params"]
    node_id = node["id"]
    layout = str(params.get("layout") or ("pcd" if "pcd_mm" in params else "points")).strip().lower()

    # Mode 0: Custom 3D inclined plane (`plane_origin_3d` + `plane_normal_3d`) -> circular `cut_extrude` normal to inclined plane!
    if isinstance(params.get("plane_origin_3d"), (list, tuple)) and len(params["plane_origin_3d"]) >= 3:
        from .compiler import _compile_sketch_target
        pre_3d, on_3d, frame_3d = _compile_sketch_target(params, node_id)
        if frame_3d is not None:
            o3, u3, v3 = frame_3d["origin"], frame_3d["u_axis"], frame_3d["v_axis"]
            c_angled: list[list[float]] = []
            if isinstance(params.get("centers"), list) and params["centers"]:
                c_angled = [[round(float(c[0]), 4), round(float(c[1]), 4)] for c in params["centers"] if isinstance(c, (list, tuple)) and len(c) >= 2]
            elif isinstance(params.get("center"), (list, tuple)) and len(params["center"]) == 2:
                c_angled = [[round(float(params["center"][0]), 4), round(float(params["center"][1]), 4)]]
            elif isinstance(params.get("points"), list) and params["points"] and len(params["points"][0]) == 2:
                c_angled = [[round(float(c[0]), 4), round(float(c[1]), 4)] for c in params["points"] if isinstance(c, (list, tuple)) and len(c) == 2]
            elif layout == "pcd":
                r_pcd = max(1.0, float(params.get("pcd_mm", 20.0)) * 0.5)
                cnt_p = max(1, int(params.get("count", 4)))
                st_deg = float(params.get("start_angle_deg", 0.0))
                for k in range(cnt_p):
                    ang = math.radians(st_deg + (360.0 * k) / cnt_p)
                    c_angled.append([round(r_pcd * math.cos(ang), 4), round(r_pcd * math.sin(ang), 4)])
            elif isinstance(params.get("points_3d"), list) and params["points_3d"]:
                for p in params["points_3d"]:
                    p3 = _pt3(p)
                    dx, dy, dz = p3[0] - o3[0], p3[1] - o3[1], p3[2] - o3[2]
                    c_angled.append([round(dx * u3[0] + dy * u3[1] + dz * u3[2], 4), round(dx * v3[0] + dy * v3[1] + dz * v3[2], 4)])
            if c_angled:
                d_ang = max(0.5, round(float(params.get("diameter_mm", params.get("diameterMm", 4.0))), 4))
                end_ang = str(params.get("end") or "through_all").strip().lower()
                dep_ang = params.get("depth_mm", params.get("depthMm"))
                cut_ang: dict[str, Any] = {
                    "cut": True,
                    "end": "blind" if (end_ang == "blind" and isinstance(dep_ang, (int, float)) and float(dep_ang) > 0) else "through_all_both",
                    "name": node_id,
                }
                if cut_ang["end"] == "blind":
                    cut_ang["depthMm"] = round(float(dep_ang), 4)
                if isinstance(params.get("direction"), str) and params["direction"].strip():
                    cut_ang["direction"] = params["direction"].strip().lower()
                elif bool(params.get("reverse", False)):
                    cut_ang["direction"] = "reverse"
                ents_ang = [{"kind": "circle", "center": c, "diameterMm": d_ang} for c in c_angled]
                return [
                    *pre_3d,
                    {"tool": "sketch_start", "args": {"on": on_3d}, "_desired_frame": frame_3d},
                    {"tool": "sketch_add", "args": {"entities": ents_ang}, "_desired_frame": frame_3d},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "feature_extrude", "args": cut_ang, "_records_node": node_id, "_desired_frame": frame_3d},
                ]

    # Mode A: 2D plane + 2D center/centers (e.g. {"on": "front", "center": [50, 55], "diameter_mm": 20})
    # Compiles cleanly into a circular `cut_extrude` so it works reliably on internal reference planes too!
    centers_2d: list[list[float]] = []
    if not params.get("points_3d") and not params.get("pcd_mm") and layout != "grid":
        if isinstance(params.get("center"), (list, tuple)) and len(params["center"]) == 2:
            centers_2d = [[round(float(params["center"][0]), 4), round(float(params["center"][1]), 4)]]
        elif isinstance(params.get("centers"), list) and params["centers"]:
            centers_2d = [[round(float(c[0]), 4), round(float(c[1]), 4)] for c in params["centers"] if isinstance(c, (list, tuple)) and len(c) >= 2]
        elif isinstance(params.get("points_2d"), list) and params["points_2d"]:
            centers_2d = [[round(float(c[0]), 4), round(float(c[1]), 4)] for c in params["points_2d"] if isinstance(c, (list, tuple)) and len(c) >= 2]
        elif isinstance(params.get("points"), list) and params["points"] and isinstance(params["points"][0], (list, tuple)) and len(params["points"][0]) == 2:
            centers_2d = [[round(float(c[0]), 4), round(float(c[1]), 4)] for c in params["points"] if isinstance(c, (list, tuple)) and len(c) == 2]
        elif "center_u_mm" in params and "center_v_mm" in params:
            centers_2d = [[float(params["center_u_mm"]), float(params["center_v_mm"])]]
        elif "on" in params or "plane" in params:
            raise ValueError(f"Node '{node_id}': lubang pada bidang memerlukan center:[u,v] atau centers, bukan posisi default origin.")

    if centers_2d:
        diam = float(
            params.get(
                "diameter_mm",
                params.get("diameterMm", float(params.get("radius_mm", params.get("radiusMm", 5.0))) * 2.0),
            )
        )
        diam = max(0.5, round(diam, 4))
        on_raw = params.get("on", params.get("plane", "front"))
        on_sel = on_raw if isinstance(on_raw, dict) else {"name": str(on_raw or "front").strip().lower()}
        offset_mm = params.get("offset_plane_mm", params.get("plane_offset_mm"))
        pre_steps: list[dict[str, Any]] = []
        if isinstance(offset_mm, (int, float)) and abs(float(offset_mm)) > 1e-4:
            pl_ph = f"$hole_plane_{node_id}"
            off_v = float(offset_mm)
            pre_steps.append(
                {
                    "tool": "ref_plane",
                    "args": {
                        "kind": "offset",
                        "base": on_sel,
                        "offsetMm": round(abs(off_v), 4),
                        **({"flip": True} if off_v < 0 else {}),
                        "name": f"Pln_{node_id}",
                    },
                    "_bind_plane": pl_ph,
                }
            )
            on_sel = {"name": pl_ph}

        end_raw = str(params.get("end") or "through_all").strip().lower()
        cut_args: dict[str, Any] = {
            "cut": True,
            "end": "through_all_both" if end_raw in {"through_all", "through_all_both", "thru"} else "blind",
            "name": node_id,
        }
        depth = params.get("depth_mm", params.get("depthMm"))
        if cut_args["end"] == "blind" and isinstance(depth, (int, float)) and float(depth) > 0:
            cut_args["depthMm"] = round(float(depth), 4)
        if isinstance(params.get("direction"), str) and params["direction"].strip():
            cut_args["direction"] = params["direction"].strip().lower()
        elif bool(params.get("reverse", False)):
            cut_args["direction"] = "reverse"
        entities = [{"kind": "circle", "center": c, "diameterMm": diam} for c in centers_2d]
        return [
            *pre_steps,
            {"tool": "sketch_start", "args": {"on": on_sel}},
            {"tool": "sketch_add", "args": {"entities": entities}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_extrude", "args": cut_args, "_records_node": node_id},
        ]

    # Mode B: 3D points / PCD / Grid -> native SOLIDWORKS Hole Wizard (`feature_hole`)
    plane_normal = str(params.get("normal_axis") or "y").strip().lower()
    elevation = float(params.get("face_elevation_mm", 0.0))

    pts_3d: list[list[float]] = []
    if isinstance(params.get("points_3d"), list) and params["points_3d"]:
        pts_3d = [_pt3(p) for p in params["points_3d"]]
    elif isinstance(params.get("points"), list) and params["points"] and isinstance(params["points"][0], (list, tuple)) and len(params["points"][0]) >= 3:
        pts_3d = [_pt3(p) for p in params["points"]]
    elif layout == "pcd":
        pcd = max(2.0, float(params.get("pcd_mm", 70.0)))
        radius = pcd * 0.5
        count = max(1, int(params.get("count", 4)))
        start_deg = float(params.get("start_angle_deg", 0.0))
        cx2 = float(params.get("center_u_mm", 0.0))
        cy2 = float(params.get("center_v_mm", 0.0))
        for k in range(count):
            ang = math.radians(start_deg + (360.0 * k) / count)
            u = round(cx2 + radius * math.cos(ang), 4)
            v = round(cy2 + radius * math.sin(ang), 4)
            if plane_normal == "y":
                pts_3d.append([u, round(elevation, 4), v])
            elif plane_normal == "z":
                pts_3d.append([u, v, round(elevation, 4)])
            else:
                pts_3d.append([round(elevation, 4), u, v])
    elif layout == "grid":
        nx = max(1, int(params.get("count_u", 2)))
        ny = max(1, int(params.get("count_v", 2)))
        span_u = float(params.get("span_u_mm", 60.0))
        span_v = float(params.get("span_v_mm", 40.0))
        u0 = -span_u * 0.5 if nx > 1 else 0.0
        v0 = -span_v * 0.5 if ny > 1 else 0.0
        du = span_u / (nx - 1) if nx > 1 else 0.0
        dv = span_v / (ny - 1) if ny > 1 else 0.0
        for iu in range(nx):
            for iv in range(ny):
                u = round(u0 + iu * du, 4)
                v = round(v0 + iv * dv, 4)
                if plane_normal == "y":
                    pts_3d.append([u, round(elevation, 4), v])
                elif plane_normal == "z":
                    pts_3d.append([u, v, round(elevation, 4)])
                else:
                    pts_3d.append([round(elevation, 4), u, v])

    if not pts_3d:
        pts_3d = [[0.0, round(elevation, 4), 0.0]]

    raw_hole_type = str(params.get("hole_type") or "drill").strip().lower()
    hole_type = "drill" if raw_hole_type == "simple" else raw_hole_type
    raw_end = str(params.get("end") or "through_all").strip().lower()
    # A shallow circular enlargement can be concentric with an existing through hole.
    # Hole Wizard cannot select a face at that center: it is empty space. With an
    # explicit axis and coplanar centers, use an exact reference-plane pocket instead.
    axis = str(params.get("normal_axis") or "").lower().strip()
    axis_name = axis.lstrip("+-")
    diameter_arg = params.get("diameter_mm", params.get("diameterMm"))
    cb_arg = params.get("cbore_diameter_mm", params.get("cboreDiameterMm"))
    cbore_only = (hole_type == "counterbore" and type(diameter_arg) in (int,float)
        and (cb_arg is None or (type(cb_arg) in (int,float) and math.isclose(diameter_arg, cb_arg, abs_tol=1e-6))))
    if ((hole_type == "drill" or cbore_only) and raw_end == "blind" and axis_name in {"x", "y", "z"}
            and not params.get("on_face") and pts_3d):
        ai = {"x": 0, "y": 1, "z": 2}[axis_name]
        if all(math.isclose(p[ai], pts_3d[0][ai], abs_tol=1e-4) for p in pts_3d):
            depth = params.get("depth_mm", params.get("depthMm", params.get("cbore_depth_mm") if cbore_only else None))
            diameter = diameter_arg
            if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in (depth, diameter)):
                raise ValueError(f"Node '{node_id}': blind circular pocket requires positive diameter_mm and depth_mm.")
            plane = {"x": "right", "y": "top", "z": "front"}[axis_name]
            centers = {"x": lambda p: [-p[2], p[1]], "y": lambda p: [p[0], -p[2]],
                       "z": lambda p: [p[0], p[1]]}[axis_name]
            return expand_hole_pattern({**node, "params": {"on": plane,
                "offset_plane_mm": pts_3d[0][ai], "centers": [centers(p) for p in pts_3d],
                "diameter_mm": diameter, "depth_mm": depth, "end": "blind",
                "direction": params.get("direction") or ("normal" if axis.startswith("-") else "reverse")}})
    # Horizontal through-all drill holes with explicit normal_axis ('x' or 'z') frequently receive mid-wall
    # 3D coordinates (e.g. [-7, 24, 23], [7, 24, 23] inside a twin-wall clevis) where Hole Wizard cannot pick
    # an outer face. Converting to a deduplicated 2D circular through_all_both cut guarantees clean cutting.
    if (hole_type == "drill" and raw_end in {"through_all", "through_all_both", "thru"}
            and axis_name in {"x", "z"} and not params.get("on_face") and pts_3d
            and type(diameter_arg) in (int, float) and float(diameter_arg) > 0):
        plane = "right" if axis_name == "x" else "front"
        proj_fn = (lambda p: [round(-p[2], 4), round(p[1], 4)]) if axis_name == "x" else (lambda p: [round(p[0], 4), round(p[1], 4)])
        dedup_centers: list[list[float]] = []
        for p in pts_3d:
            c2 = proj_fn(p)
            if not any(math.isclose(c2[0], q[0], abs_tol=1e-3) and math.isclose(c2[1], q[1], abs_tol=1e-3) for q in dedup_centers):
                dedup_centers.append(c2)
        return expand_hole_pattern({**node, "params": {"on": plane, "centers": dedup_centers,
            "diameter_mm": float(diameter_arg), "end": "through_all_both"}})
    normalized_end = "blind" if raw_end == "blind" else "through_all"
    hole_args: dict[str, Any] = {
        "points": pts_3d,
        "type": hole_type,
        "end": normalized_end,
        "name": node_id,
    }
    # IMPORTANT: Only set `face` when explicitly provided! Leaving `face` omitted lets C#
    # `PartFeatureTools.FeatureHole` auto-select the exact planar face underneath each [x, y, z] point
    # (preventing `extreme: "+y"` from erroneously grabbing the top of a tall lug on stepped brackets!).
    face_sel = params.get("on_face")
    if isinstance(face_sel, dict) and face_sel:
        hole_args["face"] = face_sel
    if "diameter_mm" in params or "diameterMm" in params:
        hole_args["diameterMm"] = round(float(params.get("diameter_mm", params.get("diameterMm"))), 4)
    if "size" in params:
        hole_args["size"] = str(params["size"])
    if "depth_mm" in params and hole_args["end"] == "blind":
        hole_args["depthMm"] = round(float(params["depth_mm"]), 4)
    if "cbore_diameter_mm" in params:
        hole_args["cboreDiameterMm"] = round(float(params["cbore_diameter_mm"]), 4)
    if "cbore_depth_mm" in params:
        hole_args["cboreDepthMm"] = round(float(params["cbore_depth_mm"]), 4)

    return [{"tool": "feature_hole", "args": hole_args, "_records_node": node_id}]


def expand_sweep_cable_or_tube(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `sweep_cable_or_tube` (or hollow circular `sweep`) into a path sketch + outer `feature_sweep` (+ optional inner `cut` sweep)."""
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or params.get("on") or "top").strip().lower()
    diam = max(0.5, float(params.get("outer_diameter_mm", params.get("diameter_mm", params.get("circularProfileDiameterMm", 6.5)))))
    raw_path_ents = params.get("path_entities", params.get("entities"))
    if isinstance(raw_path_ents, list) and raw_path_ents:
        from .compiler import normalize_sketch_entities
        path_entities = normalize_sketch_entities(raw_path_ents)
    else:
        path_pts = [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in (params.get("path_points") or params.get("points") or [[0, 0], [30, 15], [65, 5]])]
        path_entities = [{"kind": "spline", "points": path_pts}]

    from .compiler import _compile_sketch_target
    plane_steps, on_sel, desired_frame = _compile_sketch_target({**params, "plane": plane}, node_id)

    is_cut = bool(params.get("cut", False))
    path_placeholder = f"$sweep_path_{node_id}"
    sweep_args: dict[str, Any] = {
        "path": {"name": path_placeholder},
        "circularProfileDiameterMm": round(diam, 4),
        "name": node_id,
    }
    if is_cut:
        sweep_args["cut"] = True
    elif node.get("merge") is not None:
        sweep_args["merge"] = bool(node["merge"])

    sk_start_step: dict[str, Any] = {"tool": "sketch_start", "args": {"on": copy.deepcopy(on_sel)}, "_bind_sketch": path_placeholder}
    if desired_frame is not None:
        sk_start_step["_desired_frame"] = desired_frame

    steps: list[dict[str, Any]] = [
        *plane_steps,
        sk_start_step,
        {"tool": "sketch_add", "args": {"entities": copy.deepcopy(path_entities)}},
        {"tool": "sketch_finish", "args": {}},
        {"tool": "feature_sweep", "args": sweep_args, "_records_node": node_id},
    ]

    # C# `feature_sweep` does not support `thinMm`: synthesize an exact coaxial `cut=True` circular sweep for hollow tubes/spouts!
    if not is_cut:
        bore_raw = params.get("bore_diameter_mm", params.get("inner_diameter_mm"))
        wall_raw = params.get("thin_wall_mm", params.get("wall_mm"))
        inner_d = 0.0
        if isinstance(bore_raw, (int, float)) and not isinstance(bore_raw, bool) and float(bore_raw) > 0.5:
            inner_d = float(bore_raw)
        elif isinstance(wall_raw, (int, float)) and not isinstance(wall_raw, bool) and float(wall_raw) > 0.2:
            inner_d = diam - 2.0 * float(wall_raw)
        if 0.5 < inner_d < diam - 0.4:
            bore_path_ph = f"$sweep_bore_path_{node_id}"
            bore_sk_step: dict[str, Any] = {"tool": "sketch_start", "args": {"on": copy.deepcopy(on_sel)}, "_bind_sketch": bore_path_ph}
            if desired_frame is not None:
                bore_sk_step["_desired_frame"] = desired_frame
            steps.extend(
                [
                    bore_sk_step,
                    {"tool": "sketch_add", "args": {"entities": copy.deepcopy(path_entities)}},
                    {"tool": "sketch_finish", "args": {}},
                    {
                        "tool": "feature_sweep",
                        "args": {
                            "path": {"name": bore_path_ph},
                            "circularProfileDiameterMm": round(inner_d, 4),
                            "cut": True,
                            "name": f"{node_id}_Bore",
                        },
                    },
                ]
            )

    return steps


def expand_through_slot_or_groove(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `through_slot_or_groove` into a clean rectangular or rounded through-cut across the 3rd axis.

    Eliminates common CAD bugs on underside notches, keyways, and relief grooves:
    - Places the sketch directly on the canonical plane (`front`, `right`, or `top`) with no stray blind back-face offset.
    - Defaults to `end: "through_all_both"` so the groove cleanly cuts through the entire part width/thickness symmetrically.
    - Supports both `(start_u_mm, width_u_mm)` / `(start_v_mm, height_v_mm)` and `(center_u_mm, width_u_mm)` / `(u1_mm, u2_mm)`.
    """
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or params.get("on") or "front").strip().lower()

    def _num(*keys: str) -> float | None:
        for k in keys:
            val = params.get(k)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                return float(val)
        return None

    # Resolve horizontal interval [u1, u2] in sketch coordinates
    u1_raw = _num("u1_mm", "x1_mm")
    u2_raw = _num("u2_mm", "x2_mm")
    w_u = _num("width_u_mm", "width_mm", "slot_width_mm")
    start_u = _num("start_u_mm", "start_x_mm", "x_start_mm")
    center_u = _num("center_u_mm", "center_x_mm")
    if u1_raw is not None and u2_raw is not None:
        u1, u2 = min(u1_raw, u2_raw), max(u1_raw, u2_raw)
    elif start_u is not None and w_u is not None and w_u > 0:
        u1, u2 = start_u, start_u + w_u
    elif center_u is not None and w_u is not None and w_u > 0:
        u1, u2 = center_u - w_u * 0.5, center_u + w_u * 0.5
    elif w_u is not None and w_u > 0:
        u1, u2 = -w_u * 0.5, w_u * 0.5
    else:
        u1, u2 = -5.0, 5.0

    # Resolve vertical interval [v1, v2] in sketch coordinates
    v1_raw = _num("v1_mm", "y1_mm")
    v2_raw = _num("v2_mm", "y2_mm")
    h_v = _num("height_v_mm", "height_mm", "depth_v_mm", "slot_height_mm")
    start_v = _num("start_v_mm", "start_y_mm", "y_start_mm")
    center_v = _num("center_v_mm", "center_y_mm")
    if v1_raw is not None and v2_raw is not None:
        v1, v2 = min(v1_raw, v2_raw), max(v1_raw, v2_raw)
    elif start_v is not None and h_v is not None and h_v > 0:
        v1, v2 = start_v, start_v + h_v
    elif center_v is not None and h_v is not None and h_v > 0:
        v1, v2 = center_v - h_v * 0.5, center_v + h_v * 0.5
    elif h_v is not None and h_v > 0:
        v1, v2 = 0.0, h_v
    else:
        v1, v2 = 0.0, 5.0

    u1, u2 = round(u1, 4), round(u2, 4)
    v1, v2 = round(v1, 4), round(v2, 4)
    w_box = round(max(0.2, u2 - u1), 4)
    h_box = round(max(0.2, v2 - v1), 4)
    cx = round((u1 + u2) * 0.5, 4)
    cy = round((v1 + v2) * 0.5, 4)
    r_corner = float(params.get("corner_radius_mm") or 0.0)

    entities: list[dict[str, Any]] = []
    if r_corner > 0.15 and r_corner < min(w_box * 0.5, h_box * 0.5) - 0.05:
        r = round(r_corner, 4)
        hw, hh = round(w_box * 0.5, 4), round(h_box * 0.5, 4)
        entities.extend(
            [
                {"kind": "line", "from": [round(cx - hw + r, 4), round(cy - hh, 4)], "to": [round(cx + hw - r, 4), round(cy - hh, 4)]},
                {"kind": "arc", "center": [round(cx + hw - r, 4), round(cy - hh + r, 4)], "radiusMm": r, "startDeg": 270.0, "endDeg": 360.0},
                {"kind": "line", "from": [round(cx + hw, 4), round(cy - hh + r, 4)], "to": [round(cx + hw, 4), round(cy + hh - r, 4)]},
                {"kind": "arc", "center": [round(cx + hw - r, 4), round(cy + hh - r, 4)], "radiusMm": r, "startDeg": 0.0, "endDeg": 90.0},
                {"kind": "line", "from": [round(cx + hw - r, 4), round(cy + hh, 4)], "to": [round(cx - hw + r, 4), round(cy + hh, 4)]},
                {"kind": "arc", "center": [round(cx - hw + r, 4), round(cy + hh - r, 4)], "radiusMm": r, "startDeg": 90.0, "endDeg": 180.0},
                {"kind": "line", "from": [round(cx - hw, 4), round(cy + hh - r, 4)], "to": [round(cx - hw, 4), round(cy - hh + r, 4)]},
                {"kind": "arc", "center": [round(cx - hw + r, 4), round(cy - hh + r, 4)], "radiusMm": r, "startDeg": 180.0, "endDeg": 270.0},
            ]
        )
    else:
        entities.append({"kind": "rectangle", "corners": [[u1, v1], [u2, v2]]})

    steps: list[dict[str, Any]] = []
    offset_mm = _num("offset_plane_mm", "plane_offset_mm")
    end_raw = str(params.get("end") or "through_all_both").strip().lower()
    depth_cut = _num("depth_mm", "cut_depth_mm")
    is_partial_blind = end_raw == "blind" and depth_cut is not None and depth_cut > 0

    if is_partial_blind and offset_mm is not None and abs(offset_mm) > 1e-4:
        pl_ph = f"$groove_plane_{node_id}"
        steps.append(
            {
                "tool": "ref_plane",
                "args": {
                    "kind": "offset",
                    "base": {"name": plane},
                    "offsetMm": round(abs(offset_mm), 4),
                    **({"flip": True} if offset_mm < 0 else {}),
                    "name": f"Pln_{node_id}",
                },
                "_bind_plane": pl_ph,
            }
        )
        on_sel: dict[str, Any] = {"name": pl_ph}
    else:
        on_sel = {"name": plane}

    cut_args: dict[str, Any] = {
        "cut": True,
        "name": node_id,
    }
    if is_partial_blind and depth_cut is not None:
        cut_args["end"] = "mid_plane" if bool(params.get("mid_plane", False)) else "blind"
        cut_args["depthMm"] = round(depth_cut, 4)
        if isinstance(params.get("direction"), str) and params["direction"].strip():
            cut_args["direction"] = params["direction"].strip().lower()
        elif bool(params.get("reverse", False)):
            cut_args["direction"] = "reverse"
    else:
        cut_args["end"] = "through_all_both"

    steps.extend(
        [
            {"tool": "sketch_start", "args": {"on": on_sel}},
            {"tool": "sketch_add", "args": {"entities": entities}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_extrude", "args": cut_args, "_records_node": node_id},
        ]
    )
    return steps


def expand_vertical_cylindrical_hub(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `vertical_cylindrical_hub` into an exact vertical (+Y) cylindrical boss + bore + counterbores + ISO keyway.

    Sketches on `top` plane (`sketch_x = +X_model`, `sketch_y = -Z_model`) and extrudes along `+Y`:
    - Outer cylinder `outer_diameter_mm` from `base_y_mm` to `base_y_mm + height_mm`
    - Optional through bore `bore_diameter_mm` (`through_all_both`)
    - Optional `top_counterbore: {diameter_mm, depth_mm}` (cuts `-y` from top `base_y + height`)
    - Optional `bottom_counterbore: {diameter_mm, depth_mm}` (cuts `+y` from bottom `base_y`)
    - Optional `keyway: {width_mm, across_bore_mm | radial_depth_mm, direction: "+x"|"-x"|"+z"|"-z"}`
      using exact ISO across-bore math: `reach = across_bore_mm - bore_diameter_mm / 2` (e.g. `41 - 19 = 22 mm`).
    """
    params = node["params"]
    node_id = node["id"]
    cx_model = float(params.get("center_x_mm", params.get("x_mm", 0.0)))
    cz_model = float(params.get("center_z_mm", params.get("z_mm", 0.0)))
    # Top Plane sketch mapping: sketch_x = +X_model, sketch_y = -Z_model
    # Keep the analytical center identical to adjoining three-point arcs. Rounding
    # here creates micron-scale sliver intersections when a boss merges with a web.
    sk_x = cx_model
    sk_y = -cz_model

    base_y = float(params.get("base_y_mm", 0.0))
    top_y_explicit = params.get("top_y_mm", params.get("top_v_mm"))
    if isinstance(top_y_explicit, (int, float)) and float(top_y_explicit) > base_y + 0.5 and "height_mm" not in params:
        height = round(float(top_y_explicit) - base_y, 4)
    else:
        height = max(0.5, float(params.get("height_mm", params.get("depth_mm", 50.0))))
    outer_d = max(2.0, float(params.get("outer_diameter_mm", params.get("diameter_mm", 60.0))))
    bore_d = max(0.0, float(params.get("bore_diameter_mm", 0.0)))
    merge_boss = True if node.get("merge") is None else bool(node["merge"])

    steps: list[dict[str, Any]] = []

    def _plane_at_y(y_val: float, tag: str) -> dict[str, Any]:
        if abs(y_val) <= 1e-4:
            return {"name": "top"}
        pl_ph = f"$hub_plane_{node_id}_{tag}"
        steps.append(
            {
                "tool": "ref_plane",
                "args": {
                    "kind": "offset",
                    "base": {"name": "top"},
                    "offsetMm": round(abs(y_val), 4),
                    **({"flip": True} if y_val < 0 else {}),
                    "name": f"Pln_{node_id}_{tag}",
                },
                "_bind_plane": pl_ph,
            }
        )
        return {"name": pl_ph}

    # 1. Outer vertical cylinder boss (+Y)
    base_sel = _plane_at_y(base_y, "base")
    steps.extend(
        [
            {"tool": "sketch_start", "args": {"on": base_sel}},
            {"tool": "sketch_add", "args": {"entities": [{"kind": "circle", "center": [sk_x, sk_y], "diameterMm": round(outer_d, 4)}]}},
            {"tool": "sketch_finish", "args": {}},
            {
                "tool": "feature_extrude",
                "args": {
                    "cut": False,
                    "end": "blind",
                    "depthMm": round(height, 4),
                    "direction": "+y",
                    "merge": merge_boss,
                    "name": node_id,
                },
                "_records_node": node_id,
            },
        ]
    )

    # 2. Optional through bore
    if bore_d > 0.2 and bore_d < outer_d - 0.5:
        steps.extend(
            [
                {"tool": "sketch_start", "args": {"on": {"name": "top"}}},
                {"tool": "sketch_add", "args": {"entities": [{"kind": "circle", "center": [sk_x, sk_y], "diameterMm": round(bore_d, 4)}]}},
                {"tool": "sketch_finish", "args": {}},
                {
                    "tool": "feature_extrude",
                    "args": {
                        "cut": True,
                        "end": "through_all_both",
                        "name": f"{node_id}_Bore",
                    },
                },
            ]
        )

    # 3. Optional top counterbore (cuts -Y from top face)
    top_cb = params.get("top_counterbore")
    if isinstance(top_cb, dict):
        cb_d = float(top_cb.get("diameter_mm", top_cb.get("diameterMm", 0.0)))
        cb_depth = float(top_cb.get("depth_mm", top_cb.get("depthMm", 0.0)))
        if cb_d > 0.2 and cb_depth > 0.1 and cb_d < outer_d - 0.4:
            top_sel = _plane_at_y(base_y + height, "topcb")
            steps.extend(
                [
                    {"tool": "sketch_start", "args": {"on": top_sel}},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "circle", "center": [sk_x, sk_y], "diameterMm": round(cb_d, 4)}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {
                        "tool": "feature_extrude",
                        "args": {
                            "cut": True,
                            "end": "blind",
                            "depthMm": round(cb_depth, 4),
                            "direction": "-y",
                            "name": f"{node_id}_TopCBore",
                        },
                    },
                ]
            )

    # 4. Optional bottom counterbore (cuts +Y from bottom datum face)
    bot_cb = params.get("bottom_counterbore")
    if isinstance(bot_cb, dict):
        cb_d = float(bot_cb.get("diameter_mm", bot_cb.get("diameterMm", 0.0)))
        cb_depth = float(bot_cb.get("depth_mm", bot_cb.get("depthMm", 0.0)))
        if cb_d > 0.2 and cb_depth > 0.1 and cb_d < outer_d - 0.4:
            bot_y_cb = 0.0 if base_y > 0.0 else base_y
            bot_sel = _plane_at_y(bot_y_cb, "botcb") if abs(bot_y_cb) > 1e-4 else {"name": "top"}
            steps.extend(
                [
                    {"tool": "sketch_start", "args": {"on": bot_sel}},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "circle", "center": [sk_x, sk_y], "diameterMm": round(cb_d, 4)}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {
                        "tool": "feature_extrude",
                        "args": {
                            "cut": True,
                            "end": "blind",
                            "depthMm": round(cb_depth, 4),
                            "direction": "+y",
                            "name": f"{node_id}_BotCBore",
                        },
                    },
                ]
            )

    # 5. Optional ISO internal keyway (exact across-bore math: reach = across_bore_mm - bore_d/2)
    kw = params.get("keyway")
    if isinstance(kw, dict):
        kw_w = float(kw.get("width_mm", kw.get("widthMm", 0.0)))
        if kw_w > 0.2:
            bore_r = (bore_d * 0.5) if bore_d > 0.2 else (outer_d * 0.25)
            across = kw.get("across_bore_mm", kw.get("acrossBoreMm"))
            rad_depth = kw.get("radial_depth_mm", kw.get("depth_mm"))
            if isinstance(across, (int, float)) and float(across) > bore_r:
                reach = float(across) - bore_r
            elif isinstance(rad_depth, (int, float)) and float(rad_depth) > 0.1:
                reach = bore_r + float(rad_depth)
            else:
                reach = bore_r + 3.0
            # Clamp strictly inside outer wall so keyway never breaches cylinder exterior
            reach = min(reach, outer_d * 0.5 - 1.5)
            kw_dir = str(kw.get("direction") or "+x").strip().lower()
            hw = round(kw_w * 0.5, 4)
            if kw_dir == "-x":
                corners = [[round(sk_x - reach, 4), round(sk_y - hw, 4)], [round(sk_x, 4), round(sk_y + hw, 4)]]
            elif kw_dir == "+z":
                # +Z model is -Y on Top Plane sketch
                corners = [[round(sk_x - hw, 4), round(sk_y - reach, 4)], [round(sk_x + hw, 4), round(sk_y, 4)]]
            elif kw_dir == "-z":
                # -Z model is +Y on Top Plane sketch
                corners = [[round(sk_x - hw, 4), round(sk_y, 4)], [round(sk_x + hw, 4), round(sk_y + reach, 4)]]
            else:
                corners = [[round(sk_x, 4), round(sk_y - hw, 4)], [round(sk_x + reach, 4), round(sk_y + hw, 4)]]
            steps.extend(
                [
                    {"tool": "sketch_start", "args": {"on": {"name": "top"}}},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "rectangle", "corners": corners}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {
                        "tool": "feature_extrude",
                        "args": {
                            "cut": True,
                            "end": "through_all_both",
                            "name": f"{node_id}_Keyway",
                        },
                    },
                ]
            )

    # 6. Optional top axial open slot (e.g. split clamp boss / slotted collar: slot_width_mm=6, slot_height_mm=10)
    slot_w_raw = params.get("slot_width_mm", params.get("width_mm"))
    slot_h_raw = params.get("slot_height_mm", params.get("slot_depth_mm", params.get("cut_depth_mm")))
    if isinstance(slot_w_raw, (int, float)) and float(slot_w_raw) > 0.4 and isinstance(slot_h_raw, (int, float)) and float(slot_h_raw) > 0.4:
        sw = round(float(slot_w_raw), 4)
        sh = round(min(float(slot_h_raw), height - 0.5), 4)
        if sh > 0.2 and sw < outer_d - 0.5:
            top_slot_sel = _plane_at_y(base_y + height, "topslot")
            r_reach = round(outer_d * 0.5 + 2.0, 4)
            hw_s = round(sw * 0.5, 4)
            slot_dir = str(params.get("slot_direction") or "-z").strip().lower()
            if slot_dir in {"both", "through"}:
                s_corners = [[round(sk_x - hw_s, 4), round(sk_y - r_reach, 4)], [round(sk_x + hw_s, 4), round(sk_y + r_reach, 4)]]
            elif slot_dir == "+z":
                s_corners = [[round(sk_x - hw_s, 4), round(sk_y - r_reach, 4)], [round(sk_x + hw_s, 4), round(sk_y, 4)]]
            elif slot_dir == "+x":
                s_corners = [[round(sk_x, 4), round(sk_y - hw_s, 4)], [round(sk_x + r_reach, 4), round(sk_y + hw_s, 4)]]
            elif slot_dir == "-x":
                s_corners = [[round(sk_x - r_reach, 4), round(sk_y - hw_s, 4)], [round(sk_x, 4), round(sk_y + hw_s, 4)]]
            else:
                # Default `-z` (front wall, which is `+y` on Top Plane sketch!)
                s_corners = [[round(sk_x - hw_s, 4), round(sk_y, 4)], [round(sk_x + hw_s, 4), round(sk_y + r_reach, 4)]]
            steps.extend(
                [
                    {"tool": "sketch_start", "args": {"on": top_slot_sel}},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "rectangle", "corners": s_corners}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {
                        "tool": "feature_extrude",
                        "args": {
                            "cut": True,
                            "end": "blind",
                            "depthMm": sh,
                            "direction": "-y",
                            "name": f"{node_id}_TopSlot",
                        },
                    },
                ]
            )

    return steps


def expand_open_u_slot_cut(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand `open_u_slot_cut` into an exact open-sided U-slot (2 straight walls + R=width/2 semicircle) cut.

    Eliminates horizontal-vs-vertical slot inversion and reversed blind-cut bugs (e.g. Drawing 151 fork slot:
    width 19 mm, depth 25 mm down from Y=75, R9.5 bottom, cut +X across X=[47.25..75.25]).
    """
    params = node["params"]
    node_id = node["id"]
    plane = str(params.get("plane") or params.get("on") or "right").strip().lower()

    width = max(0.5, float(params.get("width_mm", params.get("slot_width_mm", 19.0))))
    r = round(width * 0.5, 4)
    center_u = float(params.get("center_u_mm", params.get("center_x_mm", 0.0) if plane in {"front", "top"} else 0.0))
    offset_mm = params.get("offset_plane_mm", params.get("plane_offset_mm"))
    cut_depth = params.get("cut_depth_mm", params.get("extrude_depth_mm"))
    center_depth_raw = params.get("center_depth_v_mm", params.get("depth_to_center_mm"))
    if isinstance(center_depth_raw, (int, float)) and not isinstance(center_depth_raw, bool) and float(center_depth_raw) > 0:
        depth_v = max(r + 0.2, float(center_depth_raw) + r)
    else:
        tv_fb = params.get("open_edge_v_mm", params.get("top_v_mm"))
        bv_fb = params.get("base_v_mm", params.get("bottom_v_mm"))
        default_inplane_v = 22.0 if (plane == "top" and isinstance(cut_depth, (int, float)) and float(cut_depth) > 0) else 25.0
        span_fb = abs(float(tv_fb) - float(bv_fb)) if isinstance(tv_fb, (int, float)) and isinstance(bv_fb, (int, float)) else default_inplane_v
        depth_v = max(
            r + 0.2,
            float(
                params.get(
                    "total_depth_v_mm",
                    params.get(
                        "depth_v_mm",
                        params.get(
                            "slot_depth_mm",
                            params.get("depth_mm", params.get("height_mm", params.get("slot_height_mm", params.get("height_v_mm", span_fb)))),
                        ),
                    ),
                )
            ),
        )
    default_open_edge = 20.0 if plane == "top" else 75.0
    open_edge_v = float(params.get("open_edge_v_mm", params.get("top_v_mm", default_open_edge)))
    open_side = str(params.get("open_side") or "+v").strip().lower()
    overcut = 2.0

    u_left = round(center_u - r, 4)
    u_right = round(center_u + r, 4)
    if open_side in {"-v", "bottom", "down"}:
        v_open = round(open_edge_v - overcut, 4)
        v_tip = round(open_edge_v + depth_v, 4)
        v_arc_c = round(v_tip - r, 4)
        entities = [
            {"kind": "line", "from": [u_left, v_open], "to": [u_right, v_open]},
            {"kind": "line", "from": [u_right, v_open], "to": [u_right, v_arc_c]},
            {"kind": "arc", "start": [u_right, v_arc_c], "mid": [round(center_u, 4), v_tip], "end": [u_left, v_arc_c]},
            {"kind": "line", "from": [u_left, v_arc_c], "to": [u_left, v_open]},
        ]
    else:
        v_open = round(open_edge_v + overcut, 4)
        v_tip = round(open_edge_v - depth_v, 4)
        v_arc_c = round(v_tip + r, 4)
        entities = [
            {"kind": "line", "from": [u_left, v_open], "to": [u_right, v_open]},
            {"kind": "line", "from": [u_right, v_open], "to": [u_right, v_arc_c]},
            {"kind": "arc", "start": [u_right, v_arc_c], "mid": [round(center_u, 4), v_tip], "end": [u_left, v_arc_c]},
            {"kind": "line", "from": [u_left, v_arc_c], "to": [u_left, v_open]},
        ]

    steps: list[dict[str, Any]] = []
    end_raw = str(params.get("end") or ("blind" if isinstance(cut_depth, (int, float)) and float(cut_depth) > 0 else "through_all_both")).strip().lower()

    if isinstance(offset_mm, (int, float)) and abs(float(offset_mm)) > 1e-4:
        pl_ph = f"$uslot_plane_{node_id}"
        off_v = float(offset_mm)
        steps.append(
            {
                "tool": "ref_plane",
                "args": {
                    "kind": "offset",
                    "base": {"name": plane},
                    "offsetMm": round(abs(off_v), 4),
                    **({"flip": True} if off_v < 0 else {}),
                    "name": f"Pln_{node_id}",
                },
                "_bind_plane": pl_ph,
            }
        )
        on_sel: dict[str, Any] = {"name": pl_ph}
    else:
        on_sel = {"name": plane}

    cut_args: dict[str, Any] = {"cut": True, "name": node_id}
    if end_raw == "blind" and isinstance(cut_depth, (int, float)) and float(cut_depth) > 0:
        cut_args["end"] = "blind"
        cut_args["depthMm"] = round(float(cut_depth), 4)
        raw_dir = params.get("direction")
        if isinstance(raw_dir, str) and raw_dir.strip():
            cut_args["direction"] = raw_dir.strip().lower()
        elif bool(params.get("reverse", False)):
            cut_args["direction"] = "reverse"
        elif plane == "top" and isinstance(offset_mm, (int, float)) and float(offset_mm) > 0.5:
            # Cap-plane slot at Y = offset_mm > 0 must cut downward (-Y) into the boss, never upward into empty air!
            cut_args["direction"] = "-y"
        else:
            # Default explicitly along positive plane normal so SOLIDWORKS never flips backwards!
            cut_args["direction"] = {"right": "+x", "front": "+z", "top": "+y"}.get(plane, "normal")
    else:
        cut_args["end"] = "through_all_both"

    steps.extend(
        [
            {"tool": "sketch_start", "args": {"on": on_sel}},
            {"tool": "sketch_add", "args": {"entities": entities}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_extrude", "args": cut_args, "_records_node": node_id},
        ]
    )
    return steps
