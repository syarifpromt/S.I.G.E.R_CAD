import unittest

from arg_normalizer import _clean_strict_mcp_args
from drawing_checks import DrawingThreadChecks, DrawingDimensionChecks


class DrawingDimensionCheckTests(unittest.TestCase):
    def test_each_part_requires_its_own_dimensions_before_modelling(self):
        checks = DrawingDimensionChecks()
        self.assertIsNotNone(checks.register(None, required_count=4))
        self.assertFalse(checks.expected)

    def test_thin_hub_cannot_pass_declared_section_depth(self):
        checks = DrawingDimensionChecks()
        self.assertIsNone(checks.register([{"component": "Crank", "length": 120, "width": 250, "height": 85}]))
        self.assertIn("tidak sesuai", checks.check("Crank.SLDPRT", [120, 250, 25]))
        self.assertTrue(checks.issues())
        self.assertIsNone(checks.check("Crank.SLDPRT", [85, 250, 120]))
        self.assertFalse(checks.issues())

    def test_another_part_or_assembly_box_cannot_verify_crank(self):
        checks = DrawingDimensionChecks()
        checks.register([{"component": "Crank", "length": 120, "width": 250, "height": 85}])
        self.assertIsNotNone(checks.check("Crank_Assembly", [120, 250, 85]))
        self.assertTrue(checks.issues())

    def test_changes_and_invalid_or_missing_native_boxes_require_recheck(self):
        checks = DrawingDimensionChecks()
        checks.register([{"component": "Crank", "length": 120, "width": 250, "height": 85}])
        checks.check("Crank", [120, 250, 85])
        checks.invalidate("Crank.SLDPRT")
        self.assertTrue(checks.issues())
        for box in (None, [0, 120, 250], [float("nan"), 120, 250]):
            self.assertIsNotNone(checks.check("Crank", box))

    def test_invalid_or_duplicate_specifications_are_rejected(self):
        for rows in ([{"component": "Crank", "length": 120, "width": 250, "height": True}],
                     [{"component": "Crank", "length": 120, "width": 250, "height": 85}] * 2):
            self.assertIsNotNone(DrawingDimensionChecks().register(rows))


class DrawingThreadCheckTests(unittest.TestCase):
    def checks(self, count=1):
        checks = DrawingThreadChecks()
        checks.register([{"feature": "Ulir pin", "component": "Pin", "thread": {"size": "M30 × 2", "depthMm": 24}}] * count,
                        "Assembly", assembly=True)
        return checks

    def test_cylinder_feature_names_and_cosmetic_annotations_do_not_satisfy_physical_thread(self):
        checks = self.checks()
        checks.record("feature_extrude", {"name": "Threaded_End_M30"}, {"doc": "Pin"})
        checks.record("feature_thread_cosmetic", {"size": "M30x2", "depthMm": 24}, {"doc": "Pin"})
        self.assertEqual(len(checks.issues()), 1)

    def test_wrong_pitch_length_and_document_are_rejected(self):
        for args, doc in (({"size": "M30x3.5", "depthMm": 24}, "Pin"),
                          ({"size": "M30x2", "depthMm": 88}, "Pin"),
                          ({"size": "M30x2", "depthMm": 24}, "Nut")):
            with self.subTest(args=args, doc=doc):
                checks = self.checks()
                checks.record("feature_thread", args, {"doc": doc})
                self.assertTrue(checks.issues())

    def test_verified_receipt_persists_and_is_invalidated_after_deletion(self):
        checks = self.checks()
        checks.record("feature_thread", {"size": "m30x2.0", "depthMm": 24}, {"doc": "Pin.SLDPRT"})
        self.assertFalse(checks.issues())
        restored = self.checks()
        restored.receipts = checks.receipts
        self.assertFalse(restored.issues())
        restored.invalidate("Pin")
        self.assertTrue(restored.issues())

    def test_decimal_in_document_name_is_preserved_when_matching_file_title(self):
        checks = DrawingThreadChecks()
        checks.register([{"feature": "Ulir pin", "thread": {"size": "M6x1", "depthMm": 10}}], "Pin_M6x1.0")
        checks.record("feature_thread", {"size": "M6x1", "depthMm": 10}, {"doc": "Pin_M6x1.0.SLDPRT"})
        self.assertFalse(checks.issues())

    def test_one_thread_cannot_cover_two_declared_threads(self):
        checks = self.checks(count=2)
        checks.record("feature_thread", {"size": "M30x2", "depthMm": 24}, {"doc": "Pin"})
        self.assertEqual(len(checks.issues()), 1)

    def test_unspecified_pitch_or_length_requires_clarification(self):
        checks = DrawingThreadChecks()
        checks.register([{"feature": "Ulir M30", "key_dimensions": {}}], "Pin")
        self.assertIn("Spesifikasi ulir belum lengkap", checks.issues()[0])

    def test_asm_insert_omits_only_semantically_redundant_rotation(self):
        for axis in (None, [0, 0, 1]):
            self.assertEqual(_clean_strict_mcp_args({"rotation": {"axis": axis, "angleDeg": 0, "pointMm": [0, 0, 0]}}, tool_name="asm_insert"), {})
        rotation = {"axis": [0, 0, 1], "angleDeg": 90, "pointMm": [5, 0, 0]}
        self.assertEqual(_clean_strict_mcp_args({"rotation": rotation}, tool_name="asm_insert")["rotation"], rotation)

    def test_drawing_multiplication_symbol_becomes_supported_thread_size(self):
        self.assertEqual(_clean_strict_mcp_args({"size": "M30 × 2"}, tool_name="feature_thread")["size"], "M30 x 2")


if __name__ == "__main__":
    unittest.main()
