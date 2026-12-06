"""Recognize exact semicircular upright profiles; preserve their source dimensions."""
import copy
import math


def _circle(arc):
    if "center" in arc and "radiusMm" in arc:
        return [*arc["center"], arc["radiusMm"]]
    if not all(k in arc for k in ("start", "mid", "end")):
        return None
    (ax,ay),(bx,by),(cx,cy) = (arc[k] for k in ("start","mid","end"))
    d=2*(ax*(by-cy)+bx*(cy-ay)+cx*(ay-by))
    if abs(d)<1e-9: return None
    aa,bb,cc=ax*ax+ay*ay,bx*bx+by*by,cx*cx+cy*cy
    x=(aa*(by-cy)+bb*(cy-ay)+cc*(ay-by))/d
    y=(aa*(cx-bx)+bb*(ax-cx)+cc*(bx-ax))/d
    return [x,y,math.hypot(ax-x,ay-y)]


def normalize_drawing_construction(program, ledger):
    out=copy.deepcopy(program)
    for comp in out["components"]:
        absorbed=set()
        for node in comp["features"]:
            if node["op"] != "extrude": continue
            p=node["params"]
            if p.get("on", p.get("plane")) != "front": continue
            entities=p.get("entities") or []
            if not entities or any(e.get("kind") not in {"line","arc","polyline","circle"} for e in entities): continue
            arcs=[e for e in entities if e.get("kind")=="arc"]
            circles=[e for e in entities if e.get("kind")=="circle"]
            if not arcs or len(circles)>1: continue
            cap=_circle(arcs[0])
            if cap is None or cap[2]<=0: continue
            x,y,r=cap
            if any(_circle(a) is None or any(abs(v-w)>0.02 for v,w in zip(_circle(a),cap)) for a in arcs): continue
            # Only a head at the known part maximum may be converted. No arbitrary arc is a lug.
            if not ledger or abs(y+r-ledger.get("y_total_mm",0))>0.02: continue
            points=[]
            for e in entities:
                if e.get("kind")=="line": points.extend([e["from"],e["to"]])
                elif e.get("kind")=="polyline": points.extend(e.get("points") or [])
            if not points: continue
            base=min(v[1] for v in points)
            if base>=y or any(abs(abs(v[0]-x)-r)>0.02 or not base<=v[1]<=y+0.02 for v in points): continue
            params={"plane":"front","center_u_mm":x,"width_mm":2*r,"base_v_mm":base,
                "top_v_mm":y+r,"top_corner_radius_mm":r,"thickness_mm":p.get("depth_mm"),
                "offset_plane_mm":p.get("offset_plane_mm",0),"mid_plane":p.get("mid_plane",False),
                "reverse":p.get("direction")=="reverse"}
            if circles:
                c=circles[0];params.update(hole_diameter_mm=c["diameterMm"],hole_center_u_mm=c["center"][0],hole_center_v_mm=c["center"][1])
            # Two explicit longitudinal root edges represent the two profile root arcs.
            z=params["offset_plane_mm"]+(0 if params["mid_plane"] else params["thickness_mm"]/2)
            for candidate in comp["features"]:
                if candidate["op"]!="fillet": continue
                edges=candidate["params"].get("edges") or []
                if not isinstance(edges,list) or len(edges)!=2 or any(not isinstance(e,dict) or len(e.get("at",[]))!=3 for e in edges): continue
                expected=[(x-r,base,z),(x+r,base,z)]
                if all(any(math.dist(e["at"],pt)<0.02 for e in edges) for pt in expected):
                    params["root_profile_radius_mm"]=candidate["params"]["radius_mm"]
                    absorbed.add(candidate["id"])
            node["op"]="upright_tab_or_web";node["params"]=params
        comp["features"]=[n for n in comp["features"] if n["id"] not in absorbed]
    return out
