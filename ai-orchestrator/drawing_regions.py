"""Bounded original-pixel detail and smart view crops for technical drawings; never upscale measurements."""
from __future__ import annotations

from collections import deque
import io
from statistics import median
from typing import Any

from PIL import Image, ImageOps

from api_safety import MAX_IMAGES, MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS

MAX_CROP_BYTES = 8 * 1024 * 1024
VIEW_ROLES = (
    "front_view",
    "top_view",
    "side_view",
    "section_view",
    "detail_view",
    "isometric_view",
    "hole_thread_notes",
    "parts_list",
    "title_block",
)
_ROLE_PRIORITY = {
    "section_view": 0,
    "detail_view": 1,
    "front_view": 2,
    "top_view": 3,
    "side_view": 4,
    "hole_thread_notes": 5,
    "isometric_view": 6,
    "parts_list": 7,
    "title_block": 8,
}


def drawing_detail_regions(parts):
    candidates = []
    for index, part in enumerate(parts, 1):
        inline = getattr(part, "inline_data", None)
        if not inline:
            continue
        try:
            with Image.open(io.BytesIO(inline.data)) as source:
                width, height = source.size
                # Compact drawings can contain multiple tightly packed views.
                # Cropping their original pixels improves attention without
                # upscaling or inventing missing image detail.
                if width * height < 120_000 or width * height > MAX_IMAGE_PIXELS or min(width, height) < 240 or max(width, height) < 480:
                    continue
                sample = source.convert("RGB").resize((96, 96))
                pixels = list(sample.get_flattened_data() if hasattr(sample, "get_flattened_data") else sample.getdata())
                gray = sum(max(pixel) - min(pixel) < 24 for pixel in pixels) / len(pixels)
                white = sum(min(pixel) > 245 for pixel in pixels) / len(pixels)
                # Thin drawing strokes become gray in this small classification
                # sample. Keep their original pixels in the emitted crops.
                ink = sum(max(pixel) < 240 for pixel in pixels) / len(pixels)
                if gray >= 0.92 and white >= 0.45 and 0.002 <= ink <= 0.45:
                    candidates.append((width * height, index, inline.data))
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    if not candidates:
        return []
    _, index, raw = max(candidates, key=lambda item: item[0])
    with Image.open(io.BytesIO(raw)) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        width, height = image.size
        if width * height >= 1_000_000:
            boxes = [
                (0, 0, int(width * 0.65), int(height * 0.62)),
                (int(width*0.35), 0, width, int(height * 0.62)),
                (0, int(height * 0.38), int(width * 0.65), height),
                (int(width * 0.35), int(height * 0.38), width, height),
            ]
        elif height >= width:
            boxes = [(0, 0, width, int(height * 0.56)), (0, int(height * 0.44), width, height)]
        else:
            boxes = [(0, 0, int(width * 0.56), height), (int(width * 0.44), 0, width, height)]
        regions = []
        for box in boxes:
            output = io.BytesIO()
            image.crop(box).save(output, format="PNG", optimize=True)
            if output.tell() > MAX_CROP_BYTES:
                continue
            regions.append({"source_image": index, "box": box, "data": output.getvalue()})
        return regions


def _open_valid_sheet(raw: bytes) -> Image.Image | None:
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as source:
            width, height = source.size
            if width * height > MAX_IMAGE_PIXELS or width < 180 or height < 180:
                return None
            return ImageOps.exif_transpose(source).convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def _estimate_sheet_background(image: Image.Image) -> tuple[int, int, int]:
    width, height = image.size
    px = image.load()
    samples: list[tuple[int, int, int]] = []
    step_x = max(1, width // 32)
    step_y = max(1, height // 32)
    for x in range(0, width, step_x):
        samples.append(px[x, 0])
        samples.append(px[x, height - 1])
    for y in range(0, height, step_y):
        samples.append(px[0, y])
        samples.append(px[width - 1, y])
    if not samples:
        return (255, 255, 255)
    return (
        int(median(c[0] for c in samples)),
        int(median(c[1] for c in samples)),
        int(median(c[2] for c in samples)),
    )


def is_probable_technical_drawing(raw: bytes) -> bool:
    """True when an image looks like a line/CAD technical sheet (light, dark, or colored layers)."""
    image = _open_valid_sheet(raw)
    if image is None:
        return False
    width, height = image.size
    if width * height < 90_000 or min(width, height) < 220:
        return False
    bg = _estimate_sheet_background(image)
    sample = image.resize((96, 96))
    pixels = list(sample.get_flattened_data() if hasattr(sample, "get_flattened_data") else sample.getdata())
    bg_match = sum(
        abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2]) <= 42
        for p in pixels
    ) / len(pixels)
    stroke_ink = sum(
        abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2]) > 65
        for p in pixels
    ) / len(pixels)
    # Technical drawings have a dominant uniform sheet background (>= 50%) and sparse crisp ink (0.15%..45%).
    return bg_match >= 0.50 and 0.0015 <= stroke_ink <= 0.45


def _ink_grid(image: Image.Image, cols: int = 40, rows: int = 40) -> tuple[list[list[float]], int, int]:
    width, height = image.size
    bg = _estimate_sheet_background(image)
    probe_w = min(width, cols * 8)
    probe_h = min(height, rows * 8)
    probe = image if (probe_w == width and probe_h == height) else image.resize((probe_w, probe_h))
    px = probe.load()
    grid = [[0.0 for _ in range(cols)] for _ in range(rows)]
    for gy in range(rows):
        y0 = gy * probe_h // rows
        y1 = max(y0 + 1, (gy + 1) * probe_h // rows)
        for gx in range(cols):
            x0 = gx * probe_w // cols
            x1 = max(x0 + 1, (gx + 1) * probe_w // cols)
            hits = 0
            total = (x1 - x0) * (y1 - y0)
            for y in range(y0, y1):
                for x in range(x0, x1):
                    r, g, b = px[x, y]
                    if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > 60:
                        hits += 1
            grid[gy][gx] = hits / total
    return grid, cols, rows


def detect_ink_clusters(image: Image.Image, *, max_clusters: int = 6) -> list[tuple[int, int, int, int]]:
    """Locate dense drawing/dimension clusters in original pixel coordinates without downscaling crops."""
    width, height = image.size
    grid, cols, rows = _ink_grid(image)
    # Ignore outermost border frame lines (first/last cell) so sheet borders don't fuse all views into one box.
    active = [
        [1 <= gx < cols - 1 and 1 <= gy < rows - 1 and grid[gy][gx] >= 0.018 for gx in range(cols)]
        for gy in range(rows)
    ]
    visited = [[False for _ in range(cols)] for _ in range(rows)]
    clusters: list[tuple[float, tuple[int, int, int, int]]] = []
    for gy in range(1, rows - 1):
        for gx in range(1, cols - 1):
            if not active[gy][gx] or visited[gy][gx]:
                continue
            queue: deque[tuple[int, int]] = deque([(gx, gy)])
            visited[gy][gx] = True
            min_x = max_x = gx
            min_y = max_y = gy
            ink_sum = 0.0
            cell_count = 0
            while queue:
                cx, cy = queue.popleft()
                ink_sum += grid[cy][cx]
                cell_count += 1
                min_x, max_x = min(min_x, cx), max(max_x, cx)
                min_y, max_y = min(min_y, cy), max(max_y, cy)
                # Bridge 1-cell gaps so dimension callouts stay attached to their parent view.
                for ny in range(max(1, cy - 2), min(rows - 1, cy + 3)):
                    for nx in range(max(1, cx - 2), min(cols - 1, cx + 3)):
                        if active[ny][nx] and not visited[ny][nx]:
                            visited[ny][nx] = True
                            queue.append((nx, ny))
            if cell_count < 2:
                continue
            box = (
                int(min_x * width / cols),
                int(min_y * height / rows),
                int((max_x + 1) * width / cols),
                int((max_y + 1) * height / rows),
            )
            clusters.append((ink_sum, box))
    clusters.sort(key=lambda item: item[0], reverse=True)
    return [box for _, box in clusters[:max_clusters]]


def normalize_region_box(
    raw_box: Any,
    width: int,
    height: int,
    *,
    padding_ratio: float = 0.06,
    min_pad_px: int = 24,
    ink_grid_data: tuple[list[list[float]], int, int] | None = None,
) -> tuple[int, int, int, int] | None:
    """Convert normalized [0..1], [0..1000], or pixel bbox into a padded original-pixel crop box."""
    if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
        return None
    try:
        vals = [float(v) for v in raw_box]
    except (TypeError, ValueError):
        return None
    if any(v < 0 or v != v for v in vals):
        return None
    x1, y1, x2, y2 = vals
    if x2 <= x1 or y2 <= y1:
        return None
    max_val = max(vals)
    if max_val <= 1.05:
        px1, py1, px2, py2 = x1 * width, y1 * height, x2 * width, y2 * height
    elif max_val <= 1000.0 and (width > 1050 or height > 1050 or max_val == 1000.0):
        px1, py1, px2, py2 = x1 * width / 1000.0, y1 * height / 1000.0, x2 * width / 1000.0, y2 * height / 1000.0
    else:
        px1, py1, px2, py2 = x1, y1, x2, y2

    # Snap slightly outward if adjacent cells contain callout ink (symbols/decimals near view edge).
    if ink_grid_data is not None:
        grid, cols, rows = ink_grid_data
        gx1 = max(0, int(px1 * cols / width) - 1)
        gy1 = max(0, int(py1 * rows / height) - 1)
        gx2 = min(cols - 1, int(px2 * cols / width) + 1)
        gy2 = min(rows - 1, int(py2 * rows / height) + 1)
        if any(grid[gy][gx1] >= 0.012 for gy in range(gy1, gy2 + 1)):
            px1 = min(px1, gx1 * width / cols)
        if any(grid[gy][gx2] >= 0.012 for gy in range(gy1, gy2 + 1)):
            px2 = max(px2, (gx2 + 1) * width / cols)
        if any(grid[gy1][gx] >= 0.012 for gx in range(gx1, gx2 + 1)):
            py1 = min(py1, gy1 * height / rows)
        if any(grid[gy2][gx] >= 0.012 for gx in range(gx1, gx2 + 1)):
            py2 = max(py2, (gy2 + 1) * height / rows)

    pad_x = max(min_pad_px, int((px2 - px1) * padding_ratio))
    pad_y = max(min_pad_px, int((py2 - py1) * padding_ratio))
    left = max(0, int(round(px1)) - pad_x)
    top = max(0, int(round(py1)) - pad_y)
    right = min(width, int(round(px2)) + pad_x)
    bottom = min(height, int(round(py2)) + pad_y)
    if right - left < 64 or bottom - top < 64:
        return None
    return (left, top, right, bottom)


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _encode_original_crop(image: Image.Image, box: tuple[int, int, int, int]) -> bytes | None:
    cropped = image.crop(box)
    output = io.BytesIO()
    cropped.save(output, format="PNG", optimize=True)
    if output.tell() > MAX_CROP_BYTES:
        return None
    return output.getvalue()


def _part_bytes(part: Any) -> bytes:
    inline = getattr(part, "inline_data", None)
    data = getattr(inline, "data", None) if inline else None
    return bytes(data) if isinstance(data, (bytes, bytearray)) else b""


def build_smart_view_crops(
    parts: list[Any],
    detected_regions: list[dict[str, Any]] | None = None,
    *,
    max_crops: int = MAX_IMAGES,
    padding_ratio: float = 0.06,
    supplement_ink_clusters: bool = True,
) -> list[dict[str, Any]]:
    """Build original-resolution padded crops for mapped drawing views and dense callout clusters."""
    max_crops = max(1, min(int(max_crops), MAX_IMAGES))
    sheets: dict[int, Image.Image] = {}
    grids: dict[int, tuple[list[list[float]], int, int]] = {}
    for index, part in enumerate(parts[:MAX_IMAGES], 1):
        raw = _part_bytes(part)
        if raw:
            sheet = _open_valid_sheet(raw)
            if sheet is not None:
                sheets[index] = sheet
                grids[index] = _ink_grid(sheet)
    if not sheets:
        return []

    planned: list[tuple[int, dict[str, Any]]] = []
    for idx, region in enumerate(detected_regions or []):
        if not isinstance(region, dict):
            continue
        src_idx = int(region.get("source_image") or 1)
        if src_idx not in sheets:
            src_idx = next(iter(sheets))
        sheet = sheets[src_idx]
        role = str(region.get("role") or "front_view").strip().lower()
        if role not in _ROLE_PRIORITY:
            role = "front_view"
        box = normalize_region_box(
            region.get("bbox"),
            sheet.width,
            sheet.height,
            padding_ratio=padding_ratio,
            ink_grid_data=grids[src_idx],
        )
        if box is None:
            continue
        dense = bool(region.get("has_dense_dimensions", role != "title_block"))
        priority = _ROLE_PRIORITY[role] + (0 if dense else 10)
        planned.append((priority, {
            "region_id": str(region.get("id") or f"V{idx + 1}"),
            "role": role,
            "view_name": str(region.get("view_name") or region.get("label") or role).strip(),
            "source_image": src_idx,
            "box": box,
            "has_dense_dimensions": dense,
        }))

    planned.sort(key=lambda item: item[0])
    emitted: list[dict[str, Any]] = []
    for _, candidate in planned:
        if len(emitted) >= max_crops:
            break
        sheet = sheets[candidate["source_image"]]
        box = candidate["box"]
        box_area = (box[2] - box[0]) * (box[3] - box[1])
        if box_area > 0.92 * sheet.width * sheet.height and sheet.width * sheet.height >= 500_000 and len(planned) > 1:
            continue
        if any(e["source_image"] == candidate["source_image"] and _iou(e["box"], box) > 0.82 for e in emitted):
            continue
        png = _encode_original_crop(sheet, box)
        if png is None:
            continue
        emitted.append({
            **candidate,
            "size": (box[2] - box[0], box[3] - box[1]),
            "data": png,
        })

    # Supplement with pixel ink-density clusters if Pass 1 regions missed dense areas or returned none.
    if supplement_ink_clusters:
        for src_idx, sheet in sheets.items():
            if len(emitted) >= max_crops or not is_probable_technical_drawing(_part_bytes(parts[src_idx - 1])):
                continue
            for cluster_idx, raw_cluster in enumerate(detect_ink_clusters(sheet, max_clusters=max_crops), 1):
                if len(emitted) >= max_crops:
                    break
                box = normalize_region_box(
                    raw_cluster,
                    sheet.width,
                    sheet.height,
                    padding_ratio=padding_ratio,
                    ink_grid_data=grids[src_idx],
                )
                if box is None:
                    continue
                if any(e["source_image"] == src_idx and _iou(e["box"], box) > 0.65 for e in emitted):
                    continue
                png = _encode_original_crop(sheet, box)
                if png is None:
                    continue
                emitted.append({
                    "region_id": f"INK_{src_idx}_{cluster_idx}",
                    "role": "detail_view",
                    "view_name": f"dense_region_{cluster_idx}",
                    "source_image": src_idx,
                    "box": box,
                    "size": (box[2] - box[0], box[3] - box[1]),
                    "has_dense_dimensions": True,
                    "data": png,
                })

    if not emitted:
        for fallback_idx, item in enumerate(drawing_detail_regions(parts)[:max_crops], 1):
            box = item["box"]
            emitted.append({
                "region_id": f"QUAD_{fallback_idx}",
                "role": "detail_view",
                "view_name": f"sheet_quadrant_{fallback_idx}",
                "source_image": item["source_image"],
                "box": box,
                "size": (box[2] - box[0], box[3] - box[1]),
                "has_dense_dimensions": True,
                "data": item["data"],
            })
    return emitted


def select_crops_for_views(
    parts: list[Any],
    crops: list[dict[str, Any]],
    target_views: list[str] | set[str],
    detected_regions: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Select (or re-crop with generous callout padding) ONLY the crops matching problematic views."""
    wanted = {str(v).strip().casefold() for v in target_views if str(v).strip()}
    if not wanted:
        return list(crops[:2])

    def matches(label: str, role: str, region_id: str) -> bool:
        candidates = {label.casefold(), role.casefold(), region_id.casefold(), role.replace("_view", "").casefold()}
        if any(w in candidates for w in wanted):
            return True
        return any(w in c or c in w for w in wanted for c in candidates if len(c) >= 3 and len(w) >= 3)

    # Re-crop matched regions with extra margin (9%) so adjacent callout leaders/symbols are guaranteed visible.
    if detected_regions:
        targeted_regions = [
            r for r in detected_regions
            if isinstance(r, dict) and matches(
                str(r.get("view_name") or r.get("label") or ""),
                str(r.get("role") or ""),
                str(r.get("id") or ""),
            )
        ]
        if targeted_regions:
            recropped = build_smart_view_crops(
                parts,
                targeted_regions,
                max_crops=min(4, MAX_IMAGES),
                padding_ratio=0.09,
                supplement_ink_clusters=False,
            )
            if recropped:
                return recropped

    selected = [
        crop for crop in crops
        if matches(str(crop.get("view_name") or ""), str(crop.get("role") or ""), str(crop.get("region_id") or ""))
    ]
    return selected[:4] if selected else list(crops[:2])
