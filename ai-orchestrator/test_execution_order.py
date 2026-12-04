import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import orchestrator as agent
from assembly_workflow import normalize_component_analysis
from execution_order import prepare_batch
from technical_drawing import validate_reading
from test_technical_drawing import crank_report
from test_orchestrator_optimizations import FakeClient, FakeSession, function_call, response_with_calls


class BatchPreflightTests(unittest.TestCase):
    def test_finishing_a_prior_response_sketch_makes_its_native_name_available(self):
        steps = [{"tool": "sketch_finish", "args": {"doc": "D1"}},
                 {"tool": "feature_extrude", "args": {"doc": "D1", "sketch": "$last_sketch", "depthMm": 8}}]
        self.assertEqual(prepare_batch(steps), steps)
        steps[-1]["args"]["doc"] = "D2"
        with self.assertRaises(ValueError):
            prepare_batch(steps)

    def test_finishing_the_wrong_document_sketch_is_rejected_before_execution(self):
        with self.assertRaises(ValueError):
            prepare_batch([{"tool": "sketch_start", "args": {"doc": "D1"}},
                           {"tool": "sketch_finish", "args": {"doc": "D2"}}])

    def test_invalid_late_step_is_rejected_before_any_execution(self):
        for bad in ({"tool": "missing", "args": {}}, {"tool": "feature_extrude", "args": "{"},
                    {"tool": "update_task_plan", "args": {}}, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                prepare_batch([{"tool": "doc_new", "args": {}}, bad], {"doc_new", "feature_extrude"}, {"update_task_plan"})

    def test_valid_string_arguments_are_normalized_without_mutation(self):
        steps = [{"tool": "doc_new", "args": '{"name":"Part"}'}]
        self.assertEqual(prepare_batch(steps)[0]["args"], {"name": "Part"})
        self.assertIsInstance(steps[0]["args"], str)

    def test_sketch_cannot_cross_document_boundary_or_be_consumed_twice(self):
        prefix = [{"tool": "sketch_start", "args": {}}, {"tool": "sketch_finish", "args": {}}]
        for tail in ([{"tool": "doc_new", "args": {}}, {"tool": "feature_extrude", "args": {"sketch": "$last_sketch"}}],
                     [{"tool": "feature_extrude", "args": {"sketch": "$last_sketch"}}, {"tool": "feature_extrude", "args": {"sketch": "$last_sketch"}}]):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                prepare_batch(prefix + tail)

    def test_switching_with_open_sketch_or_solid_before_finish_is_rejected(self):
        for name in ("doc_new", "doc_activate", "feature_extrude", "sketch_start"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                prepare_batch([{"tool": "sketch_start", "args": {}}, {"tool": name, "args": {}}])

    def test_geometry_parent_must_be_built_first_and_steps_are_unique(self):
        report = crank_report()
        reading = report["drawing_reading"]
        reading["geometry_features"][0]["parent"] = "G_hub"
        with self.assertRaisesRegex(ValueError, "fitur induk"):
            validate_reading(reading, report["components"])
        reading["geometry_features"][0]["parent"] = None
        step = reading["blueprint"]["feature_sequence"][0]
        reading["blueprint"]["feature_sequence"].append(dict(step))
        with self.assertRaisesRegex(ValueError, "Nomor tahap"):
            validate_reading(reading, report["components"])


class ExecutionSequenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0
        self.enterContext(patch.object(agent, "generate_with_tier_fallback", offline))

    async def run_turn(self, responses, session=None, **kwargs):
        session = session or FakeSession()
        client = FakeClient(responses)
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Buat bracket mekanik")])]
        events = [e async for e in agent.execute_cad_turn(client=client, session=session, gemini_tools=[], history=history,
                     max_iterations=len(responses), **kwargs)]
        return session, client, events

    async def test_native_failure_skips_later_calls_and_plan_completion(self):
        session, _, events = await self.run_turn([response_with_calls(
            function_call("doc_new", {"name": "Bracket"}), function_call("feature_extrude", {"depthMm": 10}),
            function_call("feature_revolve", {}), function_call("update_task_plan", {"tasks": [{"id": "one", "title": "Model", "status": "done"}]}))],
            session=FakeSession(fail_on="feature_extrude"))
        self.assertNotIn("feature_revolve", [name for name, _ in session.calls])
        self.assertNotEqual(events[-1]["data"]["status"], "completed")

    async def test_next_response_can_repair_without_recreating_document(self):
        session, client, _ = await self.run_turn([
            response_with_calls(function_call("doc_new", {"name": "Bracket"}), function_call("feature_extrude", {"depthMm": 10}), function_call("feature_revolve", {})),
            response_with_calls(function_call("feature_revolve", {}), function_call("doc_rebuild", {}), function_call("model_info", {}))],
            session=FakeSession(fail_on="feature_extrude"))
        self.assertEqual(sum(name == "doc_new" for name, _ in session.calls), 1)
        self.assertEqual(sum(name == "feature_revolve" for name, _ in session.calls), 1)
        feedback = [part.function_response.response for content in client.calls[1][2] for part in content.parts or [] if part.function_response]
        self.assertTrue(any(item.get("skipped") for item in feedback))

    async def test_bad_batch_does_not_partially_create_document(self):
        session, _, _ = await self.run_turn([response_with_calls(function_call("cad_batch_execute", {"steps": [
            {"tool": "doc_new", "args": {"name": "Bracket"}}, {"tool": "feature_extrude", "args": "{"}]}))])
        self.assertNotIn("doc_new", [name for name, _ in session.calls])

    async def test_dirty_component_cannot_be_activated_away_or_closed(self):
        report = normalize_component_analysis({"components": [{"name": "Base", "quantity": 1}, {"name": "Pin", "quantity": 1}]})
        session, _, _ = await self.run_turn([response_with_calls(
            function_call("doc_new", {"name": "Base"}), function_call("feature_extrude", {"depthMm": 10}),
            function_call("doc_rebuild", {}), function_call("model_info", {}), function_call("doc_save", {"path": "Base.SLDPRT"}),
            function_call("feature_extrude", {"depthMm": 2}), function_call("doc_activate", {"doc": "Pin"}), function_call("doc_close", {}))],
            assembly_mode="assembly", component_analysis=report)
        names = [name for name, _ in session.calls]
        self.assertIn("doc_save", names)
        self.assertNotIn("doc_activate", names)
        self.assertNotIn("doc_close", names)

    async def test_openai_protocol_keeps_skipped_tool_receipts(self):
        requests = []
        async def complete(**kwargs):
            requests.append(kwargs)
            calls = [SimpleNamespace(id=str(index), function=SimpleNamespace(name=name, arguments="{}"))
                     for index, name in enumerate(("feature_extrude", "feature_revolve"))] if len(requests) == 1 else []
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=calls))]), "offline", 0
        with patch.object(agent, "generate_openai_completion", complete):
            session, _, _ = await self.run_turn([None, None], session=FakeSession(fail_on="feature_extrude"), provider="ninerouter")
        self.assertNotIn("feature_revolve", [name for name, _ in session.calls])
        receipts = [json.loads(message["content"]) for message in requests[1]["messages"] if message["role"] == "tool"]
        self.assertEqual(len(receipts), 2)
        self.assertTrue(receipts[-1]["skipped"])


if __name__ == "__main__":
    unittest.main()
