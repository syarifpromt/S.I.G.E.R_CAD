import base64
import binascii
import json
import asyncio
import atexit
import ctypes
import importlib
import logging
import mimetypes
import os
import shutil
import signal
import socket
import sqlite3
import string
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
import anyio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from api_safety import (BodyLimitMiddleware, cache_file, validate_image, MAX_IMAGES, MAX_IMAGE_BYTES)
from google import genai
from google.genai import types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from sse_starlette.sse import EventSourceResponse

from orchestrator import (
    BASE_DIR,
    DEFAULT_GENAI_HTTP_OPTIONS,
    MCP_SERVER_PATH,
    NARAROUTER_SUGGESTED_MODELS,
    NINEROUTER_SUGGESTED_MODELS,
    READ_ONLY_TOOL_NAMES,
    SCREENSHOTS_DIR,
    build_compact_chat_memo,
    build_gemini_tools,
    create_genai_client_pool,
    execute_cad_turn,
    filter_part_modeling_tools,
    get_deepseek_config,
    get_mecutin_config,
    get_nararouter_config,
    get_ninerouter_config,
    get_openrouter_config,
    get_sandbase_config,
    get_quota_summary,
    normalize_provider,
    normalize_thinking_level,
    normalize_tier,
    parse_gemini_api_keys,
    parse_ninerouter_api_keys,
    redact_api_keys,
    resolve_available_models_async,
)
from storage import UPLOADS_DIR, storage
from host_session import get_solidworks_session_id
from clarification_answers import pending_questions, collect_answers, merge_answers, recover_answers, answers_context, clarification_complete, question_key
from completion_feedback import build_completion_feedback
from assembly_workflow import (ASSEMBLY_MODES, ASSEMBLY_FOLLOWUPS, assembly_followup_choice,
                               assembly_phase_issue, base_assembly_task_title, unique_saved_components)
from siger_v5 import execute_v5_cad_turn, should_route_to_v5

load_dotenv(dotenv_path=BASE_DIR / ".env")

APP_VERSION = "5.8.0"
API_CAPABILITIES = {"clarification_choices": 1, "automatic_clarification_choices": 1,
                    "technical_drawing_compiler": 3, "drawing_datum_audit": 1}
_DEFAULT_EXECUTE_CAD_TURN = execute_cad_turn
_DEFAULT_EXECUTE_V5_CAD_TURN = execute_v5_cad_turn
_V5_MODULE_ORDER = (
    "profile_geometry",
    "siger_v5.dsl_schema",
    "siger_v5.curved_link",
    "siger_v5.ribbed_bracket",
    "siger_v5.tapered_bracket",
    "siger_v5.section_raster",
    "siger_v5.datum_audit",
    "siger_v5.clarification_choices",
    "siger_v5.parametric_macros",
    "siger_v5.compiler",
    "siger_v5.drawing_normalizer",
    "siger_v5.recovery",
    "siger_v5.executor",
    "siger_v5.cadtest_verifier",
    "siger_v5.surgical_patcher",
    "siger_v5.visual_critic",
    "siger_v5.blueprint_reader",
    "siger_v5.pipeline",
    "siger_v5",
)
_LAST_V5_MTIME: float = max((p.stat().st_mtime for p in (BASE_DIR/'siger_v5').glob('*.py')),default=0.0)


def _maybe_reload_v5_modules() -> tuple[Any, Any]:
    """Hot-reload siger_v5 submodules when files on disk change (skipped when mocked in tests)."""
    global _LAST_V5_MTIME, execute_v5_cad_turn, should_route_to_v5, _DEFAULT_EXECUTE_V5_CAD_TURN
    if execute_v5_cad_turn is not _DEFAULT_EXECUTE_V5_CAD_TURN:
        return should_route_to_v5, execute_v5_cad_turn
    v5_dir = BASE_DIR / "siger_v5"
    try:
        mtimes = [p.stat().st_mtime for p in v5_dir.glob("*.py")]
        pg = BASE_DIR / "profile_geometry.py"
        if pg.is_file():
            mtimes.append(pg.stat().st_mtime)
        newest = max(mtimes) if mtimes else 0.0
    except OSError:
        return should_route_to_v5, execute_v5_cad_turn
    if _LAST_V5_MTIME == 0.0:
        _LAST_V5_MTIME = newest
        return should_route_to_v5, execute_v5_cad_turn
    if newest > _LAST_V5_MTIME:
        for mod_name in _V5_MODULE_ORDER:
            mod = sys.modules.get(mod_name)
            if mod is not None:
                importlib.reload(mod)
        import siger_v5 as _v5_pkg
        execute_v5_cad_turn = _v5_pkg.execute_v5_cad_turn
        should_route_to_v5 = _v5_pkg.should_route_to_v5
        _DEFAULT_EXECUTE_V5_CAD_TURN = execute_v5_cad_turn
        _LAST_V5_MTIME = newest
        print(f"[HOT-RELOAD] Modul siger_v5 diperbarui otomatis (mtime={newest:.0f}).", flush=True)
    return should_route_to_v5, execute_v5_cad_turn

IMAGE_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
IMAGE_SUFFIX_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/heif": ".heif",
}
RETRY_MESSAGE = "Coba lagi dari progres terakhir. Lanjutkan tanpa mengulang tahap yang sudah berhasil."


def _is_mutating_cad_tool(tool_name: str) -> bool:
    if tool_name in READ_ONLY_TOOL_NAMES:
        return False
    return (
        tool_name in {
            "doc_new",
            "doc_open",
            "doc_save",
            "doc_rebuild",
            "doc_cleanup",
            "cad_batch_execute",
            "batch_execute_atomic",
            "ref_plane",
            "ref_axis",
            "feature_delete",
            "material_set",
            "appearance_set",
            "material_add",
        }
        or tool_name.startswith(("sketch_", "feature_", "asm_"))
    )


def _build_retry_context(
    messages: list[dict[str, Any]],
    failed_message_id: str,
    *,
    assembly_mode: str | None = None,
    component_analysis: dict[str, Any] | None = None,
    assembly_progress: dict[str, Any] | None = None,
    assembly_followup: str | None = None,
) -> tuple[str, list[dict[str, str]], dict[str, Any], bool]:
    failed_index = next(
        (
            index
            for index, message in enumerate(messages)
            if message.get("id") == failed_message_id
        ),
        None,
    )
    if failed_index is None:
        raise HTTPException(status_code=404, detail="Pesan gagal untuk dicoba ulang tidak ditemukan.")

    failed_message = messages[failed_index]
    if failed_message.get("role") != "assistant":
        raise HTTPException(status_code=422, detail="Retry hanya tersedia untuk balasan assistant.")
    if failed_index != len(messages) - 1:
        raise HTTPException(
            status_code=409,
            detail="Retry hanya tersedia untuk kegagalan terakhir di chat ini.",
        )

    events = failed_message.get("tool_events", [])
    if not isinstance(events, list):
        events = []
    summary = next(
        (
            event.get("data", {})
            for event in reversed(events)
            if isinstance(event, dict) and (event.get("event") or event.get("type")) == "turn_summary"
        ),
        {},
    )
    if not isinstance(summary, dict):
        summary = {}
    was_stopped = summary.get("status") == "stopped"
    has_failure = (
        summary.get("status") in ("error", "partial")
        or bool(summary.get("hit_iteration_limit"))
        or any(
            isinstance(event, dict)
            and (event.get("event") or event.get("type")) in ("error", "autosave_error")
            for event in events
        )
    )
    if was_stopped or not has_failure:
        raise HTTPException(
            status_code=422,
            detail="Balasan ini tidak berstatus gagal atau belum tuntas.",
        )

    preceding_users = [
        message
        for message in messages[:failed_index]
        if isinstance(message, dict) and message.get("role") == "user"
    ]
    if not preceding_users:
        raise HTTPException(status_code=422, detail="Instruksi desain asal tidak ditemukan.")
    source_message = next(
        (message for message in reversed(preceding_users) if message.get("images")),
        next((message for message in reversed(preceding_users)
              if not str(message.get("text", "")).startswith("[Konfirmasi Desain]")
              and str(message.get("text", "")).strip() != RETRY_MESSAGE), preceding_users[0]),
    )

    plan_event = next(
        (
            event
            for event in reversed(events)
            if isinstance(event, dict) and (event.get("event") or event.get("type")) == "plan_update"
        ),
        None,
    )
    plan_data = plan_event.get("data", {}) if plan_event else {}
    raw_tasks = plan_data.get("tasks", []) if isinstance(plan_data, dict) else []
    resume_tasks: list[dict[str, str]] = []
    if isinstance(raw_tasks, list):
        first_unfinished = True
        for task in raw_tasks:
            if not isinstance(task, dict):
                continue
            task_id = str(task.get("id") or "").strip()
            title = str(task.get("title") or "").strip()
            status = task.get("status")
            if task_id and title and status in ("pending", "in_progress", "done", "error"):
                if status == "done":
                    normalized_status = "done"
                elif first_unfinished:
                    normalized_status = "in_progress"
                    first_unfinished = False
                else:
                    normalized_status = "pending"
                resume_tasks.append(
                    {"id": task_id, "title": title, "status": normalized_status}
                )

    if resume_tasks and all(task["status"] == "done" for task in resume_tasks):
        # A failed final audit must reopen verification, not duplicate completed parts.
        resume_tasks[-1]["status"] = "in_progress"

    saved_parts = (assembly_progress or {}).get("parts", [])
    if assembly_mode == "assembly" and not assembly_followup:
        for task in resume_tasks:
            task["title"] = base_assembly_task_title(task["title"]) or task["title"]
        expected_types = len((component_analysis or {}).get("components", []))
        saved_count = len(unique_saved_components(saved_parts))
        if saved_count < expected_types:
            last_part_stage = next((i for i in range(len(resume_tasks) - 2, -1, -1)
                                    if resume_tasks[i]["status"] == "done"), None)
            if last_part_stage is not None:
                resume_tasks[last_part_stage]["status"] = "in_progress"
                for task in resume_tasks[last_part_stage + 1:]:
                    if task["status"] != "done":
                        task["status"] = "pending"

    tool_starts = {
        event.get("data", {}).get("step"): event.get("data", {}).get("tool", "")
        for event in events
        if isinstance(event, dict) and (event.get("event") or event.get("type")) == "tool_start"
        and isinstance(event.get("data"), dict)
    }
    successful_tools: list[str] = []
    failed_tools: list[str] = []
    for event in events:
        if not isinstance(event, dict) or (event.get("event") or event.get("type")) != "tool_end":
            continue
        data = event.get("data", {})
        if not isinstance(data, dict):
            continue
        tool_name = str(data.get("tool") or tool_starts.get(data.get("step")) or "").strip()
        if not tool_name:
            continue
        entry = f"{tool_name}: {str(data.get('result') or '').strip()[:300]}"
        (failed_tools if data.get("is_error") else successful_tools).append(entry)

    successful_mutations = [
        item for item in successful_tools
        if _is_mutating_cad_tool(item.split(":", 1)[0])
    ]
    preserve_existing = bool(successful_mutations or (assembly_mode == "assembly" and saved_parts))
    lines = [
        "RETRY PEMODELAN CAD: giliran sebelumnya gagal atau berhenti sebelum tuntas.",
        f"Instruksi desain asal: {str(source_message.get('text') or '(tidak ada teks)')[:1500]}",
        "Periksa dokumen SOLIDWORKS aktif dan feature tree sebelum mengambil tindakan.",
    ]
    if resume_tasks:
        lines.append("Progres plan terakhir (pertahankan tahap done):")
        lines.extend(
            f"- {task['title']}: {task['status']}"
            for task in resume_tasks
        )
    if successful_tools:
        lines.append("Tool yang berhasil sebelumnya (jangan ulangi tanpa alasan hasil inspeksi):")
        lines.extend(f"- {item}" for item in successful_tools[-20:])
    if failed_tools:
        lines.append("Tool yang gagal:")
        lines.extend(f"- {item}" for item in failed_tools[-10:])
    if preserve_existing and assembly_mode == "assembly":
        lines.extend([
            "RETRY ASSEMBLY: pertahankan seluruh part tersimpan; doc_new BOLEH untuk komponen yang belum ada "
            "dan dokumen assembly yang belum dibuat. Jangan membuat ulang part yang berhasil.",
            "BOM/exploded view pada error atau plan lama bukan prasyarat assembly biasa.",
        ])
        if component_analysis and not assembly_followup:
            lines.append(assembly_phase_issue(component_analysis, saved_parts))
        if saved_parts:
            lines.append("Manifest part tersimpan (cocokkan dengan analisis): " + json.dumps(saved_parts, ensure_ascii=False))
    elif preserve_existing:
        lines.extend(
            [
                "Ada perubahan CAD yang berhasil. WAJIB lanjutkan dari model/dokumen yang sudah ada; "
                "jangan panggil doc_new atau membuat ulang fitur yang sukses.",
                "Inspeksi dokumen aktif dan feature tree dahulu. Jika dokumen/model yang sama tidak dapat "
                "ditemukan atau dipulihkan, berhenti dan minta arahan pengguna—jangan diam-diam mulai dari nol.",
            ]
        )
    else:
        lines.append(
            "Belum ada operasi perubahan CAD yang berhasil pada percobaan ini. Tidak ada geometri parsial "
            "yang perlu dipertahankan; setelah inspeksi dokumen aktif, pemodelan baru boleh dimulai bila perlu."
        )

    return "\n".join(lines), resume_tasks, source_message, preserve_existing


def resolve_image_mime_type(filename: str, content_type: str | None = None) -> str:
    supplied_type = (content_type or "").split(";", 1)[0].strip().lower()
    if supplied_type in IMAGE_SUFFIX_BY_MIME:
        return supplied_type
    suffix_type = IMAGE_MIME_BY_SUFFIX.get(Path(filename).suffix.lower())
    return suffix_type or (supplied_type if supplied_type.startswith("image/") else "image/png")


def decode_uploaded_image(
    payload: bytes,
    filename: str,
    content_type: str | None = None,
) -> tuple[bytes, str]:
    candidate = payload.lstrip()
    mime_type = resolve_image_mime_type(filename, content_type)
    if not candidate.lower().startswith(b"data:image/"):
        return payload, validate_image(payload)

    header, separator, encoded_payload = candidate.partition(b",")
    if not separator or b";base64" not in header.lower():
        raise HTTPException(status_code=400, detail="Data URL gambar harus berformat base64.")
    declared_mime = header[5:].split(b";", 1)[0].decode("ascii", errors="replace")
    if not declared_mime.lower().startswith("image/"):
        raise HTTPException(status_code=400, detail="Data URL harus berisi tipe gambar.")
    try:
        image_bytes = base64.b64decode(b"".join(encoded_payload.split()), validate=True)
    except (binascii.Error, ValueError) as decode_error:
        raise HTTPException(status_code=400, detail="Payload base64 gambar tidak valid.") from decode_error
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Payload gambar kosong.")
    return image_bytes, validate_image(image_bytes)


LOCAL_SHUTDOWN_HOSTS = {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"}
_SAFE_LOG_LOCK = threading.Lock()


class TurnEventSourceResponse(EventSourceResponse):
    """Release the turn even if the connection fails before the iterator starts."""

    def __init__(self, *args, turn_cancel, on_close, **kwargs):
        super().__init__(*args, **kwargs)
        self.turn_cancel = turn_cancel
        self.on_close = on_close

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.turn_cancel.set()
            try:
                with anyio.CancelScope(shield=True):
                    await self.body_iterator.aclose()
            finally:
                self.on_close()


def get_backend_log_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    base_dir = Path(local_app_data) if local_app_data else Path(tempfile.gettempdir())
    return base_dir / "SIGERCAD" / "backend.log"


def _append_backend_log_fallback(text: str) -> None:
    if not text:
        return
    try:
        log_path = get_backend_log_path()
        with _SAFE_LOG_LOCK:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(text)
    except Exception:
        pass


class _SafeStreamWrapper:
    """Wraps stdout/stderr so detached or broken parent pipes fall back to backend.log without raising."""

    def __init__(self, stream: Any, name: str = "stdout"):
        self._stream = stream
        self._name = name
        self._pipe_broken = stream is None
        self._lock = threading.Lock()

    @property
    def encoding(self) -> str:
        enc = getattr(self._stream, "encoding", None)
        return enc or "utf-8"

    @property
    def errors(self) -> str:
        err = getattr(self._stream, "errors", None)
        return err or "replace"

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        if self._pipe_broken or self._stream is None:
            return False
        try:
            return bool(self._stream.isatty())
        except Exception:
            return False

    def write(self, data: str) -> int:
        text = str(data) if data is not None else ""
        if not text:
            return 0

        wrote_to_stream = False
        if self._stream is not None and not self._pipe_broken:
            try:
                with self._lock:
                    self._stream.write(text)
                wrote_to_stream = True
            except (BrokenPipeError, OSError, ValueError):
                self._pipe_broken = True

        if not wrote_to_stream:
            _append_backend_log_fallback(text)

        return len(text)

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def flush(self) -> None:
        if self._stream is None or self._pipe_broken:
            return
        try:
            with self._lock:
                self._stream.flush()
        except (BrokenPipeError, OSError, ValueError):
            self._pipe_broken = True

    def __getattr__(self, item: str) -> Any:
        return getattr(self._stream, item)


def install_safe_stdio() -> None:
    """Install pipe-resilient stdout/stderr wrappers once and disable logging handler exceptions."""
    logging.raiseExceptions = False
    if not isinstance(sys.stdout, _SafeStreamWrapper):
        sys.stdout = _SafeStreamWrapper(sys.stdout, name="stdout")
    if not isinstance(sys.stderr, _SafeStreamWrapper):
        sys.stderr = _SafeStreamWrapper(sys.stderr, name="stderr")


# Global Server State
class AppState:
    def __init__(self):
        self.mcp_client_cm = None
        self.mcp_session_cm = None
        self._mcp_owner_task: asyncio.Task | None = None
        self._mcp_owner_stop: asyncio.Event | None = None
        self._mcp_connect_lock = asyncio.Lock()
        self.session: ClientSession | None = None
        self.genai_clients: list[genai.Client] = []
        self.gemini_tools: list[types.Tool] = []
        self.mcp_tools: list[Any] = []
        self.folder_picker_open = False
        self.tool_count: int = 0
        self.is_connected: bool = False
        self.active_turn_cancel: asyncio.Event | None = None
        self.is_busy: bool = False
        self.uvicorn_server: Any = None
        self.shutdown_requested: bool = False
        self._shutdown_task: asyncio.Task | None = None
        self.ninerouter_process: subprocess.Popen | None = None
        self.ninerouter_started_by_us: bool = False
        self.cached_ninerouter_models: list[str] = []


state = AppState()


def parse_ninerouter_endpoint(base_url: str | None = None) -> tuple[bool, str, int, str]:
    """Ekstrak (is_local, connect_host, port, dashboard_url) dari NINEROUTER_BASE_URL."""
    raw = (base_url or get_ninerouter_config()["base_url"] or "").strip()
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urlparse(raw)
    scheme = parsed.scheme or "http"
    host = (parsed.hostname or "127.0.0.1").strip()
    port = parsed.port or (443 if scheme == "https" else 20128)
    is_local = host.lower() in {"127.0.0.1", "localhost", "0.0.0.0", "::1"}
    connect_host = "127.0.0.1" if host == "0.0.0.0" else host
    dashboard_url = f"{scheme}://{connect_host}:{port}/dashboard"
    return is_local, connect_host, int(port), dashboard_url


def is_tcp_port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    """Cek cepat apakah port TCP lokal sudah menerima koneksi."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def find_ninerouter_command() -> list[str] | None:
    """Cari executable CLI 9router yang terpasang di sistem."""
    custom_bin = (os.getenv("NINEROUTER_BIN") or "").strip()
    candidates = [custom_bin] if custom_bin else []
    for name in ("9router.cmd", "9router", "9router.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    for exe in candidates:
        if not exe:
            continue
        if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
            comspec = os.environ.get("COMSPEC", "cmd.exe")
            return [comspec, "/c", exe]
        return [exe]
    return None


def sanitize_ninerouter_combos_sync() -> None:
    """Opt-in maintenance of SIGER_CAD only; never change shared auto/paid combos."""
    app_data = os.getenv("APPDATA")
    if not app_data:
        return
    db_path = Path(app_data) / "9router" / "db" / "data.sqlite"
    if not db_path.is_file():
        return
    conn = None
    try:
        conn = sqlite3.connect(str(db_path))
        c = conn.cursor()
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

        # 1. Bersihkan combo auto / SIGER_CAD dari self-reference & model berbayar
        rows = c.execute(
            "SELECT id, name, models FROM combos WHERE LOWER(name) = 'siger_cad'"
        ).fetchall()
        for cid, name, raw_models in rows:
            models = json.loads(raw_models)
            cleaned = [
                m for m in models
                if str(m).strip().lower() not in ("siger_cad", "auto")
                and not str(m).strip().lower().startswith("ds/")
                and str(m).strip().lower() not in (
                    "deepseek(buy)",
                    "deepseek-buy",
                    "deepseek-chat",
                    "deepseek-reasoner",
                    "deepseek-v4-pro",
                    "deepseek-v4.1-flash-1017",
                )
            ]
            def _vision_cad_priority(model_name: str) -> int:
                m = str(model_name).strip().lower()
                if any(tok in m for tok in ("claude-sonnet", "claude-opus", "claude")):
                    return 0
                if any(tok in m for tok in ("gemini-4", "gemini-3.8", "gemini-3.7", "gemini")):
                    return 1
                if any(tok in m for tok in ("gpt-6", "gpt-5", "gpt-4o", "gpt-")):
                    return 2
                if any(tok in m for tok in ("qwen", "kimi")):
                    return 3
                if "deepseek" in m:
                    return 5
                return 4

            cleaned = sorted(cleaned, key=_vision_cad_priority)
            if cleaned != models:
                c.execute("UPDATE combos SET models = ?, updatedAt = ? WHERE id = ?", (json.dumps(cleaned), now_iso, cid))
                conn.commit()
                print(f"[INFO] Combo {name} di 9Router disanitasi: {len(cleaned)} model non-paid aktif.")

    except Exception as e:
        print(f"[WARN] Sanitasi combo 9router dilewati: {e}")
    finally:
        if conn is not None:
            conn.close()


async def ensure_ninerouter_running_async(wait_ready_seconds: float = 2.5) -> bool:
    """Pastikan 9Router lokal berjalan saat startup/turn jika auto-start aktif."""
    # Changing a shared provider database requires a separate explicit opt-in.
    if os.getenv("SIGER_MANAGE_ROUTER_CONFIG", "false").lower() in {"true", "1"}:
        sanitize_ninerouter_combos_sync()
    nr_cfg = get_ninerouter_config()
    is_local, host, port, dashboard_url = parse_ninerouter_endpoint(nr_cfg["base_url"])

    if is_tcp_port_open(host, port):
        return True

    if not nr_cfg["auto_start"] or not is_local:
        return False

    proc = state.ninerouter_process
    if proc is None or proc.poll() is not None:
        cmd = find_ninerouter_command()
        if not cmd:
            print("[WARN] 9router CLI tidak ditemukan di PATH; lewati auto-start.")
            return False

        full_cmd = [
            *cmd,
            "--no-browser",
            "--skip-update",
            "--log",
            "--host",
            host,
            "--port",
            str(port),
        ]
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            popen_kwargs["start_new_session"] = True

        try:
            state.ninerouter_process = subprocess.Popen(full_cmd, **popen_kwargs)
            state.ninerouter_started_by_us = True
            print(
                f"[INFO] Menyalakan 9Router lokal (PID {state.ninerouter_process.pid}) "
                f"di http://{host}:{port} ..."
            )
        except Exception as spawn_err:
            state.ninerouter_process = None
            state.ninerouter_started_by_us = False
            print(f"[WARN] Gagal menyalakan 9Router lokal: {spawn_err}")
            return False

    deadline = time.monotonic() + max(0.0, wait_ready_seconds)
    while time.monotonic() < deadline:
        if is_tcp_port_open(host, port, timeout=0.25):
            print(f"[OK] 9Router lokal aktif (Dashboard: {dashboard_url})")
            return True
        if state.ninerouter_process is not None and state.ninerouter_process.poll() is not None:
            print(
                f"[WARN] Proses 9Router berhenti saat startup (exit={state.ninerouter_process.returncode})."
            )
            state.ninerouter_process = None
            state.ninerouter_started_by_us = False
            return False
        await asyncio.sleep(0.2)

    if state.ninerouter_process is not None and state.ninerouter_process.poll() is None:
        print(f"[INFO] 9Router masih inisialisasi di background ({dashboard_url}).")
    return is_tcp_port_open(host, port, timeout=0.25)


def _find_listening_pids_on_port(port: int) -> list[int]:
    """Cari PID proses yang sedang listen di port TCP lokal (Windows netstat)."""
    if os.name != "nt":
        return []
    try:
        res = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=3,
        )
        pids: list[int] = []
        target_suffix = f":{int(port)}"
        for line in (res.stdout or "").splitlines():
            parts = line.split()
            if len(parts) < 5:
                continue
            local_addr = parts[1]
            state_col = parts[3].upper()
            pid_str = parts[4]
            if state_col == "LISTENING" and local_addr.endswith(target_suffix):
                try:
                    pid = int(pid_str)
                    if pid > 0 and pid not in pids:
                        pids.append(pid)
                except ValueError:
                    pass
        return pids
    except Exception:
        return []


def stop_owned_ninerouter() -> None:
    """Hentikan proses 9Router jika dinyalakan oleh server.py ini."""
    proc = state.ninerouter_process
    started_by_us = state.ninerouter_started_by_us
    state.ninerouter_process = None
    state.ninerouter_started_by_us = False
    if not started_by_us:
        return

    if proc is not None:
        try:
            if proc.poll() is None:
                print(f"[INFO] Menghentikan 9Router lokal (PID {proc.pid})...")
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        timeout=3,
                    )
                else:
                    proc.terminate()
                    proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    # Fallback jika 9Router sempat memisahkan child process node.exe di port lokal
    try:
        nr_cfg = get_ninerouter_config()
        is_local, host, port, _ = parse_ninerouter_endpoint(nr_cfg["base_url"])
        if is_local and is_tcp_port_open(host, port, timeout=0.2):
            for pid in _find_listening_pids_on_port(port):
                print(f"[INFO] Menghentikan sisa proses 9Router di port {port} (PID {pid})...")
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=3,
                )
    except Exception:
        pass


atexit.register(stop_owned_ninerouter)


def _fetch_ninerouter_models_sync(base_url: str, api_key: str | None, timeout: float) -> list[str]:
    models_url = f"{base_url.rstrip('/')}/models"
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(models_url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        # Some local 9Router installs return 500 for authenticated read-only
        # catalog requests because their database cannot be updated. The model
        # catalog is public on /v1/models, so retry this read-only GET without
        # auth; completion requests continue to use the configured API key.
        if not (
            api_key
            and exc.code == 500
            and "readonly database" in error_body.lower()
        ):
            raise
        public_req = urllib.request.Request(
            models_url,
            headers={"Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(public_req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    payload = json.loads(raw)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    model_ids: list[str] = []
    for item in data:
        if isinstance(item, dict):
            mid = str(item.get("id") or "").strip()
            if mid and mid not in model_ids:
                model_ids.append(mid)
    return model_ids


async def fetch_ninerouter_models_async(timeout: float = 3.5) -> list[str]:
    """Ambil daftar model/combo aktif dari endpoint /v1/models 9Router."""
    nr_cfg = get_ninerouter_config()
    keys = parse_ninerouter_api_keys()
    merged: list[str] = []
    seen: set[str] = set()

    def _add(model_id: str) -> None:
        clean = (model_id or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            merged.append(clean)

    _add(nr_cfg["model"])
    for item in NINEROUTER_SUGGESTED_MODELS:
        _add(item)

    _, host, port, _ = parse_ninerouter_endpoint(nr_cfg["base_url"])
    fetched_live = False
    if is_tcp_port_open(host, port, timeout=0.35):
        try:
            live_models = await asyncio.to_thread(
                _fetch_ninerouter_models_sync,
                nr_cfg["base_url"],
                keys[0] if keys else None,
                timeout,
            )
            for item in live_models:
                _add(item)
            if live_models:
                fetched_live = True
                state.cached_ninerouter_models = list(merged)
        except Exception:
            pass
    if not fetched_live and state.cached_ninerouter_models:
        for item in state.cached_ninerouter_models:
            _add(item)
    return merged


def get_local_windows_drive_roots() -> list[str]:
    if os.name == "nt":
        get_drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
        get_drive_type.argtypes = [ctypes.c_wchar_p]
        get_drive_type.restype = ctypes.c_uint
        roots: list[str] = []
        for letter in string.ascii_uppercase:
            drive_root = f"{letter}:\\"
            if os.path.isdir(drive_root) and get_drive_type(drive_root) in (2, 3, 6):
                roots.append(drive_root)
        return roots
    return []


def build_mcp_server_env(active_project_folder: str | None = None) -> dict[str, str]:
    """Build the child environment with writable local drives and the active project."""
    env = os.environ.copy()
    roots = [
        root.strip()
        for root in env.get("SWMCP_WRITE_ROOTS", "").split(";")
        if root.strip()
    ]
    roots.extend(get_local_windows_drive_roots())

    if active_project_folder:
        roots.append(str(Path(active_project_folder).resolve()))

    unique_roots: list[str] = []
    seen_roots: set[str] = set()
    for root in roots:
        normalized = os.path.normcase(os.path.normpath(root))
        if normalized not in seen_roots:
            seen_roots.add(normalized)
            unique_roots.append(root)

    env["SWMCP_WRITE_ROOTS"] = ";".join(unique_roots)
    return env


async def try_connect_mcp(
    timeout: float = 6.0,
    active_project_folder: str | None = None,
) -> bool:
    # State polling and a submitted prompt may discover the disconnect together.
    # Only one caller may replace the owner task; the others reuse its session.
    async with state._mcp_connect_lock:
        return await _connect_mcp(timeout, active_project_folder)


async def _connect_mcp(timeout: float, active_project_folder: str | None) -> bool:
    """Mencoba menghubungkan ke MCP Server solidworks-mcp.exe di dedicated owner task agar anyio cancel scope aman."""
    if state.is_connected and state.session:
        return True

    if not MCP_SERVER_PATH.is_file():
        state.is_connected = False
        return False

    await close_mcp_connection(cancel_active_turn=False)

    ready_event = asyncio.Event()
    stop_event = asyncio.Event()
    connect_error: list[BaseException] = []

    async def _mcp_owner_runner() -> None:
        try:
            print(f"[INFO] Menghubungkan ke SolidWorks MCP Server: {MCP_SERVER_PATH}")
            server_params = StdioServerParameters(
                command=str(MCP_SERVER_PATH),
                args=[],
                env=build_mcp_server_env(active_project_folder),
            )
            async with stdio_client(server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools_resp = await session.list_tools()
                    part_tools = filter_part_modeling_tools(tools_resp.tools)

                    state.session = session
                    state.mcp_tools = part_tools
                    state.gemini_tools = build_gemini_tools(part_tools)
                    state.tool_count = len(part_tools)
                    state.is_connected = True
                    print(f"[OK] MCP terhubung: {state.tool_count} CAD tools dimuat.")
                    ready_event.set()
                    await stop_event.wait()
        except asyncio.CancelledError:
            pass
        except BaseException as exc:
            connect_error.append(exc)
        finally:
            state.session = None
            state.is_connected = False
            ready_event.set()

    owner_task = asyncio.create_task(_mcp_owner_runner())
    state._mcp_owner_task = owner_task
    state._mcp_owner_stop = stop_event
    try:
        await asyncio.wait_for(ready_event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        print(f"[WARN] Gagal menghubungkan MCP Server: timeout setelah {timeout:.0f}s")
        await close_mcp_connection(cancel_active_turn=False)
        return False

    if connect_error or not state.is_connected:
        if connect_error:
            print(f"[WARN] Gagal menghubungkan MCP Server (timeout/error): {connect_error[0]}")
        await close_mcp_connection(cancel_active_turn=False)
        return False
    return True


async def close_mcp_connection(*, cancel_active_turn: bool = True) -> None:
    """Batalkan giliran aktif dan tutup sesi/subprocess MCP secara bersih dan idempoten."""
    if cancel_active_turn and state.active_turn_cancel:
        state.active_turn_cancel.set()

    owner_task = getattr(state, "_mcp_owner_task", None)
    owner_stop = getattr(state, "_mcp_owner_stop", None)
    state._mcp_owner_task = None
    state._mcp_owner_stop = None

    session_cm = state.mcp_session_cm
    client_cm = state.mcp_client_cm
    state.mcp_session_cm = None
    state.mcp_client_cm = None
    state.session = None
    state.is_connected = False

    if owner_stop is not None:
        owner_stop.set()
    if owner_task is not None and not owner_task.done():
        try:
            await asyncio.wait_for(owner_task, timeout=3.0)
        except Exception:
            owner_task.cancel()
            try:
                await asyncio.wait_for(owner_task, timeout=1.0)
            except BaseException:
                pass

    if session_cm is not None:
        try:
            await asyncio.wait_for(session_cm.__aexit__(None, None, None), timeout=2.5)
        except Exception:
            pass
    if client_cm is not None:
        try:
            await asyncio.wait_for(client_cm.__aexit__(None, None, None), timeout=2.5)
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    install_safe_stdio()
    synchronize_solidworks_session()
    # 1. Startup: Inisialisasi pool klien Gemini (fail-fast: attempts=1, timeout=30s)
    api_keys = parse_gemini_api_keys()
    if api_keys:
        state.genai_clients = create_genai_client_pool(
            api_keys,
            http_options=DEFAULT_GENAI_HTTP_OPTIONS,
        )
        key_range = (
            f"key#1..key#{len(api_keys)}"
            if len(api_keys) > 1
            else "key#1"
        )
        print(
            f"[INFO] Gemini API key pool aktif: {len(api_keys)} key ({key_range})"
        )
        # 2. Startup: Resolusi exact model ID aktif secara non-blocking dengan timeout aman
        try:
            await resolve_available_models_async(state.genai_clients, timeout=5.0)
        except Exception as model_list_err:
            print(f"[WARN] Startup model resolution dilewati: {redact_api_keys(str(model_list_err))}")
    else:
        state.genai_clients = []
        print("[INFO] Mode 9Router aktif (Gemini API key langsung tidak diset di .env).")

    # 3. Startup: Sambungkan ke solidworks-mcp.exe secara non-blocking dengan timeout
    try:
        await try_connect_mcp(
            timeout=4.0,
            active_project_folder=storage.get_active_project_folder(),
        )
    except Exception as e:
        print(f"[WARN] Startup MCP connection attempt failed: {e}")

    # 4. Startup: Jalankan 9Router lokal otomatis jika diaktifkan & belum berjalan
    try:
        await ensure_ninerouter_running_async(wait_ready_seconds=2.5)
    except Exception as nr_err:
        print(f"[WARN] Startup 9Router attempt failed: {nr_err}")

    # Folder/chat reset follows the SOLIDWORKS lifetime above, never a backend restart.

    yield

    # Shutdown: Hentikan 9Router lokal terlebih dahulu (cepat), lalu lepas MCP session
    stop_owned_ninerouter()
    print("[INFO] Mematikan sesi MCP Server...")
    await close_mcp_connection()
    print("[OK] Sesi MCP Server ditutup.")


app = FastAPI(title="S.I.G.E.R. CAD Orchestrator", lifespan=lifespan)
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])

# The API can start CAD operations and is intentionally bound to loopback. Reject
# browser requests initiated by unrelated sites (including simple form posts,
# which CORS alone would not stop). Non-browser local clients without Origin are
# still supported.
ALLOWED_BROWSER_ORIGINS = {
    "http://127.0.0.1:8765",
    "http://localhost:8765",
}


@app.middleware("http")
async def restrict_browser_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in ALLOWED_BROWSER_ORIGINS:
        return JSONResponse(
            status_code=403,
            content={"detail": "Permintaan browser lintas-origin ditolak."},
        )
    return await call_next(request)

# Statics
UI_DIR = BASE_DIR / "ui"
ASSETS_DIR = (BASE_DIR.parent / "assets").resolve()


def pick_folder_native(initial_dir: str | None = None) -> str | None:
    """Buka Windows Folder Browser Dialog menggunakan Tkinter."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.lift()
        root.focus_force()
        folder = filedialog.askdirectory(
            parent=root,
            title="Pilih folder penyimpanan model — S.I.G.E.R. CAD",
            initialdir=initial_dir or os.getcwd(),
        )
        root.destroy()
        return folder if folder else None
    except Exception as e:
        print(f"[WARN] Folder picker tkinter gagal: {e}")
        return None


# ==================== ENDPOINTS ====================

NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}


@app.get("/")
async def get_index():
    index_file = UI_DIR / "index.html"
    if not index_file.is_file():
        raise HTTPException(status_code=404, detail="UI index.html tidak ditemukan")
    return FileResponse(index_file, headers=NO_CACHE_HEADERS)


@app.get("/styles.css")
@app.get("/ui/styles.css")
async def get_css():
    css_file = UI_DIR / "styles.css"
    return FileResponse(css_file, media_type="text/css", headers=NO_CACHE_HEADERS)


@app.get("/app.js")
@app.get("/ui/app.js")
async def get_js():
    js_file = UI_DIR / "app.js"
    return FileResponse(js_file, media_type="application/javascript", headers=NO_CACHE_HEADERS)


@app.get("/assets/logo.png")
async def get_logo():
    logo_png = ASSETS_DIR / "logo.png"
    if logo_png.is_file():
        return FileResponse(logo_png, media_type="image/png")
    logo_webp = ASSETS_DIR / "Logo.webp"
    if logo_webp.is_file():
        return FileResponse(logo_webp, media_type="image/webp")
    raise HTTPException(status_code=404, detail="Logo tidak ditemukan")


@app.get("/cache/screenshots/{filename}")
async def get_screenshot(filename: str):
    file_path = cache_file(SCREENSHOTS_DIR, filename, {".png", ".jpg", ".jpeg", ".webp", ".gif"})
    media_type = mimetypes.guess_type(file_path.name)[0] or "image/png"
    return FileResponse(file_path, media_type=media_type)


@app.get("/cache/uploads/{filename}")
async def get_upload(filename: str):
    file_path = cache_file(UPLOADS_DIR, filename, {".png", ".jpg", ".jpeg", ".webp"})
    return FileResponse(file_path)


@app.get("/api/quota")
async def get_quota():
    return JSONResponse(
        content=get_quota_summary(key_pool_size=max(1, len(state.genai_clients))),
        headers=NO_CACHE_HEADERS,
    )


@app.get("/api/capabilities")
async def get_capabilities():
    from capabilities import capability_report
    return JSONResponse(content={**capability_report(t.name for t in state.mcp_tools),
                                 "app_version": APP_VERSION, "api_capabilities": API_CAPABILITIES,
                                 "mcp_connected": state.is_connected}, headers=NO_CACHE_HEADERS)


@app.get("/api/state")
async def get_app_state():
    active_folder = storage.get_active_project_folder()
    # Jika belum terhubung, coba hubungkan sekali dengan timeout singkat
    if not state.is_connected:
        await try_connect_mcp(timeout=2.0, active_project_folder=active_folder)

    project = storage.get_or_create_project(active_folder) if active_folder else None
    sldprt_files = storage.list_project_sldprt_files(active_folder) if active_folder else []
    chats = [
        {
            **c,
            "tier": normalize_tier(c.get("tier")),
            "size_bytes": storage.get_chat_size_bytes(c),
        }
        for c in (storage.list_chats(active_folder) if active_folder else [])
    ]

    ds_cfg = get_deepseek_config()
    nr_cfg = get_nararouter_config()
    mc_cfg = get_mecutin_config()
    sb_cfg = get_sandbase_config()
    or_cfg = get_openrouter_config()
    nr9_cfg = get_ninerouter_config()
    nr9_keys = parse_ninerouter_api_keys()
    _, nr9_host, nr9_port, nr9_dashboard_url = parse_ninerouter_endpoint(nr9_cfg["base_url"])
    nr9_running = is_tcp_port_open(nr9_host, nr9_port, timeout=0.3)
    nr9_models = await fetch_ninerouter_models_async(timeout=0.5)
    return JSONResponse(
        content={
            "app_version": APP_VERSION,
            "api_capabilities": API_CAPABILITIES,
            "app_id": "siger-cad",
            "repository_root": str(BASE_DIR.parent.resolve()),
            "mcp_connected": state.is_connected,
            "tool_count": state.tool_count,
            "active_project_folder": active_folder,
            "active_project_name": project.get("name") if project else "Belum Ada Folder",
            "active_chat_id": project.get("active_chat_id") if project else None,
            "sldprt_files": sldprt_files,
            "chats": chats,
            "is_busy": state.is_busy,
            "quota": get_quota_summary(key_pool_size=max(1, len(state.genai_clients))),
            "gemini_configured": bool(parse_gemini_api_keys()),
            "deepseek_configured": ds_cfg["configured"],
            "deepseek_model": ds_cfg["model"],
            "deepseek_display_name": ds_cfg["display_name"],
            "nararouter_configured": nr_cfg["configured"],
            "nararouter_model": nr_cfg["model"],
            "nararouter_display_name": nr_cfg["display_name"],
            "nararouter_models": list(NARAROUTER_SUGGESTED_MODELS),
            "mecutin_configured": mc_cfg["configured"],
            "mecutin_model": mc_cfg["model"],
            "mecutin_display_name": mc_cfg["display_name"],
            "sandbase_configured": sb_cfg["configured"],
            "sandbase_model": sb_cfg["model"],
            "sandbase_display_name": sb_cfg["display_name"],
            "openrouter_configured": or_cfg["configured"],
            "openrouter_model": or_cfg["model"],
            "openrouter_display_name": or_cfg["display_name"],
            "ninerouter_configured": nr9_cfg["configured"],
            "ninerouter_key_count": len(nr9_keys),
            "ninerouter_model": nr9_cfg["model"],
            "ninerouter_display_name": nr9_cfg["display_name"],
            "ninerouter_base_url": nr9_cfg["base_url"],
            "ninerouter_dashboard_url": nr9_dashboard_url,
            "ninerouter_running": nr9_running,
            "ninerouter_auto_start": nr9_cfg["auto_start"],
            "ninerouter_models": nr9_models,
        },
        headers=NO_CACHE_HEADERS,
    )


@app.get("/api/ninerouter/models")
async def get_ninerouter_models():
    nr9_cfg = get_ninerouter_config()
    nr9_keys = parse_ninerouter_api_keys()
    _, nr9_host, nr9_port, nr9_dashboard_url = parse_ninerouter_endpoint(nr9_cfg["base_url"])
    running = is_tcp_port_open(nr9_host, nr9_port, timeout=0.35)
    models = await fetch_ninerouter_models_async(timeout=5.0)
    return JSONResponse(
        content={
            "running": running,
            "configured": nr9_cfg["configured"],
            "key_count": len(nr9_keys),
            "models": models,
            "dashboard_url": nr9_dashboard_url,
        },
        headers=NO_CACHE_HEADERS,
    )


@app.post("/api/ninerouter/start")
async def start_ninerouter():
    nr9_cfg = get_ninerouter_config()
    nr9_keys = parse_ninerouter_api_keys()
    _, _, _, nr9_dashboard_url = parse_ninerouter_endpoint(nr9_cfg["base_url"])
    running = await ensure_ninerouter_running_async(wait_ready_seconds=4.0)
    models = await fetch_ninerouter_models_async(timeout=2.0) if running else [nr9_cfg["model"]]
    return JSONResponse(
        content={
            "running": running,
            "configured": nr9_cfg["configured"],
            "key_count": len(nr9_keys),
            "models": models,
            "dashboard_url": nr9_dashboard_url,
        },
        headers=NO_CACHE_HEADERS,
    )


def require_project_folder() -> str:
    folder = storage.get_active_project_folder()
    if not folder or not Path(folder).is_dir():
        raise HTTPException(status_code=409, detail="Pilih folder penyimpanan model sebelum menggunakan chat.")
    return folder


def require_folder_change_idle() -> None:
    if state.is_busy or state.folder_picker_open:
        raise HTTPException(status_code=409, detail="Tunggu proses yang sedang berjalan sebelum mengganti folder.")


@app.post("/api/session/start")
async def start_project_session():
    reset = synchronize_solidworks_session()
    return {"active_project_folder": storage.get_active_project_folder(), "new_solidworks_session": reset}


def synchronize_solidworks_session() -> bool:
    current = get_solidworks_session_id()
    if not current or storage.data.get("solidworks_session_id") == current:
        return False
    # Seed legacy installations without clearing their current selection during this upgrade.
    reset = "solidworks_session_id" in storage.data
    if reset:
        require_folder_change_idle()
        storage.data["active_project_folder"] = None
    storage.data["solidworks_session_id"] = current
    storage.save()
    return reset


@app.post("/api/folder/pick")
async def pick_folder():
    require_folder_change_idle()
    state.folder_picker_open = True
    try:
        current_active = storage.get_active_project_folder()
        selected_folder = await asyncio.to_thread(pick_folder_native, current_active)
        if selected_folder:
            if not Path(selected_folder).is_dir():
                raise HTTPException(status_code=400, detail="Folder penyimpanan tidak ditemukan.")
            storage.set_active_project_folder(selected_folder)
            if not storage.list_chats(selected_folder):
                storage.create_chat(selected_folder, title="Desain CAD Baru")
        return await get_app_state()
    finally:
        state.folder_picker_open = False


@app.post("/api/folder/set")
async def set_folder(payload: dict[str, str]):
    require_folder_change_idle()
    folder_path = payload.get("folder")
    if not folder_path or not Path(folder_path).is_dir():
        raise HTTPException(status_code=400, detail="Path direktori tidak valid atau tidak ditemukan.")
    storage.set_active_project_folder(folder_path)
    chats = storage.list_chats(folder_path)
    if not chats:
        storage.create_chat(folder_path, title="Desain CAD Baru")
    return await get_app_state()


@app.post("/api/chats")
async def create_chat(payload: dict[str, Any] = {}):
    require_project_folder()
    title = payload.get("title")
    tier = normalize_tier(payload.get("tier", "medium"))
    new_chat = storage.create_chat(title=title, tier=tier)
    return {**new_chat, "size_bytes": storage.get_chat_size_bytes(new_chat)}


@app.get("/api/chats/{chat_id}")
async def get_chat_detail(chat_id: str):
    chat = storage.get_chat(chat_id)
    if not chat:
        raise HTTPException(status_code=404, detail="Sesi chat tidak ditemukan.")
    return {
        **chat,
        "tier": normalize_tier(chat.get("tier")),
        "size_bytes": storage.get_chat_size_bytes(chat),
    }


@app.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: str):
    require_folder_change_idle()
    success = storage.delete_chat(chat_id)
    if not success:
        raise HTTPException(status_code=404, detail="Sesi chat tidak ditemukan.")
    return {"success": True}


@app.post("/api/chat/stop")
async def stop_execution():
    if state.active_turn_cancel:
        state.active_turn_cancel.set()
        return {"status": "stopping"}
    return {"status": "idle"}


@app.post("/api/chat/clarification-choices")
async def clarification_choices(chat_id: str = Form(...), question_id: str = Form(...),
                                provider: str = Form("gemini"), model: str | None = Form(None)):
    """Refresh one active question from its source image; no MCP/CAD session is opened."""
    import orchestrator as legacy
    from siger_v5.clarification_choices import enrich_choices
    from siger_v5.pipeline import _extract_structured_call_from_gemini, _extract_structured_call_from_openai
    if state.is_busy:
        raise HTTPException(status_code=409, detail="Tunggu proses saat ini selesai.")
    chat = storage.get_chat(chat_id)
    if not chat:
        raise HTTPException(status_code=404, detail="Chat tidak ditemukan.")
    question = next((q for q in pending_questions(chat) if q.get("id") == question_id), None)
    if not question:
        raise HTTPException(status_code=409, detail="Pertanyaan sudah tidak aktif. Muat ulang chat.")
    source = next((m for m in reversed(chat.get("messages", [])) if m.get("role") == "user" and m.get("images")), None)
    if not source:
        raise HTTPException(status_code=422, detail="Gambar sumber pertanyaan tidak tersedia.")
    parts = [types.Part.from_text(text=str(source.get("text") or "") + "\n" + answers_context(recover_answers(chat)))]
    for url in source["images"]:
        image_path = UPLOADS_DIR / Path(url).name
        if image_path.is_file():
            parts.append(types.Part.from_bytes(data=image_path.read_bytes(), mime_type=resolve_image_mime_type(image_path.name)))
    if len(parts) < 2:
        raise HTTPException(status_code=422, detail="Berkas gambar sumber tidak tersedia.")
    state.is_busy = True
    async def on_event(*args, **kwargs):
        pass
    async def call(system, contents, spec):
        selected = normalize_provider(provider)
        if selected == "gemini":
            response, _, _ = await legacy.generate_with_tier_fallback(client=state.genai_clients, contents=contents,
                config=types.GenerateContentConfig(system_instruction=system, temperature=0.15,
                    tools=[types.Tool(function_declarations=[types.FunctionDeclaration(name=spec["name"],
                        description=spec["description"], parameters_json_schema=spec["parameters"])])],
                    tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="ANY", allowed_function_names=[spec["name"]]))),
                tier=normalize_tier(chat.get("tier")), on_event=on_event, timeout_seconds=120, iteration_number=1)
            result = _extract_structured_call_from_gemini(response, spec["name"])
        else:
            cfg = legacy.get_openai_provider_config(selected, model_override=model)
            response, _, _ = await legacy.generate_openai_completion(
                messages=legacy._convert_history_to_openai_messages(contents, system, include_images=True),
                openai_tools=[{"type": "function", "function": spec}], provider=selected,
                api_keys=cfg["api_keys"], model_id=cfg["model"], base_url=cfg["base_url"],
                display_name=cfg["display_name"], on_event=on_event, timeout_seconds=120, iteration_number=1,
                reasoning_effort="medium")
            result = _extract_structured_call_from_openai(response, spec["name"])
        if not isinstance(result, dict):
            raise ValueError("AI tidak mengembalikan pilihan jawaban.")
        return result
    try:
        # Force a fresh proposal while preserving question identity and user drafts.
        refreshed = await asyncio.wait_for(enrich_choices([{**question, "options": []}], call,
            [types.Content(role="user", parts=parts)], evidence=(chat.get("component_analysis") or {}).get("blueprint_ledger")), timeout=125)
        if not any(q.get("id") == question_id for q in pending_questions(chat)):
            raise HTTPException(status_code=409, detail="Pertanyaan sudah tidak aktif.")
        row = refreshed[0]
        for pending in chat.get("pending_design_questions", []):
            if pending.get("id") == question_id:
                pending.update(row)
        updated_event = False
        for message in reversed(chat.get("messages", [])):
            for event in reversed(message.get("tool_events", [])):
                if (event.get("event") or event.get("type")) == "clarification":
                    for saved in (event.get("data") or {}).get("questions", []):
                        if saved.get("id") == question_id:
                            saved.update(row)
                            updated_event = True
                    if updated_event:
                        break
            if updated_event:
                break
        for saved in (chat.get("design_clarification") or {}).get("questions", []):
            if saved.get("id") == question_id:
                saved.update(row)
        storage.save()
        return {"question": row}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=redact_api_keys(f"Pilihan AI belum tersedia: {exc}")) from exc
    finally:
        state.is_busy = False


@app.post("/api/chat/stream")
async def stream_chat(
    chat_id: str = Form(...),
    message: str = Form(""),
    design_answers: str | None = Form(None),
    prompt: str | None = Form(None),
    tier: str = Form("medium"),
    thinking_level: str | None = Form(None),
    provider: str = Form("gemini"),
    model: str | None = Form(None),
    retry_from_message_id: str | None = Form(None),
    assembly_mode: str | None = Form(None),
    assembly_followup: str | None = Form(None),
    images: list[UploadFile] | None = File(None),
):
    if state.is_busy:
        raise HTTPException(
            status_code=409,
            detail="Proses desain sebelumnya masih berjalan. Tunggu hingga selesai atau tekan tombol Stop terlebih dahulu.",
        )
    active_folder = require_project_folder()
    if state.folder_picker_open:
        raise HTTPException(status_code=409, detail="Selesaikan pemilihan folder terlebih dahulu.")
    # Kunci state.is_busy sebelum await agar tidak ada race condition jika dua request datang bersamaan
    state.is_busy = True
    state.active_turn_cancel = asyncio.Event()
    stream_started = False
    try:
        message = (message or "").strip() or (prompt or "").strip()
        chat, project = storage.get_chat_with_project(chat_id)
        if not chat:
            raise HTTPException(status_code=404, detail="Chat ID tidak ditemukan.")
        chat_folder = (project or {}).get("folder_path")
        if not chat_folder or os.path.normcase(str(Path(chat_folder).resolve())) != os.path.normcase(str(Path(active_folder).resolve())):
            raise HTTPException(status_code=409, detail="Folder chat ini berbeda dari folder aktif. Pilih kembali folder proyek yang sesuai.")
        if assembly_mode is None and chat.get("assembly_choice_pending"):
            typed_choice = message.casefold().strip(" .!?")
            if typed_choice in {"ya", "iya", "yes"}:
                assembly_mode = "assembly"
            elif typed_choice in {"tidak", "nggak", "enggak", "no"}:
                assembly_mode = "unified"
        if assembly_mode is not None:
            if assembly_mode not in ASSEMBLY_MODES or not chat.get("assembly_choice_pending"):
                raise HTTPException(status_code=422, detail="Pilihan assembly tidak valid atau tidak sedang diminta.")
        if assembly_followup is None and chat.get("assembly_completed"):
            assembly_followup = {"selesai": "finish", "buat bom": "bom", "buat exploded view": "exploded",
                                 "buat keduanya": "both"}.get(message.casefold().strip(" .!?"))
        if assembly_followup is not None:
            if (assembly_followup not in ASSEMBLY_FOLLOWUPS
                    or not chat.get("assembly_completed") or images or assembly_mode is not None):
                raise HTTPException(status_code=422, detail="Pilihan lanjutan belum tersedia atau tidak valid.")
        continuation = message.casefold().strip(" .!?") in {
            "lanjut", "lanjutkan", "teruskan", "continue", "coba lagi", "retry",
        }
        drawing_question_pending = (((chat.get("component_analysis") or {}).get("drawing_reading") or {}).get("status") == "needs_clarification"
                                    and not clarification_complete(chat))
        active_questions = pending_questions(chat)
        reuse_design = bool(assembly_mode or assembly_followup or retry_from_message_id or continuation or drawing_question_pending or active_questions or message.startswith("[Konfirmasi Desain]")) and not images
        try:
            incoming_answers = collect_answers(message, active_questions, design_answers) if design_answers is not None or (reuse_design and not assembly_mode and not assembly_followup) else []
        except ValueError as invalid_answer:
            raise HTTPException(status_code=422, detail=str(invalid_answer)) from invalid_answer
        component_analysis = chat.get("component_analysis") if reuse_design else None
        saved_assembly_progress = chat.get("assembly_progress") if reuse_design else None
        effective_assembly_mode = (assembly_mode or chat.get("assembly_mode")) if reuse_design else None
        if not component_analysis:
            effective_assembly_mode = None
        if effective_assembly_mode not in ASSEMBLY_MODES:
            effective_assembly_mode = None
        effective_followup = assembly_followup
        if effective_followup is None and (retry_from_message_id or continuation):
            effective_followup = chat.get("assembly_followup_action")
        if effective_followup:
            effective_assembly_mode = "assembly"
        if (reuse_design and message.startswith("[Konfirmasi Desain]") and assembly_mode is None
                and not effective_followup and not retry_from_message_id
                and ((component_analysis or {}).get("drawing_reading") or {}).get("status") == "verified"):
            # A new dimension answer/correction changes the source specification;
            # an assembly-mode confirmation alone still reuses the accepted reading.
            component_analysis = None
        prior_messages = list(chat.get("messages", []))
        design_start = chat.get("design_start_message_id")
        if reuse_design and design_start:
            start_index = next((index for index, item in enumerate(prior_messages) if item.get("id") == design_start), None)
            if start_index is not None:
                prior_messages = prior_messages[start_index:]
        retry_context: str | None = None
        resume_plan_tasks: list[dict[str, str]] = []
        retry_source_message: dict[str, Any] | None = None
        resume_existing_model = False
        retry_from_message_id = (retry_from_message_id or "").strip() or None
        if retry_from_message_id:
            (
                retry_context,
                resume_plan_tasks,
                retry_source_message,
                resume_existing_model,
            ) = _build_retry_context(
                prior_messages, retry_from_message_id, assembly_mode=effective_assembly_mode,
                component_analysis=component_analysis, assembly_progress=saved_assembly_progress,
                assembly_followup=effective_followup,
            )
            message = RETRY_MESSAGE

        if effective_followup != "finish" and (not state.is_connected or not state.session):
            # Coba sambungkan ulang sekali lagi
            active_project_folder = project.get("folder_path") if project else storage.get_active_project_folder()
            connected = await try_connect_mcp(
                timeout=4.0,
                active_project_folder=active_project_folder,
            )
            if not connected or not state.session:
                raise HTTPException(
                    status_code=503,
                    detail="MCP Server SOLIDWORKS belum terhubung. Pastikan SOLIDWORKS aktif dan server binary tersedia.",
                )

        # 1. Simpan gambar unggahan pengguna jika ada
        saved_image_urls: list[str] = []
        multimodal_parts: list[types.Part] = []

        if images:
            if len(images) > MAX_IMAGES:
                raise HTTPException(status_code=413, detail="Maksimal 6 gambar per permintaan.")
            for img in images:
                if not img.filename:
                    continue
                # Base64 data URLs have overhead; bound the raw upload as well as the decoded image.
                uploaded_bytes = await img.read(MAX_IMAGE_BYTES * 4 // 3 + 1025)
                if len(uploaded_bytes) > MAX_IMAGE_BYTES * 4 // 3 + 1024:
                    raise HTTPException(status_code=413, detail="Ukuran gambar maksimal 12 MB.")
                if not uploaded_bytes:
                    continue

                raw_bytes, mime = decode_uploaded_image(
                    uploaded_bytes,
                    img.filename,
                    img.content_type,
                )
                ext = IMAGE_SUFFIX_BY_MIME.get(
                    mime,
                    Path(img.filename).suffix.lower() or ".png",
                )
                unique_name = f"up_{int(time.time())}_{uuid.uuid4().hex[:6]}{ext}"
                file_dest = UPLOADS_DIR / unique_name
                file_dest.write_bytes(raw_bytes)
                saved_image_urls.append(f"/cache/uploads/{unique_name}")

                multimodal_parts.append(
                    types.Part.from_bytes(data=raw_bytes, mime_type=mime)
                )

        if not message:
            if multimodal_parts:
                message = "Buatkan model 3D dari gambar teknik ini."
            else:
                raise HTTPException(
                    status_code=422,
                    detail="Pesan teks atau setidaknya satu gambar harus disertakan.",
                )

        if not reuse_design:
            chat["design_answers"] = []
            chat["design_clarification"] = {"state": "reading", "questions": []}
            chat["pending_design_questions"] = []
            chat["thread_receipts"] = []
            if multimodal_parts:
                chat["v5_program"] = None
                chat["v5_checkpoints"] = {}
            chat["component_analysis"] = None
            chat["cad_engine"] = None
            chat["assembly_progress"] = {"parts": []}
            chat["assembly_mode"] = None
            chat["assembly_choice_pending"] = False
            chat["assembly_followup_pending"] = False
            chat["assembly_followup_action"] = None
            chat["assembly_completed"] = False
            storage.save()
        if assembly_followup is not None:
            chat["assembly_followup_action"] = assembly_followup
            chat["assembly_followup_pending"] = False
            storage.save()
        if assembly_mode is not None:
            chat["assembly_mode"] = assembly_mode
            chat["assembly_choice_pending"] = False
            storage.save()

        # Simpan pesan user ke data sesi
        if reuse_design:
            chat["design_answers"] = merge_answers(recover_answers(chat), incoming_answers)
            if incoming_answers or design_answers is not None:
                answered = {question_key(row["question"]) for row in chat["design_answers"]}
                chat["pending_design_questions"] = [q for q in active_questions if question_key(q["question"]) not in answered]
                if clarification_complete(chat):
                    chat.setdefault("design_clarification", {})["state"] = "resolved"
        # Old cards remain history only; no pending form can block the AI again.
        chat["pending_design_questions"] = []
        chat["assembly_choice_pending"] = False
        chat["assembly_followup_pending"] = False
        user_message = storage.add_message(
            chat_id=chat_id,
            role="user",
            text=message,
            images=saved_image_urls,
        )
        if not reuse_design and user_message and user_message.get("id"):
            chat["design_start_message_id"] = user_message["id"]
            storage.save()

        # 2. Rekonstruksi riwayat percakapan untuk LLM Gemini
        history_contents: list[types.Content] = []
        history_messages = prior_messages[-9:]
        # Assembly confirmation/retry belongs to the same drawing, even after the
        # original upload falls outside the short chat window.
        if reuse_design and not effective_followup:
            reference_message = next((item for item in reversed(prior_messages)
                                      if item.get("role") == "user" and item.get("images")), None)
            if reference_message and reference_message not in history_messages:
                history_messages.insert(0, reference_message)
        if retry_source_message:
            source_id = retry_source_message.get("id")
            if source_id and not any(item.get("id") == source_id for item in history_messages):
                history_messages.insert(0, retry_source_message)
        for msg in history_messages:
            role = "user" if msg.get("role") == "user" else "model"
            parts: list[types.Part] = []
            if msg.get("text"):
                parts.append(types.Part.from_text(text=msg["text"]))

            # Muat file gambar user dari disk jika ada
            if reuse_design and msg.get("images") and role == "user":
                for img_url in msg["images"]:
                    img_file = UPLOADS_DIR / Path(img_url).name
                    if img_file.is_file():
                        mime_type = resolve_image_mime_type(img_file.name)
                        parts.append(
                            types.Part.from_bytes(data=img_file.read_bytes(), mime_type=mime_type)
                        )

            if parts:
                history_contents.append(types.Content(role=role, parts=parts))

        # Pastikan pesan terakhir user menyertakan teks + gambar multimodal baru
        if reuse_design and chat.get("design_answers") and not effective_followup:
            history_contents.append(types.Content(role="user", parts=[types.Part.from_text(text=answers_context(chat["design_answers"]))]))
        user_turn_parts = [types.Part.from_text(text=message)] + multimodal_parts
        history_contents.append(types.Content(role="user", parts=user_turn_parts))

        normalized_tier = normalize_tier(tier)
        normalized_thinking = (
            normalize_thinking_level(thinking_level)
            if thinking_level is not None and str(thinking_level).strip()
            else None
        )
        normalized_provider = normalize_provider(provider)
        if normalized_provider == "ninerouter" and effective_followup != "finish":
            await ensure_ninerouter_running_async(wait_ready_seconds=3.5)
        if chat.get("tier") != normalized_tier:
            storage.update_chat(chat_id, tier=normalized_tier)

        # 3. Jalankan event generator dan stream via SSE
        project_folder = project.get("folder_path") if project else storage.get_active_project_folder()
        project_summary = storage.get_project_context_summary(project_folder)
        existing_chat_memo = storage.get_chat_memo(chat_id)

        stream_started = True
    finally:
        if not stream_started:
            state.is_busy = False
            state.active_turn_cancel = None

    turn_cancel = state.active_turn_cancel

    def release_turn():
        if state.active_turn_cancel is turn_cancel:
            state.is_busy = False
            state.active_turn_cancel = None

    prior_cad_exists = bool(
        reuse_design
        or any(
            ev.get("event") == "autosave"
            or (
                ev.get("event") == "tool_end"
                and not (ev.get("data") or {}).get("is_error")
                and _is_mutating_cad_tool(str((ev.get("data") or {}).get("tool") or ""))
            )
            for m in prior_messages
            if m.get("role") == "assistant"
            for ev in (m.get("tool_events") or [])
        )
    )
    prior_messages_have_cad = False if (bool(multimodal_parts) and not reuse_design) else prior_cad_exists

    prior_engine_was_v5 = bool(
        chat.get("cad_engine") == "siger_v5"
        or
        (chat.get("component_analysis") or {}).get("engine") == "siger_v5"
        or chat.get("v5_program")
        or any(
            ev.get("event") == "error" and str((ev.get("data") or {}).get("code", "")).startswith("v5_")
            for m in prior_messages if m.get("role") == "assistant"
            for ev in (m.get("tool_events") or [])
        )
        or any(
            (ev.get("data") or {}).get("engine") == "siger_v5"
            for m in prior_messages
            if m.get("role") == "assistant"
            for ev in (m.get("tool_events") or [])
            if ev.get("event") in {"component_analysis", "engine_selected"}
        )
    )
    saved_v5_program = chat.get("v5_program") if isinstance(chat.get("v5_program"), dict) else None

    async def run_turn(**kwargs):
        route_fn, exec_v5_fn = _maybe_reload_v5_modules()
        use_v5 = (
            execute_cad_turn is _DEFAULT_EXECUTE_CAD_TURN
            and route_fn(
                prompt_text=message,
                has_images=bool(kwargs.get("has_images")),
                resume_existing_model=bool(kwargs.get("resume_existing_model")),
                assembly_followup=kwargs.get("assembly_followup"),
                retry_context=kwargs.get("retry_context"),
                prior_messages_have_cad=prior_messages_have_cad,
                has_v5_program=bool(saved_v5_program and not bool(multimodal_parts)),
                prior_engine_was_v5=prior_engine_was_v5,
            )
        )
        if use_v5:
            chat["cad_engine"] = "siger_v5"
            storage.save()
            async for event in exec_v5_fn(
                client=kwargs["client"],
                session=kwargs["session"],
                history=kwargs["history"],
                project_folder=kwargs.get("project_folder"),
                project_context_summary=kwargs.get("project_context_summary"),
                tier=kwargs.get("tier", "medium"),
                provider=kwargs.get("provider", "gemini"),
                openai_model=kwargs.get("openai_model"),
                stop_event=kwargs.get("stop_event"),
                mcp_tools=kwargs.get("mcp_tools"),
                thinking_level=kwargs.get("thinking_level"),
                previous_program=(saved_v5_program if not multimodal_parts else None),
                is_retry=bool(kwargs.get("retry_context")),
                recovery_checkpoints=chat.get("v5_checkpoints") if not multimodal_parts else None,
                previous_ledger=(chat.get("component_analysis") or {}).get("blueprint_ledger") if not multimodal_parts else None,
                clarification_context=answers_context(chat["design_answers"]) if reuse_design and chat.get("design_answers") else None,
                resume_source_image=bool(prior_engine_was_v5 and not saved_v5_program and not multimodal_parts),
            ):
                yield event
            return
        async for event in execute_cad_turn(**kwargs):
            yield event

    async def event_publisher():
        nonlocal effective_assembly_mode
        turn_started_at = time.monotonic()
        accumulated_assistant_text = ""
        tool_events_record: list[dict[str, Any]] = []
        saved_part_info: dict[str, Any] | None = None
        done_sent = False
        client_disconnected = False

        try:
            if state.active_turn_cancel and state.active_turn_cancel.is_set():
                return
            async for ev in run_turn(
                client=state.genai_clients,
                session=state.session,
                gemini_tools=state.gemini_tools,
                history=history_contents,
                project_folder=project_folder,
                project_context_summary=project_summary,
                tier=normalized_tier,
                provider=normalized_provider,
                openai_model=(model or "").strip() or None,
                stop_event=state.active_turn_cancel,
                mcp_tools=state.mcp_tools,
                has_images=bool(multimodal_parts) or (reuse_design and not effective_followup and any(
                    part.inline_data and str(part.inline_data.mime_type).startswith("image/")
                    for content in history_contents if content.role == "user" for part in content.parts or []
                )),
                retry_context=retry_context,
                resume_plan_tasks=resume_plan_tasks,
                resume_existing_model=resume_existing_model or bool(effective_followup),
                chat_memo=existing_chat_memo,
                assembly_mode=effective_assembly_mode,
                component_analysis=component_analysis,
                require_component_analysis=True,
                assembly_progress=saved_assembly_progress,
                assembly_followup=effective_followup,
                thread_receipts=chat.get("thread_receipts", []) if reuse_design else [],
                clarification_resolved=bool(reuse_design and clarification_complete(chat)),
                autonomous_design=True,
                require_feature_plan=True,
                multi_pass_vision=True,
                **({"thinking_level": normalized_thinking} if normalized_thinking else {}),
            ):
                ev_type = ev.get("event")
                ev_data = ev.get("data", {})
                if (ev_type == "done" and effective_assembly_mode == "assembly"
                        and ev_data.get("assembly_saved") is False and ev_data.get("status") == "completed"):
                    ev_data["status"] = "error"
                    ev_data["saved_part"] = None
                    ev_data["text"] = "File assembly belum terverifikasi tersimpan. Pilih Coba lagi untuk melanjutkan penyimpanan."
                if (ev_type == "done" and ev_data.get("status") == "completed"
                        and effective_assembly_mode == "assembly" and effective_followup is None):
                    chat["assembly_completed"] = True
                    chat["assembly_followup_pending"] = False
                    chat["assembly_followup_action"] = None
                    storage.save()
                elif ev_type == "done" and ev_data.get("status") == "completed" and effective_followup is not None:
                    chat["assembly_followup_pending"] = False
                    chat["assembly_followup_action"] = None
                    storage.save()
                if ev_type == "engine_selected":
                    chat["cad_engine"] = ev_data.get("engine")
                    storage.save()
                if ev_type == "v5_checkpoint":
                    chat.setdefault("v5_checkpoints", {})[ev_data["component"]] = ev_data
                    storage.save()
                if ev_type == "component_analysis":
                    chat["component_analysis"] = ev_data
                    if isinstance(ev_data.get("v5_program"), dict):
                        chat["v5_program"] = ev_data["v5_program"]
                    if ev_data.get('autonomous'):
                        effective_assembly_mode = ev_data.get('assembly_mode')
                        chat['design_clarification'] = {'state': 'autonomous', 'questions': []}
                    resolved_reading = ev_data.get("drawing_reading") or {}
                    if resolved_reading.get("clarification_complete"):
                        chat.setdefault("design_clarification", {}).update(state="resolved",
                            answer_applications=resolved_reading.get("answer_applications", []),
                            answer_receipt=resolved_reading.get("answer_receipt", []))
                    if not reuse_design:
                        chat["assembly_progress"] = {"parts": []}
                        chat["assembly_mode"] = effective_assembly_mode if ev_data.get('autonomous') else None
                    chat["assembly_choice_pending"] = False
                    storage.save()
                elif ev_type == "thread_verification":
                    chat["thread_receipts"] = ev_data.get("receipts", [])
                    storage.save()
                elif ev_type == "assembly_progress":
                    chat["assembly_progress"] = ev_data
                    storage.save()
                if ev_type == "clarification":
                    chat["pending_design_questions"] = [q for q in ev_data.get("questions", [])
                        if q.get("id") not in {"assembly_mode", "assembly_followup"}]
                    if chat["pending_design_questions"]:
                        chat["design_clarification"] = {"state": "waiting_answers", "questions": chat["pending_design_questions"]}
                    storage.save()
                if ev_type == "clarification" and any(
                    q.get("id") == "assembly_mode" for q in ev_data.get("questions", [])
                ):
                    chat["assembly_choice_pending"] = True
                    storage.save()

                if ev_type in (
                    "model",
                    "plan_update",
                    "clarification",
                    "component_analysis",
                    "engine_selected",
                    "phase_timing",
                    "blueprint_diagnostic",
                    "synthesis_diagnostic",
                    "native_source_verification",
                    "visual_verification",
                    "blueprint_analysis",
                    "visual_review",
                    "thread_verification",
                    "assembly_progress",
                    "tool_start",
                    "tool_end",
                    "screenshot",
                    "autosave",
                    "autosave_error",
                    "error",
                ):
                    tool_events_record.append(ev)

                if ev_type == "assistant_message":
                    accumulated_assistant_text += ev_data.get("text", "")
                elif ev_type == "autosave":
                    saved_part_info = ev_data

                # === Terminal log for key events ===
                if ev_type == "model":
                    print(f"[STREAM] Model aktif: {ev_data.get('model')}")
                elif ev_type == "tool_start":
                    print(f"[STREAM] Tool dipanggil: {ev_data.get('tool')} (step {ev_data.get('step')})")
                elif ev_type == "autosave":
                    print(f"[STREAM] Auto-save: {ev_data.get('filename')} -> {ev_data.get('path')}")
                elif ev_type == "autosave_error":
                    print(f"[STREAM] Auto-save GAGAL: {ev_data.get('error')}")
                elif ev_type == "error":
                    print(f"[STREAM] ERROR: {ev_data.get('error')}")
                elif ev_type == "done":
                    print(f"[STREAM] Selesai. Tools called: {ev_data.get('tools_called')}, saved: {ev_data.get('saved_part')}")

                if ev_type == "done":
                    final_text = ev_data.get("text") or accumulated_assistant_text or "Sesi CAD berakhir tanpa ringkasan dari AI."
                    saved_part_info = None if (ev_data.get("assembly_saved") is False or ev_data.get("save_verified") is False) else (ev_data.get("saved_part") or saved_part_info)
                    if saved_part_info:
                        badge = f"✓ Tersimpan: {saved_part_info.get('filename', '')}"
                        if badge not in final_text:
                            final_text = f"{final_text.rstrip()}\n\n{badge}"
                    ev_data["text"] = final_text
                    ev_data["saved_part"] = saved_part_info
                    feedback = build_completion_feedback(tool_events_record, ev_data)
                    if feedback:
                        ev_data["completion_feedback"] = feedback
                    tool_events_record.append(
                        {
                            "event": "turn_summary",
                            "data": {
                                "status": ev_data.get("status", "completed"),
                                "app_version": APP_VERSION,
                                "hit_iteration_limit": bool(ev_data.get("hit_iteration_limit")),
                                "iterations": ev_data.get("iterations"),
                                "max_iterations": ev_data.get("max_iterations"),
                                "total_duration_seconds": ev_data.get("total_duration_seconds"),
                                "tools_called": ev_data.get("tools_called"),
                                "completion_feedback": feedback,
                            },
                        }
                    )
                    if storage.get_chat(chat_id):
                        try:
                            assistant_message_id = None
                            assistant_message = storage.add_message(
                                chat_id=chat_id,
                                role="assistant",
                                text=final_text,
                                tool_events=tool_events_record,
                            )
                            if assistant_message:
                                ev_data["assistant_message_id"] = assistant_message.get("id")
                            memo_text = build_compact_chat_memo(
                                previous_memo=existing_chat_memo,
                                user_prompt=message,
                                tool_events=tool_events_record,
                                saved_part=saved_part_info,
                                done_data=ev_data,
                            )
                            storage.update_chat_memo(chat_id, memo_text)
                        except Exception as save_err:
                            print(f"[STREAM] Gagal menyimpan balasan assistant: {save_err}")
                            yield {
                                "event": "error",
                                "data": json.dumps({"error": f"Gagal menyimpan balasan assistant: {save_err}"}, ensure_ascii=False),
                            }
                    else:
                        print(f"[STREAM] Chat {chat_id} sudah dihapus; penyimpanan balasan dilewati.")

                    # Include updated chat title & size in done event
                    updated_chat = storage.get_chat(chat_id)
                    if updated_chat:
                        ev_data["new_title"] = updated_chat.get("title")
                        ev_data["chat_size_bytes"] = storage.get_chat_size_bytes(updated_chat)
                    done_sent = True

                yield {
                    "event": ev_type,
                    "data": json.dumps(ev_data, ensure_ascii=False),
                }

        except (asyncio.CancelledError, GeneratorExit):
            client_disconnected = True
            if state.active_turn_cancel:
                state.active_turn_cancel.set()
            print("[STREAM] Client SSE terputus; membatalkan orkestrator.")
            raise
        except Exception as exc:
            error_message = redact_api_keys(f"Gagal memproses giliran CAD: {exc}")
            print(f"[STREAM] Exception in event_publisher: {error_message}")
            print(redact_api_keys(traceback.format_exc()))
            yield {
                "event": "error",
                "data": json.dumps({"error": error_message}, ensure_ascii=False),
            }
        finally:
            try:
                if not done_sent:
                    fallback_status = (
                        "stopped"
                        if (state.active_turn_cancel and state.active_turn_cancel.is_set()) or client_disconnected
                        else "error"
                    )
                    total_dur = round(time.monotonic() - turn_started_at, 1)
                    tool_events_record.append({
                        "event": "turn_summary",
                        "data": {
                            "status": fallback_status,
                            "app_version": APP_VERSION,
                            "hit_iteration_limit": False,
                            "total_duration_seconds": total_dur,
                            "tools_called": sum(e.get("event") == "tool_start" for e in tool_events_record),
                        },
                    })
                    final_text = accumulated_assistant_text or (
                        "Proses dihentikan. Progres yang sudah tercatat dipertahankan untuk dilanjutkan."
                        if fallback_status == "stopped"
                        else "Sesi CAD berakhir sebelum ringkasan akhir tersedia."
                    )
                    if saved_part_info:
                        badge = f"? Tersimpan: {saved_part_info.get('filename', '')}"
                        if badge not in final_text:
                            final_text = f"{final_text.rstrip()}\n\n{badge}"
                    assistant_message_id = None
                    if storage.get_chat(chat_id):
                        try:
                            assistant_message = storage.add_message(
                                chat_id=chat_id, role="assistant", text=final_text,
                                tool_events=tool_events_record,
                            )
                            if assistant_message:
                                assistant_message_id = assistant_message.get("id")
                        except Exception as save_err:
                            error = redact_api_keys(f"Gagal menyimpan balasan assistant: {save_err}")
                            print(f"[STREAM] {error}")
                            if not client_disconnected:
                                yield {"event": "error", "data": json.dumps({"error": error}, ensure_ascii=False)}
                    # A closed async generator must never yield (GeneratorExit).
                    # The history receipt above still preserves partial progress.
                    if not client_disconnected:
                        yield {
                            "event": "done",
                            "data": json.dumps({
                                "text": final_text,
                                "tools_called": sum(e.get("event") == "tool_start" for e in tool_events_record),
                                "saved_part": saved_part_info,
                                "status": fallback_status,
                                "total_duration_seconds": total_dur,
                                "assistant_message_id": assistant_message_id,
                            }, ensure_ascii=False),
                        }
            finally:
                release_turn()
                print("[STREAM] Event publisher selesai.")

    return TurnEventSourceResponse(
        event_publisher(),
        turn_cancel=turn_cancel,
        on_close=release_turn,
        ping=10,
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


def _is_localhost_request(request: Request) -> bool:
    if request.headers.get("x-forwarded-for"):
        return False
    client_host = (request.client.host if request.client else "") or ""
    normalized_host = client_host.strip().strip("[]").lower()
    return normalized_host in LOCAL_SHUTDOWN_HOSTS


async def _graceful_shutdown_worker() -> None:
    await asyncio.sleep(0.02)
    print("[INFO] Permintaan /api/shutdown diterima; menghentikan 9Router, MCP, dan uvicorn...")
    stop_owned_ninerouter()
    await close_mcp_connection()
    if state.uvicorn_server is not None:
        state.uvicorn_server.should_exit = True
    else:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except Exception:
            pass


@app.post("/api/cad/inspect")
async def inspect_active_cad_model(request: Request, payload: dict[str, Any] = {}):
    if not _is_localhost_request(request):
        raise HTTPException(status_code=403, detail="Hanya tersedia dari localhost.")
    if state.is_busy:
        raise HTTPException(status_code=409, detail="Server sedang sibuk menjalankan turn CAD.")
    if not state.is_connected or not state.session:
        await try_connect_mcp(timeout=4.0, active_project_folder=storage.get_active_project_folder())
    if not state.session:
        raise HTTPException(status_code=503, detail="MCP belum terhubung.")

    async def _call_json(tool_name: str, args: dict[str, Any]) -> tuple[Any, bool]:
        res = await state.session.call_tool(tool_name, arguments=args)
        txts = [getattr(c, "text", "") for c in (res.content or []) if getattr(c, "type", "") == "text"]
        joined = "\n".join(t for t in txts if t).strip()
        is_err = bool(getattr(res, "is_error", getattr(res, "isError", False)))
        try:
            return json.loads(joined), is_err
        except Exception:
            return {"raw": joined}, is_err

    sw_status, _ = await _call_json("sw_status", {})
    docs, _ = await _call_json("doc_list", {})
    doc_ref=payload.get('doc') or sw_status.get('targetDocument') or sw_status.get('activeDocument')
    target={'doc':doc_ref} if doc_ref else {}
    info, info_err = await _call_json("model_info", target)
    if info_err:
        raise HTTPException(status_code=502,detail={'message':'Model inspection failed.','native_result':info})
    feats, _ = await _call_json("feature_list", {**target,"includeSystem": False})
    bodies, _ = await _call_json("body_list", target)
    faces, _ = await _call_json("face_list", {**target,"limit": 500})
    check, _ = await _call_json("model_check", target)

    out_dir_raw = str(payload.get("out_dir") or "").strip()
    tag = str(payload.get("tag") or "inspect").strip()
    saved_renders: dict[str, str] = {}
    if out_dir_raw and not info_err:
        out_dir = Path(out_dir_raw).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        for v_name in ("iso", "front", "back", "top", "right", "left"):
            res = await state.session.call_tool(
                "view_screenshot",
                arguments={**target,"view": v_name, "maxSizePx": 960, "zoomToFit": True},
            )
            for blk in res.content or []:
                if getattr(blk, "type", "") == "image" and getattr(blk, "data", None):
                    vp = out_dir / f"render_{tag}_{v_name}.png"
                    vp.write_bytes(base64.b64decode(blk.data))
                    saved_renders[v_name] = str(vp)

    if bool(payload.get("close_after", False)):
        await state.session.call_tool("doc_close", arguments={"save": False})

    result = {
        "sw_status": sw_status,
        "docs": docs,
        "model_info": info,
        "bodies": bodies,
        "feature_list": feats,
        "model_check": check,
        "faces": faces,
        "renders": saved_renders,
    }
    if out_dir_raw:
        (Path(out_dir_raw).resolve() / f"brep_inspection_{tag}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return JSONResponse(content=result, headers=NO_CACHE_HEADERS)


@app.post("/api/shutdown")
async def shutdown_server(request: Request):
    if not _is_localhost_request(request):
        raise HTTPException(
            status_code=403,
            detail="Endpoint shutdown hanya menerima request dari localhost (127.0.0.1).",
        )

    state.shutdown_requested = True
    if state.active_turn_cancel:
        state.active_turn_cancel.set()

    if state._shutdown_task is None or state._shutdown_task.done():
        state._shutdown_task = asyncio.create_task(_graceful_shutdown_worker())

    return JSONResponse(
        content={"status": "shutting_down"},
        headers=NO_CACHE_HEADERS,
    )


if __name__ == "__main__":
    install_safe_stdio()
    import uvicorn

    use_colors = bool(getattr(sys.stdout, "isatty", lambda: False)())
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=8765,
        reload=False,
        use_colors=use_colors,
    )
    server_instance = uvicorn.Server(config)
    state.uvicorn_server = server_instance
    server_instance.run()
