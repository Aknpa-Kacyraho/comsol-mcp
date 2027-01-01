# -*- coding: utf-8 -*-
"""Live verification for 0.8.2 self-check fixes (real COMSOL 6.4, random port, temp HOME)."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(r"D:\Works\Codex\comsol-bridge")
sys.path.insert(0, str(ROOT))
HOME = Path(tempfile.mkdtemp(prefix="comsol-mcp-082-"))
os.environ["COMSOL_MCP_HOME"] = str(HOME)
os.environ["COMSOL_MCP_IDLE_TIMEOUT"] = "0"
os.environ["COMSOL_MCP_BACKEND_CHECK"] = "0"

import comsol_mcp.server as s  # noqa: E402

FAILED = []


def call(tool, **kw):
    data = json.loads(getattr(s, tool)(**kw))
    print(f"[{tool}] {json.dumps(data, ensure_ascii=False)[:320]}")
    return data


def py(code):
    return call("comsol_python", code=code).get("result")


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label} {detail}")
    if not cond:
        FAILED.append(label)


def main():
    t0 = time.time()
    call("comsol_start", port=0, cores=2)
    call("comsol_open", new=True, name="verify082")

    # --- geometry dimension validation (before any model mutation) ---
    comps_before = py("[str(t) for t in model.java.modelNode().tags()]")
    bad_dim = json.loads(
        s.comsol_geometry(action="create", feature_type="Rectangle", dimension=5)
    )
    check("geometry dim=5 rejected", bad_dim.get("error_code") == "INVALID_ARGUMENT", bad_dim)
    comps_after = py("[str(t) for t in model.java.modelNode().tags()]")
    check("geometry bad dim leaves no component", comps_before == comps_after, f"{comps_before}->{comps_after}")

    call("comsol_geometry", action="create", feature_type="Rectangle", tag="r1",
         dimension=2, properties={"size": ["0.1", "0.2"], "pos": ["0", "0"]})
    call("comsol_geometry", action="run")

    # --- mesh list/stats do not create mesh1 ---
    tags_before = py("[str(t) for t in model.java.modelNode('comp1').mesh().tags()]")
    listed = call("comsol_mesh", action="list")
    check("mesh list on fresh comp: mesh=None", listed.get("mesh") is None, listed.get("mesh"))
    check("mesh list has empty stats", (listed.get("stats") or {}).get("elements") == 0)
    stats = call("comsol_mesh", action="stats")
    check("mesh stats on fresh comp: mesh=None", stats.get("mesh") is None)
    tags_after = py("[str(t) for t in model.java.modelNode('comp1').mesh().tags()]")
    check("mesh list/stats did NOT create mesh1", tags_before == [] and tags_after == [], f"{tags_before}->{tags_after}")

    # --- mesh build(level) on fresh and built mesh ---
    b1 = call("comsol_mesh", action="build", level=5)
    n1 = (b1.get("stats") or {}).get("elements") or 0
    check("fresh build(level=5) > 0", n1 > 0, f"elements={n1}")
    check("build response has features", isinstance(b1.get("features"), list) and len(b1["features"]) >= 1,
          [f.get("tag") for f in b1.get("features", [])])
    hauto1 = py("str(model.java.modelNode('comp1').mesh('mesh1').feature('size').getString('hauto'))")
    check("hauto after build(level=5) == 5", hauto1 == "5", hauto1)

    b2 = call("comsol_mesh", action="build", level=3)
    n2 = (b2.get("stats") or {}).get("elements") or 0
    hauto2 = py("str(model.java.modelNode('comp1').mesh('mesh1').feature('size').getString('hauto'))")
    check("build(level=3) on built mesh refines", n2 > n1, f"{n1} -> {n2}")
    check("hauto after build(level=3) == 3", hauto2 == "3", hauto2)

    bad_lv = json.loads(s.comsol_mesh(action="build", level=99))
    check("mesh build level=99 rejected", bad_lv.get("error_code") == "INVALID_ARGUMENT", bad_lv)
    bad_sz = json.loads(s.comsol_mesh(action="size", level=0, size=12))
    check("mesh size=12 rejected", bad_sz.get("error_code") == "INVALID_ARGUMENT", bad_sz)

    # --- selection entity_dim=0 (point), None (auto), 1 (boundary) ---
    pts = call("comsol_selection", action="create", tag="pts", selection_type="Box",
               box=[-0.01, 0.11, -0.01, 0.21], entity_dim=0)
    check("2D point Box selection -> 4 points", sorted(pts.get("entities") or []) == [1, 2, 3, 4], pts.get("entities"))
    check("point selection entity_dim=0", pts.get("entity_dim") == 0)
    pts_ex = call("comsol_selection", action="create", tag="pts_ex", selection_type="Explicit",
                  entity_dim=0, entities=[1, 2])
    check("Explicit point selection [1,2]", pts_ex.get("entities") == [1, 2], pts_ex.get("entities"))
    dom_all = call("comsol_selection", action="create", tag="dom_all", selection_type="Box",
                   box=[-0.01, 0.11, -0.01, 0.21])
    check("omitted entity_dim -> auto 2D domain", dom_all.get("entity_dim") == 2 and dom_all.get("entities") == [1], dom_all)
    left_edge = call("comsol_selection", action="create", tag="left_edge", selection_type="Box",
                     entity_dim=1, box=[-0.001, 0.001, -0.01, 0.21])
    right_edge = call("comsol_selection", action="create", tag="right_edge", selection_type="Box",
                      entity_dim=1, box=[0.099, 0.101, -0.01, 0.21])
    check("left/right boundary selections non-empty", bool(left_edge.get("entities")) and bool(right_edge.get("entities")),
          f"{left_edge.get('entities')} / {right_edge.get('entities')}")

    # --- material mur ---
    mat = call("comsol_material", action="create", preset="copper", selection=[1])
    check("material created", mat.get("material") == "mat1")
    upd = call("comsol_material", action="update", tag="mat1", properties={"mur": "1000"})
    check("material update mur", "mur" in (upd.get("properties_set") or []), upd.get("properties_set"))
    mats = call("comsol_material", action="list")
    props = (mats.get("materials") or [{}])[0].get("properties") or {}
    check("material list exposes mur", props.get("mur") == "1000", props.get("mur"))

    # --- physics named selection validation before create ---
    iface = call("comsol_physics", action="add_interface", physics_type="HeatTransfer", tag="ht")
    before_feats = [f["tag"] for f in (call("comsol_physics", action="list").get("physics") or [{}])[0].get("features", [])]
    missing = json.loads(s.comsol_physics(action="add_feature", physics="ht", feature_type="TemperatureBoundary",
                                          tag="bad1", named_selection="nope"))
    check("physics missing named_selection -> INVALID_ARGUMENT",
          missing.get("error_code") == "INVALID_ARGUMENT" and "comsol_selection" in missing.get("error", ""), missing)
    both = json.loads(s.comsol_physics(action="add_feature", physics="ht", feature_type="TemperatureBoundary",
                                       tag="bad2", selection=[1], named_selection="left_edge"))
    check("physics selection+both -> INVALID_ARGUMENT", both.get("error_code") == "INVALID_ARGUMENT", both)
    after_feats = [f["tag"] for f in (call("comsol_physics", action="list").get("physics") or [{}])[0].get("features", [])]
    check("failed physics adds leave no half-created feature", before_feats == after_feats, f"{before_feats} vs {after_feats}")

    t_left = call("comsol_physics", action="add_feature", physics="ht", feature_type="TemperatureBoundary",
                  tag="temp_left", named_selection="left_edge", properties={"T0": "373.15[K]"})
    check("physics valid named_selection works", t_left.get("feature") == "temp_left" and bool(t_left.get("selection")),
          t_left.get("selection"))
    t_right = call("comsol_physics", action="add_feature", physics="ht", feature_type="TemperatureBoundary",
                   tag="temp_right", named_selection="right_edge", properties={"T0": "293.15[K]"})
    check("second boundary added", t_right.get("feature") == "temp_right")

    # --- study + solve + dataset label with "/" ---
    study = call("comsol_study", action="create", study_type="Stationary")
    check("study created", study.get("created") == "std1")
    solved = call("comsol_solve")
    check("solved", "elapsed_s" in solved, solved.get("elapsed_s"))
    dsets = solved.get("datasets") or []
    label = dsets[0]["label"] if dsets else ""
    check("dataset label contains '/'", "/" in label, label)
    ev = call("comsol_eval", expression="T", unit="degC", dataset=label)
    check("eval by label works", "error" not in ev and abs(ev.get("max", 0) - 100) < 0.01 and ev.get("dataset") == "dset1",
          f"max={ev.get('max')} dataset={ev.get('dataset')} err={ev.get('error')}")
    ex = call("comsol_export", expression="T", file="by_label_082.csv", unit="degC", dataset=label)
    check("export by label works", "error" not in ex and ex.get("dataset") == "dset1" and ex.get("rows", 0) > 0,
          f"dataset={ex.get('dataset')} rows={ex.get('rows')} err={ex.get('error')}")
    check("export file exists", Path(ex.get("file", "")).exists())

    # --- background solve operation name ---
    bg = call("comsol_solve", background=True)
    tid = bg.get("task_id")
    status = None
    for _ in range(200):
        status = call("comsol_status")
        recent = (status.get("worker") or {}).get("recent_tasks") or []
        match = next((r for r in recent if r.get("task_id") == tid), None)
        if match and match.get("status") in ("succeeded", "failed"):
            break
        time.sleep(0.2)
    match = next((r for r in ((status or {}).get("worker") or {}).get("recent_tasks", []) if r.get("task_id") == tid), {})
    check("background solve operation == comsol_solve",
          bg.get("task_id") is not None and match.get("operation") == "comsol_solve" and match.get("status") == "succeeded",
          f"{tid} {match.get('operation')} {match.get('status')}")

    print(f"\nfinished in {time.time()-t0:.1f}s")
    if FAILED:
        print(f"\n{len(FAILED)} failed: {FAILED}")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        try:
            s.comsol_stop(stop_server=True)
        except Exception:
            pass
    sys.exit(code)
