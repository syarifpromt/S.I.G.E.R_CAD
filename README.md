<div align="center">
  <img src="assets/logo.png" alt="Logo S.I.G.E.R. CAD" width="140" />
  <h1>S.I.G.E.R. CAD</h1>
  <p>
    <strong>Asisten Desain SOLIDWORKS Berbasis AI &amp; Platform Orkestrasi MCP</strong>
  </p>
  <p>
    <strong>Versi 4.0.11</strong>
  </p>
  <p>
    Dibuat oleh <strong>Syarif Hidayatullah</strong> — Institut Teknologi Sumatera (ITERA)
  </p>
  <p>
    Mengintegrasikan orkestrator AI multi-provider, mesin SOLIDWORKS MCP bertipe kuat (<em>typed COM API</em>), dan add-in Task Pane WebView2 native di dalam SOLIDWORKS untuk mengotomasi pemodelan 3D CAD, assembly, drawing, ekspor, serta alur kerja rekayasa.
  </p>
</div>

---

## Ringkasan

**S.I.G.E.R. CAD** menghubungkan Large Language Model (LLM) modern dengan sesi **SOLIDWORKS** yang sedang berjalan melalui **Model Context Protocol (MCP)**. Alih-alih menghasilkan makro yang rapuh secara membabi buta, orkestrator AI memeriksa geometri model, menjalankan panggilan COM API bertipe melalui STA dispatcher khusus, memverifikasi hasil rebuild fitur, dan menampilkan progres serta pratinjau viewport secara *real-time* langsung di dalam SOLIDWORKS.

### Kemampuan Utama

- **Add-in Task Pane Native SOLIDWORKS (`sw-addin`)**: Menanamkan Web UI langsung di dalam SOLIDWORKS menggunakan Microsoft WebView2 dan mengelola siklus hidup backend lokal secara otomatis.
- **Orkestrator AI Multi-Provider (`ai-orchestrator`)**: Backend FastAPI + *streaming* SSE yang mendukung 9Router (gateway lokal), DeepSeek, SandBase, OpenRouter, dan Gemini dengan *failover* otomatis serta rotasi API key.
- **Mesin SOLIDWORKS MCP (`cad-engine`)**: Server MCP berbasis C# yang mengendalikan SOLIDWORKS COM API (katalog **165 tool**) dengan keamanan tipe saat kompilasi, *rollback* otomatis jika fitur gagal, pencarian entitas geometris, dan tangkapan layar viewport langsung.
- **Keamanan Local-First**: Server hanya bind ke `127.0.0.1`, memvalidasi *origin* browser, dan menjaga seluruh API key tetap terisolasi di `.env`.

---

## Apa yang Baru di Versi 4.0.11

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
