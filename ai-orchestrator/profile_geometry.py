"""Explain invalid polygon topology before spending a native sketch/feature operation."""
import math


def closed_profile_issue(entities, frame=None):
    def point(value):
        if not isinstance(value,list) or len(value) not in (2,3) or any(type(v) not in (int,float) or not math.isfinite(v) for v in value):return None
        if len(value)==2:return value
        if not isinstance(frame,dict):return None
        origin=frame.get('originMm');x=frame.get('xAxis');y=frame.get('yAxis')
        if any(not isinstance(v,list) or len(v)!=3 for v in (origin,x,y)):return None
        delta=[a-b for a,b in zip(value,origin)]
        return [sum(a*b for a,b in zip(delta,x)),sum(a*b for a,b in zip(delta,y))]
    def cross(a,b,c):return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    def on(a,b,p):
        return abs(cross(a,b,p))<1e-7 and all(min(a[k],b[k])-1e-7<=p[k]<=max(a[k],b[k])+1e-7 for k in (0,1))
    for entity in entities or []:
        if not isinstance(entity,dict) or entity.get('kind')!='polyline' or entity.get('closed') is not True:continue
        points=[point(p) for p in entity.get('points',[])]
        if not points or any(p is None for p in points):continue
        if points[0]==points[-1]:points=points[:-1]
        if len(points)<3:return 'Profil tertutup memerlukan minimal tiga titik berbeda.'
        count=len(points)
        for i in range(count):
            a,b=points[i],points[(i+1)%count]
            if math.dist(a,b)<1e-7:return f'Profil memiliki sisi nol pada titik {i+1}; hilangkan titik duplikat.'
            for j in range(i+1,count):
                if j==i+1 or (i==0 and j==count-1):continue
                c,d=points[j],points[(j+1)%count]
                crossings=(cross(a,b,c)*cross(a,b,d)<-1e-12 and cross(c,d,a)*cross(c,d,b)<-1e-12)
                if crossings or any((on(a,b,c),on(a,b,d),on(c,d,a),on(c,d,b))):
                    return (f'Kontur polyline bersilangan/bertumpuk: sisi {i+1} {a}->{b} bertemu sisi {j+1} {c}->{d} '
                            'pada koordinat sketch. Koreksi urutan/posisi titik atau lebar leher terhadap bukaan U; '
                            'jangan mengganti profil referensi dengan persegi polos. Gunakan sketch_fillet untuk radius setelah loop sederhana valid.')
    return None


def rounded_profile(points, radii=None, radius=0):
    """Compile a simple polygon into trimmed lines and exact tangent three-point arcs."""
    if not isinstance(points,list) or not 3<=len(points)<=128:raise ValueError('Gunakan 3–128 titik outline berurutan.')
    dimension=len(points[0]) if isinstance(points[0],list) else 0
    if dimension not in (2,3) or any(not isinstance(p,list) or len(p)!=dimension or any(type(v) not in (int,float) or not math.isfinite(v) for v in p) for p in points):
        raise ValueError('Titik profil harus 2D sketch atau 3D model yang finite dan sebidang.')
    points=[list(p) for p in points]
    if points[0]==points[-1]:
        if isinstance(radii,list) and len(radii)==len(points):radii=radii[:-1]
        points=points[:-1]
    count=len(points)
    radii=[radius]*count if radii is None else list(radii)
    if len(radii)!=count or any(type(r) not in (int,float) or not math.isfinite(r) or r<0 for r in radii):
        raise ValueError('Radius harus nonnegatif: satu radiusMm atau radiiMm per titik.')
    def sub(a,b):return [x-y for x,y in zip(a,b)]
    def length(a):return math.sqrt(sum(x*x for x in a))
    def unit(a):
        norm=length(a)
        if norm<1e-9:raise ValueError('Hapus titik berurutan yang duplikat.')
        return [x/norm for x in a]
    def plus(a,b,s=1):return [x+s*y for x,y in zip(a,b)]
    frame=None
    if dimension==3:
        x=unit(sub(points[1],points[0]));normal=None
        for p in points[2:]:
            v=sub(p,points[0]);n=[x[1]*v[2]-x[2]*v[1],x[2]*v[0]-x[0]*v[2],x[0]*v[1]-x[1]*v[0]]
            if length(n)>1e-8:normal=unit(n);break
        if normal is None:raise ValueError('Outline tidak boleh seluruhnya segaris.')
        if any(abs(sum(a*b for a,b in zip(sub(p,points[0]),normal)))>1e-5 for p in points):raise ValueError('Titik profil 3D tidak sebidang.')
        y=[normal[1]*x[2]-normal[2]*x[1],normal[2]*x[0]-normal[0]*x[2],normal[0]*x[1]-normal[1]*x[0]]
        frame={'originMm':points[0],'xAxis':x,'yAxis':y}
    issue=closed_profile_issue([{'kind':'polyline','closed':True,'points':points}],frame)
    if issue:raise ValueError(issue)
    entries=[]
    for i,p in enumerate(points):
        if radii[i]==0:
            entries.append((p,p,None,0));continue
        incoming=unit(sub(points[(i-1)%count],p));outgoing=unit(sub(points[(i+1)%count],p))
        angle=math.acos(max(-1,min(1,sum(a*b for a,b in zip(incoming,outgoing)))))
        if angle<1e-6 or math.pi-angle<1e-6:raise ValueError(f'Titik {i+1} tidak mempunyai sudut yang dapat dibulatkan.')
        trim=radii[i]/math.tan(angle/2)
        center=plus(p,unit(plus(incoming,outgoing)),radii[i]/math.sin(angle/2))
        mid=plus(center,unit(sub(p,center)),radii[i])
        entries.append((plus(p,incoming,trim),plus(p,outgoing,trim),mid,trim))
    entities=[]
    for i,(start,end,mid,trim) in enumerate(entries):
        following=(i+1)%count
        if trim+entries[following][3]>=math.dist(points[i],points[following])-1e-7:
            raise ValueError(f'Radius di titik {i+1}/{following+1} terlalu besar untuk sisi penghubung; perbaiki koordinat atau pilih hanya sudut beradius sesuai sumber.')
        if mid is not None:entities.append({'kind':'arc','start':start,'mid':mid,'end':end})
        entities.append({'kind':'line','from':end,'to':entries[following][0]})
    return entities
