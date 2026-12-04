import asyncio
import json
import tempfile
import unittest
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import server
import orchestrator
from storage import ProjectStorage


class RuntimeRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.store = ProjectStorage(root / 'sessions.json')
        self.store.set_active_project_folder(str(root))
        self.chat = self.store.create_chat(str(root))
        self.stack.enter_context(patch.object(server, 'storage', self.store))
        for name, value in [('is_busy', False), ('folder_picker_open', False),
                            ('active_turn_cancel', None), ('session', object()), ('is_connected', True),
                            ('_mcp_owner_task', None), ('_mcp_owner_stop', None),
                            ('mcp_session_cm', None), ('mcp_client_cm', None)]:
            self.stack.enter_context(patch.object(server.state, name, value))
        self.stack.enter_context(patch.object(server.state, '_mcp_connect_lock', asyncio.Lock()))

    async def response(self):
        return await server.stream_chat(chat_id=self.chat['id'], message='Buat pelat 40 mm',
            design_answers=None, prompt=None, tier='medium', provider='gemini', model=None,
            retry_from_message_id=None, assembly_mode=None, assembly_followup=None, images=None)

    async def test_closing_stream_at_yield_releases_busy_and_records_partial_progress(self):
        async def turn(**kwargs):
            yield {'event': 'tool_start', 'data': {'tool': 'feature_extrude', 'step': 1}}
            yield {'event': 'done', 'data': {'status': 'completed', 'text': 'Done'}}
        self.stack.enter_context(patch.object(server, 'execute_cad_turn', turn))
        response = await self.response()
        cancel = server.state.active_turn_cancel
        await anext(response.body_iterator)
        await response.body_iterator.aclose()
        self.assertFalse(server.state.is_busy)
        self.assertIsNone(server.state.active_turn_cancel)
        self.assertTrue(cancel.is_set())
        final = self.chat['messages'][-1]
        self.assertEqual(final['role'], 'assistant')
        summary = next(e['data'] for e in final['tool_events'] if e['event'] == 'turn_summary')
        self.assertEqual(summary['status'], 'stopped')
        self.assertEqual(summary['tools_called'], 1)

    async def test_closing_during_fallback_done_also_releases_busy(self):
        async def turn(**kwargs):
            if False:
                yield
        self.stack.enter_context(patch.object(server, 'execute_cad_turn', turn))
        response = await self.response()
        receipt = await anext(response.body_iterator)
        self.assertEqual(receipt['event'], 'done')
        await response.body_iterator.aclose()
        self.assertFalse(server.state.is_busy)
        self.assertIsNone(server.state.active_turn_cancel)

    async def test_connection_failing_before_first_event_releases_the_turn(self):
        async def turn(**kwargs):
            raise AssertionError('CAD must not start when the HTTP headers cannot be sent')
            yield
        async def receive():
            await asyncio.Event().wait()
        async def send(message):
            raise OSError('Client closed before headers')
        self.stack.enter_context(patch.object(server, 'execute_cad_turn', turn))
        response = await self.response()
        cancel = server.state.active_turn_cancel
        with self.assertRaises(OSError):
            await response({'type': 'http', 'method': 'POST'}, receive, send)
        self.assertFalse(server.state.is_busy)
        self.assertIsNone(server.state.active_turn_cancel)
        self.assertTrue(cancel.is_set())

    async def test_reconnecting_mcp_does_not_cancel_the_new_turn(self):
        @asynccontextmanager
        async def transport(*args, **kwargs):
            yield (object(), object())
        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def initialize(self): pass
            async def list_tools(self): return SimpleNamespace(tools=[])
        cancel = asyncio.Event()
        server.state.active_turn_cancel = cancel
        server.state.is_connected = False
        server.state.session = None
        self.stack.enter_context(patch.object(server, 'stdio_client', transport))
        self.stack.enter_context(patch.object(server, 'ClientSession', lambda *args: Session()))
        self.assertTrue(await server.try_connect_mcp())
        try:
            self.assertFalse(cancel.is_set())
        finally:
            await server.close_mcp_connection()
        self.assertTrue(cancel.is_set())

    async def test_simultaneous_state_poll_and_prompt_share_one_mcp_connection(self):
        transports = []
        @asynccontextmanager
        async def transport(*args, **kwargs):
            transports.append(object())
            yield (object(), object())
        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def initialize(self): await asyncio.sleep(0.02)
            async def list_tools(self): return SimpleNamespace(tools=[])
        server.state.is_connected = False
        server.state.session = None
        self.stack.enter_context(patch.object(server, 'stdio_client', transport))
        self.stack.enter_context(patch.object(server, 'ClientSession', lambda *args: Session()))
        try:
            self.assertEqual(await asyncio.gather(server.try_connect_mcp(), server.try_connect_mcp()), [True, True])
            self.assertEqual(len(transports), 1)
        finally:
            await server.close_mcp_connection()

    async def test_current_message_is_retained_as_the_chat_objective(self):
        async def turn(**kwargs):
            yield {'event': 'done', 'data': {'status': 'completed', 'text': 'Done'}}
        self.stack.enter_context(patch.object(server, 'execute_cad_turn', turn))
        response = await self.response()
        _ = [event async for event in response.body_iterator]
        self.assertIn('Tujuan: Buat pelat 40 mm', self.chat['memo'])

    async def test_material_omission_stays_omitted_on_the_next_continuation(self):
        memo = orchestrator.build_compact_chat_memo(previous_memo='Material: diminta', user_prompt='Tidak perlu material')
        continued = orchestrator.build_compact_chat_memo(previous_memo=memo, user_prompt='lanjutkan')
        self.assertIn('Material: tidak diminta', memo)
        self.assertIn('Material: tidak diminta', continued)

    async def test_memo_cannot_claim_a_failed_material_assignment_succeeded(self):
        events = [{'event': 'tool_start', 'data': {'tool': 'material_set', 'step': 3, 'args': {'material': 'AISI 304'}}},
                  {'event': 'tool_end', 'data': {'tool': 'material_set', 'step': 3, 'is_error': True}}]
        memo = orchestrator.build_compact_chat_memo(user_prompt='Gunakan material AISI 304', tool_events=events)
        self.assertIn('Material: diminta', memo)
        self.assertNotIn('terpasang', memo)
        events[-1]['data']['is_error'] = False
        self.assertIn('Material: terpasang AISI 304', orchestrator.build_compact_chat_memo(
            user_prompt='Gunakan material AISI 304', tool_events=events))

    async def test_lock_files_do_not_become_cad_inputs(self):
        folder = Path(self.store.get_active_project_folder())
        (folder / 'Plate.SLDPRT').write_bytes(b'model')
        (folder / '~$Plate.SLDPRT').write_bytes(b'lock')
        self.assertEqual([f['name'] for f in self.store.list_project_sldprt_files()], ['Plate.SLDPRT'])
        self.assertNotIn('~$', self.store.get_project_context_summary())

    async def test_chat_cannot_be_deleted_during_an_active_design(self):
        server.state.is_busy = True
        with self.assertRaises(server.HTTPException) as error:
            await server.delete_chat(self.chat['id'])
        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNotNone(self.store.get_chat(self.chat['id']))

    async def test_new_text_design_and_its_retry_cannot_reuse_an_old_drawing(self):
        folder = Path(self.store.get_active_project_folder())
        uploads = folder / 'uploads'
        uploads.mkdir()
        (uploads / 'old.png').write_bytes(b'previous-design-image')
        self.stack.enter_context(patch.object(server, 'UPLOADS_DIR', uploads))
        self.store.add_message(self.chat['id'], role='user', text='Buat roda dari gambar',
                               images=['/cache/uploads/old.png'])
        captured = []
        async def turn(**kwargs):
            captured.append(kwargs)
            yield {'event': 'done', 'data': {'status': 'error', 'text': 'Offline recovery fixture'}}
        self.stack.enter_context(patch.object(server, 'execute_cad_turn', turn))
        response = await self.response()
        _ = [event async for event in response.body_iterator]
        first_user_id = self.chat['messages'][-2]['id']
        self.assertEqual(self.chat['design_start_message_id'], first_user_id)
        response = await server.stream_chat(chat_id=self.chat['id'], message='lanjutkan', design_answers=None,
            prompt=None, tier='medium', provider='gemini', model=None, retry_from_message_id=None,
            assembly_mode=None, assembly_followup=None, images=None)
        _ = [event async for event in response.body_iterator]
        for call in captured:
            self.assertFalse(call['has_images'])
            self.assertFalse(any(part.inline_data for content in call['history'] for part in content.parts or []))
        retry_text = '\n'.join(p.text for c in captured[-1]['history'] for p in c.parts or [] if p.text)
        self.assertNotIn('Buat roda dari gambar', retry_text)


if __name__ == '__main__':
    unittest.main()
