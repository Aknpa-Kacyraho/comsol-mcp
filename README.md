**English** | [简体中文](README.zh-CN.md)

# comsol-mcp

An MCP server that lets AI assistants drive **COMSOL Multiphysics** on Windows: build geometry, set parameters, generate meshes, solve studies, evaluate fields, and export plots — while your COMSOL Desktop stays connected to the same live session.

Built on [MPh](https://github.com/MPh-py/MPh) (the Python bridge to the COMSOL Java API) and the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk).

```
MCP client (opencode / Claude Desktop / Cline / ...)
        │  stdio
        ▼
  comsol_mcp/server.py  ──MPh + JPype──▶  COMSOL Multiphysics server (:2036)
                                                    ▲
                                            COMSOL Desktop (client mode)
```

## Features

- **Live session sharing** — start the server, connect COMSOL Desktop in client mode, and watch changes appear in the GUI as the model is edited.
- **Full workflow** — parameters, geometry, physics, materials, mesh, study, solve, evaluate, plot.
- **Escape hatch** — `comsol_python` runs arbitrary Python against the raw `com.comsol.model.Model` Java object, so nothing is out of reach.
- **Long solves** — background solving with status polling instead of blocked tool calls.
- **Safe saves** — timestamped `.bak-*` backups before overwriting a model.

## 0.6.0 Notes

After restarting the MCP server, call `comsol_status` and confirm that `mcp_version` is `0.6.0`. This release comes from a full 1D transmission-line matching run:

- **Compact solve results**: `comsol_solve` no longer returns dozens of solution names; it returns `solutions_count` plus `datasets` (`tag`, `label`, `solution`, `has_data`). Pass the `tag` directly as `dataset` to `comsol_eval` / `comsol_export` / `comsol_plot`.
- **New tool `comsol_datasets`**: list datasets and whether they hold solution data. After opening a delivered/cleared `.mph`, `has_data=false` means the data was cleared — run `comsol_solve` first.
- **Actionable empty-data errors**: evaluating/exporting a dataset without data returns `NO_SOLUTION_DATA` with a `hint` (including `dataset` and `expression`), instead of a raw COMSOL message.
- **Free memory**: `comsol_model(action="clear_data", scope="solutions|plots|mesh|all")` clears computed data while keeping the setup (parameters, studies, plot groups, dataset nodes). Re-solving restores the data. Clear once after exporting when a sweep has many points or the machine has little RAM, to avoid COMSOL server running out of memory.
- **Fast fail on backend crash**: a background thread probes the COMSOL server port every 2 s; two consecutive failures mark `connection_state="backend_lost"`. The in-flight call returns `BACKEND_LOST` within one 0.5 s poll and later calls fail immediately with a hint to restart the MCP server, instead of hanging until the client times out. `comsol_status` adds `backend_reachable` / `backend_checked`.
- `comsol_help(topic="datasets")` summarises datasets, clearing data and memory/crash handling; `comsol_start` documents `cores` and memory advice.
- The probe interval is configurable via `COMSOL_MCP_BACKEND_CHECK` (seconds, `0` disables).

Offline regression tests add `tests/test_backend.py`; live COMSOL verification covers solve → datasets → evaluate → clear → re-solve → backend loss.

## 0.5.0 Notes

After restarting the MCP server, call `comsol_status` and confirm that `mcp_version` is `0.5.0`. `version` still reports the COMSOL version.

- `dataset` in `comsol_eval` and `comsol_export` accepts a dataset label or name; if a label and a name collide, the label takes precedence. Leave it empty to use the default dataset.
- Evaluation, diagnostics, and reports compute complex-valued statistics by magnitude. Evaluation returns `statistic="magnitude"`, and the `value` of a complex scalar includes `real` and `imag`. Statistics exclude non-finite values and report their count in `nonfinite_count`; when no valid values exist, the statistic is `null`.
- Exporting complex values writes separate real and imaginary columns. By default only the spatial coordinates matching the result shape are written; omitted axes are listed in `skipped_axes`. When explicitly requested axes cannot be aligned, the tool raises an error before opening the file.
- Solving returns `MODEL_BUSY` while an operation is executing or queued. Wait for the current operation to finish, confirm the active model, then submit again. Background failures can be inspected via `last_solve.job_id`.
- Consecutive saves with `version=true` within the same server: same-second name collisions automatically get `-2`, `-3`. Multiple servers should use different output paths.

For example, first confirm the dataset containing the frequency-sweep solution, then export the complex reflection coefficient using its actual label.

```python
comsol_export(expression="tl.S11", dataset="dset4", axis_expression="freq", file="out/S11.csv")
```

Offline regression tests can be run with `python -B -m unittest discover -s tests -p "test_*.py"`. Real-solve verification uses `python tests/smoke_test.py`.

## Requirements

| | |
|---|---|
| OS | Windows 10/11 (tested). Core logic is cross-platform; screenshot and some helpers are Windows-only. |
| COMSOL | Multiphysics 6.x with a valid license (tested on 6.4.0.429). |
| Python | 3.11+ |
| Java | Bundled with COMSOL; no separate JDK needed. |

`COMSOL_ROOT` is optional — MPh discovers installed COMSOL versions from the Windows registry.

## Installation

```powershell
git clone https://github.com/Aknpa-Kacyraho/comsol-mcp
cd comsol-mcp

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

Verify:

```powershell
python -c "import comsol_mcp; print(comsol_mcp.__version__)"
python tests\smoke_test.py
python tests\modeling_test.py
python tests\full_test.py
python tests\edge_test.py
python tests\mesh_test.py
python tests\boolean_test.py
python tests\stability_test.py
python tests\validate_test.py
```

Each test starts its own COMSOL server on a random port and cleans up after itself.

## Configure your MCP client

### opencode

```jsonc
{
  "mcp": {
    "comsol": {
      "type": "local",
      "command": [
        "C:\\path\\to\\comsol-mcp\\.venv\\Scripts\\python.exe",
        "C:\\path\\to\\comsol-mcp\\server.py"
      ],
      "cwd": "C:\\path\\to\\comsol-mcp",
      "environment": {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8"
      },
      "enabled": true,
      "timeout": 3600000
    }
  }
}
```

`timeout` is in milliseconds. Keep it large so long solves are not cut off.

### Claude Desktop

```json
{
  "mcpServers": {
    "comsol": {
      "command": "C:\\path\\to\\comsol-mcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\comsol-mcp\\server.py"],
      "env": {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8"
      }
    }
  }
}
```

### DeepSeek Harness (DSH)

Add an entry to `home/cordis.patch.yml` (under `insert`):

```yaml
    - id: mcp-comsol
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: comsol
        transport: stdio
        command: 'C:/path/to/comsol-mcp/.venv/Scripts/python.exe'
        args:
          - 'C:/path/to/comsol-mcp/server.py'
        cwd: 'C:/path/to/comsol-mcp'
        env:
          PYTHONUTF8: '1'
          PYTHONIOENCODING: 'utf-8'
        toolCallTimeoutMs: 3600000
```

Tools then appear as `mcp__comsol__*`. Restart DSH to pick up the change.

### Cline / other stdio clients

Use the same command and args as Claude Desktop. Any client that speaks
stdio MCP works; the server only writes logs to `logs/` and nothing to stdout
except protocol messages.

## Tools

| Tool | What it does |
|---|---|
| `comsol_status` | Connection state, port, backend reachability, loaded models, current model, background job status |
| `comsol_start` | Connect to an existing server or start one (default port 2036); `cores` limits solver cores (use 2–4 on low-memory machines) |
| `comsol_stop` | Disconnect and optionally shut the server down |
| `comsol_open` | Open a `.mph` file or create a new model |
| `comsol_use` | Switch the active model when several are loaded |
| `comsol_save` | Save or save-as; `version=true` writes `<name>_<timestamp>.mph`; copies a timestamped backup before writing and reports `SAVE_LOCKED` / `SAVE_PERMISSION_DENIED` instead of losing the original |
| `comsol_inspect` | Structured model tree: parameters, geometry, physics, selections, materials, mesh, studies, results |
| `comsol_datasets` | Dataset list: `tag`, `label`, `solution`, `has_data` (whether solution data exists or was cleared) |
| `comsol_geometry` | Create/update/delete/build geometry features: Block, Cylinder, Sphere, Rectangle, Circle, Import, booleans |
| `comsol_physics` | Create physics interfaces and features, bind selections, set properties |
| `comsol_selection` | Named Box / Ball / Explicit selections, then reuse them in boundary conditions |
| `comsol_diagnose` | Pre-solve validation: geometry, materials, physics-specific boundary checks, mesh quality, study/result state; returns `sections`, `issues`, `warnings`, `recommendations`, `next_steps` |
| `comsol_help` | Offline cheat sheets for geometry, heat, solid, flow, electrostatics, selection, mesh, transmission line, datasets/memory |
| `comsol_material` | Materials from built-in presets (copper/aluminum/steel/silicon/water/air) or custom properties |
| `comsol_properties` | List settable property names and current values for physics/geometry/material/mesh/study nodes before writing `properties` |
| `comsol_params` | Read or set global parameters (`200[A]`, `1.5[mm]`, ...) |
| `comsol_sweep` | Add a parametric sweep (parameter names + value lists, units inferred) |
| `comsol_mesh` | Mesh sequences: feature tree, global size levels, local `Size` refinement, FreeTri/FreeQuad/Map/Sweep, boundary layers, quality stats |
| `comsol_study` | List/create studies and steps (Stationary/Transient/Eigenfrequency/Frequency), set step properties |
| `comsol_solve` | Run a study, foreground or background; returns `job_id`, `solutions_count` and `datasets` (`tag`/`label`/`has_data`), tracks running/completed/failed |
| `comsol_eval` | Evaluate an expression, return min/max/mean; returns `NO_SOLUTION_DATA` when the dataset has no computed data |
| `comsol_plot` | Render a 1D line graph or 2D/3D surface plot of any expression and export PNG; `dataset` selects parametric solutions |
| `comsol_report` | Generate a Markdown report (parameters, geometry, materials, mesh, validation, result stats) plus a PNG |
| `comsol_export` | Export field values (with coordinates or a sweep axis) to CSV; `dataset` takes a dataset tag or label |
| `comsol_model` | List, remove from memory, or rename loaded models; `action="clear_data"` clears computed data (`scope=solutions/plots/mesh/all`) while keeping the setup |
| `comsol_python` | Execute Python against the COMSOL Java API |
| `comsol_desktop` | Launch COMSOL Desktop and connect it to the running server |
| `comsol_screenshot` | Capture the COMSOL window so the assistant can see the current UI |

## Stability and failure semantics

- All COMSOL Java calls go through one worker thread. Parallel tool calls queue; they never touch the JVM from another thread.
- Long calls return a `task_id`; a client-side wait timeout means **still running**, not failed. `comsol_status` exposes `worker.current`, `worker.pending` and the last five tasks.
- While a solve is running, only `comsol_status` is available. Other tools fail fast with `MODEL_BUSY` instead of hanging in the queue.
- `comsol_save` copies a timestamped backup before writing. On failure it returns `save_succeeded`, `backup_created` and `original_integrity_verified`; a `true` file-exists check does not prove the old content is intact, so keep the backup.
- `comsol_stop` releases the client, but the JVM cannot be re-created in the same process. Restart the MCP server to reconnect.
- A background thread probes the COMSOL server port. If the backend crashes (often out of memory) or is killed, the state becomes `backend_lost`, the in-flight call returns `BACKEND_LOST`, and later calls fail fast with a hint to restart the MCP server; model files on disk are unaffected.
- `comsol_model(action="clear_data")` frees solution/plot/mesh data while keeping parameters, studies, plot groups and dataset nodes; re-solving restores the data.
- The idle watchdog exits only when `busy=false` **and** the worker queue is empty, so a long foreground solve is never killed.
- `comsol_status` also reports worker liveness, the current task, recent task results, and backend reachability.

Details and troubleshooting: [docs/STABILITY.md](docs/STABILITY.md).

## MCP resources

Read-only resources, no tool call needed:

- `comsol://status` — connection, current model, busy/job, worker tasks
- `comsol://model/tree` — parameters, geometry, physics, materials, mesh, studies, results
- `comsol://model/parameters` — global parameters
- `comsol://model/validation` — pre-solve validation report

## Live desktop sharing

COMSOL supports a client–server mode where the server owns the model and Desktop is just a viewer.

1. Ask the assistant to run `comsol_start`. A server starts on port 2036.
2. Launch the client:
   ```powershell
   .\start_client.ps1
   ```
   or
   ```powershell
   & "<COMSOL_ROOT>\bin\win64\comsolmphclient.exe" -server localhost -port 2036
   ```
3. Click **Connect** in the dialog.
4. Open the same model from the server's file list.

Edits made through MCP now appear in the Desktop tree as they happen.

> If you prefer not to share a session, skip the Desktop part: MCP opens the `.mph` file independently and saves results you can reopen.

## Examples

`examples/heat_transfer_2d.py` builds a 2D steady-state heat transfer model from scratch, solves it, evaluates the temperature field, and exports a PNG — a minimal end-to-end script using the same API the tools call.

```powershell
python examples\heat_transfer_2d.py
```

`examples/plate_with_holes.py` goes through the **MCP tool layer**: geometry with two holes, named selections, `comsol_study`, a background solve with `job_id` polling, PNG export, and a checked save. Verified on COMSOL 6.4.

```powershell
python examples\plate_with_holes.py
```

## Escape hatch

Anything the 28 tools do not cover can be done through `comsol_python`, which exposes `model`, `java`, `client`, `mph`, `np`:

```python
ht = java.modelNode('comp1').physics('ht')
flux = ht.create('hf1', 'HeatFluxBoundary', 1)
flux.selection().set([2])
flux.set('q0', '1e4[W/m^2]')
```

Useful Java API entry points:

- Geometry: `java.modelNode('comp1').geom('geom1')`
- Physics: `java.modelNode('comp1').physics('ht')`
- Materials: `java.modelNode('comp1').material('mat1').propertyGroup('def')`
- Mesh: `java.modelNode('comp1').mesh('mesh1')`
- Study: `java.study('std1')`
- Results: `java.result()`

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `COMSOL_ROOT` | auto-detected | COMSOL installation root |
| `COMSOL_PORT` | `2036` | Default server port |
| `COMSOL_MCP_HOME` | current directory | Where `logs/` and `out/` are written |
| `COMSOL_MCP_IDLE_TIMEOUT` | `1800` | Exit after this many idle seconds; `0` disables. Prevents stale processes piling up when a client disconnects. |
| `COMSOL_MCP_MAX_PENDING` | `32` | Maximum queued worker tasks; further calls fail fast with `WORKER_OVERLOADED`. |
| `COMSOL_MCP_LOG_MAX_BYTES` | `5242880` | Rotate `logs/comsol-mcp.log` at this size. |
| `COMSOL_MCP_LOG_BACKUPS` | `3` | Number of rotated log files to keep. |
| `COMSOL_MCP_BACKEND_CHECK` | `2` | Backend port probe interval in seconds; `0` disables. Two consecutive failures mark the backend lost. |

## Limitations

- One COMSOL client per process: after `comsol_stop`, the MCP process must be restarted before connecting again (JVM limitation).
- Cancelling a running solve is not exposed by the COMSOL Java API; a long solve must finish, or the COMSOL process must be restarted.
- Progress reporting during solve is coarse — the job is either running or finished, no percentage.
- `comsol_screenshot` brings the COMSOL window to the foreground before capturing; it will briefly steal focus.
- Windows-specific helpers: screenshot, and launching Desktop. Everything else works wherever MPh works.

## Acknowledgements

- [MPh](https://github.com/MPh-py/MPh) — the Python bridge to the COMSOL Java API that makes all of this possible.
- [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) — server framework.
- Prior art that informed the tool design: [wjc9011/COMSOL_Multiphysics_MCP](https://github.com/wjc9011/COMSOL_Multiphysics_MCP) and [Ching-Chiang/comsol-mcp](https://github.com/Ching-Chiang/comsol-mcp). Their generic "feature type + properties" pattern is what our `comsol_geometry` / `comsol_physics` tools follow.
- Validation design is informed by [Suzy-Sa/COMSOL-Multiphysics-MCP](https://github.com/Suzy-Sa/COMSOL-Multiphysics-MCP) (sections/issues/next-steps) and [yushi-zhou/COMSOL-MCP-verifier](https://github.com/yushi-zhou/COMSOL-MCP-verifier) (verification-first, explicit result evidence). No code was copied.

## Self-check

The 0.3.0 release went through a three-perspective review (user / designer / engineer).
See [docs/SELF-CHECK.md](docs/SELF-CHECK.md) for the checklist and what was fixed.

## Official docs

- [COMSOL multiphysics encyclopedia](https://cn.comsol.com/multiphysics)
- [Mesh refinement](https://cn.comsol.com/multiphysics/mesh-refinement)
- [Product documentation](https://cn.comsol.com/documentation/)

## Docs

- [docs/MODELING-CHEATSHEET.md](docs/MODELING-CHEATSHEET.md) — end-to-end modeling checklist: parameters, geometry, booleans, selections, materials, physics, studies
- [docs/MESH-GUIDE.md](docs/MESH-GUIDE.md) — meshing handbook: size levels, element types, mapped meshes and edge groups, local refinement, boundary layers, quality, mesh independence
- [docs/VALIDATION.md](docs/VALIDATION.md) — pre-solve validation: physics-specific boundary checks, material/mesh/study checks, `include_results`
- [docs/TRANSMISSION-LINE.md](docs/TRANSMISSION-LINE.md) — 1D transmission line / quarter-wave transformer recipe and API pitfalls
- [docs/SELF-CHECK.md](docs/SELF-CHECK.md) — user / designer / engineer review
- [examples/](examples/) — runnable scripts: server startup, Desktop model, graded 2D mesh, full MCP-layer plate with holes

## Disclaimer

This project is not affiliated with, endorsed by, or supported by COMSOL AB. "COMSOL" and "COMSOL Multiphysics" are trademarks of COMSOL AB. You need your own valid COMSOL license to use this software.

## License

MIT. See [LICENSE](LICENSE).
