# Audit pembacaan gambar teknik 5.7.1

Kasus reproduksi: bracket kuping berpengaku pada Modeling Practice Drawing 93.
Pengujian dilakukan dengan provider 9Router, model `cx/gpt-6-luna`, reasoning medium,
dan SOLIDWORKS native. Ini bukan benchmark semua model/gambar atau semua provider.

## Masalah dan perbaikan

- Pembacaan awal pernah menafsirkan ukuran pusat 60 dari atas alas, menambahkan
  tebal 10, lalu membuat tinggi total 85. Pemeriksaan envelope terhadap angka hasil
  pembacaan itu sendiri tidak mendeteksi kesalahan sumber.
- Sebelum membuat bracket yang didukung, pembacaan terpisah kini menelusuri kedua
  ujung garis ekstensi tanpa menerima angka kandidat. Posisi pusat/atas/bawah alas
  dari tampak depan diperiksa terhadap rasio tebal alas. Pada reproduksi hasil lama,
  pemeriksaan ini mengoreksi pusat 70 menjadi 60 dan tinggi total 85 menjadi 75.
  Ukuran tidak di-hardcode; tes meliputi skala berbeda serta datum dari atas alas.
- Profil terbuka/berpotongan diperiksa sebelum API ekstrusi. Profil kuping dan akar
  memakai busur eksak; rusuk segitiga dihitung dari sudut dan datum. Lubang pada
  plane memerlukan pusat eksplisit. Plate utama ditempatkan dengan dasar Y=0.
- Untuk keluarga bracket yang cocok, kompilasi keenam fitur berjalan secara
  deterministik. Pemeriksaan akhir memakai B-Rep/volume native; kritik visual bebas
  tidak boleh mengganti ukuran sumber yang sudah dibuktikan.
- Retry setelah kegagalan pembacaan tetap memakai V5. Checkpoint bracket lama tanpa
  audit datum dibaca ulang ke dokumen baru, bukan dilanjutkan sebagai model terverifikasi.
- Pilihan klarifikasi tetap berupa kartu berurutan dalam chat, opsi AI dengan badge
  rekomendasi bila didukung, dan jawaban manual. Pertanyaan kosmetik/tidak kritis
  dikeluarkan oleh aturan pembacaan; uji baru gambar ini tidak membutuhkan klarifikasi.

## Bukti pengujian

Uji segar tidak memakai cache respons AI: dua panggilan AI (ledger dan datum),
enam fitur CAD, 52 panggilan tool, 103,8 detik total. Ledger 28,56 detik; audit
datum 10,67 detik. Chunk pertama ledger 2,3 detik, audit 8,7 detik. Angka durasi
berasal dari satu sesi, bukan jaminan waktu proses berikutnya.

Hasil native: 72 × 75 × 35 mm, satu solid body, volume 42.735,6 mm³,
rebuild 0 error, penyimpanan terverifikasi. Pemeriksaan diameter/pusat ketiga bore,
radius kepala/akar/sudut depan, datum step, tebal batang/kepala, sudut rusuk,
serta volume analitik lulus. Screenshot akhir sudah diperiksa; orientasi isometrik
native menunjukkan sisi belakang, sehingga rusuk tengah tampak dari sisi sebaliknya
dibanding isometrik sumber.

Artefak lokal:

- `ai-orchestrator/.cache/audit-luna-d93/Bracket_kuping_berpengaku_gambar_93.SLDPRT`
- `ai-orchestrator/.cache/audit-luna-d93/events.json` (receipt, timing, source audit)
- `ai-orchestrator/.cache/audit-luna-d93/responses.json` (respons AI segar)
- `ai-orchestrator/.cache/screenshots/shot_1796541809_d1baa6.png`

Tes penuh: 555 tes, OK, 1 skipped; DOM kartu klarifikasi dan alur proyek lulus.
Setelah penambahan guard retry lama dan versi capability, tes sasaran dijalankan
kembali: 47 tes lulus; lihat log `ai-orchestrator/.cache/audit-targeted.log`.

## Aktivasi dan batas cakupan

Pemeriksaan API pada akhir audit masih melaporkan backend aktif 5.7.0. Kode di disk
adalah 5.7.1 dengan capability `drawing_datum_audit=1`. Panel terbaru menahan upload
gambar ke backend yang belum memuat perbaikan. Muat ulang add-in melalui SOLIDWORKS
Tools > Add-Ins, lalu pastikan endpoint `/api/capabilities` melaporkan 5.7.1.
Restart otomatis sebelumnya ditolak pemeriksaan persetujuan otomatis; proses aktif
tidak dihentikan melalui cara lain.

Audit datum independen dan verifikasi B-Rep terperinci saat ini khusus keluarga
bracket yang didefinisikan di `ribbed_bracket.py`. Bentuk lain memakai pipeline
umum dan audit visual. Gambar dengan datum yang benar-benar tidak terbaca atau
proyeksi yang tidak konsisten tetap dapat berhenti untuk pembacaan ulang/klarifikasi.
Kelulusan kasus ini tidak membuktikan akurasi semua gambar teknik.
