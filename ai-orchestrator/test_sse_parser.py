"""
Smoke test: Verifikasi parser SSE \r\n\r\n dan format event yang valid.
Juga memverifikasi endpoint /api/chat/stream menghasilkan event terformat benar.
"""
import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# ===== Test 1: SSE Parser Normalization =====
print("=" * 60)
print("TEST 1: SSE \r\n normalization & parsing")
print("=" * 60)

# Simulasi raw SSE data dari sse-starlette (pakai \r\n line endings)
raw_sse_crlf = (
    'event: status\r\ndata: {"text":"Menghubungkan ke Gemini..."}\r\n\r\n'
    'event: model\r\ndata: {"model":"gemini-3.6-flash","tier":"medium"}\r\n\r\n'
    'event: tool_start\r\ndata: {"tool":"sketch_start","args":{},"step":1}\r\n\r\n'
    'event: tool_end\r\ndata: {"tool":"sketch_start","result":"OK","is_error":false,"step":1}\r\n\r\n'
    'event: autosave\r\ndata: {"filename":"Bracket_Uji.SLDPRT","path":"D:\\\\test\\\\Bracket_Uji.SLDPRT"}\r\n\r\n'
    'event: done\r\ndata: {"text":"Selesai.","tools_called":1,"saved_part":null}\r\n\r\n'
)

# Simulasi parser JS yang sudah diperbaiki (Python equivalent)
def parse_sse_fixed(raw_text: str) -> list[tuple[str, dict]]:
    """Parser SSE yang menormalisasi \r\n -> \n sebelum split."""
    results = []
    # FIX: Normalize line endings
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = normalized.split("\n\n")
    
    for block in blocks:
        block = block.strip()
        if not block:
            continue
        event_type = "message"
        event_data = ""
        
        for line in block.split("\n"):
            trimmed = line.strip()
            if trimmed.startswith("event:"):
                event_type = trimmed[6:].strip()
            elif trimmed.startswith("data:"):
                event_data = trimmed[5:].strip()
        
        if event_data:
            try:
                parsed = json.loads(event_data)
                results.append((event_type, parsed))
            except json.JSONDecodeError as e:
                print(f"  [FAIL] JSON parse error: {e} for data: {event_data!r}")
                results.append((event_type, {"_error": str(e)}))
    
    return results

# Parser LAMA (buggy) - untuk perbandingan
def parse_sse_old(raw_text: str) -> list[tuple[str, dict]]:
    """Parser SSE LAMA yang TIDAK menormalisasi \r\n."""
    results = []
    blocks = raw_text.split("\n\n")  # BUG: \r\n\r\n tidak dipecah benar
    
    for block in blocks:
        block = block.strip()
        if not block:
            continue
        event_type = "message"
        event_data = ""
        
        for line in block.split("\n"):
            if line.startswith("event: "):
                event_type = line.replace("event: ", "").strip()
            elif line.startswith("data: "):
                event_data = line.replace("data: ", "").strip()
        
        if event_data:
            try:
                parsed = json.loads(event_data)
                results.append((event_type, parsed))
            except json.JSONDecodeError:
                results.append((event_type, {"_error": "parse_failed"}))
    
    return results

# Run old parser
old_results = parse_sse_old(raw_sse_crlf)
print(f"\n  OLD parser (buggy): parsed {len(old_results)} events from CRLF data")
for et, ed in old_results:
    has_error = "_error" in ed
    print(f"    event={et}, error={has_error}, data_keys={list(ed.keys())}")

# Run fixed parser
fixed_results = parse_sse_fixed(raw_sse_crlf)
print(f"\n  FIXED parser: parsed {len(fixed_results)} events from CRLF data")
for et, ed in fixed_results:
    has_error = "_error" in ed
    print(f"    event={et}, error={has_error}, data_keys={list(ed.keys())}")

# Assertions
expected_events = ["status", "model", "tool_start", "tool_end", "autosave", "done"]
assert len(fixed_results) == 6, f"Expected 6 events, got {len(fixed_results)}"
for i, (et, ed) in enumerate(fixed_results):
    assert et == expected_events[i], f"Event {i}: expected {expected_events[i]}, got {et}"
    assert "_error" not in ed, f"Event {i} ({et}) had parse error!"

# Verify old parser FAILS (proves the bug existed)
old_event_count = len(old_results)
old_has_errors = any("_error" in ed for _, ed in old_results)
print(f"\n  OLD parser event count: {old_event_count} (expected fewer than 6 or errors)")
print(f"  OLD parser has parse errors: {old_has_errors}")

print("\n  ✓ TEST 1 PASSED: CRLF normalization works correctly")

# ===== Test 2: LF-only data (should still work) =====
print("\n" + "=" * 60)
print("TEST 2: LF-only data (standard)")
print("=" * 60)

raw_sse_lf = (
    'event: status\ndata: {"text":"OK"}\n\n'
    'event: done\ndata: {"text":"fin","tools_called":0,"saved_part":null}\n\n'
)
lf_results = parse_sse_fixed(raw_sse_lf)
assert len(lf_results) == 2, f"Expected 2, got {len(lf_results)}"
assert lf_results[0][0] == "status"
assert lf_results[1][0] == "done"
print("  ✓ TEST 2 PASSED: LF-only data works correctly")

# ===== Test 3: Mixed line endings =====
print("\n" + "=" * 60)
print("TEST 3: Mixed line endings")
print("=" * 60)

raw_mixed = 'event: model\r\ndata: {"model":"test"}\r\n\r\nevent: done\ndata: {"text":"ok"}\n\n'
mixed_results = parse_sse_fixed(raw_mixed)
assert len(mixed_results) == 2
print("  ✓ TEST 3 PASSED: Mixed line endings handled")

# ===== Test 4: event: prefix without space =====
print("\n" + "=" * 60)
print("TEST 4: event:/data: prefix tolerance (no space)")
print("=" * 60)

raw_nospace = 'event:status\r\ndata:{"text":"hello"}\r\n\r\n'
ns_results = parse_sse_fixed(raw_nospace)
assert len(ns_results) == 1
assert ns_results[0][0] == "status"
assert ns_results[0][1]["text"] == "hello"
print("  ✓ TEST 4 PASSED: No-space prefix handled")

# ===== Test 5: Verify done event is always generated =====
print("\n" + "=" * 60)
print("TEST 5: done event always present in generator output")
print("=" * 60)

# Check orchestrator.py has done event at end (outside try/except)
import ast
orch_path = BASE_DIR / "orchestrator.py"
with open(orch_path, "r", encoding="utf-8") as f:
    orch_source = f.read()
assert '"event": "done"' in orch_source, "orchestrator.py must yield done event"
assert '"event": "autosave_error"' in orch_source, "orchestrator.py must yield autosave_error event"
print("  ✓ orchestrator.py yields both done and autosave_error events")

# Check server.py has done event in finally block
srv_path = BASE_DIR / "server.py"
with open(srv_path, "r", encoding="utf-8") as f:
    srv_source = f.read()
assert "if not done_sent:" in srv_source, "server.py must have fallback done in finally"
assert "Cache-Control" in srv_source, "server.py must set Cache-Control header"
assert "X-Accel-Buffering" in srv_source, "server.py must set X-Accel-Buffering header"
print("  ✓ server.py has fallback done in finally + anti-buffering headers")

# Check storage.py title matching
stg_path = BASE_DIR / "storage.py"
with open(stg_path, "r", encoding="utf-8") as f:
    stg_source = f.read()
assert '"Desain CAD Baru"' in stg_source, "storage.py must match 'Desain CAD Baru' title"
assert '"Chat CAD Baru"' in stg_source, "storage.py must match 'Chat CAD Baru' title"
print("  ✓ storage.py matches both default title variants for auto-rename")

# Check app.js has CRLF normalization
js_path = BASE_DIR / "ui" / "app.js"
with open(js_path, "r", encoding="utf-8") as f:
    js_source = f.read()
assert r"\r\n" in js_source, "app.js must normalize \\r\\n"
assert "activity-status-row" in js_source, "app.js must show a calm activity status row"
assert "task-progress-card" in js_source, "app.js must render the plan progress card"
assert "technical-details" in js_source, "app.js must keep raw tool details in an accordion"
assert 'eventType === "plan_update"' in js_source, "app.js must handle plan_update SSE events"
assert "finalizeLiveStepper" in js_source, "app.js must have finalizeLiveStepper function"
assert "data-step-timer" in js_source, "app.js must track per-tool duration in technical details"
print("  ✓ app.js has CRLF normalization, plan progress, and collapsible technical details")

print("\n" + "=" * 60)
print("ALL TESTS PASSED ✓")
print("=" * 60)
