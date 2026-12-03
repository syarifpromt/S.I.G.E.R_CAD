import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from capabilities import FAMILIES, capability_report
from prompts import select_tools_for_prompt


class CapabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1] / "cad-engine/src/SolidWorksMcp.Server/Tools"
        cls.names = set(re.findall(r'McpServerTool\(Name = "([^"]+)"', "\n".join(p.read_text(encoding="utf-8-sig") for p in root.glob("*.cs"))))
        cls.tools = [SimpleNamespace(name=n, description="") for n in cls.names]

    def test_requests_expose_relevant_native_tools_without_english_descriptions(self):
        for prompt, expected in (
            ("buat drawing dengan tampak potong", {"drw_view_section", "drw_dimensions_auto"}),
            ("buat rangka las", {"weldment_member", "weldment_finish"}),
            ("simulasi tegangan beban statik", {"sim_static", "sim_run"}),
            ("ganti nama konfigurasi", {"config_rename", "config_list"}),
            ("cek referensi file", {"doc_dependencies"}),
            ("ekspor STEP", {"model_export"}),
            ("buat surface", {"surface_knit", "surface_fill"}),
        ):
            with self.subTest(prompt=prompt):
                selected = {t.name for t in select_tools_for_prompt(self.tools, prompt)}
                self.assertTrue(expected <= selected, expected - selected)

    def test_simple_part_stays_compact(self):
        selected = {t.name for t in select_tools_for_prompt(self.tools, "buat balok 10x20x30 mm")}
        self.assertIn("feature_extrude", selected)
        self.assertNotIn("sim_run", selected)
        self.assertNotIn("drw_view_add", selected)
        self.assertNotIn("asm_bom", selected)

    def test_report_reflects_actual_runtime_not_static_claims(self):
        report = capability_report(["sim_run", "sim_run"])
        self.assertEqual(report["tool_count"], 1)
        self.assertEqual(next(f for f in report["families"] if f["id"] == "drawing")["status"], "unavailable")
        self.assertIn("motion", report["gaps"])

    def test_all_families_have_real_catalog_coverage(self):
        report = capability_report(self.names)
        self.assertEqual(len(report["families"]), len(FAMILIES))
        self.assertTrue(all(f["tools"] for f in report["families"]))
        self.assertIn("config_rename", self.names)
        self.assertIn("doc_dependencies", self.names)

    def test_missing_runtime_tools_are_never_invented(self):
        tools = [SimpleNamespace(name="doc_new", description="")]
        self.assertEqual(select_tools_for_prompt(tools, "simulasi tegangan"), tools)


class CapabilityEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_endpoint_reports_disconnected_catalog_without_connecting_cad(self):
        import json
        import server
        with patch.object(server.state, "mcp_tools", []), patch.object(server.state, "is_connected", False):
            response = await server.get_capabilities()
        report = json.loads(response.body)
        self.assertFalse(report["mcp_connected"])
        self.assertEqual(report["tool_count"], 0)
        self.assertTrue(all(f["status"] == "unavailable" for f in report["families"]))


if __name__ == "__main__":
    unittest.main()
