# Audit kemampuan SIGER CAD terhadap SOLIDWORKS 2025

Audit kode: 3 Desember 2026. Katalog sebelumnya 163 tool; setelah perubahan ini 165 tool.
Ini audit cakupan integrasi, bukan pernyataan bahwa semua perintah SOLIDWORKS sudah didukung atau sudah diuji pada model nyata.

## Dasar pemeriksaan

- [Matriks produk resmi SOLIDWORKS 2025](https://www.solidworks.com/sites/default/filesd10/25docs11/SOLIDWORKS_Design_Product_Matrix_October_2025.pdf) untuk membedakan keluarga kemampuan dan paket produk.
- `cad-engine/src/SolidWorksMcp.Server/Tools/*.cs` dan implementasi `Core/Services` untuk bukti integrasi.
- `cad-engine/ROADMAP.md` untuk daftar pekerjaan native yang lebih rinci; daftar tersebut tetap backlog, bukan fitur yang dianggap sudah selesai.
- `ai-orchestrator/capabilities.py` dan `GET /api/capabilities` untuk inventaris keluarga tool yang benar-benar terdaftar pada backend berjalan. Endpoint tidak memanggil tool CAD. Jika belum terhubung, daftar runtime dapat kosong; periksa `mcp_connected`.

## Hasil per keluarga

| Keluarga | Bukti tool di proyek | Batas cakupan |
|---|---|---|
| Sketch 2D/3D dan parametrik | sketch_start/add/edit, dimension/relation, trim, extend, offset, mirror, pattern, convert | Fully Define otomatis, blocks, dan sketch picture belum punya tool khusus |
| Part dan fitur | extrude, revolve, sweep, loft, fillet, chamfer, shell, hole, rib, draft, thread, pattern, mirror | Kehadiran tool tidak berarti seluruh opsi PropertyManager didukung |
| Surface dan multibody | extrude/revolve/planar/fill/trim/offset/knit/thicken, body move/delete/combine/split, face_edit | Boundary surface, untrim, surface flatten belum punya tool khusus |
| Assembly | insert, mate, move, replace, pattern, structure, interference, fastener, in-context part | Deteksi komponen dan persetujuan assembly tersedia; BOM/explode opsional. Motion native belum terintegrasi |
| Drawing | sheet, standard/projected/section/detail views, dimensions, notes, annotations, tables, BOM, center marks | Belum mencakup seluruh tipe view, standar drafting, atau seluruh GD&T |
| Sheet metal | base/edge/miter flange, hem, bend, flatten, DXF flat export | Belum mencakup semua corner relief, forming tools dan nesting |
| Weldment | structural member, finishing, cut list | Belum mencakup seluruh workflow weld bead dan weldment drawing |
| Mold | mold_split, draft dan surface/body tools | Bukan pengganti seluruh Mold Tools, validasi tooling, dan desain cetakan otomatis |
| Konfigurasi | list/add/activate/delete/table, equation, property; rename ditambahkan | Rename tidak memperbarui referensi konfigurasi pada dokumen eksternal |
| Inspeksi | mass, measure, check, review, compare, section, cost, cut list | Report/estimasi internal tidak otomatis setara produk Costing, TolAnalyst, atau Design Checker |
| Simulasi | sim_static/run/plot/list/delete | Memerlukan dukungan instalasi/lisensi; belum ada workflow khusus nonlinear, fatigue, buckling, thermal, Flow |
| File dan referensi | open/save, export/export_all, Pack and Go; dependencies ditambahkan | Tidak membuktikan dukungan seluruh translator atau seluruh kemampuan 3D Interconnect |
| Material dan tampilan | material list/set/add, appearance, view, screenshot | Belum ada integrasi native Visualize, lighting/rendering profesional, atau AR/VR |
| Otomasi | AI teks/gambar, rencana bertahap, batch, konfirmasi, guard kualitas, retry, VBA | VBA bukan bukti semua fitur native sudah terintegrasi atau tervalidasi |
| Routing dan Electrical | Belum ada integrasi khusus | Pipa, tubing dan harness memerlukan adapter/API serta produk yang sesuai |
| CAM/manufaktur lanjutan | Ekspor geometri dan flat pattern tersedia | Toolpath, postprocessor, simulasi mesin, nesting belum terintegrasi |
| PDM/PLM/cloud | Penyimpanan proyek lokal SIGER CAD | Belum ada vault checkout, version/revision lifecycle, atau integrasi 3DEXPERIENCE |
| Inspection/MBD/reverse engineering | Beberapa dimensi, anotasi dan pengenalan fitur tersedia | Belum ada workflow khusus Inspection, DimXpert/MBD, 3D PDF, atau rekonstruksi scan lengkap |

## Perubahan yang sudah diterapkan

1. Pemilihan tool AI memakai keluarga fitur eksplisit dan istilah Indonesia. Drawing, surface, weldment, konfigurasi, inspeksi, simulasi, dan ekspor tidak lagi bergantung hanya pada kecocokan deskripsi bahasa Inggris. Permintaan part sederhana tetap memakai katalog ringkas.
2. `config_rename`: ubah nama konfigurasi part/assembly dengan pemeriksaan nama bentrok, daftar konfigurasi, dan konfigurasi aktif; mencoba memulihkan nama jika verifikasi gagal. Mengikuti batas kepemilikan dokumen yang sudah ada.
3. `doc_dependencies`: baca referensi langsung/rekursif, termasuk referensi rusak dan status keberadaan path, tanpa membuka atau memodifikasi dokumen referensi. Status file tidak ada juga dapat berarti lokasi jaringan sedang tidak tersedia. Referensi suppressed/lightweight dapat mengikuti kondisi saat terakhir disimpan.
4. `GET /api/capabilities`: status keluarga tool runtime dan daftar kekurangan yang eksplisit. Terdaftar berarti tersedia dalam katalog; lisensi dan keberhasilan operasi tetap harus diverifikasi saat digunakan.

API referensi: [GetDependencies](https://help.solidworks.com/2019/English/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IModelDocExtension~GetDependencies.html). Implementasi dikompilasi terhadap interop SOLIDWORKS lokal. FullyDefineSketch belum ditambahkan: [dokumentasi API](https://help.solidworks.com/2025/English/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.ISketchManager~FullyDefineSketch.html) tidak mendefinisikan arti return code, sehingga perlu validasi constraint/geometri dan rollback yang memadai.

## Validasi dan pekerjaan lanjutan

- Build engine dan validasi katalog offline: 165 tool, katalog valid.
- 49 tes Python untuk routing/inventaris, endpoint dan regresi assembly lulus.
- Tujuh tes kontrak C# offline lulus; tidak menjalankan tes model live.
- Tool native baru belum diuji dengan operasi pada model SOLIDWORKS. Audit ini tidak mengubah model pengguna.
- Pekerjaan berikutnya yang paling dekat dengan inti CAD: Fully Define dengan validasi bentuk, sketch blocks/picture, advanced surface, dan drawing/GD&T tambahan. Integrasi Motion, Simulation lanjutan, Routing, CAM, PDM dan MBD adalah pekerjaan adapter tersendiri; periksa API, versi dan lisensi sebelum implementasi.
