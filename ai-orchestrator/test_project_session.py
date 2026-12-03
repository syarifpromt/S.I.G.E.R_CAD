import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

try:
    import httpx
except ImportError:
    import httpx2 as httpx

import server
from completion_feedback import build_completion_feedback
from storage import ProjectStorage


def operation(tool, step, args=None, error=False):
    return [{"event": "tool_start", "data": {"step": step, "tool": tool, "args": args or {}}},
            {"event": "tool_end", "data": {"step": step, "tool": tool, "is_error": error}}]


class CompletionFeedbackTests(unittest.TestCase):
    def test_reports_successful_work_and_saved_destination_without_plan_claims(self):
        events = operation("doc_new", 1, {"name": "Bracket"})
        events += operation("feature_extrude", 2) + operation("feature_fillet", 3)
        events += operation("feature_fillet", 4) + operation("asm_bom", 5, error=True)
        events += [{"event": "plan_update", "data": {"tasks": [{"title": "Buat BOM", "status": "done"}]}},
                   {"event": "tool_start", "data": {"step": 6, "tool": "asm_explode"}}]
        result = build_completion_feedback(events, {"status": "completed", "saved_part": {"path": "C:/CAD/Bracket.SLDPRT"}})
        self.assertEqual(result["documents"], ["Bracket"])
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["saved_path"], "C:/CAD/Bracket.SLDPRT")
        self.assertNotIn("BOM", str(result))
        self.assertNotIn("exploded", str(result))

    def test_noncompleted_and_readonly_turns_do_not_claim_model_creation(self):
        for status in ("error", "partial", "stopped", "waiting_user_clarification"):
            self.assertIsNone(build_completion_feedback(operation("feature_extrude", 1), {"status": status}))
        self.assertIsNone(build_completion_feedback(operation("model_info", 1), {"status": "completed"}))


class ProjectSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(self.directory)
        self.store = ProjectStorage(self.root / "sessions.json")
        for name, value in (("is_busy", False), ("folder_picker_open", False), ("is_connected", True),
                            ("session", object()), ("active_turn_cancel", None)):
            self.stack.enter_context(patch.object(server.state, name, value))
        self.stack.enter_context(patch.object(server, "storage", self.store))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8765")
        self.addAsyncCleanup(self.client.aclose)

    def choose(self, name="project"):
        folder = self.root / name
        folder.mkdir(exist_ok=True)
        self.store.set_active_project_folder(str(folder))
        return folder, self.store.create_chat(str(folder))

    async def test_storage_never_creates_an_implicit_workspace(self):
        with self.assertRaises(ValueError):
            self.store.create_chat()
        self.assertIsNone(self.store.get_active_project_folder())
        self.assertFalse(self.store.data["projects"])

    async def test_chat_requires_explicit_folder_before_any_cad_execution(self):
        folder, chat = self.choose()
        self.store.clear_active_project_folder()
        model = self.stack.enter_context(patch.object(server, "execute_cad_turn", side_effect=AssertionError("Unexpected CAD")))
        self.assertEqual((await self.client.post("/api/chats", json={})).status_code, 409)
        result = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "buat model"})
        self.assertEqual(result.status_code, 409)
        self.assertFalse(server.state.is_busy)
        model.assert_not_called()

    async def test_fresh_panel_clears_destination_but_preserves_history(self):
        _, chat = self.choose()
        self.store.add_message(chat["id"], role="user", text="Riwayat tetap ada")
        response = await self.client.post("/api/session/start")
        self.assertEqual(response.status_code, 200)
        restored = ProjectStorage(self.root / "sessions.json")
        self.assertIsNone(restored.get_active_project_folder())
        self.assertEqual(restored.get_chat(chat["id"])["messages"][0]["text"], "Riwayat tetap ada")

    async def test_cancelled_initial_picker_keeps_chat_locked(self):
        self.stack.enter_context(patch.object(server, "pick_folder_native", return_value=None))
        response = await self.client.post("/api/folder/pick")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["active_project_folder"])
        self.assertFalse(self.store.data["projects"])
        self.assertFalse(server.state.folder_picker_open)

    async def test_explicit_selection_and_cancelled_switch_preserve_chosen_path(self):
        folder = self.root / "chosen"
        folder.mkdir()
        self.stack.enter_context(patch.object(server, "pick_folder_native", return_value=str(folder)))
        response = await self.client.post("/api/folder/pick")
        self.assertEqual(response.json()["active_project_folder"], str(folder.resolve()))
        self.assertEqual(len(response.json()["chats"]), 1)
        with patch.object(server, "pick_folder_native", return_value=None):
            response = await self.client.post("/api/folder/pick")
        self.assertEqual(response.json()["active_project_folder"], str(folder.resolve()))

    async def test_busy_workflow_and_open_picker_prevent_destination_changes(self):
        folder, _ = self.choose()
        for flag in ("is_busy", "folder_picker_open"):
            with self.subTest(flag=flag), patch.object(server.state, flag, True):
                for route in ("/api/session/start", "/api/folder/pick", "/api/folder/set"):
                    result = await self.client.post(route, json={"folder": str(folder)})
                    self.assertEqual(result.status_code, 409)
                self.assertEqual(self.store.get_active_project_folder(), str(folder.resolve()))

    async def test_chat_from_another_folder_cannot_execute(self):
        _, previous = self.choose("previous")
        folder, _ = self.choose("current")
        result = await self.client.post("/api/chat/stream", data={"chat_id": previous["id"], "message": "lanjutkan"})
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.store.get_active_project_folder(), str(folder.resolve()))
        self.assertFalse(server.state.is_busy)

    async def test_deleted_destination_cannot_execute(self):
        folder, chat = self.choose()
        folder.rmdir()
        result = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "buat model"})
        self.assertEqual(result.status_code, 409)

    async def test_success_feedback_is_streamed_and_persisted_with_same_content(self):
        folder, chat = self.choose()
        async def fake_turn(**kwargs):
            self.assertEqual(Path(kwargs["project_folder"]), folder)
            for event in operation("doc_new", 1, {"name": "Bracket"}) + operation("feature_extrude", 2):
                yield event
            yield {"event": "done", "data": {"status": "completed", "text": "Selesai.",
                       "saved_part": {"filename": "Bracket.SLDPRT", "path": str(folder / "Bracket.SLDPRT")}}}
        self.stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
        response = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "buat bracket"})
        self.assertEqual(response.status_code, 200)
        done = next(json.loads(block.split("data: ", 1)[1]) for block in response.text.replace("\r\n", "\n").split("\n\n") if block.startswith("event: done\n"))
        stored = self.store.get_chat(chat["id"])["messages"][-1]
        summary = next(e["data"] for e in stored["tool_events"] if e["event"] == "turn_summary")
        self.assertEqual(done["completion_feedback"], summary["completion_feedback"])
        self.assertEqual(done["completion_feedback"]["documents"], ["Bracket"])


if __name__ == "__main__":
    unittest.main()
