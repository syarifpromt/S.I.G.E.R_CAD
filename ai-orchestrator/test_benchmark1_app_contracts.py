import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import server


class InspectionContracts(unittest.IsolatedAsyncioTestCase):
    async def test_inspection_uses_native_arguments_and_pins_document(self):
        await self.inspect_case(False)

    async def test_native_inspection_error_returns_502_without_broken_artifact(self):
        await self.inspect_case(True)

    async def inspect_case(self,failed):
        try:import httpx
        except ImportError:import httpx2 as httpx
        calls=[]
        async def call(name,arguments=None):
            args=arguments or {};calls.append((name,args))
            allowed={'model_info':{'doc'},'feature_list':{'doc','includeSystem'},
                     'view_screenshot':{'doc','view','maxSizePx','zoomToFit'}}
            if name in allowed:self.assertFalse(set(args)-allowed[name],(name,args))
            if name not in ('sw_status','doc_list'):self.assertEqual(args.get('doc'),'D42')
            data={'targetDocument':'Other'} if name=='sw_status' else {'doc':'D42','valid':True}
            return SimpleNamespace(is_error=failed and name=='model_info',
                content=[SimpleNamespace(type='text',text=json.dumps(data))])
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            for key,value in [('is_busy',False),('is_connected',True),('session',SimpleNamespace(call_tool=call))]:
                stack.enter_context(patch.object(server.state,key,value))
            out=Path(folder)/'inspection'
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app),base_url='http://localhost') as client:
                response=await client.post('/api/cad/inspect',json={'doc':'D42','out_dir':str(out),'tag':'case'})
            self.assertEqual(response.status_code,502 if failed else 200)
            if failed:self.assertFalse(out.exists())
            else:
                self.assertEqual(len([c for c in calls if c[0]=='view_screenshot']),6)
                self.assertTrue((out/'brep_inspection_case.json').is_file())


class ReloadContracts(unittest.TestCase):
    def test_first_request_after_source_change_loads_new_exports(self):
        import siger_v5
        self.assertGreater(server._LAST_V5_MTIME,0)
        old=server.execute_v5_cad_turn
        new_exec=lambda **kwargs:None
        new_route=lambda **kwargs:True
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root=Path(folder);(root/'siger_v5').mkdir();f=root/'siger_v5'/'changed.py';f.write_text('# changed')
            os.utime(f,(2,2))
            for key,value in [('BASE_DIR',root),('_LAST_V5_MTIME',1),('_V5_MODULE_ORDER',('siger_v5.pipeline',)),
                              ('execute_v5_cad_turn',old),('_DEFAULT_EXECUTE_V5_CAD_TURN',old)]:
                stack.enter_context(patch.object(server,key,value))
            stack.enter_context(patch.object(siger_v5,'execute_v5_cad_turn',new_exec))
            stack.enter_context(patch.object(siger_v5,'should_route_to_v5',new_route))
            reload_mock=stack.enter_context(patch.object(server.importlib,'reload'))
            route,execute=server._maybe_reload_v5_modules()
            self.assertIs(execute,new_exec);self.assertIs(route,new_route)
            self.assertEqual(server._LAST_V5_MTIME,2)
            reload_mock.assert_called_once()


if __name__=='__main__':unittest.main()
