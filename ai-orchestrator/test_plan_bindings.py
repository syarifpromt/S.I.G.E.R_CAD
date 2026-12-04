import copy
import unittest

import orchestrator as agent
from technical_drawing import complete_plan_bindings, validate_reading
import test_technical_drawing as drawing_tests
from test_orchestrator_optimizations import FakeClient, function_call, response_with_calls


class PlanBindingTests(unittest.TestCase):
    def setUp(self):
        self.report = drawing_tests.crank_report()
        self.reading = self.report["drawing_reading"]
        self.step = self.reading["blueprint"]["feature_sequence"][0]

    def test_missing_source_bindings_are_completed_without_changing_dimensions(self):
        for key in ("depthMm", "webDepthMm"):
            self.step["dimension_bindings"].pop(key)
            self.step["key_dimensions"].pop(key)
        original = copy.deepcopy(self.reading)
        with self.assertRaises(ValueError):
            validate_reading(self.reading, self.report["components"])
        fixed = complete_plan_bindings(self.reading)
        self.assertEqual(validate_reading(fixed, self.report["components"])["status"], "awaiting_review")
        self.assertEqual(fixed["dimensions"], original["dimensions"])
        self.assertEqual(self.reading, original)
        step = fixed["blueprint"]["feature_sequence"][0]
        self.assertEqual(step["key_dimensions"]["source_D7"], 85)
        self.assertEqual(step["key_dimensions"]["source_D8"], 25)

    def test_bad_source_number_is_not_repaired_by_guessing(self):
        self.reading["dimensions"][6]["value_mm"] = 25
        with self.assertRaises(ValueError):
            complete_plan_bindings(self.reading)

    def test_existing_wrong_parameter_is_not_overwritten(self):
        self.step["key_dimensions"]["depthMm"] = 25
        fixed = complete_plan_bindings(self.reading)
        self.assertEqual(fixed["blueprint"]["feature_sequence"][0]["key_dimensions"]["depthMm"], 25)
        with self.assertRaises(ValueError):
            validate_reading(fixed, self.report["components"])

    def test_hub_axial_thickness_alias_keeps_source_value(self):
        hub = self.reading["geometry_features"][1]
        hub["dimension_refs"]["thickness"] = hub["dimension_refs"].pop("length")
        fixed = complete_plan_bindings(self.reading)
        self.assertEqual(fixed["geometry_features"][1]["dimension_refs"]["length"], "D7")
        self.assertEqual(validate_reading(fixed, self.report["components"])["status"], "awaiting_review")

    def test_missing_geometry_cannot_be_hidden_by_completing_parameters(self):
        self.step["geometry_ids"].remove("G_web")
        with self.assertRaises(ValueError):
            validate_reading(complete_plan_bindings(self.reading), self.report["components"])


class PlanBindingFlowTests(unittest.IsolatedAsyncioTestCase):
    setUp = drawing_tests.TechnicalDrawingFlowTests.setUp
    history = drawing_tests.TechnicalDrawingFlowTests.history

    async def test_missing_bindings_do_not_require_second_vision_read(self):
        report = drawing_tests.crank_report()
        step = report["drawing_reading"]["blueprint"]["feature_sequence"][0]
        step["dimension_bindings"].pop("depthMm")
        step["key_dimensions"].pop("depthMm")
        client = FakeClient([response_with_calls(function_call("analyze_model_components", report)),
                             response_with_calls(function_call("review_technical_drawing", {"match": True, "critical_issues": []}))])
        events = [event async for event in agent.analyze_design_components(client=client, history=self.history())]
        self.assertEqual(events[-1]["data"]["drawing_reading"]["status"], "verified")
        self.assertEqual(len(client.calls), 2)


if __name__ == "__main__":
    unittest.main()
