# Alur konfirmasi 4.0.21

## Perilaku

1. SIGER CAD membaca gambar dan mencatat dimensi, bentuk, komponen, serta bukti sumber.
2. Pertanyaan hanya mengumpulkan informasi sumber yang ambigu, tidak terbaca atau belum tersedia, beserta rekomendasi jawaban. Kesalahan matematika, pengikatan dimensi atau urutan rencana AI diperbaiki secara internal.
3. Jawaban disimpan sebagai pasangan pertanyaan/jawaban di chat. Jika pengiriman belum lengkap, hanya pertanyaan yang belum dijawab ditampilkan. Pertanyaan desain dan pilihan assembly dapat berada dalam satu kartu.
4. Setelah semua jawaban masuk, status konfirmasi menjadi `resolved`. Tool `finalize_confirmed_design` menerapkan jawaban pada analisis yang sama, melengkapi bukti penerapan setiap jawaban, dan mengunci angka sumber yang telah valid. Pembacaan sumber tidak diulang untuk meminta keputusan yang sama dengan kalimat lain.
5. Pemodelan menggunakan spesifikasi final. Tool pertanyaan tidak disediakan lagi pada tahap ini; panggilan pertanyaan yang tetap dikirim model ditolak secara internal. Retry memakai jawaban tersimpan dan spesifikasi final yang cocok dengan signature jawaban.
6. Pemeriksaan native model dan bentuk visual tetap wajib. Kegagalan CAD atau validasi internal tidak diubah menjadi pertanyaan pengguna, tidak disembunyikan, dan tidak diberi status berhasil.

`design_clarification` menyimpan status, snapshot pertanyaan, receipt jawaban dan penerapannya. `drawing_reading` final menyimpan `clarification_complete`, `answer_signature`, `answer_receipt` dan `answer_applications`. Status ini berlaku pada desain terkait; permintaan desain baru memulai pembacaan baru.

Cache diagnosis global tidak digunakan untuk melanjutkan desain, karena gambar identik dapat berasal dari chat berbeda dengan jawaban atau nama dokumen berbeda. Progres diambil dari analisis chat terkait. Pergantian nama untuk satu part diperbolehkan secara konsisten tanpa mengubah nilai dimensi; pemetaan nama antar komponen assembly tidak ditebak.

## Pemeriksaan eksekusi

- Panjang segmen poros dikompilasi menjadi stasiun kumulatif agar panjang lokal tidak tertukar dengan koordinat akhir.
- Profil stock ulir sederhana diperiksa sebelum dibuat; stock yang jelas lebih pendek daripada panjang ulir terkonfirmasi dikembalikan untuk koreksi internal.
- Pemotongan bore koaksial memakai orientasi sumbu revolve aktual dan frame sketch, sehingga pemilihan nama plane saja tidak dianggap cukup.
- Pemeriksa visual menerima data `model_info` terbaru, hasil rebuild, receipt ulir dan jawaban final. Tugas visual mencocokkan bentuk/topologi; ketiadaan anotasi ukuran pada screenshot bukan cacat bentuk. Pemeriksaan angka native tetap berjalan terpisah.

## Bukti dan batas

Tes regresi mencakup jawaban parsial, pemulihan jawaban lama, pertanyaan dengan kalimat lain, penguncian angka sumber, receipt yang tidak lengkap, larangan pertanyaan setelah konfirmasi, dan data model terbaru pada revisi visual.

Validasi akhir: **368 tes Python lulus**, tes antarmuka lulus, dan `git diff --check` tanpa masalah whitespace. Uji endpoint chat nyata dengan provider dan SOLIDWORKS membuat satu cakram OD60/ID20 tembus, dengan ketebalan sengaja dikosongkan pada gambar. Sistem menanyakan satu pertanyaan, menyimpan jawaban 8 mm, lalu membuat dan menyimpan SLDPRT tanpa pertanyaan kedua. Volume native 20.106,193 mm³ cocok dengan nilai analitik; file 100.407 byte dan `save_verified=true`. Total alur sekitar 80,5 detik; tahap CAD sekitar 41,2 detik. Chat uji terisolasi, dan dokumen uji ditutup sesudah pemeriksaan. Artefak: `D:\ProgramData\SIGERCAD\BuildCache\Readiness\SIGER_FLOW_7d03c283`.

Pada gambar flensa yang sebelumnya berulang, uji provider nyata berhasil memfinalisasi empat jawaban tersimpan dalam satu panggilan, sekitar 79 detik, tanpa pertanyaan tambahan. Artefak: `D:\ProgramData\SIGERCAD\BuildCache\Readiness\FLANGE_FIX_8ac2c03d`.

Ini belum membuktikan seluruh model kompleks berhasil. Uji eksekusi flensa masih menemukan kegagalan verifikasi ulir M30 pada operasi native. Verifikasi ulir tidak dilonggarkan; hasil tersebut tidak diklaim sebagai model tuntas. Perbaikan alur konfirmasi tidak menjamin semua gambar atau fitur SOLIDWORKS berhasil.
