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

    def issues(self):
        issues = []
        remaining = list(self.receipts)
        for requirement in self.requirements:
            component = requirement["component"]
            label = f"{component or 'komponen belum ditentukan'}: {requirement['label']}"
            depth = requirement["depth"]
            if (not component or not requirement["size"] or isinstance(depth, bool)
                    or not isinstance(depth, (int, float)) or not math.isfinite(depth) or depth <= 0):
                issues.append(f"Spesifikasi ulir belum lengkap ({label}); isi component, size Mdiameterxpitch dan depthMm dari gambar, klarifikasi bila tidak terbaca")
                continue
            match = next((receipt for receipt in remaining
                          if receipt["doc"] == _document(component)
                          and receipt["size"] == requirement["size"]
                          and isinstance(receipt["depth"], (int, float))
                          and abs(receipt["depth"] - depth) <= 0.1), None)
            if match is None:
                issues.append(f"Ulir belum dibuat/terverifikasi ({label}); jalankan feature_thread dengan ukuran, pitch, panjang dan dokumen sesuai gambar. Nama fitur/cosmetic thread tidak cukup")
            else:
                remaining.remove(match)
        return issues
