import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import orchestrator
from google.genai.errors import APIError, ClientError, ServerError
from google.genai import types


class TestFallbackTiersAndCooldown(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.original_tracker = orchestrator.USAGE_TRACKER
        self._tracker_tmpdir = tempfile.TemporaryDirectory()
        orchestrator.USAGE_TRACKER = orchestrator.UsageTracker(
            storage_path=Path(self._tracker_tmpdir.name) / "usage_tracker.json"
        )
        orchestrator.MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.KEY_MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.UNAVAILABLE_MODELS.clear()
        orchestrator.UNAVAILABLE_ROUTES.clear()
        for timestamps in orchestrator.MODEL_CALL_TIMESTAMPS.values():
            timestamps.clear()

    async def asyncTearDown(self):
        orchestrator.MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.KEY_MODEL_COOLDOWN_UNTIL.clear()
        orchestrator.UNAVAILABLE_MODELS.clear()
        orchestrator.UNAVAILABLE_ROUTES.clear()
        for timestamps in orchestrator.MODEL_CALL_TIMESTAMPS.values():
            timestamps.clear()
        orchestrator.USAGE_TRACKER = self.original_tracker
        self._tracker_tmpdir.cleanup()

    async def test_fallback_chain_to_last_model_in_tier_and_sticky(self):
        """
        Simulasikan kegagalan berantai di tier medium:
        - gemini-3.5-flash: 429 RESOURCE_EXHAUSTED
        - gemini-3.7-flash: SUKSES
        Verifikasi transisi < 0.5 detik dan menjadi sticky untuk panggilan berikutnya.
        """
        call_log = []
        statuses = []

        async def mock_generate_content(model: str, contents, config):
            call_log.append(model)
            if model == "gemini-3.5-flash":
                raise ServerError(503, {"error": {"code": 503, "message": "Server unavailable", "status": "UNAVAILABLE"}})
            if model == "gemini-3.7-flash":
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content=SimpleNamespace(parts=[]))],
                    function_calls=[],
                    text="OK dari gemini-3.7-flash",
                )
            raise RuntimeError(f"Unexpected model called: {model}")

        client = SimpleNamespace(
            aio=SimpleNamespace(
                models=SimpleNamespace(
                    generate_content=mock_generate_content
                )
            )
        )

        async def on_event(ev_type, ev_data):
            if ev_type == "status":
                statuses.append(ev_data.get("text", ""))

        t0 = time.monotonic()
        resp, used_model, used_key_idx = await orchestrator.generate_with_tier_fallback(
            client=client,
            contents=[],
            config=types.GenerateContentConfig(),
            tier="medium",
            on_event=on_event,
        )
        elapsed = time.monotonic() - t0

        self.assertLess(elapsed, 0.5, f"Fallback chain took {elapsed:.2f}s, expected < 0.5s")
        self.assertEqual(used_model, "gemini-3.7-flash")
        self.assertEqual(used_key_idx, 0)
        self.assertEqual(resp.text, "OK dari gemini-3.7-flash")
        self.assertEqual(call_log, ["gemini-3.5-flash", "gemini-3.7-flash"])

        # 503 harus mendapat cooldown ~20s
        self.assertGreater(orchestrator.MODEL_COOLDOWN_UNTIL["gemini-3.5-flash"] - time.monotonic(), 15.0)

        # Saat preferred_route=(used_key_idx, used_model), rute ini langsung dipanggil pertama
        call_log.clear()
        resp2, used_model2, _ = await orchestrator.generate_with_tier_fallback(
            client=client,
            contents=[],
            config=types.GenerateContentConfig(),
            tier="medium",
            preferred_route=(used_key_idx, used_model),
            on_event=on_event,
        )
        self.assertEqual(used_model2, "gemini-3.7-flash")
        self.assertEqual(call_log, ["gemini-3.7-flash"])

    async def test_404_permanently_added_to_unavailable_models(self):
        call_log = []
        async def mock_generate_content(model: str, contents, config):
            call_log.append(model)
            if model == "gemini-3.5-flash-lite":
                raise ClientError(404, {"error": {"code": 404, "message": "Model not found", "status": "NOT_FOUND"}})
            return SimpleNamespace(
                candidates=[SimpleNamespace(content=SimpleNamespace(parts=[]))],
                function_calls=[],
                text="OK",
            )

        client = SimpleNamespace(
            aio=SimpleNamespace(
                models=SimpleNamespace(
                    generate_content=mock_generate_content
                )
            )
        )

        resp, used_model, _ = await orchestrator.generate_with_tier_fallback(
            client=client,
            contents=[],
            config=types.GenerateContentConfig(),
            tier="low",
        )
        self.assertIn("gemini-3.5-flash-lite", orchestrator.UNAVAILABLE_MODELS)
        self.assertEqual(used_model, "gemini-3.1-flash-lite")

        # Panggilan berikutnya di tier low tidak boleh memanggil 3.5-flash-lite sama sekali
        call_log.clear()
        resp2, used_model2, _ = await orchestrator.generate_with_tier_fallback(
            client=client,
            contents=[],
            config=types.GenerateContentConfig(),
            tier="low",
        )
        self.assertEqual(call_log, ["gemini-3.1-flash-lite"])
        self.assertNotIn("gemini-3.5-flash-lite", call_log)

    async def test_max_one_wait_cycle_and_concise_error(self):
        """Verifikasi bahwa jika semua model gagal/cooldown, hanya menunggu 1x (maks 25s) lalu raise error ringkas."""
        async def mock_generate_content(model: str, contents, config):
            raise ServerError(503, {"error": {"code": 503, "message": "Server unavailable", "status": "UNAVAILABLE"}})

        client = SimpleNamespace(
            aio=SimpleNamespace(
                models=SimpleNamespace(
                    generate_content=mock_generate_content
                )
            )
        )

        waited_events = []
        async def on_event(ev_type, ev_data):
            waited_events.append((ev_type, ev_data))

        # Patch asyncio.sleep agar tidak benar-benar menunggu 20 detik saat test
        with patch("asyncio.sleep", AsyncMock()) as mock_sleep:
            with self.assertRaises(RuntimeError) as ctx:
                await orchestrator.generate_with_tier_fallback(
                    client=client,
                    contents=[],
                    config=types.GenerateContentConfig(),
                    tier="low",
                    on_event=on_event,
                )
            self.assertIn("sedang padat (503", str(ctx.exception))
            # Mock sleep dipanggil 20 kali (1 dtk per hitungan mundur dari 20 detik cooldown 503)
            self.assertEqual(mock_sleep.call_count, 20)


if __name__ == "__main__":
    unittest.main()
