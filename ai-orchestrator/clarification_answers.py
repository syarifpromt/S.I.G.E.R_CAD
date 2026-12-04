"""Preserve user-confirmed design facts independently of the short chat window."""
import json
import re
import hashlib

MARKER = "JAWABAN DESAIN TERKONFIRMASI:\n"


def question_key(question):
    return re.sub(r"\W+", " ", str(question), flags=re.UNICODE).casefold().strip()


def concrete_answer(answer):
    answer = re.sub(r"^\s*Saya menyetujui usulan AI:\s*", "", answer, flags=re.I)
    return bool(answer.strip()) and not answer.strip().casefold().startswith((
        "saya akan memberikan", "saya akan mengirim", "perjelas gambar", "kirim gambar")) and answer.strip().casefold() not in {
        "sesuai standar", "ketik sendiri", "lainnya", "detail lainnya", "lanjut", "lanjutkan", "teruskan", "continue", "coba lagi", "retry"}


def pending_questions(chat):
    questions = chat.get("pending_design_questions")
    if isinstance(questions, list):
        known = {question_key(row.get("question")) for row in recover_answers(chat)}
        return [q for q in questions if question_key(q.get("question")) not in known]
    # Compatibility with conversations saved before structured answer receipts.
    for message in reversed(chat.get("messages", [])):
        if message.get("role") != "assistant":
            continue
        for event in reversed(message.get("tool_events", [])):
            if (event.get("event") or event.get("type")) == "clarification":
                rows = (event.get("data") or {}).get("questions", [])
                return [row for row in rows if row.get("id") not in {"assembly_mode", "assembly_followup"}]
        break
    reading = (chat.get("component_analysis") or {}).get("drawing_reading") or {}
    return [{"question": question} for question in reading.get("critical_unknowns", [])] if reading.get("status") == "needs_clarification" else []


def collect_answers(message, questions, encoded=None):
    if encoded is not None:
        try:
            rows = json.loads(encoded)
        except (TypeError, ValueError):
            raise ValueError("Jawaban klarifikasi bukan JSON yang valid.") from None
        if not isinstance(rows, list) or not 1 <= len(rows) <= 3:
            raise ValueError("Jawaban klarifikasi harus berisi 1–3 pasangan pertanyaan dan jawaban.")
        for row in rows:
            if (not isinstance(row, dict) or any(not isinstance(row.get(key), str) or not row[key].strip()
                    or len(row[key]) > 8000 for key in ("question", "answer"))):
                raise ValueError("Setiap jawaban klarifikasi harus menyebut pertanyaan dan jawaban lengkap.")
            if question_key(row["question"]) not in {question_key(q.get("question")) for q in questions}:
                raise ValueError("Pertanyaan ini sudah tidak aktif; gunakan pertanyaan terbaru.")
    else:
        rows = []
        for question in questions:
            text = question.get("question", "")
            prefix = "- " + text + ": "
            if message.startswith("[Konfirmasi Desain]") and prefix in message:
                answer = message.split(prefix, 1)[1].split("\n- ", 1)[0].split("\nLanjutkan pemodelan", 1)[0].strip()
                # Old clients sent the short label instead of the full value.
                answer = next((option.get("value") or answer for option in question.get("options", [])
                               if option.get("label") == answer), answer)
                rows.append({"question": text, "answer": answer})
        if not rows and len(questions) == 1 and not message.startswith("[Konfirmasi Desain]"):
            rows = [{"question": questions[0]["question"], "answer": message.strip()}]
    return [{"question": row["question"].strip(), "answer": row["answer"].strip()} for row in rows if concrete_answer(row["answer"])]


def merge_answers(existing, incoming):
    merged = {question_key(row["question"]): dict(row) for row in existing or [] if isinstance(row, dict) and row.get("question") and row.get("answer")}
    for row in incoming:
        merged[question_key(row["question"])] = row
    return list(merged.values())[-32:]


def recover_answers(chat):
    if "design_answers" in chat:
        return chat["design_answers"] or []
    rows, pending = [], []
    for message in chat.get("messages", []):
        if message.get("role") == "user":
            text = str(message.get("text") or "")
            if message.get("images"):
                rows, pending = [], []
            elif pending:
                captured = collect_answers(text, pending)
                rows = merge_answers(rows, captured)
                if captured:
                    pending = []
            elif not text.startswith("[Konfirmasi Desain]") and concrete_answer(text):
                rows = []  # A new design request starts a new set of facts.
        elif message.get("role") == "assistant":
            for event in message.get("tool_events", []):
                if (event.get("event") or event.get("type")) == "clarification":
                    pending = [q for q in (event.get("data") or {}).get("questions", [])
                               if q.get("id") not in {"assembly_mode", "assembly_followup"}]
    return rows


def answers_context(rows):
    return MARKER + json.dumps(rows, ensure_ascii=False) + "\nGunakan jawaban lengkap ini sebagai keputusan pengguna, lebih utama dari interpretasi gambar. Catat penerapannya pada spesifikasi lalu lanjutkan pemodelan. Jangan membuka kembali pertanyaan yang telah selesai atau mengubah kesalahan rencana AI menjadi pertanyaan pengguna. Ukuran usulan berlaku setelah disetujui; jangan mengarang ukuran lain."


def answer_signature(rows):
    canonical = sorted((question_key(row["question"]), row["answer"].strip()) for row in rows)
    return hashlib.sha256(json.dumps(canonical, ensure_ascii=False).encode("utf-8")).hexdigest()


def clarification_complete(chat):
    answers = recover_answers(chat)
    if not answers:
        return False
    snapshot = chat.get("design_clarification") or {}
    questions = snapshot.get("questions")
    if not isinstance(questions, list) or not questions:
        if chat.get("pending_design_questions") == []:
            return True  # Legacy clients explicitly cleared the submitted card.
        questions = [{"question": item} for item in ((chat.get("component_analysis") or {}).get("drawing_reading") or {}).get("critical_unknowns", [])]
    known = {question_key(row["question"]) for row in answers}
    return all(question_key(q.get("question")) in known for q in questions)


def history_answers(history):
    rows = []
    for content in history:
        if content.role != "user":
            continue
        for part in content.parts or []:
            text = getattr(part, "text", None) or ""
            if text.startswith(MARKER):
                try:
                    parsed, _ = json.JSONDecoder().raw_decode(text[len(MARKER):])
                    if isinstance(parsed, list):
                        rows = merge_answers(rows, parsed)
                except (ValueError, TypeError, KeyError):
                    pass
    return rows


def check_repeated_questions(issues, answers):
    known = {question_key(row["question"]): row["answer"] for row in answers}
    repeated = [issue for issue in issues if question_key(issue) in known]
    if repeated:
        raise ValueError("Pertanyaan sudah dijawab pengguna: " + "; ".join(f"{question} → {known[question_key(question)]}" for question in repeated)
                         + ". Terapkan jawabannya pada spesifikasi; jangan ulangi pertanyaan. Tanyakan hanya ukuran/detail lain yang belum dijawab.")
