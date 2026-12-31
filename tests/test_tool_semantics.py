"""0.8.1 自检修复的离线回归测试。

覆盖：1D 点特征 dimension=0、diagnose general、help(study) plist、
comsol_plot 的 NO_SOLUTION_DATA 与 dataset label、命名选择校验、
结构化错误码（MODEL_STALE / MODEL_AMBIGUOUS / CLIENT_DISCONNECTED）、
comsol_study 默认研究、comsol_material 域绑定、comsol_mesh 首次 size、
comsol_python 结果与错误结构。

在项目根目录运行 python -B -m unittest discover -s tests -p test_tool_semantics.py。
"""

import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import comsol_mcp.server as s


def _model_open():
    def job():
        return None

    return job


class PhysicsDimension(unittest.TestCase):
    def fake(self, gdim):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        comp.geom.return_value.tags.return_value = ["geom1"]
        comp.geom.return_value.getSDim.return_value = gdim
        p = comp.physics.return_value
        p.feature.return_value.tags.return_value = []
        feat = p.create.return_value
        feat.selection.return_value.entities.return_value = [1]
        return model, p, feat

    def test_dimension_zero_creates_1d_point_feature(self):
        model, p, feat = self.fake(1)
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_physics(
                    action="add_feature",
                    physics="tl",
                    feature_type="LumpedPort",
                    tag="port1",
                    dimension=0,
                    selection=[1],
                    properties={"Zref": "50[ohm]"},
                )
            )
        self.assertEqual(data["dimension"], 0)
        p.create.assert_called_once_with("port1", "LumpedPort", 0)
        feat.selection.return_value.set.assert_called_once_with([1])
        self.assertEqual(data["properties_set"], ["Zref"])

    def test_dimension_auto_uses_boundary_dim(self):
        model, p, _ = self.fake(2)
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_physics(
                    action="add_feature", physics="ht", feature_type="HeatFluxBoundary", selection=[1]
                )
            )
        self.assertEqual(data["dimension"], 1)
        p.create.assert_called_once_with("heatflux_1", "HeatFluxBoundary", 1)

        model, p, _ = self.fake(3)
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_physics(
                    action="add_feature", physics="ht", feature_type="TemperatureBoundary", selection=[1]
                )
            )
        self.assertEqual(data["dimension"], 2)
        p.create.assert_called_once_with("temperat_1", "TemperatureBoundary", 2)

    def test_dimension_out_of_range_rejected(self):
        model, p, _ = self.fake(2)
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_physics(
                    action="add_feature", physics="ht", feature_type="HeatFluxBoundary", dimension=3
                )
            )
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")
        p.create.assert_not_called()

    def test_update_feature_without_changes_rejected(self):
        model, p, _ = self.fake(2)
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_physics(action="update_feature", physics="ht", tag="temp1")
            )
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")
        p.feature.assert_not_called()


HEAT_FACTS = {
    "components": ["comp1"],
    "geometry": [{"tag": "geom1", "domains": 1, "boundaries": 4}],
    "materials": [
        {
            "tag": "mat1",
            "properties": {
                "thermalconductivity": "400[W/(m*K)]",
                "density": "8960[kg/m^3]",
                "heatcapacity": "385[J/(kg*K)]",
            },
            "domains": [1],
        }
    ],
    "physics": [
        {
            "tag": "ht",
            "type": "HeatTransfer",
            "features": [
                {"tag": "temp1", "type": "TemperatureBoundary", "selection": [1]},
                {"tag": "temp2", "type": "TemperatureBoundary", "selection": [2]},
            ],
        }
    ],
    "meshes": [{"tag": "mesh1", "stats": {"elements": 100, "min_quality": 0.7, "mean_quality": 0.9}}],
    "studies": [{"tag": "std1", "steps": [{"tag": "stat", "type": "Stationary"}]}],
    "solutions": ["sol1"],
    "problems": [],
}


class DiagnoseGeneral(unittest.TestCase):
    def test_general_is_not_a_mismatch(self):
        model = Mock()
        model.java = Mock()
        model.name.return_value = "demo"
        with patch.object(s, "_collect_facts", return_value=HEAT_FACTS):
            data = s._diagnose_model(model, "general")
        codes = {item["code"] for item in data["issues"]}
        self.assertNotIn("physics_mismatch", codes)
        self.assertEqual(data["physics_type"], "heat_transfer")
        self.assertTrue(data["ok"])

    def test_explicit_other_type_is_mismatch(self):
        model = Mock()
        model.java = Mock()
        model.name.return_value = "demo"
        with patch.object(s, "_collect_facts", return_value=HEAT_FACTS):
            data = s._diagnose_model(model, "solid_mechanics")
        codes = {item["code"] for item in data["issues"]}
        self.assertIn("physics_mismatch", codes)
        self.assertFalse(data["ok"])

    def test_unknown_type_rejected(self):
        model = Mock()
        model.java = Mock()
        with (
            patch.object(s, "_collect_facts", return_value=HEAT_FACTS),
            self.assertRaises(ValueError),
        ):
            s._diagnose_model(model, "bogus")


class HelpTopics(unittest.TestCase):
    def test_study_topic_uses_plist_not_freq(self):
        data = json.loads(s.comsol_help(topic="study"))
        self.assertIn("plist", data["cheatsheet"])
        self.assertNotIn("freq=", data["cheatsheet"])

    def test_all_topics_non_empty_and_default(self):
        self.assertEqual(s.comsol_help()[:1], "{")
        listed = json.loads(s.comsol_help(topic="no-such-topic"))["topics"]
        self.assertEqual(len(listed), 11)
        for topic in listed:
            data = json.loads(s.comsol_help(topic=topic))
            self.assertTrue(data["cheatsheet"].strip(), topic)


class PlotErrors(unittest.TestCase):
    def fake_java(self):
        model = Mock()
        j = model.java
        j.modelNode.return_value.tags.return_value = []
        nodes = {}
        for tag, label in [("dset1", "01 单频/解 1"), ("dset2", "02 参数扫描/参数化解 1")]:
            node = Mock()
            node.label.return_value = label
            node.getString.return_value = "sol1"
            nodes[tag] = node
        container = Mock()
        container.tags.return_value = ["dset1", "dset2"]

        def dataset(tag=None):
            return container if tag is None else nodes[tag]

        container.side_effect = dataset
        j.result.return_value.dataset = container
        j.sol.return_value.tags.return_value = []
        pg = j.result.return_value.create.return_value
        pg.create.return_value = Mock()
        j.result.return_value.create.side_effect = lambda tag=None, *a, **k: pg
        return model, j, pg

    def test_resolve_dataset_tag_and_label(self):
        _, j, _pg = self.fake_java()
        self.assertEqual(s._resolve_dataset_tag(j, "dset1"), "dset1")
        self.assertEqual(s._resolve_dataset_tag(j, "02 参数扫描/参数化解 1"), "dset2")
        with self.assertRaises(ValueError) as ctx:
            s._resolve_dataset_tag(j, "missing")
        self.assertIn("dset1", str(ctx.exception))

    def test_plot_maps_uncomputed_to_no_solution_data(self):
        model, _j, pg = self.fake_java()
        pg.run.side_effect = RuntimeError("The solution has not been computed.")
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_plot("T", dataset="dset1"))
        self.assertEqual(data["error_code"], "NO_SOLUTION_DATA")
        self.assertEqual(data["dataset"], "dset1")
        self.assertEqual(data["expression"], "T")
        self.assertIn("comsol_solve", data["hint"])
        pg.set.assert_any_call("data", "dset1")

    def test_plot_rejects_cleared_dataset_before_running(self):
        model, j, pg = self.fake_java()
        j.sol.return_value.tags.return_value = ["sol1"]
        j.sol.return_value.isEmpty.return_value = True
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_plot("T", dataset="dset1"))
        self.assertEqual(data["error_code"], "NO_SOLUTION_DATA")
        self.assertEqual(data["dataset"], "dset1")
        pg.run.assert_not_called()

    def test_plot_rejects_model_without_solutions(self):
        model, _j, pg = self.fake_java()
        model.solutions.return_value = []
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_plot("T", dataset="dset1"))
        self.assertEqual(data["error_code"], "NO_SOLUTION_DATA")
        pg.run.assert_not_called()

    def test_plot_dataset_missing_tri_state(self):
        model = Mock()
        model.solutions.return_value = []
        derived = [{"tag": "dset5", "label": "外部数据", "solution": None, "has_data": None}]
        self.assertFalse(s._plot_dataset_missing(model, derived, "dset5"))
        solver = [{"tag": "dset1", "label": "解 1", "solution": "sol1", "has_data": None}]
        self.assertTrue(s._plot_dataset_missing(model, solver, "dset1"))
        model.solutions.return_value = ["解 1"]
        self.assertFalse(s._plot_dataset_missing(model, solver, "dset1"))
        self.assertFalse(
            s._plot_dataset_missing(
                model, [{"tag": "dset1", "label": "解 1", "solution": "sol1", "has_data": True}], "dset1"
            )
        )
        self.assertTrue(
            s._plot_dataset_missing(
                model, [{"tag": "dset1", "label": "解 1", "solution": "sol1", "has_data": False}], "dset1"
            )
        )


class SelectionValidation(unittest.TestCase):
    def fake(self, gdim=2):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        geom = comp.geom.return_value
        geom.tags.return_value = ["geom1"]
        geom.getSDim.return_value = gdim
        container = comp.selection.return_value
        container.tags.return_value = []
        sel = container.create.return_value
        sel.entities.return_value = []
        return model, j, container, sel

    def test_box_length_and_type_validated_before_create(self):
        model, _, container, _ = self.fake(2)
        with patch.object(s, "_need_model", return_value=model), patch.object(s, "_jint", lambda v: v):
            data = json.loads(
                s.comsol_selection(action="create", selection_type="Box", box=[0, 1, 0])
            )
            bad_type = json.loads(
                s.comsol_selection(action="create", selection_type="Cone", box=[0, 1, 0, 1])
            )
            bad_dim = json.loads(
                s.comsol_selection(
                    action="create", selection_type="Box", box=[0, 1, 0, 1], entity_dim=3
                )
            )
        for item in (data, bad_type, bad_dim):
            self.assertEqual(item["error_code"], "INVALID_ARGUMENT")
        container.create.assert_not_called()

    def test_explicit_uses_geom_and_java_int_array(self):
        model, _, container, sel = self.fake(2)
        container.create.reset_mock()
        fake_jpype = types.SimpleNamespace(
            JArray=lambda _t: (lambda values: ("jarray", list(values))),
            JInt=int,
        )
        with patch.dict(sys.modules, {"jpype": fake_jpype}), patch.object(
            s, "_need_model", return_value=model
        ), patch.object(s, "_jint", lambda v: v):
            data = json.loads(
                s.comsol_selection(
                    action="create",
                    tag="edges",
                    selection_type="explicit",
                    entity_dim=1,
                    entities=[1, 2],
                )
            )
        self.assertEqual(data["selection"], "edges")
        self.assertEqual(data["type"], "Explicit")
        self.assertEqual(data["entity_dim"], 1)
        container.create.assert_called_once_with("edges", "Explicit")
        sel.geom.assert_called_once_with("geom1", 1)
        self.assertEqual(sel.set.call_args_list[-1].args[0], ("jarray", [1, 2]))

    def test_2d_domain_auto_dim_and_condition(self):
        model, _, _container, sel = self.fake(2)
        with patch.object(s, "_need_model", return_value=model), patch.object(s, "_jint", lambda v: v):
            data = json.loads(
                s.comsol_selection(
                    action="create", selection_type="Box", box=[0, 1, 0, 1]
                )
            )
        self.assertEqual(data["entity_dim"], 2)
        sel.set.assert_any_call("condition", "intersects")


class StructuredErrors(unittest.TestCase):
    def test_rebind_ambiguous_and_stale_have_error_codes(self):
        stale = Mock()
        stale.java.tag.return_value = "model1"
        stale.name.return_value = "dup"
        m1, m2 = Mock(), Mock()
        m1.java.tag.return_value = "model2"
        m1.name.return_value = "dup"
        m2.java.tag.return_value = "model3"
        m2.name.return_value = "dup"
        client = Mock()
        client.models.return_value = [m1, m2]
        with (
            patch.object(s, "_need_client", return_value=client),
            self.assertRaises(s.ModelAmbiguous) as ctx,
        ):
            s._rebind_model(stale)
        payload = s._error_payload(ctx.exception)
        self.assertEqual(payload["error_code"], "MODEL_AMBIGUOUS")
        self.assertIn("comsol_model", payload["hint"])

        client.models.return_value = []
        with (
            patch.object(s, "_need_client", return_value=client),
            self.assertRaises(s.ModelStale) as ctx,
        ):
            s._rebind_model(stale)
        payload = s._error_payload(ctx.exception)
        self.assertEqual(payload["error_code"], "MODEL_STALE")
        self.assertIn("comsol_open", payload["hint"])

    def test_client_disconnected_has_error_code(self):
        client = Mock()
        client.models.side_effect = RuntimeError("ping failed")
        worker = Mock()
        worker.backend_lost.return_value = False
        with (
            patch.object(s, "CLIENT", client),
            patch.object(s, "WORKER", worker),
            patch.object(s, "STATE", dict(s.STATE, connection_state="unverified")),
            self.assertRaises(s.ClientDisconnected) as ctx,
        ):
            s._connect_or_start(2036, None, None)
        payload = s._error_payload(ctx.exception)
        self.assertEqual(payload["error_code"], "CLIENT_DISCONNECTED")
        self.assertIn("重启", payload["hint"])
        self.assertEqual(s.STATE["connection_state"], "disconnected")

    def test_default_error_codes_for_validation_and_missing_file(self):
        self.assertEqual(s._error_payload(ValueError("bad"))["error_code"], "INVALID_ARGUMENT")
        self.assertEqual(
            s._error_payload(FileNotFoundError("x"))["error_code"], "FILE_NOT_FOUND"
        )
        data = json.loads(s.comsol_open())
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")
        self.assertEqual(json.loads(s.comsol_start(port=70000))["error_code"], "INVALID_ARGUMENT")

    def test_save_outer_failure_reports_ok_false(self):
        worker = Mock()
        worker.call.side_effect = RuntimeError("worker exploded")
        with patch.object(s, "WORKER", worker):
            data = json.loads(s.comsol_save())
        self.assertFalse(data["ok"])
        self.assertFalse(data["save_succeeded"])
        self.assertEqual(data["error_code"], "SAVE_FAILED")
        self.assertIn("hint", data)


class StudyAndMaterial(unittest.TestCase):
    def test_study_add_step_defaults_to_first_study(self):
        model = Mock()
        j = model.java
        j.study.return_value.tags.return_value = ["std1"]
        st = j.study.return_value
        st.feature.return_value.tags.return_value = []
        st.create.return_value = Mock()
        st.label.return_value = "Study 1"
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_study(action="add_step", study_type="Transient"))
        self.assertEqual(data["study"], "std1")
        self.assertEqual(data["study_label"], "Study 1")
        self.assertEqual(data["step"], "time")
        st.create.assert_called_once_with("time", "Transient")

    def test_study_without_any_study_reports_create_hint(self):
        model = Mock()
        j = model.java
        j.study.return_value.tags.return_value = []
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_study(action="add_step"))
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")
        self.assertIn("create", data["error"])

    def test_study_set_requires_properties(self):
        model = Mock()
        j = model.java
        j.study.return_value.tags.return_value = ["std1"]
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_study(action="set", study="std1"))
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")

    def test_material_binds_domain_selection(self):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        existing = comp.material.return_value
        created_mat = Mock()
        existing.create.return_value = created_mat
        created_mat.selection.return_value.entities.return_value = [1]
        existing.selection.return_value.entities.return_value = [1]
        comp.selection.return_value.tags.return_value = ["core"]
        with patch.object(s, "_need_model", return_value=model):
            created = json.loads(
                s.comsol_material(action="create", preset="copper", selection=[1])
            )
            updated = json.loads(
                s.comsol_material(
                    action="update", tag="mat1", named_selection="core", properties={"density": "9000"}
                )
            )
        self.assertEqual(created["selection"], [1])
        created_mat.selection.return_value.set.assert_called_once_with([1])
        self.assertEqual(updated["selection"], [1])
        existing.selection.return_value.named.assert_called_once_with("core")
        existing.propertyGroup.return_value.set.assert_called_with("density", "9000")

    def test_material_update_without_changes_rejected(self):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_material(action="update", tag="mat1"))
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")

    def test_material_scope_must_be_unique_and_exist(self):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        comp.selection.return_value.tags.return_value = ["dom1"]
        with patch.object(s, "_need_model", return_value=model):
            both = json.loads(
                s.comsol_material(
                    action="create", preset="copper", selection=[1], named_selection="dom1"
                )
            )
            self.assertEqual(both["error_code"], "INVALID_ARGUMENT")
            missing = json.loads(
                s.comsol_material(action="update", tag="mat1", named_selection="nope")
            )
        self.assertEqual(missing["error_code"], "INVALID_ARGUMENT")
        self.assertIn("comsol_selection", missing["error"])
        comp.material.return_value.create.assert_not_called()


class GeometryAndMesh(unittest.TestCase):
    def test_explicit_new_geometry_tag_is_created(self):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        comp.geom.return_value.tags.return_value = ["geom1"]
        g = comp.geom.return_value
        feat = g.create.return_value
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_geometry(
                    action="create",
                    feature_type="Block",
                    geometry="geom2",
                    tag="blk1",
                    properties={"size": ["1", "1", "1"]},
                )
            )
        self.assertEqual(data["geometry"], "geom2")
        g.create.assert_any_call("geom2", 3)
        feat.set.assert_called_once_with("size", ["1", "1", "1"])

    def test_geometry_update_requires_properties(self):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        comp.geom.return_value.tags.return_value = ["geom1"]
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_geometry(action="update", tag="blk1"))
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")

    def test_boolean_input_accepts_single_string(self):
        feat = Mock()
        changed = s._set_geometry_props(feat, {"input": "r1", "input2": ["c1", "c2"]})
        self.assertEqual(changed, ["input", "input2"])
        feat.selection.assert_any_call("input")
        feat.selection.return_value.set.assert_any_call(["r1"])
        feat.selection.return_value.set.assert_any_call(["c1", "c2"])

    def test_mesh_size_on_fresh_model_does_not_create_operation(self):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        comp.geom.return_value.tags.return_value = ["geom1"]
        comp.geom.return_value.getSDim.return_value = 2
        m = comp.mesh.return_value
        m.tags.side_effect = [[], ["mesh1"]]
        m.feature.return_value.tags.return_value = ["size"]
        m.feature.return_value.getType.return_value = "MeshSizeDefault"
        with patch.object(s, "_need_model", return_value=model), patch.object(
            s, "_jint", lambda v: v
        ):
            data = json.loads(s.comsol_mesh(action="size", level=3))
        self.assertEqual(data["level"], 3)
        m.feature("size").set.assert_called_once_with("hauto", 3)
        self.assertNotIn(("ftri1", "FreeTri"), [c.args for c in m.create.call_args_list])

    def test_mesh_build_on_fresh_model_creates_default_operation(self):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        comp.geom.return_value.tags.return_value = ["geom1"]
        comp.geom.return_value.getSDim.return_value = 3
        m = comp.mesh.return_value
        m.tags.side_effect = [[], ["mesh1"]]
        m.feature.return_value.tags.return_value = ["size"]
        m.feature.return_value.getType.return_value = "MeshSizeDefault"
        with patch.object(s, "_need_model", return_value=model), patch.object(
            s, "_mesh_stats", return_value={"elements": 1}
        ):
            data = json.loads(s.comsol_mesh(action="build"))
        self.assertEqual(data["stats"], {"elements": 1})
        m.create.assert_any_call("ftet1", "FreeTet")
        m.run.assert_called_once()


class PythonTool(unittest.TestCase):
    def test_python_returns_expression_and_refreshes_once(self):
        with patch.object(s, "_refresh_state") as refresh:
            data = json.loads(s.comsol_python("1 + 1"))
            jpype_ok = json.loads(s.comsol_python("jpype is not None"))
        self.assertEqual(data["result"], 2)
        self.assertTrue(jpype_ok["result"])
        self.assertEqual(refresh.call_count, 2)

    def test_python_error_includes_traceback(self):
        with patch.object(s, "_refresh_state"):
            data = json.loads(s.comsol_python("1 / 0"))
        self.assertIn("ZeroDivisionError", data["traceback"])
        self.assertIn("error", data)


class SaveTimeoutSemantics(unittest.TestCase):
    def test_timeout_while_job_still_running_is_not_a_confirmed_failure(self):
        inner = s.Worker()
        release = threading.Event()
        started = threading.Event()

        class FastTimeoutWorker:
            def call(self, fn, timeout=None, operation=None, **kw):
                return inner.call(fn, timeout=0.01, operation=operation, **kw)

            def status(self):
                return inner.status()

        model = Mock()

        def slow_save(path):
            started.set()
            release.wait(3)
            Path(path).write_bytes(b"mph")

        model.java.save.side_effect = slow_save
        with tempfile.TemporaryDirectory(dir=s.OUT_DIR) as folder:
            target = Path(folder) / "save_timeout.mph"
            try:
                with patch.object(s, "WORKER", FastTimeoutWorker()), patch.object(
                    s, "_need_model", return_value=model
                ), patch.object(s, "_refresh_state"):
                    data = json.loads(s.comsol_save(path=str(target)))
                    self.assertTrue(started.wait(2))
                    self.assertEqual(data["error_code"], "TASK_TIMEOUT")
                    self.assertIsNone(data["ok"])
                    self.assertIsNone(data["save_succeeded"])
                    self.assertIn("不要立即重试", data["note"])
                    self.assertTrue(data.get("task_id"))
                    release.set()
                    deadline = time.monotonic() + 3
                    while inner.active() and time.monotonic() < deadline:
                        time.sleep(0.005)
                    self.assertFalse(inner.active())
                recent = inner.status()["recent_tasks"][0]
                self.assertEqual(recent["status"], "succeeded")
                self.assertTrue(target.exists())
            finally:
                release.set()


class OperationNames(unittest.TestCase):
    def test_internal_closure_names_map_to_tool_names(self):
        self.assertEqual(s._op_name(_model_open()), "comsol_open")
        self.assertEqual(s._OP_ALIASES["_results_plot"], "comsol_plot")


if __name__ == "__main__":
    unittest.main()
