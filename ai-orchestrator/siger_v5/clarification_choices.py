"""Source-grounded answer alternatives. Never invokes a CAD tool."""
import copy
import json

CHOICES_PROMPT = """Susun opsi klarifikasi gambar teknik dalam Bahasa Indonesia.
Pengguna MEMINTA beberapa usulan jawaban siap klik. Untuk setiap id, berikan 2-3 jawaban
berbeda makna. Jika ukuran tidak tercetak, tawarkan USULAN DESAIN yang masuk akal berdasarkan
proporsi dan ukuran komponen yang diketahui. Nilai usulan BUKAN ukuran hasil pembacaan:
reason WAJIB menyebut 'Usulan desain, bukan ukuran tercetak' dan alasan kesesuaiannya.
Contoh radius sudut tidak dicantumkan: tawarkan beberapa radius yang muat pada alas,
jelaskan perbedaan sudut lebih kecil/sedang/lebih bulat, rekomendasikan yang paling sesuai.
UJI KELAYAKAN SEBELUM MENGUSULKAN: radius sudut persegi panjang tidak boleh melebihi
setengah sisi terpendek yang diketahui. Hitung batas dari ukuran gambar AKTIF,
jangan memakai ukuran dari contoh atau model sebelumnya.
Periksa juga jarak ke lubang dan batas fitur lain. Jangan menambah jumlah sudut: jika
gambar hanya menunjukkan dua sudut membulat, usulkan ukuran untuk dua sudut tersebut,
bukan keempat sudut. Jika jumlah belum pasti, jangan menambahkan jumlah pada jawaban.
Jangan menolak seluruh opsi hanya karena radius/offset tidak tertulis. Bedakan alternatif
interpretasi gambar dari pilihan ukuran desain. Jangan mengubah ukuran TERKONFIRMASI.
Jangan menyediakan opsi generik 'sesuai gambar' atau 'isi sendiri' sebagai opsi AI. label ringkas,
value jawaban lengkap termasuk orientasi/satuan, reason alasan berbasis gambar.
Tandai hanya SATU recommended=true bila bukti mendukungnya paling kuat; boleh tanpa rekomendasi
jika bukti seimbang. options=[] HANYA jika sumber hilang/rusak atau pertanyaan tidak bermakna;
unavailable_reason wajib menjelaskan sebab tersebut. Jangan mengembalikan CAD atau instruksi tool.
Pertahankan id input persis. Rekomendasi tetap usulan sampai pengguna mengonfirmasi."""

CHOICES_SPEC = {"name": "propose_clarification_choices", "description": "Opsi jawaban berdasarkan sumber gambar",
    "parameters": {"type": "object", "required": ["questions"], "properties": {"questions": {
        "type": "array", "items": {"type": "object", "required": ["id", "options", "unavailable_reason"],
            "properties": {"id": {"type": "string"}, "unavailable_reason": {"type": "string"},
                "options": {"type": "array", "maxItems": 3, "items": {"type": "object",
                    "required": ["label", "value", "reason", "recommended"], "properties": {
                        **{k: {"type": "string"} for k in ("label", "value", "reason")},
                        "recommended": {"type": "boolean"}}}}}}}}}}


def normalize_choices(question):
    row = copy.deepcopy(question)
    options, seen = [], set()
    for raw in row.get("options") or []:
        if not isinstance(raw, dict):
            continue
        value = str(raw.get("value") or "").strip()
        identity = " ".join(value.casefold().split())
        if not value or identity in seen:
            continue
        seen.add(identity)
        options.append({"label": str(raw.get("label") or value).strip(), "value": value,
                        "reason": str(raw.get("reason") or "").strip(),
                        "recommended": raw.get("recommended") is True})
    recommended = [o for o in options if o["recommended"]]
    if len(recommended) > 1:
        # Conflicting best-answer flags are not evidence for a preferred answer.
        for option in options:
            option["recommended"] = False
    best = next((o for o in options if o["recommended"]), None)
    options.sort(key=lambda o: not o["recommended"])
    row["options"] = options[:3]
    row["recommended_answer"] = best["value"] if best else ""
    row["recommendation_reason"] = best["reason"] if best else ""
    return row


async def enrich_choices(questions, call, contents, evidence=None):
    """One bounded completion for missing alternatives, keyed by stable question id."""
    from google.genai import types
    rows = [normalize_choices(q) for q in questions]
    missing = [r for r in rows if len(r["options"]) < 2]
    if not missing:
        return rows
    prompt = json.dumps({"questions": missing, "source_evidence": evidence}, ensure_ascii=False)
    response = await call(CHOICES_PROMPT, [*contents, types.Content(role="user", parts=[types.Part.from_text(text=prompt)])], CHOICES_SPEC)
    candidates = response.get("questions", [])
    if not isinstance(candidates, list):
        raise ValueError("AI tidak menghasilkan daftar pilihan jawaban.")
    by_id = {r.get("id"): r for r in candidates if isinstance(r, dict)}
    for row in rows:
        if row not in missing:
            continue
        candidate = by_id.get(row["id"])
        if not candidate:
            raise ValueError("AI tidak menyertakan pilihan untuk pertanyaan aktif.")
        normalized = normalize_choices({**row, "options": candidate.get("options", [])})
        reason = str(candidate.get("unavailable_reason") or "").strip()
        if len(normalized["options"]) < 2:
            if not reason:
                raise ValueError("Pilihan AI belum lengkap dan tidak menyebut alasan.")
            normalized["options"] = []
            normalized["recommended_answer"] = ""
            normalized["recommendation_reason"] = ""
        normalized["choices_unavailable_reason"] = reason if not normalized["options"] else ""
        row.update(normalized)
    return rows
