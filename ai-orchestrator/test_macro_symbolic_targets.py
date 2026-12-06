"""Regression for bracket repair sending @rib.top_face as a literal plane name."""
import unittest

from siger_v5.compiler import compile_feature_node, validate_compiled_unit, CompiledFeatureUnit
from siger_v5.executor import SymbolTable
from siger_v5.surgical_patcher import apply_patch_to_component_plan
from siger_v5.compiler import CompiledComponentPlan


class MacroSymbolicTargetTests(unittest.TestCase):
    def node(self, plane='@rusuk_pengaku.top_face', offset=None):
        params={'plane':plane,'start_u_mm':6.5,'width_u_mm':11,'start_v_mm':10,'height_v_mm':19}
        if offset is not None:params['offset_plane_mm']=offset
        return {'id':'lubang_detail_rusuk','op':'through_slot_or_groove','label':'Detail rusuk','params':params}

    def test_macro_face_target_resolves_to_query_and_live_body(self):
        unit=compile_feature_node(self.node())
        validate_compiled_unit(unit)
        on=next(s['args']['on'] for s in unit.steps if s['tool']=='sketch_start')
        self.assertNotIn('name',on)
        actual=SymbolTable(node_bodies={'rusuk_pengaku':'B7'}).resolve_args(on)
        self.assertEqual(actual['where'],{'surface':'plane','extreme':'+y','body':'B7'})

    def test_offset_base_is_compiled_and_plane_binding_preserved(self):
        node=self.node(offset=2)
        node['params'].update(end='blind',depth_mm=3)
        unit=compile_feature_node(node)
        validate_compiled_unit(unit)
        plane=next(s for s in unit.steps if s['tool']=='ref_plane')
        self.assertIn('where',plane['args']['base'])
        on=next(s['args']['on'] for s in unit.steps if s['tool']=='sketch_start')
        self.assertEqual(on['name'],plane['_bind_plane'])

    def test_surgical_patch_uses_same_compilation(self):
        old=compile_feature_node(self.node('right'))
        comp=CompiledComponentPlan(doc_name='Bracket',quantity=1,units=[old],appearances=[])
        patched=apply_patch_to_component_plan(comp,0,{'replacement_nodes':[self.node()]})
        validate_compiled_unit(patched.units[0])
        self.assertFalse(any(s.get('args',{}).get('on',{}).get('name','').startswith('@') for s in patched.units[0].steps))

    def test_guard_rejects_uncompiled_reference_before_cad(self):
        unit=CompiledFeatureUnit('bad','extrude','bad',[{'tool':'sketch_start','args':{'on':{'name':'@rib.top_face'}}}])
        with self.assertRaisesRegex(ValueError,'belum dikompilasi'):validate_compiled_unit(unit)

    def test_standard_plane_is_preserved(self):
        unit=compile_feature_node(self.node('right'))
        self.assertEqual(unit.steps[0]['args']['on'],{'name':'right'})


if __name__=='__main__':unittest.main()
