import unittest
from siger_v5.compiler import compile_feature_node

class UprightProfileBoundsTests(unittest.TestCase):
    def node(self, **changes):
        params=dict(plane='front',width_mm=30,base_v_mm=10,top_v_mm=85,
                    top_corner_radius_mm=15,hole_center_v_mm=70,hole_diameter_mm=12,
                    thickness_mm=13,mid_plane=True)
        params.update(changes)
        return dict(id='kuping',op='upright_tab_or_web',label='Kuping',params=params,merge=True)

    def test_reported_top_center_confusion_rejected_before_cad(self):
        with self.assertRaisesRegex(ValueError,'PUNCAK'):
            compile_feature_node(self.node(base_v_mm=25,top_v_mm=70))

    def test_correct_head_contains_coaxial_bore(self):
        unit=compile_feature_node(self.node())
        entities=next(s['args']['entities'] for s in unit.steps if s['tool']=='sketch_add')
        arc=next(e for e in entities if e['kind']=='arc')
        circle=next(e for e in entities if e['kind']=='circle')
        self.assertEqual(arc['mid'],[0,85])
        self.assertEqual(circle['center'],[0,70])
        self.assertEqual(entities[0]['from'][1],10)

    def test_corner_intersection_and_tangency_are_rejected(self):
        for changes in (dict(hole_center_u_mm=12,hole_center_v_mm=77),dict(hole_center_v_mm=79),
                        dict(hole_center_v_mm=15),dict(hole_center_u_mm=10)):
            with self.subTest(changes=changes),self.assertRaises(ValueError):compile_feature_node(self.node(**changes))

if __name__=='__main__':unittest.main()
