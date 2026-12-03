import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import ExitStack
try:
    import httpx
except ImportError:
    import httpx2 as httpx
import server
import asyncio
import base64
import io
import json
from types import SimpleNamespace
from PIL import Image
from assembly_motion import render_motion

import orchestrator as agent
from assembly_workflow import requests_multiple_components, normalize_component_analysis
from storage import ProjectStorage
from test_orchestrator_optimizations import (
    FakeClient, FakeSession, function_call, response_with_calls, make_tool,
)


class AssemblyWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def test_mate_entity_arguments_remove_explanatory_metadata(self):
        from arg_normalizer import _clean_strict_mcp_args
        args = _clean_strict_mcp_args({"a": {"component": "Base-1", "where": {
            "surface": "cylinder", "reason": "Select cylindrical hole",
        }}, "b": {"component": "Pin-1", "at": [0, 10, 2.5]}}, tool_name="asm_mate_add")
        self.assertEqual(args["a"], {"component": "Base-1", "where": {"surface": "cylinder"}})
        self.assertEqual(args["b"]["component"], "Pin-1")

    async def test_openai_analysis_passes_image_and_exposes_only_analysis_tool(self):
        captured = {}
        async def complete(**kwargs):
            captured.update(kwargs)
            report = {"summary": "Dua komponen", "components": [{"name": "Body", "quantity": 1}, {"name": "Lid", "quantity": 1}], "image_kind": "photo", "drawing_reading": None}
            call = SimpleNamespace(function=SimpleNamespace(name="analyze_model_components", arguments=json.dumps(report)))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[call]))]), "test", 0
        data = io.BytesIO()
        Image.new("RGB", (8, 8)).save(data, format="PNG")
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="seperti gambar"),
                    agent.types.Part.from_bytes(data=data.getvalue(), mime_type="image/png")])]
        with patch.object(agent, "generate_openai_completion", complete):
            events = [e async for e in agent.analyze_design_components(client=[], history=history, provider="ninerouter")]
        self.assertEqual(events[-1]["data"]["component_count"], 2)
        self.assertEqual([t["function"]["name"] for t in captured["openai_tools"]], ["analyze_model_components"])
        self.assertTrue(any(block.get("type") == "image_url" for m in captured["messages"]
                            if isinstance(m.get("content"), list) for block in m["content"]))

    async def test_no_cannot_save_unmerged_multibody_model(self):
        class MultibodySession(FakeSession):
            async def call_tool(self, name, arguments=None):
                result = await super().call_tool(name, arguments)
                if name == "model_info":
                    result.content = [SimpleNamespace(type="text", text=json.dumps({"bodies": [{"type": "solid"}, {"type": "solid"}]}))]
                return result
        session, _ = await self.run_turn([
            function_call("doc_new", {"name": "Combined"}),
            function_call("feature_extrude", {"depthMm": 10}),
            function_call("model_info", {}),
            function_call("doc_save", {"mode": "as", "path": "Combined.SLDPRT"}),
        ], mode="unified", session_override=MultibodySession())
        self.assertNotIn("doc_save", [n for n, _ in session.calls])

    async def test_image_is_analyzed_before_cad_without_any_assembly_keyword(self):
        session, events = await self.run_turn(prompt="buat seperti gambar", image=True,
            require_component_analysis=True, analysis_calls=[function_call("analyze_model_components", {
                "image_kind": "photo", "drawing_reading": None,
                "summary": "Badan dan tutup terlihat pada gambar", "components": [
                    {"name": "Badan", "quantity": 1}, {"name": "Tutup", "quantity": 1}],
            })])
        self.assertEqual(session.calls, [])
        report = next(e["data"] for e in events if e["event"] == "component_analysis")
        self.assertEqual(report["component_count"], 2)
        choice = next(e["data"] for e in events if e["event"] == "clarification")
        self.assertIn("2 komponen", choice["intro"])
        self.assertEqual([o["label"] for o in choice["questions"][0]["options"]], ["Ya", "Tidak"])

    async def test_single_component_analysis_continues_without_assembly_question(self):
        session, events = await self.run_turn([function_call("doc_new", {"name": "Bracket"})],
            require_component_analysis=True, analysis_calls=[function_call("analyze_model_components", {
                "summary": "Satu bracket dengan beberapa fitur", "components": [{"name": "Bracket", "quantity": 1}],
            })])
        self.assertIn("doc_new", [n for n, _ in session.calls])
        self.assertFalse(any(e["event"] == "clarification" for e in events))

    async def test_invalid_analysis_never_reaches_cad(self):
        session, events = await self.run_turn([function_call("doc_new", {"name": "Bypass"})],
            require_component_analysis=True, analysis_calls=[function_call("doc_new", {"name": "Bypass"})])
        self.assertEqual(session.calls, [])
        self.assertEqual(events[-1]["data"]["status"], "error")

    async def test_no_uses_one_document_and_forces_feature_merge(self):
        session, _ = await self.run_turn([
            function_call("doc_new", {"name": "Combined"}),
            function_call("feature_extrude", {"depthMm": 10, "merge": False}),
            function_call("doc_new", {"name": "SecondPart"}),
        ], mode="unified")
        self.assertEqual(len([n for n, _ in session.calls if n == "doc_new"]), 1)
        feature = next(args for name, args in session.calls if name == "feature_extrude")
        self.assertTrue(feature["merge"])

    async def test_assembly_document_waits_until_all_parts_are_verified_and_saved(self):
        report = normalize_component_analysis({"components": [{"name": "Base", "quantity": 1}, {"name": "Pin", "quantity": 1}]})
        class VerifiedSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                result = await super().call_tool(name, arguments)
                if name in {"model_info", "doc_rebuild"}:
                    data = {"bodyCount": 1} if name == "model_info" else {"errors": []}
                    result.content = [SimpleNamespace(type="text", text=json.dumps(data))]
                return result
        calls = [function_call("doc_new", {"type": "assembly", "name": "TooEarly"})]
        for name in ("Base", "Pin"):
            calls.extend([
                function_call("doc_new", {"name": name}),
                function_call("feature_extrude", {"depthMm": 10}),
                function_call("doc_rebuild", {}), function_call("model_info", {}),
                function_call("doc_save", {"mode": "as", "path": f"{name}.SLDPRT"}),
            ])
        calls.append(function_call("doc_new", {"type": "assembly", "name": "FinalAssembly"}))
        session, events = await self.run_turn(calls, mode="assembly", component_analysis=report,
                                              session_override=VerifiedSession())
        self.assertEqual([a["name"] for n, a in session.calls if n == "doc_new"], ["Base", "Pin", "FinalAssembly"])
        operations = [n for n, _ in session.calls]
        self.assertEqual(operations[:5], ["doc_new", "feature_extrude", "doc_rebuild", "model_info", "doc_save"])
        progress = [e["data"] for e in events if e["event"] == "assembly_progress"]
        self.assertEqual(len(progress[-1]["parts"]), 2)

    def test_analysis_counts_physical_instances_and_rejects_invalid_quantities(self):
        report = normalize_component_analysis({"components": [{"name": "Baut", "quantity": 4}, {"name": "Pelat", "quantity": 1}]})
        self.assertEqual(report["component_count"], 5)
        with self.assertRaises(ValueError):
            normalize_component_analysis({"components": [{"name": "Baut", "quantity": True}]})
    async def exercise_motion(self, collision=False, stop=False):
        changes = []
        stop_event = asyncio.Event()
        async def call(name, args):
            data = {}
            if name == "asm_mate_list":
                data = {"mates": [{"dimension": "D1@Distance1"}]}
            elif name == "dimension_list":
                data = {"dimensions": [{"name": "D1@Distance1", "value": 5, "unit": "mm"}]}
            elif name == "dimension_set":
                changes.append(args["values"][0]["value"])
                if stop:
                    stop_event.set()
            elif name == "asm_interference":
                data = {"count": 1 if collision else 0}
            elif name == "view_screenshot":
                frame = Image.new("RGB", (8, 8), (int(changes[-1]) * 20, 0, 0))
                content = io.BytesIO()
                frame.save(content, format="PNG")
                return SimpleNamespace(is_error=False, content=[SimpleNamespace(type="image", data=base64.b64encode(content.getvalue()).decode())])
            return SimpleNamespace(is_error=False, content=[SimpleNamespace(type="text", text=json.dumps(data))])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "motion.gif"
            try:
                result = await render_motion(call, doc="D1", dimension="D1@Distance1", start=0, end=10,
                                             frames=3, output=output, stop_event=stop_event)
            except (RuntimeError, asyncio.CancelledError):
                self.assertTrue(collision or stop)
                self.assertFalse(output.exists())
            else:
                self.assertFalse(collision or stop)
                self.assertEqual(result["collision_checks"], 3)
                with Image.open(output) as animation:
                    self.assertEqual(animation.n_frames, 3)
            self.assertEqual(changes[-1], 5)

    async def test_motion_exports_frames_and_restores_original_position(self):
        await self.exercise_motion()

    async def test_motion_restores_original_position_on_collision(self):
        await self.exercise_motion(collision=True)

    async def test_motion_restores_original_position_on_stop(self):
        await self.exercise_motion(stop=True)

    async def test_api_persists_pending_choice_and_only_accepts_requested_options(self):
        captured_modes = []
        async def fake_turn(**kwargs):
            captured_modes.append(kwargs["assembly_mode"])
            from assembly_workflow import assembly_choice
            if kwargs["assembly_mode"] is None:
                report = normalize_component_analysis({"components": [{"name": "Base", "quantity": 1}, {"name": "Pin", "quantity": 1}]})
                yield {"event": "component_analysis", "data": report}
                yield {"event": "clarification", "data": assembly_choice(report)}
            yield {"event": "done", "data": {"text": "test", "status": "completed"}}
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            store = ProjectStorage(Path(directory) / "sessions.json")
            store.set_active_project_folder(directory)
            chat = store.create_chat(directory)
            stack.enter_context(patch.object(server, "storage", store))
            stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
            stack.enter_context(patch.object(server.state, "is_busy", False))
            stack.enter_context(patch.object(server.state, "is_connected", True))
            stack.enter_context(patch.object(server.state, "session", object()))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8765") as client:
                base = {"chat_id": chat["id"], "message": "buat model"}
                invalid = await client.post("/api/chat/stream", data={**base, "assembly_mode": "assembly"})
                self.assertEqual(invalid.status_code, 422)
                initial = await client.post("/api/chat/stream", data=base)
                self.assertEqual(initial.status_code, 200)
                self.assertTrue(store.get_chat(chat["id"])["assembly_choice_pending"])
                response = await client.post("/api/chat/stream", data={**base, "assembly_mode": "unified"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(captured_modes, [None, "unified"])
                reloaded = ProjectStorage(Path(directory) / "sessions.json")
                self.assertEqual(reloaded.get_chat(chat["id"])["assembly_mode"], "unified")
                self.assertFalse(reloaded.get_chat(chat["id"])["assembly_choice_pending"])
                fresh = await client.post("/api/chat/stream", data={**base, "message": "Buat desain baru"})
                self.assertEqual(fresh.status_code, 200)
                self.assertEqual(captured_modes[-1], None)
                self.assertTrue(store.get_chat(chat["id"])["assembly_choice_pending"])
                typed = await client.post("/api/chat/stream", data={**base, "message": "tidak"})
                self.assertEqual(typed.status_code, 200)
                self.assertEqual(captured_modes[-1], "unified")

    async def run_turn(self, calls=(), mode=None, prompt="Buat model", fail_on=None, analysis_calls=None, image=False, session_override=None, **options):
        session = session_override or FakeSession(fail_on=fail_on)
        client = FakeClient([response_with_calls(*calls)])
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text=prompt)])]
        if image:
            data = io.BytesIO()
            Image.new("RGB", (8, 8), "white").save(data, format="PNG")
            history[0].parts.append(agent.types.Part.from_bytes(data=data.getvalue(), mime_type="image/png"))
        tools = [make_tool(n) for n in ("doc_new", "doc_save", "asm_insert", "asm_component_list", "feature_extrude", "doc_rebuild", "model_info")]
        queued = iter([analysis_calls, calls] if analysis_calls is not None else [calls])
        async def complete(**kwargs):
            return response_with_calls(*next(queued, [])), "test-model", 0
        with patch.object(agent, "generate_with_tier_fallback", complete):
            events = [event async for event in agent.execute_cad_turn(
                client=client, session=session, gemini_tools=[], mcp_tools=tools,
                history=history, assembly_mode=mode, max_iterations=1, **options,
            )]
        return session, events

    async def test_explicit_multi_component_prompt_asks_before_any_cad(self):
        session, events = await self.run_turn(prompt="Buat gearbox assembly", require_component_analysis=True,
            analysis_calls=[function_call("analyze_model_components", {"summary": "Rakitan dua bagian", "components": [
                {"name": "Housing", "quantity": 1}, {"name": "Shaft", "quantity": 1}]})])
        self.assertEqual(session.calls, [])
        question = next(e["data"]["questions"][0] for e in events if e["event"] == "clarification")
        self.assertEqual({o["value"] for o in question["options"]}, {"unified", "assembly"})

    async def test_ai_semantic_detection_requests_canonical_choice(self):
        session, events = await self.run_turn([function_call("request_assembly_choice", {})])
        self.assertEqual(session.calls, [])
        self.assertTrue(any(e["event"] == "clarification" for e in events))

    async def test_direct_assembly_without_consent_is_blocked(self):
        session, events = await self.run_turn([function_call("asm_insert", {"path": "part.sldprt"})])
        self.assertNotIn("asm_insert", [n for n, _ in session.calls])
        self.assertTrue(any(e["event"] == "clarification" for e in events))

    async def test_batch_cannot_bypass_components_only_choice(self):
        session, _ = await self.run_turn([function_call("cad_batch_execute", {"steps": [
            {"tool": "doc_new", "args": {"type": "assembly", "name": "Unit"}},
            {"tool": "asm_insert", "args": {"path": "part.sldprt"}},
        ]})], mode="unified")
        self.assertNotIn("doc_new", [n for n, _ in session.calls])
        self.assertNotIn("asm_insert", [n for n, _ in session.calls])

    async def test_assembly_multiple_named_parts_can_be_created_after_save(self):
        session, _ = await self.run_turn([
            function_call("doc_new", {"name": "Base"}),
            function_call("doc_save", {"mode": "as", "path": "Base.SLDPRT"}),
            function_call("doc_new", {"name": "Pin"}),
        ], mode="assembly")
        self.assertEqual([a["name"] for n, a in session.calls if n == "doc_new"], ["Base", "Pin"])

    async def test_failed_save_prevents_switch_to_new_part(self):
        session, _ = await self.run_turn([
            function_call("doc_new", {"name": "Base"}),
            function_call("doc_save", {"mode": "as", "path": "Base.SLDPRT"}),
            function_call("doc_new", {"name": "Pin"}),
        ], mode="assembly", fail_on="doc_save")
        self.assertEqual(len([n for n, _ in session.calls if n == "doc_new"]), 1)

    async def test_retry_can_create_a_remaining_component(self):
        session, _ = await self.run_turn([function_call("doc_new", {"name": "RemainingPin"})],
                                         mode="assembly", resume_existing_model=True)
        self.assertIn("doc_new", [n for n, _ in session.calls])

    async def test_retry_does_not_duplicate_a_saved_component(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "Base.SLDPRT").write_text("existing")
            session, _ = await self.run_turn([function_call("doc_new", {"name": "Base"})],
                                             mode="assembly", resume_existing_model=True, project_folder=directory)
            self.assertNotIn("doc_new", [n for n, _ in session.calls])
            self.assertEqual((Path(directory) / "Base.SLDPRT").read_text(), "existing")

    async def test_approved_assembly_can_insert(self):
        session, _ = await self.run_turn([function_call("asm_insert", {"path": "part.sldprt"})], mode="assembly")
        self.assertIn("asm_insert", [n for n, _ in session.calls])

    def test_catalog_keeps_assembly_drawing_and_simulation_tools(self):
        tools = [make_tool(n) for n in ("asm_insert", "drw_new", "sim_study_new")]
        self.assertEqual(agent.filter_part_modeling_tools(tools), tools)

    def test_single_part_is_not_forced_to_assembly(self):
        self.assertFalse(requests_multiple_components("Buat bracket 100x50 mm"))
        self.assertFalse(requests_multiple_components("Buat mur M10"))
        self.assertTrue(requests_multiple_components("Buat botol dengan tutup"))

    def test_project_inventory_includes_parts_assemblies_and_bom(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("Base.SLDPRT", "Unit.SLDASM", "BOM.csv", "secret.env"):
                (root / name).write_text("test")
            store = ProjectStorage(root / "sessions.json")
            self.assertEqual({f["name"] for f in store.list_project_sldprt_files(directory)},
                             {"Base.SLDPRT", "Unit.SLDASM", "BOM.csv"})


if __name__ == "__main__":
    unittest.main()
