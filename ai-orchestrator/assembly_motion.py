"""Render a mate-driven kinematic preview; always restore the original dimension."""
import asyncio
import base64
import io
import json
import math
from pathlib import Path
from PIL import Image


def payload(result):
    if result.is_error:
        raise RuntimeError("; ".join(getattr(c, "text", "") for c in result.content))
    for content in result.content:
        if getattr(content, "type", "") == "text":
            return json.loads(content.text)
    raise RuntimeError("Tool tidak mengembalikan data verifikasi.")


async def render_motion(call_tool, *, doc, dimension, start, end, frames, output: Path, stop_event=None):
    if not doc or not dimension or not all(math.isfinite(v) for v in (start, end)):
        raise ValueError("Dokumen, dimensi mate, dan rentang gerak harus valid.")
    if not 2 <= frames <= 36:
        raise ValueError("Gunakan 2–36 frame.")
    mates = payload(await call_tool("asm_mate_list", {"doc": doc, "limit": 1000}))
    if not any(m.get("dimension") == dimension and not m.get("suppressed")
               for m in mates.get("mates", [])):
        raise ValueError("Dimensi harus berasal dari mate assembly aktif.")
    listing = payload(await call_tool("dimension_list", {"doc": doc, "limit": 1000}))
    dim = next((d for d in listing.get("dimensions", []) if d.get("name") == dimension), None)
    if not dim or dim.get("driven") or dim.get("unit") not in {"mm", "deg"}:
        raise ValueError("Pilih dimensi penggerak mate (mm/deg) yang ada dan tidak driven.")
    original = dim["value"]
    images = []
    try:
        for index in range(frames):
            if stop_event and stop_event.is_set():
                raise asyncio.CancelledError()
            value = start + (end - start) * index / (frames - 1)
            payload(await call_tool("dimension_set", {"doc": doc, "values": [{"name": dimension, "value": value}]}))
            collisions = payload(await call_tool("asm_interference", {"doc": doc}))
            if collisions.get("count") != 0:
                raise RuntimeError(f"Tabrakan pada frame {index + 1}; animasi dihentikan.")
            screenshot = await call_tool("view_screenshot", {"doc": doc, "view": "iso", "zoomToFit": True})
            if screenshot.is_error:
                raise RuntimeError("Screenshot frame gagal.")
            image = next((c for c in screenshot.content if getattr(c, "type", "") == "image"), None)
            if image is None:
                raise RuntimeError("Screenshot tidak mengandung gambar frame.")
            with Image.open(io.BytesIO(base64.b64decode(image.data))) as frame:
                images.append(frame.convert("RGB"))
    finally:
        # Do not use the cancelled turn's Stop flag for restoration.
        restore = asyncio.create_task(call_tool("dimension_set", {
            "doc": doc, "values": [{"name": dimension, "value": original}],
        }))
        try:
            payload(await asyncio.shield(restore))
        except asyncio.CancelledError:
            payload(await restore)
            raise
    output.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(output, save_all=True, append_images=images[1:], duration=125, loop=0)
    return {"path": str(output), "frames": len(images), "restored": True,
            "type": "kinematic_preview", "collision_checks": len(images)}
