import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

print("Importing modules...", flush=True)
from google import genai
from google.genai import errors, types
from google.genai.errors import ServerError

from orchestrator import (
    DEFAULT_GENAI_HTTP_OPTIONS,
    MODEL_COOLDOWN_UNTIL,
    NON_THINKING_MODELS,
    USAGE_TRACKER,
    create_genai_client,
    generate_with_tier_fallback,
    get_thinking_config,
)
from server import get_css, get_index, get_js
print("Imports completed successfully.", flush=True)


def test_client_configuration():
    print("\n=== TEST (a): Client initialization & HttpRetryOptions ===", flush=True)
    client = create_genai_client(api_key="test_key")
    assert isinstance(client, genai.Client), "Klien harus berupa genai.Client"
    
    api_client = getattr(client, "_api_client", None)
    assert api_client is not None, "ApiClient harus ada di genai.Client"
    
    http_opts = getattr(api_client, "_http_options", None)
    assert http_opts is not None, "HttpOptions harus terkonfigurasi"
    assert http_opts.timeout == 45_000, f"Timeout harus 45000ms, dapat {http_opts.timeout}"
    
    retry_opts = getattr(http_opts, "retry_options", None)
    assert retry_opts is not None, "HttpRetryOptions harus terpasang"
    assert retry_opts.attempts == 1, f"Attempts harus 1, dapat {retry_opts.attempts}"
    
    assert DEFAULT_GENAI_HTTP_OPTIONS.timeout == 45_000
    assert DEFAULT_GENAI_HTTP_OPTIONS.retry_options.attempts == 1
    print("  [OK] genai.Client terbentuk dengan HttpRetryOptions(attempts=1) & timeout=45_000ms", flush=True)


async def test_503_failfast_fallback():
    print("\n=== TEST (b): Simulasi 503 UNAVAILABLE fail-fast fallback < 0.5s ===", flush=True)
    MODEL_COOLDOWN_UNTIL.clear()
    USAGE_TRACKER.routes.clear()
    USAGE_TRACKER.model_overloaded_until.clear()
    
    events_emitted = []
    async def on_event(ev_type, ev_data):
        events_emitted.append((ev_type, ev_data))

    mock_client = MagicMock(spec=genai.Client)
    mock_aio = MagicMock()
    mock_models = MagicMock()
    mock_client.aio = mock_aio
    mock_aio.models = mock_models

    called_models = []

    async def fake_generate_content(*args, **kwargs):
        model = kwargs.get("model", "")
        called_models.append(model)
        
        if len(called_models) == 1:
            raise ServerError(
                503,
                {"error": {"code": 503, "message": "The service is currently unavailable.", "status": "UNAVAILABLE"}},
            )
        
        mock_resp = MagicMock(spec=types.GenerateContentResponse)
        mock_resp.text = "Model 2 success"
        mock_resp.function_calls = []
        mock_resp.candidates = []
        return mock_resp

    mock_models.generate_content = AsyncMock(side_effect=fake_generate_content)

    start_time = time.monotonic()
    resp, used_model, _ = await generate_with_tier_fallback(
        client=mock_client,
        contents=[types.Content(role="user", parts=[types.Part.from_text(text="halo")])],
        config=types.GenerateContentConfig(temperature=0.2),
        tier="medium",
        on_event=on_event,
        timeout_seconds=5,
    )
    elapsed = time.monotonic() - start_time

    print(f"  Fallback selesai dalam {elapsed:.3f} detik", flush=True)
    print(f"  Called models: {called_models}", flush=True)
    print(f"  Used model: {used_model}", flush=True)

    assert elapsed < 0.5, f"Fallback harus < 0.5s, waktu aktual: {elapsed:.3f}s"
    assert len(called_models) == 2, f"Harus ada 2 pemanggilan model, dapat {len(called_models)}"
    assert called_models[0] == "gemini-3.5-flash", f"Model pertama harus gemini-3.5-flash, dapat {called_models[0]}"
    assert called_models[1] == "gemini-3.7-flash", f"Model kedua harus gemini-3.7-flash, dapat {called_models[1]}"
    assert used_model == "gemini-3.7-flash", "Model akhir yang berhasil harus gemini-3.7-flash"

    cooldown = MODEL_COOLDOWN_UNTIL.get("gemini-3.5-flash", 0)
    assert cooldown > time.monotonic() + 15, "Cooldown untuk gemini-3.5-flash harus disetel ~20 detik"
    print("  [OK] 503 UNAVAILABLE langsung fallback dalam < 0.5s", flush=True)


async def test_cache_control_headers():
    print("\n=== TEST (c): Cache-Control: no-store pada /ui/app.js & endpoints ===", flush=True)
    resp_index = await get_index()
    cc_index = resp_index.headers.get("cache-control", "")
    print(f"  get_index() -> Cache-Control={cc_index}", flush=True)
    assert "no-store" in cc_index and "no-cache" in cc_index
    
    resp_css = await get_css()
    cc_css = resp_css.headers.get("cache-control", "")
    print(f"  get_css() -> Cache-Control={cc_css}", flush=True)
    assert "no-store" in cc_css and "no-cache" in cc_css
    
    resp_js = await get_js()
    cc_js = resp_js.headers.get("cache-control", "")
    print(f"  get_js() -> Cache-Control={cc_js}", flush=True)
    assert "no-store" in cc_js and "no-cache" in cc_js
    print("  [OK] Semua endpoint UI mengembalikan Cache-Control: no-store, no-cache, must-revalidate", flush=True)


async def test_thinking_config_and_400_rejection():
    print("\n=== TEST (d): ThinkingConfig per tier & penolakan 400 ===", flush=True)
    NON_THINKING_MODELS.clear()
    
    tc_low = get_thinking_config("low", "gemini-3.1-flash-lite")
    assert tc_low is not None and tc_low.thinking_level == types.ThinkingLevel.MINIMAL

    tc_med = get_thinking_config("medium", "gemini-3.5-flash")
    assert tc_med is not None and tc_med.thinking_level == types.ThinkingLevel.MEDIUM

    tc_high = get_thinking_config("high", "gemini-3.8-flash")
    assert tc_high is not None and tc_high.thinking_level == types.ThinkingLevel.HIGH

    mock_client = MagicMock(spec=genai.Client)
    mock_aio = MagicMock()
    mock_models = MagicMock()
    mock_client.aio = mock_aio
    mock_aio.models = mock_models

    attempt = 0
    async def fake_400_generate(*args, **kwargs):
        nonlocal attempt
        attempt += 1
        cfg = kwargs.get("config")
        if cfg and cfg.thinking_config is not None:
            raise errors.ClientError(
                400,
                {"error": {"code": 400, "message": "thinking_config not supported", "status": "INVALID_ARGUMENT"}},
            )
        
        mock_resp = MagicMock(spec=types.GenerateContentResponse)
        mock_resp.text = "Success without thinking"
        mock_resp.function_calls = []
        mock_resp.candidates = []
        return mock_resp

    mock_models.generate_content = AsyncMock(side_effect=fake_400_generate)

    MODEL_COOLDOWN_UNTIL.clear()
    resp, model, _ = await generate_with_tier_fallback(
        client=mock_client,
        contents=[types.Content(role="user", parts=[types.Part.from_text(text="test")])],
        config=types.GenerateContentConfig(temperature=0.2),
        tier="medium",
        timeout_seconds=5,
    )
    assert attempt == 2
    assert model in NON_THINKING_MODELS
    print("  [OK] ThinkingConfig terkonfigurasi benar per tier dan 400 rejection otomatis di-retry tanpa thinking", flush=True)


if __name__ == "__main__":
    print("Calling main...", flush=True)
    test_client_configuration()
    print("Running async tests...", flush=True)
    async def run_async():
        await test_503_failfast_fallback()
        await test_cache_control_headers()
        await test_thinking_config_and_400_rejection()
    asyncio.run(run_async())
    print("\n=======================================================", flush=True)
    print("SEMUA VERIFIKASI SMOKE TEST BERHASIL DILALUI DENGAN SUKSES! [OK]", flush=True)
    print("=======================================================", flush=True)
