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
        self.store.data["solidworks_session_id"] = "solidworks-test-1"
        self.store.save()
        self.stack.enter_context(patch.object(server, "get_solidworks_session_id", return_value="solidworks-test-1"))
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

    async def test_new_solidworks_lifetime_clears_destination_but_preserves_history(self):
        _, chat = self.choose()
        self.store.add_message(chat["id"], role="user", text="Riwayat tetap ada")
        with patch.object(server, "get_solidworks_session_id", return_value="solidworks-test-2"):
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
            with self.subTest(flag=flag), patch.object(server.state, flag, True), patch.object(server, "get_solidworks_session_id", return_value="solidworks-test-2"):
                for route in ("/api/session/start", "/api/folder/pick", "/api/folder/set"):
                    result = await self.client.post(route, json={"folder": str(folder)})
                    self.assertEqual(result.status_code, 409)
                self.assertEqual(self.store.get_active_project_folder(), str(folder.resolve()))

    async def test_refresh_retains_folder_and_active_chat(self):
        folder, chat = self.choose()
        for _ in range(3):
            response = await self.client.post("/api/session/start")
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["new_solidworks_session"])
            self.assertEqual(response.json()["active_project_folder"], str(folder.resolve()))
        self.assertEqual(self.store.get_or_create_project(str(folder))["active_chat_id"], chat["id"])

    async def test_backend_restart_in_same_host_session_keeps_selection(self):
        folder, _ = self.choose()
        restored = ProjectStorage(self.root / "sessions.json")
        with patch.object(server, "storage", restored):
            self.assertFalse(server.synchronize_solidworks_session())
        self.assertEqual(restored.get_active_project_folder(), str(folder.resolve()))

    async def test_busy_refresh_does_not_reset_or_cancel_current_work(self):
        folder, _ = self.choose()
        with patch.object(server.state, "is_busy", True):
            result = await self.client.post("/api/session/start")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.store.get_active_project_folder(), str(folder.resolve()))

    async def test_opening_browser_without_solidworks_does_not_reset_folder(self):
        folder, _ = self.choose()
        with patch.object(server, "get_solidworks_session_id", return_value=None):
            self.assertFalse(server.synchronize_solidworks_session())
        self.assertEqual(self.store.get_active_project_folder(), str(folder.resolve()))

    async def test_upgrade_seeds_host_identity_without_clearing_legacy_selection(self):
        folder, _ = self.choose()
        del self.store.data["solidworks_session_id"]
        self.assertFalse(server.synchronize_solidworks_session())
        self.assertEqual(self.store.get_active_project_folder(), str(folder.resolve()))
        self.assertEqual(self.store.data["solidworks_session_id"], "solidworks-test-1")

    async def test_chat_from_another_folder_cannot_execute(self):
        _, previous = self.choose("previous")
        folder, _ = self.choose("current")
        result = await self.client.post("/api/chat/stream", data={"chat_id": previous["id"], "message": "lanjutkan"})
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.store.get_active_project_folder(), str(folder.resolve()))
        self.assertFalse(server.state.is_busy)

    async def test_assembly_confirmation_restores_drawing_outside_short_history(self):
        _, chat = self.choose()
        image = self.root / "uploads" / "drawing.png"
        image.parent.mkdir()
        image.write_bytes(b"offline-original-drawing")
        self.store.add_message(chat["id"], role="user", text="Buat dari gambar", images=["/cache/uploads/drawing.png"])
        for index in range(10):
            self.store.add_message(chat["id"], role="assistant", text=f"Klarifikasi {index}")
        chat.update(assembly_choice_pending=True, component_analysis={"components": [
            {"name": "Crank", "quantity": 1}, {"name": "Pin", "quantity": 1}]})
        async def fake_turn(**kwargs):
            self.assertTrue(kwargs["has_images"], "confirmation must retain visual quality checks")
            images = [part.inline_data.data for content in kwargs["history"] for part in content.parts or [] if part.inline_data]
            self.assertEqual(images, [b"offline-original-drawing"])
            yield {"event": "done", "data": {"status": "error", "text": "Offline test; no model created."}}
        self.stack.enter_context(patch.object(server, "UPLOADS_DIR", image.parent))
        self.stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
        response = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "Buat sebagai assembly.", "assembly_mode": "assembly"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("event: error", response.text)

    async def test_plain_drawing_answer_retains_reference_choice_and_saved_parts(self):
        _, chat = self.choose()
        image = self.root / "uploads" / "drawing.png"
        image.parent.mkdir()
        image.write_bytes(b"offline-original-drawing")
        self.store.add_message(chat["id"], role="user", text="Buat dari gambar", images=["/cache/uploads/drawing.png"])
        analysis = {"components": [{"name": "Crank", "quantity": 1}, {"name": "Pin", "quantity": 1}],
                    "component_count": 2, "drawing_reading": {"status": "needs_clarification", "critical_unknowns": ["Tebal hub?"]}}
        manifest = {"parts": [{"name": "Pin", "path": str(self.root / "Pin.SLDPRT")}]}
        chat.update(component_analysis=analysis, assembly_mode="assembly", assembly_progress=manifest)
        async def fake_turn(**kwargs):
            self.assertEqual(kwargs["assembly_mode"], "assembly")
            self.assertEqual(kwargs["assembly_progress"], manifest)
            self.assertTrue(kwargs["has_images"])
            yield {"event": "component_analysis", "data": analysis}
            yield {"event": "done", "data": {"status": "waiting_user_clarification", "text": "Offline test"}}
        self.stack.enter_context(patch.object(server, "UPLOADS_DIR", image.parent))
        self.stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
        response = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "85 mm"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(chat["assembly_mode"], "assembly")
        self.assertEqual(chat["assembly_progress"], manifest)

    async def test_new_dimension_correction_refreshes_reading_without_losing_assembly_choice(self):
        _, chat = self.choose()
        chat.update(assembly_mode="assembly", component_analysis={"components": [
            {"name": "Crank", "quantity": 1}, {"name": "Pin", "quantity": 1}],
            "drawing_reading": {"status": "verified"}})
        captured = []
        async def fake_turn(**kwargs):
            captured.append(kwargs)
            yield {"event": "done", "data": {"status": "waiting_user_clarification", "text": "Offline test"}}
        self.stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
        await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "[Konfirmasi Desain]\nTebal hub: 85 mm"})
        self.assertIsNone(captured[0]["component_analysis"])
        self.assertEqual(captured[0]["assembly_mode"], "assembly")

    async def test_deleted_destination_cannot_execute(self):
        folder, chat = self.choose()
        folder.rmdir()
        result = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "buat model"})
        self.assertEqual(result.status_code, 409)

    async def test_confirmed_answer_is_persisted_and_survives_short_history(self):
        _, chat = self.choose()
        question = "Apakah penyangga menyatu?"
        answer = "Penyangga menyatu dengan alas, tebal 8 mm."
        chat["pending_design_questions"] = [{"question": question}]
        captured = []
        async def fake_turn(**kwargs):
            if len(captured) < 2:
                self.assertTrue(kwargs["clarification_resolved"])
            captured.append("\n".join(part.text for content in kwargs["history"] if content.role == "user"
                                      for part in content.parts or [] if part.text))
            yield {"event": "done", "data": {"status": "waiting_user_clarification", "text": "Offline"}}
        self.stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
        response = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"],
            "message": "[Konfirmasi Desain]\n- " + question + ": Menyatu",
            "design_answers": json.dumps([{"question": question, "answer": answer}])})
        self.assertEqual(response.status_code, 200)
        restored = ProjectStorage(self.root / "sessions.json").get_chat(chat["id"])
        self.assertEqual(restored["design_answers"], [{"question": question, "answer": answer}])
        self.assertEqual(restored["design_clarification"]["state"], "resolved")
        for index in range(12):
            self.store.add_message(chat["id"], role="assistant", text=f"Progres {index}")
        await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "lanjutkan"})
        self.assertIn("JAWABAN DESAIN TERKONFIRMASI", captured[-1])
        self.assertIn(answer, captured[-1])
        # A fresh design must not inherit decisions from the previous design.
        await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "Buat roda gigi baru"})
        self.assertEqual(chat["design_answers"], [])

    async def test_old_pending_questions_do_not_block_autonomous_modeling(self):
        _, chat = self.choose()
        chat.update(pending_design_questions=[{'question':'Tebal?'},{'question':'Diameter?'}])
        captured = []
        async def fake_turn(**kwargs):
            captured.append(kwargs)
            yield {'event':'done','data':{'status':'completed','text':'Offline model'}}
        self.stack.enter_context(patch.object(server, 'execute_cad_turn', fake_turn))
        response = await self.client.post('/api/chat/stream', data={'chat_id':chat['id'],'message':'lanjutkan'})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('event: clarification', response.text)
        self.assertTrue(captured[0]['autonomous_design'])
        self.assertEqual(chat['pending_design_questions'], [])

    async def test_stale_answer_is_rejected_before_model_execution(self):
        _, chat = self.choose()
        model = self.stack.enter_context(patch.object(server, "execute_cad_turn", side_effect=AssertionError("Unexpected CAD")))
        response = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "[Konfirmasi Desain]",
            "design_answers": json.dumps([{"question": "Old question?", "answer": "8 mm"}])})
        self.assertEqual(response.status_code, 422)
        self.assertFalse(server.state.is_busy)
        model.assert_not_called()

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

    async def test_unverified_assembly_save_does_not_keep_stale_save_badge_or_offer_followup(self):
        folder, chat = self.choose()
        chat.update(assembly_mode="assembly", component_analysis={"components": [
            {"name": "Base", "quantity": 1}, {"name": "Pin", "quantity": 1}]})
        async def fake_turn(**kwargs):
            yield {"event": "autosave", "data": {"filename": "Earlier.SLDASM", "path": str(folder / "Earlier.SLDASM")}}
            yield {"event": "done", "data": {"status": "completed", "text": "Assembly berhasil dan tersimpan.", "assembly_saved": False}}
        self.stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
        response = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "lanjutkan"})
        done = next(json.loads(block.split("data: ", 1)[1]) for block in response.text.replace("\r\n", "\n").split("\n\n") if block.startswith("event: done\n"))
        self.assertEqual(done["status"], "error")
        self.assertIsNone(done["saved_part"])
        self.assertNotIn("Tersimpan:", done["text"])
        self.assertNotIn("berhasil dan tersimpan", done["text"])
        self.assertNotIn("assembly_followup", response.text)
        self.assertFalse(chat.get("assembly_completed"))

    async def test_stopping_before_assembly_save_keeps_stopped_status(self):
        _, chat = self.choose()
        chat.update(assembly_mode="assembly", component_analysis={"components": [
            {"name": "Base", "quantity": 1}, {"name": "Pin", "quantity": 1}]})
        async def fake_turn(**kwargs):
            yield {"event": "done", "data": {"status": "stopped", "text": "Dihentikan pengguna.", "assembly_saved": False}}
        self.stack.enter_context(patch.object(server, "execute_cad_turn", fake_turn))
        response = await self.client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "lanjutkan"})
        done = next(json.loads(block.split("data: ", 1)[1]) for block in response.text.replace("\r\n", "\n").split("\n\n") if block.startswith("event: done\n"))
        self.assertEqual(done["status"], "stopped")
        self.assertIsNone(done["saved_part"])


if __name__ == "__main__":
    unittest.main()
