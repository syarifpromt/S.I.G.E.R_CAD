# Perbaikan audit SIGER CAD v4.0.7

Dokumen ini menindaklanjuti [13 temuan audit](AUDIT-PROYEK-2026-12-03.md). Perubahan diterapkan ke kode; pengujian menggunakan mock, file sementara, DOM lokal, serta unit/contract test tanpa operasi pada model SOLIDWORKS pengguna.

| Temuan | Perbaikan | Bukti pemeriksaan |
|---|---|---|
| A01 — pembacaan file di luar cache | Nama berseparator/drive ditolak; hasil resolusi harus tetap di direktori cache; ekstensi dibatasi | Request traversal pada kedua endpoint ditolak; gambar sah tetap dilayani |
| A02 — riwayat rusak tertimpa | Skema JSON divalidasi; write menggunakan temp unik dan fsync; backup valid dipertahankan; pemulihan menyimpan salinan file rusak; tanpa backup startup berhenti dengan pesan pemulihan | Tes file rusak, skema salah, backup dan pemulihan lulus |
| A03 — tool baca memicu simpan | Katalog read-only direkonsiliasi dan metadata native digunakan; flag modifikasi baru diset setelah tool mutasi berhasil; ekspor/navigasi tidak dianggap perubahan model | Inspeksi konfigurasi/properti/dependensi/review dan tool read-only baru tidak memanggil save |
| A04 — part menimpa desain lain | Dokumen dipilih lewat identitas eksplisit; desain baru memakai nama unik dan `overwrite=false`; revisi dokumen proyek yang sama memakai in-place | File lama tetap utuh pada benturan nama; target simpan dikunci ke dokumen yang dikerjakan |
| A05 — gagal simpan tetapi completed | Respons native, lokasi dan file tidak kosong diverifikasi untuk part/drawing; kegagalan simpan menjadi status error serta task belum selesai; receipt simpan lama dibatalkan | Tes error disk dan sukses palsu tanpa file; regresi assembly dan receipt backend lulus |
| A06 — penghentian proses asing | Startup tidak mengirim shutdown/kill ke proses asing; backend yang sudah hidup hanya digunakan setelah identitas SIGER CAD dan root proyek cocok; konflik port dan proses startup yang berhenti segera dilaporkan | Build add-in lulus; jalur penghentian hanya untuk proses yang direkam sebagai milik add-in. Tidak ada proses pengguna yang dihentikan untuk tes |
| A07 — parser SSE dan sukses palsu | Parser mempertahankan state CR/LF lintas chunk, menggabungkan data multiline dan mewajibkan event terminal | Seluruh batas pemotongan CR/LF diuji; EOF tanpa done menjadi error |
| A08 — unggahan tanpa batas/validasi | Body dibatasi 80 MB, maksimal 6 gambar, 12 MB per gambar dan 24 MP; PNG/JPEG/WebP divalidasi dari isi file | Content-Length/chunked body limit, MIME palsu, piksel dan jumlah file diuji |
| A09 — perubahan 9Router | Tidak ada penulisan konfigurasi default; opt-in `SIGER_MANAGE_ROUTER_CONFIG=true` hanya memelihara combo SIGER_CAD; auto dan combo berbayar dibiarkan | Database tidak berubah tanpa opt-in; combo lain tetap utuh saat pemeliharaan eksplisit |
| A10 — Host tidak divalidasi | TrustedHostMiddleware membatasi localhost/127.0.0.1, dengan pemeriksaan Origin tetap aktif | Host asing tanpa Origin ditolak |
| A11 — CI salah lokasi | Workflow root menyiapkan Python 3.13, Node dan .NET lalu menjalankan suite Python, DOM dan C# offline | Perintah CI telah dijalankan lokal. Eksekusi GitHub Actions menunggu push repository |
| A12 — suite tes gagal | Fixture CAD mengembalikan metadata/file yang realistis; checkpoint rebuild diperbaiki; mock provider terisolasi; ekspektasi perilaku usang diselaraskan tanpa melemahkan guard kualitas | Suite penuh lulus di environment baru tanpa .env |
| A13 — instalasi tidak reproducible | Dependensi Python dan npm dikunci; environment baru berhasil diinstal; csproj dan register.ps1 mendeteksi lokasi SOLIDWORKS dari registry/override; root SDK disediakan | Instalasi baru + pip check + seluruh tes Python lulus; build native dan syntax installer lulus |

## Hasil verifikasi

- Python: **207 tes lulus**, tanpa failure/error, menggunakan virtual environment baru hasil instalasi `requirements-lock.txt` dan `PYTHON_DOTENV_DISABLED=1`.
- C#: **248 unit test dan 7 contract test lulus**.
- Katalog native: **165 tool valid**.
- UI: uji folder, pembatalan pemilih folder, konfirmasi, feedback, pemecahan stream dan EOF lulus melalui `npm test`.
- Engine dan add-in berhasil dibuild tanpa warning/error pada output verifikasi terpisah. Warning nullable mold split juga diperbaiki dengan penolakan bounds yang tidak valid.
- `pip check` bersih. Validasi script registrasi dilakukan sebagai parse/syntax check, tanpa menulis registry.

Log lokal tersedia di `ai-orchestrator/.cache/final-fresh-tests.log`; dependensi UI disimpan di `package-lock.json`. Artefak/cache verifikasi tidak dilacak Git.

## Pemasangan dan batas verifikasi

Status pemasangan lokal: DLL Release telah berhasil diperbarui setelah SOLIDWORKS ditutup. Build selesai tanpa warning/error; hash DLL pada lokasi registrasi COM cocok dengan hasil build terbaru. Backend v4.0.7 telah aktif. DLL baru akan dimuat saat SOLIDWORKS dibuka kembali.

Backend Python dapat diperbarui ketika tidak sedang menjalankan tugas. UI terbaru dimuat ulang ketika panel dibuka kembali.

### Pembaruan sesi v4.0.8

Reset folder kini mengikuti identitas proses SOLIDWORKS (PID dan waktu proses dibuat), bukan refresh panel atau restart backend. Chat yang dipilih diingat per folder. Pembaruan dari penyimpanan versi lama mengisi identitas sesi tanpa menghapus pilihan folder yang sedang digunakan. Riwayat tetap tersimpan saat sesi SOLIDWORKS baru mengosongkan pilihan folder.

Verifikasi: **212 tes Python lulus** di environment terkunci; `npm test` lulus, termasuk refresh yang mempertahankan folder/chat dan tidak membuka pemilih folder atau membuat chat baru. Identitas proses lokal terbaca stabil. Perubahan ini hanya membutuhkan backend/UI terbaru, tanpa penggantian DLL add-in.

DLL add-in Release yang terdaftar masih dapat dikunci oleh SOLIDWORKS yang terbuka. Jangan menghentikan SOLIDWORKS secara paksa. Setelah pekerjaan disimpan dan SOLIDWORKS ditutup, jalankan dari root repository:

```powershell
.\sw-addin\update.ps1
```

Script memeriksa bahwa SOLIDWORKS telah ditutup, membuild Release ke lokasi standar, dan tidak mengubah registrasi COM. Setelah itu buka kembali SOLIDWORKS. Untuk registrasi pertama/lokasi DLL yang berbeda, gunakan prosedur registrasi pada README.

Validasi tidak mengklaim seluruh 165 operasi CAD sudah diuji pada model nyata atau semua kombinasi lisensi/versi didukung. Perbaikan pada kode add-in baru aktif setelah DLL hasil build baru dimuat oleh SOLIDWORKS.
