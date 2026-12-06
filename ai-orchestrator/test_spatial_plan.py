import copy
import unittest
from autonomous_design import validate_spatial_plan, extrude_axis_issue


def bracket_plan():
    return {'components':[{'name':'Bracket83','quantity':1}], 'assembly_mode':'unified',
        'view_mapping':[{'view':'atas','plane':'xz','evidence':'Lubang boss bundar terlihat dari atas; isometrik boss tegak.'},
                        {'view':'samping','plane':'yz','evidence':'Lubang lug terlihat bundar dari samping.'}],
        'shape_checks':['Boss tegak, dua lug lokal, pelat horizontal berkontur U.'],
        'blueprint':{'part_name':'Nama manusia berbeda','axis_ranges_mm':{'x':[-75,75],'y':[-75,45],'z':[-28,60]},
            'paired_layouts':[], 'overall_dimensions_mm':{'length':150,'width':88,'height':120},
            'component_dimensions_mm':[], 'feature_sequence':[
                {'step':1,'feature':'Pelat berkontur U','component':'AliasLama','cad_name':'Base','axis':'y','key_dimensions':{'depthMm':10}},
                {'step':2,'feature':'Boss tegak','component':'AliasLama','cad_name':'Boss','axis':'y','key_dimensions':{'diameterMm':50,'depthMm':45}},
                {'step':3,'feature':'Lug kiri lokal','component':'AliasLama','cad_name':'Lug','axis':'x','key_dimensions':{'diameterMm':38,'depthMm':16}}]}}


class SpatialPlanTests(unittest.TestCase):
    def test_one_document_identity_is_shared_by_features_and_envelope(self):
        source=bracket_plan()
        result=validate_spatial_plan(source)
        self.assertEqual(result['blueprint']['part_name'],'Bracket83')
        self.assertEqual({f['component'] for f in result['blueprint']['feature_sequence']},{'Bracket83'})
        self.assertEqual(result['blueprint']['component_dimensions_mm'],[{'component':'Bracket83','length':150,'width':88,'height':120}])
        self.assertEqual(source['blueprint']['part_name'],'Nama manusia berbeda')

    def test_boss_and_lug_cannot_all_extrude_from_front_plane(self):
        features=validate_spatial_plan(bracket_plan())['blueprint']['feature_sequence']
        self.assertIn('sumbu y',extrude_axis_issue(features,'Boss',{'normal':[0,0,1]},'Bracket83'))
        self.assertIsNone(extrude_axis_issue(features,'Boss',{'normal':[0,-1,0]},'Bracket83'))
        self.assertIn('sumbu x',extrude_axis_issue(features,'Lug',{'normal':[0,0,-1]},'Bracket83'))
        self.assertIsNone(extrude_axis_issue(features,'Lug',{'normal':[1,0,0]},'Bracket83'))
        self.assertIn('cad_name',extrude_axis_issue(features,None,{'normal':[0,1,0]},'Bracket83'))
        self.assertIn('sumbu y',extrude_axis_issue(features,'Boss_Fix',{'normal':[0,0,1]},'Bracket83'))
        self.assertIn('Frame',extrude_axis_issue(features,'Boss',None,'Bracket83'))

    def test_callout_notes_are_preserved_without_treating_them_as_numeric_dimensions(self):
        source=bracket_plan();source['blueprint']['feature_sequence'][0]['key_dimensions']['radii']='R3/R6/R12'
        feature=validate_spatial_plan(source)['blueprint']['feature_sequence'][0]
        self.assertEqual(feature['key_dimensions'],{'depthMm':10})
        self.assertIn('R3/R6/R12',feature['feature'])

    def test_assembly_part_aliases_are_not_guessed(self):
        source=bracket_plan();source['assembly_mode']='assembly'
        with self.assertRaisesRegex(ValueError,'nama dokumen'):validate_spatial_plan(source)

    def test_missing_view_or_shape_evidence_is_repaired_before_cad(self):
        for key in ['view_mapping','shape_checks']:
            source=bracket_plan();source[key]=[]
            with self.assertRaisesRegex(ValueError,'pemetaan tampak'):validate_spatial_plan(source)

    def test_round_boss_determines_projection_even_when_provider_calls_it_front(self):
        source=bracket_plan()
        source['view_mapping'][0].update(plane='xy',round_axes=['y'])
        result=validate_spatial_plan(source)
        self.assertEqual(result['view_mapping'][0]['plane'],'xz')
        self.assertEqual(source['view_mapping'][0]['plane'],'xy')

    def test_envelope_and_local_lug_width_are_computed_from_ranges_and_gap(self):
        source=bracket_plan()
        source['blueprint']['overall_dimensions_mm']['height']=111
        source['blueprint']['paired_layouts']=[{'axis':'x','outside_mm':96,'clear_gap_mm':64,'feature_names':['Lug']}]
        source['blueprint']['feature_sequence'][2]['key_dimensions']['thickness']=10
        result=validate_spatial_plan(source)['blueprint']
        self.assertEqual(result['overall_dimensions_mm'],{'length':150,'width':88,'height':120})
        self.assertEqual(result['feature_sequence'][2]['key_dimensions']['thickness'],16)
        self.assertEqual(result['feature_sequence'][2]['key_dimensions']['centerOffsetMm'],40)

    def test_profile_direction_follows_bound_feature_projections_instead_of_page_labels(self):
        source=bracket_plan()
        source['view_mapping']=[
            {'view':'upper','plane':'xy','evidence':'Boss circle','round_features':['Boss'],'side_features':[]},
            {'view':'lower','plane':'xz','evidence':'Boss and lug section','round_features':[],'side_features':['Boss','Lug']},
            {'view':'side','plane':'yz','evidence':'Lug circle','round_features':['Lug'],'side_features':[]}]
        source['blueprint']['feature_sequence'][0].update(axis='z',profile_view='upper',operation_type='extrude')
        source['blueprint']['feature_sequence'][1].update(profile_view='upper',operation_type='extrude')
        source['blueprint']['feature_sequence'][2].update(profile_view='side',operation_type='extrude')
        result=validate_spatial_plan(source)
        self.assertEqual([v['plane'] for v in result['view_mapping']],['xz','xy','yz'])
        self.assertEqual([f['axis'] for f in result['blueprint']['feature_sequence']],['y','y','x'])

    def test_sectional_front_view_never_corrupts_vertical_boss_or_bore_axis_to_x(self):
        source = {
            'components': [{'name': 'Bracket', 'quantity': 1}],
            'assembly_mode': 'unified',
            'view_mapping': [
                {'view': 'R1 Isometric', 'plane': 'isometric', 'evidence': 'Isometric',
                 'round_axes': ['y', 'x'], 'round_features': ['Top_Boss_Extrude', 'Lower_Lug_Bosses'], 'side_features': []},
                {'view': 'R2 Main profile view', 'plane': 'xy', 'evidence': 'Profile',
                 'round_axes': [], 'round_features': [], 'side_features': ['Main_Profile_Extrude']},
                {'view': 'R4 Sectional front view', 'plane': 'xy', 'evidence': 'Section front',
                 'round_axes': ['y', 'x'], 'round_features': ['Lower_Lug_Bores', 'Lower_Lug_Bosses'],
                 'side_features': ['Top_Boss_Extrude']},
                {'view': 'R6 Right-side view', 'plane': 'yz', 'evidence': 'Right side lug circle',
                 'round_axes': ['x'], 'round_features': ['Lower_Lug_Bosses', 'Lower_Lug_Bores'],
                 'side_features': ['Top_Boss_Extrude']},
            ],
            'shape_checks': ['Boss tegak sumbu Y dan dua lug bawah sumbu X.'],
            'blueprint': {
                'part_name': 'Bracket',
                'axis_ranges_mm': {'x': [-75, 75], 'y': [-56, 45], 'z': [-28, 33]},
                'paired_layouts': [{'axis': 'x', 'outside_mm': 96, 'clear_gap_mm': 64, 'feature_names': ['Lower_Lug_Bosses', 'Lower_Lug_Bores']}],
                'overall_dimensions_mm': {'length': 150, 'width': 61, 'height': 101},
                'component_dimensions_mm': [],
                'feature_sequence': [
                    {'step': 1, 'feature': 'Profil utama', 'component': 'Bracket', 'cad_name': 'Main_Profile_Extrude',
                     'axis': 'z', 'profile_view': 'R2 Main profile view', 'operation_type': 'extrude', 'key_dimensions': {'depthMm': 10}},
                    {'step': 2, 'feature': 'Boss atas Ø50', 'component': 'Bracket', 'cad_name': 'Top_Boss_Extrude',
                     'axis': 'y', 'profile_view': 'R4 Sectional front view', 'operation_type': 'extrude', 'key_dimensions': {'diameterMm': 50, 'depthMm': 35}},
                    {'step': 3, 'feature': 'Bore atas Ø32', 'component': 'Bracket', 'cad_name': 'Top_Bore',
                     'axis': 'y', 'profile_view': 'R4 Sectional front view', 'operation_type': 'hole', 'key_dimensions': {'diameterMm': 32, 'depthMm': 45}},
                    {'step': 4, 'feature': 'Lug bawah Ø38', 'component': 'Bracket', 'cad_name': 'Lower_Lug_Bosses',
                     'axis': 'x', 'profile_view': 'R4 Sectional front view', 'operation_type': 'extrude', 'key_dimensions': {'diameterMm': 38, 'thickness': 16}},
                    {'step': 5, 'feature': 'Bore lug Ø20', 'component': 'Bracket', 'cad_name': 'Lower_Lug_Bores',
                     'axis': 'x', 'profile_view': 'R4 Sectional front view', 'operation_type': 'hole', 'key_dimensions': {'diameterMm': 20, 'depthMm': 16}},
                ],
            },
        }
        result = validate_spatial_plan(source)
        by_name = {f['cad_name']: f for f in result['blueprint']['feature_sequence']}
        r4 = next(v for v in result['view_mapping'] if v['view'].startswith('R4'))
        self.assertEqual(r4['plane'], 'xy')
        self.assertEqual(by_name['Top_Boss_Extrude']['axis'], 'y')
        self.assertEqual(by_name['Top_Bore']['axis'], 'y')
        self.assertEqual(by_name['Lower_Lug_Bosses']['axis'], 'x')
        self.assertEqual(by_name['Lower_Lug_Bores']['axis'], 'x')


if __name__ == '__main__':
    unittest.main()
