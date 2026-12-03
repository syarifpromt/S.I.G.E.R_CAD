"""Explicit document selection and verified native saves shared by all workflows."""
from pathlib import Path
from assembly_autosave import same_path


def select_document(payload: dict, target: str | None = None) -> dict:
    rows = payload.get("documents", payload.get("docs", []))
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    for key in ("document", "target", "active", "activeDocument"):
        row = payload.get(key)
        if isinstance(row, dict) and row not in rows:
            rows.append(row)
    def matches(row, ref):
        return isinstance(ref, str) and ref.casefold() in {str(row.get(k) or "").casefold() for k in ("handle", "title", "path", "name")}
    if target:
        found = next((r for r in rows if matches(r, target)), None)
        if not found:
            raise ValueError("Dokumen model yang dikerjakan tidak ditemukan; penyimpanan dokumen lain diblokir.")
        return found
    for key in ("target", "active"):
        candidates = [r for r in rows if r.get(key) is True or matches(r, payload.get(key)) or r == payload.get(key)]
        if len(candidates) == 1:
            return candidates[0]
    if len(rows) == 1:
        return rows[0]
    raise ValueError("Dokumen target belum dapat dipastikan.")


def unique_destination(path: Path) -> Path:
    base, index = path, 2
    while path.exists():
        path = base.with_name(f"{base.stem}_{index}{base.suffix}")
        index += 1
    return path


def verify_document_save(payload: dict, expected: Path) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Hasil penyimpanan bukan data verifikasi yang valid.")
    doc = payload.get("document") or {}
    reported = payload.get("savedTo") or doc.get("path")
    if not reported or not same_path(reported, expected):
        raise ValueError("Penyimpanan belum dikonfirmasi pada lokasi yang diminta.")
    if expected.suffix.lower() not in {".sldprt", ".sldasm", ".slddrw"} or doc.get("dirty") is True:
        raise ValueError("Dokumen native belum tersimpan dengan benar.")
    if not expected.is_file() or expected.stat().st_size <= 0:
        raise ValueError("File model belum ditemukan atau masih kosong setelah penyimpanan.")
    return {"filename": expected.name, "path": str(expected)}
