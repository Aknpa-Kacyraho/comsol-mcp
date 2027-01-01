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

## 0.8.3 Notes

After restarting the MCP server, call `comsol_status` and confirm that `mcp_version` is `0.8.3`. 0.8.3 only adjusts MCP tool annotations — no tools are added or removed and behavior is unchanged: `destructiveHint=true` is kept only for tools that can cause irreversible data loss or run arbitrary code — `comsol_model` (`remove` unloads a model, `clear_data` discards computed data), `comsol_stop` (stops the server and loses unsaved changes), and `comsol_python` (arbitrary code). `comsol_geometry` / `comsol_selection` / `comsol_physics` / `comsol_material` / `comsol_mesh` / `comsol_study` / `comsol_sweep` / `comsol_save` / `comsol_export` / `comsol_plot` / `comsol_report` now use `destructiveHint=false`, so clients no longer show these modeling/export tools as red "Destructive" in the tool list. Destructive actions such as `remove` / `delete` / `clear` remain documented per action in each tool description and response; configure per-tool permissions if you want extra confirmation. Full matrix: `docs/STABILITY.md`.

### Compatibility notes for 0.8.3

- Annotation change only: the `destructiveHint=true` set shrinks from 14 tools to `comsol_model`, `comsol_stop`, and `comsol_python`; tool names, schemas, behavior, and responses are unchanged.

## 0.8.2 Notes

After restarting the MCP server, call `comsol_status` and confirm that `mcp_version` is `0.8.2`. 0.8.2 is a self-check fix release on top of 0.8.1; the tool surface is still the **27 usage-driven tools** (no tools added or merged). It fixes `comsol_mesh(action="build", level=...)` having no effect on an existing mesh (it now updates the default `size` feature's `hauto` and remeshes; the response includes `features`), stops `comsol_mesh(action="list"/"stats")` from implicitly creating `mesh1`, changes `comsol_selection.entity_dim` default from `0` to omitted/`null` (explicit `0` now selects points — zero-dimensional entities), resolves dataset labels containing `/` (e.g. `std1/解 1`) in `comsol_eval` / `comsol_export` and returns the resolved tag in `dataset`, validates `comsol_physics` `selection` / `named_selection` mutual exclusivity and existence before creating or updating a feature (no more leftover half-created features), adds `mur` to known material properties (`comsol_material` / `comsol_diagnose`), names background-solve worker tasks `comsol_solve`, keeps `connected` consistent with `connection_state` after a failed ping, range-checks `comsol_mesh` `level`/`size` (1–9) and `comsol_geometry.dimension` (0–3), rolls back half-created studies/steps in `comsol_study`, and routes window-enumeration failures in `comsol_screenshot` to structured errors.

### Compatibility notes for 0.8.2

- `comsol_selection.entity_dim` default changed from `0` to omitted/`null`; old callers using `0` to mean "auto" should omit it or pass `null`; an explicit `0` now means a point selection (2D boundary is still `1`, domain `2`; 3D face `2`, edge `1`, domain `3`).
- When `comsol_eval` / `comsol_export` receive a dataset label, the response `dataset` is the resolved tag (e.g. `dset1`); ambiguous duplicate labels return `INVALID_ARGUMENT` — use the tag instead.
- `comsol_mesh(action="build", level=...)` now really updates the size level and remeshes (it was a no-op on existing meshes); `list`/`stats` return `mesh: null` and empty stats when the component has no mesh yet instead of creating `mesh1`.
- `comsol_physics` `named_selection` must exist in the current component's named selections and cannot be combined with `selection` (same rule as `comsol_material`).

## 0.8.1 Notes

After restarting the MCP server, call `comsol_status` and confirm that `mcp_version` is `0.8.1`. 0.8.1 is a self-check fix release on top of 0.8.0; the tool surface is still the **27 usage-driven tools** (no tools added or merged). It fixes 1D point features where `dimension=0` was treated as auto-detect, `comsol_diagnose(physics_type="general")` falsely reporting a physics mismatch, `comsol_help(topic="study")` teaching `freq` instead of `plist` for frequency studies, and `comsol_plot` not mapping unsolved data to `NO_SOLUTION_DATA` or resolving dataset labels. `comsol_material` gains `selection` / `named_selection` to bind domains; `comsol_study` defaults `study` to the first study; `update` / `set` with no properties now returns `INVALID_ARGUMENT`; `MODEL_STALE` / `MODEL_AMBIGUOUS` / `CLIENT_DISCONNECTED` now carry `error_code`; recent-task `operation` names are consistently `comsol_*`; `comsol_python` exposes `jpype` and treats its state refresh as best-effort.

### Compatibility notes for 0.8.1

- `comsol_physics.dimension` default changed from `0` to omitted/`null`; old callers using `0` to mean "auto" should omit it or pass `null`; an explicit `0` now means a zero-dimensional entity (e.g. 1D point features such as `LumpedPort`).
- `comsol_material` adds optional `selection` / `named_selection` (backward-compatible schema extension; mutually exclusive, the named selection must already exist).
- Empty `update` / `set` (`comsol_geometry` / `comsol_material` / `comsol_physics` / `comsol_mesh` / `comsol_study`) used to succeed silently and now returns `INVALID_ARGUMENT`.
- `comsol_mesh` `size` only changes sizes; `build` creates a default `FreeTri`/`FreeTet` operation for 2D/3D if none exists yet (visible in the returned `features`).
- When `comsol_save` times out while the task may still be running, it returns `error_code="TASK_TIMEOUT"`, `ok=null`, `save_succeeded=null`; do not retry or close the model immediately — check `comsol_status` (`worker.current` / `recent_tasks`) first.
- `comsol_report` / `comsol_screenshot` now have `idempotentHint=false`; `comsol_python` has `openWorldHint=true` (trusted escape hatch, not a sandbox).

The 0.8.0 tool surface: 0.7.0 had merged 28 tools into 15 to fit the TDQS "3–15 tools" hint; 0.8.0 goes back to **splitting by real usage**: high-frequency operations with their own parameters and semantics are standalone tools again (`comsol_status` / `comsol_start` / `comsol_stop`, `comsol_open` / `comsol_save`, `comsol_datasets`, `comsol_selection`, `comsol_sweep`, `comsol_eval` / `comsol_export` / `comsol_plot` / `comsol_report`, `comsol_properties`, `comsol_screenshot`), keeping only natural same-resource merges (`comsol_model` for list/use/rename/remove/clear_data; `comsol_help` for offline cheat sheets). Everything valuable from 0.7.0 is kept: titles and MCP behaviour annotations (`readOnlyHint` / `destructiveHint` / `idempotentHint` / `openWorldHint`), a schema description for every parameter (100% coverage), descriptions rewritten around purpose / when to use and when not / named alternatives / side effects, and the Explicit selection fix.

- 27 tools (= the 28 of 0.6.0 minus `comsol_use`, which lives on as `comsol_model(action="use")`).
- `tdqs lint` still reports 0 findings and 0 shadowing candidates; the tool count is outside the 3–15 scoring sweet spot, but matches actual usage better.

### Migrating from 0.7.0

| 0.7.0 | 0.8.0 |
|---|---|
| `comsol_session(action="status" / "start" / "stop", ...)` | `comsol_status()` / `comsol_start(...)` / `comsol_stop(stop_server=...)` |
| `comsol_model(action="open" / "new", ...)` | `comsol_open(path=...)` / `comsol_open(new=True, name=...)` |
| `comsol_model(action="save", ...)` | `comsol_save(path=..., backup=..., version=...)` |
| `comsol_model(action="list" / "use" / "rename" / "remove" / "clear_data", ...)` | unchanged (`comsol_model`) |
| `comsol_inspect(section="datasets")` | `comsol_datasets()` |
| `comsol_geometry(action="create_selection" / "list_selections" / "remove_selection", ...)` | `comsol_selection(action="create" / "list" / "remove", ...)` |
| `comsol_study(action="sweep_add" / "sweep_list" / "sweep_remove", ...)` | `comsol_sweep(action="add" / "list" / "remove", ...)` |
| `comsol_results(action="eval" / "plot" / "export" / "report", ...)` | `comsol_eval(...)` / `comsol_plot(...)` / `comsol_export(...)` / `comsol_report(...)` |
| `comsol_help(kind=..., ...)` | `comsol_properties(kind=..., ...)` |
| `comsol_desktop(action="launch", open_file=...)` / `comsol_desktop(action="screenshot", file=...)` | `comsol_desktop(open_file=...)` / `comsol_screenshot(file=...)` |
| `comsol_help(topic=...)` | unchanged |

### Behaviour notes

- Datasets: `comsol_solve` returns `solutions_count` and `datasets` (`tag`, `label`, `solution`, `has_data`); `comsol_eval` / `comsol_export` / `comsol_plot` accept a dataset `tag` (`dset3`) or label, and `comsol_datasets` lists them. `has_data=false` means unsolved or cleared data; calls return `NO_SOLUTION_DATA` until you re-run `comsol_solve`.
- Memory: `comsol_model(action="clear_data", scope="solutions" / "plots" / "mesh" / "all")` clears computed data while keeping the setup; clear once after exporting long sweeps. If the COMSOL server crashes (often out of memory), the state becomes `backend_lost` and worker-backed calls return `BACKEND_LOST` (`comsol_status` / `comsol_help` still work); restart the MCP server and `comsol_start`. Probe interval: `COMSOL_MCP_BACKEND_CHECK` (default 2 s, `0` disables).
- Evaluation/export: complex results are summarised by magnitude (complex scalars keep `real`/`imag`) and exported as `real(...)`/`imag(...)` columns; with an empty `axis_expression` only spatial coordinates matching the result shape are written; use `freq` for a frequency sweep or the parameter name for a single-parameter sweep (SI units).
- Background solves: `background=true` returns `job_id` immediately; poll with `comsol_status`. While a background solve runs only `comsol_status` and the offline `comsol_help` are available; other tools that need COMSOL return `MODEL_BUSY`.
- Saving: `comsol_save(version=True)` writes `<name>_<timestamp>.mph` (`-2`, `-3` on same-second collisions); `backup=True` copies the old file to `.bak-<timestamp>` first and cancels the save if backup fails; failure codes include `SAVE_LOCKED` / `SAVE_PERMISSION_DENIED`.
- Material scope: `comsol_material(action="create"/"update", selection=[1])` or `named_selection="core"` binds the material to domains; `action="list"` returns each material's `domains`.
- Named selections: `entity_dim` is the COMSOL entity dimension (depends on geometry dimension): 2D domain=2, boundary=1, point=0; 3D domain=3, face=2, edge=1, point=0; omitted = auto (old callers using `0` for auto should omit it or pass `null`; an explicit `0` now selects points). Explicit selection: `comsol_selection(action="create", selection_type="Explicit", entity_dim=1, entities=[...])` (fixed since 0.7.0 for COMSOL 6.4).
- Physics feature dimension: `dimension` left empty is inferred from the geometry (3D boundary 2, 2D boundary 1, 1D 1); pass `dimension=0` explicitly for 1D point features (e.g. transmission-line `LumpedPort`) and `dimension=1` for 1D domain features.

For example, solve, confirm the dataset, then export the complex reflection coefficient by its actual tag:

```python
comsol_solve(study="std1")
comsol_datasets()
comsol_export(expression="tl.S11", dataset="dset3", axis_expression="freq", file="out/S11.csv")
```

Offline regression tests: `python -B -m unittest discover -s tests -p "test_*.py"`. Live verification: `python tests/smoke_test.py`.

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

27 tools split by actual usage: high-frequency operations with their own semantics are standalone, and operations on the same resource share one tool. See each tool's own description for its title, behaviour annotations (MCP `annotations`) and per-parameter schema descriptions.

| Tool | What it does |
|---|---|
| `comsol_status` | Read-only backend session state: connection, port, backend reachability, COMSOL version, loaded/current models, background solve progress, worker tasks; starts nothing, safe to call while solving |
| `comsol_start` | Connect to an existing server or start one (default port 2036); `cores` limits solver cores (2–4 on low-memory machines) |
| `comsol_stop` | Disconnect the client and optionally stop the server (`stop_server`) |
| `comsol_open` | Open a `.mph` (`path`) or create an empty model (`new=True`, `name`) |
| `comsol_save` | Save / save-as the current model; `version=True` adds a timestamp; `backup=True` copies `.bak-*` first; failure codes like `SAVE_LOCKED` |
| `comsol_model` | Model management: `list` / `use` / `rename` / `remove` (unload from memory) / `clear_data` (`scope=solutions/plots/mesh/all`) |
| `comsol_inspect` | Read-only full model structure: parameters, components/geometry/physics/materials/selections/mesh/studies/solutions/datasets/results |
| `comsol_datasets` | Read-only dataset list with solution-data state: `tag`, `label`, `solution`, `has_data` |
| `comsol_geometry` | Geometry feature tree: `list/create/update/delete/run` (Block/Cylinder/Sphere/Rectangle/Circle/Import/booleans) |
| `comsol_selection` | Named selections (Box/Ball/Explicit): `list/create/remove` |
| `comsol_material` | Materials: `list/create/update/remove`, presets (copper/aluminum/steel/silicon/water/air) or custom properties; `selection` / `named_selection` binds domains |
| `comsol_physics` | Physics interfaces and features: `list/add_interface/add_feature/update_feature/remove_feature/remove_interface` |
| `comsol_mesh` | Mesh: `list/build/size/add/update/remove/stats`, size levels, local refinement, boundary layers, swept meshes, quality stats |
| `comsol_study` | Studies: `list/create/add_step/set/remove` (Stationary/Transient/Eigenfrequency/Frequency) |
| `comsol_sweep` | Parametric sweeps: `list/add/remove` (parameter names + value strings, units inferred) |
| `comsol_params` | Read or set global parameters (`200[A]`, `1.5[mm]`, COMSOL expressions; `evaluate=True` returns SI values) |
| `comsol_solve` | Run a study foreground or background; returns `job_id`, `solutions_count`, `datasets` (`tag`/`label`/`has_data`) |
| `comsol_diagnose` | Pre-solve validation: geometry, materials, physics boundaries, mesh, study, results → `sections/issues/warnings/recommendations/next_steps` |
| `comsol_eval` | Expression statistics (min/max/mean; complex by magnitude); `NO_SOLUTION_DATA` when the dataset has no computed data |
| `comsol_export` | Export CSV (coordinate or sweep-axis columns; complex split into real/imag) |
| `comsol_plot` | Plot results to PNG (1D line graph or 2D/3D surface) |
| `comsol_report` | Markdown model report (parameters/geometry/materials/physics/mesh/studies/validation/result stats) + result PNG |
| `comsol_properties` | Read-only property catalog for a node: settable names, current values, allowed values (before writing `properties`) |
| `comsol_help` | Offline cheat sheets (geometry/heat/solid/flow/electrostatics/selection/mesh/transmission_line/study/sweep/datasets) |
| `comsol_python` | Run arbitrary Python against the COMSOL Java API (escape hatch, full permissions) |
| `comsol_desktop` | Launch COMSOL Desktop in client mode connected to the current backend |
| `comsol_screenshot` | Capture the COMSOL window as PNG |

## Stability and failure semantics

- All COMSOL Java calls go through one worker thread. Parallel tool calls queue; they never touch the JVM from another thread.
- Long calls return a `task_id`; a client-side wait timeout means **still running**, not failed. `comsol_status` exposes `worker.current`, `worker.pending` and the last five tasks.
- While a solve is running, only `comsol_status` and the offline `comsol_help` are available. Other tools that need COMSOL fail fast with `MODEL_BUSY` instead of hanging in the queue.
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

Anything the 27 tools do not cover can be done through `comsol_python`, which exposes `model`, `java`, `client`, `mph`, `np`:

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
