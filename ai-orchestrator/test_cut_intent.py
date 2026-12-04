import unittest
import json
from types import SimpleNamespace
from unittest.mock import patch
from cut_intent import MidPlaneCutIntent
import orchestrator as agent
from test_orchestrator_optimizations import FakeClient, FakeSession, response_with_calls, function_call


class ThroughCutTests(unittest.TestCase):
    def guard(self):
        guard=MidPlaneCutIntent()
        guard.observe("sketch_start",{}, {"frame":{"originMm":[0,0,0],"normal":[0,0,1]}})
        guard.observe("feature_extrude",{"end":"mid_plane"}, {"model":{"bodies":1}})
        return guard

    def test_through_cut_at_symmetric_datum_reaches_both_sides(self):
        guard=self.guard()
        args={"cut":True,"end":"through_all","depthMm":8}
        fixed,changed=guard.prepare(args,True)
        self.assertTrue(changed)
        self.assertEqual(fixed["end"],"through_all_both")
        self.assertEqual(args["end"],"through_all")

    def test_face_started_cut_and_blind_cut_keep_their_semantics(self):
        guard=self.guard()
        guard.observe("sketch_start",{}, {"frame":{"originMm":[0,0,4],"normal":[0,0,1]}})
        self.assertFalse(guard.prepare({"cut":True,"end":"through_all"},True)[1])
        self.assertFalse(guard.prepare({"cut":True,"end":"blind","depthMm":2},True)[1])

    def test_unknown_geometry_multiple_bodies_and_document_switch_do_not_infer_cut(self):
        for event,args,payload in (("model_info",{}, {"bodies":[{},{}]}),("doc_new",{},{}),("doc_activate",{},{})):
            with self.subTest(event=event):
                guard=self.guard(); guard.observe(event,args,payload)
                self.assertFalse(guard.prepare({"cut":True,"end":"through_all"},True)[1])

    def test_no_through_request_or_different_plane_keeps_one_direction(self):
        guard=self.guard()
        self.assertFalse(guard.prepare({"cut":True,"end":"through_all"},False)[1])
        guard.observe("sketch_start",{}, {"frame":{"originMm":[0,0,0],"normal":[1,0,0]}})
        self.assertFalse(guard.prepare({"cut":True,"end":"through_all"},True)[1])

    def test_invalid_frame_cannot_trigger_a_correction(self):
        guard=self.guard()
        guard.observe("sketch_start",{}, {"frame":{"originMm":[0,0,0],"normal":[0,0,float('nan')]}})
        self.assertFalse(guard.prepare({"cut":True,"end":"through_all"},True)[1])


class ThroughCutFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_midplane_correction_reaches_the_native_tool_arguments(self):
        class FrameSession(FakeSession):
            async def call_tool(self,name,arguments=None):
                result=await super().call_tool(name,arguments)
                if name=='sketch_start':
                    result.content=[SimpleNamespace(type='text',text=json.dumps({'sketch':'Sketch1','frame':{'originMm':[0,0,0],'normal':[0,0,1]}}))]
                elif name=='feature_extrude':
                    result.content=[SimpleNamespace(type='text',text=json.dumps({'doc':'Disk','model':{'bodies':1}}))]
                return result
        async def offline(*,client,contents,config,**kwargs):
            return await client.aio.models.generate_content(model='offline',contents=contents,config=config),'offline',0
        steps=[{'tool':'doc_new','args':{'name':'Disk'}},
               {'tool':'sketch_start','args':{}},{'tool':'sketch_finish','args':{}},
               {'tool':'feature_extrude','args':{'end':'mid_plane','depthMm':8}},
               {'tool':'sketch_start','args':{}},{'tool':'sketch_finish','args':{}},
               {'tool':'feature_extrude','args':{'cut':True,'end':'through_all'}}]
        client=FakeClient([response_with_calls(function_call('cad_batch_execute',{'steps':steps}))])
        session=FrameSession()
        with patch.object(agent,'generate_with_tier_fallback',offline):
            _=[e async for e in agent.execute_cad_turn(client=client,session=session,gemini_tools=[],
                history=[agent.types.Content(role='user',parts=[agent.types.Part.from_text(text='Buat disk dengan lubang tembus')])],max_iterations=1)]
        cuts=[args for name,args in session.calls if name=='feature_extrude' and args.get('cut')]
        self.assertEqual(cuts[0]['end'],'through_all_both')


if __name__ == '__main__': unittest.main()
