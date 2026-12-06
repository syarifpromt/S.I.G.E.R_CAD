from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

import orchestrator as agent
from api_safety import MAX_IMAGES, MAX_IMAGE_PIXELS
from drawing_checks import DrawingDimensionChecks, DrawingPatternChecks, DrawingThreadChecks
from drawing_regions import (
    build_smart_view_crops,
    detect_ink_clusters,
    drawing_detail_regions,
    is_probable_technical_drawing,
    select_crops_for_views,
)
from feature_plan import FeaturePlanExecutor
from test_orchestrator_optimizations import FakeClient, FakeSession, function_call, response_with_calls
from vision_pipeline import (
    apply_targeted_reread_patch,
    build_targeted_reread_prompt,
    lock_dimension_table,
    parse_callout_symbols,
    validate_dimension_chains,
    validate_ocr_dimension_table,
    validate_plan_against_locked_table,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "tests" / "fixtures"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def _make_synthetic_blueprint_sheet(width: int = 1600, height: int = 1100) -> tuple[bytes, Image.Image]:
    """Create a realistic synthetic multi-view technical drawing sheet with crisp black strokes."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Sheet border
    draw.rectangle((16, 16, width - 17, height - 17), outline=(30, 30, 30), width=2)
    # Front view (top-left): concentric circles + callout leader marks near edge
    cx, cy = 360, 340
    for r in (160, 115, 85, 45):
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(10, 10, 10), width=3)
    # Leader callout strokes extending slightly right/above front view
    draw.line((cx + 140, cy - 140, cx + 220, cy - 190), fill=(10, 10, 10), width=2)
    draw.rectangle((cx + 220, cy - 205, cx + 290, cy - 178), outline=(10, 10, 10), width=2)

    # Section view A-A (top-right): stepped flange profile + hatching lines
    sx0, sy0, sx1, sy1 = 880, 150, 1430, 560
    draw.rectangle((sx0, sy0, sx0 + 180, sy1), outline=(15, 15, 15), width=3)
    draw.rectangle((sx0 + 180, sy0 + 80, sx1, sy1 - 80), outline=(15, 15, 15), width=3)
    for offset in range(0, 160, 18):
        draw.line((sx0 + offset, sy0, sx0 + min(180, offset + 40), sy0 + 40), fill=(40, 40, 40), width=1)
    # Dimension lines under section view
    draw.line((sx0, sy1 + 45, sx1, sy1 + 45), fill=(10, 10, 10), width=2)

    # Hole/thread notes block (bottom-left)
    for row_idx in range(4):
        y = 780 + row_idx * 28
        draw.line((120, y, 680, y), fill=(20, 20, 20), width=3)

    # Title block (bottom-right)
    draw.rectangle((980, 820, width - 35, height - 35), outline=(20, 20, 20), width=2)
    draw.line((980, 890, width - 35, 890), fill=(20, 20, 20), width=2)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), img


def _sheet_part(png_bytes: bytes | None = None):
    if png_bytes is None:
        png_bytes, _ = _make_synthetic_blueprint_sheet()
    return agent.types.Part.from_bytes(data=png_bytes, mime_type="image/png")


class VisionSmartCroppingTests(unittest.TestCase):
    def test_smart_crops_preserve_exact_original_pixels_and_respect_upload_limits(self):
        valid_fx = _load_fixture("vision_flange_valid.json")
        raw_png, source_img = _make_synthetic_blueprint_sheet(1600, 1100)
        part = _sheet_part(raw_png)

        self.assertTrue(is_probable_technical_drawing(raw_png))
        # Legacy drawing_detail_regions contract remains intact (4 crops for >= 1 MP sheet)
        self.assertEqual(len(drawing_detail_regions([part])), 4)

        regions = valid_fx["pass1_views"]["regions"]
        # Request more than MAX_IMAGES regions to verify hard cap at MAX_IMAGES (6)
        extra_regions = [
            *regions,
            *(
                {
                    "id": f"EXTRA_{i}",
                    "role": "detail_view",
                    "view_name": f"detail_{i}",
                    "source_image": 1,
                    "bbox": [0.05 * i, 0.05 * i, 0.25 + 0.05 * i, 0.28 + 0.05 * i],
                    "has_dense_dimensions": True,
                }
                for i in range(1, 6)
            ),
        ]
        crops = build_smart_view_crops([part], extra_regions, max_crops=10)
        self.assertLessEqual(len(crops), MAX_IMAGES)
        self.assertGreaterEqual(len(crops), 3)

        # Verify section_view (dense) is prioritized ahead of title_block (non-dense)
        roles = [c["role"] for c in crops]
        self.assertEqual(roles[0], "section_view")

        # Verify 1:1 original pixel fidelity (no downscaling or blurring)
        first = crops[0]
        x1, y1, x2, y2 = first["box"]
        with Image.open(io.BytesIO(first["data"])) as cropped_img:
            self.assertEqual(cropped_img.size, (x2 - x1, y2 - y1))
            expected_patch = source_img.crop((x1, y1, x2, y2))
            actual_px = list(cropped_img.get_flattened_data() if hasattr(cropped_img, "get_flattened_data") else cropped_img.getdata())
            expected_px = list(expected_patch.get_flattened_data() if hasattr(expected_patch, "get_flattened_data") else expected_patch.getdata())
            self.assertEqual(actual_px, expected_px)

        # Verify Pass 3 targeted crop selector isolates ONLY problematic views with generous padding
        focused = select_crops_for_views(
            [part],
            crops,
            ["section_A_A"],
            detected_regions=regions,
        )
        self.assertEqual(len(focused), 1)
        self.assertEqual(focused[0]["view_name"], "section_A_A")
        # 9% padding on re-read crop should be >= 6% padding on Pass 1 crop
        sec_initial = next(c for c in crops if c["view_name"] == "section_A_A")
        self.assertGreaterEqual(
            focused[0]["size"][0] * focused[0]["size"][1],
            sec_initial["size"][0] * sec_initial["size"][1],
        )

    def test_ink_cluster_detection_and_24mp_safety_guard(self):
        _, source_img = _make_synthetic_blueprint_sheet(1600, 1100)
        clusters = detect_ink_clusters(source_img)
        self.assertGreaterEqual(len(clusters), 2)

        # Oversized pixel bomb (> MAX_IMAGE_PIXELS = 24 MP) must be rejected safely
        oversized = Image.new("RGB", (6000, 4100), (255, 255, 255))
        self.assertGreater(oversized.width * oversized.height, MAX_IMAGE_PIXELS)
        buf = io.BytesIO()
        oversized.save(buf, format="PNG")
        over_part = _sheet_part(buf.getvalue())
        self.assertEqual(build_smart_view_crops([over_part], None), [])


class CalloutSymbolAndOcrValidationTests(unittest.TestCase):
    def test_parse_callout_symbols_handles_cad_notations_accurately(self):
        p_hole = parse_callout_symbols("4x Ø6 H7 THRU EQUI-SP", kind="diameter")
        self.assertTrue(p_hole["has_diameter_symbol"])
        self.assertTrue(p_hole["through"])
        self.assertTrue(p_hole["equally_spaced"])
        self.assertEqual(p_hole["count"], 4)
        self.assertEqual(p_hole["numbers_mm"], [6.0])  # Never confuses count '4' or fit '7' with Ø6!

        p_pcd = parse_callout_symbols("PCD Ø58 ±0.1", kind="diameter")
        self.assertTrue(p_pcd["is_pcd"])
        self.assertEqual(p_pcd["numbers_mm"], [58.0])

        p_rad = parse_callout_symbols("R3,5", kind="radius")
        self.assertTrue(p_rad["has_radius_symbol"])
        self.assertFalse(p_rad["has_diameter_symbol"])
        self.assertEqual(p_rad["numbers_mm"], [3.5])

        p_thread_fine = parse_callout_symbols("M30×2.5", kind="thread")
        self.assertEqual(p_thread_fine["thread_diameter_mm"], 30.0)
        self.assertEqual(p_thread_fine["thread_pitch_mm"], 2.5)
        self.assertTrue(p_thread_fine["explicit_pitch"])
        self.assertIsNone(p_thread_fine["count"])

        p_thread_coarse = parse_callout_symbols("M10", kind="thread")
        self.assertEqual(p_thread_coarse["thread_diameter_mm"], 10.0)
        self.assertEqual(p_thread_coarse["thread_pitch_mm"], 1.5)
        self.assertFalse(p_thread_coarse["explicit_pitch"])

        # "2×45°" is a chamfer bevel, NOT 2 instances!
        p_chamfer = parse_callout_symbols("2×45°", kind="chamfer")
        self.assertEqual(p_chamfer["chamfer_mm"], 2.0)
        self.assertEqual(p_chamfer["angle_deg"], 45.0)
        self.assertIsNone(p_chamfer["count"])

        p_c_chamfer = parse_callout_symbols("C1.5", kind="chamfer")
        self.assertEqual(p_c_chamfer["chamfer_mm"], 1.5)
        self.assertEqual(p_c_chamfer["angle_deg"], 45.0)

        p_inch = parse_callout_symbols('1 1/2"', kind="linear", source_units="inch")
        self.assertAlmostEqual(p_inch["numbers_mm"][0], 38.1, places=3)

    def test_ocr_table_validator_rejects_assumptions_and_symbol_confusions(self):
        valid_table = _load_fixture("vision_flange_valid.json")["pass2_table"]
        normalized = validate_ocr_dimension_table(valid_table)
        self.assertEqual(len(normalized["dimensions"]), 14)

        # 1. Invented assumption text in Pass 2 must fail
        bad_assumed = copy.deepcopy(valid_table)
        bad_assumed["dimensions"][0]["raw_text"] = "asumsi Ø75?"
        with self.assertRaisesRegex(ValueError, "dilarang memasukkan ukuran asumsi"):
            validate_ocr_dimension_table(bad_assumed)

        # 2. Radius 'R15' misclassified as diameter Ø30 or Ø15 must fail
        bad_radius = copy.deepcopy(valid_table)
        bad_radius["dimensions"][12].update(raw_text="R15", kind="diameter", value_mm=30.0)
        with self.assertRaisesRegex(ValueError, "radius R, bukan diameter"):
            validate_ocr_dimension_table(bad_radius)

        # 3. Multiplicity count '4' confused as hole diameter in '4x Ø6' must fail
        bad_count_dia = copy.deepcopy(valid_table)
        bad_count_dia["dimensions"][5]["value_mm"] = 4.0
        with self.assertRaisesRegex(ValueError, "tidak cocok dengan angka diameter"):
            validate_ocr_dimension_table(bad_count_dia)

        # 4. Thread pitch mismatch against 'M30×2.5' must fail
        bad_thread = copy.deepcopy(valid_table)
        bad_thread["dimensions"][7]["pitch_mm"] = 3.5
        with self.assertRaisesRegex(ValueError, "pitch_mm=3.5 bertentangan"):
            validate_ocr_dimension_table(bad_thread)


class DimensionChainValidatorAndLockingTests(unittest.TestCase):
    def test_valid_fixture_passes_without_reread_and_locks_cleanly(self):
        valid_fx = _load_fixture("vision_flange_valid.json")
        ocr_table = validate_ocr_dimension_table(valid_fx["pass2_table"])
        chain = validate_dimension_chains(ocr_table)
        self.assertTrue(chain["valid"])
        self.assertFalse(chain["needs_reread"])
        self.assertEqual(chain["conflicts"], [])
        self.assertEqual(chain["low_confidence"], [])

        locked = lock_dimension_table(ocr_table, reread_performed=False)
        self.assertTrue(locked["locked"])
        self.assertFalse(locked["reread_performed"])
        self.assertEqual(len(locked["locked_threads"]), 1)
        self.assertEqual(locked["locked_threads"][0]["size"], "M30x2.5")
        self.assertEqual(locked["locked_threads"][0]["length_mm"], 20.0)
        self.assertEqual(len(locked["locked_patterns"]), 1)
        self.assertEqual(locked["locked_patterns"][0]["count"], 4)
        self.assertEqual(locked["locked_patterns"][0]["pcd_mm"], 58.0)
        self.assertTrue(locked["locked_patterns"][0]["equally_spaced"])

    def test_conflict_fixture_flags_all_geometric_errors_and_resolves_via_reread_patch(self):
        conflict_fx = _load_fixture("vision_flange_conflicts.json")
        ocr_table = validate_ocr_dimension_table(conflict_fx["pass2_conflicting_table"])
        chain = validate_dimension_chains(ocr_table)

        self.assertFalse(chain["valid"])
        self.assertTrue(chain["needs_reread"])
        codes = {c["code"] for c in chain["conflicts"]}
        self.assertIn("DIAMETER_HIERARCHY_CONFLICT", codes)
        self.assertIn("COUNTERBORE_SMALLER_THAN_BORE", codes)
        self.assertIn("PCD_OUTER_BREAKTHROUGH", codes)
        self.assertIn("SEGMENT_SUM_MISMATCH", codes)

        low_ids = {item["id"] for item in chain["low_confidence"]}
        self.assertIn("D8", low_ids)  # confidence 0.55 < 0.78
        self.assertEqual(set(chain["problematic_views"]), {"section_A_A", "front_view", "hole_thread_notes"})

        # Also check PCD inner collision (PCD <= center_bore + bolt_diameter)
        inner_collision_table = copy.deepcopy(ocr_table)
        for row in inner_collision_table["dimensions"]:
            if row["id"] == "D3":
                row.update(raw_text="Ø20 THRU", value_mm=20.0)
            elif row["id"] == "D4":
                row.update(raw_text="Ø26", value_mm=26.0)
            elif row["id"] == "D5":
                row.update(raw_text="PCD Ø24", value_mm=24.0)  # 24 <= 20 + 6
        inner_chain = validate_dimension_chains(validate_ocr_dimension_table(inner_collision_table))
        self.assertIn("PCD_INNER_COLLISION", {c["code"] for c in inner_chain["conflicts"]})

        # Locking an unresolved table must fail closed
        with self.assertRaisesRegex(ValueError, "konflik matematis"):
            lock_dimension_table(ocr_table)

        # Prompt highlights exact conflict codes and low-confidence callouts
        prompt = build_targeted_reread_prompt(ocr_table, chain)
        self.assertIn("DIAMETER_HIERARCHY_CONFLICT", prompt)
        self.assertIn("PCD_OUTER_BREAKTHROUGH", prompt)
        self.assertIn("SEGMENT_SUM_MISMATCH", prompt)
        self.assertIn("M30×2.5", prompt)

        # Applying Pass 3 reread patch resolves every conflict and locks the table
        patched = apply_targeted_reread_patch(ocr_table, conflict_fx["pass3_reread_patch"])
        post_chain = validate_dimension_chains(patched)
        self.assertTrue(post_chain["valid"])
        self.assertFalse(post_chain["needs_reread"])

        locked = lock_dimension_table(patched, reread_performed=True)
        self.assertTrue(locked["locked"])
        self.assertTrue(locked["reread_performed"])

    def test_pass4_plan_locking_enforces_locked_table_on_feature_plan_and_blueprint(self):
        valid_fx = _load_fixture("vision_flange_valid.json")
        locked = lock_dimension_table(validate_ocr_dimension_table(valid_fx["pass2_table"]))

        # 1. Valid Feature Plan + Blueprint pass cleanly
        executor = FeaturePlanExecutor()
        executor.set_locked_table(locked)
        accepted = executor.accept(valid_fx["valid_feature_plan"])
        self.assertEqual(len(accepted["features"]), 10)
        validate_plan_against_locked_table(valid_fx["pass4_autonomous_report"]["blueprint"], locked)

        # 2. Deviating outer diameter (Ø75 -> Ø70) is rejected
        bad_od = copy.deepcopy(valid_fx["valid_feature_plan"])
        bad_od["features"][0]["dimensions"]["diameterMm"] = 70.0
        with self.assertRaisesRegex(ValueError, "menyimpang dari dimensi terkunci D1"):
            executor.accept(bad_od)

        # 3. Deviating bore diameter without ref (Ø20 -> Ø22) is rejected
        bad_bore = copy.deepcopy(valid_fx["valid_feature_plan"])
        bad_bore["features"][4].pop("dimension_refs", None)
        bad_bore["features"][4]["dimensions"]["diameterMm"] = 22.0
        with self.assertRaisesRegex(ValueError, "menyimpang dari diameter tabel dimensi terkunci"):
            executor.accept(bad_bore)

        # 4. Deviating thread pitch (M30x2.5 -> M30x3.0) or missing thread is rejected
        bad_thread = copy.deepcopy(valid_fx["valid_feature_plan"])
        bad_thread["features"][3].pop("dimension_refs", None)
        bad_thread["features"][3]["dimensions"]["pitchMm"] = 3.0
        with self.assertRaisesRegex(ValueError, "pitch"):
            executor.accept(bad_thread)

        missing_thread = copy.deepcopy(valid_fx["valid_feature_plan"])
        missing_thread["features"] = [f for f in missing_thread["features"] if f["operation"] != "thread"]
        for idx, feat in enumerate(missing_thread["features"], 1):
            feat["step"] = idx
        with self.assertRaisesRegex(ValueError, "melewatkan ulir terkunci D8"):
            executor.accept(missing_thread)

        # 5. Deviating pattern count (4x -> 6x) is rejected
        bad_pattern = copy.deepcopy(valid_fx["valid_feature_plan"])
        bad_pattern["features"][7].pop("dimension_refs", None)
        bad_pattern["features"][7]["dimensions"]["count"] = 6
        with self.assertRaisesRegex(ValueError, "count=6 menyimpang"):
            executor.accept(bad_pattern)

        # 6. Blueprint envelope deviation (75x75x40 -> 75x75x48) is rejected
        bad_bp = copy.deepcopy(valid_fx["pass4_autonomous_report"]["blueprint"])
        bad_bp["component_dimensions_mm"][0]["height"] = 48.0
        with self.assertRaisesRegex(ValueError, "menyimpang dari ukuran envelope tabel terkunci"):
            validate_plan_against_locked_table(bad_bp, locked)


class MultiPassVisionEndToEndAsyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        self.enterContext(patch.object(agent, "generate_with_tier_fallback", offline))

    async def test_clean_sheet_runs_pass1_pass2_pass4_without_reread_or_user_questions(self):
        valid_fx = _load_fixture("vision_flange_valid.json")
        sheet_part = _sheet_part()
        client = FakeClient([
            response_with_calls(function_call("detect_drawing_views", valid_fx["pass1_views"])),
            response_with_calls(function_call("extract_dimension_table", valid_fx["pass2_table"])),
            response_with_calls(function_call("plan_autonomous_design", valid_fx["pass4_autonomous_report"])),
        ])
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Buat part sesuai gambar teknik ini."), sheet_part])]

        events = [e async for e in agent.analyze_autonomous_design(client=client, history=history, multi_pass_vision=True)]
        self.assertFalse(any(e["event"] == "clarification" for e in events))
        self.assertEqual(len(client.calls), 3)  # Pass 1 + Pass 2 + Pass 4 (zero Pass 3 re-read)

        analysis = next(e["data"] for e in events if e["event"] == "component_analysis")
        self.assertTrue(analysis["autonomous"])
        self.assertIn("locked_dimension_table", analysis)
        self.assertTrue(analysis["locked_dimension_table"]["locked"])
        self.assertFalse(analysis["locked_dimension_table"]["reread_performed"])
        # Pass 4 prompt received the locked dimension table
        self.assertIn("TABEL DIMENSI TERKUNCI", str(client.calls[2][1].system_instruction))

    async def test_conflicting_sheet_triggers_single_targeted_reread_and_locks_table(self):
        valid_fx = _load_fixture("vision_flange_valid.json")
        conflict_fx = _load_fixture("vision_flange_conflicts.json")
        sheet_part = _sheet_part()
        client = FakeClient([
            response_with_calls(function_call("detect_drawing_views", valid_fx["pass1_views"])),
            response_with_calls(function_call("extract_dimension_table", conflict_fx["pass2_conflicting_table"])),
            response_with_calls(function_call("reread_targeted_dimensions", conflict_fx["pass3_reread_patch"])),
            response_with_calls(function_call("plan_autonomous_design", valid_fx["pass4_autonomous_report"])),
        ])
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Modelkan flensa ini."), sheet_part])]

        events = [e async for e in agent.analyze_autonomous_design(client=client, history=history, multi_pass_vision=True)]
        self.assertFalse(any(e["event"] == "clarification" for e in events))
        self.assertEqual(len(client.calls), 4)  # Pass 1 + Pass 2 + 1x Pass 3 Reread + Pass 4

        # Verify Pass 3 call received conflict highlights and focused crops (excluding title_block)
        pass3_config = client.calls[2][1]
        pass3_contents_text = str(client.calls[2][2])
        self.assertIn("DIAMETER_HIERARCHY_CONFLICT", str(pass3_config.system_instruction))
        self.assertIn("PCD_OUTER_BREAKTHROUGH", str(pass3_config.system_instruction))
        self.assertIn("SEGMENT_SUM_MISMATCH", str(pass3_config.system_instruction))
        self.assertIn("CROP FOKUS VERIFIKASI ULANG", pass3_contents_text)
        self.assertNotIn("tampak='title_block'", pass3_contents_text)

        analysis = next(e["data"] for e in events if e["event"] == "component_analysis")
        locked = analysis["locked_dimension_table"]
        self.assertTrue(locked["locked"])
        self.assertTrue(locked["reread_performed"])
        by_id = {d["id"]: d for d in locked["dimensions"]}
        self.assertEqual(by_id["D3"]["value_mm"], 20.0)
        self.assertEqual(by_id["D5"]["value_mm"], 58.0)
        self.assertEqual(by_id["D10"]["value_mm"], 12.0)

    async def test_photo_input_skips_ocr_dimension_table_cleanly(self):
        valid_fx = _load_fixture("vision_flange_valid.json")
        photo_views = {"image_kind": "photo", "source_units": "mm", "regions": []}
        photo_report = copy.deepcopy(valid_fx["pass4_autonomous_report"])
        photo_report["image_kind"] = "photo"
        photo_report["view_mapping"] = [photo_report["view_mapping"][0]]
        client = FakeClient([
            response_with_calls(function_call("detect_drawing_views", photo_views)),
            response_with_calls(function_call("plan_autonomous_design", photo_report)),
        ])
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Buat 3D dari foto ini."), _sheet_part()])]
        events = [e async for e in agent.analyze_autonomous_design(client=client, history=history, multi_pass_vision=True)]
        called_specs = [c[1].tools[0].function_declarations[0].name for c in client.calls]
        self.assertEqual(called_specs, ["detect_drawing_views", "plan_autonomous_design"])
        analysis = next(e["data"] for e in events if e["event"] == "component_analysis")
        self.assertNotIn("locked_dimension_table", analysis)
        self.assertEqual(analysis["image_kind"], "photo")

    async def test_final_presave_check_blocks_wrong_bbox_or_missing_pattern_and_saves_when_verified(self):
        valid_fx = _load_fixture("vision_flange_valid.json")
        locked = lock_dimension_table(validate_ocr_dimension_table(valid_fx["pass2_table"]))

        # Verify standalone check classes first
        dim_checks = DrawingDimensionChecks()
        dim_checks.register_locked_table(locked)
        self.assertIsNotNone(dim_checks.check("SteppedFlange", [70.0, 75.0, 40.0]))
        self.assertIsNone(dim_checks.check("SteppedFlange", [75.0, 40.0, 75.0]))

        thread_checks = DrawingThreadChecks()
        thread_checks.register_locked_table(locked)
        self.assertTrue(thread_checks.issues())
        thread_checks.record("feature_thread", {"size": "M30x2.5", "depthMm": 20.0}, {"doc": "SteppedFlange"})
        self.assertEqual(thread_checks.issues(), [])

        pattern_checks = DrawingPatternChecks()
        pattern_checks.register_locked_table(locked)
        self.assertTrue(pattern_checks.issues())
        pattern_checks.record("feature_pattern_circular", {"count": 4, "angleDeg": 360.0}, {"doc": "SteppedFlange"})
        self.assertEqual(pattern_checks.issues(), [])

        # Prepare pre-analyzed component_analysis with locked_dimension_table for execute_cad_turn
        report = agent.validate_spatial_plan(copy.deepcopy(valid_fx["pass4_autonomous_report"]))
        analysis = agent.normalize_component_analysis(report)
        analysis.update(
            autonomous=True,
            assembly_mode="unified",
            assumptions=report["assumptions"],
            image_kind="technical_drawing",
            blueprint=report["blueprint"],
            view_mapping=report["view_mapping"],
            shape_checks=report["shape_checks"],
            spatial_reviewed=True,
            locked_dimension_table=locked,
        )

        compact_plan = {
            "features": [
                {
                    "step": 1,
                    "id": "BaseFlange",
                    "component": "SteppedFlange",
                    "operation": "extrude",
                    "parent": None,
                    "reference": {"kind": "plane", "name": "top"},
                    "dimensions": {"diameterMm": 75.0, "depthMm": 40.0},
                    "dimension_refs": {"diameterMm": "D1", "depthMm": "D12"},
                    "description": "Silinder dasar flensa Ø75 tinggi 40 mm",
                },
                {
                    "step": 2,
                    "id": "NeckThread",
                    "component": "SteppedFlange",
                    "operation": "thread",
                    "parent": "BaseFlange",
                    "reference": {"kind": "face", "name": "neck_face"},
                    "dimensions": {"diameterMm": 30.0, "pitchMm": 2.5, "lengthMm": 20.0},
                    "dimension_refs": {"diameterMm": "D8", "pitchMm": "D8", "lengthMm": "D9"},
                    "description": "Ulir luar M30x2.5 sepanjang 20 mm",
                },
                {
                    "step": 3,
                    "id": "BoltHoleSeed",
                    "component": "SteppedFlange",
                    "operation": "cut_extrude",
                    "parent": "BaseFlange",
                    "reference": {"kind": "plane", "name": "top"},
                    "dimensions": {"diameterMm": 6.0, "depthMm": 12.0, "centerOffsetMm": 29.0},
                    "dimension_refs": {"diameterMm": "D6", "depthMm": "D10", "centerOffsetMm": "D5"},
                    "description": "Lubang baut Ø6 THRU pada PCD Ø58",
                },
                {
                    "step": 4,
                    "id": "BoltHolePattern",
                    "component": "SteppedFlange",
                    "operation": "pattern_circular",
                    "parent": "BoltHoleSeed",
                    "reference": {"kind": "axis", "name": "center_axis"},
                    "dimensions": {"count": 4, "angleDeg": 360.0},
                    "dimension_refs": {"count": "D7"},
                    "description": "Pola melingkar 4x EQUI-SP",
                },
            ],
            "assumptions": report["assumptions"],
        }

        class NativeModelSession(FakeSession):
            def __init__(self, box_size: list[float]):
                super().__init__()
                self.box_size = box_size

            async def call_tool(self, name: str, arguments: dict | None = None):
                arguments = arguments or {}
                res = await super().call_tool(name, arguments)
                if name == "sketch_start":
                    res.content = [SimpleNamespace(
                        type="text",
                        text=json.dumps({"doc": self.document["title"], "sketch": "Sketch1", "frame": {"normal": [0, 1, 0]}}),
                    )]
                elif name == "sketch_finish":
                    res.content = [SimpleNamespace(
                        type="text",
                        text=json.dumps({"doc": self.document["title"], "sketch": "Sketch1", "contours": {"status": "closed"}}),
                    )]
                elif name == "model_info":
                    res.content = [SimpleNamespace(
                        type="text",
                        text=json.dumps({
                            "doc": self.document["title"],
                            "bodies": [{"type": "solid"}],
                            "box": {"size": list(self.box_size)},
                        }),
                    )]
                return res

        # Case A: Wrong bounding box [68, 40, 75] AND missing pattern -> autosave blocked!
        with tempfile.TemporaryDirectory() as tmp_bad:
            bad_session = NativeModelSession([68.0, 40.0, 75.0])
            bad_client = FakeClient([
                response_with_calls(function_call("doc_new", {"name": "SteppedFlange"})),
                response_with_calls(function_call("submit_feature_plan", compact_plan)),
                response_with_calls(function_call("sketch_start", {"on": {"name": "top"}})),
                response_with_calls(
                    function_call("sketch_add", {"entities": [{"type": "circle", "center": [0, 0], "diameterMm": 75.0}]}),
                    function_call("sketch_finish", {}),
                ),
                response_with_calls(function_call("feature_extrude", {"name": "BaseFlange", "depthMm": 40.0})),
                response_with_calls(function_call("feature_thread", {"size": "M30x2.5", "depthMm": 20.0})),
                response_with_calls(function_call("doc_rebuild", {}), function_call("model_info", {})),
            ])
            bad_events = [
                e async for e in agent.execute_cad_turn(
                    client=bad_client,
                    session=bad_session,
                    gemini_tools=[],
                    history=[agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Buat flensa."), _sheet_part()])],
                    component_analysis=copy.deepcopy(analysis),
                    autonomous_design=True,
                    require_feature_plan=True,
                    multi_pass_vision=True,
                    project_folder=tmp_bad,
                    max_iterations=7,
                )
            ]
            autosave_err = next((e["data"]["error"] for e in bad_events if e["event"] == "autosave_error"), None)
            self.assertIsNotNone(autosave_err)
            self.assertIn("Verifikasi akhir terhadap tabel dimensi terkunci gagal", autosave_err)
            self.assertEqual(list(Path(tmp_bad).glob("*.SLDPRT")), [])

        # Case B: Exact locked dimensions [75, 40, 75] + thread M30x2.5 + 4x circular pattern -> saves .SLDPRT!
        with tempfile.TemporaryDirectory() as tmp_ok:
            ok_session = NativeModelSession([75.0, 40.0, 75.0])
            ok_client = FakeClient([
                response_with_calls(function_call("doc_new", {"name": "SteppedFlange"})),
                response_with_calls(function_call("submit_feature_plan", compact_plan)),
                # Step 1: BaseFlange
                response_with_calls(function_call("sketch_start", {"on": {"name": "top"}})),
                response_with_calls(
                    function_call("sketch_add", {"entities": [{"type": "circle", "center": [0, 0], "diameterMm": 75.0}]}),
                    function_call("sketch_finish", {}),
                ),
                response_with_calls(function_call("feature_extrude", {"name": "BaseFlange", "depthMm": 40.0})),
                # Step 2: NeckThread
                response_with_calls(function_call("feature_thread", {"size": "M30x2.5", "depthMm": 20.0})),
                # Step 3: BoltHoleSeed
                response_with_calls(function_call("sketch_start", {"on": {"name": "top"}})),
                response_with_calls(
                    function_call("sketch_add", {"entities": [{"type": "circle", "center": [29.0, 0], "diameterMm": 6.0}]}),
                    function_call("sketch_finish", {}),
                ),
                response_with_calls(function_call("feature_extrude", {"name": "BoltHoleSeed", "depthMm": 12.0, "cut": True})),
                # Step 4: BoltHolePattern + verification
                response_with_calls(
                    function_call("feature_pattern_circular", {"count": 4, "angleDeg": 360.0}),
                    function_call("doc_rebuild", {}),
                    function_call("model_info", {}),
                ),
            ])
            ok_events = [
                e async for e in agent.execute_cad_turn(
                    client=ok_client,
                    session=ok_session,
                    gemini_tools=[],
                    history=[agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Buat flensa."), _sheet_part()])],
                    component_analysis=copy.deepcopy(analysis),
                    autonomous_design=True,
                    require_feature_plan=True,
                    multi_pass_vision=True,
                    project_folder=tmp_ok,
                    max_iterations=10,
                )
            ]
            self.assertFalse(any(e["event"] == "autosave_error" for e in ok_events), str([e for e in ok_events if e["event"] == "autosave_error"]))
            autosave_ev = next((e["data"] for e in ok_events if e["event"] == "autosave"), None)
            self.assertIsNotNone(autosave_ev)
            saved_files = list(Path(tmp_ok).glob("*.SLDPRT"))
            self.assertEqual(len(saved_files), 1)
            self.assertEqual(saved_files[0].name, "SteppedFlange.SLDPRT")

    async def test_bracket83_regressions_sticky_model_autoseed_intermediate_bbox_and_nudge_reset(self):
        # 1. Sticky 9Router model stays on cx/gpt-6-luna even when messages have no images in later iterations
        from unittest.mock import AsyncMock
        create = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="OK", tool_calls=[]))]))
        fake_oai = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
        with patch.object(agent, "AsyncOpenAI", return_value=fake_oai):
            _, used_model, _ = await agent.generate_openai_completion(
                [{"role": "user", "content": "lanjutkan tahap berikutnya"}],
                None,
                provider="ninerouter",
                api_keys=["offline-key"],
                model_id="auto",
                preferred_model="cx/gpt-6-luna",
                base_url="http://offline.test/v1",
                reasoning_effort="high",
            )
            self.assertEqual(used_model, "cx/gpt-6-luna")
            self.assertEqual(create.call_args.kwargs["model"], "cx/gpt-6-luna")

        # 2. Symmetric linear half-spans (150/2=75, 126/2=63) are accepted in locked dimension table
        bracket_table = validate_ocr_dimension_table({
            "source_units": "mm",
            "components": [{"name": "Bracket", "quantity": 1}],
            "views_detected": ["R2", "R4", "R6"],
            "dimensions": [
                {"id": "D01", "raw_text": "150", "kind": "linear", "value_mm": 150.0, "view_origin": "R2", "target_feature": "overall_length", "role": "envelope_length", "confidence": 0.96},
                {"id": "D02", "raw_text": "126", "kind": "linear", "value_mm": 126.0, "view_origin": "R2", "target_feature": "hole_span", "confidence": 0.95},
                {"id": "D05", "raw_text": "2-Ø10", "kind": "diameter", "value_mm": 10.0, "count": 2, "view_origin": "R2", "target_feature": "top_mounting_holes", "role": "hole_diameter", "confidence": 0.94},
                {"id": "D18", "raw_text": "Ø50", "kind": "diameter", "value_mm": 50.0, "view_origin": "R2", "target_feature": "top_boss", "role": "outer_diameter", "confidence": 0.97},
            ],
            "envelope_bindings": [{"component": "Bracket", "length_mm": 150.0, "width_mm": 61.0, "height_mm": 101.0}],
        })
        locked = lock_dimension_table(bracket_table)
        self.assertIn(75.0, locked["allowed_values_mm"]["bracket"])
        self.assertIn(63.0, locked["allowed_values_mm"]["bracket"])

        # 3. Auto-seed from protected_blueprint runs Step 1 immediately (no submit_feature_plan stall),
        #    intermediate model_info does NOT emit final-envelope error, reference image stays retained,
        #    and nudge_count resets after real geometry progress!
        bp_report = agent.validate_spatial_plan({
            "summary": "Bracket",
            "components": [{"name": "Bracket", "quantity": 1}],
            "assembly_mode": "unified",
            "assumptions": ["Tebal pelat 10 mm."],
            "image_kind": "technical_drawing",
            "view_mapping": [
                {"view": "R2", "plane": "xz", "evidence": "Boss Ø50 bundar", "round_axes": ["y"], "round_features": ["Top_Boss_Extrude"], "side_features": []},
                {"view": "R6", "plane": "yz", "evidence": "Profil samping", "round_axes": [], "round_features": [], "side_features": ["Top_Boss_Extrude"]},
            ],
            "shape_checks": ["Boss tegak Y"],
            "blueprint": {
                "part_name": "Bracket",
                "units": "mm",
                "views_detected": ["R2", "R6"],
                "origin_strategy": "Origin di pusat boss",
                "axis_ranges_mm": {"x": [-75.0, 75.0], "y": [-56.0, 45.0], "z": [-28.0, 33.0]},
                "paired_layouts": [],
                "overall_dimensions_mm": {"length": 150.0, "width": 61.0, "height": 101.0},
                "component_dimensions_mm": [{"component": "Bracket", "length": 150.0, "width": 61.0, "height": 101.0}],
                "assumptions": ["Tebal pelat 10 mm."],
                "feature_sequence": [
                    {"step": 1, "feature": "Pelat utama", "component": "Bracket", "cad_name": "Main_Profile_Extrude",
                     "axis": "y", "profile_view": "R2", "operation_type": "extrude", "key_dimensions": {"depthMm": 10.0}},
                    {"step": 2, "feature": "Boss atas Ø50", "component": "Bracket", "cad_name": "Top_Boss_Extrude",
                     "axis": "y", "profile_view": "R2", "operation_type": "extrude", "key_dimensions": {"diameterMm": 50.0, "depthMm": 35.0}},
                    {"step": 3, "feature": "2 lubang atas Ø10 tembus", "component": "Bracket", "cad_name": "Top_Mounting_Holes",
                     "axis": "y", "profile_view": "R2", "operation_type": "hole", "key_dimensions": {"diameterMm": 10.0, "depthMm": 10.0, "count": 2}},
                ],
            },
        })
        analysis = agent.normalize_component_analysis(bp_report)
        analysis.update(
            autonomous=True,
            assembly_mode="unified",
            assumptions=bp_report["assumptions"],
            image_kind="technical_drawing",
            blueprint=bp_report["blueprint"],
            view_mapping=bp_report["view_mapping"],
            shape_checks=bp_report["shape_checks"],
            spatial_reviewed=True,
            locked_dimension_table=locked,
        )

        class StepAwareSession(FakeSession):
            async def call_tool(self, name: str, arguments: dict | None = None):
                res = await super().call_tool(name, arguments)
                if name == "sketch_start":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"doc": "Bracket", "sketch": "Sketch1", "frame": {"normal": [0, 1, 0]}}))]
                elif name == "sketch_finish":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"doc": "Bracket", "sketch": "Sketch1", "contours": {"status": "closed"}}))]
                elif name == "model_info":
                    # Step 1 partial box [150, 10, 60]
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"doc": "Bracket", "bodies": [{"type": "solid"}], "box": {"size": [150.0, 10.0, 60.0]}}))]
                return res

        text_pause = SimpleNamespace(candidates=[], function_calls=[], text="Menyiapkan langkah berikutnya...")
        client = FakeClient([
            # Two initial text-only pauses consume nudge 1/2 and 2/2 before geometry
            text_pause,
            text_pause,
            # Step 1 executes immediately WITHOUT needing submit_feature_plan (auto-seeded!)
            response_with_calls(function_call("doc_new", {"name": "Bracket"})),
            response_with_calls(function_call("sketch_start", {"on": {"name": "top"}})),
            response_with_calls(
                function_call("sketch_add", {"entities": [{"kind": "rectangle", "corners": [[-75, -30], [75, 30]]}]}),
                function_call("sketch_finish", {}),
            ),
            response_with_calls(
                function_call("feature_extrude", {"name": "Main_Profile_Extrude", "depthMm": 10.0}),
                function_call("doc_rebuild", {}),
                function_call("model_info", {}),
            ),
            # Because Step 1 geometry succeeded, nudge_count reset to 0 -> this pause nudges instead of hard-aborting!
            text_pause,
            response_with_calls(function_call("sketch_start", {"on": {"name": "top"}})),
        ])
        session = StepAwareSession()
        events = [
            e async for e in agent.execute_cad_turn(
                client=client,
                session=session,
                gemini_tools=[],
                history=[agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Buat bracket."), _sheet_part()])],
                component_analysis=analysis,
                autonomous_design=True,
                require_feature_plan=True,
                multi_pass_vision=True,
                max_iterations=8,
            )
        ]
        # No premature abort at iter 7: nudge_count reset after Step 1 so iter 8 ran sketch_start for Step 2!
        done_ev = next(e["data"] for e in events if e["event"] == "done")
        self.assertTrue(done_ev["hit_iteration_limit"])
        self.assertEqual(len(client.calls), 8)
        self.assertEqual([name for name, _ in session.calls].count("sketch_start"), 2)
        # Intermediate model_info reported progress checkpoint, NOT "Dimensi part Bracket tidak sesuai"
        model_info_end = next(e["data"]["result"] for e in events if e["event"] == "tool_end" and e["data"]["tool"] == "model_info")
        self.assertIn("Progres checkpoint bounding box", model_info_end)
        self.assertNotIn("Dimensi part Bracket tidak sesuai", model_info_end)
        # Reference image was retained in iteration >= 2 contents
        later_contents = client.calls[-1][2]
        has_retained_img = any(
            getattr(p, "inline_data", None) is not None
            for c in later_contents if getattr(c, "role", None) == "user"
            for p in (c.parts or [])
        )
        self.assertTrue(has_retained_img)


if __name__ == "__main__":
    unittest.main()
