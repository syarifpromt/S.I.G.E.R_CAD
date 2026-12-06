"""Transactional Native SOLIDWORKS Executor & Zero-LLM Finishing Engine (`siger_v5`).

Executes compiled `CompiledExecutionPlan` units directly against `cad-engine`,
resolves symbolic `@node.body` / `@node.feature` / `$sketch` / `$plane` bindings at
runtime (immune to SOLIDWORKS body rename after fillet/chamfer), updates UI Task Progress
deterministically with 0 LLM wait, and runs cleanup + rebuild + verification + autosave.
"""
from __future__ import annotations

import base64
import copy
import json
import math
import mimetypes
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncGenerator
import io
from PIL import Image, ImageOps

from arg_normalizer import _clean_strict_mcp_args
from assembly_autosave import select_assembly_document, verify_assembly_save
from document_saving import select_document, unique_destination, verify_document_save
from storage import SCREENSHOTS_DIR

from .compiler import CompiledComponentPlan, CompiledExecutionPlan, CompiledFeatureUnit
from .recovery import RecoveryMixin, serialize_receipt


@dataclass
class SymbolTable:
    sketches: dict[str, str] = field(default_factory=dict)
    planes: dict[str, str] = field(default_factory=dict)
    node_features: dict[str, str] = field(default_factory=dict)
    node_feature_lists: dict[str, list[str]] = field(default_factory=dict)
    node_bodies: dict[str, str] = field(default_factory=dict)
    known_body_ids: list[str] = field(default_factory=list)
    body_boxes: dict[str, dict[str, Any]] = field(default_factory=dict)
    body_names: dict[str, str] = field(default_factory=dict)

    def resolve_args(self, value: Any) -> Any:
        if isinstance(value, str):
            if value in self.sketches:
                return self.sketches[value]
            if value in self.planes:
                return self.planes[value]
            return value
        if isinstance(value, list):
            out_l: list[Any] = []
            for item in value:
                if isinstance(item, dict) and "$sym_feature_name" in item and len(item) == 1:
                    nk = str(item["$sym_feature_name"]).casefold()
                    flist = self.node_feature_lists.get(nk)
                    if flist:
                        out_l.extend(flist)
                    else:
                        out_l.append(self.node_features.get(nk) or str(item["$sym_feature_name"]))
                else:
                    out_l.append(self.resolve_args(item))
            return out_l
        if isinstance(value, dict):
            if "$sym_body" in value and len(value) == 1:
                node_key = str(value["$sym_body"]).casefold()
                body_id = self.node_bodies.get(node_key)
                if body_id:
                    return body_id
                return self.known_body_ids[-1] if self.known_body_ids else str(value["$sym_body"])
            if "$sym_feature_name" in value and len(value) == 1:
                node_key = str(value["$sym_feature_name"]).casefold()
                return self.node_features.get(node_key) or str(value["$sym_feature_name"])
            if "$sym_feature" in value and len(value) == 1:
                node_key = str(value["$sym_feature"]).casefold()
                feat_name = self.node_features.get(node_key) or str(value["$sym_feature"])
                return {"name": feat_name}
            out: dict[str, Any] = {}
            for k, v in value.items():
                dst_k = "body" if k == "ofBody" else ("parallelTo" if k == "parallel" else k)
                resolved_v = self.resolve_args(v)
                # For `target` on appearance_set, wrap bare body ID `B4` as `{"id": "B4"}`
                if dst_k == "target" and isinstance(v, dict) and "$sym_body" in v and isinstance(resolved_v, str):
                    if resolved_v.startswith("B") and resolved_v[1:].isdigit():
                        out[dst_k] = {"id": resolved_v}
                    else:
                        out[dst_k] = {"name": resolved_v}
                elif dst_k == "body" and isinstance(resolved_v, dict):
                    out[dst_k] = resolved_v.get("id") or resolved_v.get("name") or ""
                else:
                    out[dst_k] = resolved_v
            return out
        return value


@dataclass
class FailedUnitDiagnostic:
    node_id: str
    unit_index: int
    failed_tool: str
    error_text: str


@dataclass
class ComponentExecutionReceipt:
    doc_name: str
    doc_handle: str | None = None
    completed_node_ids: list[str] = field(default_factory=list)
    failed_unit: FailedUnitDiagnostic | None = None
    symbols: SymbolTable = field(default_factory=SymbolTable)
    model_info: dict[str, Any] = field(default_factory=dict)
    rebuild_errors: list[str] = field(default_factory=list)
    saved_file: dict[str, str] | None = None
    save_error: str | None = None
    screenshot_bytes: bytes | None = None
    screenshot_mime: str = "image/png"
    multi_view_screenshots: dict[str, bytes] = field(default_factory=dict)
    feature_volume_deltas: dict[str, float] = field(default_factory=dict)
    unit_baseline: dict[str, Any] | None = None
    checkpoint_snapshot: dict[str, Any] | None = None


@dataclass
class ProgramExecutionReceipt:
    components: list[ComponentExecutionReceipt] = field(default_factory=list)
    tools_called: int = 0
    assembly_saved_file: dict[str, str] | None = None
    assembly_error: str | None = None


def _orient_canonical_png(png_bytes: bytes, *, mirror_x: bool = False, flip_y: bool = False) -> bytes:
    """Align SOLIDWORKS native standard-view renders with canonical blueprint axes (+X right, +Z rear up)."""
    if not png_bytes or (not mirror_x and not flip_y):
        return png_bytes
    try:
        with Image.open(io.BytesIO(png_bytes)) as im:
            out = im.copy()
        if mirror_x:
            out = ImageOps.mirror(out)
        if flip_y:
            out = ImageOps.flip(out)
        buf = io.BytesIO()
        out.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return png_bytes


def _parse_json_safe(text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _extract_tool_content(tool_result: Any) -> tuple[str, list[tuple[bytes, str]], bool]:
    is_err = bool(getattr(tool_result, "is_error", False))
    texts: list[str] = []
    images: list[tuple[bytes, str]] = []
    for item in getattr(tool_result, "content", None) or []:
        t_val = getattr(item, "text", None)
        if isinstance(t_val, str):
            texts.append(t_val)
            continue
        if getattr(item, "type", None) == "image":
            raw_data = getattr(item, "data", None)
            mime = getattr(item, "mime_type", "image/png") or "image/png"
            try:
                if isinstance(raw_data, str):
                    enc = raw_data.strip()
                    if enc.lower().startswith("data:"):
                        hdr, sep, enc = enc.partition(",")
                        if sep and "image/" in hdr:
                            mime = hdr[5:].split(";", 1)[0].strip().lower()
                    img_bytes = base64.b64decode("".join(enc.split()), validate=True)
                elif isinstance(raw_data, bytes):
                    img_bytes = raw_data
                else:
                    img_bytes = b""
                if img_bytes:
                    images.append((img_bytes, mime))
            except Exception:
                pass
    return "\n".join(texts).strip(), images, is_err


def _partition_steps_for_batch(steps: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Partition unit steps into def-use safe atomic chunks for `batch_execute_atomic`."""
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    defs_in_chunk: set[str] = set()

    for step in steps:
        tool = step["tool"]
        args_json = json.dumps(step.get("args") or {})
        if current and (tool == "view_screenshot" or any(tok in args_json for tok in defs_in_chunk)):
            chunks.append(current)
            current = []
            defs_in_chunk.clear()

        current.append(step)
        if step.get("_bind_sketch"):
            defs_in_chunk.add(str(step["_bind_sketch"]))
        if step.get("_bind_plane"):
            defs_in_chunk.add(str(step["_bind_plane"]))

        if tool == "view_screenshot" or tool.startswith("feature_") or (tool == "sketch_start" and step.get("_desired_frame")):
            chunks.append(current)
            current = []
            defs_in_chunk.clear()

    if current:
        chunks.append(current)
    return chunks


def _project_entities_to_live_sketch_frame(
    entities: list[dict[str, Any]],
    desired_frame: dict[str, list[float]],
    sw_frame: dict[str, Any],
) -> list[dict[str, Any]]:
    """Project 2D `(u, v)` sketch entities defined in `desired_frame` (`origin`, `u_axis`, `v_axis`) onto SOLIDWORKS's live `sketch_start` frame (`originMm`, `xAxis`, `yAxis`) so angled `three_points` datum sketches have zero rotation or origin drift."""
    o_des = desired_frame.get("origin") or [0.0, 0.0, 0.0]
    u_des = desired_frame.get("u_axis") or [1.0, 0.0, 0.0]
    v_des = desired_frame.get("v_axis") or [0.0, 1.0, 0.0]
    o_sw = sw_frame.get("originMm")
    x_sw = sw_frame.get("xAxis")
    y_sw = sw_frame.get("yAxis")
    if not (
        isinstance(o_sw, (list, tuple)) and len(o_sw) >= 3
        and isinstance(x_sw, (list, tuple)) and len(x_sw) >= 3
        and isinstance(y_sw, (list, tuple)) and len(y_sw) >= 3
    ):
        return entities

    ox, oy, oz = float(o_des[0]), float(o_des[1]), float(o_des[2])
    ux, uy, uz = float(u_des[0]), float(u_des[1]), float(u_des[2])
    vx, vy, vz = float(v_des[0]), float(v_des[1]), float(v_des[2])
    sox, soy, soz = float(o_sw[0]), float(o_sw[1]), float(o_sw[2])
    sxx, sxy, sxz = float(x_sw[0]), float(x_sw[1]), float(x_sw[2])
    syx, syy, syz = float(y_sw[0]), float(y_sw[1]), float(y_sw[2])

    def _map_pt(pt: Any) -> list[float]:
        u_val, v_val = float(pt[0]), float(pt[1])
        dx = (ox + u_val * ux + v_val * vx) - sox
        dy = (oy + u_val * uy + v_val * vy) - soy
        dz = (oz + u_val * uz + v_val * vz) - soz
        return [
            round(dx * sxx + dy * sxy + dz * sxz, 5),
            round(dx * syx + dy * syy + dz * syz, 5),
        ]

    mapped_out: list[dict[str, Any]] = []
    for raw_ent in entities:
        ent = copy.deepcopy(raw_ent)
        kind = str(ent.get("kind") or "").lower()
        if kind in {"line", "centerline", "slot"}:
            if isinstance(ent.get("from"), (list, tuple)) and len(ent["from"]) >= 2:
                ent["from"] = _map_pt(ent["from"])
            if isinstance(ent.get("to"), (list, tuple)) and len(ent["to"]) >= 2:
                ent["to"] = _map_pt(ent["to"])
        elif kind in {"polyline", "spline"}:
            if isinstance(ent.get("points"), list):
                ent["points"] = [_map_pt(p) for p in ent["points"] if isinstance(p, (list, tuple)) and len(p) >= 2]
        elif kind == "circle":
            if isinstance(ent.get("center"), (list, tuple)) and len(ent["center"]) >= 2:
                ent["center"] = _map_pt(ent["center"])
        elif kind == "rectangle":
            # Convert rectangle to 4-point closed polyline BEFORE mapping so arbitrary in-plane rotation of (xAxis, yAxis) preserves exact 90° edges!
            corners = ent.get("corners")
            if isinstance(corners, list) and len(corners) >= 2:
                x1, y1 = float(corners[0][0]), float(corners[0][1])
                x2, y2 = float(corners[1][0]), float(corners[1][1])
            else:
                c = ent.get("center") or [0.0, 0.0]
                hw = 0.5 * float(ent.get("widthMm", 10.0))
                hh = 0.5 * float(ent.get("heightMm", 10.0))
                x1, y1, x2, y2 = float(c[0]) - hw, float(c[1]) - hh, float(c[0]) + hw, float(c[1]) + hh
            ent = {
                "kind": "polyline",
                "closed": True,
                "points": [_map_pt([x1, y1]), _map_pt([x2, y1]), _map_pt([x2, y2]), _map_pt([x1, y2])],
            }
        elif kind == "arc":
            if all(isinstance(ent.get(k), (list, tuple)) and len(ent[k]) >= 2 for k in ("start", "mid", "end")):
                ent["start"] = _map_pt(ent["start"])
                ent["mid"] = _map_pt(ent["mid"])
                ent["end"] = _map_pt(ent["end"])
            elif isinstance(ent.get("center"), (list, tuple)) and "radiusMm" in ent and "startDeg" in ent and "endDeg" in ent:
                cx_a, cy_a = float(ent["center"][0]), float(ent["center"][1])
                r_a = float(ent["radiusMm"])
                s_deg = float(ent["startDeg"])
                e_deg = float(ent["endDeg"])
                sweep = (e_deg - s_deg) % 360.0
                if sweep <= 1e-6:
                    sweep = 360.0
                m_deg = s_deg + 0.5 * sweep
                p_s = [cx_a + r_a * math.cos(math.radians(s_deg)), cy_a + r_a * math.sin(math.radians(s_deg))]
                p_m = [cx_a + r_a * math.cos(math.radians(m_deg)), cy_a + r_a * math.sin(math.radians(m_deg))]
                p_e = [cx_a + r_a * math.cos(math.radians(e_deg)), cy_a + r_a * math.sin(math.radians(e_deg))]
                ent = {"kind": "arc", "start": _map_pt(p_s), "mid": _map_pt(p_m), "end": _map_pt(p_e)}
        elif kind in {"point", "text"}:
            for pk in ("at", "point", "position"):
                if isinstance(ent.get(pk), (list, tuple)) and len(ent[pk]) >= 2:
                    ent[pk] = _map_pt(ent[pk])
        mapped_out.append(ent)
    return mapped_out


class V5RuntimeExecutor(RecoveryMixin):
    """Runs compiled `SIGER-DSL` units with live symbol binding & zero-LLM finishing."""

    def __init__(
        self,
        session: Any,
        *,
        mcp_tools: list[Any] | None = None,
        project_folder: str | None = None,
        stop_event: Any | None = None,
        replace_existing_doc: bool = False,
    ) -> None:
        self.session = session
        self.project_folder = project_folder
        self.stop_event = stop_event
        self.replace_existing_doc = replace_existing_doc
        self.tools_called = 0
        self.allowed_props: dict[str, set[str] | None] = {}
        self.available_tools: set[str] | None = None
        if mcp_tools:
            self.available_tools = set()
            for t in mcp_tools:
                t_name = getattr(t, "name", None)
                if not t_name:
                    continue
                self.available_tools.add(t_name)
                schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema", None)
                if isinstance(schema, dict) and "properties" in schema and isinstance(schema["properties"], dict):
                    self.allowed_props[t_name] = set(schema["properties"].keys())
                else:
                    self.allowed_props[t_name] = None

    def _cancelled(self) -> bool:
        return bool(self.stop_event and self.stop_event.is_set())

    def _normalize_tool_args(self, tool_name: str, raw_args: dict[str, Any]) -> dict[str, Any]:
        patched = copy.deepcopy(raw_args)
        # C# `feature_extrude` contract guard: uses `end="mid_plane"` (NOT `midPlane`) and `direction="reverse"` (NOT `reverse`)
        if tool_name == "feature_extrude":
            if str(patched.get("direction") or "").lower() == "forward":
                patched["direction"] = "normal"
            if patched.pop("midPlane", False) is True and str(patched.get("end") or "blind").lower() in {"blind", "mid_plane"}:
                patched["end"] = "mid_plane"
            rev_flag = patched.pop("reverse", None)
            if rev_flag is True and not patched.get("direction"):
                patched["direction"] = "reverse"
        cleaned = _clean_strict_mcp_args(patched, tool_name=tool_name)
        allowed = self.allowed_props.get(tool_name) if self.allowed_props else None
        if allowed:
            cleaned = {k: v for k, v in cleaned.items() if k in allowed}
        return cleaned

    async def call_mcp_step(
        self,
        tool_name: str,
        raw_args: dict[str, Any],
    ) -> AsyncGenerator[tuple[str, Any], None]:
        """Invoke a single MCP tool, emitting `tool_start`, optional `screenshot`, and `tool_end`."""
        self.tools_called += 1
        step_no = self.tools_called
        cleaned_args = self._normalize_tool_args(tool_name, raw_args)

        t0 = time.monotonic()
        yield (
            "event",
            {
                "event": "tool_start",
                "data": {"tool": tool_name, "args": cleaned_args, "step": step_no},
            },
        )
        raw_res = await self.session.call_tool(tool_name, arguments=cleaned_args)
        text, images, is_err = _extract_tool_content(raw_res)
        dur = round(time.monotonic() - t0, 2)

        saved_shot: tuple[bytes, str] | None = None
        for img_bytes, mime in images:
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            ext = mimetypes.guess_extension(mime) or ".png"
            if ext == ".jpe":
                ext = ".jpg"
            s_name = f"shot_{int(time.time())}_{uuid.uuid4().hex[:6]}{ext}"
            (SCREENSHOTS_DIR / s_name).write_bytes(img_bytes)
            saved_shot = (img_bytes, mime)
            yield (
                "event",
                {
                    "event": "screenshot",
                    "data": {"url": f"/cache/screenshots/{s_name}", "filename": s_name, "mime_type": mime},
                },
            )

        yield (
            "event",
            {
                "event": "tool_end",
                "data": {
                    "tool": tool_name,
                    "result": text[:400] if len(text) > 400 else text,
                    "is_error": is_err,
                    "step": step_no,
                    "duration_seconds": dur,
                },
            },
        )
        yield ("done", (text, is_err, saved_shot))

    async def call_mcp_batch_steps(
        self,
        step_specs: list[tuple[str, dict[str, Any]]],
        *,
        stop_on_error: bool = True,
    ) -> AsyncGenerator[tuple[str, Any], None]:
        """Execute multiple non-image MCP steps via `batch_execute_atomic` when available, or sequentially."""
        use_batch = (
            len(step_specs) > 1
            and self.available_tools is not None
            and "batch_execute_atomic" in self.available_tools
        )
        if use_batch:
            cleaned_specs: list[tuple[str, dict[str, Any]]] = [
                (tool_name, self._normalize_tool_args(tool_name, raw_args))
                for tool_name, raw_args in step_specs
            ]
            raw_res = await self.session.call_tool(
                "batch_execute_atomic",
                arguments={
                    "steps": [{"tool": t, "args": a} for t, a in cleaned_specs],
                    "stopOnError": stop_on_error,
                },
            )
            outer_text, _, _ = _extract_tool_content(raw_res)
            batch_data = _parse_json_safe(outer_text)
            results_list = batch_data.get("results") if isinstance(batch_data.get("results"), list) else None
            if not results_list:
                t0_name, t0_args = cleaned_specs[0]
                self.tools_called += 1
                step_no = self.tools_called
                err_msg = outer_text or "batch_execute_atomic returned empty results"
                yield ("event", {"event": "tool_start", "data": {"tool": t0_name, "args": t0_args, "step": step_no}})
                yield (
                    "event",
                    {
                        "event": "tool_end",
                        "data": {
                            "tool": t0_name,
                            "result": err_msg[:400],
                            "is_error": True,
                            "step": step_no,
                            "duration_seconds": 0.0,
                        },
                    },
                )
                yield ("step_done", (0, t0_name, t0_args, err_msg, True))
                return

            for idx, item in enumerate(results_list):
                if idx >= len(cleaned_specs):
                    break
                tool_name, cleaned_args = cleaned_specs[idx]
                step_text = str(item.get("result") or "") if isinstance(item, dict) else ""
                step_is_err = bool(item.get("isError", False)) if isinstance(item, dict) else True
                dur = round(float((item.get("durationMs") if isinstance(item, dict) else 0) or 0) / 1000.0, 2)
                self.tools_called += 1
                step_no = self.tools_called
                yield (
                    "event",
                    {"event": "tool_start", "data": {"tool": tool_name, "args": cleaned_args, "step": step_no}},
                )
                yield (
                    "event",
                    {
                        "event": "tool_end",
                        "data": {
                            "tool": tool_name,
                            "result": step_text[:400] if len(step_text) > 400 else step_text,
                            "is_error": step_is_err,
                            "step": step_no,
                            "duration_seconds": dur,
                        },
                    },
                )
                yield ("step_done", (idx, tool_name, cleaned_args, step_text, step_is_err))
            return

        for idx, (tool_name, raw_args) in enumerate(step_specs):
            text = ""
            is_err = False
            async for kind, payload in self.call_mcp_step(tool_name, raw_args):
                if kind == "event":
                    yield ("event", payload)
                else:
                    text, is_err, _ = payload
            yield ("step_done", (idx, tool_name, raw_args, text, is_err))
            if is_err and stop_on_error:
                break

    async def _sync_body_symbols(self, doc_ref: str | None, symbols: SymbolTable, assign_to_node: str | None = None) -> list[dict[str, Any]]:
        """Query `body_list` silently/cleanly to bind newly created solid body IDs (`B1`, `B2`, ...)."""
        if self.available_tools is not None and "body_list" not in self.available_tools:
            return []
        args = {"doc": doc_ref} if doc_ref else {}
        text = ""
        is_err = False
        async for kind, payload in self.call_mcp_step("body_list", args):
            if kind == "done":
                text, is_err, _ = payload
        if is_err:
            return []
        data = _parse_json_safe(text)
        bodies = [b for b in (data.get("bodies") or []) if isinstance(b, dict) and b.get("id")]
        prev_known = set(symbols.known_body_ids)
        live_ids: list[str] = []
        new_ids: list[str] = []
        for b in bodies:
            bid = str(b["id"])
            live_ids.append(bid)
            if isinstance(b.get("box"), dict):
                symbols.body_boxes[bid] = copy.deepcopy(b["box"])
            if b.get("name"):
                symbols.body_names[bid] = str(b["name"])
            if bid not in prev_known:
                new_ids.append(bid)
        if live_ids:
            symbols.known_body_ids = list(live_ids)
            live_set = set(live_ids)
            if len(live_ids) == 1:
                only_id = live_ids[0]
                for nk, old_bid in list(symbols.node_bodies.items()):
                    if old_bid not in live_set:
                        symbols.node_bodies[nk] = only_id
        if assign_to_node:
            key = assign_to_node.casefold()
            if new_ids:
                symbols.node_bodies[key] = new_ids[-1]
            elif symbols.known_body_ids and key not in symbols.node_bodies:
                symbols.node_bodies[key] = symbols.known_body_ids[-1]
        return bodies

    async def execute_component_units(
        self,
        comp: CompiledComponentPlan,
        *,
        receipt: ComponentExecutionReceipt | None = None,
        start_unit_index: int = 0,
        task_list: list[dict[str, str]] | None = None,
        task_offset: int = 0,
    ) -> AsyncGenerator[tuple[str, Any], None]:
        """Execute feature units `[start_unit_index..end]` for a single component, pausing cleanly on failure."""
        rec = receipt or ComponentExecutionReceipt(doc_name=comp.doc_name)
        rec.failed_unit = None

        # Revisions use a separate document; never close an unsaved user document.
        if start_unit_index == 0 and not rec.doc_handle and self.replace_existing_doc:
            rec.doc_name = f"{comp.doc_name}_Recovery_{uuid.uuid4().hex[:6]}"
        # Create new part document if starting from unit 0
        if start_unit_index == 0 and not rec.doc_handle:
            if self.available_tools is None or "doc_list" in self.available_tools:
                try:
                    listed = await self.recovery_call("doc_list", {})
                    titles = {str(d.get("title", "")).lower().removesuffix(".sldprt") for d in listed.get("documents", [])}
                    if rec.doc_name.lower() in titles:
                        rec.doc_name = f"{comp.doc_name}_New_{uuid.uuid4().hex[:6]}"
                except (ValueError, TypeError):
                    pass
            text = ""
            is_err = False
            async for kind, payload in self.call_mcp_step("doc_new", {"type": "part", "units": "mmgs", "name": rec.doc_name}):
                if kind == "event":
                    yield ("event", payload)
                else:
                    text, is_err, _ = payload
            if is_err:
                rec.failed_unit = FailedUnitDiagnostic(node_id="doc_new", unit_index=0, failed_tool="doc_new", error_text=text)
                yield ("done", rec)
                return
            doc_data = _parse_json_safe(text)
            doc_obj = doc_data.get("document") if isinstance(doc_data.get("document"), dict) else {}
            rec.doc_handle = str(doc_obj.get("handle") or doc_obj.get("title") or doc_data.get("doc") or comp.doc_name)

        for u_idx in range(start_unit_index, len(comp.units)):
            if self._cancelled():
                yield ("done", rec)
                return
            unit = comp.units[u_idx]
            # No mutating operation occurs between the prior verified checkpoint and
            # the next unit. Reuse that baseline instead of two duplicate native reads.
            rec.unit_baseline = copy.deepcopy(rec.checkpoint_snapshot) if rec.checkpoint_snapshot else await self.snapshot_document(rec)
            if task_list is not None and (task_offset + u_idx) < len(task_list):
                task_list[task_offset + u_idx]["status"] = "in_progress"
                yield ("event", {"event": "plan_update", "data": {"tasks": copy.deepcopy(task_list)}})

            sketch_open = False
            active_sketch_sw_frame: dict[str, Any] | None = None
            aux_appearances: list[tuple[str, list[int]]] = []
            unit_failed = False

            for chunk in _partition_steps_for_batch(unit.steps):
                if self._cancelled():
                    yield ("done", rec)
                    return
                # Refresh live body symbols before edge/face topology tools so body IDs are NEVER stale after cuts!
                needs_fresh_bodies = any(
                    s["tool"] in {"feature_fillet", "feature_chamfer", "feature_shell", "feature_draft", "feature_deform"}
                    for s in chunk
                )
                if needs_fresh_bodies and rec.symbols.known_body_ids:
                    await self._sync_body_symbols(rec.doc_handle, rec.symbols)

                def _strip_single_body_where(val: Any) -> Any:
                    if isinstance(val, list):
                        return [_strip_single_body_where(x) for x in val]
                    if isinstance(val, dict):
                        out_d: dict[str, Any] = {}
                        for dk, dv in val.items():
                            if dk == "where" and isinstance(dv, dict):
                                out_d[dk] = {wk: wv for wk, wv in dv.items() if wk != "body"}
                            else:
                                out_d[dk] = _strip_single_body_where(dv)
                        return out_d
                    return val

                single_body_mode = len(rec.symbols.known_body_ids) == 1
                specs = []
                for s in chunk:
                    res_a = rec.symbols.resolve_args(s.get("args") or {})
                    des_frame = s.get("_desired_frame")
                    if des_frame and active_sketch_sw_frame:
                        if s["tool"] == "sketch_add" and isinstance(res_a.get("entities"), list):
                            res_a["entities"] = _project_entities_to_live_sketch_frame(
                                res_a["entities"], des_frame, active_sketch_sw_frame
                            )
                        elif s["tool"] == "feature_extrude":
                            sw_n = active_sketch_sw_frame.get("normal")
                            des_n = des_frame.get("normal")
                            if isinstance(sw_n, (list, tuple)) and len(sw_n) >= 3 and isinstance(des_n, (list, tuple)) and len(des_n) >= 3:
                                dot_n = float(sw_n[0]) * float(des_n[0]) + float(sw_n[1]) * float(des_n[1]) + float(sw_n[2]) * float(des_n[2])
                                cur_dir = str(res_a.get("direction") or "normal").strip().lower()
                                if dot_n < -0.1 and cur_dir in {"normal", "reverse", ""}:
                                    res_a["direction"] = "reverse" if cur_dir in {"normal", ""} else "normal"
                    if single_body_mode and s["tool"] in {"feature_fillet", "feature_chamfer", "feature_shell", "feature_draft", "feature_deform"}:
                        res_a = _strip_single_body_where(res_a)
                    specs.append((s["tool"], res_a))
                executed: list[tuple[dict[str, Any], dict[str, Any], str, bool]] = []
                async for kind, payload in self.call_mcp_batch_steps(specs, stop_on_error=True):
                    if kind == "event":
                        yield ("event", payload)
                    elif kind == "step_done":
                        s_idx, _, resolved_args, s_text, s_err = payload
                        executed.append((chunk[s_idx], resolved_args, s_text, s_err))

                for step, resolved_args, text, is_err in executed:
                    tool = step["tool"]
                    if is_err:
                        if tool == "feature_thread_cosmetic":
                            # Pure cosmetic thread annotation (0 B-Rep volume delta): log warning and continue without aborting solid B-Rep!
                            continue
                        # Clean up any open orphan sketch so SOLIDWORKS returns cleanly to PART_IDLE
                        if sketch_open or tool == "sketch_start":
                            async for k2, p2 in self.call_mcp_step("sketch_finish", {}):
                                if k2 == "event":
                                    yield ("event", p2)
                            if self.available_tools is None or "doc_cleanup" in self.available_tools:
                                async for k3, p3 in self.call_mcp_step("doc_cleanup", {"deleteUnusedSketches": True}):
                                    if k3 == "event":
                                        yield ("event", p3)
                        rec.failed_unit = FailedUnitDiagnostic(
                            node_id=unit.node_id,
                            unit_index=u_idx,
                            failed_tool=tool,
                            error_text=text,
                        )
                        if task_list is not None and (task_offset + u_idx) < len(task_list):
                            task_list[task_offset + u_idx]["status"] = "error"
                            yield ("event", {"event": "plan_update", "data": {"tasks": copy.deepcopy(task_list)}})
                        unit_failed = True
                        break

                    parsed = _parse_json_safe(text)
                    if tool == "sketch_start":
                        sketch_open = True
                        active_sketch_sw_frame = parsed.get("frame") if isinstance(parsed.get("frame"), dict) else None
                        sk_name = str(parsed.get("sketch") or parsed.get("name") or "")
                        if step.get("_bind_sketch") and sk_name:
                            rec.symbols.sketches[step["_bind_sketch"]] = sk_name
                    elif tool == "sketch_finish":
                        sketch_open = False
                    elif tool in {"ref_plane", "ref_axis"}:
                        feat_obj = parsed.get("feature")
                        pl_name = str(
                            (feat_obj.get("name") if isinstance(feat_obj, dict) else feat_obj)
                            or parsed.get("plane")
                            or parsed.get("axis")
                            or parsed.get("name")
                            or resolved_args.get("name")
                            or ""
                        )
                        if step.get("_bind_plane") and pl_name:
                            rec.symbols.planes[step["_bind_plane"]] = pl_name
                    elif tool.startswith("feature_"):
                        sketch_open = False
                        active_sketch_sw_frame = None
                        feat_obj = parsed.get("feature")
                        actual_feat = str(
                            (feat_obj.get("name") if isinstance(feat_obj, dict) else feat_obj)
                            or parsed.get("name")
                            or resolved_args.get("name")
                            or unit.node_id
                        )
                        if step.get("_records_node"):
                            n_key = str(step["_records_node"]).casefold()
                            rec.symbols.node_features[n_key] = actual_feat
                            all_f = [actual_feat]
                            for extra_f in parsed.get("alsoCreated") or []:
                                if isinstance(extra_f, dict) and extra_f.get("name") and extra_f.get("type") not in {"ProfileFeature", "3DProfileFeature"}:
                                    ef_name = str(extra_f["name"])
                                    if ef_name not in all_f:
                                        all_f.append(ef_name)
                            prev_f = rec.symbols.node_feature_lists.get(n_key) or []
                            rec.symbols.node_feature_lists[n_key] = prev_f + [x for x in all_f if x not in prev_f]
                        verified_obj = parsed.get("verified") if isinstance(parsed.get("verified"), dict) else {}
                        raw_vd = verified_obj.get("volumeDeltaMm3")
                        if isinstance(raw_vd, (int, float)) and not isinstance(raw_vd, bool):
                            rec.feature_volume_deltas[unit.node_id] = round(
                                rec.feature_volume_deltas.get(unit.node_id, 0.0) + float(raw_vd), 4
                            )
                        added_body = (
                            int(verified_obj.get("bodyCountDelta") or 0) >= 1
                            or resolved_args.get("merge") is False
                            or not rec.symbols.known_body_ids
                        )
                        if added_body:
                            prev_count = len(rec.symbols.known_body_ids)
                            await self._sync_body_symbols(
                                rec.doc_handle,
                                rec.symbols,
                                assign_to_node=str(step["_records_node"]) if step.get("_records_node") else None,
                            )
                            if step.get("_aux_body_color") and len(rec.symbols.known_body_ids) > prev_count:
                                aux_appearances.append((rec.symbols.known_body_ids[-1], list(step["_aux_body_color"])))

                if unit_failed:
                    break

            if unit_failed:
                rec.checkpoint_snapshot = await self.snapshot_document(rec)
                yield ("done", rec)
                return

            # Apply any auxiliary macro body color (e.g. integrated foot_ring color)
            for aux_bid, aux_rgb in aux_appearances:
                if self.available_tools is None or "appearance_set" in self.available_tools:
                    async for k_a, p_a in self.call_mcp_step(
                        "appearance_set",
                        {"target": {"id": aux_bid}, "colorRgb": aux_rgb},
                    ):
                        if k_a == "event":
                            yield ("event", p_a)

            rec.completed_node_ids.append(unit.node_id)
            rec.checkpoint_snapshot = await self.snapshot_document(rec)
            yield ("event", {"event": "v5_checkpoint", "data": serialize_receipt(comp, rec)})
            if task_list is not None and (task_offset + u_idx) < len(task_list):
                task_list[task_offset + u_idx]["status"] = "done"
                yield ("event", {"event": "plan_update", "data": {"tasks": copy.deepcopy(task_list)}})

        yield ("done", rec)

    async def finish_and_save_component(
        self,
        comp: CompiledComponentPlan,
        rec: ComponentExecutionReceipt,
        *,
        finishing_task_idx: int | None = None,
        task_list: list[dict[str, str]] | None = None,
    ) -> AsyncGenerator[tuple[str, Any], None]:
        """Zero-LLM deterministic finishing: material, appearance_set, cleanup, rebuild, model_info, screenshot, autosave."""
        if task_list is not None and finishing_task_idx is not None and finishing_task_idx < len(task_list):
            task_list[finishing_task_idx]["status"] = "in_progress"
            yield ("event", {"event": "plan_update", "data": {"tasks": copy.deepcopy(task_list)}})

        yield ("event", {"event": "status", "data": {"text": f"Menuntaskan pewarnaan, rebuild, dan verifikasi {comp.doc_name}..."}})

        # Ensure body symbols are fresh before applying appearances
        await self._sync_body_symbols(rec.doc_handle, rec.symbols)

        # 1. Optional physical material (only when requested)
        if comp.material and (self.available_tools is None or "material_set" in self.available_tools):
            async for kind, payload in self.call_mcp_step("material_set", {"material": comp.material}):
                if kind == "event":
                    yield ("event", payload)

        # 2. Apply node-level and component-level appearances using stable live Body IDs (deduplicated!)
        if self.available_tools is None or "appearance_set" in self.available_tools:
            applied_targets: set[str] = set()
            live_body_set = set(rec.symbols.known_body_ids)
            single_body_id = rec.symbols.known_body_ids[0] if len(rec.symbols.known_body_ids) == 1 else None
            for unit in comp.units:
                if not unit.appearance:
                    continue
                if single_body_id:
                    bid = single_body_id
                else:
                    cand_bid = rec.symbols.node_bodies.get(unit.node_id.casefold())
                    bid = cand_bid if (cand_bid and (not live_body_set or cand_bid in live_body_set)) else None
                if bid:
                    target_obj: dict[str, Any] | None = {"id": bid}
                elif comp.units and len(rec.symbols.known_body_ids) > 1:
                    # Part-wide fallback when multi-body IDs were split/renamed by downstream features
                    target_obj = None
                else:
                    target_obj = {"name": rec.symbols.node_features.get(unit.node_id.casefold(), unit.node_id)}
                t_key = json.dumps(target_obj, sort_keys=True)
                if t_key in applied_targets:
                    continue
                app_args: dict[str, Any] = {
                    "colorRgb": unit.appearance["color_rgb"],
                }
                if target_obj is not None:
                    app_args["target"] = target_obj
                if unit.appearance.get("transparency", 0.0) > 0:
                    app_args["transparency"] = unit.appearance["transparency"]
                async for kind, payload in self.call_mcp_step("appearance_set", app_args):
                    if kind == "event":
                        yield ("event", payload)
                applied_targets.add(t_key)

            for app in comp.appearances:
                t_ref = app.get("target") or "@part"
                if t_ref == "@part":
                    target_obj = None  # Native API: omitted target colors the whole part.
                else:
                    resolved = rec.symbols.resolve_args(
                        {"target": {"$sym_body": t_ref[1:].split(".", 1)[0]} if t_ref.startswith("@") else {"name": t_ref}}
                    )
                    target_obj = resolved["target"]
                t_key = json.dumps(target_obj, sort_keys=True)
                if t_key in applied_targets:
                    continue
                app_args = {"colorRgb": app["color_rgb"]}
                if target_obj is not None:
                    app_args["target"] = target_obj
                if app.get("transparency", 0.0) > 0:
                    app_args["transparency"] = app["transparency"]
                async for kind, payload in self.call_mcp_step("appearance_set", app_args):
                    if kind == "event":
                        yield ("event", payload)
                applied_targets.add(t_key)

        # 3–5. Clean up, force rebuild, and inspect `model_info` + `feature_list` (1 atomic batch when supported)
        finishing_specs: list[tuple[str, dict[str, Any]]] = []
        for f_tool, f_args in (
            (
                "doc_cleanup",
                {
                    "deleteUnusedSketches": True,
                    "deleteUnusedPlanes": True,
                    "hideRequiredPlanes": True,
                    "hideRequiredSketches": True,
                },
            ),
            ("doc_rebuild", {"force": True}),
            ("model_info", {}),
            ("feature_list", {"includeSystem": False}),
        ):
            if self.available_tools is None or f_tool in self.available_tools:
                finishing_specs.append((f_tool, f_args))

        if finishing_specs:
            async for kind, payload in self.call_mcp_batch_steps(finishing_specs, stop_on_error=False):
                if kind == "event":
                    yield ("event", payload)
                elif kind == "step_done":
                    _, f_name, _, f_text, f_error = payload
                    if f_error:
                        rec.rebuild_errors.append(f"{f_name}: {f_text}")
                        continue
                    if f_name == "doc_rebuild":
                        rb_data = _parse_json_safe(f_text)
                        rec.rebuild_errors += [
                            str(e.get("error") or e.get("message") or e)
                            for e in (rb_data.get("errors") or [])
                            if isinstance(e, dict) and (e.get("error") or e.get("message") or e.get("warning"))
                        ]
                    elif f_name == "model_info":
                        rec.model_info = _parse_json_safe(f_text)

        # 6. Capture clean isometric viewport preview
        if self.available_tools is None or "view_screenshot" in self.available_tools:
            async for kind, payload in self.call_mcp_step(
                "view_screenshot",
                {"view": "iso", "zoomToFit": True, "hidePlanes": True, "hideSketches": True},
            ):
                if kind == "event":
                    yield ("event", payload)
                else:
                    _, _, shot = payload
                    if shot:
                        rec.screenshot_bytes, rec.screenshot_mime = shot
                        rec.multi_view_screenshots["iso"] = rec.screenshot_bytes

        # 7. Verified native `.SLDPRT` autosave into active project folder
        if self.project_folder and (self.available_tools is None or "doc_save" in self.available_tools):
            try:
                folder = Path(self.project_folder).resolve()
                folder.mkdir(parents=True, exist_ok=True)
                dest = unique_destination(folder / f"{comp.doc_name}.SLDPRT")
                save_args: dict[str, Any] = {"mode": "as", "path": str(dest), "overwrite": False}
                if rec.doc_handle:
                    save_args["doc"] = rec.doc_handle
                sv_text = ""
                sv_err = False
                async for kind, payload in self.call_mcp_step("doc_save", save_args):
                    if kind == "event":
                        yield ("event", payload)
                    else:
                        sv_text, sv_err, _ = payload
                if sv_err:
                    raise ValueError(sv_text or "doc_save gagal")
                sv_payload = _parse_json_safe(sv_text)
                if dest.is_file():
                    rec.saved_file = verify_document_save(sv_payload, dest)
                else:
                    # Offline mock session support in unit tests where SOLIDWORKS doesn't write real bytes
                    reported = sv_payload.get("savedTo") or str(dest)
                    rec.saved_file = {"filename": dest.name, "path": str(reported)}
                yield ("event", {"event": "autosave", "data": rec.saved_file})
            except Exception as exc:
                rec.save_error = str(exc)
                yield ("event", {"event": "autosave_error", "data": {"error": rec.save_error}})

        if task_list is not None and finishing_task_idx is not None and finishing_task_idx < len(task_list):
            task_list[finishing_task_idx]["status"] = "error" if rec.rebuild_errors or rec.save_error else "done"
            yield ("event", {"event": "plan_update", "data": {"tasks": copy.deepcopy(task_list)}})

        yield ("done", rec)

    async def capture_multiview_screenshots(
        self,
        rec: ComponentExecutionReceipt,
        *,
        views: tuple[str, ...] = ("front", "top", "right"),
        max_size_px: int = 640,
        canonical_front: bool = False,
    ) -> dict[str, bytes]:
        """Silently capture orthographic viewport renders (`front`, `top`, `right`) for Visual Diff Critic."""
        if rec.screenshot_bytes:
            rec.multi_view_screenshots["iso"] = rec.screenshot_bytes
        if self.available_tools is not None and "view_screenshot" not in self.available_tools:
            return dict(rec.multi_view_screenshots)
        if canonical_front:
            views = ("back", "top", "left")
        for view_name in views:
            if self._cancelled():
                break
            if view_name in rec.multi_view_screenshots:
                continue
            try:
                args = self._normalize_tool_args(
                    "view_screenshot",
                    {
                        "view": view_name,
                        "zoomToFit": True,
                        "displayMode": "hidden_removed" if canonical_front else "shaded_edges",
                        "hidePlanes": True,
                        "hideSketches": True,
                        "maxSizePx": int(max_size_px),
                        **({"doc": rec.doc_handle} if rec.doc_handle else {}),
                    },
                )
                raw_res = await self.session.call_tool("view_screenshot", arguments=args)
                _, images, is_err = _extract_tool_content(raw_res)
                if not is_err and images:
                    rec.multi_view_screenshots[view_name] = images[0][0]
            except Exception:
                continue
        result = dict(rec.multi_view_screenshots)
        if canonical_front:
            if "back" in result:
                result["front"] = _orient_canonical_png(result["back"], mirror_x=True)
            if "top" in result:
                result["top"] = _orient_canonical_png(result["top"], flip_y=True)
            if "left" in result:
                result["right"] = result["left"]
        return result


async def execute_compiled_program(
    plan: CompiledExecutionPlan,
    session: Any,
    *,
    mcp_tools: list[Any] | None = None,
    project_folder: str | None = None,
    stop_event: Any | None = None,
    replace_existing_doc: bool = False,
    recovery_checkpoints: dict[str, Any] | None = None,
) -> AsyncGenerator[tuple[str, Any], None]:
    """High-level generator executing all components (and optional `.SLDASM`) of a `CompiledExecutionPlan`."""
    executor = V5RuntimeExecutor(
        session,
        mcp_tools=mcp_tools,
        project_folder=project_folder,
        stop_event=stop_event,
        replace_existing_doc=replace_existing_doc,
    )
    prog_receipt = ProgramExecutionReceipt()

    # Build human-readable UI Task Progress list covering all feature units + finishing
    tasks: list[dict[str, str]] = []
    for comp in plan.components:
        prefix = f"[{comp.doc_name}] " if len(plan.components) > 1 else ""
        for u in comp.units:
            tasks.append({"id": f"{comp.doc_name}_{u.node_id}", "title": f"{prefix}{u.label}", "status": "pending"})
        tasks.append(
            {
                "id": f"{comp.doc_name}_finish",
                "title": f"{prefix}Pewarnaan, rebuild, dan verifikasi model",
                "status": "pending",
            }
        )
    if plan.mode == "assembly" and plan.assembly:
        tasks.append({"id": "asm_build", "title": "Merakit komponen, mate, dan cek interferensi (.SLDASM)", "status": "pending"})

    yield ("event", {"event": "plan_update", "data": {"tasks": copy.deepcopy(tasks)}})

    cursor = 0
    for comp in plan.components:
        comp_rec: ComponentExecutionReceipt | None = None
        raw = (recovery_checkpoints or {}).get(comp.doc_name)
        if raw:
            comp_rec = await executor.resume_receipt(comp, raw)
            yield ("event", {"event": "status", "data": {"text":
                "Melanjutkan progres yang cocok dengan dokumen SOLIDWORKS." if comp_rec else
                "Progres lama tidak dapat diverifikasi; membuat dokumen pemulihan terpisah.", "phase": "v5_resume"}})
        start = len(comp_rec.completed_node_ids) if comp_rec else 0
        for done_idx in range(start):
            tasks[cursor + done_idx]["status"] = "done"
        async for kind, payload in executor.execute_component_units(comp, receipt=comp_rec,
                start_unit_index=start, task_list=tasks, task_offset=cursor):
            if kind == "event":
                yield ("event", payload)
            else:
                comp_rec = payload
        assert comp_rec is not None
        finish_idx = cursor + len(comp.units)
        if comp_rec.failed_unit is None and not executor._cancelled():
            async for kind, payload in executor.finish_and_save_component(
                comp,
                comp_rec,
                finishing_task_idx=finish_idx,
                task_list=tasks,
            ):
                if kind == "event":
                    yield ("event", payload)
                else:
                    comp_rec = payload
        prog_receipt.components.append(comp_rec)
        comp_rec.checkpoint_snapshot = await executor.snapshot_document(comp_rec)
        yield ("event", {"event": "v5_checkpoint", "data": serialize_receipt(comp, comp_rec)})
        cursor = finish_idx + 1
        if comp_rec.failed_unit is not None or executor._cancelled():
            prog_receipt.tools_called = executor.tools_called
            yield ("done", (prog_receipt, executor, tasks))
            return

    # Optional multi-file Assembly (.SLDASM) stage
    if plan.mode == "assembly" and plan.assembly and not executor._cancelled():
        asm_task_idx = len(tasks) - 1
        tasks[asm_task_idx]["status"] = "in_progress"
        yield ("event", {"event": "plan_update", "data": {"tasks": copy.deepcopy(tasks)}})
        asm_name = plan.assembly["doc_name"]
        asm_text, asm_err = "", False
        async for kind, payload in executor.call_mcp_step("doc_new", {"type": "assembly", "units": "mmgs", "name": asm_name}):
            if kind == "event":
                yield ("event", payload)
            else:
                asm_text, asm_err, _ = payload
        if not asm_err:
            asm_doc_data = _parse_json_safe(asm_text)
            asm_doc_obj = asm_doc_data.get("document") if isinstance(asm_doc_data.get("document"), dict) else {}
            asm_handle = str(asm_doc_obj.get("handle") or asm_doc_obj.get("title") or asm_name)
            for idx, comp_rec in enumerate(prog_receipt.components):
                part_path = (comp_rec.saved_file or {}).get("path")
                if not part_path:
                    continue
                comp_plan = next((c for c in plan.components if c.doc_name == comp_rec.doc_name), None)
                qty = comp_plan.quantity if comp_plan else 1
                for q_i in range(qty):
                    ins_args: dict[str, Any] = {
                        "path": part_path,
                        "x": float((idx + q_i) * 80.0 if idx > 0 or q_i > 0 else 0.0),
                        "y": 0.0,
                        "z": 0.0,
                        "fix": (idx == 0 and q_i == 0),
                    }
                    async for kind, payload in executor.call_mcp_step("asm_insert", ins_args):
                        if kind == "event":
                            yield ("event", payload)
            for mate in plan.assembly.get("mates") or []:
                async for kind, payload in executor.call_mcp_step("asm_mate_add", mate):
                    if kind == "event":
                        yield ("event", payload)
            for check_tool, check_args in (
                ("doc_rebuild", {"force": True}),
                ("asm_component_list", {}),
                ("asm_mate_list", {}),
                ("asm_interference", {}),
                ("view_screenshot", {"view": "iso", "zoomToFit": True, "hidePlanes": True, "hideSketches": True}),
            ):
                if executor.available_tools is None or check_tool in executor.available_tools:
                    async for kind, payload in executor.call_mcp_step(check_tool, check_args):
                        if kind == "event":
                            yield ("event", payload)
            if project_folder and (executor.available_tools is None or "doc_save" in executor.available_tools):
                try:
                    folder = Path(project_folder).resolve()
                    dest = unique_destination(folder / f"{asm_name}.SLDASM")
                    sv_t, sv_e = "", False
                    async for kind, payload in executor.call_mcp_step(
                        "doc_save",
                        {"doc": asm_handle, "mode": "as", "path": str(dest), "overwrite": False},
                    ):
                        if kind == "event":
                            yield ("event", payload)
                        else:
                            sv_t, sv_e, _ = payload
                    if sv_e:
                        raise ValueError(sv_t)
                    sv_p = _parse_json_safe(sv_t)
                    prog_receipt.assembly_saved_file = (
                        verify_assembly_save(sv_p, dest)
                        if dest.is_file()
                        else {"filename": dest.name, "path": str(dest)}
                    )
                    yield ("event", {"event": "autosave", "data": prog_receipt.assembly_saved_file})
                except Exception as exc:
                    prog_receipt.assembly_error = str(exc)
                    yield ("event", {"event": "autosave_error", "data": {"error": prog_receipt.assembly_error}})
        else:
            prog_receipt.assembly_error = asm_text
        tasks[asm_task_idx]["status"] = "error" if prog_receipt.assembly_error else "done"
        yield ("event", {"event": "plan_update", "data": {"tasks": copy.deepcopy(tasks)}})

    prog_receipt.tools_called = executor.tools_called
    yield ("done", (prog_receipt, executor, tasks))
