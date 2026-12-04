import json
import unittest
from unittest.mock import patch

from clarification_answers import collect_answers, merge_answers, recover_answers, answers_context, history_answers, check_repeated_questions
import test_technical_drawing as drawing_tests
import orchestrator as agent
from test_orchestrator_optimizations import FakeClient, response_with_calls, function_call


class AnswerReceiptTests(unittest.TestCase):
    def setUp(self):
        self.questions = [{"question": "Penyangga menyatu?", "options": [{"label": "Menyatu", "value": "Kedua penyangga menyatu dengan alas; tebal 8 mm."}]}]

    def test_structured_receipt_preserves_full_answer(self):
        rows = [{"question": self.questions[0]["question"], "answer": self.questions[0]["options"][0]["value"]}]
        self.assertEqual(collect_answers("[Konfirmasi Desain]", self.questions, json.dumps(rows)), rows)

    def test_legacy_short_label_is_expanded_from_original_option(self):
        rows = collect_answers("[Konfirmasi Desain]\n- Penyangga menyatu?: Menyatu\nLanjutkan pemodelan 3D", self.questions)
        self.assertIn("8 mm", rows[0]["answer"])

    def test_empty_placeholder_and_deferred_image_are_not_confirmed_dimensions(self):
        for answer in ("", "Sesuai standar", "lanjutkan", "Saya akan memberikan gambar lebih jelas", "Saya menyetujui usulan AI: Saya akan memberikan gambar lebih jelas"):
            with self.subTest(answer=answer):
                self.assertEqual(collect_answers(answer, self.questions), [])

    def test_stale_or_malformed_receipt_is_rejected(self):
        for raw in ('{', '{}', '[]', '[{"question":"Old?","answer":"8 mm"}]', '[{"question":"Penyangga menyatu?","answer":""}]'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                collect_answers("", self.questions, raw)

    def test_latest_correction_replaces_previous_fact_and_repetition_is_detected(self):
        rows = merge_answers([{"question": "Tebal?", "answer": "8 mm"}], [{"question": "Tebal?", "answer": "10 mm"}])
        self.assertEqual(len(rows), 1)
        with self.assertRaisesRegex(ValueError, "10 mm"):
            check_repeated_questions(["TEBAL ?"], rows)
        check_repeated_questions(["Diameter lubang?"], rows)
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text=answers_context(rows))])]
        self.assertEqual(history_answers(history), rows)

    def test_old_conversation_answers_are_recovered_without_answering_again(self):
        chat = {"messages": [
            {"role": "user", "text": "Buat penyangga dari gambar", "images": ["drawing.png"]},
            {"role": "assistant", "tool_events": [{"event": "clarification", "data": {"questions": self.questions}}]},
            {"role": "user", "text": "[Konfirmasi Desain]\n- Penyangga menyatu?: Menyatu"},
            {"role": "assistant", "tool_events": [{"event": "clarification", "data": {"questions": self.questions}}]},
        ]}
        self.assertIn("8 mm", recover_answers(chat)[0]["answer"])
        chat["design_answers"] = []
        self.assertEqual(recover_answers(chat), [], "explicit reset must not resurrect old design facts")


class RepeatedPreflightTests(unittest.IsolatedAsyncioTestCase):
    setUp = drawing_tests.TechnicalDrawingFlowTests.setUp

    async def test_answered_question_is_corrected_internally_before_asking_user_again(self):
        report = drawing_tests.crank_report()
        repeat = drawing_tests.crank_report()
        repeat["drawing_reading"].update(critical_unknowns=["Tebal hub?"], blueprint=None)
        client = FakeClient([response_with_calls(function_call("analyze_model_components", repeat)),
                             response_with_calls(function_call("analyze_model_components", report)),
                             response_with_calls(function_call("review_technical_drawing", {"match": True, "critical_issues": []}))])
        history = [agent.types.Content(role="user", parts=[drawing_tests.image_part(),
                   agent.types.Part.from_text(text=answers_context([{"question": "Tebal hub?", "answer": "85 mm"}]))])]
        events = [event async for event in agent.analyze_design_components(client=client, history=history)]
        self.assertEqual(events[-1]["data"]["drawing_reading"]["status"], "verified")
        self.assertFalse(any(event["event"] == "clarification" for event in events))
        self.assertEqual(len(client.calls), 3)
        self.assertTrue(any("sudah dijawab" in str(part.text) for content in client.calls[1][2] for part in content.parts or []))


if __name__ == "__main__":
    unittest.main()
