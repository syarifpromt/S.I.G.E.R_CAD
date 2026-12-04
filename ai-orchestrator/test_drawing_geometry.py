"""Regression checks for source-bound local shapes, not only overall envelopes."""
import io
import unittest

from PIL import Image, ImageDraw

from drawing_regions import drawing_detail_regions
from technical_drawing import validate_reading
from test_technical_drawing import crank_report, image_part


class DrawingGeometryTests(unittest.TestCase):
    def setUp(self):
        self.report = crank_report()
        self.reading = self.report["drawing_reading"]
        self.plan = self.reading["blueprint"]["feature_sequence"][0]

    def check(self):
        return validate_reading(self.reading, self.report["components"])

    def dimension(self, ident, value, kind="length", text=None):
        row = dict(self.reading["dimensions"][0], id=ident, feature=ident, kind=kind,
                   source_text=str(value) if text is None else text, value_mm=None if kind in {"angle", "count"} else value)
        if kind in {"angle", "count"}:
            row["value_deg" if kind == "angle" else "value_count"] = value
        self.reading["dimensions"].append(row)
        key = ident + ("Deg" if kind == "angle" else "Count" if kind == "count" else "Mm")
        self.plan["key_dimensions"][key] = value
        self.plan["dimension_bindings"][key] = ident
        return ident

    def feature(self, kind, refs, **kwargs):
        feature = dict(self.reading["geometry_features"][0], id="G_detail", kind=kind, operation="cut",
                       dimension_refs=refs, **kwargs)
        self.reading["geometry_features"].append(feature)
        self.plan["geometry_ids"].append(feature["id"])
        return feature

    def test_missing_geometry_and_omitted_feature_are_rejected(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                self.setUp()
                if missing:
                    self.reading.pop("geometry_features")
                else:
                    self.plan["geometry_ids"].remove("G_web")
                with self.assertRaises(ValueError):
                    self.check()

    def test_hole_cannot_add_material(self):
        self.feature("through_hole", {"diameter": "D3"})["operation"] = "add"
        with self.assertRaisesRegex(ValueError, "operasi"):
            self.check()

    def test_counterbore_diameters_and_depth_respect_parent(self):
        depth = self.dimension("boreDepth", 10)
        feature = self.feature("counterbore", {"diameter": "D3", "outer_diameter": "D1", "depth": depth}, parent="G_hub")
        self.assertEqual(self.check()["status"], "awaiting_review")
        feature["dimension_refs"]["outer_diameter"] = "D3"
        with self.assertRaisesRegex(ValueError, "recess"):
            self.check()
        feature["dimension_refs"]["outer_diameter"] = "D1"
        feature["dimension_refs"]["depth"] = "D2"
        with self.assertRaisesRegex(ValueError, "kedalaman"):
            self.check()

    def test_bore_must_fit_inside_hub(self):
        self.feature("through_hole", {"diameter": "D1"}, parent="G_hub")
        with self.assertRaisesRegex(ValueError, "solid induk"):
            self.check()

    def test_keyway_requires_width_and_depth(self):
        feature = self.feature("keyway", {"width": "D8"})
        with self.assertRaisesRegex(ValueError, "belum lengkap"):
            self.check()
        feature["dimension_refs"]["depth"] = self.dimension("keyDepth", 8)
        self.assertEqual(self.check()["status"], "awaiting_review")

    def test_shape_evidence_must_survive_translation_to_cad_plan(self):
        self.plan["dimension_bindings"].pop("webDepthMm")
        with self.assertRaisesRegex(ValueError, "terikat"):
            self.check()
        self.plan["dimension_bindings"]["webDepthMm"] = "D8"
        self.plan["key_dimensions"]["webDepthMm"] = 85
        with self.assertRaisesRegex(ValueError, "Parameter CAD"):
            self.check()

    def test_numeric_strings_and_source_ids_are_not_cad_dimensions(self):
        for value in ("85", "D7", {"value": 85}, True, float("nan")):
            with self.subTest(value=value):
                self.plan["key_dimensions"]["depthMm"] = value
                with self.assertRaises(ValueError):
                    self.check()

    def test_dimension_kind_and_parameter_units_must_match(self):
        angle = self.dimension("angle", 45, "angle", "45°")
        self.plan["dimension_bindings"]["angleMm"] = angle
        self.plan["key_dimensions"]["angleMm"] = 45
        with self.assertRaisesRegex(ValueError, "Satuan"):
            self.check()

    def test_parent_cycle_and_other_component_are_rejected(self):
        self.reading["geometry_features"][0]["parent"] = "G_hub"
        self.reading["geometry_features"][1]["parent"] = "G_outline"
        with self.assertRaisesRegex(ValueError, "bersiklus"):
            self.check()
        self.reading["geometry_features"][0]["parent"] = None
        self.reading["dimensions"][7]["component"] = "OtherPart"
        with self.assertRaisesRegex(ValueError, "komponen yang sama"):
            self.check()

    def test_repeated_holes_require_count_and_pattern_position(self):
        count = self.dimension("holeCount", 4, "count", "4x Ø80")
        feature = self.feature("through_hole", {"diameter": "D3", "count": count}, quantity=4)
        with self.assertRaisesRegex(ValueError, "posisi/pola"):
            self.check()
        feature["dimension_refs"]["spacing"] = "D2"
        self.assertEqual(self.check()["status"], "awaiting_review")
        feature["quantity"] = 3
        with self.assertRaisesRegex(ValueError, "quantity"):
            self.check()

    def test_angle_and_count_cannot_be_used_as_mm(self):
        angle = self.dimension("sinkAngle", 90, "angle", "90°")
        feature = self.feature("countersink", {"diameter": "D3", "outer_diameter": "D1", "angle": angle})
        self.assertEqual(self.check()["status"], "awaiting_review")
        feature["dimension_refs"]["depth"] = angle
        with self.assertRaisesRegex(ValueError, "Sudut/jumlah"):
            self.check()

    def test_degree_is_not_scaled_when_source_is_inch(self):
        self.reading.update(source_units="inch", critical_unknowns=["Remaining dimensions?"])
        self.dimension("angle", 45, "angle", "2 x 45°")
        self.reading["dimensions"] = self.reading["dimensions"][-1:]
        self.assertEqual(self.check()["status"], "needs_clarification")

    def test_count_or_angle_cannot_prove_bounding_box(self):
        count = self.dimension("count", 120, "count")
        self.reading["blueprint"]["component_dimensions_mm"][0]["dimension_ids"]["length"] = count
        with self.assertRaisesRegex(ValueError, "Envelope"):
            self.check()

    def test_stepped_shaft_segment_lengths_must_sum_to_total(self):
        first = self.dimension("shoulderLength", 40)
        second = self.dimension("endLength", 45)
        feature = self.feature("stepped_shaft", {"length": "D7"})
        feature.update(operation="add", axial_segments=[{"diameter": "D1", "length": first}, {"diameter": "D3", "length": second}])
        self.assertEqual(self.check()["status"], "awaiting_review")
        feature["axial_segments"][1]["length"] = first
        with self.assertRaisesRegex(ValueError, "panjang total"):
            self.check()

    def test_thread_size_pitch_and_length_match_geometry(self):
        diameter = self.dimension("threadDiameter", 30, "diameter", "M30x2")
        pitch = self.dimension("threadPitch", 2, "thread_pitch", "M30x2")
        length = self.dimension("threadLength", 35)
        self.feature("thread", {"diameter": diameter, "pitch": pitch, "length": length})
        self.plan["thread"] = {"size": "M30x2", "depthMm": 35}
        self.assertEqual(self.check()["status"], "awaiting_review")
        self.plan["thread"]["size"] = "M30x1"
        with self.assertRaisesRegex(ValueError, "pitch"):
            self.check()

    def test_external_thread_nominal_diameter_may_equal_parent_stock(self):
        pitch = self.dimension("externalPitch", 2, "thread_pitch", "M120x2")
        self.feature("thread", {"diameter": "D1", "pitch": pitch, "length": "D8"}, parent="G_hub")
        self.plan["thread"] = {"size": "M120x2", "depthMm": 25}
        self.assertEqual(self.check()["status"], "awaiting_review")

    def test_derived_size_is_covered_when_plan_contains_all_verified_inputs(self):
        self.plan["key_dimensions"].pop("heightMm")
        self.plan["dimension_bindings"].pop("heightMm")
        # D6 = D1/2 + D2 + D3/2; all those inputs remain in the plan.
        self.assertEqual(self.check()["status"], "awaiting_review")
        self.plan["key_dimensions"].pop("spacingMm")
        self.plan["dimension_bindings"].pop("spacingMm")
        with self.assertRaisesRegex(ValueError, "hilang"):
            self.check()


class DrawingDetailRegionTests(unittest.TestCase):
    def part(self, size, color="white", lines=True):
        image = Image.new("RGB", size, color)
        if lines:
            draw = ImageDraw.Draw(image)
            for position in range(100, size[1], 90):
                draw.line((80, position, size[0] - 80, position), fill="black", width=5)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return image_part(output.getvalue())

    def test_only_largest_dense_page_gets_four_original_resolution_crops(self):
        first = self.part((1200, 1600))
        second = self.part((1400, 1800))
        original = second.inline_data.data
        regions = drawing_detail_regions([first, second])
        self.assertEqual(len(regions), 4)
        self.assertTrue(all(region["source_image"] == 2 for region in regions))
        for region in regions:
            box = region["box"]
            self.assertEqual(Image.open(io.BytesIO(region["data"])).size, (box[2] - box[0], box[3] - box[1]))
        self.assertEqual(second.inline_data.data, original)

    def test_small_blurred_page_blank_page_color_photo_and_invalid_data_are_skipped(self):
        for part in (self.part((351, 396)), self.part((1200, 1600), lines=False),
                     self.part((1200, 1600), color="red"), image_part(b"invalid image")):
            with self.subTest(part=len(part.inline_data.data)):
                self.assertEqual(drawing_detail_regions([part]), [])

    def test_compact_multi_view_drawing_gets_original_pixel_detail_crops(self):
        regions = drawing_detail_regions([self.part((494, 357))])
        self.assertEqual(len(regions), 2)
        for region in regions:
            box = region["box"]
            self.assertEqual(Image.open(io.BytesIO(region["data"])).size, (box[2] - box[0], box[3] - box[1]))


if __name__ == "__main__":
    unittest.main()
