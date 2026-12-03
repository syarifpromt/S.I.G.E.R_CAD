# Pembacaan gambar teknik — v4.0.11

Alur lama hanya menghitung komponen sebelum konfirmasi assembly. Dimensi dibaca lagi di dalam loop CAD, sehingga salah tafsir tampak/potongan baru diketahui setelah geometri dibuat dan menghasilkan rangkaian koreksi yang mahal.

## Alur baru

1. Panggilan awal membaca komponen sekaligus mengelompokkan gambar teknik, foto produk, atau gambar yang belum dikenali. Foto tetap memakai alur foto; tidak dipaksa mempunyai ukuran teknik.
2. Gambar teknik menghasilkan daftar tampak dan tabel dimensi penting: ID, komponen, fitur, angka/simbol asli, tampak sumber, nilai dalam mm, dan dasar explicit/derived. Angka yang tidak terbaca menjadi pertanyaan, bukan estimasi piksel.
3. Validasi lokal memeriksa angka literal terhadap nilai mm, Ø/R, diameter/pitch M30×2, konversi inch termasuk pecahan, ID unik, konflik antar tampak, dan rantai penjumlahan/pengurangan/radius. Envelope tiap komponen terikat pada ID dimensi sumbernya. Contoh: tinggi total crank = radius hub bawah + jarak pusat + radius boss atas; 150 mm jarak pusat tidak boleh dipakai begitu saja sebagai tinggi total 250 mm. Tebal hub 85 mm tidak boleh diganti 25 mm dengan tetap menunjuk bukti 85.
4. Jika tabel lengkap, satu panggilan AI terpisah menerima gambar asli, tabel dan koreksi pengguna. Pemeriksaan ini membandingkan makna garis dimensi, tampak/potongan, fitur yang terlewat dan susunan komponen. Tidak ada tool CAD pada kedua panggilan preflight. Respons gagal/tidak valid tidak menjadi kelulusan.
5. Spesifikasi yang lolos disimpan pada chat beserta fingerprint gambar dan versi pembaca. Konfirmasi/retry untuk gambar yang sama menggunakannya kembali; gambar berubah, versi pembaca berubah atau jawaban atas detail yang belum jelas memicu pembacaan yang sesuai. Pilihan assembly dan manifest part yang sudah disimpan dipertahankan saat melanjutkan desain.
6. Blueprint didaftarkan otomatis sebelum iterasi CAD. Agen tidak perlu menghabiskan giliran untuk membaca dan mendaftarkannya kembali, dan tidak boleh mengganti dimensi/fitur yang sudah diperiksa agar menerima model salah.
7. Referensi asli tetap disertakan pada permintaan CAD pertama. Setelah itu upload yang sama diganti penanda ringkas pada konteks eksekusi. Screenshot hasil tetap dipertahankan dan pemeriksa visual akhir tetap mendapat data gambar asli. Pemeriksaan rebuild, dimensi part, thread dan assembly tetap berlaku.

Pembacaan meminta urutan fitur yang efisien: profil revolve untuk poros bertingkat, operasi additive sebelum bore/keyway, batch per komponen, dan checkpoint cleanup/rebuild/model_info setelah perubahan yang relevan.

## Bukti pengujian

- **255 tes Python dan tes UI lulus** pada verifikasi rilis. Kedua pilihan assembly/unified diuji; pada pilihan unified, pemeriksaan envelope dan ulir menargetkan satu dokumen gabungan. Nama dokumen direncanakan dengan memperhatikan file lama di folder, tanpa menimpanya.
- Suite offline mencakup salah pilih tebal hub/web, jarak sumbu vs tinggi total, Ø/R, toleransi H7 yang bukan diameter, pitch metric, konversi inch/pecahan, konflik tampak, sumber derivasi yang belum tersedia, gambar berubah, reuse hasil baca, jawaban ukuran tanpa mengunggah gambar ulang, blueprint yang tidak boleh diubah, pembatalan cepat, serta pembacaan dan review tanpa akses CAD.
- Uji payload sintetis 100.000 karakter membuktikan bahwa upload referensi tidak lagi berulang pada permintaan berikutnya; screenshot berbeda tetap ada. Ini pengukuran byte request pada tes, bukan janji percepatan end-to-end.
- Uji baca read-only pada gambar crank asli pengguna selesai **47,2 detik**, mengenali **4 komponen** dan menyalin **13 dimensi**. Hasilnya meminta kejelasan detail potongan pin, mur/washer dan interpretasi garis dimensi, sehingga tidak meneruskan geometri berdasarkan tebakan. Tidak ada operasi CAD dalam uji tersebut. Hasil/log lokal berada di cache yang diabaikan Git.

## Batas

Ini pembacaan berbasis vision AI dengan pemeriksaan sumber dan aritmetika, bukan jaminan OCR/metrologi sempurna. Pemeriksaan terpisah memakai provider pilihan yang sama dan tetap dapat salah; gambar buram tidak mendapatkan informasi baru dari pembesaran. Ketelitian fitur lokal tetap bergantung pada spesifikasi dan hasil CAD yang diperiksa. Waktu CAD lengkap setelah perubahan belum diukur pada generasi model nyata. Model SOLIDWORKS pengguna tidak diubah oleh pengujian pengembangan.
