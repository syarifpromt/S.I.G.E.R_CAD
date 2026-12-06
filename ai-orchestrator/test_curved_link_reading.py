"""Regression for the uploaded Ø60/Ø42, 105-mm curved connecting link."""
import copy
import math
import unittest
from unittest.mock import patch

from siger_v5.blueprint_reader import validate_and_format_blueprint_ledger, validate_program_against_blueprint
from siger_v5.curved_link import solve_curved_link, expand_curved_eye_link
from siger_v5.compiler import compile_siger_program, validate_compiled_plan
from siger_v5.dsl_schema import validate_and_normalize_program


SOURCE = dict(center_distance_mm=105, left_outer_diameter_mm=60, right_outer_diameter_mm=42,
              left_bore_diameter_mm=30, right_bore_diameter_mm=20, upper_radius_mm=115,
              lower_radius_mm=60, web_width_mm=8, opening_fillet_mm=8,
              eye_thickness_mm=20, web_thickness_mm=10,
              keyway={"width_mm":8,"across_bore_mm":33,"direction":"-z"})


def circumcircle(ent):
    a,b,c = ent['start'],ent['mid'],ent['end']
    u,v = [b[i]-a[i] for i in range(2)],[c[i]-a[i] for i in range(2)]
    det = 2*(u[0]*v[1]-u[1]*v[0])
    uu,vv = sum(x*x for x in u),sum(x*x for x in v)
    center = [a[0]+(uu*v[1]-vv*u[1])/det,a[1]+(u[0]*vv-v[0]*uu)/det]
    return center,math.dist(a,center)


class CurvedLinkReadingTests(unittest.TestCase):
    def ledger(self, **extra):
        raw = dict(x_total_mm=156,y_total_mm=20,z_total_mm=66,
                   z_chain_mm=[16.5,33,16.5],symmetry_axes=['Z=0'],curved_eye_link=copy.deepcopy(SOURCE))
        raw.update(extra)
        return validate_and_format_blueprint_ledger(raw)

    def program(self):
        return validate_and_normalize_program({"title":"Link","mode":"unified","components":[{
            "doc_name":"Link","envelope_mm":solve_curved_link(SOURCE)['envelope_mm'],
            "features":[{"id":"link","op":"curved_eye_link","params":copy.deepcopy(SOURCE)}]}]})

    def test_unequal_eyes_use_overall_midpoint_not_center_midpoint(self):
        g = solve_curved_link(SOURCE)
        self.assertEqual((g['left_center_x_mm'],g['right_center_x_mm']),(-48,57))
        self.assertEqual(g['right_center_x_mm']-g['left_center_x_mm'],105)
        self.assertAlmostEqual(g['envelope_mm']['z'],72.782279296,places=7)
        self.assertNotEqual(g['eye_center_z_mm'],0)

    def test_arc_radii_closed_contours_and_tangency(self):
        g = solve_curved_link(SOURCE)
        for key,expected in [('outer_entities',[115,21,60,30]),
                             ('opening_entities',[107,8,21,8,68,8,30,8])]:
            loop = g[key]
            for i,(arc,r) in enumerate(zip(loop,expected)):
                center,radius = circumcircle(arc)
                self.assertAlmostEqual(radius,r,places=6)
                nxt = loop[(i+1)%len(loop)]
                self.assertLess(math.dist(arc['end'],nxt['start']),1e-8)
                nc,_ = circumcircle(nxt)
                va = [arc['end'][j]-center[j] for j in range(2)]
                vb = [nxt['start'][j]-nc[j] for j in range(2)]
                self.assertLess(abs(va[0]*vb[1]-va[1]*vb[0]),1e-5)
        # The opening's eye arcs must stay on the inward side, not take a 330-degree detour.
        self.assertLess(g['opening_entities'][2]['mid'][0],g['right_center_x_mm'])
        self.assertGreater(g['opening_entities'][6]['mid'][0],g['left_center_x_mm'])

    def test_ledger_corrects_33_misreading_and_false_symmetry(self):
        ledger,text = self.ledger()
        self.assertAlmostEqual(ledger['z_total_mm'],72.782279296,places=7)
        self.assertEqual(ledger['z_chain_mm'],[])
        self.assertEqual(ledger['symmetry_axes'],[])
        self.assertNotIn('66 mm',text)
        validate_program_against_blueprint(self.program(),ledger)

    def test_macro_native_profiles_merge_and_keyway_reaches_material(self):
        p = self.program()
        plan = compile_siger_program(p)
        validate_compiled_plan(plan)
        steps = plan.components[0].units[0].steps
        web_ents = next(s['args']['entities'] for s in steps if s['tool']=='sketch_add')
        self.assertEqual(len(web_ents),12)
        self.assertTrue(all(e['kind']=='arc' for e in web_ents))
        extrusions = [s['args'] for s in steps if s['tool']=='feature_extrude']
        self.assertTrue(all(s.get('merge') for s in extrusions if not s.get('cut')))
        self.assertEqual(extrusions[0]['depthMm'],10)
        plane = next(s for s in steps if s['tool']=='ref_plane')
        self.assertEqual(plane['args']['offsetMm'],5)
        rect = next(s['args']['entities'][0] for s in steps if s['tool']=='sketch_add' and s['args']['entities'][0]['kind']=='rectangle')
        a,b = rect['corners']
        self.assertAlmostEqual(b[0]-a[0],8)
        self.assertAlmostEqual(b[1]-a[1],18)
        self.assertGreater(b[1]+solve_curved_link(SOURCE)['eye_center_z_mm'],15)

    def test_boss_and_web_share_identical_analytical_circle_center(self):
        g=solve_curved_link(SOURCE)
        steps=expand_curved_eye_link({'id':'link','params':SOURCE})
        circles=[s['args']['entities'][0] for s in steps if s['tool']=='sketch_add'
                 and s['args']['entities'][0]['kind']=='circle']
        for ent,arc_idx in ((circles[0],3),(circles[2],1)):
            center,radius=circumcircle(g['outer_entities'][arc_idx])
            self.assertLess(math.dist(center,ent['center']),1e-10)
            self.assertAlmostEqual(radius,ent['diameterMm']/2,places=9)

    def test_invented_transition_selector_never_selects_every_edge(self):
        from siger_v5.compiler import compile_symbolic_selector
        with self.assertRaisesRegex(ValueError,'tidak dikenal'):
            compile_symbolic_selector('@link.transition_edge_01')

    def test_extra_keyway_channel_cannot_cut_through_outer_eye_wall(self):
        ledger,_=self.ledger()
        p=self.program()
        p['components'][0]['features'].append({'id':'keyway_channel','op':'through_slot_or_groove',
            'params':{'plane':'front','start_u_mm':-56.5,'width_u_mm':8,'start_v_mm':-16.5,'height_v_mm':33}})
        with self.assertRaisesRegex(ValueError,'keyway internal'):
            validate_program_against_blueprint(p,ledger)

    def test_bracket_ignores_inapplicable_optional_link_and_independent_radii(self):
        for family in ('general',None):
            raw={'part_title':'Bracket kuping tegak','x_total_mm':100,'y_total_mm':70,'z_total_mm':50,
                 'printed_notes':['2-R10','2-R3'],'curved_eye_link':copy.deepcopy(SOURCE)}
            if family:raw['geometry_family']=family
            ledger,text=validate_and_format_blueprint_ledger(raw)
            self.assertNotIn('curved_eye_link',ledger)
            self.assertEqual(ledger['geometry_family'],'general')
            self.assertEqual(ledger['y_total_mm'],70)
            self.assertIn('2-R10',text)

    def test_true_link_conflict_still_requires_rereading(self):
        with self.assertRaisesRegex(ValueError,'bertentangan'):
            self.ledger(geometry_family='curved_eye_link',printed_notes=['6-R2'],
                        curved_eye_link={**SOURCE,'thickness_fillet_radius_mm':3,'thickness_fillet_count':6})

    def test_locked_source_dimensions_reject_model_drift(self):
        ledger,_ = self.ledger()
        for key,value in [('center_distance_mm',100),('upper_radius_mm',100),('web_width_mm',6)]:
            p = self.program()
            p['components'][0]['features'][0]['params'][key] = value
            with self.subTest(key=key),self.assertRaisesRegex(ValueError,'terkunci'):
                validate_program_against_blueprint(p,ledger)

    def test_rejects_historical_multibody_spline_and_wrong_envelope(self):
        ledger,_ = self.ledger()
        for bad in ('multibody','spline','envelope','keyway'):
            p=self.program()
            if bad=='multibody':p['mode']='multibody'
            if bad=='spline':p['components'][0]['features'][0]['op']='extrude'
            if bad=='envelope':p['components'][0]['envelope_mm']['z']=66
            if bad=='keyway':p['components'][0]['features'][0]['params']['keyway']['across_bore_mm']=27
            with self.subTest(bad=bad),self.assertRaises(ValueError):validate_program_against_blueprint(p,ledger)

    def test_preserves_six_r2_requirement(self):
        source={**SOURCE,'thickness_fillet_radius_mm':2,'thickness_fillet_count':6}
        ledger,_=self.ledger(curved_eye_link=source)
        with self.assertRaisesRegex(ValueError,'6-R2'):validate_program_against_blueprint(self.program(),ledger)

    def test_printed_fillet_cannot_be_dropped_or_counted_six_times(self):
        ledger,_=self.ledger(printed_notes=['4×R8','6-R2'])
        self.assertEqual(ledger['curved_eye_link']['thickness_fillet_count'],6)
        p=self.program()
        p['components'][0]['features'].append({'id':'r2','op':'fillet','params':{
            'radius_mm':2,'edges':[{'type':'edge','at':[0,5,0]}]*6}})
        with self.assertRaisesRegex(ValueError,'ditemukan 1'):validate_program_against_blueprint(p,ledger)

    def test_empty_or_recognized_but_unstructured_ledger_is_rejected(self):
        for raw in ({},{'part_title':'Connecting link','x_total_mm':156,'y_total_mm':20,'z_total_mm':66}):
            with self.subTest(raw=raw),self.assertRaises(ValueError):validate_and_format_blueprint_ledger(raw)

    def test_invalid_geometry_fails_before_cad(self):
        for key,value in [('upper_radius_mm',10),('center_distance_mm',20),('web_thickness_mm',21),
                          ('web_width_mm',float('nan')),('eye_thickness_mm',True)]:
            with self.subTest(key=key),self.assertRaises(ValueError):solve_curved_link({**SOURCE,key:value})
        with self.assertRaises(ValueError):
            expand_curved_eye_link({'id':'link','params':{**SOURCE,'keyway':{'width_mm':8,'across_bore_mm':27}}})

    def test_inch_conversion_applies_once_to_nested_keyway(self):
        raw={k:v/25.4 if type(v) in (int,float) else v for k,v in SOURCE.items()}
        raw['keyway']={'width_mm':8/25.4,'across_bore_mm':33/25.4,'direction':'-z'}
        ledger,_=self.ledger(units='inch',curved_eye_link=raw)
        self.assertAlmostEqual(ledger['curved_eye_link']['keyway']['across_bore_mm'],33)
        self.assertAlmostEqual(ledger['x_total_mm'],156)


class BlueprintFailureStopsCadTests(unittest.IsolatedAsyncioTestCase):
    async def test_conflict_rereads_current_image_without_prior_model_history(self):
        from google.genai import types
        from test_siger_v5_compiler_and_pipeline import FakeSolidWorksV5Session, _default_v5_mcp_tools, _gemini_func_response, TINY_PNG
        import orchestrator
        from siger_v5.pipeline import execute_v5_cad_turn
        from unittest.mock import AsyncMock
        history=[types.Content(role='user',parts=[types.Part.from_text(text='OLD LINK DIMENSIONS')]),
                 types.Content(role='user',parts=[types.Part.from_text(text='gambar teknik bracket ini'),
                       types.Part.from_bytes(data=TINY_PNG,mime_type='image/png')])]
        bad={'part_title':'Link','geometry_family':'curved_eye_link','curved_eye_link':{
             **SOURCE,'thickness_fillet_radius_mm':3,'thickness_fillet_count':6},'printed_notes':['6-R2']}
        good={'part_title':'Bracket','geometry_family':'general','x_total_mm':100,'y_total_mm':70,'z_total_mm':50,
              'printed_notes':['2-R10','2-R3']}
        responses=[(_gemini_func_response('extract_orthographic_blueprint_ledger',raw),None,None) for raw in (bad,good)]
        responses += [(_gemini_func_response('synthesize_siger_program',{}),None,None)]*2
        mock=AsyncMock(side_effect=responses)
        with patch('siger_v5.pipeline._resolve_uploaded_image_kind',return_value='technical_drawing'), \
             patch.object(orchestrator,'generate_with_tier_fallback',new=mock):
            events=[e async for e in execute_v5_cad_turn(client=None,session=FakeSolidWorksV5Session(),history=history,
                    mcp_tools=_default_v5_mcp_tools(),provider='gemini')]
        self.assertTrue(any(e['event']=='status' and e['data'].get('phase')=='v5_blueprint_reread' for e in events))
        self.assertFalse(any(e['event']=='error' and e['data']['code']=='v5_blueprint_failed' for e in events))
        source_contents=mock.call_args_list[0].kwargs['contents']
        self.assertFalse(any('OLD LINK' in (p.text or '') for msg in source_contents for p in msg.parts))
        self.assertTrue(any(getattr(p,'inline_data',None) for p in source_contents[0].parts))

    async def test_two_pass_pipeline_executes_exact_macro_as_one_body(self):
        import tempfile
        from google.genai import types
        from test_siger_v5_compiler_and_pipeline import FakeSolidWorksV5Session, _default_v5_mcp_tools, _gemini_func_response, TINY_PNG
        import orchestrator
        from siger_v5.pipeline import execute_v5_cad_turn
        from unittest.mock import AsyncMock
        history=[types.Content(role='user',parts=[types.Part.from_text(text='gambar teknik'),
                 types.Part.from_bytes(data=TINY_PNG,mime_type='image/png')])]
        session=FakeSolidWorksV5Session()
        session.bbox_mm=list(solve_curved_link(SOURCE)['envelope_mm'].values())
        raw={'part_title':'Connecting link','curved_eye_link':SOURCE}
        p=CurvedLinkReadingTests().program()
        responses=[(_gemini_func_response('extract_orthographic_blueprint_ledger',raw),None,None),
                   (_gemini_func_response('synthesize_siger_program',p),None,None)]
        with tempfile.TemporaryDirectory() as folder, \
             patch('siger_v5.pipeline._resolve_uploaded_image_kind',return_value='technical_drawing'), \
             patch.dict('os.environ',{'SIGER_V5_VISUAL_CRITIC':'0'}), \
             patch.object(orchestrator,'generate_with_tier_fallback',new=AsyncMock(side_effect=responses)):
            events=[e async for e in execute_v5_cad_turn(client=None,session=session,history=history,
                    project_folder=folder,mcp_tools=_default_v5_mcp_tools(),provider='gemini')]
        self.assertFalse([e for e in events if e['event']=='error'])
        self.assertEqual(len(session.bodies),1)
        self.assertTrue(any(tool=='doc_save' for tool,args in session.logical_steps))

    async def test_reader_failure_never_falls_through_into_cad(self):
        from google.genai import types
        from test_siger_v5_compiler_and_pipeline import FakeSolidWorksV5Session, _default_v5_mcp_tools
        import orchestrator
        from siger_v5.pipeline import execute_v5_cad_turn
        from unittest.mock import AsyncMock
        history=[types.Content(role='user',parts=[types.Part.from_text(text='gambar teknik'),
                 types.Part.from_bytes(data=b'not-an-image',mime_type='image/png')])]
        session=FakeSolidWorksV5Session()
        with patch('siger_v5.pipeline._resolve_uploaded_image_kind',return_value='technical_drawing'), \
             patch.object(orchestrator,'generate_with_tier_fallback',new=AsyncMock(side_effect=ValueError('invalid ledger'))):
            events=[e async for e in execute_v5_cad_turn(client=None,session=session,history=history,
                    mcp_tools=_default_v5_mcp_tools(),provider='gemini')]
        self.assertTrue(any(e['event']=='error' and e['data']['code']=='v5_blueprint_failed' for e in events))
        self.assertEqual(events[-1]['data']['tools_called'],0)
        self.assertFalse(any(e['event']=='tool_start' for e in events))


if __name__ == '__main__':
    unittest.main()
