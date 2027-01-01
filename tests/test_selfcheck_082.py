"""0.8.2 自检修复的离线回归测试。

覆盖：mesh build(level) 更新 hauto、level 范围校验、list/stats 不创建 mesh1、
selection entity_dim 留空=自动 / 显式 0=点、physics named_selection 创建前校验、
mur 物性、dataset label（含 "/"）解析、connected 状态一致性、study 创建回滚。

在项目根目录运行 python -B -m unittest discover -s tests -p "test_*.py"。
"""

import json
import unittest
from unittest.mock import Mock, patch

import numpy as np

import comsol_mcp.server as s
from comsol_mcp.results import evaluate_options


class FakeDatasetNode:
    def __init__(self, tag, label):
        self._tag = tag
        self._label = label

    def tag(self):
        return self._tag

    def name(self):
        return self._label.replace("/", "//")

    def label(self):
        return self._label


class FakeModelWithDatasets:
    def __init__(self, nodes):
        group = Mock()
        group.children.return_value = nodes
        self._group = group
        self.calls = {}

    def __truediv__(self, key):
        assert key == "datasets"
        return self._group

    def solutions(self):
        return ["解 1"]

    def evaluate(self, expression, **options):
        self.calls[expression] = options
        return np.array([1.0, 2.0])


class DatasetResolution(unittest.TestCase):
    def test_evaluate_options_accepts_tag_and_slash_label(self):
        d1 = FakeDatasetNode("dset1", "研究 1/解 1")
        d2 = FakeDatasetNode("dset2", "参数化解 1")
        model = FakeModelWithDatasets([d1, d2])
        self.assertIs(evaluate_options(model, "dset1")["dataset"], d1)
        self.assertIs(evaluate_options(model, "研究 1/解 1")["dataset"], d1)
        self.assertIs(evaluate_options(model, "参数化解 1", "degC")["dataset"], d2)
        self.assertEqual(evaluate_options(model, "", "degC"), {"unit": "degC"})
        with self.assertRaises(ValueError) as ctx:
            evaluate_options(model, "missing")
        self.assertIn("dset1", str(ctx.exception))
        self.assertIn("研究 1/解 1", str(ctx.exception))

    def test_evaluate_options_rejects_ambiguous_label(self):
        a = FakeDatasetNode("dset1", "dup")
        b = FakeDatasetNode("dset2", "dup")
        with self.assertRaises(ValueError) as ctx:
            evaluate_options(FakeModelWithDatasets([a, b]), "dup")
        self.assertIn("dset1", str(ctx.exception))
        self.assertIn("dset2", str(ctx.exception))

    def test_comsol_eval_resolves_label_to_node_and_returns_tag(self):
        d1 = FakeDatasetNode("dset1", "研究 1/解 1")
        model = FakeModelWithDatasets([d1])
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(s.comsol_eval("T", dataset="研究 1/解 1"))
        self.assertEqual(data["dataset"], "dset1")
        self.assertIs(model.calls["T"]["dataset"], d1)
        self.assertEqual(data["size"], 2)

    def test_plot_resolve_dataset_tag_detects_ambiguous_labels(self):
        j = Mock()
        j.sol.return_value.tags.return_value = []
        nodes = {}
        for tag in ("dset1", "dset2"):
            node = Mock()
            node.label.return_value = "dup"
            node.getString.return_value = "sol1"
            nodes[tag] = node
        container = Mock()
        container.tags.return_value = ["dset1", "dset2"]
        container.side_effect = lambda tag=None: container if tag is None else nodes[tag]
        j.result.return_value.dataset = container
        with self.assertRaises(ValueError) as ctx:
            s._resolve_dataset_tag(j, "dup")
        self.assertIn("dset1", str(ctx.exception))
        self.assertIn("dset2", str(ctx.exception))


def mesh_model(gdim=2):
    model = Mock()
    j = model.java
    comp = j.modelNode.return_value
    comp.geom.return_value.tags.return_value = ["geom1"]
    comp.geom.return_value.getSDim.return_value = gdim
    m = comp.mesh.return_value
    return model, comp, m


class MeshFixes(unittest.TestCase):
    def test_build_with_level_updates_existing_size_feature(self):
        model, _comp, m = mesh_model(2)
        m.tags.return_value = ["mesh1"]
        m.feature.return_value.tags.return_value = ["size", "ftri1"]
        m.feature.return_value.getType.return_value = "FreeTri"
        with patch.object(s, "_need_model", return_value=model), patch.object(
            s, "_jint", lambda v: v
        ):
            data = json.loads(
                s.comsol_mesh(action="build", component="comp1", level=3)
            )
        self.assertEqual(data["level"], 3)
        m.feature("size").set.assert_called_once_with("hauto", 3)
        m.autoMeshSize.assert_not_called()
        m.create.assert_not_called()
        m.run.assert_called_once()
        self.assertIn("features", data)

    def test_mesh_level_out_of_range_rejected_before_mesh_access(self):
        model, comp, m = mesh_model(2)
        with patch.object(s, "_need_model", return_value=model):
            size = json.loads(
                s.comsol_mesh(action="size", component="comp1", level=99)
            )
            build = json.loads(
                s.comsol_mesh(action="build", component="comp1", size=-1)
            )
        for data in (size, build):
            self.assertEqual(data["error_code"], "INVALID_ARGUMENT")
            self.assertIn("1–9", data["error"])
        m.run.assert_not_called()
        comp.mesh.return_value.create.assert_not_called()

    def test_list_and_stats_do_not_create_mesh(self):
        model, comp, m = mesh_model(2)
        m.tags.return_value = []
        with patch.object(s, "_need_model", return_value=model):
            listed = json.loads(
                s.comsol_mesh(action="list", component="comp1")
            )
            stats = json.loads(
                s.comsol_mesh(action="stats", component="comp1")
            )
        self.assertIsNone(listed["mesh"])
        self.assertEqual(listed["features"], [])
        self.assertEqual(listed["stats"]["elements"], 0)
        self.assertIsNone(stats["mesh"])
        self.assertEqual(stats["stats"]["elements"], 0)
        comp.mesh.return_value.create.assert_not_called()

    def test_update_remove_and_unknown_action_do_not_create_mesh(self):
        model, comp, m = mesh_model(2)
        m.tags.return_value = []
        with patch.object(s, "_need_model", return_value=model):
            updated = json.loads(
                s.comsol_mesh(action="update", component="comp1", tag="size", properties={"hmax": 1})
            )
            removed = json.loads(
                s.comsol_mesh(action="remove", component="comp1", tag="size")
            )
            bogus = json.loads(
                s.comsol_mesh(action="nonsense", component="comp1")
            )
        self.assertEqual(updated["error_code"], "INVALID_ARGUMENT")
        self.assertEqual(removed["error_code"], "INVALID_ARGUMENT")
        self.assertIn("list/build/size/add/update/remove/stats", bogus["error"])
        comp.mesh.return_value.create.assert_not_called()

    def test_build_response_includes_features(self):
        model, _comp, m = mesh_model(2)
        m.tags.side_effect = [[], ["mesh1"]]
        m.feature.return_value.tags.return_value = ["size"]
        m.feature.return_value.getType.return_value = "MeshSizeDefault"
        with patch.object(s, "_need_model", return_value=model), patch.object(
            s, "_mesh_stats", return_value={"elements": 1}
        ):
            data = json.loads(
                s.comsol_mesh(action="build", component="comp1")
            )
        self.assertEqual(data["stats"], {"elements": 1})
        self.assertEqual(data["features"][0]["tag"], "size")
        m.create.assert_any_call("ftri1", "FreeTri")


class SelectionFixes(unittest.TestCase):
    def fake(self, gdim=2):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        comp.geom.return_value.tags.return_value = ["geom1"]
        comp.geom.return_value.getSDim.return_value = gdim
        container = comp.selection.return_value
        container.tags.return_value = []
        sel = container.create.return_value
        sel.entities.return_value = []
        return model, container, sel

    def test_entity_dim_zero_selects_points(self):
        model, _container, sel = self.fake(2)
        with patch.object(s, "_need_model", return_value=model), patch.object(
            s, "_jint", lambda v: v
        ):
            data = json.loads(
                s.comsol_selection(
                    action="create",
                    selection_type="Box",
                    box=[0, 1, 0, 1],
                    entity_dim=0,
                )
            )
        self.assertEqual(data["entity_dim"], 0)
        sel.set.assert_any_call("entitydim", 0)
        sel.set.assert_any_call("condition", "inside")

    def test_entity_dim_default_is_auto_and_negative_rejected(self):
        model, container, _sel = self.fake(2)
        with patch.object(s, "_need_model", return_value=model), patch.object(
            s, "_jint", lambda v: v
        ):
            auto = json.loads(
                s.comsol_selection(
                    action="create", selection_type="Box", box=[0, 1, 0, 1]
                )
            )
            bad = json.loads(
                s.comsol_selection(
                    action="create",
                    selection_type="Box",
                    box=[0, 1, 0, 1],
                    entity_dim=-1,
                )
            )
        self.assertEqual(auto["entity_dim"], 2)
        self.assertEqual(bad["error_code"], "INVALID_ARGUMENT")
        container.create.assert_called_once()


class PhysicsBinding(unittest.TestCase):
    def fake(self):
        model = Mock()
        j = model.java
        comp = j.modelNode.return_value
        comp.tags.return_value = ["comp1"]
        comp.geom.return_value.tags.return_value = ["geom1"]
        comp.geom.return_value.getSDim.return_value = 2
        comp.selection.return_value.tags.return_value = ["left"]
        p = comp.physics.return_value
        p.feature.return_value.tags.return_value = []
        feat = p.create.return_value
        feat.selection.return_value.entities.return_value = [2]
        return model, p, feat

    def test_missing_named_selection_rejected_before_create(self):
        model, p, _feat = self.fake()
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_physics(
                    action="add_feature",
                    physics="ht",
                    feature_type="TemperatureBoundary",
                    tag="t1",
                    named_selection="missing",
                )
            )
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")
        self.assertIn("comsol_selection", data["error"])
        p.create.assert_not_called()

    def test_selection_and_named_selection_are_mutually_exclusive(self):
        model, p, _feat = self.fake()
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_physics(
                    action="add_feature",
                    physics="ht",
                    feature_type="TemperatureBoundary",
                    selection=[1],
                    named_selection="left",
                )
            )
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")
        p.create.assert_not_called()

    def test_update_feature_validates_named_selection_before_lookup(self):
        model, p, _feat = self.fake()
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_physics(
                    action="update_feature",
                    physics="ht",
                    tag="t1",
                    named_selection="missing",
                )
            )
        self.assertEqual(data["error_code"], "INVALID_ARGUMENT")
        p.feature.assert_not_called()

    def test_valid_named_selection_is_bound(self):
        model, p, feat = self.fake()
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_physics(
                    action="add_feature",
                    physics="ht",
                    feature_type="TemperatureBoundary",
                    tag="t1",
                    named_selection="left",
                )
            )
        self.assertEqual(data["feature"], "t1")
        self.assertEqual(data["selection"], [2])
        feat.selection.return_value.named.assert_called_once_with("left")
        p.create.assert_called_once_with("t1", "TemperatureBoundary", 1)


class MaterialMur(unittest.TestCase):
    def test_mur_is_a_known_material_key(self):
        self.assertIn("mur", s._MATERIAL_KEYS)

    def test_magnetic_diagnose_with_mur_has_no_missing_property_warning(self):
        facts = {
            "components": ["comp1"],
            "geometry": [{"tag": "geom1", "domains": 1, "boundaries": 4}],
            "materials": [{"tag": "mat1", "properties": {"mur": "1000"}, "domains": [1]}],
            "physics": [
                {
                    "tag": "mf",
                    "type": "MagneticFields",
                    "features": [{"tag": "coil1", "type": "Coil", "selection": [1]}],
                }
            ],
            "meshes": [{"tag": "mesh1", "stats": {"elements": 10}}],
            "studies": [{"tag": "std1", "steps": [{"tag": "stat", "type": "Stationary"}]}],
            "solutions": ["sol1"],
            "problems": [],
        }
        model = Mock()
        model.java = Mock()
        model.name.return_value = "demo"
        with patch.object(s, "_collect_facts", return_value=facts):
            detected = s._diagnose_model(model, "magnetic_fields")
        codes = {
            item["code"]
            for item in detected["sections"]["materials"]["warnings"]
        }
        self.assertNotIn("material_properties_not_detected", codes)

        missing_facts = dict(
            facts, materials=[{"tag": "mat1", "properties": {}, "domains": [1]}]
        )
        with patch.object(s, "_collect_facts", return_value=missing_facts):
            missing = s._diagnose_model(model, "magnetic_fields")
        missing_codes = {
            item["code"] for item in missing["sections"]["materials"]["warnings"]
        }
        self.assertIn("material_properties_not_detected", missing_codes)


class ConnectionState(unittest.TestCase):
    def test_ping_failure_clears_connected_flag(self):
        client = Mock()
        client.models.side_effect = RuntimeError("ping failed")
        worker = Mock()
        worker.backend_lost.return_value = False
        state = dict(s.STATE, connected=True, connection_state="unverified")
        with patch.object(s, "CLIENT", client), patch.object(
            s, "WORKER", worker
        ), patch.object(s, "STATE", state):
            with self.assertRaises(s.ClientDisconnected):
                s._connect_or_start(2036, None, None)
            self.assertFalse(state["connected"])
            self.assertEqual(state["connection_state"], "disconnected")

    def test_refresh_state_clears_previous_refresh_error(self):
        client = Mock()
        client.models.side_effect = [RuntimeError("boom"), []]
        state = dict(s.STATE, connected=True)
        with patch.object(s, "CLIENT", client), patch.object(
            s, "MODEL", None
        ), patch.object(s, "STATE", state):
            s._refresh_state()
            self.assertEqual(state["connection_state"], "unverified")
            self.assertEqual(state["last_refresh_error"], "boom")
            self.assertTrue(state["connected"])
            s._refresh_state()
            self.assertEqual(state["connection_state"], "connected")
            self.assertIsNone(state["last_refresh_error"])
            self.assertIsNone(state["disconnected_reason"])
            self.assertEqual(state["models"], [])


class GeometryDimensionValidation(unittest.TestCase):
    def test_invalid_dimension_rejected_before_worker(self):
        for bad in (5, -1):
            data = json.loads(
                s.comsol_geometry(action="create", feature_type="Rectangle", dimension=bad)
            )
            self.assertEqual(data["error_code"], "INVALID_ARGUMENT")
            self.assertIn("1、2 或 3", data["error"])


class StudyRollback(unittest.TestCase):
    def test_create_removes_half_created_study_on_step_failure(self):
        model = Mock()
        j = model.java
        container = j.study.return_value
        container.tags.return_value = []
        st = container.create.return_value
        st.create.side_effect = RuntimeError("bad step type")
        with patch.object(s, "_need_model", return_value=model):
            data = json.loads(
                s.comsol_study(action="create", study="std1", study_type="Bogus")
            )
        self.assertIn("bad step type", data["error"])
        container.remove.assert_called_once_with("std1")

    def test_add_step_removes_step_when_properties_fail(self):
        model = Mock()
        j = model.java
        container = j.study.return_value
        container.tags.return_value = ["std1"]
        st = container
        st.feature.return_value.tags.return_value = []
        with patch.object(s, "_need_model", return_value=model), patch.object(
            s, "_set_props", side_effect=RuntimeError("bad prop")
        ):
            data = json.loads(
                s.comsol_study(
                    action="add_step", study="std1", properties={"tlist": "range(0,1,2)"}
                )
            )
        self.assertIn("bad prop", data["error"])
        st.feature.return_value.remove.assert_called_once_with("stat")


if __name__ == "__main__":
    unittest.main()
