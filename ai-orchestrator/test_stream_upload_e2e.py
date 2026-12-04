import base64
import struct
import tempfile
import unittest
import zlib
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    import httpx
except ImportError:
    import httpx2 as httpx
from google.genai import types

import server


def png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    checksum = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", checksum)


def make_large_blueprint_png() -> bytes:
    width, height = 320, 240
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            on_outline = (
                35 <= x <= 285
                and 35 <= y <= 205
                and (x in (35, 285) or y in (35, 205))
            )
            on_hole = (x - 95) ** 2 + (y - 120) ** 2 in range(0, 7_000)
            shade = 0 if on_outline or on_hole else 255
            rows.extend((shade, shade, shade))

    image_data = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 2, 0, 0, 0))
        + png_chunk(b"tEXt", b"Description\x00" + b"engineering drawing " * 60_000)
        + png_chunk(b"IDAT", zlib.compress(rows, level=6))
        + png_chunk(b"IEND", b"")
    )
    return image_data


class StreamImageUploadE2ETests(unittest.IsolatedAsyncioTestCase):
    async def request_stream(self, form_data, upload, execute_generator, temp_dir):
        captured_history = []
        stored_messages = []

        def save_message(**message):
            stored_messages.append(message)
            return {"id": f"message-{len(stored_messages)}"}

        async def fake_execute(**kwargs):
            captured_history.append(kwargs)
            async for event in execute_generator:
                yield event

        with ExitStack() as stack:
            # Other storage methods below are faked; never flush the real singleton
            # (which may contain an older snapshot than the running backend).
            stack.enter_context(patch.object(server.storage, "save"))
            stack.enter_context(patch.object(server, "UPLOADS_DIR", Path(temp_dir)))
            stack.enter_context(patch.object(server.state, "is_connected", True))
            stack.enter_context(patch.object(server.state, "session", object()))
            stack.enter_context(patch.object(server.state, "genai_clients", [object()]))
            stack.enter_context(patch.object(server.state, "gemini_tools", []))
            stack.enter_context(patch.object(server.state, "mcp_tools", []))
            stack.enter_context(
                patch.object(
                    server.storage,
                    "get_chat_with_project",
                    return_value=({"messages": []}, {"folder_path": temp_dir}),
                )
            )
            stack.enter_context(
                patch.object(
                    server.storage,
                    "get_project_context_summary",
                    return_value=None,
                )
            )
            stack.enter_context(
                patch.object(server.storage, "get_active_project_folder", return_value=temp_dir)
            )
            stack.enter_context(
                patch.object(server.storage, "get_chat", return_value={"title": "E2E"})
            )
            stack.enter_context(
                patch.object(
                    server.storage,
                    "add_message",
                    side_effect=save_message,
                )
            )
            stack.enter_context(
                patch.object(
                    server,
                    "execute_cad_turn",
                    side_effect=lambda **_: fake_execute(**_),
                )
            )

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app),
                base_url="http://127.0.0.1:8765",
            ) as client:
                response = await client.post(
                    "/api/chat/stream",
                    data=form_data,
                    files=[("images", upload)],
                )
        return response, captured_history, stored_messages

    async def test_large_image_text_and_data_url_without_text(self):
        png_bytes = make_large_blueprint_png()
        self.assertGreater(len(png_bytes), 1_000_000)
        data_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")

        async def events(_):
            yield {"event": "assistant_message", "data": {"text": "OK"}}
            yield {"event": "done", "data": {"text": "OK", "tools_called": 0}}

        with tempfile.TemporaryDirectory() as upload_dir:
            response, first_turn, first_messages = await self.request_stream(
                {"chat_id": "chat-e2e", "message": "Buat model 3D ini.", "tier": "low"},
                ("blueprint.png", png_bytes, "image/png"),
                events({}),
                upload_dir,
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn("event: done", response.text)
            self.assertIn('"assistant_message_id": "message-2"', response.text)
            self.assertEqual(len(first_turn[0]["history"]), 1)
            user_message = next(item for item in first_messages if item["role"] == "user")
            self.assertEqual(user_message["text"], "Buat model 3D ini.")
            image_part = first_turn[0]["history"][-1].parts[-1]
            self.assertEqual(image_part.inline_data.data, png_bytes)
            saved_path = Path(upload_dir) / Path(user_message["images"][0]).name
            self.assertEqual(saved_path.read_bytes(), png_bytes)

            second_response, second_turn, second_messages = await self.request_stream(
                {"chat_id": "chat-e2e", "message": ""},
                ("blueprint.txt", data_url.encode("ascii"), "text/plain"),
                events({}),
                upload_dir,
            )

        self.assertEqual(second_response.status_code, 200)
        self.assertIn("event: done", second_response.text)
        self.assertEqual(len(second_turn[0]["history"]), 1)
        second_user_message = next(item for item in second_messages if item["role"] == "user")
        self.assertEqual(
            second_user_message["text"],
            "Buatkan model 3D dari gambar teknik ini.",
        )
        self.assertEqual(
            second_turn[0]["history"][-1].parts[-1].inline_data.data,
            png_bytes,
        )
        self.assertTrue(second_turn[0]["has_images"])

    async def test_event_publisher_returns_sse_error_with_traceback_logged(self):
        async def broken_events(_):
            yield {"event": "status", "data": {"text": "Menghubungkan..."}}
            raise RuntimeError("simulated model failure")

        with tempfile.TemporaryDirectory() as upload_dir:
            response, _, _ = await self.request_stream(
                {"chat_id": "chat-e2e", "message": "buat model"},
                ("drawing.png", make_large_blueprint_png(), "image/png"),
                broken_events({}),
                upload_dir,
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("event: error", response.text)
        self.assertIn("Gagal memproses giliran CAD: simulated model failure", response.text)

    def test_retry_context_resumes_failed_plan_and_preserves_successful_cad_work(self):
        messages = [
            {"id": "user-1", "role": "user", "text": "Buat poros engkol", "images": ["/cache/uploads/drawing.png"]},
            {
                "id": "assistant-1",
                "role": "assistant",
                "tool_events": [
                    {
                        "event": "plan_update",
                        "data": {
                            "tasks": [
                                {"id": "base", "title": "Geometri dasar", "status": "done"},
                                {"id": "details", "title": "Fitur detail", "status": "error"},
                                {"id": "verify", "title": "Verifikasi", "status": "pending"},
                            ]
                        },
                    },
                    {"event": "tool_start", "data": {"tool": "feature_extrude", "step": 1}},
                    {
                        "event": "tool_end",
                        "data": {
                            "tool": "feature_extrude",
                            "step": 1,
                            "is_error": False,
                            "result": "Solid terbentuk",
                        },
                    },
                    {"event": "tool_start", "data": {"tool": "feature_fillet", "step": 2}},
                    {
                        "event": "tool_end",
                        "data": {
                            "tool": "feature_fillet",
                            "step": 2,
                            "is_error": True,
                            "result": "Edge tidak ditemukan",
                        },
                    },
                    {"event": "turn_summary", "data": {"status": "error"}},
                ],
            },
        ]

        context, tasks, source, resume_existing_model = server._build_retry_context(
            messages,
            "assistant-1",
        )

        self.assertIs(source, messages[0])
        self.assertTrue(resume_existing_model)
        self.assertEqual(
            [task["status"] for task in tasks],
            ["done", "in_progress", "pending"],
        )
        self.assertIn("jangan panggil doc_new", context)
        self.assertIn("feature_extrude: Solid terbentuk", context)
        self.assertIn("feature_fillet: Edge tidak ditemukan", context)

    def test_retry_context_rejects_stopped_or_non_latest_messages(self):
        stopped_messages = [
            {
                "id": "assistant-stopped",
                "role": "assistant",
                "tool_events": [{"event": "turn_summary", "data": {"status": "stopped"}}],
            }
        ]
        with self.assertRaises(server.HTTPException) as stopped_error:
            server._build_retry_context(stopped_messages, "assistant-stopped")
        self.assertEqual(stopped_error.exception.status_code, 422)

        stale_messages = [
            {
                "id": "assistant-error",
                "role": "assistant",
                "tool_events": [{"event": "turn_summary", "data": {"status": "error"}}],
            },
            {"id": "user-later", "role": "user", "text": "Instruksi baru"},
        ]
        with self.assertRaises(server.HTTPException) as stale_error:
            server._build_retry_context(stale_messages, "assistant-error")
        self.assertEqual(stale_error.exception.status_code, 409)

    def test_retry_context_allows_fresh_creation_when_no_cad_mutation_succeeded(self):
        messages = [
            {"id": "user-1", "role": "user", "text": "Buat model", "images": []},
            {
                "id": "assistant-1",
                "role": "assistant",
                "tool_events": [
                    {"event": "tool_start", "data": {"tool": "feature_list", "step": 1}},
                    {
                        "event": "tool_end",
                        "data": {
                            "tool": "feature_list",
                            "step": 1,
                            "is_error": False,
                            "result": "Dokumen kosong",
                        },
                    },
                    {"event": "turn_summary", "data": {"status": "error"}},
                ],
            },
        ]

        context, tasks, _, resume_existing_model = server._build_retry_context(
            messages,
            "assistant-1",
        )

        self.assertEqual(tasks, [])
        self.assertFalse(resume_existing_model)
        self.assertIn("Belum ada operasi perubahan CAD yang berhasil", context)
        self.assertNotIn("jangan panggil doc_new", context)


if __name__ == "__main__":
    unittest.main()
