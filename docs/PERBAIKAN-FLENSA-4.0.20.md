# Perbaikan kasus flensa 4.0.20

Kasus sumber: gambar satu flensa, tiga lubang Ø6 pada PCD Ø50, kontur Ø75/Ø60, poros berulir M30×2.5, dan ukuran aksial 40/32/20/3 mm. Laporan aktual gagal dengan pesan D18 (rantai dimensi) dan G3 (quantity). Pengujian dilakukan terhadap laporan gagal, gambar asli, dan jawaban yang telah tersimpan, bukan gambar washer sederhana dari audit sebelumnya.

## Perbaikan yang dibuktikan

- Satu objek pattern dan tiga instance lubang memiliki arti berbeda. `quantity:1` pada node pattern dinormalisasi menjadi count callout yang terbukti. Quantity lain yang bertentangan tetap ditolak.
- Anak pola dapat mewarisi count/posisi dari parent pola yang sama, pada komponen dan sumbu yang sama. Tidak mengambil count dari node yang tidak berhubungan.
- Salinan satu ukuran yang sama memakai identitas aritmetika (sum satu referensi), dengan nilai dan jenis yang tetap cocok. Nilai salah atau matematika salah tetap ditolak dan error menyebut input/perhitungannya.
- Label fitur bebas yang sama untuk baseline 32 dan 20 pada satu tampak tidak lagi dianggap konflik antar tampak. ID dimensi dan referensi geometrinya tetap terpisah.
- Draft sumber yang kini lolos pemeriksaan lokal dapat dipakai kembali untuk gambar yang sama. Draft tetap menjalani review gambar bersama jawaban terbaru; tidak diberi status verified hanya karena diambil dari cache.
- Setelah review menemukan bentuk yang salah, tool `repair_technical_drawing_plan` memperbaiki geometry/blueprint tanpa menulis ulang tabel ukuran valid. Penambahan dimensi membutuhkan ID baru dengan bukti; penimpaan ID sumber ditolak.
- Pertanyaan sumber tentang apakah Ø20 tembus tidak membatalkan keputusan pengguna yang sudah diterapkan sebagai through_hole. Ketidaksesuaian rencana aktual (misalnya masih buntu), lubang lain, dan kesalahan kontur tidak disembunyikan.
- Tes unggahan yang memakai mock storage tidak lagi memanggil save pada singleton riwayat nyata.

Fixture `tests/fixtures/flange_confirmed_reading.json` menyimpan struktur laporan gagal tanpa ID chat atau path pengguna. Tes regresi memeriksa pola, identitas, count palsu, komponen lain, label baseline, cache gambar lain, review wajib, keputusan tembus, dan penolakan penimpaan sumber.

## Hasil uji gambar asli dan batasnya

Laporan asli yang berhenti pada G3 kini lolos validasi lokal sampai awaiting_review tanpa mengubah angka sumber. Uji provider nyata terhadap gambar asli juga mengungkap kesalahan bentuk yang belum terwakili oleh pengujian sederhana: recess/rongga flange terlewat, pola belum tersusun sebagai lubang sumber lalu pola, serta ketegangan antara rekomendasi lama dan detail sumber.

Sesudah koreksi metadata dan patch, salah satu hasil nyata mencapai needs_clarification dengan pertanyaan spesifik mengenai ketebalan lokal lubang Ø6 (3 atau 8 mm), bukan error internal D18/G3. Artefak ada di `D:\ProgramData\SIGERCAD\BuildCache\Readiness\FLANGE_FIX_03dab53c`. Hasil ini **belum membuktikan model flensa berhasil dibuat atau akurat**; tidak ada pembuatan CAD pada rangkaian baca/review ini. Pemilihan prioritas gambar asli versus rekomendasi AI yang sebelumnya disetujui telah ditanyakan kepada pengguna dan belum diubah sepihak.

Karena itu, versi ini memperbaiki kegagalan validasi dan mekanisme koreksi, tetapi tidak boleh disebut bukti kesiapan untuk seluruh gambar atau bukti keberhasilan model flensa. Riwayat kegagalan lama dipertahankan. Perbaikan berikutnya terhadap interpretasi profil harus diuji lagi setelah prioritas sumber ditetapkan.
