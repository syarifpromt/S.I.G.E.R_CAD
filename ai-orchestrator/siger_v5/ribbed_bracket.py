"""Deterministic builder for a base, rear eye upright, rear step and central diagonal rib.

All sizes are source parameters. Family eligibility requires the head rear face to be
flush with the base rear, and the stem front face flush with the head front face.
"""
import math


FIELDS = ("base_width_mm", "base_depth_mm", "base_thickness_mm", "mount_spacing_mm",
          "mount_back_offset_mm", "mount_diameter_mm", "eye_center_height_mm",
          "head_diameter_mm", "head_thickness_mm", "eye_diameter_mm", "rear_step_depth_mm",
          "rear_step_height_mm", "rib_thickness_mm", "rib_angle_deg", "root_radius_mm")


def build_ribbed_bracket(params, title="Ribbed_Bracket"):
    from .dsl_schema import validate_and_normalize_program
    if any(type(params.get(k)) not in (int,float) or not math.isfinite(params[k]) or params[k]<=0 for k in FIELDS):
        raise ValueError("Bracket berpengaku memerlukan seluruh dimensi sumber positif dan terbatas.")
    if params.get("head_rear_flush_with_base") is not True or params.get("stem_front_flush_with_head") is not True:
        raise ValueError("Datum keluarga bracket ini belum terbukti; gunakan pembacaan general.")
    if params.get("front_corners_concentric") is not True:
        raise ValueError("Keluarga ribbed_lug_bracket memerlukan dua sudut depan konsentris dengan lubang. Jika footprint berbeda gunakan general; jika gambar memperlihatkan tangensi itu, buktikan dari dimensi X dan Z.")
    w,d,t,spacing,back,md,ey,hd,ht,ed,step,sh,ribt,angle,root = (float(params[k]) for k in FIELDS)
    r=hd/2; stem=ht-step; front=d/2-ht; stem_center=front+stem/2
    run=d-ht; rise=run*math.tan(math.radians(angle))
    if (not 0<angle<89.9 or not 0<sh<t or not 0<stem<ht<d or not ed<hd or
        hd+2*root>w or ey-r<=t+root or not 0<back<d or spacing+md>w or
        spacing-md<=ribt or min(back,d-back)<=md/2 or back-ht<=md/2 or rise+t>=ey-ed/2 or ribt>hd):
        raise ValueError("Dimensi bracket saling bertentangan atau rusuk/lubang tidak muat pada profil.")
    features=[]
    def add(id,op,p): features.append({"id":id,"op":op,"label":id.replace('_',' '),"merge":True,"params":p})
    base={"width_mm":w,"depth_2d_mm":d,"thickness_mm":t}
    if params.get("front_corners_concentric") is True:
        radius=(w-spacing)/2
        if not math.isclose(radius,d-back,abs_tol=0.05):
            raise ValueError("Tangensi sudut depan tidak sesuai jarak pusat-ke-tepi X dan Z.")
        base["front_corner_radius_mm"]=radius
    add("alas","plate_or_flange_base",base)
    add("lubang_alas","hole_pattern",{"layout":"points","normal_axis":"y","face_elevation_mm":t,
        "points_3d":[[-spacing/2,t,d/2-back],[spacing/2,t,d/2-back]],"diameter_mm":md,"end":"through_all"})
    add("step_belakang","cut_extrude",{"on":"top","offset_plane_mm":t,"depth_mm":t-sh,"direction":"reverse",
        "entities":[{"kind":"rectangle","corners":[[-w/2,-d/2],[w/2,-d/2+step]]}]})
    add("batang_dan_akar","upright_tab_or_web",{"plane":"front","offset_plane_mm":stem_center,"mid_plane":True,
        "width_mm":hd,"base_v_mm":t,"top_v_mm":ey+r,"thickness_mm":stem,"top_corner_radius_mm":r,
        "root_profile_radius_mm":root,"hole_diameter_mm":ed,"hole_center_v_mm":ey})
    add("bahu_kepala","extrude",{"on":"front","offset_plane_mm":front,"depth_mm":ht,"direction":"+z",
        "entities":[{"kind":"circle","center":[0,ey],"diameterMm":hd},{"kind":"circle","center":[0,ey],"diameterMm":ed}]})
    add("rusuk","triangular_gusset",{"plane":"right","toe_u_mm":d/2,"wall_u_mm":-front,"base_v_mm":t,
        "angle_deg":angle,"thickness_mm":ribt,"offset_plane_mm":0,"mid_plane":True})
    return validate_and_normalize_program({"title":title,"summary":"Bracket berpengaku dari dimensi sumber dan datum potongan.",
        "mode":"unified","overall_envelope_mm":{"x":w,"y":ey+r,"z":d},
        "assumptions":["Datum kepala dan batang dibuktikan dari tampak potongan; radius sudut depan hanya dihitung bila konsentris terbukti."],
        "components":[{"doc_name":title,"features":features,"appearances":[{"target":"@part","color_rgb":[35,112,145]}]}]})


def verify_native_bracket(params, info, face_result):
    """Verify actual B-Rep radii/centres, step, rib angle and analytic volume in mm."""
    issues=[]
    if params.get("front_corners_concentric") is not True:
        issues.append("Geometri dua sudut depan belum dibuktikan; bracket belum dapat dinyatakan lengkap.")
    faces=face_result.get("faces",[])
    if not faces or face_result.get("truncated"):
        return ["Telemetri muka bracket tidak lengkap."]
    w,d,t,spacing,back,md,ey,hd,ht,ed,step,sh,ribt,angle,root = (float(params[k]) for k in FIELDS)
    r=hd/2; stem=ht-step; front=d/2-ht
    def cylinder(axis, centre, radius):
        projected=[i for i in range(3) if i!=axis]
        return any(f.get("surface")=="cylinder" and abs((f.get("axis") or [0,0,0])[axis])>0.999
            and abs(f.get("radiusMm",-1)-radius)<0.02 and len(f.get("axisOriginMm",[]))==3
            and all(abs(f["axisOriginMm"][i]-centre[i])<0.02 for i in projected) for f in faces)
    for x in (-spacing/2,spacing/2):
        if not cylinder(1,[x,0,d/2-back],md/2): issues.append(f"Bore alas X={x:g} belum sesuai diameter/posisi sumber.")
    if not cylinder(2,[0,ey,0],ed/2): issues.append("Bore kepala belum sesuai diameter/pusat sumber.")
    if not cylinder(2,[0,ey,0],r): issues.append("Mahkota kepala belum sesuai radius sumber.")
    for x in (-r-root,r+root):
        if not cylinder(2,[x,t+root,0],root): issues.append("Radius akar profil belum sesuai sumber.")
    def plane_at(axis, value, predicate=lambda p:True):
        return any(f.get("surface")=="plane" and len(f.get("normal",[]))==3 and abs(f["normal"][axis])>0.999
            and len(f.get("pickMm",[]))==3 and abs(f["pickMm"][axis]-value)<0.02 and predicate(f["pickMm"]) for f in faces)
    if not plane_at(1,sh,lambda p:p[2]>d/2-step-0.02): issues.append("Tinggi/posisi step belakang belum sesuai sumber.")
    if not plane_at(2,d/2,lambda p:p[1]>ey-r): issues.append("Muka belakang kepala belum pada datum belakang.")
    if not plane_at(2,front+stem,lambda p:p[1]>t): issues.append("Tebal batang belum sesuai potongan.")
    if not any(f.get("surface")=="plane" and len(f.get("normal",[]))==3 and abs(f["normal"][0])<0.001
        and abs(f["normal"][1])>0.01 and abs(f["normal"][2])>0.01
        and abs(math.degrees(math.atan2(abs(f["normal"][2]),abs(f["normal"][1])))-angle)<0.05 for f in faces):
        issues.append("Sudut rusuk belum sesuai callout.")
    footprint=w*d
    if params.get("front_corners_concentric"):
        fr=(w-spacing)/2
        footprint-=2*fr*fr*(1-math.pi/4)
        for x in (-spacing/2,spacing/2):
            if not cylinder(1,[x,0,d/2-back],fr): issues.append("Dua radius sudut depan belum sesuai tangensi sumber.")
    expected=(footprint*t - 2*math.pi*(md/2)**2*t - w*step*(t-sh)
        + (hd*(ey-t)+math.pi*r*r/2+2*root*root*(1-math.pi/4)-math.pi*(ed/2)**2)*stem
        + math.pi*(r*r-(ed/2)**2)*step + .5*(d-ht)**2*math.tan(math.radians(angle))*ribt)
    if abs(info.get("volumeMm3",0)-expected)>max(0.1,expected*0.0001):
        issues.append(f"Volume bracket belum sesuai geometri sumber ({expected:g} mm3).")
    return issues
