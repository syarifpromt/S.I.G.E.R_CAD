# State gating, planner dan micro-loop eksekusi

Perubahan ini membenahi alur agen ke `cad-engine` tanpa mengubah mode otomatis 4.0.22: tidak ada pertanyaan atau konfirmasi baru di chat, `sw-addin` dan kebijakan loopback `127.0.0.1` tidak disentuh.

## State-Based Tool Gating (FSM)

[`cad_state.py`](../ai-orchestrator/cad_state.py) melacak `active_doc`, `doc_type`, `in_sketch`, `active_sketch` dan `last_feature` dari hasil tool nyata. Setiap iterasi LLM hanya menerima tool yang sah untuk state saat ini; katalog 165 tool tidak pernah dikirim sekaligus.

| State | Tool yang ditawarkan |
|---|---|
| `NO_DOC` | buat/buka dokumen (`doc_new`, `doc_open`, `doc_list`, `doc_activate`) dan tool sesi |
| `PART_IDLE` | `sketch_start`, fitur 3D part, inspeksi, simpan; tanpa entitas sketch 2D, `asm_*`, `drw_*` |
| `IN_SKETCH` | entitas/dimensi/relasi sketch dan `sketch_finish`; fitur 3D dan `doc_save` diblokir |
| `ASSEMBLY_IDLE` | komponen, mate, explode/BOM, inspeksi, simpan |

Panggilan dari LLM diperiksa ulang sebelum mencapai SOLIDWORKS, termasuk setiap langkah `cad_batch_execute` (disimulasikan sebelum efek samping pertama). Penolakan menyebut tindakan sah berikutnya. `vba_run` tidak pernah ditawarkan. Status dokumen awal belum teramati: daftar tool tetap `NO_DOC`, tetapi pre-check tidak menolak tool dokumen hanya berdasarkan asumsi, karena SOLIDWORKS bisa sudah membuka dokumen. Dokumen target `cad-engine` diutamakan atas jendela aktif.

## Planner → Executor

Endpoint chat menjalankan `require_feature_plan=True`. Sebelum `sketch_start`/fitur geometri, LLM wajib memanggil `submit_feature_plan` ([`feature_plan.py`](../ai-orchestrator/feature_plan.py)): step, id, component, operation, parent, reference dan target dimensi. Python memvalidasi urutan induk→turunan, fitur dasar per komponen, referensi yang sesuai operasi, dimensi wajib, serta logika ukuran (fillet/chamfer/shell terhadap induk, potongan tidak melebihi induk, pola, pitch ulir). Rencana ditolak sebelum geometri dibuat.

Eksekusi berjalan satu tahap per respons LLM: batch boleh berisi sketch, satu fitur rencana dan rebuild/inspeksi. Tool dan argumen ukuran harus sesuai tahap aktif; fitur kedua pada siklus yang sama ditolak. Rencana yang belum selesai menghalangi status selesai. Fitur tambahan memakai rencana revisi dengan `existing_features`.

## State injection dan guardrail

Setiap hasil tool ke LLM memuat `cad_state` serta progres rencana. Jika tool gagal dengan error yang sama dua kali berturut-turut, pengulangan dihentikan: sketch terbuka ditutup dan dibersihkan, fitur yang error saat rebuild di-rollback, lalu LLM menerima instruksi perbaikan spesifik. Panggilan identik berikutnya ditolak tanpa eksekusi sampai ada perubahan yang berhasil.

## Pengujian

- `test_state_gating.py` (25 tes): filter tool per state terhadap katalog 165 tool, penolakan pre-check, simulasi batch, validasi rencana, micro-loop, state injection, guardrail dan rollback.
- Seluruh suite Python (`unittest discover`), `test_sse_parser.py`, `test_failfast_smoke.py` dan `npm test` lulus.
- Tiga tes lama diperbarui karena kontrak baru: `feature_extrude` tidak boleh dipanggil saat sketch masih terbuka, sehingga `sketch_finish` ditambahkan sebelum ekstrusi. Maksud tes lainnya tidak diubah.

Pengujian memakai mock CAD dan provider; belum diuji pada SOLIDWORKS dan LLM nyata.
