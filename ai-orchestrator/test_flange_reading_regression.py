import copy
import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import orchestrator as agent
from clarification_answers import answers_context
from technical_drawing import complete_plan_bindings, normalize_reading_metadata, validate_reading, rejected_drawing_draft, apply_confirmed_through_holes
from test_orchestrator_optimizations import FakeClient, function_call, response_with_calls
from test_technical_drawing import image_part


def flange_report():
    return json.loads((Path(__file__).parent / 'tests/fixtures/flange_confirmed_reading.json').read_text(encoding='utf-8'))


class FlangeReadingTests(unittest.TestCase):
    def setUp(self):
        self.report = flange_report()
        self.reading = self.report['drawing_reading']

    def test_actual_rejection_one_pattern_object_does_not_override_three_holes(self):
        original = copy.deepcopy(self.reading)
        self.assertEqual(self.reading['geometry_features'][2]['quantity'], 1)
        result = validate_reading(complete_plan_bindings(self.reading), self.report['components'])
        self.assertEqual(result['geometry_features'][2]['quantity'], 3)
        self.assertEqual(result['status'], 'awaiting_review')
        self.assertEqual(result['dimensions'], original['dimensions'])
        self.assertEqual(result['blueprint'], original['blueprint'])
        self.assertEqual(self.reading, original)

    def test_identity_reference_to_confirmed_thread_length_is_valid_arithmetic(self):
        row = self.reading['dimensions'][17]
        self.assertEqual(row['id'], 'D18')
        row.update(basis='derived', depends_on=['D17'], operation='none')
        result = validate_reading(complete_plan_bindings(self.reading), self.report['components'])
        self.assertEqual(result['dimensions'][17]['value_mm'], 20)
        self.assertEqual(result['dimensions'][17]['operation'], 'sum')

    def test_wrong_identity_value_and_wrong_arithmetic_are_still_rejected(self):
        row = self.reading['dimensions'][17]
        for operation, refs, value in [('none', ['D17'], 21), ('difference', ['D11','D12'], 20)]:
            with self.subTest(operation=operation):
                row.update(basis='derived', depends_on=refs, operation=operation, value_mm=value)
                with self.assertRaisesRegex(ValueError, 'rantai dimensi'):
                    validate_reading(self.reading, self.report['components'])

    def test_a_real_quantity_disagreement_is_not_silently_replaced(self):
        self.reading['geometry_features'][2]['quantity'] = 4
        with self.assertRaisesRegex(ValueError, 'quantity berbeda'):
            validate_reading(self.reading, self.report['components'])

    def test_distinct_baseline_dimensions_in_one_view_can_share_a_generic_label(self):
        rows = self.reading['dimensions']
        rows[11]['feature'] = rows[12]['feature'] = 'Jarak aksial ke batas segmen'
        self.assertEqual(validate_reading(complete_plan_bindings(self.reading), self.report['components'])['status'], 'awaiting_review')

    def test_unproven_count_and_foreign_component_cannot_normalize_a_pattern(self):
        count = self.reading['dimensions'][3]
        for key, value in [('value_count', 4), ('component', 'OtherPart')]:
            with self.subTest(key=key):
                changed = copy.deepcopy(self.reading)
                changed['dimensions'][3][key] = value
                self.assertEqual(normalize_reading_metadata(changed)['geometry_features'][2]['quantity'], 1)
                with self.assertRaises(ValueError):
                    validate_reading(changed, self.report['components'])

    def test_pattern_child_inherits_proven_count_and_positions(self):
        pattern, hole = self.reading['geometry_features'][2:4]
        hole.update(parent=pattern['id'], quantity=3)
        self.reading['blueprint']['feature_sequence'][2]['geometry_ids'] = ['G3', 'G4']
        result = validate_reading(complete_plan_bindings(self.reading), self.report['components'])
        refs = result['geometry_features'][3]['dimension_refs']
        self.assertEqual(refs['count'], 'D4')
        self.assertEqual(refs['pcd'], 'D2')
        hole['quantity'] = 4
        with self.assertRaises(ValueError):
            validate_reading(complete_plan_bindings(self.reading), self.report['components'])

    def test_cached_rejection_is_only_a_draft_for_the_same_image(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rejection.json'
            path.write_text(json.dumps({'source': 'original-image', 'report': self.report}), encoding='utf-8')
            self.assertIsNone(rejected_drawing_draft('different-image', path))
            draft = rejected_drawing_draft('original-image', path)
            self.assertEqual(draft['drawing_reading']['status'], 'awaiting_review')
            self.reading['dimensions'][0]['value_mm'] = 900
            path.write_text(json.dumps({'source': 'original-image', 'report': self.report}), encoding='utf-8')
            self.assertIsNone(rejected_drawing_draft('original-image', path))

    def test_actual_repeated_bore_question_is_resolved_only_when_the_decision_is_applied(self):
        issue = 'Apakah rongga aksial Ø20 berlanjut menembus flange, atau berhenti pada bidang dalam flange seperti yang tampak pada potongan X–X?'
        review = {'match': False, 'critical_issues': [issue]}
        answers = [{'question': 'Lubang aksial Ø20 tembus atau buntu?', 'answer': 'Jadikan lubang Ø20 tembus sepanjang komponen.'}]
        resolved = apply_confirmed_through_holes(review, self.reading, answers)
        self.assertTrue(resolved['match'])
        self.assertEqual(resolved['critical_issues'], [])
        self.assertEqual(review['critical_issues'], [issue])
        self.assertFalse(apply_confirmed_through_holes(review, self.reading, [])['match'])
        self.reading['geometry_features'][1]['kind'] = 'blind_hole'
        self.assertFalse(apply_confirmed_through_holes(review, self.reading, answers)['match'])

    def test_user_decision_does_not_suppress_other_geometry_errors_or_an_unconfirmed_hole(self):
        answers = [{'answer': 'Lubang Ø20 tembus sepanjang komponen.'}]
        for issue in ['Rencana membuat lubang Ø20 buntu; tidak sesuai keputusan tembus pengguna.',
                      'Apakah lubang Ø6 tembus atau buntu?', 'Kontur luar Ø75 hilang pada profil.']:
            with self.subTest(issue=issue):
                self.assertFalse(apply_confirmed_through_holes({'match': False,'critical_issues':[issue]}, self.reading, answers)['match'])


class FlangeReadingFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_review_cannot_ask_again_for_a_through_bore_already_applied(self):
        client = FakeClient([response_with_calls(function_call('review_technical_drawing',
            {'match': False, 'critical_issues': ['Apakah rongga aksial Ø20 berlanjut menembus flange atau berhenti pada bidang dalam flange?'], 'clarification_suggestions': []}))])
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model='offline', contents=contents, config=config), 'offline', 0
        answers = [{'question': 'Lubang Ø20 tembus?', 'answer': 'Jadikan lubang Ø20 tembus sepanjang komponen.'}]
        history = [agent.types.Content(role='user', parts=[image_part(), agent.types.Part.from_text(text=answers_context(answers))])]
        with patch.object(agent, 'generate_with_tier_fallback', offline):
            events = [e async for e in agent.analyze_design_components(client=client, history=history, _draft_report=flange_report())]
        self.assertEqual(next(e['data'] for e in events if e['event']=='component_analysis')['drawing_reading']['status'], 'verified')
        self.assertEqual(len(client.calls), 1)

    async def test_geometry_repair_cannot_replace_a_valid_source_dimension(self):
        report = flange_report()
        client = FakeClient([
            response_with_calls(function_call('analyze_model_components', report)),
            response_with_calls(function_call('review_technical_drawing', {'match': False, 'critical_issues': ['Perbaiki kontur recess.']})),
            response_with_calls(function_call('repair_technical_drawing_plan', {'additional_dimensions': [report['drawing_reading']['dimensions'][0]],
                **{key: report['drawing_reading'][key] for key in ('geometry_features','blueprint','critical_unknowns')}})),
        ])
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model='offline', contents=contents, config=config), 'offline', 0
        with patch.object(agent, 'generate_with_tier_fallback', offline), self.assertRaisesRegex(RuntimeError, 'menimpa ID'):
            _ = [e async for e in agent.analyze_design_components(client=client,
                history=[agent.types.Content(role='user', parts=[image_part()])])]

    async def test_reusing_a_locally_valid_draft_still_requires_image_review(self):
        client = FakeClient([response_with_calls(function_call('review_technical_drawing',
            {'match': True, 'critical_issues': [], 'clarification_suggestions': []}))])
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model='offline', contents=contents, config=config), 'offline', 0
        with patch.object(agent, 'generate_with_tier_fallback', offline):
            events = [e async for e in agent.analyze_design_components(client=client,
                history=[agent.types.Content(role='user', parts=[image_part()])], _draft_report=flange_report())]
        self.assertEqual(next(e['data'] for e in events if e['event']=='component_analysis')['drawing_reading']['status'], 'verified')
        self.assertEqual(len(client.calls), 1)
        self.assertTrue(any(part.inline_data for content in client.calls[0][2] for part in content.parts or []))

    async def test_failed_user_report_reaches_independent_review_without_rereading(self):
        client = FakeClient([
            response_with_calls(function_call('analyze_model_components', flange_report())),
            response_with_calls(function_call('review_technical_drawing', {'match': True, 'critical_issues': [], 'clarification_suggestions': []})),
        ])
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model='offline', contents=contents, config=config), 'offline', 0
        with patch.object(agent, 'generate_with_tier_fallback', offline):
            events = [e async for e in agent.analyze_design_components(client=client,
                history=[agent.types.Content(role='user', parts=[image_part(), agent.types.Part.from_text(text='Buat sesuai gambar dan jawaban terkonfirmasi')])])]
        result = next(e['data'] for e in events if e['event'] == 'component_analysis')
        self.assertEqual(result['drawing_reading']['status'], 'verified')
        self.assertEqual(len(client.calls), 2, 'one reading plus independent review; no full rereading for redundant pattern quantity')
        self.assertFalse(any(e['event'] == 'tool_start' for e in events))


if __name__ == '__main__':
    unittest.main()
