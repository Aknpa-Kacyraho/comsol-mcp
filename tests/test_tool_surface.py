"""工具面（27 个工具的 schema / annotations）与工具路由的离线测试。

在项目根目录运行 python -B -m unittest discover -s tests -p test_tool_surface.py。
"""

import asyncio
import json
import unittest
from unittest.mock import Mock, patch

import comsol_mcp.server as s

EXPECTED_TOOLS = {
    "comsol_status",
    "comsol_start",
    "comsol_stop",
    "comsol_open",
    "comsol_save",
    "comsol_model",
    "comsol_inspect",
    "comsol_datasets",
    "comsol_geometry",
    "comsol_selection",
    "comsol_material",
    "comsol_physics",
    "comsol_mesh",
    "comsol_study",
    "comsol_sweep",
    "comsol_params",
    "comsol_solve",
    "comsol_diagnose",
    "comsol_eval",
    "comsol_export",
    "comsol_plot",
    "comsol_report",
    "comsol_properties",
    "comsol_help",
    "comsol_python",
    "comsol_desktop",
    "comsol_screenshot",
}


class ToolSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = [t.model_dump(by_alias=True, exclude_none=True) for t in asyncio.run(s.mcp.list_tools())]
        cls.by_name = {t["name"]: t for t in cls.tools}

    def test_expected_tool_set(self):
        self.assertEqual(set(self.by_name), EXPECTED_TOOLS)
        self.assertEqual(len(self.tools), 27)

    def test_every_tool_has_title_description_and_annotations(self):
        for name, tool in self.by_name.items():
            self.assertTrue((tool.get("description") or "").strip(), name)
            self.assertTrue(tool.get("title"), name)
            annotations = tool.get("annotations") or {}
            for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIsInstance(annotations.get(hint), bool, f"{name}:{hint}")
            if annotations["readOnlyHint"]:
                self.assertFalse(annotations["destructiveHint"], name)

    def test_read_only_tools_are_marked(self):
        for name in ("comsol_status", "comsol_inspect", "comsol_datasets", "comsol_properties",
                     "comsol_help", "comsol_diagnose", "comsol_eval"):
            self.assertTrue(self.by_name[name]["annotations"]["readOnlyHint"], name)

    def test_every_parameter_has_schema_description(self):
        for name, tool in self.by_name.items():
            props = tool["inputSchema"].get("properties", {})
            missing = [key for key, value in props.items() if not value.get("description")]
            self.assertEqual(missing, [], name)

    def test_annotation_and_schema_refinements(self):
        self.assertFalse(self.by_name["comsol_report"]["annotations"]["idempotentHint"])
        self.assertFalse(self.by_name["comsol_screenshot"]["annotations"]["idempotentHint"])
        self.assertTrue(self.by_name["comsol_python"]["annotations"]["openWorldHint"])
        material = self.by_name["comsol_material"]["inputSchema"]["properties"]
        for key in ("selection", "named_selection"):
            self.assertIn(key, material)
        self.assertNotIn("保存模型用 comsol_model", self.by_name["comsol_status"]["description"])
        dimension = self.by_name["comsol_physics"]["inputSchema"]["properties"]["dimension"]
        self.assertIsNone(dimension.get("default"))
        self.assertIn("点=0", dimension["description"])
        selection_dim = self.by_name["comsol_selection"]["inputSchema"]["properties"]["entity_dim"]
        self.assertIsNone(selection_dim.get("default"))
        self.assertIn("点=0", selection_dim["description"])

    def test_destructive_hint_only_for_data_loss_tools(self):
        destructive = {
            name
            for name, tool in self.by_name.items()
            if tool["annotations"]["destructiveHint"]
        }
        self.assertEqual(
            destructive, {"comsol_model", "comsol_python", "comsol_stop"}
        )


class Routing(unittest.TestCase):
    def test_status_returns_state(self):
        data = json.loads(s.comsol_status())
        self.assertIn("connection_state", data)
        self.assertIn("worker", data)

    def test_input_validation(self):
        missing_path = json.loads(s.comsol_open())["error"]
        self.assertIn("path", missing_path)
        self.assertIn("new=true", missing_path)
        self.assertIn("expression", json.loads(s.comsol_eval())["error"])
        self.assertIn("expression", json.loads(s.comsol_export(expression="T"))["error"])
        self.assertIn("file", json.loads(s.comsol_export(expression="T"))["error"])
        self.assertIn("expression", json.loads(s.comsol_plot())["error"])
        self.assertIn("name", json.loads(s.comsol_model(action="use"))["error"])

    def test_open_and_save_route_to_model_impls(self):
        with patch.object(s, "_model_open", return_value='{"opened":1}') as opened, patch.object(
            s, "_model_save", return_value='{"saved":1}'
        ) as saved:
            self.assertEqual(s.comsol_open(path="x.mph"), '{"opened":1}')
            opened.assert_called_once_with("x.mph", False, "")
            s.comsol_open(new=True, name="demo")
            opened.assert_called_with("", True, "demo")
            self.assertEqual(s.comsol_save(path="out.mph", version=True, backup=False), '{"saved":1}')
            saved.assert_called_once_with("out.mph", False, True)

    def test_eval_export_plot_report_route_to_impls(self):
        with patch.object(s, "_results_eval", return_value='{"k":"eval"}') as ev, patch.object(
            s, "_results_export", return_value='{"k":"export"}'
        ) as ex, patch.object(s, "_results_plot", return_value='{"k":"plot"}') as pl, patch.object(
            s, "_results_report", return_value='{"k":"report"}'
        ) as rp:
            self.assertEqual(s.comsol_eval("T", unit="degC", dataset="dset2"), '{"k":"eval"}')
            ev.assert_called_once_with("T", "degC", "dset2")
            s.comsol_export("T", "out.csv", unit="degC", dataset="dset1", axis_expression="x")
            ex.assert_called_once_with("T", "out.csv", "degC", "dset1", "x")
            s.comsol_plot("T", title="t", width=800, height=600)
            pl.assert_called_once_with("T", "", "t", "", 800, 600, "")
            s.comsol_report(expressions=["T"], include_plot=False)
            rp.assert_called_once_with(["T"], "", "", False, 900, 650)

    def test_geometry_selection_sweep_properties_route(self):
        with patch.object(s, "_need_model", return_value=Mock()), patch.object(
            s, "_selection_job", return_value={"selection": "sel_1"}
        ) as job:
            data = json.loads(s.comsol_selection(action="create", tag="left", selection_type="Box", box=[0, 1, 0, 1]))
        self.assertEqual(data["selection"], "sel_1")
        self.assertEqual(job.call_args.args[0], "create")
        self.assertEqual(job.call_args.args[2], "left")

        with patch.object(s, "_need_model", return_value=Mock()), patch.object(
            s, "_sweep_job", return_value={"study": "std1", "parameters": ["L"]}
        ) as sweep:
            data = json.loads(s.comsol_sweep(action="add", study="std1", parameters=["L"], values=["0.1 0.2"]))
        sweep.assert_called_once_with("add", "std1", ["L"], ["0.1 0.2"])
        self.assertEqual(data["parameters"], ["L"])

        model = Mock()
        model.java = Mock()
        model.java.study.return_value.tags.return_value = ["std1"]
        with patch.object(s, "_need_model", return_value=model):
            bad = json.loads(s.comsol_sweep(action="bogus", study="std1"))
        self.assertIn("list/add/remove", bad["error"])

        with patch.object(s, "_properties_job", return_value={"kind": "material", "properties": []}) as props:
            data = json.loads(s.comsol_properties(kind="material", tag="mat1"))
        props.assert_called_once_with("material", "", "", "mat1", "", "def")
        self.assertEqual(data["kind"], "material")

    def test_datasets_and_help(self):
        model = Mock()
        model.java = Mock()
        model.java.result.return_value.dataset.return_value.tags.return_value = []
        model.java.sol.return_value.tags.return_value = []
        with patch.object(s, "_need_model", return_value=model):
            self.assertEqual(json.loads(s.comsol_datasets()), {"datasets": []})
        topics = json.loads(s.comsol_help(topic="no-such-topic"))
        self.assertIn("datasets", topics["topics"])
        cheat = json.loads(s.comsol_help(topic="datasets"))
        self.assertIn("comsol_datasets", cheat["cheatsheet"])

    def test_desktop_and_screenshot_route(self):
        with patch.object(s, "_desktop_launch", return_value='{"launched":1}') as launch, patch.object(
            s, "_desktop_screenshot", return_value='{"image":1}'
        ) as shot:
            self.assertEqual(s.comsol_desktop("a.mph"), '{"launched":1}')
            launch.assert_called_once_with("a.mph")
            self.assertEqual(s.comsol_screenshot("x.png"), '{"image":1}')
            shot.assert_called_once_with("x.png")


if __name__ == "__main__":
    unittest.main()
