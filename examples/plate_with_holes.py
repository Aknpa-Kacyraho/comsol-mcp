"""End-to-end example through the MCP tool layer: 2D plate with two holes.

Builds geometry, material, physics, selections, a study, a mesh, submits a
background solve, polls the job, evaluates the field, exports a PNG, and saves
the model. Uses only the tool functions exposed by ``comsol_mcp.server`` (the
same functions an MCP client calls); it does not call MPh/Java directly.

    python examples/plate_with_holes.py

Requires COMSOL 6.x and the project virtual environment. The example starts
its own COMSOL server on a random port, so it does not touch a server already
running on 2036. It exits with a non-zero code if any step fails.
"""

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("COMSOL_MCP_HOME", str(ROOT))

import comsol_mcp.server as s

OUT = ROOT / "out"
OUT.mkdir(exist_ok=True)
SOLVE_TIMEOUT = 300


def call(tool: str, **kwargs):
    """Call a tool and fail loudly on a structured error."""
    raw = getattr(s, tool)(**kwargs)
    data = json.loads(raw)
    print(f"[{tool}] {json.dumps(data, ensure_ascii=False)[:300]}", flush=True)
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"{tool} failed: {data['error']}")
    return data


def wait_for_solve() -> dict:
    """Poll comsol_session(action="status") until the background solve finishes."""
    deadline = time.time() + SOLVE_TIMEOUT
    while True:
        status = call("comsol_session", action="status")
        if not status.get("busy"):
            break
        if time.time() > deadline:
            raise TimeoutError(f"solve did not finish in {SOLVE_TIMEOUT}s")
        time.sleep(2)
    last = status.get("last_solve") or {}
    if not last.get("ok"):
        raise RuntimeError(f"solve failed: {last.get('error')}")
    return status


def main() -> int:
    started = False
    try:
        call("comsol_session", action="start", port=0, cores=2)
        started = True
        call("comsol_model", action="new", name="plate_with_holes")

        # Geometry: 0.20 x 0.10 m plate, two circular holes.
        call(
            "comsol_geometry",
            action="create",
            dimension=2,
            tag="r1",
            feature_type="Rectangle",
            properties={"size": ["0.20", "0.10"], "pos": ["0", "0"]},
        )
        call(
            "comsol_geometry",
            action="create",
            dimension=2,
            tag="c1",
            feature_type="Circle",
            properties={"r": "0.015", "pos": ["0.06", "0.05"]},
        )
        call(
            "comsol_geometry",
            action="create",
            dimension=2,
            tag="c2",
            feature_type="Circle",
            properties={"r": "0.010", "pos": ["0.14", "0.05"]},
        )
        call(
            "comsol_geometry",
            action="create",
            dimension=2,
            tag="dif1",
            feature_type="Difference",
            properties={"input": ["r1"], "input2": ["c1", "c2"]},
        )
        built = call("comsol_geometry", action="run", dimension=2)
        if built.get("domains") != 1:
            raise RuntimeError(f"unexpected geometry: {built}")

        call("comsol_material", action="create", preset="copper")
        call("comsol_physics", action="add_interface", physics_type="HeatTransfer", tag="ht")

        # Named selections make the boundary assignment independent of edge numbering.
        call(
            "comsol_geometry",
            action="create_selection",
            tag="left",
            selection_type="Box",
            entity_dim=1,
            box=[-0.001, 0.001, -0.01, 0.11],
        )
        call(
            "comsol_geometry",
            action="create_selection",
            tag="right",
            selection_type="Box",
            entity_dim=1,
            box=[0.199, 0.201, -0.01, 0.11],
        )
        call(
            "comsol_physics",
            action="add_feature",
            physics="ht",
            feature_type="TemperatureBoundary",
            tag="temp_hot",
            named_selection="left",
            properties={"T0": "373.15[K]"},
        )
        call(
            "comsol_physics",
            action="add_feature",
            physics="ht",
            feature_type="TemperatureBoundary",
            tag="temp_cold",
            named_selection="right",
            properties={"T0": "293.15[K]"},
        )

        call("comsol_study", action="create", study="std1", study_type="Stationary")
        mesh = call("comsol_mesh", action="build", level=4)
        print(f"mesh elements: {mesh['stats']['elements']}", flush=True)

        submitted = call("comsol_solve", background=True)
        print(f"job_id: {submitted['job_id']} task_id: {submitted['task_id']}", flush=True)
        status = wait_for_solve()
        print(f"job_status: {status.get('job_status')}", flush=True)

        ev = call("comsol_results", action="eval", expression="T", unit="degC")
        call(
            "comsol_results",
            action="plot",
            expression="T",
            unit="degC",
            title="Plate with two holes — steady-state temperature",
            file=str(OUT / "plate_with_holes.png"),
        )
        saved = call("comsol_model", action="save", path=str(OUT / "plate_with_holes.mph"))
        print(f"saved: {saved['saved']} ({saved['size_bytes']} bytes)", flush=True)
        print(f"T range: {ev['min']:.2f} .. {ev['max']:.2f} degC", flush=True)
        return 0
    finally:
        if started:
            try:
                call("comsol_session", action="stop", stop_server=True)
            except Exception as exc:  # stop is best-effort; the process exits anyway
                print(f"stop skipped: {exc}", flush=True)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
