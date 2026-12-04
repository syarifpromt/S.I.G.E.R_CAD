import json
import os
import time
import uuid
import shutil
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SESSIONS_FILE = DATA_DIR / "sessions.json"
CACHE_DIR = BASE_DIR / ".cache"
SCREENSHOTS_DIR = CACHE_DIR / "screenshots"
UPLOADS_DIR = CACHE_DIR / "uploads"
MAX_CHAT_MEMO_CHARS = 1500


class StorageRecoveryError(RuntimeError):
    """The original history must be preserved until a valid backup is available."""


class ProjectStorage:
    """Mengelola penyimpanan sesi obrolan dan memori proyek S.I.G.E.R. CAD."""

    def __init__(self, sessions_path: Path = SESSIONS_FILE):
        self.sessions_path = sessions_path
        self._ensure_directories()
        self.data: dict[str, Any] = self._load()

    def _ensure_directories(self) -> None:
        self.sessions_path.parent.mkdir(parents=True, exist_ok=True)
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, Any]:
        if not self.sessions_path.exists():
            default_data = {
                "active_project_folder": None,
                "solidworks_session_id": None,
                "projects": {},
            }
            self._save_raw(default_data)
            return default_data

        try:
            with open(self.sessions_path, "r", encoding="utf-8") as f:
                return self._validate(json.load(f))
        except (OSError, ValueError, TypeError) as exc:
            backup = self.sessions_path.with_suffix(".json.bak")
            try:
                recovered = self._validate(json.loads(backup.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError) as backup_error:
                raise StorageRecoveryError(
                    f"Riwayat tidak dapat dibaca: {self.sessions_path}. File asli dipertahankan; pulihkan backup yang valid sebelum memulai kembali."
                ) from backup_error
            quarantine = self.sessions_path.with_name(f"{self.sessions_path.name}.corrupt-{uuid.uuid4().hex}")
            shutil.copy2(self.sessions_path, quarantine)
            self._save_raw(recovered)
            return recovered

    @staticmethod
    def _validate(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict) or not isinstance(data.get("projects"), dict):
            raise ValueError("Skema riwayat tidak valid.")
        if data.get("active_project_folder") is not None and not isinstance(data["active_project_folder"], str):
            raise ValueError("Folder riwayat tidak valid.")
        for project in data["projects"].values():
            if not isinstance(project, dict) or not isinstance(project.get("chats", []), list):
                raise ValueError("Skema proyek tidak valid.")
            for chat in project.get("chats", []):
                if not isinstance(chat, dict) or not isinstance(chat.get("messages", []), list):
                    raise ValueError("Skema chat tidak valid.")
        return data

    def _save_raw(self, data: dict[str, Any]) -> None:
        self.sessions_path.parent.mkdir(parents=True, exist_ok=True)
        self._validate(data)
        temp_file = self.sessions_path.with_name(f"{self.sessions_path.name}.{uuid.uuid4().hex}.tmp")
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        # Keep only a validated previous version; never replace a good backup with corrupt bytes.
        if self.sessions_path.is_file():
            try:
                self._validate(json.loads(self.sessions_path.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError):
                pass
            else:
                backup_temp = temp_file.with_suffix(".bak.tmp")
                shutil.copy2(self.sessions_path, backup_temp)
                backup_temp.replace(self.sessions_path.with_suffix(".json.bak"))
        for attempt in range(4):
            try:
                temp_file.replace(self.sessions_path)
                break
            except PermissionError:
                if attempt >= 3:
                    raise
                time.sleep(0.02 * (attempt + 1))

    def save(self) -> None:
        self._save_raw(self.data)

    def get_active_project_folder(self) -> str | None:
        return self.data.get("active_project_folder")

    def clear_active_project_folder(self) -> None:
        """Require a new explicit choice without deleting project history."""
        self.data["active_project_folder"] = None
        self.save()

    def set_active_project_folder(self, folder_path: str) -> dict[str, Any]:
        norm_path = str(Path(folder_path).resolve())
        self.data["active_project_folder"] = norm_path
        project = self.get_or_create_project(norm_path)
        self.save()
        return project

    def get_or_create_project(self, folder_path: str) -> dict[str, Any]:
        norm_path = str(Path(folder_path).resolve())
        projects: dict[str, Any] = self.data.setdefault("projects", {})
        if norm_path not in projects:
            p_path = Path(norm_path)
            projects[norm_path] = {
                "id": str(uuid.uuid4()),
                "folder_path": norm_path,
                "name": p_path.name or norm_path,
                "created_at": time.time(),
                "updated_at": time.time(),
                "active_chat_id": None,
                "chats": [],
            }
            self.save()
        return projects[norm_path]

    def list_chats(self, folder_path: str | None = None) -> list[dict[str, Any]]:
        target_folder = folder_path or self.get_active_project_folder()
        if not target_folder:
            return []
        proj = self.get_or_create_project(target_folder)
        return proj.get("chats", [])

    def create_chat(
        self,
        folder_path: str | None = None,
        title: str | None = None,
        tier: str = "medium",
    ) -> dict[str, Any]:
        target_folder = folder_path or self.get_active_project_folder()
        if not target_folder:
            raise ValueError("Pilih folder penyimpanan model sebelum membuat chat.")

        proj = self.get_or_create_project(target_folder)
        chat_id = str(uuid.uuid4())
        new_chat = {
            "id": chat_id,
            "title": title or "Chat CAD Baru",
            "created_at": time.time(),
            "updated_at": time.time(),
            "tier": tier,
            "llm_context_summary": "",
            "memo": "",
            "messages": [],
        }
        proj.setdefault("chats", []).insert(0, new_chat)
        proj["active_chat_id"] = chat_id
        proj["updated_at"] = time.time()
        self.save()
        return new_chat

    def get_chat(self, chat_id: str) -> dict[str, Any] | None:
        for proj in self.data.get("projects", {}).values():
            for chat in proj.get("chats", []):
                if chat.get("id") == chat_id:
                    return chat
        return None

    def get_chat_with_project(self, chat_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        for proj in self.data.get("projects", {}).values():
            for chat in proj.get("chats", []):
                if chat.get("id") == chat_id:
                    return chat, proj
        return None, None

    def update_chat(
        self,
        chat_id: str,
        title: str | None = None,
        tier: str | None = None,
        summary: str | None = None,
        memo: str | None = None,
    ) -> bool:
        chat = self.get_chat(chat_id)
        if not chat:
            return False
        if title is not None:
            chat["title"] = title
        if tier is not None:
            chat["tier"] = tier
        if summary is not None:
            chat["llm_context_summary"] = summary
        if memo is not None:
            chat["memo"] = self._truncate_memo(memo)
        chat["updated_at"] = time.time()
        self.save()
        return True

    @staticmethod
    def _truncate_memo(memo: str, max_chars: int = MAX_CHAT_MEMO_CHARS) -> str:
        clean = (memo or "").strip()
        if len(clean) <= max_chars:
            return clean
        lines = clean.splitlines()
        kept: list[str] = []
        total = 0
        for line in lines:
            add_len = len(line) + (1 if kept else 0)
            if total + add_len > max_chars - 3:
                break
            kept.append(line)
            total += add_len
        if kept:
            return "\n".join(kept) + "..."
        return clean[: max_chars - 3] + "..."

    def get_chat_memo(self, chat_id: str) -> str:
        chat = self.get_chat(chat_id)
        if not chat:
            return ""
        return str(chat.get("memo") or "").strip()

    def update_chat_memo(self, chat_id: str, memo: str) -> str:
        chat = self.get_chat(chat_id)
        if not chat:
            return ""
        bounded = self._truncate_memo(memo)
        if chat.get("memo") == bounded:
            return bounded
        chat["memo"] = bounded
        self.save()
        return bounded

    @staticmethod
    def get_chat_size_bytes(chat: dict[str, Any] | None) -> int:
        if not chat:
            return 0
        try:
            encoded = json.dumps(chat, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            return len(encoded)
        except Exception:
            return 0

    def delete_chat(self, chat_id: str) -> bool:
        found = False
        for proj in self.data.get("projects", {}).values():
            chats = proj.get("chats", [])
            initial_len = len(chats)
            proj["chats"] = [c for c in chats if c.get("id") != chat_id]
            if len(proj["chats"]) < initial_len:
                found = True
                if proj.get("active_chat_id") == chat_id:
                    proj["active_chat_id"] = proj["chats"][0]["id"] if proj["chats"] else None
                proj["updated_at"] = time.time()
                break
        if found:
            self.save()
        return found

    def add_message(
        self,
        chat_id: str,
        role: str,
        text: str,
        images: list[str] | None = None,
        tool_events: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        chat = self.get_chat(chat_id)
        if not chat:
            raise ValueError(f"Chat {chat_id} tidak ditemukan.")

        msg = {
            "id": str(uuid.uuid4()),
            "role": role,
            "text": text,
            "images": images or [],
            "tool_events": tool_events or [],
            "timestamp": time.time(),
        }
        chat.setdefault("messages", []).append(msg)
        chat["updated_at"] = time.time()

        # Update judul chat otomatis jika pesan user pertama (match both default titles)
        if role == "user" and chat.get("title") in ("Chat CAD Baru", "Desain CAD Baru", None, ""):
            clean_text = text.strip()
            first_line = clean_text.split("\n")[0][:50]
            chat["title"] = first_line if first_line else "Desain CAD"

        self.save()
        return msg

    def list_project_sldprt_files(self, folder_path: str | None = None) -> list[dict[str, Any]]:
        target_folder = folder_path or self.get_active_project_folder()
        if not target_folder:
            return []
        p = Path(target_folder)
        if not p.is_dir():
            return []

        results = []
        try:
            for item in p.iterdir():
                if item.name.startswith("~$"):
                    continue
                if item.suffix.lower() not in {".sldprt", ".sldasm", ".slddrw", ".csv", ".gif"}:
                    continue
                if item.is_file():
                    stat = item.stat()
                    results.append({
                        "name": item.name,
                        "path": str(item.resolve()),
                        "size_bytes": stat.st_size,
                        "modified_at": stat.st_mtime,
                    })
        except Exception:
            pass

        results.sort(key=lambda x: x["modified_at"], reverse=True)
        return results

    def get_project_context_summary(self, folder_path: str | None = None) -> str:
        target_folder = folder_path or self.get_active_project_folder()
        if not target_folder:
            return "Tidak ada folder proyek aktif. Dokumen baru akan dibuat di memori sebelum disimpan."

        sldprt_files = self.list_project_sldprt_files(target_folder)
        p_name = Path(target_folder).name

        lines = [
            f"FOLDER PROYEK AKTIF: '{target_folder}' (Nama: {p_name})",
        ]
        if sldprt_files:
            file_names = [f"- {item['name']} ({item['size_bytes'] // 1024} KB)" for item in sldprt_files[:10]]
            lines.append(f"DAFTAR FILE CAD (.SLDPRT/.SLDASM/.SLDDRW) DAN BOM DI FOLDER PROYEK ({len(sldprt_files)} file):")
            lines.extend(file_names)
            if len(sldprt_files) > 10:
                lines.append(f"  ... dan {len(sldprt_files) - 10} file lainnya.")
        else:
            lines.append("Belum ada file CAD di folder proyek ini.")

        lines.append(
            "ATURAN PENYIMPANAN: Jika melakukan pemodelan baru atau modifikasi, "
            "simpan setiap komponen .SLDPRT, rakitan .SLDASM, drawing .SLDDRW dan BOM .csv ke folder proyek aktif. Jangan menimpa file lain."
        )
        return "\n".join(lines)


# Singleton storage instance
storage = ProjectStorage()
