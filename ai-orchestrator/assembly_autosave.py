"""Select and verify the exact assembly; never infer success from part saves."""
import os
from pathlib import Path


def _assembly(row: dict) -> bool:
    return str(row.get("type", row.get("documentType", ""))).lower() in {"assembly", "asm", "sldasm", "2"}


def select_assembly_document(payload: dict, target: str | None = None) -> dict | None:
    rows = payload.get("documents", payload.get("docs", []))
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    for key in ("document", "target", "active", "activeDocument"):
        if isinstance(payload.get(key), dict) and payload[key] not in rows:
            rows.append(payload[key])
    rows = [r for r in rows if _assembly(r)]

    def matches(row, value):
        return isinstance(value, str) and value.casefold() in {
            str(row.get(key) or "").casefold() for key in ("handle", "title", "name", "path")
        }

    if target:
        # A known assembly must not silently fall back to a different open assembly.
        return next((r for r in rows if matches(r, target)), None)
    for key in ("target", "active"):
        marked = [r for r in rows if r.get(key) is True or matches(r, payload.get(key)) or r == payload.get(key)]
        if len(marked) == 1:
            return marked[0]
    return rows[0] if len(rows) == 1 else None


def same_path(left: str | Path, right: str | Path) -> bool:
    return os.path.normcase(str(Path(left).resolve())) == os.path.normcase(str(Path(right).resolve()))


def verify_assembly_save(payload: dict, expected_path: Path) -> dict:
    document = payload.get("document") or {}
    if not isinstance(document, dict):
        raise ValueError("Hasil penyimpanan assembly tidak valid.")
    reported = payload.get("savedTo") or document.get("path")
    if not reported or not same_path(reported, expected_path):
        raise ValueError("SOLIDWORKS belum mengonfirmasi penyimpanan assembly ke lokasi yang diminta.")
    if expected_path.suffix.lower() != ".sldasm" or (document.get("type") is not None and not _assembly(document)):
        raise ValueError("Dokumen yang disimpan bukan assembly .SLDASM.")
    if document.get("dirty") is True:
        raise ValueError("Dokumen assembly masih memiliki perubahan yang belum tersimpan.")
    if not expected_path.is_file() or expected_path.stat().st_size <= 0:
        raise ValueError("File assembly belum ditemukan atau masih kosong setelah penyimpanan.")
    return {"filename": expected_path.name, "path": str(expected_path)}
