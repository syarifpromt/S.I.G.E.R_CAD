import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import orchestrator as agent
from assembly_autosave import select_assembly_document
from assembly_workflow import normalize_component_analysis
from test_orchestrator_optimizations import function_call, response_with_calls, make_tool


class AssemblySaveTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, root, *, provider="gemini", existing=None, manual=False,
                       fail=False, empty=False, missing=False, wrong_result=False, stop=False,
                       late_change=False, fail_after_first=False):
        folder = Path(root) / "project"
        folder.mkdir(exist_ok=True)
        stop_event = asyncio.Event()
        class Session:
            def __init__(self):
                self.calls = []
                self.path = str(existing) if existing else None
                self.title = "Gearbox_AI"
                self.dirty = True
            def document(self):
                return {"handle": "D7", "title": self.title, "type": "assembly", "path": self.path,
                        "dirty": self.dirty, "target": True, "active": False, "access": "owned"}
            async def call_tool(self, name, arguments=None):
                args = dict(arguments or {})
                self.calls.append((name, args))
                data = {"doc": self.title}
                error = False
                if name == "doc_list":
                    data = {"active": "UnrelatedPart", "target": self.title, "documents": [
                        {"handle": "D1", "title": "UnrelatedPart", "type": "part", "active": True, "access": "foreign"}, self.document()]}
                elif name == "doc_rebuild":
                    data["errors"] = []
                elif name == "asm_component_list":
                    data.update(total=2, components=[{"name": n, "suppression": "resolved", "constrained": "fully"} for n in ("Housing", "Shaft")])
                elif name == "asm_mate_list":
                    data.update(total=1, inError=0, mates=[{"name": "Coincident1"}])
                elif name == "asm_interference":
                    data.update(count=0, interferences=[])
                    if stop:
                        stop_event.set()
                elif name == "asm_component_move":
                    self.dirty = True
                elif name == "doc_save":
                    if fail or (fail_after_first and sum(n == "doc_save" for n, _ in self.calls) > 1):
                        error, data = True, {"error": "Disk tidak dapat ditulis"}
                    else:
                        destination = Path(args.get("path") or self.path or str(Path(root) / "outside.SLDASM"))
                        if not missing:
                            destination.write_bytes(b"" if empty else b"fake assembly saved by mock")
                        self.path = str(destination)
                        self.title = destination.name
                        self.dirty = False
                        data = {"doc": self.title, "savedTo": str(destination), "document": self.document()}
                        if wrong_result:
                            data["savedTo"] = str(Path(root) / "wrong.SLDASM")
                return SimpleNamespace(is_error=error, content=[SimpleNamespace(type="text", text=json.dumps(data))])
        session = Session()
        plan = [{"id": "parts", "title": "Komponen selesai", "status": "done"},
                {"id": "assembly", "title": "Assembly selesai", "status": "done"}]
        calls = [function_call("doc_list", {})]
        if manual:
            calls.append(function_call("doc_save", {"mode": "inPlace"}))
        calls += [function_call("update_task_plan", {"tasks": plan})]
        replies = iter([calls, [function_call("asm_component_move", {"component": "Shaft", "translateMm": [1, 0, 0]}),
                               function_call("doc_rebuild", {}), function_call("view_screenshot", {}),
                               function_call("update_task_plan", {"tasks": plan})]] if late_change else [calls])
        async def complete(**kwargs):
            batch = next(replies, [])
            if provider == "gemini":
                return response_with_calls(*batch), "test", 0
            tools = [SimpleNamespace(id=f"c{i}", function=SimpleNamespace(name=c.name, arguments=json.dumps(c.args))) for i, c in enumerate(batch)]
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=tools))]), "test", 0
        tools = [make_tool(n) for n in ("doc_list", "doc_save", "doc_rebuild", "asm_component_list", "asm_mate_list", "asm_interference", "asm_component_move", "view_screenshot")]
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Selesaikan assembly gearbox yang telah dibuat")])]
        with patch.object(agent, "generate_with_tier_fallback", complete), patch.object(agent, "generate_openai_completion", complete):
            events = [e async for e in agent.execute_cad_turn(client=[], session=session, gemini_tools=[], mcp_tools=tools,
                history=history, project_folder=str(folder), provider=provider, assembly_mode="assembly",
                component_analysis=normalize_component_analysis({"components": [{"name": "Housing", "quantity": 1}, {"name": "Shaft", "quantity": 1}]}),
                resume_existing_model=True, max_iterations=4, stop_event=stop_event)]
        return folder, session, events

    async def test_auto_saves_without_ai_save_call_on_both_provider_paths(self):
        for provider in ("gemini", "ninerouter"):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as root:
                folder, session, events = await self.run_case(root, provider=provider)
                saves = [args for tool, args in session.calls if tool == "doc_save"]
                self.assertEqual(len(saves), 1)
                self.assertEqual(saves[0]["doc"], "D7")
                self.assertEqual(Path(saves[0]["path"]), folder / "Gearbox_AI.SLDASM")
                self.assertIs(saves[0]["overwrite"], False)
                done = events[-1]["data"]
                self.assertEqual(done["status"], "completed")
                self.assertEqual(Path(done["saved_part"]["path"]), folder / "Gearbox_AI.SLDASM")
                self.assertGreater(Path(done["saved_part"]["path"]).stat().st_size, 0)
                saved_index = next(i for i, e in enumerate(events) if e["event"] == "autosave")
                done_index = next(i for i, e in enumerate(events) if e["event"] == "plan_update" and all(t["status"] == "done" for t in e["data"]["tasks"]))
                self.assertLess(saved_index, done_index)
                self.assertFalse(any(n in {"doc_new", "asm_bom", "asm_explode"} for n, _ in session.calls))

    async def test_manual_save_outside_project_does_not_skip_project_autosave(self):
        with tempfile.TemporaryDirectory() as root:
            folder, session, events = await self.run_case(root, manual=True)
            saves = [args for tool, args in session.calls if tool == "doc_save"]
            self.assertEqual(len(saves), 2)
            self.assertEqual(saves[-1]["doc"], "D7")
            self.assertEqual(Path(events[-1]["data"]["saved_part"]["path"]).parent, folder)
            self.assertEqual(events[-1]["data"]["status"], "completed")

    async def test_existing_assembly_is_updated_in_place(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "project"
            folder.mkdir()
            saved = folder / "Gearbox_AI.SLDASM"
            saved.write_bytes(b"previous model")
            _, session, events = await self.run_case(root, existing=saved)
            saves = [a for n, a in session.calls if n == "doc_save"]
            self.assertEqual(saves, [{"doc": "D7", "mode": "inPlace"}])
            self.assertEqual(events[-1]["data"]["status"], "completed")

    async def test_name_collision_preserves_unrelated_existing_file(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "project"
            folder.mkdir()
            old = folder / "Gearbox_AI.SLDASM"
            old.write_bytes(b"keep existing")
            _, _, events = await self.run_case(root)
            self.assertEqual(old.read_bytes(), b"keep existing")
            self.assertEqual(events[-1]["data"]["saved_part"]["filename"], "Gearbox_AI_2.SLDASM")

    async def test_save_failures_block_completion_and_all_done_plan(self):
        for problem in ("fail", "empty", "missing", "wrong_result"):
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as root:
                _, _, events = await self.run_case(root, **{problem: True})
                self.assertNotEqual(events[-1]["data"]["status"], "completed")
                self.assertTrue(any(e["event"] == "autosave_error" for e in events))
                self.assertFalse(any(e["event"] == "autosave" for e in events))
                self.assertIs(events[-1]["data"]["assembly_saved"], False)
                self.assertIn("Coba lagi", events[-1]["data"]["text"])
                self.assertNotIn("Model disimpan sebagai hasil", events[-1]["data"]["text"])
                plans = [e["data"]["tasks"] for e in events if e["event"] == "plan_update"]
                self.assertTrue(plans)
                self.assertFalse(all(t["status"] == "done" for t in plans[-1]))

    async def test_stop_before_saving_never_writes_an_assembly(self):
        with tempfile.TemporaryDirectory() as root:
            _, session, events = await self.run_case(root, stop=True)
            self.assertFalse(any(n == "doc_save" for n, _ in session.calls))
            self.assertEqual(events[-1]["data"]["status"], "stopped")

    async def test_changes_after_first_save_require_a_new_save(self):
        with tempfile.TemporaryDirectory() as root:
            _, session, events = await self.run_case(root, late_change=True)
            saves = [a for n, a in session.calls if n == "doc_save"]
            self.assertEqual(len(saves), 2)
            self.assertEqual(saves[-1], {"doc": "D7", "mode": "inPlace"})
            self.assertIs(events[-1]["data"]["assembly_saved"], True)
            self.assertEqual(events[-1]["data"]["status"], "completed")

    async def test_failed_resave_clears_previous_success_receipt(self):
        with tempfile.TemporaryDirectory() as root:
            _, _, events = await self.run_case(root, late_change=True, fail_after_first=True)
            self.assertTrue(any(e["event"] == "autosave" for e in events))
            self.assertIs(events[-1]["data"]["assembly_saved"], False)
            self.assertIsNone(events[-1]["data"]["saved_part"])
            self.assertNotEqual(events[-1]["data"]["status"], "completed")
            self.assertNotIn("Tersimpan:", events[-1]["data"]["text"])

    def test_known_assembly_cannot_fall_back_to_another_open_assembly(self):
        doc = {"handle": "D7", "title": "OtherAssembly", "type": "assembly", "active": True}
        self.assertIsNone(select_assembly_document({"documents": [doc]}, "RequestedAssembly"))
        self.assertEqual(select_assembly_document({"documents": [doc]}, "D7"), doc)

    def test_target_assembly_wins_over_unrelated_active_assembly(self):
        active = {"handle": "D1", "title": "UserAssembly", "type": "assembly", "active": True}
        target = {"handle": "D7", "title": "Gearbox", "type": "assembly", "target": True}
        self.assertEqual(select_assembly_document({"documents": [active, target]}), target)


if __name__ == "__main__":
    unittest.main()
