import copy
import asyncio
import io
import json
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
import orchestrator as agent
from technical_drawing import (READING_VERSION, source_fingerprint, validate_reading,
                               verified_blueprint, compact_reference_messages, reading_questions)
from test_orchestrator_optimizations import FakeClient, FakeSession, function_call, response_with_calls


def crank_report():
    def row(ident, feature, value, text, kind="length", basis="explicit", refs=None, op="none", view="front"):
        return {"id": ident, "component": "Crank", "feature": feature, "source_view": view,
                "source_text": text, "value_mm": value, "kind": kind, "basis": basis,
                "depends_on": refs or [], "operation": op}
    dimensions = [row("D1", "Main hub OD", 120, "Ø120", "diameter"),
                  row("D2", "Centre spacing", 150, "150"),
                  row("D3", "Pin boss OD", 80, "Ø80", "diameter"),
                  row("D4", "Main hub radius", 60, "D1/2", "radius", "derived", ["D1"], "half"),
                  row("D5", "Pin boss radius", 40, "D3/2", "radius", "derived", ["D3"], "half"),
                  row("D6", "Overall height", 250, "R1 + spacing + R2", basis="derived", refs=["D4", "D2", "D5"], op="sum"),
                  row("D7", "Main hub axial depth", 85, "85", view="section X-X"),
                  row("D8", "Web depth", 25, "25", view="section X-X")]
    blueprint = {"part_name": "Crank", "units": "mm", "views_detected": ["front", "section X-X"],
                 "overall_dimensions_mm": {"length": 120, "width": 250, "height": 85},
                 "origin_strategy": "Origin at bore centre, +Y toward pin centre", "assumptions": [],
                 "component_dimensions_mm": [{"component": "Crank", "length": 120, "width": 250, "height": 85,
                                              "dimension_ids": {"length": "D1", "width": "D6", "height": "D7"}}],
                 "feature_sequence": [{"step": 1, "feature": "Stepped crank: hub 85, web 25; bore cut last", "component": "Crank",
                                       "geometry_ids": ["G_outline", "G_hub", "G_web"],
                                       "key_dimensions": {"depthMm": 85, "webDepthMm": 25, "diameterMm": 120,
                                                          "bossDiameterMm": 80, "spacingMm": 150, "heightMm": 250},
                                       "dimension_bindings": {"depthMm": "D7", "webDepthMm": "D8", "diameterMm": "D1",
                                                              "bossDiameterMm": "D3", "spacingMm": "D2", "heightMm": "D6"}}]}
    geometry = [
        {"id": "G_outline", "kind": "profile", "dimension_refs": {"diameter": "D1", "outer_diameter": "D3", "spacing": "D2", "length": "D6"}},
        {"id": "G_hub", "kind": "hub", "dimension_refs": {"diameter": "D1", "length": "D7"}},
        {"id": "G_web", "kind": "web", "dimension_refs": {"thickness": "D8", "length": "D2"}},
    ]
    for feature in geometry:
        feature.update(component="Crank", operation="add", axis="z", source_views=["front", "section X-X"],
                       description="Crank with circular hubs and tapered web", parent=None, quantity=1)
    return {"summary": "Crank with two orthographic views", "components": [{"name": "Crank", "quantity": 1}],
            "image_kind": "technical_drawing", "drawing_reading": {
                "source_units": "mm", "views": ["front", "section X-X"], "dimensions": dimensions,
                "geometry_features": geometry, "critical_unknowns": [], "blueprint": blueprint}}


def image_part(raw=None):
    if raw is None:
        data = io.BytesIO()
        Image.new("RGB", (16, 16), (240, 240, 240)).save(data, format="PNG")
        raw = data.getvalue()
    return agent.types.Part.from_bytes(data=raw, mime_type="image/png")


class TechnicalDrawingValidationTests(unittest.TestCase):
    def test_section_hub_depth_cannot_be_replaced_by_web_thickness(self):
        report = crank_report()
        dims = report["drawing_reading"]["blueprint"]["component_dimensions_mm"][0]
        dims["component"] = "Crank.SLDPRT"
        self.assertEqual(validate_reading(report["drawing_reading"], report["components"])["status"], "awaiting_review")
        dims["height"] = 25
        with self.assertRaisesRegex(ValueError, "Envelope"):
            validate_reading(report["drawing_reading"], report["components"])

    def test_derived_overall_height_includes_both_end_radii(self):
        report = crank_report()
        self.assertEqual(validate_reading(report["drawing_reading"], report["components"])["status"], "awaiting_review")
        report["drawing_reading"]["dimensions"][5]["value_mm"] = 150
        with self.assertRaisesRegex(ValueError, "rantai dimensi"):
            validate_reading(report["drawing_reading"], report["components"])

    def test_explicit_number_must_match_transcribed_source(self):
        report = crank_report()
        report["drawing_reading"]["dimensions"][6]["value_mm"] = 25
        with self.assertRaisesRegex(ValueError, "source_text"):
            validate_reading(report["drawing_reading"], report["components"])

    def test_radius_is_not_an_explicit_diameter(self):
        report = crank_report()
        report["drawing_reading"]["dimensions"][0]["source_text"] = "R120"
        with self.assertRaisesRegex(ValueError, "radius R"):
            validate_reading(report["drawing_reading"], report["components"])

    def test_inch_conversion_and_metric_thread_pitch_remain_distinct(self):
        report = crank_report()
        reading = report["drawing_reading"]
        reading.update(source_units="inch", critical_unknowns=["Some dimensions still unknown"], blueprint=None)
        reading["dimensions"] = [dict(reading["dimensions"][0], source_text="1.5", value_mm=38.1),
                                  dict(reading["dimensions"][1], kind="thread_pitch", source_text="M30x2", value_mm=2)]
        self.assertEqual(validate_reading(reading, report["components"])["status"], "needs_clarification")

    def test_conflicting_views_and_circular_dimension_chains_are_rejected(self):
        for circular in (False, True):
            report = crank_report()
            if circular:
                report["drawing_reading"]["dimensions"][3]["depends_on"] = ["D4"]
            else:
                duplicate = dict(report["drawing_reading"]["dimensions"][6], id="D9", value_mm=25, source_text="25", source_view="front")
                report["drawing_reading"]["dimensions"].append(duplicate)
            with self.assertRaises(ValueError):
                validate_reading(report["drawing_reading"], report["components"])

    def test_only_reviewed_spec_for_identical_image_can_be_reused(self):
        self.assertIsNone(verified_blueprint(None, "image-key"))
        self.assertIsNone(verified_blueprint({"drawing_reading": "invalid"}, "image-key"))
        report = crank_report()
        part = image_part()
        report["drawing_source"] = source_fingerprint([part])
        reading = validate_reading(report["drawing_reading"], report["components"])
        report["drawing_reading"] = dict(reading, version=READING_VERSION, status="verified")
        self.assertIsNotNone(verified_blueprint(report, source_fingerprint([part])))
        self.assertIsNone(verified_blueprint(report, source_fingerprint([image_part(b"different")])))
        report["drawing_reading"]["version"] = 0
        self.assertIsNone(verified_blueprint(report, source_fingerprint([part])))

    def test_compaction_keeps_screenshots_and_removes_only_verified_reference(self):
        messages = [{"role": "user", "content": [{"type": "text", "text": "Make this"},
                     {"type": "image_url", "image_url": {"url": "data:reference"}},
                     {"type": "image_url", "image_url": {"url": "data:screenshot"}}]}]
        result = compact_reference_messages(messages, {"data:reference"})
        self.assertEqual(len(messages[0]["content"]), 3, "do not mutate first request/audit context")
        self.assertEqual([b["image_url"]["url"] for b in result[0]["content"] if b["type"] == "image_url"], ["data:screenshot"])

    def test_fit_tolerance_number_is_not_a_bore_diameter(self):
        report = crank_report()
        report["drawing_reading"]["dimensions"][0].update(source_text="Ø120H7", value_mm=7)
        with self.assertRaisesRegex(ValueError, "source_text"):
            validate_reading(report["drawing_reading"], report["components"])

    def test_fractional_inch_is_converted_without_pixel_estimates(self):
        report = crank_report()
        reading = report["drawing_reading"]
        reading.update(source_units="inch", critical_unknowns=["Other detail unknown"], blueprint=None)
        reading["dimensions"] = [dict(reading["dimensions"][6], source_text='1 1/2"', value_mm=38.1)]
        self.assertEqual(validate_reading(reading, report["components"])["status"], "needs_clarification")

    def test_fractional_inch_diameter_and_nominal_tolerance_are_not_confused(self):
        report = crank_report()
        reading = report["drawing_reading"]
        reading.update(source_units="inch", critical_unknowns=["Other detail unknown"], blueprint=None)
        reading["dimensions"] = [dict(reading["dimensions"][0], source_text='Ø1/2"', value_mm=12.7)]
        self.assertEqual(validate_reading(reading, report["components"])["status"], "needs_clarification")
        reading["source_units"] = "mm"
        reading["dimensions"][0].update(source_text="Ø120±0.2", value_mm=0.2)
        with self.assertRaises(ValueError):
            validate_reading(reading, report["components"])

    def test_questions_do_not_drop_the_fourth_unresolved_detail(self):
        question = reading_questions({"critical_unknowns": ["Hub?", "Pin?", "Nut?", "Washer?"]})
        self.assertEqual(len(question["questions"]), 3)
        self.assertIn("Washer?", question["questions"][-1]["question"])

    def test_reference_compaction_reduces_repeated_request_bytes(self):
        reference = "data:image/png;base64," + "A" * 100000
        messages = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": reference}}]}]
        compacted = compact_reference_messages(messages, {reference})
        self.assertLess(len(json.dumps(compacted)), len(json.dumps(messages)) / 100)


class TechnicalDrawingFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def offline_generate(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0
        self.enterContext(patch.object(agent, "generate_with_tier_fallback", offline_generate))

    def history(self):
        return [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Buat dari gambar teknik"), image_part()])]

    async def read(self, report, review=None):
        responses = [response_with_calls(function_call("analyze_model_components", report))]
        if review is not None:
            responses.append(response_with_calls(function_call("review_technical_drawing", review)))
        client = FakeClient(responses)
        events = [event async for event in agent.analyze_design_components(client=client, history=self.history())]
        return events[-1]["data"], client.calls

    async def test_one_transcription_and_one_review_without_cad_tools(self):
        analysis, calls = await self.read(crank_report(), {"match": True, "critical_issues": []})
        self.assertEqual(len(calls), 2)
        self.assertEqual(analysis["drawing_reading"]["status"], "verified")
        for _, config, _ in calls:
            names = [d.name for tool in config.tools for d in tool.function_declarations]
            self.assertTrue(all(name in {"analyze_model_components", "review_technical_drawing"} for name in names))

    async def test_misplaced_blueprint_does_not_need_an_extra_vision_call(self):
        report = crank_report()
        report["blueprint"] = report["drawing_reading"].pop("blueprint")
        analysis, calls = await self.read(report, {"match": True, "critical_issues": []})
        self.assertEqual(len(calls), 2)
        self.assertEqual(analysis["drawing_reading"]["status"], "verified")
        report["blueprint"]["feature_sequence"][0]["key_dimensions"]["depthMm"] = 25
        with self.assertRaises(RuntimeError):
            await self.read(report, {"match": True, "critical_issues": []})

    async def test_unreadable_critical_dimension_asks_before_any_cad(self):
        report = crank_report()
        report["drawing_reading"].update(critical_unknowns=["Berapa tebal hub pada potongan X-X?"], blueprint=None)
        client = FakeClient([response_with_calls(function_call("analyze_model_components", report))])
        session = FakeSession()
        events = [event async for event in agent.execute_cad_turn(client=client, session=session, gemini_tools=[],
                    history=self.history(), require_component_analysis=True)]
        self.assertEqual(session.calls, [])
        self.assertEqual(len(client.calls), 1, "no redundant review or CAD planning for unknown dimensions")
        self.assertEqual(events[-1]["data"]["status"], "waiting_user_clarification")
        self.assertIn("tebal hub", next(e["data"] for e in events if e["event"] == "clarification")["questions"][0]["question"])

    async def test_failed_source_review_never_reaches_cad(self):
        client = FakeClient([response_with_calls(function_call("analyze_model_components", crank_report())),
                             response_with_calls(function_call("review_technical_drawing", {"match": False, "critical_issues": ["Hub harus 85, bukan 25 mm."]})),
                             response_with_calls(function_call("repair_technical_drawing_plan", {"additional_dimensions": [], **{key: crank_report()["drawing_reading"][key] for key in ("geometry_features", "blueprint", "critical_unknowns")}})),
                             response_with_calls(function_call("review_technical_drawing", {"match": False, "critical_issues": ["Hub harus 85, bukan 25 mm."]}))])
        session = FakeSession()
        events = [e async for e in agent.execute_cad_turn(client=client, session=session, gemini_tools=[],
                    history=self.history(), require_component_analysis=True)]
        self.assertFalse(session.calls)
        self.assertEqual(events[-1]["data"]["status"], "waiting_user_clarification")

    async def test_openai_read_and_review_are_both_vision_calls_without_cad_tools(self):
        requests = []
        async def complete(**kwargs):
            requests.append(kwargs)
            name = kwargs["openai_tools"][0]["function"]["name"]
            report = crank_report() if name == "analyze_model_components" else {"match": True, "critical_issues": []}
            call = SimpleNamespace(function=SimpleNamespace(name=name, arguments=json.dumps(report)))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[call]))]), "offline", 0
        with patch.object(agent, "generate_openai_completion", complete):
            events = [e async for e in agent.analyze_design_components(client=[], history=self.history(), provider="ninerouter")]
        self.assertEqual(events[-1]["data"]["drawing_reading"]["status"], "verified")
        self.assertEqual(len(requests), 2)
        self.assertTrue(all(agent._openai_messages_have_images(request["messages"]) for request in requests))
        self.assertTrue(all(len(request["openai_tools"]) == 1 for request in requests))

    async def test_invalid_transcription_has_bounded_retry_and_no_cad(self):
        report = crank_report()
        report["drawing_reading"]["dimensions"][6]["value_mm"] = 25
        client = FakeClient([response_with_calls(function_call("analyze_model_components", copy.deepcopy(report))) for _ in range(2)])
        session = FakeSession()
        events = [e async for e in agent.execute_cad_turn(client=client, session=session, gemini_tools=[], history=self.history(), require_component_analysis=True)]
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(session.calls, [])
        self.assertEqual(events[-1]["data"]["status"], "error")

    async def test_existing_project_file_is_rejected_before_spec_is_locked(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "Crank.SLDPRT"
            target.write_bytes(b"existing-user-part")
            client = FakeClient([response_with_calls(function_call("analyze_model_components", crank_report())) for _ in range(2)])
            with self.assertRaises(RuntimeError):
                _ = [e async for e in agent.analyze_design_components(client=client, history=self.history(), project_folder=directory)]
            self.assertEqual(target.read_bytes(), b"existing-user-part")
            self.assertEqual(len(client.calls), 2)
            self.assertTrue(any("Crank.SLDPRT" in str(part.text) for content in client.calls[0][2] for part in content.parts or []))

    async def test_stop_cancels_preflight_without_starting_cad(self):
        stop = asyncio.Event()
        class WaitingClient:
            def __init__(self):
                self.aio = SimpleNamespace(models=self)
            async def generate_content(self, **kwargs):
                await asyncio.Event().wait()
        session = FakeSession()
        async def consume():
            return [e async for e in agent.execute_cad_turn(client=WaitingClient(), session=session, gemini_tools=[],
                    history=self.history(), require_component_analysis=True, stop_event=stop)]
        task = asyncio.create_task(consume())
        await asyncio.sleep(0.03)
        stop.set()
        events = await asyncio.wait_for(task, timeout=2)
        self.assertEqual(session.calls, [])
        self.assertEqual(events[-1]["data"]["status"], "stopped")

    async def test_verified_reading_is_seeded_and_reference_not_resent_each_iteration(self):
        analysis, _ = await self.read(crank_report(), {"match": True, "critical_issues": []})
        class CrankSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                result = await super().call_tool(name, arguments)
                if name == "model_info":
                    result.content = [SimpleNamespace(type="text", text=json.dumps({"doc": "Crank", "bodyCount": 1, "box": {"size": [120, 250, 85]}}))]
                if name == "view_screenshot":
                    import base64
                    result.content = [SimpleNamespace(type="image", data=base64.b64encode(image_part().inline_data.data).decode(), mime_type="image/png")]
                return result
        calls = [function_call("doc_new", {"name": "Crank"}), function_call("feature_extrude", {"depthMm": 85}),
                 function_call("doc_rebuild", {}), function_call("model_info", {}), function_call("view_screenshot", {}),
                 function_call("update_task_plan", {"tasks": [{"id": "one", "title": "Model and verify", "status": "done"}]})]
        client = FakeClient([response_with_calls(*calls), SimpleNamespace(candidates=[], function_calls=[], text="Selesai.")])
        critic = []
        async def review(**kwargs):
            critic.append(kwargs["messages"])
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"match":true,"critical_issues":[],"fix_instruction":""}'))]), "mock", 0
        with patch.object(agent, "generate_openai_completion", review), patch.object(agent, "format_image_silhouette_prompt", side_effect=AssertionError("Photo silhouette must not read drawing lines")):
            events = [e async for e in agent.execute_cad_turn(client=client, session=CrankSession(), gemini_tools=[],
                        history=self.history(), component_analysis=analysis, require_component_analysis=True)]
        self.assertEqual(next(e["data"]["status"] for e in events if e["event"] == "done"), "completed")
        self.assertEqual(len(client.calls), 2, "reuse accepted reading; do not spend a CAD iteration reading it again")
        self.assertTrue(any(part.inline_data for content in client.calls[0][2] if content.role == "user" for part in content.parts or []))
        self.assertFalse(any(part.inline_data for content in client.calls[1][2] if content.role == "user" for part in content.parts or []))
        self.assertTrue(critic and agent._openai_messages_have_images(critic[0]), "final critic still receives original reference")

    async def test_verified_dimensions_cannot_be_changed_to_fit_wrong_geometry(self):
        analysis, _ = await self.read(crank_report(), {"match": True, "critical_issues": []})
        wrong = copy.deepcopy(analysis["drawing_reading"]["blueprint"])
        wrong["overall_dimensions_mm"]["height"] = 25
        client = FakeClient([response_with_calls(function_call("register_blueprint_analysis", wrong)),
                             SimpleNamespace(candidates=[], function_calls=[], text="Selesai.")])
        session = FakeSession()
        events = [e async for e in agent.execute_cad_turn(client=client, session=session, gemini_tools=[],
                    history=self.history(), component_analysis=analysis, require_component_analysis=True, max_iterations=3)]
        self.assertFalse(session.has_geometry)
        self.assertEqual(sum(e["event"] == "blueprint_analysis" for e in events), 1)

    async def test_unified_choice_checks_the_combined_part_not_separate_part_documents(self):
        report = crank_report()
        report["components"].append({"name": "Pin", "quantity": 1})
        reading = report["drawing_reading"]
        for ident, feature in (("D9", "Pin diameter"), ("D10", "Pin length")):
            reading["dimensions"].append(dict(reading["dimensions"][0], id=ident, component="Pin", feature=feature,
                                              source_text="10", value_mm=10, kind="diameter" if ident == "D9" else "length"))
        reading["blueprint"]["component_dimensions_mm"].append({"component": "Pin", "length": 10, "width": 10, "height": 10,
                                                                  "dimension_ids": {"length": "D9", "width": "D9", "height": "D10"}})
        reading["geometry_features"].append(dict(reading["geometry_features"][1], id="G_pin", component="Pin",
                                                   dimension_refs={"diameter": "D9", "length": "D10"}))
        reading["blueprint"]["feature_sequence"].append({"step": 2, "feature": "Pin", "component": "Pin",
            "geometry_ids": ["G_pin"], "key_dimensions": {"diameterMm": 10, "depthMm": 10},
            "dimension_bindings": {"diameterMm": "D9", "depthMm": "D10"}})
        for index, component in enumerate(("Crank", "Pin"), 3):
            refs = {}
            for role, kind, value in (("diameter", "diameter", 6), ("pitch", "thread_pitch", 1), ("length", "length", 10)):
                ident = f"T{index}_{role}"
                reading["dimensions"].append(dict(reading["dimensions"][0], id=ident, component=component,
                    feature=f"Thread {role}", source_text=str(value), value_mm=value, kind=kind))
                refs[role] = ident
            geometry_id = f"G_thread{index}"
            reading["geometry_features"].append(dict(reading["geometry_features"][0], id=geometry_id,
                component=component, kind="thread", operation="cut", dimension_refs=refs))
            reading["blueprint"]["feature_sequence"].append({"step": index, "feature": f"Ulir {component}",
                "component": component, "geometry_ids": [geometry_id],
                "key_dimensions": {"diameterMm": 6, "pitchMm": 1, "lengthMm": 10},
                "dimension_bindings": {"diameterMm": refs["diameter"], "pitchMm": refs["pitch"], "lengthMm": refs["length"]},
                "thread": {"size": "M6x1", "depthMm": 10}})
        analysis, _ = await self.read(report, {"match": True, "critical_issues": []})
        class CombinedSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                result = await super().call_tool(name, arguments)
                if name == "model_info":
                    result.content = [SimpleNamespace(type="text", text=json.dumps({"doc": "Crank", "bodyCount": 1, "box": {"size": [120, 250, 85]}}))]
                if name == "view_screenshot":
                    import base64
                    result.content = [SimpleNamespace(type="image", data=base64.b64encode(image_part().inline_data.data).decode(), mime_type="image/png")]
                return result
        client = FakeClient([response_with_calls(
            function_call("doc_new", {"name": "Crank"}), function_call("feature_extrude", {"depthMm": 85}),
            function_call("feature_thread", {"edge": {"id": "E1"}, "size": "M6x1", "depthMm": 10}),
            function_call("feature_thread", {"edge": {"id": "E2"}, "size": "M6x1", "depthMm": 10}),
            function_call("doc_rebuild", {}), function_call("model_info", {}), function_call("view_screenshot", {}),
            function_call("update_task_plan", {"tasks": [{"id": "combined", "title": "Gabungkan dan verifikasi", "status": "done"}]})),
            SimpleNamespace(candidates=[], function_calls=[], text="Selesai.")])
        async def critic(**kwargs):
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"match":true,"critical_issues":[],"fix_instruction":""}'))]), "offline", 0
        with patch.object(agent, "generate_openai_completion", critic):
            events = [e async for e in agent.execute_cad_turn(client=client, session=CombinedSession(), gemini_tools=[],
                        history=self.history(), component_analysis=analysis, require_component_analysis=True, assembly_mode="unified")]
        self.assertEqual(next(e["data"]["status"] for e in events if e["event"] == "done"), "completed")


if __name__ == "__main__":
    unittest.main()
