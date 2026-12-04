"""Validate the geometric interpretation of a drawing before any CAD mutation."""
import math
import re

from drawing_checks import _document as document_key

GEOMETRY_KINDS = ("profile", "hub", "web", "stepped_shaft", "through_hole", "blind_hole", "counterbore",
                  "countersink", "slot", "keyway", "groove", "thread", "fillet", "chamfer", "pattern")
DIMENSION_ROLES = ("diameter", "outer_diameter", "inner_diameter", "radius", "length", "width", "height",
                   "thickness", "depth", "pitch", "angle", "spacing", "pcd", "offset_x", "offset_y", "count")


def cumulative_axial_segments(reading):
    """Compile local stations from proven segment lengths, without guessing a global datum."""
    rows = {row.get("id"): row for row in reading.get("dimensions", []) if isinstance(row, dict)}
    layouts = []
    for feature in reading.get("geometry_features") or []:
        if feature.get("kind") != "stepped_shaft":
            continue
        stations, offset = [], 0
        for segment in feature.get("axial_segments", []):
            diameter = rows.get(segment.get("diameter"), {}).get("value_mm")
            length = rows.get(segment.get("length"), {}).get("value_mm")
            if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in (diameter, length)):
                stations = []
                break
            stations.append({"startMm": offset, "endMm": offset + length, "lengthMm": length, "diameterMm": diameter})
            offset += length
        if stations:
            layouts.append({"geometry": feature["id"], "component": feature["component"], "local_axis": feature["axis"], "segments": stations})
    return layouts


def short_thread_stock(entities, reading, component):
    """Reject a clearly short terminal cylinder in a single revolved outer profile."""
    axes = [item for item in entities if isinstance(item, dict) and item.get("kind") == "centerline"]
    profiles = [item for item in entities if isinstance(item, dict) and item.get("kind") == "polyline" and item.get("closed")]
    if len(axes) != 1 or len(profiles) != 1:
        return None
    a, b, points = axes[0].get("from"), axes[0].get("to"), profiles[0].get("points")
    valid = lambda p: isinstance(p, list) and len(p) == 2 and all(type(v) in (int,float) and math.isfinite(v) for v in p)
    if not valid(a) or not valid(b) or not isinstance(points,list) or len(points)<4 or not all(valid(p) for p in points):
        return None
    length = math.hypot(b[0]-a[0],b[1]-a[1])
    if length <= 1e-6:
        return None
    u = [(b[0]-a[0])/length,(b[1]-a[1])/length]
    local = [((p[0]-a[0])*u[0]+(p[1]-a[1])*u[1], (p[0]-a[0])*u[1]-(p[1]-a[1])*u[0]) for p in points]
    # Only a half-profile touching the revolution axis, on a single side.
    if (not any(abs(r)<1e-6 for _,r in local) or (any(r>1e-6 for _,r in local) and any(r<-1e-6 for _,r in local))):
        return None
    rows={row["id"]:row for row in reading.get("dimensions",[])}
    graph={item.get('id'):item for item in reading.get('geometry_features') or []}
    for feature in reading.get("geometry_features") or []:
        if feature.get("kind")!='thread' or feature.get("operation")!='cut' or document_key(feature.get("component"))!=document_key(component):
            continue
        refs=feature.get('dimension_refs') or {}
        diameter=rows.get(refs.get('diameter'),{}).get('value_mm')
        needed=rows.get(refs.get('length'),{}).get('value_mm')
        if not all(type(v) in (int,float) and math.isfinite(v) and v>0 for v in (diameter,needed)):
            continue
        parent=graph.get(feature.get('parent')) or {}
        if parent.get('kind')!='stepped_shaft' or not any(
            rows.get(part.get('diameter'),{}).get('value_mm')==diameter
            and (rows.get(part.get('length'),{}).get('value_mm') or 0)>=needed
            for part in parent.get('axial_segments',[])):
            continue
        intervals=[]
        for (x1,r1),(x2,r2) in zip(local,local[1:]+local[:1]):
            if abs(abs(r1)-diameter/2)<1e-5 and abs(r1-r2)<1e-5 and abs(x1-x2)>1e-5:
                intervals.append(sorted([x1,x2]))
        merged=[]
        for start,end in sorted(intervals):
            if merged and start<=merged[-1][1]+1e-5: merged[-1][1]=max(end,merged[-1][1])
            else: merged.append([start,end])
        if merged and max(end-start for start,end in merged)+1e-5 < needed:
            actual=max(end-start for start,end in merged)
            return (f"Stock ulir Ø{diameter:g} pada profil hanya {actual:g} mm, tetapi spesifikasi meminta {needed:g} mm. "
                    "Perbaiki koordinat profil sebelum revolve. Panjang segmen harus dijumlahkan menjadi stasiun kumulatif; "
                    "jangan mengubah panjang ulir yang sudah dikonfirmasi atau bertanya ulang.")
    return None


def revolve_axis_from_frame(entities, frame):
    axes=[item for item in entities if item.get('kind')=='centerline']
    if len(axes)!=1 or not isinstance(frame,dict): return None
    a,b=axes[0].get('from'),axes[0].get('to')
    x,y=frame.get('xAxis'),frame.get('yAxis')
    if not all(isinstance(p,list) and len(p)==size and all(type(v) in (int,float) and math.isfinite(v) for v in p)
               for p,size in [(a,2),(b,2),(x,3),(y,3)]): return None
    direction=[(b[0]-a[0])*u+(b[1]-a[1])*v for u,v in zip(x,y)]
    length=math.sqrt(sum(v*v for v in direction))
    return [v/length for v in direction] if length>1e-8 else None


def axial_circle_cut_issue(entities, frame, actual_axis, reading, component):
    if not actual_axis or not isinstance(frame,dict): return None
    features=[f for f in reading.get('geometry_features') or [] if document_key(f.get('component'))==document_key(component)]
    axes={f.get('axis') for f in features if f.get('kind') in {'profile','stepped_shaft'}}
    if len(axes)!=1 or 'none' in axes: return None
    normal=frame.get('normal')
    if not isinstance(normal,list) or len(normal)!=3 or not all(type(v) in (int,float) and math.isfinite(v) for v in normal): return None
    if abs(sum(a*b for a,b in zip(actual_axis,normal)))>1-1e-5: return None
    rows={row['id']:row for row in reading.get('dimensions',[])}
    for circle in entities:
        if circle.get('kind')!='circle': continue
        diameter=circle.get('diameterMm')
        if diameter is None and type(circle.get('radiusMm')) in (int,float): diameter=2*circle['radiusMm']
        if type(diameter) not in (int,float): continue
        holes=[f for f in features if f.get('kind') in {'through_hole','blind_hole','counterbore','countersink'}
               and rows.get((f.get('dimension_refs') or {}).get('diameter'),{}).get('value_mm')==diameter]
        if holes and all(f.get('axis') in axes for f in holes):
            return (f"Bidang sketch untuk lubang aksial Ø{diameter:g} memiliki normal {normal}, "
                    f"tetapi sumbu revolve aktual {actual_axis}. Buat ulang sketch pada muka ujung yang normalnya "
                    "sejajar sumbu aktual tersebut. Jangan memakai plane Front/Top hanya berdasarkan namanya; baca frame hasil sketch_start. "
                    "Ini koreksi koordinat CAD, bukan pertanyaan desain baru.")
    return None

GEOMETRY_SCHEMA = {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "component": {"type": "string"},
    "kind": {"type": "string", "enum": list(GEOMETRY_KINDS)},
    "operation": {"type": "string", "enum": ["add", "cut", "finish", "pattern", "annotation"]},
    "axis": {"type": "string", "enum": ["x", "y", "z", "none"]},
    "source_views": {"type": "array", "items": {"type": "string"}},
    "description": {"type": "string"}, "parent": {"type": ["string", "null"]},
    "quantity": {"type": "integer", "description": "Number of resulting feature instances. For pattern, use dimension_refs.count (e.g. 3 holes => quantity:3), not the number of pattern objects."},
    "dimension_refs": {"type": "object", "properties": {role: {"type": "string"} for role in DIMENSION_ROLES}},
    "axial_segments": {"type": "array", "items": {"type": "object", "properties": {
        "diameter": {"type": "string"}, "length": {"type": "string"}}, "required": ["diameter", "length"]}},
}, "required": ["id", "component", "kind", "operation", "axis", "source_views", "description", "parent", "quantity", "dimension_refs"]}}


def validate_geometry(reading, blueprint, rows, values):
    features = reading.get("geometry_features")
    if not isinstance(features, list) or not features or len(features) > 96:
        raise ValueError("Daftar geometry_features belum memetakan bentuk dan potongan komponen.")
    parts = {document_key(part["component"]) for part in blueprint["component_dimensions_mm"]}
    evidence = {row["id"]: row for row in rows}
    graph = {}
    required = {
        "hub": {"diameter", "length"}, "web": {"thickness"},
        "stepped_shaft": {"length"}, "through_hole": {"diameter"},
        "blind_hole": {"diameter", "depth"}, "counterbore": {"diameter", "outer_diameter", "depth"},
        "countersink": {"diameter", "outer_diameter", "angle"},
        "slot": {"width", "length"}, "keyway": {"width", "depth"}, "groove": {"width", "depth"},
        "thread": {"diameter", "pitch", "length"}, "fillet": {"radius"}, "chamfer": {"length", "angle"},
        "pattern": {"count"},
    }
    cuts = {"through_hole", "blind_hole", "counterbore", "countersink", "slot", "keyway", "groove"}

    def resolve(ref, role, component):
        row = evidence.get(ref) if isinstance(ref, str) else None
        if not row or document_key(row["component"]) != component:
            raise ValueError(f"Referensi geometri {role} harus berasal dari komponen yang sama.")
        expected_kind = ("diameter" if role in {"diameter", "outer_diameter", "inner_diameter", "pcd"}
                         else "radius" if role == "radius" else "thread_pitch" if role == "pitch"
                         else "angle" if role == "angle" else "count" if role == "count" else None)
        if expected_kind and row["kind"] != expected_kind:
            raise ValueError(f"Peran {role} tidak cocok dengan jenis dimensi {ref} ({row['kind']}).")
        if expected_kind is None and row["kind"] in {"angle", "count"}:
            raise ValueError(f"Sudut/jumlah tidak boleh dipakai sebagai ukuran panjang {role}.")
        return values[ref]

    for feature in features:
        if not isinstance(feature, dict):
            raise ValueError("Setiap fitur geometri harus berupa objek.")
        ident, component, kind = feature.get("id"), document_key(feature.get("component")), feature.get("kind")
        if not isinstance(ident, str) or not ident.strip() or ident in graph or component not in parts or kind not in GEOMETRY_KINDS:
            raise ValueError("ID/jenis/komponen geometry_features tidak valid atau duplikat.")
        views, refs, quantity = feature.get("source_views"), feature.get("dimension_refs"), feature.get("quantity")
        if (not isinstance(views, list) or not views or any(view not in reading["views"] for view in views)
                or not isinstance(feature.get("description"), str) or not feature["description"].strip()
                or not isinstance(refs, dict) or not refs or any(role not in DIMENSION_ROLES for role in refs)
                or type(quantity) is not int or quantity < 1 or feature.get("axis") not in {"x", "y", "z", "none"}):
            raise ValueError(f"{ident}: bentuk harus memiliki sumber tampak, deskripsi, sumbu dan dimensi yang jelas.")
        op = feature.get("operation")
        expected_op = "cut" if kind in cuts else "finish" if kind in {"fillet", "chamfer"} else "pattern" if kind == "pattern" else "add" if kind != "thread" else None
        if (expected_op and op != expected_op) or (kind == "thread" and op not in {"add", "cut", "annotation"}):
            raise ValueError(f"{ident}: operasi tidak sesuai; lubang/alur harus membuang material, bukan menambah solid.")
        if required.get(kind, set()) - refs.keys():
            raise ValueError(f"{ident}: dimensi lokal {kind} belum lengkap ({', '.join(sorted(required[kind] - refs.keys()))}).")
        resolved = {role: resolve(ref, role, component) for role, ref in refs.items()}
        if "count" in resolved and resolved["count"] != quantity:
            raise ValueError(f"{ident}: quantity berbeda dari callout jumlah fitur.")
        if quantity > 1 and ("count" not in resolved or not any(role in resolved for role in ("spacing", "pcd", "offset_x", "offset_y", "angle"))):
            raise ValueError(f"{ident}: fitur berulang perlu jumlah dan posisi/pola yang terbukti, bukan perkiraan.")
        if kind in {"counterbore", "countersink"} and resolved["outer_diameter"] <= resolved["diameter"]:
            raise ValueError(f"{ident}: diameter recess harus lebih besar dari bore tembus.")
        if kind == "slot" and resolved["length"] < resolved["width"]:
            raise ValueError(f"{ident}: panjang slot tidak boleh lebih kecil dari lebarnya.")
        segment_refs = []
        if kind == "stepped_shaft":
            segments = feature.get("axial_segments")
            if not isinstance(segments, list) or len(segments) < 2:
                raise ValueError(f"{ident}: poros bertingkat harus memuat diameter dan panjang tiap segmen.")
            total = 0
            for segment in segments:
                if not isinstance(segment, dict):
                    raise ValueError(f"{ident}: segmen poros tidak valid.")
                resolve(segment.get("diameter"), "diameter", component)
                total += resolve(segment.get("length"), "length", component)
                segment_refs.extend([segment["diameter"], segment["length"]])
            if abs(total - resolved["length"]) > 0.001:
                raise ValueError(f"{ident}: jumlah panjang segmen poros berbeda dari panjang total.")
        graph[ident] = {"spec": feature, "component": component, "values": resolved, "refs": set(refs.values()) | set(segment_refs)}

    if {node["component"] for node in graph.values()} != parts:
        raise ValueError("Setiap komponen harus memiliki interpretasi bentuk di geometry_features.")
    for ident, node in graph.items():
        parent = node["spec"].get("parent")
        seen = {ident}
        while parent:
            if parent not in graph or parent in seen or graph[parent]["component"] != node["component"]:
                raise ValueError(f"{ident}: relasi fitur induk tidak valid atau bersiklus.")
            seen.add(parent)
            parent = graph[parent]["spec"].get("parent")
        parent = graph.get(node["spec"].get("parent"))
        if parent and parent["spec"]["operation"] == "add" and node["spec"]["operation"] == "cut":
            outer = parent["values"].get("diameter", parent["values"].get("outer_diameter"))
            bore = node["values"].get("diameter")
            # A cut external thread uses the stock's nominal diameter. It is
            # not a cylindrical bore through that stock. Dependency parents
            # can also be other cuts; those do not describe solid envelopes.
            if (node["spec"]["kind"] in {"through_hole", "blind_hole", "counterbore", "countersink"}
                    and outer and bore and bore >= outer):
                raise ValueError(f"{ident}: lubang lebih besar atau sama dengan solid induknya.")
            depth, length = node["values"].get("depth"), parent["values"].get("length", parent["values"].get("thickness"))
            if depth and length and node["spec"]["axis"] == parent["spec"]["axis"] and depth > length + 0.001:
                raise ValueError(f"{ident}: kedalaman potongan melampaui ketebalan induk pada sumbu yang sama.")

    covered = set()
    previous_step = 0
    for step in blueprint["feature_sequence"]:
        if step["step"] <= previous_step:
            raise ValueError("Nomor tahap CAD harus positif, unik, dan berurutan meningkat.")
        previous_step = step["step"]
        linked, bindings = step.get("geometry_ids"), step.get("dimension_bindings")
        if not isinstance(linked, list) or not linked or any(ident not in graph for ident in linked) or not isinstance(bindings, dict):
            raise ValueError("Setiap tahap CAD harus menunjuk geometry_ids dan dimension_bindings yang valid.")
        component = document_key(step.get("component") or blueprint["part_name"])
        if any(graph[ident]["component"] != component for ident in linked):
            raise ValueError("Tahap CAD tidak boleh mencampur fitur dari dokumen komponen berbeda.")
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in step["key_dimensions"].values()):
            raise ValueError("key_dimensions harus berisi angka JSON; ID sumber hanya di dimension_bindings.")
        for key, ref in bindings.items():
            value = step["key_dimensions"].get(key)
            if (ref not in values or type(value) not in (int, float) or not math.isfinite(value)
                    or abs(value - values[ref]) > 0.001):
                raise ValueError(f"Parameter CAD {key} tidak cocok dengan bukti dimensi {ref}.")
            row = evidence[ref]
            if document_key(row["component"]) != component:
                raise ValueError("Parameter CAD tidak boleh memakai ukuran dari dokumen komponen lain.")
            if (key.endswith("Mm") and row["kind"] in {"angle", "count"}) or (key.endswith("Deg") and row["kind"] != "angle"):
                raise ValueError(f"Satuan parameter CAD {key} tidak cocok dengan bukti dimensi {ref}.")
        if any(type(value) in (int, float) and key not in bindings for key, value in step["key_dimensions"].items()):
            raise ValueError("Setiap angka key_dimensions harus terikat ke bukti sumber, bukan tebakan baru.")
        needed = set().union(*(graph[ident]["refs"] for ident in linked))
        bound = set(bindings.values())
        def proven(ref, visiting=frozenset()):
            if ref in bound:
                return True
            row = evidence.get(ref, {})
            sources = row.get("depends_on") or []
            return (ref not in visiting and row.get("basis") == "derived" and bool(sources)
                    and all(proven(source, visiting | {ref}) for source in sources))
        missing = {ref for ref in needed if not proven(ref)}
        if missing:
            raise ValueError(f"Tahap {step['step']}: dimensi fitur {', '.join(sorted(missing))} hilang dari parameter/bukti derivasi rencana CAD.")
        for ident in linked:
            node = graph[ident]
            parent = node["spec"].get("parent")
            if parent and parent not in covered:
                raise ValueError(f"{ident}: buat fitur induk {parent} sebelum fitur turunannya.")
            if node["spec"]["kind"] == "thread":
                thread = step.get("thread") or {}
                size = re.fullmatch(r"M\s*(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)", str(thread.get("size", "")), re.I)
                actual = [float(value) for value in size.groups()] if size else []
                if actual != [node["values"]["diameter"], node["values"]["pitch"]] or thread.get("depthMm") != node["values"]["length"]:
                    raise ValueError("Ukuran/pitch/panjang ulir pada rencana CAD tidak cocok dengan interpretasi gambar.")
                if (node["spec"]["operation"] == "annotation") != (thread.get("modelled") is False):
                    raise ValueError("Bedakan ulir fisik dari anotasi kosmetik secara eksplisit.")
            covered.add(ident)
        covered.update(linked)
    if set(graph) - covered:
        raise ValueError("Ada bentuk/lubang/alur pada gambar yang belum masuk urutan fitur CAD.")
