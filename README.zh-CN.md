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

## 0.6.0 使用说明

重启 MCP 服务后调用 `comsol_status`，确认 `mcp_version` 为 `0.6.0`。这一版来自一次 1D 传输线匹配作业的完整使用：

- **求解结果更紧凑**：`comsol_solve` 不再回传几十上百条解名称，改为 `solutions_count` + `datasets`（`tag`、`label`、`solution`、`has_data`）。拿到 `tag` 直接传给 `comsol_eval` / `comsol_export` / `comsol_plot` 的 `dataset`。
- **新工具 `comsol_datasets`**：随时列出数据集与是否保存有求解数据。打开交付/清理过的 `.mph` 后 `has_data=false` 表示数据已被清除，先 `comsol_solve` 重算。
- **空数据错误可操作**：对没有解数据的数据集求值/导出返回 `NO_SOLUTION_DATA` 和 `hint`（含 dataset、expression），不再只有一句 COMSOL 原始报错。
- **释放内存**：`comsol_model(action="clear_data", scope="solutions|plots|mesh|all")` 清除计算数据、保留设置（研究、图组、数据集节点、参数都不动），清除后重算即可恢复。扫描点很多或机器内存较小时，导出后清一次，避免 COMSOL server 内存不足崩溃。
- **后端崩溃快速失败**：后台线程每 2 秒探测 COMSOL server 端口，连续两次无响应即标记 `connection_state="backend_lost"`；在途调用最多再等一个 0.5 秒轮询周期就返回 `BACKEND_LOST`，后续调用立即失败并提示重启 MCP 服务，不再挂到客户端超时。`comsol_status` 新增 `backend_reachable` / `backend_checked`。
- `comsol_help(topic="datasets")` 汇总数据集、清除数据与内存/崩溃处理；`comsol_start` 描述补充 `cores` 与内存建议。
- 探测间隔可用 `COMSOL_MCP_BACKEND_CHECK` 调整（秒，`0` 关闭）。

离线回归测试新增 `tests/test_backend.py`；真实 COMSOL 验证覆盖求解 → 数据集 → 求值 → 清除 → 重算 → 后端失联。

## 0.5.0 使用说明

重启 MCP 服务后调用 `comsol_status`，确认 `mcp_version` 为 `0.5.0`。`version` 仍表示 COMSOL 版本。

- `comsol_eval` 和 `comsol_export` 的 `dataset` 支持数据集标签或名称，同名时优先匹配标签。留空使用默认数据集。
- 求值、诊断和报告对复数按模统计。求值返回 `statistic="magnitude"`，复数标量的 `value` 包含 `real` 和 `imag`。统计排除非有限值，数量见 `nonfinite_count`，无有效值时统计量为 `null`。
- 导出复数会生成实部和虚部两列。默认只写与结果形状一致的空间坐标，省略的轴见 `skipped_axes`。显式指定的轴无法对齐时，工具会在打开文件前报错。
- 有操作执行或排队时，求解会返回 `MODEL_BUSY`。等当前操作完成后确认活动模型再提交。后台失败可用 `last_solve.job_id` 核对。
- 同一服务内连续使用 `version=true` 保存，同秒重名自动追加 `-2`、`-3`。多个服务应使用不同输出路径。

例如，先确认扫频解所在的数据集，再按实际标签导出复数反射系数。

```python
comsol_export(expression="tl.S11", dataset="dset4", axis_expression="freq", file="out/S11.csv")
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

| 工具 | 作用 |
|---|---|
| `comsol_status` | 连接状态、端口、后端可达性、已加载的模型、当前模型、后台任务状态 |
| `comsol_start` | 连接到现有服务器或启动一个服务器（默认端口 2036）；`cores` 控制核数，内存紧张时用 2~4 |
| `comsol_stop` | 断开连接，并可选关闭服务器 |
| `comsol_open` | 打开 `.mph` 文件或创建新模型 |
| `comsol_use` | 在加载了多个模型时切换活动模型 |
| `comsol_save` | 保存或另存为；`version=true` 会写入 `<name>_<timestamp>.mph`；写入前复制一份带时间戳的备份，并在失败时报告 `SAVE_LOCKED` / `SAVE_PERMISSION_DENIED`，而不是丢失原文件 |
| `comsol_inspect` | 结构化模型树：参数、几何、物理场、选择、材料、网格、研究、结果 |
| `comsol_datasets` | 数据集清单：`tag`、`label`、`solution`、`has_data`（数据是否已被清除/尚未求解） |
| `comsol_geometry` | 创建/更新/删除/构建几何特征：Block、Cylinder、Sphere、Rectangle、Circle、Import、布尔运算 |
| `comsol_physics` | 创建物理场接口和特征，绑定选择，设置属性 |
| `comsol_selection` | 命名 Box / Ball / Explicit 选择，之后可在边界条件中复用 |
| `comsol_diagnose` | 求解前校验：几何、材料、特定物理场的边界检查、网格质量、研究/结果状态；返回 `sections`、`issues`、`warnings`、`recommendations`、`next_steps` |
| `comsol_help` | 关于几何、传热、固体力学、流动、静电、选择、网格、传输线、数据集/内存的离线速查表 |
| `comsol_material` | 来自内置预设（铜/铝/钢/硅/水/空气）的材料，或自定义属性 |
| `comsol_properties` | 列出物理场/几何/材料/网格/研究节点可设置的属性名和当前值，以便写入 `properties` 前参考 |
| `comsol_params` | 读取或设置全局参数（`200[A]`、`1.5[mm]` 等） |
| `comsol_sweep` | 添加参数化扫描（参数名 + 取值列表，单位自动推断） |
| `comsol_mesh` | 网格序列：特征树、全局尺寸级别、局部 `Size` 细化、FreeTri/FreeQuad/Map/Sweep、边界层、质量统计 |
| `comsol_study` | 列出/创建研究和研究步骤（Stationary/Transient/Eigenfrequency/Frequency），设置步骤属性 |
| `comsol_solve` | 在前台或后台运行研究；返回 `job_id`、`solutions_count`、`datasets`（`tag`/`label`/`has_data`）并跟踪 running/completed/failed 状态 |
| `comsol_eval` | 计算表达式，返回最小值/最大值/平均值；数据未计算/被清除返回 `NO_SOLUTION_DATA` |
| `comsol_plot` | 渲染任意表达式的一维线图或二维/三维表面图并导出 PNG；`dataset` 用于选择参数化解 |
| `comsol_report` | 生成 Markdown 报告（参数、几何、材料、网格、校验、结果统计）以及一张 PNG |
| `comsol_export` | 将场值（含坐标或扫描轴）导出为 CSV；`dataset` 可传数据集 tag 或 label |
| `comsol_model` | 列出、从内存中移除或重命名已加载的模型；`action="clear_data"` 清除计算数据（`scope=solutions/plots/mesh/all`）而保留设置 |
| `comsol_python` | 针对 COMSOL Java API 执行 Python |
| `comsol_desktop` | 启动 COMSOL Desktop 并将其连接到正在运行的服务器 |
| `comsol_screenshot` | 截取 COMSOL 窗口，让助手可以看到当前 UI |

## 稳定性与失败语义

- 所有 COMSOL Java 调用都经过同一个工作线程。并行的工具调用会排队，绝不会从其他线程访问 JVM。
- 长时间调用会返回 `task_id`；客户端等待超时意味着**仍在运行**，而不是失败。`comsol_status` 会展示 `worker.current`、`worker.pending` 以及最近五个任务。
- 求解运行期间，只有 `comsol_status` 可用。其他工具会快速失败并返回 `MODEL_BUSY`，而不是在队列中挂起。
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

28 个工具未覆盖的任何操作都可以通过 `comsol_python` 完成，它暴露了 `model`、`java`、`client`、`mph`、`np`：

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
