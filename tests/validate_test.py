"""验证优先回归：comsol_diagnose 的结构、物理预检和结果求值。

独立进程、随机端口，不影响正在运行的 COMSOL 会话。

    python tests/validate_test.py
"""

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HOME = Path(tempfile.mkdtemp(prefix="comsol-mcp-validate-"))
os.environ["COMSOL_MCP_HOME"] = str(HOME)
os.environ.setdefault("COMSOL_MCP_IDLE_TIMEOUT", "0")

import comsol_mcp.server as s

FAILED = []


def call(tool, **kwargs):
    raw = getattr(s, tool)(**kwargs)
    data = json.loads(raw)
    print(f"[{tool}] {json.dumps(data, ensure_ascii=False)[:400]}")
    return data


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"  {status}  {label} {detail}")
    if not condition:
        FAILED.append(label)


def main():
    t0 = time.time()
    print(f"work dir: {HOME}")
    call("comsol_session", action="start", port=0, cores=2)
    call("comsol_model", action="new", name="validate")

    empty = call("comsol_diagnose")
    check("empty model invalid", empty.get("ok") is False)
    codes = {item["code"] for item in empty.get("issues", [])}
    check("empty model missing geometry", "missing_geometry" in codes or "missing_component" in codes, str(codes))
    check("empty model next step geometry", (empty.get("next_steps") or [{}])[0].get("step") == "geometry", str(empty.get("next_steps")))

    # 2D 带孔板：只建到“有驱动边界”的可求解状态
    call("comsol_geometry", action="create", dimension=2, tag="r1", feature_type="Rectangle",
         properties={"size": ["0.10", "0.06"], "pos": ["0", "0"]})
    call("comsol_geometry", action="create", dimension=2, tag="c1", feature_type="Circle",
         properties={"r": "0.012", "pos": ["0.05", "0.03"]})
    call("comsol_geometry", action="create", dimension=2, tag="dif1", feature_type="Difference",
         properties={"input": ["r1"], "input2": ["c1"]})
    call("comsol_geometry", action="run", dimension=2)
    call("comsol_material", action="create", preset="copper")
    mat = call("comsol_material", action="list")
    props = mat["materials"][0]["properties"]
    check("material properties readable", "thermalconductivity" in props, str(props))

    schema = call(
        "comsol_help",
        kind="geometry_feature",
        tag="r1",
    )
    schema_names = {item["name"] for item in schema.get("properties", [])}
    check("schema geometry properties", "size" in schema_names and "pos" in schema_names, str(sorted(schema_names)[:10]))

    call("comsol_physics", action="add_interface", physics_type="HeatTransfer", tag="ht")
    before = call("comsol_diagnose")
    check("physics inferred", before.get("physics_type") == "heat_transfer", str(before.get("physics_type")))
    boundary_codes = {item["code"] for item in before.get("issues", [])}
    check("missing heat driving detected", "heat_no_driving_condition" in boundary_codes, str(boundary_codes))
    check("next step boundaries", (before.get("next_steps") or [{}])[0].get("step") == "boundaries", str(before.get("next_steps")))

    call("comsol_geometry", action="create_selection", tag="left", selection_type="Box", entity_dim=1,
         box=[-0.001, 0.001, -0.01, 0.07])
    call("comsol_geometry", action="create_selection", tag="right", selection_type="Box", entity_dim=1,
         box=[0.099, 0.101, -0.01, 0.07])
    call("comsol_physics", action="add_feature", physics="ht", feature_type="TemperatureBoundary",
         tag="temp_hot", named_selection="left", properties={"T0": "373.15[K]"})
    call("comsol_physics", action="add_feature", physics="ht", feature_type="TemperatureBoundary",
         tag="temp_cold", named_selection="right", properties={"T0": "293.15[K]"})

    feat_schema = call("comsol_help", kind="physics_feature", physics="ht", feature="temp_hot")
    feat_props = {item["name"]: item.get("value") for item in feat_schema.get("properties", [])}
    check("schema physics feature T0", feat_props.get("T0") == "373.15[K]", str(feat_props.get("T0")))

    mat_schema = call("comsol_help", kind="material", tag="mat1")
    mat_names = {item["name"] for item in mat_schema.get("properties", [])}
    check("schema material properties", "thermalconductivity" in mat_names, str(sorted(mat_names)[:10]))

    call("comsol_mesh", action="build", level=5)
    call("comsol_study", action="create", study="std1", study_type="Stationary")

    mesh_schema = call("comsol_help", kind="mesh_feature", tag="size")
    check("schema mesh feature", mesh_schema.get("count", 0) > 0, str(mesh_schema.get("error")))
    study_schema = call("comsol_help", kind="study_step", tag="std1", feature="stat")
    check("schema study step", study_schema.get("count", 0) > 0, str(study_schema.get("error")))

    setup = call("comsol_diagnose")
    check("setup valid before solve", setup.get("ok") is True, str(setup.get("issues")))
    study_warnings = {
        item["code"]
        for item in setup.get("sections", {}).get("study", {}).get("warnings", [])
    }
    check("not solved is a warning", "not_solved" in study_warnings, str(study_warnings))

    blocked = call("comsol_diagnose", include_results=True)
    result_codes = {
        item["code"]
        for item in blocked.get("sections", {}).get("results", {}).get("issues", [])
    }
    check("include_results blocks without solution", "no_solution_for_results" in result_codes, str(result_codes))

    call("comsol_solve")
    after = call("comsol_diagnose", include_results=True)
    check("solved model valid", after.get("ok") is True, str(after.get("issues")))
    values = after.get("sections", {}).get("results", {}).get("values") or {}
    check("result T evaluated", bool(values.get("T", {}).get("finite")), str(values.get("T")))
    check("next step results", (after.get("next_steps") or [{}])[0].get("step") == "results", str(after.get("next_steps")))

    versioned = call("comsol_model", action="save", path=str(HOME / "validate.mph"), version=True)
    check("versioned save ok", versioned.get("versioned") is True and Path(versioned.get("saved", "")).exists(), str(versioned.get("saved")))
    check("versioned name has timestamp", "_" in Path(versioned.get("saved", "")).stem, str(versioned.get("saved")))

    report = call("comsol_results", action="report", expressions=["T"], file=str(HOME / "report.md"))
    report_path = Path(report.get("report", ""))
    check("report generated", report_path.exists(), str(report_path))
    check(
        "report has result section",
        "## 结果" in report_path.read_text(encoding="utf-8") and "T" in report_path.read_text(encoding="utf-8"),
    )
    check("report image generated", bool(report.get("image")) and Path(report["image"]).exists(), str(report.get("image")))

    status_res = json.loads(s.resource_status())
    tree_res = json.loads(s.resource_model_tree())
    param_res = json.loads(s.resource_model_parameters())
    validation_res = json.loads(s.resource_model_validation())
    check("resource status", status_res.get("connected") is True)
    check("resource model tree", isinstance(tree_res, dict) and "components" in tree_res, str(list(tree_res)[:8]))
    check("resource parameters", isinstance(param_res, dict) and "parameters" in param_res, str(list(param_res)[:8]))
    check("resource validation", "sections" in validation_res and "next_steps" in validation_res)

    resources = asyncio.run(s.mcp.list_resources())
    uris = {str(item.uri) for item in resources}
    expected = {
        "comsol://status",
        "comsol://model/tree",
        "comsol://model/parameters",
        "comsol://model/validation",
    }
    check("MCP resources registered", expected <= uris, str(sorted(uris)))

    # 去掉两个温度边界，驱动条件消失
    call("comsol_physics", action="remove_feature", physics="ht", tag="temp_hot")
    call("comsol_physics", action="remove_feature", physics="ht", tag="temp_cold")
    broken = call("comsol_diagnose")
    broken_codes = {item["code"] for item in broken.get("issues", [])}
    check("removed boundaries detected", "heat_no_driving_condition" in broken_codes, str(broken_codes))

    # 选择为空的温度边界不应被算作有效驱动
    call(
        "comsol_physics",
        action="add_feature",
        physics="ht",
        feature_type="TemperatureBoundary",
        tag="temp_empty",
        properties={"T0": "300[K]"},
    )
    empty = call("comsol_diagnose")
    empty_codes = {item["code"] for item in empty.get("issues", [])}
    empty_warnings = {
        item["code"]
        for item in empty.get("sections", {}).get("boundaries", {}).get("warnings", [])
    }
    check("empty selection is not driving", "heat_no_driving_condition" in empty_codes, str(empty_codes))
    check("empty selection warned", "empty_selection" in empty_warnings, str(empty_warnings))

    print(f"\nfinished in {time.time()-t0:.1f}s")
    if FAILED:
        print(f"\n{len(FAILED)} check(s) failed: {FAILED}")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        try:
            s.comsol_session(action="stop", stop_server=True)
        except Exception:
            pass
