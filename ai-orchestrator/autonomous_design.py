"""Direct design policy: AI resolves missing details without a question round."""
import copy
import math
import re

AUTONOMOUS_POLICY = """MODE DESAIN OTOMATIS PENUH — TEKS DAN GAMBAR:
Jangan mengajukan pertanyaan, menawarkan pilihan, meminta persetujuan atau menunggu konfirmasi.
Pengguna menyerahkan keputusan desain kepada AI. Baca semua tampak, dimensi dan parts list;
pertahankan angka yang jelas dan instruksi eksplisit pengguna. Tentukan sendiri detail yang
kurang/ambigu dengan praktik teknik dan proporsi yang masuk akal. Catat setiap ukuran perkiraan
dan keputusan struktur sebagai ASUMSI AI, bukan angka yang terbaca atau terverifikasi dari gambar.
Langsung susun rencana dan kerjakan CAD. Perbaiki kesalahan tool secara internal.
AI memilih assembly untuk beberapa part fisik terpisah; satu komponen dibuat sebagai satu part.
Ikuti permintaan eksplisit satu model gabungan bila ada. Buat/simpan part satu per satu lalu rakit
dan simpan assembly. Cukup sampai assembly; jangan menambah BOM/exploded atau menawarkan proses
lanjutan kecuali diminta eksplisit. Setelah selesai jelaskan yang benar-benar dibuat dan asumsi
yang dipakai. Pemeriksaan native, rebuild, bentuk, ulir dan keberhasilan penyimpanan tetap wajib.
assumptions hanya berisi keputusan/perkiraan desain yang mengisi informasi kurang; jangan
memasukkan angka sumber yang sudah jelas, pengulangan instruksi, path file atau aturan alat.
"""

SPATIAL_POLICY = """
REKONSTRUKSI SPASIAL GAMBAR, TANPA PERTANYAAN:
Sebelum CAD, cocokkan isometrik dengan SEMUA tampak dan potongan. Jangan menganggap tampak
terbesar/teratas otomatis front. Tetapkan X=lebar kiri-kanan, Y=tinggi tegak, Z=kedalaman.
view_mapping menjelaskan proyeksi XY/XZ/YZ tiap tampak dan bukti dari isometrik. Jangan
menamai tampak sebelum memeriksa proyeksinya: jika boss axis=Y terlihat sebagai lingkaran,
tampaknya XZ (normal Y), bukan XY. Section boss tegak berbentuk persegi panjang ada di XY/YZ.
Isi round_axes pada tiap tampak dengan sumbu fitur silindris yang terlihat bundar; semuanya
harus normal terhadap bidang tampak. Ukuran kiri-kanan yang sama pada dua tampak tetap X,
bukan otomatis kedalaman. Lug berpasangan pada tampak depan terpisah dalam X, bukan Z.
Jangan menjumlah panjang dari sumbu berbeda atau baseline yang overlap untuk envelope. Nyatakan
datum dan rentang posisi tiap fitur dalam origin_strategy/feature, termasuk bagian di bawah datum.
Blueprint wajib memuat nama dokumen part yang SAMA dengan components, envelope per part,
gunakan nama file ASCII pendek tanpa spasi sebagai nama component/part_name,
urutan fitur lengkap, key_dimensions ANGKA saja, serta cad_name ASCII unik untuk setiap
operasi. axis adalah arah extrude/sumbu revolve/bor di KOORDINAT MODEL, bukan nama plane;
pakai none untuk fillet/chamfer/pola tanpa arah ekstrusi tunggal.
axis_ranges_mm memuat rentang MIN/MAX x,y,z dari datum yang sama, termasuk radius di luar
pusat lubang dan tinggi negatif kaki. Envelope dihitung sistem dari rentang, bukan ditebak.
Ukuran tinggi boss yang dimensi extension-nya berawal di bawah pelat SUDAH termasuk pelat;
jangan menambah tebal pelat lagi. Isi paired_layouts untuk pasangan lug dengan outside_mm
dan clear_gap_mm pada sumbu pemisah yang terlihat; sebutkan cad_name lug/bore yang terkait.
Sistem menghitung tebal lokal=(outside-gap)/2 dan posisi pusat=(outside+gap)/4, gunakan hasilnya.
round_features menyebut cad_name fitur yang BENAR-BENAR tampak sebagai lingkaran, bukan
sekadar memiliki label Ø. side_features menyebut silinder yang terlihat memanjang/section.
profile_view pada fitur menunjuk nama tampak sumber kontur; untuk operation_type=extrude/hole,
sistem menentukan arah fitur dari normal bidang profile_view yang telah dicocokkan.
Boss yang tegak pada pelat horizontal memakai axis=y, profilnya pada XZ, BUKAN sketsa Front XY.
Lug/ear yang dilihat bundar pada tampak samping YZ memiliki bore axis=x. Tebal lug lokal
bukan lebar total pasangan; jangan membuat tabung sepanjang jarak antar lug. Pasangan lug
terpisah secara lokal tetapi terhubung ke badan, bukan selongsong panjang yang menjembatani rongga.
Jarak luar pasangan dikurangi celah dalam menentukan jumlah tebal dua lug; jangan memakai
tebal web sebagai tebal lug. Jarak datum ke pusat lubang tidak boleh dibagi dua tanpa bukti.
Setiap kontur berlekuk, takik U, lengkung bertangen, tinggi telinga, kaki miring, dan radius
yang terlihat harus direncanakan. Jangan mengganti kontur kompleks yang jelas dengan balok,
pelat lurus atau tangga atas alasan asumsi. Fitur potongan tidak boleh tertutup fitur additive.
shape_checks berisi pemeriksaan kemiripan konkrit: sumbu boss/bore, susunan kaki/lug, rongga,
dan siluet khas referensi. Angka yang kurang tetap diputuskan AI; tidak ada konfirmasi pengguna.
Dalam eksekusi, gunakan cad_name sebagai name operasi, baca frame hasil sketch_start,
dan pastikan normal aktual sejajar axis fitur sebelum extrude. Plane front/top/right
tidak boleh dipilih hanya karena semua sketsa sebelumnya memakai plane yang sama.
Untuk fitur koreksi TAMBAHAN yang belum ada di rencana (misalnya tab tegak yang terlewat),
gunakan nama Fix_NamaFitur_AxisX/AxisY/AxisZ sesuai sumbu model; frame tetap diperiksa.
Nama koreksi tidak boleh dipakai untuk menyamarkan boss/lug utama yang salah arah.
"""


def autonomous_spec(component_spec, blueprint_spec=None):
    spec = copy.deepcopy(component_spec)
    spec['name'] = 'plan_autonomous_design'
    spec['description'] = 'Choose physical components, structure and assumptions; proceed without asking the user.'
    spec['parameters']['properties'].update({
        'assembly_mode': {'type': 'string', 'enum': ['unified', 'assembly']},
        'assumptions': {'type': 'array', 'items': {'type': 'string'}},
        'image_kind': {'type': 'string', 'enum': ['technical_drawing', 'photo', 'unknown']},
    })
    spec['parameters']['required'] += ['assembly_mode', 'assumptions', 'image_kind']
    if blueprint_spec is not None:
        blueprint = copy.deepcopy(blueprint_spec)
        feature = blueprint['properties']['feature_sequence']['items']
        feature['properties'].update({'cad_name':{'type':'string'},
            'axis':{'type':'string','enum':['x','y','z','none']},
            'profile_view':{'type':'string'},'operation_type':{'type':'string','enum':['extrude','hole','revolve','other']}})
        feature['properties']['key_dimensions']={'type':'object','additionalProperties':{'type':'number'},
            'description':'Numeric dimensions only; place contour descriptions and operation flags in feature text.'}
        feature['required'] += ['cad_name','axis','component','profile_view','operation_type']
        blueprint['required'] += ['component_dimensions_mm']
        blueprint['required'].remove('overall_dimensions_mm')
        blueprint['properties']['axis_ranges_mm']={'type':'object','properties':{axis:{'type':'array','items':{'type':'number'},'minItems':2,'maxItems':2} for axis in ('x','y','z')},'required':['x','y','z']}
        blueprint['properties']['paired_layouts']={'type':'array','items':{'type':'object','properties':{
            'feature_names':{'type':'array','items':{'type':'string'}},'axis':{'type':'string','enum':['x','y','z']},
            'outside_mm':{'type':'number'},'clear_gap_mm':{'type':'number'}},'required':['feature_names','axis','outside_mm','clear_gap_mm']}}
        blueprint['required'] += ['axis_ranges_mm','paired_layouts']
        spec['parameters']['properties'].update({
            'blueprint': blueprint,
            'view_mapping': {'type':'array','items':{'type':'object','properties':{
                'view':{'type':'string'}, 'plane':{'type':'string','enum':['xy','xz','yz','isometric']},
                'evidence':{'type':'string'}, 'round_axes':{'type':'array','items':{'type':'string','enum':['x','y','z']}},
                'round_features':{'type':'array','items':{'type':'string'}},'side_features':{'type':'array','items':{'type':'string'}}},'required':['view','plane','evidence','round_axes','round_features','side_features']}},
            'shape_checks': {'type':'array','items':{'type':'string'}},
        })
        spec['parameters']['required'] += ['blueprint','view_mapping','shape_checks']
    return spec


OBSERVATION_SPEC={'name':'read_drawing_geometry','description':'Read literal dimensions, extension lines and view roles before making a CAD plan.',
    'parameters':{'type':'object','properties':{'observations':{'type':'array','items':{'type':'string'}},
        'extent_terms_mm':{'type':'object','properties':{axis:{'anyOf':[{'type':'object','properties':{
            'negative':{'type':'array','items':{'type':'number'}},'positive':{'type':'array','items':{'type':'number'}},'evidence':{'type':'string'}},
            'required':['negative','positive','evidence']},{'type':'null'}]} for axis in ('x','y','z')},'required':['x','y','z']}},'required':['observations','extent_terms_mm']}}
OBSERVATION_PROMPT='''Baca gambar teknik secara teliti. Tugas ini HANYA membaca fakta sumber, bukan membuat blueprint atau CAD.
Daftarkan semua callout penting beserta arah garis ukur (horizontal/vertikal/diameter/radius),
tampak asal, ujung extension line/datum, dan fitur yang diukur. Tentukan tampak atas/depan/samping
dari silinder yang terlihat bundar vs section, bukan dari posisi gambar di halaman.
Pisahkan ukuran arah kedalaman dari tinggi boss; ukuran horizontal pada tampak samping bukan tinggi.
Ukuran tinggi boss dari dasar pelat sudah mencakup tebal pelat bila extension line berawal di sana.
Pisahkan jarak luar lug, celah dalam, tebal web dan jarak pusat ke datum. Catat kontur U, sayap yang
naik, kaki miring dan radius yang jelas. Jangan memberi angka perkiraan sebagai fakta sumber;
informasi yang kurang cukup disebut belum tertera. Jangan bertanya pada pengguna.
Tetapkan datum pusat boss pada underside pelat bila relevan. extent_terms_mm memuat suku
jarak negatif/positif tiap sumbu dari datum yang SAMA, HANYA jika didukung gambar; null bila
tidak cukup. Contoh lug bawah: negatif Y=[jarak pusat di bawah datum, radius lug]; positif
Y=[tinggi boss total dari datum], bukan tinggi + tebal pelat bila sudah termasuk.
Jarak ke depan dan ke belakang datum dijumlah pada Z; jangan memakai lebar pasangan lug X
sebagai kedalaman Z. evidence menyebut callout dan ujung extension yang menjadi dasarnya.
Sistem menghitung jumlah suku, jangan memberikan dimensi tebakan sebagai extent sumber.
Panggil read_drawing_geometry dengan observations berupa butir fakta ringkas berbahasa Indonesia.'''


def source_extent_ranges(terms):
    ranges={}
    for axis,row in (terms.items() if isinstance(terms,dict) else []):
        if axis not in {'x','y','z'} or not isinstance(row,dict) or not row.get('evidence'):continue
        sides=[row.get('negative'),row.get('positive')]
        if any(not isinstance(side,list) or any(type(n) not in (int,float) or not math.isfinite(n) or n<0 for n in side) for side in sides):continue
        lower,upper=-sum(sides[0]),sum(sides[1])
        if upper>lower:ranges[axis]=[lower,upper]
    return ranges


def validate_spatial_plan(report):
    """Validate a numerical CAD plan without source ID/clarification machinery."""
    result = copy.deepcopy(report)
    blueprint = result.get('blueprint')
    if not isinstance(blueprint, dict):
        raise ValueError('Lengkapi blueprint spasial sebelum CAD, tanpa pertanyaan pengguna.')
    names = {p['name'] for p in result['components']}
    unified = result['assembly_mode'] == 'unified'
    if unified and len(names) == 1:
        blueprint['part_name'] = next(iter(names))
    target = blueprint.get('part_name')
    expected_names = {target} if unified else names
    if not isinstance(target, str) or not target.strip():
        raise ValueError('Nama dokumen rencana belum valid.')
    def envelope(row):
        return isinstance(row,dict) and all(type(row.get(k)) in (int,float) and math.isfinite(row[k]) and row[k]>0 for k in ('length','width','height'))
    ranges=blueprint.get('axis_ranges_mm')
    if not isinstance(ranges,dict) or any(not isinstance(ranges.get(a),list) or len(ranges[a])!=2 or
            any(type(v) not in (int,float) or not math.isfinite(v) for v in ranges[a]) or ranges[a][1]<=ranges[a][0] for a in ('x','y','z')):
        raise ValueError('Tetapkan rentang min/max X/Y/Z dari datum yang sama; sertakan radius dan bagian di bawah datum.')
    blueprint['overall_dimensions_mm']={k:ranges[a][1]-ranges[a][0] for k,a in [('length','x'),('width','z'),('height','y')]}
    if not envelope(blueprint.get('overall_dimensions_mm')):
        raise ValueError('Envelope model harus berisi angka positif dalam mm.')
    rows = blueprint.get('component_dimensions_mm')
    if unified:
        rows = [{'component':target, **blueprint['overall_dimensions_mm']}]
        blueprint['component_dimensions_mm'] = rows
    if not isinstance(rows,list) or any(not envelope(row) for row in rows) or {r.get('component') for r in rows} != expected_names:
        raise ValueError('Envelope per part harus memakai nama dokumen components yang sama.')
    features = blueprint.get('feature_sequence')
    if not isinstance(features,list) or not features:
        raise ValueError('Rencana harus mencakup fitur dan kontur utama.')
    labels = set()
    previous = 0
    for f in features:
        if not isinstance(f,dict) or type(f.get('step')) is not int or f['step']<=previous:
            raise ValueError('Urutkan tahap geometri sebelum CAD.')
        previous=f['step']
        if unified:
            f['component']=target
        label=f.get('cad_name')
        if (not isinstance(label,str) or not label.strip() or (f.get('component'),label) in labels
                or f.get('component') not in expected_names or f.get('axis') not in {'x','y','z','none'}):
            raise ValueError('Setiap fitur memerlukan cad_name unik, component konsisten dan axis x/y/z/none.')
        labels.add((f['component'],label))
        dims=f.get('key_dimensions')
        if not isinstance(dims,dict):
            raise ValueError('key_dimensions harus berupa objek ukuran.')
        for key,value in list(dims.items()):
            if isinstance(value,(str,bool)):
                # Preserve callouts such as R3/R6/R12 and operation flags as
                # feature notes, never pretend they are numerical measurements.
                f['feature']=str(f.get('feature',''))+f'; {key}={value}'
                del dims[key]
            elif type(value) not in (int,float) or not math.isfinite(value):
                raise ValueError('Ukuran numerik rencana harus finite, bukan objek/daftar.')
    for layout in blueprint.get('paired_layouts',[]):
        axis=layout.get('axis');outer=layout.get('outside_mm');gap=layout.get('clear_gap_mm')
        if axis not in {'x','y','z'} or any(type(v) not in (int,float) or not math.isfinite(v) for v in (outer,gap)) or not 0<=gap<outer:
            raise ValueError('Layout pasangan memerlukan outside > clear_gap >= 0 dan sumbu pemisah yang benar.')
        if outer>ranges[axis][1]-ranges[axis][0]+0.5:
            raise ValueError('Span pasangan lebih besar dari envelope pada sumbunya; jangan menukar lebar pasangan dengan kedalaman.')
        local=(outer-gap)/2;offset=(outer+gap)/4
        targets=[f for f in features if f['cad_name'] in layout.get('feature_names',[])]
        if not targets:raise ValueError('Hubungkan paired_layouts ke cad_name fitur lug/bore yang nyata.')
        for f in targets:
            for key in f['key_dimensions']:
                if 'thickness' in key.lower() or key.lower()=='local_depth':f['key_dimensions'][key]=local
            f['key_dimensions'].update(localThicknessMm=local,centerOffsetMm=offset)
            f['feature']+=f'; layout pasangan: tebal lokal {local:g} mm, pusat {axis}=±{offset:g}, celah {gap:g}, span luar {outer:g}; jangan ekstrusi sepanjang span pasangan.'
    if (not isinstance(result.get('view_mapping'),list) or not result['view_mapping']
            or any(not isinstance(v,dict) or v.get('plane') not in {'xy','xz','yz','isometric'} or not v.get('evidence') for v in result['view_mapping'])
            or not isinstance(result.get('shape_checks'),list) or not result['shape_checks']
            or any(not isinstance(c,str) or not c.strip() for c in result['shape_checks'])):
        raise ValueError('Lengkapi pemetaan tampak dan pemeriksaan bentuk khas referensi.')
    normals={'xy':'z','xz':'y','yz':'x'}
    by_name={f['cad_name']:f for f in features}
    for view in result['view_mapping']:
        if view.get('plane')=='isometric' or re.search(r'isometr',str(view.get('view','')),re.I):
            view['plane']='isometric'
            continue
        round_refs=[by_name[n]['axis'] for n in view.get('round_features',[]) if n in by_name and by_name[n]['axis'] in {'x','y','z'}]
        axes=set(round_refs if round_refs else view.get('round_axes',[]))
        side_axes={by_name[n]['axis'] for n in view.get('side_features',[]) if n in by_name and by_name[n]['axis'] in {'x','y','z'}}
        if len(side_axes)==2:
            normal=next(iter({'x','y','z'}-side_axes))
            view['plane']={normal:plane for plane,normal in normals.items()}[normal]
            view['round_axes']=[normal] if view.get('round_features') else []
        elif view.get('plane') in normals and len(axes)==1:
            # A cylinder viewed end-on determines the projection normal, even
            # when the provider called that view 'front' by page position.
            axis=next(iter(axes))
            if axis not in {'x','y','z'}:raise ValueError('Sumbu proyeksi bundar tidak valid.')
            if normals[view['plane']]!=axis:
                view['plane']={normal:plane for plane,normal in normals.items()}[axis]
                view['evidence'] += '; bidang dikoreksi dari sumbu silinder yang terlihat bundar.'
        elif view.get('plane') in normals and len(axes)>1:
            # Providers sometimes list every annotated bore, including those in
            # section. Keep this as review evidence, not a new paperwork gate.
            view['projection_warning']='Sebagian fitur berlabel diameter ditampilkan dalam section/side-on, bukan lingkaran end-on.'
            view['round_axes']=[normals[view['plane']]] if normals[view['plane']] in axes else []
    views={v.get('view'):v for v in result['view_mapping']}
    for f in features:
        profile=views.get(f.get('profile_view'))
        end_on=[v for v in result['view_mapping'] if v['plane'] in normals and f['cad_name'] in v.get('round_features',[])]
        end_on_normals={normals[v['plane']] for v in end_on}
        if len(end_on_normals)==1:profile=end_on[0]
        plane=profile['plane'] if profile else None
        if plane is None:
            tokens=set(re.findall(r'\b(?:xy|xz|yz)\b',str(f.get('profile_view','')).lower()))
            if len(tokens)==1:plane=next(iter(tokens))
        if plane in normals and f.get('operation_type') in {'extrude','hole'}:
            f['axis']=normals[plane]
            if profile:f['profile_view']=profile['view']
            f['feature']=f"PROFIL {f['profile_view']} ({plane}), ekstrusi/bor axis={f['axis']}. "+f['feature']
    return result


def extrude_axis_issue(features, name, frame, document=None):
    """Check planned model-space extrusion against the actual native sketch normal."""
    planned = next((f for f in features if isinstance(name,str) and isinstance(f.get('cad_name'),str)
                    and (f['cad_name']==name or name.startswith(f['cad_name']+'_')) and
                    (not document or f.get('component')==document)), None)
    if not planned and isinstance(name,str):
        correction=re.fullmatch(r'Fix_[A-Za-z0-9_]+_Axis([XYZ])',name)
        if correction:planned={'axis':correction.group(1).lower()}
    if not planned and any(f.get('axis') in {'x','y','z'} for f in features):
        return 'Gunakan name=cad_name fitur pada rencana; koreksi fitur boleh memakai suffix _Fix. Jangan membuat ekstrusi tanpa identitas/sumbu rencana.'
    if not planned or planned.get('axis') not in {'x','y','z'}:
        return None
    normal=(frame or {}).get('normal')
    if not isinstance(normal,list) or len(normal)!=3 or any(type(v) not in (float,int) or not math.isfinite(v) for v in normal):
        return 'Frame sketch belum tersedia; inspeksi sketch_info sebelum ekstrusi.'
    length=math.sqrt(sum(v*v for v in normal))
    index={'x':0,'y':1,'z':2}[planned['axis']]
    if length<=0 or abs(normal[index])/length<0.999:
        return (f"Arah {name} harus sejajar sumbu {planned['axis']} model; normal sketch aktual {normal}. "
                'Koreksi plane/frame sketch sebelum extrude, jangan putar seluruh model atau mengganti angka sumber.')
    return None
