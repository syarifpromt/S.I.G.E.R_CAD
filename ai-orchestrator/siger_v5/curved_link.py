"""Analytical two-eye link geometry. Coordinates below are TOP sketch X,-Z."""
from __future__ import annotations

import math
from typing import Any


def _positive(p: dict, key: str) -> float:
    v = p.get(key)
    if type(v) not in (int, float) or not math.isfinite(v) or v <= 0:
        raise ValueError(f"curved_eye_link: {key} harus angka positif finite.")
    return float(v)


def _intersections(a, ra, b, rb):
    dx, dy = b[0]-a[0], b[1]-a[1]
    d = math.hypot(dx, dy)
    if d <= 1e-9 or d > ra+rb or d < abs(ra-rb):
        raise ValueError("Radius link tidak memiliki solusi tangensi; baca ulang callout dan jarak pusat.")
    t = (ra*ra-rb*rb+d*d)/(2*d)
    h = math.sqrt(max(0., ra*ra-t*t))
    x, y = a[0]+t*dx/d, a[1]+t*dy/d
    return [(x-h*dy/d, y+h*dx/d), (x+h*dy/d, y-h*dx/d)]


def _radial(c, p, r):
    d = math.dist(c, p)
    return (c[0]+(p[0]-c[0])*r/d, c[1]+(p[1]-c[1])*r/d)


def _arc(c, r, start, end, via=None):
    a = math.atan2(start[1]-c[1], start[0]-c[0])
    b = math.atan2(end[1]-c[1], end[0]-c[0])
    sweep = (b-a+math.pi) % (2*math.pi)-math.pi
    if via is not None:
        q = math.atan2(via[1]-c[1], via[0]-c[0])
        ccw = (b-a) % (2*math.pi)
        sweep = ccw if (q-a) % (2*math.pi) < ccw else ccw-2*math.pi
    mid = (c[0]+r*math.cos(a+sweep/2), c[1]+r*math.sin(a+sweep/2))
    return {"kind": "arc", "start": list(start), "mid": list(mid), "end": list(end)}


def solve_curved_link(params: dict[str, Any]) -> dict[str, Any]:
    """Solve tangent arcs and four opening blends from dimensions, never pixel samples."""
    p = params
    for side in ("left","right"):
        if _positive(p,f"{side}_bore_diameter_mm") >= _positive(p,f"{side}_outer_diameter_mm"):
            raise ValueError("Diameter bore harus lebih kecil dari diameter luar mata.")
    d = _positive(p, "center_distance_mm")
    r1, r2 = _positive(p, "left_outer_diameter_mm")/2, _positive(p, "right_outer_diameter_mm")/2
    rt, rb = _positive(p, "upper_radius_mm"), _positive(p, "lower_radius_mm")
    w, f = _positive(p, "web_width_mm"), _positive(p, "opening_fillet_mm")
    depth, web = _positive(p, "eye_thickness_mm"), _positive(p, "web_thickness_mm")
    if d <= r1+r2 or rt <= max(r1,r2)+w+f or web > depth:
        raise ValueError("Dimensi link tidak konsisten (mata, radius, atau ketebalan web).")
    # Unequal radii: overall midpoint is NOT the midpoint of the eye centers.
    length = r1+d+r2
    b1, b2 = (-length/2+r1, 0.), (length/2-r2, 0.)
    ct = min(_intersections(b1, rt-r1, b2, rt-r2), key=lambda c:c[1])
    cb = min(_intersections(b1, rb+r1, b2, rb+r2), key=lambda c:c[1])
    t1, t2 = _radial(ct,b1,rt), _radial(ct,b2,rt)
    l1, l2 = _radial(cb,b1,rb), _radial(cb,b2,rb)
    outer = [_arc(ct,rt,t1,t2), _arc(b2,r2,t2,l2,(b2[0]+r2,0)),
             _arc(cb,rb,l2,l1), _arc(b1,r1,l1,t1,(b1[0]-r1,0))]
    ri_top, ri_bottom = rt-w, rb+w
    corners = []
    for boss, r, side in [(b1,r1,1),(b2,r2,-1)]:
        for c, radius, offset in [(ct,ri_top,-f),(cb,ri_bottom,f)]:
            candidates = _intersections(boss,r+f,c,radius+offset)
            fc = max(candidates,key=lambda q:side*(q[0]-boss[0]))
            if not b1[0] < fc[0] < b2[0]:
                raise ValueError("Fillet bukaan link tidak muat di antara kedua mata.")
            corners.append((fc,_radial(boss,fc,r),_radial(c,fc,radius)))
    lt, lb, rr_t, rr_b = corners
    opening = [
        _arc(ct,ri_top,lt[2],rr_t[2]), _arc(rr_t[0],f,rr_t[2],rr_t[1]),
        _arc(b2,r2,rr_t[1],rr_b[1]),
        _arc(rr_b[0],f,rr_b[1],rr_b[2]), _arc(cb,ri_bottom,rr_b[2],lb[2]),
        _arc(lb[0],f,lb[2],lb[1]), _arc(b1,r1,lb[1],lt[1]),
        _arc(lt[0],f,lt[1],lt[2]),
    ]
    # Arc extrema, not bore/keyway dimensions, determine the silhouette envelope.
    top = max(r1,r2,ct[1]+rt)
    bottom = min(-r1,-r2)
    shift = (top+bottom)/2
    for ent in outer+opening:
        for key in ("start","mid","end"):
            ent[key][1] -= shift
    transitions = []
    for boss,r,start,end in ((b1,r1,t1,lt[1]),(b1,r1,lb[1],l1),
                             (b2,r2,t2,rr_t[1]),(b2,r2,rr_b[1],l2)):
        mid = _arc(boss,r,start,end)["mid"]
        for y in ((depth-web)/2,(depth+web)/2):
            transitions.append([mid[0],y,-(mid[1]-shift)])
    return {"left_center_x_mm":b1[0], "right_center_x_mm":b2[0],
            "eye_center_z_mm":shift,
            "envelope_mm":{"x":length,"y":depth,"z":top-bottom},
            "outer_entities":outer, "opening_entities":opening,
            "transition_edge_candidates_mm":transitions,
            "upper_arc_center":list(ct), "lower_arc_center":list(cb)}


def expand_curved_eye_link(node: dict[str, Any]) -> list[dict[str, Any]]:
    """One native solid: exact curved web, two eyes, through bores and ISO keyway."""
    from .parametric_macros import expand_vertical_cylindrical_hub
    p, name = node["params"], node["id"]
    geo = solve_curved_link(p)
    web, depth = p["web_thickness_mm"], p["eye_thickness_mm"]
    steps = []
    on = {"name":"top"}
    if depth > web:
        plane = f"$link_plane_{name}"
        steps.append({"tool":"ref_plane","args":{"kind":"offset","base":on,
                     "offsetMm":(depth-web)/2,"name":f"Pln_{name}"},"_bind_plane":plane})
        on = {"name":plane}
    steps.extend([
        {"tool":"sketch_start","args":{"on":on}},
        {"tool":"sketch_add","args":{"entities":geo["outer_entities"]+geo["opening_entities"]}},
        {"tool":"sketch_finish","args":{}},
        {"tool":"feature_extrude","args":{"depthMm":web,"direction":"+y","merge":True,"name":name},"_records_node":name},
    ])
    for side in ("left","right"):
        hp = {"center_x_mm":geo[f"{side}_center_x_mm"],"center_z_mm":geo["eye_center_z_mm"],"height_mm":depth,
              "outer_diameter_mm":p[f"{side}_outer_diameter_mm"],
              "bore_diameter_mm":_positive(p,f"{side}_bore_diameter_mm")}
        if hp["bore_diameter_mm"] >= hp["outer_diameter_mm"]:
            raise ValueError("Diameter bore harus lebih kecil dari diameter luar mata.")
        if side == "left" and isinstance(p.get("keyway"),dict):
            kw = p["keyway"]
            across = _positive(kw,"across_bore_mm")
            width = _positive(kw,"width_mm")
            if width >= hp["bore_diameter_mm"] or kw.get("direction","-z") not in {"+z","-z"}:
                raise ValueError("Keyway link memerlukan lebar di bawah diameter bore dan arah +z/-z.")
            if not hp["bore_diameter_mm"] < across < (hp["outer_diameter_mm"]+hp["bore_diameter_mm"])/2:
                raise ValueError("Keyway harus melewati dinding bore tanpa menembus diameter luar.")
            reach = across-hp["bore_diameter_mm"]/2
            if reach > hp["outer_diameter_mm"]/2-1.5 or math.hypot(reach,width/2) >= hp["outer_diameter_mm"]/2:
                raise ValueError("Keyway terlalu dekat diameter luar; ukuran sumber tidak boleh di-clamp diam-diam.")
            hp["keyway"] = {**kw,"direction":kw.get("direction","-z")}
        steps.extend(expand_vertical_cylindrical_hub({"id":f"{name}_{side}","params":hp,"merge":True}))
    return steps
