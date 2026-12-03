# Inspeksi hasil crank dan alur SIGER CAD v4.0.9

Inspeksi dilakukan pada gambar referensi, screenshot hasil dan riwayat pengerjaan tersimpan. Tidak ada operasi yang mengubah atau membangun ulang model SOLIDWORKS pengguna.

## Tindak lanjut v4.0.10

Screenshot berikutnya sudah menampilkan ulir fisik dan bore utama terbuka, tetapi masih menunjukkan celah mur/washer serta hub bawah yang tampak tipis. Ukuran nyata belum diukur dari CAD. Sesi tersebut tercatat dihentikan sebelum selesai (`assembly_completed=false`); hasil antara ini belum disahkan pemeriksaan akhir.

Perbaikan v4.0.9 belum mencukupi untuk menjamin dimensi tiap part. v4.0.10 mewajibkan `component_dimensions_mm` untuk setiap jenis komponen pada assembly berbasis gambar. Hasil `model_info` lokal pada part harus cocok dengan spesifikasi (toleransi envelope 0,5 mm) sebelum part boleh disimpan. Pemeriksaan komponen lain/assembly tidak bisa menggantikannya; perubahan part membatalkan pemeriksaan lama. Semua komponen harus diperiksa sebelum status akhir selesai.

Instruksi assembly juga menegaskan bahwa mate konsentris saja tidak menentukan posisi aksial: washer/mur harus memakai mate kontak/distance sesuai gambar. Penyimpanan file tidak membatalkan kelulusan visual karena tidak mengubah geometri.

Verifikasi lanjutan: 230 tes Python lulus. Kasus baru mencakup envelope hub 25 mm yang gagal terhadap spesifikasi 85 mm, dimensi komponen lain yang tidak boleh menggantikan crank, invalidasi setelah perubahan, data bounding box tidak valid, dan penolakan `doc_save` saat dimensi part meleset.

Batas: tabel masih dibaca AI. Envelope yang cocok tidak membuktikan tebal web, bore, shoulder, jarak antar komponen, maupun OCR benar. Pemeriksaan ini mencegah ukuran part berbeda dari spesifikasi yang dideklarasikan; validasi geometri terhadap gambar tetap diperlukan. Model pengguna tidak diubah selama pengembangan.

## Temuan hasil

| Masalah | Bukti dan penyebab |
|---|---|
| Bore utama tertutup sebagian | Bore Ø64 dibuat lebih awal (step 18), kemudian lengan dihapus dan diekstrusi ulang (step 28–44). Ekstrusi lengan melewati bagian bore yang sudah dipotong. Hanya bore pin yang dipotong ulang pada step 56; bore utama tidak. Ini konsisten dengan lubang menyerupai setengah lingkaran pada screenshot. |
| Ketebalan bertingkat disederhanakan | Hub utama, lengan dan boss pin semuanya diberi depth 25 mm. Potongan referensi menunjukkan ketebalan berbeda; dimensi aksial hub bawah 85 mm tidak diwujudkan oleh ekstrusi hub 25 mm tersebut. Tidak dilakukan pengukuran CAD langsung untuk mengesahkan dimensi akhir. |
| Keyway hilang | Referensi menampilkan KEY WAY 20 × 8. Riwayat hanya memotong bore bundar; tidak ada pemotongan tambahan untuk keyway. |
| Ulir tidak dibuat | Tidak ada panggilan `feature_thread` maupun `feature_thread_cosmetic`. Pin Ø30 dinamai `Threaded_End_M30` dan bore mur Ø30 dinamai `Nut_Thread_Bore_M30`. Penamaan tidak membentuk heliks M30 × 2. Ini bukan bukti kegagalan native thread API, karena API tersebut belum dipanggil. |
| Proses lambat | 23 iterasi, 130 panggilan tool, durasi total 776,1 detik. Durasi tool yang tercatat berjumlah 339,04 detik; sisa 437,06 detik mencakup respons AI dan overhead yang tidak dirinci. Ada 5 panggilan gagal: hole, dua nama sketch yang tidak ditemukan, dan dua argumen rotasi assembly tidak valid. Tidak tersedia pengukuran percepatan pada generasi CAD nyata setelah perbaikan. |

## Temuan sistem dan perubahan

1. Server sebelumnya mengirim `has_images=false` ketika pengguna menjawab konfirmasi assembly tanpa mengunggah ulang gambar. Blueprint masih ada di history, tetapi pemeriksaan screenshot/visual akhir mengikuti flag gambar giliran baru. Kini konfirmasi/retry membawa flag dan gambar referensi yang sama, termasuk jika unggahan awal sudah di luar sembilan pesan terakhir.
2. Pemeriksaan visual sebelumnya dapat menganggap proses tuntas setelah dua revisi meskipun `match=false`, atau menganggap pemeriksaan terminal saat provider tertentu gagal. Status pemeriksaan selesai kini dipisahkan dari status lulus. Ketidaksesuaian setelah dua revisi berhenti sebagai error; respons gagal/tidak valid tidak menjadi kelulusan. Hasil analisis blueprint dan pemeriksaan visual disimpan sebagai event agar dapat diaudit.
3. `feature_sequence` dapat mendeklarasikan ulir dengan `component` serta `thread:{size,depthMm}`. Pemeriksaan eksekusi mencocokkan tool ulir fisik yang berhasil pada dokumen, diameter/pitch dan panjang yang dideklarasikan. Silinder bernama ulir atau anotasi kosmetik tidak menggantikan ulir fisik. Bukti eksekusi dipertahankan untuk retry dan dibatalkan saat fitur dihapus/disuppress atau komponen dibuat ulang. Jika pengguna secara eksplisit hanya meminta anotasi, `thread.modelled=false` membedakannya dari ulir fisik.
4. `cad_batch_execute` mendukung `sketch:"$last_sketch"` dari hasil native `sketch_start`/`sketch_finish`, sehingga tidak perlu menebak nomor sketch setelah perbaikan.
5. Normalisasi `asm_insert` membuang transformasi rotasi nol yang tidak mengubah penempatan; pivot nonnol pada rotasi nyata tetap tidak dibuang. Simbol ukuran ulir `×` dinormalisasi menjadi `x`. Timeout Python untuk `feature_thread` menjadi 130 detik agar tidak memotong batas konstruksi native 120 detik pada timeout umum 45 detik.
6. Instruksi pembacaan gambar menekankan dimensi dan fitur per komponen, profil aksial pin, ketebalan hub/web, keyway, urutan additive sebelum bore, dan ulir pin serta mur. Pemeriksaan visual kini secara eksplisit memeriksa perbedaan pada gambar teknik, tidak hanya bentuk produk/foto.

## Verifikasi dan batas

224 tes Python dan tes UI lulus secara offline. Regresi mencakup gambar setelah konfirmasi, gambar di luar jendela history, mismatch visual yang tidak boleh sukses, ulir yang hanya berupa nama fitur, pitch/panjang/dokumen yang salah, satu receipt untuk dua ulir, nama dokumen dengan titik desimal, serta nomor sketch yang berubah.

Pemeriksaan ulir ini mengonfirmasi eksekusi native yang berhasil dan parameter permintaannya; bukan pengukuran metrologi menyeluruh. Blueprint masih dibaca AI: kelengkapan dimensi yang dideklarasikan dan kecocokan gambar harus diperiksa, terutama angka buram. Tidak ada klaim bahwa semua dimensi atau performa generasi nyata sudah tervalidasi. Pengujian native pada part baru yang terisolasi masih diperlukan untuk memastikan profil ulir yang tersedia dalam instalasi SOLIDWORKS setempat, hasil geometri dan waktu aktual. File crank lama tidak berubah otomatis setelah pembaruan kode.
