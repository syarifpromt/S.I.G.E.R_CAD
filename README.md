<div align="center">
  <img src="assets/logo.png" alt="Logo S.I.G.E.R. CAD" width="140" />
  <h1>S.I.G.E.R. CAD</h1>
  <p>
    <strong>Asisten Desain SOLIDWORKS Berbasis AI &amp; Platform Orkestrasi MCP</strong>
  </p>
  <p>
    <strong>Orkestrator 5.8.0</strong>
  </p>
  <p>
    Dibuat oleh <strong>Syarif Hidayatullah</strong> — Institut Teknologi Sumatera (ITERA)
  </p>
  <p>
    Mengintegrasikan orkestrator AI multi-provider, mesin SOLIDWORKS MCP bertipe kuat (<em>typed COM API</em>), dan add-in Task Pane WebView2 native di dalam SOLIDWORKS untuk mengotomasi pemodelan 3D CAD, assembly, drawing, ekspor, serta alur kerja rekayasa.
  </p>
</div>

---


Pembaruan 5.8.0: [benchmark 1—Drawing 13](benchmarks/01_Drawing_13_Bracket/RESULTS.md)
lulus dua uji segar melalui endpoint chat aplikasi, memakai GPT-6 Luna di 9Router.
Pembacaan dimensi dipisahkan dari konstruksi parametrik dinding tangen, datum diperiksa
dari garis potongan asli, dan fitur hasilnya diukur secara native. Waktu pemodelan
rata-rata 93,2 detik dibanding log lama 239,5 detik; satu panggilan AI dibanding lima.
Benchmark 2–5 menunggu persetujuan pengguna. Kelulusan ini bukan jaminan semua gambar.

Pembaruan orkestrator V5 (5.7.2): retry menyimpan checkpoint fitur dan memeriksa kecocokan
kondisi dokumen sebelum melanjutkan. Pemulihan lokal dibatasi dua percobaan dan hanya
membersihkan fitur parsial yang dibuat setelah checkpoint. Jika checkpoint tidak cocok,
retry memakai dokumen pemulihan terpisah. Sesi lama tanpa checkpoint tetap dapat dibuka.
Pembacaan gambar menyimpan bukti dimensi dan parameter sumber yang dikunci; ukuran ambigu
ditanyakan melalui chat. Verifikasi gambar memeriksa urutan sumbu X/Y/Z, kelengkapan fitur,
telemetri solid, serta mengaudit ulang hasil penyempurnaan visual. Ukuran fitur lokal yang
belum didukung pengukuran native tetap membutuhkan pemeriksaan terhadap gambar sumber.
Untuk gambar bracket berpengaku dengan datum potongan yang cocok, AI membaca dimensi sumber
kemudian Python membangun profil, lubang, step, bahu, dan rusuk secara deterministik. Pemeriksaan
akhir memakai B-Rep native untuk diameter/pusat bore, radius, posisi step, tebal, sudut, dan
volume analitik. Bentuk lain tetap menggunakan pipeline umum dan audit visual. Retry setelah
pembacaan gagal tetap memakai engine V5, termasuk ketika AST belum terbentuk.
Tinggi pusat kuping diperiksa terpisah dari ledger awal dengan menelusuri kedua ujung garis
ekstensi dan posisi proyeksi terhadap tebal alas. Checkpoint bracket lama tanpa pemeriksaan
datum dibaca ulang ke dokumen baru. Pemeriksaan ini khusus keluarga bracket yang didukung;
bukan jaminan pembacaan semua jenis gambar.
Versi 5.7.2 juga memakai circular pocket pada datum untuk pembesaran lubang dangkal
koplanar, sehingga counterbore setelah lubang tembus tidak mencari muka di pusat
yang sudah kosong. Lihat [hasil reproduksi Drawing 13](docs/PERBAIKAN-COUNTERBORE-5.7.2.md).
Backend harus dijalankan ulang untuk memuat server 5.8.0 secara utuh; revisi pipeline
yang dimuat lewat hot reload tercatat pada event engine. Versi dan kemampuan API
terlihat dalam respons status.

## Ringkasan

**S.I.G.E.R. CAD** menghubungkan Large Language Model (LLM) modern dengan sesi **SOLIDWORKS** yang sedang berjalan melalui **Model Context Protocol (MCP)**. Alih-alih menghasilkan makro yang rapuh secara membabi buta, orkestrator AI memeriksa geometri model, menjalankan panggilan COM API bertipe melalui STA dispatcher khusus, memverifikasi hasil rebuild fitur, dan menampilkan progres serta pratinjau viewport secara *real-time* langsung di dalam SOLIDWORKS.

### Kemampuan Utama

- **Add-in Task Pane Native SOLIDWORKS (`sw-addin`)**: Menanamkan Web UI langsung di dalam SOLIDWORKS menggunakan Microsoft WebView2 dan mengelola siklus hidup backend lokal secara otomatis.
- **Orkestrator AI Multi-Provider (`ai-orchestrator`)**: Backend FastAPI + *streaming* SSE yang mendukung 9Router (gateway lokal), DeepSeek, SandBase, OpenRouter, dan Gemini dengan *failover* otomatis serta rotasi API key.
- **Mesin SOLIDWORKS MCP (`cad-engine`)**: Server MCP berbasis C# yang mengendalikan SOLIDWORKS COM API (katalog **166 tool**) dengan keamanan tipe saat kompilasi, *rollback* otomatis jika fitur gagal, pencarian entitas geometris, dan tangkapan layar viewport langsung.
- **Keamanan Local-First**: Server hanya bind ke `127.0.0.1`, memvalidasi *origin* browser, dan menjaga seluruh API key tetap terisolasi di `.env`.

---

## State gating & planner (pasca 4.0.22)

Agen hanya menerima tool yang sah untuk state SOLIDWORKS aktif (`NO_DOC`, `PART_IDLE`, `IN_SKETCH`, `ASSEMBLY_IDLE`), wajib mengirim rencana fitur JSON yang divalidasi Python sebelum geometri, lalu mengeksekusi satu tahap per siklus. Hasil tool memuat ringkasan state, dan error identik berulang memicu rollback serta instruksi perbaikan. Mode otomatis tanpa pertanyaan tetap berlaku. Lihat [state gating dan planner](docs/STATE-GATING-PLANNER.md).

## Perubahan 4.0.22

Alur aktif kini otomatis penuh untuk teks dan gambar. Pertanyaan dan konfirmasi desain, pilihan assembly serta pertanyaan lanjutan dihapus dari alur chat. AI memilih detail yang kurang dan struktur model, mencatat asumsi, lalu membuat serta menyimpan model. Pipeline tabel dimensi/konfirmasi 4.0.21 tidak dipakai pada alur aktif. Pemeriksaan native CAD dan keberhasilan penyimpanan tetap berjalan. Lihat [mode otomatis](docs/MODE-OTOMATIS-4.0.22.md).

## Perbaikan 4.0.21 (riwayat, digantikan mode otomatis)

Alur gambar kini mengumpulkan pertanyaan hanya untuk data sumber yang kurang atau ambigu. Semua jawaban dicatat, diterapkan ke spesifikasi yang sama, lalu diteruskan ke CAD tanpa membuka ulang pertanyaan. Kesalahan rencana AI dikoreksi secara internal. Pemeriksaan visual bentuk dipisahkan dari bukti ukuran native. Lihat [alur konfirmasi dan hasil pengujian](docs/ALUR-KONFIRMASI-4.0.21.md).

## Perbaikan 4.0.20

Penanganan jumlah instance pola, pewarisan bukti pola, label dimensi baseline, dan salinan dimensi diperbaiki berdasarkan laporan flensa yang benar-benar gagal. Koreksi geometri kini memakai patch dengan ukuran sumber terkunci. Keputusan lubang tembus yang telah diterapkan tidak ditanyakan ulang hanya karena interpretasi sumber berbeda. Draft tetap memerlukan review gambar. Lihat [hasil dan batas perbaikan kasus flensa](docs/PERBAIKAN-FLENSA-4.0.20.md).

## Apa yang Baru di Versi 4.0.19

- **Pemulihan Runtime dan Riwayat Desain**: Penyambungan ulang MCP mempertahankan permintaan baru; penutupan stream melepas status sibuk dan menyimpan progres. Gambar lama tidak terbawa ke desain teks baru atau retry-nya. Perpindahan/penghapusan chat saat CAD berjalan dibatasi, klik kirim ganda saat pembuatan chat dicegah, dan memo memakai pesan pengguna yang sebenarnya. Lihat [audit 4.0.19](docs/AUDIT-4.0.19.md).

- **Verifikasi Alur Teks dan Gambar**: Uji langsung membuat part dari teks, part dari gambar teknik, ulir fisik, dan assembly dua komponen sampai file tersimpan. Permintaan tanpa material tidak lagi memicu kewajiban material. Potongan tembus dari datum tengah pada solid tunggal memakai kedua arah bila geometri dan intent mendukungnya. Lihat [hasil dan batas verifikasi](docs/KESIAPAN-4.0.18.md).

- **Penyelarasan Referensi Dimensi**: Referensi fitur yang sudah ada pada tabel sumber dilengkapi otomatis ke parameter rencana setelah nilai sumber tervalidasi. Nilai yang bertentangan tetap ditolak. Catatan EQUI-SP dapat dibuktikan dari count, catatan sudut, atau callout lubang yang terhubung ke pola yang sama; tidak mengambil catatan dari komponen/pola lain. Error tidak lagi memaksa pembacaan ulang hanya untuk menyalin data yang sudah tersedia.

- **Pemulihan Spesifikasi Gambar**: Tabel ukuran yang sudah terbaca tidak dibuang ketika AI melewatkan blueprint; tahap pelengkap menyusun rencana dari data tersebut sebelum validasi dan review gambar. Retry mendapat laporan yang gagal beserta errornya. Catatan EQUI-SP mendukung derivasi sudut 360/jumlah, crop piksel asli juga membantu gambar ringkas bertampak ganda, dan log menjelaskan bagian validasi yang gagal.

- **Jawaban Klarifikasi Dipertahankan**: Konfirmasi mengirim jawaban lengkap, bukan hanya label tombol. Keputusan disimpan per desain, dimuat kembali di luar batas riwayat pendek, dan percakapan lama dapat dipulihkan dari kartu pertanyaan/jawabannya. Pertanyaan yang sama persis ditolak secara internal agar AI menerapkan jawaban yang sudah ada. Isian kosong tidak berubah menjadi asumsi standar.

- **Rekomendasi Jawaban Klarifikasi**: Pertanyaan gambar menyediakan jawaban spesifik, alasan singkat dan satu label **Rekomendasi AI**, ditambah isian sendiri. Usulan baru menjadi persetujuan pengguna setelah dikirim; detail yang tidak memiliki bukti cukup meminta gambar/ukuran lebih jelas. Rekomendasi dihasilkan dalam panggilan baca/review yang sama.

- **Urutan dan Pemulihan Eksekusi**: Format dan ketersediaan seluruh langkah batch diperiksa sebelum CAD dijalankan. Kegagalan eksekusi menghentikan perintah berikutnya dalam respons AI yang sama, dengan laporan langkah yang dilewati untuk melanjutkan dari kegagalan. Sketch tidak boleh terbawa antar dokumen; part yang berubah wajib disimpan ulang sebelum berpindah. Rencana gambar memeriksa urutan induk–turunan dan nomor tahap. Lihat [aturan dan pengujian eksekusi](docs/URUTAN-EKSEKUSI.md).

- **Dimensi Terhubung ke Bentuk Lokal**: Pembaca gambar memetakan profil, hub/web, lubang bertingkat, keyway, segmen poros, pola dan ulir ke bukti dimensi sumber serta tahap CAD. Sudut dan jumlah fitur memakai satuan tersendiri. Dimensi yang berubah, bentuk yang terlewat dalam rencana, dan konflik geometri dasar ditolak sebelum CAD. Gambar teknik tidak lagi memakai pembacaan siluet foto; halaman padat beresolusi tinggi mendapat maksimal dua crop piksel asli untuk membantu vision membaca detail. Lihat [alur dan batas pengujian](docs/PEMBACAAN-GAMBAR-TEKNIK.md).

- **Pembacaan Gambar Sebelum CAD**: Analisis awal menggabungkan jumlah komponen, tampak/potongan, angka sumber dan blueprint. Rantai dimensi serta unit diperiksa, lalu spesifikasi dibandingkan kembali dengan gambar dalam panggilan AI terpisah. Hasil yang jelas disimpan per gambar dan langsung didaftarkan setelah konfirmasi; ukuran kritis yang belum jelas ditanyakan sebelum membuat geometri. Gambar asli tidak dikirim ulang di setiap iterasi CAD setelah iterasi pertama, tetapi tetap dipakai untuk pemeriksaan visual akhir. Lihat [alur dan bukti pengujian](docs/PEMBACAAN-GAMBAR-TEKNIK.md).

- **Dimensi Setiap Komponen**: Assembly dari gambar wajib memiliki tabel ukuran tiap jenis part. Hasil `model_info` part diperiksa sebelum penyimpanan, sehingga bounding box assembly tidak menggantikan pemeriksaan komponen. Ketidaksesuaian dimensi menghalangi penyelesaian. Pemeriksaan ini membandingkan envelope dengan spesifikasi yang dideklarasikan AI; bukan pengesahan seluruh ukuran lokal atau kebenaran pembacaan gambar.

- **Pemeriksaan Gambar dan Ulir**: Konfirmasi assembly mempertahankan gambar untuk pemeriksaan visual akhir. Ketidaksesuaian visual tetap menggagalkan status selesai setelah batas revisi; ulir fisik yang dideklarasikan diperiksa terhadap eksekusi `feature_thread` pada komponen, pitch dan panjang yang tepat. Batch mendukung `sketch:"$last_sketch"`. Lihat [inspeksi crank dan batas verifikasi](docs/INSPEKSI-CRANK-2026-12-03.md).

- **Refresh Mempertahankan Proyek**: Folder dan chat aktif tetap tersedia saat panel di-refresh atau backend dimulai ulang dalam sesi SOLIDWORKS yang sama. Folder baru dikosongkan ketika SOLIDWORKS dibuka sebagai proses baru; riwayat proyek tetap tersimpan.

- **Perbaikan 13 Temuan Audit**: Akses cache dibatasi, riwayat memiliki backup/pemulihan, tool baca tidak memicu autosave, part/drawing disimpan tanpa menimpa desain lain, dan kegagalan simpan menghalangi status selesai. Parser streaming, validasi unggahan, isolasi 9Router, Host API, startup add-in dan CI juga diperketat. Lihat [status perbaikan audit](docs/AUDIT-FIXES-2026-12-03.md).

- **Autosave Assembly Terverifikasi**: Setelah pemeriksaan lulus, file `.SLDASM` otomatis disimpan di folder proyek dengan nama assembly yang ditentukan AI. Penyimpanan mengikat dokumen assembly yang benar dan memeriksa keberadaan file yang tidak kosong sebelum task terakhir selesai. File proyek diperbarui di tempat; benturan nama dengan file lain memakai akhiran angka. Jika simpan gagal, gunakan **Coba lagi** untuk melanjutkan progres tanpa membuat ulang komponen.

- **Ekspansi Katalog ke 165 Tool SOLIDWORKS MCP**: Penambahan dukungan inspeksi dependensi dokumen (`DependencyService` / `doc_dependencies`) dan *rename* konfigurasi/properti (`PropertiesService.Rename`).
- **Alur Kerja &amp; Verifikasi Assembly Lengkap** (`assembly_workflow.py`, `assembly_verification.py`): Deteksi komponen tersimpan, konfirmasi *workflow* assembly, serta opsi lanjutan BOM (`asm_bom`) dan *exploded view* (`asm_explode`).
- **Pratinjau Gerak Kinematik Berbasis Mate** (`assembly_motion.py`): Render pratinjau gerak 2–36 frame pada dimensi mate dengan pemulihan dimensi asli secara otomatis.
- **Audit Kemampuan &amp; Ringkasan Hasil Kerja** (`capabilities.py`, `completion_feedback.py`, [SOLIDWORKS-CAPABILITIES.md](docs/SOLIDWORKS-CAPABILITIES.md)): Inventaris 14 keluarga fitur terhadap matriks SOLIDWORKS 2025 via `GET /api/capabilities` serta ringkasan operasi CAD dalam bahasa yang mudah dipahami.
- **Stabilitas Startup &amp; Responsivitas**: Optimasi waktu respons `/api/state` di `server.py` dan peningkatan timeout `HttpClient` di `BackendProcessManager.cs` menjadi 8 detik agar koneksi awal add-in di SOLIDWORKS lebih andal.

---

## Arsitektur

```
┌─────────────────────────────────────────────────────────────┐
│                    SOLIDWORKS Desktop                       │
│  ┌───────────────────────────────────────────────────────┐  │
│  │  sw-addin (C# .NET 4.8 + WebView2 Task Pane)          │  │
│  └──────────────────────────┬────────────────────────────┘  │
└─────────────────────────────┼───────────────────────────────┘
                              │ HTTP / SSE (127.0.0.1:8765)
                              ▼
┌─────────────────────────────────────────────────────────────┐
│  ai-orchestrator (Python FastAPI + SSE + Multi-LLM Router)  │
└─────────────────────────────┬───────────────────────────────┘
                              │ MCP (stdio)
                              ▼
┌─────────────────────────────────────────────────────────────┐
│  cad-engine (C# SOLIDWORKS MCP Server / Typed COM API)      │
└─────────────────────────────┬───────────────────────────────┘
                              │ COM (STA Thread)
                              ▼
                   Sesi SOLIDWORKS Aktif
```

---

## Struktur Repositori

| Direktori | Teknologi | Deskripsi |
|---|---|---|
| [`ai-orchestrator/`](ai-orchestrator/) | Python, FastAPI, SSE, MCP | Loop agen AI, manajemen prompt, *failover* multi-LLM, alur assembly, penyimpanan sesi, dan Web UI (`ui/`). |
| [`cad-engine/`](cad-engine/) | C# (.NET) | Server SOLIDWORKS MCP (`SolidWorksMcp.slnx`) beserta unit test, live test, dan dokumentasi API. |
| [`sw-addin/`](sw-addin/) | C# (.NET Framework 4.8, x64) | Add-in COM SOLIDWORKS (`SigerCadAddin.csproj`), host Task Pane WebView2, dan skrip registrasi PowerShell. |
| [`docs/`](docs/) | Markdown | Dokumentasi audit kapabilitas SOLIDWORKS 2025 ([`SOLIDWORKS-CAPABILITIES.md`](docs/SOLIDWORKS-CAPABILITIES.md)). |
| [`assets/`](assets/) | PNG / WebP | Aset logo dan branding proyek. |

---

## Prasyarat

- **Sistem Operasi**: Windows 10 / 11 (x64)
- **CAD**: SOLIDWORKS terpasang (beserta assembly interop `SOLIDWORKS\api\redist`)
- **Python**: Python 3.10+
- **.NET**: .NET SDK (untuk `cad-engine`) &amp; .NET Framework 4.8 Developer Pack (untuk `sw-addin`)
- **Runtime**: Microsoft Edge WebView2 Runtime

---

## Panduan Instalasi &amp; Menjalankan

### 1. Konfigurasi Environment Variables

Salin file contoh environment lalu isi API key Anda:

```powershell
cd ai-orchestrator
Copy-Item .env.example .env
```

Edit `ai-orchestrator/.env` dan isi minimal satu provider (misalnya `NINEROUTER_API_KEY`, `DEEPSEEK_API_KEY`, atau `SANDBASE_API_KEY`).

Konfigurasi combo 9Router dipertahankan secara default. `SIGER_MANAGE_ROUTER_CONFIG=true` mengizinkan pemeliharaan combo `SIGER_CAD` saja; combo `auto` dan combo berbayar milik pengguna tidak diubah.

> **Catatan:** Jangan pernah melakukan commit file `.env` ke Git. File ini sudah dikecualikan di `.gitignore`.

### 2. Setup AI Orchestrator

```powershell
cd ai-orchestrator
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-lock.txt
pip check
```

### 3. Build CAD Engine &amp; Add-in SOLIDWORKS

Build server MCP:

```powershell
cd cad-engine
dotnet build SolidWorksMcp.slnx -c Release
```

Build Add-in Task Pane SOLIDWORKS (lokasi interop dideteksi dari registry; `SOLIDWORKS_DIR` atau `-p:SolidWorksApiDir=...` dapat digunakan sebagai override):

```powershell
cd ..\sw-addin
dotnet build SigerCadAddin.csproj -c Release
```

### 4. Registrasi Add-in ke SOLIDWORKS (Opsional)

Jalankan PowerShell **sebagai Administrator** untuk mendaftarkan COM add-in ke SOLIDWORKS:

```powershell
cd sw-addin
.\register.ps1
```

Untuk menghapus registrasi:

```powershell
.\unregister.ps1
```

### 5. Menjalankan Server Secara Mandiri (Tanpa Add-in)

Anda juga dapat menjalankan orkestrator langsung dan membuka Web UI lewat browser:

```powershell
.\ai-orchestrator\.venv\Scripts\python.exe .\ai-orchestrator\server.py
```

Lalu buka `http://127.0.0.1:8765`.

---

## Pengujian (Testing)

CI berada di `.github/workflows/ci.yml` pada root proyek. Pemeriksaan offline mencakup suite Python, DOM/streaming, dan unit C#. Uji UI menggunakan `npm ci` lalu `npm test` dari `ai-orchestrator`.

Unggahan dibatasi maksimal enam PNG/JPEG/WebP, 12 MB per gambar, 24 megapiksel, dan 80 MB per request. API hanya menerima Host localhost/127.0.0.1. Jika riwayat rusak, versi backup valid dipulihkan dengan salinan file rusak tetap dipertahankan; tanpa backup valid, startup dihentikan agar riwayat asli tidak tertimpa.

Add-in memakai backend yang sudah berjalan hanya setelah memverifikasi identitas SIGER CAD dan root proyek. Konflik port dengan aplikasi lain ditampilkan tanpa menghentikan proses tersebut. Untuk lokasi add-in khusus di luar struktur build repository, `SIGER_CAD_ROOT` dapat menunjuk root proyek.

Menjalankan test orkestrator &amp; parser SSE (Python):

```powershell
.\ai-orchestrator\.venv\Scripts\python.exe .\ai-orchestrator\test_sse_parser.py
.\ai-orchestrator\.venv\Scripts\python.exe -m unittest .\ai-orchestrator\test_orchestrator_optimizations.py
```

Menjalankan unit test C# untuk `cad-engine`:

```powershell
dotnet test .\cad-engine\tests\SolidWorksMcp.UnitTests\SolidWorksMcp.UnitTests.csproj
```

---

## Catatan Keamanan &amp; Keselamatan

- **Isolasi Loopback**: Server FastAPI hanya berjalan di `127.0.0.1:8765` dan menolak permintaan browser lintas-origin di luar `localhost:8765` / `127.0.0.1:8765`.
- **Kebersihan Kredensial**: File `.env`, riwayat sesi lokal (`ai-orchestrator/data/`), dan cache tangkapan layar (`ai-orchestrator/.cache/`) otomatis diabaikan oleh `.gitignore`.
- **Kehati-hatian CAD Langsung**: Selalu simpan dokumen SOLIDWORKS yang sedang terbuka sebelum menjalankan otomasi agen. Baca [`cad-engine/README.md`](cad-engine/README.md) dan [`cad-engine/SECURITY.md`](cad-engine/SECURITY.md) untuk kebijakan keselamatan CAD selengkapnya.

---

## Pembuat

- **Syarif Hidayatullah** — Institut Teknologi Sumatera (ITERA)

---

## Atribusi &amp; Penafian

- Komponen `cad-engine/` dibangun di atas [`solidworks-mcp`](https://github.com/soheil-mp/solidworks-mcp). Lihat [`cad-engine/LICENSE`](cad-engine/LICENSE) dan [`cad-engine/THIRD-PARTY-NOTICES.md`](cad-engine/THIRD-PARTY-NOTICES.md) untuk detail lisensi.
- **Penafian**: Proyek ini bersifat tidak resmi (*unofficial*) dan tidak berafiliasi, didukung, maupun disponsori oleh Dassault Systèmes. SOLIDWORKS adalah merek dagang terdaftar dari Dassault Systèmes SolidWorks Corporation.
