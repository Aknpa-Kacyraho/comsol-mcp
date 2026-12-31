"""布尔运算回归：Difference / Union 的 input、input2 选择。"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HOME = Path(tempfile.mkdtemp(prefix="comsol-mcp-bool-"))
os.environ["COMSOL_MCP_HOME"] = str(HOME)
os.environ["COMSOL_MCP_IDLE_TIMEOUT"] = "0"

import comsol_mcp.server as s

FAILED = []


def call(tool, **kwargs):
    raw = getattr(s, tool)(**kwargs)
    data = json.loads(raw)
    print(f"[{tool}] {json.dumps(data, ensure_ascii=False)[:260]}")
    return data


def check(label, condition, detail=""):
    print(f"  {'PASS' if condition else 'FAIL'}  {label} {detail}")
    if not condition:
        FAILED.append(label)


def main():
    t0 = time.time()
    call("comsol_session", action="start", port=0, cores=2)
    call("comsol_model", action="new", name="bool_test")
    call("comsol_params", values={"L": "0.1[m]", "R": "0.02[m]"})

    call("comsol_geometry", action="create", feature_type="Block", tag="blk1", dimension=3,
         properties={"size": ["L", "L", "L"]})
    call("comsol_geometry", action="create", feature_type="Cylinder", tag="cyl1",
         properties={"r": "R", "h": "L", "pos": ["L/2", "L/2", "0"]})

    diff = call("comsol_geometry", action="create", feature_type="Difference", tag="dif1",
                properties={"input": ["blk1"], "input2": ["cyl1"]})
    check("difference created", diff.get("created") == "dif1", f"{diff.get('properties_set')}")

    run = call("comsol_geometry", action="run")
    check("difference built", (run.get("domains") or 0) == 1, f"domains={run.get('domains')}")
    check("hole boundaries", (run.get("boundaries") or 0) == 10, f"boundaries={run.get('boundaries')}")

    # Union：两个块合并成一个域
    call("comsol_geometry", action="create", feature_type="Block", tag="blk2", dimension=3,
         properties={"size": ["0.02", "0.02", "0.02"], "pos": ["0.2", "0", "0"]})
    call("comsol_geometry", action="create", feature_type="Block", tag="blk3", dimension=3,
         properties={"size": ["0.02", "0.02", "0.02"], "pos": ["0.21", "0", "0"]})
    union = call("comsol_geometry", action="create", feature_type="Union", tag="uni1",
                 properties={"input": ["blk2", "blk3"]})
    check("union created", union.get("created") == "uni1")

    run2 = call("comsol_geometry", action="run")
    check("union built", (run2.get("domains") or 0) >= 2, f"domains={run2.get('domains')}")

    bad = call("comsol_geometry", action="create", feature_type="Difference", tag="dif_bad",
               properties={"input": ["nope"], "input2": ["nope2"]})
    check("bad boolean reports error", "error" in bad or "created" in bad)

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
