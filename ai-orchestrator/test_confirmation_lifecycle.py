import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import orchestrator as agent
from clarification_answers import answers_context, pending_questions, clarification_complete, answer_signature
from test_technical_drawing import crank_report, image_part
from test_orchestrator_optimizations import FakeClient, FakeSession, function_call, response_with_calls
from technical_drawing import validate_reading
from drawing_geometry import cumulative_axial_segments, short_thread_stock, revolve_axis_from_frame, axial_circle_cut_issue


def finalized_report():
    report = crank_report()
    report['answer_applications'] = [{'answer_index': 0, 'dimension_ids': ['D7'], 'geometry_ids': ['G_hub'],
                                      'resolution': 'Tebal hub 85 mm diterapkan pada ekstrusi hub.'}]
    return report


class ClarificationLifecycleTests(unittest.TestCase):
    def test_axial_bore_uses_actual_revolve_axis_instead_of_plane_names(self):
        frame={'xAxis':[1,0,0],'yAxis':[0,1,0],'normal':[0,0,1]}
        axis=revolve_axis_from_frame([{'kind':'centerline','from':[0,0],'to':[0,40]}],frame)
        self.assertEqual(axis,[0,1,0])
        reading={'dimensions':[{'id':'d','value_mm':20}], 'geometry_features':[
            {'component':'Part','kind':'stepped_shaft','axis':'z'},
            {'component':'Part','kind':'blind_hole','axis':'z','dimension_refs':{'diameter':'d'}}]}
        circle=[{'kind':'circle','center':[0,0],'diameterMm':20}]
        self.assertIn('sumbu revolve aktual',axial_circle_cut_issue(circle,frame,axis,reading,'Part'))
        self.assertIsNone(axial_circle_cut_issue(circle,{'normal':[0,-1,0]},axis,reading,'Part'))
        reading['geometry_features'][1]['axis']='x'
        self.assertIsNone(axial_circle_cut_issue(circle,frame,axis,reading,'Part'))

    def test_revolve_profile_cannot_shorten_confirmed_thread_stock(self):
        reading={'dimensions':[{'id':'diam','value_mm':30},{'id':'len','value_mm':20}],
                 'geometry_features':[{'id':'thread','parent':'shaft','kind':'thread','operation':'cut','component':'Part','dimension_refs':{'diameter':'diam','length':'len'}},
                     {'id':'shaft','kind':'stepped_shaft','axial_segments':[{'diameter':'diam','length':'len'}]}]}
        axis={'kind':'centerline','from':[0,0],'to':[0,40]}
        wrong={'kind':'polyline','closed':True,'points':[[0,0],[30,0],[30,20],[12.5,20],[12.5,32],[15,32],[15,40],[0,40]]}
        correct={'kind':'polyline','closed':True,'points':[[0,0],[30,0],[30,8],[12.5,8],[12.5,20],[15,20],[15,40],[0,40]]}
        self.assertIn('hanya 8 mm',short_thread_stock([axis,wrong],reading,'Part'))
        self.assertIsNone(short_thread_stock([axis,correct],reading,'Part'))
        self.assertIsNone(short_thread_stock([axis,wrong],reading,'OtherPart'))
        axis['from'],axis['to']=axis['to'],axis['from']
        self.assertIn('hanya 8 mm',short_thread_stock([axis,wrong],reading,'Part'))

    def test_segment_lengths_are_compiled_to_cumulative_coordinates(self):
        reading={'dimensions':[{'id':ident,'value_mm':value} for ident,value in [('L1',8),('L2',12),('L3',20),('D1',60),('D2',25),('D3',30)]],
            'geometry_features':[{'id':'shaft','component':'Part','axis':'z','kind':'stepped_shaft',
                'axial_segments':[{'length':'L1','diameter':'D1'},{'length':'L2','diameter':'D2'},{'length':'L3','diameter':'D3'}]}]}
        segments=cumulative_axial_segments(reading)[0]['segments']
        self.assertEqual([(row['startMm'],row['endMm']) for row in segments],[(0,8),(8,20),(20,40)])
        self.assertEqual(segments[-1]['diameterMm'],30)

    def test_unreferenced_through_cut_note_is_not_a_missing_numeric_dimension(self):
        report = crank_report()
        reading = report['drawing_reading']
        reading['dimensions'].append(dict(reading['dimensions'][0], id='D_note', kind='length',
            source_text='Through local material; no blind depth needed', value_mm=None))
        result = validate_reading(reading,report['components'])
        self.assertEqual(result['status'],'awaiting_review')
        self.assertEqual(result['non_numeric_notes'][0]['id'],'D_note')
        reading['geometry_features'][1]['dimension_refs']['length']='D_note'
        with self.assertRaises(ValueError): validate_reading(reading,report['components'])

    def test_explicit_empty_pending_list_does_not_resurrect_old_questions(self):
        chat = {'design_answers': [{'question': 'Tebal hub?', 'answer': '85 mm'}], 'pending_design_questions': [],
                'component_analysis': {'drawing_reading': {'status': 'needs_clarification', 'critical_unknowns': ['Tebal hub?']}}}
        self.assertEqual(pending_questions(chat), [])
        self.assertTrue(clarification_complete(chat))

    def test_partial_answers_are_not_treated_as_confirmation_of_everything(self):
        chat = {'design_answers': [{'question': 'Tebal hub?', 'answer': '85 mm'}],
                'design_clarification': {'questions': [{'question': 'Tebal hub?'}, {'question': 'Diameter?'}]}}
        self.assertFalse(clarification_complete(chat))

    def test_legacy_closed_card_is_not_reopened_by_a_rephrased_cached_report(self):
        chat={'design_answers':[{'question':'Tebal hub?','answer':'85 mm'}], 'pending_design_questions':[],
              'component_analysis':{'drawing_reading':{'status':'needs_clarification','critical_unknowns':['Pastikan panjang hub sekali lagi.']}}}
        self.assertTrue(clarification_complete(chat))


class ConfirmedPlanningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model='offline', contents=contents, config=config), 'offline', 0
        self.enterContext(patch.object(agent, 'generate_with_tier_fallback', offline))
        self.answers = [{'question': 'Tebal hub?', 'answer': '85 mm'}]
        self.history = [agent.types.Content(role='user', parts=[image_part(), agent.types.Part.from_text(text=answers_context(self.answers))])]
        self.pending = crank_report()
        self.pending['drawing_reading'].update(status='needs_clarification', critical_unknowns=['Tebal hub?'], blueprint=None)

    async def test_answers_are_applied_once_without_a_second_ambiguity_review(self):
        client = FakeClient([response_with_calls(function_call('finalize_confirmed_design', finalized_report()))])
        events = [e async for e in agent.analyze_design_components(client=client, history=self.history, _confirmed_analysis=self.pending)]
        reading = events[-1]['data']['drawing_reading']
        self.assertEqual(reading['status'], 'verified')
        self.assertEqual(reading['verification_basis'], 'confirmed_answers_and_local_checks')
        self.assertEqual(reading['answer_receipt'], self.answers)
        self.assertEqual(reading['answer_signature'], answer_signature(self.answers))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][1].tools[0].function_declarations[0].name, 'finalize_confirmed_design')

    async def test_finalization_reuses_source_table_when_model_omits_old_rows(self):
        report = finalized_report()
        report['drawing_reading']['dimensions'] = []
        client = FakeClient([response_with_calls(function_call('finalize_confirmed_design', report))])
        events = [e async for e in agent.analyze_design_components(client=client, history=self.history, _confirmed_analysis=self.pending)]
        result = events[-1]['data']['drawing_reading']
        self.assertEqual({r['id'] for r in result['dimensions']},{r['id'] for r in self.pending['drawing_reading']['dimensions']})
        self.assertEqual(result['status'],'verified')

    async def test_finalization_cannot_replace_a_recorded_source_value(self):
        report = finalized_report()
        report['drawing_reading']['dimensions'][0].update(value_mm=60,source_text='Ø60')
        client = FakeClient([response_with_calls(function_call('finalize_confirmed_design', report)) for _ in range(2)])
        with self.assertRaisesRegex(RuntimeError,'terkunci'):
            _ = [e async for e in agent.analyze_design_components(client=client, history=self.history, _confirmed_analysis=self.pending)]

    async def test_single_part_filename_change_preserves_locked_source_dimensions(self):
        report = finalized_report()
        report = json.loads(json.dumps(report).replace('Crank', 'Crank_2'))
        # Only the new thickness row is returned; all source rows are retained
        # with the new filename, and their values still have to validate.
        report['drawing_reading']['dimensions'] = []
        client = FakeClient([response_with_calls(function_call('finalize_confirmed_design', report))])
        events = [e async for e in agent.analyze_design_components(client=client, history=self.history, _confirmed_analysis=self.pending)]
        reading = events[-1]['data']['drawing_reading']
        self.assertEqual(reading['status'], 'verified')
        self.assertEqual({row['component'] for row in reading['dimensions']}, {'Crank_2'})
        self.assertEqual(reading['dimensions'][0]['value_mm'], 120)

    async def test_paraphrased_question_is_repaired_internally_after_confirmation(self):
        repeat = finalized_report()
        repeat['drawing_reading']['critical_unknowns'] = ['Mohon pastikan kembali panjang aksial hub.']
        client = FakeClient([response_with_calls(function_call('finalize_confirmed_design', repeat)),
                             response_with_calls(function_call('finalize_confirmed_design', finalized_report()))])
        events = [e async for e in agent.analyze_design_components(client=client, history=self.history, _confirmed_analysis=self.pending)]
        self.assertEqual(events[-1]['data']['drawing_reading']['status'], 'verified')
        self.assertFalse(any(e['event']=='clarification' for e in events))
        self.assertEqual(len(client.calls), 2)

    async def test_missing_or_unbound_answer_receipts_do_not_unlock_modeling(self):
        for applications in ([], [{'answer_index': 0, 'dimension_ids': ['DOES_NOT_EXIST'], 'geometry_ids': [], 'resolution': 'Applied'}]):
            with self.subTest(applications=applications):
                report = finalized_report()
                report['answer_applications'] = applications
                client = FakeClient([response_with_calls(function_call('finalize_confirmed_design', report)) for _ in range(2)])
                with self.assertRaises(RuntimeError):
                    _ = [e async for e in agent.analyze_design_components(client=client, history=self.history, _confirmed_analysis=self.pending)]

    async def test_closed_clarification_cannot_be_reopened_by_the_modeling_agent(self):
        client = FakeClient([response_with_calls(function_call('ask_user_clarification', {'intro':'Pastikan lagi', 'questions':[
            {'id':'again','question':'Mohon pastikan lagi panjang hub','options':[{'label':'85 mm','value':'85 mm'}]}]})),
            SimpleNamespace(candidates=[], function_calls=[], text='')])
        history = [agent.types.Content(role='user',parts=[agent.types.Part.from_text(text=answers_context(self.answers))])]
        events = [e async for e in agent.execute_cad_turn(client=client, session=FakeSession(), gemini_tools=[],
            history=history, clarification_resolved=True, max_iterations=2)]
        self.assertFalse(any(e['event']=='clarification' for e in events))
        receipts = [p.function_response.response for c in client.calls[1][2] for p in c.parts or [] if p.function_response]
        self.assertTrue(any(r.get('is_error') and 'sudah selesai' in r.get('error','') for r in receipts))

    async def test_recorded_answers_lead_to_cad_execution_instead_of_reanalysis(self):
        pending = copy.deepcopy(self.pending)
        pending['drawing_source'] = agent.source_fingerprint([self.history[0].parts[0]])
        pending['image_kind'] = 'technical_drawing'
        client = FakeClient([response_with_calls(function_call('finalize_confirmed_design', finalized_report())),
                             response_with_calls(function_call('doc_new', {'name':'Crank'}))])
        session = FakeSession()
        events = [e async for e in agent.execute_cad_turn(client=client, session=session, gemini_tools=[],
            history=self.history, component_analysis=pending, clarification_resolved=True,
            require_component_analysis=True, max_iterations=1)]
        self.assertTrue(any(name=='doc_new' for name,_ in session.calls))
        self.assertFalse(any(e['event']=='clarification' for e in events))
        self.assertEqual(client.calls[0][1].tools[0].function_declarations[0].name, 'finalize_confirmed_design')


if __name__ == '__main__': unittest.main()
