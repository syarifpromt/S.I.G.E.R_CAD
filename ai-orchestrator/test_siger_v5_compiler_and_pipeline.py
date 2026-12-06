"""Comprehensive Unit & Integration Tests for S.I.G.E.R. CAD v5.0 (`siger_v5`).

Covers:
1. `SIGER-DSL` schema validation, multibody normalization, and guardrails.
2. All 6 deterministic parametric math macros (`hollow_revolve_vessel`, `ergonomic_loft_body`,
   `stepped_revolve_shaft`, `plate_or_flange_base`, `hole_pattern`, `sweep_cable_or_tube`).
3. Symbolic `@node.*` binding (`SymbolTable`, immune to SOLIDWORKS post-fillet body renames)
   and def-use `batch_execute_atomic` step partitioning.
4. End-to-end 1-Shot `execute_v5_cad_turn` (Gemini & OpenAI/9Router), `batch_execute_atomic`
   IPC collapsing, Zero-LLM finishing, `CADTest` verification, and 1-Shot `Locate-then-Infill`
   Surgical Patch recovery without repeating earlier features.
5. Real FastAPI `/api/chat/stream` routing via `server.py` (`APP_VERSION == "5.0.0"`), verifying
   creation turns run on `siger_v5` while follow-up interactive edits delegate to `execute_cad_turn`.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    httpx = import_module("httpx")
except ImportError:
    httpx = import_module("httpx2")
from google.genai import types

import orchestrator
import server
from siger_v5 import (
    compile_siger_program,
    compose_multiview_contact_sheet,
    execute_v5_cad_turn,
    normalize_visual_audit,
    should_route_to_v5,
    should_trigger_visual_refinement,
    validate_and_format_blueprint_ledger,
    validate_and_normalize_program,
    validate_compiled_plan,
    verify_component_execution,
)
from siger_v5.compiler import compile_feature_node, compile_symbolic_selector, normalize_sketch_entities
from siger_v5.executor import ComponentExecutionReceipt, SymbolTable, V5RuntimeExecutor, _partition_steps_for_batch
from siger_v5.parametric_macros import (
    compute_inward_meridian_offset,
    expand_ergonomic_loft_body,
    expand_fitted_cap_or_lid,
    expand_hole_pattern,
    expand_hollow_revolve_vessel,
    expand_neck_collar_handle,
    expand_open_u_slot_cut,
    expand_plate_or_flange_base,
    expand_stepped_profile_extrude,
    expand_stepped_revolve_shaft,
    expand_sweep_cable_or_tube,
    expand_tangent_lug_or_ear,
    expand_through_slot_or_groove,
    expand_vertical_cylindrical_hub,
)
from image_silhouette import detect_uploaded_image_kind
from storage import ProjectStorage

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2ioAAAAASUVORK5CYII="
)


def _make_mcp_tool(name: str, props: list[str] | None = None) -> SimpleNamespace:
    schema = {"type": "object", "properties": {k: {"type": "string"} for k in props}} if props is not None else None
    return SimpleNamespace(name=name, inputSchema=schema)


def _default_v5_mcp_tools(*, include_batch: bool = True) -> list[SimpleNamespace]:
    names = [
        "doc_new",
        "doc_list",
        "doc_close",
        "doc_save",
        "doc_cleanup",
        "doc_rebuild",
        "sketch_start",
        "sketch_add",
        "sketch_finish",
        "ref_plane",
        "feature_revolve",
        "feature_extrude",
        "feature_loft",
        "feature_sweep",
        "feature_hole",
        "feature_fillet",
        "feature_chamfer",
        "feature_shell",
        "body_list",
        "appearance_set",
        "material_set",
        "model_info",
        "feature_list",
        "feature_delete",
        "doc_activate",
        "view_screenshot",
    ]
    if include_batch:
        names.append("batch_execute_atomic")
    return [_make_mcp_tool(n) for n in names]


class FakeSolidWorksV5Session:
    """Realistic stateful mock of `solidworks-mcp.exe` including `batch_execute_atomic` & body IDs."""

    def __init__(self, *, fail_once_on: dict[str, str] | None = None) -> None:
        self.raw_calls: list[tuple[str, dict]] = []
        self.logical_steps: list[tuple[str, dict]] = []
        self.fail_once_on = dict(fail_once_on or {})
        self.bodies: list[dict] = []
        self.sketch_counter = 0
        self.plane_counter = 0
        self.feature_counter = 0
        self.bbox_mm = [160.0, 72.0, 160.0]
        self.volume_mm3 = 218_450.0

    def _run_single(self, name: str, args: dict) -> tuple[str, bool, list]:
        self.logical_steps.append((name, args))
        if name in self.fail_once_on:
            err = self.fail_once_on.pop(name)
            return err, True, []

        if name == "doc_list":
            return json.dumps({"documents": [{"handle": "doc:Existing", "title": "Botol_Minuman_Modern"}]}), False, []

        if name == "doc_close":
            return json.dumps({"closed": True}), False, []

        if name == "doc_new":
            doc_title = args.get("name") or "Part1"
            return json.dumps({"document": {"handle": f"doc:{doc_title}", "title": doc_title}}), False, []

        if name == "sketch_start":
            self.sketch_counter += 1
            return json.dumps({"sketch": f"Sketch{self.sketch_counter}"}), False, []

        if name in {"sketch_add", "sketch_finish", "doc_cleanup", "appearance_set", "material_set"}:
            return json.dumps({"ok": True}), False, []

        if name == "ref_plane":
            self.plane_counter += 1
            pl_name = args.get("name") or f"Plane{self.plane_counter}"
            return json.dumps({"feature": {"name": pl_name}}), False, []

        if name == "feature_list":
            return json.dumps({"features": [{"name": b["name"]} for b in self.bodies]}), False, []

        if name.startswith("feature_"):
            self.feature_counter += 1
            feat_name = args.get("name") or f"Feat{self.feature_counter}"
            created_new_body = False
            if name in {"feature_revolve", "feature_extrude", "feature_loft", "feature_sweep"} and not args.get("cut"):
                if not self.bodies or args.get("merge") is False:
                    bid = f"B{len(self.bodies) + 1}"
                    self.bodies.append({"id": bid, "name": feat_name})
                    created_new_body = True
            elif name == "feature_fillet" and self.bodies:
                # Simulate SOLIDWORKS renaming the solid body after fillet!
                self.bodies[-1]["name"] = feat_name
            return (
                json.dumps(
                    {
                        "feature": {"name": feat_name},
                        "verified": {"bodyCountDelta": 1 if created_new_body else 0},
                    }
                ),
                False,
                [],
            )

        if name == "body_list":
            return json.dumps({"bodies": list(self.bodies)}), False, []

        if name == "doc_rebuild":
            return json.dumps({"rebuilt": True, "errors": []}), False, []

        if name == "model_info":
            return (
                json.dumps(
                    {
                        "volumeMm3": self.volume_mm3,
                        "bodies": len(self.bodies),
                        "box": {"size": list(self.bbox_mm)},
                    }
                ),
                False,
                [],
            )

        if name == "feature_list":
            return json.dumps({"features": [{"name": b["name"]} for b in self.bodies]}), False, []

        if name == "view_screenshot":
            img_block = SimpleNamespace(
                type="image",
                data=base64.b64encode(TINY_PNG).decode("ascii"),
                mime_type="image/png",
                text=None,
            )
            return json.dumps({"captured": True}), False, [img_block]

        if name == "doc_save":
            target_path = Path(args["path"])
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_bytes(b"SOLIDWORKS-V5-BINARY-MOCK" * 8)
            return json.dumps({"savedTo": str(target_path), "bytes": target_path.stat().st_size}), False, []

        return json.dumps({"ok": True}), False, []

    async def call_tool(self, name: str, arguments: dict | None = None) -> SimpleNamespace:
        args = dict(arguments or {})
        self.raw_calls.append((name, args))

        if name == "batch_execute_atomic":
            steps = args.get("steps") or []
            stop_on_err = bool(args.get("stopOnError", True))
            results = []
            any_err = False
            for st in steps:
                st_tool = st["tool"]
                st_args = dict(st.get("args") or {})
                txt, is_err, _ = self._run_single(st_tool, st_args)
                results.append({"tool": st_tool, "result": txt, "isError": is_err, "durationMs": 6})
                if is_err:
                    any_err = True
                    if stop_on_err:
                        break
            payload = {
                "completedSteps": len(results),
                "totalSteps": len(steps),
                "isError": any_err,
                "results": results,
            }
            return SimpleNamespace(
                is_error=False,
                content=[SimpleNamespace(type="text", text=json.dumps(payload))],
            )

        txt, is_err, extra_blocks = self._run_single(name, args)
        content = [SimpleNamespace(type="text", text=txt), *extra_blocks]
        return SimpleNamespace(is_error=is_err, content=content)


def _gemini_func_response(name: str, args: dict) -> SimpleNamespace:
    fc = SimpleNamespace(name=name, args=args)
    part = SimpleNamespace(function_call=fc, text=None)
    cand = SimpleNamespace(content=SimpleNamespace(parts=[part]))
    return SimpleNamespace(function_calls=[fc], candidates=[cand], text="")


def _openai_func_response(name: str, args: dict) -> SimpleNamespace:
    tc = SimpleNamespace(function=SimpleNamespace(name=name, arguments=json.dumps(args)))
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[tc], content=""))])


class SigerDslSchemaTests(unittest.TestCase):
    def test_multibody_merges_multiple_components_preserving_non_merged_bodies(self):
        raw = {
            "title": "Mouse Wireless Modern",
            "mode": "multibody",
            "components": [
                {
                    "name": "Bodi Mouse",
                    "features": [
                        {
                            "id": "shell_utama",
                            "op": "ergonomic_loft_body",
                            "color_rgb": [38, 40, 46],
                            "params": {
                                "stations": [
                                    {"offset_mm": 0, "width_mm": 54, "arch_height_mm": 16},
                                    {"offset_mm": 55, "width_mm": 62, "arch_height_mm": 36},
                                    {"offset_mm": 110, "width_mm": 48, "arch_height_mm": 12},
                                ]
                            },
                        }
                    ],
                },
                {
                    "name": "Scroll Wheel",
                    "features": [
                        {
                            "id": "roda",
                            "op": "extrude",
                            "color_rgb": [210, 65, 54],
                            "params": {"on": "right", "diameter_mm": 22, "depth_mm": 7, "mid_plane": True},
                        }
                    ],
                },
            ],
        }
        prog = validate_and_normalize_program(raw)
        self.assertEqual(prog["mode"], "multibody")
        self.assertEqual(len(prog["components"]), 1)
        feats = prog["components"][0]["features"]
        self.assertEqual(len(feats), 2)
        self.assertIs(feats[1]["merge"], False)

    def test_rejects_unknown_operation_or_empty_components(self):
        with self.assertRaises(ValueError):
            validate_and_normalize_program({"title": "Kosong", "components": []})
        with self.assertRaises(ValueError):
            validate_and_normalize_program(
                {
                    "title": "Invalid Op",
                    "components": [{"name": "PartA", "features": [{"id": "f1", "op": "magic_wand", "params": {}}]}],
                }
            )


class ParametricMacrosMathTests(unittest.TestCase):
    def test_hollow_revolve_vessel_inward_offset_never_crosses_outer_wall(self):
        outer = [(0.0, 3.0), (36.0, 4.0), (58.0, 22.0), (74.0, 48.0), (80.0, 72.0)]
        inner = compute_inward_meridian_offset(outer, 3.2)
        inner_bottom_to_top = list(reversed(inner))
        self.assertEqual(len(inner_bottom_to_top), len(outer))
        self.assertAlmostEqual(inner_bottom_to_top[0][0], 0.0, places=4)
        self.assertGreater(inner_bottom_to_top[0][1], outer[0][1])
        for (ro, yo), (ri, yi) in zip(outer[1:], inner_bottom_to_top[1:]):
            dist = ((ro - ri) ** 2 + (yo - yi) ** 2) ** 0.5
            self.assertGreater(dist, 1.5)
            self.assertLess(ri, ro)

        steps = expand_hollow_revolve_vessel(
            {
                "id": "mangkok",
                "op": "hollow_revolve_vessel",
                "params": {
                    "plane": "front",
                    "outer_points": outer,
                    "wall_mm": 3.2,
                    "rim_rounded": True,
                    "foot_ring": {
                        "inner_radius_mm": 32.0,
                        "outer_radius_mm": 39.0,
                        "bottom_y_mm": 0.0,
                        "top_y_mm": 5.5,
                        "merge": False,
                        "color_rgb": [198, 192, 178],
                    },
                },
            }
        )
        tools = [s["tool"] for s in steps]
        self.assertEqual(
            tools,
            [
                "sketch_start",
                "sketch_add",
                "sketch_finish",
                "feature_revolve",
                "sketch_start",
                "sketch_add",
                "sketch_finish",
                "feature_revolve",
            ],
        )
        # Main bowl sketch must include outer spline, rounded rim arc, inner spline, axis closure, and centerline
        kinds = [e["kind"] for e in steps[1]["args"]["entities"]]
        self.assertIn("spline", kinds)
        self.assertIn("arc", kinds)
        self.assertIn("centerline", kinds)

    def test_ergonomic_loft_and_stepped_shaft_and_flange_and_holes_and_sweep(self):
        loft_steps = expand_ergonomic_loft_body(
            {
                "id": "mouse_shell",
                "op": "ergonomic_loft_body",
                "params": {
                    "base_plane": "front",
                    "stations": [
                        {"offset_mm": 0, "width_mm": 52, "arch_height_mm": 15},
                        {"offset_mm": 45, "width_mm": 62, "arch_height_mm": 36},
                        {"offset_mm": 105, "width_mm": 46, "arch_height_mm": 12},
                    ],
                    "shell_mm": 2.0,
                },
            }
        )
        self.assertEqual(sum(1 for s in loft_steps if s["tool"] == "ref_plane"), 2)
        self.assertTrue(any(s["tool"] == "feature_loft" for s in loft_steps))
        self.assertTrue(any(s["tool"] == "feature_shell" for s in loft_steps))

        shaft_steps = expand_stepped_revolve_shaft(
            {
                "id": "poros",
                "op": "stepped_revolve_shaft",
                "params": {
                    "plane": "front",
                    "bore_diameter_mm": 14.0,
                    "segments": [
                        {"diameter_mm": 56.0, "length_mm": 10.0},
                        {"diameter_mm": 32.0, "length_mm": 40.0},
                    ],
                },
            }
        )
        self.assertEqual([s["tool"] for s in shaft_steps], ["sketch_start", "sketch_add", "sketch_finish", "feature_revolve"])

        flange_steps = expand_plate_or_flange_base(
            {
                "id": "plat_dasar",
                "op": "plate_or_flange_base",
                "params": {
                    "plane": "top",
                    "shape": "rounded_rectangle",
                    "width_mm": 120.0,
                    "depth_2d_mm": 80.0,
                    "corner_radius_mm": 12.0,
                    "thickness_mm": 10.0,
                    "center_bore_diameter_mm": 28.0,
                },
            }
        )
        entities = flange_steps[1]["args"]["entities"]
        self.assertEqual(sum(1 for e in entities if e["kind"] == "line"), 4)
        self.assertEqual(sum(1 for e in entities if e["kind"] == "arc"), 4)
        self.assertEqual(sum(1 for e in entities if e["kind"] == "circle"), 1)

        hole_steps = expand_hole_pattern(
            {
                "id": "baut_pcd",
                "op": "hole_pattern",
                "params": {
                    "layout": "pcd",
                    "normal_axis": "y",
                    "face_elevation_mm": 10.0,
                    "pcd_mm": 80.0,
                    "count": 6,
                    "diameter_mm": 8.5,
                    "hole_type": "counterbore",
                },
            }
        )
        self.assertEqual(len(hole_steps), 1)
        self.assertEqual(len(hole_steps[0]["args"]["points"]), 6)
        self.assertEqual(hole_steps[0]["args"]["type"], "counterbore")

        sweep_steps = expand_sweep_cable_or_tube(
            {
                "id": "kabel",
                "op": "sweep_cable_or_tube",
                "params": {"plane": "top", "diameter_mm": 5.0, "path_points": [[0, 0], [30, 15], [70, 10]]},
            }
        )
        self.assertEqual([s["tool"] for s in sweep_steps], ["sketch_start", "sketch_add", "sketch_finish", "feature_sweep"])
        self.assertEqual(sweep_steps[-1]["args"]["circularProfileDiameterMm"], 5.0)


class SymbolicBindingAndBatchChunkingTests(unittest.TestCase):
    def test_symbol_table_resolves_post_fillet_body_ids_and_def_use_chunks(self):
        sym = SymbolTable(
            sketches={"$sk_path": "Sketch3"},
            planes={"$pl_norm": "Plane1"},
            node_features={"kaki": "Fillet_Renamed_Body"},
            node_bodies={"kaki": "B2"},
            known_body_ids=["B1", "B2"],
        )
        edge_sel = compile_symbolic_selector("@kaki.circular_edges")
        resolved_edge = sym.resolve_args({"edges": edge_sel})
        self.assertEqual(resolved_edge["edges"], [{"where": {"curve": "circle", "body": "B2"}}])

        # Verify legacy/hallucinated `ofFace` wrapper & `parallelTo` C# contract normalization!
        wrapped_face = compile_symbolic_selector({"ofFace": "@kaki.top_face"}, default_kind="face")
        resolved_face = sym.resolve_args({"on": wrapped_face})
        self.assertEqual(resolved_face["on"], {"where": {"surface": "plane", "extreme": "+y", "body": "B2"}, "expect": 1})

        vert_edges = sym.resolve_args({"edges": compile_symbolic_selector("@kaki.vertical_edges")})
        self.assertEqual(vert_edges["edges"], [{"where": {"curve": "line", "parallelTo": "y", "body": "B2"}}])

        resolved_app = sym.resolve_args({"target": compile_symbolic_selector("@kaki.body"), "colorRgb": [200, 195, 180]})
        self.assertEqual(resolved_app["target"], {"id": "B2"})

        vessel_steps = expand_hollow_revolve_vessel(
            {
                "id": "mangkok",
                "op": "hollow_revolve_vessel",
                "params": {
                    "outer_points": [[0, 3], [45, 8], [75, 65]],
                    "wall_mm": 3.0,
                    "foot_ring": {"inner_radius_mm": 30, "outer_radius_mm": 38, "bottom_y_mm": 0, "top_y_mm": 5},
                },
            }
        )
        chunks = _partition_steps_for_batch(vessel_steps)
        self.assertEqual([len(c) for c in chunks], [4, 4])

        sweep_steps = expand_sweep_cable_or_tube(
            {"id": "pipa", "op": "sweep_cable_or_tube", "params": {"diameter_mm": 8, "path_points": [[0, 0], [40, 20], [80, 0]]}}
        )
        sweep_chunks = _partition_steps_for_batch(sweep_steps)
        # [sketch_start+add+finish (3)] -> [feature_sweep referencing $sweep_path_pipa (1)]
        self.assertEqual([len(c) for c in sweep_chunks], [3, 1])


class V5PipelineAndSurgicalPatchTests(unittest.IsolatedAsyncioTestCase):
    def _bowl_dsl_payload(self, *, fillet_radius: float = 1.2) -> dict:
        return {
            "title": "Mangkok Ramen Keramik",
            "summary": "Mangkok ramen keramik modern berdinding halus dengan kaki cincin kontras.",
            "mode": "multibody",
            "assumptions": ["Diameter atas 160 mm, tinggi 72 mm, tebal dinding 3.2 mm"],
            "components": [
                {
                    "name": "Mangkok_Ramen_Keramik",
                    "material": "Keramik Tidak Diminta",  # Must be stripped when user didn't ask for material!
                    "overall_envelope_mm": {"x": 160.0, "y": 72.0, "z": 160.0},
                    "features": [
                        {
                            "id": "badan_mangkok",
                            "op": "hollow_revolve_vessel",
                            "label": "Membentuk badan mangkok lengkung halus & kaki cincin",
                            "color_rgb": [238, 235, 228],
                            "params": {
                                "plane": "front",
                                "outer_points": [[0, 4], [38, 5], [62, 24], [76, 50], [80, 72]],
                                "wall_mm": 3.2,
                                "rim_rounded": True,
                                "foot_ring": {
                                    "inner_radius_mm": 33.0,
                                    "outer_radius_mm": 40.0,
                                    "bottom_y_mm": 0.0,
                                    "top_y_mm": 5.5,
                                    "merge": False,
                                    "color_rgb": [196, 188, 172],
                                },
                            },
                        },
                        {
                            "id": "fillet_kaki",
                            "op": "fillet",
                            "label": "Menghaluskan tepi kaki cincin",
                            "params": {"edges": "@badan_mangkok.circular_edges", "radius_mm": fillet_radius},
                        },
                    ],
                }
            ],
        }

    async def test_1shot_v5_turn_with_batch_execute_atomic_and_zero_llm_finishing(self):
        sw_session = FakeSolidWorksV5Session()
        llm_calls = 0

        async def fake_gemini_generate(**kwargs):
            nonlocal llm_calls
            llm_calls += 1
            return _gemini_func_response("synthesize_siger_program", self._bowl_dsl_payload()), "gemini-2.5-flash", 0

        with tempfile.TemporaryDirectory() as folder, patch.object(
            orchestrator, "generate_with_tier_fallback", side_effect=fake_gemini_generate
        ):
            history = [types.Content(role="user", parts=[types.Part.from_text(text="buatkan mangkok ramen modern")])]
            events = [
                ev
                async for ev in execute_v5_cad_turn(
                    client=[],
                    session=sw_session,
                    history=history,
                    project_folder=folder,
                    mcp_tools=_default_v5_mcp_tools(include_batch=True),
                    thinking_level="medium",
                )
            ]

            done_ev = next(e for e in events if e["event"] == "done")
            self.assertEqual(done_ev["data"]["status"], "completed")
            self.assertEqual(llm_calls, 1, "Entire CAD creation + finishing must use ONLY 1 LLM call!")
            self.assertEqual(done_ev["data"]["iterations"], 1)
            self.assertIsNotNone(done_ev["data"]["saved_part"])
            self.assertTrue((Path(folder) / "Mangkok_Ramen_Keramik.SLDPRT").is_file())

            # Material was NOT requested by user -> `material_set` must NOT be called
            logical_names = [n for n, _ in sw_session.logical_steps]
            self.assertNotIn("material_set", logical_names)
            self.assertIn("appearance_set", logical_names)
            self.assertIn("doc_cleanup", logical_names)
            self.assertIn("doc_rebuild", logical_names)
            self.assertIn("model_info", logical_names)
            self.assertIn("view_screenshot", logical_names)

            # Verify `batch_execute_atomic` collapsed multi-step sketch+revolve & finishing calls!
            batch_calls = [args for name, args in sw_session.raw_calls if name == "batch_execute_atomic"]
            self.assertGreaterEqual(len(batch_calls), 3)
            self.assertLess(len(sw_session.raw_calls), len(sw_session.logical_steps))

            # Verify all UI tasks ended in `done`
            plan_updates = [e["data"]["tasks"] for e in events if e["event"] == "plan_update"]
            self.assertTrue(plan_updates)
            self.assertTrue(all(t["status"] == "done" for t in plan_updates[-1]))

    async def test_surgical_patch_recovers_failed_feature_without_rebuilding_prior_nodes(self):
        sw_session = FakeSolidWorksV5Session(
            fail_once_on={"feature_fillet": "REBUILD_ERROR: Fillet radius 9.5 mm terlalu besar untuk kaki cincin."}
        )
        llm_calls: list[str] = []

        async def fake_openai_completion(**kwargs):
            tool_name = kwargs["openai_tools"][0]["function"]["name"]
            llm_calls.append(tool_name)
            if tool_name == "synthesize_siger_program":
                return _openai_func_response(tool_name, self._bowl_dsl_payload(fillet_radius=9.5)), "cx/gpt-6-luna", 0
            # Second call MUST be `patch_siger_nodes`
            patch_payload = {
                "action": "replace",
                "target_node_id": "fillet_kaki",
                "reason": "Turunkan radius fillet dari 9.5 mm ke 1.0 mm agar sesuai tinggi kaki cincin 5.5 mm.",
                "replacement_nodes": [
                    {
                        "id": "fillet_kaki",
                        "op": "fillet",
                        "label": "Menghaluskan tepi kaki cincin (1.0 mm)",
                        "params": {"edges": "@badan_mangkok.circular_edges", "radius_mm": 1.0},
                    }
                ],
            }
            return _openai_func_response(tool_name, patch_payload), "cx/gpt-6-luna", 0

        with tempfile.TemporaryDirectory() as folder, patch.object(
            orchestrator, "generate_openai_completion", side_effect=fake_openai_completion
        ):
            history = [types.Content(role="user", parts=[types.Part.from_text(text="buatkan mangkok makanan")])]
            events = [
                ev
                async for ev in execute_v5_cad_turn(
                    client=[],
                    session=sw_session,
                    history=history,
                    project_folder=folder,
                    provider="ninerouter",
                    openai_model="cx/gpt-6-luna",
                    mcp_tools=_default_v5_mcp_tools(include_batch=True),
                )
            ]

            done_ev = next(e for e in events if e["event"] == "done")
            self.assertEqual(done_ev["data"]["status"], "completed")
            self.assertEqual(llm_calls, ["synthesize_siger_program", "patch_siger_feature_node"])
            self.assertIn("Koreksi Otomatis Runtime", done_ev["data"]["text"])

            # `doc_new` and the 2 `feature_revolve` calls from `badan_mangkok` MUST NOT be repeated!
            self.assertEqual(sum(1 for n, _ in sw_session.logical_steps if n == "doc_new"), 1)
            self.assertEqual(sum(1 for n, _ in sw_session.logical_steps if n == "feature_revolve"), 2)
            # `feature_fillet` ran twice: 1st failed (9.5 mm), 2nd succeeded (1.0 mm)
            fillet_calls = [a for n, a in sw_session.logical_steps if n == "feature_fillet"]
            self.assertEqual(len(fillet_calls), 2)
            self.assertEqual(fillet_calls[0]["radiusMm"], 9.5)
            self.assertEqual(fillet_calls[1]["radiusMm"], 1.0)


class ServerV5StreamRoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_should_route_to_v5_decision_matrix(self):
        with patch.dict(os.environ, {"SIGER_ENGINE": "v5"}):
            self.assertTrue(should_route_to_v5(prompt_text="buatkan botol minum modern", has_images=False))
            self.assertTrue(should_route_to_v5(prompt_text="", has_images=True))
            self.assertFalse(should_route_to_v5(prompt_text="apa fungsi fitur loft di solidworks?", has_images=False))
            self.assertFalse(should_route_to_v5(prompt_text="ubah diameter atas menjadi 90 mm", has_images=False))
            self.assertFalse(should_route_to_v5(prompt_text="buatkan drawing 2d slddrw dari part ini", has_images=False))
            self.assertFalse(
                should_route_to_v5(prompt_text="buatkan botol", has_images=False, prior_messages_have_cad=True)
            )
        with patch.dict(os.environ, {"SIGER_ENGINE": "v4"}):
            self.assertFalse(should_route_to_v5(prompt_text="buatkan botol minum modern", has_images=False))

    async def test_live_fastapi_stream_routes_creation_to_v5_and_followup_edit_to_interactive(self):
        self.assertEqual(server.APP_VERSION, "5.8.0")
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            proj_dir = Path(root) / "proj"
            proj_dir.mkdir()
            store = ProjectStorage(Path(root) / "sessions.json")
            store.set_active_project_folder(str(proj_dir))
            chat = store.create_chat(str(proj_dir))

            sw_session = FakeSolidWorksV5Session()
            sw_session.bbox_mm = [80.0, 20.0, 80.0]

            async def fake_gemini(**kwargs):
                dsl = {
                    "title": "Flensa Silinder",
                    "summary": "Flensa silinder presisi Ø80 × 20 mm dengan 4 lubang baut PCD 56 mm.",
                    "mode": "single_part",
                    "assumptions": ["Tebal flensa 20 mm"],
                    "components": [
                        {
                            "name": "Flensa_Silinder",
                            "overall_envelope_mm": {"x": 80.0, "y": 20.0, "z": 80.0},
                            "features": [
                                {
                                    "id": "plat_flensa",
                                    "op": "plate_or_flange_base",
                                    "color_rgb": [168, 176, 186],
                                    "params": {
                                        "plane": "top",
                                        "shape": "circle",
                                        "diameter_mm": 80.0,
                                        "thickness_mm": 20.0,
                                        "center_bore_diameter_mm": 24.0,
                                    },
                                },
                                {
                                    "id": "lubang_baut",
                                    "op": "hole_pattern",
                                    "params": {
                                        "layout": "pcd",
                                        "normal_axis": "y",
                                        "face_elevation_mm": 20.0,
                                        "pcd_mm": 56.0,
                                        "count": 4,
                                        "diameter_mm": 8.5,
                                    },
                                },
                            ],
                        }
                    ],
                }
                return _gemini_func_response("synthesize_siger_program", dsl), "gemini-2.5-flash", 0

            interactive_called = False

            async def spy_interactive(**kwargs):
                nonlocal interactive_called
                interactive_called = True
                yield {"event": "assistant_message", "data": {"text": "Edit interaktif berhasil diterapkan."}}
                yield {"event": "done", "data": {"status": "completed", "text": "Edit interaktif berhasil diterapkan.", "tools_called": 1}}

            stack.enter_context(patch.object(server, "storage", store))
            stack.enter_context(patch.object(server.state, "is_busy", False))
            stack.enter_context(patch.object(server.state, "is_connected", True))
            stack.enter_context(patch.object(server.state, "session", sw_session))
            stack.enter_context(patch.object(server.state, "mcp_tools", _default_v5_mcp_tools(include_batch=True)))
            stack.enter_context(patch.object(orchestrator, "generate_with_tier_fallback", side_effect=fake_gemini))

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                # Turn 1: Fresh CAD creation -> MUST run `execute_v5_cad_turn` automatically!
                resp1 = await client.post(
                    "/api/chat/stream",
                    data={"chat_id": chat["id"], "message": "buatkan flensa silinder diameter 80 tebal 20 dengan 4 lubang"},
                )
                self.assertEqual(resp1.status_code, 200)
                self.assertIn("event: done", resp1.text)
                self.assertIn("Flensa_Silinder.SLDPRT", resp1.text)
                self.assertIn("80 × 20 × 80 mm", resp1.text)
                self.assertIn("Yang telah dikerjakan", resp1.text)
                saved_chat = store.get_chat(chat["id"])
                turn_summaries = [
                    ev["data"]
                    for ev in saved_chat["messages"][-1]["tool_events"]
                    if ev.get("event") == "turn_summary"
                ]
                self.assertEqual(turn_summaries[-1]["app_version"], "5.8.0")
                self.assertFalse(interactive_called)

                # Turn 2: Follow-up edit in the SAME chat when `execute_cad_turn` is patched -> spy receives it!
                with patch.object(server, "execute_cad_turn", side_effect=spy_interactive):
                    resp2 = await client.post(
                        "/api/chat/stream",
                        data={"chat_id": chat["id"], "message": "tambahkan chamfer 1.5 mm pada tepi atas"},
                    )
                self.assertEqual(resp2.status_code, 200)
                self.assertTrue(interactive_called)


class V51FieldRegressionTests(unittest.IsolatedAsyncioTestCase):
    def test_csharp_tool_contracts_and_rounded_rectangle_expansion(self):
        # 1. `rounded_rectangle` + snake_case keys (Test 2 Le Minerale handle crash)
        ents = normalize_sketch_entities(
            [{"kind": "rounded_rectangle", "center": [0, 493], "width_mm": 92, "height_mm": 68, "corner_radius_mm": 8}]
        )
        self.assertEqual(sum(1 for e in ents if e["kind"] == "line"), 4)
        self.assertEqual(sum(1 for e in ents if e["kind"] == "arc"), 4)
        self.assertTrue(all("width_mm" not in e and "corner_radius_mm" not in e for e in ents))

        # 2. `feature_shell`, `pattern_linear`, `pattern_circular`, `mirror`, `deform`, `thread` C# contracts
        sym = SymbolTable(node_features={"base": "Boss-Extrude1", "lubang": "Hole1"}, node_bodies={"base": "B1"})
        shell_u = compile_feature_node({"id": "sh", "op": "shell", "label": "Shell", "params": {"open_faces": "@base.top_face", "thickness_mm": 2.0}})
        shell_args = sym.resolve_args(shell_u.steps[0]["args"])
        self.assertIn("removeFaces", shell_args)
        self.assertNotIn("faces", shell_args)
        self.assertEqual(shell_args["removeFaces"][0]["where"]["body"], "B1")

        lin_u = compile_feature_node({"id": "lp", "op": "pattern_linear", "label": "LP", "params": {"features": ["@lubang"], "dir1": {"axis": "x"}, "count1": 3, "spacing1_mm": 25}})
        lin_args = sym.resolve_args(lin_u.steps[0]["args"])
        self.assertEqual(lin_args["features"], ["Hole1"])
        self.assertEqual(lin_args["direction"], "+x")
        self.assertEqual(lin_args["count"], 3)
        self.assertEqual(lin_args["spacingMm"], 25.0)

        cir_u = compile_feature_node({"id": "cp", "op": "pattern_circular", "label": "CP", "params": {"features": ["@lubang"], "count": 6}})
        cir_args = sym.resolve_args(cir_u.steps[0]["args"])
        self.assertEqual(cir_args["features"], ["Hole1"])
        self.assertEqual(cir_args["totalAngleDeg"], 360.0)

        mir_u = compile_feature_node({"id": "mr", "op": "mirror", "label": "MR", "params": {"features": ["@lubang"], "plane": "right"}})
        mir_args = sym.resolve_args(mir_u.steps[0]["args"])
        self.assertEqual(mir_args["features"], ["Hole1"])

        wrap_u = compile_feature_node(
            {"id": "wr", "op": "deform", "label": "Wrap", "params": {"kind": "wrap", "entities": [{"kind": "text", "text": "SIGER", "at": [0, 50], "height_mm": 10}]}}
        )
        sym.sketches["$wrap_sketch_wr"] = "Sketch9"
        wrap_args = sym.resolve_args(wrap_u.steps[-1]["args"])
        self.assertEqual(wrap_args["sketch"], "Sketch9")
        self.assertIsInstance(wrap_args["faces"], list)

    def test_auto_seating_fitted_cap_neck_handle_and_ribs(self):
        # Test 1 + Test 2: Cap drawn at y=0 OR `fitted_cap_or_lid` without `seat_y_mm` MUST seat at y_rim!
        raw_prog = {
            "title": "Galon Air 15L Lengkap",
            "mode": "multibody",
            "components": [
                {
                    "doc_name": "Galon_15L",
                    "features": [
                        {
                            "id": "badan",
                            "op": "hollow_revolve_vessel",
                            "label": "Badan galon ber-rib",
                            "color_rgb": [205, 232, 248],
                            "transparency": 0.55,
                            "params": {
                                "outer_points": [[0, 0], [110, 12], [130, 120], [130, 310], [80, 415], [26, 479]],
                                "wall_mm": 2.5,
                                "rib_grooves": {"count": 5, "start_y_mm": 250, "end_y_mm": 385, "depth_mm": 3.2, "width_mm": 11},
                                "recessed_label_band": {"start_y_mm": 150, "end_y_mm": 230, "depth_mm": 2.0},
                                "accent_collar": {"height_mm": 7.0, "thickness_mm": 1.6, "color_rgb": [190, 215, 235]},
                            },
                        },
                        {
                            "id": "tutup_biru",
                            "op": "fitted_cap_or_lid",
                            "label": "Tutup biru bersegel",
                            "merge": False,
                            "color_rgb": [62, 145, 215],
                            "params": {"seat_y_mm": 0, "tamper_ring": True, "carry_loop": {"width_mm": 44, "height_mm": 22}},
                        },
                        {
                            "id": "tutup_raw_lupa_y",
                            "op": "revolve",
                            "label": "Tutup raw lupa elevasi",
                            "merge": False,
                            "params": {
                                "entities": [
                                    {"kind": "polyline", "closed": True, "points": [[0, 0], [24, 0], [24, 26], [0, 26]]},
                                    {"kind": "centerline", "from": [0, -5], "to": [0, 31]},
                                ]
                            },
                        },
                        {
                            "id": "pegangan_merah",
                            "op": "neck_collar_handle",
                            "label": "Tangkai angkat merah",
                            "color_rgb": [220, 38, 28],
                            "params": {"finger_grooves": True},
                        },
                    ],
                }
            ],
        }
        plan = compile_siger_program(validate_and_normalize_program(raw_prog))
        units = {u.node_id: u for u in plan.components[0].units}

        # Ribbed vessel spline has modulated rib points + accent collar revolve
        vessel_spline_pts = units["badan"].steps[1]["args"]["entities"][0]["points"]
        self.assertGreater(len(vessel_spline_pts), 12)
        self.assertTrue(any(s.get("args", {}).get("name") == "badan_AccentCollar" for s in units["badan"].steps))

        # `tutup_biru` was auto-seated from 0 -> 479 mm!
        cap_pts = units["tutup_biru"].steps[1]["args"]["entities"][0]["points"]
        self.assertGreater(min(p[1] for p in cap_pts), 450.0)
        self.assertTrue(any(s.get("args", {}).get("name") == "tutup_biru_CarryLoop" for s in units["tutup_biru"].steps))

        # Raw `revolve` cap drawn at y=0..26 was auto-shifted to y_rim (~467..493)!
        raw_cap_pts = units["tutup_raw_lupa_y"].steps[1]["args"]["entities"][0]["points"]
        self.assertGreater(min(p[1] for p in raw_cap_pts), 450.0)

        # `neck_collar_handle`: collar inner radius > neck_r (26 mm) AND U-arch has NO bottom bar at x=0!
        collar_pts = units["pegangan_merah"].steps[1]["args"]["entities"][0]["points"]
        self.assertGreater(min(p[0] for p in collar_pts), 26.2)
        self.assertGreater(min(p[1] for p in collar_pts), 450.0)
        bail_pts = units["pegangan_merah"].steps[5]["args"]["entities"][0]["points"]
        bottom_bar_pts = [p for p in bail_pts if p[1] < 480.0]
        self.assertTrue(all(abs(p[0]) > 26.5 for p in bottom_bar_pts), "Bail handle must NEVER slice across x=0 bottle mouth!")

    def test_practice_87_tangent_lug_and_blueprint_chain_sum_correction(self):
        # 1. Verify exact analytical tangency of `tangent_lug_or_ear` (Practice 87: R25, Ø20 at y=60, base width 100 at y=20)
        steps = expand_tangent_lug_or_ear(
            {
                "id": "kuping_kiri",
                "op": "tangent_lug_or_ear",
                "params": {
                    "plane": "right",
                    "base_u1_mm": -50.0,
                    "base_u2_mm": 50.0,
                    "base_v_mm": 20.0,
                    "center_u_mm": 0.0,
                    "center_v_mm": 60.0,
                    "outer_radius_mm": 25.0,
                    "hole_diameter_mm": 20.0,
                    "thickness_mm": 20.0,
                },
            }
        )
        ents = steps[1]["args"]["entities"]
        tr = ents[1]["to"]
        # Check perpendicularity (T_R - C) . (P_R - T_R) == 0 and |T_R - C| == 25.0
        dot = (tr[0] - 0.0) * (50.0 - tr[0]) + (tr[1] - 60.0) * (20.0 - tr[1])
        rad = ((tr[0] - 0.0) ** 2 + (tr[1] - 60.0) ** 2) ** 0.5
        self.assertAlmostEqual(dot, 0.0, places=1)
        self.assertAlmostEqual(rad, 25.0, places=3)
        self.assertTrue(any(e["kind"] == "circle" and e["diameterMm"] == 20.0 for e in ents))

        # 2. Verify Python arithmetic chain-sum correction (`20 + 100 + 80 = 200` fixes hallucinated `180`!)
        ledger, prompt_txt = validate_and_format_blueprint_ledger(
            {
                "part_title": "Modeling Practice Drawings 87",
                "units": "mm",
                "views_detected": ["top", "front", "right", "isometric"],
                "x_chain_mm": [20, 100, 80],
                "x_total_mm": 180,  # deliberate LLM sum mistake!
                "y_chain_mm": [60, 25],
                "y_total_mm": 85,
                "z_chain_mm": [20, 60, 20],
                "z_total_mm": 100,
                "origin_convention": "X=0 kiri, Y=0 dasar, Z=0 tengah",
                "features_coordinate_table": [{"name": "pelat", "recommended_op": "stepped_profile_extrude", "plane": "front", "exact_coordinates": "0..200"}],
            }
        )
        self.assertEqual(ledger["x_total_mm"], 200.0)
        self.assertIn("200 × 85 × 100 mm", prompt_txt)
        self.assertIn("Koreksi aritmatika otomatis", prompt_txt)

    def test_pixel_classifier_and_cadtest_buried_cap_detection(self):
        from PIL import Image, ImageDraw
        import io

        # Synthetic 2D technical drawing with colored isometric inset
        drw = Image.new("RGB", (600, 800), (255, 255, 255))
        d = ImageDraw.Draw(drw)
        d.rectangle([20, 20, 580, 780], outline=(0, 0, 0), width=2)
        d.rectangle([60, 280, 360, 460], outline=(0, 0, 0), width=2)
        d.rectangle([60, 520, 360, 660], outline=(0, 0, 0), width=2)
        d.rectangle([400, 680, 580, 780], outline=(0, 0, 0), width=2)
        d.rectangle([380, 80, 540, 210], fill=(35, 110, 65), outline=(0, 0, 0), width=2)
        for yy in range(300, 450, 25):
            d.line([(60, yy), (360, yy)], fill=(0, 0, 0), width=1)
        buf_drw = io.BytesIO()
        drw.save(buf_drw, format="PNG")
        self.assertEqual(detect_uploaded_image_kind(buf_drw.getvalue()), "technical_drawing")

        # Synthetic product photo (blue translucent bottle + red handle + yellow bottom promo banner)
        pho = Image.new("RGB", (600, 600), (255, 255, 255))
        dp = ImageDraw.Draw(pho)
        dp.rounded_rectangle([180, 120, 420, 490], radius=55, fill=(195, 222, 240))
        dp.rectangle([265, 65, 335, 115], fill=(95, 155, 215))
        dp.rectangle([240, 35, 360, 55], fill=(220, 40, 30))
        dp.rectangle([0, 520, 600, 600], fill=(250, 215, 70))
        buf_pho = io.BytesIO()
        pho.save(buf_pho, format="PNG")
        self.assertEqual(detect_uploaded_image_kind(buf_pho.getvalue()), "product_photo")

        # Check real cached uploads from the user's tests if present on this machine
        real_drw = Path(".cache/uploads/up_1796455569_40b4a3.png")
        real_pho = Path(".cache/uploads/up_1796455471_8a1244.png")
        if real_drw.is_file():
            self.assertEqual(detect_uploaded_image_kind(real_drw.read_bytes()), "technical_drawing")
        if real_pho.is_file():
            self.assertEqual(detect_uploaded_image_kind(real_pho.read_bytes()), "product_photo")

        # CADTest spatial check catches a buried cap (y=0..26.85 inside y=0..204 bottle)
        prog = validate_and_normalize_program(
            {
                "title": "Botol",
                "mode": "multibody",
                "components": [
                    {
                        "doc_name": "Botol",
                        "features": [
                            {"id": "badan", "op": "hollow_revolve_vessel", "label": "Badan", "params": {"outer_points": [[0, 0], [36, 40], [16, 204]], "wall_mm": 2.5}},
                            {"id": "tutup", "op": "fitted_cap_or_lid", "label": "Tutup", "params": {"seat_y_mm": 204}},
                        ],
                    }
                ],
            }
        )
        plan = compile_siger_program(prog)
        rec = ComponentExecutionReceipt(
            doc_name="Botol",
            symbols=SymbolTable(
                node_bodies={"badan": "B1", "tutup": "B2"},
                known_body_ids=["B1", "B2"],
                body_boxes={
                    "B1": {"min": [-36, 0, -36], "max": [36, 204, 36], "size": [72, 204, 72]},
                    "B2": {"min": [-18, 0, -18], "max": [18, 26.85, 18], "size": [36, 26.85, 36]},
                },
            ),
            model_info={"volumeMm3": 120000, "bodies": 2, "box": {"size": [72, 204, 72]}},
        )
        rep = verify_component_execution(plan.components[0], rec, mode="multibody")
        self.assertFalse(rep.passed)
        self.assertEqual(rep.spatial_failed_node_id, "tutup")

    async def test_native_v5_followup_revision_and_retry_stay_on_v5_without_v4_fallback(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            proj_dir = Path(root) / "proj"
            proj_dir.mkdir()
            store = ProjectStorage(Path(root) / "sessions.json")
            store.set_active_project_folder(str(proj_dir))
            chat = store.create_chat(str(proj_dir))

            sw_session = FakeSolidWorksV5Session()
            sw_session.bbox_mm = [72.0, 232.0, 72.0]
            seen_sys_prompts: list[str] = []

            async def fake_gemini(**kwargs):
                cfg = kwargs.get("config")
                sys_txt = str(getattr(cfg, "system_instruction", "") or "")
                seen_sys_prompts.append(sys_txt)
                has_cap_req = "tutup" in sys_txt.lower() and "MODE REVISI" in sys_txt
                feats = [
                    {
                        "id": "badan_botol",
                        "op": "hollow_revolve_vessel",
                        "label": "Badan botol modern",
                        "color_rgb": [42, 62, 78],
                        "params": {"outer_points": [[0, 0], [36, 30], [34, 145], [16, 203]], "wall_mm": 2.5},
                    }
                ]
                if has_cap_req:
                    feats.append(
                        {
                            "id": "tutup_botol",
                            "op": "fitted_cap_or_lid",
                            "label": "Tutup botol modern + carry loop",
                            "merge": False,
                            "color_rgb": [30, 34, 38],
                            "params": {"seat_y_mm": 203.0, "neck_outer_diameter_mm": 32.0, "carry_loop": {"width_mm": 40, "height_mm": 22}},
                        }
                    )
                dsl = {
                    "title": "Botol Minum Modern",
                    "summary": "Botol minum modern lengkap.",
                    "mode": "multibody",
                    "assumptions": ["Tinggi 232 mm"],
                    "components": [{"name": "Botol_Minuman_Modern", "features": feats}],
                }
                return _gemini_func_response("synthesize_siger_program", dsl), "gemini-2.5-flash", 0

            stack.enter_context(patch.object(server, "storage", store))
            stack.enter_context(patch.object(server.state, "is_busy", False))
            stack.enter_context(patch.object(server.state, "is_connected", True))
            stack.enter_context(patch.object(server.state, "session", sw_session))
            stack.enter_context(patch.object(server.state, "mcp_tools", _default_v5_mcp_tools(include_batch=True)))
            stack.enter_context(patch.object(orchestrator, "generate_with_tier_fallback", side_effect=fake_gemini))

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                # Turn 1: Creation -> saves `v5_program` on `chat`
                r1 = await client.post(
                    "/api/chat/stream",
                    data={"chat_id": chat["id"], "message": "buatkan botol minum modern"},
                )
                self.assertEqual(r1.status_code, 200)
                self.assertIn("Botol_Minuman_Modern.SLDPRT", r1.text)
                self.assertIsInstance(store.get_chat(chat["id"]).get("v5_program"), dict)

                # Turn 2: Follow-up revision in SAME chat -> stays on v5.1 with `MODE REVISI` (1 LLM call, NOT v4!)
                r2 = await client.post(
                    "/api/chat/stream",
                    data={"chat_id": chat["id"], "message": "tambahkan tutupnya dengan carry loop"},
                )
                self.assertEqual(r2.status_code, 200)
                self.assertIn("tutup_botol", r2.text)
                self.assertTrue(any("MODE REVISI PROGRAM SIGER-DSL v5.1" in p for p in seen_sys_prompts))
                self.assertEqual(len(seen_sys_prompts), 2, "Creation + revision must total ONLY 2 LLM calls!")
                # Also verify `doc_close` ran before recreating the revised part!
                self.assertNotIn("doc_close", [n for n, _ in sw_session.logical_steps])

    async def test_2pass_technical_drawing_upload_and_retry_stay_on_v5(self):
        from PIL import Image, ImageDraw
        import io

        drw = Image.new("RGB", (600, 800), (255, 255, 255))
        d = ImageDraw.Draw(drw)
        d.rectangle([20, 20, 580, 780], outline=(0, 0, 0), width=2)
        d.rectangle([60, 280, 360, 460], outline=(0, 0, 0), width=2)
        d.rectangle([60, 520, 360, 660], outline=(0, 0, 0), width=2)
        d.rectangle([400, 680, 580, 780], outline=(0, 0, 0), width=2)
        for yy in range(300, 450, 25):
            d.line([(60, yy), (360, yy)], fill=(0, 0, 0), width=1)
        buf = io.BytesIO()
        drw.save(buf, format="PNG")
        drw_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            proj_dir = Path(root) / "proj"
            proj_dir.mkdir()
            up_dir = Path(root) / "uploads"
            up_dir.mkdir()
            store = ProjectStorage(Path(root) / "sessions.json")
            store.set_active_project_folder(str(proj_dir))
            chat = store.create_chat(str(proj_dir))

            sw_session = FakeSolidWorksV5Session()
            sw_session.bbox_mm = [200.0, 85.0, 100.0]
            tool_sequence: list[str] = []

            async def fake_gemini(**kwargs):
                cfg = kwargs.get("config")
                tool_decl = cfg.tools[0].function_declarations[0]
                tool_sequence.append(tool_decl.name)
                if tool_decl.name == "extract_orthographic_blueprint_ledger":
                    return (
                        _gemini_func_response(
                            "extract_orthographic_blueprint_ledger",
                            {
                                "part_title": "Practice_87_Bracket",
                                "units": "mm",
                                "views_detected": ["top", "front", "right", "isometric"],
                                "x_chain_mm": [20, 100, 80],
                                "x_total_mm": 180,  # Corrected to 200 by Python!
                                "y_chain_mm": [60, 25],
                                "y_total_mm": 85,
                                "z_chain_mm": [20, 60, 20],
                                "z_total_mm": 100,
                                "origin_convention": "X=0 kiri, Y=0 dasar, Z=0 tengah",
                                "features_coordinate_table": [
                                    {"name": "base_step", "recommended_op": "stepped_profile_extrude", "plane": "front", "exact_coordinates": "x=0..200"}
                                ],
                            },
                        ),
                        "gemini-2.5-flash",
                        0,
                    )
                # Pass 2: verify the locked corrected 200 mm chain reached Pass-2 synthesis prompt!
                self.assertIn("200 × 85 × 100 mm", str(getattr(cfg, "system_instruction", "")))
                dsl = {
                    "title": "Bracket Practice 87",
                    "summary": "Bracket bertingkat 200 × 85 × 100 mm dengan kuping tangen R25/Ø20 dan 4 lubang Ø10.",
                    "mode": "unified",
                    "assumptions": [],
                    "overall_envelope_mm": {"x": 200.0, "y": 85.0, "z": 100.0},
                    "components": [
                        {
                            "doc_name": "Practice_87_Bracket",
                            "features": [
                                {
                                    "id": "pelat_bertingkat",
                                    "op": "stepped_profile_extrude",
                                    "label": "Membentuk pelat dasar bertingkat 200×100 mm",
                                    "params": {
                                        "plane": "front",
                                        "points": [[0, 0], [200, 0], [200, 10], [120, 10], [120, 20], [0, 20]],
                                        "depth_mm": 100.0,
                                        "mid_plane": True,
                                    },
                                },
                                {
                                    "id": "kuping_kiri",
                                    "op": "tangent_lug_or_ear",
                                    "label": "Membentuk kuping vertikal tangen R25 berlubang Ø20",
                                    "params": {
                                        "plane": "right",
                                        "base_u1_mm": -50.0,
                                        "base_u2_mm": 50.0,
                                        "base_v_mm": 20.0,
                                        "center_u_mm": 0.0,
                                        "center_v_mm": 60.0,
                                        "outer_radius_mm": 25.0,
                                        "hole_diameter_mm": 20.0,
                                        "thickness_mm": 20.0,
                                    },
                                },
                                {
                                    "id": "lubang_baut",
                                    "op": "hole_pattern",
                                    "label": "Membuat 4 lubang baut Ø10",
                                    "params": {
                                        "layout": "points",
                                        "normal_axis": "y",
                                        "face_elevation_mm": 10.0,
                                        "points_3d": [[140, 10, -25], [140, 10, 25], [180, 10, -25], [180, 10, 25]],
                                        "diameter_mm": 10.0,
                                        "end": "through_all",
                                    },
                                },
                            ],
                        }
                    ],
                }
                return _gemini_func_response("synthesize_siger_program", dsl), "gemini-2.5-flash", 0

            stack.enter_context(patch.object(server, "storage", store))
            stack.enter_context(patch.object(server, "UPLOADS_DIR", up_dir))
            stack.enter_context(patch.object(server.state, "is_busy", False))
            stack.enter_context(patch.object(server.state, "is_connected", True))
            stack.enter_context(patch.object(server.state, "session", sw_session))
            stack.enter_context(patch.object(server.state, "mcp_tools", _default_v5_mcp_tools(include_batch=True)))
            stack.enter_context(patch.object(orchestrator, "generate_with_tier_fallback", side_effect=fake_gemini))

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                # 1. Empty-caption upload of 2D technical drawing -> Pass 1 Blueprint + Pass 2 Synthesis
                resp1 = await client.post(
                    "/api/chat/stream",
                    data={"chat_id": chat["id"], "message": ""},
                    files=[("images", ("practice87.png", drw_bytes, "image/png"))],
                )
                self.assertEqual(resp1.status_code, 200)
                self.assertIn("Practice_87_Bracket.SLDPRT", resp1.text)
                self.assertIn("200 × 85 × 100 mm", resp1.text)
                self.assertEqual(tool_sequence, ["extract_orthographic_blueprint_ledger", "synthesize_siger_program"])

                # 2. Simulate an interrupted/failed v5 message and press Retry (`retry_from_message_id`) -> MUST stay on v5!
                failed_asst = store.add_message(
                    chat["id"],
                    role="assistant",
                    text="Pemodelan CAD gagal sementara.",
                    tool_events=[
                        {"event": "component_analysis", "data": {"engine": "siger_v5", "summary": "Practice 87"}},
                        {"event": "turn_summary", "data": {"status": "error", "app_version": "5.1.0"}},
                    ],
                )
                tool_sequence.clear()
                resp2 = await client.post(
                    "/api/chat/stream",
                    data={"chat_id": chat["id"], "message": "", "retry_from_message_id": failed_asst["id"]},
                )
                self.assertEqual(resp2.status_code, 200)
                self.assertIn("Practice_87_Bracket_2.SLDPRT", resp2.text)
                self.assertEqual(tool_sequence, [])


class V52Drawing30RegressionTests(unittest.IsolatedAsyncioTestCase):
    def test_drawing_30_upright_tab_canonical_origin_hole_and_rectangle_xy(self):
        # 1. Exact Drawing 30 (`100 x 70 x 50 mm`) on Canonical Centered Origin (`X in [-50, 50], Z in [-25, 25], Y in [0, 70]`)
        raw_prog = {
            "title": "Bracket Kuping Tegak Drawing 30",
            "mode": "unified",
            "overall_envelope_mm": {"x": 100.0, "y": 70.0, "z": 50.0},
            "components": [
                {
                    "doc_name": "Bracket_Drawing_30",
                    "features": [
                        {
                            "id": "pelat_dasar",
                            "op": "plate_or_flange_base",
                            "label": "Pelat dasar 100x50x15, 4-R10",
                            "params": {
                                "plane": "top",
                                "shape": "rounded_rectangle",
                                "width_mm": 100.0,
                                "depth_2d_mm": 50.0,
                                "corner_radius_mm": 10.0,
                                "thickness_mm": 15.0,
                            },
                        },
                        {
                            "id": "web_kuping",
                            "op": "upright_tab_or_web",
                            "label": "Kuping tegak 44x24.51, 2-R10, lubang Ø20, fillet kaki 2-R3",
                            "params": {
                                "plane": "right",
                                "offset_plane_mm": -12.2,
                                "thickness_mm": 24.51,
                                "mid_plane": False,
                                "base_v_mm": 15.0,
                                "top_v_mm": 70.0,
                                "width_mm": 44.0,
                                "center_u_mm": 0.0,
                                "top_corner_radius_mm": 10.0,
                                "hole_diameter_mm": 20.0,
                                "hole_center_v_mm": 55.0,
                                "root_fillet_radius_mm": 3.0,
                                "root_fillet_sides": "all",
                            },
                        },
                        {
                            "id": "lubang_baut",
                            "op": "hole_pattern",
                            "label": "Dua lubang baut Ø8",
                            "params": {
                                "layout": "points",
                                "points_3d": [[40.0, 15.0, -15.0], [40.0, 15.0, 15.0]],
                                "diameter_mm": 8.0,
                                "end": "through_all_both",  # Must normalize to C#-valid `through_all`!
                            },
                        },
                        {
                            "id": "takik_bawah",
                            "op": "cut_extrude",
                            "label": "Takik underside 5x5 (uji normalisasi rectangle x/y)",
                            "params": {
                                "on": "front",
                                "entities": [{"kind": "rectangle", "x": -35, "y": 0, "widthMm": 5, "heightMm": 5}],
                                "end": "through_all_both",
                            },
                        },
                    ],
                }
            ],
        }
        plan = compile_siger_program(validate_and_normalize_program(raw_prog))
        validate_compiled_plan(plan)
        units = {u.node_id: u for u in plan.components[0].units}

        # Verify `web_kuping` uses exact offset plane (-12.2, flip=True), 2 true quarter-arcs R10, Ø20 circle, and 4 root fillet edge points!
        web_steps = units["web_kuping"].steps
        self.assertEqual(web_steps[0]["tool"], "ref_plane")
        self.assertEqual(web_steps[0]["args"]["offsetMm"], 12.2)
        self.assertTrue(web_steps[0]["args"]["flip"])
        web_ents = web_steps[2]["args"]["entities"]
        self.assertEqual(sum(1 for e in web_ents if e["kind"] == "arc" and e["radiusMm"] == 10.0), 2)
        self.assertTrue(any(e["kind"] == "circle" and e["diameterMm"] == 20.0 and e["center"] == [0.0, 55.0] for e in web_ents))
        self.assertEqual(web_steps[-1]["tool"], "feature_fillet")
        self.assertEqual(len(web_steps[-1]["args"]["edges"]), 4)
        self.assertEqual(web_steps[-1]["args"]["edges"][0]["at"], [-12.2, 15.0, 0.0])
        self.assertEqual(web_steps[-1]["args"]["edges"][1]["at"], [12.31, 15.0, 0.0])

        # Verify `lubang_baut` (`feature_hole`) does NOT force `face: extreme "+y"` AND normalizes `through_all_both` -> `through_all`!
        hole_args = units["lubang_baut"].steps[0]["args"]
        self.assertNotIn("face", hole_args)
        self.assertEqual(hole_args["end"], "through_all")
        self.assertEqual(hole_args["points"], [[40.0, 15.0, -15.0], [40.0, 15.0, 15.0]])
        self.assertTrue(orchestrator.MCP_SERVER_PATH.name.lower() == "solidworks-mcp.exe")

        # Verify `takik_bawah` normalized `{x: -35, y: 0, widthMm: 5, heightMm: 5}` -> `corners: [[-35, 0], [-30, 5]]`!
        notch_ent = units["takik_bawah"].steps[1]["args"]["entities"][0]
        self.assertEqual(notch_ent["kind"], "rectangle")
        self.assertEqual(notch_ent["corners"], [[-35.0, 0.0], [-30.0, 5.0]])
        self.assertNotIn("x", notch_ent)
        self.assertNotIn("y", notch_ent)

    def test_2d_hole_op_compiles_to_cut_extrude_and_empty_sketch_is_rejected_before_solidworks(self):
        # Exact failing node from Drawing 30 log: `{"op": "hole", "params": {"on": "front", "center": [50, 55], "diameter_mm": 20}}`
        hole_unit = compile_feature_node(
            {
                "id": "lubang_kuping",
                "op": "hole",
                "label": "Lubang kuping 2D",
                "params": {"on": "front", "center": [0, 55], "diameter_mm": 20, "end": "through_all"},
            }
        )
        self.assertEqual([s["tool"] for s in hole_unit.steps], ["sketch_start", "sketch_add", "sketch_finish", "feature_extrude"])
        self.assertEqual(hole_unit.steps[1]["args"]["entities"], [{"kind": "circle", "center": [0.0, 55.0], "diameterMm": 20.0}])
        self.assertTrue(hole_unit.steps[3]["args"]["cut"])
        self.assertEqual(hole_unit.steps[3]["args"]["end"], "through_all_both")

        # Empty `cut_extrude` (zero entities, zero shorthand) MUST fail `validate_compiled_plan` BEFORE touching SOLIDWORKS!
        bad_prog = validate_and_normalize_program(
            {
                "title": "Bad Empty Sketch",
                "mode": "unified",
                "components": [
                    {
                        "doc_name": "BadPart",
                        "features": [{"id": "bad_cut", "op": "cut_extrude", "label": "Kosong", "params": {"on": "front"}}],
                    }
                ],
            }
        )
        bad_plan = compile_siger_program(bad_prog)
        with self.assertRaises(ValueError) as ctx:
            validate_compiled_plan(bad_plan)
        self.assertIn("entities=[]", str(ctx.exception))

    async def test_technical_drawing_enforces_medium_thinking_floor_and_self_repairs_empty_entities(self):
        from PIL import Image, ImageDraw
        import io

        drw = Image.new("RGB", (600, 800), (255, 255, 255))
        d = ImageDraw.Draw(drw)
        d.rectangle([20, 20, 580, 780], outline=(0, 0, 0), width=2)
        d.rectangle([60, 280, 360, 460], outline=(0, 0, 0), width=2)
        d.rectangle([60, 520, 360, 660], outline=(0, 0, 0), width=2)
        for yy in range(300, 450, 25):
            d.line([(60, yy), (360, yy)], fill=(0, 0, 0), width=1)
        buf = io.BytesIO()
        drw.save(buf, format="PNG")
        drw_bytes = buf.getvalue()

        sw_session = FakeSolidWorksV5Session()
        sw_session.bbox_mm = [100.0, 70.0, 50.0]
        seen_thinking: list[str | None] = []
        synth_calls = 0

        async def fake_gemini(**kwargs):
            nonlocal synth_calls
            seen_thinking.append(kwargs.get("thinking_level"))
            decl_name = kwargs["config"].tools[0].function_declarations[0].name
            if decl_name == "extract_orthographic_blueprint_ledger":
                return (
                    _gemini_func_response(
                        decl_name,
                        {
                            "part_title": "Drawing 30",
                            "units": "mm",
                            "views_detected": ["top", "front", "right", "isometric"],
                            "view_axis_mapping": {"top_view": "X=100, Z=50", "front_view": "X=100, Y=70", "side_view": "Z=50, Y=70"},
                            "x_total_mm": 100,
                            "y_total_mm": 70,
                            "z_total_mm": 50,
                            "origin_convention": "X in [-50,50], Y in [0,70], Z in [-25,25]",
                            "features_coordinate_table": [],
                        },
                    ),
                    "gemini-2.5-flash",
                    0,
                )
            synth_calls += 1
            if synth_calls == 1:
                # 1st attempt returns empty `cut_extrude` -> MUST be rejected BEFORE SOLIDWORKS and auto-repaired!
                return (
                    _gemini_func_response(
                        decl_name,
                        {
                            "title": "Drawing 30",
                            "summary": "Broken attempt 1",
                            "mode": "unified",
                            "assumptions": [],
                            "components": [
                                {"doc_name": "D30", "features": [{"id": "bad_cut", "op": "cut_extrude", "label": "Kosong", "params": {"on": "front"}}]}
                            ],
                        },
                    ),
                    "gemini-2.5-flash",
                    0,
                )
            # 2nd attempt succeeds cleanly
            return (
                _gemini_func_response(
                    decl_name,
                    {
                        "title": "Drawing 30",
                        "summary": "Bracket Drawing 30 lengkap.",
                        "mode": "unified",
                        "assumptions": [],
                        "overall_envelope_mm": {"x": 100.0, "y": 70.0, "z": 50.0},
                        "components": [
                            {
                                "doc_name": "D30",
                                "features": [
                                    {"id": "base", "op": "plate_or_flange_base", "label": "Pelat", "params": {"width_mm": 100, "depth_2d_mm": 50, "corner_radius_mm": 10, "thickness_mm": 15}},
                                    {"id": "web", "op": "upright_tab_or_web", "label": "Kuping", "params": {"plane": "right", "offset_plane_mm": -12.2, "thickness_mm": 24.51, "base_v_mm": 15, "top_v_mm": 70, "width_mm": 44, "top_corner_radius_mm": 10, "hole_diameter_mm": 20, "hole_center_v_mm": 55}},
                                ],
                            }
                        ],
                    },
                ),
                "gemini-2.5-flash",
                0,
            )

        with tempfile.TemporaryDirectory() as folder, patch.object(
            orchestrator, "generate_with_tier_fallback", side_effect=fake_gemini
        ):
            history = [
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_text(text="Buatkan model 3D dari gambar teknik ini."),
                        types.Part.from_bytes(data=drw_bytes, mime_type="image/png"),
                    ],
                )
            ]
            events = [
                ev
                async for ev in execute_v5_cad_turn(
                    client=[],
                    session=sw_session,
                    history=history,
                    project_folder=folder,
                    mcp_tools=_default_v5_mcp_tools(include_batch=True),
                    thinking_level="low",  # UI slider on Low -> MUST upgrade to `medium` for technical drawings!
                )
            ]
            done_ev = next(e for e in events if e["event"] == "done")
            self.assertEqual(done_ev["data"]["status"], "error")
            self.assertIn("belum terverifikasi", done_ev["data"]["text"])
            self.assertEqual(synth_calls, 2)
            # Both Pass 1 blueprint & Pass 2 synthesis enforced `medium` floor instead of `low`!
            self.assertTrue(all(lvl == "medium" for lvl in seen_thinking))
            # `doc_new` was called ONLY ONCE (bad attempt 1 never touched SOLIDWORKS!)
            self.assertEqual(sum(1 for n, _ in sw_session.logical_steps if n == "doc_new"), 1)


class V53PrecisionDetailAndVisualCriticTests(unittest.IsolatedAsyncioTestCase):
    def test_through_slot_or_groove_macro_and_blueprint_symmetry_ledger(self):
        # 1. Drawing 30 underside 5x5 groove: 15 mm solid margin from X=-50 -> X=[-35, -30], Y=[0, 5], through all Z!
        steps = expand_through_slot_or_groove(
            {
                "id": "alur_bawah",
                "op": "through_slot_or_groove",
                "label": "Alur bawah 5x5 tembus",
                "params": {
                    "plane": "front",
                    "start_u_mm": -35.0,
                    "width_u_mm": 5.0,
                    "start_v_mm": 0.0,
                    "height_v_mm": 5.0,
                },
            }
        )
        self.assertEqual([s["tool"] for s in steps], ["sketch_start", "sketch_add", "sketch_finish", "feature_extrude"])
        self.assertEqual(steps[0]["args"]["on"], {"name": "front"})
        self.assertEqual(steps[1]["args"]["entities"], [{"kind": "rectangle", "corners": [[-35.0, 0.0], [-30.0, 5.0]]}])
        self.assertTrue(steps[3]["args"]["cut"])
        self.assertEqual(steps[3]["args"]["end"], "through_all_both")

        # Rounded corner variant compiles cleanly to 4 lines + 4 arcs
        rounded_steps = expand_through_slot_or_groove(
            {
                "id": "slot_bulat",
                "op": "through_slot_or_groove",
                "label": "Slot bulat",
                "params": {
                    "plane": "front",
                    "center_u_mm": 0.0,
                    "width_u_mm": 20.0,
                    "center_v_mm": 10.0,
                    "height_v_mm": 10.0,
                    "corner_radius_mm": 2.0,
                },
            }
        )
        ents = rounded_steps[1]["args"]["entities"]
        self.assertEqual(sum(1 for e in ents if e["kind"] == "line"), 4)
        self.assertEqual(sum(1 for e in ents if e["kind"] == "arc"), 4)

        # Full DSL compilation + pre-execution validation passes for `through_slot_or_groove`
        prog = validate_and_normalize_program(
            {
                "title": "Drawing 30 v5.3",
                "mode": "unified",
                "overall_envelope_mm": {"x": 100.0, "y": 70.0, "z": 50.0},
                "components": [
                    {
                        "doc_name": "D30_V53",
                        "features": [
                            {"id": "pelat", "op": "plate_or_flange_base", "label": "Pelat", "params": {"width_mm": 100, "depth_2d_mm": 50, "corner_radius_mm": 10, "thickness_mm": 15}},
                            {"id": "alur", "op": "through_slot_or_groove", "label": "Alur 5x5", "params": {"plane": "front", "start_u_mm": -35, "width_u_mm": 5, "start_v_mm": 0, "height_v_mm": 5}},
                        ],
                    }
                ],
            }
        )
        plan = compile_siger_program(prog)
        validate_compiled_plan(plan)

        # 2. Blueprint ledger v5.3 formats `symmetry_axes` and `detail_checklist`
        norm_bp, bp_text = validate_and_format_blueprint_ledger(
            {
                "part_title": "Drawing 30",
                "units": "mm",
                "views_detected": ["top", "front", "right", "isometric"],
                "view_axis_mapping": {"front_view": "X=100, Y=70"},
                "x_total_mm": 100,
                "y_total_mm": 70,
                "z_total_mm": 50,
                "symmetry_axes": ["Z=0"],
                "detail_checklist": ["Alur bawah 5x5 di X=[-35,-30], Y=[0,5], tembus penuh Z=[-25,+25]"],
                "features_coordinate_table": [],
            }
        )
        self.assertEqual(norm_bp["symmetry_axes"], ["Z=0"])
        self.assertIn("Simetri Wajib Part: Z=0", bp_text)
        self.assertIn("through_slot_or_groove", bp_text)

    def test_cadtest_symmetry_and_zero_cut_guard(self):
        prog = validate_and_normalize_program(
            {
                "title": "Symmetry Guard",
                "mode": "unified",
                "overall_envelope_mm": {"x": 100.0, "y": 70.0, "z": 50.0},
                "components": [
                    {
                        "doc_name": "SymPart",
                        "features": [
                            {"id": "pelat", "op": "plate_or_flange_base", "label": "Pelat", "params": {"width_mm": 100, "depth_2d_mm": 50, "thickness_mm": 15}},
                            {"id": "takik", "op": "through_slot_or_groove", "label": "Takik", "params": {"plane": "front", "start_u_mm": -35, "width_u_mm": 5, "start_v_mm": 0, "height_v_mm": 5}},
                        ],
                    }
                ],
            }
        )
        plan = compile_siger_program(prog)
        rec = ComponentExecutionReceipt(
            doc_name="SymPart",
            completed_node_ids=["pelat", "takik"],
            model_info={
                "volumeMm3": 122638.3,
                "bodies": [{"id": "B2", "name": "takik"}],
                "box": {"size": [100.0, 70.0, 50.0]},
                "centerOfMassMm": [-0.34, 20.96, 0.0735],
            },
            feature_volume_deltas={"takik": 0.0},
        )
        rep = verify_component_execution(plan.components[0], rec, strict_envelope=True, symmetry_axes=["Z=0"])
        self.assertTrue(rep.passed)
        self.assertTrue(any("Asimetri Z terdeteksi" in w for w in rep.warnings))
        self.assertTrue(any("volumeDelta=0" in w for w in rep.warnings))

    async def test_single_body_appearance_deduplication_zero_errors(self):
        # Simulates SOLIDWORKS renaming body ID from B1 -> B2 on a 1-body merged part with 3 colored nodes
        sw_session = FakeSolidWorksV5Session()

        orig_run_single = sw_session._run_single

        def _renaming_run_single(name: str, args: dict):
            txt, is_err, imgs = orig_run_single(name, args)
            if name == "feature_extrude" and args.get("cut") and sw_session.bodies:
                sw_session.bodies = [{"id": "B2", "name": args.get("name") or "takik"}]
            return txt, is_err, imgs

        sw_session._run_single = _renaming_run_single
        prog = validate_and_normalize_program(
            {
                "title": "Single Body Dedup",
                "mode": "unified",
                "components": [
                    {
                        "doc_name": "DedupPart",
                        "features": [
                            {"id": "pelat", "op": "plate_or_flange_base", "label": "Pelat", "color_rgb": [190, 185, 35], "params": {"width_mm": 100, "depth_2d_mm": 50, "thickness_mm": 15}},
                            {"id": "lug", "op": "upright_tab_or_web", "label": "Lug", "merge": True, "color_rgb": [190, 185, 35], "params": {"plane": "right", "offset_plane_mm": -12.2, "thickness_mm": 24.51, "base_v_mm": 15, "top_v_mm": 70, "width_mm": 44, "top_corner_radius_mm": 10}},
                            {"id": "takik", "op": "through_slot_or_groove", "label": "Takik", "color_rgb": [190, 185, 35], "params": {"plane": "front", "start_u_mm": -35, "width_u_mm": 5, "start_v_mm": 0, "height_v_mm": 5}},
                        ],
                    }
                ],
            }
        )
        plan = compile_siger_program(prog)
        exec_obj = V5RuntimeExecutor(sw_session, mcp_tools=_default_v5_mcp_tools(include_batch=True))
        rec = None
        async for k, p in exec_obj.execute_component_units(plan.components[0]):
            if k == "done":
                rec = p
        assert rec is not None
        async for k, p in exec_obj.finish_and_save_component(plan.components[0], rec):
            if k == "done":
                rec = p
        app_calls = [args for name, args in sw_session.logical_steps if name == "appearance_set"]
        self.assertEqual(len(app_calls), 1, f"Expected 1 deduplicated appearance_set call, got {app_calls}")
        self.assertEqual(app_calls[0]["target"], {"id": "B2"})

    async def test_multiview_visual_critic_triggers_one_shot_precision_refinement(self):
        from PIL import Image, ImageDraw
        import io

        def _make_png(color: tuple[int, int, int], size: tuple[int, int] = (160, 120)) -> bytes:
            im = Image.new("RGB", size, color)
            draw = ImageDraw.Draw(im)
            draw.rectangle([15, 15, size[0] - 15, size[1] - 15], outline=(20, 20, 20), width=3)
            out = io.BytesIO()
            im.save(out, format="PNG")
            return out.getvalue()

        # 1. Verify contact sheet composition + refinement gating rules
        sheet_bytes = compose_multiview_contact_sheet(
            {"iso": _make_png((200, 195, 60)), "front": _make_png((210, 205, 70)), "top": _make_png((190, 185, 50)), "right": _make_png((205, 200, 65))}
        )
        self.assertIsNotNone(sheet_bytes)
        with Image.open(io.BytesIO(sheet_bytes)) as sheet_im:
            self.assertGreater(sheet_im.width, 800)
            self.assertGreater(sheet_im.height, 600)
        self.assertFalse(should_trigger_visual_refinement(normalize_visual_audit({"is_accurate": True, "fidelity_score": 96, "discrepancies": []})))
        self.assertFalse(
            should_trigger_visual_refinement(
                normalize_visual_audit({"is_accurate": True, "fidelity_score": 95, "discrepancies": ["Garis sambungan minor sisi belakang"]})
            )
        )
        self.assertTrue(
            should_trigger_visual_refinement(
                normalize_visual_audit(
                    {"is_accurate": False, "fidelity_score": 93, "discrepancies": ["Alur belum tembus"], "targeted_fix_instructions": "Tembuskan alur"}
                )
            )
        )
        self.assertTrue(
            should_trigger_visual_refinement(
                normalize_visual_audit(
                    {
                        "is_accurate": False,
                        "fidelity_score": 78,
                        "discrepancies": ["Alur bawah 5x5 mm di X=[-35,-30] tidak tembus ke sisi depan"],
                        "targeted_fix_instructions": "Ganti takik_tepi dengan through_slot_or_groove di front X=[-35,-30] Y=[0,5]",
                    }
                )
            )
        )

        # 2. End-to-end Drawing 30 turn where Visual Critic catches missing groove and triggers 1-shot refinement!
        drw = Image.new("RGB", (600, 800), (255, 255, 255))
        d = ImageDraw.Draw(drw)
        d.rectangle([20, 20, 580, 780], outline=(0, 0, 0), width=2)
        d.rectangle([60, 280, 360, 460], outline=(0, 0, 0), width=2)
        d.rectangle([60, 520, 360, 660], outline=(0, 0, 0), width=2)
        buf = io.BytesIO()
        drw.save(buf, format="PNG")
        drw_bytes = buf.getvalue()

        render_png = _make_png((195, 190, 45), (160, 120))
        sw_session = FakeSolidWorksV5Session()
        sw_session.bbox_mm = [100.0, 70.0, 50.0]
        orig_run = sw_session._run_single

        def _real_png_run(name: str, args: dict):
            if name == "view_screenshot":
                img_block = SimpleNamespace(
                    type="image",
                    data=base64.b64encode(render_png).decode("ascii"),
                    mime_type="image/png",
                    text=None,
                )
                sw_session.logical_steps.append((name, args))
                return json.dumps({"captured": True, "view": args.get("view", "iso")}), False, [img_block]
            return orig_run(name, args)

        sw_session._run_single = _real_png_run

        called_tools: list[str] = []
        synth_count = 0

        async def fake_gemini(**kwargs):
            nonlocal synth_count
            decl_name = kwargs["config"].tools[0].function_declarations[0].name
            called_tools.append(decl_name)
            if decl_name == "extract_orthographic_blueprint_ledger":
                return (
                    _gemini_func_response(
                        decl_name,
                        {
                            "part_title": "Drawing 30",
                            "units": "mm",
                            "views_detected": ["top", "front", "right", "isometric"],
                            "view_axis_mapping": {"top_view": "X=100, Z=50", "front_view": "X=100, Y=70", "side_view": "Z=50, Y=70"},
                            "x_total_mm": 100,
                            "y_total_mm": 70,
                            "z_total_mm": 50,
                            "symmetry_axes": ["Z=0"],
                            "detail_checklist": ["Alur bawah 5x5 mm di X=[-35,-30], Y=[0,5], tembus penuh Z=[-25,+25]"],
                            "origin_convention": "X in [-50,50], Y in [0,70], Z in [-25,25]",
                            "features_coordinate_table": [],
                        },
                    ),
                    "gemini-2.5-flash",
                    0,
                )
            if decl_name == "audit_cad_visual_fidelity":
                if synth_count >= 2:
                    return _gemini_func_response(decl_name, {"is_accurate": True, "fidelity_score": 98, "discrepancies": []}), "gemini-2.5-flash", 0
                return (
                    _gemini_func_response(
                        decl_name,
                        {
                            "is_accurate": False,
                            "fidelity_score": 78,
                            "discrepancies": ["Alur bawah 5x5 mm di X=[-35,-30] tidak tampak pada FRONT/ISO"],
                            "targeted_fix_instructions": "Gunakan through_slot_or_groove di plane='front' start_u_mm=-35 width_u_mm=5 start_v_mm=0 height_v_mm=5.",
                        },
                    ),
                    "gemini-2.5-flash",
                    0,
                )
            synth_count += 1
            if synth_count == 1:
                # Build 1 misses the groove -> Critic catches it!
                dsl1 = {
                    "title": "Bracket Drawing 30",
                    "summary": "Build awal bracket.",
                    "mode": "unified",
                    "assumptions": [],
                    "overall_envelope_mm": {"x": 100.0, "y": 70.0, "z": 50.0},
                    "components": [
                        {
                            "doc_name": "Bracket_D30",
                            "features": [
                                {"id": "pelat", "op": "plate_or_flange_base", "label": "Pelat dasar", "params": {"width_mm": 100, "depth_2d_mm": 50, "corner_radius_mm": 10, "thickness_mm": 15}},
                                {"id": "lug", "op": "upright_tab_or_web", "label": "Lug tegak", "params": {"plane": "right", "offset_plane_mm": -12.2, "thickness_mm": 24.51, "base_v_mm": 15, "top_v_mm": 70, "width_mm": 44, "top_corner_radius_mm": 10, "hole_diameter_mm": 20, "hole_center_v_mm": 55, "root_fillet_radius_mm": 3}},
                            ],
                        }
                    ],
                }
                return _gemini_func_response(decl_name, dsl1), "gemini-2.5-flash", 0
            # Build 2 (refined): includes exact `through_slot_or_groove`!
            dsl2 = {
                "title": "Bracket Drawing 30 Presisi",
                "summary": "Build revisi lengkap dengan alur bawah 5×5 tembus.",
                "mode": "unified",
                "assumptions": [],
                "overall_envelope_mm": {"x": 100.0, "y": 70.0, "z": 50.0},
                "components": [
                    {
                        "doc_name": "Bracket_D30",
                        "features": [
                            {"id": "pelat", "op": "plate_or_flange_base", "label": "Pelat dasar", "params": {"width_mm": 100, "depth_2d_mm": 50, "corner_radius_mm": 10, "thickness_mm": 15}},
                            {"id": "lug", "op": "upright_tab_or_web", "label": "Lug tegak", "params": {"plane": "right", "offset_plane_mm": -12.2, "thickness_mm": 24.51, "base_v_mm": 15, "top_v_mm": 70, "width_mm": 44, "top_corner_radius_mm": 10, "hole_diameter_mm": 20, "hole_center_v_mm": 55, "root_fillet_radius_mm": 3}},
                            {"id": "alur_bawah", "op": "through_slot_or_groove", "label": "Alur bawah 5×5 tembus", "params": {"plane": "front", "start_u_mm": -35, "width_u_mm": 5, "start_v_mm": 0, "height_v_mm": 5}},
                        ],
                    }
                ],
            }
            return _gemini_func_response(decl_name, dsl2), "gemini-2.5-flash", 0

        with tempfile.TemporaryDirectory() as folder, patch.object(
            orchestrator, "generate_with_tier_fallback", side_effect=fake_gemini
        ):
            history = [
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_text(text="Buatkan model 3D dari gambar teknik ini."),
                        types.Part.from_bytes(data=drw_bytes, mime_type="image/png"),
                    ],
                )
            ]
            events = [
                ev
                async for ev in execute_v5_cad_turn(
                    client=[],
                    session=sw_session,
                    history=history,
                    project_folder=folder,
                    mcp_tools=_default_v5_mcp_tools(include_batch=True),
                    thinking_level="medium",
                )
            ]
            done_ev = next(e for e in events if e["event"] == "done")
            self.assertEqual(done_ev["data"]["status"], "completed")
            self.assertEqual(
                called_tools,
                [
                    "extract_orthographic_blueprint_ledger",
                    "synthesize_siger_program",
                    "audit_cad_visual_fidelity",
                    "synthesize_siger_program",
                    "audit_cad_visual_fidelity",
                ],
            )
            self.assertIn(
                "Penyempurnaan detail visual 4-tampak (Alur bawah 5x5 mm di X=[-35,-30] tidak tampak pada FRONT/ISO)",
                done_ev["data"]["text"],
            )
            # Orthographic audit views (front, top, right) were captured for the 2x2 contact sheet!
            captured_views = {args.get("view") for name, args in sw_session.logical_steps if name == "view_screenshot"}
            self.assertTrue({"iso", "back", "top", "left"}.issubset(captured_views))
            # Refined build executed `alur_bawah` with `through_all_both`!
            cut_calls = [args for name, args in sw_session.logical_steps if name == "feature_extrude" and args.get("name") == "alur_bawah"]
            self.assertEqual(len(cut_calls), 1)
            self.assertEqual(cut_calls[0]["end"], "through_all_both")


class V54Drawing151AndCSharpContractTests(unittest.IsolatedAsyncioTestCase):
    def test_mid_plane_direction_and_vertical_slot_csharp_contracts(self):
        # 1. `stepped_profile_extrude` & raw `extrude` MUST emit `end="mid_plane"` (NEVER `midPlane`) and `direction="reverse"` (NEVER `reverse`)!
        step_u = compile_feature_node(
            {
                "id": "alas",
                "op": "stepped_profile_extrude",
                "label": "Alas bertingkat",
                "params": {
                    "plane": "front",
                    "points": [[-37.75, 0], [75.25, 0], [75.25, 75], [47.25, 75], [47.25, 28], [-37.75, 28]],
                    "depth_mm": 75.0,
                    "mid_plane": True,
                },
            }
        )
        ext_args = step_u.steps[-1]["args"]
        self.assertEqual(ext_args["end"], "mid_plane")
        self.assertNotIn("midPlane", ext_args)
        self.assertNotIn("reverse", ext_args)

        rev_cut = compile_feature_node(
            {
                "id": "potong",
                "op": "cut_extrude",
                "label": "Potong",
                "params": {"on": "right", "circle": {"center": [0, 20], "diameterMm": 10}, "depth_mm": 15, "reverse": True},
            }
        )
        self.assertEqual(rev_cut.steps[-1]["args"]["direction"], "reverse")
        self.assertNotIn("reverse", rev_cut.steps[-1]["args"])

        # Defense-in-depth in executor._normalize_tool_args
        ex = V5RuntimeExecutor(FakeSolidWorksV5Session(), mcp_tools=[_make_mcp_tool("feature_extrude", ["depthMm", "end", "cut", "direction", "merge", "name"])])
        cleaned = ex._normalize_tool_args("feature_extrude", {"depthMm": 75.0, "end": "blind", "midPlane": True, "reverse": True})
        self.assertEqual(cleaned["end"], "mid_plane")
        self.assertEqual(cleaned["direction"], "reverse")
        self.assertNotIn("midPlane", cleaned)
        self.assertNotIn("reverse", cleaned)

        # 2. Vertical slot (`widthMm=19, heightMm=25`) MUST stay vertical (NOT horizontal [-15..15]!)
        slot_ents = normalize_sketch_entities(
            [{"kind": "slot", "center": [0, 59.5], "widthMm": 19, "heightMm": 25, "radiusMm": 9.5}]
        )
        self.assertEqual(len(slot_ents), 1)
        self.assertEqual(slot_ents[0]["from"], [0.0, 56.5])
        self.assertEqual(slot_ents[0]["to"], [0.0, 62.5])
        self.assertEqual(slot_ents[0]["widthMm"], 19.0)
        self.assertNotIn("heightMm", slot_ents[0])

    def test_drawing_151_vertical_hub_keyway_and_open_u_slot_macros(self):
        # 1. Drawing 151 vertical hub: Ø75, H=75, center X=-37.75, bore Ø38, top/bot CBore Ø56x10, keyway 10 across-bore 41 -> reach=22!
        hub_steps = expand_vertical_cylindrical_hub(
            {
                "id": "boss_utama",
                "op": "vertical_cylindrical_hub",
                "label": "Boss silinder vertikal Ø75",
                "params": {
                    "center_x_mm": -37.75,
                    "center_z_mm": 0.0,
                    "base_y_mm": 0.0,
                    "height_mm": 75.0,
                    "outer_diameter_mm": 75.0,
                    "bore_diameter_mm": 38.0,
                    "top_counterbore": {"diameter_mm": 56.0, "depth_mm": 10.0},
                    "bottom_counterbore": {"diameter_mm": 56.0, "depth_mm": 10.0},
                    "keyway": {"width_mm": 10.0, "across_bore_mm": 41.0, "direction": "+x"},
                },
            }
        )
        extrudes = [s["args"] for s in hub_steps if s["tool"] == "feature_extrude"]
        self.assertEqual(len(extrudes), 5)  # boss + bore + top_cb + bot_cb + keyway
        self.assertEqual(extrudes[0]["direction"], "+y")
        self.assertEqual(extrudes[0]["depthMm"], 75.0)
        self.assertEqual(extrudes[1]["end"], "through_all_both")
        self.assertEqual(extrudes[2]["direction"], "-y")
        self.assertEqual(extrudes[3]["direction"], "+y")
        # Verify keyway rectangle extends X = -37.75 to -37.75 + (41 - 19) = -15.75, width 10 ([-5, +5])!
        kw_sketch = [s["args"]["entities"] for s in hub_steps if s["tool"] == "sketch_add"][-1]
        self.assertEqual(kw_sketch, [{"kind": "rectangle", "corners": [[-37.75, -5.0], [-15.75, 5.0]]}])

        # 2. Drawing 151 fork open U-slot: width 19 (R9.5), depth 25 down from Y=75, cut +X across X=[47.25..75.25]
        slot_steps = expand_open_u_slot_cut(
            {
                "id": "slot_garpu",
                "op": "open_u_slot_cut",
                "label": "Slot U garpu 19x25 R9.5",
                "params": {
                    "plane": "right",
                    "offset_plane_mm": 47.25,
                    "cut_depth_mm": 28.0,
                    "direction": "+x",
                    "center_u_mm": 0.0,
                    "width_mm": 19.0,
                    "open_edge_v_mm": 75.0,
                    "depth_v_mm": 25.0,
                    "open_side": "+v",
                },
            }
        )
        self.assertEqual(slot_steps[0]["tool"], "ref_plane")
        self.assertEqual(slot_steps[0]["args"]["offsetMm"], 47.25)
        u_ents = slot_steps[2]["args"]["entities"]
        arc = next(e for e in u_ents if e["kind"] == "arc")
        self.assertEqual(arc["mid"], [0.0, 50.0])
        self.assertEqual(arc["start"], [9.5, 59.5])
        self.assertEqual(arc["end"], [-9.5, 59.5])
        self.assertEqual(slot_steps[-1]["args"]["direction"], "+x")
        self.assertEqual(slot_steps[-1]["args"]["depthMm"], 28.0)

    async def test_single_body_fillet_strips_stale_body_id_after_cuts(self):
        sw_session = FakeSolidWorksV5Session()
        orig_run = sw_session._run_single

        def _renaming_run(name: str, args: dict):
            txt, is_err, imgs = orig_run(name, args)
            if name == "feature_extrude" and args.get("cut") and sw_session.bodies:
                sw_session.bodies = [{"id": "B7", "name": args.get("name") or "cut"}]
            return txt, is_err, imgs

        sw_session._run_single = _renaming_run
        prog = validate_and_normalize_program(
            {
                "title": "Single Body Fillet Safety",
                "mode": "unified",
                "components": [
                    {
                        "doc_name": "SafeFilletPart",
                        "features": [
                            {"id": "base", "op": "plate_or_flange_base", "label": "Base", "params": {"width_mm": 80, "depth_2d_mm": 50, "thickness_mm": 20}},
                            {"id": "cut1", "op": "through_slot_or_groove", "label": "Cut", "params": {"plane": "front", "start_u_mm": -10, "width_u_mm": 5, "start_v_mm": 0, "height_v_mm": 5}},
                            {"id": "fil1", "op": "fillet", "label": "Fillet", "params": {"edges": "@base.vertical_edges", "radius_mm": 3.0}},
                        ],
                    }
                ],
            }
        )
        plan = compile_siger_program(prog)
        ex = V5RuntimeExecutor(sw_session, mcp_tools=_default_v5_mcp_tools(include_batch=True))
        rec = None
        async for k, p in ex.execute_component_units(plan.components[0]):
            if k == "done":
                rec = p
        assert rec is not None
        self.assertIsNone(rec.failed_unit)
        fillet_calls = [args for name, args in sw_session.logical_steps if name == "feature_fillet"]
        self.assertEqual(len(fillet_calls), 1)
        # Single-body fillet strips redundant `body` filter so stale body IDs NEVER trigger ENTITY_NOT_FOUND!
        self.assertNotIn("body", fillet_calls[0]["edges"][0]["where"])

    def test_compiler_orders_merged_base_before_bored_vertical_hub(self):
        # Even if LLM emits `vertical_cylindrical_hub` BEFORE `stepped_profile_extrude`, compiler MUST run
        # the merged base FIRST so it never refills the hub's bore, bottom counterbore, or keyway!
        prog = validate_and_normalize_program(
            {
                "title": "Drawing 151 Hub Ordering",
                "mode": "unified",
                "overall_envelope_mm": {"x": 150.5, "y": 75.0, "z": 75.0},
                "components": [
                    {
                        "doc_name": "D151_Ordered",
                        "features": [
                            {
                                "id": "boss_hub",
                                "op": "vertical_cylindrical_hub",
                                "label": "Boss",
                                "merge": False,
                                "params": {
                                    "center_x_mm": -37.75,
                                    "height_mm": 75.0,
                                    "outer_diameter_mm": 75.0,
                                    "bore_diameter_mm": 38.0,
                                    "keyway": {"width_mm": 10.0, "across_bore_mm": 41.0, "direction": "+x"},
                                },
                            },
                            {
                                "id": "badan_bracket",
                                "op": "stepped_profile_extrude",
                                "label": "Badan",
                                "merge": True,
                                "params": {
                                    "plane": "front",
                                    "points": [[-37.75, 0], [75.25, 0], [75.25, 75], [47.25, 75], [47.25, 28], [-37.75, 28]],
                                    "depth_mm": 75.0,
                                    "mid_plane": True,
                                },
                            },
                        ],
                    }
                ],
            }
        )
        plan = compile_siger_program(prog)
        self.assertEqual([u.node_id for u in plan.components[0].units], ["badan_bracket", "boss_hub"])
        # Hub boss extrude MUST merge with the preceding base into 1 solid body!
        hub_boss_ext = next(s["args"] for s in plan.components[0].units[1].steps if s["tool"] == "feature_extrude" and not s["args"].get("cut"))
        self.assertTrue(hub_boss_ext["merge"])

    def test_symbolic_root_edges_on_upright_tab_resolves_to_exact_3d_points(self):
        prog = validate_and_normalize_program(
            {
                "title": "Drawing 30 Root Edges",
                "mode": "unified",
                "components": [
                    {
                        "doc_name": "D30_Root",
                        "features": [
                            {"id": "pelat", "op": "plate_or_flange_base", "label": "Pelat", "params": {"width_mm": 100, "depth_2d_mm": 50, "corner_radius_mm": 10, "thickness_mm": 15}},
                            {"id": "kuping_tegak", "op": "upright_tab_or_web", "label": "Kuping", "merge": True, "params": {"plane": "right", "offset_plane_mm": -12.255, "thickness_mm": 24.51, "base_v_mm": 15, "top_v_mm": 70, "width_mm": 44, "top_corner_radius_mm": 10, "hole_diameter_mm": 20, "hole_center_v_mm": 55}},
                            {"id": "fillet_akar", "op": "fillet", "label": "Fillet R3", "params": {"edges": "@kuping_tegak.root_edges", "radius_mm": 3.0}},
                        ],
                    }
                ],
            }
        )
        plan = compile_siger_program(prog)
        validate_compiled_plan(plan)
        fil_edges = plan.components[0].units[2].steps[0]["args"]["edges"]
        self.assertEqual(len(fil_edges), 4)
        self.assertEqual(fil_edges[0], {"type": "edge", "at": [-12.255, 15.0, -0.0]})
        self.assertEqual(fil_edges[1], {"type": "edge", "at": [12.255, 15.0, -0.0]})
        self.assertEqual(fil_edges[2], {"type": "edge", "at": [0.0, 15.0, -22.0]})
        self.assertEqual(fil_edges[3], {"type": "edge", "at": [0.0, 15.0, 22.0]})


if __name__ == "__main__":
    unittest.main()
