"""State-based tool gating (FSM), feature-plan validation, micro-loop and repeat-failure guardrail."""
import json
import unittest
from types import SimpleNamespace

import orchestrator as agent
from cad_state import (ASSEMBLY_IDLE, IN_SKETCH, NO_DOC, PART_IDLE, CadSessionState, builtin_names_for_state,
                       filter_tools_for_state, tool_category)
from feature_plan import FeaturePlanExecutor, validate_feature_plan
from test_orchestrator_optimizations import FakeClient, FakeSession, function_call, response_with_calls

# The full cad-engine catalog (SolidWorksMcp.Server/Tools/*.cs, 166 tools).
CATALOG = (
    "dialog_list dialog_respond sw_connect sw_help sw_status doc_activate doc_cleanup doc_close doc_dependencies doc_list "
    "doc_new doc_open doc_pack doc_rebuild doc_save doc_undo doc_units_set body_list edge_list face_list feature_list "
    "model_check model_compare model_cost model_cut_list model_info model_mass model_measure model_review model_section "
    "vertex_list view_screenshot view_set sketch_add sketch_chamfer sketch_construction_set sketch_convert sketch_delete "
    "sketch_dimension_add sketch_edit sketch_extend sketch_fillet sketch_finish sketch_import sketch_info sketch_mirror "
    "sketch_offset sketch_pattern sketch_relation_add sketch_start sketch_trim dimension_list dimension_set "
    "dimension_tolerance_set feature_chamfer feature_deform feature_delete feature_draft feature_extrude feature_fillet "
    "feature_helix feature_hole feature_info feature_loft feature_mirror feature_pattern_circular feature_pattern_curve "
    "feature_pattern_fill feature_pattern_linear feature_recognize feature_rename feature_revolve feature_rib "
    "feature_rollback feature_shell feature_split_line feature_suppress_set feature_sweep feature_thread "
    "feature_thread_cosmetic mold_split ref_axis ref_coordsys ref_curve ref_plane ref_point body_combine body_delete "
    "body_move body_save body_split face_edit part_derive surface_extrude surface_fill surface_knit surface_offset "
    "surface_planar surface_revolve surface_thicken surface_trim sheetmetal_base_flange sheetmetal_bend "
    "sheetmetal_edge_flange sheetmetal_export_flat sheetmetal_flatten sheetmetal_hem sheetmetal_miter_flange "
    "weldment_finish weldment_member asm_bom asm_component_list asm_component_move asm_component_set asm_explode "
    "asm_fastener asm_insert asm_interference asm_mate_add asm_mate_list asm_part_new asm_pattern asm_replace "
    "asm_structure hardware_part drw_annotation_add drw_bom_add drw_center_marks drw_dimension_add drw_dimensions_auto "
    "drw_info drw_note_add drw_sheet_add drw_sheet_setup drw_table_add drw_view_add drw_view_detail drw_view_edit "
    "drw_view_projected drw_view_section drw_views_standard model_export model_export_all appearance_set config_activate "
    "config_add config_delete config_list config_rename config_table equation_delete equation_list equation_set "
    "material_add material_list material_set prop_delete prop_list prop_set sim_delete sim_list sim_plot sim_run "
    "sim_static vba_run batch_execute_atomic"
).split()

SKETCH_2D = {"sketch_add", "sketch_dimension_add", "sketch_relation_add", "sketch_trim", "sketch_offset", "sketch_fillet"}
FEATURES_3D = {"feature_extrude", "feature_revolve", "feature_sweep", "feature_loft", "feature_fillet", "feature_chamfer"}


def catalog_tools():
    return [SimpleNamespace(name=name, description="", input_schema={"type": "object"}) for name in CATALOG]


def state(doc_type=None, in_sketch=False, observed=True):
    return CadSessionState(active_doc="Part1" if doc_type else None, doc_type=doc_type, in_sketch=in_sketch,
                           active_sketch="Sketch1" if in_sketch else None, observed=observed)


def names(tools):
    return {tool.name for tool in tools}


def plate_plan(**overrides):
    plan = {"assumptions": ["Tebal 10 mm."], "features": [
        {"step": 1, "id": "Base", "component": "Plate", "operation": "extrude", "parent": None,
         "reference": {"kind": "plane", "name": "top"}, "dimensions": {"widthMm": 100, "heightMm": 60, "depthMm": 10},
         "description": "Pelat dasar persegi"},
        {"step": 2, "id": "Bore", "component": "Plate", "operation": "cut_extrude", "parent": "Base",
         "reference": {"kind": "face", "name": "top face"}, "dimensions": {"diameterMm": 20},
         "description": "Lubang tembus di tengah"},
        {"step": 3, "id": "Round", "component": "Plate", "operation": "fillet", "parent": "Base",
         "reference": {"kind": "edge", "name": "vertical edges"}, "dimensions": {"radiusMm": 5},
         "description": "Fillet 4 tepi vertikal"},
    ]}
    plan.update(overrides)
    return plan


class CatalogGatingTests(unittest.TestCase):
    def test_catalog_is_complete_and_every_tool_is_classified(self):
        self.assertEqual(len(CATALOG), 166)
        self.assertEqual([name for name in CATALOG if tool_category(name) == "unknown"], [])

    def test_no_state_ever_exposes_the_whole_catalog(self):
        tools = catalog_tools()
        for doc_type, sketch in [(None, False), ("part", False), ("part", True), ("assembly", False), ("drawing", False)]:
            with self.subTest(doc_type=doc_type, sketch=sketch):
                exposed = names(filter_tools_for_state(tools, state(doc_type, sketch)))
                self.assertLess(len(exposed), len(CATALOG))
                self.assertNotIn("vba_run", exposed)

    def test_no_doc_only_offers_document_creation_and_opening(self):
        exposed = names(filter_tools_for_state(catalog_tools(), state()))
        self.assertTrue({"doc_new", "doc_open", "doc_activate", "doc_list"} <= exposed)
        self.assertFalse(any(name.startswith(("sketch_", "feature_", "asm_", "drw_")) for name in exposed))
        self.assertNotIn("doc_save", exposed)

    def test_part_idle_hides_2d_entities_assembly_and_drawing(self):
        exposed = names(filter_tools_for_state(catalog_tools(), state("part")))
        self.assertTrue({"sketch_start", "feature_extrude", "feature_fillet", "feature_chamfer", "feature_thread",
                         "feature_pattern_linear", "feature_pattern_circular", "model_info", "doc_save"} <= exposed)
        self.assertFalse(SKETCH_2D & exposed)
        self.assertNotIn("sketch_finish", exposed)
        self.assertFalse(any(name.startswith(("asm_", "drw_")) for name in exposed))

    def test_in_sketch_only_offers_2d_entities_constraints_and_finish(self):
        exposed = names(filter_tools_for_state(catalog_tools(), state("part", True)))
        self.assertTrue(SKETCH_2D | {"sketch_finish"} <= exposed)
        self.assertFalse(FEATURES_3D & exposed)
        self.assertFalse({"doc_save", "doc_new", "model_info", "sketch_start"} & exposed)
        self.assertTrue(all(name.startswith("sketch_") or name in {"dialog_list", "dialog_respond", "sw_status"}
                            for name in exposed))

    def test_assembly_idle_offers_components_mates_explode_bom_inspection_and_save(self):
        exposed = names(filter_tools_for_state(catalog_tools(), state("assembly")))
        self.assertTrue({"asm_insert", "asm_mate_add", "asm_explode", "asm_bom", "asm_interference", "model_info",
                         "doc_save"} <= exposed)
        self.assertFalse(FEATURES_3D & exposed)
        self.assertFalse(any(name.startswith(("sketch_", "drw_")) for name in exposed))

    def test_builtins_follow_state(self):
        self.assertIn("sketch_rounded_polyline", builtin_names_for_state(state("part", True)))
        self.assertNotIn("sketch_rounded_polyline", builtin_names_for_state(state("part")))
        self.assertIn("submit_feature_plan", builtin_names_for_state(state()))
        self.assertNotIn("submit_feature_plan", builtin_names_for_state(state("assembly")))
        self.assertIn("assembly_motion_preview", builtin_names_for_state(state("assembly")))


class TransitionTests(unittest.TestCase):
    def test_document_and_sketch_lifecycle(self):
        cad = CadSessionState(observed=True)
        self.assertEqual(cad.phase, NO_DOC)
        cad.apply("doc_new", {"name": "Plate"}, {"document": {"title": "Plate", "type": "part"}})
        self.assertEqual((cad.phase, cad.active_doc), (PART_IDLE, "Plate"))
        cad.apply("sketch_start", {"on": {"name": "top"}}, {"sketch": "Sketch1"})
        self.assertEqual((cad.phase, cad.active_sketch), (IN_SKETCH, "Sketch1"))
        cad.apply("sketch_finish", {}, {"sketch": "Sketch1"})
        self.assertEqual(cad.phase, PART_IDLE)
        cad.apply("feature_extrude", {"name": "Base", "depthMm": 10}, {"feature": {"name": "Base"}})
        self.assertEqual(cad.summary()["last_feature"], "Base")
        cad.apply("feature_fillet", {"radiusMm": 99}, None, is_error=True)
        self.assertEqual(cad.last_feature, "Base")
        cad.apply("doc_new", {"name": "Asm", "type": "assembly"}, None)
        self.assertEqual(cad.phase, ASSEMBLY_IDLE)
        cad.apply("doc_close", {}, None)
        self.assertEqual(cad.phase, NO_DOC)

    def test_doc_list_and_activation_reflect_existing_documents(self):
        cad = CadSessionState()
        cad.apply("doc_list", {}, {"active": "Gear", "documents": [{"title": "Gear", "type": "part"}]})
        self.assertEqual((cad.phase, cad.active_doc), (PART_IDLE, "Gear"))
        cad.apply("doc_activate", {"doc": "Box.SLDASM"}, {})
        self.assertEqual(cad.phase, ASSEMBLY_IDLE)
        # cad-engine tools act on the target document even if another window is in front.
        cad.apply("doc_list", {}, {"active": "Foreign", "target": "Gearbox", "documents": [
            {"title": "Foreign", "type": "part", "active": True}, {"title": "Gearbox", "type": "assembly", "target": True}]})
        self.assertEqual((cad.phase, cad.active_doc), (ASSEMBLY_IDLE, "Gearbox"))
        cad.apply("doc_list", {}, {"documents": []})
        self.assertEqual(cad.phase, NO_DOC)
        self.assertIn("doc_new", cad.rejection("feature_extrude"))

    def test_unobserved_session_offers_no_doc_tools_but_does_not_reject_on_assumption(self):
        cad = CadSessionState()
        self.assertEqual(cad.phase, NO_DOC)
        self.assertNotIn("feature_fillet", names(filter_tools_for_state(catalog_tools(), cad)))
        self.assertIsNone(cad.rejection("feature_fillet"))
        self.assertIsNotNone(cad.rejection("sketch_add"))
        self.assertIsNotNone(cad.rejection("vba_run"))
        cad.apply("asm_mate_add", {"doc": "Gearbox"}, {"doc": "Gearbox"})
        self.assertEqual((cad.phase, cad.active_doc), (ASSEMBLY_IDLE, "Gearbox"))
        self.assertIsNotNone(cad.rejection("feature_extrude"))

    def test_rejections_name_the_required_next_action(self):
        self.assertIn("doc_new", state().rejection("sketch_start"))
        self.assertIn("sketch_finish", state("part", True).rejection("feature_extrude"))
        self.assertIn("sketch_finish", state("part", True).rejection("doc_save"))
        self.assertIn("sketch_start", state("part").rejection("sketch_add"))
        self.assertIn("assembly", state("part").rejection("asm_insert"))
        self.assertIsNone(state("part").rejection("feature_fillet"))

    def test_batch_simulation_rejects_out_of_order_steps_before_side_effects(self):
        chain = [{"tool": "doc_new", "args": {"name": "P"}}, {"tool": "sketch_start", "args": {"on": {"name": "top"}}},
                 {"tool": "sketch_add", "args": {}}, {"tool": "sketch_finish", "args": {}},
                 {"tool": "feature_extrude", "args": {"depthMm": 5}}, {"tool": "doc_rebuild", "args": {}}]
        self.assertIsNone(state().simulate_batch(chain))
        no_finish = chain[:3] + chain[4:]
        self.assertIn("Langkah 4", state().simulate_batch(no_finish))
        self.assertIn("sketch_start", state("part").simulate_batch([{"tool": "sketch_add", "args": {}}]))
        self.assertIsNotNone(state("part").simulate_batch([{"tool": "asm_insert", "args": {}}]))


class FeaturePlanTests(unittest.TestCase):
    def test_valid_plan_is_normalized_in_order(self):
        plan = validate_feature_plan(plate_plan())
        self.assertEqual([f["id"] for f in plan["features"]], ["Base", "Bore", "Round"])

    def test_invalid_structure_and_dimension_logic_are_rejected(self):
        cases = {
            "fitur dasar": lambda p: p["features"][0].update(operation="fillet", reference={"kind": "edge", "name": "e"},
                                                            dimensions={"radiusMm": 1}),
            "harus dibuat lebih dahulu": lambda p: p["features"][1].update(parent="Missing"),
            "tidak muat": lambda p: p["features"][2]["dimensions"].update(radiusMm=10),
            "lebih besar": lambda p: p["features"][1]["dimensions"].update(diameterMm=150),
            "depthMm": lambda p: p["features"][0]["dimensions"].pop("depthMm"),
            "meningkat": lambda p: p["features"][1].update(step=1),
            "memerlukan parent": lambda p: p["features"][2].update(parent=None),
            "harus mengacu": lambda p: p["features"][2]["reference"].update(kind="plane"),
            "angka finite": lambda p: p["features"][0]["dimensions"].update(depthMm="10 mm"),
        }
        for expected, mutate in cases.items():
            with self.subTest(expected=expected):
                plan = plate_plan()
                mutate(plan)
                with self.assertRaisesRegex(ValueError, expected):
                    validate_feature_plan(plan)

    def test_components_must_be_completed_in_sequence(self):
        plan = plate_plan()
        plan["features"].insert(1, {"step": 2, "id": "PinBase", "component": "Pin", "operation": "revolve", "parent": None,
                                    "reference": {"kind": "plane", "name": "front"}, "dimensions": {"diameterMm": 8},
                                    "description": "Pin"})
        for index, feature in enumerate(plan["features"], 1):
            feature["step"] = index
        with self.assertRaisesRegex(ValueError, "berurutan"):
            validate_feature_plan(plan)

    def test_existing_features_allow_revisions_without_a_new_base(self):
        plan = {"assumptions": [], "existing_features": ["Boss-Extrude1"], "features": [
            {"step": 1, "id": "Edge", "component": "Plate", "operation": "chamfer", "parent": "Boss-Extrude1",
             "reference": {"kind": "edge", "name": "top edges"}, "dimensions": {"distanceMm": 1}, "description": "Chamfer"}]}
        self.assertEqual(validate_feature_plan(plan)["features"][0]["parent"], "Boss-Extrude1")

    def test_executor_enforces_order_dimensions_and_one_step_per_cycle(self):
        executor = FeaturePlanExecutor()
        executor.accept(plate_plan())
        executor.begin_cycle(0)
        self.assertIn("feature_extrude", executor.check("feature_fillet", {"radiusMm": 5}))
        self.assertIn("target rencana", executor.check("feature_extrude", {"depthMm": 12}))
        self.assertIsNone(executor.check("feature_extrude", {"depthMm": 10}))
        self.assertEqual(executor.record("feature_extrude", {"depthMm": 10}, True)["id"], "Base")
        self.assertIn("Micro-loop", executor.check("feature_extrude", {"cut": True}))
        self.assertIn("Micro-loop", executor.check_sketch_start())
        executor.begin_cycle(1)
        self.assertIn("cut=true", executor.check("feature_extrude", {}))
        self.assertIsNone(executor.check("feature_extrude", {"cut": True, "end": "through_all"}))
        self.assertIn("2 tool fitur", executor.batch_issue([{"tool": "feature_extrude", "args": {"cut": True}},
                                                             {"tool": "feature_fillet", "args": {"radiusMm": 5}}]))
        self.assertIn("Bore", executor.pending_issue())


def tool_names_in_call(client, index):
    config = client.calls[index][1]
    return {d.name for tool in config.tools or [] for d in tool.function_declarations or []}


def function_responses(history, name):
    return [part.function_response.response for content in history for part in content.parts or []
            if getattr(part, "function_response", None) and part.function_response.name == name]


class SketchSession(FakeSession):
    async def call_tool(self, name, arguments=None):
        result = await super().call_tool(name, arguments)
        if name == "sketch_start" and name != self.fail_on:
            result.content = [SimpleNamespace(type="text", text=json.dumps({"doc": self.document["title"], "sketch": "Sketch1",
                                                                            "frame": {"normal": [0, 1, 0]}}))]
        return result


class ExecuteTurnGatingTests(unittest.IsolatedAsyncioTestCase):
    async def run_turn(self, responses, session=None, **options):
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0
        client = FakeClient(responses)
        session = session or SketchSession()
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Buat pelat 100x60x10 mm.")])]
        from unittest.mock import patch
        with patch.object(agent, "generate_with_tier_fallback", offline):
            events = [event async for event in agent.execute_cad_turn(
                client=client, session=session, gemini_tools=[], history=history, mcp_tools=catalog_tools(),
                autonomous_design=True, **options)]
        return client, session, history, events

    async def test_tools_sent_to_llm_follow_state_each_iteration(self):
        client, session, _, _ = await self.run_turn([
            response_with_calls(function_call("doc_new", {"name": "Plate"})),
            response_with_calls(function_call("sketch_start", {"on": {"name": "top"}})),
            response_with_calls(function_call("sketch_finish", {})),
        ], max_iterations=4)
        first, second, third, fourth = (tool_names_in_call(client, i) for i in range(4))
        for exposed in (first, second, third, fourth):
            self.assertLess(len(exposed), len(CATALOG))
        self.assertIn("doc_new", first)
        self.assertFalse(any(name.startswith(("sketch_", "feature_", "asm_", "drw_")) for name in first))
        self.assertIn("sketch_start", second)
        self.assertFalse(SKETCH_2D & second)
        self.assertTrue(SKETCH_2D | {"sketch_finish", "sketch_rounded_polyline"} <= third)
        self.assertFalse(FEATURES_3D & third or "doc_save" in third)
        self.assertIn("feature_extrude", fourth)

    async def test_forbidden_calls_are_rejected_before_reaching_solidworks(self):
        client, session, history, _ = await self.run_turn([
            response_with_calls(function_call("sketch_add", {"entities": []})),
            response_with_calls(function_call("doc_new", {"name": "Plate"}), function_call("sketch_start", {"on": {"name": "top"}})),
            response_with_calls(function_call("feature_extrude", {"depthMm": 10})),
            response_with_calls(function_call("doc_save", {})),
            response_with_calls(function_call("asm_insert", {"path": "x.sldprt"})),
        ], max_iterations=5)
        called = [name for name, _ in session.calls]
        self.assertNotIn("sketch_add", called)
        self.assertNotIn("feature_extrude", called)
        self.assertNotIn("doc_save", called)
        self.assertNotIn("asm_insert", called)
        rejected = function_responses(history, "sketch_add")[0]
        self.assertTrue(rejected["is_error"])
        self.assertEqual(rejected["rejected_by"], "state_precheck")
        self.assertEqual(rejected["cad_state"]["phase"], NO_DOC)
        in_sketch = function_responses(history, "feature_extrude")[0]
        self.assertIn("sketch_finish", in_sketch["result"])
        self.assertEqual(in_sketch["cad_state"]["phase"], IN_SKETCH)
        self.assertEqual(in_sketch["cad_state"]["active_sketch"], "Sketch1")

    async def test_every_tool_result_carries_a_state_summary(self):
        _, _, history, _ = await self.run_turn([
            response_with_calls(function_call("doc_new", {"name": "Plate"})),
        ], max_iterations=1)
        summary = function_responses(history, "doc_new")[0]["cad_state"]
        self.assertEqual(set(summary) >= {"active_doc", "doc_type", "in_sketch", "active_sketch", "last_feature"}, True)
        self.assertEqual((summary["active_doc"], summary["doc_type"], summary["in_sketch"]), ("Plate", "part", False))

    async def test_planner_is_required_and_execution_is_one_step_per_cycle(self):
        step1 = [{"tool": "doc_new", "args": {"name": "Plate"}}, {"tool": "sketch_start", "args": {"on": {"name": "top"}}},
                 {"tool": "sketch_add", "args": {"entities": [{"kind": "rectangle", "center": [0, 0], "widthMm": 100, "heightMm": 60}]}},
                 {"tool": "sketch_finish", "args": {}}, {"tool": "feature_extrude", "args": {"depthMm": 10}}]
        client, session, history, _ = await self.run_turn([
            response_with_calls(function_call("cad_batch_execute", {"steps": step1})),
            response_with_calls(function_call("submit_feature_plan", plate_plan()),
                                function_call("cad_batch_execute", {"steps": step1}),
                                function_call("feature_fillet", {"radiusMm": 5})),
        ], max_iterations=2, require_feature_plan=True)
        first_tools = tool_names_in_call(client, 0)
        self.assertIn("submit_feature_plan", first_tools)
        self.assertNotIn("sketch_start", first_tools)
        calls = [name for name, _ in session.calls]
        self.assertEqual(calls.count("doc_new"), 1, calls)
        self.assertEqual(calls.count("feature_extrude"), 1)
        self.assertNotIn("feature_fillet", calls)
        blocked = function_responses(history, "cad_batch_execute")[0]
        self.assertIn("submit_feature_plan", blocked["error"])
        self.assertEqual(function_responses(history, "submit_feature_plan")[0]["total_steps"], 3)
        fillet = function_responses(history, "feature_fillet")[0]
        self.assertTrue(fillet["is_error"])
        self.assertIn("Micro-loop", fillet["result"])
        self.assertEqual(fillet["cad_state"]["feature_plan"]["done"], 1)

    async def test_invalid_plan_is_rejected_before_any_geometry(self):
        bad = plate_plan()
        bad["features"][2]["dimensions"]["radiusMm"] = 40
        _, session, history, _ = await self.run_turn([
            response_with_calls(function_call("submit_feature_plan", bad)),
        ], max_iterations=1, require_feature_plan=True)
        self.assertEqual(session.calls, [])
        self.assertIn("Rencana fitur ditolak", function_responses(history, "submit_feature_plan")[0]["error"])

    async def test_batch_with_several_features_is_rejected_without_side_effects(self):
        steps = [{"tool": "doc_new", "args": {"name": "Plate"}}, {"tool": "feature_extrude", "args": {"depthMm": 10}},
                 {"tool": "feature_fillet", "args": {"radiusMm": 5}}]
        _, session, history, _ = await self.run_turn([
            response_with_calls(function_call("submit_feature_plan", plate_plan()),
                                function_call("cad_batch_execute", {"steps": steps})),
        ], max_iterations=1, require_feature_plan=True)
        self.assertEqual(session.calls, [])
        self.assertIn("Micro-loop", function_responses(history, "cad_batch_execute")[0]["error"])

    async def test_repeated_identical_failure_stops_blind_retry_and_rolls_back(self):
        session = SketchSession(fail_on="feature_extrude")
        extrude = function_call("feature_extrude", {"name": "Base", "depthMm": 10})
        _, session, history, events = await self.run_turn([
            response_with_calls(function_call("doc_new", {"name": "Plate"})),
            response_with_calls(extrude), response_with_calls(extrude), response_with_calls(extrude),
        ], session=session, max_iterations=4)
        calls = [name for name, _ in session.calls]
        self.assertEqual(calls.count("feature_extrude"), 2)
        self.assertIn("doc_rebuild", calls[calls.index("feature_extrude"):])
        second, third = function_responses(history, "feature_extrude")[1:3]
        self.assertIn("GUARDRAIL", second["error"])
        self.assertTrue(second["guardrail"]["instruction"])
        self.assertEqual(third["rejected_by"], "repeat_guardrail")
        self.assertTrue(any("GUARDRAIL" in str(e["data"].get("text", "")) for e in events if e["event"] == "status"))

    async def test_repeated_failure_inside_sketch_closes_and_removes_broken_sketch(self):
        session = SketchSession(fail_on="sketch_add")
        bad = function_call("sketch_add", {"entities": [{"kind": "polyline", "points": [[0, 0]]}]})
        _, session, history, _ = await self.run_turn([
            response_with_calls(function_call("doc_new", {"name": "Plate"}), function_call("sketch_start", {"on": {"name": "top"}})),
            response_with_calls(bad), response_with_calls(bad),
        ], session=session, max_iterations=3)
        calls = [name for name, _ in session.calls]
        self.assertIn("sketch_finish", calls)
        self.assertIn("doc_cleanup", calls)
        guard = function_responses(history, "sketch_add")[1]
        self.assertEqual(guard["cad_state"]["in_sketch"], False)
        self.assertIn("sketch aktif ditutup", guard["guardrail"]["rollback"])

    def test_blueprint_seeding_aligns_cad_names_and_allows_paired_mirror_and_fix_steps(self):
        bp = {
            "part_name": "Bracket",
            "assumptions": ["Tebal web 10 mm."],
            "paired_layouts": [{"axis": "x", "outside_mm": 96, "clear_gap_mm": 64, "feature_names": ["Lower_Lug_Bosses"]}],
            "feature_sequence": [
                {"step": 1, "cad_name": "Main_Profile_Extrude", "component": "Bracket", "axis": "z",
                 "operation_type": "extrude", "feature": "Profil utama", "key_dimensions": {"depthMm": 10}},
                {"step": 2, "cad_name": "Lower_Lug_Bosses", "component": "Bracket", "axis": "x",
                 "operation_type": "extrude", "feature": "Lug bawah", "key_dimensions": {"localThicknessMm": 16, "diameterMm": 38}},
                {"step": 3, "cad_name": "Lower_Lug_Bores", "component": "Bracket", "axis": "x",
                 "operation_type": "hole", "feature": "Bore tembus", "key_dimensions": {"diameterMm": 20}},
            ],
        }
        executor = FeaturePlanExecutor()
        seeded = executor.seed_from_blueprint(bp)
        self.assertTrue(seeded["seeded_from_blueprint"])
        self.assertEqual([f["id"] for f in seeded["features"]], ["Main_Profile_Extrude", "Lower_Lug_Bosses", "Lower_Lug_Bores"])

        executor.begin_cycle(0)
        self.assertIsNone(executor.check("feature_extrude", {"name": "Main_Profile_Extrude", "depthMm": 10}))
        executor.record("feature_extrude", {"name": "Main_Profile_Extrude", "depthMm": 10}, True)

        executor.begin_cycle(1)
        self.assertIsNone(executor.check("feature_extrude", {"name": "Lower_Lug_Bosses", "depthMm": 16}))
        executor.record("feature_extrude", {"name": "Lower_Lug_Bosses", "depthMm": 16}, True)
        # Mirroring the paired lug on the next cycle does NOT block or skip Lower_Lug_Bores
        executor.begin_cycle(2)
        self.assertIsNone(executor.check("feature_mirror", {"mirrorPlane": "right"}))
        self.assertIsNone(executor.record("feature_mirror", {"mirrorPlane": "right"}, True))
        self.assertEqual(executor.active["id"], "Lower_Lug_Bores")
        # Fix_*_AxisY correction is also allowed
        self.assertIsNone(executor.check("feature_extrude", {"name": "Fix_Tab_AxisY", "depthMm": 5}))


if __name__ == "__main__":
    unittest.main()
