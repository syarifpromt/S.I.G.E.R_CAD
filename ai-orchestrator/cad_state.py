"""Deterministic SOLIDWORKS session state and per-state MCP tool gating (FSM).

The LLM never receives the whole cad-engine catalog. Each request only exposes
the tools that are valid for the observed document/sketch state, and every
LLM-initiated call is checked again before it reaches SOLIDWORKS.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Any, Iterable

NO_DOC = "NO_DOC"
PART_IDLE = "PART_IDLE"
IN_SKETCH = "IN_SKETCH"
ASSEMBLY_IDLE = "ASSEMBLY_IDLE"
DRAWING_IDLE = "DRAWING_IDLE"
# Internal fallback when a document is active but its type was not reported.
DOC_ACTIVE = "DOC_ACTIVE"
PHASES = (NO_DOC, PART_IDLE, IN_SKETCH, ASSEMBLY_IDLE, DRAWING_IDLE, DOC_ACTIVE)

SESSION_TOOLS = frozenset({"sw_status", "sw_connect", "sw_help", "dialog_list", "dialog_respond"})
DOC_OPEN_TOOLS = frozenset({"doc_new", "doc_open", "doc_activate", "doc_list"})
DOC_MANAGE_TOOLS = frozenset({"doc_close", "doc_rebuild", "doc_cleanup", "doc_undo", "doc_units_set",
                              "doc_dependencies", "doc_pack"})
SAVE_TOOLS = frozenset({"doc_save"})
SKETCH_OPEN_TOOLS = frozenset({"sketch_start", "sketch_edit"})
SKETCH_CLOSE_TOOLS = frozenset({"sketch_finish"})
SKETCH_ENTITY_TOOLS = frozenset({
    "sketch_add", "sketch_chamfer", "sketch_construction_set", "sketch_convert", "sketch_delete",
    "sketch_dimension_add", "sketch_extend", "sketch_fillet", "sketch_import", "sketch_mirror",
    "sketch_offset", "sketch_pattern", "sketch_relation_add", "sketch_trim", "sketch_info",
    "sketch_rounded_polyline",
})
INSPECTION_TOOLS = frozenset({
    "model_info", "model_mass", "model_measure", "model_check", "model_review", "model_section",
    "model_compare", "model_cost", "model_cut_list", "feature_list", "feature_info", "face_list",
    "edge_list", "vertex_list", "body_list", "dimension_list", "view_screenshot", "view_set",
    "config_list", "equation_list", "prop_list", "material_list", "sim_list",
})
EXPORT_TOOLS = frozenset({"model_export", "model_export_all"})
PART_EDIT_TOOLS = frozenset({
    "feature_delete", "feature_rename", "feature_rollback", "feature_suppress_set", "feature_recognize",
    "dimension_set", "dimension_tolerance_set", "material_set", "material_add", "appearance_set",
    "equation_set", "equation_delete", "config_activate", "config_add", "config_delete", "config_rename",
    "config_table",
    "prop_set", "prop_delete", "sim_static", "sim_run", "sim_plot", "sim_delete",
    "sheetmetal_flatten", "sheetmetal_export_flat",
})
# Tools that create or change solid/surface geometry. A feature plan step must
# authorise them when plan execution is enforced.
_GEOMETRY_PREFIXES = ("feature_", "body_", "surface_", "sheetmetal_", "weldment_", "ref_")
_NON_GEOMETRY = INSPECTION_TOOLS | PART_EDIT_TOOLS | frozenset({"body_list", "body_save"})
EXTRA_GEOMETRY_TOOLS = frozenset({"face_edit", "part_derive", "mold_split", "body_save"})
ASSEMBLY_EDIT_TOOLS = frozenset({"hardware_part", "assembly_motion_preview"})
DRAWING_PREFIX = "drw_"
ASSEMBLY_PREFIX = "asm_"
FORBIDDEN_TOOLS = frozenset({"vba_run", "batch_execute_atomic"})

# Orchestrator built-in tools and the phases where each is meaningful.
BUILTIN_PHASES = {
    "cad_batch_execute": set(PHASES),
    "update_task_plan": set(PHASES),
    "submit_feature_plan": {NO_DOC, PART_IDLE, IN_SKETCH, DOC_ACTIVE},
    "register_blueprint_analysis": {NO_DOC, PART_IDLE, ASSEMBLY_IDLE, DOC_ACTIVE},
    "sketch_rounded_polyline": {IN_SKETCH},
    "assembly_motion_preview": {ASSEMBLY_IDLE},
    "ask_user_clarification": set(PHASES),
    "request_assembly_choice": set(PHASES),
}

SKETCH_CONSUMERS = frozenset({"feature_extrude", "feature_revolve", "feature_sweep", "feature_loft",
                              "feature_rib", "sheetmetal_base_flange", "surface_extrude", "surface_revolve"})


def is_geometry_tool(name: str) -> bool:
    """True for tools that create/modify part geometry (not inspection or metadata)."""
    name = (name or "").lower()
    if name in EXTRA_GEOMETRY_TOOLS:
        return True
    return name.startswith(_GEOMETRY_PREFIXES) and name not in _NON_GEOMETRY


def tool_category(name: str) -> str:
    name = (name or "").lower()
    if name in FORBIDDEN_TOOLS:
        return "forbidden"
    if name in BUILTIN_PHASES:
        return "builtin"
    for category, members in (("session", SESSION_TOOLS), ("doc_open", DOC_OPEN_TOOLS),
                              ("doc_manage", DOC_MANAGE_TOOLS), ("save", SAVE_TOOLS),
                              ("sketch_open", SKETCH_OPEN_TOOLS), ("sketch_close", SKETCH_CLOSE_TOOLS),
                              ("sketch_entity", SKETCH_ENTITY_TOOLS), ("inspection", INSPECTION_TOOLS),
                              ("export", EXPORT_TOOLS), ("part_edit", PART_EDIT_TOOLS),
                              ("assembly", ASSEMBLY_EDIT_TOOLS)):
        if name in members:
            return category
    if name.startswith(ASSEMBLY_PREFIX):
        return "assembly"
    if name.startswith(DRAWING_PREFIX):
        return "drawing"
    if name.startswith("sketch_"):
        return "sketch_entity"
    if is_geometry_tool(name):
        return "part_feature"
    return "unknown"


_COMMON = {"session", "doc_open", "doc_manage", "save", "inspection"}
PHASE_CATEGORIES = {
    NO_DOC: {"session", "doc_open", "unknown"},
    PART_IDLE: _COMMON | {"sketch_open", "part_feature", "part_edit", "export", "unknown"},
    IN_SKETCH: {"sketch_entity", "sketch_close"},
    ASSEMBLY_IDLE: _COMMON | {"assembly", "export", "unknown"},
    DRAWING_IDLE: _COMMON | {"drawing", "export", "unknown"},
    DOC_ACTIVE: _COMMON | {"sketch_open", "part_feature", "part_edit", "assembly", "drawing", "export", "unknown"},
}
# A modal SOLIDWORKS dialog can appear while a sketch is open.
_SKETCH_SAFETY = frozenset({"dialog_list", "dialog_respond", "sw_status"})


def tool_allowed_in_phase(name: str, phase: str) -> bool:
    lowered = (name or "").lower()
    category = tool_category(lowered)
    if category == "forbidden":
        return False
    if category == "builtin":
        return phase in BUILTIN_PHASES[lowered]
    if phase == IN_SKETCH and lowered in _SKETCH_SAFETY:
        return True
    return category in PHASE_CATEGORIES.get(phase, set())


def _doc_type_from_ref(value: Any) -> str | None:
    suffix = PureWindowsPath(str(value or "")).suffix.lower()
    return {".sldprt": "part", ".sldasm": "assembly", ".slddrw": "drawing"}.get(suffix)


def _normalize_type(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    for kind in ("part", "assembly", "drawing"):
        if kind in text:
            return kind
    return None


def _name_of(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        for key in ("name", "title", "feature"):
            if isinstance(value.get(key), str) and value[key].strip():
                return value[key].strip()
    return None


@dataclass
class CadSessionState:
    active_doc: str | None = None
    doc_type: str | None = None  # part | assembly | drawing | unknown | None
    in_sketch: bool = False
    active_sketch: str | None = None
    last_sketch: str | None = None
    last_feature: str | None = None
    # False until a document tool reported the real session. Until then the
    # LLM is only offered NO_DOC tools, but the pre-check does not reject
    # document-scoped tools on an assumption: SOLIDWORKS may already have one.
    observed: bool = False

    @property
    def phase(self) -> str:
        if self.in_sketch:
            return IN_SKETCH
        if not self.doc_type:
            return NO_DOC
        return {"part": PART_IDLE, "assembly": ASSEMBLY_IDLE, "drawing": DRAWING_IDLE}.get(self.doc_type, DOC_ACTIVE)

    @property
    def precheck_phase(self) -> str:
        if self.phase == NO_DOC and not self.observed:
            return DOC_ACTIVE
        return self.phase

    def copy(self) -> "CadSessionState":
        return copy.copy(self)

    def summary(self) -> dict[str, Any]:
        return {"phase": self.phase, "active_doc": self.active_doc, "doc_type": self.doc_type,
                "in_sketch": self.in_sketch, "active_sketch": self.active_sketch,
                "last_feature": self.last_feature}

    def allowed(self, name: str) -> bool:
        """Exposure: whether the tool is offered to the LLM in the current state."""
        return tool_allowed_in_phase(name, self.phase)

    def rejection(self, name: str) -> str | None:
        """Explain why a tool cannot run in the current state, with the next valid action."""
        phase, category = self.precheck_phase, tool_category(name)
        if tool_allowed_in_phase(name, phase):
            return None
        prefix = f"Pre-check state CAD menolak `{name}` (state {self.phase}). "
        if category == "forbidden":
            return prefix + "Tool ini dinonaktifkan untuk agen; gunakan tool fitur bertipe yang tersedia."
        if phase == IN_SKETCH:
            return prefix + (f"Sketch '{self.active_sketch or 'aktif'}' masih terbuka. Lengkapi entitas 2D, dimensi atau relasi, "
                             f"lalu panggil `sketch_finish` sebelum `{name}`. Fitur 3D dan `doc_save` diblokir selama sketch terbuka.")
        if phase == NO_DOC:
            return prefix + ("Belum ada dokumen aktif. Panggil `doc_new` (type part/assembly), `doc_open`, atau "
                             "`doc_list` lalu `doc_activate` pada dokumen yang benar terlebih dahulu.")
        if category in {"sketch_entity", "sketch_close"}:
            return prefix + "Tidak ada sketch terbuka. Panggil `sketch_start` pada plane/face yang benar sebelum menggambar entitas 2D."
        if phase == PART_IDLE and category == "assembly":
            return prefix + ("Dokumen aktif adalah part. Simpan part ini, lalu buat/aktifkan dokumen assembly "
                             "sebelum memanggil tool assembly.")
        if phase == PART_IDLE and category == "drawing":
            return prefix + "Dokumen aktif adalah part; tool drawing hanya untuk dokumen drawing."
        if phase == ASSEMBLY_IDLE:
            return prefix + ("Dokumen aktif adalah assembly. Hanya tool komponen, mate, explode/BOM, inspeksi dan simpan "
                             "yang tersedia; aktifkan dokumen part bila fitur part perlu diubah.")
        if phase == DRAWING_IDLE:
            return prefix + "Dokumen aktif adalah drawing; aktifkan part/assembly untuk memodelkan geometri."
        return prefix + "Tool tidak sesuai dengan dokumen aktif saat ini."

    # --- Transitions -------------------------------------------------
    def _set_document(self, document: Any, fallback_name: Any = None, fallback_type: str | None = None) -> None:
        doc = document if isinstance(document, dict) else {}
        kind = _normalize_type(doc.get("type")) or fallback_type
        kind = kind or _doc_type_from_ref(doc.get("path")) or _doc_type_from_ref(fallback_name)
        self.active_doc = _name_of(doc) or _name_of(fallback_name) or self.active_doc
        self.doc_type = kind or "unknown"
        self.in_sketch = False
        self.active_sketch = None
        self.observed = True

    def _reset(self) -> None:
        self.active_doc = None
        self.doc_type = None
        self.in_sketch = False
        self.active_sketch = None
        self.observed = True

    def apply(self, name: str, args: dict | None, payload: Any = None, is_error: bool = False) -> None:
        """Advance the FSM after a successful tool. Failed tools do not change state."""
        if is_error:
            return
        name = (name or "").lower()
        args = args if isinstance(args, dict) else {}
        data = payload if isinstance(payload, dict) else {}
        document = data.get("document")
        if name == "doc_new":
            self._set_document(document, args.get("name"), _normalize_type(args.get("type")) or "part")
            self.last_feature = None
        elif name in {"doc_open", "doc_activate"}:
            ref = args.get("path") or args.get("doc") or args.get("file")
            self._set_document(document, data.get("doc") or ref, _doc_type_from_ref(ref))
        elif name == "doc_list":
            rows = data.get("documents", data.get("docs"))
            if isinstance(rows, list):
                rows = [row for row in rows if isinstance(row, dict)]

                def find(flag: str) -> dict | None:
                    ref = data.get(flag)
                    if isinstance(ref, dict):
                        return ref
                    marked = next((row for row in rows if row.get(flag) is True), None)
                    if marked is None and isinstance(ref, str):
                        marked = next((row for row in rows
                                       if ref in {row.get("title"), row.get("handle"), row.get("name")}), None)
                    return marked

                # Tools act on cad-engine's target document, not merely the window in front.
                current = find("target") or find("active")
                if current is not None:
                    if not self.in_sketch or _name_of(current) != self.active_doc:
                        self._set_document(current)
                elif not rows:
                    self._reset()
        elif name == "doc_close":
            target = args.get("doc")
            if not target or not self.active_doc or str(target).casefold() in {
                    self.active_doc.casefold(), PureWindowsPath(self.active_doc).stem.casefold()}:
                self._reset()
        elif name in SKETCH_OPEN_TOOLS:
            if not self.doc_type:
                self.doc_type = "part"
            self.in_sketch = True
            self.active_sketch = _name_of(data.get("sketch")) or _name_of(data.get("name")) or _name_of(args.get("sketch"))
        elif name == "sketch_finish":
            self.in_sketch = False
            self.last_sketch = _name_of(data.get("sketch")) or self.active_sketch or self.last_sketch
            self.active_sketch = None
        elif is_geometry_tool(name):
            if name in SKETCH_CONSUMERS:
                self.in_sketch = False
                self.active_sketch = None
            feature = data.get("feature") or data.get("featureName") or data.get("name") or args.get("name")
            self.last_feature = _name_of(feature) or name
        if name == "doc_save" and isinstance(document, dict) and _name_of(document):
            self.active_doc = _name_of(document)
        # A successful document-scoped call proves a document exists even when the
        # session was not observed yet; infer its type from the tool family.
        if (not self.doc_type and name != "doc_close"
                and tool_category(name) not in {"session", "doc_open", "builtin", "forbidden", "unknown"}):
            category = tool_category(name)
            self.doc_type = ("assembly" if category == "assembly" else "drawing" if category == "drawing"
                             else "part" if category in {"part_feature", "sketch_open", "sketch_entity", "sketch_close"}
                             else _normalize_type((document or {}).get("type") if isinstance(document, dict) else None)
                             or "unknown")
            self.active_doc = self.active_doc or _name_of(data.get("doc")) or _name_of(args.get("doc"))

    def simulate_batch(self, steps: Iterable[dict]) -> str | None:
        """Validate a batch against optimistic transitions before its first side effect."""
        state = self.copy()
        for index, step in enumerate(steps, 1):
            tool = step.get("tool") if isinstance(step, dict) else None
            args = step.get("args") if isinstance(step, dict) and isinstance(step.get("args"), dict) else {}
            reason = state.rejection(tool or "")
            if reason:
                return f"Langkah {index} batch: {reason}"
            optimistic = None
            if tool in {"doc_open", "doc_activate"}:
                ref = args.get("path") or args.get("doc")
                optimistic = {"document": {"title": ref, "type": _doc_type_from_ref(ref) or "unknown"}}
            elif tool in SKETCH_OPEN_TOOLS:
                optimistic = {"sketch": args.get("sketch") or "$batch_sketch"}
            state.apply(tool, args, optimistic)
        return None


def filter_tools_for_state(tools: Iterable[Any], state: CadSessionState, *, hidden: Iterable[str] = ()) -> list[Any]:
    hidden_names = {str(name).lower() for name in hidden}
    return [tool for tool in tools
            if state.allowed(tool.name) and tool.name.lower() not in hidden_names]


def builtin_names_for_state(state: CadSessionState, *, hidden: Iterable[str] = ()) -> set[str]:
    hidden_names = set(hidden)
    return {name for name, phases in BUILTIN_PHASES.items() if state.phase in phases and name not in hidden_names}


def normalize_error(text: Any) -> str:
    """Compare repeated failures independent of volatile numbers/whitespace."""
    lowered = re.sub(r"\s+", " ", str(text or "").lower())
    return re.sub(r"\d+(?:\.\d+)?", "#", lowered).strip()[:240]


def repair_instruction(tool: str, error: Any, state: CadSessionState) -> str:
    """Specific next action for a failure that repeated identically."""
    text = str(error or "")
    lowered = text.lower()
    if "dialog_blocking" in lowered or "dialog" in lowered and "block" in lowered:
        return "SOLIDWORKS menampilkan dialog modal: panggil `dialog_list`, jawab dengan `dialog_respond`, lalu periksa `sw_status`."
    if "pre-check state cad" in lowered or "state " in lowered and "menolak" in lowered:
        return f"Ikuti state aktif {state.phase}: gunakan hanya tool yang tersedia pada state ini sesuai petunjuk penolakan."
    if re.search(r"self.?intersect|bersilang|bertumpuk|contour|kontur|profile.*invalid|profil.*tidak valid", lowered):
        return ("Profil sketch tidak valid: buat kontur tertutup tunggal tanpa garis internal/tumpang tindih "
                "(gunakan `sketch_rounded_polyline` atau pisahkan fitur), periksa `sketch_info`, baru `sketch_finish` dan fitur.")
    if re.search(r"not.?found|tidak ditemukan|no (?:face|edge|entity)|selection|expect", lowered):
        return ("Referensi entitas tidak cocok: inspeksi `face_list`/`edge_list`/`feature_list`, gunakan id atau "
                "filter `where` dari hasil aktual, jangan menebak koordinat atau nama.")
    if "verify_failed" in lowered and "thread" in tool:
        return "Ulir gagal diverifikasi: periksa panjang dan diameter muka silinder lewat `face_list` sebelum `feature_thread`."
    if "sketch" in lowered and re.search(r"open|terbuka|aktif|active", lowered):
        return "Tutup sketch aktif dengan `sketch_finish` sebelum fitur berikutnya."
    if "timeout" in lowered:
        return "Panggilan melebihi batas waktu: periksa `sw_status`, lalu sederhanakan fitur (profil/jumlah instance lebih kecil)."
    if "tidak tersedia" in lowered or "not available" in lowered:
        return f"Tool tersebut tidak tersedia pada state {state.phase}; pilih tool dari daftar yang dikirim sistem."
    if tool.startswith("feature_"):
        return ("Fitur ditolak SOLIDWORKS dan telah di-rollback: ubah kondisi akhir/arah (mis. `through_all_both`, `reverse`), "
                "pastikan sketch tertutup pada plane/face yang benar, atau periksa ukuran terhadap solid induk dengan `model_info`.")
    return ("Jangan ulangi panggilan identik. Ubah argumen (plane/face/arah/ukuran) atau pendekatan fitur, "
            "dan inspeksi `model_info`/`feature_list` sebelum mencoba lagi.")
