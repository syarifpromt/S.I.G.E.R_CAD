import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from siger_v5.clarification_choices import enrich_choices, normalize_choices


class ChoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_capabilities_and_missing_question_are_not_404(self):
        try:
            import httpx
        except ImportError:
            import httpx2 as httpx
        import server
        self.assertEqual(sum(r.path == "/api/capabilities" for r in server.app.routes), 1)
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            result = await client.get("/api/capabilities")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["app_version"], "5.8.0")
            self.assertEqual(result.json()["api_capabilities"]["drawing_datum_audit"], 1)
            self.assertEqual(result.json()["api_capabilities"]["clarification_choices"], 1)
            with patch.object(server.state, "is_busy", False), patch.object(server, "storage", SimpleNamespace(get_chat=lambda _: {"pending_design_questions": []})):
                response = await client.post("/api/chat/clarification-choices", data={"chat_id": "test", "question_id": "stale"})
                # Route exists; stale question has a specific conflict status.
                self.assertEqual(response.status_code, 409)

    async def test_missing_choices_use_ids_and_preserve_question(self):
        row = {"id": "dimension_lip", "question": "Posisi bibir belakang?"}
        call = AsyncMock(return_value={"questions": [{"id": row["id"], "options": [
            {"label": "Rata belakang", "value": "Bibir rata tepi belakang alas", "reason": "Sejajar pada tampak samping", "recommended": True},
            {"label": "Offset", "value": "Bibir mengikuti batas kuping", "reason": "Alternatif acuan", "recommended": False}], "unavailable_reason": ""}]})
        result = (await enrich_choices([row], call, []))[0]
        self.assertEqual(result["question"], row["question"])
        self.assertEqual(len(result["options"]), 2)
        self.assertEqual(result["recommended_answer"], "Bibir rata tepi belakang alas")
        call.assert_awaited_once()

    def test_duplicate_values_and_conflicting_best_flags(self):
        row = normalize_choices({"id": "q", "options": [
            {"value": "13 mm", "recommended": True}, {"value": " 13 MM ", "recommended": True},
            {"value": "15 mm", "recommended": True}]})
        self.assertEqual(len(row["options"]), 2)
        self.assertEqual(row["recommended_answer"], "")
        self.assertFalse(any(o["recommended"] for o in row["options"]))

    async def test_no_supported_alternatives_require_reason(self):
        call = AsyncMock(return_value={"questions": [{"id": "q", "options": [], "unavailable_reason": "Tampak tidak cukup."}]})
        result = await enrich_choices([{"id": "q"}], call, [])
        self.assertEqual(result[0]["choices_unavailable_reason"], "Tampak tidak cukup.")
        call.return_value["questions"][0]["unavailable_reason"] = ""
        with self.assertRaises(ValueError):
            await enrich_choices([{"id": "q"}], call, [])

    async def test_unknown_id_does_not_replace_active_question(self):
        call = AsyncMock(return_value={"questions": [{"id": "wrong", "options": []}]})
        with self.assertRaises(ValueError):
            await enrich_choices([{"id": "q"}], call, [])

    async def test_refresh_endpoint_updates_old_card_without_cad(self):
        import server
        row = {"id": "dimension_0", "question": "Posisi bibir?"}
        chat = {"pending_design_questions": [dict(row)], "messages": [
            {"role": "user", "text": "Gambar", "images": ["/cache/uploads/test.png"]},
            {"role": "assistant", "tool_events": [{"event": "clarification", "data": {"questions": [dict(row)]}}]}]}
        store = SimpleNamespace(get_chat=lambda _: chat, save=lambda: None)
        async def enrich(rows, call, contents, evidence=None):
            self.assertEqual(rows[0]["id"], "dimension_0")
            self.assertGreater(len(contents[0].parts), 1)
            return [{**row, "options": [{"label": "Rata belakang", "value": "Rata belakang", "recommended": True}]}]
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "test.png").write_bytes(b"source")
            with patch.object(server, "storage", store), patch.object(server, "UPLOADS_DIR", Path(folder)), \
                 patch.object(server.state, "is_busy", False), \
                 patch("siger_v5.clarification_choices.enrich_choices", side_effect=enrich):
                result = await server.clarification_choices("chat", "dimension_0", "gemini", None)
                self.assertEqual(result["question"]["options"][0]["value"], "Rata belakang")
                self.assertFalse(server.state.is_busy)
                self.assertTrue(chat["pending_design_questions"][0]["options"])
                self.assertTrue(chat["messages"][-1]["tool_events"][0]["data"]["questions"][0]["options"])
