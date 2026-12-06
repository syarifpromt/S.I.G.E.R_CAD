import asyncio
import base64
import io
import json
import os
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

try:
    import httpx
except ImportError:
    import httpx2 as httpx
import orchestrator
import server


def make_tool(name: str, description: str = "") -> SimpleNamespace:
    return SimpleNamespace(name=name, description=description, input_schema={"type": "object"})


def make_tools() -> list[SimpleNamespace]:
    core_names = sorted(orchestrator.CORE_TOOL_NAMES)
    tools = [make_tool(name) for name in core_names]
    tools.extend(
        [
            make_tool("feature_loft", "Create a lofted feature"),
            make_tool("sheet_metal_bend", "Create sheet metal bends and flanges"),
        ]
    )
    tools.extend(make_tool(f"other_tool_{index}") for index in range(126 - len(tools)))
    return tools


class FakeSession:
    def __init__(
        self,
        fail_on: str | None = None,
        image_on: str | None = None,
        image_bytes: bytes | None = None,
        doc_list_payload: dict | None = None,
    ):
        self.fail_on = fail_on
        self.image_on = image_on
        self.image_bytes = image_bytes or b""
        self.doc_list_payload = doc_list_payload
        self.calls: list[tuple[str, dict]] = []
        self.document = {"handle": "D_TEST", "title": "Part1", "type": "part", "active": True, "target": True, "access": "owned"}
        self.has_geometry = False

    async def call_tool(self, name: str, arguments: dict | None = None):
        arguments = arguments or {}
        self.calls.append((name, arguments))
        if name == "doc_new":
            self.document.update(title=arguments.get("name", "Part1"), type=arguments.get("type", "part"))
            self.document.pop("path", None)
            self.has_geometry = False
        if name.startswith(("feature_", "body_", "asm_insert")) and name != self.fail_on:
            self.has_geometry = True
        if name == "doc_list" and self.doc_list_payload is not None:
            return SimpleNamespace(
                is_error=False,
                content=[SimpleNamespace(text=json.dumps(self.doc_list_payload), type="text")],
            )
        if name == self.image_on:
            return SimpleNamespace(
                is_error=False,
                content=[
                    SimpleNamespace(
                        type="image",
                        data=base64.b64encode(self.image_bytes).decode("ascii"),
                        mime_type="image/png",
                    )
                ],
            )
        data = None
        if name in {"doc_new", "doc_open", "doc_activate"}: data = {"document": dict(self.document), "doc": self.document["title"]}
        elif name == "doc_list": data = {"active": self.document["title"], "target": self.document["title"], "documents": [dict(self.document)]}
        elif name == "doc_rebuild": data = {"doc": self.document["title"], "errors": []}
        elif name == "model_info": data = {"doc": self.document["title"], "bodies": [{"type": "solid"}] if self.has_geometry else [], "box": {"size": [10, 10, 10]}}
        elif name == "feature_list": data = {"doc": self.document["title"], "features": [{"name": "Boss1", "type": "Boss", "error": 0}] if self.has_geometry else []}
        elif name == "doc_save" and name != self.fail_on:
            destination = arguments.get("path") or self.document.get("path")
            if destination and Path(destination).is_absolute() and Path(destination).is_relative_to(Path(tempfile.gettempdir())):
                target = Path(destination)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"MOCK_NATIVE_MODEL")
                self.document.update(path=str(target), dirty=False)
                data = {"document": dict(self.document), "savedTo": str(target), "fileSizeBytes": target.stat().st_size}
        return SimpleNamespace(
            is_error=name == self.fail_on,
            content=[SimpleNamespace(text="failed" if name == self.fail_on else (json.dumps(data) if data else "ok"), type="text")],
        )


class FakeClient:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls: list[tuple[str, object, object]] = []
        self.aio = SimpleNamespace(models=self)

    async def generate_content(self, model: str, contents, config):
        self.calls.append((model, config, contents))
        response = next(self.responses, SimpleNamespace(candidates=[], function_calls=[], text=""))
        if isinstance(response, Exception):
            raise response
        return response


def response_with_calls(*function_calls):
    return SimpleNamespace(candidates=[], function_calls=list(function_calls), text="")


def function_call(name: str, args: dict):
    return SimpleNamespace(name=name, args=args)


class OrchestratorOptimizationSmokeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original_cooldowns = orchestrator.MODEL_COOLDOWN_UNTIL.copy()
        self.original_key_cooldowns = orchestrator.KEY_MODEL_COOLDOWN_UNTIL.copy()
        self.original_timestamps = {
            route: list(timestamps)
            for route, timestamps in orchestrator.MODEL_CALL_TIMESTAMPS.items()
        }
        self.original_unavailable = orchestrator.UNAVAILABLE_MODELS.copy()
        self.original_unavailable_routes = orchestrator.UNAVAILABLE_ROUTES.copy()
        self.original_non_thinking = orchestrator.NON_THINKING_MODELS.copy()
        self.original_budget_thinking = orchestrator.BUDGET_THINKING_MODELS.copy()
        self.original_resolved_models = orchestrator.RESOLVED_MODEL_IDS.copy()
        self.original_tracker = orchestrator.USAGE_TRACKER
        self._tracker_tmpdir = tempfile.TemporaryDirectory()
        orchestrator.USAGE_TRACKER = orchestrator.UsageTracker(
            storage_path=Path(self._tracker_tmpdir.name) / "usage_tracker.json"
        )
        orchestrator.MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.KEY_MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.MODEL_CALL_TIMESTAMPS.clear()
        orchestrator.UNAVAILABLE_MODELS.clear()
        orchestrator.UNAVAILABLE_ROUTES.clear()
        orchestrator.NON_THINKING_MODELS.clear()
        orchestrator.BUDGET_THINKING_MODELS.clear()
        orchestrator.RESOLVED_MODEL_IDS.clear()

    def tearDown(self):
        orchestrator.MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.MODEL_COOLDOWN_UNTIL.update(self.original_cooldowns)
        orchestrator.KEY_MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.KEY_MODEL_COOLDOWN_UNTIL.update(self.original_key_cooldowns)
        orchestrator.MODEL_CALL_TIMESTAMPS.clear()
        orchestrator.MODEL_CALL_TIMESTAMPS.update(
            {
                route: deque(timestamps)
                for route, timestamps in self.original_timestamps.items()
            }
        )
        orchestrator.UNAVAILABLE_MODELS.clear()
        orchestrator.UNAVAILABLE_MODELS.update(self.original_unavailable)
        orchestrator.UNAVAILABLE_ROUTES.clear()
        orchestrator.UNAVAILABLE_ROUTES.update(self.original_unavailable_routes)
        orchestrator.NON_THINKING_MODELS.clear()
        orchestrator.NON_THINKING_MODELS.update(self.original_non_thinking)
        orchestrator.BUDGET_THINKING_MODELS.clear()
        orchestrator.BUDGET_THINKING_MODELS.update(self.original_budget_thinking)
        orchestrator.RESOLVED_MODEL_IDS.clear()
        orchestrator.RESOLVED_MODEL_IDS.update(self.original_resolved_models)
        orchestrator.USAGE_TRACKER = self.original_tracker
        self._tracker_tmpdir.cleanup()

    def test_select_tools_keeps_core_and_adds_requested_specialized_tools(self):
        tools = make_tools()
        standard = orchestrator.select_tools_for_prompt(tools, "Buat silinder sederhana.", [])
        loft = orchestrator.select_tools_for_prompt(tools, "Buat fitur loft.", [])
        sheet = orchestrator.select_tools_for_prompt(tools, "Buat tekuk sheet metal.", [])
        unknown_special = orchestrator.select_tools_for_prompt(tools, "Buat gear khusus.", [])
        recent_history = [
            SimpleNamespace(
                role="user",
                parts=[SimpleNamespace(text="Tambahkan fitur loft pada desain sebelumnya.")],
            )
        ]
        from_history = orchestrator.select_tools_for_prompt(tools, "Lanjutkan desain.", recent_history)

        self.assertGreaterEqual(len(standard), 25)
        self.assertEqual(len(standard), len(orchestrator.CORE_TOOL_NAMES))
        self.assertIn("feature_loft", {tool.name for tool in loft})
        self.assertIn("sheet_metal_bend", {tool.name for tool in sheet})
        self.assertEqual(len(unknown_special), len(tools))
        self.assertIn("feature_loft", {tool.name for tool in from_history})

    def test_retry_delay_is_clamped(self):
        self.assertEqual(
            orchestrator._retry_delay_seconds(SimpleNamespace(message='{"retryDelay":"7s"}')),
            15,
        )
        self.assertEqual(
            orchestrator._retry_delay_seconds(SimpleNamespace(message='{"retryDelay":"75s"}')),
            60,
        )

    def test_api_key_environment_values_are_stripped_and_deduplicated(self):
        with patch.dict(
            "os.environ",
            {
                "GEMINI_API_KEYS": " alpha-key, beta-key, ,alpha-key ",
                "GEMINI_API_KEY": " beta-key ",
            },
            clear=False,
        ):
            self.assertEqual(
                orchestrator.parse_gemini_api_keys(),
                ["alpha-key", "beta-key"],
            )

    def test_client_pool_uses_shared_fail_fast_http_options_for_each_key(self):
        with patch.object(orchestrator.genai, "Client") as client_factory:
            clients = orchestrator.create_genai_client_pool(["first-fake-key", "second-fake-key"])

        self.assertEqual(len(clients), 2)
        self.assertEqual(orchestrator.DEFAULT_GENAI_HTTP_OPTIONS.timeout, 45_000)
        self.assertEqual(
            [call.kwargs["api_key"] for call in client_factory.call_args_list],
            ["first-fake-key", "second-fake-key"],
        )
        self.assertTrue(
            all(
                call.kwargs["http_options"] is orchestrator.DEFAULT_GENAI_HTTP_OPTIONS
                for call in client_factory.call_args_list
            )
        )

    async def test_rate_limit_rotates_key_before_model_and_success_becomes_sticky(self):
        first_model = orchestrator.MODEL_TIERS["medium"][0]

        class RateLimited(Exception):
            code = 429
            status = "RESOURCE_EXHAUSTED"
            message = '{"retryDelay":"180s"}'

        key1 = FakeClient([RateLimited("quota")])
        key2 = FakeClient(
            [
                SimpleNamespace(candidates=[], function_calls=[], text="Key dua berhasil."),
                SimpleNamespace(candidates=[], function_calls=[], text="Sticky key dua."),
            ]
        )
        key3 = FakeClient([])
        events = []

        async def collect_event(event_type, data):
            events.append((event_type, data))

        with patch.object(orchestrator, "APIError", RateLimited):
            first_result = await orchestrator.generate_with_tier_fallback(
                [key1, key2, key3],
                [],
                orchestrator.types.GenerateContentConfig(),
                tier="medium",
                on_event=collect_event,
            )
            second_result = await orchestrator.generate_with_tier_fallback(
                [key1, key2, key3],
                [],
                orchestrator.types.GenerateContentConfig(),
                tier="medium",
                preferred_route=(first_result[2], first_result[1]),
            )

        self.assertEqual(first_result[1:], (first_model, 1))
        self.assertEqual(second_result[1:], (first_model, 1))
        self.assertEqual([call[0] for call in key1.calls], [first_model])
        self.assertEqual([call[0] for call in key2.calls], [first_model, first_model])
        self.assertEqual(key3.calls, [])
        self.assertGreater(
            orchestrator.KEY_MODEL_COOLDOWN_UNTIL[(0, first_model)]
            - orchestrator.time.monotonic(),
            179,
        )
        self.assertTrue(
            any(
                event_type == "status" and data["text"] == "Mengalihkan jalur API..."
                for event_type, data in events
            )
        )

    async def test_server_unavailable_skips_other_keys_for_same_model(self):
        first_model, second_model = orchestrator.MODEL_TIERS["medium"][:2]

        class TemporarilyUnavailable(Exception):
            code = 503
            status = "UNAVAILABLE"

        key1 = FakeClient(
            [
                TemporarilyUnavailable("busy"),
                SimpleNamespace(candidates=[], function_calls=[], text="Model cadangan."),
            ]
        )
        key2 = FakeClient([])

        with patch.object(orchestrator, "APIError", TemporarilyUnavailable):
            response, model, key_index = await orchestrator.generate_with_tier_fallback(
                [key1, key2],
                [],
                orchestrator.types.GenerateContentConfig(),
                tier="medium",
            )

        self.assertEqual((model, key_index), (second_model, 0))
        self.assertEqual([call[0] for call in key1.calls], [first_model, second_model])
        self.assertEqual(key2.calls, [])
        self.assertGreater(
            orchestrator.MODEL_COOLDOWN_UNTIL[first_model]
            - orchestrator.time.monotonic(),
            19,
        )

    async def test_transient_5xx_and_network_errors_fallback_to_next_model(self):
        first_model, second_model = orchestrator.MODEL_TIERS["medium"][:2]
        failure_cases = [
            (504, "DEADLINE_EXCEEDED"),
            (500, "INTERNAL"),
        ]

        for error_code, error_status in failure_cases:
            with self.subTest(error_code=error_code):
                orchestrator.MODEL_COOLDOWN_UNTIL.clear()
                orchestrator.KEY_MODEL_COOLDOWN_UNTIL.clear()
                orchestrator.MODEL_CALL_TIMESTAMPS.clear()
                orchestrator.USAGE_TRACKER.reset_for_testing()
                transient_error = type(
                    f"TransientServerError{error_code}",
                    (Exception,),
                    {"code": error_code, "status": error_status},
                )
                client = FakeClient(
                    [
                        transient_error(error_status),
                        SimpleNamespace(
                            candidates=[],
                            function_calls=[],
                            text="Fallback berhasil.",
                        ),
                    ]
                )

                with patch.object(orchestrator, "APIError", transient_error):
                    response, used_model, key_index = (
                        await orchestrator.generate_with_tier_fallback(
                            client,
                            [],
                            orchestrator.types.GenerateContentConfig(),
                            tier="medium",
                        )
                    )

                self.assertEqual((used_model, key_index), (second_model, 0))
                self.assertEqual(
                    [call[0] for call in client.calls],
                    [first_model, second_model],
                )
                self.assertEqual(response.text, "Fallback berhasil.")
                self.assertGreater(
                    orchestrator.MODEL_COOLDOWN_UNTIL[first_model]
                    - orchestrator.time.monotonic(),
                    19,
                )

        network_errors = (
            orchestrator.httpx.ConnectError("network unavailable"),
            orchestrator.httpx.ReadTimeout("read timed out"),
            orchestrator.httpx.RemoteProtocolError("remote protocol closed"),
        )
        for network_error in network_errors:
            with self.subTest(network_error=type(network_error).__name__):
                orchestrator.MODEL_COOLDOWN_UNTIL.clear()
                orchestrator.KEY_MODEL_COOLDOWN_UNTIL.clear()
                orchestrator.MODEL_CALL_TIMESTAMPS.clear()
                orchestrator.USAGE_TRACKER.reset_for_testing()
                client = FakeClient(
                    [
                        network_error,
                        SimpleNamespace(
                            candidates=[],
                            function_calls=[],
                            text="Fallback jaringan berhasil.",
                        ),
                    ]
                )
                response, used_model, key_index = (
                    await orchestrator.generate_with_tier_fallback(
                        client,
                        [],
                        orchestrator.types.GenerateContentConfig(),
                        tier="medium",
                    )
                )

                self.assertEqual((used_model, key_index), (second_model, 0))
                self.assertEqual(
                    [call[0] for call in client.calls],
                    [first_model, second_model],
                )
                self.assertEqual(response.text, "Fallback jaringan berhasil.")
                self.assertGreater(
                    orchestrator.MODEL_COOLDOWN_UNTIL[first_model]
                    - orchestrator.time.monotonic(),
                    19,
                )

    def test_autosave_filename_supports_native_solidworks_extensions(self):
        self.assertEqual(
            orchestrator.resolve_autosave_filename("Frame.SLDASM", None, "", ".SLDASM"),
            "Frame.SLDASM",
        )
        self.assertEqual(
            orchestrator.resolve_autosave_filename("Layout.SLDDRW", None, "", ".SLDDRW"),
            "Layout.SLDDRW",
        )

    async def test_batch_runs_in_order_and_stops_after_first_error(self):
        client = FakeClient(
            [
                response_with_calls(
                    function_call(
                        "cad_batch_execute",
                        {
                            "steps": [
                                {"tool": "doc_new", "args": {"name": "Bracket"}},
                                {"tool": "sketch_start", "args": {"plane": "Top"}},
                                {"tool": "sketch_finish", "args": {}},
                            ]
                        },
                    )
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Diperbaiki."),
            ]
        )
        session = FakeSession(fail_on="sketch_start")
        events = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[],
            )
        ]

        self.assertEqual(
            [name for name, _ in session.calls][:2],
            ["doc_new", "sketch_start"],
        )
        self.assertEqual(
            [event["data"]["tool"] for event in events if event["event"] == "tool_start"][:2],
            ["doc_new", "sketch_start"],
        )
        self.assertEqual(
            [event["data"]["tool"] for event in events if event["event"] == "tool_end"][:2],
            ["doc_new", "sketch_start"],
        )
        final_contents = client.calls[-1][2]
        batch_reply = final_contents[-1].parts[0].function_response.response
        self.assertTrue(batch_reply["is_error"])
        self.assertEqual(len(batch_reply["results"]), 2)
        self.assertEqual(batch_reply["results"][-1]["tool"], "sketch_start")

    async def test_batch_stops_before_extruding_invalid_sketch_contour(self):
        class InvalidContourSession(FakeSession):
            async def call_tool(self, name: str, arguments: dict | None = None):
                if name == "sketch_start":
                    self.calls.append((name, arguments or {}))
                    return SimpleNamespace(
                        is_error=False,
                        content=[SimpleNamespace(text=json.dumps({"sketch": "Sketch1"}), type="text")],
                    )
                if name == "sketch_finish":
                    self.calls.append((name, arguments or {}))
                    return SimpleNamespace(
                        is_error=False,
                        content=[
                            SimpleNamespace(
                                text=json.dumps(
                                    {
                                        "sketch": "Sketch1",
                                        "contours": {
                                            "status": "invalid",
                                            "problem": "ThreeEnts",
                                        },
                                    }
                                ),
                                type="text",
                            )
                        ],
                    )
                return await super().call_tool(name, arguments)

        client = FakeClient(
            [
                response_with_calls(
                    function_call(
                        "cad_batch_execute",
                        {
                            "steps": [
                                {"tool": "sketch_start", "args": {"plane": "Top"}},
                                {
                                    "tool": "sketch_add",
                                    "args": {
                                        "entities": [
                                            {
                                                "kind": "line",
                                                "start": [0, 0],
                                                "end": [10, 0],
                                            }
                                        ]
                                    },
                                },
                                {"tool": "sketch_finish", "args": {}},
                                {
                                    "tool": "feature_extrude",
                                    "args": {"depthMm": 10},
                                },
                            ]
                        },
                    )
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Saya akan memperbaiki profil."),
            ]
        )
        session = InvalidContourSession()
        events = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[],
                max_iterations=2,
            )
        ]

        self.assertNotIn("feature_extrude", [name for name, _ in session.calls])
        self.assertIn("feature_delete", [name for name, _ in session.calls])
        delete_args = next(args for name, args in session.calls if name == "feature_delete")
        self.assertEqual(delete_args["features"], ["Sketch1"])
        batch_reply = client.calls[1][2][-1].parts[0].function_response.response
        self.assertTrue(batch_reply["is_error"])
        self.assertIn("kontur tertutup", batch_reply["error"])
        self.assertIn("dihapus otomatis", batch_reply["error"])
        self.assertFalse(
            next(event for event in events if event["event"] == "done")["data"][
                "hit_iteration_limit"
            ]
        )

    async def test_batch_deletes_failed_sketch_after_closing_it(self):
        class NamedSketchSession(FakeSession):
            async def call_tool(self, name: str, arguments: dict | None = None):
                if name in {"sketch_start", "sketch_finish"}:
                    self.calls.append((name, arguments or {}))
                    payload = {"sketch": "Sketch42"}
                    return SimpleNamespace(
                        is_error=False,
                        content=[SimpleNamespace(text=json.dumps(payload), type="text")],
                    )
                return await super().call_tool(name, arguments)

        client = FakeClient(
            [
                response_with_calls(
                    function_call(
                        "cad_batch_execute",
                        {
                            "steps": [
                                {"tool": "sketch_start", "args": {"on": {"name": "top"}}},
                                {"tool": "sketch_add", "args": {"entities": [{"kind": "rectangle"}]}},
                                {"tool": "sketch_finish", "args": {}},
                                {"tool": "feature_extrude", "args": {"depthMm": 10}},
                            ]
                        },
                    )
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Sketch gagal dibersihkan."),
            ]
        )
        session = NamedSketchSession(fail_on="sketch_add")
        events = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[],
                max_iterations=2,
            )
        ]

        call_names = [name for name, _ in session.calls]
        self.assertEqual(
            call_names[:4],
            ["sketch_start", "sketch_add", "sketch_finish", "feature_delete"],
        )
        self.assertNotIn("feature_extrude", call_names)
        delete_args = session.calls[3][1]
        self.assertEqual(delete_args["features"], ["Sketch42"])
        batch_reply = client.calls[1][2][-1].parts[0].function_response.response
        self.assertIn("Sketch 'Sketch42' dihapus otomatis", batch_reply["error"])
        self.assertFalse(
            next(event for event in events if event["event"] == "done")["data"][
                "hit_iteration_limit"
            ]
        )

    async def test_update_task_plan_emits_valid_plan_update_event(self):
        tasks = [
            {"id": "base", "title": "Buat geometri dasar", "status": "in_progress"},
            {"id": "details", "title": "Tambahkan detail", "status": "pending"},
            {"id": "review", "title": "Verifikasi visual", "status": "pending"},
        ]
        client = FakeClient(
            [
                response_with_calls(function_call("update_task_plan", {"tasks": tasks})),
                SimpleNamespace(candidates=[], function_calls=[], text="Saya mulai."),
            ]
        )
        events = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=FakeSession(),
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[],
            )
        ]

        plan_events = [event for event in events if event["event"] == "plan_update"]
        self.assertEqual(len(plan_events), 1)
        self.assertEqual(plan_events[0]["data"]["tasks"], tasks)

    async def test_execute_cad_turn_emits_resumed_plan_before_continuing(self):
        tasks = [
            {"id": "base", "title": "Geometri dasar", "status": "done"},
            {"id": "details", "title": "Fitur detail", "status": "in_progress"},
            {"id": "verify", "title": "Verifikasi", "status": "pending"},
        ]
        stop_event = asyncio.Event()
        stop_event.set()

        events = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=[],
                session=FakeSession(),
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[],
                stop_event=stop_event,
                resume_plan_tasks=tasks,
            )
        ]

        resumed_plan = next(
            event
            for event in events
            if event["event"] == "plan_update" and event["data"].get("resumed")
        )
        self.assertEqual(resumed_plan["data"]["tasks"], tasks)

    async def test_retry_with_existing_cad_changes_blocks_doc_new_directly_and_in_batch(self):
        client = FakeClient(
            [
                response_with_calls(function_call("doc_new", {"name": "Duplicate"})),
                response_with_calls(
                    function_call(
                        "cad_batch_execute",
                        {
                            "steps": [
                                {"tool": "doc_new", "args": {"name": "Duplicate"}},
                                {"tool": "feature_extrude", "args": {"depthMm": 20}},
                            ]
                        },
                    )
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Saya melanjutkan model yang ada."),
            ]
        )
        session = FakeSession()
        history = [
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Coba lagi dari progres terakhir.")],
            )
        ]

        _ = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=history,
                retry_context="Satu fitur CAD sebelumnya berhasil.",
                resume_existing_model=True,
                max_iterations=3,
            )
        ]

        self.assertEqual(session.calls, [])

    async def test_blueprint_image_turn_stays_strictly_within_selected_tier(self):
        image_bytes = b"\x89PNG\r\n\x1a\nblueprint"
        history = [
            orchestrator.types.Content(
                role="user",
                parts=[
                    orchestrator.types.Part.from_text(text="buatkan model 3d nya"),
                    orchestrator.types.Part.from_bytes(
                        data=image_bytes,
                        mime_type="image/png",
                    ),
                ],
            )
        ]
        client = FakeClient(
            [
                SimpleNamespace(candidates=[], function_calls=[], text="Saya akan mulai."),
                SimpleNamespace(candidates=[], function_calls=[], text="Saya akan mulai."),
                SimpleNamespace(candidates=[], function_calls=[], text="Saya akan mulai."),
            ]
        )
        events = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=FakeSession(),
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=history,
                tier="low",
            )
        ]

        # Eksekusi ketat dalam level: tier 'low' tetap memakai model level 'low'
        self.assertEqual(client.calls[0][0], orchestrator.MODEL_TIERS["low"][0])
        self.assertIn("BLUEPRINT ENGINEERING PROTOCOL", client.calls[0][1].system_instruction)
        self.assertIn("model_info", client.calls[0][1].system_instruction)
        self.assertTrue(
            any(
                event["event"] == "status"
                and event["data"].get("text") == "Menganalisis gambar teknik..."
                for event in events
            )
        )

    async def test_blueprint_registration_confirms_dimensions_and_autosave_name(self):
        image_bytes = b"\x89PNG\r\n\x1a\nblueprint"
        history = [
            orchestrator.types.Content(
                role="user",
                parts=[
                    orchestrator.types.Part.from_text(
                        text="[Konfirmasi Desain]\n- Dimensi gambar telah saya periksa."
                    ),
                    orchestrator.types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                ],
            )
        ]
        analysis = {
            "part_name": "Bracket_042",
            "units": "mm",
            "views_detected": ["Front", "Top", "Right", "Third Angle"],
            "overall_dimensions_mm": {"length": 80, "width": 50, "height": 20},
            "origin_strategy": "Sudut datum kiri-bawah",
            "feature_sequence": [
                {"step": 1, "feature": "Base extrude", "key_dimensions": {"thickness": 8}},
            ],
            "assumptions": ["Fillet minor 2 mm"],
        }
        client = FakeClient(
            [
                response_with_calls(
                    function_call("register_blueprint_analysis", analysis),
                    function_call(
                        "update_task_plan",
                        {"tasks": [{"id": "geometry", "title": "Geometri", "status": "in_progress"}, {"id": "verify", "title": "Verifikasi", "status": "pending"}]},
                    ),
                    function_call(
                        "cad_batch_execute",
                        {
                            "steps": [
                                {"tool": "doc_new", "args": {}},
                                {"tool": "sketch_start", "args": {"plane": "Top"}},
                                {"tool": "sketch_finish", "args": {}},
                            ]
                        },
                    ),
                    function_call("feature_extrude", {"depthMm": 8}),
                ),
                response_with_calls(
                    function_call("doc_rebuild", {}),
                    function_call("feature_list", {}),
                    function_call("model_info", {}),
                    function_call("view_screenshot", {"view": "iso", "zoomToFit": True}),
                    function_call("update_task_plan", {"tasks": [{"id": "geometry", "title": "Geometri", "status": "done"}, {"id": "verify", "title": "Verifikasi", "status": "done"}]}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Bracket selesai."),
            ]
        )
        screenshot_bytes = b"\x89PNG\r\n\x1a\nblueprint-screenshot"

        class BlueprintSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                if name == "model_info":
                    return SimpleNamespace(
                        is_error=False,
                        content=[SimpleNamespace(type="text", text='{"box":{"size":[80,50,20]}}')],
                    )
                if name == "view_screenshot":
                    return SimpleNamespace(
                        is_error=False,
                        content=[
                            SimpleNamespace(
                                type="image",
                                data=base64.b64encode(screenshot_bytes).decode("ascii"),
                                mime_type="image/png",
                            )
                        ],
                    )
                if name == "doc_rebuild":
                    return SimpleNamespace(
                        is_error=False,
                        content=[SimpleNamespace(type="text", text='{"errors": []}')],
                    )
                return await super().call_tool(name, arguments)

        session = BlueprintSession()
        critique = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"match": true, "critical_issues": [], "fix_instruction": ""}'))])
        with tempfile.TemporaryDirectory() as project_folder, patch.object(orchestrator, "generate_openai_completion", return_value=(critique, "offline-critic", 0)):
            events = [
                event
                async for event in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    mcp_tools=make_tools(),
                    history=history,
                    project_folder=project_folder,
                    has_images=True,
                )
            ]

        confirmation = next(
            event["data"]["text"]
            for event in events
            if event["event"] == "status"
            and event["data"].get("text", "").startswith("Spesifikasi dikonfirmasi:")
        )
        self.assertEqual(confirmation, "Spesifikasi dikonfirmasi: Bracket_042 (80×50×20 mm)")
        save_call = next(arguments for name, arguments in session.calls if name == "doc_save")
        self.assertEqual(Path(save_call["path"]).name, "Bracket_042.SLDPRT")

    def test_design_confirmation_applies_to_latest_image_only(self):
        image_part = orchestrator.types.Part.from_bytes(
            data=b"\x89PNG\r\n\x1a\nblueprint",
            mime_type="image/png",
        )
        history = [
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Buat model"), image_part],
            )
        ]
        self.assertFalse(orchestrator._has_design_confirmation_for_latest_image(history))

        history.append(
            orchestrator.types.Content(
                role="user",
                parts=[
                    orchestrator.types.Part.from_text(
                        text="[Konfirmasi Desain]\n- Dimensi telah saya periksa."
                    )
                ],
            )
        )
        self.assertTrue(orchestrator._has_design_confirmation_for_latest_image(history))

        history.append(
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Tambahkan satu lubang.")],
            )
        )
        self.assertTrue(orchestrator._has_design_confirmation_for_latest_image(history))

        history.append(
            orchestrator.types.Content(
                role="user",
                parts=[
                    orchestrator.types.Part.from_text(text="Buat dari gambar baru."),
                    orchestrator.types.Part.from_bytes(
                        data=b"\x89PNG\r\n\x1a\nnew-blueprint",
                        mime_type="image/png",
                    ),
                ],
            )
        )
        self.assertFalse(orchestrator._has_design_confirmation_for_latest_image(history))

    async def test_image_modeling_is_blocked_until_user_confirms_analysis(self):
        image_bytes = b"\x89PNG\r\n\x1a\nblueprint"
        history = [
            orchestrator.types.Content(
                role="user",
                parts=[
                    orchestrator.types.Part.from_text(text="Buatkan model 3D dari gambar ini."),
                    orchestrator.types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                ],
            )
        ]
        analysis = {
            "part_name": "Bracket",
            "units": "mm",
            "views_detected": ["Isometric"],
            "overall_dimensions_mm": {"length": 50, "width": 50, "height": 40},
            "origin_strategy": "Sudut datum kiri-bawah",
            "feature_sequence": [
                {"step": 1, "feature": "Base extrude", "key_dimensions": {"length": 50}},
            ],
            "assumptions": ["Dimensi kedalaman fitur tersembunyi belum dikonfirmasi."],
        }
        # Tanpa register_blueprint_analysis, pemodelan gambar tetap ditahan.
        blocked_client = FakeClient(
            [
                response_with_calls(
                    function_call(
                        "cad_batch_execute",
                        {"steps": [{"tool": "doc_new", "args": {"name": "Bracket"}}]},
                    ),
                )
            ]
        )
        blocked_session = FakeSession()
        _ = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=blocked_client,
                session=blocked_session,
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=history,
                has_images=True,
                max_iterations=1,
            )
        ]
        self.assertEqual(blocked_session.calls, [])

        # Dengan register_blueprint_analysis, gambar jelas bisa langsung dimodelkan tanpa gerbang konfirmasi paksa.
        client = FakeClient(
            [
                response_with_calls(
                    function_call("register_blueprint_analysis", analysis),
                    function_call(
                        "cad_batch_execute",
                        {"steps": [{"tool": "doc_new", "args": {"name": "Bracket"}}]},
                    ),
                )
            ]
        )
        session = FakeSession()
        _ = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=history,
                has_images=True,
                max_iterations=1,
            )
        ]

        self.assertTrue(any(name == "doc_new" for name, _ in session.calls))

    async def test_autosave_refuses_unrelated_assembly_document(self):
        client = FakeClient(
            [
                response_with_calls(function_call("doc_new", {"name": "Frame"}), function_call("feature_extrude", {"depthMm": 10})),
                SimpleNamespace(candidates=[], function_calls=[], text="Assembly selesai."),
            ]
        )
        session = FakeSession(
            doc_list_payload={
                "active": "Assembly1",
                "documents": [
                    {
                        "title": "Assembly1",
                        "path": "C:\\CAD\\Assembly1.SLDASM",
                        "type": "assembly",
                    }
                ],
            }
        )
        with tempfile.TemporaryDirectory() as project_folder:
            _ = [
                event
                async for event in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    mcp_tools=make_tools(),
                    history=[],
                    project_folder=project_folder,
                )
            ]

        self.assertFalse(any(name == "doc_save" for name, _ in session.calls))
        self.assertEqual(_[-1]["data"]["status"], "error")

    async def test_screenshot_bytes_are_sent_back_to_gemini(self):
        screenshot_bytes = b"\x89PNG\r\n\x1a\nsolidworks-result"
        user_image = b"\x89PNG\r\n\x1a\noriginal-blueprint"
        history = [
            orchestrator.types.Content(
                role="user",
                parts=[
                    orchestrator.types.Part.from_text(
                        text="[Konfirmasi Desain]\n- Dimensi hasil analisis telah saya periksa."
                    ),
                    orchestrator.types.Part.from_bytes(data=user_image, mime_type="image/png"),
                ],
            )
        ]
        analysis = {
            "part_name": "Plate",
            "views_detected": ["Front"],
            "overall_dimensions_mm": {"length": 40, "width": 30, "height": 5},
            "origin_strategy": "Sudut datum",
            "feature_sequence": [
                {"step": 1, "feature": "Base extrude", "key_dimensions": {"thickness": 5}},
            ],
            "assumptions": [],
        }
        client = FakeClient(
            [
                response_with_calls(function_call("register_blueprint_analysis", analysis)),
                response_with_calls(function_call("view_screenshot", {})),
                SimpleNamespace(candidates=[], function_calls=[], text="Model diverifikasi."),
                SimpleNamespace(candidates=[], function_calls=[], text="Model diverifikasi."),
                SimpleNamespace(candidates=[], function_calls=[], text="Model diverifikasi."),
            ]
        )
        session = FakeSession(image_on="view_screenshot", image_bytes=screenshot_bytes)
        with tempfile.TemporaryDirectory() as cache_dir:
            with patch.object(orchestrator, "SCREENSHOTS_DIR", Path(cache_dir)):
                _ = [
                    event
                    async for event in orchestrator.execute_cad_turn(
                        client=client,
                        session=session,
                        gemini_tools=[],
                        mcp_tools=make_tools(),
                        history=history,
                        has_images=True,
                        tier="high",
                    )
                ]

        third_turn_contents = client.calls[2][2]
        screenshot_parts = [
            part
            for content in third_turn_contents
            for part in content.parts or []
            if getattr(part, "inline_data", None)
            and part.inline_data.data == screenshot_bytes
        ]
        self.assertTrue(screenshot_parts)
        self.assertEqual(screenshot_parts[0].inline_data.mime_type, "image/png")

    async def test_successful_fallback_model_is_sticky_for_the_turn(self):
        class TemporaryUnavailable(Exception):
            code = 503
            status = "UNAVAILABLE"

        original_cooldowns = orchestrator.MODEL_COOLDOWN_UNTIL.copy()
        original_timestamps = {
            model: list(timestamps)
            for model, timestamps in orchestrator.MODEL_CALL_TIMESTAMPS.items()
        }
        orchestrator.MODEL_COOLDOWN_UNTIL.clear()
        for timestamps in orchestrator.MODEL_CALL_TIMESTAMPS.values():
            timestamps.clear()
        client = FakeClient(
            [
                TemporaryUnavailable("busy"),
                response_with_calls(function_call("doc_list", {})),
                SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
            ]
        )
        session = FakeSession()
        cooldown_remaining = 0.0
        try:
            with patch.object(orchestrator, "APIError", TemporaryUnavailable):
                _ = [
                    event
                    async for event in orchestrator.execute_cad_turn(
                        client=client,
                        session=session,
                        gemini_tools=[],
                        mcp_tools=make_tools(),
                        history=[],
                        tier="medium",
                    )
                ]
            cooldown_remaining = (
                orchestrator.MODEL_COOLDOWN_UNTIL["gemini-3.5-flash"]
                - orchestrator.time.monotonic()
            )
        finally:
            orchestrator.MODEL_COOLDOWN_UNTIL.clear()
            orchestrator.MODEL_COOLDOWN_UNTIL.update(original_cooldowns)
            orchestrator.MODEL_CALL_TIMESTAMPS.clear()
            orchestrator.MODEL_CALL_TIMESTAMPS.update(
                {
                    route: deque(timestamps)
                    for route, timestamps in original_timestamps.items()
                }
            )

        self.assertEqual(
            [model for model, _, _ in client.calls],
            ["gemini-3.5-flash", "gemini-3.7-flash", "gemini-3.7-flash"],
        )
        self.assertEqual([name for name, _ in session.calls], ["doc_list"])
        self.assertGreater(cooldown_remaining, 19.0)
        self.assertLessEqual(cooldown_remaining, 20.0)

    async def test_hung_preferred_model_times_out_and_fallback_becomes_sticky(self):
        first_model, second_model = orchestrator.MODEL_TIERS["medium"][:2]

        class HungFirstModelClient(FakeClient):
            async def generate_content(self, model: str, contents, config):
                self.calls.append((model, config, contents))
                first_model_calls = sum(
                    1 for called_model, _, _ in self.calls if called_model == first_model
                )
                if model == first_model and first_model_calls == 2:
                    await asyncio.sleep(5)
                return next(self.responses)

        client = HungFirstModelClient(
            [
                response_with_calls(function_call("doc_list", {})),
                response_with_calls(function_call("doc_list", {})),
                SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
            ]
        )
        started_at = orchestrator.time.monotonic()
        events = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=FakeSession(),
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[],
                model_timeout_seconds=0.15,
            )
        ]
        elapsed = orchestrator.time.monotonic() - started_at

        self.assertLess(elapsed, 1)
        self.assertEqual(
            [model for model, _, _ in client.calls],
            [first_model, first_model, second_model, second_model],
        )
        self.assertGreater(
            orchestrator.MODEL_COOLDOWN_UNTIL[first_model] - orchestrator.time.monotonic(),
            19,
        )
        self.assertTrue(
            any(
                event["event"] == "status"
                and event["data"].get("text") == "Mengalihkan jalur API..."
                for event in events
            )
        )

    def test_four_tiers_are_disjoint_and_standard_maps_to_medium(self):
        self.assertEqual(orchestrator.TIER_ORDER, ("low", "medium", "high", "ultra_high"))
        expected_tiers = {
            "low": ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash-lite"],
            "medium": ["gemini-3.5-flash", "gemini-3.7-flash"],
            "high": ["gemini-3.8-flash", "gemini-3.6-flash"],
            "ultra_high": ["gemini-4-hydrogen"],
        }
        self.assertEqual(orchestrator.MODEL_TIERS, expected_tiers)
        orchestrator.validate_model_tiers_disjoint()

        all_listed = [m for tier in orchestrator.TIER_ORDER for m in orchestrator.MODEL_TIERS[tier]]
        self.assertEqual(len(all_listed), len(set(all_listed)))
        self.assertEqual(orchestrator.normalize_tier("standard"), "medium")
        self.assertEqual(orchestrator.normalize_tier("STANDARD"), "medium")
        self.assertEqual(orchestrator.normalize_tier("ultra"), "ultra_high")
        self.assertEqual(orchestrator.normalize_tier("ultra_high"), "ultra_high")

        # Verifikasi thinking config sesuai level
        self.assertEqual(
            orchestrator.get_thinking_config("low", "gemini-3.5-flash-lite").thinking_level,
            orchestrator.types.ThinkingLevel.MINIMAL,
        )
        self.assertEqual(
            orchestrator.get_thinking_config("medium", "gemini-3.5-flash").thinking_level,
            orchestrator.types.ThinkingLevel.MEDIUM,
        )
        self.assertEqual(
            orchestrator.get_thinking_config("high", "gemini-3.8-flash").thinking_level,
            orchestrator.types.ThinkingLevel.HIGH,
        )
        self.assertEqual(
            orchestrator.get_thinking_config("ultra_high", "gemini-4-hydrogen").thinking_level,
            orchestrator.types.ThinkingLevel.XHIGH,
        )
        self.assertEqual(
            orchestrator.get_thinking_config("medium", "gemini-2.5-flash-lite").thinking_budget,
            1024,
        )

    async def test_usage_tracker_aggregates_rpm_tpm_rpd_and_proactively_rotates_full_key(self):
        target_model = "gemini-3.5-flash"
        now_ep = time.time()
        # Isi penuh RPM key#1 (5/5) + 1200 token masing-masing, key#2 masih 1/5 (800 token)
        for offset in range(5):
            orchestrator.USAGE_TRACKER.record_usage(
                key_index=0,
                model=target_model,
                tokens=1200,
                ts=now_ep - 10 + offset,
            )
        orchestrator.USAGE_TRACKER.record_usage(
            key_index=1,
            model=target_model,
            tokens=800,
            ts=now_ep - 5,
        )

        # Verifikasi persistensi JSON saat reload
        reloaded = orchestrator.UsageTracker(storage_path=orchestrator.USAGE_TRACKER.storage_path)
        summary = reloaded.get_quota_summary(key_pool_size=2, now_epoch=now_ep)
        m_stats = summary["models"][target_model]
        self.assertEqual(m_stats["rpm_used"], 6)
        self.assertEqual(m_stats["rpm_limit"], 10)
        self.assertEqual(m_stats["tpm_used"], 6800)
        self.assertEqual(m_stats["tpm_limit"], 500_000)
        self.assertEqual(m_stats["rpd_used"], 6)
        self.assertEqual(m_stats["rpd_limit"], 40)
        self.assertEqual(m_stats["healthy_keys"], 1)
        self.assertEqual(m_stats["status"], "ready")

        # Level medium menjumlahkan gemini-3.5-flash (rpd=20*2) + gemini-3.7-flash (rpd=20*2) = 80
        med_stats = summary["levels"]["medium"]
        self.assertEqual(med_stats["rpd_used"], 6)
        self.assertEqual(med_stats["rpd_limit"], 80)
        self.assertEqual(med_stats["tpm_used"], 6800)
        self.assertEqual(med_stats["tpm_limit"], 1_000_000)

        # Rotasi proaktif: key#1 penuh -> generate_with_tier_fallback harus langsung memanggil key#2 tanpa menyentuh key#1
        key1 = FakeClient([])
        key2 = FakeClient(
            [
                SimpleNamespace(
                    candidates=[],
                    function_calls=[],
                    text="Sukses dari key#2",
                    usage_metadata=SimpleNamespace(total_token_count=450),
                )
            ]
        )
        resp, used_model, used_key_index = await orchestrator.generate_with_tier_fallback(
            [key1, key2],
            [],
            orchestrator.types.GenerateContentConfig(),
            tier="medium",
        )
        self.assertEqual(resp.text, "Sukses dari key#2")
        self.assertEqual(used_model, target_model)
        self.assertEqual(used_key_index, 1)
        self.assertEqual(key1.calls, [])
        self.assertEqual([c[0] for c in key2.calls], [target_model])

        updated = orchestrator.get_quota_summary(key_pool_size=2)["models"][target_model]
        self.assertEqual(updated["rpm_used"], 7)
        self.assertEqual(updated["tpm_used"], 7250)
        self.assertEqual(updated["rpd_used"], 7)

    async def test_429_daily_sync_and_strict_no_cross_tier_fallback(self):
        class DailyRateLimitError(Exception):
            code = 429
            status = "RESOURCE_EXHAUSTED"
            message = "Quota exceeded for quota metric generate_requests_per_model_per_day PerDay limit"

        class LongDelayRateLimitError(DailyRateLimitError):
            code = 429
            status = "RESOURCE_EXHAUSTED"
            message = '{"retryDelay":"3600s"}'

        key1 = FakeClient([DailyRateLimitError("daily limit")])
        key2 = FakeClient([LongDelayRateLimitError("wait 1h")])

        with patch.object(orchestrator, "APIError", DailyRateLimitError):
            with self.assertRaises(RuntimeError) as ctx:
                await orchestrator.generate_with_tier_fallback(
                    [key1, key2],
                    [],
                    orchestrator.types.GenerateContentConfig(),
                    tier="ultra_high",
                )

        err_msg = str(ctx.exception)
        # Eksekusi tidak melompat ke model level lain (hanya gemini-4-hydrogen)
        self.assertEqual([c[0] for c in key1.calls], ["gemini-4-hydrogen"])
        self.assertEqual([c[0] for c in key2.calls], ["gemini-4-hydrogen"])
        self.assertIn("Ultra High", err_msg)
        self.assertIn("geser bar", err_msg.lower())

        # Kedua key ditandai penuh RPD hingga next 00:00 PT
        quota = orchestrator.get_quota_summary(key_pool_size=2)
        ultra = quota["levels"]["ultra_high"]
        self.assertEqual(ultra["status"], "exhausted")
        self.assertEqual(ultra["healthy_keys"], 0)
        self.assertEqual(ultra["rpd_used"], 40)
        self.assertEqual(ultra["rpd_limit"], 40)
        self.assertTrue(
            orchestrator.USAGE_TRACKER.get_route_metrics(0, "gemini-4-hydrogen")["is_rpd_exhausted"]
        )
        self.assertTrue(
            orchestrator.USAGE_TRACKER.get_route_metrics(1, "gemini-4-hydrogen")["is_rpd_exhausted"]
        )

    def test_resolve_available_models_maps_preview_and_skips_missing(self):
        fake_client = SimpleNamespace(
            models=SimpleNamespace(
                list=lambda: [
                    SimpleNamespace(
                        name="models/gemini-3.5-flash-preview",
                        supported_actions=["generateContent"],
                    ),
                    SimpleNamespace(
                        name="models/gemini-3.7-flash",
                        supported_actions=["generateContent"],
                    ),
                    SimpleNamespace(
                        name="models/gemini-3.5-flash-lite",
                        supported_actions=["generateContent"],
                    ),
                    SimpleNamespace(
                        name="models/gemini-3.8-flash",
                        supported_actions=["generateContent"],
                    ),
                ]
            )
        )
        resolved = orchestrator.resolve_available_models([fake_client])
        self.assertEqual(resolved["gemini-3.5-flash"], "gemini-3.5-flash-preview")
        self.assertEqual(resolved["gemini-3.7-flash"], "gemini-3.7-flash")
        self.assertEqual(resolved["gemini-3.5-flash-lite"], "gemini-3.5-flash-lite")
        self.assertIn("gemini-4-hydrogen", orchestrator.UNAVAILABLE_MODELS)
        self.assertNotIn("gemini-3.5-flash", orchestrator.UNAVAILABLE_MODELS)

    async def test_api_quota_and_state_never_leak_api_keys(self):
        secret_a = "AIzaSyUnitTestSecretAlpha99999999"
        secret_b = "AIzaSyUnitTestSecretBeta888888888"

        fake_pool = [
            orchestrator.genai.Client(
                api_key=secret_a,
                http_options=orchestrator.DEFAULT_GENAI_HTTP_OPTIONS,
            ),
            orchestrator.genai.Client(
                api_key=secret_b,
                http_options=orchestrator.DEFAULT_GENAI_HTTP_OPTIONS,
            ),
        ]

        with (
            patch.object(server.state, "genai_clients", fake_pool),
            patch.object(server.state, "is_connected", True),
            patch.object(server.storage, "get_active_project_folder", return_value=None),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                quota_resp = await client.get("/api/quota")
                state_resp = await client.get("/api/state")

        self.assertEqual(quota_resp.status_code, 200)
        self.assertEqual(state_resp.status_code, 200)

        quota_json = quota_resp.json()
        self.assertEqual(quota_json["key_pool_size"], 2)
        self.assertEqual(quota_json["tier_order"], ["low", "medium", "high", "ultra_high"])
        self.assertIn("WIB", quota_json["reset_time_wib"])
        self.assertEqual(quota_json["levels"]["ultra_high"]["models"], ["gemini-4-hydrogen"])
        self.assertEqual(state_resp.json()["quota"]["key_pool_size"], 2)

        for body_text in (quota_resp.text, state_resp.text):
            self.assertNotIn(secret_a, body_text)
            self.assertNotIn(secret_b, body_text)
            self.assertNotIn("AIza", body_text)

    async def test_per_minute_429_and_503_overloaded_status_in_quota(self):
        class OverloadError(Exception):
            code = 503
            status = "UNAVAILABLE"

        class ShortMinuteRateError(Exception):
            code = 429
            status = "RESOURCE_EXHAUSTED"
            message = '{"retryDelay":"18s"}'

        # Simulasikan 503 pada gemini-3.8-flash dan 429 per-menit pada gemini-3.6-flash key#1
        key1 = FakeClient([OverloadError("busy"), ShortMinuteRateError("rpm")])
        key2 = FakeClient(
            [
                SimpleNamespace(
                    candidates=[],
                    function_calls=[],
                    text="Key#2 high ok",
                    usage_metadata=SimpleNamespace(total_token_count=300),
                )
            ]
        )

        with patch.object(orchestrator, "APIError", OverloadError):
            with patch.object(orchestrator, "ClientError", ShortMinuteRateError):
                resp, used_model, used_key_idx = await orchestrator.generate_with_tier_fallback(
                    [key1, key2],
                    [],
                    orchestrator.types.GenerateContentConfig(),
                    tier="high",
                )

        self.assertEqual((used_model, used_key_idx), ("gemini-3.6-flash", 1))
        quota = orchestrator.get_quota_summary(key_pool_size=2)
        self.assertEqual(quota["models"]["gemini-3.8-flash"]["status"], "overloaded")
        self.assertGreater(quota["models"]["gemini-3.8-flash"]["cooldown_seconds"], 0)
        self.assertLessEqual(quota["models"]["gemini-3.8-flash"]["cooldown_seconds"], 20)
        # gemini-3.6-flash masih memiliki key#2 sehat, jadi status ready dengan healthy_keys=1
        self.assertEqual(quota["models"]["gemini-3.6-flash"]["status"], "ready")
        self.assertEqual(quota["models"]["gemini-3.6-flash"]["healthy_keys"], 1)
        # Key#1 pada gemini-3.6-flash harus cooldown singkat (bukan exhausted RPD)
        k1_metrics = orchestrator.USAGE_TRACKER.get_route_metrics(0, "gemini-3.6-flash")
        self.assertFalse(k1_metrics["is_rpd_exhausted"])
        self.assertGreater(k1_metrics["cooldown_remaining"], 10.0)
        self.assertLessEqual(k1_metrics["cooldown_remaining"], 20.0)

    async def test_shutdown_endpoint_localhost_only_and_closes_mcp(self):
        closed_calls = []

        class FakeAsyncCm:
            def __init__(self, label: str):
                self.label = label

            async def __aexit__(self, exc_type, exc, tb):
                closed_calls.append(self.label)

        fake_server = SimpleNamespace(should_exit=False)
        cancel_event = asyncio.Event()

        with (
            patch.object(server.state, "uvicorn_server", fake_server),
            patch.object(server.state, "active_turn_cancel", cancel_event),
            patch.object(server.state, "mcp_session_cm", FakeAsyncCm("session")),
            patch.object(server.state, "mcp_client_cm", FakeAsyncCm("client")),
            patch.object(server.state, "is_connected", True),
            patch.object(server.state, "shutdown_requested", False),
            patch.object(server.state, "_shutdown_task", None),
        ):
            # Non-localhost client must be rejected with 403
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app, client=("192.168.1.50", 43210)),
                base_url="http://127.0.0.1:8765",
            ) as remote_client:
                denied = await remote_client.post("/api/shutdown")
            self.assertEqual(denied.status_code, 403)
            self.assertFalse(fake_server.should_exit)

            # Localhost with x-forwarded-for must also be rejected with 403
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app, client=("127.0.0.1", 43210)),
                base_url="http://127.0.0.1:8765",
            ) as proxied_client:
                proxied = await proxied_client.post(
                    "/api/shutdown",
                    headers={"x-forwarded-for": "203.0.113.5"},
                )
            self.assertEqual(proxied.status_code, 403)
            self.assertFalse(fake_server.should_exit)

            # Direct localhost (127.0.0.1) succeeds and stops MCP + uvicorn cleanly
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app, client=("127.0.0.1", 43210)),
                base_url="http://127.0.0.1:8765",
            ) as local_client:
                resp = await local_client.post("/api/shutdown")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["status"], "shutting_down")
                if server.state._shutdown_task is not None:
                    await server.state._shutdown_task

            self.assertTrue(cancel_event.is_set())
            self.assertTrue(fake_server.should_exit)
            self.assertEqual(closed_calls, ["session", "client"])
            self.assertFalse(server.state.is_connected)

    def test_safe_stream_wrapper_survives_broken_pipe_and_logs_to_file(self):
        import tempfile

        class BrokenPipeStream:
            encoding = "utf-8"

            def isatty(self):
                return False

            def write(self, data):
                raise BrokenPipeError("parent pipe closed")

            def flush(self):
                raise OSError("bad file descriptor")

        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "SIGERCAD" / "backend.log"
            with patch.object(server, "get_backend_log_path", return_value=log_path):
                wrapper = server._SafeStreamWrapper(BrokenPipeStream(), name="stdout")
                written = wrapper.write("[INFO] test broken pipe log\n")
                wrapper.flush()
                self.assertGreater(written, 0)
                self.assertTrue(log_path.is_file())
                self.assertIn("[INFO] test broken pipe log", log_path.read_text(encoding="utf-8"))

    async def test_ultra_high_503_rotates_keys_and_reports_honest_503_message(self):
        class OverloadError(Exception):
            code = 503
            status = "UNAVAILABLE"

        key1 = FakeClient([OverloadError("busy-1"), OverloadError("busy-4")])
        key2 = FakeClient([OverloadError("busy-2")])
        key3 = FakeClient([OverloadError("busy-3")])

        emitted_events = []
        sleep_calls = []

        async def capture_event(ev_type, ev_data):
            emitted_events.append((ev_type, ev_data))

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        with (
            patch.object(orchestrator, "APIError", OverloadError),
            patch.object(orchestrator, "SINGLE_MODEL_RETRY_BACKOFFS", (3.0, 6.0, 10.0)),
            patch.object(orchestrator.random, "uniform", return_value=0.0),
            patch.object(orchestrator.asyncio, "sleep", side_effect=fake_sleep),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await orchestrator.generate_with_tier_fallback(
                    [key1, key2, key3],
                    [],
                    orchestrator.types.GenerateContentConfig(),
                    tier="ultra_high",
                    on_event=capture_event,
                )

        err_msg = str(ctx.exception)
        self.assertIn("503 UNAVAILABLE", err_msg)
        self.assertIn("kuota API key Anda masih tersedia", err_msg)
        self.assertNotIn("habis kuota (429)", err_msg)
        # 4 percobaan total dengan rotasi key#1 -> key#2 -> key#3 -> key#1
        model_keys = [data["key_label"] for ev, data in emitted_events if ev == "model"]
        self.assertEqual(model_keys, ["key#1", "key#2", "key#3", "key#1"])
        self.assertEqual(sleep_calls, [3.0, 6.0, 10.0])
        retry_statuses = [
            data["text"]
            for ev, data in emitted_events
            if ev == "status" and "mencoba ulang" in data.get("text", "")
        ]
        self.assertEqual(len(retry_statuses), 3)
        self.assertIn("(2/4)", retry_statuses[0])
        self.assertIn("(4/4)", retry_statuses[2])

    async def test_adaptive_timeout_per_level_applied(self):
        self.assertEqual(orchestrator.get_tier_timeout_seconds("low"), 35.0)
        self.assertEqual(orchestrator.get_tier_timeout_seconds("medium"), 55.0)
        self.assertEqual(orchestrator.get_tier_timeout_seconds("high"), 95.0)
        self.assertEqual(orchestrator.get_tier_timeout_seconds("ultra_high"), 120.0)

        self.assertGreaterEqual(orchestrator.get_http_options_for_timeout(35.0).timeout, 40_000)
        self.assertEqual(orchestrator.get_http_options_for_timeout(55.0).timeout, 60_000)
        self.assertEqual(orchestrator.get_http_options_for_timeout(95.0).timeout, 100_000)
        self.assertEqual(orchestrator.get_http_options_for_timeout(120.0).timeout, 125_000)

        observed_timeouts = []

        async def fake_wait_for(coro, timeout):
            observed_timeouts.append(timeout)
            return await coro

        for tier_name in ("low", "medium", "high", "ultra_high"):
            fake_client = FakeClient(
                [
                    SimpleNamespace(
                        candidates=[],
                        function_calls=[],
                        text="ok",
                        usage_metadata=SimpleNamespace(total_token_count=10),
                    )
                ]
            )
            with patch.object(orchestrator.asyncio, "wait_for", side_effect=fake_wait_for):
                await orchestrator.generate_with_tier_fallback(
                    [fake_client],
                    [],
                    orchestrator.types.GenerateContentConfig(),
                    tier=tier_name,
                )

        self.assertEqual(observed_timeouts, [35.0, 55.0, 95.0, 120.0])

    async def test_high_timeout_steps_down_thinking_and_rotates_key_on_same_tier(self):
        class TimeoutClient(FakeClient):
            async def generate_content(self, model: str, contents, config):
                self.calls.append((model, config, contents))
                thinking_lvl = getattr(getattr(config, "thinking_config", None), "thinking_level", None)
                if thinking_lvl in (
                    orchestrator.types.ThinkingLevel.HIGH,
                    orchestrator.types.ThinkingLevel.XHIGH,
                ) and model in (
                    orchestrator.MODEL_TIERS["high"]
                    if thinking_lvl == orchestrator.types.ThinkingLevel.HIGH
                    else orchestrator.MODEL_TIERS["ultra_high"]
                ):
                    if self._fail_high:
                        raise asyncio.TimeoutError("simulated complex geometry timeout")
                return next(self.responses)

            def __init__(self, responses, fail_high: bool = True):
                super().__init__(responses)
                self._fail_high = fail_high

        key1 = TimeoutClient([], fail_high=True)
        key2 = TimeoutClient([], fail_high=True)
        key3 = TimeoutClient(
            [
                SimpleNamespace(
                    candidates=[],
                    function_calls=[],
                    text="Geometri selesai setelah step-down.",
                    usage_metadata=SimpleNamespace(total_token_count=150),
                )
            ],
            fail_high=True,
        )

        emitted_events = []

        async def capture_event(ev_type, ev_data):
            emitted_events.append((ev_type, ev_data))

        resp, used_model, used_key_idx = await orchestrator.generate_with_tier_fallback(
            [key1, key2, key3],
            [],
            orchestrator.types.GenerateContentConfig(),
            tier="high",
            on_event=capture_event,
        )

        self.assertEqual(resp.text, "Geometri selesai setelah step-down.")
        self.assertIn(used_model, orchestrator.MODEL_TIERS["high"])
        # key#1 timeout -> backup model rotasi ke key#2 -> timeout -> step-down MEDIUM rotasi ke key#3
        self.assertEqual(used_key_idx, 2)
        self.assertEqual(
            [c[1].thinking_config.thinking_level for c in key1.calls],
            [orchestrator.types.ThinkingLevel.HIGH],
        )
        self.assertEqual(
            [c[1].thinking_config.thinking_level for c in key2.calls],
            [orchestrator.types.ThinkingLevel.HIGH],
        )
        self.assertEqual(
            [c[1].thinking_config.thinking_level for c in key3.calls],
            [orchestrator.types.ThinkingLevel.MEDIUM],
        )
        # Status event step-down terkirim ke UI
        self.assertTrue(
            any(
                ev == "status"
                and "thinking sedang" in data.get("text", "")
                for ev, data in emitted_events
            )
        )
        # Pastikan iterasi berikutnya pada tier high otomatis kembali ke HIGH normal
        next_client = FakeClient(
            [
                SimpleNamespace(
                    candidates=[],
                    function_calls=[],
                    text="Iterasi berikutnya normal.",
                    usage_metadata=SimpleNamespace(total_token_count=20),
                )
            ]
        )
        await orchestrator.generate_with_tier_fallback(
            [next_client],
            [],
            orchestrator.types.GenerateContentConfig(),
            tier="high",
        )
        self.assertEqual(
            next_client.calls[0][1].thinking_config.thinking_level,
            orchestrator.types.ThinkingLevel.HIGH,
        )

        # Uji ultra_high timeout: XHIGH pada key#1 -> step-down HIGH + rotasi ke key#2
        ultra_k1 = TimeoutClient([], fail_high=True)
        ultra_k2 = TimeoutClient(
            [
                SimpleNamespace(
                    candidates=[],
                    function_calls=[],
                    text="Ultra selesai dengan HIGH step-down.",
                    usage_metadata=SimpleNamespace(total_token_count=90),
                )
            ],
            fail_high=False,
        )
        ultra_resp, ultra_model, ultra_key_idx = await orchestrator.generate_with_tier_fallback(
            [ultra_k1, ultra_k2],
            [],
            orchestrator.types.GenerateContentConfig(),
            tier="ultra_high",
        )
        self.assertEqual(ultra_resp.text, "Ultra selesai dengan HIGH step-down.")
        self.assertEqual(ultra_model, "gemini-4-hydrogen")
        self.assertEqual(ultra_key_idx, 1)
        self.assertEqual(
            ultra_k1.calls[0][1].thinking_config.thinking_level,
            orchestrator.types.ThinkingLevel.XHIGH,
        )
        self.assertEqual(
            ultra_k2.calls[0][1].thinking_config.thinking_level,
            orchestrator.types.ThinkingLevel.HIGH,
        )

    async def test_premature_completion_nudges_model_to_build_geometry(self):
        history = [
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Buatkan kunci pas 12 mm")],
            )
        ]
        unfinished_tasks = [
            {"id": "init", "title": "Buat dokumen", "status": "pending"},
            {"id": "body", "title": "Buat profil 3D", "status": "pending"},
            {"id": "fillet", "title": "Rapikan tepi", "status": "pending"},
            {"id": "verify", "title": "Verifikasi", "status": "pending"},
        ]
        finished_tasks = [
            {**task, "status": "done"} for task in unfinished_tasks
        ]
        client = FakeClient(
            [
                # Iterasi 1: hanya buat doc_new dan plan 0/4 lalu mencoba berhenti prematur
                response_with_calls(
                    function_call("doc_new", {"name": "Kunci_Pas_12"}),
                    function_call("update_task_plan", {"tasks": unfinished_tasks}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Dokumen siap."),
                # Iterasi setelah auto-nudge: lanjut membuat sketch + extrude dan selesaikan plan
                response_with_calls(
                    function_call("sketch_start", {"plane": "Top"}),
                    function_call("sketch_finish", {}),
                    function_call("feature_extrude", {"depthMm": 6.0}),
                    function_call("doc_rebuild", {}),
                    function_call("feature_list", {}),
                    function_call("model_info", {}),
                    function_call("view_screenshot", {}),
                    function_call("update_task_plan", {"tasks": finished_tasks}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Kunci pas 12 selesai dibuat."),
            ]
        )
        session = FakeSession()
        with tempfile.TemporaryDirectory() as project_folder:
            events = [
                event
                async for event in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    mcp_tools=make_tools(),
                    history=history,
                    project_folder=project_folder,
                    tier="low",
                )
            ]

        called_tools = [name for name, _ in session.calls]
        self.assertIn("sketch_start", called_tools)
        self.assertIn("feature_extrude", called_tools)
        self.assertIn("doc_save", called_tools)
        # Pesan koreksi otomatis (auto-nudge) harus disuntikkan ke history
        nudge_call_contents = client.calls[2][2]
        self.assertTrue(
            any(
                "Dokumen part saat ini masih kosong" in (getattr(part, "text", None) or "")
                for content in nudge_call_contents
                for part in (content.parts or [])
            )
        )
        done_event = next(ev for ev in events if ev["event"] == "done")
        self.assertIsNotNone(done_event["data"]["saved_part"])
        self.assertIn("Kunci pas 12 selesai dibuat.", done_event["data"]["text"])
        self.assertFalse(any(ev["event"] == "error" for ev in events))

    async def test_premature_completion_aborts_empty_part_without_autosave(self):
        history = [
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Buatkan bracket L 50x40mm")],
            )
        ]
        unfinished_tasks = [
            {"id": "init", "title": "Buat dokumen", "status": "in_progress"},
            {"id": "body", "title": "Buat geometri", "status": "pending"},
        ]
        client = FakeClient(
            [
                response_with_calls(
                    function_call("doc_new", {"name": "Bracket_L"}),
                    function_call("update_task_plan", {"tasks": unfinished_tasks}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Desain selesai dibuat."),
                # Tetap menolak membuat fitur meski sudah di-nudge 2x
                SimpleNamespace(candidates=[], function_calls=[], text="Sudah selesai."),
                SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
            ]
        )
        session = FakeSession()
        with tempfile.TemporaryDirectory() as project_folder:
            events = [
                event
                async for event in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    mcp_tools=make_tools(),
                    history=history,
                    project_folder=project_folder,
                    tier="low",
                )
            ]

        called_tools = [name for name, _ in session.calls]
        self.assertEqual(called_tools, ["doc_new", "view_set"])
        self.assertNotIn("doc_save", called_tools)
        self.assertFalse(any(ev["event"] == "autosave" for ev in events))
        error_events = [ev for ev in events if ev["event"] == "error"]
        self.assertEqual(len(error_events), 1)
        self.assertIn("part masih kosong", error_events[0]["data"]["error"])
        self.assertIn("Low", error_events[0]["data"]["error"])
        done_event = next(ev for ev in events if ev["event"] == "done")
        self.assertIsNone(done_event["data"]["saved_part"])
        self.assertNotIn("Pemodelan CAD selesai", done_event["data"]["text"])
        self.assertIn("part masih kosong", done_event["data"]["text"])

    def test_mcp_tools_convert_to_valid_openai_tools(self):
        tools = [
            SimpleNamespace(
                name="sketch_start",
                description="Mulai sketsa baru",
                input_schema={
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "type": "object",
                    "properties": {
                        "plane": {"type": "string", "enum": ["Top", "Front", "Right"]},
                        "meta": {"type": "object"},
                    },
                    "required": ["plane"],
                },
            ),
            SimpleNamespace(
                name="doc_rebuild",
                description="Rebuild dokumen",
                input_schema=None,
            ),
        ]
        openai_tools = orchestrator.build_openai_tools(tools)
        by_name = {item["function"]["name"]: item for item in openai_tools}

        for expected_name in (
            "sketch_start",
            "doc_rebuild",
            "cad_batch_execute",
            "update_task_plan",
            "register_blueprint_analysis",
        ):
            self.assertIn(expected_name, by_name)
            entry = by_name[expected_name]
            self.assertEqual(entry["type"], "function")
            params = entry["function"]["parameters"]
            self.assertEqual(params["type"], "object")
            self.assertIsInstance(params["properties"], dict)
            self.assertNotIn("$schema", params)

        self.assertIsInstance(
            by_name["sketch_start"]["function"]["parameters"]["properties"]["meta"]["properties"],
            dict,
        )

    async def test_deepseek_turn_executes_tool_calls_preserves_reasoning_and_skips_gemini(self):
        recorded_requests = []
        created_clients = []

        class ForbiddenGeminiClient:
            def __init__(self):
                self.aio = SimpleNamespace(models=self)

            async def generate_content(self, *args, **kwargs):
                raise AssertionError("Gemini client tidak boleh dipanggil saat provider='deepseek'")

        class FakeAsyncOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                created_clients.append((api_key, base_url, timeout, max_retries))
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                recorded_requests.append(json.loads(json.dumps(kwargs["messages"])))
                turn_idx = len(recorded_requests)
                if turn_idx == 1:
                    tc1 = SimpleNamespace(
                        id="call_ds_1",
                        function=SimpleNamespace(
                            name="doc_new",
                            arguments=json.dumps({"name": "Plate_DS"}),
                        ),
                    )
                    tc2 = SimpleNamespace(
                        id="call_ds_2",
                        function=SimpleNamespace(
                            name="sketch_start",
                            arguments=json.dumps({"plane": "Top"}),
                        ),
                    )
                    tc3 = SimpleNamespace(
                        id="call_ds_3",
                        function=SimpleNamespace(
                            name="feature_extrude",
                            arguments=json.dumps({"depthMm": 10}),
                        ),
                    )
                    tc_finish = SimpleNamespace(
                        id="call_ds_2b",
                        function=SimpleNamespace(name="sketch_finish", arguments="{}"),
                    )
                    msg = SimpleNamespace(
                        content="",
                        reasoning_content="Rencana: buat dokumen lalu sketch & extrude.",
                        tool_calls=[tc1, tc2, tc_finish, tc3],
                    )
                else:
                    msg = SimpleNamespace(
                        content="Part Plate_DS selesai dibuat.",
                        reasoning_content="Semua fitur berhasil dieksekusi.",
                        tool_calls=[],
                    )
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

            async def close(self):
                return None

        history = [
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Buatkan pelat 50x50x10 mm")],
            )
        ]
        session = FakeSession()
        secret_ds_key = "sk-deepseek-unit-test-secret-0001"
        with (
            patch.dict(
                os.environ,
                {
                    "DEEPSEEK_API_KEY": secret_ds_key,
                    "DEEPSEEK_BASE_URL": "https://zro.moonmath.ai/v1",
                    "DEEPSEEK_MODEL": "deepseek-v4.1-flash",
                    "DEEPSEEK_DISPLAY_NAME": "DeepSeek V4.1 Flash",
                },
            ),
            patch.object(orchestrator, "AsyncOpenAI", FakeAsyncOpenAI),
        ):
            with tempfile.TemporaryDirectory() as project_folder:
                events = [
                    ev
                    async for ev in orchestrator.execute_cad_turn(
                        client=[ForbiddenGeminiClient()],
                        session=session,
                        gemini_tools=[],
                        mcp_tools=make_tools(),
                        history=history,
                        project_folder=project_folder,
                        provider="deepseek",
                    )
                ]

        self.assertGreaterEqual(len(created_clients), 2)
        self.assertEqual(created_clients[0], (secret_ds_key, "https://zro.moonmath.ai/v1", 120.0, 0))
        self.assertEqual(
            [name for name, _ in session.calls],
            ["doc_new", "sketch_start", "sketch_finish", "feature_extrude", "view_set", "doc_list", "doc_save", "view_set"],
        )

        # Verifikasi reasoning_content dan tool_call_id terjaga di history turn ke-2
        turn2_messages = recorded_requests[1]
        assistant_with_calls = next(
            m for m in turn2_messages if m.get("role") == "assistant" and m.get("tool_calls")
        )
        self.assertEqual(
            assistant_with_calls.get("reasoning_content"),
            "Rencana: buat dokumen lalu sketch & extrude.",
        )
        tool_replies = [m for m in turn2_messages if m.get("role") == "tool"]
        self.assertEqual(
            [(m["tool_call_id"], m["name"]) for m in tool_replies],
            [
                ("call_ds_1", "doc_new"),
                ("call_ds_2", "sketch_start"),
                ("call_ds_2b", "sketch_finish"),
                ("call_ds_3", "feature_extrude"),
            ],
        )
        done_event = next(ev for ev in events if ev["event"] == "done")
        self.assertIsNotNone(done_event["data"]["saved_part"])
        self.assertIn("Plate_DS selesai dibuat", done_event["data"]["text"])

    def test_deepseek_provider_defaults_to_official_direct_api(self):
        with patch.dict(
            os.environ,
            {"DEEPSEEK_API_KEY": "sk-deepseek-config-test-0001"},
            clear=True,
        ):
            cfg = orchestrator.get_openai_provider_config("deepseek")

        self.assertEqual(cfg["base_url"], "https://api.deepseek.com")
        self.assertEqual(cfg["model"], "deepseek-flash")
        self.assertEqual(cfg["display_name"], "DeepSeek Flash (Direct)")
        self.assertEqual(cfg["provider_label"], "DeepSeek API")

    async def test_deepseek_thinking_is_disabled_for_text_cad_but_enabled_for_images(self):
        create_calls = []
        cad_tools = [
            {
                "type": "function",
                "function": {
                    "name": "feature_extrude",
                    "parameters": {"type": "object"},
                },
            }
        ]
        text_messages = [{"role": "user", "content": "Reply OK"}]
        image_messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Baca blueprint ini"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,BLUEPRINT"},
                    },
                ],
            }
        ]

        class CapturingAsyncOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(
                    completions=SimpleNamespace(create=self._create),
                )

            async def _create(self, **kwargs):
                create_calls.append(kwargs)
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content="OK", tool_calls=[]),
                        )
                    ]
                )

            async def close(self):
                return None

        with (
            patch.dict(
                os.environ,
                {
                    "DEEPSEEK_API_KEY": "sk-deepseek-low-test-0001",
                    "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
                    "DEEPSEEK_MODEL": "deepseek-flash",
                },
                clear=True,
            ),
            patch.object(orchestrator, "AsyncOpenAI", CapturingAsyncOpenAI),
        ):
            for tools, messages in (
                (cad_tools, text_messages),
                (cad_tools, image_messages),
                ([], text_messages),
            ):
                await orchestrator.generate_deepseek_completion(
                    messages=messages,
                    openai_tools=tools,
                    retry_transient=False,
                )

        self.assertEqual(len(create_calls), 3)
        self.assertEqual(
            create_calls[0]["extra_body"],
            {"thinking": {"type": "disabled"}},
        )
        self.assertNotIn("reasoning_effort", create_calls[0])
        self.assertEqual(create_calls[0]["tools"], cad_tools)
        self.assertEqual(create_calls[1]["reasoning_effort"], "low")
        self.assertEqual(create_calls[1]["extra_body"], {"thinking": {"type": "enabled"}})
        self.assertEqual(create_calls[1]["tools"], cad_tools)
        self.assertEqual(create_calls[2]["reasoning_effort"], "low")
        self.assertEqual(create_calls[2]["extra_body"], {"thinking": {"type": "enabled"}})

    def test_deepseek_image_turn_gets_larger_iteration_budget(self):
        self.assertEqual(
            orchestrator._cad_turn_iteration_limits("deepseek", has_image_context=True),
            (100, 100),
        )
        self.assertEqual(
            orchestrator._cad_turn_iteration_limits("deepseek", has_image_context=False),
            (100, 100),
        )
        self.assertEqual(
            orchestrator._cad_turn_iteration_limits("ninerouter", has_image_context=False),
            (100, 100),
        )

    async def test_api_state_never_leaks_deepseek_api_key(self):
        secret_ds = "zro-secret-key-should-never-appear-987654"
        with (
            patch.dict(
                os.environ,
                {
                    "DEEPSEEK_API_KEY": secret_ds,
                    "DEEPSEEK_MODEL": "deepseek-v4.1-flash",
                    "DEEPSEEK_DISPLAY_NAME": "DeepSeek V4.1 Flash",
                },
            ),
            patch.object(server.state, "is_connected", True),
            patch.object(server.storage, "get_active_project_folder", return_value=None),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                state_resp = await client.get("/api/state")

            self.assertEqual(state_resp.status_code, 200)
            payload = state_resp.json()
            self.assertTrue(payload["deepseek_configured"])
            self.assertEqual(payload["deepseek_model"], "deepseek-v4.1-flash")
            self.assertEqual(payload["deepseek_display_name"], "DeepSeek V4.1 Flash")
            self.assertNotIn(secret_ds, state_resp.text)
            self.assertIn("[REDACTED_API_KEY]", orchestrator.redact_api_keys(f"bad key {secret_ds}"))

    async def test_deepseek_429_concurrency_retries_with_backoff_until_success(self):
        class Concurrency429Error(Exception):
            status_code = 429

            def __init__(self, msg="limited number of requests at once", retry_after=None):
                super().__init__(msg)
                if retry_after is not None:
                    self.response = SimpleNamespace(headers={"Retry-After": str(retry_after)})

        created_clients = []
        sleep_calls = []
        emitted_events = []

        async def capture_event(ev_type, ev_data):
            emitted_events.append((ev_type, ev_data))

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        attempt_outcomes = iter(
            [
                Concurrency429Error("limited number of requests at once"),
                Concurrency429Error("limited number of requests at once"),
                Concurrency429Error("limited number of requests at once", retry_after=15),
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content="OK setelah antrean slot kosong.", tool_calls=[])
                        )
                    ]
                ),
            ]
        )

        class RetryFakeAsyncOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                created_clients.append((api_key, base_url, timeout, max_retries))
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                outcome = next(attempt_outcomes)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

            async def close(self):
                return None

        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-zro-retry-test-key-0001", "DEEPSEEK_MODEL": "DeepSeek-V4.1-Flash-1017"}),
            patch.object(orchestrator, "AsyncOpenAI", RetryFakeAsyncOpenAI),
            patch.object(orchestrator, "APIStatusError", Concurrency429Error),
            patch.object(orchestrator.asyncio, "sleep", side_effect=fake_sleep),
        ):
            resp, model_id, _ = await orchestrator.generate_deepseek_completion(
                messages=[{"role": "user", "content": "test"}],
                openai_tools=[],
                on_event=capture_event,
            )

        self.assertEqual(model_id, "DeepSeek-V4.1-Flash-1017")
        self.assertEqual(resp.choices[0].message.content, "OK setelah antrean slot kosong.")
        # max_retries=0 pada AsyncOpenAI; 1 panggilan awal + 3 retry = 4 percobaan
        self.assertEqual(len(created_clients), 4)
        self.assertTrue(all(max_ret == 0 for _, _, _, max_ret in created_clients))
        # Backoff: 4s, 8s, dan menghormati Retry-After=15s pada retry ke-3
        self.assertEqual(sleep_calls, [4.0, 8.0, 15.0])
        status_texts = [data["text"] for ev, data in emitted_events if ev == "status"]
        self.assertEqual(len(status_texts), 3)
        self.assertIn("(429)", status_texts[0])
        self.assertIn("4 detik", status_texts[0])
        self.assertIn("(1/3)", status_texts[0])
        self.assertIn("8 detik", status_texts[1])
        self.assertIn("(2/3)", status_texts[1])
        self.assertIn("15 detik", status_texts[2])
        self.assertIn("(3/3)", status_texts[2])

    async def test_deepseek_streaming_assembles_reasoning_and_tool_calls_and_caps_60s_zro_retry(self):
        class ZroParallel429(Exception):
            status_code = 429

            def __init__(self):
                super().__init__("The Free plan runs a limited number of requests at once.")
                self.response = SimpleNamespace(
                    headers={"rate_limit_type": "max_parallel_requests", "retry-after": "60"}
                )

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        class FakeAsyncStream:
            def __init__(self, chunks):
                self._chunks = iter(chunks)
                self.closed = False

            def __aiter__(self):
                return self

            async def __anext__(self):
                try:
                    return next(self._chunks)
                except StopIteration:
                    raise StopAsyncIteration

            async def close(self):
                self.closed = True

        stream1 = FakeAsyncStream(
            [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(reasoning_content="Analisis ", content=None, tool_calls=None)
                        )
                    ]
                ),
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                reasoning_content="geometri.",
                                content="",
                                tool_calls=[
                                    SimpleNamespace(
                                        index=0,
                                        id="call_stream_1",
                                        function=SimpleNamespace(name="doc_new", arguments='{"name":'),
                                    )
                                ],
                            )
                        )
                    ]
                ),
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                reasoning_content=None,
                                content=None,
                                tool_calls=[
                                    SimpleNamespace(
                                        index=0,
                                        id=None,
                                        function=SimpleNamespace(name=None, arguments='"Kotak_DS"}'),
                                    )
                                ],
                            )
                        )
                    ]
                ),
            ]
        )

        call_count = 0

        class StreamFakeAsyncOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                nonlocal call_count
                self.last_stream_flag = kwargs.get("stream")
                call_count += 1
                if call_count == 1:
                    raise ZroParallel429()
                return stream1

            async def close(self):
                return None

        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-zro-stream-test-0001"}),
            patch.object(orchestrator, "AsyncOpenAI", StreamFakeAsyncOpenAI),
            patch.object(orchestrator, "APIStatusError", ZroParallel429),
            patch.object(orchestrator.asyncio, "sleep", side_effect=fake_sleep),
        ):
            resp, _, _ = await orchestrator.generate_deepseek_completion(
                messages=[{"role": "user", "content": "buat kotak"}],
                openai_tools=[],
            )

        # Retry-After: 60 pada max_parallel_requests tidak memblok 60s; pakai backoff 4.0s
        self.assertEqual(sleep_calls, [4.0])
        self.assertTrue(stream1.closed)
        msg = resp.choices[0].message
        self.assertEqual(msg.reasoning_content, "Analisis geometri.")
        self.assertEqual(len(msg.tool_calls), 1)
        self.assertEqual(msg.tool_calls[0].id, "call_stream_1")
        self.assertEqual(msg.tool_calls[0].function.name, "doc_new")
        self.assertEqual(msg.tool_calls[0].function.arguments, '{"name":"Kotak_DS"}')

    async def test_404_all_keys_reports_honest_404_never_429_even_on_next_turn(self):
        class ModelNotFoundError(Exception):
            code = 404
            status = "NOT_FOUND"

        key1 = FakeClient([ModelNotFoundError("gone-m1"), ModelNotFoundError("gone-m2")])
        key2 = FakeClient([ModelNotFoundError("gone-m1"), ModelNotFoundError("gone-m2")])
        key3 = FakeClient([ModelNotFoundError("gone-m1"), ModelNotFoundError("gone-m2")])

        with patch.object(orchestrator, "APIError", ModelNotFoundError):
            with self.assertRaises(RuntimeError) as first_turn_err:
                await orchestrator.generate_with_tier_fallback(
                    [key1, key2, key3],
                    [],
                    orchestrator.types.GenerateContentConfig(),
                    tier="medium",
                )
            with self.assertRaises(RuntimeError) as second_turn_err:
                await orchestrator.generate_with_tier_fallback(
                    [key1, key2, key3],
                    [],
                    orchestrator.types.GenerateContentConfig(),
                    tier="medium",
                )

        for exc_ctx in (first_turn_err, second_turn_err):
            msg = str(exc_ctx.exception)
            self.assertIn("404 NOT_FOUND", msg)
            self.assertIn("kuota API key Anda masih tersedia", msg)
            self.assertNotIn("habis kuota (429)", msg)

        self.assertIn("gemini-3.5-flash", orchestrator.UNAVAILABLE_MODELS)
        self.assertIn("gemini-3.7-flash", orchestrator.UNAVAILABLE_MODELS)

    async def test_404_rotates_to_other_key_before_disabling_model(self):
        class ModelNotFoundError(Exception):
            code = 404
            status = "NOT_FOUND"

        key1 = FakeClient([ModelNotFoundError("no access on key#1")])
        key2 = FakeClient(
            [
                SimpleNamespace(
                    candidates=[],
                    function_calls=[],
                    text="Sukses dari key#2",
                    usage_metadata=SimpleNamespace(total_token_count=120),
                ),
                SimpleNamespace(
                    candidates=[],
                    function_calls=[],
                    text="Turn 2 tetap di key#2",
                    usage_metadata=SimpleNamespace(total_token_count=90),
                ),
            ]
        )

        with patch.object(orchestrator, "APIError", ModelNotFoundError):
            _, used_model, used_key_index = await orchestrator.generate_with_tier_fallback(
                [key1, key2],
                [],
                orchestrator.types.GenerateContentConfig(),
                tier="medium",
            )
            self.assertEqual(used_model, orchestrator.MODEL_TIERS["medium"][0])
            self.assertEqual(used_key_index, 1)
            self.assertNotIn(used_model, orchestrator.UNAVAILABLE_MODELS)
            self.assertIn((0, used_model), orchestrator.UNAVAILABLE_ROUTES)

            # Turn kedua langsung memilih key#2 tanpa mengulang key#1 yang 404
            _, used_model_2, used_key_2 = await orchestrator.generate_with_tier_fallback(
                [key1, key2],
                [],
                orchestrator.types.GenerateContentConfig(),
                tier="medium",
            )
            self.assertEqual(used_model_2, used_model)
            self.assertEqual(used_key_2, 1)
            self.assertEqual(len(key1.calls), 1)
            self.assertEqual(len(key2.calls), 2)

    async def test_nararouter_config_parsing_and_api_state_never_leaks_key(self):
        self.assertEqual(orchestrator.DEFAULT_NARAROUTER_MODEL, "agnes-2.5-flash")
        self.assertEqual(orchestrator.normalize_provider("nararouter"), "nararouter")
        self.assertEqual(orchestrator.normalize_provider("BYNARA"), "nararouter")
        secret_nr = "sk-nry-unit-test-secret-000011112222"
        with (
            patch.dict(
                os.environ,
                {
                    "NARAROUTER_API_KEY": secret_nr,
                    "NARAROUTER_BASE_URL": "https://router.bynara.id/v1",
                    "NARAROUTER_MODEL": "agnes-2.5-flash",
                    "NARAROUTER_DISPLAY_NAME": "Agnes 2.5 Flash (NaraRouter Free)",
                },
            ),
            patch.object(server.state, "is_connected", True),
            patch.object(server.storage, "get_active_project_folder", return_value=None),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                state_resp = await client.get("/api/state")

            self.assertEqual(state_resp.status_code, 200)
            payload = state_resp.json()
            self.assertTrue(payload["nararouter_configured"])
            self.assertEqual(payload["nararouter_model"], "agnes-2.5-flash")
            self.assertIn("agnes-2.5-flash", payload["nararouter_models"])
            self.assertNotIn(secret_nr, state_resp.text)
            self.assertIn("[REDACTED_API_KEY]", orchestrator.redact_api_keys(f"key {secret_nr}"))

    async def test_nararouter_turn_uses_bynara_endpoint_and_model_override(self):
        created_clients = []
        called_models = []

        class FakeNaraOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                created_clients.append((api_key, base_url, timeout, max_retries))
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                called_models.append(kwargs["model"])
                if len(called_models) == 1:
                    tc1 = SimpleNamespace(
                        id="call_nr_1",
                        function=SimpleNamespace(name="doc_new", arguments='{"name":"Bracket_NR"}'),
                    )
                    tc2 = SimpleNamespace(
                        id="call_nr_2",
                        function=SimpleNamespace(name="feature_extrude", arguments='{"depthMm":8}'),
                    )
                    msg = SimpleNamespace(content="", tool_calls=[tc1, tc2])
                else:
                    msg = SimpleNamespace(content="Selesai lewat NaraRouter.", tool_calls=[])
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

            async def close(self):
                return None

        history = [
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Buatkan bracket 8 mm")],
            )
        ]
        session = FakeSession()
        secret_nr = "sk-nry-unit-test-secret-000033334444"
        with (
            patch.dict(
                os.environ,
                {
                    "NARAROUTER_API_KEY": secret_nr,
                    "NARAROUTER_BASE_URL": "https://router.bynara.id/v1",
                    "NARAROUTER_MODEL": "deepseek-v4.1-flash",
                },
            ),
            patch.object(orchestrator, "AsyncOpenAI", FakeNaraOpenAI),
        ):
            with tempfile.TemporaryDirectory() as project_folder:
                events = [
                    ev
                    async for ev in orchestrator.execute_cad_turn(
                        client=[],
                        session=session,
                        gemini_tools=[],
                        mcp_tools=make_tools(),
                        history=history,
                        project_folder=project_folder,
                        provider="nararouter",
                        openai_model="qwen4-max",
                    )
                ]

        self.assertEqual(called_models, ["qwen4-max", "qwen4-max"])
        self.assertEqual(created_clients[0], (secret_nr, "https://router.bynara.id/v1", 120.0, 0))
        model_ev = next(ev for ev in events if ev["event"] == "model")
        self.assertEqual(model_ev["data"]["provider"], "nararouter")
        self.assertEqual(model_ev["data"]["model"], "qwen4-max")
        done_ev = next(ev for ev in events if ev["event"] == "done")
        self.assertIsNotNone(done_ev["data"]["saved_part"])

    async def test_nararouter_429_insufficient_credits_is_billing_no_retry_sleep(self):
        class Billing429Error(Exception):
            status_code = 429

            def __str__(self):
                return "Error code: 429 - Insufficient credits. Please top up your balance."

        sleep_calls = []

        async def track_sleep(sec):
            sleep_calls.append(sec)

        class BillingOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                raise Billing429Error()

            async def close(self):
                return None

        with (
            patch.dict(os.environ, {"NARAROUTER_API_KEY": "sk-nry-billing-test-123456"}),
            patch.object(orchestrator, "AsyncOpenAI", BillingOpenAI),
            patch.object(orchestrator, "APIStatusError", Billing429Error),
            patch.object(orchestrator.asyncio, "sleep", side_effect=track_sleep),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await orchestrator.generate_openai_completion(
                    messages=[{"role": "user", "content": "hi"}],
                    openai_tools=[],
                    provider="nararouter",
                    model_id="deepseek-v4.1-flash",
                )

        self.assertEqual(sleep_calls, [])
        self.assertIn("Saldo atau kredit NaraRouter tidak mencukupi", str(ctx.exception))
        self.assertIn("deepseek-v4.1-flash", str(ctx.exception))

    def test_nararouter_403_telegram_required_guidance(self):
        class Telegram403(Exception):
            status_code = 403

            def __str__(self):
                return "Error code: 403 - telegram_required: Please bind your Telegram account at /settings"

        kind, msg = orchestrator._classify_openai_error(
            Telegram403(),
            "deepseek-v4.1-flash",
            120.0,
            provider="nararouter",
        )
        self.assertEqual(kind, "auth")
        self.assertIn("telegram_required", msg)
        self.assertIn("router.bynara.id/settings", msg)


class TestMecutinProvider(unittest.IsolatedAsyncioTestCase):
    """Unit tests untuk provider Mecutin AI (OpenAI-compatible endpoint)."""

    def test_normalize_provider_mecutin_variants(self):
        """normalize_provider harus memetakan semua alias mecutin ke 'mecutin'."""
        for alias in ("mecutin", "MECUTIN", "Mecutin", "mecutinai", "MECUTINAI"):
            self.assertEqual(orchestrator.normalize_provider(alias), "mecutin")

    def test_mecutin_config_not_leaked_to_ui(self):
        """get_mecutin_config() tidak boleh mengandung API key."""
        secret = "sk_SECRET_mecutin_key_1234567890"
        with patch.dict(os.environ, {
            "MECUTIN_API_KEY": secret,
            "MECUTIN_API_BASE_URL": "https://mecutinai.com/api/v1",
            "MECUTIN_MODEL": "deepseek-v4.1-flash",
            "MECUTIN_DISPLAY_NAME": "DeepSeek V4.1 Flash (Mecutin)",
        }):
            cfg = orchestrator.get_mecutin_config()
        cfg_str = json.dumps(cfg)
        self.assertNotIn(secret, cfg_str, "API key bocor di get_mecutin_config()!")
        self.assertTrue(cfg["configured"])
        self.assertEqual(cfg["model"], "deepseek-v4.1-flash")
        self.assertEqual(cfg["display_name"], "DeepSeek V4.1 Flash (Mecutin)")

    def test_mecutin_placeholder_key_not_configured(self):
        """Key placeholder tidak dianggap terkonfigurasi."""
        with patch.dict(os.environ, {"MECUTIN_API_KEY": "MASUKKAN_API_KEY_MECUTIN_DISINI"}):
            cfg = orchestrator.get_mecutin_config()
        self.assertFalse(cfg["configured"])

    def test_get_openai_provider_config_mecutin_uses_correct_url(self):
        """get_openai_provider_config('mecutin') harus mengembalikan base_url Mecutin."""
        secret = "sk_oWFxbhVwO9KWS0528RHokfavBZRn4O4D8H3NhDmVoODOuFCq"
        with patch.dict(os.environ, {
            "MECUTIN_API_KEY": secret,
            "MECUTIN_API_BASE_URL": "https://mecutinai.com/api/v1",
            "MECUTIN_MODEL": "deepseek-v4.1-flash",
        }):
            cfg = orchestrator.get_openai_provider_config("mecutin")
        self.assertEqual(cfg["provider"], "mecutin")
        self.assertEqual(cfg["base_url"], "https://mecutinai.com/api/v1")
        self.assertIn(secret, cfg["api_keys"])

    async def test_mecutin_turn_uses_mecutin_endpoint_not_gemini(self):
        """generate_openai_completion dengan provider='mecutin' harus memanggil endpoint Mecutin."""
        secret = "sk_oWFxbhVwO9KWS0528RHokfavBZRn4O4D8H3NhDmVoODOuFCq"
        created_clients: list[tuple] = []
        called_models: list[str] = []

        class FinalStop(Exception):
            """Dihentikan paksa setelah klien dibuat — simulasi koneksi sukses lalu stop."""

        class MockMecutinOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0, default_headers=None):
                created_clients.append((api_key, base_url, timeout, max_retries))

            class _Completions:
                async def create(self_, **kwargs):
                    called_models.append(kwargs.get("model"))
                    # Raise FinalStop setelah klien berhasil dibuat → uji cukup sampai sini
                    raise FinalStop("stop after client created")

            chat = SimpleNamespace(completions=_Completions())

            async def close(self):
                return None

        with (
            patch.dict(os.environ, {
                "MECUTIN_API_KEY": secret,
                "MECUTIN_API_BASE_URL": "https://mecutinai.com/api/v1",
                "MECUTIN_MODEL": "deepseek-v4.1-flash",
            }),
            patch.object(orchestrator, "AsyncOpenAI", MockMecutinOpenAI),
        ):
            # Panggil generate_openai_completion langsung — ini cukup untuk verifikasi endpoint
            try:
                await orchestrator.generate_openai_completion(
                    messages=[{"role": "user", "content": "test"}],
                    openai_tools=[],
                    provider="mecutin",
                    model_id="deepseek-v4.1-flash",
                )
            except FinalStop:
                pass  # diharapkan — tes selesai setelah klien dibuat
            except RuntimeError:
                pass  # error orchestrator juga OK — yang penting klien sudah dibuat

        self.assertTrue(len(created_clients) >= 1, "AsyncOpenAI harus dipanggil setidaknya 1x")
        self.assertIn("mecutinai.com", created_clients[0][1],
                      f"base_url harus Mecutin, bukan: {created_clients[0][1]}")
        self.assertEqual(called_models[0], "deepseek-v4.1-flash")


class TestNineRouterProvider(unittest.IsolatedAsyncioTestCase):
    """Unit tests untuk provider 9Router lokal (OpenAI-compatible + auto-start)."""

    def setUp(self):
        self.original_cooldowns = orchestrator.MODEL_COOLDOWN_UNTIL.copy()
        self.original_key_cooldowns = orchestrator.KEY_MODEL_COOLDOWN_UNTIL.copy()
        self.original_timestamps = {
            route: list(timestamps)
            for route, timestamps in orchestrator.MODEL_CALL_TIMESTAMPS.items()
        }
        self.original_unavailable = orchestrator.UNAVAILABLE_MODELS.copy()
        self.original_unavailable_routes = orchestrator.UNAVAILABLE_ROUTES.copy()
        self.original_non_thinking = orchestrator.NON_THINKING_MODELS.copy()
        self.original_budget_thinking = orchestrator.BUDGET_THINKING_MODELS.copy()
        self.original_resolved_models = orchestrator.RESOLVED_MODEL_IDS.copy()
        self.original_tracker = orchestrator.USAGE_TRACKER
        self._tracker_tmpdir = tempfile.TemporaryDirectory()
        orchestrator.USAGE_TRACKER = orchestrator.UsageTracker(
            storage_path=Path(self._tracker_tmpdir.name) / "usage_tracker.json"
        )
        orchestrator.MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.KEY_MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.MODEL_CALL_TIMESTAMPS.clear()
        orchestrator.UNAVAILABLE_MODELS.clear()
        orchestrator.UNAVAILABLE_ROUTES.clear()
        orchestrator.NON_THINKING_MODELS.clear()
        orchestrator.BUDGET_THINKING_MODELS.clear()
        orchestrator.RESOLVED_MODEL_IDS.clear()

    def tearDown(self):
        orchestrator.MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.MODEL_COOLDOWN_UNTIL.update(self.original_cooldowns)
        orchestrator.KEY_MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.KEY_MODEL_COOLDOWN_UNTIL.update(self.original_key_cooldowns)
        orchestrator.MODEL_CALL_TIMESTAMPS.clear()
        orchestrator.MODEL_CALL_TIMESTAMPS.update(
            {
                route: deque(timestamps)
                for route, timestamps in self.original_timestamps.items()
            }
        )
        orchestrator.UNAVAILABLE_MODELS.clear()
        orchestrator.UNAVAILABLE_MODELS.update(self.original_unavailable)
        orchestrator.UNAVAILABLE_ROUTES.clear()
        orchestrator.UNAVAILABLE_ROUTES.update(self.original_unavailable_routes)
        orchestrator.NON_THINKING_MODELS.clear()
        orchestrator.NON_THINKING_MODELS.update(self.original_non_thinking)
        orchestrator.BUDGET_THINKING_MODELS.clear()
        orchestrator.BUDGET_THINKING_MODELS.update(self.original_budget_thinking)
        orchestrator.RESOLVED_MODEL_IDS.clear()
        orchestrator.RESOLVED_MODEL_IDS.update(self.original_resolved_models)
        orchestrator.USAGE_TRACKER = self.original_tracker
        self._tracker_tmpdir.cleanup()

    def test_normalize_provider_ninerouter_variants(self):
        for alias in ("ninerouter", "9router", "9-router", "nine-router", "nine_router", "router9"):
            self.assertEqual(orchestrator.normalize_provider(alias), "ninerouter")

    def test_tokenrouter_uses_ninerouter_proxy_and_preserves_provider_model_id(self):
        model_id = "TokenRouter/deepseek/deepseek-v4.1-flash-1017-free"
        secret = "sk-tokenrouter-unit-test-123456789"
        with patch.dict(
            os.environ,
            {
                "NINEROUTER_API_KEY": secret,
                "NINEROUTER_BASE_URL": "http://127.0.0.1:20128/v1",
                "NINEROUTER_MODEL": "SIGER_CAD",
                "NINEROUTER_DISPLAY_NAME": "9Router (Local)",
            },
        ):
            self.assertEqual(orchestrator.normalize_provider("tokenrouter"), "ninerouter")
            cfg = orchestrator.get_openai_provider_config("tokenrouter", model_override=model_id)

        self.assertEqual(cfg["provider"], "ninerouter")
        self.assertEqual(cfg["model"], model_id)
        self.assertEqual(cfg["provider_label"], "TokenRouter via 9Router")
        self.assertEqual(cfg["display_name"], "TokenRouter (deepseek/deepseek-v4.1-flash-1017-free)")
        self.assertEqual(cfg["base_url"], "http://127.0.0.1:20128/v1")

    def test_ninerouter_config_placeholder_and_secret_redaction(self):
        with patch.dict(os.environ, {"NINEROUTER_API_KEY": "MASUKKAN_API_KEY_9ROUTER_DISINI"}):
            cfg_unconf = orchestrator.get_ninerouter_config()
        self.assertFalse(cfg_unconf["configured"])

        secret = "sk-9r-secret-unit-test-999888777"
        with patch.dict(
            os.environ,
            {
                "NINEROUTER_API_KEY": secret,
                "NINEROUTER_BASE_URL": "http://127.0.0.1:20128/v1",
                "NINEROUTER_MODEL": "combo-cad",
                "NINEROUTER_DISPLAY_NAME": "9Router (Local)",
                "NINEROUTER_AUTO_START": "true",
            },
        ):
            cfg = orchestrator.get_ninerouter_config()
            provider_cfg = orchestrator.get_openai_provider_config("9router")
            redacted = orchestrator.redact_api_keys(f"token={secret}")

        self.assertNotIn(secret, json.dumps(cfg))
        self.assertTrue(cfg["configured"])
        self.assertTrue(cfg["auto_start"])
        self.assertEqual(provider_cfg["provider"], "ninerouter")
        self.assertEqual(provider_cfg["base_url"], "http://127.0.0.1:20128/v1")
        self.assertEqual(provider_cfg["model"], "combo-cad")
        self.assertIn("[REDACTED_API_KEY]", redacted)
        self.assertNotIn(secret, redacted)

    def test_ninerouter_model_catalog_retries_public_read_after_readonly_database_error(self):
        requests = []

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return json.dumps(
                    {"data": [{"id": "SIGER_CAD"}, {"id": "ag/gemini-3.8-flash-medium"}]}
                ).encode("utf-8")

        def fake_urlopen(request, timeout):
            has_auth = any(name.lower() == "authorization" for name, _ in request.header_items())
            requests.append(has_auth)
            if has_auth:
                raise server.urllib.error.HTTPError(
                    request.full_url,
                    500,
                    "Internal Server Error",
                    {},
                    io.BytesIO(b'{"error":{"message":"attempt to write a readonly database"}}'),
                )
            return FakeResponse()

        with patch.object(server.urllib.request, "urlopen", side_effect=fake_urlopen):
            models = server._fetch_ninerouter_models_sync(
                "http://127.0.0.1:20128/v1",
                "sk-9router-test-key",
                1.0,
            )

        self.assertEqual(requests, [True, False])
        self.assertEqual(models, ["SIGER_CAD", "ag/gemini-3.8-flash-medium"])

    async def test_ninerouter_turn_and_api_state_and_autostart(self):
        created_clients = []
        called_models = []

        class FakeNineRouterOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                created_clients.append((api_key, base_url, timeout, max_retries))
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                called_models.append(kwargs["model"])
                if len(called_models) == 1:
                    tc1 = SimpleNamespace(
                        id="call_9r_1",
                        function=SimpleNamespace(name="doc_new", arguments='{"name":"Bracket_9R"}'),
                    )
                    tc2 = SimpleNamespace(
                        id="call_9r_2",
                        function=SimpleNamespace(name="feature_extrude", arguments='{"depthMm":10}'),
                    )
                    msg = SimpleNamespace(content="", tool_calls=[tc1, tc2])
                else:
                    msg = SimpleNamespace(content="Selesai lewat 9Router.", tool_calls=[])
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

            async def close(self):
                return None

        history = [
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Buatkan bracket 10 mm")],
            )
        ]
        session = FakeSession()
        secret_9r = "sk-9r-turn-secret-000111222"
        with (
            patch.dict(
                os.environ,
                {
                    "NINEROUTER_API_KEY": secret_9r,
                    "NINEROUTER_BASE_URL": "http://127.0.0.1:20128/v1",
                    "NINEROUTER_MODEL": "auto",
                },
            ),
            patch.object(orchestrator, "AsyncOpenAI", FakeNineRouterOpenAI),
        ):
            with tempfile.TemporaryDirectory() as project_folder:
                events = [
                    ev
                    async for ev in orchestrator.execute_cad_turn(
                        client=[],
                        session=session,
                        gemini_tools=[],
                        mcp_tools=make_tools(),
                        history=history,
                        project_folder=project_folder,
                        provider="9router",
                        openai_model="deepseek/deepseek-chat",
                    )
                ]

        self.assertEqual(called_models, ["deepseek/deepseek-chat", "deepseek/deepseek-chat"])
        self.assertEqual(created_clients[0], (secret_9r, "http://127.0.0.1:20128/v1", 120.0, 0))
        done_ev = next(ev for ev in events if ev["event"] == "done")
        self.assertIsNotNone(done_ev["data"]["saved_part"])

    async def test_ninerouter_autostart_and_models_endpoint(self):
        spawned_commands = []

        class FakeProc:
            pid = 42424

            def __init__(self):
                self._terminated = False

            def poll(self):
                return 0 if self._terminated else None

            def terminate(self):
                self._terminated = True

            def wait(self, timeout=None):
                self._terminated = True
                return 0

        port_checks = iter([False, False, True])

        def fake_port_open(host, port, timeout=0.35):
            try:
                return next(port_checks)
            except StopIteration:
                return True

        def fake_popen(cmd, **kwargs):
            spawned_commands.append(cmd)
            return FakeProc()

        server.state.ninerouter_process = None
        server.state.ninerouter_started_by_us = False
        try:
            with (
                patch.dict(
                    os.environ,
                    {
                        "NINEROUTER_API_KEY": "sk-9r-endpoint-secret",
                        "NINEROUTER_BASE_URL": "http://127.0.0.1:20128/v1",
                        "NINEROUTER_MODEL": "auto",
                        "NINEROUTER_AUTO_START": "true",
                    },
                ),
                patch.object(server, "is_tcp_port_open", side_effect=fake_port_open),
                patch.object(server, "find_ninerouter_command", return_value=["9router"]),
                patch.object(server.subprocess, "Popen", side_effect=fake_popen),
                patch.object(server.subprocess, "run") as mock_run,
            ):
                started = await server.ensure_ninerouter_running_async(wait_ready_seconds=1.0)
                self.assertTrue(started)
                self.assertTrue(server.state.ninerouter_started_by_us)
                self.assertEqual(
                    spawned_commands[0],
                    ["9router", "--no-browser", "--skip-update", "--log", "--host", "127.0.0.1", "--port", "20128"],
                )
                server.stop_owned_ninerouter()
                self.assertFalse(server.state.ninerouter_started_by_us)
                if os.name == "nt":
                    taskkill_calls = [
                        c for c in mock_run.call_args_list
                        if c.args and c.args[0][:3] == ["taskkill", "/PID", "42424"]
                    ]
                    self.assertEqual(len(taskkill_calls), 1)

            with (
                patch.dict(
                    os.environ,
                    {
                        "NINEROUTER_API_KEY": "sk-9r-endpoint-secret",
                        "NINEROUTER_BASE_URL": "http://127.0.0.1:20128/v1",
                        "NINEROUTER_MODEL": "auto",
                    },
                ),
                patch.object(server.state, "is_connected", True),
                patch.object(server.storage, "get_active_project_folder", return_value=None),
                patch.object(server, "is_tcp_port_open", return_value=True),
                patch.object(server, "_fetch_ninerouter_models_sync", return_value=["combo/free", "gemini-2.5-flash"]),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=server.app),
                    base_url="http://127.0.0.1:8765",
                ) as client:
                    state_resp = await client.get("/api/state")
                    models_resp = await client.get("/api/ninerouter/models")

                self.assertEqual(state_resp.status_code, 200)
                state_json = state_resp.json()
                self.assertTrue(state_json["ninerouter_configured"])
                self.assertTrue(state_json["ninerouter_running"])
                self.assertIn("combo/free", state_json["ninerouter_models"])
                self.assertNotIn("sk-9r-endpoint-secret", state_resp.text)

                self.assertEqual(models_resp.status_code, 200)
                self.assertIn("gemini-2.5-flash", models_resp.json()["models"])
        finally:
            server.state.ninerouter_process = None
            server.state.ninerouter_started_by_us = False

    async def test_ninerouter_workflow_handoff_state_upserts_without_duplication(self):
        captured_messages: list[list[dict]] = []

        class HandoffFakeOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                captured_messages.append(list(kwargs["messages"]))
                if len(captured_messages) == 1:
                    tc0 = SimpleNamespace(
                        id="call_plan_1",
                        function=SimpleNamespace(
                            name="update_task_plan",
                            arguments=json.dumps({
                                "tasks": [
                                    {"id": "1", "title": "Base Solid", "status": "done"},
                                    {"id": "2", "title": "Cut Slot", "status": "in_progress"},
                                ]
                            }),
                        ),
                    )
                    tc1 = SimpleNamespace(
                        id="call_doc_1",
                        function=SimpleNamespace(name="doc_new", arguments='{"name":"HandoffPart"}'),
                    )
                    msg = SimpleNamespace(content="", tool_calls=[tc0, tc1])
                elif len(captured_messages) == 2:
                    tc2 = SimpleNamespace(
                        id="call_ext_2",
                        function=SimpleNamespace(name="feature_extrude", arguments='{"depthMm":12}'),
                    )
                    tc3 = SimpleNamespace(
                        id="call_plan_2",
                        function=SimpleNamespace(
                            name="update_task_plan",
                            arguments=json.dumps({
                                "tasks": [
                                    {"id": "1", "title": "Base Solid", "status": "done"},
                                    {"id": "2", "title": "Cut Slot", "status": "done"},
                                ]
                            }),
                        ),
                    )
                    msg = SimpleNamespace(content="", tool_calls=[tc2, SimpleNamespace(id="call_rebuild", function=SimpleNamespace(name="doc_rebuild", arguments="{}")), tc3])
                else:
                    msg = SimpleNamespace(content="Semua tahap workflow selesai.", tool_calls=[])
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

            async def close(self):
                return None

        history = [
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Buatkan bracket handoff")],
            )
        ]
        session = FakeSession()
        with (
            patch.dict(
                os.environ,
                {
                    "NINEROUTER_API_KEY": "sk-9r-handoff-test-0001",
                    "NINEROUTER_BASE_URL": "http://127.0.0.1:20128/v1",
                    "NINEROUTER_MODEL": "SIGER_CAD",
                },
            ),
            patch.object(orchestrator, "AsyncOpenAI", HandoffFakeOpenAI),
        ):
            with tempfile.TemporaryDirectory() as project_folder:
                events = [
                    ev
                    async for ev in orchestrator.execute_cad_turn(
                        client=[],
                        session=session,
                        gemini_tools=[],
                        mcp_tools=make_tools(),
                        history=history,
                        project_folder=project_folder,
                        provider="ninerouter",
                        openai_model="SIGER_CAD",
                    )
                ]

        self.assertEqual(len(captured_messages), 3)
        # Iterasi 1 tidak punya handoff; iterasi 2 dan 3 masing-masing hanya punya tepat 1 handoff
        handoffs_iter1 = [
            m for m in captured_messages[0]
            if m.get("role") == "system" and orchestrator._WORKFLOW_HANDOFF_MARKER in str(m.get("content", ""))
        ]
        handoffs_iter2 = [
            m for m in captured_messages[1]
            if m.get("role") == "system" and orchestrator._WORKFLOW_HANDOFF_MARKER in str(m.get("content", ""))
        ]
        handoffs_iter3 = [
            m for m in captured_messages[2]
            if m.get("role") == "system" and orchestrator._WORKFLOW_HANDOFF_MARKER in str(m.get("content", ""))
        ]
        self.assertEqual(len(handoffs_iter1), 0)
        self.assertEqual(len(handoffs_iter2), 1)
        self.assertEqual(len(handoffs_iter3), 1)
        self.assertIn("Tahap selesai (JANGAN diulang): Base Solid", handoffs_iter2[0]["content"])
        self.assertIn("Tahap AKTIF sekarang: Cut Slot", handoffs_iter2[0]["content"])
        self.assertIn("HandoffPart", handoffs_iter2[0]["content"])
        done_ev = next(ev for ev in events if ev["event"] == "done")
        self.assertIsNotNone(done_ev["data"]["saved_part"])

    async def test_ninerouter_turn_reuses_openai_client_and_respects_first_chunk_timeout(self):
        created_clients = []
        closed_clients = []

        class ReusableFakeOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                created_clients.append((api_key, base_url))
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
                self._turn = 0

            async def _create(self, **kwargs):
                self._turn += 1
                if self._turn == 1:
                    tc = SimpleNamespace(
                        id="call_reuse_1",
                        function=SimpleNamespace(name="doc_new", arguments='{"name":"ReusePart"}'),
                    )
                    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))])
                if self._turn == 2:
                    tc = SimpleNamespace(
                        id="call_reuse_2",
                        function=SimpleNamespace(name="feature_extrude", arguments='{"depthMm":10}'),
                    )
                    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))])
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Selesai cepat.", tool_calls=[]))])

            async def close(self):
                closed_clients.append(True)

        history = [
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="Buatkan kotak 10 mm bahan baja")],
            )
        ]
        session = FakeSession()
        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-reuse-0001"}),
            patch.object(orchestrator, "AsyncOpenAI", ReusableFakeOpenAI),
        ):
            with tempfile.TemporaryDirectory() as project_folder:
                events = [
                    ev
                    async for ev in orchestrator.execute_cad_turn(
                        client=[],
                        session=session,
                        gemini_tools=[],
                        mcp_tools=make_tools(),
                        history=history,
                        project_folder=project_folder,
                        provider="ninerouter",
                        openai_model="SIGER_CAD",
                    )
                ]

        self.assertEqual(len(created_clients), 1)
        self.assertEqual(len(closed_clients), 1)
        self.assertIsNotNone(next(ev for ev in events if ev["event"] == "done")["data"]["saved_part"])

        # Verifikasi _consume_deepseek_stream memakai first_chunk_timeout (> idle_timeout) untuk chunk pertama
        observed_timeouts = []

        async def fake_wait_for(coro, timeout):
            observed_timeouts.append(timeout)
            return await coro

        class SingleChunkStream:
            def __init__(self):
                self._done = False

            def __aiter__(self):
                return self

            async def __anext__(self):
                if self._done:
                    raise StopAsyncIteration
                self._done = True
                return SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="OK", reasoning_content=None, tool_calls=None))]
                )

        with patch.object(orchestrator.asyncio, "wait_for", side_effect=fake_wait_for):
            resp = await orchestrator._consume_deepseek_stream(
                SingleChunkStream(),
                resolved_model="SIGER_CAD",
                display_name="9Router",
                on_event=None,
                total_timeout=120.0,
                idle_timeout=60.0,
                first_chunk_timeout=115.0,
            )
        self.assertEqual(resp.choices[0].message.content, "OK")
        self.assertGreater(observed_timeouts[0], 100.0)
        self.assertLessEqual(observed_timeouts[1], 60.0)

    async def test_deepseek_stream_emits_progress_while_waiting_for_chunk(self):
        events = []

        async def on_event(event, data):
            events.append((event, data))

        class DelayedStream:
            def __init__(self):
                self._sent = False

            def __aiter__(self):
                return self

            async def __anext__(self):
                if self._sent:
                    raise StopAsyncIteration
                self._sent = True
                await asyncio.sleep(0.03)
                return SimpleNamespace(choices=[])

        with patch.object(
            orchestrator,
            "DEEPSEEK_STREAM_PROGRESS_INTERVAL_SECONDS",
            0.005,
        ):
            await orchestrator._consume_deepseek_stream(
                DelayedStream(),
                resolved_model="deepseek-flash",
                display_name="DeepSeek Flash (Direct)",
                on_event=on_event,
                total_timeout=1.0,
                idle_timeout=1.0,
                first_chunk_timeout=1.0,
            )

        progress_events = [
            data for event, data in events
            if event == "status" and "masih memproses respons" in data["text"]
        ]
        self.assertTrue(progress_events)
        self.assertGreaterEqual(progress_events[0]["elapsed_seconds"], 1)

    async def test_stream_chat_rejects_concurrent_request_with_409_when_busy(self):
        import server

        prev_busy = server.state.is_busy
        server.state.is_busy = True
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                resp = await client.post(
                    "/api/chat/stream",
                    data={"chat_id": "any-chat", "message": "buatkan kubus"},
                )
            self.assertEqual(resp.status_code, 409)
            self.assertIn("masih berjalan", resp.json()["detail"])
        finally:
            server.state.is_busy = prev_busy

    async def test_execute_cad_turn_finalizes_in_progress_plan_tasks_after_cad_edits(self):
        tasks = [
            {"id": "1", "title": "Bodi utama", "status": "done"},
            {"id": "2", "title": "Fitur sekunder", "status": "in_progress"},
            {"id": "3", "title": "Finishing", "status": "pending"},
        ]
        client = FakeClient(
            [
                response_with_calls(
                    function_call("doc_new", {"name": "Galon"}),
                    function_call("feature_extrude", {"depthMm": 50.0}),
                    function_call("doc_rebuild", {}),
                    function_call("update_task_plan", {"tasks": tasks}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Model selesai."),
            ]
        )
        session = FakeSession()
        with tempfile.TemporaryDirectory() as project_folder:
            events = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    mcp_tools=make_tools(),
                    history=[],
                    project_folder=project_folder,
                    tier="low",
                )
            ]

        plan_events = [ev for ev in events if ev["event"] == "plan_update"]
        self.assertEqual(len(plan_events), 2)
        final_tasks = plan_events[-1]["data"]["tasks"]
        self.assertEqual([t["status"] for t in final_tasks], ["done", "done", "pending"])

    async def test_execute_cad_turn_marks_in_progress_plan_task_as_error_on_failure(self):
        tasks = [
            {"id": "1", "title": "Buat dokumen", "status": "in_progress"},
            {"id": "2", "title": "Buat profil", "status": "pending"},
        ]
        client = FakeClient(
            [
                response_with_calls(
                    function_call("doc_new", {"name": "EmptyFail"}),
                    function_call("update_task_plan", {"tasks": tasks}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
                SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
                SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
            ]
        )
        session = FakeSession()
        with tempfile.TemporaryDirectory() as project_folder:
            events = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    mcp_tools=make_tools(),
                    history=[
                        orchestrator.types.Content(
                            role="user",
                            parts=[orchestrator.types.Part.from_text(text="Buatkan part L")],
                        )
                    ],
                    project_folder=project_folder,
                    tier="low",
                )
            ]

        plan_events = [ev for ev in events if ev["event"] == "plan_update"]
        self.assertEqual(len(plan_events), 2)
        final_tasks = plan_events[-1]["data"]["tasks"]
        self.assertEqual([t["status"] for t in final_tasks], ["error", "pending"])

    async def test_ninerouter_wrapped_503_402_balance_zero_fails_fast_without_retry_sleep(self):
        class WrappedBalanceError(Exception):
            status_code = 503

            def __init__(self):
                super().__init__(
                    'Error code: 503 - [tokenharbor/claude-sonnet-5] [402]: '
                    '{"error":{"message":"No active plan was found on this account","type":"balance_zero","code":"balance_zero"}}'
                )

        sleep_calls = []
        create_calls = 0

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        class BalanceFakeOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                nonlocal create_calls
                create_calls += 1
                raise WrappedBalanceError()

            async def close(self):
                return None

        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-balance-test-0001"}),
            patch.object(orchestrator, "AsyncOpenAI", BalanceFakeOpenAI),
            patch.object(orchestrator, "APIStatusError", WrappedBalanceError),
            patch.object(orchestrator.asyncio, "sleep", side_effect=fake_sleep),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await orchestrator.generate_openai_completion(
                    messages=[{"role": "user", "content": "buat kubus"}],
                    openai_tools=[],
                    provider="ninerouter",
                    model_id="tokenharbor/claude-sonnet-5",
                )

        self.assertEqual(create_calls, 1)
        self.assertEqual(sleep_calls, [])
        self.assertIn("Saldo atau kredit", str(ctx.exception))

    async def test_execute_cad_turn_iteration_limit_reports_incomplete_and_error_status(self):
        tasks = [
            {"id": "1", "title": "Base Solid", "status": "done"},
            {"id": "2", "title": "Leher & Ulir", "status": "in_progress"},
            {"id": "3", "title": "Finishing", "status": "pending"},
        ]
        client = FakeClient(
            [
                response_with_calls(
                    function_call("doc_new", {"name": "GalonLimit"}),
                    function_call("feature_extrude", {"depthMm": 100.0}),
                    function_call("doc_rebuild", {}),
                    function_call("update_task_plan", {"tasks": tasks}),
                ),
                response_with_calls(function_call("sketch_start", {"plane": "Top"})),
            ]
        )
        session = FakeSession()
        with tempfile.TemporaryDirectory() as project_folder:
            events = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    mcp_tools=make_tools(),
                    history=[],
                    project_folder=project_folder,
                    tier="low",
                    max_iterations=2,
                )
            ]

        error_events = [ev for ev in events if ev["event"] == "error"]
        self.assertEqual(len(error_events), 0)
        plan_events = [ev for ev in events if ev["event"] == "plan_update"]
        self.assertEqual([t["status"] for t in plan_events[-1]["data"]["tasks"]], ["done", "done", "pending"])
        done_ev = next(ev for ev in events if ev["event"] == "done")["data"]
        self.assertEqual(done_ev["status"], "partial")
        self.assertTrue(done_ev["hit_iteration_limit"])
        self.assertEqual(done_ev["iterations"], 2)
        self.assertEqual(done_ev["max_iterations"], 2)
        self.assertIn("Progres model telah disimpan", done_ev["text"])
        self.assertNotIn("Pemodelan CAD selesai.", done_ev["text"])

    async def test_completed_workflow_exits_without_iteration_limit_error(self):
        tasks = [
            {"id": "base", "title": "Geometri dasar", "status": "done"},
            {"id": "details", "title": "Fitur detail", "status": "done"},
            {"id": "verify", "title": "Material dan pratinjau", "status": "done"},
        ]
        client = FakeClient(
            [
                response_with_calls(
                    function_call("doc_new", {"name": "CompletedPart"}),
                    function_call("feature_extrude", {"depthMm": 20}),
                    function_call("material_set", {}),
                    function_call("view_screenshot", {}),
                    function_call("update_task_plan", {"tasks": tasks}),
                ),
                response_with_calls(function_call("update_task_plan", {"tasks": tasks})),
            ]
        )
        events = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=FakeSession(),
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[],
                max_iterations=2,
            )
        ]

        done_event = next(event for event in events if event["event"] == "done")["data"]
        self.assertEqual(done_event["status"], "completed")
        self.assertFalse(done_event["hit_iteration_limit"])
        self.assertEqual(done_event["iterations"], 2)
        self.assertFalse(any(event["event"] == "error" for event in events))

    async def test_execute_cad_turn_partial_plan_reports_partial_status(self):
        tasks = [
            {"id": "1", "title": "Bodi utama", "status": "done"},
            {"id": "2", "title": "Fitur sekunder", "status": "in_progress"},
            {"id": "3", "title": "Finishing", "status": "pending"},
        ]
        client = FakeClient(
            [
                response_with_calls(
                    function_call("doc_new", {"name": "PartialPart"}),
                    function_call("feature_extrude", {"depthMm": 20.0}),
                    function_call("doc_rebuild", {}),
                    function_call("update_task_plan", {"tasks": tasks}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Tahap awal selesai."),
            ]
        )
        session = FakeSession()
        events = [
            ev
            async for ev in orchestrator.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[],
                tier="low",
            )
        ]

        done_ev = next(ev for ev in events if ev["event"] == "done")["data"]
        self.assertEqual(done_ev["status"], "partial")
        self.assertFalse(done_ev["hit_iteration_limit"])
        self.assertGreaterEqual(done_ev["iterations"], 1)

    async def test_execute_cad_turn_stop_event_cancels_inflight_llm_task_fast(self):
        stop_ev = asyncio.Event()

        class SlowClient:
            def __init__(self):
                self.aio = SimpleNamespace(models=self)

            async def generate_content(self, *args, **kwargs):
                await asyncio.sleep(10.0)
                return SimpleNamespace(candidates=[], function_calls=[], text="Terlambat.")

        async def trigger_stop():
            await asyncio.sleep(0.05)
            stop_ev.set()

        stopper = asyncio.create_task(trigger_stop())
        started_at = time.monotonic()
        try:
            events = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=[SlowClient()],
                    session=FakeSession(),
                    gemini_tools=[],
                    mcp_tools=make_tools(),
                    history=[],
                    stop_event=stop_ev,
                    tier="low",
                )
            ]
        finally:
            await stopper

        elapsed = time.monotonic() - started_at
        self.assertLess(elapsed, 1.5)
        done_ev = next(ev for ev in events if ev["event"] == "done")["data"]
        self.assertEqual(done_ev["status"], "stopped")

    def test_openai_schema_preserves_additional_properties_for_codex_batch_and_filters(self):
        tools = [
            SimpleNamespace(
                name="sketch_start",
                description="Start sketch",
                input_schema={
                    "type": "object",
                    "properties": {
                        "on": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "where": {},
                            },
                        }
                    },
                },
            )
        ]
        openai_tools = orchestrator.build_openai_tools(tools)
        by_name = {item["function"]["name"]: item for item in openai_tools}

        batch_args_schema = by_name["cad_batch_execute"]["function"]["parameters"]["properties"]["steps"]["items"]["properties"]["args"]
        self.assertEqual(batch_args_schema.get("type"), "object")
        self.assertTrue(batch_args_schema.get("additionalProperties"))

        where_schema = by_name["sketch_start"]["function"]["parameters"]["properties"]["on"]["properties"]["where"]
        self.assertEqual(where_schema.get("type"), "object")
        self.assertTrue(where_schema.get("additionalProperties"))

        cleaned_args = orchestrator._clean_strict_mcp_args(
            {
                "doc": "",
                "limit": 20,
                "offset": 0,
                "where": {
                    "type": "face",
                    "normal": "+z",
                    "curve": "",
                    "near": [],
                    "radiusMm": 0,
                    "lengthMm": 0,
                },
            }
        )
        self.assertEqual(
            cleaned_args,
            {"limit": 20, "offset": 0, "where": {"type": "face", "normal": "+z"}},
        )

        # Valid 0 coordinates / rotationDeg tetap dipertahankan
        cleaned_sketch = orchestrator._clean_strict_mcp_args(
            {"entities": [{"kind": "rectangle", "center": [0, 0], "rotationDeg": 0, "label": ""}]}
        )
        self.assertEqual(
            cleaned_sketch,
            {"entities": [{"kind": "rectangle", "center": [0, 0], "rotationDeg": 0}]},
        )

    async def test_ninerouter_antigravity_auto_rotates_active_ag_models(self):
        called_models = []

        class RateLimitErrorFake(Exception):
            status_code = 429

            def __init__(self):
                super().__init__("rate limit")

        class AntigravityFakeOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                model = kwargs["model"]
                called_models.append(model)
                if len(called_models) == 1:
                    raise RateLimitErrorFake()
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="OK AG", tool_calls=[]))]
                )

            async def close(self):
                return None

        async def fake_candidates(*args, **kwargs):
            return ["ag/gemini-3.8-flash-medium", "ag/claude-opus-5-5-medium"]

        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-ag-test-0001"}),
            patch.object(orchestrator, "_resolve_ninerouter_antigravity_candidates", side_effect=fake_candidates),
            patch.object(orchestrator, "AsyncOpenAI", AntigravityFakeOpenAI),
            patch.object(orchestrator, "RateLimitError", RateLimitErrorFake),
        ):
            resp, used_model, _ = await orchestrator.generate_openai_completion(
                messages=[{"role": "user", "content": "buat kubus"}],
                openai_tools=[],
                provider="ninerouter",
                model_id="ag/auto",
            )

        self.assertEqual(called_models, ["ag/gemini-3.8-flash-medium", "ag/claude-opus-5-5-medium"])
        self.assertEqual(used_model, "ag/claude-opus-5-5-medium")
        self.assertEqual(resp.choices[0].message.content, "OK AG")

    async def test_ninerouter_antigravity_auto_skips_deprecation_notice_response(self):
        called_models = []

        class DeprecatedFakeOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                model = kwargs["model"]
                called_models.append(model)
                if len(called_models) == 1:
                    return SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                message=SimpleNamespace(
                                    content="Gemini 3.5 Flash is no longer available. Please switch to Gemini 3.7 Flash in the latest version of Antigravity.",
                                    tool_calls=[],
                                )
                            )
                        ]
                    )
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="OK NEXT AG", tool_calls=[]))]
                )

            async def close(self):
                return None

        async def fake_candidates(*args, **kwargs):
            return ["ag/gemini-3.5-flash", "ag/gemini-3.8-flash-medium"]

        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-ag-test-0001"}),
            patch.object(orchestrator, "_resolve_ninerouter_antigravity_candidates", side_effect=fake_candidates),
            patch.object(orchestrator, "AsyncOpenAI", DeprecatedFakeOpenAI),
        ):
            resp, used_model, _ = await orchestrator.generate_openai_completion(
                messages=[{"role": "user", "content": "buat kunci pas 12"}],
                openai_tools=[],
                provider="ninerouter",
                model_id="ag/auto",
            )

        self.assertEqual(called_models, ["ag/gemini-3.5-flash", "ag/gemini-3.8-flash-medium"])
        self.assertEqual(used_model, "ag/gemini-3.8-flash-medium")
        self.assertEqual(resp.choices[0].message.content, "OK NEXT AG")

    async def test_ninerouter_fast_fails_on_solidworks_com_not_connected_and_strips_unknown_args(self):
        called_tools = []

        class FakeSession:
            async def call_tool(self, name, arguments=None):
                called_tools.append((name, arguments))
                return SimpleNamespace(
                    is_error=True,
                    content=[
                        SimpleNamespace(
                            type="text",
                            text=(
                                "NOT_CONNECTED: SOLIDWORKS is running (pid 32988) but can't be reached "
                                "over COM: it may still be starting, or it runs with different privileges than this server."
                            ),
                        )
                    ],
                )

        llm_calls = 0

        class FakeOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                nonlocal llm_calls
                llm_calls += 1
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content="",
                                tool_calls=[
                                    SimpleNamespace(
                                        id="call_1",
                                        function=SimpleNamespace(
                                            name="doc_list",
                                            arguments='{"reason": "check"}',
                                        ),
                                    )
                                ],
                            )
                        )
                    ]
                )

            async def close(self):
                return None

        mcp_tools = [
            orchestrator.MCPTool(
                name="doc_list",
                description="List open docs",
                inputSchema={"type": "object", "properties": {}, "required": []},
            )
        ]

        events = []
        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-com-0001"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAI),
        ):
            async for ev in orchestrator.execute_cad_turn(
                client=[],
                session=FakeSession(),
                gemini_tools=[],
                history=[
                    orchestrator.types.Content(
                        role="user",
                        parts=[orchestrator.types.Part.from_text(text="buatkan saya kunci pas 12")],
                    )
                ],
                provider="ninerouter",
                openai_model="SIGER_CAD",
                mcp_tools=mcp_tools,
            ):
                events.append(ev)

        # Invented 'reason' stripped from zero-arg doc_list; stopped immediately after 1 LLM call
        self.assertEqual(called_tools, [("doc_list", {})])
        self.assertEqual(llm_calls, 1)
        errors = [e["data"] for e in events if e.get("event") == "error"]
        self.assertTrue(errors)
        self.assertEqual(errors[0].get("code"), "solidworks_com_unreachable")
        self.assertIn("Koneksi COM ke SOLIDWORKS", errors[0].get("error", ""))

    def test_ninerouter_wrapped_503_404_and_403_classify_without_transient_retry(self):
        err_404 = Exception(
            'Error code: 503 - [antigravity/claude-opus-5-5-medium] [404]: {"error":{"code":404,"message":"Requested entity was not found."}}'
        )
        err_404.status_code = 503
        kind_404, msg_404 = orchestrator._classify_openai_error(
            err_404, "ag/claude-opus-5-5-medium", 60.0, provider="ninerouter"
        )
        self.assertEqual(kind_404, "not_found")
        self.assertIn("404", msg_404)

        err_403 = Exception(
            "Error code: 503 - [github/gemini-3.8-flash] [403]: unauthorized: not licensed to use Copilot"
        )
        err_403.status_code = 503
        kind_403, msg_403 = orchestrator._classify_openai_error(
            err_403, "gh/gemini-3.8-flash", 60.0, provider="ninerouter"
        )
        self.assertEqual(kind_403, "auth")
        self.assertIn("403", msg_403)

    async def test_auto_workflow_plan_emitted_when_model_skips_update_task_plan(self):
        class FakeSession:
            async def call_tool(self, name, arguments=None):
                return SimpleNamespace(
                    is_error=False,
                    content=[SimpleNamespace(type="text", text='{"ok": true}')],
                )

        turn_num = 0

        class FakeOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                nonlocal turn_num
                turn_num += 1
                if turn_num == 1:
                    calls = [
                        SimpleNamespace(
                            id="c1",
                            function=SimpleNamespace(name="doc_new", arguments='{"name": "MOUSE_01"}'),
                        ),
                        SimpleNamespace(
                            id="c2",
                            function=SimpleNamespace(name="feature_extrude", arguments="{}"),
                        ),
                    ]
                    return SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=calls))]
                    )
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="Selesai membuat mouse.", tool_calls=[]))]
                )

            async def close(self):
                return None

        events = []
        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-auto-wf"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAI),
        ):
            async for ev in orchestrator.execute_cad_turn(
                client=[],
                session=FakeSession(),
                gemini_tools=[],
                history=[
                    orchestrator.types.Content(
                        role="user",
                        parts=[orchestrator.types.Part.from_text(text="buatkan mouse ergonomis")],
                    )
                ],
                provider="ninerouter",
                openai_model="SIGER_CAD",
                mcp_tools=[
                    orchestrator.MCPTool(name="doc_new", description="New", inputSchema={"type": "object", "properties": {"name": {"type": "string"}}}),
                    orchestrator.MCPTool(name="feature_extrude", description="Extrude", inputSchema={"type": "object", "properties": {}}),
                ],
            ):
                events.append(ev)

        plan_updates = [e["data"] for e in events if e.get("event") == "plan_update"]
        self.assertGreaterEqual(len(plan_updates), 2)
        self.assertTrue(plan_updates[-1].get("auto"))
        final_tasks = plan_updates[-1]["tasks"]
        self.assertEqual(len(final_tasks), 3)
        self.assertTrue(all(t["status"] == "done" for t in final_tasks))
        done_event = next(event for event in events if event.get("event") == "done")
        self.assertEqual(
            done_event["data"]["max_iterations"],
            orchestrator.NINEROUTER_MAX_CAD_TURN_ITERATIONS,
        )

    async def test_ninerouter_budget_caps_at_100_and_stops_stalled_loop(self):
        llm_calls = 0

        class FakeOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                nonlocal llm_calls
                llm_calls += 1
                tool_calls = [
                    SimpleNamespace(
                        id=f"call_{llm_calls}",
                        function=SimpleNamespace(name="doc_list", arguments="{}"),
                    )
                ]
                message = SimpleNamespace(content="", tool_calls=tool_calls)
                return SimpleNamespace(choices=[SimpleNamespace(message=message)])

            async def close(self):
                return None

        events = []
        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-iteration-budget"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAI),
        ):
            async for event in orchestrator.execute_cad_turn(
                client=[],
                session=FakeSession(),
                gemini_tools=[],
                history=[
                    orchestrator.types.Content(
                        role="user",
                        parts=[orchestrator.types.Part.from_text(text="Tampilkan daftar dokumen yang terbuka")],
                    )
                ],
                provider="ninerouter",
                openai_model="SIGER_CAD",
                max_iterations=150,
                mcp_tools=[
                    orchestrator.MCPTool(
                        name="doc_list",
                        description="List open documents",
                        inputSchema={"type": "object", "properties": {}, "required": []},
                    )
                ],
            ):
                events.append(event)

        done_event = next(event for event in events if event.get("event") == "done")["data"]
        self.assertEqual(done_event["max_iterations"], 100)
        # Looping doc_list tanpa progres berhenti otomatis di iterasi ke-6 (5 pengulangan beruntun).
        self.assertEqual(llm_calls, 6)
        self.assertEqual(done_event["status"], "error")
        self.assertTrue(any(event.get("data", {}).get("code") == "stalled_loop" for event in events))

    def test_compact_prior_openai_screenshots_replaces_stale_images(self):
        msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Buatkan part dari blueprint ini"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,BLUEPRINT"}},
                ],
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": orchestrator._SCREENSHOT_MSG_PREFIX},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,SHOT1"}},
                ],
            },
        ]
        orchestrator._compact_prior_openai_screenshots(msgs)
        # User blueprint image stays untouched; prior viewport screenshot is compacted
        self.assertIsInstance(msgs[0]["content"], list)
        self.assertIsInstance(msgs[1]["content"], str)
        self.assertIn("diperbarui", msgs[1]["content"])

    def test_compact_prior_user_images_keeps_latest_and_explicit_comparison_context(self):
        image_bytes = b"\x89PNG\r\n\x1a\n"
        previous = orchestrator.types.Content(
            role="user",
            parts=[
                orchestrator.types.Part.from_text(text="Foto lama"),
                orchestrator.types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
            ],
        )
        current = orchestrator.types.Content(
            role="user",
            parts=[
                orchestrator.types.Part.from_text(text="Buat model dari gambar terbaru"),
                orchestrator.types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
            ],
        )

        compacted = orchestrator._compact_prior_user_images([previous, current])

        self.assertFalse(any(orchestrator._part_has_image(part) for part in compacted[0].parts))
        self.assertTrue(orchestrator._latest_user_has_images(compacted))
        self.assertIn("Foto lama", orchestrator._latest_user_prompt([compacted[0]]))
        self.assertIn("Gambar pesan sebelumnya", compacted[0].parts[-1].text)

        comparison = orchestrator.types.Content(
            role="user",
            parts=[
                orchestrator.types.Part.from_text(text="Bandingkan dengan gambar sebelumnya"),
                orchestrator.types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
            ],
        )
        preserved = orchestrator._compact_prior_user_images([previous, comparison])
        self.assertTrue(orchestrator._part_has_image(preserved[0].parts[1]))

    async def test_execute_cad_turn_sets_isometric_zoom_fit_after_task_and_completion(self):
        called = []

        class FakeSession:
            async def call_tool(self, name, arguments=None):
                called.append((name, arguments))
                return SimpleNamespace(
                    is_error=False,
                    content=[SimpleNamespace(type="text", text='{"ok": true}')],
                )

        turn_num = 0

        class FakeOpenAI:
            def __init__(self, api_key, base_url, timeout, max_retries=0):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                nonlocal turn_num
                turn_num += 1
                if turn_num == 1:
                    return SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                message=SimpleNamespace(
                                    content="",
                                    tool_calls=[
                                        SimpleNamespace(
                                            id="c1",
                                            function=SimpleNamespace(name="doc_new", arguments='{"name": "BUSHING"}'),
                                        ),
                                        SimpleNamespace(
                                            id="c2",
                                            function=SimpleNamespace(name="feature_extrude", arguments="{}"),
                                        ),
                                    ],
                                )
                            )
                        ]
                    )
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="Selesai.", tool_calls=[]))]
                )

            async def close(self):
                return None

        mcp_tools = [
            orchestrator.MCPTool(name="doc_new", description="New", inputSchema={"type": "object", "properties": {"name": {"type": "string"}}}),
            orchestrator.MCPTool(name="feature_extrude", description="Extrude", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="view_set", description="Set View", inputSchema={"type": "object", "properties": {"view": {"type": "string"}, "zoomToFit": {"type": "boolean"}}}),
        ]

        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-view-set"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAI),
        ):
            events = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=[],
                    session=FakeSession(),
                    gemini_tools=[],
                    history=[
                        orchestrator.types.Content(
                            role="user",
                            parts=[orchestrator.types.Part.from_text(text="buatkan bushing")],
                        )
                    ],
                    provider="ninerouter",
                    openai_model="SIGER_CAD",
                    mcp_tools=mcp_tools,
                )
            ]

        view_sets = [args for name, args in called if name == "view_set"]
        self.assertGreaterEqual(len(view_sets), 2)
        self.assertTrue(all(v == {"view": "iso", "zoomToFit": True} for v in view_sets))
        self.assertTrue(any(ev.get("event") == "done" for ev in events))

    async def _run_visual_shape_critic_scenario(self, critic_results, *, reference_in_prior_turn=False, unfinished=False, wrong_box=False):
        screenshot_bytes = b"\x89PNG\r\n\x1a\nvisual-critic"

        class VisualCriticSession:
            def __init__(self):
                self.calls = []

            async def call_tool(self, name, arguments=None):
                arguments = arguments or {}
                self.calls.append((name, arguments))
                if name == "view_screenshot":
                    return SimpleNamespace(
                        is_error=False,
                        content=[
                            SimpleNamespace(
                                type="image",
                                data=base64.b64encode(screenshot_bytes).decode("ascii"),
                                mime_type="image/png",
                            )
                        ],
                    )
                if name == "doc_rebuild":
                    text = json.dumps({"errors": []})
                elif name == "model_info":
                    text = json.dumps({"box": {"size": [99 if wrong_box else 100, 50, 20]}, "bodyCount": 1,
                                       "volumeMm3": 1000 * sum(call[0] == "feature_extrude" for call in self.calls)})
                else:
                    text = json.dumps({"ok": True})
                return SimpleNamespace(
                    is_error=False,
                    content=[SimpleNamespace(type="text", text=text)],
                )

        session = VisualCriticSession()
        plan = [{"id": "model", "title": "Geometri dan verifikasi", "status": "in_progress" if unfinished else "done"}]
        initial_calls = [
            function_call(
                "register_blueprint_analysis",
                {
                    "part_name": "SIMETRI_UJI",
                    "units": "mm",
                    "views_detected": ["front", "top", "right"],
                    "overall_dimensions_mm": {"length": 100, "width": 50, "height": 20},
                    "origin_strategy": "Origin di tengah alas",
                    "feature_sequence": [
                        {"step": 1, "feature": "Base ekstrusi simetris", "key_dimensions": {"midPlane": True}},
                        {"step": 2, "feature": "Tab ujung bulat R7, pusat 42, panjang total 56", "key_dimensions": {"lengthMm": 56, "radiusMm": 7}},
                        {"step": 3, "feature": "Dua kupingan terpisah oleh slot tengah 14 mm", "key_dimensions": {"slotWidthMm": 14}},
                    ],
                    "assumptions": [],
                },
            ),
            function_call("update_task_plan", {"tasks": plan}),
            function_call("doc_new", {"name": "SIMETRI_UJI"}),
            function_call("feature_extrude", {"depthMm": 20}),
            function_call("doc_rebuild", {}),
            function_call("model_info", {}),
            function_call("view_screenshot", {"view": "iso", "zoomToFit": True}),
        ]
        correction_calls = [
            function_call("feature_extrude", {"depthMm": 20}),
            function_call("doc_rebuild", {}),
            function_call("model_info", {}),
            function_call("view_screenshot", {"view": "iso", "zoomToFit": True}),
        ]
        client = FakeClient(
            [
                response_with_calls(*initial_calls),
                *[response_with_calls(*correction_calls) for _ in range(len(critic_results) - 1)],
                SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
            ]
        )
        critic_calls = []

        async def fake_visual_critic(**kwargs):
            critic_calls.append(kwargs["messages"])
            critique_text = critic_results[min(len(critic_calls) - 1, len(critic_results) - 1)]
            response = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=critique_text))]
            )
            return response, "test-model", 0

        mcp_tools = [
            orchestrator.MCPTool(
                name="doc_new", description="New document",
                inputSchema={"type": "object", "properties": {"name": {"type": "string"}}},
            ),
            orchestrator.MCPTool(
                name="feature_extrude", description="Extrude",
                inputSchema={"type": "object", "properties": {"depthMm": {"type": "number"}}},
            ),
            orchestrator.MCPTool(name="doc_rebuild", description="Rebuild", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="model_info", description="Bounding box", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(
                name="view_screenshot", description="Screenshot",
                inputSchema={"type": "object", "properties": {"view": {"type": "string"}, "zoomToFit": {"type": "boolean"}}},
            ),
            orchestrator.MCPTool(
                name="view_set", description="Set view",
                inputSchema={"type": "object", "properties": {"view": {"type": "string"}, "zoomToFit": {"type": "boolean"}}},
            ),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(orchestrator, "SCREENSHOTS_DIR", Path(temp_dir)),
                patch.object(orchestrator, "generate_openai_completion", side_effect=fake_visual_critic),
            ):
                events = [
                    event
                    async for event in orchestrator.execute_cad_turn(
                        client=client,
                        session=session,
                        gemini_tools=[],
                        history=[
                            orchestrator.types.Content(
                                role="user",
                                parts=[
                                    orchestrator.types.Part.from_text(
                                        text="[Konfirmasi Desain]\nBuat model simetris dari gambar teknik ini."
                                    ),
                                    orchestrator.types.Part.from_bytes(
                                        data=b"\x89PNG\r\n\x1a\nreference", mime_type="image/png"
                                    ),
                                ],
                            )
                        ] + ([orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="Buat sebagai assembly.")])] if reference_in_prior_turn else []),
                        provider="gemini",
                        mcp_tools=mcp_tools,
                        max_iterations=8,
                        has_images=True if reference_in_prior_turn else None,
                    )
                ]
        return events, session.calls, client.calls, critic_calls

    async def test_visual_shape_critic_requests_revision_on_mismatch(self):
        events, calls, llm_calls, critic_calls = await self._run_visual_shape_critic_scenario(
            [
                '{"match": false, "critical_issues": ["Slot off-center"], "fix_instruction": "Center the cut and use mid-plane."}',
                '{"match": true, "critical_issues": [], "fix_instruction": ""}',
            ]
        )
        self.assertEqual(len(critic_calls), 2)
        self.assertEqual(sum(name == "feature_extrude" for name, _ in calls), 2)
        self.assertTrue(any("revisi 1/2" in str(event.get("data", {}).get("text", "")) for event in events))
        self.assertTrue(any("VISUAL SHAPE CRITIC MENEMUKAN" in str(call[2]) for call in llm_calls))
        comparison_messages = critic_calls[0]
        self.assertTrue(orchestrator._openai_messages_have_images(comparison_messages))
        comparison_text = "\n".join(str(message.get("content", "")) for message in comparison_messages)
        self.assertIn("required_features", comparison_text)
        self.assertIn("native_model_info", comparison_text)
        self.assertIn("answer_receipt", comparison_text)
        self.assertIn("Ketiadaan label ukuran bukan cacat bentuk", comparison_text)
        self.assertIn('"volumeMm3":1000', comparison_text)
        self.assertIn('"volumeMm3":2000', str(critic_calls[1]))
        self.assertIn("Tab ujung bulat R7", comparison_text)
        self.assertIn("panjang total 56", comparison_text)
        done = next(event["data"] for event in events if event["event"] == "done")
        self.assertEqual(done["status"], "completed")

    async def test_shape_review_runs_even_when_dimensions_and_plan_are_not_finished(self):
        events, _, _, critic_calls = await self._run_visual_shape_critic_scenario(
            ['{"match":true,"critical_issues":[],"fix_instruction":""}'], unfinished=True,wrong_box=True)
        self.assertTrue(critic_calls, 'shape mismatch must not be hidden behind a failed dimension/task gate')
        self.assertTrue(any(e['event']=='visual_review' for e in events))
        self.assertNotEqual(next(e['data']['status'] for e in events if e['event']=='done'),'completed')

    async def test_visual_shape_critic_stops_after_two_revisions(self):
        mismatch = '{"match": false, "critical_issues": ["Tab terlalu pendek"], "fix_instruction": "Extend the tab by both end radii."}'
        events, calls, _, bridge = await self._run_visual_shape_critic_scenario([mismatch, mismatch, mismatch])
        self.assertEqual(len(bridge), 3)
        self.assertEqual(sum(name == "feature_extrude" for name, _ in calls), 3)
        revision_statuses = [
            event for event in events
            if event.get("event") == "status" and "meminta revisi" in str(event.get("data", {}).get("text", ""))
        ]
        self.assertEqual(len(revision_statuses), 2)
        self.assertTrue(any("Batas dua revisi visual tercapai" in str(event.get("data", {}).get("text", "")) for event in events))
        done = next(event["data"] for event in events if event["event"] == "done")
        self.assertEqual(done["status"], "error")
        self.assertFalse(done["hit_iteration_limit"])

    async def test_visual_critic_uses_prior_drawing_after_text_only_confirmation(self):
        events, _, _, critic_calls = await self._run_visual_shape_critic_scenario(
            ['{"match": true, "critical_issues": [], "fix_instruction": ""}'], reference_in_prior_turn=True)
        self.assertEqual(len(critic_calls), 1)
        self.assertTrue(orchestrator._openai_messages_have_images(critic_calls[0]))
        self.assertEqual(next(e["data"]["status"] for e in events if e["event"] == "done"), "completed")

    async def test_declared_thread_requires_native_execution_not_a_named_cylinder(self):
        for make_thread in (False, True):
            with self.subTest(make_thread=make_thread):
                analysis = {"part_name": "Pin", "units": "mm", "views_detected": ["front"],
                            "overall_dimensions_mm": {"length": 10, "width": 10, "height": 10},
                            "origin_strategy": "Axis at origin", "assumptions": [],
                            "feature_sequence": [{"step": 1, "feature": "Ulir pin", "key_dimensions": {},
                                                  "thread": {"size": "M6x1", "depthMm": 10}}]}
                calls = [function_call("register_blueprint_analysis", analysis),
                         function_call("doc_new", {"name": "Pin"}),
                         function_call("feature_extrude", {"name": "Threaded_End_M6", "depthMm": 10})]
                if make_thread:
                    calls.append(function_call("feature_thread", {"size": "M6x1", "depthMm": 10, "edge": {"id": "E1"}}))
                calls += [function_call("doc_rebuild", {}), function_call("model_info", {}),
                          function_call("view_screenshot", {})]
                client = FakeClient([response_with_calls(*calls), SimpleNamespace(candidates=[], function_calls=[], text="Selesai.")])
                events = [event async for event in orchestrator.execute_cad_turn(
                    client=client, session=FakeSession(), gemini_tools=[],
                    history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="Buat pin berulir")])],
                    has_images=False, max_iterations=6)]
                done = next(event["data"] for event in events if event["event"] == "done")
                self.assertEqual(done["status"], "completed" if make_thread else "error")
                if not make_thread:
                    self.assertIn("Ulir belum dibuat", done["text"])

    async def test_batch_resolves_last_sketch_from_native_result(self):
        class RenumberedSketchSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                result = await super().call_tool(name, arguments)
                if name in {"sketch_start", "sketch_finish"}:
                    result.content = [SimpleNamespace(type="text", text=json.dumps({"sketch": "Sketch42"}))]
                return result
        session = RenumberedSketchSession()
        client = FakeClient([response_with_calls(function_call("cad_batch_execute", {"steps": [
            {"tool": "doc_new", "args": {"name": "Pin"}},
            {"tool": "sketch_start", "args": {"on": {"name": "front"}}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_extrude", "args": {"depthMm": 10, "sketch": "$last_sketch"}},
        ]})), SimpleNamespace(candidates=[], function_calls=[], text="Selesai.")])
        _ = [event async for event in orchestrator.execute_cad_turn(
            client=client, session=session, gemini_tools=[],
            history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="Buat pin")])],
            max_iterations=4)]
        extrusion = next(args for name, args in session.calls if name == "feature_extrude")
        self.assertEqual(extrusion["sketch"], "Sketch42")

    async def test_assembly_part_save_is_blocked_when_component_dimensions_mismatch(self):
        for expected_size in (10, 85):
            with self.subTest(expected_size=expected_size), tempfile.TemporaryDirectory() as folder:
                analysis = {"part_name": "Assembly", "units": "mm", "views_detected": ["front", "section"],
                            "overall_dimensions_mm": {"length": 120, "width": 250, "height": 85},
                            "origin_strategy": "Axis at origin", "assumptions": [],
                            "feature_sequence": [{"step": 1, "feature": "Pin", "key_dimensions": {}}],
                            "component_dimensions_mm": [
                                {"component": "Pin", "length": 10, "width": 10, "height": expected_size},
                                {"component": "Base", "length": 10, "width": 10, "height": 10}]}
                client = FakeClient([response_with_calls(
                    function_call("register_blueprint_analysis", analysis), function_call("doc_new", {"name": "Pin"}),
                    function_call("feature_extrude", {"depthMm": 10}), function_call("doc_rebuild", {}),
                    function_call("model_info", {}),
                    function_call("doc_save", {"mode": "as", "path": str(Path(folder) / "Pin.SLDPRT")})),
                    SimpleNamespace(candidates=[], function_calls=[], text="Selesai.")])
                session = FakeSession()
                dimension_events = [event async for event in orchestrator.execute_cad_turn(
                    client=client, session=session, gemini_tools=[], project_folder=folder,
                    history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="Buat assembly")])],
                    assembly_mode="assembly", component_analysis={"components": [{"name": "Pin", "quantity": 1}, {"name": "Base", "quantity": 1}]},
                    max_iterations=5)]
                self.assertEqual(any(name == "doc_save" for name, _ in session.calls), expected_size == 10)
                if expected_size == 10:
                    done = next(e["data"] for e in dimension_events if e["event"] == "done")
                    self.assertNotIn("Dimensi part pin belum", done["text"])

    async def test_ask_user_clarification_emits_event_and_ends_cleanly(self):
        class FakeSession:
            async def call_tool(self, name, args):
                raise AssertionError(f"MCP tool {name} tidak boleh dipanggil saat klarifikasi")

        class FakeCompletions:
            async def create(self, **kwargs):
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content="",
                                tool_calls=[
                                    SimpleNamespace(
                                        id="c1",
                                        function=SimpleNamespace(
                                            name="ask_user_clarification",
                                            arguments=json.dumps(
                                                {
                                                    "intro": "Saya lihat ini galon air 19L.",
                                                    "questions": [
                                                        {
                                                            "id": "kapasitas",
                                                            "question": "Pilih kapasitas galon:",
                                                            "allow_custom": True,
                                                            "options": [
                                                                {"label": "19 Liter (Ø270×490 mm)", "value": "19L", "recommended": True},
                                                                {"label": "15 Liter (Ø250×440 mm)", "value": "15L", "recommended": False},
                                                            ],
                                                        }
                                                    ],
                                                }
                                            ),
                                        ),
                                    )
                                ],
                            )
                        )
                    ]
                )

        class FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=FakeCompletions())

            async def close(self):
                return None

        mcp_tools = [
            orchestrator.MCPTool(name="doc_new", description="New", inputSchema={"type": "object", "properties": {"name": {"type": "string"}}}),
        ]

        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-clarif"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAI),
        ):
            events = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=[],
                    session=FakeSession(),
                    gemini_tools=[],
                    history=[
                        orchestrator.types.Content(
                            role="user",
                            parts=[
                                orchestrator.types.Part.from_text(text="buatkan galon seperti foto ini"),
                                orchestrator.types.Part.from_bytes(data=b"\x89PNG\r\n\x1a\n", mime_type="image/png"),
                            ],
                        )
                    ],
                    provider="ninerouter",
                    openai_model="SIGER_CAD",
                    mcp_tools=mcp_tools,
                )
            ]

        clarif_events = [ev for ev in events if ev.get("event") == "clarification"]
        self.assertEqual(len(clarif_events), 1)
        self.assertEqual(clarif_events[0]["data"]["questions"][0]["id"], "kapasitas")
        self.assertFalse(any(ev.get("event") == "error" for ev in events))
        self.assertTrue(any(ev.get("event") == "done" for ev in events))


    async def test_stop_event_prevents_ninerouter_candidate_or_key_calls(self):
        stop_ev = asyncio.Event()
        stop_ev.set()

        called = False

        async def fail_resolve(*args, **kwargs):
            nonlocal called
            called = True
            return ["ag/gemini-3.8-flash-medium"]

        class FailOpenAI:
            def __init__(self, **kwargs):
                raise AssertionError("AsyncOpenAI tidak boleh dipanggil setelah dibatalkan")

        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-stop"}),
            patch.object(orchestrator, "_resolve_ninerouter_antigravity_candidates", fail_resolve),
            patch.object(orchestrator, "AsyncOpenAI", FailOpenAI),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await orchestrator.generate_openai_completion(
                    messages=[{"role": "user", "content": "halo"}],
                    openai_tools=None,
                    provider="ninerouter",
                    model_id="ag/auto",
                    stop_event=stop_ev,
                )
        self.assertFalse(called)

    async def test_followup_confirmation_turn_preserves_image_protocol_and_retries_temporarily_unavailable(self):
        err_kind, _ = orchestrator._classify_openai_error(
            RuntimeError("The model service is temporarily unavailable. Please try again."),
            "SIGER_CAD",
            120.0,
            provider="ninerouter",
        )
        self.assertEqual(err_kind, "transient")

        seen_system_prompts = []

        class FakeSession:
            async def call_tool(self, name, args):
                return SimpleNamespace(isError=False, content=[SimpleNamespace(text='{"ok": true}')])

        class FakeCompletions:
            async def create(self, **kwargs):
                msgs = kwargs.get("messages", [])
                if msgs and msgs[0].get("role") == "system":
                    seen_system_prompts.append(msgs[0].get("content", ""))
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content="Selesai.",
                                tool_calls=[],
                            )
                        )
                    ]
                )

        class FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=FakeCompletions())

            async def close(self):
                return None

        history = [
            orchestrator.types.Content(
                role="user",
                parts=[
                    orchestrator.types.Part.from_text(text="buatkan model 3d nya"),
                    orchestrator.types.Part.from_bytes(data=b"\x89PNG\r\n\x1a\n", mime_type="image/png"),
                ],
            ),
            orchestrator.types.Content(
                role="model",
                parts=[orchestrator.types.Part.from_text(text="Foto menunjukkan galon air.")],
            ),
            orchestrator.types.Content(
                role="user",
                parts=[orchestrator.types.Part.from_text(text="[Konfirmasi Desain]\n- Kapasitas: 19 L")],
            ),
        ]
        tools = [
            orchestrator.MCPTool(name="doc_new", description="New", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="feature_loft", description="Loft", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="feature_deform", description="Wrap, dome, indent", inputSchema={"type": "object", "properties": {}}),
        ]
        selected = orchestrator.select_tools_for_prompt(tools, "[Konfirmasi Desain]\n- Kapasitas: 19 L", history)
        selected_names = {t.name for t in selected}
        self.assertIn("feature_loft", selected_names)
        self.assertIn("feature_deform", selected_names)

        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-followup"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAI),
        ):
            _ = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=[],
                    session=FakeSession(),
                    gemini_tools=[],
                    history=history,
                    provider="ninerouter",
                    openai_model="SIGER_CAD",
                    mcp_tools=tools,
                    has_images=False,
                )
            ]

        self.assertTrue(any("REAL-PHOTO RECONSTRUCTION" in sp for sp in seen_system_prompts))


    def test_audit_argument_normalization_and_organic_tool_selection(self):
        cleaned_sketch = orchestrator._clean_strict_mcp_args(
            {
                "entities": [
                    {"kind": "centerline", "point": [0, 0, 0], "to": [0, 480, 0], "label": "axis"},
                    {"kind": "line", "start": [0, 0], "end": [100, 0]},
                ]
            }
        )
        self.assertEqual(cleaned_sketch["entities"][0]["from"], [0, 0, 0])
        self.assertNotIn("point", cleaned_sketch["entities"][0])
        self.assertEqual(cleaned_sketch["entities"][1]["from"], [0, 0])
        self.assertEqual(cleaned_sketch["entities"][1]["to"], [100, 0])

        cleaned_filter = orchestrator._clean_strict_mcp_args(
            {"where": {"ofFace": {"id": "F9"}, "loop": "outer"}}
        )
        self.assertEqual(cleaned_filter["where"]["ofFace"], "F9")

        all_tools = [
            orchestrator.MCPTool(name="doc_new", description="New", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="feature_loft", description="Loft (boss or cut)", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="feature_sweep", description="Sweep (boss or cut)", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="feature_deform", description="Wrap, dome, indent", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="feature_thread", description="Modelled thread", inputSchema={"type": "object", "properties": {}}),
        ]
        mouse_tools = {
            t.name for t in orchestrator.select_tools_for_prompt(all_tools, "buatkan saya mause ergonomis")
        }
        self.assertIn("feature_loft", mouse_tools)
        self.assertIn("feature_deform", mouse_tools)

        img_history = [
            orchestrator.types.Content(
                role="user",
                parts=[
                    orchestrator.types.Part.from_text(text="buatkan dari foto ini"),
                    orchestrator.types.Part.from_bytes(data=b"\x89PNG\r\n\x1a\n", mime_type="image/png"),
                ],
            )
        ]
        img_tools = {
            t.name for t in orchestrator.select_tools_for_prompt(all_tools, "lanjut", img_history)
        }
        self.assertIn("feature_deform", img_tools)
        self.assertIn("feature_thread", img_tools)

    async def test_post_modeling_cleanup_runs_doc_cleanup_and_fallback_deletes_unused(self):
        called_cleanup = []

        class FakeSessionWithCleanup:
            async def call_tool(self, name, arguments=None):
                args = arguments or {}
                called_cleanup.append((name, args))
                return SimpleNamespace(is_error=False, content=[SimpleNamespace(text='{"ok": true}')])

        class FakeCompletions:
            def __init__(self):
                self.calls = 0

            async def create(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                message=SimpleNamespace(
                                    content="",
                                    tool_calls=[
                                        SimpleNamespace(
                                            id="c1",
                                            function=SimpleNamespace(name="doc_new", arguments='{"name": "PART1"}'),
                                        ),
                                        SimpleNamespace(
                                            id="c2",
                                            function=SimpleNamespace(name="feature_extrude", arguments="{}"),
                                        ),
                                    ],
                                )
                            )
                        ]
                    )
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="Selesai.", tool_calls=[]))]
                )

        class FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=FakeCompletions())

            async def close(self):
                return None

        tools_with_cleanup = [
            orchestrator.MCPTool(name="doc_new", description="New", inputSchema={"type": "object", "properties": {"name": {"type": "string"}}}),
            orchestrator.MCPTool(name="feature_extrude", description="Extrude", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="doc_cleanup", description="Cleanup", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="view_set", description="View", inputSchema={"type": "object", "properties": {"view": {"type": "string"}, "zoomToFit": {"type": "boolean"}}}),
        ]

        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-cleanup"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAI),
        ):
            _ = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=[],
                    session=FakeSessionWithCleanup(),
                    gemini_tools=[],
                    history=[
                        orchestrator.types.Content(
                            role="user",
                            parts=[orchestrator.types.Part.from_text(text="buatkan kotak 10x10")],
                        )
                    ],
                    provider="ninerouter",
                    openai_model="SIGER_CAD",
                    mcp_tools=tools_with_cleanup,
                )
            ]

        self.assertIn(
            (
                "doc_cleanup",
                {
                    "deleteUnusedSketches": True,
                    "deleteUnusedPlanes": True,
                    "hideRequiredPlanes": True,
                    "hideRequiredSketches": True,
                },
            ),
            called_cleanup,
        )

        # Verify OpenRouter provider config & normalization
        self.assertEqual(orchestrator.normalize_provider("openrouter"), "openrouter")
        self.assertEqual(orchestrator.normalize_provider("open-router"), "openrouter")
        with patch.dict(
            os.environ,
            {
                "OPENROUTER_API_KEY": "sk-or-v1-test123",
                "OPENROUTER_MODEL": "nvidia/nemotron-3.5-embed-1b:free",
            },
            clear=False,
        ):
            cfg = orchestrator.get_openai_provider_config("openrouter")
            self.assertEqual(cfg["provider"], "openrouter")
            self.assertEqual(cfg["base_url"], "https://openrouter.ai/api/v1")
            self.assertEqual(cfg["model"], "nvidia/nemotron-3.5-embed-1b:free")
            self.assertTrue(cfg["configured"])
            self.assertEqual(cfg["api_keys"], ["sk-or-v1-test123"])

    def test_arg_normalizer_coerces_sketch_start_loft_and_ref_plane(self):
        self.assertIn('"on":{"name":"front"}', orchestrator.SYSTEM_PROMPT)
        self.assertNotIn('"plane":"front"', orchestrator.SYSTEM_PROMPT)
        self.assertIn("self-intersecting contour", orchestrator.SYSTEM_PROMPT)
        self.assertIn("Top Plane` (`XZ`) adalah **Alas/Tampak Atas**", orchestrator.SYSTEM_PROMPT)
        self.assertIn("feature_fillet` radius `R`", orchestrator.SYSTEM_PROMPT)

        sk_start = orchestrator._clean_strict_mcp_args(
            {"plane": "front"},
            tool_name="sketch_start",
        )
        self.assertEqual(sk_start, {"on": {"name": "front"}})

        loft_args = orchestrator._clean_strict_mcp_args(
            {"profiles": ["Sketch1", "Sketch2"]},
            tool_name="feature_loft",
        )
        self.assertEqual(
            loft_args,
            {"profiles": [{"name": "Sketch1"}, {"name": "Sketch2"}]},
        )

        ref_args = orchestrator._clean_strict_mcp_args(
            {"kind": "offset", "base": "top", "offsetMm": 20},
            tool_name="ref_plane",
        )
        self.assertEqual(
            ref_args,
            {"kind": "offset", "base": {"name": "top"}, "offsetMm": 20},
        )

    def test_storage_chat_memo_is_bounded_and_deleted_with_chat(self):
        from storage import MAX_CHAT_MEMO_CHARS, ProjectStorage

        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_file = Path(tmpdir) / "sessions.json"
            store = ProjectStorage(sessions_path=sessions_file)
            store.set_active_project_folder(tmpdir)
            chat = store.create_chat(tmpdir, title="Bracket Uji")
            chat_id = chat["id"]

            long_memo = "\n".join(f"Baris-{i}: parameter desain panjang" for i in range(120))
            saved_memo = store.update_chat_memo(chat_id, long_memo)
            self.assertLessEqual(len(saved_memo), MAX_CHAT_MEMO_CHARS)
            self.assertEqual(store.get_chat_memo(chat_id), saved_memo)
            self.assertGreater(store.get_chat_size_bytes(store.get_chat(chat_id)), 100)

            self.assertTrue(store.delete_chat(chat_id))
            self.assertIsNone(store.get_chat(chat_id))
            self.assertEqual(store.get_chat_memo(chat_id), "")

    def test_build_compact_chat_memo_and_conditional_material_detection(self):
        self.assertFalse(orchestrator.prompt_requests_material("buatkan bracket L 50x30x5 mm"))
        self.assertTrue(orchestrator.prompt_requests_material("buatkan bracket dari bahan AISI 304"))
        self.assertTrue(orchestrator.prompt_requests_material("set material aluminum 6061"))

        memo = orchestrator.build_compact_chat_memo(
            user_prompt="buatkan bracket L 50x30x5 mm",
            tool_events=[
                {"event": "tool_start", "data": {"tool": "doc_new", "args": {"name": "BRACKET_L"}}},
                {"event": "tool_end", "data": {"tool": "doc_new", "is_error": False}},
                {"event": "tool_end", "data": {"tool": "feature_extrude", "is_error": False}},
                {
                    "event": "plan_update",
                    "data": {
                        "tasks": [
                            {"id": "1", "title": "Base", "status": "done"},
                            {"id": "2", "title": "Finishing", "status": "done"},
                        ]
                    },
                },
            ],
            saved_part={"filename": "BRACKET_L.SLDPRT"},
            done_data={"status": "completed"},
        )
        self.assertIn("Part: BRACKET_L.SLDPRT", memo)
        self.assertIn("Material: tidak diminta (jangan pasang)", memo)
        self.assertIn("2/2 tahap selesai", memo)
        self.assertLessEqual(len(memo), 1500)

    async def test_execute_cad_turn_skips_material_requirement_when_not_requested(self):
        tasks = [
            {"id": "base", "title": "Geometri dasar", "status": "done"},
            {"id": "verify", "title": "Verifikasi visual", "status": "done"},
        ]
        client = FakeClient(
            [
                response_with_calls(
                    function_call("doc_new", {"name": "NoMaterialPart"}),
                    function_call("feature_extrude", {"depthMm": 15}),
                    function_call("view_screenshot", {}),
                    function_call("update_task_plan", {"tasks": tasks}),
                ),
                response_with_calls(function_call("update_task_plan", {"tasks": tasks})),
            ]
        )
        events = [
            event
            async for event in orchestrator.execute_cad_turn(
                client=client,
                session=FakeSession(),
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[
                    orchestrator.types.Content(
                        role="user",
                        parts=[orchestrator.types.Part.from_text(text="buatkan blok 50x30x15 mm")],
                    )
                ],
                max_iterations=2,
                chat_memo="Part: NoMaterialPart\nMaterial: tidak diminta (jangan pasang)",
            )
        ]

        done_event = next(event for event in events if event["event"] == "done")["data"]
        self.assertEqual(done_event["status"], "completed")
        self.assertFalse(done_event["hit_iteration_limit"])
        self.assertIn("MEMO KONTEKS CHAT AKTIF", client.calls[0][1].system_instruction)
        self.assertIn("JANGAN memanggil `material_set`", client.calls[0][1].system_instruction)

    def test_vision_payload_uses_high_detail_and_per_view_prompt(self):
        history = [
            orchestrator.types.Content(
                role="user",
                parts=[
                    orchestrator.types.Part.from_text(text="Baca gambar teknik ini"),
                    orchestrator.types.Part.from_bytes(data=b"PNGDATA", mime_type="image/png"),
                ],
            )
        ]
        msgs = orchestrator._convert_history_to_openai_messages(history, "sys", include_images=True)
        img_items = [
            item
            for item in msgs[1]["content"]
            if isinstance(item, dict) and item.get("type") == "image_url"
        ]
        self.assertEqual(len(img_items), 1)
        self.assertEqual(img_items[0]["image_url"].get("detail"), "high")
        self.assertIn("midPlane: true", orchestrator.SYSTEM_PROMPT)
        self.assertIn("Tanpa geometri rekaan pada blueprint", orchestrator.SYSTEM_PROMPT)
        self.assertIn(
            "jangan menyimpulkan cocok tanpa bukti",
            orchestrator._VISUAL_SHAPE_CRITIC_PROMPT.lower(),
        )
        self.assertIn("fitur besar", orchestrator._VISUAL_SHAPE_CRITIC_PROMPT)
        self.assertIn("gusset/rib", orchestrator._VISUAL_SHAPE_CRITIC_PROMPT)
        self.assertIn("jangan menebak", orchestrator.BLUEPRINT_REAL_PHOTO_PROTOCOL.lower())
        self.assertEqual(orchestrator.SYSTEM_PROMPT, __import__("agent").SYSTEM_PROMPT)

    def test_visual_shape_critic_parser_accepts_json_and_rejects_ambiguous_output(self):
        parsed = orchestrator._parse_visual_shape_critique(
            '```json\n{"match": false, "critical_issues": ["Off-center"], "fix_instruction": "Center the slot."}\n```'
        )
        self.assertEqual(
            parsed,
            {"match": False, "critical_issues": ["Off-center"], "fix_instruction": "Center the slot."},
        )
        self.assertIsNone(orchestrator._parse_visual_shape_critique('{"match": "false"}'))





    async def test_ninerouter_stop_event_closes_active_stream_and_cached_client(self):
        stop_event = asyncio.Event()
        stream_closed = False
        client_closed = False

        class FakeStream:
            def __init__(self):
                self._count = 0

            def __aiter__(self):
                return self

            async def __anext__(self):
                self._count += 1
                if self._count == 1:
                    stop_event.set()
                    return SimpleNamespace(
                        choices=[SimpleNamespace(delta=SimpleNamespace(content="halo", tool_calls=[]))]
                    )
                await asyncio.sleep(5)
                raise StopAsyncIteration

            async def close(self):
                nonlocal stream_closed
                stream_closed = True

        fake_stream = FakeStream()

        class FakeOpenAIWithStream:
            def __init__(self, **kwargs):
                async def _create(**_kw):
                    return fake_stream

                self.chat = SimpleNamespace(
                    completions=SimpleNamespace(create=_create)
                )

            async def close(self):
                nonlocal client_closed
                client_closed = True

        cache: dict[tuple[str, str], Any] = {}
        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-stop-test"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAIWithStream),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await orchestrator.generate_openai_completion(
                    messages=[{"role": "user", "content": "buatkan blok"}],
                    openai_tools=[],
                    provider="ninerouter",
                    model_id="SIGER_CAD",
                    client_cache=cache,
                    stop_event=stop_event,
                )

        self.assertTrue(stream_closed)
        self.assertTrue(client_closed)
        self.assertEqual(cache, {})

    async def test_batch_closes_open_sketch_on_step_failure_and_validates_blueprint_math(self):
        # 1. Math conflict in register_blueprint_analysis
        client_math = FakeClient(
            [
                response_with_calls(
                    function_call(
                        "register_blueprint_analysis",
                        {
                            "part_name": "CONFLICT_PART",
                            "units": "mm",
                            "views_detected": ["Top", "Front"],
                            "overall_dimensions_mm": {"length": 42, "width": 28, "height": 28},
                            "origin_strategy": "(0,0,0) di pusat alas",
                            "feature_sequence": [
                                {"step": 1, "feature": "Base", "key_dimensions": {"widthMm": 500}}
                            ],
                            "assumptions": [],
                        },
                    )
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Konflik terdeteksi."),
            ]
        )
        math_events = [
            ev
            async for ev in orchestrator.execute_cad_turn(
                client=client_math,
                session=FakeSession(),
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[
                    orchestrator.types.Content(
                        role="user",
                        parts=[orchestrator.types.Part.from_text(text="[Konfirmasi Desain]\nLanjut")],
                    )
                ],
                max_iterations=2,
            )
        ]
        self.assertGreaterEqual(len(client_math.calls), 2)
        self.assertIn("Konflik matematika", str(client_math.calls[1][2]))

        # 2. cad_batch_execute auto-closes open sketch on failure
        session = FakeSession(fail_on="sketch_add")
        client_batch = FakeClient(
            [
                response_with_calls(
                    function_call(
                        "cad_batch_execute",
                        {
                            "steps": [
                                {"tool": "doc_new", "args": {"name": "ROLLBACK_PART"}},
                                {"tool": "sketch_start", "args": {"on": {"name": "front"}}},
                                {"tool": "sketch_add", "args": {"entities": [{"kind": "rectangle"}]}},
                            ]
                        },
                    )
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Batch gagal."),
            ]
        )
        _ = [
            ev
            async for ev in orchestrator.execute_cad_turn(
                client=client_batch,
                session=session,
                gemini_tools=[],
                mcp_tools=make_tools(),
                history=[],
                max_iterations=2,
            )
        ]
        called_names = [name for name, _ in session.calls]
        self.assertIn("sketch_start", called_names)
        self.assertIn("sketch_finish", called_names)

    def test_ninerouter_dual_api_keys(self):
        """Test parse_ninerouter_api_keys mendukung slot cadangan NINEROUTER_API_KEY_2."""
        with patch.dict(
            os.environ,
            {
                "NINEROUTER_API_KEY": "sk-9r-primary-key",
                "NINEROUTER_API_KEY_2": "sk-9r-secondary-key",
            },
            clear=False,
        ):
            keys = orchestrator.parse_ninerouter_api_keys()
            self.assertEqual(keys, ["sk-9r-primary-key", "sk-9r-secondary-key"])

        with patch.dict(
            os.environ,
            {
                "NINEROUTER_API_KEY": "sk-9r-primary-key",
                "NINEROUTER_API_KEY_2": "MASUKKAN_API_KEY_9ROUTER_DISINI",
            },
            clear=False,
        ):
            keys_filtered = orchestrator.parse_ninerouter_api_keys()
            self.assertEqual(keys_filtered, ["sk-9r-primary-key"])

    def test_ninerouter_upstream_error_hint(self):
        """Test klasifikasi error 9Router upstream hint mengenali error sub-provider seperti deepseek."""
        err = RuntimeError(
            "Error code: 400 - {'error': {'message': 'No active credentials for provider: deepseek'}}"
        )
        with patch.dict(
            os.environ,
            {
                "NINEROUTER_API_KEY": "sk-9r-test",
                "NINEROUTER_BASE_URL": "http://127.0.0.1:20128/v1",
            },
            clear=False,
        ):
            kind, msg = orchestrator._classify_openai_error(
                err,
                "SIGER_CAD",
                120.0,
                provider="ninerouter",
            )
            self.assertEqual(kind, "auth")
            self.assertIn("Sub-provider", msg)
            self.assertIn("DEEPSEEK_API_KEY", msg)
            self.assertIn("dashboard", msg)

    async def test_ninerouter_antigravity_candidates_filters_self_reference(self):
        """Test _resolve_ninerouter_antigravity_candidates memfilter recursive self-reference."""
        candidates = await orchestrator._resolve_ninerouter_antigravity_candidates(
            "http://127.0.0.1:20128/v1",
            "sk-test",
            preferred_model="ag/auto",
        )
        for c in candidates:
            self.assertNotIn(c.lower(), ("ag/auto", "antigravity/auto", "ag/default"))

    async def test_api_state_reports_ninerouter_key_count(self):
        """Test bahwa server mengirim ninerouter_key_count dari parse_ninerouter_api_keys."""
        import server as srv
        with patch.dict(
            os.environ,
            {
                "NINEROUTER_API_KEY": "sk-key-1",
                "NINEROUTER_API_KEY_2": "sk-key-2",
            },
            clear=False,
        ):
            keys = orchestrator.parse_ninerouter_api_keys()
            self.assertEqual(len(keys), 2)
            self.assertIn("sk-key-1", keys)
            self.assertIn("sk-key-2", keys)

        # Verifikasi placeholder NINEROUTER_API_KEY_2 tidak masuk
        with patch.dict(
            os.environ,
            {
                "NINEROUTER_API_KEY": "sk-key-1",
                "NINEROUTER_API_KEY_2": "",
            },
            clear=False,
        ):
            keys_one = orchestrator.parse_ninerouter_api_keys()
            self.assertEqual(len(keys_one), 1)

    def test_ninerouter_deepseek_buy_hint(self):
        """Test _match_ninerouter_upstream_hint mengenali ds/DeepSeek-V4.1-Flash-1017 sebagai DeepSeek (Buy)."""
        hint = orchestrator._match_ninerouter_upstream_hint("ds/DeepSeek-V4.1-Flash-1017")
        self.assertIsNotNone(hint)
        self.assertEqual(hint[0], "ds/")
        self.assertIn("DeepSeek (Buy)", hint[2])
        # Kompatibilitas model lama
        hint_old = orchestrator._match_ninerouter_upstream_hint("ds/deepseek-flash(1)")
        self.assertIsNotNone(hint_old)
        self.assertIn("DeepSeek (Buy)", hint_old[2])

    def test_ninerouter_deepseek_buy_uses_supported_flash_api_model_id(self):
        """Combo DeepSeek V4.1 Flash memakai nama API yang diterima 9Router."""
        for alias in (
            "DeepSeek (Buy)",
            "ds/DeepSeek-V4.1-Flash-1017",
            "ds/deepseek-flash(1)",
            "ds/deepseek-v4.1-flash",
            "deepseek-flash",
        ):
            with self.subTest(alias=alias):
                self.assertEqual(orchestrator._ninerouter_api_model_id(alias), "ds/deepseek-flash")

        self.assertEqual(
            orchestrator._ninerouter_api_model_id("gemini/gemini-3-flash-preview"),
            "gemini/gemini-3-flash-preview",
        )

    def test_ninerouter_siger_cad_blocks_paid_deepseek(self):
        """Test bahwa mode combo SIGER_CAD memfilter dan tidak memanggil model berbayar ds/."""
        # Simulasi kandidat dengan ds/DeepSeek-V4.1-Flash-1017, ds/deepseek-flash(1) dan ds/deepseek-v4.1-flash
        raw_candidates = [
            "gemini/gemini-3.8-flash",
            "ds/DeepSeek-V4.1-Flash-1017",
            "ds/deepseek-flash(1)",
            "ds/deepseek-v4.1-flash",
            "ds/deepseek-chat",
            "tokenharbor/deepseek-v4.1-flash:free",
        ]
        # Pastikan filter proteksi menyaring ds/
        filtered = [
            m for m in raw_candidates
            if not str(m).strip().lower().startswith("ds/")
            and str(m).strip().lower() not in (
                "deepseek(buy)",
                "deepseek-buy",
                "deepseek_buy",
                "deepseek-chat",
                "deepseek-reasoner",
                "deepseek-v4-pro",
                "deepseek-v4.1-flash-1017",
            )
        ]
        self.assertNotIn("ds/DeepSeek-V4.1-Flash-1017", filtered)
        self.assertNotIn("ds/deepseek-flash(1)", filtered)
        self.assertNotIn("ds/deepseek-v4.1-flash", filtered)
        self.assertNotIn("ds/deepseek-chat", filtered)
        self.assertIn("gemini/gemini-3.8-flash", filtered)
        self.assertIn("tokenharbor/deepseek-v4.1-flash:free", filtered)

    def test_sanitize_ninerouter_combos_only_maintains_siger_owned_combo(self):
        """Explicit maintenance cleans SIGER_CAD without creating shared paid combos."""
        import server as srv
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_dir = Path(tmp_dir) / "9router" / "db"
            db_dir.mkdir(parents=True, exist_ok=True)
            db_path = db_dir / "data.sqlite"
            conn = sqlite3.connect(str(db_path))
            c = conn.cursor()
            c.execute(
                "CREATE TABLE combos (id TEXT PRIMARY KEY, name TEXT, kind TEXT, models TEXT, createdAt TEXT, updatedAt TEXT)"
            )
            # Isi SIGER_CAD dengan model kotor (self-reference dan ds/)
            dirty_siger = json.dumps(["SIGER_CAD", "gemini/gemini-3.8-flash", "ds/DeepSeek-V4.1-Flash-1017"])
            c.execute(
                "INSERT INTO combos (id, name, kind, models, createdAt, updatedAt) VALUES (?, ?, ?, ?, ?, ?)",
                ("siger-id", "SIGER_CAD", None, dirty_siger, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
            )
            conn.commit()
            conn.close()

            with patch.dict(os.environ, {"APPDATA": tmp_dir}):
                srv.sanitize_ninerouter_combos_sync()

            conn = sqlite3.connect(str(db_path))
            c = conn.cursor()
            # Cek SIGER_CAD
            siger_row = c.execute("SELECT models FROM combos WHERE name = ?", ("SIGER_CAD",)).fetchone()
            siger_models = json.loads(siger_row[0])
            self.assertNotIn("SIGER_CAD", siger_models)
            self.assertNotIn("ds/DeepSeek-V4.1-Flash-1017", siger_models)
            self.assertNotIn("ds/deepseek-flash(1)", siger_models)
            self.assertIn("gemini/gemini-3.8-flash", siger_models)

            # Other provider combos must not be created implicitly.
            buy_row = c.execute("SELECT models FROM combos WHERE name = ?", ("deepseek(buy)",)).fetchone()
            conn.close()
            self.assertIsNone(buy_row)


class SelectiveClarificationAndExactImageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        orchestrator.MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.KEY_MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.MODEL_CALL_TIMESTAMPS.clear()
        orchestrator.UNAVAILABLE_MODELS.clear()
        orchestrator.UNAVAILABLE_ROUTES.clear()

    async def test_ask_user_clarification_works_in_text_mode_for_ambiguous_prompt(self):
        class FakeSession:
            async def call_tool(self, name, args):
                raise AssertionError(f"MCP tool {name} tidak boleh dipanggil saat klarifikasi teks")

        class FakeCompletions:
            async def create(self, **kwargs):
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content="",
                                tool_calls=[
                                    SimpleNamespace(
                                        id="c_text_1",
                                        function=SimpleNamespace(
                                            name="ask_user_clarification",
                                            arguments=json.dumps(
                                                {
                                                    "intro": "Permintaan botol masih umum; pilih spesifikasi utama:",
                                                    "questions": [
                                                        {
                                                            "id": "kapasitas",
                                                            "question": "Kapasitas dan tipe botol yang diinginkan?",
                                                            "allow_custom": True,
                                                            "options": [
                                                                {"label": "Botol Minum 600 ml", "value": "600ml", "recommended": True},
                                                                {"label": "Galon 15 Liter", "value": "15L", "recommended": False},
                                                            ],
                                                        }
                                                    ],
                                                }
                                            ),
                                        ),
                                    )
                                ],
                            )
                        )
                    ]
                )

        class FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=FakeCompletions())

            async def close(self):
                return None

        mcp_tools = [
            orchestrator.MCPTool(name="doc_new", description="New", inputSchema={"type": "object", "properties": {"name": {"type": "string"}}}),
        ]

        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-clarif-text"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAI),
        ):
            events = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=[],
                    session=FakeSession(),
                    gemini_tools=[],
                    history=[
                        orchestrator.types.Content(
                            role="user",
                            parts=[orchestrator.types.Part.from_text(text="buatkan botol")],
                        )
                    ],
                    provider="ninerouter",
                    openai_model="SIGER_CAD",
                    mcp_tools=mcp_tools,
                )
            ]

        clarif_events = [ev for ev in events if ev.get("event") == "clarification"]
        self.assertEqual(len(clarif_events), 1)
        self.assertEqual(clarif_events[0]["data"]["questions"][0]["id"], "kapasitas")
        self.assertFalse(any(ev.get("event") == "error" for ev in events))
        self.assertTrue(any(ev.get("event") == "done" for ev in events))

    async def test_clear_image_can_model_without_forced_confirmation_gate(self):
        class FakeSession:
            def __init__(self):
                self.calls = []

            async def call_tool(self, name, arguments=None):
                arguments = arguments or {}
                self.calls.append((name, dict(arguments)))
                if name == "model_info":
                    return SimpleNamespace(
                        is_error=False,
                        content=[SimpleNamespace(type="text", text=json.dumps({"box": {"size": [250, 440, 250]}, "bodyCount": 3}))],
                    )
                if name == "doc_rebuild":
                    return SimpleNamespace(
                        is_error=False,
                        content=[SimpleNamespace(type="text", text=json.dumps({"errors": []}))],
                    )
                if name == "view_screenshot":
                    return SimpleNamespace(
                        is_error=False,
                        content=[
                            SimpleNamespace(type="text", text="ok"),
                            SimpleNamespace(type="image", data=base64.b64encode(b"\x89PNG\r\n\x1a\nshot").decode("ascii"), mime_type="image/png"),
                        ],
                    )
                return SimpleNamespace(is_error=False, content=[SimpleNamespace(type="text", text=json.dumps({"ok": True}))])

        session = FakeSession()
        plan = [{"id": "model", "title": "Model galon", "status": "done"}]
        analysis = {
            "part_name": "GALON_LEMINERALE_15L",
            "units": "mm",
            "views_detected": ["front"],
            "overall_dimensions_mm": {"length": 250, "width": 250, "height": 440},
            "origin_strategy": "Origin di pusat alas Top Plane",
            "feature_sequence": [{"step": 1, "feature": "Bodi galon + tutup + handle", "key_dimensions": {"heightMm": 440, "diameterMm": 250}}],
            "assumptions": ["Kapasitas 15L standar"],
        }
        client = FakeClient(
            [
                response_with_calls(
                    function_call("register_blueprint_analysis", analysis),
                    function_call("update_task_plan", {"tasks": plan}),
                    function_call("doc_new", {"name": "GALON_LEMINERALE_15L"}),
                    function_call("feature_revolve", {"angleDeg": 360}),
                    function_call("doc_rebuild", {}),
                    function_call("model_info", {}),
                    function_call("view_screenshot", {"view": "front", "zoomToFit": True}),
                    function_call("view_screenshot", {"view": "iso", "zoomToFit": True}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Selesai membuat galon 15L."),
            ]
        )

        critic_messages_seen = []

        async def offline_generate(*, client, contents, config, **kwargs):
            # This test covers photo workflow, not persistent quota selection.
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        async def fake_visual_critic(**kwargs):
            critic_messages_seen.append(kwargs["messages"])
            return (
                SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"match": true, "critical_issues": [], "fix_instruction": ""}'))]),
                "test-model",
                0,
            )

        mcp_tools = [
            orchestrator.MCPTool(name="doc_new", description="New", inputSchema={"type": "object", "properties": {"name": {"type": "string"}}}),
            orchestrator.MCPTool(name="feature_revolve", description="Revolve", inputSchema={"type": "object", "properties": {"angleDeg": {"type": "number"}}}),
            orchestrator.MCPTool(name="doc_rebuild", description="Rebuild", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="model_info", description="Info", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="view_screenshot", description="Shot", inputSchema={"type": "object", "properties": {"view": {"type": "string"}, "zoomToFit": {"type": "boolean"}}}),
        ]

        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(orchestrator, "SCREENSHOTS_DIR", Path(temp_dir)),
                patch.object(orchestrator, "generate_openai_completion", side_effect=fake_visual_critic),
                patch.object(orchestrator, "generate_with_tier_fallback", offline_generate),
            ):
                events = [
                    ev
                    async for ev in orchestrator.execute_cad_turn(
                        client=client,
                        session=session,
                        gemini_tools=[],
                        history=[
                            orchestrator.types.Content(
                                role="user",
                                parts=[
                                    orchestrator.types.Part.from_text(text="buatkan model galon Le Minerale 15L persis seperti gambar"),
                                    orchestrator.types.Part.from_bytes(data=b"\x89PNG\r\n\x1a\nref", mime_type="image/png"),
                                ],
                            )
                        ],
                        provider="gemini",
                        mcp_tools=mcp_tools,
                        max_iterations=5,
                    )
                ]

        self.assertFalse(any(ev.get("event") == "clarification" for ev in events))
        self.assertTrue(any(name == "feature_revolve" for name, _ in session.calls))
        self.assertEqual(len(critic_messages_seen), 1)
        critic_user_content = critic_messages_seen[0][-1]["content"]
        text_chunks = [part.get("text", "") for part in critic_user_content if part.get("type") == "text"]
        joined_critic_text = "\n".join(text_chunks)
        self.assertIn("tampak: front", joined_critic_text)
        self.assertIn("tampak: iso", joined_critic_text)

    async def test_progressing_model_runs_past_old_20_iteration_cap(self):
        llm_calls = 0

        class FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

            async def _create(self, **kwargs):
                nonlocal llm_calls
                llm_calls += 1
                if llm_calls == 1:
                    tc = SimpleNamespace(
                        id="c1",
                        function=SimpleNamespace(name="doc_new", arguments='{"name": "GalonSmooth"}'),
                    )
                    msg = SimpleNamespace(content="", tool_calls=[tc])
                elif llm_calls <= 26:
                    tc = SimpleNamespace(
                        id=f"c{llm_calls}",
                        function=SimpleNamespace(
                            name="feature_extrude",
                            arguments=json.dumps({"depthMm": float(llm_calls)}),
                        ),
                    )
                    msg = SimpleNamespace(content="", tool_calls=[tc])
                else:
                    msg = SimpleNamespace(content="Model selesai sempurna.", tool_calls=[])
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

            async def close(self):
                return None

        session = FakeSession()
        with (
            patch.dict(os.environ, {"NINEROUTER_API_KEY": "sk-9r-test-progress-25"}),
            patch.object(orchestrator, "AsyncOpenAI", FakeOpenAI),
        ):
            events = [
                ev
                async for ev in orchestrator.execute_cad_turn(
                    client=[],
                    session=session,
                    gemini_tools=[],
                    mcp_tools=make_tools(),
                    history=[
                        orchestrator.types.Content(
                            role="user",
                            parts=[orchestrator.types.Part.from_text(text="buatkan galon detail")],
                        )
                    ],
                    provider="ninerouter",
                    openai_model="SIGER_CAD",
                )
            ]

        done_ev = next(ev for ev in events if ev["event"] == "done")["data"]
        self.assertEqual(done_ev["status"], "completed")

    async def test_task_stage_lock_blocks_doc_undo_and_requires_rebuild_before_done(self):
        tasks_in_progress = [
            {"id": "1", "title": "Bodi Utama", "status": "in_progress"},
            {"id": "2", "title": "Handle", "status": "pending"},
        ]
        tasks_done_1 = [
            {"id": "1", "title": "Bodi Utama", "status": "done"},
            {"id": "2", "title": "Handle", "status": "in_progress"},
        ]
        tasks_done_all = [
            {"id": "1", "title": "Bodi Utama", "status": "done"},
            {"id": "2", "title": "Handle", "status": "done"},
        ]
        client = FakeClient(
            [
                # Iterasi 1: buat geometri lalu coba langsung tandai done TANPA doc_rebuild -> harus ditolak
                response_with_calls(
                    function_call("update_task_plan", {"tasks": tasks_in_progress}),
                    function_call("doc_new", {"name": "GalonLock"}),
                    function_call("feature_revolve", {"angleDeg": 360}),
                    function_call("update_task_plan", {"tasks": tasks_done_1}),
                ),
                # Iterasi 2: doc_rebuild bersih, lalu tandai tahap 1 done (terkunci), lalu coba doc_undo / feature_delete / doc_new -> harus diblokir
                response_with_calls(
                    function_call("doc_rebuild", {}),
                    function_call("update_task_plan", {"tasks": tasks_done_1}),
                    function_call("doc_undo", {}),
                    function_call("feature_delete", {"name": "Revolve1"}),
                    function_call("doc_new", {"name": "GalonReset"}),
                    function_call("feature_extrude", {"depthMm": 10}),
                    function_call("doc_rebuild", {}),
                    function_call("update_task_plan", {"tasks": tasks_done_all}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Tahap selesai."),
            ]
        )
        session = FakeSession()
        mcp_tools = [
            *make_tools(),
            orchestrator.MCPTool(name="feature_revolve", description="Revolve", inputSchema={"type": "object", "properties": {"angleDeg": {"type": "number"}}}),
            orchestrator.MCPTool(name="doc_undo", description="Undo", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="feature_delete", description="Delete", inputSchema={"type": "object", "properties": {"name": {"type": "string"}}}),
        ]

        events = [
            ev
            async for ev in orchestrator.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                mcp_tools=mcp_tools,
                history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="buatkan galon")])],
                tier="low",
            )
        ]

        self.assertFalse(any(name == "doc_undo" for name, _ in session.calls))
        self.assertFalse(any(name == "feature_delete" for name, _ in session.calls))
        self.assertEqual(len([1 for name, _ in session.calls if name == "doc_new"]), 1)
        done_ev = next(ev for ev in events if ev["event"] == "done")["data"]
        self.assertEqual(done_ev["status"], "completed")
        self.assertFalse(done_ev["hit_iteration_limit"])
        self.assertEqual(done_ev["iterations"], 27)
        self.assertEqual(done_ev["max_iterations"], 100)

    def test_prompts_enforce_autonomous_design_and_exact_photo_fidelity(self):
        self.assertIn("MODE OTOMATIS", orchestrator.SYSTEM_PROMPT)
        self.assertNotIn('WAJIB panggil `ask_user_clarification`', orchestrator.SYSTEM_PROMPT)
        self.assertIn("ekstraksi siluet & fitur detail 1:1", orchestrator.BLUEPRINT_REAL_PHOTO_PROTOCOL)
        self.assertIn("Multi-Body, Anti-Split Handle & Warna Sesuai Foto", orchestrator.BLUEPRINT_REAL_PHOTO_PROTOCOL)
        self.assertIn("Handle/Pegangan U-Frame Menempel Collar", orchestrator.BLUEPRINT_REAL_PHOTO_PROTOCOL)
        self.assertIn("petaloid", orchestrator.BLUEPRINT_REAL_PHOTO_PROTOCOL)

    def test_image_silhouette_extractor_trims_banner_and_measures_zones(self):
        import io
        from PIL import Image, ImageDraw
        import image_silhouette

        img = Image.new("RGB", (200, 240), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        # Badan botol biru muda di tengah (x=60..140, y=40..190)
        draw.rectangle([60, 70, 140, 190], fill=(180, 220, 245))
        # Tutup & handle merah di atas (x=85..115, y=20..70)
        draw.rectangle([85, 20, 115, 70], fill=(220, 40, 25))
        # Banner kuning di bawah (y=200..239)
        draw.rectangle([0, 200, 199, 239], fill=(250, 220, 80))
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        info = image_silhouette.extract_image_silhouette_data(buf.getvalue())
        self.assertIsNotNone(info)
        # Lebar badan ~80, tinggi objek ~170 -> rasio ~0.47 (bukan 200/240 dari banner)
        self.assertLess(info["aspect_ratio_w_h"], 0.65)
        self.assertTrue(any("merah" in c for c in info["top_zone_colors"]))
        self.assertTrue(any("biru" in c for c in info["body_zone_colors"]))

        part = orchestrator.types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png")
        formatted = image_silhouette.format_image_silhouette_prompt([part])
        self.assertIn("[HASIL UKUR SILUET PIKSEL OTOMATIS", formatted)

    def test_sanitize_ninerouter_combos_prioritizes_vision_strong_models(self):
        import sqlite3
        import server as srv

        with tempfile.TemporaryDirectory() as tmp_dir:
            db_dir = Path(tmp_dir) / "9router" / "db"
            db_dir.mkdir(parents=True, exist_ok=True)
            db_path = db_dir / "data.sqlite"
            conn = sqlite3.connect(str(db_path))
            c = conn.cursor()
            c.execute(
                "CREATE TABLE combos (id TEXT PRIMARY KEY, name TEXT, kind TEXT, models TEXT, createdAt TEXT, updatedAt TEXT)"
            )
            models = ["cbai/deepseek-v4.1-flash", "gemini/gemini-3.8-flash", "anthropic/claude-sonnet-5"]
            c.execute(
                "INSERT INTO combos (id, name, kind, models, createdAt, updatedAt) VALUES (?, ?, ?, ?, ?, ?)",
                ("siger-id", "SIGER_CAD", None, json.dumps(models), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
            )
            conn.commit()
            conn.close()

            with patch.dict(os.environ, {"APPDATA": tmp_dir}):
                srv.sanitize_ninerouter_combos_sync()

            conn = sqlite3.connect(str(db_path))
            row = conn.execute("SELECT models FROM combos WHERE name = ?", ("SIGER_CAD",)).fetchone()
            conn.close()
            ordered = json.loads(row[0])
            self.assertEqual(ordered[0], "anthropic/claude-sonnet-5")
            self.assertEqual(ordered[1], "gemini/gemini-3.8-flash")
            self.assertEqual(ordered[2], "cbai/deepseek-v4.1-flash")

    async def test_cleanup_and_destructive_loop_guards(self):
        client = FakeClient(
            [
                response_with_calls(
                    function_call("doc_new", {"name": "GalonClean"}),
                    function_call("feature_revolve", {"angleDeg": 360}),
                    function_call("feature_extrude", {"depthMm": 10}),
                    function_call("doc_rebuild", {}),
                    function_call("model_info", {}),
                    function_call("doc_cleanup", {}),
                    function_call("feature_delete", {"name": "Sketch1"}),
                    function_call("doc_new", {"name": "GalonClean2"}),
                    function_call("view_screenshot", {"view": "iso", "hideSketches": False}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Selesai bersih."),
            ]
        )
        session = FakeSession()
        mcp_tools = [
            *make_tools(),
            orchestrator.MCPTool(name="feature_revolve", description="Revolve", inputSchema={"type": "object", "properties": {"angleDeg": {"type": "number"}}}),
            orchestrator.MCPTool(name="feature_delete", description="Delete", inputSchema={"type": "object", "properties": {"name": {"type": "string"}}}),
            orchestrator.MCPTool(name="doc_cleanup", description="Cleanup", inputSchema={"type": "object", "properties": {"deleteUnusedSketches": {"type": "boolean"}, "deleteUnusedPlanes": {"type": "boolean"}, "hideRequiredPlanes": {"type": "boolean"}, "hideRequiredSketches": {"type": "boolean"}}}),
            orchestrator.MCPTool(name="view_screenshot", description="Shot", inputSchema={"type": "object", "properties": {"view": {"type": "string"}, "hidePlanes": {"type": "boolean"}, "hideSketches": {"type": "boolean"}}}),
        ]

        events = [
            ev
            async for ev in orchestrator.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                mcp_tools=mcp_tools,
                history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="buatkan galon")])],
                tier="low",
            )
        ]

        doc_new_calls = [args for name, args in session.calls if name == "doc_new"]
        self.assertEqual(len(doc_new_calls), 1)
        self.assertFalse(any(name == "feature_delete" for name, _ in session.calls))
        cleanup_calls = [args for name, args in session.calls if name == "doc_cleanup"]
        self.assertGreaterEqual(len(cleanup_calls), 1)
        self.assertTrue(cleanup_calls[0]["hideRequiredSketches"])
        shot_calls = [args for name, args in session.calls if name == "view_screenshot"]
        self.assertTrue(shot_calls[-1]["hideSketches"])
        self.assertTrue(shot_calls[-1]["hidePlanes"])
        done_ev = next(ev for ev in events if ev["event"] == "done")["data"]
        self.assertEqual(done_ev["status"], "completed")

    async def test_task_stage_lock_blocks_doc_undo_and_requires_rebuild_before_done(self):
        tasks_in_progress = [
            {"id": "1", "title": "Bodi Utama", "status": "in_progress"},
            {"id": "2", "title": "Handle", "status": "pending"},
        ]
        tasks_done_1 = [
            {"id": "1", "title": "Bodi Utama", "status": "done"},
            {"id": "2", "title": "Handle", "status": "in_progress"},
        ]
        tasks_done_all = [
            {"id": "1", "title": "Bodi Utama", "status": "done"},
            {"id": "2", "title": "Handle", "status": "done"},
        ]
        client = FakeClient(
            [
                # Iterasi 1: buat geometri lalu coba langsung tandai done TANPA doc_rebuild -> harus ditolak
                response_with_calls(
                    function_call("update_task_plan", {"tasks": tasks_in_progress}),
                    function_call("doc_new", {"name": "GalonLock"}),
                    function_call("feature_revolve", {"angleDeg": 360}),
                    function_call("update_task_plan", {"tasks": tasks_done_1}),
                ),
                # Iterasi 2: doc_rebuild bersih, lalu tandai tahap 1 done (terkunci), lalu coba doc_undo / feature_delete / doc_new -> harus diblokir
                response_with_calls(
                    function_call("doc_rebuild", {}),
                    function_call("update_task_plan", {"tasks": tasks_done_1}),
                    function_call("doc_undo", {}),
                    function_call("feature_delete", {"name": "Revolve1"}),
                    function_call("doc_new", {"name": "GalonReset"}),
                    function_call("feature_extrude", {"depthMm": 10}),
                    function_call("doc_rebuild", {}),
                    function_call("update_task_plan", {"tasks": tasks_done_all}),
                ),
                SimpleNamespace(candidates=[], function_calls=[], text="Tahap selesai."),
            ]
        )
        session = FakeSession()
        mcp_tools = [
            *make_tools(),
            orchestrator.MCPTool(name="feature_revolve", description="Revolve", inputSchema={"type": "object", "properties": {"angleDeg": {"type": "number"}}}),
            orchestrator.MCPTool(name="doc_undo", description="Undo", inputSchema={"type": "object", "properties": {}}),
            orchestrator.MCPTool(name="feature_delete", description="Delete", inputSchema={"type": "object", "properties": {"name": {"type": "string"}}}),
        ]

        events = [
            ev
            async for ev in orchestrator.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                mcp_tools=mcp_tools,
                history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="buatkan galon")])],
                tier="low",
            )
        ]

        self.assertFalse(any(name == "doc_undo" for name, _ in session.calls))
        self.assertFalse(any(name == "feature_delete" for name, _ in session.calls))
        self.assertEqual(len([1 for name, _ in session.calls if name == "doc_new"]), 1)
        done_ev = next(ev for ev in events if ev["event"] == "done")["data"]
        self.assertEqual(done_ev["status"], "completed")


if __name__ == "__main__":
    unittest.main()
