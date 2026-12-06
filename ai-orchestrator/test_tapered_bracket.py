import copy
import json
import unittest
from pathlib import Path

from siger_v5.tapered_bracket import build_tapered_bracket, solve_tapered_bracket, verify_native_tapered_bracket, source_parameters
from siger_v5.blueprint_reader import validate_and_format_blueprint_ledger, validate_program_against_blueprint
from siger_v5.compiler import compile_siger_program, validate_compiled_plan
from siger_v5.datum_audit import apply_lug_datum_audit, apply_tapered_datum_audit
from siger_v5.visual_critic import normalize_visual_audit


class TaperedBracketTests(unittest.TestCase):
    def setUp(self):
        path=Path(__file__).resolve().parent.parent/'benchmarks/01_Drawing_13_Bracket/reference.json'
        self.params=json.loads(path.read_text())['parameters']

    def test_source_datums_volume_scaling_and_compiled_operations(self):
        for factor in (1,2,.5):
            p={k:v*factor if k.endswith('_mm') else v for k,v in self.params.items()}
            solved=solve_tapered_bracket(p)
            self.assertAlmostEqual(solved['expected_volume_mm3'],65052.3519837*factor**3,places=4)
            self.assertEqual(solved['envelope_mm'],{'x':82*factor,'y':77*factor,'z':40*factor})
            program=build_tapered_bracket(p)
            validate_program_against_blueprint(program,{'tapered_lug_bracket':p})
            plan=compile_siger_program(program)
            validate_compiled_plan(plan)
            nodes={n['id']:n for n in program['components'][0]['features']}
            self.assertEqual(nodes['tapered_wall']['params']['offset_plane_mm'],9*factor)
            self.assertEqual(nodes['head_shoulder']['params']['offset_plane_mm'],19*factor)
            self.assertEqual(nodes['head_shoulder']['params']['depth_mm'],2*factor)
            self.assertEqual(nodes['central_rib']['params']['height_mm'],30*factor)

    def test_source_changes_propagate_and_ineligible_shapes_are_rejected(self):
        p={**self.params,'head_thickness_mm':14}
        self.assertEqual(solve_tapered_bracket(p)['envelope_mm']['z'],42)
        for changes in ({'head_front_flush_with_stem':False},{'counterbore_depth_mm':11},
                        {'front_corner_radius_mm':13},{'rib_height_mm':50},{'head_radius_mm':float('nan')}):
            with self.assertRaises(ValueError):solve_tapered_bracket({**self.params,**changes})
        program=build_tapered_bracket(self.params)
        program['components'][0]['features'][3]['params']['thickness_mm']=12
        with self.assertRaises(ValueError):validate_program_against_blueprint(program,{'tapered_lug_bracket':self.params})
        self.assertEqual(source_parameters({**self.params,'mount_front_offset_mm':19})['mount_front_offset_mm'],14)

    def test_recorded_native_geometry_rejects_local_errors_with_same_envelope(self):
        recorded=json.loads((Path(__file__).parent/'tests/fixtures/tapered_bracket_native.json').read_text())
        self.assertEqual(verify_native_tapered_bracket(recorded['parameters'],recorded['model_info'],recorded['faces']),[])
        for issue in ('counterbore_depth','bore_height','stem_rear','rib_height','volume','tangent_profile'):
            r=copy.deepcopy(recorded)
            if issue=='volume':r['model_info']['volumeMm3']+=100
            for f in r['faces']['faces']:
                if issue=='counterbore_depth' and f.get('surface')=='cylinder' and f.get('radiusMm')==10:
                    f['areaMm2']*=2
                if issue=='bore_height' and f.get('surface')=='cylinder' and f.get('radiusMm')==11:
                    f['axisOriginMm'][1]+=1
                if issue=='stem_rear' and f.get('surface')=='plane' and abs(f.get('pickMm',[0,0,0])[2]-19)<.001:
                    f['pickMm'][2]+=1
                if issue=='rib_height' and f.get('surface')=='plane' and abs(f.get('areaMm2',0)-420)<.01:
                    f['areaMm2']+=10
                if issue=='tangent_profile' and f.get('surface')=='plane' and .5<abs(f.get('normal',[0,0,0])[0])<.99:
                    f['normal']=[0,1,0]
            self.assertTrue(verify_native_tapered_bracket(r['parameters'],r['model_info'],r['faces']),issue)

    def test_ledger_and_independent_height_audit(self):
        raw={'geometry_family':'tapered_lug_bracket','tapered_lug_bracket':copy.deepcopy(self.params),
             'part_title':'Source bracket','units':'mm','x_total_mm':82,'y_total_mm':77,'z_total_mm':38,
             'features_coordinate_table':[],'dimension_evidence':[],'clarification_questions':[]}
        checked=apply_lug_datum_audit(raw,{'datum':'base_bottom','printed_distance':58,
            'base_bottom_y':.8,'base_top_y':.75,'eye_center_y':.51,
            'evidence':'Lower extension at bottom base, upper extension at eye centre.'})
        normalized,_=validate_and_format_blueprint_ledger(checked)
        self.assertEqual(normalized['z_total_mm'],40)
        self.assertEqual(normalized['tapered_lug_bracket']['eye_center_height_mm'],58)
        self.assertEqual(raw['z_total_mm'],38)

    def test_incomplete_audits_cannot_pass(self):
        for audit in ({},{'is_accurate':True}, {'is_accurate':True,'fidelity_score':float('nan'),'discrepancies':[]}):
            self.assertFalse(normalize_visual_audit(audit)['is_accurate'])

    def test_printed_bottom_datum_precedes_unmeasured_vlm_pixel_positions(self):
        raw={'geometry_family':'tapered_lug_bracket','tapered_lug_bracket':self.params,
             'dimension_evidence':[{'parameter':'eye_center_height_mm','value':58,'status':'printed'}]}
        audit={'datum':'base_bottom','printed_distance':58,'base_bottom_y':.778,'base_top_y':.754,
               'eye_center_y':.622,'evidence':'Extension from bottom base to eye centre.'}
        checked=apply_lug_datum_audit(raw,audit)
        self.assertFalse(checked['height_datum_audit']['projection_matches'])
        self.assertTrue(checked['height_datum_audit']['independent_printed_agreement'])
        wrong=copy.deepcopy(raw);wrong['tapered_lug_bracket']['eye_center_height_mm']=68
        with self.assertRaises(ValueError):apply_lug_datum_audit(wrong,{**audit,'datum':'base_top'})

    def test_independent_section_flags_are_used_without_coercing_a_rejected_datum(self):
        raw={'geometry_family':'tapered_lug_bracket','tapered_lug_bracket':{**self.params,
            'stem_rear_flush_with_base':False,'head_front_flush_with_stem':False},
            'dimension_evidence':[{'parameter':'eye_center_height_mm','value':58,'status':'printed'}]}
        audit={'datum':'base_bottom','printed_distance':58,'base_bottom_y':.8,'base_top_y':.75,
               'eye_center_y':.51,'evidence':'Bottom-to-eye and section front/rear faces.',
               'stem_rear_flush_with_base':True,'head_front_flush_with_stem':True,'front_corners_concentric':True}
        checked=apply_tapered_datum_audit(raw,audit)
        build_tapered_bracket(checked['tapered_lug_bracket'])
        self.assertFalse(raw['tapered_lug_bracket']['stem_rear_flush_with_base'])
        rejected=apply_tapered_datum_audit(raw,{**audit,'stem_rear_flush_with_base':False})
        with self.assertRaises(ValueError):build_tapered_bracket(rejected['tapered_lug_bracket'])

    def test_original_section_pixels_prove_datums_at_multiple_image_scales(self):
        import io
        from PIL import Image
        from google.genai import types
        from siger_v5.section_raster import measure_tapered_section
        source=Path(__file__).resolve().parent.parent/'benchmarks/01_Drawing_13_Bracket/source_drawing_13.jpg'
        with Image.open(source) as im:
            for factor in (.75,1,2):
                buf=io.BytesIO();im.resize((round(im.width*factor),round(im.height*factor))).save(buf,format='PNG')
                parts=[types.Part.from_bytes(data=buf.getvalue(),mime_type='image/png')]
                measured=measure_tapered_section(parts,self.params)
                self.assertIsNotNone(measured)
                self.assertTrue(measured['head_front_flush_with_stem'])
                self.assertTrue(measured['stem_rear_flush_with_base'])
                self.assertLess(measured['max_relative_residual'],.04)
                self.assertIsNone(measure_tapered_section(parts,{**self.params,'eye_center_height_mm':68}))


class VisualCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_or_unavailable_visual_audit_cannot_complete_a_drawing(self):
        import io
        from tempfile import TemporaryDirectory
        from unittest.mock import patch, AsyncMock
        from PIL import Image
        from google.genai import types
        from test_siger_v5_compiler_and_pipeline import FakeSolidWorksV5Session, _default_v5_mcp_tools, _gemini_func_response, TINY_PNG
        from siger_v5.pipeline import execute_v5_cad_turn
        buf=io.BytesIO();Image.new('RGB',(64,64),'white').save(buf,format='PNG')
        for unavailable in (False,True):
            async def completion(**kwargs):
                name=kwargs['config'].tools[0].function_declarations[0].name
                if name=='extract_orthographic_blueprint_ledger':
                    result={'geometry_family':'general','units':'mm','part_title':'Test',
                        'x_total_mm':100,'y_total_mm':70,'z_total_mm':50,'features_coordinate_table':[]}
                elif name=='synthesize_siger_program':
                    result={'title':'Test','mode':'unified','overall_envelope_mm':{'x':100,'y':70,'z':50},
                        'components':[{'doc_name':'Test','features':[{'id':'base','op':'plate_or_flange_base',
                            'params':{'width_mm':100,'depth_2d_mm':50,'thickness_mm':70}}]}]}
                elif name=='audit_cad_visual_fidelity':
                    if unavailable:raise RuntimeError('audit unavailable')
                    result={'is_accurate':False,'fidelity_score':80,'discrepancies':[],'targeted_fix_instructions':''}
                else:raise AssertionError(name)
                return _gemini_func_response(name,result),'mock',0
            session=FakeSolidWorksV5Session();session.bbox_mm=[100,70,50]
            history=[types.Content(role='user',parts=[types.Part.from_text(text='Buat model'),
                types.Part.from_bytes(data=TINY_PNG,mime_type='image/png')])]
            with TemporaryDirectory() as folder, patch('orchestrator.generate_with_tier_fallback',completion), \
                 patch('siger_v5.pipeline._resolve_uploaded_image_kind',return_value='technical_drawing'), \
                 patch('siger_v5.executor.V5RuntimeExecutor.capture_multiview_screenshots',AsyncMock(return_value={k:buf.getvalue() for k in ('front','top','right')})):
                events=[e async for e in execute_v5_cad_turn(client=[],session=session,history=history,
                    provider='gemini',project_folder=folder,mcp_tools=_default_v5_mcp_tools())]
            self.assertEqual(events[-1]['data']['status'],'error')
            self.assertTrue(any(e['event']=='visual_verification' and e['data']['passed'] is False for e in events))


if __name__=='__main__':unittest.main()
