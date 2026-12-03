"""Auditable feature families; tool presence is not proof of license or live verification."""
from __future__ import annotations

# Explicit families avoid relying on English descriptions matching Indonesian requests.
FAMILIES = (
    ("sketch", "Sketsa parametrik", r"sketsa|sketch|constraint|kendala|dimensi", ("sketch_", "dimension_")),
    ("part", "Part parametrik", r"part|extrude|revolve|fillet|chamfer|loft|sweep", ("feature_",)),
    ("surface", "Surface dan multibody", r"surface|permukaan|multibody|multi.body|gabung.body|split.body", ("surface_", "body_", "face_edit")),
    ("assembly", "Assembly", r"assembly|assembl[iy]|rakitan|rakit|mate|komponen", ("asm_", "part_derive", "body_save", "hardware_")),
    ("drawing", "Drawing teknik", r"drawing|gambar.teknik|lembar|sheet|tampak.potong|section.view|anotasi|annotation", ("drw_",)),
    ("sheetmetal", "Sheet metal", r"sheet.?metal|pelat|plat|tekuk|bending|flange|flat.pattern", ("sheetmetal_",)),
    ("weldment", "Weldment", r"weldment|\blas\b|rangka|structural.member|cut.list", ("weldment_", "model_cut_list")),
    ("configuration", "Konfigurasi dan persamaan", r"konfigurasi|configuration|config_|equation|persamaan|design.table|properti|property", ("config_", "equation_", "prop_")),
    ("inspection", "Inspeksi dan kualitas", r"ukur|measure|massa|mass|kualitas|quality|interferen|ketebalan|thickness|draft.analysis|banding|compare", ("model_", "face_list", "edge_list", "vertex_list")),
    ("simulation", "Simulasi statik", r"simulasi|simulation|tegangan|stress|beban|static|finite.element|\bfea\b", ("sim_", "material_")),
    ("references", "Geometri referensi", r"datum|reference|referensi|coordinate|koordinat|sumbu|axis|plane", ("ref_",)),
    ("exchange", "File dan pertukaran data", r"ekspor|export|impor|import|\bstep\b|\bstl\b|\biges\b|\bdxf\b|pack.and.go|dependenc|referensi.file", ("model_export", "doc_open", "doc_pack", "doc_dependencies", "sketch_import")),
    ("presentation", "Material dan tampilan", r"material|bahan|warna|color|appearance|transparan|screenshot", ("material_", "appearance_", "view_")),
)

GAPS = {
    "advanced_sketch": "Belum ada tool khusus Fully Define, blok sketsa, atau sketch picture.",
    "advanced_surface": "Belum ada tool khusus boundary surface, untrim, atau surface flatten.",
    "routing": "Belum ada integrasi Routing pipa, tubing, dan kabel listrik.",
    "motion": "Pratinjau kinematik tersedia; belum ada solver native Motion Analysis/dinamika.",
    "advanced_simulation": "Belum ada workflow khusus nonlinear, fatigue, buckling, thermal, atau Flow Simulation.",
    "manufacturing": "Belum ada integrasi toolpath/postprocessor SOLIDWORKS CAM.",
    "data_management": "Belum ada integrasi checkout, revisi, dan vault PDM/PLM.",
    "inspection_mbd": "Belum ada workflow khusus Inspection, DimXpert/MBD dan publikasi 3D PDF.",
    "rendering": "Appearance/screenshot tersedia; belum ada integrasi Visualize photorealistic rendering.",
}


def family_tool_names(names, selectors):
    return {name for name in names if any(name.startswith(s) if s.endswith("_") else name == s for s in selectors)}


def capability_report(tool_names):
    names = {str(n).lower() for n in tool_names}
    return {
        "tool_count": len(names),
        "basis": "Katalog tool terdaftar; bukan jaminan lisensi, instalasi add-in, atau kelulusan uji model langsung.",
        "families": [{"id": key, "name": label, "status": "available_tools" if (tools := sorted(family_tool_names(names, selectors))) else "unavailable", "tools": tools}
                     for key, label, _, selectors in FAMILIES],
        "gaps": GAPS,
        "assembly_policy": "Assembly inti terlebih dahulu; BOM dan exploded view hanya setelah dipilih pengguna.",
    }
