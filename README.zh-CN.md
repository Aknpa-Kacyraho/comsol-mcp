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

## 0.7.0 使用说明

重启 MCP 服务后调用 `comsol_session(action="status")`，确认 `mcp_version` 为 `0.7.0`。这一版按 TDQS（Tool Definition Quality Score）评估反馈重构了工具面：把 28 个工具合并为 15 个按资源划分的工具，每个工具都有标题、MCP 行为注解（`readOnlyHint` / `destructiveHint` / `idempotentHint` / `openWorldHint`）和逐参数的 schema 说明。

### 15 个工具

| 工具 | 覆盖 |
|---|---|
| `comsol_session` | 会话：`action="status"` / `"start"` / `"stop"` |
| `comsol_model` | 模型文件与生命周期：`list` / `open` / `new` / `use` / `save` / `rename` / `remove` / `clear_data` |
| `comsol_inspect` | 只读查看模型结构（`section="all"`）或数据集清单（`section="datasets"`） |
| `comsol_geometry` | 几何特征与命名选择：`list/create/update/delete/run` + `list_selections/create_selection/remove_selection` |
| `comsol_material` | 材料：`list/create/update/remove` |
| `comsol_physics` | 物理场接口与特征：`list/add_interface/add_feature/update_feature/remove_feature/remove_interface` |
| `comsol_mesh` | 网格：`list/build/size/add/update/remove/stats` |
| `comsol_study` | 研究与参数扫描：`list/create/add_step/set/remove` + `sweep_add/sweep_list/sweep_remove` |
| `comsol_params` | 全局参数读写 |
| `comsol_solve` | 求解（前台 / 后台） |
| `comsol_diagnose` | 求解前体检 |
| `comsol_results` | 后处理：`action="eval"` / `"plot"` / `"export"` / `"report"` |
| `comsol_help` | 参考手册：`topic=...` 离线速查；`kind=...` 查询当前模型节点的属性目录 |
| `comsol_python` | Python / COMSOL Java API 逃生舱 |
| `comsol_desktop` | Desktop 联动：`action="launch"` / `"screenshot"` |

### 从 0.6.0 迁移

| 0.6.0 | 0.7.0 |
|---|---|
| `comsol_status` / `comsol_start` / `comsol_stop` | `comsol_session(action="status" / "start" / "stop", ...)` |
| `comsol_open(new=True, name=...)` / `comsol_open(path=...)` | `comsol_model(action="new"/"open", ...)` |
| `comsol_use` / `comsol_save` | `comsol_model(action="use"/"save", ...)` |
| `comsol_datasets` | `comsol_inspect(section="datasets")` |
| `comsol_selection(action="create"/"list"/"remove")` | `comsol_geometry(action="create_selection"/"list_selections"/"remove_selection", ...)` |
| `comsol_sweep(action="add"/"list"/"remove")` | `comsol_study(action="sweep_add"/"sweep_list"/"sweep_remove", ...)` |
| `comsol_eval` / `comsol_plot` / `comsol_export` / `comsol_report` | `comsol_results(action="eval"/"plot"/"export"/"report", ...)` |
| `comsol_properties(kind=...)` | `comsol_help(kind=..., ...)` |
| `comsol_desktop(open_file=...)` / `comsol_screenshot(file=...)` | `comsol_desktop(action="launch"/"screenshot", ...)` |

### 行为要点

- 数据集：`comsol_solve` 返回 `solutions_count` 与 `datasets`（`tag`、`label`、`solution`、`has_data`）；`comsol_results` 的 `dataset` 可传 tag（`dset3`）或 label。`has_data=false` 表示未求解或数据被清除，此时返回 `NO_SOLUTION_DATA`，先 `comsol_solve` 重算。
- 内存：`comsol_model(action="clear_data", scope="solutions|plots|mesh|all")` 清除计算数据、保留设置；扫描点很多时导出后清一次。COMSOL server 崩溃（常见于内存不足）后状态为 `backend_lost`，调用返回 `BACKEND_LOST`，重启 MCP 服务再 `comsol_session(action="start")`。探测间隔用 `COMSOL_MCP_BACKEND_CHECK` 调整（默认 2 秒，`0` 关闭）。
- 求值/导出：复数按模统计（复数标量保留 `real`/`imag`），导出拆为 `real(...)`/`imag(...)` 两列；`axis_expression` 留空时只写与结果形状一致的空间坐标；扫频填 `freq`、单参数扫描填参数名（SI 单位）。
- 后台求解：`background=true` 立即返回 `job_id`，用 `comsol_session(action="status")` 轮询；后台求解期间只有 `session(status)` 可调用，其他工具返回 `MODEL_BUSY`。
- 保存：`comsol_model(action="save", version=True)` 生成 `<name>_<timestamp>.mph`（同秒追加 `-2`、`-3`）；`backup=True` 先把旧文件复制为 `.bak-时间戳`，备份失败则取消保存；失败码有 `SAVE_LOCKED` / `SAVE_PERMISSION_DENIED` 等。
- 显式命名选择：`comsol_geometry(action="create_selection", selection_type="Explicit", entity_dim=1, entities=[...])`（0.7.0 修复了 Explicit 选择在 COMSOL 6.4 上创建失败的问题）。

例如，求解后先确认数据集，再按实际 tag 导出复数反射系数：

```python
comsol_solve(study="std1")
comsol_inspect(section="datasets")
comsol_results(action="export", expression="tl.S11", dataset="dset3", axis_expression="freq", file="out/S11.csv")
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

15 个工具按资源划分，互不重叠；每个工具的参数含义见其 schema 描述与 MCP `annotations`。

| 工具 | 作用 |
|---|---|
| `comsol_session` | 后端会话：`status` 只读查看连接/后端可达性/模型列表/后台任务，`start` 连接或启动 server（`port`、`cores`、`version`），`stop` 断开并可关闭 server（`stop_server`） |
| `comsol_model` | 模型文件与内存生命周期：`list` / `open` / `new` / `use` / `save`（备份、`version` 时间戳）/ `rename` / `remove` / `clear_data`（`scope=solutions/plots/mesh/all`） |
| `comsol_inspect` | 只读查看当前模型：`section="all"` 完整结构（参数、组件/几何/物理场/材料/网格/结果、研究、解标签、数据集 `has_data`），`section="datasets"` 仅数据集清单 |
| `comsol_geometry` | 几何特征树（Block/Cylinder/Sphere/Rectangle/Circle/Import/布尔：`list/create/update/delete/run`）与命名选择（Box/Ball/Explicit：`list_selections/create_selection/remove_selection`） |
| `comsol_material` | 材料：`list/create/update/remove`，内置预设铜/铝/钢/硅/水/空气或自定义物性 |
| `comsol_physics` | 物理场接口与特征：`list/add_interface/add_feature/update_feature/remove_feature/remove_interface`，绑定实体编号或命名选择 |
| `comsol_mesh` | 网格序列：`list/build/size/add/update/remove/stats`，全局等级、局部细化、边界层、扫掠、质量统计 |
| `comsol_study` | 研究（Stationary/Transient/Eigenfrequency/Frequency）与参数扫描：`list/create/add_step/set/remove`、`sweep_add/sweep_list/sweep_remove` |
| `comsol_params` | 读取或设置全局参数（`200[A]`、`1.5[mm]` 等 COMSOL 表达式；`evaluate=true` 返回 SI 数值） |
| `comsol_solve` | 前台/后台运行研究；返回 `job_id`、`solutions_count`、`datasets`（`tag`/`label`/`has_data`） |
| `comsol_diagnose` | 求解前体检：几何、材料、物理场边界、网格、研究、结果状态 → `sections/issues/warnings/recommendations/next_steps` |
| `comsol_results` | 结果后处理：`eval`（min/max/mean）、`plot`（PNG）、`export`（CSV，含坐标/扫描轴）、`report`（Markdown + 图） |
| `comsol_help` | 只读参考：`topic=...` 离线速查（geometry/heat/solid/flow/electrostatics/selection/mesh/transmission_line/study/sweep/datasets）；`kind=...` 查询当前模型节点的可设置属性目录 |
| `comsol_python` | 执行 Python 直接调 COMSOL Java API（逃生舱，完全权限） |
| `comsol_desktop` | COMSOL Desktop 联动：`launch`（启动并连接后端，可带 `open_file`）、`screenshot`（截窗口为 PNG） |

## 稳定性与失败语义

- 所有 COMSOL Java 调用都经过同一个工作线程。并行的工具调用会排队，绝不会从其他线程访问 JVM。
- 长时间调用会返回 `task_id`；客户端等待超时意味着**仍在运行**，而不是失败。`comsol_session(action="status")` 会展示 `worker.current`、`worker.pending` 以及最近五个任务。
- 求解运行期间，只有 `comsol_session(action="status")` 可用。其他工具会快速失败并返回 `MODEL_BUSY`，而不是在队列中挂起。
- `comsol_model(action="save")` 在写入前会复制一份带时间戳的备份。失败时返回 `save_succeeded`、`backup_created` 和 `original_integrity_verified`；文件存在性检查返回 `true` 并不能证明旧内容完好，因此请保留备份。
- `comsol_session(action="stop")` 会释放客户端，但 JVM 无法在同一进程中重新创建。需要重启 MCP 服务器才能重新连接。
- 后台线程定期探测 COMSOL server 端口。后端崩溃（常见于内存不足）或被杀后，状态变为 `backend_lost`，在途调用返回 `BACKEND_LOST`，后续调用立即失败并提示重启 MCP 服务；模型文件不受影响。
- `comsol_model(action="clear_data")` 可清除求解/绘图/网格数据来释放内存，设置、研究、图组、数据集节点保留，重算即可恢复。
- 空闲看门狗仅在 `busy=false` **且**工作队列为空时才退出，因此长时间的前台求解绝不会被终止。
- `comsol_session(action="status")` 还会报告工作线程存活状态、当前任务、最近的任务结果和后端端口可达性。

详情与故障排查：[docs/STABILITY.md](docs/STABILITY.md)。

## MCP 资源

只读资源，无需调用工具：

- `comsol://status` —— 连接、当前模型、忙碌状态/任务、工作线程任务
- `comsol://model/tree` —— 参数、几何、物理场、材料、网格、研究、结果
- `comsol://model/parameters` —— 全局参数
- `comsol://model/validation` —— 求解前校验报告

## 实时桌面共享

COMSOL 支持客户端–服务器模式，其中服务器拥有模型，而 Desktop 仅作为查看器。

1. 请助手运行 `comsol_session(action="start")`。服务器会在端口 2036 上启动。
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

15 个工具未覆盖的任何操作都可以通过 `comsol_python` 完成，它暴露了 `model`、`java`、`client`、`mph`、`np`：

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

- 每个进程只能有一个 COMSOL 客户端：调用 `comsol_session(action="stop")` 后，必须重启 MCP 进程才能再次连接（JVM 限制）。
- COMSOL Java API 未公开取消正在运行的求解；长时间求解必须等待完成，或者重启 COMSOL 进程。
- 求解期间的进度报告较粗略 —— 任务要么在运行，要么已完成，没有百分比。
- `comsol_desktop(action="screenshot")` 在截图前会将 COMSOL 窗口带到前台；它会短暂抢占焦点。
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
