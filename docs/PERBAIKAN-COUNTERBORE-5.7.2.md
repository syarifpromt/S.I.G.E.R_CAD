# Perbaikan Counterbore, Visual Critic, dan Reload Engine 5.7.2

## Ringkasan Perbaikan

1. **Counterbore Koplanar pada Datum Plane (`technical_drawing_compiler=3`):**
   - Pembesaran lubang dangkal (`end="blind"`) setelah lubang tembus koaksial (seperti kasus reproduksi `Drawing 13`: lubang tembus `Ø10` dengan counterbore `Ø20 × 2 mm` pada koordinat pusat yang sama) kini dikompilasi memakai `ref_plane` pada elevasi permukaan + `feature_extrude` (`cut=true`) alih-alih `feature_hole` yang gagal mencari muka planar di titik pusat yang sudah berlubang.
   - Referensi terverifikasi tersedia pada `ai-orchestrator/tests/fixtures/drawing13_reference.json` dan diuji pada `ai-orchestrator/test_drawing_runtime_fixes.py`.

2. **Penyelarasan Ambang Kelulusan Multi-View Visual Critic (`siger_v5`):**
   - Memperbaiki kontradiksi ambang skor `92–100` pada `visual_critic.py` dan `pipeline.py` agar model yang sudah dinyatakan akurat (`is_accurate=true`, `fidelity_score >= 92`) dengan catatan observasi minor tidak memicu kegagalan palsu tanpa penyempurnaan, sementara temuan cacat nyata (`is_accurate=false`) selalu memicu 1x penyempurnaan presisi.
   - Memperbaiki pencatatan `patch_notes` hasil penyempurnaan 4-tampak agar menampilkan rincian temuan awal yang diperbaiki (bukan tanda kurung kosong), serta menjaga sifat non-fatal pada alur foto produk.

3. **Sinkronisasi Versi Backend pada SOLIDWORKS Add-in (`sw-addin`):**
   - `BackendProcessManager.TryReuseBackendAsync` kini membandingkan `app_version` aktif dengan `APP_VERSION` pada `ai-orchestrator/server.py` di repositori yang sama, dan meminta `/api/shutdown` secara *graceful* bila versi proses lama tertinggal dari kode di disk.
   - Menambahkan penjagaan interferensi tebal rusuk terhadap jarak bersih lubang alas (`spacing - md > ribt`) pada `ribbed_bracket.py`.
