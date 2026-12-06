"""Offline unit tests for 3D CAD model quality upgrades across Text, Photo, and Blueprint flows."""
from __future__ import annotations

import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

import autonomous_design
import image_silhouette
import orchestrator
from feature_plan import FeaturePlanExecutor, validate_feature_plan
from model_quality import (
    classify_design_archetype,
    evaluate_component_richness,
    evaluate_plan_richness,
    is_real_rendered_screenshot,
    prefers_multibody_mode,
)
from prompts import select_tools_for_prompt
from test_orchestrator_optimizations import FakeClient, FakeSession, function_call, response_with_calls


def _png_bytes(width: int, height: int, color: tuple[int, int, int] = (140, 150, 165)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([width // 4, height // 4, 3 * width // 4, 3 * height // 4], fill=(60, 70, 85))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class ArchetypeAndRichnessTests(unittest.TestCase):
    def test_archetype_classification_and_multibody_preference(self):
        self.assertEqual(classify_design_archetype("buatkan mause untuk laptob"), "consumer_product")
        self.assertEqual(
            classify_design_archetype("buatkan saya sop kontak 4 lubang lengkap dengan cable dan colokan"),
            "consumer_product",
        )
        self.assertEqual(classify_design_archetype("buatkan saya botol aqua 1,5 liter"), "consumer_product")
        self.assertEqual(classify_design_archetype("buat kubus 50x50x50 mm"), "simple_primitive")
        self.assertEqual(classify_design_archetype("buat silinder diameter 40 tinggi 60"), "simple_primitive")
        self.assertEqual(classify_design_archetype("buat bracket dudukan motor"), "mechanical_part")
        self.assertEqual(
            classify_design_archetype("buat sesuai foto", image_kind="photo", has_images=True),
            "product_photo",
        )
        self.assertEqual(
            classify_design_archetype("buat model 3D", image_kind="technical_drawing", has_images=True),
            "technical_drawing",
        )

        self.assertTrue(prefers_multibody_mode("buatkan mause untuk laptob"))
        self.assertTrue(prefers_multibody_mode("buatkan saya botol aqua 1,5 liter"))
        self.assertTrue(prefers_multibody_mode("buat seperti foto", image_kind="photo"))
        self.assertFalse(
            prefers_multibody_mode("buatkan saya sop kontak 4 lubang lengkap dengan cable dan colokan")
        )
        self.assertFalse(prefers_multibody_mode("buatkan mouse sebagai assembly terpisah"))

    def test_plan_richness_rejects_flat_oval_mouse_and_zero_hole_power_strip(self):
        flat_mouse_plan = {
            "assumptions": [],
            "features": [
                {
                    "step": 1, "id": "BodyOval", "component": "Mouse_Bodi", "operation": "extrude",
                    "parent": None, "reference": {"kind": "plane", "name": "top"},
                    "dimensions": {"lengthMm": 110, "widthMm": 62, "depthMm": 22},
                    "description": "Flat ellipse puck",
                },
            ],
        }
        err = evaluate_plan_richness(flat_mouse_plan, archetype="consumer_product", prompt="buatkan mause untuk laptob")
        self.assertIsNotNone(err)
        self.assertIn("Mouse_Bodi", err)

        zero_hole_strip_plan = {
            "assumptions": [],
            "features": [
                {
                    "step": 1, "id": "Box", "component": "Badan_Stopkontak", "operation": "extrude",
                    "parent": None, "reference": {"kind": "plane", "name": "top"},
                    "dimensions": {"lengthMm": 220, "widthMm": 58, "depthMm": 32},
                    "description": "Housing block",
                },
                {
                    "step": 2, "id": "Hollow", "component": "Badan_Stopkontak", "operation": "shell",
                    "parent": "Box", "reference": {"kind": "face", "name": "top"},
                    "dimensions": {"thicknessMm": 2.5}, "description": "Shell housing",
                },
                {
                    "step": 3, "id": "RoundEdge", "component": "Badan_Stopkontak", "operation": "fillet",
                    "parent": "Hollow", "reference": {"kind": "edge", "name": "corners"},
                    "dimensions": {"radiusMm": 6}, "description": "Rounded corners",
                },
                {
                    "step": 4, "id": "CoverPlate", "component": "Penutup_Muka", "operation": "extrude",
                    "parent": None, "reference": {"kind": "plane", "name": "top"},
                    "dimensions": {"lengthMm": 220, "widthMm": 58, "depthMm": 3},
                    "description": "Flat plate",
                },
                {
                    "step": 5, "id": "CoverEdge", "component": "Penutup_Muka", "operation": "fillet",
                    "parent": "CoverPlate", "reference": {"kind": "edge", "name": "corners"},
                    "dimensions": {"radiusMm": 2}, "description": "Edge fillet",
                },
                {
                    "step": 6, "id": "CoverChamfer", "component": "Penutup_Muka", "operation": "chamfer",
                    "parent": "CoverEdge", "reference": {"kind": "edge", "name": "top"},
                    "dimensions": {"distanceMm": 1}, "description": "Top bevel",
                },
            ],
        }
        err_strip = evaluate_plan_richness(
            zero_hole_strip_plan,
            archetype="consumer_product",
            prompt="buatkan saya sop kontak 4 lubang lengkap dengan cable dan colokan",
        )
        self.assertIsNotNone(err_strip)
        self.assertIn("Penutup_Muka", err_strip)

        sculpted_mouse_plan = {
            "assumptions": [],
            "features": [
                {
                    "step": 1, "id": "MouseLoft", "component": "Mouse_Laptop", "operation": "loft",
                    "parent": None, "reference": {"kind": "plane", "name": "right"},
                    "dimensions": {"lengthMm": 108, "widthMm": 60, "heightMm": 34},
                    "description": "Multi-section ergonomic loft body",
                },
                {
                    "step": 2, "id": "WheelSlot", "component": "Mouse_Laptop", "operation": "cut_extrude",
                    "parent": "MouseLoft", "reference": {"kind": "plane", "name": "Top-Cut-Plane"},
                    "dimensions": {"widthMm": 8, "lengthMm": 20, "depthMm": 14},
                    "description": "Recessed scroll wheel slot",
                },
                {
                    "step": 3, "id": "ButtonSplit", "component": "Mouse_Laptop", "operation": "cut_extrude",
                    "parent": "WheelSlot", "reference": {"kind": "plane", "name": "front"},
                    "dimensions": {"widthMm": 45, "heightMm": 6, "depthMm": 1.2},
                    "description": "Left/right button split groove",
                },
                {
                    "step": 4, "id": "ScrollWheel", "component": "Mouse_Laptop", "operation": "extrude",
                    "parent": "ButtonSplit", "reference": {"kind": "plane", "name": "front"},
                    "dimensions": {"diameterMm": 18, "depthMm": 6},
                    "description": "Separate scroll wheel body",
                },
                {
                    "step": 5, "id": "PerimeterFillet", "component": "Mouse_Laptop", "operation": "fillet",
                    "parent": "MouseLoft", "reference": {"kind": "edge", "name": "bottom"},
                    "dimensions": {"radiusMm": 3},
                    "description": "Ergonomic bottom edge round",
                },
            ],
        }
        self.assertIsNone(
            evaluate_plan_richness(sculpted_mouse_plan, archetype="consumer_product", prompt="buatkan mause untuk laptob")
        )
        # Simple primitive stays exempt.
        self.assertIsNone(
            evaluate_plan_richness(flat_mouse_plan, archetype="simple_primitive", prompt="buat balok 50x50x50")
        )

    def test_component_richness_blocks_puck_and_zero_hole_cover_and_passes_sculpted_model(self):
        puck_err = evaluate_component_richness(
            "Mouse_Bodi",
            [{"tool": "feature_extrude", "name": "Boss-Extrude1", "is_cut": False}],
            {"bodies": [{"faces": 3}]},
            archetype="consumer_product",
            prompt="buatkan mause untuk laptob",
            total_components=2,
        )
        self.assertIsNotNone(puck_err)
        self.assertIn("Mouse_Bodi", puck_err)

        cover_err = evaluate_component_richness(
            "Penutup_Muka",
            [{"tool": "feature_extrude", "name": "Boss-Extrude1", "is_cut": False}],
            {"bodies": [{"faces": 6}]},
            archetype="consumer_product",
            prompt="buatkan saya sop kontak 4 lubang lengkap dengan cable dan colokan",
            total_components=4,
        )
        self.assertIsNotNone(cover_err)
        self.assertIn("Penutup_Muka", cover_err)

        # Tiny auxiliary pin in assembly is exempted.
        pin_ok = evaluate_component_richness(
            "Kontak_Pin_Steker",
            [{"tool": "feature_extrude", "name": "Pin", "is_cut": False}],
            {"bodies": [{"faces": 3}]},
            archetype="consumer_product",
            prompt="buatkan saya sop kontak 4 lubang lengkap dengan cable dan colokan",
            total_components=4,
        )
        self.assertIsNone(pin_ok)

        # Multibody product photo without appearance_set is flagged before finalization.
        no_color_err = evaluate_component_richness(
            "Botol_Aqua",
            [
                {"tool": "feature_revolve", "name": "BottleBody", "is_cut": False},
                {"tool": "feature_revolve", "name": "BottleCap", "is_cut": False},
                {"tool": "feature_fillet", "name": "CapRound", "is_cut": False},
            ],
            {"bodies": [{"faces": 12}, {"faces": 5}]},
            archetype="product_photo",
            prompt="buatkan botol aqua ini",
            appearance_count=0,
            appearance_available=True,
            assembly_mode="multibody",
            is_final_part=True,
        )
        self.assertIsNotNone(no_color_err)
        self.assertIn("appearance_set", no_color_err)

        # Colored sculpted bottle passes cleanly.
        good_bottle = evaluate_component_richness(
            "Botol_Aqua",
            [
                {"tool": "feature_revolve", "name": "BottleBody", "is_cut": False},
                {"tool": "feature_revolve", "name": "BottleCap", "is_cut": False},
                {"tool": "feature_fillet", "name": "CapRound", "is_cut": False},
            ],
            {"bodies": [{"faces": 12}, {"faces": 5}]},
            archetype="product_photo",
            prompt="buatkan botol aqua ini",
            appearance_count=2,
            appearance_available=True,
            assembly_mode="multibody",
            is_final_part=True,
        )
        self.assertIsNone(good_bottle)


class FeaturePlanFlexibilityTests(unittest.TestCase):
    def test_sculpting_side_cut_downward_fillet_and_post_plan_finishing(self):
        plan = {
            "assumptions": [],
            "features": [
                {
                    "step": 1, "id": "Base", "component": "Mouse", "operation": "extrude",
                    "parent": None, "reference": {"kind": "plane", "name": "top"},
                    "dimensions": {"lengthMm": 110, "widthMm": 62, "depthMm": 36},
                    "description": "Base block",
                },
                {
                    "step": 2, "id": "SideArchCut", "component": "Mouse", "operation": "cut_extrude",
                    "parent": "Base", "reference": {"kind": "plane", "name": "front"},
                    "dimensions": {"widthMm": 110, "heightMm": 16},
                    "description": "Through all sculpting arch cut along side profile",
                },
                {
                    "step": 3, "id": "TopFillet", "component": "Mouse", "operation": "fillet",
                    "parent": "Base", "reference": {"kind": "edge", "name": "top perimeter"},
                    "dimensions": {"radiusMm": 10},
                    "description": "Smooth perimeter round",
                },
            ],
        }
        validated = validate_feature_plan(plan)
        self.assertEqual(len(validated["features"]), 3)

        executor = FeaturePlanExecutor()
        executor.allow_post_plan_finishing = True
        executor.accept(plan)
        executor.begin_cycle(0)
        self.assertIsNone(executor.check("feature_extrude", {"depthMm": 36}))
        executor.record("feature_extrude", {"depthMm": 36}, True)

        executor.begin_cycle(1)
        self.assertIsNone(executor.check("feature_extrude", {"cut": True, "end": "through_all_both"}))
        executor.record("feature_extrude", {"cut": True, "end": "through_all_both"}, True)

        executor.begin_cycle(2)
        # Downward fillet radius fallback (6 mm <= planned 10 mm) is allowed for SOLIDWORKS self-healing.
        self.assertIsNone(executor.check("feature_fillet", {"radiusMm": 6}))
        # Upward overshoot (15 mm > planned 10 mm) is still blocked.
        self.assertIsNotNone(executor.check("feature_fillet", {"radiusMm": 15}))
        executor.record("feature_fillet", {"radiusMm": 6}, True)

        # After plan finishes, finishing tools (chamfer/fillet/deform) are allowed without resubmission.
        executor.begin_cycle(3)
        self.assertTrue(executor.complete)
        self.assertIsNone(executor.check("feature_chamfer", {"distanceMm": 1.5}))
        self.assertIsNone(executor.check("feature_deform", {"kind": "dome", "depthMm": 4}))

        # Visual revision mode unlocks sketch_start + corrective cuts too.
        executor.visual_revision_active = True
        self.assertIsNone(executor.check_sketch_start())
        self.assertIsNone(executor.check("feature_extrude", {"cut": True, "depthMm": 8}))


class PhotoAndToolSelectionTests(unittest.TestCase):
    def test_generic_silhouette_removes_hardcoded_gallon_text_for_symmetric_bottle(self):
        img = Image.new("RGB", (200, 300), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([70, 60, 130, 270], fill=(190, 225, 248))  # symmetric PET body
        draw.rectangle([86, 20, 114, 60], fill=(24, 75, 180))     # blue screw cap
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        info = image_silhouette.extract_image_silhouette_data(buf.getvalue())
        self.assertIsNotNone(info)
        self.assertFalse(info["asymmetric_protrusion"])
        part = orchestrator.types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png")
        prompt_text = image_silhouette.format_image_silhouette_prompt([part])
        self.assertIn("[HASIL UKUR SILUET PIKSEL OTOMATIS", prompt_text)
        self.assertIn("spline", prompt_text)
        self.assertIn("appearance_set", prompt_text)
        self.assertNotIn("Badan Galon", prompt_text)
        self.assertNotIn("Handle U-Frame", prompt_text)

    def test_photo_spatial_plan_validates_multibody_without_fake_3view_projections(self):
        report = {
            "summary": "Botol AQUA 1.5L multi-body",
            "components": [
                {"name": "Body_PET", "quantity": 1},
                {"name": "Tutup_Biru", "quantity": 1},
            ],
            "assembly_mode": "multibody",
            "image_kind": "photo",
            "assumptions": ["Tinggi total 310 mm, diameter badan 86 mm"],
            "blueprint": {
                "part_name": "Botol_Aqua_15L",
                "units": "mm",
                "views_detected": ["Foto tampak depan"],
                "origin_strategy": "Alas pada Top Plane Y=0, sumbu putar Y",
                "axis_ranges_mm": {"x": [-43, 43], "y": [0, 310], "z": [-43, 43]},
                "paired_layouts": [],
                "component_dimensions_mm": [
                    {"component": "Botol_Aqua_15L", "length": 86, "width": 86, "height": 310}
                ],
                "feature_sequence": [
                    {
                        "step": 1, "cad_name": "Bottle_Body", "component": "Botol_Aqua_15L",
                        "axis": "y", "profile_view": "Foto tampak depan", "operation_type": "revolve",
                        "feature": "Revolve profil spline badan berongga + pinggang + bahu kubah",
                        "key_dimensions": {"diameterMm": 86, "heightMm": 285},
                    },
                    {
                        "step": 2, "cad_name": "Bottle_Cap", "component": "Botol_Aqua_15L",
                        "axis": "y", "profile_view": "Foto tampak depan", "operation_type": "revolve",
                        "feature": "Tutup botol terpisah merge=false",
                        "key_dimensions": {"diameterMm": 32, "heightMm": 25},
                    },
                ],
                "assumptions": [],
            },
            "view_mapping": [],
            "shape_checks": ["Bahu melengkung spline halus", "Tutup biru terpisah"],
        }
        validated = autonomous_design.validate_spatial_plan(report)
        self.assertEqual(validated["assembly_mode"], "multibody")
        self.assertEqual(validated["blueprint"]["overall_dimensions_mm"]["height"], 310)
        self.assertEqual(len(validated["view_mapping"]), 1)

    def test_indonesian_product_prompts_unlock_sweep_loft_deform_and_appearance(self):
        tools = [
            SimpleNamespace(name="doc_new", description=""),
            SimpleNamespace(name="feature_extrude", description=""),
            SimpleNamespace(name="feature_loft", description="Loft feature"),
            SimpleNamespace(name="feature_sweep", description="Sweep boss/cut"),
            SimpleNamespace(name="feature_deform", description="Wrap, dome, indent"),
            SimpleNamespace(name="feature_thread", description="Modelled thread"),
            SimpleNamespace(name="appearance_set", description="Set color appearance"),
        ]
        strip_names = {
            t.name for t in select_tools_for_prompt(tools, "buatkan saya sop kontak 4 lubang lengkap dengan cable dan colokan")
        }
        self.assertTrue({"feature_sweep", "feature_loft", "appearance_set"} <= strip_names)

        mouse_names = {t.name for t in select_tools_for_prompt(tools, "buatkan mause untuk laptob")}
        self.assertTrue({"feature_loft", "feature_deform", "appearance_set"} <= mouse_names)

        bottle_names = {t.name for t in select_tools_for_prompt(tools, "buatkan botol aqua 1,5 liter")}
        self.assertTrue({"feature_loft", "feature_deform", "feature_thread", "appearance_set"} <= bottle_names)

    def test_is_real_rendered_screenshot_distinguishes_mock_vs_viewport(self):
        tiny = [orchestrator.types.Part.from_bytes(data=_png_bytes(16, 16), mime_type="image/png")]
        real = [orchestrator.types.Part.from_bytes(data=_png_bytes(256, 192), mime_type="image/png")]
        self.assertFalse(is_real_rendered_screenshot(tiny))
        self.assertTrue(is_real_rendered_screenshot(real))


class OrchestratorQualityIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_multibody_preserves_unmerged_bodies_and_batch_resolves_multi_sketch_refs(self):
        class MultiBodySession(FakeSession):
            def __init__(self):
                super().__init__()
                self.sketch_counter = 0

            async def call_tool(self, name, arguments=None):
                res = await super().call_tool(name, arguments)
                if name == "sketch_start":
                    self.sketch_counter += 1
                    sk = f"Sketch{self.sketch_counter}"
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mouse_Laptop", "sketch": sk, "frame": {"normal": [1, 0, 0]},
                    }))]
                elif name == "sketch_finish":
                    sk = f"Sketch{self.sketch_counter}"
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mouse_Laptop", "sketch": sk, "contours": {"status": "closed"},
                    }))]
                elif name == "model_info":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mouse_Laptop",
                        "bodies": [{"id": "B1", "faces": 10}, {"id": "B2", "faces": 4}],
                        "box": {"size": [108, 34, 60]},
                    }))]
                elif name == "doc_rebuild":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"rebuilt": True, "errors": []}))]
                return res

        session = MultiBodySession()
        client = FakeClient([
            response_with_calls(
                function_call("cad_batch_execute", {"steps": [
                    {"tool": "doc_new", "args": {"name": "Mouse_Laptop", "type": "part"}},
                    {"tool": "sketch_start", "args": {"on": {"name": "right"}}},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "spline", "points": [[0, 0], [30, 20]]}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "ref_plane", "args": {"base": {"name": "right"}, "kind": "offset", "offsetMm": 40}},
                    {"tool": "sketch_start", "args": {"on": {"name": "Plane1"}}},
                    {"tool": "sketch_add", "args": {"entities": [{"kind": "spline", "points": [[0, 0], [28, 34]]}]}},
                    {"tool": "sketch_finish", "args": {}},
                    {"tool": "feature_loft", "args": {"profiles": [{"name": "$sketch_1"}, {"name": "$sketch_2"}]}},
                ]})
            ),
            response_with_calls(
                function_call("feature_extrude", {"cut": True, "depthMm": 10, "name": "WheelSlot"}),
                function_call("feature_extrude", {"depthMm": 6, "merge": False, "name": "ScrollWheel"}),
                function_call("feature_fillet", {"radiusMm": 3, "name": "BottomRound"}),
                function_call("appearance_set", {"colorRgb": [48, 52, 58]}),
                function_call("doc_rebuild", {}),
                function_call("model_info", {}),
                function_call("doc_save", {"mode": "as", "path": "Mouse_Laptop.SLDPRT"}),
            ),
            SimpleNamespace(candidates=[SimpleNamespace(content=orchestrator.types.Content(
                role="model", parts=[orchestrator.types.Part.from_text(text="Model mouse selesai.")]
            ))], function_calls=[], text="Model mouse selesai."),
        ])

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        with patch.object(orchestrator, "generate_with_tier_fallback", offline):
            _ = [
                ev async for ev in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    history=[orchestrator.types.Content(
                        role="user", parts=[orchestrator.types.Part.from_text(text="buatkan mause untuk laptob")]
                    )],
                    assembly_mode="multibody",
                    autonomous_design=True,
                    max_iterations=4,
                )
            ]

        loft_call = next(args for name, args in session.calls if name == "feature_loft")
        self.assertEqual(loft_call["profiles"], [{"name": "Sketch1"}, {"name": "Sketch2"}])
        wheel_call = next(args for name, args in session.calls if name == "feature_extrude" and args.get("name") == "ScrollWheel")
        self.assertFalse(wheel_call["merge"])
        self.assertIn("doc_save", [name for name, _ in session.calls])

    async def test_text_visual_critic_runs_on_real_screenshot_and_drives_revision(self):
        real_png = _png_bytes(160, 120)

        class RealShotSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                res = await super().call_tool(name, arguments)
                if name == "view_screenshot":
                    res.content = [
                        SimpleNamespace(type="text", text=json.dumps({"view": arguments.get("view", "iso"), "widthPx": 160, "heightPx": 120})),
                        SimpleNamespace(type="image", data=real_png, mime_type="image/png"),
                    ]
                elif name == "model_info":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Mouse_Laptop",
                        "bodies": [{"id": "B1", "faces": 12}, {"id": "B2", "faces": 4}],
                        "box": {"size": [108, 34, 60]},
                    }))]
                elif name == "doc_rebuild":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"rebuilt": True, "errors": []}))]
                return res

        critic_responses = [
            json.dumps({
                "match": False,
                "critical_issues": ["Bagian atas mouse masih kurang melengkung"],
                "fix_instruction": "Tambahkan feature_fillet R6 pada perimeter atas.",
            }),
            json.dumps({
                "match": True,
                "critical_issues": [],
                "fix_instruction": "",
            }),
        ]
        critic_calls = []

        async def fake_critic(**kwargs):
            critic_calls.append(kwargs["messages"])
            txt = critic_responses[min(len(critic_calls) - 1, len(critic_responses) - 1)]
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=txt))]), "critic-test", 0

        client = FakeClient([
            response_with_calls(
                function_call("update_task_plan", {"tasks": [{"id": "t1", "title": "Buat mouse ergonomis", "status": "done"}]}),
                function_call("doc_new", {"name": "Mouse_Laptop", "type": "part"}),
                function_call("feature_loft", {"profiles": [{"name": "S1"}, {"name": "S2"}]}),
                function_call("feature_extrude", {"cut": True, "depthMm": 10, "name": "WheelSlot"}),
                function_call("feature_extrude", {"depthMm": 6, "merge": False, "name": "ScrollWheel"}),
                function_call("appearance_set", {"colorRgb": [48, 52, 58]}),
                function_call("doc_rebuild", {}),
                function_call("model_info", {}),
                function_call("view_screenshot", {"view": "iso"}),
            ),
            # After visual critic rejects, LLM adds fillet + rebuild + screenshot
            response_with_calls(
                function_call("feature_fillet", {"radiusMm": 6, "name": "TopContourFillet"}),
                function_call("doc_rebuild", {}),
                function_call("model_info", {}),
                function_call("view_screenshot", {"view": "iso"}),
            ),
            SimpleNamespace(candidates=[SimpleNamespace(content=orchestrator.types.Content(
                role="model", parts=[orchestrator.types.Part.from_text(text="Mouse selesai dan lolos verifikasi visual.")]
            ))], function_calls=[], text="Mouse selesai dan lolos verifikasi visual."),
        ])

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        session = RealShotSession()
        with (
            patch.object(orchestrator, "generate_with_tier_fallback", offline),
            patch.object(orchestrator, "generate_openai_completion", side_effect=fake_critic),
        ):
            events = [
                ev async for ev in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    history=[orchestrator.types.Content(
                        role="user", parts=[orchestrator.types.Part.from_text(text="buatkan mause untuk laptob")]
                    )],
                    assembly_mode="multibody",
                    autonomous_design=True,
                    max_iterations=5,
                )
            ]

        self.assertEqual(len(critic_calls), 2)
        reviews = [e["data"] for e in events if e["event"] == "visual_review"]
        self.assertEqual([r["match"] for r in reviews], [False, True])
        self.assertIn("feature_fillet", [name for name, _ in session.calls])

    async def test_analyze_autonomous_design_converts_integrated_mouse_to_multibody_with_brief(self):
        report = {
            "summary": "Mouse laptop ergonomis dengan roda gulir",
            "components": [
                {"name": "Mouse_Bodi", "quantity": 1},
                {"name": "Mouse_Roda_Gulir", "quantity": 1},
            ],
            "assembly_mode": "assembly",
            "image_kind": "unknown",
            "assumptions": ["Panjang 108 mm, lebar 60 mm, tinggi 34 mm"],
            "design_brief": {
                "overall_dimensions_mm": {"length": 108, "width": 60, "height": 34},
                "form_strategy": "Multi-section feature_loft dengan lengkung ergonomis + slot roda gulir",
                "required_details": [
                    "Bodi ergonomis loft 3 penampang",
                    "Slot roda gulir pada puncak depan",
                    "Celah pemisah tombol kiri/kanan",
                    "Roda gulir body terpisah + fillet keliling",
                ],
                "appearance_palette": [
                    {"target": "Mouse_Bodi", "color_rgb": [48, 52, 58], "transparency": 0.0},
                    {"target": "Mouse_Roda_Gulir", "color_rgb": [22, 22, 26], "transparency": 0.0},
                ],
            },
        }
        client = FakeClient([response_with_calls(function_call("plan_autonomous_design", report))])

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        history = [orchestrator.types.Content(
            role="user", parts=[orchestrator.types.Part.from_text(text="buatkan mause untuk laptob")]
        )]
        with patch.object(orchestrator, "generate_with_tier_fallback", offline):
            events = [ev async for ev in orchestrator.analyze_autonomous_design(client=client, history=history)]

        analysis = next(e["data"] for e in events if e["event"] == "component_analysis")
        self.assertEqual(analysis["assembly_mode"], "multibody")
        self.assertIn("design_brief", analysis)
        self.assertEqual(len(analysis["design_brief"]["required_details"]), 4)

    async def test_presave_richness_gate_blocks_zero_hole_faceplate_then_allows_after_cut(self):
        class CoverSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                res = await super().call_tool(name, arguments)
                if name == "model_info":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Penutup_Muka",
                        "bodies": [{"id": "B1", "faces": 6}],
                        "box": {"size": [220, 3, 58]},
                    }))]
                elif name == "doc_rebuild":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"rebuilt": True, "errors": []}))]
                return res

        analysis = {
            "summary": "Stopkontak 4 lubang",
            "components": [
                {"name": "Badan_Stopkontak", "quantity": 1},
                {"name": "Penutup_Muka", "quantity": 1},
            ],
            "component_count": 2,
            "assembly_mode": "assembly",
            "autonomous": True,
        }
        client = FakeClient([
            # Attempt 1: 1 plain rectangle extrude + immediate doc_save -> MUST be blocked!
            response_with_calls(
                function_call("doc_new", {"name": "Penutup_Muka", "type": "part"}),
                function_call("feature_extrude", {"depthMm": 3, "name": "BasePlate"}),
                function_call("doc_rebuild", {}),
                function_call("model_info", {}),
                function_call("doc_save", {"mode": "as", "path": "Penutup_Muka.SLDPRT"}),
            ),
            # Attempt 2: Add socket hole cuts + fillet + rebuild + model_info + doc_save -> succeeds!
            response_with_calls(
                function_call("feature_extrude", {"cut": True, "depthMm": 3, "name": "SocketHoles"}),
                function_call("feature_fillet", {"radiusMm": 2, "name": "EdgeRound"}),
                function_call("doc_rebuild", {}),
                function_call("model_info", {}),
                function_call("doc_save", {"mode": "as", "path": "Penutup_Muka.SLDPRT"}),
            ),
            SimpleNamespace(candidates=[SimpleNamespace(content=orchestrator.types.Content(
                role="model", parts=[orchestrator.types.Part.from_text(text="Penutup muka tersimpan.")]
            ))], function_calls=[], text="Penutup muka tersimpan."),
        ])

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        session = CoverSession()
        with patch.object(orchestrator, "generate_with_tier_fallback", offline):
            _ = [
                ev async for ev in orchestrator.execute_cad_turn(
                    client=client,
                    session=session,
                    gemini_tools=[],
                    history=[orchestrator.types.Content(
                        role="user",
                        parts=[orchestrator.types.Part.from_text(
                            text="buatkan saya sop kontak 4 lubang lengkap dengan cable dan colokan"
                        )],
                    )],
                    assembly_mode="assembly",
                    component_analysis=analysis,
                    autonomous_design=True,
                    max_iterations=3,
                )
            ]

        called = [name for name, _ in session.calls]
        # doc_save must only reach SOLIDWORKS AFTER the cut & fillet were added (exactly once).
        self.assertEqual(called.count("doc_save"), 1)
        self.assertLess(called.index("feature_fillet"), called.index("doc_save"))

    async def test_simple_primitive_cube_skips_text_visual_critic_and_richness_blocks(self):
        real_png = _png_bytes(160, 120)

        class CubeSession(FakeSession):
            async def call_tool(self, name, arguments=None):
                res = await super().call_tool(name, arguments)
                if name == "view_screenshot":
                    res.content = [
                        SimpleNamespace(type="text", text=json.dumps({"view": "iso", "widthPx": 160, "heightPx": 120})),
                        SimpleNamespace(type="image", data=real_png, mime_type="image/png"),
                    ]
                elif name == "model_info":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "Kubus50", "bodies": [{"id": "B1", "faces": 6}], "box": {"size": [50, 50, 50]},
                    }))]
                elif name == "doc_rebuild":
                    res.content = [SimpleNamespace(type="text", text=json.dumps({"rebuilt": True, "errors": []}))]
                return res

        critic_calls = []

        async def should_not_be_called(**kwargs):
            critic_calls.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"match":true,"critical_issues":[],"fix_instruction":""}'))]), "x", 0

        client = FakeClient([
            response_with_calls(
                function_call("update_task_plan", {"tasks": [{"id": "t1", "title": "Buat kubus 50mm", "status": "done"}]}),
                function_call("doc_new", {"name": "Kubus50", "type": "part"}),
                function_call("feature_extrude", {"depthMm": 50, "name": "Cube"}),
                function_call("doc_rebuild", {}),
                function_call("model_info", {}),
                function_call("view_screenshot", {"view": "iso"}),
            ),
            SimpleNamespace(candidates=[SimpleNamespace(content=orchestrator.types.Content(
                role="model", parts=[orchestrator.types.Part.from_text(text="Kubus 50x50x50 selesai.")]
            ))], function_calls=[], text="Kubus 50x50x50 selesai."),
        ])

        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model="offline", contents=contents, config=config), "offline", 0

        with (
            patch.object(orchestrator, "generate_with_tier_fallback", offline),
            patch.object(orchestrator, "generate_openai_completion", side_effect=should_not_be_called),
        ):
            events = [
                ev async for ev in orchestrator.execute_cad_turn(
                    client=client,
                    session=CubeSession(),
                    gemini_tools=[],
                    history=[orchestrator.types.Content(
                        role="user", parts=[orchestrator.types.Part.from_text(text="buat kubus 50x50x50 mm")]
                    )],
                    autonomous_design=True,
                    max_iterations=3,
                )
            ]

        self.assertEqual(critic_calls, [])
        self.assertEqual(events[-1]["data"]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
