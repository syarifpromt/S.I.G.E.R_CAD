import copy
import unittest

from technical_drawing import reading_questions
import test_technical_drawing as drawing_tests
import orchestrator as agent
from test_orchestrator_optimizations import FakeClient, function_call, response_with_calls


def suggested(question):
    return {"question": question, "options": [
        {"label": "Menyatu dengan alas", "value": "Kedua penyangga menyatu dengan alas sebagai satu part.",
         "description": "Kontur tampak menyambung; perlu konfirmasi karena tidak ada section.", "recommended": True},
        {"label": "Part terpisah", "value": "Kedua penyangga merupakan part terpisah dari alas.",
         "description": "Gunakan jika terdapat sambungan pada alas.", "recommended": False}]}


class RecommendationTests(unittest.TestCase):
    def test_specific_choices_keep_reason_and_explicit_user_approval(self):
        question = "Apakah penyangga menyatu atau terpisah?"
        reading = {"critical_unknowns": [question], "clarification_suggestions": [suggested(question)]}
        original = copy.deepcopy(reading)
        result = reading_questions(reading)["questions"][0]
        self.assertEqual(len(result["options"]), 2)
        self.assertTrue(result["allow_custom"])
        self.assertTrue(result["options"][0]["recommended"])
        self.assertIn("Saya menyetujui usulan AI", result["options"][0]["value"])
        self.assertIn("perlu konfirmasi", result["options"][0]["description"])
        self.assertEqual(reading, original)

    def test_missing_malformed_or_wrong_question_never_creates_fake_dimensions(self):
        for suggestions in (None, "invalid", [{}], [suggested("Different question")],
                            [{"question": "Tebal?", "options": [None, {"label": "10 mm"}]}]):
            with self.subTest(suggestions=suggestions):
                question = reading_questions({"critical_unknowns": ["Tebal?"], "clarification_suggestions": suggestions})["questions"][0]
                self.assertTrue(question["options"][0]["recommended"])
                self.assertIn("Perjelas", question["options"][0]["label"])
                self.assertNotIn("10 mm", question["options"][0]["value"])

    def test_only_one_recommendation_and_no_detail_is_dropped_when_grouping(self):
        suggestion = suggested("Structure?")
        suggestion["options"][1]["recommended"] = True
        questions = reading_questions({"critical_unknowns": ["Structure?", "Hub?", "Pin?", "Washer?"],
                                       "clarification_suggestions": [suggestion]})["questions"]
        self.assertEqual(sum(option["recommended"] for option in questions[0]["options"]), 1)
        self.assertIn("Washer?", questions[2]["question"])


# Keep this regression with the existing harness rather than inheriting all tests.
class RecommendationFlowTests(unittest.IsolatedAsyncioTestCase):
    setUp = drawing_tests.TechnicalDrawingFlowTests.setUp
    history = drawing_tests.TechnicalDrawingFlowTests.history
    read = drawing_tests.TechnicalDrawingFlowTests.read

    async def test_review_also_supplies_recommendations_without_extra_request(self):
        issue = "Penyangga menyatu atau terpisah?"
        review = {"match": False, "critical_issues": [issue], "clarification_suggestions": [suggested(issue)]}
        reading = drawing_tests.crank_report()["drawing_reading"]
        client = FakeClient([
            response_with_calls(function_call("analyze_model_components", drawing_tests.crank_report())),
            response_with_calls(function_call("review_technical_drawing", review)),
            response_with_calls(function_call("repair_technical_drawing_plan", {"additional_dimensions": [],
                **{key: reading[key] for key in ("geometry_features", "blueprint", "critical_unknowns")}})),
            response_with_calls(function_call("review_technical_drawing", review)),
        ])
        events = [event async for event in agent.analyze_design_components(client=client, history=self.history())]
        analysis, calls = events[-1]["data"], client.calls
        reading = analysis["drawing_reading"]
        self.assertEqual(reading["status"], "needs_clarification")
        self.assertEqual(len(calls), 4, "one bounded correction; no separate request for answer recommendations")
        self.assertEqual(len(reading_questions(reading)["questions"][0]["options"]), 2)


if __name__ == "__main__":
    unittest.main()
