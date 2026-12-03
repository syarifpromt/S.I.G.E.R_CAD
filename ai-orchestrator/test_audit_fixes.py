import asyncio
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

try:
    import httpx
except ImportError:
    import httpx2 as httpx
from fastapi import FastAPI, Request
from PIL import Image
import api_safety
from api_safety import BodyLimitMiddleware, validate_image
import orchestrator as agent
import server
from storage import ProjectStorage, StorageRecoveryError
from test_orchestrator_optimizations import FakeSession, function_call, response_with_calls, make_tool


def png():
    stream = io.BytesIO()
    Image.new("RGB", (3, 2)).save(stream, format="PNG")
    return stream.getvalue()


class HistoryRecoveryTests(unittest.TestCase):
    def test_invalid_history_without_backup_is_preserved(self):
        for data in (b"{broken", b"[]", b'{"projects": []}'):
            with self.subTest(data=data), tempfile.TemporaryDirectory() as root:
                path = Path(root) / "sessions.json"
                path.write_bytes(data)
                with self.assertRaises(StorageRecoveryError): ProjectStorage(path)
                self.assertEqual(path.read_bytes(), data)

    def test_valid_backup_restores_history_and_preserves_corrupt_copy(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "sessions.json"
            store = ProjectStorage(path)
            chat = store.create_chat(root)
            store.add_message(chat["id"], role="user", text="Keep history")
            healthy = path.read_bytes()
            path.with_suffix(".json.bak").write_bytes(healthy)
            path.write_bytes(b"broken")
            recovered = ProjectStorage(path)
            self.assertEqual(recovered.get_chat(chat["id"])["messages"][0]["text"], "Keep history")
            self.assertEqual(next(path.parent.glob("sessions.json.corrupt-*")).read_bytes(), b"broken")
            self.assertEqual(json.loads(path.read_bytes()), json.loads(healthy))

    def test_save_retains_last_valid_version(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "sessions.json"
            store = ProjectStorage(path)
            initial = path.read_bytes()
            store.set_active_project_folder(root)
            self.assertIsInstance(json.loads(path.with_suffix(".json.bak").read_bytes())["projects"], dict)
            self.assertNotEqual(path.read_bytes(), initial)


class ApiBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_cache_cannot_escape_root_but_valid_images_still_work(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            base = Path(root)
            cache = base / "cache" / "uploads"
            cache.mkdir(parents=True)
            (base / "sentinel.png").write_bytes(png())
            (cache / "valid.png").write_bytes(png())
            stack.enter_context(patch.object(server, "UPLOADS_DIR", cache))
            stack.enter_context(patch.object(server, "SCREENSHOTS_DIR", cache))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8765") as client:
                for route in ("uploads", "screenshots"):
                    for name in ("..\\..\\sentinel.png", str(base / "sentinel.png"), "..\\sentinel.png", "C:\\Windows\\win.ini"):
                        result = await client.get(f"/cache/{route}/" + quote(name, safe=""))
                        self.assertEqual(result.status_code, 404)
                    result = await client.get(f"/cache/{route}/valid.png")
                    self.assertEqual(result.status_code, 200)
                    self.assertEqual(result.content, png())

    async def test_untrusted_host_is_rejected_without_origin(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://untrusted.example") as client:
            self.assertEqual((await client.get("/")).status_code, 400)

    async def test_body_limit_covers_content_length_and_chunked_uploads(self):
        app = FastAPI()
        app.add_middleware(BodyLimitMiddleware, max_bytes=10)
        @app.post("/")
        async def body(request: Request): return {"size": len(await request.body())}
        async def chunks():
            yield b"123456"
            yield b"123456"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            self.assertEqual((await client.post("/", content=b"12345678901")).status_code, 413)
            self.assertEqual((await client.post("/", content=chunks())).status_code, 413)
            self.assertEqual((await client.post("/", content=b"123")).json(), {"size": 3})

    def test_image_validation_uses_actual_bytes_and_pixel_limit(self):
        self.assertEqual(server.decode_uploaded_image(png(), "fake.jpg", "image/jpeg")[1], "image/png")
        with self.assertRaises(server.HTTPException) as error:
            validate_image(b"not an image")
        self.assertEqual(error.exception.status_code, 400)
        with patch.object(api_safety, "MAX_IMAGE_PIXELS", 1), self.assertRaises(server.HTTPException) as error:
            validate_image(png())
        self.assertEqual(error.exception.status_code, 413)

    async def test_provider_database_untouched_without_explicit_opt_in(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"APPDATA": root, "SIGER_MANAGE_ROUTER_CONFIG": "false"}):
            path = Path(root) / "9router" / "db" / "data.sqlite"
            path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("CREATE TABLE combos (id TEXT, name TEXT, models TEXT)")
                conn.execute("INSERT INTO combos VALUES ('1', 'auto', '[\"paid-demo\"]')")
                conn.commit()
            before = path.read_bytes()
            with patch.object(server, "get_ninerouter_config", return_value={"base_url": "http://127.0.0.1:20128/v1", "auto_start": False}), patch.object(server, "is_tcp_port_open", return_value=False):
                self.assertFalse(await server.ensure_ninerouter_running_async())
            self.assertEqual(path.read_bytes(), before)

    async def test_opt_in_only_changes_siger_owned_combo(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"APPDATA": root}):
            path = Path(root) / "9router" / "db" / "data.sqlite"
            path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("CREATE TABLE combos (id TEXT, name TEXT, models TEXT, updatedAt TEXT)")
                for name in ("auto", "SIGER_CAD", "deepseek(buy)"):
                    conn.execute("INSERT INTO combos VALUES (?, ?, ?, '')", (name, name, '["ds/paid-demo", "SIGER_CAD", "gemini-demo"]'))
                conn.commit()
            server.sanitize_ninerouter_combos_sync()
            with closing(sqlite3.connect(path)) as conn:
                rows = dict(conn.execute("SELECT name, models FROM combos"))
            self.assertEqual(json.loads(rows["auto"]), ["ds/paid-demo", "SIGER_CAD", "gemini-demo"])
            self.assertEqual(rows["auto"], rows["deepseek(buy)"])
            self.assertEqual(json.loads(rows["SIGER_CAD"]), ["gemini-demo"])

    async def test_upload_count_is_enforced_by_api(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            store = ProjectStorage(Path(root) / "sessions.json")
            store.set_active_project_folder(root)
            chat = store.create_chat(root)
            stack.enter_context(patch.object(server, "storage", store))
            stack.enter_context(patch.object(server.state, "is_busy", False))
            stack.enter_context(patch.object(server.state, "is_connected", True))
            stack.enter_context(patch.object(server.state, "session", object()))
            stack.enter_context(patch.object(server, "execute_cad_turn", side_effect=AssertionError("Unexpected CAD")))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8765") as client:
                response = await client.post("/api/chat/stream", data={"chat_id": chat["id"], "message": "Buat model"},
                    files=[("images", (f"image{i}.png", png(), "image/png")) for i in range(7)])
            self.assertEqual(response.status_code, 413)
            self.assertFalse(server.state.is_busy)


class SaveBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def run_turn(self, folder, calls, *, session=None, prompt="Buat bracket 10 mm", tools=None):
        session = session or FakeSession()
        replies = iter([calls])
        async def complete(**kwargs): return response_with_calls(*next(replies, [])), "offline", 0
        with patch.object(agent, "generate_with_tier_fallback", complete):
            events = [e async for e in agent.execute_cad_turn(client=[], session=session, gemini_tools=[],
                mcp_tools=tools or [make_tool(n) for n in ("doc_new", "feature_extrude", "doc_rebuild", "doc_list", "doc_save", "config_list", "doc_dependencies")],
                history=[agent.types.Content(role="user", parts=[agent.types.Part.from_text(text=prompt)])],
                project_folder=folder, max_iterations=2)]
        return session, events

    async def test_readonly_requests_never_trigger_save(self):
        for tool in ("config_list", "prop_list", "model_review", "doc_dependencies", "model_cut_list"):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as root:
                session, _ = await self.run_turn(root, [function_call(tool, {})], prompt="Daftar konfigurasi",
                    tools=[make_tool(tool), make_tool("doc_list"), make_tool("doc_save")])
                self.assertFalse(any(n == "doc_save" for n, _ in session.calls))

    async def test_native_readonly_metadata_is_used_for_new_tools(self):
        with tempfile.TemporaryDirectory() as root:
            tool = make_tool("future_inspection")
            tool.annotations = SimpleNamespace(readOnlyHint=True)
            session, _ = await self.run_turn(root, [function_call(tool.name, {})], prompt="Lihat informasi",
                tools=[tool, make_tool("doc_save")])
            self.assertFalse(any(n == "doc_save" for n, _ in session.calls))

    async def test_part_collision_uses_unique_name_without_overwrite(self):
        with tempfile.TemporaryDirectory() as root:
            original = Path(root) / "Bracket.SLDPRT"
            original.write_bytes(b"KEEP")
            session, events = await self.run_turn(root, [function_call("doc_new", {"name": "Bracket"}), function_call("feature_extrude", {"depthMm": 10})])
            save = next(a for n, a in session.calls if n == "doc_save")
            self.assertIs(save["overwrite"], False)
            self.assertEqual(save["doc"], "D_TEST")
            self.assertEqual(Path(save["path"]).name, "Bracket_2.SLDPRT")
            self.assertEqual(original.read_bytes(), b"KEEP")
            self.assertIsNotNone(events[-1]["data"]["saved_part"])

    async def test_failed_part_save_is_not_completed(self):
        with tempfile.TemporaryDirectory() as root:
            session, events = await self.run_turn(root, [function_call("doc_new", {"name": "Bracket"}), function_call("feature_extrude", {})], session=FakeSession(fail_on="doc_save"))
            self.assertEqual(events[-1]["data"]["status"], "error")
            self.assertIsNone(events[-1]["data"]["saved_part"])
            self.assertIs(events[-1]["data"]["save_verified"], False)
            self.assertIn("belum tersimpan", events[-1]["data"]["text"])

    async def test_claimed_success_without_a_file_is_not_verified(self):
        class MissingFileSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                if name == "doc_save":
                    self.calls.append((name, arguments))
                    return SimpleNamespace(is_error=False, content=[SimpleNamespace(type="text", text=json.dumps({"savedTo": arguments["path"]}))])
                return await super().call_tool(name, arguments)
        with tempfile.TemporaryDirectory() as root:
            _, events = await self.run_turn(root, [function_call("doc_new", {"name": "Bracket"}), function_call("feature_extrude", {})], session=MissingFileSession())
            self.assertEqual(events[-1]["data"]["status"], "error")
            self.assertIsNone(events[-1]["data"]["saved_part"])
