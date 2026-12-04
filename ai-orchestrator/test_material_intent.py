import unittest
from types import SimpleNamespace
from unittest.mock import patch

import orchestrator as agent
from prompts import prompt_requests_material, prompt_rejects_material
from test_orchestrator_optimizations import FakeClient, FakeSession, function_call, response_with_calls


class MaterialIntentTests(unittest.TestCase):
    def test_explicit_omission_is_not_an_assignment_request(self):
        for text in ("Tidak perlu material.", "Tidak ada assembly atau material.", "Tidak perlu fillet atau material.",
                     "Jangan pasang material", "Tanpa bahan", "Material tidak diperlukan", "Materialnya ga usah dipasang",
                     "without material", "no color or material", "don't assign materials", "material is not required"):
            with self.subTest(text=text):
                self.assertFalse(prompt_requests_material(text))
                self.assertTrue(prompt_rejects_material(text))

    def test_positive_requests_and_replacement_material_are_kept(self):
        for text in ("Buat bracket dari AISI 304", "set material aluminum 6061", "Jangan pakai baja, gunakan aluminium",
                     "Tidak perlu fillet dan gunakan bahan baja", "No material; actually use steel"):
            with self.subTest(text=text):
                self.assertTrue(prompt_requests_material(text))
                self.assertFalse(prompt_rejects_material(text))
        self.assertFalse(prompt_requests_material("Buat bracket 40x30x8"))
        self.assertFalse(prompt_rejects_material("lanjutkan"))


class MaterialCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_current_omission_overrides_old_memo_and_does_not_block_completion(self):
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline",contents=contents,config=config),"offline",0
        client=FakeClient([response_with_calls(
            function_call("doc_new",{"name":"Bracket"}), function_call("feature_extrude",{"depthMm":8}),
            function_call("doc_rebuild",{}), function_call("model_info",{}), function_call("view_screenshot",{}),
            function_call("update_task_plan",{"tasks":[{"id":"model","title":"Model dan periksa","status":"done"}]})),
            SimpleNamespace(candidates=[],function_calls=[],text="Selesai.")])
        session=FakeSession()
        with patch.object(agent,"generate_with_tier_fallback",offline):
            events=[e async for e in agent.execute_cad_turn(client=client,session=session,gemini_tools=[],
                history=[agent.types.Content(role="user",parts=[agent.types.Part.from_text(text="Buat bracket. Tidak perlu material.")])],
                chat_memo="Material: diminta pada desain sebelumnya",max_iterations=3)]
        self.assertEqual(events[-1]["data"]["status"],"completed")
        self.assertNotIn("material_set",[name for name,_ in session.calls])


if __name__ == "__main__":
    unittest.main()
