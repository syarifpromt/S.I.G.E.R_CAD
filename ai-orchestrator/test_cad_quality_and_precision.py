"""Comprehensive offline unit tests for S.I.G.E.R. CAD 4-phase quality & precision upgrades.

Covers:
- Phase 1B: Native Gemini Visual Critic routing, DeepSeek explicit reasoning_effort, $plane_N/$last_plane batch refs,
  variable/full_round fillets in FeaturePlanExecutor.
- Phase 2: Parametric curve/loft recipes in organic_archetypes.py, analytical cylindrical label panel for Wrap,
  branded bottle & stiff-polyline bottle richness gates.
- Phase 3: Multi-topology image_silhouette.py (shadow suppression, asymmetric ergonomic loft guidance, 3/4 perspective
  compensation, multi-photo synthesis, Pass 1 photo_analysis).
- Phase 4: Technical drawing 3D datum/elevation guard (extrude_elevation_issue), feature_plan_from_blueprint elevation
  preservation, 1st/3rd-angle projection inference, Smart Hybrid clarification (clean vs blurry/conflicting),
  and multi-view orthographic critic views.
"""
from __future__ import annotations

import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

import autonomous_design
import image_silhouette
import model_quality
import orchestrator
import organic_archetypes
import vision_pipeline
from arg_normalizer import _clean_strict_mcp_args
from feature_plan import FeaturePlanExecutor, feature_plan_from_blueprint, validate_feature_plan
from test_orchestrator_optimizations import FakeClient, FakeSession, function_call, response_with_calls


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class Phase1BOrchestratorAndBatchTests(unittest.IsolatedAsyncioTestCase):
    def test_feature_plan_accepts_variable_and_full_round_fillets(self):
        plan = {
            "assumptions": [],
            "features": [
                {
                    "step": 1, "id": "ShellBody", "component": "Mouse", "operation": "loft",
                    "parent": None, "reference": {"kind": "plane", "name": "right"},
                    "dimensions": {"lengthMm": 114, "widthMm": 64, "heightMm": 38},
                    "description": "4-section closed spline loft",
                },
                {
                    "step": 2, "id": "TopRound", "component": "Mouse", "operation": "fillet",
                    "parent": "ShellBody", "reference": {"kind": "edge", "name": "top_perimeter"},
                    "dimensions": {"radiusStartMm": 3.0, "radiusEndMm": 8.0},
                    "description": "Variable fillet along upper ridge",
                },
                {
                    "step": 3, "id": "NoseBlend", "component": "Mouse", "operation": "fillet",
                    "parent": "TopRound", "reference": {"kind": "face", "name": "nose_faces"},
                    "dimensions": {},
                    "description": "Full round fillet at front nose",
                },
            ],
        }
        validated = validate_feature_plan(plan)
        self.assertEqual(len(validated["features"]), 3)
        ex = FeaturePlanExecutor()
        ex.accept(plan)
        ex.begin_cycle(0)
        ex.record("feature_loft", {"profiles": [{"name": "S1"}, {"name": "S2"}]}, True)
        ex.begin_cycle(1)
        self.assertIsNone(ex.check("feature_fillet", {"kind": "variable", "radiiMm": [3.0, 8.0]}))
        ex.record("feature_fillet", {"kind": "variable", "radiiMm": [3.0, 8.0]}, True)
        ex.begin_cycle(2)
        self.assertIsNone(ex.check("feature_fillet", {"kind": "full_round"}))

    async def test_batch_resolves_plane_and_sketch_placeholders_for_multi_section_loft(self):
        class LoftBatchSession(FakeSession):
            def __init__(self):
                super().__init__()
                self.planes = 0
                self.sketches = 0

            async def call_tool(self, name, arguments=None):
                res = await super().call_tool(name, arguments)
                if name == "ref_plane":
                    self.planes += 1
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mouse_Modern", "feature": {"name": f"Plane{self.planes}"},
                    }))]
                elif name == "sketch_start":
                    self.sketches += 1
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mouse_Modern", "sketch": f"Sketch{self.sketches}", "frame": {"normal": [1, 0, 0]},
                    }))]
                elif name == "sketch_finish":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mouse_Modern", "sketch": f"Sketch{self.sketches}", "contours": {"status": "closed"},
                    }))]
                elif name == "feature_loft":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"doc": "Mouse_Modern", "feature": "Loft1"}))]
                return res

        session = LoftBatchSession()
        client = FakeClient([
            response_with_calls(
                function_call("cad_batch_execute", {"steps": [
                    {"tool": "doc_new", "args": {"name": "Mouse_Modern", "type": "part"}},
                    {"tool": "sketch_start", "args": {"on": {"name": "right"}}},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "spline", "closed": True, "points": [[0, 14], [15, 6], [0, 0], [-15, 6]]}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "ref_plane", "args": {"base": {"name": "right"}, "kind": "offset", "offsetMm": 32}},
                    {"tool": "sketch_start", "args": {"on": {"name": "$last_plane"}}},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "spline", "closed": True, "points": [[0, 30], [28, 15], [0, 0], [-28, 15]]}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "ref_plane", "args": {"base": {"name": "right"}, "kind": "offset", "offsetMm": 68}},
                    {"tool": "sketch_start", "args": {"on": {"name": "$plane_2"}}},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "spline", "closed": True, "points": [[0, 38], [32, 20], [0, 0], [-30, 20]]}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "feature_loft", "args": {
                        "profiles": [{"name": "$sketch_1"}, {"name": "$sketch_2"}, {"name": "$sketch_3"}],
                        "startTangency": "normal", "endTangency": "normal", "tangentScale": 0.75,
                    }},
                ]})
            ),
            SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
        ])

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        with patch.object(orchestrator, "generate_with_tier_fallback", offline):
            _ = [ev async for ev in orchestrator.execute_cad_turn(
                client=client, session=session, gemini_tools=[],
                history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="buatkan mouse modern")])],
                assembly_mode="multibody", autonomous_design=True, max_iterations=2,
            )]

        sketch_starts = [args for tool, args in session.calls if tool == "sketch_start"]
        self.assertEqual([s["on"]["name"] for s in sketch_starts], ["right", "Plane1", "Plane2"])
        loft_args = next(args for tool, args in session.calls if tool == "feature_loft")
        self.assertEqual(loft_args["profiles"], [{"name": "Sketch1"}, {"name": "Sketch2"}, {"name": "Sketch3"}])
        self.assertEqual(loft_args["startTangency"], "normal")

    async def test_native_gemini_visual_critic_uses_gemini_when_openai_not_patched(self):
        real_png = _png_bytes(Image.new("RGB", (128, 128), (120, 140, 170)))

        class ShotSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                res = await super().call_tool(name, arguments)
                if name == "view_screenshot":
                    res.content = [
                        SimpleNamespace(type="text", text=json.dumps({"view": "iso"})),
                        SimpleNamespace(type="image", data=real_png, mime_type="image/png"),
                    ]
                elif name == "model_info":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Botol_Modern", "bodies": [{"id": "B1", "faces": 14}, {"id": "B2", "faces": 6}],
                        "box": {"size": [72, 230, 72]},
                    }))]
                elif name == "doc_rebuild":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"errors": []}))]
                return res

        gemini_calls = []

        async def fake_gemini(*, client, contents, config, **kwargs):
            gemini_calls.append((contents, config, kwargs))
            sys_inst = str(getattr(config, "system_instruction", "") or "")
            if "Senior Industrial Designer" in sys_inst:
                return SimpleNamespace(text='{"match": true, "critical_issues": [], "fix_instruction": ""}', candidates=[], function_calls=[]), "gemini-3.8-flash", 0
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "gemini-3.8-flash", 0

        client = FakeClient([
            response_with_calls(
                function_call("update_task_plan", {"tasks": [{"id": "t1", "title": "Botol modern", "status": "done"}]}),
                function_call("doc_new", {"name": "Botol_Modern", "type": "part"}),
                function_call("feature_revolve", {"name": "BottleBody"}),
                function_call("feature_revolve", {"name": "BottleCap", "merge": False}),
                function_call("feature_fillet", {"radiusMm": 2.0, "name": "CapFillet"}),
                function_call("appearance_set", {"colorRgb": [42, 62, 78]}),
                function_call("doc_rebuild", {}),
                function_call("model_info", {}),
                function_call("view_screenshot", {"view": "iso"}),
            ),
            SimpleNamespace(candidates=[], function_calls=[], text="Botol modern selesai."),
        ])

        with patch.object(orchestrator, "generate_with_tier_fallback", fake_gemini):
            events = [ev async for ev in orchestrator.execute_cad_turn(
                client=client, session=ShotSession(), gemini_tools=[],
                history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="buatkan botol modern")])],
                provider="gemini", assembly_mode="multibody", autonomous_design=True, max_iterations=4,
            )]

        critic_gemini_calls = [c for c in gemini_calls if "Senior Industrial Designer" in str(getattr(c[1], "system_instruction", ""))]
        self.assertEqual(len(critic_gemini_calls), 1)
        self.assertTrue(any(ev.get("event") == "visual_review" and ev["data"].get("match") is True for ev in events))


class Phase2OrganicArchetypesTests(unittest.TestCase):
    def test_detects_modern_bottle_branded_bottle_and_mouse(self):
        self.assertEqual(organic_archetypes.detect_organic_sub_archetype("buatkan botol moderen"), "modern_bottle")
        self.assertEqual(organic_archetypes.detect_organic_sub_archetype("buatkan botol brand"), "branded_bottle")
        self.assertEqual(organic_archetypes.detect_organic_sub_archetype("buatkan botol brand Nova"), "branded_bottle")
        self.assertEqual(organic_archetypes.extract_brand_label("buatkan botol brand Nova"), "NOVA")
        self.assertEqual(organic_archetypes.extract_brand_label("buatkan botol brand"), "SIGER")
        self.assertEqual(organic_archetypes.detect_organic_sub_archetype("buatkan mause ergonomis"), "ergonomic_mouse")

    def test_bottle_revolve_guide_is_closed_hollow_and_has_analytical_label_panel(self):
        guide = organic_archetypes.generate_bottle_revolve_guide(height_mm=230, diameter_mm=72, branded=True, brand_label="AQUA")
        ents = guide["revolve_entities"]
        self.assertEqual(ents[0]["kind"], "centerline")
        # Analytical vertical line segment for SOLIDWORKS swWrapMethods_Analytical
        label_line = ents[2]
        self.assertEqual(label_line["kind"], "line")
        self.assertEqual(label_line["from"][0], label_line["to"][0])  # exact constant radius cylinder
        # Loop continuity check across all contour entities (ents[1:])
        chain = ents[1:]
        def _start(e):
            return e["points"][0] if "points" in e else e["from"]
        def _end(e):
            return e["points"][-1] if "points" in e else e["to"]
        for i in range(len(chain)):
            nxt = chain[(i + 1) % len(chain)]
            self.assertEqual(_end(chain[i]), _start(nxt), f"Discontinuity between segment {i} and {(i + 1) % len(chain)}")
        # Ensure inner wall stays strictly positive or on axis (x >= 0)
        for pt in ents[5]["points"]:
            self.assertGreaterEqual(pt[0], 0.0)
        self.assertIsNotNone(guide["brand_wrap"])
        self.assertEqual(guide["brand_wrap"]["brand_label"], "AQUA")

    def test_mouse_loft_guide_has_4_aligned_closed_spline_sections(self):
        guide = organic_archetypes.generate_ergonomic_mouse_loft_guide()
        stations = guide["loft_stations"]
        self.assertEqual(len(stations), 4)
        offsets = [s["offset_from_right_mm"] for s in stations]
        self.assertEqual(offsets, sorted(offsets))
        for st in stations:
            ent = st["sketch_entity"]
            self.assertEqual(ent["kind"], "spline")
            self.assertTrue(ent["closed"])
            self.assertEqual(len(ent["points"]), 8)
            # First point is always top ridge at u=0, max y
            self.assertEqual(ent["points"][0][0], 0.0)
            self.assertEqual(ent["points"][0][1], max(p[1] for p in ent["points"]))
        self.assertEqual(guide["loft_params"]["startTangency"], "normal")

    def test_richness_rejects_straight_polyline_bottle_and_unbranded_brand_bottle(self):
        stiff_err = model_quality.evaluate_component_richness(
            "Botol_Modern",
            [
                {"tool": "feature_revolve", "name": "Body", "is_cut": False, "has_smooth_curve": False},
                {"tool": "feature_revolve", "name": "Cap", "is_cut": False, "has_smooth_curve": False},
                {"tool": "feature_fillet", "name": "Round", "is_cut": False},
            ],
            {"bodies": [{"faces": 10}, {"faces": 4}]},
            archetype="consumer_product",
            prompt="buatkan botol modern",
            appearance_count=2,
            appearance_available=True,
            assembly_mode="multibody",
            is_final_part=True,
        )
        self.assertIsNotNone(stiff_err)
        self.assertIn("spline", stiff_err)

        missing_brand_err = model_quality.evaluate_component_richness(
            "Botol_Brand",
            [
                {"tool": "feature_revolve", "name": "Body", "is_cut": False, "has_smooth_curve": True},
                {"tool": "feature_revolve", "name": "Cap", "is_cut": False, "has_smooth_curve": True},
                {"tool": "feature_fillet", "name": "Round", "is_cut": False},
            ],
            {"bodies": [{"faces": 12}, {"faces": 5}]},
            archetype="consumer_product",
            prompt="buatkan botol brand",
            appearance_count=2,
            appearance_available=True,
            assembly_mode="multibody",
            is_final_part=True,
        )
        self.assertIsNotNone(missing_brand_err)
        self.assertIn("branding", missing_brand_err)

        complete_brand = model_quality.evaluate_component_richness(
            "Botol_Brand",
            [
                {"tool": "feature_revolve", "name": "Body", "is_cut": False, "has_smooth_curve": True},
                {"tool": "feature_revolve", "name": "Cap", "is_cut": False, "has_smooth_curve": True},
                {"tool": "feature_deform", "name": "BrandWrap", "is_cut": False},
                {"tool": "feature_fillet", "name": "Round", "is_cut": False},
            ],
            {"bodies": [{"faces": 20}, {"faces": 6}]},
            archetype="consumer_product",
            prompt="buatkan botol brand",
            appearance_count=2,
            appearance_available=True,
            assembly_mode="multibody",
            is_final_part=True,
        )
        self.assertIsNone(complete_brand)


class Phase3UniversalImageToModelTests(unittest.TestCase):
    def test_shadow_suppression_prevents_base_width_bloat_on_studio_background(self):
        img = Image.new("RGB", (200, 300), (250, 250, 250))
        draw = ImageDraw.Draw(img)
        # Soft gray studio cast shadow at bottom 10% (wide!)
        draw.rectangle([20, 268, 180, 286], fill=(212, 212, 214))
        # Actual symmetric blue bottle body (narrower: x=75..125)
        draw.rectangle([75, 50, 125, 268], fill=(40, 110, 200))
        info = image_silhouette.extract_image_silhouette_data(_png_bytes(img))
        self.assertIsNotNone(info)
        # True width is ~51 px over ~218 px height -> aspect ~0.23, NOT 160/236 (~0.68)!
        self.assertLess(info["aspect_ratio_w_h"], 0.32)
        self.assertEqual(info["silhouette_topology"], "axisymmetric_vessel")

    def test_asymmetric_ergonomic_mouse_photo_uses_loft_guidance_and_34_perspective_note(self):
        img = Image.new("RGB", (280, 180), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        # Asymmetric ergonomic mouse side silhouette (low front left, high palm hump right)
        draw.polygon([(30, 130), (60, 100), (140, 62), (220, 75), (250, 125), (240, 135), (35, 135)], fill=(45, 50, 58))
        raw = _png_bytes(img)
        info = image_silhouette.extract_image_silhouette_data(raw)
        self.assertIsNotNone(info)
        self.assertEqual(info["silhouette_topology"], "asymmetric_or_ergonomic")
        part = orchestrator.types.Part.from_bytes(data=raw, mime_type="image/png")
        prompt = image_silhouette.format_image_silhouette_prompt(
            [part],
            photo_analysis={"topology": "lofted_ergonomic", "camera_angle": "three_quarter_perspective", "is_concept_sketch": False},
        )
        self.assertIn("KOMPENSASI PERSPEKTIF 3/4", prompt)
        self.assertIn("feature_loft", prompt)
        self.assertIn("JANGAN paksakan `feature_revolve`", prompt)

        multi_prompt = image_silhouette.format_image_silhouette_prompt([part, part])
        self.assertIn("MULTI-FOTO TERDETEKSI (2 GAMBAR REFERENSI)", multi_prompt)

    def test_pass1_preserves_photo_analysis_for_concept_sketches(self):
        norm = vision_pipeline.normalize_detected_views({
            "image_kind": "photo",
            "source_units": "mm",
            "regions": [],
            "photo_analysis": {
                "topology": "lofted_ergonomic",
                "camera_angle": "three_quarter_perspective",
                "is_concept_sketch": True,
                "key_visual_features": ["Palm arch", "Split click buttons"],
            },
        })
        self.assertEqual(norm["image_kind"], "photo")
        self.assertEqual(norm["photo_analysis"]["topology"], "lofted_ergonomic")
        self.assertTrue(norm["photo_analysis"]["is_concept_sketch"])


class Phase4TechnicalDrawingPrecisionTests(unittest.IsolatedAsyncioTestCase):
    def test_3d_elevation_preserved_in_feature_plan_and_enforced_at_runtime(self):
        plan = {
            "components": [{"name": "SteppedBlock", "quantity": 1}],
            "assembly_mode": "unified",
            "view_mapping": [
                {"view": "Top", "plane": "xz", "evidence": "Boss circle", "round_axes": ["y"], "round_features": ["UpperBoss", "TopHole"], "side_features": []},
                {"view": "Front", "plane": "xy", "evidence": "Stepped height", "round_axes": [], "round_features": [], "side_features": ["UpperBoss"]},
            ],
            "shape_checks": ["Boss mulai dari muka atas pelat Y=15 mm, bukan Y=0"],
            "blueprint": {
                "part_name": "SteppedBlock",
                "units": "mm",
                "views_detected": ["Top", "Front"],
                "origin_strategy": "Top Plane Y=0 di dasar pelat",
                "axis_ranges_mm": {"x": [-50, 50], "y": [0, 45], "z": [-30, 30]},
                "paired_layouts": [],
                "component_dimensions_mm": [],
                "assumptions": [],
                "feature_sequence": [
                    {
                        "step": 1, "cad_name": "BasePlate", "component": "SteppedBlock", "axis": "y",
                        "profile_view": "Top", "operation_type": "extrude",
                        "reference_mode": "datum_plane", "start_coord_mm": 0, "extrude_direction": "+y",
                        "feature": "Pelat alas tebal 15 mm", "key_dimensions": {"lengthMm": 100, "widthMm": 60, "depthMm": 15},
                    },
                    {
                        "step": 2, "cad_name": "UpperBoss", "component": "SteppedBlock", "axis": "y",
                        "profile_view": "Top", "operation_type": "extrude",
                        "reference_mode": "parent_face", "start_coord_mm": 15, "extrude_direction": "+y",
                        "feature": "Boss Ø40 tinggi 30 mm di atas pelat", "key_dimensions": {"diameterMm": 40, "depthMm": 30},
                    },
                    {
                        "step": 3, "cad_name": "TopHole", "component": "SteppedBlock", "axis": "y",
                        "profile_view": "Top", "operation_type": "hole",
                        "reference_mode": "parent_face", "start_coord_mm": 45, "extrude_direction": "-y",
                        "feature": "Counterbore blind dari puncak boss Y=45", "key_dimensions": {"diameterMm": 16, "depthMm": 12},
                    },
                ],
            },
        }
        detected_first_angle = {
            "title_block": {},
            "regions": [
                {"id": "V1", "role": "front_view", "bbox": [0.1, 0.1, 0.5, 0.45]},
                {"id": "V2", "role": "top_view", "bbox": [0.1, 0.55, 0.5, 0.9]},
            ],
        }
        validated = autonomous_design.validate_spatial_plan(plan, detected_views=detected_first_angle)
        self.assertEqual(validated["projection_standard"], "first_angle")

        compiled = feature_plan_from_blueprint(validated["blueprint"])
        boss_step = compiled["features"][1]
        self.assertEqual(boss_step["reference"]["kind"], "face")
        self.assertIn("Y=15mm", boss_step["reference"]["name"])
        self.assertEqual(boss_step["start_coord_mm"], 15.0)

        ex = FeaturePlanExecutor()
        ex.seed_from_blueprint(validated["blueprint"])
        ex.begin_cycle(0)
        ex.record("feature_extrude", {"name": "BasePlate", "depthMm": 15}, True)
        self.assertIn("ELEVASI WAJIB: mulai pada Y=15 mm", ex.directive())

        feats = validated["blueprint"]["feature_sequence"]
        # Reject Boss started at datum Y=0 instead of Y=15!
        bad_elev = autonomous_design.extrude_elevation_issue(
            feats, "UpperBoss", {"originMm": [0, 0, 0], "normal": [0, 1, 0]},
            document="SteppedBlock", args={"name": "UpperBoss", "depthMm": 30},
        )
        self.assertIsNotNone(bad_elev)
        self.assertIn("Y=15 mm", bad_elev)

        # Accept Boss started at elevated face Y=15!
        ok_elev = autonomous_design.extrude_elevation_issue(
            feats, "UpperBoss", {"originMm": [0, 15, 0], "normal": [0, 1, 0]},
            document="SteppedBlock", args={"name": "UpperBoss", "depthMm": 30},
        )
        self.assertIsNone(ok_elev)

        # Reject Hole drilled at Y=0 instead of Y=45!
        bad_hole = autonomous_design.extrude_elevation_issue(
            feats, "TopHole", None, document="SteppedBlock",
            args={"name": "TopHole", "points": [[0, 0, 0]]}, is_hole=True,
        )
        self.assertIsNotNone(bad_hole)
        self.assertIn("Y=45 mm", bad_hole)

        # Accept Hole drilled at Y=45!
        ok_hole = autonomous_design.extrude_elevation_issue(
            feats, "TopHole", None, document="SteppedBlock",
            args={"name": "TopHole", "points": [[0, 45, 0]]}, is_hole=True,
        )
        self.assertIsNone(ok_hole)

    def test_recommended_critic_views_includes_orthographic_views_for_technical_drawing(self):
        views = model_quality.recommended_critic_views(
            "technical_drawing",
            detected_views={"regions": [{"role": "front_view"}, {"role": "top_view"}, {"role": "side_view"}]},
        )
        self.assertEqual(views, ["front", "top", "right", "iso"])

    async def test_smart_hybrid_clarification_pauses_on_blurry_unknown_then_executes_when_answered(self):
        img = Image.new("RGB", (600, 400), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([50, 50, 260, 220], outline=(0, 0, 0), width=2)
        draw.rectangle([320, 50, 540, 220], outline=(0, 0, 0), width=2)
        sheet_part = orchestrator.types.Part.from_bytes(data=_png_bytes(img), mime_type="image/png")

        pass1 = {
            "image_kind": "technical_drawing",
            "source_units": "mm",
            "title_block": {"projection": "third_angle"},
            "regions": [
                {"id": "V1", "role": "front_view", "view_name": "Front", "source_image": 1, "bbox": [0.05, 0.05, 0.48, 0.6], "has_dense_dimensions": True},
                {"id": "V2", "role": "side_view", "view_name": "Right", "source_image": 1, "bbox": [0.50, 0.05, 0.95, 0.6], "has_dense_dimensions": True},
            ],
        }
        pass2_blurry = {
            "source_units": "mm",
            "components": [{"name": "FlangePart", "quantity": 1}],
            "views_detected": ["Front", "Right"],
            "dimensions": [
                {"id": "D1", "component": "FlangePart", "raw_text": "Ø80", "kind": "diameter", "value_mm": 80, "view_origin": "Front", "target_feature": "outer_flange", "role": "outer_diameter", "confidence": 0.98},
            ],
            "critical_unknowns": ["Ketebalan flensa pada tampak samping buram/terpotong."],
            "clarification_suggestions": [{
                "question": "Ketebalan flensa pada tampak samping buram/terpotong.",
                "options": [
                    {"label": "Tebal 12 mm", "value": "Ketebalan flensa 12 mm", "description": "Proporsi standar untuk Ø80 mm", "recommended": True},
                    {"label": "Tebal 16 mm", "value": "Ketebalan flensa 16 mm", "description": "Lebih kokoh untuk beban berat", "recommended": False},
                ],
            }],
        }

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        # Turn 1: blurry unknown -> emits Smart Hybrid clarification card instead of guessing blindly!
        client_t1 = FakeClient([
            response_with_calls(function_call("detect_drawing_views", pass1)),
            response_with_calls(function_call("extract_dimension_table", pass2_blurry)),
        ])
        with patch.object(orchestrator, "generate_with_tier_fallback", offline):
            events_t1 = [ev async for ev in orchestrator.execute_cad_turn(
                client=client_t1, session=FakeSession(), gemini_tools=[],
                history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="buatkan model gambar teknik ini"), sheet_part])],
                require_component_analysis=True, autonomous_design=True, multi_pass_vision=True, max_iterations=2,
            )]
        clar_ev = next((ev for ev in events_t1 if ev["event"] == "clarification"), None)
        self.assertIsNotNone(clar_ev)
        self.assertEqual(clar_ev["data"]["questions"][0]["options"][0]["label"], "Tebal 12 mm")
        done_t1 = next(ev["data"] for ev in events_t1 if ev["event"] == "done")
        self.assertEqual(done_t1["status"], "waiting_user_clarification")

        # Turn 2: user answers -> clarification_resolved=True -> proceeds cleanly to blueprint & CAD without asking again!
        pass2_resolved = {
            "source_units": "mm",
            "components": [{"name": "FlangePart", "quantity": 1}],
            "views_detected": ["Front", "Right", "jawaban pengguna"],
            "dimensions": [
                {"id": "D1", "component": "FlangePart", "raw_text": "Ø80", "kind": "diameter", "value_mm": 80, "view_origin": "Front", "target_feature": "outer_flange", "role": "outer_diameter", "confidence": 0.98},
                {"id": "D2", "component": "FlangePart", "raw_text": "12", "kind": "linear", "value_mm": 12, "view_origin": "jawaban pengguna", "target_feature": "flange_thickness", "role": "thickness", "confidence": 1.0},
            ],
            "critical_unknowns": [],
        }
        auto_plan = {
            "summary": "Flange Ø80 tebal 12 mm",
            "components": [{"name": "FlangePart", "quantity": 1}],
            "assembly_mode": "unified",
            "image_kind": "technical_drawing",
            "assumptions": [],
            "view_mapping": [
                {"view": "Front", "plane": "xz", "evidence": "Flange circle", "round_axes": ["y"], "round_features": ["FlangeBase"], "side_features": []},
            ],
            "shape_checks": ["Silinder flensa Ø80 tebal 12 mm"],
            "blueprint": {
                "part_name": "FlangePart", "units": "mm", "views_detected": ["Front", "Right"],
                "origin_strategy": "Top Plane Y=0", "axis_ranges_mm": {"x": [-40, 40], "y": [0, 12], "z": [-40, 40]},
                "paired_layouts": [], "component_dimensions_mm": [], "assumptions": [],
                "feature_sequence": [{
                    "step": 1, "cad_name": "FlangeBase", "component": "FlangePart", "axis": "y",
                    "profile_view": "Front", "operation_type": "extrude", "reference_mode": "datum_plane",
                    "start_coord_mm": 0, "extrude_direction": "+y",
                    "feature": "Flensa Ø80 tebal 12 mm", "key_dimensions": {"diameterMm": 80, "depthMm": 12},
                }],
            },
        }
        client_t2 = FakeClient([
            response_with_calls(function_call("detect_drawing_views", pass1)),
            response_with_calls(function_call("extract_dimension_table", pass2_resolved)),
            response_with_calls(function_call("plan_autonomous_design", auto_plan)),
            response_with_calls(function_call("doc_new", {"name": "FlangePart"})),
        ])
        session_t2 = FakeSession()
        with patch.object(orchestrator, "generate_with_tier_fallback", offline):
            events_t2 = [ev async for ev in orchestrator.execute_cad_turn(
                client=client_t2, session=session_t2, gemini_tools=[],
                history=[
                    orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="buatkan model gambar teknik ini"), sheet_part]),
                    orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="[Konfirmasi Desain]\n- Ketebalan flensa pada tampak samping buram/terpotong.: Ketebalan flensa 12 mm")]),
                ],
                require_component_analysis=True, autonomous_design=True, multi_pass_vision=True,
                clarification_resolved=True, max_iterations=1,
            )]
        self.assertFalse(any(ev["event"] == "clarification" for ev in events_t2))
        self.assertTrue(any(tool == "doc_new" for tool, _ in session_t2.calls))


class Round2LiveSessionRegressionTests(unittest.IsolatedAsyncioTestCase):
    """Regression suite for all 4 live-session issues (mangkok makanan trace)."""

    def test_vessel_archetype_recognizes_mangkok_and_generates_smooth_non_crossing_spline(self):
        prompt = "bautkan saya mangkok makanan"
        self.assertEqual(model_quality.classify_design_archetype(prompt), "consumer_product")
        self.assertTrue(model_quality.prefers_multibody_mode(prompt))
        self.assertTrue(orchestrator.is_cad_modeling_request(prompt))
        self.assertEqual(organic_archetypes.detect_organic_sub_archetype(prompt), "bowl_vessel")
        self.assertEqual(organic_archetypes.detect_organic_sub_archetype("buatkan gelas keramik minimalis"), "cup_vase_vessel")
        self.assertEqual(model_quality.recommended_critic_views("consumer_product", prompt), ["front", "iso"])

        guide = organic_archetypes.generate_vessel_revolve_guide(kind="bowl")
        entities = guide["revolve_entities"]
        kinds = [e["kind"] for e in entities]
        self.assertEqual(kinds, ["centerline", "spline", "arc", "spline", "line"])
        for sp in (entities[1], entities[3]):
            self.assertFalse(bool(sp.get("closed")))
            self.assertTrue(all(pt[0] >= 0.0 for pt in sp["points"]))
        self.assertIsNone(
            model_quality.check_organic_profile_smoothness(
                entities,
                archetype="consumer_product",
                prompt=prompt,
                next_feature_tool="feature_revolve",
            )
        )
        self.assertIsNone(
            model_quality.check_organic_profile_smoothness(
                guide["foot_ring_entities"],
                archetype="consumer_product",
                prompt=prompt,
                next_feature_tool="feature_revolve",
            )
        )
        craft_text = organic_archetypes.build_organic_craft_guidance(prompt)
        self.assertIn("MANGKOK", craft_text)
        self.assertIn("hilangkan argumen `axis`", craft_text)

    async def test_text_prompt_never_emits_image_reading_status_and_autoseeds_feature_plan(self):
        initial_features = [
            {
                "step": 1, "id": "Badan_Mangkok", "component": "Mangkok_Makanan",
                "operation": "revolve", "parent": None,
                "reference": {"kind": "plane", "name": "front"},
                "dimensions": {"diameterMm": 180, "heightMm": 75, "angleDeg": 360},
                "description": "Revolve badan mangkok halus berongga",
            },
            {
                "step": 2, "id": "Alas_Cincin", "component": "Mangkok_Makanan",
                "operation": "revolve", "parent": "Badan_Mangkok",
                "reference": {"kind": "plane", "name": "front"},
                "dimensions": {"outerDiameterMm": 90, "heightMm": 6, "angleDeg": 360},
                "description": "Revolve alas cincin terpisah merge=false",
            },
            {
                "step": 3, "id": "Fillet_Alas", "component": "Mangkok_Makanan",
                "operation": "fillet", "parent": "Alas_Cincin",
                "reference": {"kind": "edge", "name": "outer base edge"},
                "dimensions": {"radiusMm": 1.2},
                "description": "Fillet halus tepi bawah alas cincin",
            },
        ]
        auto_report = {
            "summary": "Mangkok makanan keramik multi-body",
            "components": [{"name": "Badan mangkok", "quantity": 1}, {"name": "Alas cincin", "quantity": 1}],
            "assembly_mode": "multibody",
            "image_kind": "unknown",
            "assumptions": ["Diameter 180 mm, tinggi 75 mm."],
            "initial_feature_plan": initial_features,
        }
        bowl = organic_archetypes.generate_vessel_revolve_guide(kind="bowl")
        multi_step_batch = [
            {"tool": "doc_new", "args": {"type": "part", "name": "Mangkok_Makanan"}},
            {"tool": "sketch_start", "args": {"on": {"name": "front"}}},
            {"tool": "sketch_add", "args": {"entities": bowl["revolve_entities"]}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_revolve", "args": {"angleDeg": 360, "merge": True, "name": "Badan_Mangkok"}},
            {"tool": "sketch_start", "args": {"on": {"name": "front"}}},
            {"tool": "sketch_add", "args": {"entities": bowl["foot_ring_entities"]}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_revolve", "args": {"angleDeg": 360, "merge": False, "name": "Alas_Cincin"}},
        ]

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        client = FakeClient([
            response_with_calls(function_call("plan_autonomous_design", auto_report)),
            response_with_calls(function_call("cad_batch_execute", {"steps": multi_step_batch})),
        ])
        session = FakeSession()
        tools = [
            orchestrator.MCPTool(name=n, description=n, inputSchema={"type": "object"})
            for n in ("doc_new", "sketch_start", "sketch_add", "sketch_finish", "feature_revolve", "feature_fillet", "doc_rebuild", "model_info")
        ]
        with patch.object(orchestrator, "generate_with_tier_fallback", offline):
            events = [ev async for ev in orchestrator.execute_cad_turn(
                client=client, session=session, gemini_tools=[], mcp_tools=tools,
                history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="bautkan saya mangkok makanan")])],
                require_component_analysis=True, autonomous_design=True, require_feature_plan=True,
                max_iterations=2,
            )]

        status_events = [ev["data"] for ev in events if ev["event"] == "status"]
        for st in status_events:
            self.assertNotIn("pembacaan gambar", str(st.get("text", "")).lower())
            self.assertNotIn(st.get("phase"), {"drawing_reading", "drawing_review"})
        self.assertTrue(any("Merancang spesifikasi" in str(st.get("text", "")) for st in status_events))

        iter1_config = client.calls[1][1]
        iter1_tools = {d.name for t in (iter1_config.tools or []) for d in (t.function_declarations or [])}
        self.assertNotIn("register_blueprint_analysis", iter1_tools)

        revolve_calls = [args for name, args in session.calls if name == "feature_revolve"]
        self.assertEqual(len(revolve_calls), 2)
        self.assertEqual(revolve_calls[0]["name"], "Badan_Mangkok")
        self.assertEqual(revolve_calls[1]["name"], "Alas_Cincin")

        # Verify default iteration cap for multibody (without explicit max_iterations override) stays < 60
        client2 = FakeClient([
            response_with_calls(function_call("plan_autonomous_design", auto_report)),
            SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
        ])
        with patch.object(orchestrator, "generate_with_tier_fallback", offline):
            events2 = [ev async for ev in orchestrator.execute_cad_turn(
                client=client2, session=FakeSession(), gemini_tools=[], mcp_tools=tools,
                history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="bautkan saya mangkok makanan")])],
                require_component_analysis=True, autonomous_design=True,
            )]
        done2 = next(ev["data"] for ev in events2 if ev["event"] == "done")
        self.assertLess(done2["max_iterations"], 60)

    async def test_anti_faceting_and_axis_crossing_rejected_before_touching_solidworks(self):
        faceted_polyline = [
            [0, 0], [38, 0], [43, 2], [52, 8], [66, 18], [78, 32], [86, 49], [89, 66], [90, 72],
            [87, 75], [84, 72], [82, 64], [77, 50], [68, 37], [56, 26], [43, 18], [31, 13], [22, 10], [0, 10],
        ]
        closed_axis_spline = [
            [0, 12], [12, 12.2], [25, 13.5], [38, 17], [51, 22.5], [63, 30], [73, 39.5], [81, 50.5],
            [86, 62], [89, 71], [90, 75], [87, 75], [84, 68], [80, 57], [74, 46], [65, 36.5],
            [54, 28.5], [42, 22.5], [29, 18.5], [16, 17], [0, 17],
        ]

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        for label, entities in [
            ("faceted_polyline", [{"kind": "polyline", "points": faceted_polyline, "closed": True}, {"kind": "centerline", "from": [0, 0], "to": [0, 80]}]),
            ("closed_axis_spline", [{"kind": "spline", "points": closed_axis_spline, "closed": True}, {"kind": "centerline", "from": [0, 0], "to": [0, 80]}]),
        ]:
            with self.subTest(case=label):
                steps = [
                    {"tool": "doc_new", "args": {"name": "Mangkok"}},
                    {"tool": "sketch_start", "args": {"on": {"name": "front"}}},
                    {"tool": "sketch_add", "args": {"entities": entities}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "feature_revolve", "args": {"angleDeg": 360}},
                ]
                client = FakeClient([response_with_calls(function_call("cad_batch_execute", {"steps": steps}))])
                session = FakeSession()
                tools = [
                    orchestrator.MCPTool(name=n, description=n, inputSchema={"type": "object", "properties": {}})
                    for n in ("doc_new", "sketch_start", "sketch_add", "sketch_finish", "feature_revolve")
                ]
                with patch.object(orchestrator, "generate_with_tier_fallback", offline):
                    [ev async for ev in orchestrator.execute_cad_turn(
                        client=client, session=session, gemini_tools=[], mcp_tools=tools,
                        history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="bautkan saya mangkok makanan")])],
                        autonomous_design=True, max_iterations=1,
                    )]
                self.assertEqual(session.calls, [])

    async def test_valid_closed_sketch_preserved_on_downstream_feature_error_and_axis_normalized(self):
        cleaned = _clean_strict_mcp_args({"angleDeg": 360, "axis": {"name": "centerline"}}, tool_name="feature_revolve")
        self.assertNotIn("axis", cleaned)

        class ClosedSketchFailRevolveSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                if name == "sketch_start":
                    self.calls.append((name, arguments or {}))
                    return SimpleNamespace(is_error=False, content=[SimpleNamespace(type="text", text=json.dumps({"sketch": "Sketch1"}))])
                if name == "sketch_finish":
                    self.calls.append((name, arguments or {}))
                    payload = {"sketch": "Sketch1", "contours": {"status": "closed", "closedContours": 1, "openContours": 0}}
                    return SimpleNamespace(is_error=False, content=[SimpleNamespace(type="text", text=json.dumps(payload))])
                if name == "feature_revolve":
                    self.calls.append((name, arguments or {}))
                    return SimpleNamespace(is_error=True, content=[SimpleNamespace(type="text", text="INVALID_ARGUMENT: axis mismatch")])
                return await super().call_tool(name, arguments)

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        steps = [
            {"tool": "doc_new", "args": {"name": "Part1"}},
            {"tool": "sketch_start", "args": {"on": {"name": "front"}}},
            {"tool": "sketch_add", "args": {"entities": [{"kind": "rectangle", "corners": [[10, 0], [40, 20]]}]}},
            {"tool": "sketch_finish", "args": {}},
            {"tool": "feature_revolve", "args": {"angleDeg": 360, "axis": {"name": "BadAxis"}}},
        ]
        client = FakeClient([
            response_with_calls(function_call("cad_batch_execute", {"steps": steps})),
            SimpleNamespace(candidates=[], function_calls=[], text="Selesai."),
        ])
        session = ClosedSketchFailRevolveSession()
        tools = [
            orchestrator.MCPTool(name=n, description=n, inputSchema={"type": "object"})
            for n in ("doc_new", "sketch_start", "sketch_add", "sketch_finish", "feature_revolve", "feature_delete")
        ]
        history_conv = [orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="Buat cincin")])]
        with patch.object(orchestrator, "generate_with_tier_fallback", offline):
            [ev async for ev in orchestrator.execute_cad_turn(
                client=client, session=session, gemini_tools=[], mcp_tools=tools,
                history=history_conv,
                autonomous_design=True, max_iterations=2,
            )]
        called_names = [n for n, _ in session.calls]
        self.assertNotIn("feature_delete", called_names)
        batch_replies = [
            part.function_response.response
            for content in history_conv
            for part in (content.parts or [])
            if getattr(part, "function_response", None) and part.function_response.name == "cad_batch_execute"
        ]
        self.assertTrue(batch_replies)
        self.assertIn("Sketch 'Sketch1' sudah valid dan tertutup", batch_replies[0]["error"])

    def test_visual_revision_active_plan_cursor_advances_and_completes_without_deadlock(self):
        executor = FeaturePlanExecutor()
        executor.visual_revision_active = True
        executor.accept({
            "existing_features": ["Alas_Cincin"],
            "assumptions": [],
            "features": [{
                "step": 1, "id": "seat_bowl", "component": "Mangkok_Makanan_Multibody",
                "operation": "revolve", "parent": "Alas_Cincin",
                "reference": {"kind": "plane", "name": "front"},
                "dimensions": {"diameterMm": 180, "heightMm": 75, "angleDeg": 360},
                "description": "Revolve badan mangkuk halus menempel alas cincin",
            }],
        })
        executor.begin_cycle(5)
        done = executor.record("feature_revolve", {"angleDeg": 360, "merge": False, "name": "Badan_Mangkok_Final"}, True)
        self.assertIsNotNone(done)
        self.assertEqual(done["id"], "seat_bowl")
        self.assertIsNone(executor.pending_issue())

        executor2 = FeaturePlanExecutor()
        executor2.visual_revision_active = True
        executor2.accept({
            "existing_features": ["Alas_Cincin"],
            "assumptions": [],
            "features": [{
                "step": 1, "id": "seat_bowl", "component": "Mangkok_Makanan_Multibody",
                "operation": "revolve", "parent": "Alas_Cincin",
                "reference": {"kind": "plane", "name": "front"},
                "dimensions": {"diameterMm": 180, "heightMm": 75, "angleDeg": 360},
                "description": "Revolve badan mangkuk",
            }],
        })
        executor2.complete_visual_revision()
        self.assertFalse(executor2.visual_revision_active)
        self.assertIsNone(executor2.pending_issue())

    def test_typo_mankok_and_two_stage_smooth_vessel_pass_richness_gates(self):
        from model_quality import (
            TEXT_DESIGN_VISUAL_CRITIC_PROMPT,
            classify_design_archetype,
            evaluate_component_richness,
            evaluate_plan_richness,
            prefers_multibody_mode,
        )
        self.assertEqual(organic_archetypes.detect_organic_sub_archetype("buatkan mankok"), "bowl_vessel")
        self.assertEqual(classify_design_archetype("buatkan mankok"), "consumer_product")
        self.assertTrue(prefers_multibody_mode("buatkan mankok"))
        self.assertIn("RealView", TEXT_DESIGN_VISUAL_CRITIC_PROMPT)
        self.assertIn("DILARANG", TEXT_DESIGN_VISUAL_CRITIC_PROMPT)

        bowl_plan = {
            "features": [
                {
                    "step": 1, "id": "Badan_Mangkok", "component": "Mangkok_Saji",
                    "operation": "revolve", "parent": None,
                    "reference": {"kind": "plane", "name": "front"},
                    "dimensions": {"diameterMm": 220, "heightMm": 85, "angleDeg": 360},
                    "description": "Mangkok utama spline berongga dengan bibir membulat",
                },
                {
                    "step": 2, "id": "Cincin_Kaki", "component": "Mangkok_Saji",
                    "operation": "revolve", "parent": "Badan_Mangkok",
                    "reference": {"kind": "plane", "name": "front"},
                    "dimensions": {"diameterMm": 82, "heightMm": 8, "angleDeg": 360},
                    "description": "Cincin kaki tumpuan bawah terpisah",
                },
            ],
            "assumptions": ["Diameter 220 mm, tinggi 85 mm"],
        }
        self.assertIsNone(
            evaluate_plan_richness(bowl_plan, archetype="consumer_product", prompt="buatkan mankok")
        )
        self.assertIsNone(
            evaluate_component_richness(
                "Mangkok_Saji",
                [
                    {"tool": "feature_revolve", "name": "Badan_Mangkok", "is_cut": False, "has_smooth_curve": True},
                    {"tool": "feature_revolve", "name": "Cincin_Kaki", "is_cut": False, "has_smooth_curve": False},
                ],
                {"doc": "Mangkok_Saji", "bodies": [{"id": "B4", "faces": 3}, {"id": "B5", "faces": 4}]},
                archetype="consumer_product",
                prompt="buatkan mankok",
                appearance_count=2,
                appearance_available=True,
                assembly_mode="multibody",
                is_final_part=True,
                total_components=2,
            )
        )

    async def test_text_finishing_critic_no_deadlock_soft_finalize_noop_appearance_and_low_stepdown(self):
        img = Image.new("RGB", (240, 180), (242, 244, 248))
        draw = ImageDraw.Draw(img)
        for dy in range(0, 120, 4):
            tone = 150 + (dy % 60)
            draw.ellipse([40 + dy // 6, 30 + dy // 3, 200 - dy // 6, 150 - dy // 4], fill=(tone, tone - 5, tone - 12), outline=(80, 78, 74))
        real_png = _png_bytes(img)

        class BowlAuditSession(FakeSession):
            def __init__(self):
                super().__init__()
                self.colors: dict[str, list[int]] = {}

            async def call_tool(self, name, arguments=None):
                res = await super().call_tool(name, arguments)
                args = arguments or {}
                if name == "sketch_start":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mangkok_Saji", "sketch": f"Sketch{len(self.calls)}",
                        "frame": {"originMm": [0, 0, 0], "xAxis": [1, 0, 0], "yAxis": [0, 1, 0], "normal": [0, 0, 1]},
                    }))]
                elif name == "sketch_finish":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mangkok_Saji", "sketch": "Sketch1",
                        "contours": {"status": "closed", "closedContours": 1, "openContours": 0, "regions": 1, "segments": 4},
                    }))]
                elif name == "appearance_set":
                    target_name = str((args.get("target") or {}).get("name") or "B4")
                    rgb = list(args.get("colorRgb") or [235, 232, 220])
                    prev = self.colors.get(target_name)
                    self.colors[target_name] = rgb
                    payload = {
                        "doc": "Mangkok_Saji",
                        "appearance": {"colorRgb": rgb, "transparency": 0},
                        **({"previous": {"colorRgb": prev, "transparency": 0}} if prev is not None else {}),
                    }
                    res.content = [SimpleNamespace(type="text", text=json.dumps(payload))]
                elif name == "doc_rebuild":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"doc": "Mangkok_Saji", "rebuilt": True, "errors": []}))]
                elif name == "model_info":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mangkok_Saji",
                        "bodies": [{"id": "B4", "faces": 3}, {"id": "B5", "faces": 8}],
                        "box": {"size": [220, 85, 220]},
                    }))]
                elif name == "view_screenshot":
                    res.content = [
                        SimpleNamespace(type="text", text=json.dumps({"doc": "Mangkok_Saji", "view": args.get("view", "iso"), "widthPx": 160, "heightPx": 120})),
                        SimpleNamespace(type="image", data=real_png, mime_type="image/png"),
                    ]
                return res

        def _oai_resp(text: str = "", calls: list[tuple[str, dict]] | None = None):
            tc_list = [
                SimpleNamespace(
                    id=f"call_{idx}",
                    function=SimpleNamespace(name=cname, arguments=json.dumps(cargs)),
                )
                for idx, (cname, cargs) in enumerate(calls or [], start=1)
            ]
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=tc_list))]
            )

        main_efforts: list[str | None] = []
        critic_efforts: list[str | None] = []

        bowl_initial_plan = {
            "features": [
                {
                    "step": 1, "id": "Badan_Mangkok", "component": "Mangkok_Saji",
                    "operation": "revolve", "parent": None,
                    "reference": {"kind": "plane", "name": "front"},
                    "dimensions": {"diameterMm": 220, "heightMm": 85, "angleDeg": 360},
                    "description": "Mangkok spline berongga",
                },
                {
                    "step": 2, "id": "Cincin_Kaki", "component": "Mangkok_Saji",
                    "operation": "revolve", "parent": "Badan_Mangkok",
                    "reference": {"kind": "plane", "name": "front"},
                    "dimensions": {"diameterMm": 82, "heightMm": 8, "angleDeg": 360},
                    "description": "Kaki cincin bawah",
                },
            ],
            "existing_features": [],
            "assumptions": ["Diameter 220 mm"],
        }
        main_responses = [
            # Turn 1 (core geometry): should use user thinking_level="high"
            _oai_resp("", [
                ("update_task_plan", {"tasks": [
                    {"id": "t1", "title": "Buat badan mangkok", "status": "in_progress"},
                    {"id": "t2", "title": "Buat kaki cincin", "status": "pending"},
                    {"id": "t3", "title": "Finishing & pemeriksaan", "status": "pending"},
                ]}),
                ("cad_batch_execute", {"steps": [
                    {"tool": "doc_new", "args": {"type": "part", "name": "Mangkok_Saji"}},
                    {"tool": "sketch_start", "args": {"on": {"name": "front"}}},
                    {"tool": "sketch_add", "args": {"entities": [
                        {"kind": "spline", "points": [[0, 4], [55, 7], [96, 39], [110, 82]]},
                        {"kind": "arc", "center": [107, 82], "radiusMm": 3, "startDeg": 0, "endDeg": 180},
                        {"kind": "spline", "points": [[104, 82], [90, 39], [50, 10], [0, 8]]},
                        {"kind": "line", "from": [0, 8], "to": [0, 4]},
                        {"kind": "centerline", "from": [0, -5], "to": [0, 95]},
                    ]}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "feature_revolve", "args": {"angleDeg": 360, "name": "Badan_Mangkok"}},
                    {"tool": "sketch_start", "args": {"on": {"name": "front"}}},
                    {"tool": "sketch_add", "args": {"entities": [
                        {"kind": "polyline", "points": [[31, 0], [41, 0], [41, 8], [31, 8]], "closed": True},
                        {"kind": "centerline", "from": [0, -5], "to": [0, 15]},
                    ]}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "feature_revolve", "args": {"angleDeg": 360, "merge": False, "name": "Cincin_Kaki"}},
                ]}),
            ]),
            # Turn 2 (finishing phase while t3 still in_progress): should auto step-down to "low"
            _oai_resp("", [
                ("update_task_plan", {"tasks": [
                    {"id": "t1", "title": "Buat badan mangkok", "status": "done"},
                    {"id": "t2", "title": "Buat kaki cincin", "status": "done"},
                    {"id": "t3", "title": "Finishing & pemeriksaan", "status": "in_progress"},
                ]}),
                ("cad_batch_execute", {"steps": [
                    {"tool": "appearance_set", "args": {"target": {"name": "B4"}, "colorRgb": [235, 232, 220]}},
                    {"tool": "appearance_set", "args": {"target": {"name": "B5"}, "colorRgb": [205, 201, 188]}},
                    {"tool": "doc_cleanup", "args": {"hidePlanes": True}},
                    {"tool": "doc_rebuild", "args": {"force": True}},
                    {"tool": "model_info", "args": {}},
                    {"tool": "view_screenshot", "args": {"view": "iso"}},
                ]}),
            ]),
            # Turn 3 (visual revision active): should restore user thinking_level="high"; includes NO-OP appearance_set after screenshot!
            _oai_resp("", [
                ("cad_batch_execute", {"steps": [
                    {"tool": "feature_fillet", "args": {"radiusMm": 1.2, "edges": [{"where": {"curve": "circle"}}], "name": "Fillet_Cincin"}},
                    {"tool": "doc_rebuild", "args": {"force": True}},
                    {"tool": "model_info", "args": {}},
                    {"tool": "view_screenshot", "args": {"view": "iso"}},
                    {"tool": "appearance_set", "args": {"target": {"name": "B4"}, "colorRgb": [235, 232, 220]}},
                ]}),
            ]),
            # Turn 4 (final closing summary after soft-pass): should step-down to "low" and complete cleanly
            _oai_resp("Mangkok saji berongga dengan kaki cincin selesai dibuat.", []),
        ]
        critic_payloads = [
            json.dumps({"match": False, "critical_issues": ["Tepi kaki cincin masih tajam."], "fix_instruction": "Tambahkan fillet 1.2 mm pada kaki cincin."}),
            json.dumps({"match": False, "critical_issues": ["Saran minor estetika."], "fix_instruction": "Opsional."}),
        ]

        async def fake_openai(**kwargs):
            if kwargs.get("openai_tools") is None:
                critic_efforts.append(kwargs.get("reasoning_effort"))
                txt = critic_payloads[min(len(critic_efforts) - 1, len(critic_payloads) - 1)]
                return _oai_resp(txt, []), "cx/gpt-6-luna", 0
            idx = len(main_efforts)
            main_efforts.append(kwargs.get("reasoning_effort"))
            return main_responses[min(idx, len(main_responses) - 1)], "cx/gpt-6-luna", 0

        session = BowlAuditSession()
        component_analysis = {
            "summary": "Mangkok saji keramik 2 body",
            "components": [{"name": "Mangkok utama", "quantity": 1}, {"name": "Cincin kaki", "quantity": 1}],
            "component_count": 2,
            "image_kind": "unknown",
            "assembly_mode": "multibody",
            "assumptions": ["Diameter 220 mm, tinggi 85 mm"],
            "autonomous": True,
            "initial_feature_plan": bowl_initial_plan,
        }
        with patch.object(orchestrator, "generate_openai_completion", side_effect=fake_openai), patch.object(
            orchestrator, "get_openai_provider_config", return_value={
                "api_keys": ["offline-key"],
                "model": "cx/gpt-6-luna",
                "base_url": "http://offline.test/v1",
                "display_name": "9Router (cx/gpt-6-luna)",
                "provider_label": "9Router",
                "key_env": "NINEROUTER_API_KEY",
                "key_prefix": "ninerouter-key",
            }
        ):
            events = [e async for e in orchestrator.execute_cad_turn(
                client=FakeClient([]),
                session=session,
                gemini_tools=[],
                history=[orchestrator.types.Content(role="user", parts=[orchestrator.types.Part.from_text(text="buatkan mankok")])],
                provider="ninerouter",
                openai_model="cx/gpt-6-luna",
                thinking_level="high",
                component_analysis=component_analysis,
                assembly_mode="multibody",
                autonomous_design=True,
                require_feature_plan=True,
                max_iterations=8,
            )]

        # 1. Visual critic ran twice at 'low' effort (initial finishing even with t3=in_progress, and post-revision verification)
        self.assertEqual(critic_efforts, ["low", "low"])
        # 2. Core geometry (Turn 1) & geometry revision (Turn 3) respected user's 'high', while finishing (Turn 2) & closing summary (Turn 4) stepped down to 'low'
        self.assertEqual(main_efforts, ["high", "low", "high", "low"])
        # 3. Clean soft-finalization after 1 revision (no deadlock, no quality_incomplete error!)
        done_ev = next(e["data"] for e in events if e["event"] == "done")
        self.assertEqual(done_ev["status"], "completed")
        self.assertFalse(any(e["event"] == "error" for e in events))
        self.assertTrue(any("model diselesaikan dengan catatan" in str((e.get("data") or {}).get("text", "")) for e in events if e["event"] == "status"))
        final_plan_ev = [e["data"]["tasks"] for e in events if e["event"] == "plan_update"][-1]
        self.assertTrue(all(t["status"] == "done" for t in final_plan_ev))


if __name__ == "__main__":
    unittest.main()
