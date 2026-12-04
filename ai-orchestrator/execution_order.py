"""Validate deterministic batches before their first CAD side effect."""
import json


DOCUMENT_SWITCHES = {"doc_new", "doc_open", "doc_activate", "doc_close"}


def prepare_batch(steps, available=None, builtins=()):
    if not isinstance(steps, list) or not 1 <= len(steps) <= 128:
        raise ValueError("Batch harus berisi 1–128 langkah MCP.")
    normalized = []
    sketch_open = False
    sketch_available = False
    sketch_document = None
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict) or not isinstance(step.get("tool"), str):
            raise ValueError(f"Langkah {index}: tool dan args harus valid sebelum batch dimulai.")
        name, args = step["tool"], step.get("args")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                raise ValueError(f"Langkah {index}: args bukan JSON yang valid.") from None
        if not name or not isinstance(args, dict) or name == "cad_batch_execute" or name in builtins:
            raise ValueError(f"Langkah {index}: gunakan tool MCP dengan args objek; tool orkestrator tidak boleh berada dalam batch.")
        if available is not None and name not in available:
            raise ValueError(f"Tool MCP tidak tersedia: {name}")
        if name in DOCUMENT_SWITCHES:
            if sketch_open:
                raise ValueError(f"Langkah {index}: selesaikan sketch sebelum berpindah dokumen.")
            sketch_available = False
            sketch_document = None
        if name == "sketch_start":
            if sketch_open:
                raise ValueError(f"Langkah {index}: sketch sebelumnya belum ditutup.")
            sketch_open = True
            sketch_available = True
            sketch_document = args.get("doc")
        elif name == "sketch_finish":
            if sketch_document and args.get("doc") and args["doc"] != sketch_document:
                raise ValueError(f"Langkah {index}: sketch harus ditutup pada dokumen asalnya.")
            sketch_open = False
            # A batch may finish a sketch opened in the preceding AI response.
            # The runtime resolves the real name from sketch_finish before use.
            sketch_available = True
            sketch_document = args.get("doc") or sketch_document
        if args.get("sketch") == "$last_sketch":
            if not sketch_available or (sketch_document and args.get("doc") and args["doc"] != sketch_document):
                raise ValueError(f"Langkah {index}: $last_sketch harus berasal dari dokumen yang sama dalam batch ini.")
        if name in {"feature_extrude", "feature_revolve", "feature_sweep", "feature_loft"}:
            if sketch_open:
                raise ValueError(f"Langkah {index}: tutup sketch sebelum membuat fitur solid.")
            sketch_available = False
        normalized.append({"tool": name, "args": dict(args)})
    return normalized
