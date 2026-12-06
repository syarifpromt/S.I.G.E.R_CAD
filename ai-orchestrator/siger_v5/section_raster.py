"""Measure axis-aligned stepped section datums from original monochrome ink.

This validates geometric relationships, not OCR. A result is returned only when
four independent spans fit one orthographic scale and their vertical edges are
stable. Otherwise the caller must use its normal vision/clarification path.
"""
import io
import math
from PIL import Image
from drawing_regions import detect_ink_clusters


def _components(image):
    w,h=image.size;px=image.load()
    remaining={(x,y) for y in range(h) for x in range(w)
        if max(px[x,y])-min(px[x,y])<30 and min(px[x,y])<130}
    components=[]
    while remaining:
        start=remaining.pop();queue=[start];points=[start]
        while queue:
            x,y=queue.pop()
            for dx in (-1,0,1):
                for dy in (-1,0,1):
                    p=(x+dx,y+dy)
                    if p in remaining:
                        remaining.remove(p);queue.append(p);points.append(p)
        if len(points)>100:components.append(points)
    return sorted(components,key=len,reverse=True)[:3]


def _vertical_groups(points, bbox, lo, hi):
    ax,ay,bx,by=bbox; height=by-ay
    y0=round(ay+lo*height);y1=round(ay+hi*height)
    if y1-y0<5:return []
    columns=[x for x in range(ax,bx+1)
        if sum((x,y) in points for y in range(y0,y1+1))/(y1-y0+1)>.75]
    groups=[]
    for x in columns:
        if not groups or x>groups[-1][-1]+1:groups.append([x])
        else:groups[-1].append(x)
    return [sum(g)/len(g) for g in groups]


def measure_tapered_section(image_parts, params):
    ht,st,d,t,ey,r=(params[k] for k in ('head_thickness_mm','stem_thickness_mm','base_depth_mm',
        'base_thickness_mm','eye_center_height_mm','head_radius_mm'))
    H=ey+r;gap=ey-r-t
    if gap<=0:return None
    candidates=[]
    for part in image_parts[:1]:
        data=getattr(getattr(part,'inline_data',None),'data',None)
        if not data:continue
        with Image.open(io.BytesIO(data)) as original:
            im=original.convert('RGB');w,h=im.size
            for x0,y0,x1,y1 in detect_ink_clusters(im):
                if (x1-x0)*(y1-y0)>.45*w*h or y1-y0<.12*h:continue
                sub=im.crop((x0,y0,x1,y1));tiny=sub.copy();tiny.thumbnail((80,80))
                pix=list(tiny.getdata())
                if sum(max(p)-min(p)>35 for p in pix)/max(1,len(pix))>.12:continue
                for component in _components(sub):
                    xs,ys=zip(*component);bbox=(min(xs),min(ys),max(xs),max(ys))
                    if bbox[3]-bbox[1]<50:continue
                    points=set(component)
                    head=_vertical_groups(points,bbox,.5*r/H,1.5*r/H)
                    stem=_vertical_groups(points,bbox,(H-t-.75*gap)/H,(H-t-.3*gap)/H)
                    base=_vertical_groups(points,bbox,1-.8*t/H,1-.2*t/H)
                    if len(head)!=2 or len(stem)!=2 or len(base)<2:continue
                    measured=[head[1]-head[0],stem[1]-stem[0],base[-1]-base[0],bbox[3]-bbox[1]]
                    expected=[ht,st,d,H]
                    scale=sum(a*b for a,b in zip(measured,expected))/sum(b*b for b in expected)
                    residuals=[abs(a-scale*b)/max(a,1) for a,b in zip(measured,expected)]
                    if max(residuals)>.04:continue
                    tolerance=max(1.5,.04*measured[0])
                    flags={'head_front_flush_with_stem':abs(head[0]-stem[0])<=tolerance,
                        'stem_rear_flush_with_base':abs(stem[1]-base[-1])<=tolerance}
                    candidates.append({'method':'original_section_raster_constraints','source_box':[x0,y0,x1,y1],
                        'head_vertical_edges_px':[x0+v for v in head],
                        'stem_vertical_edges_px':[x0+v for v in stem],
                        'base_vertical_edges_px':[x0+base[0],x0+base[-1]],
                        'pixels_per_mm':scale,'max_relative_residual':max(residuals),
                        'fit_dimensions':['head_thickness','stem_thickness','base_depth','overall_height'],
                        **flags})
    if len(candidates)!=1:return None
    return candidates[0]
