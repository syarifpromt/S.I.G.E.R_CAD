"""Check declared drawing threads against successful native modelling receipts.

This checks execution coverage, not a dimensional inspection of the whole model.
"""
import math
import re
from pathlib import PureWindowsPath


def _document(value):
    path = PureWindowsPath(str(value or "").strip())
    return (path.stem if path.suffix.casefold() in {".sldprt", ".sldasm"} else path.name).casefold()


def _metric(value):
    match = re.search(r"\bM\s*(\d+(?:[.,]\d+)?)\s*[xX×]\s*(\d+(?:[.,]\d+)?)", str(value), re.I)
    return [float(v.replace(",", ".")) for v in match.groups()] if match else None


class DrawingDimensionChecks:
    """Compare each declared part envelope with native model_info, never the assembly box."""
    def __init__(self):
        self.expected = {}
        self.checked = set()

    def register(self, dimensions, *, required_count=0):
        if not isinstance(dimensions, list):
            dimensions = []
        expected = {}
        for item in dimensions:
            if not isinstance(item, dict) or not isinstance(item.get("component"), str) or not item["component"].strip():
                return "Setiap component_dimensions_mm harus menyebut nama dokumen komponen."
            values = [item.get(axis) for axis in ("length", "width", "height")]
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in values):
                return "Dimensi setiap komponen harus length, width, height positif dalam mm."
            key = _document(item["component"])
            if key in expected:
                return "Nama komponen pada component_dimensions_mm harus unik."
            expected[key] = sorted(float(v) for v in values)
        if len(expected) < required_count:
            return "Lengkapi component_dimensions_mm untuk SETIAP jenis part dari tampak dan potongan gambar sebelum CAD; jangan memakai bounding box assembly untuk semua part. Klarifikasi ukuran yang tidak terbaca."
        self.expected = expected
        self.checked.clear()
        return None

    def register_locked_table(self, locked_table):
        """Register locked component envelopes (when all 3 axes are proven) for final model_info checks."""
        if not isinstance(locked_table, dict) or not locked_table.get("locked"):
            return None
        rows = []
        for env in locked_table.get("envelope_bindings") or []:
            vals = [env.get("length_mm"), env.get("width_mm"), env.get("height_mm")]
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 for v in vals):
                rows.append({
                    "component": env["component"],
                    "length": float(vals[0]),
                    "width": float(vals[1]),
                    "height": float(vals[2]),
                })
        if rows:
            for item in rows:
                key = _document(item["component"])
                self.expected[key] = sorted([item["length"], item["width"], item["height"]])
                self.checked.discard(key)
        return None

    def check(self, document, box):
        key = _document(document)
        self.checked.discard(key)
        if not self.expected:
            return None
        if key not in self.expected:
            return f"Dimensi komponen {document} belum dideklarasikan dalam component_dimensions_mm."
        if (not isinstance(box, list) or len(box) != 3
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in box)):
            return f"Jalankan model_info pada part {document} untuk memeriksa bounding box komponen."
        actual = sorted(box)
        expected = self.expected[key]
        if any(abs(a - e) > 0.5 for a, e in zip(actual, expected)):
            return f"Dimensi part {document} tidak sesuai: terukur {actual} mm, spesifikasi {expected} mm (selisih >0.5 mm). Koreksi komponen ini sebelum disimpan; jangan ubah spesifikasi agar mengikuti model salah."
        self.checked.add(key)
        return None

    def issues(self):
        return [f"Dimensi part {name} belum cocok/terverifikasi lewat model_info komponen" for name in self.expected if name not in self.checked]

    def invalidate(self, document):
        self.checked.discard(_document(document))


class DrawingThreadChecks:
    def __init__(self, receipts=None):
        self.requirements = []
        self.receipts = list(receipts or [])

    def register(self, features, part_name, *, assembly=False):
        requirements = []
        for feature in features:
            dims = feature.get("key_dimensions", {})
            label = str(feature.get("feature", ""))
            spec = feature.get("thread")
            if isinstance(spec, dict) and spec.get("modelled") is False:
                continue
            if not isinstance(spec, dict):
                if not (re.search(r"\b(?:ulir|drat|thread(?:ed|ing)?)\b", label, re.I)
                        or _metric(label)):
                    continue
                spec = {"size": dims.get("size") or dims.get("threadSize") or label,
                        "depthMm": dims.get("depthMm", dims.get("lengthMm"))}
            requirements.append({"label": label,
                                 "component": feature.get("component") or (None if assembly else part_name),
                                 "size": _metric(spec.get("size")), "depth": spec.get("depthMm")})
        self.requirements = requirements

    def record(self, tool, args, payload, *, document=None):
        # Cosmetic annotations and names such as Threaded_End do not cut a thread.
        if tool != "feature_thread" or not isinstance(payload, dict):
            return
        self.receipts.append({"doc": _document(payload.get("doc") or document or args.get("doc")),
                              "size": _metric(args.get("size")),
                              "depth": args.get("depthMm")})

    def invalidate(self, document):
        self.receipts = [r for r in self.receipts if r["doc"] != _document(document)]

    def register_locked_table(self, locked_table):
        """Ensure every locked thread callout from the OCR table is verified before saving."""
        if not isinstance(locked_table, dict) or not locked_table.get("locked"):
            return
        existing_keys = {
            (_document(r.get("component")), tuple(r.get("size") or ()))
            for r in self.requirements
        }
        for item in locked_table.get("locked_threads") or []:
            dia = item.get("diameter_mm")
            pitch = item.get("pitch_mm")
            size = [float(dia), float(pitch)] if dia and pitch else None
            key = (_document(item.get("component")), tuple(size or ()))
            if size and key not in existing_keys:
                self.requirements.append({
                    "label": item.get("raw_text") or item.get("size") or "Ulir terkunci",
                    "component": item.get("component"),
                    "size": size,
                    "depth": item.get("length_mm"),
                    "optional_depth": item.get("length_mm") is None,
                })
                existing_keys.add(key)

    def issues(self):
        issues = []
        remaining = list(self.receipts)
        for requirement in self.requirements:
            component = requirement["component"]
            label = f"{component or 'komponen belum ditentukan'}: {requirement['label']}"
            depth = requirement["depth"]
            optional_depth = bool(requirement.get("optional_depth"))
            has_depth = not isinstance(depth, bool) and isinstance(depth, (int, float)) and math.isfinite(depth) and depth > 0
            if not component or not requirement["size"] or (not optional_depth and not has_depth):
                issues.append(f"Spesifikasi ulir belum lengkap ({label}); isi component, size Mdiameterxpitch dan depthMm dari gambar, klarifikasi bila tidak terbaca")
                continue
            match = next((receipt for receipt in remaining
                          if receipt["doc"] == _document(component)
                          and receipt["size"] == requirement["size"]
                          and (not has_depth or (isinstance(receipt["depth"], (int, float)) and abs(receipt["depth"] - depth) <= 0.1))), None)
            if match is None:
                issues.append(f"Ulir belum dibuat/terverifikasi ({label}); jalankan feature_thread dengan ukuran, pitch, panjang dan dokumen sesuai gambar. Nama fitur/cosmetic thread tidak cukup")
            else:
                remaining.remove(match)
        return issues


def _sketch_circle_diameters(entities):
    diameters = []
    for item in entities or []:
        if not isinstance(item, dict):
            continue
        if item.get("construction") or item.get("forConstruction"):
            continue
        kind = str(item.get("kind") or item.get("type") or "").strip().lower()
        if kind != "circle":
            continue
        dia = None
        for key in ("diameterMm", "diameter", "d"):
            val = item.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0:
                dia = float(val)
                break
        if dia is None:
            for key in ("radiusMm", "radius", "r"):
                val = item.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0:
                    dia = float(val) * 2.0
                    break
        if dia is not None:
            diameters.append(dia)
    return diameters


def _frame_axis(frame):
    normal = (frame or {}).get("normal") if isinstance(frame, dict) else None
    if not isinstance(normal, list) or len(normal) != 3:
        return None
    try:
        nx, ny, nz = (float(v) for v in normal)
    except (TypeError, ValueError):
        return None
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length <= 0:
        return None
    for axis, comp in (("x", nx), ("y", ny), ("z", nz)):
        if abs(comp) / length >= 0.99:
            return axis
    return None


class DrawingPatternChecks:
    """Verify locked pattern counts (and hole/PCD consistency when provided) against native execution receipts."""

    def __init__(self, receipts=None):
        self.requirements = []
        self.receipts = list(receipts or [])
        self._last_hole_diameter = {}

    def register_locked_table(self, locked_table):
        if not isinstance(locked_table, dict) or not locked_table.get("locked"):
            return
        self.requirements = [
            {
                "id": item.get("id") or "PAT",
                "component": item.get("component"),
                "count": int(item["count"]),
                "hole_diameter_mm": item.get("hole_diameter_mm"),
                "pcd_mm": item.get("pcd_mm"),
                "equally_spaced": bool(item.get("equally_spaced")),
                "label": item.get("target_feature") or "pola lubang/fitur",
            }
            for item in (locked_table.get("locked_patterns") or [])
            if isinstance(item, dict) and isinstance(item.get("count"), int) and item["count"] >= 2
        ]

    def record(self, tool, args, payload, *, document=None, sketch_entities=None, sketch_frame=None, paired_axes=None):
        if not isinstance(args, dict):
            return
        doc = _document((payload.get("doc") if isinstance(payload, dict) else None) or document or args.get("doc"))
        if tool in {"feature_pattern_circular", "feature_pattern_linear", "sketch_pattern"}:
            cnt = args.get("count")
            if isinstance(cnt, (int, float)) and int(cnt) >= 2:
                self.receipts.append({
                    "doc": doc,
                    "tool": tool,
                    "count": int(cnt),
                    "angle_deg": args.get("angleDeg"),
                    "diameter_mm": None,
                })
        elif tool == "feature_hole":
            pts = args.get("points")
            dia = args.get("diameterMm")
            if isinstance(pts, list) and len(pts) >= 2:
                self.receipts.append({
                    "doc": doc,
                    "tool": tool,
                    "count": len(pts),
                    "angle_deg": None,
                    "diameter_mm": dia,
                })
            elif isinstance(dia, (int, float)) and math.isfinite(dia) and dia > 0:
                self._last_hole_diameter[doc] = float(dia)
        elif tool == "feature_extrude" and bool(args.get("cut")):
            dias = _sketch_circle_diameters(sketch_entities)
            if len(dias) >= 2:
                clusters = []
                for d in dias:
                    placed = False
                    for cluster in clusters:
                        if abs(cluster[0] - d) <= 0.15:
                            cluster.append(d)
                            placed = True
                            break
                    if not placed:
                        clusters.append([d])
                for cluster in clusters:
                    if len(cluster) >= 2:
                        self.receipts.append({
                            "doc": doc,
                            "tool": "feature_extrude_multi_circle",
                            "count": len(cluster),
                            "angle_deg": None,
                            "diameter_mm": sum(cluster) / len(cluster),
                        })
            elif len(dias) == 1:
                self._last_hole_diameter[doc] = dias[0]
                end_mode = str(args.get("end") or "").strip().lower()
                axis = _frame_axis(sketch_frame)
                valid_axes = {str(a).lower() for a in (paired_axes or ())}
                if end_mode in {"through_all", "through_all_both"} and axis and axis in valid_axes:
                    self.receipts.append({
                        "doc": doc,
                        "tool": "feature_extrude_coaxial_pair",
                        "count": 2,
                        "angle_deg": None,
                        "diameter_mm": dias[0],
                    })
        elif tool == "feature_mirror":
            self.receipts.append({
                "doc": doc,
                "tool": "feature_mirror",
                "count": 2,
                "angle_deg": None,
                "diameter_mm": self._last_hole_diameter.get(doc),
            })

    def invalidate(self, document):
        target = _document(document)
        self.receipts = [r for r in self.receipts if r["doc"] != target]
        self._last_hole_diameter.pop(target, None)

    def issues(self):
        issues = []
        remaining = list(self.receipts)
        for req in self.requirements:
            comp = _document(req.get("component"))
            match = next(
                (
                    r for r in remaining
                    if r["doc"] == comp
                    and r["count"] == req["count"]
                    and (
                        req["hole_diameter_mm"] is None
                        or r["diameter_mm"] is None
                        or abs(float(r["diameter_mm"]) - float(req["hole_diameter_mm"])) <= 0.15
                    )
                ),
                None,
            )
            if match is None:
                hole_note = f" Ø{req['hole_diameter_mm']:g} mm" if req.get("hole_diameter_mm") else ""
                pcd_note = f" pada PCD Ø{req['pcd_mm']:g} mm" if req.get("pcd_mm") else ""
                issues.append(
                    f"Pola terkunci {req['component']}: {req['count']}x {req['label']}{hole_note}{pcd_note} "
                    "belum dieksekusi/terverifikasi (gunakan feature_pattern_circular/linear, feature_hole multi-titik, "
                    "multi-lingkaran dalam satu sketch cut, atau feature_mirror sesuai jumlah terkunci)"
                )
            else:
                remaining.remove(match)
        return issues
