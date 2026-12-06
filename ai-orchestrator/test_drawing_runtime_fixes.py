import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from contextlib import ExitStack
from unittest.mock import patch

from siger_v5.blueprint_reader import validate_and_format_blueprint_ledger, validate_program_against_blueprint
from siger_v5.compiler import compile_feature_node


class DrawingFixes(unittest.TestCase):
    def test_source_ids_share_dsl_sanitization_and_report_all_dimension_errors(self):
        ledger={'features_coordinate_table':[{'name':'lubang tembus','locked_params':{'diameter_mm':10,'depth_mm':2}}]}
        program={'components':[{'features':[{'id':'lubang_tembus','op':'hole_pattern',
            'params':{'diameter_mm':10,'depth_mm':2}}]}]}
        validate_program_against_blueprint(program,ledger)
        program['components'][0]['features'][0]['params']={'diameter_mm':8,'depth_mm':3}
        with self.assertRaises(ValueError) as caught:
            validate_program_against_blueprint(program,ledger)
        self.assertIn('diameter_mm',str(caught.exception))
        self.assertIn('depth_mm',str(caught.exception))

    def test_drawing13_reference_has_tangent_wall_and_counterbore_pocket(self):
        import json
        from siger_v5.dsl_schema import validate_and_normalize_program
        from siger_v5.compiler import compile_siger_program,validate_compiled_plan,anchor_technical_bases
        program=validate_and_normalize_program(json.loads((Path(__file__).parent/'tests/fixtures/drawing13_reference.json').read_text()))
        anchor_technical_bases(program)
        plan=compile_siger_program(program)
        validate_compiled_plan(plan)
        nodes=program['components'][0]['features']
        self.assertEqual(next(n for n in nodes if n['id']=='upright_web')['op'],'tangent_lug_or_ear')
        pocket=next(u for u in plan.components[0].units if u.node_id=='mount_holes_counterbore')
        self.assertNotIn('feature_hole',[s['tool'] for s in pocket.steps])

    def test_blind_enlargement_uses_datum_plane_not_empty_hole_center(self):
        from siger_v5.parametric_macros import expand_hole_pattern
        for axis, points, plane, centers, elevation in (
            ('y', [[-27,10,-6],[27,10,-6]], 'top', [[-27,6],[27,6]], 10),
            ('z', [[-27,-6,10],[27,-6,10]], 'front', [[-27,-6],[27,-6]], 10),
            ('x', [[10,-6,-27],[10,-6,27]], 'right', [[27,-6],[-27,-6]], 10),
            ('-y', [[-27,-10,-6],[27,-10,-6]], 'top', [[-27,6],[27,6]], -10)):
            steps=expand_hole_pattern({'id':'pocket','params':{'points_3d':points,
                'normal_axis':axis,'diameter_mm':20,'depth_mm':2,'end':'blind'}})
            self.assertNotIn('feature_hole', [s['tool'] for s in steps])
            ref=next(s['args'] for s in steps if s['tool']=='ref_plane')
            self.assertEqual(ref['base'], {'name':plane})
            self.assertEqual(ref['offsetMm'], abs(elevation))
            self.assertEqual(ref.get('flip',False), elevation < 0)
            entities=next(s['args']['entities'] for s in steps if s['tool']=='sketch_add')
            self.assertEqual([e['center'] for e in entities], centers)
            cut=steps[-1]['args']
            self.assertEqual((cut['cut'],cut['depthMm'],cut['end']), (True,2,'blind'))
            self.assertEqual(cut['direction'], 'normal' if axis.startswith('-') else 'reverse')
        through=expand_hole_pattern({'id':'bore','params':{'points_3d': [[0,10,0]],
            'normal_axis':'y','diameter_mm':10,'end':'through_all'}})
        self.assertEqual(through[-1]['tool'],'feature_hole')
        typed=expand_hole_pattern({'id':'cbore','params':{'points_3d':[[-27,10,-5],[27,10,-5]],
            'normal_axis':'y','diameter_mm':20,'cbore_diameter_mm':20,'cbore_depth_mm':2,
            'hole_type':'counterbore','end':'blind'}})
        self.assertEqual(typed[-1]['tool'],'feature_extrude')
        self.assertEqual(typed[-1]['args']['depthMm'],2)

    def test_independent_datum_corrects_bottom_and_top_without_fixed_dimensions(self):
        from siger_v5.datum_audit import apply_lug_datum_audit
        import copy
        for factor in (1, 2, 0.5):
            raw = {"geometry_family": "ribbed_lug_bracket", "y_total_mm": 85 * factor,
                "origin_convention": "old wrong height", "dimension_evidence": [
                    {"feature": "kuping", "parameter": "tinggi_pusat", "value": 60 * factor}],
                "ribbed_lug_bracket": {"base_thickness_mm": 10 * factor,
                    "head_diameter_mm": 30 * factor, "eye_center_height_mm": 70 * factor}}
            original = copy.deepcopy(raw)
            audit = {"datum": "base_bottom", "printed_distance": 60 * factor,
                "base_bottom_y": .8, "base_top_y": .75, "eye_center_y": .5,
                "evidence": "Garis ekstensi bawah pada dasar bawah; atas pada pusat lubang."}
            checked = apply_lug_datum_audit(raw, audit)
            self.assertEqual(raw, original)
            self.assertAlmostEqual(checked['ribbed_lug_bracket']['eye_center_height_mm'], 60 * factor)
            self.assertEqual(checked['y_total_mm'], 75 * factor)
            self.assertEqual(len(checked['dimension_evidence']), 1)
            self.assertNotIn('old wrong', checked['origin_convention'])
            top = apply_lug_datum_audit(raw, {**audit, 'datum': 'base_top', 'printed_distance': 50 * factor})
            self.assertEqual(top['ribbed_lug_bracket']['eye_center_height_mm'], 60 * factor)
            for invalid in ({**audit, 'datum': 'base_top'}, {**audit, 'datum': 'unreadable'},
                            {**audit, 'eye_center_y': float('nan')}, {**audit, 'base_top_y': .9}):
                with self.assertRaises(ValueError):
                    apply_lug_datum_audit(raw, invalid)

    def test_native_measurements_detect_local_errors_with_same_envelope(self):
        import json, copy
        from siger_v5.ribbed_bracket import verify_native_bracket
        measured=json.loads((Path(__file__).parent/'tests/fixtures/drawing93_native_measurements.json').read_text())
        self.assertEqual(verify_native_bracket(measured['params'],measured['info'],measured['faces']),[])
        for change in ('bore_radius','bore_position','step_height','volume'):
            sample=copy.deepcopy(measured)
            if change=='volume': sample['info']['volumeMm3']+=500
            elif change=='step_height':
                for face in sample['faces']['faces']:
                    if face.get('surface')=='plane' and abs(face.get('pickMm',[0,0,0])[1]-6)<.001:
                        face['pickMm'][1]=4
            else:
                for face in sample['faces']['faces']:
                    if face.get('surface')=='cylinder' and abs(face.get('radiusMm',0)-6)<.001 and abs(face.get('axis',[0,0,0])[2])>.999:
                        if change=='bore_radius': face['radiusMm']=5
                        else: face['axisOriginMm'][1]+=1
            self.assertTrue(verify_native_bracket(sample['params'],sample['info'],sample['faces']),change)

    def test_parametric_bracket_uses_source_values_and_scales(self):
        from siger_v5.ribbed_bracket import build_ribbed_bracket
        from siger_v5.compiler import compile_siger_program, validate_compiled_plan
        params=dict(base_width_mm=72,base_depth_mm=35,base_thickness_mm=10,mount_spacing_mm=48,
            mount_back_offset_mm=23,mount_diameter_mm=12,eye_center_height_mm=60,head_diameter_mm=30,
            head_thickness_mm=13,eye_diameter_mm=12,rear_step_depth_mm=5,rear_step_height_mm=6,
            rib_thickness_mm=10,rib_angle_deg=60,root_radius_mm=15,head_rear_flush_with_base=True,
            stem_front_flush_with_head=True,front_corners_concentric=True)
        for scale in (1,2):
            scaled={k:(v*scale if k.endswith('_mm') else v) for k,v in params.items()}
            program=build_ribbed_bracket(scaled)
            validate_compiled_plan(compile_siger_program(program))
            comp=program['components'][0]
            self.assertEqual(comp['envelope_mm'],dict(x=72*scale,y=75*scale,z=35*scale))
            nodes={n['id']:n for n in comp['features']}
            self.assertEqual(nodes['alas']['params']['front_corner_radius_mm'],12*scale)
            self.assertEqual(nodes['batang_dan_akar']['params']['thickness_mm'],8*scale)
            self.assertEqual(nodes['lubang_alas']['params']['points_3d'][0],[-24*scale,10*scale,-5.5*scale])
        with self.assertRaises(ValueError):
            build_ribbed_bracket({**params,'head_rear_flush_with_base':False})
        with self.assertRaises(ValueError):
            build_ribbed_bracket({**params,'eye_diameter_mm':40})

    def test_reference_drawing_compiles_all_features(self):
        import json
        from siger_v5.dsl_schema import validate_and_normalize_program
        from siger_v5.compiler import compile_siger_program, validate_compiled_plan, preflight_program_geometry
        raw=json.loads((Path(__file__).parent/'tests/fixtures/drawing93_reference.json').read_text())
        program=validate_and_normalize_program(raw)
        preflight_program_geometry(program)
        plan=compile_siger_program(program)
        validate_compiled_plan(plan)
        self.assertEqual(len(plan.components[0].units),6)
        self.assertEqual(plan.components[0].envelope_mm,dict(x=72,y=75,z=35))

    def test_proven_total_survives_overlapping_chain(self):
        raw={"x_total_mm":72,"y_total_mm":75,"z_total_mm":35,"x_chain_mm":[36,48,24,36],
             "dimension_evidence":[{"feature":"base","parameter":"width_mm","value":72,
                "status":"printed","evidence":"Callout 72 pada dua tepi luar","meaning":"Panjang total X"}]}
        ledger,_=validate_and_format_blueprint_ledger(raw)
        self.assertEqual(ledger['x_total_mm'],72)
        self.assertEqual(ledger['x_chain_mm'],[])

    def test_root_radius_is_kept_as_exact_profile_arcs(self):
        from siger_v5.compiler import validate_compiled_unit
        node={"id":"eye", "label":"Eye", "op":"upright_tab_or_web", "params":{
            "plane":"front","width_mm":30,"thickness_mm":8,"base_v_mm":10,"top_v_mm":75,
            "top_corner_radius_mm":15,"root_profile_radius_mm":15,"hole_diameter_mm":12,"hole_center_v_mm":60}}
        unit=compile_feature_node(node)
        validate_compiled_unit(unit)
        entities=next(s for s in unit.steps if s["tool"]=="sketch_add")["args"]["entities"]
        self.assertEqual(sum(e["kind"]=="arc" for e in entities),3)
        self.assertEqual(entities[0]["from"],[-30,10])
        self.assertFalse(any(s["tool"]=="feature_fillet" for s in unit.steps))

    def test_composite_open_polyline_and_arc_form_closed_profile(self):
        from siger_v5.compiler import validate_compiled_unit
        unit=compile_feature_node({"id":"eye","label":"Eye","op":"extrude","params":{
            "on":"front","depth_mm":13,"entities":[
                {"kind":"polyline","closed":False,"points":[[-15,60],[-15,10],[15,10],[15,60]]},
                {"kind":"arc","start":[15,60],"mid":[0,75],"end":[-15,60]}]}})
        validate_compiled_unit(unit)
        unit.steps[1]["args"]["entities"][-1]["end"]=[-14,60]
        with self.assertRaisesRegex(ValueError,"kontur tertutup"):
            validate_compiled_unit(unit)

    def test_rib_angle_and_nonzero_area_are_solved_deterministically(self):
        import math
        unit = compile_feature_node({"id":"rib", "label":"Rib", "op":"triangular_gusset", "merge":True,
            "params":{"plane":"right", "toe_u_mm":17.5,"wall_u_mm":-4.5,"base_v_mm":10,
                      "angle_deg":60,"thickness_mm":10,"mid_plane":True}})
        points = next(s for s in unit.steps if s["tool"] == "sketch_add")["args"]["entities"][0]["points"]
        self.assertAlmostEqual(points[2][1], 10+22*math.tan(math.pi/3), places=3)
        self.assertEqual(points[0],[17.5,10])
        self.assertNotEqual(points[0],points[1])

    def test_midplane_base_is_anchored_without_changing_thickness(self):
        from siger_v5.compiler import anchor_technical_bases
        original={"components":[{"features":[{"id":"base","op":"plate_or_flange_base",
            "params":{"width_mm":72,"depth_2d_mm":35,"thickness_mm":10,"mid_plane":True}}]}]}
        fixed=anchor_technical_bases(original)["components"][0]["features"][0]["params"]
        self.assertEqual(fixed["offset_plane_mm"],5)
        self.assertEqual(fixed["thickness_mm"],10)
        self.assertNotIn("offset_plane_mm",original["components"][0]["features"][0]["params"])

    def test_solid_polygon_closes_without_changing_coordinates(self):
        points = [[0, 10], [-22, 10], [-22, 48]]
        unit = compile_feature_node({"id": "rib", "label":"Rib", "op": "extrude", "params": {
            "on": "right", "entities": [{"kind": "polyline", "points": points}], "depth_mm": 10}})
        entity = next(s for s in unit.steps if s["tool"] == "sketch_add")["args"]["entities"][0]
        self.assertTrue(entity["closed"])
        self.assertEqual(entity["points"], points)
        for bad in (dict(kind="polyline", points=points, closed=False),
                    dict(kind="polyline", points=[[0,0], [1,1], [2,2]])):
            with self.assertRaises(ValueError):
                compile_feature_node({"id":"bad", "label":"Bad", "op":"extrude", "params":{"entities":[bad], "depth_mm":10}})

    def test_missing_annotation_repaired_only_with_exact_callout(self):
        row = {"feature":"base", "parameter":"thickness_mm", "value":6,
               "view":"side", "meaning":"Tebal bibir", "evidence":"Callout 6 dari alas bawah"}
        raw = {"x_total_mm":72, "y_total_mm":75, "z_total_mm":35, "dimension_evidence":[row]}
        ledger, _ = validate_and_format_blueprint_ledger(raw)
        self.assertEqual(ledger["dimension_evidence"][0]["status"], "printed")
        row.pop("status")
        row["evidence"] = "Callout 10 dari alas bawah"
        with self.assertRaisesRegex(ValueError, r"dimension_evidence\[0\]"):
            validate_and_format_blueprint_ledger(raw)

    def test_recommended_construction_does_not_change_source_dimension(self):
        ledger = {"features_coordinate_table":[{"name":"base", "recommended_op":"plate_or_flange_base",
                   "locked_params":{"width_mm":72, "depth_2d_mm":35, "thickness_mm":10}}]}
        program = {"components":[{"features":[{"id":"base","op":"extrude","params":{
            "on":"top", "depth_mm":10, "entities":[{"kind":"rectangle", "corners":[[-36,-17.5],[36,17.5]]}]}}]}]}
        validate_program_against_blueprint(program, ledger)
        program["components"][0]["features"][0]["params"]["depth_mm"] = 6
        with self.assertRaisesRegex(ValueError,"terkunci"):
            validate_program_against_blueprint(program, ledger)


class RetryRouting(unittest.IsolatedAsyncioTestCase):
    async def test_retry_rechecks_legacy_datum_instead_of_resuming_wrong_program(self):
        from unittest.mock import AsyncMock
        from google.genai import types
        from siger_v5.pipeline import execute_v5_cad_turn
        history = [types.Content(role='user', parts=[types.Part.from_text(text='Coba lagi'),
            types.Part.from_bytes(data=b'fake image for routing only', mime_type='image/png')])]
        completion = AsyncMock(side_effect=RuntimeError('intentional source-read stop'))
        with patch('siger_v5.pipeline._resolve_uploaded_image_kind', return_value='technical_drawing'), \
             patch('orchestrator.generate_openai_completion', completion), \
             patch('orchestrator.get_openai_provider_config', return_value={
                 'api_keys':['mock'], 'model':'mock', 'base_url':'http://unused', 'display_name':'mock'}):
            events = [event async for event in execute_v5_cad_turn(client=[], session=None, history=history,
                provider='ninerouter', is_retry=True, previous_program={'invalid_old_program': True},
                previous_ledger={'ribbed_lug_bracket': {'eye_center_height_mm':70}},
                recovery_checkpoints={'old_wrong_model': True})]
        self.assertEqual(completion.await_count, 1)
        self.assertTrue(any(e.get('data',{}).get('phase')=='v5_source_upgrade' for e in events))
        self.assertEqual(events[-1]['data']['tools_called'], 0)
        self.assertEqual(events[-1]['data']['status'], 'error')

    async def test_failed_read_without_ast_stays_on_v5(self):
        try:
            import httpx
        except ImportError:
            import httpx2 as httpx
        import server
        from storage import ProjectStorage
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            store = ProjectStorage(Path(folder)/"sessions.json")
            store.set_active_project_folder(folder)
            chat = store.create_chat(folder)
            store.add_message(chat["id"], "user", "Buat model dari gambar")
            store.add_message(chat["id"], "assistant", "Pembacaan gagal", tool_events=[
                {"event":"error","data":{"code":"v5_blueprint_failed","error":"bad metadata"}},
                {"event":"turn_summary","data":{"status":"error"}}])
            failure = chat["messages"][-1]["id"]
            called = []
            async def v5(**kwargs):
                called.append(kwargs)
                yield {"event":"engine_selected","data":{"engine":"siger_v5"}}
                yield {"event":"done","data":{"status":"error","text":"Diagnostic retry", "tools_called":0}}
            for name, value in [("storage",store),("execute_v5_cad_turn",v5)]:
                stack.enter_context(patch.object(server,name,value))
            for name, value in [("is_busy",False),("is_connected",True),("session",SimpleNamespace()),("mcp_tools",[])]:
                stack.enter_context(patch.object(server.state,name,value))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://localhost") as client:
                result = await client.post("/api/chat/stream",data={"chat_id":chat["id"],"retry_from_message_id":failure})
            self.assertEqual(result.status_code,200)
            self.assertEqual(len(called),1)
            self.assertTrue(called[0]["is_retry"])
            self.assertEqual(store.get_chat(chat["id"])["cad_engine"], "siger_v5")
