# Audit proyek SIGER CAD — 3 Desember 2026

> Temuan di bawah merekam kondisi sebelum perbaikan. Implementasi dan hasil pengujian v4.0.7 tersedia di [status perbaikan audit](AUDIT-FIXES-2026-12-03.md).

Snapshot: kode kerja v4.0.6, termasuk perubahan autosave assembly yang belum dikomit. Audit tidak memperbaiki kode aplikasi, menghentikan backend, atau menjalankan operasi pada model SOLIDWORKS. Semua reproduksi menggunakan mock, DOM lokal, dan file/database sementara milik audit.

Kesimpulan: ada 6 masalah prioritas tinggi dan 7 masalah/risiko prioritas menengah. Hasil build yang baik belum berarti aplikasi siap dinyatakan aman dan stabil untuk rilis.

## Cakupan dan batas pemeriksaan

Ditinjau: backend/API, orchestrator dan klasifikasi tool, penyimpanan part/assembly, riwayat proyek, alur folder, streaming dan tampilan hasil, proses add-in Windows, integrasi 9Router, dependensi, build dan pengujian otomatis. Indeks struktur bertanggal 30 November memiliki bagian yang tertinggal; sumber terkait temuan dibaca langsung.

Tidak dilakukan: operasi live terhadap 165 tool pada model nyata, panggilan ke penyedia AI dengan kredit pengguna, pemeriksaan seluruh kombinasi lisensi/versi SOLIDWORKS, audit forensik seluruh riwayat Git, atau pembuktian eksploitasi jarak jauh melalui browser. Temuan berbasis inspeksi dibedakan dari reproduksi yang sudah dijalankan.

## Hasil pemeriksaan otomatis

| Pemeriksaan | Hasil |
|---|---|
| Build engine/server | Berhasil; satu warning nullable CS8601 di `MoldingService.Split.cs:288` |
| Build add-in | Berhasil, tanpa warning |
| Katalog native | 165 tool; valid |
| Unit test C# offline | 248 lulus |
| Contract test C# dari build audit | 7 lulus |
| Suite Python penuh | 192 tes: 182 lulus, 8 gagal, 2 error |
| Uji DOM folder, konfirmasi, feedback dan regresi assembly | Lulus |
| Uji tambahan pemotongan stream | Menemukan kehilangan event dan status selesai keliru |
| `pip check` | Tidak ada dependensi terpasang yang konflik; ini bukan pemindaian kerentanan Python |
| Audit paket NuGet server dan add-in | Feed yang diperiksa tidak melaporkan paket rentan saat audit |

Log suite Python: `ai-orchestrator/.cache/audit-tests.log`. Build audit di direktori keluaran terpisah, sehingga tidak mengganti binary backend yang sedang berjalan.

## Prioritas tinggi

### A01 — Endpoint cache dapat membaca file di luar cache

**Status:** terkonfirmasi melalui request ASGI menggunakan file sentinel sementara.

**Lokasi:** [server.py](../ai-orchestrator/server.py), fungsi `get_screenshot` baris 1136 dan `get_upload` baris 1145.

Nama file dari URL langsung digabung dengan direktori cache tanpa pemeriksaan hasil resolusi path. Pada Windows, pemisah direktori backslash yang dikodekan di URL tetap masuk sebagai bagian parameter route, lalu ditafsirkan sebagai path oleh filesystem. Kedua endpoint mengembalikan HTTP 200 dan isi file sentinel di luar direktori cache.

**Dampak:** permintaan yang dapat menjangkau API dapat membaca file lain yang dapat dibaca proses backend. Batas loopback/Origin mengurangi jangkauan, tetapi tidak membatasi path filesystem pada endpoint ini. Tidak ada file rahasia pengguna yang dibaca dalam audit.

**Perbaikan:** tolak nama yang mengandung separator/path absolut; resolusikan path dan wajibkan berada di bawah root cache; batasi jenis file yang dilayani. Tambahkan regresi Windows untuk backslash, path absolut dan traversal.

### A02 — Riwayat rusak dapat tertimpa proyek kosong saat startup

**Status:** terkonfirmasi dengan file JSON sementara yang sengaja rusak.

**Lokasi:** [storage.py](../ai-orchestrator/storage.py), `_load` baris 30–48 dan `clear_active_project_folder` baris 69; [server.py](../ai-orchestrator/server.py), startup baris 991.

Kesalahan membaca JSON ditelan dan diganti struktur kosong. Startup kemudian memanggil reset folder, yang menyimpan struktur kosong tersebut ke file yang sama. Reproduksi menghasilkan `projects: {}` menggantikan file rusak tanpa karantina atau backup.

**Dampak:** kesempatan memulihkan chat/proyek dari file lama dapat hilang setelah startup. Tidak ada bukti bahwa riwayat pengguna saat ini sudah rusak.

**Perbaikan:** simpan salinan file rusak, validasi skema JSON, hentikan penyimpanan otomatis saat pemulihan diperlukan, dan sediakan backup terakhir yang valid.

### A03 — Tool baca dapat memicu operasi simpan

**Status:** terkonfirmasi pada orchestrator dengan sesi CAD mock.

**Lokasi:** [orchestrator.py](../ai-orchestrator/orchestrator.py), `READ_ONLY_TOOL_NAMES` baris 1545, penandaan modifikasi baris 5154 dan blok autosave part; [PropertiesTools.cs](../cad-engine/src/SolidWorksMcp.Server/Tools/PropertiesTools.cs), `config_list` baris 146.

Native menandai `config_list` sebagai read-only, tetapi daftar Python tidak memuatnya. Permintaan **“Daftar konfigurasi”** menghasilkan urutan `config_list → doc_list → doc_save` pada reproduksi. Ada kelompok tool baca lain yang juga perlu direkonsiliasi, termasuk properti dan inspeksi baru.

**Dampak:** inspeksi dapat menulis file atau mencoba menyimpan model walaupun pengguna hanya meminta membaca. Guard kepemilikan native tetap berlaku; audit ini tidak membuktikan semua dokumen pengguna dapat diedit.

**Perbaikan:** ambil klasifikasi dari metadata tool native dan pisahkan perubahan geometri, metadata, tampilan dan file. Larang autosave ketika tidak ada mutasi yang berhasil.

### A04 — Autosave part tunggal mengizinkan penimpaan nama yang sudah ada

**Status:** terkonfirmasi pada argumen yang dikirim ke sesi mock; file model pengguna tidak ditimpa.

**Lokasi:** [orchestrator.py](../ai-orchestrator/orchestrator.py), baris 7264: `overwrite: not bool(assembly_mode)`.

Pada part tunggal dengan `assembly_mode=None`, file baru bernama sama dikirim dengan `overwrite=True`. Reproduksi dengan file sementara `Bracket.SLDPRT` yang sudah ada membuktikan pilihan overwrite tersebut.

**Dampak:** desain baru dapat menggantikan file bernama sama, berlawanan dengan aturan proyek “Jangan menimpa file lain”. Backup native mengurangi sebagian dampak, tetapi file yang sudah ditulis pada sesi yang sama tidak selalu dibackup lagi.

**Perbaikan:** bedakan revisi dokumen yang sama dari desain baru; untuk desain baru gunakan nama unik seperti alur assembly. Jangan menyimpulkan izin overwrite hanya dari mode non-assembly.

### A05 — Part masih dapat berstatus selesai meskipun autosave gagal

**Status:** terkonfirmasi pada dua skenario mock.

**Lokasi:** [orchestrator.py](../ai-orchestrator/orchestrator.py), blok hasil autosave mulai baris 7268, error simpan baris 7287/7295, dan penetapan status akhir baris 7353.

Skenario pertama: `doc_save` mengembalikan error disk, event `autosave_error` muncul, tetapi status akhir tetap `completed`. Skenario kedua: tool mock mengaku sukses tanpa membuat file; orchestrator tetap mengeluarkan receipt tersimpan. Verifikasi file native biasanya menangkap skenario kedua, tetapi orchestrator part tidak memiliki verifikasi ulang seperti assembly.

**Dampak:** task dan penjelasan hasil part/model gabungan dapat menyatakan selesai ketika file terbaru belum tersimpan. Perbaikan autosave v4.0.6 sudah memperketat assembly, belum menyeragamkan alur part.

**Perbaikan:** jadikan commit penyimpanan yang terverifikasi sebagai syarat selesai untuk seluruh jenis dokumen; propagasikan kegagalan simpan ke status task dan respons akhir.

### A06 — Startup add-in dapat menghentikan proses Python lain

**Status:** terkonfirmasi melalui inspeksi sumber; tidak ada proses yang dihentikan untuk pengujian.

**Lokasi:** [BackendProcessManager.cs](../sw-addin/BackendProcessManager.cs), `CleanupOrphanBackendOnStartupAsync` baris 232, `IsKillableOrphanBackendProcess` baris 420 dan pemanggilan `taskkill /T /F` baris 449.

Proses yang mendengarkan di port 8765 dianggap kandidat orphan. Jika shutdown tidak melepaskan port, kecocokan nama `python*`, `uvicorn` atau `solidworks-mcp` cukup untuk mengizinkan terminasi paksa; command line, direktori aplikasi dan token kepemilikan belum diverifikasi.

**Dampak:** aplikasi Python lain yang kebetulan memakai port yang sama dapat dihentikan bersama proses turunannya. Backend SIGER CAD lain yang masih sah juga dapat terganggu.

**Perbaikan:** verifikasi identitas dan kepemilikan proses sebelum shutdown/kill; bila port dipakai aplikasi lain, tampilkan konflik port dan biarkan proses tersebut.

## Prioritas menengah

### A07 — Stream terpotong dapat tetap ditampilkan “Desain selesai”

**Status:** terkonfirmasi melalui uji DOM dan `ReadableStream` lokal.

**Lokasi:** [ui/app.js](../ai-orchestrator/ui/app.js), pembacaan stream baris 1422, normalisasi CR/LF baris 1428, finalisasi baris 1471 dan `resolveCompletionDisplay` baris 840.

Event `done` normal terbaca. Ketika `CR` dan `LF` terbagi di dua chunk, event `done` hilang dan ringkasan akhir tidak tampil, tetapi label tetap “Desain selesai”. EOF tanpa event terminal juga menghasilkan label yang sama.

**Perbaikan:** gunakan parser SSE yang mempertahankan state CR/LF lintas chunk, flush decoder saat EOF, dan wajibkan event terminal sebelum menampilkan sukses. Uji fragmentasi pada setiap batas byte.

### A08 — Batas dan validasi unggahan gambar belum ditegakkan backend

**Status:** pembacaan penuh dan batas yang hilang diperiksa dari sumber; penerimaan payload bukan gambar direproduksi langsung.

**Lokasi:** [server.py](../ai-orchestrator/server.py), `decode_uploaded_image` baris 314 dan `await img.read()` baris 1469. Batas enam gambar hanya ada di antarmuka.

Backend membaca seluruh file ke memori dan menerima label MIME/ekstensi tanpa memverifikasi format gambar. Byte teks biasa dengan nama `.png` diterima sebagai `image/png`. Belum ada batas aplikasi untuk ukuran total byte, jumlah gambar yang setara UI, atau jumlah piksel.

**Dampak:** penggunaan memori/disk tidak terkendali, pesan gagal ke provider, serta file sampah tersimpan sebagai gambar. Audit tidak mengirim unggahan besar ke backend nyata.

**Perbaikan:** batasi jumlah dan ukuran di server, validasi signature/decode gambar, periksa dimensi/piksel dan hentikan pembacaan setelah batas tercapai.

### A09 — Konfigurasi 9Router diubah meskipun auto-start dimatikan

**Status:** terkonfirmasi menggunakan database SQLite sementara dan `APPDATA` yang dimock.

**Lokasi:** [server.py](../ai-orchestrator/server.py), `sanitize_ninerouter_combos_sync` baris 507 dan pemanggilnya baris 591.

Sanitasi berjalan sebelum pemeriksaan `auto_start` dan jenis endpoint. Reproduksi dengan `auto_start=False` tetap mengubah urutan/anggota combo `auto` dan menambahkan combo `deepseek(buy)`.

**Dampak:** membuka SIGER CAD dapat mengubah konfigurasi layanan 9Router yang juga dipakai aplikasi lain. Pembuatan combo berbayar tidak membuktikan bahwa biaya telah dikeluarkan.

**Perbaikan:** sanitasi harus opt-in dan dibatasi pada konfigurasi milik SIGER CAD; jangan menulis database provider ketika integrasinya dinonaktifkan.

### A10 — Validasi Host belum melengkapi pemeriksaan Origin

**Status:** penerimaan request terkonfirmasi; eksploitasi browser jarak jauh belum dibuktikan.

**Lokasi:** [server.py](../ai-orchestrator/server.py), middleware baris 1059.

Request ASGI dengan Host yang tidak dipercaya dan tanpa Origin dapat membaca chat demonstrasi dengan HTTP 200; Origin dari host yang sama justru ditolak 403. Ini sesuai kode yang hanya memeriksa Origin jika ada. Endpoint lokal juga belum memakai token sesi.

**Dampak:** batas akses tidak boleh dianggap lengkap hanya karena bind loopback dan pemeriksaan Origin. Kemungkinan penyalahgunaan lewat browser bergantung pada perilaku browser/jaringan dan belum diuji.

**Perbaikan:** validasi Host localhost/127.0.0.1 serta pertimbangkan token sesi lokal. [Dokumentasi resmi Starlette](https://www.starlette.io/middleware/#trustedhostmiddleware) menjelaskan validasi Host sebagai perlindungan tersendiri.

### A11 — Workflow CI tidak berada di root repository

**Status:** terkonfirmasi dari root Git dan daftar file yang dilacak.

**Lokasi:** [cad-engine/.github/workflows/ci.yml](../cad-engine/.github/workflows/ci.yml).

Satu-satunya workflow berada di dalam `cad-engine/.github/workflows`, sedangkan root Git adalah proyek SIGER CAD. GitHub mencari workflow di `.github/workflows` pada root repository. [Dokumentasi GitHub](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflows).

**Dampak:** workflow ini tidak otomatis berjalan sebagai CI repository induk. Isinya juga belum menjalankan regresi orchestrator/UI. Memindahkannya tanpa menyesuaikan path `global.json`, tools dan working directory juga belum cukup.

**Perbaikan:** buat workflow root dengan working directory eksplisit untuk tiap komponen dan jalankan tes Python, DOM, serta unit C# offline.

### A12 — Suite Python penuh belum lulus dan sebagian fixture tidak terisolasi

**Status:** terkonfirmasi; 192 tes, 8 gagal dan 2 error.

Tujuh kegagalan dan dua error sudah tercatat pada baseline sebelumnya. Kegagalan tambahan pada tes concurrent request muncul ketika folder runtime belum dipilih: tes mengharapkan pesan “masih berjalan”, tetapi menerima pesan wajib memilih folder. Ini belum membuktikan penguncian concurrent request rusak; fixture tersebut tidak mengatur semua prasyaratnya.

Error lain mencakup fake response yang habis (`StopIteration`) dan akses `await_count` pada `list`. Kegagalan mencakup ekspektasi retry/budget, finalisasi plan dan handoff provider. Tidak semuanya dapat diperlakukan sebagai bug produk atau diabaikan sebagai tes lama tanpa rekonsiliasi.

**Lokasi:** [test_orchestrator_optimizations.py](../ai-orchestrator/test_orchestrator_optimizations.py), antara lain tes concurrent request di sekitar baris 3259; rincian ada di log audit.

**Perbaikan:** isolasikan storage/environment/provider pada setiap tes; selaraskan kontrak yang disengaja; baru gunakan suite penuh sebagai gate rilis.

### A13 — Instalasi belum sepenuhnya dapat direproduksi pada komputer lain

**Status:** terkonfirmasi melalui konfigurasi; kegagalan instalasi pada komputer kedua belum diuji.

**Lokasi:** [requirements.txt](../ai-orchestrator/requirements.txt), seluruh paket memakai batas versi minimum; [SigerCadAddin.csproj](../sw-addin/SigerCadAddin.csproj), default `SolidWorksApiDir` baris 12 menggunakan drive/lokasi spesifik komputer pengembang.

Instalasi Python yang berbeda tanggal dapat menghasilkan kombinasi versi berbeda. Build add-in mengandalkan path `D:\Program Files\...` jika tidak diberi override, sedangkan mesin lain bisa memasang SOLIDWORKS di lokasi lain. Proyek engine sudah memiliki deteksi registry yang lebih baik.

**Perbaikan:** simpan lock/constraints hasil validasi, dokumentasikan versi runtime yang diuji, dan samakan deteksi lokasi interop add-in dengan engine. Hasil `pip check` dan audit NuGet yang baik tidak membuktikan seluruh versi masa depan akan kompatibel atau bebas kerentanan.

## Urutan penanganan yang disarankan

1. Batasi pembacaan file cache (A01), lindungi pemulihan riwayat (A02), dan hilangkan mutasi dari tool baca (A03).
2. Seragamkan transaksi simpan part/assembly/drawing, larangan overwrite desain baru dan status selesai (A04–A05).
3. Batasi penghentian proses ke proses yang benar-benar dimiliki add-in (A06).
4. Perbaiki transport/validasi input/isolasi provider (A07–A10), lalu aktifkan gate CI dan instalasi yang reproducible (A11–A13).

Tidak ada kode aplikasi yang diperbaiki dalam audit ini. Pemeriksaan persetujuan otomatis menolak penghapusan satu direktori sementara berisi database audit dengan alasan “blocked by policy”; direktori tersebut dibiarkan, tanpa data proyek pengguna.
