"""后端存活探测、数据集摘要、空数据错误与 clear_data 的离线测试。

在项目根目录运行 python -B -m unittest discover -s tests -p test_backend.py。
"""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

import comsol_mcp.server as s


def set_sol_nodes(j, nodes):
    """让 j.sol() 返回带 tags() 的容器、j.sol(tag) 返回具体解节点。"""

    def sol(arg=None):
        if arg is None:
            holder = Mock()
            holder.tags.return_value = list(nodes)
            return holder
        return nodes[arg]

    j.sol.side_effect = sol


def fake_java():
    """最小的 COMSOL Java API 替身：两个解（一个有数据、一个空），两个数据集。"""
    j = Mock()
    sol1, sol2 = Mock(), Mock()
    sol1.isEmpty.return_value = False
    sol1.label.return_value = "解 1"
    sol2.isEmpty.return_value = True
    sol2.label.return_value = "参数化解 1"
    set_sol_nodes(j, {"sol1": sol1, "sol2": sol2})

    full, empty = Mock(), Mock()
    full.label.return_value = "01 单频/解 1"
    full.getString.return_value = "sol1"
    empty.label.return_value = "02 参数扫描/参数化解 1"
    empty.getString.return_value = "sol2"
    dataset = j.result.return_value.dataset.return_value
    dataset.tags.return_value = ["dset1", "dset2"]
    by_tag = {"dset1": full, "dset2": empty}
    j.result.return_value.dataset.side_effect = (
        lambda tag=None: dataset if tag is None else by_tag[tag]
    )

    j.study.return_value.tags.return_value = ["std1"]
    j.modelNode.return_value.tags.return_value = []
    return j


class BackendWatch(unittest.TestCase):
    def test_worker_aborts_inflight_call_on_backend_lost(self):
        worker = s.Worker()
        release = threading.Event()
        started = threading.Event()
        outcome = {}

        def blocked():
            started.set()
            release.wait(5)
            return "late"

        def run():
            try:
                outcome["result"] = worker.call(blocked, timeout=10)
            except BaseException as exc:
                outcome["error"] = exc

        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(release.set)
        self.assertTrue(started.wait(2))
        t0 = time.monotonic()
        worker.mark_backend_lost(2036, "port closed")
        thread.join(2)
        self.assertFalse(thread.is_alive(), "in-flight call must not wait for the dead JVM")
        self.assertLess(time.monotonic() - t0, 2)
        self.assertIsInstance(outcome.get("error"), s.BackendLost)
        self.assertEqual(outcome["error"].code, "BACKEND_LOST")
        self.assertIn("重启 comsol MCP", outcome["error"].hint)
        self.assertTrue(worker.backend_lost())
        with self.assertRaises(s.BackendLost):
            worker.call(lambda: 1)

    def test_mark_backend_lost_updates_state_and_hint(self):
        worker = Mock()
        with patch.object(s, "STATE", dict(s.STATE)), patch.object(s, "WORKER", worker):
            s._mark_backend_lost(2036, "端口 2036 连续 2 次探测无响应")
            self.assertEqual(s.STATE["connection_state"], "backend_lost")
            self.assertFalse(s.STATE["connected"])
            self.assertFalse(s.STATE["backend_reachable"])
            self.assertEqual(s.STATE["models"], [])
            self.assertIsNone(s.STATE["current"])
            self.assertFalse(s.STATE["busy"])
            worker.mark_backend_lost.assert_called_once_with(2036, "端口 2036 连续 2 次探测无响应")
            data = json.loads(s.comsol_session(action="status"))
            self.assertEqual(data["connection_state"], "backend_lost")
            self.assertIn("重启 comsol MCP", data["hint"])

    def test_connect_refuses_after_backend_lost(self):
        worker = s.Worker()
        worker.mark_backend_lost(2036, "gone")
        with (
            patch.object(s, "WORKER", worker),
            patch.object(s, "CLIENT", None),
            self.assertRaises(s.BackendLost),
        ):
            s._connect_or_start(2036, None, None)


class DatasetSummary(unittest.TestCase):
    def test_summary_marks_data_state(self):
        summary = s._dataset_summary(fake_java())
        self.assertEqual(
            summary,
            [
                {"tag": "dset1", "label": "01 单频/解 1", "solution": "sol1", "has_data": True},
                {
                    "tag": "dset2",
                    "label": "02 参数扫描/参数化解 1",
                    "solution": "sol2",
                    "has_data": False,
                },
            ],
        )

    def test_solve_result_is_compact_and_lists_datasets(self):
        model = Mock()
        model.java = fake_java()
        with patch.object(s, "STATE", dict(s.STATE, busy=False, job=None)), patch.object(
            s, "_need_model", return_value=model
        ):
            data = json.loads(s.comsol_solve())
        self.assertEqual(data["study"], "std1")
        self.assertEqual(data["solutions_count"], 2)
        self.assertNotIn("solutions", data)
        self.assertEqual([d["tag"] for d in data["datasets"]], ["dset1", "dset2"])
        self.assertEqual([d["has_data"] for d in data["datasets"]], [True, False])

    def test_clear_data_keeps_settings_and_reports_state(self):
        j = fake_java()
        nodes = {"sol1": Mock(), "sol2": Mock()}
        set_sol_nodes(j, nodes)
        target = Mock()
        target.name.return_value = "demo"
        target.java = j
        info = s._clear_model_data(target, "all")
        self.assertEqual(info["solutions_cleared"], 2)
        self.assertTrue(info["plots_cleared"])
        self.assertEqual(info["meshes_cleared"], 0)
        for node in nodes.values():
            node.clearSolutionData.assert_called_once()
        j.result.return_value.clearStoredPlotData.assert_called_once()
        self.assertIn("datasets", info)
        with self.assertRaises(ValueError):
            s._clear_model_data(target, "bogus")

    def test_clear_data_action_defaults_to_current_model(self):
        j = fake_java()
        nodes = {"sol1": Mock(), "sol2": Mock()}
        set_sol_nodes(j, nodes)
        target = Mock()
        target.name.return_value = "demo"
        target.java = j
        client = Mock()
        client.models.return_value = []
        with patch.object(s, "_need_client", return_value=client), patch.object(s, "MODEL", target):
            data = json.loads(s.comsol_model(action="clear_data"))
        self.assertEqual(data["action"], "clear_data")
        self.assertEqual(data["model"], "demo")
        self.assertEqual(data["scope"], "solutions")
        self.assertNotIn("plots_cleared", data)
        for node in nodes.values():
            node.clearSolutionData.assert_called_once()


class NoSolutionDataErrors(unittest.TestCase):
    def test_evaluate_maps_uncomputed_message(self):
        model = Mock()
        model.evaluate.side_effect = RuntimeError("The solution has not been computed.")
        with self.assertRaises(s.NoSolutionData) as ctx:
            s._evaluate(model, "tl.S11", "dset3")
        self.assertEqual(ctx.exception.code, "NO_SOLUTION_DATA")
        self.assertEqual(ctx.exception.dataset, "dset3")
        self.assertIn("comsol_solve", ctx.exception.hint)

        model.evaluate.side_effect = ValueError("bad expression")
        with self.assertRaises(ValueError):
            s._evaluate(model, "nope", "dset3")

    def test_eval_returns_structured_error(self):
        model = Mock()
        model.solutions.return_value = ["解 1"]
        model.evaluate.side_effect = RuntimeError("The solution has not been computed.")
        with patch.object(s, "_need_model", return_value=model), patch.object(
            s, "evaluate_options", return_value={}
        ):
            data = json.loads(s.comsol_results(action="eval", expression="tl.S11", dataset="dset10"))
        self.assertEqual(data["error_code"], "NO_SOLUTION_DATA")
        self.assertEqual(data["dataset"], "dset10")
        self.assertIn("comsol_inspect", data["hint"])

    def test_export_does_not_swallow_missing_axis_data(self):
        model = Mock()
        model.evaluate.side_effect = [
            np.array([1.0, 2.0]),
            RuntimeError("The solution has not been computed."),
        ]
        with tempfile.TemporaryDirectory(dir=s.OUT_DIR) as folder, patch.object(
            s, "_need_model", return_value=model
        ), patch.object(s, "evaluate_options", return_value={}):
            target = Path(folder) / "out.csv"
            data = json.loads(
                s.comsol_results(action="export", expression="V", file=str(target), dataset="dset3", axis_expression="x")
            )
            self.assertEqual(data["error_code"], "NO_SOLUTION_DATA")
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
