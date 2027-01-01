[English](README.md) | **简体中文**

# comsol-mcp

一个 MCP 服务器，让 AI 助手能够驱动 Windows 上的 **COMSOL Multiphysics**：构建几何、设置参数、生成网格、求解研究、计算场、导出绘图 —— 同时你的 COMSOL Desktop 保持连接到同一个实时会话。

基于 [MPh](https://github.com/MPh-py/MPh)（COMSOL Java API 的 Python 桥接）和官方 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) 构建。

```
MCP client (opencode / Claude Desktop / Cline / ...)
        │  stdio
        ▼
  comsol_mcp/server.py  ──MPh + JPype──▶  COMSOL Multiphysics server (:2036)
                                                    ▲
                                            COMSOL Desktop (client mode)
```

## 功能特性

- **实时会话共享** —— 启动服务器，以客户端模式连接 COMSOL Desktop，就能在模型被编辑时于 GUI 中看到变化。
- **完整工作流** —— 参数、几何、物理场、材料、网格、研究、求解、计算、绘图。
- **逃生通道** —— `comsol_python` 可以针对原始 `com.comsol.model.Model` Java 对象运行任意 Python 代码，因此没有做不到的事。
- **长时间求解** —— 后台求解并通过状态轮询获取进度，而不是阻塞工具调用。
- **安全保存** —— 覆盖模型前先创建带时间戳的 `.bak-*` 备份。

## 0.8.3 使用说明

重启 MCP 服务后调用 `comsol_status`，确认 `mcp_version` 为 `0.8.3`。0.8.3 只调整 MCP 工具注解，不增删工具、不改变工具行为：`destructiveHint=true` 仅保留给可能造成不可逆数据丢失或任意操作的 `comsol_model`（`remove` 卸载模型、`clear_data` 清除计算数据）、`comsol_stop`（关闭 server，未保存改动丢失）、`comsol_python`（任意代码执行）；`comsol_geometry` / `comsol_selection` / `comsol_physics` / `comsol_material` / `comsol_mesh` / `comsol_study` / `comsol_sweep` / `comsol_save` / `comsol_export` / `comsol_plot` / `comsol_report` 改为 `destructiveHint=false`，客户端工具列表不再把这些建模/导出工具显示为红色 Destructive。`remove` / `delete` / `clear` 等破坏性 action 仍在各工具说明与返回里逐项标明；需要额外确认时请按工具名配置权限。完整矩阵见 `docs/STABILITY.md`。

### 0.8.3 兼容性提示

- 仅注解变化：`destructiveHint=true` 的集合从 14 个工具缩为 `comsol_model`、`comsol_stop`、`comsol_python` 3 个；工具名、schema、行为与返回均不变。

## 0.8.2 使用说明

重启 MCP 服务后调用 `comsol_status`，确认 `mcp_version` 为 `0.8.2`。0.8.2 是 0.8.1 之上的自检修复版，工具面仍是按实际使用划分的 **27 个工具**（不新增、不合并工具）：修复 `comsol_mesh(action="build", level=...)` 对已有网格不生效（现在会更新默认 `size` 特征的 `hauto` 后重新剖分，响应含 `features`）；`comsol_mesh(action="list"/"stats")` 不再隐式创建 `mesh1`；`comsol_selection.entity_dim` 默认值由 `0` 改为省略/`null`，显式 `0` 现在表示点（零维实体）选择；`comsol_eval` / `comsol_export` 可用带 `/` 的数据集 label（如 `std1/解 1`），响应 `dataset` 返回解析后的 tag；`comsol_physics` 在创建/修改特征前校验 `selection` 与 `named_selection` 互斥且命名选择须已存在（失败不再残留空特征）；`comsol_material` / `comsol_diagnose` 识别磁导率 `mur`；`comsol_solve(background=true)` 的 worker 任务 `operation` 统一为 `comsol_solve`；连接 ping 失败时 `connected` 与 `connection_state` 保持一致；`comsol_mesh` 的 `level`/`size`（1–9）与 `comsol_geometry.dimension`（0–3）增加范围校验；`comsol_study` 创建/加步骤失败时回滚半成品；`comsol_screenshot` 枚举窗口异常走结构化错误。

### 0.8.2 兼容性提示

- `comsol_selection.entity_dim` 默认值由 `0` 改为省略/`null`；旧调用若用 `0` 表示“自动取几何维度”，应省略或传 `null`；显式 `0` 现在表示点选择（2D 边界仍传 `1`、域传 `2`；3D 面=2、边=1、域=3）。
- `comsol_eval` / `comsol_export` 用 label 指定 `dataset` 时，响应里的 `dataset` 返回解析后的 tag（如 `dset1`）；同名 label 歧义时报 `INVALID_ARGUMENT`，请改用 tag。
- `comsol_mesh(action="build", level=...)` 现在会真正更新尺寸并重新剖分（以前对已有网格是空操作）；`list`/`stats` 在组件还没有网格时返回 `mesh: null` 与空统计，不再创建 `mesh1`。
- `comsol_physics` 的 `named_selection` 必须已存在于当前组件的命名选择中，且不能与 `selection` 同时传（与 `comsol_material` 一致）。

## 0.8.1 使用说明

重启 MCP 服务后调用 `comsol_status`，确认 `mcp_version` 为 `0.8.1`。0.8.1 是 0.8.0 的自检修复版，工具面仍是按实际使用划分的 **27 个工具**（不新增、不合并工具）：修复 1D 点特征 `dimension=0` 被当成自动推断、`comsol_diagnose(physics_type="general")` 误报类型不匹配、`comsol_help(topic="study")` 频域写成 `freq`（应为 `plist`）、`comsol_plot` 未求解时未返回 `NO_SOLUTION_DATA` 且 `dataset` 不支持 label；`comsol_material` 新增 `selection` / `named_selection` 绑定域；`comsol_study` 的 `study` 省略时作用于第一个研究；`update` / `set` 漏传属性会报 `INVALID_ARGUMENT`；`MODEL_STALE` / `MODEL_AMBIGUOUS` / `CLIENT_DISCONNECTED` 补上 `error_code`；最近任务的 `operation` 统一为 `comsol_*` 工具名；`comsol_python` 暴露 `jpype` 并把刷新状态改为 best-effort。

### 0.8.1 兼容性提示

- `comsol_physics.dimension` 默认值由 `0` 改为省略/`null`；旧调用若用 `0` 表示“自动推断”，应改为省略或 `null`；显式 `0` 现在表示零维实体（如 1D 点特征 `LumpedPort`）。
- `comsol_material` 新增可选参数 `selection` / `named_selection`（向后兼容的 schema 扩展；两者互斥，命名选择须已存在）。
- 空 `update` / `set`（`comsol_geometry` / `comsol_material` / `comsol_physics` / `comsol_mesh` / `comsol_study`）以前静默成功，现在返回 `INVALID_ARGUMENT`。
- `comsol_mesh` 的 `size` 只改尺寸；`build` 时若还没有网格操作节点，会在二维/三维自动创建默认 `FreeTri`/`FreeTet`（响应返回 `features` 可见）。
- `comsol_save` 等待超时且任务可能仍在执行时返回 `error_code="TASK_TIMEOUT"`、`ok=null`、`save_succeeded=null`，不要立即重试或关闭模型；先 `comsol_status` 查看 `worker.current`/`recent_tasks`。
- `comsol_report` / `comsol_screenshot` 的 `idempotentHint` 改为 `false`；`comsol_python` 增加 `openWorldHint=true`（受信任环境逃生口，不是沙箱）。

0.8.0 的工具面如下：0.7.0 曾把 28 个工具合并为 15 个以贴合 TDQS 的“3–15 个工具”建议；0.8.0 改回**按实际使用划分**：高频、各有独立参数与语义的操作重新独立成工具（`comsol_status` / `comsol_start` / `comsol_stop`、`comsol_open` / `comsol_save`、`comsol_datasets`、`comsol_selection`、`comsol_sweep`、`comsol_eval` / `comsol_export` / `comsol_plot` / `comsol_report`、`comsol_properties`、`comsol_screenshot`），只保留天然同资源的合并（`comsol_model` 管 list/use/rename/remove/clear_data；`comsol_help` 只做离线速查）。0.7.0 真正有价值的改进全部保留：每个工具的标题与 MCP 行为注解（`readOnlyHint` / `destructiveHint` / `idempotentHint` / `openWorldHint`）、逐参数 schema 描述（覆盖率 100%）、按“用途 / 何时用与不用 / 替代工具 / 副作用”重写的说明，以及 Explicit 命名选择的修复。

- 共 27 个工具（= 0.6.0 的 28 个去掉并入 `comsol_model(action="use")` 的 `comsol_use`）。
- `tdqs lint` 仍为 0 findings、0 shadowing 候选；工具数不在 3–15 的评分甜区，但按真实使用更顺手。

### 从 0.7.0 迁移

| 0.7.0 | 0.8.0 |
|---|---|
| `comsol_session(action="status" / "start" / "stop", ...)` | `comsol_status()` / `comsol_start(...)` / `comsol_stop(stop_server=...)` |
| `comsol_model(action="open" / "new", ...)` | `comsol_open(path=...)` / `comsol_open(new=True, name=...)` |
| `comsol_model(action="save", ...)` | `comsol_save(path=..., backup=..., version=...)` |
| `comsol_model(action="list" / "use" / "rename" / "remove" / "clear_data", ...)` | 不变（`comsol_model`） |
| `comsol_inspect(section="datasets")` | `comsol_datasets()` |
| `comsol_geometry(action="create_selection" / "list_selections" / "remove_selection", ...)` | `comsol_selection(action="create" / "list" / "remove", ...)` |
| `comsol_study(action="sweep_add" / "sweep_list" / "sweep_remove", ...)` | `comsol_sweep(action="add" / "list" / "remove", ...)` |
| `comsol_results(action="eval" / "plot" / "export" / "report", ...)` | `comsol_eval(...)` / `comsol_plot(...)` / `comsol_export(...)` / `comsol_report(...)` |
| `comsol_help(kind=..., ...)` | `comsol_properties(kind=..., ...)` |
| `comsol_desktop(action="launch", open_file=...)` / `comsol_desktop(action="screenshot", file=...)` | `comsol_desktop(open_file=...)` / `comsol_screenshot(file=...)` |
| `comsol_help(topic=...)` | 不变 |

### 行为要点

- 数据集：`comsol_solve` 返回 `solutions_count` 与 `datasets`（`tag`、`label`、`solution`、`has_data`）；`comsol_eval` / `comsol_export` / `comsol_plot` 的 `dataset` 可传 tag（`dset3`）或 label，`comsol_datasets` 单独列出。`has_data=false` 表示未求解或数据被清除，此时返回 `NO_SOLUTION_DATA`，先 `comsol_solve` 重算。
- 内存：`comsol_model(action="clear_data", scope="solutions" / "plots" / "mesh" / "all")` 清除计算数据、保留设置；扫描点很多时导出后清一次。COMSOL server 崩溃（常见于内存不足）后状态为 `backend_lost`，需要 Worker 的调用返回 `BACKEND_LOST`（`comsol_status` / `comsol_help` 仍可用），重启 MCP 服务再 `comsol_start`。探测间隔用 `COMSOL_MCP_BACKEND_CHECK` 调整（默认 2 秒，`0` 关闭）。
- 求值/导出：复数按模统计（复数标量保留 `real`/`imag`），导出拆为 `real(...)`/`imag(...)` 两列；`axis_expression` 留空时只写与结果形状一致的空间坐标；扫频填 `freq`、单参数扫描填参数名（SI 单位）。
- 后台求解：`background=true` 立即返回 `job_id`，用 `comsol_status` 轮询；后台求解期间只有 `comsol_status` 与离线的 `comsol_help` 可调用，其他需要 COMSOL 的工具返回 `MODEL_BUSY`。
- 保存：`comsol_save(version=True)` 生成 `<name>_<timestamp>.mph`（同秒追加 `-2`、`-3`）；`backup=True` 先把旧文件复制为 `.bak-时间戳`，备份失败则取消保存；失败码有 `SAVE_LOCKED` / `SAVE_PERMISSION_DENIED` 等。
- 材料作用域：`comsol_material(action="create"/"update", selection=[1])` 或 `named_selection="core"` 把材料绑定到域；`action="list"` 返回每个材料的 `domains`。
- 命名选择：`entity_dim` 是 COMSOL 实体维度（随几何维度变化）：2D 域=2、边界=1、点=0；3D 域=3、面=2、边=1、点=0；留空=自动取几何维度（旧版用 `0` 表示自动的调用请省略或传 `null`；显式 `0` 现在表示点选择）。显式选择 `comsol_selection(action="create", selection_type="Explicit", entity_dim=1, entities=[...])`（0.7.0 起修复了 Explicit 选择在 COMSOL 6.4 上创建失败的问题）。
- 物理场特征维度：`dimension` 留空按几何自动推断（3D 边界 2、2D 边界 1、1D 为 1）；1D 点特征（如传输线 `LumpedPort`）显式传 `dimension=0`，1D 域特征传 `dimension=1`。

例如，求解后先确认数据集，再按实际 tag 导出复数反射系数：

```python
comsol_solve(study="std1")
comsol_datasets()
comsol_export(expression="tl.S11", dataset="dset3", axis_expression="freq", file="out/S11.csv")
```

离线回归测试可运行 `python -B -m unittest discover -s tests -p "test_*.py"`。真实求解验证使用 `python tests/smoke_test.py`。

## 系统要求

| | |
|---|---|
| OS | Windows 10/11（已测试）。核心逻辑跨平台；截图和部分辅助功能仅支持 Windows。 |
| COMSOL | Multiphysics 6.x，需有效许可证（在 6.4.0.429 上测试）。 |
| Python | 3.11+ |
| Java | 随 COMSOL 捆绑提供；无需单独的 JDK。 |

`COMSOL_ROOT` 是可选的 —— MPh 会从 Windows 注册表发现已安装的 COMSOL 版本。

## 安装

```powershell
git clone https://github.com/Aknpa-Kacyraho/comsol-mcp
cd comsol-mcp

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

验证：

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

每个测试都会在随机端口上启动自己的 COMSOL 服务器，并在结束后自行清理。

## 配置你的 MCP 客户端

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

`timeout` 以毫秒为单位。请设置得足够大，以免长时间求解被中断。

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

在 `home/cordis.patch.yml` 中添加一个条目（位于 `insert` 下）：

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

工具随后会以 `mcp__comsol__*` 的形式出现。重启 DSH 以应用更改。

### Cline / 其他 stdio 客户端

使用与 Claude Desktop 相同的 command 和 args。任何支持 stdio MCP 的客户端都可以工作；服务器只将日志写入 `logs/`，除协议消息外不向 stdout 输出任何内容。

## 工具

27 个工具按实际使用划分：高频、语义独立的操作各自独立，天然同资源的操作合并在一个工具里；每个工具的标题、行为注解（MCP `annotations`）和逐参数 schema 说明见工具自身描述。

| 工具 | 作用 |
|---|---|
| `comsol_status` | 只读查看后端会话状态：连接、端口、后端可达性、COMSOL 版本、已加载/当前模型、后台求解进度、worker 任务；不启动任何东西，求解期间也可调用 |
| `comsol_start` | 连接已有 server 或启动新的（默认端口 2036）；`cores` 控制核数，内存紧张时用 2–4 |
| `comsol_stop` | 断开客户端，可选关闭 server（`stop_server`） |
| `comsol_open` | 打开 `.mph`（`path`）或新建空模型（`new=True`，`name`） |
| `comsol_save` | 保存/另存当前模型；`version=True` 加时间戳；`backup=True` 先复制 `.bak-*`；失败码 `SAVE_LOCKED` 等 |
| `comsol_model` | 模型管理：`list` / `use` / `rename` / `remove`（从内存卸载）/ `clear_data`（`scope=solutions/plots/mesh/all`） |
| `comsol_inspect` | 只读查看当前模型完整结构：参数、组件/几何/物理场/材料/选择/网格/研究/解/数据集/结果 |
| `comsol_datasets` | 只读列出数据集与求解数据状态：`tag`、`label`、`solution`、`has_data` |
| `comsol_geometry` | 几何特征树：`list/create/update/delete/run`（Block/Cylinder/Sphere/Rectangle/Circle/Import/布尔运算） |
| `comsol_selection` | 命名选择（Box/Ball/Explicit）：`list/create/remove` |
| `comsol_material` | 材料：`list/create/update/remove`，内置预设铜/铝/钢/硅/水/空气或自定义物性；`selection` / `named_selection` 绑定域 |
| `comsol_physics` | 物理场接口与特征：`list/add_interface/add_feature/update_feature/remove_feature/remove_interface` |
| `comsol_mesh` | 网格：`list/build/size/add/update/remove/stats`，尺寸等级、局部细化、边界层、扫掠、质量统计 |
| `comsol_study` | 研究：`list/create/add_step/set/remove`（Stationary/Transient/Eigenfrequency/Frequency） |
| `comsol_sweep` | 参数扫描：`list/add/remove`（参数名 + 取值串，单位自动推断） |
| `comsol_params` | 读取或设置全局参数（`200[A]`、`1.5[mm]` 等 COMSOL 表达式；`evaluate=True` 返回 SI 数值） |
| `comsol_solve` | 前台/后台运行研究；返回 `job_id`、`solutions_count`、`datasets`（`tag`/`label`/`has_data`） |
| `comsol_diagnose` | 求解前体检：几何、材料、物理场边界、网格、研究、结果状态 → `sections/issues/warnings/recommendations/next_steps` |
| `comsol_eval` | 表达式求值统计（min/max/mean；复数按模统计）；数据未计算返回 `NO_SOLUTION_DATA` |
| `comsol_export` | 导出 CSV（含坐标或扫描轴列；复数拆为 real/imag 两列） |
| `comsol_plot` | 画结果图并导出 PNG（1D 线图或 2D/3D 表面图） |
| `comsol_report` | 生成 Markdown 报告（参数/几何/材料/物理场/网格/研究/验证/结果统计）+ 结果图 PNG |
| `comsol_properties` | 只读查询节点可设置属性名、当前值和允许值（写 `properties` 前查） |
| `comsol_help` | 离线速查（geometry/heat/solid/flow/electrostatics/selection/mesh/transmission_line/study/sweep/datasets） |
| `comsol_python` | 执行 Python 直接调 COMSOL Java API（逃生舱，完全权限） |
| `comsol_desktop` | 启动 COMSOL Desktop 并以 client 模式连接当前后端 |
| `comsol_screenshot` | 截取 COMSOL 窗口为 PNG |

## 稳定性与失败语义

- 所有 COMSOL Java 调用都经过同一个工作线程。并行的工具调用会排队，绝不会从其他线程访问 JVM。
- 长时间调用会返回 `task_id`；客户端等待超时意味着**仍在运行**，而不是失败。`comsol_status` 会展示 `worker.current`、`worker.pending` 以及最近五个任务。
- 求解运行期间，只有 `comsol_status` 与离线的 `comsol_help` 可用。其他需要 COMSOL 的工具会快速失败并返回 `MODEL_BUSY`，而不是在队列中挂起。
- `comsol_save` 在写入前会复制一份带时间戳的备份。失败时返回 `save_succeeded`、`backup_created` 和 `original_integrity_verified`；文件存在性检查返回 `true` 并不能证明旧内容完好，因此请保留备份。
- `comsol_stop` 会释放客户端，但 JVM 无法在同一进程中重新创建。需要重启 MCP 服务器才能重新连接。
- 后台线程定期探测 COMSOL server 端口。后端崩溃（常见于内存不足）或被杀后，状态变为 `backend_lost`，在途调用返回 `BACKEND_LOST`，后续调用立即失败并提示重启 MCP 服务；模型文件不受影响。
- `comsol_model(action="clear_data")` 可清除求解/绘图/网格数据来释放内存，设置、研究、图组、数据集节点保留，重算即可恢复。
- 空闲看门狗仅在 `busy=false` **且**工作队列为空时才退出，因此长时间的前台求解绝不会被终止。
- `comsol_status` 还会报告工作线程存活状态、当前任务、最近的任务结果和后端端口可达性。

详情与故障排查：[docs/STABILITY.md](docs/STABILITY.md)。

## MCP 资源

只读资源，无需调用工具：

- `comsol://status` —— 连接、当前模型、忙碌状态/任务、工作线程任务
- `comsol://model/tree` —— 参数、几何、物理场、材料、网格、研究、结果
- `comsol://model/parameters` —— 全局参数
- `comsol://model/validation` —— 求解前校验报告

## 实时桌面共享

COMSOL 支持客户端–服务器模式，其中服务器拥有模型，而 Desktop 仅作为查看器。

1. 请助手运行 `comsol_start`。服务器会在端口 2036 上启动。
2. 启动客户端：
   ```powershell
   .\start_client.ps1
   ```
   或者
   ```powershell
   & "<COMSOL_ROOT>\bin\win64\comsolmphclient.exe" -server localhost -port 2036
   ```
3. 在对话框中点击 **Connect**。
4. 从服务器的文件列表中打开同一个模型。

现在通过 MCP 所做的编辑会在发生时实时出现在 Desktop 树中。

> 如果你不想共享会话，可以跳过 Desktop 部分：MCP 会独立打开 `.mph` 文件并保存结果，之后你可以重新打开。

## 示例

`examples/heat_transfer_2d.py` 从头构建一个二维稳态传热模型，对其进行求解、计算温度场并导出一张 PNG —— 这是一个使用与工具相同 API 的最小端到端脚本。

```powershell
python examples\heat_transfer_2d.py
```

`examples/plate_with_holes.py` 走的是 **MCP 工具层**：带两个孔的几何、命名选择、`comsol_study`、带 `job_id` 轮询的后台求解、PNG 导出以及带校验的保存。已在 COMSOL 6.4 上验证。

```powershell
python examples\plate_with_holes.py
```

## 逃生通道

27 个工具未覆盖的任何操作都可以通过 `comsol_python` 完成，它暴露了 `model`、`java`、`client`、`mph`、`np`：

```python
ht = java.modelNode('comp1').physics('ht')
flux = ht.create('hf1', 'HeatFluxBoundary', 1)
flux.selection().set([2])
flux.set('q0', '1e4[W/m^2]')
```

常用的 Java API 入口：

- 几何：`java.modelNode('comp1').geom('geom1')`
- 物理场：`java.modelNode('comp1').physics('ht')`
- 材料：`java.modelNode('comp1').material('mat1').propertyGroup('def')`
- 网格：`java.modelNode('comp1').mesh('mesh1')`
- 研究：`java.study('std1')`
- 结果：`java.result()`

## 环境变量

| 变量 | 默认值 | 用途 |
|---|---|---|
| `COMSOL_ROOT` | 自动检测 | COMSOL 安装根目录 |
| `COMSOL_PORT` | `2036` | 默认服务器端口 |
| `COMSOL_MCP_HOME` | 当前目录 | `logs/` 和 `out/` 的写入位置 |
| `COMSOL_MCP_IDLE_TIMEOUT` | `1800` | 空闲这么多秒后退出；`0` 表示禁用。可防止客户端断开连接后残留进程不断堆积。 |
| `COMSOL_MCP_MAX_PENDING` | `32` | 工作线程排队任务的最大数量；超出的调用会快速失败并返回 `WORKER_OVERLOADED`。 |
| `COMSOL_MCP_LOG_MAX_BYTES` | `5242880` | `logs/comsol-mcp.log` 达到此大小时进行轮转。 |
| `COMSOL_MCP_LOG_BACKUPS` | `3` | 保留的轮转日志文件数量。 |
| `COMSOL_MCP_BACKEND_CHECK` | `2` | 后端端口探测间隔（秒）；`0` 关闭。连续两次探测失败判定后端失联。 |

## 局限性

- 每个进程只能有一个 COMSOL 客户端：调用 `comsol_stop` 后，必须重启 MCP 进程才能再次连接（JVM 限制）。
- COMSOL Java API 未公开取消正在运行的求解；长时间求解必须等待完成，或者重启 COMSOL 进程。
- 求解期间的进度报告较粗略 —— 任务要么在运行，要么已完成，没有百分比。
- `comsol_screenshot` 在截图前会将 COMSOL 窗口带到前台；它会短暂抢占焦点。
- Windows 专用辅助功能：截图和启动 Desktop。其余所有功能在 MPh 可用的地方都可以工作。

## 致谢

- [MPh](https://github.com/MPh-py/MPh) —— 使这一切成为可能的 COMSOL Java API Python 桥接。
- [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) —— 服务器框架。
- 为工具设计提供参考的先前工作：[wjc9011/COMSOL_Multiphysics_MCP](https://github.com/wjc9011/COMSOL_Multiphysics_MCP) 和 [Ching-Chiang/comsol-mcp](https://github.com/Ching-Chiang/comsol-mcp)。我们的 `comsol_geometry` / `comsol_physics` 工具遵循的正是它们通用的“特征类型 + 属性”模式。
- 校验设计参考了 [Suzy-Sa/COMSOL-Multiphysics-MCP](https://github.com/Suzy-Sa/COMSOL-Multiphysics-MCP)（sections/issues/next-steps）和 [yushi-zhou/COMSOL-MCP-verifier](https://github.com/yushi-zhou/COMSOL-MCP-verifier)（校验优先、显式结果证据）。未复制任何代码。

## 自检

0.3.0 版本经历了三个视角（用户 / 设计者 / 工程师）的审查。
有关检查清单及修复内容，请参见 [docs/SELF-CHECK.md](docs/SELF-CHECK.md)。

## 官方文档

- [COMSOL 多物理场百科](https://cn.comsol.com/multiphysics)
- [网格细化](https://cn.comsol.com/multiphysics/mesh-refinement)
- [产品文档](https://cn.comsol.com/documentation/)

## 文档

- [docs/MODELING-CHEATSHEET.md](docs/MODELING-CHEATSHEET.md) —— 端到端建模清单：参数、几何、布尔运算、选择、材料、物理场、研究
- [docs/MESH-GUIDE.md](docs/MESH-GUIDE.md) —— 网格划分手册：尺寸级别、单元类型、映射网格与边组、局部细化、边界层、质量、网格无关性
- [docs/VALIDATION.md](docs/VALIDATION.md) —— 求解前校验：特定物理场的边界检查、材料/网格/研究检查、`include_results`
- [docs/TRANSMISSION-LINE.md](docs/TRANSMISSION-LINE.md) —— 一维传输线 / 四分之一波长变换器配方及 API 陷阱
- [docs/SELF-CHECK.md](docs/SELF-CHECK.md) —— 用户 / 设计者 / 工程师审查
- [examples/](examples/) —— 可运行脚本：服务器启动、Desktop 模型、分级二维网格、完整的 MCP 层带孔板

## 免责声明

本项目与 COMSOL AB 无关联，也未获得其认可或支持。“COMSOL” 和 “COMSOL Multiphysics” 是 COMSOL AB 的商标。使用本软件需要你自己的有效 COMSOL 许可证。

## 许可证

MIT。参见 [LICENSE](LICENSE)。
