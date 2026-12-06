"""Source-parameter construction and native predicates for a tapered rear eye bracket.

No drawing identifiers or reference sizes are used here. Eligibility requires two
concentric front corners, a rear-flush stem, a front-flush thicker head, and one rib.
"""
import math

FIELDS = ('base_width_mm', 'base_depth_mm', 'base_thickness_mm', 'mount_spacing_mm',
          'mount_front_offset_mm', 'mount_diameter_mm', 'counterbore_diameter_mm',
          'counterbore_depth_mm', 'eye_center_height_mm', 'head_radius_mm',
          'eye_diameter_mm', 'head_thickness_mm', 'stem_thickness_mm',
          'rib_thickness_mm', 'rib_height_mm', 'front_corner_radius_mm')
DATUM_FLAGS = ('stem_rear_flush_with_base', 'head_front_flush_with_stem', 'front_corners_concentric')
READ_FIELDS = tuple(k for k in FIELDS if k != 'mount_front_offset_mm')


def source_parameters(params):
    """Derive a redundant offset only from independently consistent concentric datums."""
    result=dict(params)
    if params.get('front_corners_concentric') is True:
        w,s,r=(params.get(k) for k in ('base_width_mm','mount_spacing_mm','front_corner_radius_mm'))
        if (all(type(v) in (int,float) and math.isfinite(v) for v in (w,s,r))
                and math.isclose((w-s)/2,r,abs_tol=.02)):
            result['mount_front_offset_mm']=r
    return result


def solve_tapered_bracket(params):
    params=source_parameters(params)
    if any(type(params.get(k)) not in (int,float) or not math.isfinite(params[k]) or params[k] <= 0 for k in FIELDS):
        raise ValueError('Tapered bracket requires all source dimensions positive and finite.')
    if any(params.get(k) is not True for k in DATUM_FLAGS):
        raise ValueError('Tapered bracket datums are not proven; use general construction.')
    p = {k: float(params[k]) for k in FIELDS}
    w,d,t,s,fo,md,cd,ch,ey,r,ed,ht,st,rt,rh,fr = (p[k] for k in FIELDS)
    if not (0 < ch < t and md < cd and ed < 2*r < w and 0 < st < ht < d
            and 0 < rt < s-cd and ey-r > t and t+rh < ey-ed/2
            and fr < d/2 and cd/2 < fo and cd/2 < (w-s)/2
            and d-st > fo+cd/2):
        raise ValueError('Tapered bracket source sizes overlap, do not fit, or contradict the section.')
    if not (math.isclose(fr, fo, abs_tol=.02) and math.isclose(fr, (w-s)/2, abs_tol=.02)):
        raise ValueError('Concentric front corners disagree with hole spacing and front datum.')
    front = d/2-st
    theta = math.atan2(t-ey,w/2)+math.acos(r/math.hypot(w/2,t-ey))
    tr = [r*math.cos(theta), ey+r*math.sin(theta)]
    tl = [-tr[0],tr[1]]
    cross = lambda a,b: a[0]*b[1]-a[1]*b[0]
    arc_integral = r*r*(math.pi-2*theta)+ey*r*2*math.cos(theta)
    profile_area = (cross([-w/2,t],[w/2,t])+cross([w/2,t],tr)
                    +arc_integral+cross(tl,[-w/2,t]))/2
    base_area = w*d-2*fr*fr*(1-math.pi/4)
    volume = (base_area*t-2*math.pi*(md/2)**2*t
              -2*math.pi*((cd/2)**2-(md/2)**2)*ch
              +(profile_area-math.pi*(ed/2)**2)*st
              +math.pi*(r*r-(ed/2)**2)*(ht-st)+.5*(d-st)*rh*rt)
    return {**p,'stem_front_z':front,'head_back_z':front+ht,'mount_z':-d/2+fo,
            'tangent_angle':theta,'expected_volume_mm3':volume,
            'envelope_mm':{'x':w,'y':ey+r,'z':d+ht-st}}


def build_tapered_bracket(params, title='Tapered_Eye_Bracket'):
    from .dsl_schema import validate_and_normalize_program
    p=solve_tapered_bracket(params)
    w,d,t=p['base_width_mm'],p['base_depth_mm'],p['base_thickness_mm']
    features=[]
    def add(id,op,args):
        features.append({'id':id,'op':op,'label':id.replace('_',' '),'merge':True,'params':args})
    add('base','plate_or_flange_base',{'width_mm':w,'depth_2d_mm':d,'thickness_mm':t,
        'front_corner_radius_mm':p['front_corner_radius_mm']})
    pts=[[-p['mount_spacing_mm']/2,t,p['mount_z']],[p['mount_spacing_mm']/2,t,p['mount_z']]]
    add('mount_bores','hole_pattern',{'normal_axis':'y','points_3d':pts,'diameter_mm':p['mount_diameter_mm'],'end':'through_all'})
    add('mount_counterbores','hole_pattern',{'normal_axis':'y','points_3d':pts,
        'diameter_mm':p['counterbore_diameter_mm'],'end':'blind','depth_mm':p['counterbore_depth_mm'],'direction':'reverse'})
    add('tapered_wall','tangent_lug_or_ear',{'plane':'front','base_width_mm':w,'base_v_mm':t,
        'center_u_mm':0,'center_v_mm':p['eye_center_height_mm'],'outer_radius_mm':p['head_radius_mm'],
        'thickness_mm':p['stem_thickness_mm'],'offset_plane_mm':p['stem_front_z'],
        'hole_diameter_mm':p['eye_diameter_mm'],'direction':'normal'})
    # Start the shoulder at the stem REAR face. Overlapping the whole stem wastes
    # kernel work and can heal/reclose an already verified bore.
    add('head_shoulder','extrude',{'on':'front','offset_plane_mm':d/2,
        'depth_mm':p['head_thickness_mm']-p['stem_thickness_mm'],'direction':'normal',
        'entities':[{'kind':'circle','center':[0,p['eye_center_height_mm']],'diameterMm':2*p['head_radius_mm']},
                    {'kind':'circle','center':[0,p['eye_center_height_mm']],'diameterMm':p['eye_diameter_mm']}]})
    add('central_rib','triangular_gusset',{'plane':'right','toe_u_mm':d/2,'wall_u_mm':-p['stem_front_z'],
        'base_v_mm':t,'height_mm':p['rib_height_mm'],'thickness_mm':p['rib_thickness_mm'],
        'offset_plane_mm':0,'mid_plane':True})
    return validate_and_normalize_program({'title':title,'summary':'Bracket dinding tangen, lubang bertingkat, bahu kepala dan rusuk dari ukuran sumber.',
        'mode':'unified','overall_envelope_mm':p['envelope_mm'],
        'components':[{'doc_name':title,'features':features,'envelope_mm':p['envelope_mm'],
                       'appearances':[{'target':'@part','color_rgb':[176,132,64]}]}]})


def verify_native_tapered_bracket(params, info, face_result):
    p=solve_tapered_bracket(params)
    faces=face_result.get('faces',[])
    if not faces or face_result.get('truncated'):
        return ['Native face telemetry is incomplete.']
    issues=[]
    if len(info.get('bodies',[])) != 1 or info['bodies'][0].get('type') != 'solid':
        issues.append('Expected exactly one solid body.')
    def cylinders(axis,centre,radius):
        return [f for f in faces if f.get('surface')=='cylinder'
            and abs((f.get('axis') or [0,0,0])[axis])>.999
            and abs(f.get('radiusMm',-1)-radius)<.01 and len(f.get('axisOriginMm',[]))==3
            and all(abs(f['axisOriginMm'][i]-centre[i])<.01 for i in range(3) if i!=axis)]
    def length_ok(fs,r,length):
        return bool(fs) and abs(sum(f.get('areaMm2',0) for f in fs)/(2*math.pi*r)-length)<.03
    t=p['base_thickness_mm']; st=p['stem_thickness_mm']; ht=p['head_thickness_mm']; r=p['head_radius_mm']
    for x in (-p['mount_spacing_mm']/2,p['mount_spacing_mm']/2):
        centre=[x,0,p['mount_z']]
        for diameter,length,label in ((p['mount_diameter_mm'],t-p['counterbore_depth_mm'],'mount bore'),
                                     (p['counterbore_diameter_mm'],p['counterbore_depth_mm'],'counterbore')):
            if not length_ok(cylinders(1,centre,diameter/2),diameter/2,length):
                issues.append(f'{label} diameter, centre or depth mismatch at X={x:g}.')
        if not cylinders(1,centre,p['front_corner_radius_mm']):
            issues.append(f'Front corner radius/centre mismatch at X={x:g}.')
    eye=[0,p['eye_center_height_mm'],0]
    if not length_ok(cylinders(2,eye,p['eye_diameter_mm']/2),p['eye_diameter_mm']/2,ht):
        issues.append('Eye bore diameter, height or through length mismatch.')
    if not cylinders(2,eye,r): issues.append('Head radius/height mismatch.')
    def plane(axis,at,predicate=lambda f:True):
        return any(f.get('surface')=='plane' and len(f.get('normal',[]))==3
            and abs(f['normal'][axis])>.999 and len(f.get('pickMm',[]))==3
            and abs(f['pickMm'][axis]-at)<.02 and predicate(f) for f in faces)
    if not plane(2,p['base_depth_mm']/2,lambda f:t<f['pickMm'][1]<p['eye_center_height_mm']-r):
        issues.append('Stem rear datum/thickness mismatch.')
    if not plane(2,p['head_back_z'],lambda f:f['pickMm'][1]>p['eye_center_height_mm']-r):
        issues.append('Head rear datum/thickness mismatch.')
    for sign in (-1,1):
        if not any(f.get('surface')=='plane' and len(f.get('normal',[]))==3
                   and abs(f['normal'][0]-sign*math.cos(p['tangent_angle']))<.002
                   and abs(abs(f['normal'][1])-abs(math.sin(p['tangent_angle'])))<.002
                   and abs(f['normal'][2])<.001 for f in faces):
            issues.append('Tapered wall tangent profile mismatch.')
        area=.5*(p['base_depth_mm']-st)*p['rib_height_mm']
        if not plane(0,sign*p['rib_thickness_mm']/2,lambda f:abs(f.get('areaMm2',0)-area)<.1):
            issues.append('Rib thickness, height or run mismatch.')
    if abs(info.get('volumeMm3',0)-p['expected_volume_mm3'])>max(.1,p['expected_volume_mm3']*.0001):
        issues.append('Native volume disagrees with the analytic source volume.')
    actual=(info.get('box') or {}).get('size',[])
    if len(actual)!=3 or any(abs(a-p['envelope_mm'][k])>.05 for a,k in zip(actual,('x','y','z'))):
        issues.append('Source envelope mismatch.')
    return list(dict.fromkeys(issues))
