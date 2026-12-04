import copy
import json
import unittest

import orchestrator as agent
import test_technical_drawing as drawing_tests
from test_orchestrator_optimizations import FakeClient, function_call, response_with_calls


class BlueprintCompletionTests(unittest.IsolatedAsyncioTestCase):
    setUp = drawing_tests.TechnicalDrawingFlowTests.setUp
    history = drawing_tests.TechnicalDrawingFlowTests.history

    async def test_missing_plan_is_completed_without_retranscribing_source(self):
        report = drawing_tests.crank_report()
        blueprint = report["drawing_reading"].pop("blueprint")
        report["drawing_reading"]["blueprint"] = None
        client = FakeClient([response_with_calls(function_call("analyze_model_components", report)),
                             response_with_calls(function_call("complete_drawing_blueprint", blueprint)),
                             response_with_calls(function_call("review_technical_drawing", {"match": True, "critical_issues": []}))])
        events = [event async for event in agent.analyze_design_components(client=client, history=self.history())]
        self.assertEqual(events[-1]["data"]["drawing_reading"]["status"], "verified")
        names = [call[1].tools[0].function_declarations[0].name for call in client.calls]
        self.assertEqual(names, ["analyze_model_components", "complete_drawing_blueprint", "review_technical_drawing"])
        self.assertFalse(any(part.inline_data for content in client.calls[1][2] for part in content.parts or []), "planner reuses table, not another vision transcription")

    async def test_retry_receives_failed_report_as_well_as_error(self):
        wrong = drawing_tests.crank_report()
        wrong["drawing_reading"]["dimensions"][6]["value_mm"] = 25
        client = FakeClient([response_with_calls(function_call("analyze_model_components", copy.deepcopy(wrong))),
                             response_with_calls(function_call("analyze_model_components", drawing_tests.crank_report())),
                             response_with_calls(function_call("review_technical_drawing", {"match": True, "critical_issues": []}))])
        events = [event async for event in agent.analyze_design_components(client=client, history=self.history())]
        self.assertEqual(events[-1]["data"]["drawing_reading"]["status"], "verified")
        retry = "\n".join(part.text for content in client.calls[1][2] for part in content.parts or [] if part.text)
        self.assertIn("KESALAHAN VALIDASI", retry)
        self.assertIn(json.dumps(wrong, ensure_ascii=False), retry)

    async def test_review_correction_is_attempted_before_asking_user(self):
        report = drawing_tests.crank_report()
        client = FakeClient([response_with_calls(function_call("analyze_model_components", report)),
                             response_with_calls(function_call("review_technical_drawing", {"match": False, "critical_issues": ["Perjelas profil hub, bukan ukuran pengguna."]})),
                             response_with_calls(function_call("repair_technical_drawing_plan", {
                                 "additional_dimensions": [], **{key: report["drawing_reading"][key] for key in
                                 ("geometry_features", "blueprint", "critical_unknowns")}})),
                             response_with_calls(function_call("review_technical_drawing", {"match": True, "critical_issues": []}))])
        events = [event async for event in agent.analyze_design_components(client=client, history=self.history())]
        self.assertEqual(events[-1]["data"]["drawing_reading"]["status"], "verified")
        self.assertFalse(any(event["event"] == "clarification" for event in events))


if __name__ == "__main__":
    unittest.main()
