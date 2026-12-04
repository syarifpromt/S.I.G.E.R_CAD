import unittest

from technical_drawing import validate_reading
from test_technical_drawing import crank_report


class EqualSpacingTests(unittest.TestCase):
    def reading(self, count=3, text="3 HOLES, DIA 6, EQUI-SP"):
        reading = crank_report()["drawing_reading"]
        reading.update(critical_unknowns=["Other detail?"], blueprint=None)
        reading["dimensions"] = [
            {"id": "COUNT", "component": "Flange", "feature": "Hole count", "kind": "count", "source_view": "front",
             "source_text": text, "value_mm": None, "value_count": count, "basis": "explicit", "depends_on": [], "operation": "none"},
            {"id": "ANGLE", "component": "Flange", "feature": "Angular spacing", "kind": "angle", "source_view": "front",
             "source_text": "Full circle divided by equally spaced holes", "value_mm": None, "value_deg": 360/count,
             "basis": "derived", "depends_on": ["COUNT"], "operation": "equal_spacing"},
        ]
        return reading

    def test_equispaced_three_holes_prove_120_degree_step(self):
        reading = self.reading()
        self.assertEqual(validate_reading(reading, [{"name": "Flange", "quantity": 1}])["status"], "needs_clarification")
        reading["dimensions"][1]["value_deg"] = 60
        with self.assertRaisesRegex(ValueError, "rantai dimensi"):
            validate_reading(reading, [])

    def test_count_alone_does_not_prove_equal_spacing(self):
        reading = self.reading(text="3 HOLES DIA 6")
        with self.assertRaisesRegex(ValueError, "pembagian sama rata"):
            validate_reading(reading, [])

    def test_spacing_is_a_geometric_derivation_not_a_general_unit_mix(self):
        reading = self.reading()
        reading["dimensions"][1]["operation"] = "half"
        reading["dimensions"][1]["value_deg"] = 1.5
        with self.assertRaisesRegex(ValueError, "derajat, jumlah"):
            validate_reading(reading, [])

    def test_literal_note_on_angle_row_is_equivalent_to_note_on_count(self):
        reading = self.reading(text="3 HOLES DIA 6")
        reading["dimensions"][1].update(source_text="360/3", source_note="EQUI-SP")
        self.assertEqual(validate_reading(reading, [])["status"], "needs_clarification")

    def test_matching_hole_callout_can_supply_spacing_note(self):
        reading = self.reading(text="3 HOLES")
        reading["dimensions"].append(dict(reading["dimensions"][0], id="BORE", feature="Hole diameter", kind="diameter",
                                           value_mm=6, source_text="3 HOLES DIA 6 EQUI-SP"))
        reading["geometry_features"] = [{"component": "Flange", "source_views": ["front"],
                                          "dimension_refs": {"count": "COUNT", "diameter": "BORE"}}]
        self.assertEqual(validate_reading(reading, [])["status"], "needs_clarification")
        reading["dimensions"][-1]["source_text"] = "4 HOLES DIA 6 EQUI-SP"
        with self.assertRaises(ValueError):
            validate_reading(reading, [])

    def test_unrelated_pattern_with_same_hole_count_cannot_supply_note(self):
        reading = self.reading(text="3 HOLES")
        reading["dimensions"].append(dict(reading["dimensions"][0], id="OTHER", feature="Other holes", source_text="3 HOLES EQUI-SP"))
        with self.assertRaises(ValueError):
            validate_reading(reading, [])

    def test_other_component_or_view_cannot_supply_note(self):
        for key, value in (("component", "Other part"), ("source_view", "section X-X")):
            reading = self.reading(text="3 HOLES")
            reading["dimensions"][1].update(source_text="360/3", source_note="EQUI-SP")
            reading["dimensions"][1][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_reading(reading, [])

    def test_spacing_callout_typography_is_not_semantic_difference(self):
        for note in ("EQUI_SP", "EQUI–SP", "EQUI SP", "EQUl-SP", "EQUI.SP"):
            with self.subTest(note=note):
                self.assertEqual(validate_reading(self.reading(text="3 HOLES " + note), [])["status"], "needs_clarification")


if __name__ == "__main__":
    unittest.main()
