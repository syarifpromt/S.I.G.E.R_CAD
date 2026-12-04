import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

try:
    import httpx
except ImportError:
    import httpx2 as httpx
import orchestrator as agent
import server
from assembly_workflow import assembly_followup_choice, normalize_component_analysis
from storage import ProjectStorage
from test_orchestrator_optimizations import FakeSession, function_call, response_with_calls, make_tool


class AssemblyFollowupTests(unittest.IsolatedAsyncioTestCase):
    def report(self):
        return normalize_component_analysis({"components": [{"name": "Base", "quantity": 1}, {"name": "Pin", "quantity": 1}]})

    async def test_selected_bom_cannot_be_reported_complete_without_calling_tool(self):
        session = FakeSession()
        async def complete(**kwargs):
            return response_with_calls(), "test", 0
        with patch.object(agent, "generate_with_tier_fallback", complete):
            events = [e async for e in agent.execute_cad_turn(client=[], session=session, gemini_tools=[],
                mcp_tools=[make_tool("doc_list"), make_tool("asm_bom")],
                history=[agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="cek hasilnya")])],
                assembly_mode="assembly", assembly_followup="bom", component_analysis=self.report(),
                resume_existing_model=True, max_iterations=1)]
        self.assertNotEqual(events[-1]["data"]["status"], "completed")
        self.assertFalse(any(name == "asm_bom" for name, _ in session.calls))

    async def test_selected_followup_preserves_design_and_does_not_offer_again(self):
        for action in ("bom", "exploded", "both"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                store = ProjectStorage(Path(directory) / "sessions.json")
                store.set_active_project_folder(directory)
                chat = store.create_chat(directory)
                chat.update(component_analysis=self.report(), assembly_mode="assembly", assembly_completed=True,
                            assembly_followup_pending=True, assembly_progress={"parts": [{"name": "Base", "path": "Base.SLDPRT"}]})
                store.save()
                captured = []
                async def fake_turn(**kwargs):
                    captured.append(kwargs)
                    yield {"event": "done", "data": {"status": "completed", "text": "Tambahan selesai."}}
                stack.enter_context(patch.object(server, "storage", store))
                stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
                stack.enter_context(patch.object(server.state, "is_busy", False))
                stack.enter_context(patch.object(server.state, "is_connected", True))
                stack.enter_context(patch.object(server.state, "session", object()))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8765") as client:
                    response = await client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "Konfirmasi", "assembly_followup": action})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(captured[0]["assembly_followup"], action)
                    self.assertTrue(captured[0]["resume_existing_model"])
                    self.assertEqual(captured[0]["component_analysis"]["component_count"], 2)
                    self.assertEqual(len(captured[0]["assembly_progress"]["parts"]), 1)
                    self.assertNotIn('"assembly_followup"', response.text)
                    self.assertFalse(store.get_chat(chat["id"])["assembly_followup_pending"])

    async def test_scope_matrix_blocks_unselected_tools_and_geometry_even_in_batch(self):
        for action, expected in [(None, set()), ("bom", {"asm_bom"}), ("exploded", {"asm_explode"}), ("both", {"asm_bom", "asm_explode"})]:
            with self.subTest(action=action):
                session = FakeSession()
                async def complete(**kwargs):
                    return response_with_calls(
                        function_call("asm_bom", {}),
                        function_call("asm_explode", {"collapse": False}),
                        function_call("cad_batch_execute", {"steps": [{"tool": "asm_explode", "args": {"collapse": False}}]}),
                        *([function_call("doc_new", {"name": "UnwantedPart"}),
                           function_call("asm_component_move", {"component": "Base-1", "translateMm": [1, 0, 0]})] if action else []),
                    ), "test", 0
                tools = [make_tool(n) for n in ("doc_new", "doc_list", "doc_save", "asm_bom", "asm_explode", "asm_component_move")]
                history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="[Konfirmasi Desain]")])]
                with patch.object(agent, "generate_with_tier_fallback", complete):
                    _ = [e async for e in agent.execute_cad_turn(client=[], session=session, gemini_tools=[], mcp_tools=tools,
                        history=history, assembly_mode="assembly", component_analysis=self.report(),
                        assembly_followup=action, resume_existing_model=True, max_iterations=1)]
                called = {n for n, _ in session.calls}
                self.assertEqual(called & {"asm_bom", "asm_explode"}, expected)
                self.assertNotIn("doc_new", called)
                self.assertNotIn("asm_component_move", called)
                for name, args in session.calls:
                    if name == "asm_explode":
                        self.assertTrue(args["collapse"])

    async def test_api_finishes_assembly_without_followup_questions(self):
        calls = []
        async def fake_turn(**kwargs):
            calls.append(kwargs)
            yield {"event": "done", "data": {"status": "completed", "text": "Assembly tersimpan."}}
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            store = ProjectStorage(Path(directory) / "sessions.json")
            store.set_active_project_folder(directory)
            chat = store.create_chat(directory)
            chat.update(component_analysis=self.report(), assembly_mode="assembly")
            store.save()
            stack.enter_context(patch.object(server, "storage", store))
            stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
            stack.enter_context(patch.object(server.state, "is_busy", False))
            stack.enter_context(patch.object(server.state, "is_connected", True))
            stack.enter_context(patch.object(server.state, "session", object()))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8765") as client:
                response = await client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "lanjutkan"})
                self.assertEqual(response.status_code, 200)
                self.assertNotIn('event: clarification', response.text)
                restored = ProjectStorage(Path(directory) / "sessions.json").get_chat(chat["id"])
                self.assertTrue(restored["assembly_completed"])
                self.assertFalse(restored["assembly_followup_pending"])
                self.assertFalse(any(e['event']=='clarification' for e in restored['messages'][-1]['tool_events']))
                requested = await client.post('/api/chat/stream', data={'chat_id':chat['id'],'message':'buat BOM'})
                self.assertEqual(requested.status_code, 200)
                self.assertEqual(calls[-1]['assembly_followup'], 'bom')
                self.assertNotIn('event: clarification', requested.text)

    async def test_finish_needs_no_mcp_connection_or_model_call(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            store = ProjectStorage(Path(directory) / "sessions.json")
            store.set_active_project_folder(directory)
            chat = store.create_chat(directory)
            chat.update(component_analysis=self.report(), assembly_mode="assembly", assembly_completed=True, assembly_followup_pending=True)
            store.save()
            stack.enter_context(patch.object(server, "storage", store))
            stack.enter_context(patch.object(server.state, "is_busy", False))
            stack.enter_context(patch.object(server.state, "is_connected", False))
            stack.enter_context(patch.object(server.state, "session", None))
            connect = stack.enter_context(patch.object(server, "try_connect_mcp", AsyncMock(side_effect=AssertionError("Unexpected MCP"))))
            model = stack.enter_context(patch.object(agent, "generate_with_tier_fallback", AsyncMock(side_effect=AssertionError("Unexpected LLM"))))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8765") as client:
                response = await client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "Selesai", "assembly_followup": "finish"})
                self.assertEqual(response.status_code, 200)
                self.assertIn('"tools_called": 0', response.text)
                self.assertNotIn('"assembly_followup"', response.text)
                self.assertFalse(store.get_chat(chat["id"])["assembly_followup_pending"])
            connect.assert_not_called()
            model.assert_not_called()

    async def test_no_followup_card_after_error_or_unified_model(self):
        for mode, status in [("assembly", "error"), ("assembly", "partial"), ("assembly", "stopped"), ("unified", "completed")]:
            with self.subTest(mode=mode, status=status), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                store = ProjectStorage(Path(directory) / "sessions.json")
                store.set_active_project_folder(directory)
                chat = store.create_chat(directory)
                chat.update(component_analysis=self.report(), assembly_mode=mode)
                async def fake_turn(**kwargs):
                    yield {"event": "done", "data": {"status": status, "text": "test"}}
                stack.enter_context(patch.object(server, "storage", store))
                stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
                stack.enter_context(patch.object(server.state, "is_busy", False))
                stack.enter_context(patch.object(server.state, "is_connected", True))
                stack.enter_context(patch.object(server.state, "session", object()))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8765") as client:
                    response = await client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "lanjutkan"})
                    self.assertNotIn('"assembly_followup"', response.text)

    async def test_rejects_followup_without_completed_assembly(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            store = ProjectStorage(Path(directory) / "sessions.json")
            store.set_active_project_folder(directory)
            chat = store.create_chat(directory)
            stack.enter_context(patch.object(server, "storage", store))
            stack.enter_context(patch.object(server.state, "is_busy", False))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8765") as client:
                response = await client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "Buat BOM", "assembly_followup": "bom"})
                self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
