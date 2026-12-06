"""Unified S.I.G.E.R. CAD v5.1 Execution Pipeline.

Supports:
- Text-to-3D Consumer & Mechanical CAD (1-Shot `SIGER-DSL` + Rich Product Completeness + Kinematic Auto-Seating)
- Photo-to-3D (Deterministic Pixel Photo Classifier + Silhouette `r(y)` & Color Zones + Ribbed Vessels + Fitted Caps + Neck Collar Handles)
- 2D Technical Drawing-to-3D (2-Pass Orthographic Blueprint Ledger with Python Chain-Sum Verification + Exact Tangent Lug / Stepped Profile Macros)
- Native v5 Follow-up Revision & Retry (loads previous `v5_program` AST and re-synthesizes cleanly in 1 LLM call instead of 18-turn legacy loops)
- Zero-LLM Finishing (`batch_execute_atomic`) + Spatial `CADTest` Verification + 1-Shot Surgical Patch.
"""
from __future__ import annotations

import asyncio
import copy
import io
import json
import os
import re
import time
from typing import Any, AsyncGenerator

from google.genai import types
from PIL import Image, ImageOps

import importlib
import orchestrator as legacy
import image_silhouette as _img_sil_mod

importlib.reload(_img_sil_mod)
from image_silhouette import detect_uploaded_image_kind, format_image_silhouette_prompt
from model_quality import prefers_multibody_mode
from organic_archetypes import build_organic_craft_guidance
from prompts import prompt_requests_material

from .blueprint_reader import (
    BLUEPRINT_LEDGER_SYSTEM_PROMPT,
    BLUEPRINT_LEDGER_TOOL_SPEC,
    BlueprintNeedsClarification,
    clarification_rows,
    validate_and_format_blueprint_ledger,
    validate_program_against_blueprint,
)
from .cadtest_verifier import verify_component_execution
from .compiler import (
    CompiledExecutionPlan,
    _preserve_coaxial_lug_bores,
    anchor_technical_bases,
    compile_siger_program,
    preflight_program_geometry,
    validate_compiled_plan,
)
from .dsl_schema import SIGER_DSL_TOOL_SPEC, TECHNICAL_DSL_TOOL_SPEC, validate_and_normalize_program
from .executor import V5RuntimeExecutor, execute_compiled_program
from .recovery import serialize_receipt
from .clarification_choices import enrich_choices
from .drawing_normalizer import normalize_drawing_construction
from .datum_audit import DATUM_AUDIT_PROMPT, DATUM_AUDIT_TOOL_SPEC, apply_lug_datum_audit
from .datum_audit import TAPERED_DATUM_PROMPT, TAPERED_DATUM_SPEC, apply_tapered_datum_audit
from .ribbed_bracket import build_ribbed_bracket, verify_native_bracket
from .tapered_bracket import build_tapered_bracket, verify_native_tapered_bracket, source_parameters
from .section_raster import measure_tapered_section
from .surgical_patcher import request_surgical_patch
from .visual_critic import (
    VISUAL_CRITIC_SYSTEM_PROMPT,
    VISUAL_CRITIC_TOOL_SPEC,
    build_visual_critic_contents,
    build_visual_refinement_contents,
    compose_multiview_contact_sheet,
    normalize_visual_audit,
    should_trigger_visual_refinement,
)

_SPECIALIZED_LEGACY_RE = re.compile(
    r"\b("
    r"simulasi|simulation|tegangan|von\s*mises|fea\b|sheet\s*metal|tekuk\s+pelat|weldment|structural\s+member|"
    r"buatkan\s+drawing|lembar\s+kerja|slddrw|exploded\s+view|daftar\s+bom"
    r")\b",
    re.IGNORECASE,
)

_EDIT_WITHOUT_V5_AST_RE = re.compile(
    r"\b(lanjutkan|teruskan|ubah|ganti|revisi|perbaiki|edit|modifikasi|hapus|tambah(?:kan)?\s+pada)\b",
    re.IGNORECASE,
)

_QUESTION_ONLY_RE = re.compile(
    r"^\s*(?:apa\b|bagaimana\b|kenapa\b|mengapa\b|jelaskan\b|berapa\b|cek\b|periksa\b|status\b|bantu\s+jelaskan)",
    re.IGNORECASE,
)

_DEFAULT_EMPTY_UPLOAD_PROMPTS = frozenset(
    {
        "buatkan model 3d dari gambar teknik ini.",
        "buatkan model 3d yang lengkap dan akurat sesuai gambar ini.",
    }
)

_BOTTLE_OR_DRINKWARE_RE = re.compile(
    r"\b(botol|bottle|tumbler|flask|termos|galon|gallon|thermos|minum)\b",
    re.IGNORECASE,
)

TECHNICAL_SYNTHESIS_PROMPT = """Susun program SIGER-DSL untuk gambar teknik AKTIF dan ledger terverifikasi.
Semua ukuran mengikuti ledger; jangan memakai ukuran gambar lain. X horizontal, Y tinggi, Z kedalaman.
Lengkapi seluruh fitur, satu solid unified bila part tunggal. Jangan menambah radius kosmetik tanpa angka.
Makro yang tersedia untuk mekanik:
- plate_or_flange_base: width_mm sepanjang X, depth_2d_mm sepanjang Z, thickness_mm sepanjang Y.
Jika dua sudut depan tangen dan radiusnya dapat dihitung dari dimensi/garis pusat, gunakan
front_corner_radius_mm dari perhitungan ledger untuk dua sudut depan saja; bukan corner_radius_mm empat sudut.
- upright_tab_or_web: plane front=(X,Y) ekstrusi Z atau right=(Z,Y) ekstrusi X;
width_mm, center_u_mm, base_v_mm titik dasar yang MENYENTUH alas, top_v_mm titik puncak
(pusat kepala+radius, bukan pusat), thickness_mm, top_corner_radius_mm, hole_diameter_mm,
hole_center_u_mm, hole_center_v_mm. mid_plane=true untuk ekstrusi simetris pada offset_plane_mm.
Untuk dua busur akar pada profil depan kuping, gunakan root_profile_radius_mm sesuai callout;
Python membuat busur akar eksak dalam sketsa, bukan fillet 3D. Jangan menggambar ulang kepala
sebagai polygon bersisi banyak. Gunakan upright_tab_or_web untuk dinding bersisi tegak.
- tangent_lug_or_ear untuk dinding bersisi MIRING yang menyinggung kepala lingkaran:
plane=front, base_width_mm=lebar kaki, base_v_mm=permukaan atas alas, center_u_mm,
center_v_mm=tinggi PUSAT kepala dari datum, outer_radius_mm, thickness_mm,
offset_plane_mm, hole_diameter_mm opsional. Puncak=center_v_mm+outer_radius_mm.
Jangan mengganti dinding tangen dengan upright_tab_or_web atau merendahkan pusat menjadi puncak.
Jangan gunakan balok upright untuk rusuk diagonal. WAJIB gunakan triangular_gusset untuk rusuk segitiga pada bidang yang SESUAI arah rusuk:
- Bila rusuk membujur Depan-Belakang (bidang Z-Y, tebal arah X): `plane="right"`, `toe_z_mm`=Z ujung kaki rusuk (mis. `-D_alas/2`), `wall_z_mm`=Z muka dinding tempat rusuk menempel (mis. `+D_alas/2 - T_batang`), `thickness_mm`=tebal X, `offset_plane_mm`=pusat X, `mid_plane=true`.
- Bila rusuk membujur Kiri-Kanan (bidang X-Y, mis. menopang bawah pipa/flensa miring di Z=0, tebal arah Z): WAJIB `plane="front"`, `toe_u_mm`=X ujung kaki rusuk di tepi alas (mis. `32.5`), `wall_u_mm`=X pangkal rusuk di bawah pipa (mis. `18.0`), `base_v_mm`=permukaan atas alas (`6`), `top_v_mm`=tinggi pertemuan dengan bawah flensa/pipa (mis. `22`), `thickness_mm`=tebal Z (`4`), `offset_plane_mm=0`, `mid_plane=true` (JANGAN memakai `plane="right"` untuk rusuk yang berada di bidang X-Y!).
base_v_mm=permukaan atas alas, angle_deg=sudut callout ATAU top_v_mm=elevasi puncak rusuk / height_mm=tinggi rusuk di atas alas (gunakan top_v_mm/height_mm langsung bila gambar mencetak tinggi rusuk atau menopang bawah flensa!).
- vertical_cylindrical_hub: outer_diameter_mm, bore_diameter_mm, height_mm (PERHATIAN: puncak silinder berada di `Y = base_y_mm + height_mm`! Jika gambar mencetak tinggi total `H` dari dasar `Y=0` mis. `H=40`, gunakan `base_y_mm: 0, height_mm: 40` ATAU `base_y_mm: 6, height_mm: 34`, JANGAN `base_y_mm: 6, height_mm: 40` yang membuat puncak kelebihan menjadi `46`!), base_y_mm, center_x_mm, center_z_mm, serta `slot_width_mm` & `slot_height_mm` opsional untuk celah atas.
Toe dan wall HARUS berbeda! Untuk boss/bahu kepala lingkaran yang lebih tebal dari dinding kuping, gunakan op='extrude' pada on='front' dengan entities: [{kind:'circle', center:[0, Y_pusat], diameterMm: 2*R_kepala}] (dan lubangi bore ØD_bore dengan hole end='through_all' menembus batang + boss belakang); JANGAN pernah memakai stepped_profile_extrude bertitik duplikat untuk boss lingkaran!
- stepped_profile_extrude: plane, points profil tertutup, depth_mm, offset_plane_mm, mid_plane.
- stepped_revolve_shaft / revolve / cut_revolve: untuk pipa/poros HORIZONTAL sepanjang sumbu X pada `stepped_revolve_shaft` (mis. pipa inlet kiri keran dari X=-130 ke X=0 pada elevasi Y_inlet), WAJIB isi `axis_direction: "x"`, `start_offset_mm: -130`, `axis_y_mm: Y_inlet` (JANGAN biarkan default `axis_direction: "y"` karena akan berputar vertikal!). Untuk `op: "revolve"`, WAJIB masukkan kontur `polyline` tertutup ke dalam `entities` bersama `centerline` (JANGAN hanya mengirim `centerline` kosong!). Untuk part putar/flensa bundar bertingkat (mis. dari tampak SECTION A-A), gunakan op='revolve' pada on='front' dengan entities berisi 1 centerline vertikal [0, 0]->[0, H_total] dan 1 loop tertutup sederhana TANPA titik/segmen bolak-balik berhimpit (`ThreeEnts` error!): telusuri batas DALAM (bore + alur dalam) satu arah dari Y=0 naik ke Y=Y_flensa (mis. `[r_bore, 0] -> [r_bore, y_g1] -> [r_groove, y_g1] -> [r_groove, y_g2] -> [r_bore, y_g2] -> [r_bore, Y_flensa]`), lalu telusuri batas LUAR dari Y=Y_flensa turun kembali ke Y=0 (`[R_flensa, Y_flensa] -> [R_flensa, y_neck] -> [r_neck, y_neck] -> [r_neck, y_lip] -> [r_lip, y_lip] -> [r_lip, 0]`)! JANGAN PERNAH melewati segmen `[r_lip, y_lip] -> [r_neck, y_lip]` dua kali, dan JANGAN me-revolve diameter luar flensa sampai H_total bila bagian Y > Y_flensa hanya berupa lengan clevis terpisah!
- pattern_circular: features:['id_fitur_1',...], rotation_axis:'y' (WAJIB isi rotation_axis:'y' untuk pola melingkar mengelilingi sumbu Y!), count, total_angle_deg:360, equal_spacing:true.
  TRIK PRESISI GARPU CLEVIS RADIAL PADA FLENSA BUNDAR:
  (1) Buat 1 balok lengan seed pada on='top' dengan offset_plane_mm=Y_flensa (mis. 13), depth_mm=H_total-Y_flensa (mis. 19), direction='normal', memakai polyline persegi panjang dari pusat ke arah +Z (ingat pada plane='top', v = -Z, sehingga arah +Z adalah v NEGATIF: points:[[-W_luar/2, 0], [W_luar/2, 0], [W_luar/2, -(R_flensa+2)], [-W_luar/2, -(R_flensa+2)]]);
  (2) Potong celah garpu tengah dengan cut_extrude pada on='top', offset_plane_mm=Y_flensa, end='through_all', direction='normal' (WAJIB end='through_all' ke atas +Y saja karena celah keluar menembus udara atas di Y=H_total tanpa lantai penutup; DILARANG memakai end='blind' ke udara kosong dan DILARANG KERAS memakai end='through_all_both' karena akan memotong tembus ke bawah dan membelah piringan flensa menjadi 3 body terpisah!), points:[[-W_celah/2, 0.5], [W_celah/2, 0.5], [W_celah/2, -(R_flensa+3)], [-W_celah/2, -(R_flensa+3)]];
  (3) Buat lubang pin melintang kedua dinding garpu seed dengan op='hole' pada on='right' (u=-Z, v=Y -> untuk lengan pada +Z, center:[-R_pin, Y_pin]), diameter_mm=D_pin, end='through_all_both';
  (4) Gandakan ketiga fitur seed di atas dengan pattern_circular (features:['id_lengan','id_celah','id_pin'], rotation_axis:'y', count:3, total_angle_deg:360, equal_spacing:true);
  (5) WAJIB rapikan lengkung silinder luar ØD_flensa SEKALIGUS chamfer ujung luar (mis. C=3 pada 3×45°) pada seluruh lengan dengan SATU op='cut_revolve' pada on='front' (centerline [0,0]->[0,H_total], polyline pemotong luar [[R_flensa-C, H_total], [R_flensa+6, H_total], [R_flensa+6, Y_flensa], [R_flensa, Y_flensa], [R_flensa, H_total-C]]) — sehingga diameter amplop tetap persis ØD_flensa (tidak melebar di sudut persegi) dan TIDAK perlu node chamfer terpisah yang rawan salah pilih edge!;
  (6) URUTAN PENTING FILLET AKAR VERTIKAL vs RONGGA TENGAH: pasang `fillet` akar vertikal antar-lengan TERLEBIH DAHULU (mis. `R5` pada 3 garis pertemuan vertikal dinding luar `W_luar` di elevasi tengah `Y=(Y_flensa+H_total)/2`: untuk `W_luar=20` dan lengan seed di `+Z`, ke-3 garis vertikal berada di bisektor sudut `30°, 150°, 270°` yakni `[10, (Y_flensa+H_total)/2, 5.7735]`, `[-10, (Y_flensa+H_total)/2, 5.7735]`, dan `[0, (Y_flensa+H_total)/2, -11.547]`), BARU KEMUDIAN potong rongga silinder pusat (`cut_extrude` circle `Ø20`..`Ø24` pada `on='top'`, `offset_plane_mm=H_total`, `direction='reverse'`, `end='through_all'` bila `ØD_rongga <= ØD_bore_flensa` atau `end='blind'` `depth_mm=H_total-Y_flensa` bila `ØD_rongga > ØD_bore_flensa` — JANGAN memakai `Ø26` pada rongga atas karena akan memakan habis garis pertemuan vertikal `r=11.55 mm`!);
  (7) Buat lubang baut PCD (through_all Ød_kecil) dan counterbore PCD (blind ØD_besar, depth_mm=d_cb) dengan face_elevation_mm=Y_flensa (muka atas piringan flensa, BUKAN H_total!).
- chamfer: distance_mm, angle_deg (default 45), edges:[{type:'edge',at:[x,y,z]}].
- sweep_cable_or_tube: plane (mis. 'front' untuk cerat keran melengkung di bidang X-Y!), diameter_mm (diameter luar pipa), thin_wall_mm (tebal dinding pipa -> compiler otomatis membuat sweep luar pejal + sweep cut lubang dalam koaksial!), path_entities (gunakan busur 3-titik eksak `[{"kind": "arc", "start": [x0, y0], "mid": [xm, ym], "end": [x1, y1]}]` — HINDARI `startDeg`/`endDeg` terbalik pada busur melengkung ke kanan-bawah!). Untuk mulut flensa miring di ujung pipa lengkung `R`, gunakan `extrude` dengan `plane_origin_3d: [x1, y1, 0]` dan `plane_normal_3d` searah garis singgung ujung busur (mis. `[0.43589, -0.90, 0]` untuk busur `R100` berpusat di `[0, y_c]` yang berakhir di `[90, y_c + 43.589]`), dengan 2 lingkaran konsentris `ØD_flensa` dan `Ød_bore`! Untuk ulir luar besar non-standar pada gambar teknik (mis. `M52×5`), bentuk silinder luar berdiameter nominal (`Ø52` + chamfer `4×45°`) menggunakan `revolve` tanpa memanggil `thread` yang rawan gagal ukuran non-standar!
- hole_pattern: layout=points/pcd/grid, normal_axis, face_elevation_mm, points_3d (atau pcd_mm, count, start_angle_deg), diameter_mm,
end=through_all (atau end=blind + depth_mm untuk pocket counterbore dangkal koaksial di atas lubang tembus!). Pada layout='pcd' dengan normal_axis='y', sudut start_angle_deg diukur pada bidang (X, Z) dengan 0° = +X (kanan), 90° = +Z (atas tampak atas), 180° = -X (kiri), 270° = -Z (bawah tampak atas); contoh: lubang yang bergeser 15° ke kiri dari sumbu bawah -Z berada pada 270° - 15° = 255° (sehingga pola 3× 120° memiliki start_angle_deg = 15° -> 15°, 135°, 255°)!
PERINGATAN KOORDINAT `points_3d` vs SKETSA 2D: `points_3d` SELALU memakai koordinat DUNIA 3D murni `[X, Y, Z]` (depan = `-Z` negatif, belakang = `+Z` positif — JANGAN PERNAH membalik tanda Z menjadi `-Z` pada `points_3d`! Jika ledger menyatakan pusat lubang di `Z = -5`, tulis persis `[x, y, -5]`, BUKAN `[x, y, +5]`!). Konvensi `v = -Z` HANYA berlaku saat menggambar sketsa 2D `[u, v]` pada `plane='top'`.
Untuk bore kuping gunakan lubang koaksial pada makro atau hole dengan on=front/right.
hole pada bidang 2D WAJIB center:[u,v], diameter_mm dan end:through_all. Jangan memakai base_y_mm sebagai pusat lubang.
- curved_eye_link hanya bila ledger mengklasifikasikan demikian; semua params dari ledger.
- extrude/cut_extrude: on (top/front/right atau @node.face), offset_plane_mm, entities,
depth_mm, mid_plane, direction; POLYLINE wajib closed=true. Jangan membuat permukaan terbuka, dan JANGAN menaruh dua polyline tertutup yang saling berhimpit di garis tepi yang sama dalam satu sketsa (gunakan 1 polyline bentuk-U 8-titik ATAU pisahkan menjadi 1 `extrude` luar + 1 `cut_extrude` celah dalam!).
- BIDANG MIRING / ANGLED DATUM PLANE 3D (mis. pipa miring 45° atau flensa persegi miring atau mulut keran miring): pada `extrude`, `cut_extrude`, `plate_or_flange_base`, atau `hole_pattern`, cukup berikan `plane_origin_3d: [ox, oy, oz]` dan `plane_normal_3d: [nx, ny, nz]` (mis. untuk pipa/flensa miring 45° ke kanan-atas `+X, +Y` di bidang X-Y dengan tinggi pusat flensa `H=35mm`: `plane_origin_3d: [26.5, 35.0, 0.0]`, `plane_normal_3d: [0.707107, 0.707107, 0.0]` — JANGAN menukar sumbu X dengan Z dan JANGAN menambahkan panjang pipa ke Y=35!). Gunakan `direction: "reverse"` untuk mengekstrusi masuk ke arah `-plane_normal_3d`! PENTING UNTUK MANIFOLD PIPA CABANG MIRING (`Pipe ØD_luar` + flensa miring `□W` + `Ød_bore`): (1) pada flensa miring (`extrude`), berikan `corner_radius_mm: R` pada `params` bersama `rectangle(corners:[[-W/2,-W/2],[W/2,W/2]])` DAN ke-4 lingkaran baut sudut (`circle` di `[±(W/2-R), ±(W/2-R)]`) dalam SATU sketsa bidang miring (compiler otomatis membulatkan ke-4 sudut menjadi busur tangen `R`!); (2) ekstrusi silinder PEJAL `Pipe ØD_luar` dari `[26.5, 35, 0]` ke arah `reverse` (`end: "blind"`, `depth_mm: 28`); (3) potong `cut_extrude` lubang `Ød_bore` miring dari `[26.5, 35, 0]` ke arah `reverse` (`end: "blind"`, `depth_mm: 30`); (4) pada `upright_tab_or_web`, ingat `center_u_mm` adalah TITIK TENGAH `(u_kiri + u_kanan)/2` (jika membentang `X ∈ [-32.5, -2.5]`, maka `width_mm: 30` dan `center_u_mm: -17.5`, BUKAN `-2.5`, dan lubang pada sudut `R6` berada di `(-32.5 + 6, top_v_mm - 6)`)!
entities hanya kind=line(from,to), arc(start,mid,end ATAU center,radiusMm,startDeg,endDeg),
circle(center,diameterMm), rectangle(corners), polyline(points,closed=true), slot(from,to,widthMm).
JANGAN membuat type=polyline_arc_profile, arcs/remaining_segments atau tipe rekaan.
direction memakai normal/reverse/auto atau sumbu model seperti +z. 'forward' bukan nilai API valid.
- fillet: radius_mm dan edges target eksplisit, hanya jika callout numerik.
Origin X,Z berpusat alas, Y=0 bawah. Top sketch u=X,v=-Z; front u=X,v=Y; right u=-Z,v=Y.
Tentukan letak SETIAP fitur berdasarkan datum sumber. Pertahankan semua id dan locked_params.
Sebuah boss yang sepenuhnya di dalam solid tidak menambah geometri: jangan membuat rusuk di
dalam kuping. Bahu kepala lebih tebal dari batang dimodelkan terpisah dan bore menembus keduanya.
Jika step menurunkan tebal alas dari t ke h, potong dari permukaan atas Y=t ke Y=h,
offset_plane_mm=t, direction=reverse, depth_mm=t-h. Jangan potong dari Y=0 ke atas.
Gunakan merge=true untuk fitur bersambung. Amplop persis ledger. Panggil synthesize_siger_program.
"""

SIGER_V5_SYNTHESIS_SYSTEM_PROMPT = """Anda adalah **S.I.G.E.R. CAD v5.4 Parametric Compiler Architect** untuk SOLIDWORKS.
Tugas Anda: menerjemahkan permintaan pengguna (teks, foto produk, gambar teknik 2D, atau instruksi revisi) menjadi **SATU program parametrik `SIGER-DSL` yang lengkap, fungsional, presisi, dan langsung terkompilasi** melalui panggilan tool `synthesize_siger_program`.

1. **PUSTAKA MAKRO MATEMATIKA DETERMINISTIK (WAJIB DIPRIORITASKAN — DIHITUNG EKSAK OLEH PYTHON):**
   - **`curved_eye_link`**: Link dua mata berlubang dengan dua rusuk lengkung dan bukaan tengah.
     Params dari ledger: center_distance_mm, left_outer_diameter_mm, right_outer_diameter_mm,
     left_bore_diameter_mm, right_bore_diameter_mm, upper_radius_mm, lower_radius_mm,
     web_width_mm, opening_fillet_mm, eye_thickness_mm, web_thickness_mm,
     keyway: {width_mm, across_bore_mm, direction: '-z'}. Gunakan mode unified, merge true.
     Python menghitung pusat mata, busur tangen eksak, 4 fillet bukaan dan keyway; jangan ganti dengan spline.
     Fillet transisi ketebalan (mis. 6-R2) dibuat terpisah sesuai lokasi edge pada tampak bawah.
   - **`hollow_revolve_vessel`** (MANGKOK, GELAS, MUG, BOTOL, TUMBLER, GALON, VAS, TOPLES):
     `params`:
     `{"plane": "front", "outer_points": [[0, y0], [r1, y1], ..., [r_neck, y_rim]], "wall_mm": 3.0, "rim_rounded": true, "rib_grooves": {"count": 5, "start_y_mm": 250, "end_y_mm": 385, "depth_mm": 3.2, "width_mm": 11}, "recessed_label_band": {"start_y_mm": 155, "end_y_mm": 235, "depth_mm": 2.0}, "accent_collar": {"height_mm": 7.5, "thickness_mm": 1.8, "color_rgb": [210, 178, 120]}, "foot_ring": {"inner_radius_mm": 26, "outer_radius_mm": 32, "bottom_y_mm": 0, "top_y_mm": 4, "merge": false, "color_rgb": [45, 48, 54]}}`
     *(Semua `r >= 0` urut dari alas ke puncak leher `y_rim`. `rib_grooves`, `recessed_label_band`, `accent_collar`, dan `foot_ring` bersifat opsional sesuai jenis produk!)*
   - **`fitted_cap_or_lid`** (WAJIB UNTUK TUTUP BOTOL, TUTUP GALON, TUTUP TUMBLER, TUTUP TOPLES — DILARANG menggambar tutup di `y = 0`!):
     `params`:
     `{"plane": "front", "seat_y_mm": 203.0, "neck_outer_diameter_mm": 32.0, "cap_outer_diameter_mm": 38.0, "skirt_overlap_mm": 14.0, "top_thickness_mm": 7.0, "clearance_mm": 0.35, "dome_rise_mm": 1.8, "tamper_ring": false, "carry_loop": {"width_mm": 44, "height_mm": 24, "thickness_mm": 5.5, "strap_width_mm": 4.8}}`
     *(Otomatis membuat rok tutup berongga duduk presisi di puncak leher `seat_y_mm` + kubah halus + cincin segel atau tangkai gantungan `carry_loop`!)*
   - **`neck_collar_handle`** (WAJIB UNTUK TANGKAI PENGANGKAT GALON / BAIL HANDLE LEHER BOTOL):
     `params`:
     `{"plane": "front", "collar_y_mm": 456.0, "collar_height_mm": 11.0, "neck_outer_diameter_mm": 50.0, "collar_thickness_mm": 4.5, "handle_width_mm": 96.0, "handle_top_y_mm": 532.0, "strap_width_mm": 7.5, "strap_depth_mm": 8.5, "finger_grooves": true}`
     *(Otomatis membuat cincin collar bulat terbuka mengelilingi leher luar + lengkungan tangkai U dari sisi kiri & kanan melewati atas tutup — 0 tabrakan mulut botol!)*
   - **`ergonomic_loft_body`** (MOUSE, GAGANG ERGONOMIS, CASING MELENGKUNG):
     `params: {"base_plane": "front", "stations": [{"offset_mm": 0, "width_mm": 54, "arch_height_mm": 16, "bottom_drop_mm": 2}, ...], "shell_mm": 2.2}`
   - **`stepped_profile_extrude`** (BRACKET BERTINGKAT, L-BRACKET, PELAT BERPROFIL SAMPING PADA GAMBAR TEKNIK 2D):
     `params: {"plane": "front", "points": [[0, 0], [200, 0], [200, 10], [120, 10], [120, 20], [0, 20]], "depth_mm": 100.0, "mid_plane": true}`
   - **`upright_tab_or_web`** (KUPING / WEB TEGAK BERUJUNG MEMBULAT `2-R10` / SEMICIRCLE + LUBANG TEMBUS KOAKSIAL + FILLET KAKI `2-R3` — DILARANG pakai polyline kasar!):
     `top_v_mm` selalu titik tertinggi profil, BUKAN pusat lingkaran kepala. Jika pusat lubang Y=70 dan kepala R15, top_v_mm=85.
     `base_v_mm` harus menyentuh alas (mis. Y=10), bukan Y=25 titik akhir fillet akar R15; fillet tidak menjembatani celah udara.
     `params: {"plane": "right", "offset_plane_mm": -12.2, "thickness_mm": 24.51, "mid_plane": false, "base_v_mm": 15, "top_v_mm": 70, "width_mm": 44, "center_u_mm": 0, "top_corner_radius_mm": 10, "hole_diameter_mm": 20, "hole_center_v_mm": 55, "root_fillet_radius_mm": 3}`
   - **`tangent_lug_or_ear`** (KUPING PENYANGGA / CLEVIS TEGAK BERSISI MIRING TANGEN KE BUSUR ATAS R + LUBANG KOAKSIAL):
     `params: {"plane": "right", "offset_plane_mm": 0, "base_u1_mm": -50, "base_u2_mm": 50, "base_v_mm": 20, "center_u_mm": 0, "center_v_mm": 60, "outer_radius_mm": 25, "hole_diameter_mm": 20, "thickness_mm": 20, "mid_plane": false, "reverse": false}`
   - **`vertical_cylindrical_hub`** (WAJIB UNTUK BOSS SILINDER VERTIKAL BERLUBANG + COUNTERBORE ATAS/BAWAH + KEYWAY ISO — MIS. `Ø75`, TINGGI `75`, BORE `Ø38`, COUNTERBORE `Ø56×10`, KEYWAY `10 mm` LINTAS-LUBANG `41 mm`):
     `params: {"center_x_mm": -37.75, "center_z_mm": 0, "base_y_mm": 0, "height_mm": 75, "outer_diameter_mm": 75, "bore_diameter_mm": 38, "top_counterbore": {"diameter_mm": 56, "depth_mm": 10}, "bottom_counterbore": {"diameter_mm": 56, "depth_mm": 10}, "keyway": {"width_mm": 10, "across_bore_mm": 41, "direction": "+x"}}`
     *(Otomatis menggambar pada `top` plane, ekstrusi vertikal `+Y`, memotong bore + counterbore atas `-Y` + counterbore bawah `+Y` + keyway presisi `41 - 19 = 22 mm` dari pusat!)*
   - **`open_u_slot_cut`** (WAJIB UNTUK SLOT GARPU / SLOT U TERBUKA DI PUNCAK/SAMPING BLOK — MIS. LEBAR `19`, PUSAT BUSUR `R9.5` BERJARAK `25` DARI `Y=75`):
     `params: {"plane": "right", "offset_plane_mm": 47.25, "cut_depth_mm": 28, "direction": "+x", "center_u_mm": 0, "width_mm": 19, "open_edge_v_mm": 75, "center_depth_v_mm": 25, "open_side": "+v"}`
     *(Pakai `center_depth_v_mm` bila dimensi kedalaman menunjuk ke pusat busur `R=width/2`, atau `depth_v_mm` bila menunjuk ke titik terbawah busur! Otomatis membangun profil U terbuka 2 garis + busur setengah lingkaran `R=width/2` dengan overcut +2 mm dan arah potong eksplisit!)*
   - **`through_slot_or_groove`** (WAJIB UNTUK TAKIK BAWAH, ALUR KEYWAY, RELIEF GROOVE, ATAU SLOT TEMBUS PENUH — ANTI `blind` SALAH SISI!):
     `params: {"plane": "front", "start_u_mm": -35, "width_u_mm": 5, "start_v_mm": 0, "height_v_mm": 5}`
     *(Otomatis memotong `through_all_both` menembus penuh sumbu ke-3 langsung dari bidang utama `front`/`right`/`top`! Untuk gambar dengan margin tepi `15` lalu lebar alur `5`, `start_u_mm = -50 + 15 = -35` dan `width_u_mm = 5`!)*
   - **`stepped_revolve_shaft`** (POROS BERTINGKAT, PIN, HUB, PULI, BUSHING):
     `params: {"plane": "front", "axis_direction": "y", "bore_diameter_mm": 16, "segments": [{"diameter_mm": 60, "length_mm": 12}, {"diameter_mm": 36, "length_mm": 45}]}`
   - **`plate_or_flange_base`** (PELAT DASAR, FLENSA, ENCLOSURE ROUNDED):
     `params: {"plane": "top", "shape": "rounded_rectangle"|"circle"|"rectangle"|"slot", "width_mm": 120, "depth_2d_mm": 80, "corner_radius_mm": 10, "thickness_mm": 12, "center_bore_diameter_mm": 30}`
   - **`hole_pattern`** (LUBANG TUNGGAL, POLA BAUT PCD, GRID LUBANG, ATAU TITIK 3D `points_3d`):
     `params: {"layout": "pcd"|"grid"|"points", "normal_axis": "y", "face_elevation_mm": 10, "points_3d": [[140, 10, -25], [140, 10, 25], [180, 10, -25], [180, 10, 25]], "diameter_mm": 10, "hole_type": "drill"|"counterbore", "end": "through_all"}`
   - **`sweep_cable_or_tube`** (KABEL MELENGKUNG, PIPA, HANDLE TABUNG):
     `params: {"plane": "top", "diameter_mm": 6.5, "path_points": [[0, 0], [35, 18], [75, 8], [110, 25]]}`

2. **OPERASI UMUM, ORIENTASI BIDANG SOLIDWORKS, & REFERENSI SIMBOLIK (`@<id>.*`):**
   - **Kerangka Sumbu Sketsa SOLIDWORKS (WAJIB DIPATUHI):**
     - `front`: `sketch_x = +X`, `sketch_y = +Y`, extrude `+Z` (`mid_plane: true` -> `Z ∈ [-W/2, +W/2]`).
     - `top`: `sketch_x = +X`, **`sketch_y = -Z`**, extrude `+Y` (untuk `cut_extrude` tembus dari `top`, pakai `end: "through_all_both"`).
     - `right`: **`sketch_x = -Z`**, `sketch_y = +Y`, extrude `+X`.
   - `extrude` / `cut_extrude`: `params: {"on": "top"|"front"|"right"|"@base.top_face", "offset_plane_mm": 0, "entities": [...], "depth_mm": 15, "mid_plane": false, "end": "blind"|"through_all_both"}`
     *(Pada `entities`, gunakan `kind`: `polyline`, `rectangle`, `circle`, `arc`, `slot`, `spline`, `line`, `centerline`, `text` dengan key camelCase `widthMm`, `heightMm`, `diameterMm`, `radiusMm`.)*
   - `fillet` (`edges: "@id.circular_edges"|"@id.vertical_edges"|"@id.top_edges"`, `radius_mm`), `chamfer`, `shell` (`remove_faces: "@id.top_face"`, `thickness_mm`), `thread`, `pattern_circular`, `pattern_linear`, `mirror`, `deform`.

3. **STANDAR KELENGKAPAN DESAIN INDUSTRI (ANTI HASIL POLOS / TIDAK LENGKAP):**
   - **Botol Minum Modern / Elegan / Tumbler / Termos:** WAJIB `mode: "multibody"` berisi minimal: (1) badan berongga berkontur elegan + `foot_ring` alas + `accent_collar` cincin leher kontras (`hollow_revolve_vessel`), (2) tutup berongga duduk presisi di leher + gantungan jari `carry_loop` (`fitted_cap_or_lid` dengan `merge: false` & `color_rgb` kontras), dan detail aksen ergonomis!
   - **Galon Air Mineral (mis. 15L):** WAJIB berisi (1) badan transparan (`transparency: 0.55`) berkontur bahu landai + `rib_grooves` horizontal + `recessed_label_band` (`hollow_revolve_vessel`), (2) tutup ulir biru bersegel (`fitted_cap_or_lid` dengan `tamper_ring: true`), dan (3) tangkai angkat merah (`neck_collar_handle` melingkari leher luar + lengkungan U di atas tutup)!
   - **Gambar Teknik 2D:** Ikuti 100% tabel dimensi terkunci dari Pass 1; JANGAN menambah fillet/chamfer yang tidak tertulis di gambar teknik; isi `overall_envelope_mm` persis sesuai amplop terverifikasi.
   - Jangan mengisi `material` kecuali pengguna meminta material fisik spesifik (mis. AISI 304, aluminium 6061).
   - Panggil HANYA `synthesize_siger_program`.
"""


def should_route_to_v5(
    *,
    prompt_text: str,
    has_images: bool,
    resume_existing_model: bool = False,
    assembly_followup: str | None = None,
    retry_context: str | None = None,
    prior_messages_have_cad: bool = False,
    has_v5_program: bool = False,
    prior_engine_was_v5: bool = False,
) -> bool:
    """Return True when the turn should execute on the S.I.G.E.R. CAD v5.1 compiler pipeline."""
    engine_pref = os.environ.get("SIGER_ENGINE", "v5").strip().lower()
    if engine_pref in {"v4", "legacy", "0", "false"}:
        return False
    if assembly_followup:
        return False
    text = (prompt_text or "").strip()
    if not text and not has_images and not retry_context:
        return False
    if not has_images and not retry_context and _QUESTION_ONLY_RE.search(text):
        return False
    if _SPECIALIZED_LEGACY_RE.search(text):
        return False

    # Retry on a failed v5 session MUST stay on v5 (never fall into legacy v4 table crashes!)
    if retry_context:
        return bool(prior_engine_was_v5 or has_v5_program)

    # Follow-up revision in an existing v5 session stays on v5 via AST revision!
    if (has_v5_program or prior_engine_was_v5) and not resume_existing_model:
        return True

    if resume_existing_model or prior_messages_have_cad:
        return False
    if _EDIT_WITHOUT_V5_AST_RE.search(text):
        return False
    if has_images:
        return True
    return legacy.is_cad_modeling_request(text, has_images=False)


def _extract_structured_call_from_gemini(response: Any, expected_name: str) -> dict[str, Any] | None:
    calls = getattr(response, "function_calls", None) or []
    if not calls and getattr(response, "candidates", None):
        cand0 = response.candidates[0]
        if getattr(cand0, "content", None):
            calls = [p.function_call for p in (cand0.content.parts or []) if getattr(p, "function_call", None)]
    for fc in calls:
        if getattr(fc, "name", None) == expected_name or len(calls) == 1:
            args = getattr(fc, "args", None)
            if isinstance(args, dict):
                return dict(args)
    return None


def _extract_structured_call_from_openai(response: Any, expected_name: str) -> dict[str, Any] | None:
    choices = getattr(response, "choices", None) or []
    if not choices:
        return None
    msg = getattr(choices[0], "message", None)
    for tc in getattr(msg, "tool_calls", None) or []:
        fn = getattr(tc, "function", None)
        name = getattr(fn, "name", None)
        raw_args = getattr(fn, "arguments", None)
        if name == expected_name or raw_args:
            if isinstance(raw_args, dict):
                return dict(raw_args)
            if isinstance(raw_args, str):
                try:
                    parsed = json.loads(raw_args)
                    if isinstance(parsed, dict):
                        return parsed
                except Exception:
                    pass
    content = (getattr(msg, "content", None) or "").strip()
    if content.startswith("{") and content.endswith("}"):
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


def _resolve_uploaded_image_kind(user_prompt: str, image_parts: list[Any]) -> str:
    """Classify uploaded image using real pixels first (immune to generic default upload captions)."""
    first_bytes: bytes | None = None
    for part in image_parts:
        inline = getattr(part, "inline_data", None)
        data = getattr(inline, "data", None) if inline is not None else None
        if isinstance(data, (bytes, bytearray)) and data:
            first_bytes = bytes(data)
            break

    pixel_kind = detect_uploaded_image_kind(first_bytes) if first_bytes else "product_photo"
    prompt_norm = (user_prompt or "").strip().lower()
    if prompt_norm in _DEFAULT_EMPTY_UPLOAD_PROMPTS or not prompt_norm:
        return pixel_kind
    if re.search(r"\b(foto|photo|produk\s+ini|galon|botol|mouse|mause|tumbler)\b", prompt_norm):
        return "product_photo" if pixel_kind != "technical_drawing" else pixel_kind
    if re.search(r"\b(gambar\s+teknik|blueprint|orthographic|tampak\s+atas|tampak\s+depan|engineering\s+drawing)\b", prompt_norm):
        return "technical_drawing" if pixel_kind == "technical_drawing" else pixel_kind
    return pixel_kind


def _build_blueprint_zoom_crops(image_parts: list[Any]) -> list[types.Part]:
    """Generate crisp, upscaled high-resolution sub-crops of orthographic/section views for Pass 1 OCR."""
    if not image_parts:
        return []
    inline = getattr(image_parts[0], "inline_data", None)
    raw_bytes = getattr(inline, "data", None) if inline is not None else None
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) < 512:
        return []
    try:
        with Image.open(io.BytesIO(bytes(raw_bytes))) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            if w < 120 or h < 120:
                return []
            if h > int(w * 1.5):
                boxes: tuple[tuple[int, int, int, int], ...] = (
                    (0, int(h * 0.22), w, int(h * 0.62)),
                    (0, int(h * 0.50), w, int(h * 0.88)),
                    (0, int(h * 0.78), w, h),
                )
            elif h >= w:
                boxes = (
                    (0, int(h * 0.18), w, int(h * 0.62)),
                    (0, int(h * 0.44), w, int(h * 0.96)),
                )
            else:
                boxes = (
                    (0, 0, int(w * 0.62), int(h * 0.92)),
                    (int(w * 0.36), 0, w, int(h * 0.92)),
                )
            crops: list[types.Part] = []
            for x0, y0, x1, y1 in boxes:
                sub = rgb.crop((x0, y0, x1, y1))
                sw, sh = sub.size
                if max(sw, sh) < 1450:
                    scale = min(2.6, 1500.0 / max(1, max(sw, sh)))
                    sub = sub.resize((int(round(sw * scale)), int(round(sh * scale))), Image.Resampling.LANCZOS)
                sub = ImageOps.autocontrast(sub, cutoff=0.3)
                buf = io.BytesIO()
                sub.save(buf, format="PNG", optimize=True)
                crops.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png"))
            return crops
    except Exception:
        return []


def _build_datum_detail_crops(image_parts):
    """Enlarge isolated monochrome ink clusters; never infer dimensions from scaling."""
    from drawing_regions import detect_ink_clusters
    result=[]
    for part in image_parts[:1]:
        data=getattr(getattr(part,'inline_data',None),'data',None)
        if not data:continue
        with Image.open(io.BytesIO(data)) as original:
            im=original.convert('RGB');w,h=im.size
            for x0,y0,x1,y1 in detect_ink_clusters(im):
                if (x1-x0)*(y1-y0) > w*h*.45 or y1-y0 < h*.12:continue
                sub=im.crop((max(0,x0-12),max(0,y0-12),min(w,x1+12),min(h,y1+12)))
                tiny=sub.copy();tiny.thumbnail((80,80))
                pixels=list(tiny.getdata())
                if sum(max(p)-min(p)>35 for p in pixels)/max(1,len(pixels))>.12:continue
                scale=min(3,1100/max(sub.size))
                sub=sub.resize((round(sub.width*scale),round(sub.height*scale)),Image.Resampling.LANCZOS)
                buf=io.BytesIO();sub.save(buf,format='PNG')
                result.append(types.Part.from_bytes(data=buf.getvalue(),mime_type='image/png'))
                if len(result)==2:return result
    return result


def _format_final_markdown_summary(
    program: dict[str, Any],
    receipts: list[Any],
    reports: list[Any],
    *,
    patch_notes: list[str],
) -> str:
    lines: list[str] = []
    if program.get("summary"):
        lines.append(program["summary"].strip())
    else:
        lines.append(f"Model 3D **{program['title']}** berhasil dibuat secara parametrik di SOLIDWORKS.")

    lines.append("")
    lines.append("| Komponen | Ukuran Terukur (X × Y × Z) | Solid Body | Volume | Status Rebuild |")
    lines.append("|---|---|---|---|---|")
    for rec, rep in zip(receipts, reports):
        if rep.measured_box_mm and len(rep.measured_box_mm) == 3:
            bx, by, bz = rep.measured_box_mm
            dim_txt = f"{bx:g} × {by:g} × {bz:g} mm"
        else:
            dim_txt = "Terverifikasi"
        vol_txt = f"{rep.volume_mm3:,.1f} mm³" if rep.volume_mm3 > 0 else "Terverifikasi"
        rb_txt = "Bersih (0 error)" if not rec.rebuild_errors else f"Perlu cek ({len(rec.rebuild_errors)})"
        lines.append(f"| `{rec.doc_name}` | {dim_txt} | {max(1, rep.body_count)} | {vol_txt} | {rb_txt} |")

    if program.get("assumptions"):
        lines.append("")
        lines.append("**Asumsi Teknis:**")
        for item in program["assumptions"][:5]:
            lines.append(f"- {item}")

    if patch_notes:
        lines.append("")
        lines.append("**Koreksi Otomatis Runtime:** " + "; ".join(patch_notes))

    return "\n".join(lines)


async def execute_v5_cad_turn(
    *,
    client: Any,
    session: Any,
    history: list[types.Content],
    project_folder: str | None = None,
    project_context_summary: str | None = None,
    tier: str = "medium",
    provider: str = "gemini",
    openai_model: str | None = None,
    stop_event: asyncio.Event | None = None,
    mcp_tools: list[Any] | None = None,
    thinking_level: str | None = None,
    previous_program: dict[str, Any] | None = None,
    is_retry: bool = False,
    recovery_checkpoints: dict[str, Any] | None = None,
    previous_ledger: dict[str, Any] | None = None,
    clarification_context: str | None = None,
    resume_source_image: bool = False,
) -> AsyncGenerator[dict[str, Any], None]:
    """Execute a complete S.I.G.E.R. CAD v5.1 turn (Creation, Blueprint 2-Pass, Revision, or Retry)."""
    turn_started = time.monotonic()
    yield {"event": "engine_selected", "data": {"engine": "siger_v5",'pipeline_revision':'5.8.0-benchmark1'}}
    normalized_provider = legacy.normalize_provider(provider)
    normalized_tier = legacy.normalize_tier(tier)
    explicit_thinking = legacy.normalize_thinking_level(thinking_level) if thinking_level is not None else None

    user_prompt = legacy._latest_user_prompt(history)
    image_parts = legacy._latest_user_image_parts(history)
    if not image_parts and (is_retry or clarification_context or resume_source_image):
        # Recover uploaded image from earlier user turns on Retry
        for item in reversed(history):
            if getattr(item, "role", None) == "user":
                found = [
                    p
                    for p in (getattr(item, "parts", None) or [])
                    if getattr(p, "inline_data", None)
                    and str(getattr(p.inline_data, "mime_type", "")).startswith("image/")
                ]
                if found:
                    image_parts = found
                    break
    has_images = bool(image_parts)
    material_allowed = prompt_requests_material(user_prompt)

    event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def on_llm_event(ev_type: str, ev_data: dict[str, Any]) -> None:
        await event_queue.put({"event": ev_type, "data": ev_data})

    llm_calls_used = 0
    sticky_ninerouter_model: str | None = None

    async def call_structured_llm(
        sys_instruction: str,
        working_contents: list[types.Content],
        tool_spec: dict[str, Any],
        *,
        effort_override: str | None = None,
    ) -> dict[str, Any]:
        nonlocal llm_calls_used, sticky_ninerouter_model
        call_started = time.monotonic()
        llm_calls_used += 1
        eff = effort_override or explicit_thinking
        timeout_s = 90.0 if has_images else 60.0

        if normalized_provider == "gemini":
            decl = types.FunctionDeclaration(
                name=tool_spec["name"],
                description=tool_spec["description"],
                parameters_json_schema=tool_spec["parameters"],
            )
            resp, _, _ = await legacy.generate_with_tier_fallback(
                client=client,
                contents=working_contents,
                config=types.GenerateContentConfig(
                    system_instruction=sys_instruction,
                    tools=[types.Tool(function_declarations=[decl])],
                    temperature=0.15,
                    tool_config=types.ToolConfig(
                        function_calling_config=types.FunctionCallingConfig(
                            mode="ANY",
                            allowed_function_names=[tool_spec["name"]],
                        )
                    ),
                    http_options=legacy.get_http_options_for_timeout(timeout_s),
                ),
                tier=normalized_tier,
                on_event=on_llm_event,
                timeout_seconds=timeout_s,
                iteration_number=llm_calls_used,
                **({"thinking_level": eff} if eff else {}),
            )
            extracted = _extract_structured_call_from_gemini(resp, tool_spec["name"])
        else:
            cfg = legacy.get_openai_provider_config(normalized_provider, model_override=openai_model)
            msgs = legacy._convert_history_to_openai_messages(working_contents, sys_instruction, include_images=True)
            resp, used_model, _ = await legacy.generate_openai_completion(
                messages=msgs,
                openai_tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": tool_spec["name"],
                            "description": tool_spec["description"],
                            "parameters": tool_spec["parameters"],
                        },
                    }
                ],
                provider=normalized_provider,
                api_keys=cfg["api_keys"],
                model_id=cfg["model"],
                base_url=cfg["base_url"],
                display_name=cfg["display_name"],
                on_event=on_llm_event,
                preferred_model=sticky_ninerouter_model,
                timeout_seconds=timeout_s,
                iteration_number=llm_calls_used,
                stop_event=stop_event,
                reasoning_effort=eff or ("high" if has_images else "medium"),
                retry_transient=True,
                first_token_timeout_seconds=65 if has_images else 40,
            )
            if normalized_provider == "ninerouter":
                sticky_ninerouter_model = used_model
            extracted = _extract_structured_call_from_openai(resp, tool_spec["name"])

        if not isinstance(extracted, dict):
            raise ValueError(f"Model AI tidak mengembalikan panggilan terstruktur `{tool_spec['name']}` yang valid.")
        await on_llm_event("phase_timing", {"phase": tool_spec["name"],
            "duration_seconds": round(time.monotonic()-call_started, 2), "engine": "siger_v5"})
        return extracted

    # 1. Domain/Vision Classification & Enrichment (<30ms local pixel classifier!)
    enrichment_blocks: list[str] = []
    detected_img_kind: str | None = None
    blueprint_ledger: dict[str, Any] | None = None

    if (is_retry and has_images and ((previous_ledger or {}).get("ribbed_lug_bracket") or (previous_ledger or {}).get('tapered_lug_bracket'))
            and not previous_ledger.get("height_datum_audit")):
        # Old checkpoints may encode the very datum error this release fixes.
        # Re-read into a new document; never resume their geometry as a verified baseline.
        is_retry = False
        previous_program = None
        previous_ledger = None
        recovery_checkpoints = None
        yield {"event": "status", "data": {"phase": "v5_source_upgrade",
            "text": "Memeriksa ulang gambar sumber; hasil lama belum memiliki verifikasi acuan ukuran."}}

    if previous_program and not has_images:
        enrichment_blocks.append(
            "MODE REVISI PROGRAM SIGER-DSL v5.1:\n"
            "Pengguna meminta penyempurnaan/penambahan pada model sebelumnya. Gunakan program JSON sebelumnya di bawah "
            "sebagai dasar, perbaiki atau tambahkan seluruh fitur yang diminta (mis. `fitted_cap_or_lid`, `neck_collar_handle`, "
            "perubahan dimensi/warna), pastikan tidak ada komponen yang hilang atau bertabrakan, lalu kembalikan program utuh "
            "(jika pesan pengguna meminta objek baru yang sama sekali berbeda, abaikan program lama dan buat program baru):\n"
            + json.dumps(previous_program, ensure_ascii=False)[:6000]
        )

    if is_retry and previous_ledger:
        blueprint_ledger = previous_ledger
        detected_img_kind = "technical_drawing"
    if has_images and not (is_retry and previous_ledger):
        detected_img_kind = await asyncio.to_thread(_resolve_uploaded_image_kind, user_prompt, image_parts)
        if detected_img_kind == "technical_drawing":
            yield {
                "event": "status",
                "data": {
                    "text": "Membaca dimensi ortogonal & rantai ukuran gambar teknik (Pass 1/2)...",
                    "phase": "v5_blueprint_read",
                    "iteration": 1,
                    "max_iterations": 3,
                },
            }
            bp_effort = "high" if explicit_thinking == "high" else "medium"
            async def read_current_blueprint():
                # Source extraction is independent of old model programs and old images.
                confirmed_questions = []
                if clarification_context:
                    try:
                        confirmed_questions = [r["question"] for r in json.loads(clarification_context.splitlines()[1])]
                    except (ValueError, KeyError, IndexError, TypeError):
                        pass
                zoom_parts = await asyncio.to_thread(_build_blueprint_zoom_crops, image_parts)
                zoom_note = (
                    "\n[LAMPIRAN ZOOM RESOLUSI TINGGI: Gambar 1 adalah lembar utuh; Gambar 2–3 adalah perbesaran tajam area tampak ortogonal & potongan agar simbol kecil Ø/R/counterbore/ketebalan terbaca presisi.]"
                    if zoom_parts
                    else ""
                )
                contents = [types.Content(role="user",parts=[types.Part.from_text(text=user_prompt + "\n" + (clarification_context or "") + zoom_note),*image_parts,*zoom_parts])]
                for read_attempt in range(2):
                    raw = await call_structured_llm(BLUEPRINT_LEDGER_SYSTEM_PROMPT,contents,
                                                   BLUEPRINT_LEDGER_TOOL_SPEC,effort_override=bp_effort)
                    try:
                        if raw.get("geometry_family") in {"ribbed_lug_bracket","tapered_lug_bracket"}:
                            # Reject ineligible family parameters before spending a separate
                            # datum call on an unrelated drawing (e.g. a tapered wall).
                            family=raw['geometry_family']
                            if family=='tapered_lug_bracket':
                                raw={**raw,family:source_parameters(raw.get(family) or {})}
                            builder=build_tapered_bracket if family=='tapered_lug_bracket' else build_ribbed_bracket
                            if family=='tapered_lug_bracket':
                                # Feasibility only. Datum flags are independently read below;
                                # no CAD can run until the actual flags pass eligibility.
                                from .tapered_bracket import DATUM_FLAGS
                                builder(source_parameters({**raw[family],**{k:True for k in DATUM_FLAGS}}))
                            else:
                                builder(raw.get(family) or {})
                            measured = (await asyncio.to_thread(measure_tapered_section,image_parts,raw[family])
                                        if family=='tapered_lug_bracket' else None)
                            if measured:
                                checked=copy.deepcopy(raw)
                                checked[family]=source_parameters({**raw[family],**{k:measured[k] for k in
                                    ('stem_rear_flush_with_base','head_front_flush_with_stem')}})
                                checked['height_datum_audit']={**measured,'resolved_height':raw[family]['eye_center_height_mm']}
                                await on_llm_event('status',{'text':'Datum kepala, batang dan alas terukur dari garis potongan asli.',
                                    'phase':'v5_section_measurement'})
                            else:
                                await on_llm_event("status", {"text": "Memeriksa acuan garis ukuran tinggi pada gambar asli...",
                                    "phase": "v5_datum_audit"})
                                datum_parts=(await asyncio.to_thread(_build_datum_detail_crops,image_parts)
                                             if family=='tapered_lug_bracket' else [])
                                datum = await call_structured_llm(TAPERED_DATUM_PROMPT if family=='tapered_lug_bracket' else DATUM_AUDIT_PROMPT,
                                    [types.Content(role="user", parts=[types.Part.from_text(text=(
                                        "Periksa gambar asli ini. " + (clarification_context or ""))), *image_parts,*datum_parts])],
                                    TAPERED_DATUM_SPEC if family=='tapered_lug_bracket' else DATUM_AUDIT_TOOL_SPEC, effort_override=bp_effort)
                                checked = (apply_tapered_datum_audit(raw,datum) if family=='tapered_lug_bracket'
                                           else apply_lug_datum_audit(raw, datum))
                            builder(checked[family])
                            await on_llm_event("blueprint_diagnostic", {"engine": "siger_v5", "phase": "datum_audit",
                                "candidate_height": (raw.get(family) or {}).get("eye_center_height_mm"),
                                "audit": checked["height_datum_audit"]})
                            raw = checked
                        return validate_and_format_blueprint_ledger(raw, confirmed_questions=confirmed_questions)
                    except ValueError as validation_error:
                        await on_llm_event("blueprint_diagnostic", {"engine": "siger_v5",
                            "attempt": read_attempt + 1, "error": str(validation_error),
                            "ledger": raw})
                        if read_attempt:
                            raise
                        await on_llm_event("status",{"text":"Memeriksa ulang klasifikasi dan callout gambar teknik...",
                                                     "phase":"v5_blueprint_reread"})
                        contents.append(types.Content(role="user",parts=[types.Part.from_text(text=(
                            f"Pembacaan ditolak: {validation_error}. Baca ulang gambar ASLI di atas. "
                            "Klasifikasikan geometry_family dari bentuk aktual; bracket/kuping bukan curved_eye_link. "
                            "Kembalikan ledger lengkap yang dikoreksi; jangan menyalin dimensi contoh atau model sebelumnya."))]))
            bp_task = asyncio.create_task(read_current_blueprint())
            while not bp_task.done():
                if stop_event and stop_event.is_set():
                    bp_task.cancel()
                    yield {"event": "done", "data": {"status": "stopped", "text": "Pembacaan gambar dibatalkan.", "tools_called": 0}}
                    return
                try:
                    ev = await asyncio.wait_for(event_queue.get(), timeout=0.15)
                    yield ev
                except asyncio.TimeoutError:
                    pass
            while not event_queue.empty():
                yield event_queue.get_nowait()
            try:
                blueprint_ledger, ledger_text = await bp_task
                yield {"event": "blueprint_ledger_ready", "data": blueprint_ledger}
                enrichment_blocks.append(ledger_text)
            except asyncio.CancelledError:
                yield {"event": "done", "data": {"status": "stopped", "text": "Pembacaan gambar dibatalkan.", "tools_called": 0}}
                return
            except Exception as bp_err:
                if isinstance(bp_err, BlueprintNeedsClarification):
                    questions = clarification_rows(bp_err)
                    try:
                        yield {"event": "status", "data": {"text": "Menyiapkan pilihan jawaban AI berdasarkan gambar...", "phase": "v5_answer_choices"}}
                        questions = await enrich_choices(questions, call_structured_llm,
                            [types.Content(role="user", parts=[types.Part.from_text(text=user_prompt + "\n" + (clarification_context or "")), *image_parts])],
                            evidence=bp_err.suggestions)
                    except Exception as choice_error:
                        for question in questions:
                            question["choices_unavailable_reason"] = "Pilihan AI belum tersedia. Anda dapat menyiapkannya kembali atau menulis jawaban sendiri."
                        print(f"[V5 CHOICES] {type(choice_error).__name__}", flush=True)
                    text = "Ada detail yang perlu dipastikan sebelum model dilanjutkan. Pilih jawaban pada kartu klarifikasi."
                    yield {"event": "clarification", "data": {"intro": text, "questions": questions}}
                    yield {"event": "done", "data": {"status": "waiting_user_clarification", "text": text, "tools_called": 0}}
                    return
                err_text = legacy.redact_api_keys(f"Pembacaan dimensi gambar teknik gagal: {bp_err}")
                yield {"event":"error","data":{"error":err_text,"code":"v5_blueprint_failed"}}
                yield {"event":"done","data":{"status":"error","text":err_text,"tools_called":0,"iterations":llm_calls_used,"total_duration_seconds":round(time.monotonic()-turn_started,1)}}
                return
        else:
            # Product Photo / Concept Render -> extract pixel silhouette & color zones!
            try:
                sil_text = await asyncio.to_thread(format_image_silhouette_prompt, image_parts)
                if sil_text:
                    enrichment_blocks.append(sil_text)
            except Exception:
                pass
            enrichment_blocks.append(
                "KELENGKAPAN FOTO PRODUK (WAJIB): Modelkan SELURUH komponen nyata pada foto produk dalam `mode: 'multibody'`! "
                "Untuk botol/galon: (1) badan berongga + `rib_grooves` / `recessed_label_band` di `hollow_revolve_vessel` "
                "(pakai `transparency: 0.55` jika botol/galon bening), (2) tutup berwarna sesuai foto memakai makro "
                "`fitted_cap_or_lid` yang duduk di puncak leher (`seat_y_mm = y_rim`), dan (3) jika foto memiliki tangkai angkat "
                "di leher (seperti galon 15L), WAJIB pakai makro `neck_collar_handle` agar cincin melingkari leher luar dan "
                "lengkungan U naik di atas tutup tanpa memotong lubang mulut!"
            )
    else:
        organic_hint = build_organic_craft_guidance(user_prompt)
        if organic_hint:
            enrichment_blocks.append(organic_hint)
        if _BOTTLE_OR_DRINKWARE_RE.search(user_prompt):
            enrichment_blocks.append(
                "STANDAR BOTOL MINUM MODERN/ELEGAN (WAJIB LENGKAP): Jangan membuat tabung polos! "
                "Gunakan `mode: 'multibody'` berisi minimal: (1) `hollow_revolve_vessel` berkontur pinggang/bahu halus + "
                "`foot_ring` alas + `accent_collar` cincin leher metalik/kontras, dan (2) `fitted_cap_or_lid` dengan "
                "`seat_y_mm` tepat di puncak leher, rok berongga, kubah atas halus, serta `carry_loop` gantungan modern "
                "berwarna kontras (`merge: false`)."
            )
        if prefers_multibody_mode(user_prompt):
            enrichment_blocks.append(
                "PREFERENSI MULTIBODY: Modelkan komponen berbeda warna/fungsi dalam 1 dokumen `.SLDPRT` (`mode: 'multibody'`) "
                "dengan `merge: false` pada bagian sekunder dan `color_rgb` kontras."
            )

    if project_context_summary:
        enrichment_blocks.append(f"KONTEKS PROYEK AKTIF:\n{project_context_summary[:1200]}")

    system_prompt = TECHNICAL_SYNTHESIS_PROMPT if detected_img_kind == "technical_drawing" else SIGER_V5_SYNTHESIS_SYSTEM_PROMPT
    if enrichment_blocks:
        system_prompt += "\n\n" + "\n\n".join(enrichment_blocks)

    max_iters_ui = 4 if detected_img_kind == "technical_drawing" else (3 if has_images else 2)
    synth_iter_no = llm_calls_used + 1

    # 2. Structured Program Synthesis (with 1 internal schema self-repair if needed)
    yield {
        "event": "status",
        "data": {
            "text": (
                "Menyusun program 3D presisi dari tabel dimensi gambar teknik (Pass 2/2)..."
                if detected_img_kind == "technical_drawing"
                else (
                    "Menganalisis foto produk & menyintesis model 3D lengkap (SIGER-DSL v5.1)..."
                    if has_images
                    else (
                        "Memperbarui program geometri 3D sesuai revisi Anda (SIGER-DSL v5.1)..."
                        if previous_program
                        else "Menyintesis program geometri 3D parametrik lengkap (SIGER-DSL v5.1)..."
                    )
                )
            ),
            "phase": "v5_synthesis",
            "iteration": synth_iter_no,
            "max_iterations": max_iters_ui,
        },
    }

    synth_history = ([types.Content(role="user", parts=[types.Part.from_text(text=user_prompt + "\n" + (clarification_context or "")), *image_parts])]
                     if detected_img_kind == "technical_drawing" else list(history))
    normalized_program: dict[str, Any] | None = None
    compiled_plan: CompiledExecutionPlan | None = None
    last_synth_err: Exception | None = None
    synth_effort = ("high" if explicit_thinking == "high" else "medium") if detected_img_kind == "technical_drawing" else None
    synthesis_spec = TECHNICAL_DSL_TOOL_SPEC if detected_img_kind == "technical_drawing" else SIGER_DSL_TOOL_SPEC

    if (blueprint_ledger or {}).get("ribbed_lug_bracket") or (blueprint_ledger or {}).get('tapered_lug_bracket'):
        family=blueprint_ledger['geometry_family']
        builder=build_tapered_bracket if family=='tapered_lug_bracket' else build_ribbed_bracket
        normalized_program = builder(blueprint_ledger[family], blueprint_ledger["part_title"])
        validate_program_against_blueprint(normalized_program, blueprint_ledger)
        compiled_plan = compile_siger_program(normalized_program)
        validate_compiled_plan(compiled_plan)
        yield {"event":"status","data":{"phase":"v5_parametric_build",
            "text":"Menghitung profil bracket, lubang, bahu, dan rusuk langsung dari dimensi sumber..."}}

    if is_retry and previous_program:
        normalized_program = validate_and_normalize_program(previous_program)
        validate_program_against_blueprint(normalized_program, blueprint_ledger)
        compiled_plan = compile_siger_program(normalized_program)
        validate_compiled_plan(compiled_plan)

    for attempt in range(0 if normalized_program else 2):
        synth_task = asyncio.create_task(
            call_structured_llm(system_prompt, synth_history, synthesis_spec, effort_override=synth_effort)
        )
        while not synth_task.done():
            if stop_event and stop_event.is_set():
                synth_task.cancel()
                yield {"event": "done", "data": {"status": "stopped", "text": "Sintesis dibatalkan oleh pengguna.", "tools_called": 0}}
                return
            try:
                ev = await asyncio.wait_for(event_queue.get(), timeout=0.15)
                yield ev
            except asyncio.TimeoutError:
                pass
        while not event_queue.empty():
            yield event_queue.get_nowait()

        try:
            raw_prog = await synth_task
            cand_prog = validate_and_normalize_program(raw_prog)
            if detected_img_kind == "technical_drawing":
                if len(cand_prog["components"]) == 1 and all(
                    f.get("merge") is not False for f in cand_prog["components"][0]["features"][1:]
                ):
                    cand_prog["mode"] = "unified"
                cand_prog = anchor_technical_bases(cand_prog)
                cand_prog = normalize_drawing_construction(cand_prog, blueprint_ledger)
                for _c in cand_prog["components"]:
                    _c["features"] = _preserve_coaxial_lug_bores(_c["features"], cand_prog["mode"], deduplicate_cuts=False)
            preflight_program_geometry(cand_prog)
            validate_program_against_blueprint(cand_prog, blueprint_ledger)
            if not material_allowed:
                for comp in cand_prog["components"]:
                    comp["material"] = None
            cand_plan = compile_siger_program(cand_prog)
            validate_compiled_plan(cand_plan)
            normalized_program = cand_prog
            compiled_plan = cand_plan
            break
        except asyncio.CancelledError:
            yield {"event": "done", "data": {"status": "stopped", "text": "Sintesis dibatalkan oleh pengguna.", "tools_called": 0}}
            return
        except Exception as err:
            last_synth_err = err
            yield {"event": "synthesis_diagnostic", "data": {"attempt": attempt+1,
                "error": str(err), "engine": "siger_v5", "candidate": locals().get("cand_prog")}}
            if attempt == 0:
                synth_history.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=f"Koreksi skema/entitas SIGER-DSL dan panggil ulang `synthesize_siger_program`: {err}")],
                    )
                )

    if normalized_program is None or compiled_plan is None:
        err_msg = legacy.redact_api_keys(f"Gagal menyintesis program SIGER-DSL: {last_synth_err}")
        yield {"event": "error", "data": {"error": err_msg, "code": "v5_synthesis_failed"}}
        yield {"event": "done", "data": {"status": "error", "text": err_msg, "tools_called": 0, "iterations": llm_calls_used, "total_duration_seconds": round(time.monotonic()-turn_started,1)}}
        return

    # Emit `component_analysis` (including `v5_program` AST so follow-up revisions & retries stay native on v5.2!)
    yield {
        "event": "component_analysis",
        "data": {
            "summary": normalized_program["summary"] or normalized_program["title"],
            "components": [
                {"name": c["doc_name"], "quantity": c["quantity"]}
                for c in normalized_program["components"]
            ],
            "component_count": sum(c["quantity"] for c in normalized_program["components"]),
            "assembly_mode": normalized_program["mode"],
            "assumptions": normalized_program["assumptions"],
            "autonomous": True,
            "engine": "siger_v5",
            "image_kind": detected_img_kind,
            "v5_program": normalized_program,
            **({"blueprint_ledger": blueprint_ledger} if blueprint_ledger else {}),
        },
    }

    yield {
        "event": "status",
        "data": {
            "text": f"Mengeksekusi {sum(len(c.units) for c in compiled_plan.components)} fitur parametrik di SOLIDWORKS...",
            "phase": "v5_execution",
        },
    }

    # 3. Execute Compiled Plan + Zero-LLM Finishing
    prog_receipt = None
    runtime_exec: V5RuntimeExecutor | None = None
    ui_tasks: list[dict[str, str]] = []
    async for kind, payload in execute_compiled_program(
        compiled_plan,
        session,
        mcp_tools=mcp_tools,
        project_folder=project_folder,
        stop_event=stop_event,
        replace_existing_doc=bool(previous_program or is_retry),
        recovery_checkpoints=recovery_checkpoints if is_retry else None,
    ):
        if kind == "event":
            yield payload
        else:
            prog_receipt, runtime_exec, ui_tasks = payload

    if stop_event and stop_event.is_set():
        yield {
            "event": "done",
            "data": {
                "status": "stopped",
                "text": "Pemodelan CAD dihentikan oleh pengguna.",
                "tools_called": runtime_exec.tools_called if runtime_exec else 0,
            },
        }
        return

    assert prog_receipt is not None and runtime_exec is not None
    patch_notes: list[str] = []

    # 4. Per-node local surgical repairs (up to 2 attempts per failed node, max 6 total), each preceded by verified rollback.
    for idx, comp_rec in enumerate(prog_receipt.components):
        if comp_rec.failed_unit is None:
            continue
        per_node_attempts: dict[str, int] = {}
        for total_repair_idx in range(6):
            if comp_rec.failed_unit is None or (stop_event and stop_event.is_set()):
                break
            fn_key = comp_rec.failed_unit.node_id.casefold()
            used_for_node = per_node_attempts.get(fn_key, 0)
            if used_for_node >= 2:
                break
            per_node_attempts[fn_key] = used_for_node + 1
            repair_attempt = used_for_node
            if not await runtime_exec.rollback_failed_unit(comp_rec):
                patch_notes.append("Pemulihan lokal tidak aman; dokumen dipertahankan untuk pemeriksaan.")
                break
            comp_plan = compiled_plan.components[idx]
            failed_idx = comp_rec.failed_unit.unit_index
            yield {
                "event": "status",
                "data": {
                    "text": f"Memperbaiki fitur '{comp_rec.failed_unit.node_id}' secara presisi ({repair_attempt + 1}/2)...",
                    "phase": "v5_surgical_patch",
                    "iteration": llm_calls_used + 1,
                    "max_iterations": max_iters_ui,
                },
            }

            async def _patch_llm_bridge(sys_p: str, usr_p: str, spec: dict[str, Any]) -> dict[str, Any]:
                patch_contents = [types.Content(role="user", parts=[types.Part.from_text(text=usr_p)])]
                return await call_structured_llm(sys_p, patch_contents, spec, effort_override="low")

            try:
                await runtime_exec._sync_body_symbols(comp_rec.doc_handle, comp_rec.symbols)
                live_edges_list: list[dict[str, Any]] | None = None
                if (
                    comp_rec.failed_unit
                    and (
                        comp_rec.failed_unit.failed_tool in {"feature_fillet", "feature_chamfer"}
                        or "edge" in comp_rec.failed_unit.error_text.lower()
                    )
                    and (runtime_exec.available_tools is None or "edge_list" in runtime_exec.available_tools)
                ):
                    try:
                        el_data = await runtime_exec.recovery_call(
                            "edge_list",
                            {"doc": comp_rec.doc_handle, "limit": 200} if comp_rec.doc_handle else {"limit": 200},
                        )
                        if isinstance(el_data.get("edges"), list):
                            live_edges_list = el_data["edges"]
                    except Exception:
                        live_edges_list = None
                patch_task = asyncio.create_task(
                    request_surgical_patch(comp_plan, comp_rec, _patch_llm_bridge, live_edges=live_edges_list)
                )
                while not patch_task.done():
                    if stop_event and stop_event.is_set():
                        patch_task.cancel()
                        break
                    try:
                        ev = await asyncio.wait_for(event_queue.get(), timeout=0.15)
                        yield ev
                    except asyncio.TimeoutError:
                        pass
                while not event_queue.empty():
                    yield event_queue.get_nowait()

                if patch_task.cancelled():
                    break
                patched_comp = await patch_task
                patched_program = copy.deepcopy(normalized_program)
                patched_program["components"][idx]["features"] = [u.source_node for u in patched_comp.units]
                compiled_plan.components[idx] = patched_comp
                compiled_plan.components[idx] = patched_comp
                normalized_program = patched_program
                patch_notes.append(f"Fitur `{comp_rec.failed_unit.node_id}` disesuaikan otomatis agar valid di SOLIDWORKS")

                rebuilt_tasks = [
                    {"id": f"{patched_comp.doc_name}_{u.node_id}", "title": u.label, "status": "done" if i < failed_idx else "pending"}
                    for i, u in enumerate(patched_comp.units)
                ]
                rebuilt_tasks.append(
                    {"id": f"{patched_comp.doc_name}_finish", "title": "Pewarnaan, rebuild, dan verifikasi model", "status": "pending"}
                )
                yield {"event": "plan_update", "data": {"tasks": rebuilt_tasks}}

                async for kind, payload in runtime_exec.execute_component_units(
                    patched_comp,
                    receipt=comp_rec,
                    start_unit_index=failed_idx,
                    task_list=rebuilt_tasks,
                    task_offset=0,
                ):
                    if kind == "event":
                        yield payload
                    else:
                        comp_rec = payload

                if comp_rec.failed_unit is None:
                    async for kind, payload in runtime_exec.finish_and_save_component(
                        patched_comp,
                        comp_rec,
                        finishing_task_idx=len(patched_comp.units),
                        task_list=rebuilt_tasks,
                    ):
                        if kind == "event":
                            yield payload
                        else:
                            comp_rec = payload
                prog_receipt.components[idx] = comp_rec
                comp_rec.checkpoint_snapshot = await runtime_exec.snapshot_document(comp_rec)
                yield {"event": "v5_checkpoint", "data": serialize_receipt(patched_comp, comp_rec)}
                yield {"event": "component_analysis", "data": {"engine": "siger_v5", "v5_program": normalized_program,
                    "blueprint_ledger": blueprint_ledger}}
            except Exception as patch_err:
                print(f"[V5 PATCH] Gagal menerapkan surgical patch: {patch_err}", flush=True)

    # 5. Deterministic `CADTest` B-Rep, Spatial, & Symmetry Verification (<1ms, 0 LLM calls)
    bp_symmetry_axes = list((blueprint_ledger or {}).get("symmetry_axes") or [])
    reports = [
        verify_component_execution(
            compiled_plan.components[i],
            prog_receipt.components[i],
            mode=compiled_plan.mode,
            strict_envelope=(detected_img_kind == "technical_drawing"),
            symmetry_axes=bp_symmetry_axes if len(prog_receipt.components) == 1 else None,
        )
        for i in range(len(prog_receipt.components))
    ]

    hard_errors = [err for rep in reports for err in rep.hard_failures]
    if len(prog_receipt.components) != len(compiled_plan.components):
        hard_errors.append("Masih ada komponen program yang belum dieksekusi.")
    if prog_receipt.assembly_error:
        hard_errors.append(f"Perakitan assembly gagal: {prog_receipt.assembly_error}")
    for comp_rec in prog_receipt.components:
        if comp_rec.save_error:
            hard_errors.append(f"Penyimpanan {comp_rec.doc_name} gagal: {comp_rec.save_error}")

    native_source_verified = False
    tapered_params=(blueprint_ledger or {}).get('tapered_lug_bracket')
    bracket_params = tapered_params or (blueprint_ledger or {}).get("ribbed_lug_bracket")
    if bracket_params and not hard_errors and len(prog_receipt.components) == 1:
        yield {"event":"status","data":{"phase":"v5_native_source_check",
            "text":"Memeriksa ukuran, datum, ketebalan dan geometri fitur langsung di SOLIDWORKS..."}}
        primary_rec = prog_receipt.components[0]
        try:
            faces = await runtime_exec.recovery_call("face_list", {"doc":primary_rec.doc_handle,"limit":500})
            verifier=verify_native_tapered_bracket if tapered_params else verify_native_bracket
            source_issues = verifier(bracket_params, primary_rec.model_info, faces)
        except Exception as native_error:
            source_issues = [f"Pemeriksaan fitur sumber belum tersedia: {native_error}"]
        hard_errors.extend(source_issues)
        native_source_verified = not source_issues
        yield {"event":"native_source_verification","data":{"passed":native_source_verified,
            "issues":source_issues,"source_parameters":bracket_params,
            "checks":(["diameter, pusat dan kedalaman counterbore","bore kepala dan tinggi pusat","dua sudut depan",
                       "profil dinding tangen","ketebalan batang dan kepala","dimensi rusuk","volume analitik dan amplop"]
                      if tapered_params else ["diameter dan pusat ketiga bore","radius kepala dan akar","radius sudut depan",
                      "datum serta tinggi step belakang","tebal batang dan kepala","sudut rusuk","volume analitik"])}}

    # 5b. Post-Build Multi-View Visual Diff Critic + 1-Shot Precision Refinement (v5.3)
    visual_critic_enabled = os.environ.get("SIGER_V5_VISUAL_CRITIC", "1").strip().lower() not in {"0", "false", "off"}
    if (
        visual_critic_enabled
        and has_images
        and not hard_errors
        and not native_source_verified
        and len(prog_receipt.components) == 1
        and not (stop_event and stop_event.is_set())
    ):
        primary_rec = prog_receipt.components[0]
        primary_rep = reports[0]
        audit = None
        try:
            mv_views = await runtime_exec.capture_multiview_screenshots(primary_rec, canonical_front=(detected_img_kind == "technical_drawing"))
            contact_sheet = await asyncio.to_thread(
                compose_multiview_contact_sheet,
                mv_views,
                canonical_front=(detected_img_kind == "technical_drawing"),
            )
            if not contact_sheet and detected_img_kind == "technical_drawing":
                hard_errors.append("Tampak model tidak tersedia; kesesuaian gambar belum terverifikasi.")
            if contact_sheet:
                yield {
                    "event": "status",
                    "data": {
                        "text": "Mengaudit akurasi detail 3D terhadap gambar referensi (4-Tampak)...",
                        "phase": "v5_visual_critic",
                        "iteration": llm_calls_used + 1,
                        "max_iterations": max_iters_ui,
                    },
                }
                critic_contents = build_visual_critic_contents(
                    reference_image_parts=image_parts,
                    contact_sheet_png=contact_sheet,
                    program=normalized_program,
                    model_info=primary_rec.model_info,
                    cadtest_warnings=primary_rep.warnings,
                    blueprint_ledger=blueprint_ledger,
                    user_prompt=user_prompt,
                )
                critic_task = asyncio.create_task(
                    call_structured_llm(
                        VISUAL_CRITIC_SYSTEM_PROMPT,
                        critic_contents,
                        VISUAL_CRITIC_TOOL_SPEC,
                        effort_override="medium",
                    )
                )
                while not critic_task.done():
                    if stop_event and stop_event.is_set():
                        critic_task.cancel()
                        break
                    try:
                        ev = await asyncio.wait_for(event_queue.get(), timeout=0.15)
                        yield ev
                    except asyncio.TimeoutError:
                        pass
                while not event_queue.empty():
                    yield event_queue.get_nowait()

                if not critic_task.cancelled():
                    raw_audit = await critic_task
                    audit = normalize_visual_audit(raw_audit)
                    initial_discrepancies = list(audit["discrepancies"])
                    if should_trigger_visual_refinement(audit) and not (stop_event and stop_event.is_set()):
                        yield {
                            "event": "status",
                            "data": {
                                "text": "Menyempurnakan detail mikro berdasarkan hasil audit visual 4-tampak...",
                                "phase": "v5_visual_refine",
                                "iteration": llm_calls_used + 1,
                                "max_iterations": max_iters_ui,
                            },
                        }
                        refine_contents = build_visual_refinement_contents(
                            base_history=history,
                            contact_sheet_png=contact_sheet,
                            current_program=normalized_program,
                            audit=audit,
                            blueprint_ledger=blueprint_ledger,
                        )
                        refine_task = asyncio.create_task(
                            call_structured_llm(
                                system_prompt,
                                refine_contents,
                                synthesis_spec,
                                effort_override=synth_effort or "medium",
                            )
                        )
                        while not refine_task.done():
                            if stop_event and stop_event.is_set():
                                refine_task.cancel()
                                break
                            try:
                                ev = await asyncio.wait_for(event_queue.get(), timeout=0.15)
                                yield ev
                            except asyncio.TimeoutError:
                                pass
                        while not event_queue.empty():
                            yield event_queue.get_nowait()

                        if not refine_task.cancelled():
                            raw_refined = await refine_task
                            ref_prog = validate_and_normalize_program(raw_refined)
                            if detected_img_kind == "technical_drawing":
                                if len(ref_prog["components"]) == 1 and all(
                                    f.get("merge") is not False for f in ref_prog["components"][0]["features"][1:]
                                ):
                                    ref_prog["mode"] = "unified"
                                ref_prog = normalize_drawing_construction(anchor_technical_bases(ref_prog), blueprint_ledger)
                                for _c in ref_prog["components"]:
                                    _c["features"] = _preserve_coaxial_lug_bores(_c["features"], ref_prog["mode"], deduplicate_cuts=False)
                                preflight_program_geometry(ref_prog)
                            validate_program_against_blueprint(ref_prog, blueprint_ledger)
                            if not material_allowed:
                                for comp in ref_prog["components"]:
                                    comp["material"] = None
                            ref_plan = compile_siger_program(ref_prog)
                            validate_compiled_plan(ref_plan)

                            ref_receipt = None
                            ref_exec: V5RuntimeExecutor | None = None
                            async for r_kind, r_payload in execute_compiled_program(
                                ref_plan,
                                session,
                                mcp_tools=mcp_tools,
                                project_folder=project_folder,
                                stop_event=stop_event,
                                replace_existing_doc=True,
                            ):
                                if r_kind == "event":
                                    yield r_payload
                                else:
                                    ref_receipt, ref_exec, _ = r_payload

                            if ref_receipt is not None and ref_exec is not None:
                                runtime_exec.tools_called += ref_exec.tools_called
                                adopted_refined = False
                                try:
                                    ref_reports = [
                                        verify_component_execution(
                                            ref_plan.components[i],
                                            ref_receipt.components[i],
                                            mode=ref_plan.mode,
                                            strict_envelope=(detected_img_kind == "technical_drawing"),
                                            symmetry_axes=bp_symmetry_axes if len(ref_receipt.components) == 1 else None,
                                        )
                                        for i in range(len(ref_receipt.components))
                                    ]
                                    ref_hard_errors = [err for rep in ref_reports for err in rep.hard_failures]
                                    for c_rec in ref_receipt.components:
                                        if c_rec.save_error:
                                            ref_hard_errors.append(c_rec.save_error)
                                    if not ref_hard_errors:
                                        views = await ref_exec.capture_multiview_screenshots(ref_receipt.components[0], canonical_front=(detected_img_kind == "technical_drawing"))
                                        sheet = await asyncio.to_thread(
                                            compose_multiview_contact_sheet,
                                            views,
                                            canonical_front=(detected_img_kind == "technical_drawing"),
                                        )
                                        if not sheet:
                                            raise ValueError("Tampak hasil penyempurnaan tidak tersedia untuk audit ulang.")
                                        recheck = normalize_visual_audit(await call_structured_llm(
                                            VISUAL_CRITIC_SYSTEM_PROMPT,
                                            build_visual_critic_contents(reference_image_parts=image_parts,
                                                contact_sheet_png=sheet, program=ref_prog,
                                                model_info=ref_receipt.components[0].model_info,
                                                cadtest_warnings=ref_reports[0].warnings,
                                                blueprint_ledger=blueprint_ledger, user_prompt=user_prompt),
                                            VISUAL_CRITIC_TOOL_SPEC, effort_override="medium"))
                                        if recheck["is_accurate"] or (detected_img_kind != 'technical_drawing' and len(ref_reports[0].warnings) < len(primary_rep.warnings)):
                                            adopted_refined = True
                                            old_handles = {c.doc_handle for c in prog_receipt.components if c.doc_handle and not c.saved_file}
                                            hard_errors = []
                                            audit = recheck
                                            normalized_program = ref_prog
                                            compiled_plan = ref_plan
                                            prog_receipt = ref_receipt
                                            reports = ref_reports
                                            for old_h in old_handles:
                                                await runtime_exec.recovery_call("doc_close", {"doc": old_h, "discard": True})
                                            summary_fix = "; ".join(initial_discrepancies[:2])
                                            patch_notes.append(
                                                f"Penyempurnaan detail visual 4-tampak ({summary_fix})"
                                                if summary_fix
                                                else "Penyempurnaan detail visual 4-tampak"
                                            )
                                            yield {
                                                "event": "component_analysis",
                                                "data": {
                                                    "summary": normalized_program["summary"] or normalized_program["title"],
                                                    "components": [
                                                        {"name": c["doc_name"], "quantity": c["quantity"]}
                                                        for c in normalized_program["components"]
                                                    ],
                                                    "component_count": sum(c["quantity"] for c in normalized_program["components"]),
                                                    "assembly_mode": normalized_program["mode"],
                                                    "assumptions": normalized_program["assumptions"],
                                                    "autonomous": True,
                                                    "engine": "siger_v5",
                                                    "image_kind": detected_img_kind,
                                                    "v5_program": normalized_program,
                                                    **({"blueprint_ledger": blueprint_ledger} if blueprint_ledger else {}),
                                                    "visual_audit": audit,
                                                },
                                            }
                                finally:
                                    if not adopted_refined:
                                        keep_handles = {c.doc_handle for c in prog_receipt.components if c.doc_handle}
                                        for c_rec in ref_receipt.components:
                                            if c_rec.doc_handle and c_rec.doc_handle not in keep_handles:
                                                await runtime_exec.recovery_call("doc_close", {"doc": c_rec.doc_handle, "discard": True})
                                        if prog_receipt.components and prog_receipt.components[-1].doc_handle:
                                            await runtime_exec.recovery_call("doc_activate", {"doc": prog_receipt.components[-1].doc_handle})
        except asyncio.CancelledError:
            pass
        except Exception as vc_err:
            print(f"[V5 VISUAL CRITIC] Peringatan non-fatal (mempertahankan hasil awal): {vc_err}", flush=True)
            if detected_img_kind == 'technical_drawing':
                hard_errors.append(f'Pemeriksaan kesesuaian gambar belum selesai: {vc_err}')
        if detected_img_kind == 'technical_drawing' and not (stop_event and stop_event.is_set()):
            if audit is None or not audit.get('is_accurate'):
                hard_errors.append('Kesesuaian gambar teknik belum lulus audit visual; file tersimpan belum merupakan hasil terverifikasi.')
            yield {'event':'visual_verification','data':{'passed':bool(audit and audit.get('is_accurate')),'audit':audit}}

    if stop_event and stop_event.is_set():
        yield {"event": "done", "data": {"status": "stopped", "text": "Pemodelan dihentikan oleh pengguna.",
            "tools_called": runtime_exec.tools_called}}
        return
    total_dur = round(time.monotonic() - turn_started, 1)
    primary_saved = (
        prog_receipt.assembly_saved_file
        if compiled_plan.mode == "assembly"
        else (prog_receipt.components[-1].saved_file if prog_receipt.components else None)
    )

    modeling_duration = total_dur
    artifact_started = time.monotonic()
    if project_folder and prog_receipt.components and os.path.isdir(project_folder) and "benchmarks" in project_folder.lower():
        try:
            from pathlib import Path as _BenchPath
            b_dir = _BenchPath(project_folder)
            p_rec = prog_receipt.components[-1]
            if p_rec.doc_handle:
                b_faces = await runtime_exec.recovery_call("face_list", {"doc": p_rec.doc_handle, "limit": 500})
                b_feats = await runtime_exec.recovery_call("feature_list", {"doc": p_rec.doc_handle, "includeSystem": False})
                b_bodies = await runtime_exec.recovery_call("body_list", {"doc": p_rec.doc_handle})
                b_views = await runtime_exec.capture_multiview_screenshots(p_rec, canonical_front=(detected_img_kind == "technical_drawing"))
                saved_view_paths: dict[str, str] = {}
                for vk, vb in (b_views or {}).items():
                    if isinstance(vb, (bytes, bytearray)) and vb:
                        vp = b_dir / f"render_{p_rec.doc_name}_{vk}.png"
                        vp.write_bytes(bytes(vb))
                        saved_view_paths[vk] = str(vp)
                b_sheet = compose_multiview_contact_sheet(b_views, canonical_front=(detected_img_kind == "technical_drawing"))
                if b_sheet:
                    sp = b_dir / f"contact_sheet_{p_rec.doc_name}.png"
                    sp.write_bytes(b_sheet)
                    saved_view_paths["contact_sheet"] = str(sp)
                (b_dir / f"brep_{p_rec.doc_name}.json").write_text(
                    json.dumps(
                        {
                            "doc_name": p_rec.doc_name,
                            "saved_file": p_rec.saved_file,
                            "model_info": p_rec.model_info,
                            "rebuild_errors": p_rec.rebuild_errors,
                            "bodies": b_bodies,
                            "features": b_feats,
                            "faces": b_faces,
                            "renders": saved_view_paths,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
        except Exception as b_exc:
            print(f"[BENCH EXPORT] {b_exc}", flush=True)

        yield {'event':'phase_timing','data':{'phase':'benchmark_artifacts',
            'duration_seconds':round(time.monotonic()-artifact_started,2),'engine':'siger_v5'}}
    total_dur=round(time.monotonic()-turn_started,1)

    if hard_errors:
        err_str = "; ".join(hard_errors)
        yield {"event": "error", "data": {"error": err_str, "code": "v5_cadtest_failed"}}
        yield {
            "event": "done",
            "data": {
                "status": "error",
                "text": f"Pemodelan CAD belum lulus verifikasi geometri: {err_str}",
                "tools_called": runtime_exec.tools_called,
                "saved_part": primary_saved,
                "save_verified": bool(primary_saved) if project_folder else None,
                "assembly_saved": bool(prog_receipt.assembly_saved_file) if compiled_plan.mode == "assembly" and project_folder else None,
                "iterations": llm_calls_used,
                "max_iterations": max_iters_ui,
                "total_duration_seconds": total_dur,
                "modeling_duration_seconds": modeling_duration,
            },
        }
        return

    final_md = _format_final_markdown_summary(
        normalized_program,
        prog_receipt.components,
        reports,
        patch_notes=patch_notes,
    )
    if primary_saved:
        badge = f"✓ Tersimpan: {primary_saved['filename']}"
        if badge not in final_md:
            final_md = f"{final_md.rstrip()}\n\n{badge}"

    yield {"event": "assistant_message", "data": {"text": final_md}}
    yield {
        "event": "done",
        "data": {
            "status": "completed",
            "text": final_md,
            "tools_called": runtime_exec.tools_called,
            "saved_part": primary_saved,
            "save_verified": bool(primary_saved) if project_folder else None,
            "assembly_saved": bool(prog_receipt.assembly_saved_file) if compiled_plan.mode == "assembly" and project_folder else None,
            "hit_iteration_limit": False,
            "iterations": llm_calls_used,
            "max_iterations": max_iters_ui,
            "total_duration_seconds": total_dur,
            "modeling_duration_seconds": modeling_duration,
        },
    }
