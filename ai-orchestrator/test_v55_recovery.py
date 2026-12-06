import copy
import unittest
from types import SimpleNamespace

from siger_v5.blueprint_reader import BlueprintNeedsClarification, validate_and_format_blueprint_ledger, validate_program_against_blueprint
from siger_v5.compiler import CompiledComponentPlan, CompiledFeatureUnit
from siger_v5.executor import ComponentExecutionReceipt, FailedUnitDiagnostic, V5RuntimeExecutor
from siger_v5.recovery import serialize_receipt
from siger_v5.cadtest_verifier import verify_component_execution


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.comp = CompiledComponentPlan(doc_name="Bracket", quantity=1, appearances=[],
            units=[CompiledFeatureUnit("base", "extrude", "Base", [], source_node={"id": "base"})],
            envelope_mm={"x": 72, "y": 85, "z": 35})
        self.snapshot = {"features": [{"name": "base"}], "geometry": {"volumeMm3": 100}}

    async def test_resume_preserves_completed_units_and_rejects_changed_document(self):
        executor = V5RuntimeExecutor(SimpleNamespace())
        rec = ComponentExecutionReceipt("Bracket", doc_handle="doc:Bracket", completed_node_ids=["base"],
                                        checkpoint_snapshot=self.snapshot)
        async def snapshot(_): return copy.deepcopy(self.snapshot)
        async def call(*_): return {}
        async def sync(*_): return []
        executor.snapshot_document, executor.recovery_call, executor._sync_body_symbols = snapshot, call, sync
        raw = serialize_receipt(self.comp, rec)
        restored = await executor.resume_receipt(self.comp, raw)
        self.assertEqual(restored.completed_node_ids, ["base"])
        raw["snapshot"]["geometry"]["volumeMm3"] = 200
        self.assertIsNone(await executor.resume_receipt(self.comp, raw))

    async def test_cleanup_only_deletes_partial_features(self):
        executor = V5RuntimeExecutor(SimpleNamespace())
        state = copy.deepcopy(self.snapshot)
        state["features"].append({"name": "partial"})
        deleted = []
        async def snapshot(_): return copy.deepcopy(state)
        async def call(tool, args):
            if tool == "feature_delete":
                deleted.extend(args["features"])
                state["features"] = [r for r in state["features"] if r["name"] not in deleted]
            return {}
        executor.snapshot_document, executor.recovery_call = snapshot, call
        rec = ComponentExecutionReceipt("Bracket", doc_handle="doc:Bracket", unit_baseline=self.snapshot,
            failed_unit=FailedUnitDiagnostic("lug", 1, "feature_extrude", "failed"))
        self.assertTrue(await executor.rollback_failed_unit(rec))
        self.assertEqual(deleted, ["partial"])

    def test_axis_swap_missing_telemetry_and_unfinished_nodes_fail(self):
        rec = ComponentExecutionReceipt("Bracket", completed_node_ids=["base"], model_info={
            "box": {"size": [85, 72, 35]}, "volumeMm3": 100, "bodies": 1})
        self.assertFalse(verify_component_execution(self.comp, rec, strict_envelope=True).passed)
        rec.model_info = {}
        self.assertFalse(verify_component_execution(self.comp, rec, strict_envelope=True).passed)

    def test_ambiguous_dimension_requests_specific_answer(self):
        with self.assertRaises(BlueprintNeedsClarification) as caught:
            validate_and_format_blueprint_ledger({"units": "mm", "unresolved_dimensions": ["Berapa tinggi pusat lubang?"]})
        self.assertIn("pusat lubang", caught.exception.questions[0])

    def test_source_dimension_cannot_be_changed_by_patch(self):
        ledger = {"features_coordinate_table": [{"name": "lug", "recommended_op": "upright_tab_or_web",
                    "locked_params": {"hole_center_v_mm": 70}}]}
        program = {"components": [{"features": [{"id": "lug", "op": "upright_tab_or_web",
                    "params": {"hole_center_v_mm": 55}}]}]}
        with self.assertRaisesRegex(ValueError, "terkunci"):
            validate_program_against_blueprint(program, ledger)

    def test_ambiguous_dimension_preserves_ai_recommendation(self):
        raw = {"unresolved_dimensions": ["Berapa tebal kuping?"], "clarification_suggestions": [
            {"question": "Berapa tebal kuping?", "recommended_answer": "13 mm", "reason": "Callout 13 pada tampak samping."}]}
        with self.assertRaises(BlueprintNeedsClarification) as caught:
            validate_and_format_blueprint_ledger(raw)
        self.assertEqual(caught.exception.suggestions[0]["recommended_answer"], "13 mm")

    def test_clarification_ids_are_stable_and_known_dimensions_are_filtered(self):
        from siger_v5.blueprint_reader import clarification_rows
        suggestion = {"question": "Berapa tebal kuping?", "feature": "lug", "parameter": "thickness_mm",
                      "critical": True, "resolution": "unresolved", "recommended_answer": "13 mm"}
        first = clarification_rows(BlueprintNeedsClarification([suggestion["question"]], [suggestion]))
        changed = dict(suggestion, question="Tebal kuping berapa?")
        second = clarification_rows(BlueprintNeedsClarification([changed["question"]], [changed]))
        self.assertEqual(first[0]["id"], second[0]["id"])
        for resolution in ["printed", "derived", "confirmed"]:
            known = dict(suggestion, resolution=resolution)
            self.assertEqual(clarification_rows(BlueprintNeedsClarification([known["question"]], [known])), [])
        self.assertEqual(clarification_rows(BlueprintNeedsClarification([suggestion["question"]], [dict(suggestion, critical=False)])), [])

    def test_printed_dimension_does_not_trigger_question(self):
        raw = {"unresolved_dimensions": ["Berapa tebal?"], "clarification_suggestions": [{
            "question": "Berapa tebal?", "feature": "lug", "parameter": "thickness_mm"}],
            "dimension_evidence": [{"feature": "lug", "parameter": "thickness_mm", "status": "printed",
                                    "value": 13, "evidence": "Callout 13", "meaning": "Ketebalan kuping"}]}
        raw.update(x_total_mm=72, y_total_mm=85, z_total_mm=35)
        ledger, _ = validate_and_format_blueprint_ledger(raw)
        self.assertEqual(ledger["unresolved_dimensions"], [])

    def test_confirmed_answer_is_not_asked_again(self):
        with self.assertRaisesRegex(ValueError, "sudah dijawab"):
            validate_and_format_blueprint_ledger({"unresolved_dimensions": ["Berapa tebal?"]},
                                                 confirmed_questions=["Berapa tebal?"])
