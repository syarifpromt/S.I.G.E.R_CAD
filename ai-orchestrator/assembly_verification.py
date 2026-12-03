"""Interpret actual assembly checks, retaining actionable engineering failures."""
from typing import Any

FINAL_ASSEMBLY_CHECKS = ("asm_component_list", "asm_mate_list", "asm_interference")
FRESH_ASSEMBLY_CHECKS = FINAL_ASSEMBLY_CHECKS


def assembly_check_issue(tool: str, result: Any, expected_components: int = 2) -> str | None:
    if not isinstance(result, dict):
        return f"{tool}: hasil pemeriksaan bukan data JSON yang valid"
    if tool == "asm_component_list":
        rows, total = result.get("components"), result.get("total")
        if not isinstance(rows, list) or type(total) is not int:
            return "Daftar komponen belum mengembalikan jumlah dan data komponen"
        if total < expected_components:
            return f"Jumlah komponen {total}, seharusnya minimal {expected_components}"
        if result.get("truncated") or len(rows) < total:
            return "Daftar komponen belum lengkap; periksa seluruh halaman"
        invalid = [str(c.get("name", "?")) for c in rows if isinstance(c, dict)
                   and (c.get("constrained") in {"over", "no_solution", "invalid"}
                        or c.get("suppression") == "suppressed")]
        if invalid:
            return "Komponen tidak terselesaikan atau suppressed: " + ", ".join(invalid)
    elif tool == "asm_mate_list":
        rows = result.get("mates")
        if not isinstance(rows, list) or type(result.get("inError")) is not int:
            return "Daftar mate belum mengembalikan status error yang valid"
        bad = [str(m.get("name", "?")) for m in rows if isinstance(m, dict) and m.get("error")]
        if result["inError"] or bad:
            return "Mate bermasalah: " + (", ".join(bad) or str(result["inError"]))
        if result.get("truncated") or result.get("total", len(rows)) > len(rows):
            return "Daftar mate belum lengkap; periksa seluruh halaman"
    elif tool == "asm_interference":
        count = result.get("count")
        if type(count) is not int:
            return "Pemeriksaan tabrakan belum mengembalikan jumlah benturan yang valid"
        if count:
            pairs = []
            for collision in result.get("interferences", [])[:8]:
                names = " / ".join(str(c) for c in collision.get("components", []))
                pairs.append(f"{names}: {collision.get('volumeMm3', '?')} mm3")
            return f"Ada {count} benturan antar komponen" + (" (" + "; ".join(pairs) + ")" if pairs else "")
    elif tool == "asm_explode" and result.get("exploded") is True:
        return "Kembalikan exploded view ke posisi assembled (collapse=true) sebelum verifikasi akhir"
    return None
