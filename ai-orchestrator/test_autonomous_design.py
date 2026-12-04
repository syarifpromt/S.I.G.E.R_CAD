import unittest
import copy
import json
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

import orchestrator as agent
from completion_feedback import build_completion_feedback
from test_orchestrator_optimizations import FakeClient, FakeSession, function_call, response_with_calls
from test_technical_drawing import image_part
from test_spatial_plan import bracket_plan


class AutonomousTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def offline(*, client, contents, config, **kwargs):
            return await client.aio.models.generate_content(model='offline', contents=contents, config=config), 'offline', 0
        self.enterContext(patch.object(agent, 'generate_with_tier_fallback', offline))

    async def test_ambiguous_image_and_text_proceed_to_cad_without_questions(self):
        for image, mode, parts in [(False, 'unified', [{'name':'Bracket','quantity':1}]),
                                    (True, 'assembly', [{'name':'Pin','quantity':1},{'name':'Body','quantity':1}])]:
            with self.subTest(image=image):
                report = {'summary':'Desain otomatis', 'components':parts, 'assembly_mode':mode,
                          'assumptions':['Tebal diasumsikan 8 mm.'], 'image_kind':'technical_drawing' if image else 'unknown'}
                blueprint = {
                    'part_name':'Test', 'units':'mm', 'views_detected':['front'],
                    'overall_dimensions_mm':{'length':10,'width':10,'height':10}, 'origin_strategy':'Origin',
                    'axis_ranges_mm':{'x':[-5,5],'y':[-5,5],'z':[-5,5]}, 'paired_layouts':[],
                    'assumptions':['Tebal diasumsikan 8 mm.'],
                    'component_dimensions_mm':[{'component':p['name'],'length':10,'width':10,'height':10} for p in parts],
                    'feature_sequence':[{'step':i+1,'feature':'Base','component':p['name'],'cad_name':'Base','axis':'y','key_dimensions':{'depthMm':10}} for i,p in enumerate(parts)]}
                if image:
                    report.update(blueprint=blueprint,view_mapping=[{'view':'front','plane':'xy','evidence':'Profil tegak pada isometrik'}],shape_checks=['Boss tegak'])
                client = FakeClient([response_with_calls(function_call('plan_autonomous_design', report)),
                                     response_with_calls(function_call('doc_new', {'name':parts[0]['name']}))])
                session = FakeSession()
                history = [agent.types.Content(role='user',parts=[agent.types.Part.from_text(text='Buat model, detail tentukan sendiri.')] + ([image_part()] if image else []))]
                old = {'components':[{'name':'Old','quantity':1}], 'drawing_reading':{'status':'needs_clarification','critical_unknowns':['Tebal?']}}
                events = [e async for e in agent.execute_cad_turn(client=client, session=session, gemini_tools=[],
                    history=history, component_analysis=old, require_component_analysis=True, autonomous_design=True, max_iterations=1)]
                self.assertFalse(any(e['event']=='clarification' for e in events))
                analysis = next(e['data'] for e in events if e['event']=='component_analysis')
                self.assertEqual(analysis['assembly_mode'], mode)
                self.assertTrue(analysis['autonomous'])
                self.assertNotIn('drawing_reading', analysis)
                self.assertTrue(any(name=='doc_new' for name,_ in session.calls))
                config = client.calls[-1][1]
                names = {d.name for tool in config.tools or [] for d in tool.function_declarations or []}
                self.assertNotIn('ask_user_clarification', names)
                self.assertNotIn('request_assembly_choice', names)

    async def test_stale_question_tool_cannot_interrupt_the_turn(self):
        for name in ['ask_user_clarification', 'request_assembly_choice']:
            client = FakeClient([response_with_calls(function_call(name, {'questions':[{'question':'Ukuran?'}]})),
                                 response_with_calls(function_call('doc_new', {'name':'AutoPart'}))])
            session = FakeSession()
            events = [e async for e in agent.execute_cad_turn(client=client,session=session,gemini_tools=[],
                history=[agent.types.Content(role='user',parts=[agent.types.Part.from_text(text='Buat bracket')])],
                autonomous_design=True,max_iterations=2)]
            self.assertFalse(any(e['event']=='clarification' for e in events))
            self.assertTrue(any(tool=='doc_new' for tool,_ in session.calls))

    async def test_multiview_plan_is_reviewed_from_original_projections_without_old_numeric_guesses(self):
        initial=bracket_plan()
        initial.update(summary='Bracket',assumptions=[],image_kind='technical_drawing')
        initial['blueprint']['overall_dimensions_mm']['height']=191
        checked=copy.deepcopy(initial)
        checked['blueprint']['overall_dimensions_mm']['height']=120
        client=FakeClient([response_with_calls(function_call('plan_autonomous_design',initial)),
                           response_with_calls(function_call('review_autonomous_geometry',checked))])
        events=[e async for e in agent.analyze_autonomous_design(client=client,history=[
            agent.types.Content(role='user',parts=[image_part()])])]
        result=events[-1]['data']
        self.assertTrue(result['spatial_reviewed'])
        self.assertEqual(result['blueprint']['overall_dimensions_mm']['height'],120)
        self.assertNotIn('191',str(client.calls[1][2]))
        self.assertFalse(any(e['event']=='clarification' for e in events))

    async def test_dense_sheet_reads_dimension_directions_before_planning_without_source_id_rounds(self):
        report=bracket_plan();report.update(summary='Bracket',assumptions=[],image_kind='technical_drawing')
        facts=['45 mm adalah tinggi total boss dari bawah pelat; 28 mm adalah jarak horizontal, bukan tinggi.']
        client=FakeClient([response_with_calls(function_call('read_drawing_geometry',{'observations':facts})),
                           response_with_calls(function_call('plan_autonomous_design',report))])
        with patch.object(agent,'drawing_detail_regions',return_value=[{'box':[0,0,10,10],'data':b'crop'}]*4):
            events=[e async for e in agent.analyze_autonomous_design(client=client,history=[
                agent.types.Content(role='user',parts=[image_part()])])]
        self.assertEqual(events[-1]['data']['source_observations'],facts)
        self.assertIn('45 mm adalah tinggi total boss',str(client.calls[1][2]))
        self.assertEqual(len(client.calls),2)
        self.assertFalse(any(e['event']=='clarification' for e in events))

    async def test_native_extrusion_is_not_called_with_wrong_plane_normal(self):
        plan=bracket_plan()
        plan['blueprint'].update(units='mm',views_detected=['top','front','side'],origin_strategy='Y vertical',assumptions=[])
        plan['blueprint']['paired_layouts']=[{'axis':'x','outside_mm':96,'clear_gap_mm':64,'feature_names':['Lug']}]
        plan=agent.validate_spatial_plan(plan)
        plan.update(autonomous=True,spatial_reviewed=True)
        class Frames(FakeSession):
            async def call_tool(self,name,arguments=None):
                response=await super().call_tool(name,arguments)
                if name=='sketch_start':
                    normal={'top':[0,1,0],'front':[0,0,1],'right':[1,0,0]}[arguments['on']['name']]
                    response.content=[SimpleNamespace(type='text',text=json.dumps({'doc':'Bracket83','sketch':'Sketch1','frame':{'normal':normal}}))]
                return response
        def calls(plane,name,depth):
            return [function_call('sketch_start',{'on':{'name':plane}}),function_call('sketch_finish',{}),
                    function_call('feature_extrude',{'name':name,'depthMm':depth})]
        for name,bad,good,wrong_depth,right_depth in [('Boss','front','top',45,45),('Lug','right','right',96,16)]:
            with self.subTest(feature=name):
                client=FakeClient([response_with_calls(function_call('doc_new',{'name':'Bracket83'}),*calls(bad,name,wrong_depth)),
                                   response_with_calls(*calls(good,name,right_depth))])
                session=Frames()
                events=[e async for e in agent.execute_cad_turn(client=client,session=session,gemini_tools=[],
                    history=[agent.types.Content(role='user',parts=[image_part()])],component_analysis=plan,
                    autonomous_design=True,max_iterations=2)]
                extrusions=[args for tool,args in session.calls if tool=='feature_extrude']
                self.assertEqual(len(extrusions),1)
                self.assertEqual(extrusions[0]['depthMm'],right_depth)
                self.assertFalse(any(e['event']=='clarification' for e in events))

    async def test_auto_vision_uses_base_route_and_high_effort_without_changing_explicit_model(self):
        create=AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='OK',tool_calls=[]))]))
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)),close=AsyncMock())
        resolver=AsyncMock(return_value='cx/gpt-6-luna')
        with patch.object(agent,'AsyncOpenAI',return_value=client),patch.object(agent,'_resolve_auto_vision_model',resolver):
            messages=[{'role':'user','content':[{'type':'image_url','image_url':{'url':'data:image/png;base64,dGVzdA=='}}]}]
            _,model,_=await agent.generate_openai_completion(messages,None,provider='ninerouter',api_keys=['offline-test'],
                model_id='auto',base_url='http://offline.test/v1',reasoning_effort='high')
            self.assertEqual(model,'cx/gpt-6-luna')
            self.assertEqual(create.call_args.kwargs['reasoning_effort'],'high')
            resolver.reset_mock()
            await agent.generate_openai_completion(messages,None,provider='ninerouter',api_keys=['offline-test'],
                model_id='chosen-model',base_url='http://offline.test/v1',reasoning_effort='high')
            resolver.assert_not_awaited()
            self.assertEqual(create.call_args.kwargs['model'],'chosen-model')

    def test_assumptions_are_reported_separately_from_successful_operations(self):
        events = [{'event':'component_analysis','data':{'assumptions':['Tebal 8 mm.']}},
                  {'event':'tool_start','data':{'tool':'feature_extrude','step':1}},
                  {'event':'tool_end','data':{'tool':'feature_extrude','step':1,'is_error':False}}]
        receipt = build_completion_feedback(events, {'status':'completed'})
        self.assertIn('Asumsi AI: Tebal 8 mm.', receipt['items'])
        self.assertIsNone(build_completion_feedback(events, {'status':'error'}))

    def test_final_blueprint_assumptions_replace_initial_guesses_without_double_labels(self):
        events = [{'event':'component_analysis','data':{'assumptions':['Tebal 8 mm.']}},
                  {'event':'blueprint_analysis','data':{'assumptions':['ASUMSI AI: Tebal 6 mm.']}},
                  {'event':'tool_start','data':{'tool':'feature_extrude','step':1}},
                  {'event':'tool_end','data':{'tool':'feature_extrude','step':1,'is_error':False}}]
        receipt = build_completion_feedback(events, {'status':'completed'})
        self.assertIn('Asumsi AI: Tebal 6 mm.', receipt['items'])
        self.assertNotIn('8 mm', str(receipt))

    async def test_resume_reuses_this_chats_autonomous_decision(self):
        client = FakeClient([response_with_calls(function_call('doc_new', {'name':'AutoPart'}))])
        session = FakeSession()
        analysis = {'components':[{'name':'AutoPart','quantity':1}], 'autonomous':True,
                    'assembly_mode':'unified','assumptions':['Tebal 8 mm.']}
        events = [e async for e in agent.execute_cad_turn(client=client,session=session,gemini_tools=[],
            history=[agent.types.Content(role='user',parts=[agent.types.Part.from_text(text='lanjutkan')])],
            component_analysis=analysis,require_component_analysis=True,autonomous_design=True,max_iterations=1)]
        self.assertTrue(any(name=='doc_new' for name,_ in session.calls))
        self.assertFalse(any(e['event']=='component_analysis' for e in events))
