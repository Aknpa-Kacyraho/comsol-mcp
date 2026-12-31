"""工具面（15 个工具的 schema / annotations）与合并后 action 分发的离线测试。

在项目根目录运行 python -B -m unittest discover -s tests -p test_tool_surface.py。
"""

import asyncio
import json
import unittest
from unittest.mock import Mock, patch

import comsol_mcp.server as s

EXPECTED_TOOLS = {
    "comsol_session",
    "comsol_model",
    "comsol_inspect",
    "comsol_geometry",
    "comsol_material",
    "comsol_physics",
    "comsol_mesh",
    "comsol_study",
    "comsol_solve",
    "comsol_diagnose",
    "comsol_params",
    "comsol_results",
    "comsol_help",
    "comsol_python",
    "comsol_desktop",
}


class ToolSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = [t.model_dump(by_alias=True, exclude_none=True) for t in asyncio.run(s.mcp.list_tools())]
        cls.by_name = {t["name"]: t for t in cls.tools}

    def test_fifteen_disjoint_tools(self):
        self.assertEqual(set(self.by_name), EXPECTED_TOOLS)
        self.assertEqual(len(self.tools), 15)

    def test_every_tool_has_title_description_and_annotations(self):
        for name, tool in self.by_name.items():
            self.assertTrue((tool.get("description") or "").strip(), name)
            self.assertTrue(tool.get("title"), name)
            annotations = tool.get("annotations") or {}
            for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIsInstance(annotations.get(hint), bool, f"{name}:{hint}")
            if annotations["readOnlyHint"]:
                self.assertFalse(annotations["destructiveHint"], name)

    def test_every_parameter_has_schema_description(self):
        for name, tool in self.by_name.items():
            props = tool["inputSchema"].get("properties", {})
            missing = [key for key, value in props.items() if not value.get("description")]
            self.assertEqual(missing, [], name)


class Dispatchers(unittest.TestCase):
    def test_session_unknown_action(self):
        data = json.loads(s.comsol_session(action="bogus"))
        self.assertIn("status/start/stop", data["error"])

    def test_results_action_validation(self):
        self.assertIn("eval/plot/export/report", json.loads(s.comsol_results(action="bogus"))["error"])
        self.assertIn("expression", json.loads(s.comsol_results(action="eval"))["error"])
        self.assertIn("file", json.loads(s.comsol_results(action="export", expression="T"))["error"])

    def test_model_dispatch_validation(self):
        self.assertIn("path", json.loads(s.comsol_model(action="open"))["error"])
        self.assertIn("name", json.loads(s.comsol_model(action="use"))["error"])

    def test_model_open_new_use_save_route_to_impls(self):
        with patch.object(s, "_model_open", return_value='{"opened":1}') as opened, patch.object(
            s, "_model_save", return_value='{"saved":1}'
        ) as saved, patch.object(s, "_model_use", return_value='{"used":1}') as used:
            s.comsol_model(action="open", path="x.mph")
            opened.assert_called_once_with("x.mph", False, "")
            s.comsol_model(action="new", name="demo")
            opened.assert_called_with("", True, "demo")
            s.comsol_model(action="use", name="demo")
            used.assert_called_once_with("demo")
            s.comsol_model(action="save", path="out.mph", version=True, backup=False)
            saved.assert_called_once_with("out.mph", False, True)

    def test_help_topic_and_kind_modes(self):
        topics = json.loads(s.comsol_help(topic="no-such-topic"))
        self.assertIn("datasets", topics["topics"])
        cheat = json.loads(s.comsol_help(topic="datasets"))
        self.assertIn("comsol_inspect", cheat["cheatsheet"])
        with patch.object(s, "_properties_job", return_value={"kind": "material", "properties": []}) as job:
            data = json.loads(s.comsol_help(kind="material", tag="mat1"))
        job.assert_called_once_with("material", "", "", "mat1", "", "def")
        self.assertEqual(data["kind"], "material")

    def test_geometry_routes_selection_actions(self):
        with patch.object(s, "_need_model", return_value=Mock()), patch.object(
            s, "_selection_job", return_value={"selection": "sel_1"}
        ) as job:
            data = json.loads(
                s.comsol_geometry(action="create_selection", tag="left", selection_type="Box", box=[0, 1, 0, 1])
            )
        self.assertEqual(job.call_args.args[0], "create")
        self.assertEqual(job.call_args.args[2], "left")
        self.assertEqual(data["selection"], "sel_1")

    def test_study_routes_sweep_actions(self):
        with patch.object(s, "_need_model", return_value=Mock()), patch.object(
            s, "_sweep_job", return_value={"study": "std1", "parameters": ["L"]}
        ) as job:
            data = json.loads(s.comsol_study(action="sweep_add", study="std1", parameters=["L"], values=["0.1 0.2"]))
        job.assert_called_once_with("add", "std1", ["L"], ["0.1 0.2"])
        self.assertEqual(data["parameters"], ["L"])

    def test_inspect_datasets_section(self):
        model = Mock()
        model.java = Mock()
        model.java.result.return_value.dataset.return_value.tags.return_value = []
        model.java.sol.return_value.tags.return_value = []
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_inspect(section="datasets"))
            bad = json.loads(s.comsol_inspect(section="bogus"))
        self.assertEqual(data, {"datasets": []})
        self.assertIn("all/datasets", bad["error"])

    def test_desktop_unknown_action(self):
        self.assertIn("launch/screenshot", json.loads(s.comsol_desktop(action="bogus"))["error"])


if __name__ == "__main__":
    unittest.main()
