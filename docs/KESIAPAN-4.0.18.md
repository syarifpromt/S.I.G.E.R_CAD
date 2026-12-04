# Verifikasi kesiapan 4.0.18

Tanggal: 4 Desember 2026. Pengujian memakai orkestrator aktual, provider 9Router yang dipilih, dan SOLIDWORKS yang berjalan. Dokumen uji dibuat terpisah di `D:\ProgramData\SIGERCAD\BuildCache\Readiness`; file pengguna tidak diubah.

## Perbaikan

- Permintaan seperti “tanpa material”, “tidak perlu material”, dan “jangan pasang material” tidak lagi dianggap meminta material. Penolakan eksplisit pada permintaan terbaru juga mengesampingkan memo material lama. Permintaan positif dan pilihan pengganti tetap diproses.
- Potongan tembus satu arah dari datum tengah dapat menyisakan setengah ketebalan. Orkestrator sekarang menggunakan `through_all_both` apabila intent tembus jelas, hanya ada satu solid, dan frame sketch berimpit dengan bidang dasar ekstrusi simetris yang telah terverifikasi. Blind cut, sketch pada muka luar, multibody, dan permintaan satu arah tidak diubah. Pergantian dokumen menghapus pengetahuan frame tersebut.
- Instruksi pemodelan menekankan pemilihan arah cut serta pemeriksaan volume material, karena tangkapan layar saja dapat melewatkan dasar lubang yang masih tertutup.

## Hasil uji langsung

| Masukan | Hasil terukur | Penyimpanan | Waktu satu percobaan |
| --- | --- | --- | --- |
| Teks: pelat 40 × 30 × 8 mm, lubang tembus Ø6 | Satu solid; volume 9.373,805 mm³ sesuai volume analitis; model check valid | SLDPRT 116.157 byte | 68,8 detik |
| Gambar teknik: cincin Ø60/Ø20, tebal 8 mm | Satu solid; volume 20.106,193 mm³ sesuai volume analitis | SLDPRT 100.429 byte | 65,74 detik |
| Teks: ulir luar fisik M8 × 1,25 sepanjang 10 mm | Fitur SweepThread; volume berkurang 89,093 mm³; satu solid | SLDPRT 423.334 byte | 70,51 detik |
| Assembly: pelat berlubang dan pin dengan clearance radial 1 mm | Dua komponen; dua mate; nol error mate; nol interference. Bagian bawah pin dan pelat sama-sama Y=0, pin sampai Y=12 | SLDASM 105.822 byte dan kedua SLDPRT | 199,74 detik |

Semua percobaan di atas berstatus `completed` dengan `save_verified=true`. Assembly juga menghasilkan `assembly_saved=true` dan tidak membuat BOM atau exploded view. Rotasi pin terhadap sumbunya masih bebas, sesuai dua mate pada bentuk silinder. Waktu mencakup provider AI, CAD, pemeriksaan, dan pembersihan dokumen uji; bukan jaminan waktu untuk desain lain.

Uji teks dan gambar awal menemukan masalah material; percobaan gambar lain menemukan lubang setengah kedalaman meskipun review visual lolos. Percobaan tersebut tidak dihitung sebagai keberhasilan. Uji setelah perbaikan dibandingkan dengan volume analitis, bukan hanya status AI. Koreksi cut juga diuji melalui integrasi argumen tool dan kasus negatif.

## Pemeriksaan otomatis

- Python: 325 tes lulus.
- Native C#: 248 tes unit lulus.
- Kontrak tool: 7 tes lulus.
- Tes alur UI: `npm test` lulus.

## Batas bukti

Hasil ini memverifikasi alur utama teks, gambar teknik, ulir fisik, dan assembly sampai penyimpanan. Ini bukan pengujian langsung seluruh kombinasi 165 tool atau semua bentuk gambar. Ketepatan pembacaan tetap bergantung pada keterbacaan dan kelengkapan gambar. Ukuran kritis yang tidak terbaca atau bertentangan tetap perlu klarifikasi; angka tidak boleh dibuat-buat untuk meloloskan pemeriksaan. Geometri kompleks, fitur khusus, dan semua provider belum diuji langsung dalam rangkaian ini.
