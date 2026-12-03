import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import orchestrator as agent
import server
from assembly_verification import assembly_check_issue
from assembly_workflow import normalize_component_analysis, assembly_phase_issue, unique_saved_components
from test_orchestrator_optimizations import FakeSession, function_call, response_with_calls, make_tool


class AssemblyAuditTests(unittest.IsolatedAsyncioTestCase):
    def test_read_only_retry_preserves_parts_saved_in_an_earlier_turn(self):
        messages = [{"role": "user", "text": "Buat ESP32"},
                    {"role": "assistant", "id": "failed", "tool_events": [
                        {"event": "tool_start", "data": {"tool": "doc_list", "step": 1}},
                        {"event": "tool_end", "data": {"tool": "doc_list", "step": 1, "is_error": False}},
                        {"event": "turn_summary", "data": {"status": "error"}},
                    ]}]
        report = normalize_component_analysis({"components": [{"name": "PCB", "quantity": 1}, {"name": "LED", "quantity": 1}]})
        context, _, _, preserve = server._build_retry_context(messages, "failed", assembly_mode="assembly",
            component_analysis=report, assembly_progress={"parts": [{"name": "PCB", "path": "PCB.SLDPRT"}]})
        self.assertTrue(preserve)
        self.assertIn("doc_new BOLEH", context)
        self.assertNotIn("Belum ada operasi perubahan CAD", context)

    def test_manifest_does_not_count_same_windows_file_more_than_once(self):
        parts = [{"path": "D:/Project/LED.SLDPRT", "name": "LED"},
                 {"path": "d:\\Project\\LED.sldprt", "name": "LED"},
                 {"path": "D:\\\\Project\\\\LED.SLDPRT", "name": "LED"}]
        self.assertEqual(len(unique_saved_components(parts)), 1)
        report = normalize_component_analysis({"components": [{"name": "LED", "quantity": 1}, {"name": "PCB", "quantity": 1}]})
        self.assertIn("1/2", assembly_phase_issue(report, parts))

    async def test_retry_can_build_only_missing_eleventh_type_then_create_assembly(self):
        report = normalize_component_analysis({"components": [{"name": f"Part{i}", "quantity": 1} for i in range(10)]
                                              + [{"name": "LED", "quantity": 1}]})
        saved = [{"name": f"Part{i}", "path": f"Part{i}.SLDPRT"} for i in range(10)]
        class Session(FakeSession):
            async def call_tool(self, name, arguments=None):
                result = await super().call_tool(name, arguments)
                if name == "model_info":
                    data = {"bodies": [{"type": "solid"}]}
                elif name == "doc_rebuild":
                    data = {"errors": []}
                elif name == "doc_save":
                    data = {"savedTo": "LED.SLDPRT", "document": {"title": "LED", "type": "part", "path": "LED.SLDPRT"}}
                else:
                    return result
                result.content = [SimpleNamespace(type="text", text=json.dumps(data))]
                return result
        session = Session()
        async def complete(**kwargs):
            return response_with_calls(
                function_call("doc_new", {"name": "LED", "type": "part"}),
                function_call("feature_extrude", {"depthMm": 1}),
                function_call("doc_rebuild", {}), function_call("model_info", {}),
                function_call("doc_save", {"mode": "inPlace"}),
                function_call("doc_new", {"name": "CompletedAssembly", "type": "assembly"}),
            ), "test", 0
        tools = [make_tool(n) for n in ("doc_new", "feature_extrude", "doc_rebuild", "model_info", "doc_save", "doc_list")]
        with patch.object(agent, "generate_with_tier_fallback", complete):
            events = [e async for e in agent.execute_cad_turn(client=[], session=session, gemini_tools=[], mcp_tools=tools,
                history=[agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Lanjutkan tanpa mengulang part")])],
                assembly_mode="assembly", component_analysis=report, assembly_progress={"parts": saved},
                retry_context="Tersisa LED", resume_existing_model=True, max_iterations=1)]
        self.assertEqual([a["name"] for n, a in session.calls if n == "doc_new"], ["LED", "CompletedAssembly"])
        progress = [e["data"] for e in events if e["event"] == "assembly_progress"][-1]
        self.assertEqual(len(progress["parts"]), 11)

    def test_before_assembly_reports_missing_component_phase_not_verification_tools(self):
        report = normalize_component_analysis({"components": [{"name": f"Part{i}", "quantity": 1} for i in range(11)]})
        parts = [{"name": f"Part{i}", "path": f"Part{i}.SLDPRT"} for i in range(10)]
        issue = assembly_phase_issue(report, parts)
        self.assertIn("10/11", issue)
        self.assertIn("doc_new", issue)
        for tool in ("asm_component_list", "asm_mate_list", "asm_interference", "asm_bom", "asm_explode"):
            self.assertNotIn(tool, issue)
        issue = assembly_phase_issue(report, parts + [{"name": "LED", "path": "LED.SLDPRT"}])
        self.assertIn("type='assembly'", issue)

    def test_retry_reopens_missing_part_stage_and_removes_obsolete_optional_requirement(self):
        tasks = [{"id": "board", "title": "PCB", "status": "done"},
                 {"id": "parts", "title": "SMD components", "status": "done"},
                 {"id": "assembly", "title": "Perakitan Assembly, Verifikasi Tabrakan, BOM & Explode", "status": "error"}]
        messages = [{"role": "user", "text": "Buat ESP32"}, {"role": "assistant", "id": "failed", "tool_events": [
            {"event": "tool_start", "data": {"tool": "doc_new", "step": 1}},
            {"event": "tool_end", "data": {"tool": "doc_new", "step": 1, "is_error": False, "result": "Created part"}},
            {"event": "plan_update", "data": {"tasks": tasks}}, {"event": "turn_summary", "data": {"status": "error"}},
        ]}]
        report = normalize_component_analysis({"components": [{"name": f"Part{i}", "quantity": 1} for i in range(11)]})
        parts = [{"name": f"Part{i}", "path": f"Part{i}.SLDPRT"} for i in range(10)]
        context, resumed, _, preserve = server._build_retry_context(messages, "failed", assembly_mode="assembly",
            component_analysis=report, assembly_progress={"parts": parts})
        self.assertTrue(preserve)
        self.assertEqual([t["status"] for t in resumed], ["done", "in_progress", "pending"])
        self.assertNotIn("BOM", resumed[-1]["title"])
        self.assertIn("doc_new BOLEH", context)
        self.assertNotIn("jangan panggil doc_new", context)
        self.assertIn("10/11", context)

    async def test_retry_registers_native_in_place_save_without_recreating_part(self):
        class Session(FakeSession):
            async def call_tool(self, name, arguments=None):
                result = await super().call_tool(name, arguments)
                if name == "doc_save":
                    result.content = [SimpleNamespace(type="text", text=json.dumps({
                        "doc": "LED", "savedTo": "LED.SLDPRT", "document": {"type": "part", "title": "LED", "path": "LED.SLDPRT"},
                    }))]
                return result
        session = Session()
        async def complete(**kwargs):
            self.assertIn("ATURAN RETRY ASSEMBLY", kwargs["config"].system_instruction)
            self.assertNotIn("ATURAN RETRY CAD:", kwargs["config"].system_instruction)
            return response_with_calls(function_call("doc_save", {"mode": "inPlace"})), "test", 0
        with patch.object(agent, "generate_with_tier_fallback", complete):
            events = [e async for e in agent.execute_cad_turn(client=[], session=session, gemini_tools=[],
                mcp_tools=[make_tool("doc_save"), make_tool("doc_list")],
                history=[agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Lanjutkan")])],
                assembly_mode="assembly", resume_existing_model=True, retry_context="Lanjutkan part LED", max_iterations=1)]
        progress = next(e["data"] for e in events if e["event"] == "assembly_progress")
        self.assertEqual(progress["parts"], [{"name": "LED", "path": "LED.SLDPRT"}])
        self.assertNotIn("doc_new", [n for n, _ in session.calls])
    async def run_case(self, provider, collision=False, repair=False):
        class Session(FakeSession):
            async def call_tool(self, name, arguments=None):
                result = await super().call_tool(name, arguments)
                if name == "asm_component_move" and repair:
                    self.collision = False
                data = {"doc": "AuditAssembly"}
                if name == "doc_list":
                    data = {"documents": [{"title": "AuditAssembly", "type": "assembly", "active": True}]}
                elif name == "asm_component_list":
                    data.update(total=9, components=[{"name": f"P{i}", "suppression": "resolved", "constrained": "fully"} for i in range(9)])
                elif name == "asm_mate_list":
                    data.update(total=8, inError=0, mates=[{"name": f"Mate{i}"} for i in range(8)])
                elif name == "asm_interference":
                    data.update(count=1 if self.collision else 0,
                                interferences=[{"components": ["PCB-1", "USB-1"], "volumeMm3": 26.1}] if self.collision else [])
                elif name == "doc_rebuild":
                    data["errors"] = []
                elif name == "asm_explode":
                    data.update(view="Exploded View1", exploded=False)
                result.content = [SimpleNamespace(type="text", text=json.dumps(data))]
                return result
        session = Session()
        session.collision = collision
        plan = [{"id": "parts", "title": "Part selesai", "status": "done"},
                {"id": "assembly", "title": "Assembly dan verifikasi", "status": "done"}]
        initial = [function_call("doc_list", {}),
                   function_call("doc_rebuild", {}), function_call("doc_save", {"mode": "inPlace"}),
                   function_call("view_screenshot", {}), function_call("update_task_plan", {"tasks": plan})]
        correction = [function_call("asm_component_move", {"component": "USB-1", "translateMm": [22, 1.6, 0], "absolute": True}),
                      function_call("doc_rebuild", {}), function_call("doc_save", {"mode": "inPlace"}),
                      function_call("update_task_plan", {"tasks": plan})]
        replies = iter([initial, correction if repair else [], [], [], []])
        received = []
        async def complete(**kwargs):
            received.append(kwargs)
            calls = next(replies, [])
            if provider == "gemini":
                return response_with_calls(*calls), "test", 0
            tc = [SimpleNamespace(id=f"c{i}", function=SimpleNamespace(name=c.name, arguments=json.dumps(c.args))) for i,c in enumerate(calls)]
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=tc))]), "test", 0
        tools = [make_tool(n) for n in ("doc_list", "doc_rebuild", "doc_save", "view_screenshot",
                 "asm_component_move", "asm_component_list", "asm_mate_list", "asm_interference", "asm_bom", "asm_explode")]
        report = normalize_component_analysis({"components": [{"name": "Part", "quantity": 9}]})
        history = [agent.types.Content(role="user", parts=[agent.types.Part.from_text(text="Lanjutkan assembly ESP32 yang sudah dibuat")])]
        with patch.object(agent, "generate_with_tier_fallback", complete), patch.object(agent, "generate_openai_completion", complete):
            events = [e async for e in agent.execute_cad_turn(client=[], session=session, gemini_tools=[], mcp_tools=tools,
                history=history, provider=provider, assembly_mode="assembly", component_analysis=report,
                resume_existing_model=True, max_iterations=5)]
        return session, events, received

    async def test_omitted_checks_are_run_automatically_on_both_provider_paths(self):
        for provider in ("gemini", "ninerouter"):
            with self.subTest(provider=provider):
                session, events, _ = await self.run_case(provider)
                called = [n for n, _ in session.calls]
                for name in ("asm_component_list", "asm_mate_list", "asm_interference"):
                    self.assertIn(name, called)
                self.assertNotIn("asm_bom", called)
                self.assertNotIn("asm_explode", called)
                self.assertEqual(events[-1]["data"]["status"], "completed")

    async def test_collision_prevents_all_done_and_model_can_repair_then_finish(self):
        session, events, _ = await self.run_case("ninerouter", collision=True, repair=True)
        plans = [e["data"]["tasks"] for e in events if e["event"] == "plan_update"]
        self.assertTrue(any(p[-1]["status"] == "in_progress" for p in plans))
        self.assertEqual(events[-1]["data"]["status"], "completed")
        self.assertGreaterEqual(sum(n == "asm_interference" for n, _ in session.calls), 2)

    async def test_persistent_collision_reports_pair_and_does_not_show_all_done(self):
        _, events, _ = await self.run_case("gemini", collision=True)
        self.assertEqual(events[-1]["data"]["status"], "error")
        errors = " ".join(e["data"].get("error", "") for e in events if e["event"] == "error")
        self.assertIn("USB-1", errors)
        self.assertIn("26.1", errors)
        plan = [e["data"]["tasks"] for e in events if e["event"] == "plan_update"][-1]
        self.assertEqual(plan[-1]["status"], "error")
        self.assertEqual(plan[0]["status"], "done")

    def test_malformed_or_partial_results_do_not_pass(self):
        self.assertIsNotNone(assembly_check_issue("asm_interference", {}))
        self.assertIsNotNone(assembly_check_issue("asm_mate_list", {"mates": [], "inError": 1}))
        self.assertIsNotNone(assembly_check_issue("asm_component_list", {"components": [], "total": 9}, 9))

    def test_retry_reopens_final_stage_and_recovers_original_instruction(self):
        messages = [{"role": "user", "text": "buatkan saya esp32"},
                    {"role": "user", "text": "[Konfirmasi Desain]\nAssembly: Ya"},
                    {"id": "failed", "role": "assistant", "tool_events": [
                        {"event": "plan_update", "data": {"tasks": [{"id": "p", "title": "Parts", "status": "done"},
                                                                     {"id": "a", "title": "Assembly", "status": "done"}]}},
                        {"event": "turn_summary", "data": {"status": "error"}},
                    ]}]
        context, tasks, source, _ = server._build_retry_context(messages, "failed")
        self.assertEqual(source["text"], "buatkan saya esp32")
        self.assertEqual([t["status"] for t in tasks], ["done", "in_progress"])


if __name__ == "__main__":
    unittest.main()
