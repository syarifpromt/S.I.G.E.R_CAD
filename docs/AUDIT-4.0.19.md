# Audit 4.0.19 — 4 Desember 2026

## Cakupan

Audit memeriksa alur permintaan teks/gambar, riwayat dan klarifikasi, urutan batch, koneksi MCP, penghentian/putusnya stream, memo, feedback, penyimpanan, antarmuka, build add-in, kontrak tool, dependensi, dan eksekusi CAD. Graf indeks bertanggal 30 November sudah tertinggal dari perubahan lokal; temuan material diverifikasi dari sumber dan pengujian aktual.

## Masalah yang diperbaiki

| Masalah | Perilaku setelah perbaikan |
| --- | --- |
| Penyambungan ulang MCP ikut memasang sinyal Stop pada permintaan baru | Pembersihan koneksi lama saat reconnect mempertahankan sinyal permintaan baru. Shutdown eksplisit tetap membatalkan proses. |
| Polling status dan pengiriman prompt dapat mengganti koneksi MCP secara bersamaan | Pembuatan koneksi diserialkan; pemanggil berikutnya memakai sesi yang sudah siap. |
| Penutupan generator saat mengirim event menimbulkan `async generator ignored GeneratorExit` atau meninggalkan status sibuk | Generator tidak mengirim event setelah ditutup. Cleanup selalu melepas status sibuk, termasuk jika pengiriman header gagal sebelum event pertama. Cleanup respons lama tidak melepas kunci permintaan baru. |
| Progres hilang dari riwayat saat koneksi chat terputus | Ringkasan berstatus stopped beserta event yang sudah tercatat disimpan untuk retry. Ini bukan klaim bahwa operasi yang belum mengembalikan receipt sudah berhasil. |
| Gambar desain lama terbawa ke desain teks baru dan retry | Gambar historis hanya dimuat untuk kelanjutan desain yang sama. Penanda awal desain membatasi riwayat retry; chat lama tanpa penanda tetap memakai jalur kompatibilitas. |
| Memo memakai kolom `prompt` yang tidak dikirim UI, mempertahankan permintaan material yang sudah ditolak, atau menganggap percobaan material gagal sebagai keberhasilan | Memo memakai pesan yang diterima. Penolakan material eksplisit bertahan saat lanjut. Material hanya dicatat terpasang setelah receipt sukses. |
| Chat dapat berpindah/dihapus saat stream CAD masih mengisi UI; klik kirim ganda saat chat baru dibuat | UI membatasi navigasi, pembuatan, dan penghapusan chat saat sibuk. API menolak penghapusan saat proses berlangsung. Pembuatan chat bersamaan tidak membuat dua giliran. |
| File `~$*.SLDPRT` terlihat seperti file model | File pengunci tidak masuk sidebar maupun konteks file untuk AI. |
| Batch menolak `$last_sketch` yang diperoleh dari `sketch_finish` untuk sketch dari respons sebelumnya | Batch menerima nama nyata dari hasil finish; penutupan dan pemakaian pada dokumen lain tetap ditolak. |

Perubahan utama berada di `server.py`, `orchestrator.py`, `storage.py`, `execution_order.py`, dan `ui/app.js`. Regresi baru terdapat dalam `test_runtime_recovery.py`, `test_execution_order.py`, serta tes DOM UI.

## Bukti pengujian

- Python: 338 tes, termasuk reproduksi penutupan stream, kegagalan header, reconnect bersamaan, memo, batas desain, dan urutan sketch.
- Native C#: 248 tes unit lulus.
- Kontrak katalog dan interop: 7 tes lulus.
- UI: `npm test` lulus, termasuk kirim ganda dan blok perpindahan chat saat sibuk.
- Build add-in Release dan build mesin/test native: berhasil, tanpa warning/error pada build audit.
- Konsistensi paket Python: `pip check` lulus. Audit npm termasuk dependensi pengujian melaporkan nol kerentanan pada saat pemeriksaan; ini bukan audit kerentanan seluruh dependensi Python/.NET.
- Tujuh uji langsung SOLIDWORKS lulus tanpa skip: ekstrusi balok, ekstrusi simetris, fillet dengan oracle volume, cut dari sketch terbuka, rollback boss yang tidak menambah volume, save-copy tanpa overwrite, dan screenshot dengan pemulihan preferensi tampilan. Percobaan awal belum dapat berjalan karena SOLIDWORKS sedang tertutup; setelah aplikasi dibuka, ketujuhnya lulus (98,277 detik).

### Endpoint chat dengan provider dan CAD nyata

Pengujian memakai HTTP ASGI endpoint `/api/chat/stream`, unggahan multipart, provider 9Router yang terkonfigurasi, sesi MCP nyata, dan SOLIDWORKS. Penyimpanan chat diisolasi dari riwayat pengguna; dokumen uji ditutup setelah selesai.

| Kasus | Bukti geometri | File | Receipt |
| --- | --- | --- | --- |
| Teks: pelat 40 × 30 × 8, lubang tembus Ø6 | Volume 9.373,805 mm³ sesuai analitis | SLDPRT 116.163 byte | completed; save_verified; feedback dan memo tersimpan; status sibuk terlepas |
| Gambar teknik: cincin Ø60/Ø20, tebal 8 | Volume 20.106,193 mm³ sesuai analitis | SLDPRT 101.717 byte | completed; save_verified; feedback dan memo tersimpan; status sibuk terlepas |

Durasi CAD yang tercatat pada receipt masing-masing 92,0 dan 98,8 detik; analisis awal/pembacaan gambar berada di luar durasi tersebut. Bukan batas waktu atau benchmark untuk gambar lain. Artefak, event, gambar sumber uji, dan ringkasan tersedia di `D:\ProgramData\SIGERCAD\BuildCache\Readiness\SIGER_API_8e60d600`. Uji ulir fisik dan assembly otomatis sebelumnya tercatat terpisah dalam [verifikasi 4.0.18](KESIAPAN-4.0.18.md); keduanya tidak dihitung sebagai uji ulang langsung pada audit ini.

## Batas kesiapan

Runtime telah dimuat ulang melalui API add-in SOLIDWORKS dengan status unload/load 0. Pemeriksaan akhir menunjukkan versi backend/UI 4.0.19, HTTP 200, MCP terhubung dengan 165 tool, SOLIDWORKS merespons, dan proses idle. Dua panggilan refresh sesi tidak mereset folder/chat. Riwayat pengguna tetap dipertahankan; sesi SOLIDWORKS yang baru memang meminta pemilihan folder kembali sesuai aturan aplikasi.

Alur utama yang diuji dapat digunakan, dan masalah yang direproduksi di atas telah diperbaiki. Katalog berisi 165 tool; keberadaan tool dan tes kontrak tidak membuktikan setiap kombinasi geometri, lisensi, atau fitur khusus bekerja. Routing, CAM, PDM, dan beberapa solver/fitur tingkat lanjut belum diintegrasikan sebagaimana dilaporkan endpoint capabilities. Provider selain konfigurasi 9Router aktif tidak diuji langsung dalam audit ini. Gambar dengan angka kritis yang hilang/bertentangan tetap memerlukan klarifikasi; waktu dan akurasi untuk sembarang desain tidak dapat dijamin.
