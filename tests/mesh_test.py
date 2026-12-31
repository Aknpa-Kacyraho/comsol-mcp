"""网格工具回归：尺寸、局部细化、FreeQuad、Map、BndLayer、统计。

独立进程、随机端口。
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HOME = Path(tempfile.mkdtemp(prefix="comsol-mcp-mesh-"))
os.environ["COMSOL_MCP_HOME"] = str(HOME)
os.environ["COMSOL_MCP_IDLE_TIMEOUT"] = "0"

import comsol_mcp.server as s

FAILED = []


def call(tool, **kwargs):
    raw = getattr(s, tool)(**kwargs)
    data = json.loads(raw)
    print(f"[{tool}] {json.dumps(data, ensure_ascii=False)[:300]}")
    return data


def check(label, condition, detail=""):
    print(f"  {'PASS' if condition else 'FAIL'}  {label} {detail}")
    if not condition:
        FAILED.append(label)


def stats_of(data):
    return data.get("stats") or {}


def main():
    t0 = time.time()
    call("comsol_session", action="start", port=0, cores=2)
    call("comsol_model", action="new", name="mesh_test")
    call(
        "comsol_geometry",
        action="create",
        feature_type="Rectangle",
        tag="rect1",
        dimension=2,
        properties={"size": ["0.1", "0.2"], "pos": ["0", "0"]},
    )
    call("comsol_geometry", action="run")

    coarse = call("comsol_mesh", action="build", level=5)
    n_coarse = stats_of(coarse).get("elements") or 0
    check("default mesh", n_coarse > 0, f"elements={n_coarse}")

    fine = call("comsol_mesh", action="size", level=3)
    check("size action", fine.get("level") == 3)

    fine_build = call("comsol_mesh", action="build")
    n_fine = stats_of(fine_build).get("elements") or 0
    check("refined mesh grows", n_fine > n_coarse, f"{n_coarse} -> {n_fine}")
    check("quality reported", 0 < (stats_of(fine_build).get("min_quality") or 0) <= 1)

    local = call(
        "comsol_mesh",
        action="add",
        feature_type="Size",
        tag="size_edge",
        selection=[1],
        entity_dim=1,
        properties={"custom": "on", "hmax": 0.002},
    )
    check("local size added", local.get("feature") == "size_edge")
    check("local size moved before grid", local.get("moved_before_grid") is True)

    local_build = call("comsol_mesh", action="build")
    n_local = stats_of(local_build).get("elements") or 0
    check("local refinement grows", n_local > n_fine, f"{n_fine} -> {n_local}")

    listed = call("comsol_mesh", action="list")
    types = [f["type"] for f in listed.get("features", [])]
    check("feature list", "Size" in types and "FreeTri" in types, f"{types}")

    # FreeQuad：删掉 FreeTri，换四边形
    call("comsol_mesh", action="remove", tag="ftri1")
    quad = call("comsol_mesh", action="add", feature_type="FreeQuad", tag="fq1")
    check("quad added", quad.get("feature") == "fq1")
    quad_build = call("comsol_mesh", action="build")
    quad_elems = stats_of(quad_build).get("elements") or 0
    check("quad mesh", quad_elems > 0, f"elements={quad_elems}")

    # Map：结构化网格
    call("comsol_mesh", action="remove", tag="fq1")
    mapped = call(
        "comsol_mesh",
        action="add",
        feature_type="Map",
        tag="map1",
        selection=[1],
        entity_dim=2,
    )
    check("map added", mapped.get("feature") == "map1")
    map_build = call("comsol_mesh", action="build")
    map_stats = stats_of(map_build)
    check("map mesh", (map_stats.get("elements") or 0) > 0, f"elements={map_stats.get('elements')}")
    check("map quality perfect", (map_stats.get("min_quality") or 0) >= 0.99, f"minq={map_stats.get('min_quality')}")

    # BndLayer：先删 Map，回 FreeTri，再加边界层
    call("comsol_mesh", action="remove", tag="map1")
    call("comsol_mesh", action="add", feature_type="FreeTri", tag="ftri1")
    bl = call("comsol_mesh", action="add", feature_type="BndLayer", tag="bl1")
    check("bndlayer added", bl.get("feature") == "bl1")
    blp = call(
        "comsol_mesh",
        action="add",
        feature_type="BndLayerProp",
        tag="blp1",
        parent="bl1",
        selection=[1, 2, 3, 4],
        entity_dim=1,
        properties={
            "blnlayers": 4,
            "blstretch": 1.2,
            "inittype": "blhmin",
            "blhmin": 0.002,
        },
    )
    check("bndlayer prop", blp.get("feature") == "blp1")
    bl_build = call("comsol_mesh", action="build")
    bl_stats = stats_of(bl_build)
    check("bndlayer mesh", (bl_stats.get("elements") or 0) > n_local, f"elements={bl_stats.get('elements')}")

    # 3D Sweep：圆柱六面体，源面走命名选择 sourceface
    call("comsol_model", action="new", name="sweep3d")
    call("comsol_params", values={"R": "0.03[m]", "H": "0.1[m]"})
    call(
        "comsol_geometry",
        action="create",
        feature_type="Cylinder",
        tag="cyl1",
        properties={"r": "R", "h": "H", "pos": [0, 0, 0]},
    )
    call("comsol_geometry", action="run")
    call("comsol_mesh", action="build", level=5)
    call("comsol_mesh", action="remove", tag="ftet1")
    sweep = call(
        "comsol_mesh",
        action="add",
        feature_type="Sweep",
        tag="swe1",
        selection=[3],
        entity_dim=2,
        selection_name="sourceface",
        properties={"element": "hex"},
    )
    check("sweep added", sweep.get("feature") == "swe1")
    call(
        "comsol_mesh",
        action="add",
        feature_type="Distribution",
        tag="dis1",
        parent="swe1",
        properties={"numelem": 10},
    )
    sweep_build = call("comsol_mesh", action="build")
    sweep_stats = stats_of(sweep_build)
    n_sweep = sweep_stats.get("elements") or 0
    check("sweep hex mesh", 400 <= n_sweep <= 500, f"elements={n_sweep}")
    check(
        "sweep quality",
        (sweep_stats.get("min_quality") or 0) > 0.5,
        f"minq={sweep_stats.get('min_quality')}",
    )

    bad = call("comsol_mesh", action="nonsense")
    check("bad mesh action", "error" in bad)

    print(f"\nfinished in {time.time()-t0:.1f}s")
    if FAILED:
        print(f"\n{len(FAILED)} failed: {FAILED}")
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
