# comsol-mcp（中文）

让 AI 助手直接驱动 Windows 上的 **COMSOL Multiphysics**：建几何、设参数、划网格、跑求解、提取场量、导出图片——同时你的 COMSOL Desktop 可以连到同一个会话，实时看到改动。

底层用 [MPh](https://github.com/MPh-py/MPh)（COMSOL Java API 的 Python 桥）和官方 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)。

```
MCP 客户端（opencode / Claude Desktop / Cline / ...）
        │  stdio
        ▼
  comsol_mcp/server.py  ──MPh + JPype──▶  COMSOL Multiphysics Server (:2036)
                                                    ▲
                                            COMSOL Desktop（client 模式）
```

## 特性

- **实时共享会话**：Desktop 以 client 模式连上 server，AI 改模型时界面同步刷新。
- **完整流程**：参数、几何、物理场、材料、网格、研究、求解、求值、出图。
- **逃生舱**：`comsol_python` 可以直接操作原始 `com.comsol.model.Model` Java 对象。
- **长求解不阻塞**：后台求解 + 状态轮询。
- **安全保存**：覆盖前自动生成 `.bak-时间戳` 备份。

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

## 环境要求

| | |
|---|---|
| 系统 | Windows 10/11（已测试）。核心逻辑跨平台，截图等辅助功能仅 Windows。 |
| COMSOL | Multiphysics 6.x，有效许可证（测试于 6.4.0.429） |
| Python | 3.11+ |
| Java | 用 COMSOL 自带的，无需单独安装 JDK |

`COMSOL_ROOT` 可不设——MPh 会从 Windows 注册表自动发现安装位置。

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

每个测试都会在随机端口起独立 server，跑完自动清理，不影响正在使用的 COMSOL。

## 配置 MCP 客户端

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

### Claude Desktop

```json
{
  "mcpServers": {
    "comsol": {
      "command": "C:\\path\\to\\comsol-mcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\comsol-mcp\\server.py"],
      "env": { "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8" }
    }
  }
}
```

### DeepSeek Harness (DSH)

在 `home/cordis.patch.yml` 的 `insert` 下加一段：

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

工具在 DSH 里显示为 `mcp__comsol__*`，改完重启 DSH 生效。

### 其他 stdio 客户端（Cline 等）

命令和参数与 Claude Desktop 相同。任何支持 stdio MCP 的客户端都能用；
服务端只往 `logs/` 写日志，stdout 全部留给协议。

## 工具

| 工具 | 作用 |
|---|---|
| `comsol_status` | 连接状态、端口、已加载模型、当前模型、后台任务 |
| `comsol_start` | 连接已有 server 或启动新的（默认 2036） |
| `comsol_stop` | 断开并可选择关闭 server |
| `comsol_open` | 打开 `.mph` 或新建模型 |
| `comsol_use` | 多模型时切换当前操作对象 |
| `comsol_save` | 保存/另存：`version=true` 生成 `<name>_<timestamp>.mph`；写前复制备份；失败返回 `SAVE_LOCKED` / `SAVE_PERMISSION_DENIED`，不主动删除原文件 |
| `comsol_inspect` | 模型结构树：参数、几何、物理场、选择、材料、网格、研究、结果 |
| `comsol_geometry` | 通用几何：Block/Cylinder/Sphere/Rectangle/Circle/Import/布尔运算的增删改与构建 |
| `comsol_physics` | 通用物理场：建接口、加特征、绑选择、设属性 |
| `comsol_selection` | 命名选择（Box/Ball/Explicit），供边界条件复用 |
| `comsol_diagnose` | 求解前预检：几何、材料、物理场边界条件、网格质量、研究和结果状态；返回 `sections`/`issues`/`warnings`/`recommendations`/`next_steps` |
| `comsol_help` | 离线速查：几何、传热、结构、流动、静电、选择、网格的属性名 |
| `comsol_material` | 材料：内置铜/铝/钢/硅/水/空气预设，或自定义物性 |
| `comsol_properties` | 列出物理场/几何/材料/网格/研究节点的可设置属性名和当前值；写 `properties` 前先查 |
| `comsol_params` | 读写全局参数（支持 `200[A]`、`1.5[mm]`） |
| `comsol_sweep` | 参数扫描（参数名 + 取值列表，自动推断单位） |
| `comsol_mesh` | 网格：特征树、全局尺寸 1–9、局部 Size 细化、FreeTri/FreeQuad/Map/Sweep、边界层、质量统计 |
| `comsol_study` | 研究：列出/新建研究步骤（稳态/瞬态/特征频率/频域），设置 `tlist`/`freq` 等属性 |
| `comsol_solve` | 运行研究，支持后台模式；返回 `job_id` 并跟踪 running/completed/failed |
| `comsol_eval` | 表达式求值，返回 min/max/mean |
| `comsol_plot` | 1D 线图或 2D/3D 表面图，任意表达式导出 PNG；`dataset` 可选参数化解 |
| `comsol_report` | 生成 Markdown 报告（参数、几何、材料、网格、验证、结果统计）+ PNG |
| `comsol_export` | 场量导出 CSV（含 x/y/z 坐标） |
| `comsol_model` | 列出、卸载、重命名已加载模型 |
| `comsol_python` | 执行 Python，直接调 COMSOL Java API |
| `comsol_desktop` | 启动 Desktop 并连到当前 server |
| `comsol_screenshot` | 截 COMSOL 窗口，让 AI 看到当前界面 |

## 稳定性与失败语义

- 所有 COMSOL Java 调用走同一条 worker 线程；并发工具调用排队，不会从别的线程碰 JVM。
- 长调用返回 `task_id`；客户端等待超时表示**仍在执行**，不是失败。`comsol_status` 的 `worker.current`、`worker.pending` 和最近 5 条任务可查结果。
- 求解期间只有 `comsol_status` 可用；其他工具快速返回 `MODEL_BUSY`，不会在队列里挂几分钟。
- `comsol_save` 写前复制带时间戳的备份。失败时返回 `save_succeeded`、`backup_created`、`original_integrity_verified`；文件存在不等于旧内容完整，请保留备份。
- `comsol_stop` 只释放客户端；同一进程的 JVM 无法重建，要重连请重启 MCP 服务。
- 空闲 watchdog 只在 `busy=false` 且 worker 队列为空时退出，不会杀正在前台求解的进程。
- `comsol_status` 还会报告 worker 存活、当前任务和最近任务结果。

详细边界和排查：[docs/STABILITY.md](docs/STABILITY.md)。

## MCP resources

只读资源，不需要调用工具：

- `comsol://status` — 连接、当前模型、busy/job、Worker 任务
- `comsol://model/tree` — 参数、几何、物理场、材料、网格、研究、结果
- `comsol://model/parameters` — 全局参数
- `comsol://model/validation` — 求解前验证报告

## 实时共享会话

COMSOL 支持 client–server 模式：server 持有模型，Desktop 只是客户端。

1. 让助手运行 `comsol_start`，server 监听 2036。
2. 启动客户端：
   ```powershell
   .\start_client.ps1
   ```
   或
   ```powershell
   & "<COMSOL_ROOT>\bin\win64\comsolmphclient.exe" -server localhost -port 2036
   ```
3. 弹窗里点 **Connect**。
4. 在 server 的文件列表里打开同一个模型。

之后通过 MCP 的修改会实时出现在 Desktop 的模型树里。

> 不想共享也没关系：跳过 Desktop，MCP 独立打开 `.mph`，保存后你重新打开即可。

## 示例

- `examples/heat_transfer_2d.py`：直接使用 MPh API 的最小热传导脚本。
- `examples/plate_with_holes.py`：走 MCP 工具层的完整示例（带双孔板、命名选择、`comsol_study`、后台求解 `job_id` 轮询、PNG、保存）。已在 COMSOL 6.4 验证。

```powershell
python examples\plate_with_holes.py
```

## 逃生舱示例

27 个工具覆盖不到的操作，都可以用 `comsol_python` 完成（可用 `model`、`java`、`client`、`mph`、`np`）：

```python
ht = java.modelNode('comp1').physics('ht')
flux = ht.create('hf1', 'HeatFluxBoundary', 1)
flux.selection().set([2])
flux.set('q0', '1e4[W/m^2]')
```

常用 Java API 路径：

- 几何：`java.modelNode('comp1').geom('geom1')`
- 物理场：`java.modelNode('comp1').physics('ht')`
- 材料：`java.modelNode('comp1').material('mat1').propertyGroup('def')`
- 网格：`java.modelNode('comp1').mesh('mesh1')`
- 研究：`java.study('std1')`
- 结果：`java.result()`

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `COMSOL_ROOT` | 自动发现 | COMSOL 安装根目录 |
| `COMSOL_PORT` | `2036` | 默认 server 端口 |
| `COMSOL_MCP_HOME` | 当前目录 | `logs/`、`out/` 的存放位置 |
| `COMSOL_MCP_IDLE_TIMEOUT` | `1800` | 空闲多少秒后自动退出；`0` 表示禁用。防止客户端断开后进程堆积。 |
| `COMSOL_MCP_MAX_PENDING` | `32` | Worker 队列上限；超过后快速返回 `WORKER_OVERLOADED`。 |
| `COMSOL_MCP_LOG_MAX_BYTES` | `5242880` | `logs/comsol-mcp.log` 达到该大小后轮转。 |
| `COMSOL_MCP_LOG_BACKUPS` | `3` | 保留的轮转日志份数。 |

## 已知限制

- 一个进程只能创建一个 COMSOL client：`comsol_stop` 之后需要重启 MCP 进程才能重新连接（JVM 限制）。
- COMSOL Java API 没有暴露取消求解的接口：长求解只能等它结束，或重启 COMSOL 进程。
- 求解进度只有"运行中/已完成"，没有百分比。
- `comsol_screenshot` 会先把 COMSOL 窗口置前再截图，会短暂抢焦点。
- 截图、启动 Desktop 仅 Windows。

## 致谢

- [MPh](https://github.com/MPh-py/MPh) — Python 调用 COMSOL Java API 的桥梁。
- [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) — server 框架。
- 设计参考：[wjc9011/COMSOL_Multiphysics_MCP](https://github.com/wjc9011/COMSOL_Multiphysics_MCP) 和 [Ching-Chiang/comsol-mcp](https://github.com/Ching-Chiang/comsol-mcp)。`comsol_geometry` / `comsol_physics` 的「feature type + properties」通用模式来自这两个项目。
- 验证设计参考：[Suzy-Sa/COMSOL-Multiphysics-MCP](https://github.com/Suzy-Sa/COMSOL-Multiphysics-MCP)（sections/issues/next-steps）和 [yushi-zhou/COMSOL-MCP-verifier](https://github.com/yushi-zhou/COMSOL-MCP-verifier)（验证优先、显式结果证据）。没有复制代码。

## 自检

0.3.0 经过了用户 / 设计师 / 工程师三视角检查，清单和修复记录见
[docs/SELF-CHECK.md](docs/SELF-CHECK.md)。

## 官方文档

- [多物理场仿真百科](https://cn.comsol.com/multiphysics)
- [网格划分和细化](https://cn.comsol.com/multiphysics/mesh-refinement)
- [产品文档](https://cn.comsol.com/documentation/)

## 文档

- [docs/MODELING-CHEATSHEET.md](docs/MODELING-CHEATSHEET.md) — 建模全流程速查：参数、几何、布尔、选择、材料、物理场、研究
- [docs/MESH-GUIDE.md](docs/MESH-GUIDE.md) — 网格手册：尺寸等级、单元类型、映射网格与边组、局部细化、边界层、质量判断、网格独立性
- [docs/VALIDATION.md](docs/VALIDATION.md) — 求解前验证：物理场边界预检、材料/网格/研究检查、`include_results` 结果求值
- [docs/TRANSMISSION-LINE.md](docs/TRANSMISSION-LINE.md) — 1D 传输线/四分之一波长变换器的建模步骤与 API 坑
- [docs/SELF-CHECK.md](docs/SELF-CHECK.md) — 用户 / 设计师 / 工程师自检
- [examples/](examples/) — 可运行脚本：起 server、Desktop 打开模型、2D 局部加密网格、走 MCP 工具层的带孔板

## 免责声明

本项目与 COMSOL AB 无关，未获其背书或支持。"COMSOL" 和 "COMSOL Multiphysics" 是 COMSOL AB 的商标。使用本软件需要你自行拥有有效的 COMSOL 许可证。

## 许可证

MIT，详见 [LICENSE](LICENSE)。
