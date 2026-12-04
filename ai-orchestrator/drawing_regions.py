"""Bounded original-pixel detail crops for dense drawing pages; never upscale measurements."""
import io
from PIL import Image, ImageOps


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
                if width * height < 120_000 or width * height > 24_000_000 or min(width, height) < 240 or max(width, height) < 480:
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
        if width*height>=1_000_000:
            boxes=[(0,0,int(width*0.65),int(height*0.62)),
                   (int(width*0.35),0,width,int(height*0.62)),
                   (0,int(height*0.38),int(width*0.65),height),
                   (int(width*0.35),int(height*0.38),width,height)]
        elif height >= width:
            boxes = [(0, 0, width, int(height * 0.56)), (0, int(height * 0.44), width, height)]
        else:
            boxes = [(0, 0, int(width * 0.56), height), (int(width * 0.44), 0, width, height)]
        regions = []
        for box in boxes:
            output = io.BytesIO()
            image.crop(box).save(output, format="PNG", optimize=True)
            if output.tell() > 8 * 1024 * 1024:
                continue
            regions.append({"source_image": index, "box": box, "data": output.getvalue()})
        return regions
