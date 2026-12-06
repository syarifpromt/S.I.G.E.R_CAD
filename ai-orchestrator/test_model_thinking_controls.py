from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import orchestrator as agent
import server


class ModelAndThinkingControlsTests(unittest.IsolatedAsyncioTestCase):
    def test_normalize_thinking_level_and_suggested_catalog(self):
        for raw, expected in [
            ("low", "low"),
            ("rendah", "low"),
            ("minimal", "low"),
            ("medium", "medium"),
            ("med", "medium"),
            ("sedang", "medium"),
            ("high", "high"),
            ("hight", "high"),
            ("tinggi", "high"),
            ("ultra_high", "high"),
            (None, "medium"),
            ("unknown-value", "medium"),
        ]:
            self.assertEqual(agent.normalize_thinking_level(raw), expected)

        for required_model in (
            "ag/gemini-4-hydrogen",
            "gemini/gemini-4-hydrogen",
            "gemini/gemini-3.8-flash",
            "cx/gpt-6-luna",
        ):
            self.assertIn(required_model, agent.NINEROUTER_SUGGESTED_MODELS)

    def test_resolve_ninerouter_model_for_thinking_variants(self):
        for lvl in ("low", "medium", "high"):
            self.assertEqual(
                agent.resolve_ninerouter_model_for_thinking("ag/gemini-4-hydrogen", lvl),
                f"ag/gemini-4-hydrogen-{lvl}",
            )
            self.assertEqual(
                agent.resolve_ninerouter_model_for_thinking("ag/gemini-4-hydrogen-xhigh", lvl),
                f"ag/gemini-4-hydrogen-{lvl}",
            )
            expected_flash = "ag/gemini-3.8-flash" if lvl == "low" else f"ag/gemini-3.8-flash-{lvl}"
            self.assertEqual(
                agent.resolve_ninerouter_model_for_thinking("ag/gemini-3.8-flash", lvl),
                expected_flash,
            )
            self.assertEqual(
                agent.resolve_ninerouter_model_for_thinking("ag/gemini-3.8-flash-medium", lvl),
                expected_flash,
            )
            expected_neon = "ag/gemini-4-neon" if lvl == "low" else f"ag/gemini-4-neon-{lvl}"
            self.assertEqual(
                agent.resolve_ninerouter_model_for_thinking("ag/gemini-4-neon", lvl),
                expected_neon,
            )
            self.assertEqual(
                agent.resolve_ninerouter_model_for_thinking("cx/gpt-6-luna(medium)", lvl),
                "cx/gpt-6-luna",
            )
            self.assertEqual(
                agent.resolve_ninerouter_model_for_thinking("ds/deepseek-flash(1)", lvl),
                "ds/deepseek-flash(1)",
            )
            for unchanged in ("gemini/gemini-4-hydrogen", "gemini/gemini-3.8-flash", "cx/gpt-6-luna"):
                self.assertEqual(agent.resolve_ninerouter_model_for_thinking(unchanged, lvl), unchanged)

    def test_direct_gemini_thinking_config_respects_explicit_thinking_level(self):
        cfg_low = agent.get_thinking_config("high", "gemini-3.8-flash", thinking_level="low")
        cfg_med = agent.get_thinking_config("high", "gemini-3.8-flash", thinking_level="medium")
        cfg_high = agent.get_thinking_config("low", "gemini-4-hydrogen", thinking_level="high")
        self.assertEqual(cfg_low.thinking_level, agent.types.ThinkingLevel.LOW)
        self.assertEqual(cfg_med.thinking_level, agent.types.ThinkingLevel.MEDIUM)
        self.assertEqual(cfg_high.thinking_level, agent.types.ThinkingLevel.HIGH)

        # Legacy fallback when thinking_level is omitted stays unchanged
        legacy_low = agent.get_thinking_config("low", "gemini-3.5-flash-lite")
        self.assertEqual(legacy_low.thinking_level, agent.types.ThinkingLevel.MINIMAL)

    async def test_ninerouter_dispatches_exact_models_and_thinking_levels(self):
        create = AsyncMock(
            return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="OK", tool_calls=[]))])
        )
        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
        resolver = AsyncMock(return_value="cx/gpt-6-luna")

        with patch.object(agent, "AsyncOpenAI", return_value=fake_client), patch.object(
            agent, "_resolve_auto_vision_model", resolver
        ):
            # 1. Antigravity Hydrogen maps to ag/gemini-4-hydrogen-{low|medium|high} + reasoning_effort
            for level in ("low", "medium", "high"):
                _, used_model, _ = await agent.generate_openai_completion(
                    [{"role": "user", "content": "Buat silinder"}],
                    None,
                    provider="ninerouter",
                    api_keys=["offline-test"],
                    model_id="ag/gemini-4-hydrogen",
                    base_url="http://offline.test/v1",
                    reasoning_effort=level,
                )
                self.assertEqual(used_model, f"ag/gemini-4-hydrogen-{level}")
                self.assertEqual(create.call_args.kwargs["model"], f"ag/gemini-4-hydrogen-{level}")
                self.assertEqual(create.call_args.kwargs["reasoning_effort"], level)

            # 2. Gemini Hydrogen, Gemini 3.8 Flash, and GPT 6-Luna forward reasoning_effort cleanly
            for model_id in ("gemini/gemini-4-hydrogen", "gemini/gemini-3.8-flash", "cx/gpt-6-luna"):
                for level in ("low", "medium", "high"):
                    _, used_model, _ = await agent.generate_openai_completion(
                        [{"role": "user", "content": "Buat flensa"}],
                        None,
                        provider="ninerouter",
                        api_keys=["offline-test"],
                        model_id=model_id,
                        base_url="http://offline.test/v1",
                        reasoning_effort=level,
                    )
                    self.assertEqual(used_model, model_id)
                    self.assertEqual(create.call_args.kwargs["model"], model_id)
                    self.assertEqual(create.call_args.kwargs["reasoning_effort"], level)

            # 3. Auto with image OR pure text resolves base model so hardcoded combo suffixes never override thinking_level
            img_messages = [
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,dGVzdA=="}}]}
            ]
            for level in ("low", "medium", "high"):
                resolver.reset_mock()
                emitted_events: list[tuple[str, dict]] = []

                async def capture_event(ev_type: str, ev_data: dict):
                    emitted_events.append((ev_type, ev_data))

                _, used_model, _ = await agent.generate_openai_completion(
                    img_messages,
                    None,
                    provider="ninerouter",
                    api_keys=["offline-test"],
                    model_id="auto",
                    base_url="http://offline.test/v1",
                    reasoning_effort=level,
                    on_event=capture_event,
                )
                resolver.assert_awaited_once()
                self.assertEqual(used_model, "cx/gpt-6-luna")
                self.assertEqual(create.call_args.kwargs["reasoning_effort"], level)
                model_ev = next(d for t, d in emitted_events if t == "model")
                self.assertEqual(model_ev["thinking_level"], level)

                resolver.reset_mock()
                _, text_used_model, _ = await agent.generate_openai_completion(
                    [{"role": "user", "content": "Buat mangkok makanan"}],
                    None,
                    provider="ninerouter",
                    api_keys=["offline-test"],
                    model_id="SIGER_CAD",
                    base_url="http://offline.test/v1",
                    reasoning_effort=level,
                )
                resolver.assert_awaited_once()
                self.assertEqual(text_used_model, "cx/gpt-6-luna")
                self.assertEqual(create.call_args.kwargs["model"], "cx/gpt-6-luna")
                self.assertEqual(create.call_args.kwargs["reasoning_effort"], level)

    async def test_openai_compatible_providers_forward_reasoning_effort_and_retry_on_400(self):
        class FakeBadRequestError(Exception):
            pass

        call_kwargs_log: list[dict] = []

        async def create_side_effect(**kwargs):
            call_kwargs_log.append(dict(kwargs))
            if "reasoning_effort" in kwargs and kwargs.get("model") == "legacy-no-reasoning":
                raise FakeBadRequestError(
                    "Error code: 400 - {'error': {'message': 'Unrecognized request argument supplied: reasoning_effort'}}"
                )
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="OK", tool_calls=[]))])

        fake_client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(side_effect=create_side_effect))),
            close=AsyncMock(),
        )
        with patch.object(agent, "AsyncOpenAI", return_value=fake_client), patch.object(
            agent, "BadRequestError", FakeBadRequestError
        ):
            # Supported endpoint receives reasoning_effort directly
            await agent.generate_openai_completion(
                [{"role": "user", "content": "Buat roda gigi"}],
                None,
                provider="openrouter",
                api_keys=["offline-or-key"],
                model_id="openai/o4-mini",
                base_url="http://offline.test/v1",
                reasoning_effort="high",
            )
            self.assertEqual(call_kwargs_log[-1]["reasoning_effort"], "high")

            # Endpoint rejecting reasoning_effort with HTTP 400 automatically retries once without it
            call_kwargs_log.clear()
            resp, _, _ = await agent.generate_openai_completion(
                [{"role": "user", "content": "Buat poros"}],
                None,
                provider="nararouter",
                api_keys=["offline-nr-key"],
                model_id="legacy-no-reasoning",
                base_url="http://offline.test/v1",
                reasoning_effort="low",
            )
            self.assertEqual(len(call_kwargs_log), 2)
            self.assertEqual(call_kwargs_log[0]["reasoning_effort"], "low")
            self.assertNotIn("reasoning_effort", call_kwargs_log[1])
            self.assertEqual(resp.choices[0].message.content, "OK")

    async def test_stream_endpoint_forwards_thinking_level_to_execute_cad_turn(self):
        try:
            import httpx
        except ImportError:
            httpx = None

        if httpx is None:
            self.skipTest("httpx is required for ASGI transport tests")

        captured: list[dict] = []

        async def fake_execute(**kwargs):
            captured.append(kwargs)
            yield {"event": "done", "data": {"status": "completed", "text": "OK", "tools_called": 0}}

        with tempfile.TemporaryDirectory() as tmp_dir, ExitStack() as stack:
            stack.enter_context(patch.object(server.storage, "save"))
            stack.enter_context(patch.object(server.storage, "get_active_project_folder", return_value=tmp_dir))
            stack.enter_context(
                patch.object(
                    server.storage,
                    "get_chat_with_project",
                    return_value=({"id": "c1", "messages": [], "tier": "medium"}, {"folder_path": tmp_dir, "name": "Tmp"}),
                )
            )
            stack.enter_context(patch.object(server.storage, "get_chat", return_value={"title": "Uji"}))
            stack.enter_context(patch.object(server.storage, "add_message", return_value={"id": "m1"}))
            stack.enter_context(patch.object(server.storage, "get_project_context_summary", return_value=""))
            stack.enter_context(patch.object(server.storage, "get_chat_memo", return_value=""))
            stack.enter_context(patch.object(server, "ensure_ninerouter_running_async", AsyncMock(return_value=True)))
            stack.enter_context(patch.object(server.state, "is_connected", True))
            stack.enter_context(patch.object(server.state, "session", object()))
            stack.enter_context(patch.object(server.state, "genai_clients", [object()]))
            stack.enter_context(patch.object(server.state, "gemini_tools", []))
            stack.enter_context(patch.object(server.state, "mcp_tools", []))
            stack.enter_context(patch.object(server, "execute_cad_turn", fake_execute))

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                resp = await client.post(
                    "/api/chat/stream",
                    data={
                        "chat_id": "c1",
                        "message": "Buat kubus 20 mm",
                        "tier": "medium",
                        "thinking_level": "hight",
                        "provider": "ninerouter",
                        "model": "ag/gemini-4-hydrogen",
                    },
                )
                self.assertEqual(resp.status_code, 200)

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["thinking_level"], "high")
        self.assertEqual(captured[0]["openai_model"], "ag/gemini-4-hydrogen")
        self.assertEqual(captured[0]["provider"], "ninerouter")


if __name__ == "__main__":
    unittest.main()
