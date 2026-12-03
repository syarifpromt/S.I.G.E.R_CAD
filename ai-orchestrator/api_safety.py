"""Filesystem and image boundaries for the local HTTP API."""
import io
import warnings
from pathlib import Path

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError
from starlette.responses import JSONResponse

MAX_IMAGES = 6
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_IMAGE_PIXELS = 24_000_000
MAX_REQUEST_BYTES = 80 * 1024 * 1024


def cache_file(root: Path, filename: str, suffixes: set[str]) -> Path:
    if not filename or any(c in filename for c in ("/", "\\", ":", "\x00")) or filename in {".", ".."}:
        raise HTTPException(404, "File tidak ditemukan.")
    path = (root / filename).resolve()
    if path.parent != root.resolve() or path.suffix.lower() not in suffixes or not path.is_file():
        raise HTTPException(404, "File tidak ditemukan.")
    return path


def validate_image(data: bytes) -> str:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "Ukuran gambar maksimal 12 MB.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise HTTPException(413, "Resolusi gambar melebihi batas 24 megapiksel.")
                mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}.get(image.format)
                if not mime:
                    raise HTTPException(415, "Gunakan gambar PNG, JPEG, atau WebP.")
                image.verify()
                return mime
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise HTTPException(400, "File gambar rusak atau formatnya tidak valid.") from exc


class BodyLimitMiddleware:
    def __init__(self, app, max_bytes=MAX_REQUEST_BYTES):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        try:
            length = int(headers.get(b"content-length", b"0"))
        except ValueError:
            return await JSONResponse({"detail": "Content-Length tidak valid."}, status_code=400)(scope, receive, send)
        if length > self.max_bytes:
            return await JSONResponse({"detail": "Ukuran permintaan terlalu besar."}, status_code=413)(scope, receive, send)
        total, exceeded, replaced = 0, False, False

        async def limited_receive():
            nonlocal total, exceeded
            message = await receive()
            total += len(message.get("body", b""))
            if total > self.max_bytes:
                exceeded = True
                raise HTTPException(413, "Ukuran permintaan terlalu besar.")
            return message

        async def limited_send(message):
            nonlocal replaced
            if exceeded:
                if not replaced:
                    replaced = True
                    await JSONResponse({"detail": "Ukuran permintaan terlalu besar."}, status_code=413)(scope, receive, send)
                return
            await send(message)
        await self.app(scope, limited_receive, limited_send)
