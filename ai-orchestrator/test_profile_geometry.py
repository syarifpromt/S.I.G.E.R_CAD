import unittest
from profile_geometry import closed_profile_issue, rounded_profile
import math

class ProfileTests(unittest.TestCase):
    def test_simple_u_outline_is_valid_in_either_winding(self):
        points=[[-75,60],[-35,60],[-35,35],[35,35],[35,60],[75,60],[75,50],[69,50],[69,20],[57,12],[48,12],[45,0],[45,-28],[-45,-28],[-45,0],[-48,12],[-57,12],[-69,20],[-69,50],[-75,50]]
        for loop in [points,list(reversed(points))]:
            self.assertIsNone(closed_profile_issue([{'kind':'polyline','closed':True,'points':loop}]))
    def test_crossed_edges_are_identified_without_mutating_coordinates(self):
        points=[[0,0],[10,10],[0,10],[10,0]]
        issue=closed_profile_issue([{'kind':'polyline','closed':True,'points':points}])
        self.assertIn('sisi 1',issue);self.assertIn('sisi 3',issue)
        self.assertEqual(points,[[0,0],[10,10],[0,10],[10,0]])
    def test_actual_failed_bracket_profile_reveals_the_crossing_before_native_call(self):
        points=[[-75,0,50],[-45,0,50],[-45,0,30],[-35,0,20],[-35,0,-15],[-30,0,-25],[30,0,-25],[35,0,-15],[35,0,20],[45,0,30],[45,0,50],[75,0,50],[75,0,25],[62,0,25],[57,0,20],[52,0,20],[47,0,25],[40,0,25],[40,0,-35],[-40,0,-35],[-40,0,25],[-47,0,25],[-52,0,20],[-57,0,20],[-62,0,25],[-75,0,25]]
        frame={'originMm':[0,0,0],'xAxis':[1,0,0],'yAxis':[0,0,-1]}
        self.assertIn('bersilangan',closed_profile_issue([{'kind':'polyline','closed':True,'points':points}],frame))
    def test_unknown_projection_and_open_chains_are_left_to_native_validation(self):
        self.assertIsNone(closed_profile_issue([{'kind':'polyline','closed':False,'points':[[0,0],[1,1],[1,0]]}]))
        self.assertIsNone(closed_profile_issue([{'kind':'polyline','closed':True,'points':[[0,0,0],[1,1,0],[1,0,0]]}]))
    def test_exact_tangent_arcs_and_lines_form_one_closed_loop(self):
        entities=rounded_profile([[0,0],[20,0],[20,10],[0,10]],radius=2)
        self.assertEqual(len(entities),8)
        for i,e in enumerate(entities):
            end=e.get('end',e.get('to'));following=entities[(i+1)%len(entities)]
            start=following.get('start',following.get('from'))
            self.assertLess(math.dist(start,end),1e-9)
        arc=entities[0]
        self.assertAlmostEqual(math.dist(arc['start'],[2,2]),2)
        self.assertAlmostEqual(math.dist(arc['mid'],[2,2]),2)
        self.assertAlmostEqual(math.dist(arc['end'],[2,2]),2)
    def test_3d_coplanar_radius_preserves_sketch_model_plane(self):
        entities=rounded_profile([[0,7,0],[20,7,0],[20,7,10],[0,7,10]],radius=2)
        self.assertTrue(all(p[1]==7 for e in entities for k,p in e.items() if k in {'start','mid','end','from','to'}))
    def test_bad_topology_or_unfittable_radii_are_rejected_before_any_native_calls(self):
        with self.assertRaisesRegex(ValueError,'bersilangan'):rounded_profile([[0,0],[10,10],[0,10],[10,0]],radius=1)
        with self.assertRaisesRegex(ValueError,'terlalu besar'):rounded_profile([[0,0],[10,0],[10,5],[0,5]],radius=3)
