# 0.8.2 代码自检记录（2027-01-01）

对象：`0.8.1`（`26977e1`，`main` 与 `origin/main` 同步）之后的代码自检。
方法：逐工具通读 `comsol_mcp/server.py`、`results.py`、`session.py`；离线单测 + ruff + compileall；真实 COMSOL 6.4 探测脚本（随机端口、临时 `COMSOL_MCP_HOME`）；MCP stdio 协议级冒烟。
本轮未使用外部评审，也未推送/打 tag/发 release。

## 已确认并修复的问题

| # | 问题 | 证据 | 修复 |
|---|---|---|---|
| 1 | `comsol_mesh(action="build", level=3)` 对已有网格不生效：`m.autoMeshSize(level)` 在已有 `size` 特征时是空操作，仍返回 `level: 3` | 真实 COMSOL：`build level=5` 得 312 单元（`hauto=5`），再 `build level=3` 仍 312 单元、`hauto` 仍为 5 | 已有 `size` 特征时改设 `hauto = JInt(level)`；无 `size` 时才回退 `autoMeshSize`；`build` 响应补上 `features`（此前 README 声称返回但代码未返回） |
| 2 | `comsol_mesh(action="list"/"stats")` 在组件没有网格时隐式创建 `mesh1`；`update`/`remove`/未知 action 也会先建 `mesh1` | 真实 COMSOL：list 前 `mesh().tags()==[]`，list 后 `==['mesh1']` | 只在 `build`/`size`/`add` 时按需创建 `mesh1`；`list`/`stats` 返回 `mesh: null` 与空统计；`update`/`remove` 在无网格时报 `INVALID_ARGUMENT`；未知 action 在访问网格前报错 |
| 3 | `comsol_selection.entity_dim=0` 同时表示“自动”和“点”，无法创建点（零维实体）选择 | 真实 COMSOL 2D：`entitydim=0` 的 Box 选择得到 4 个角点 `[1,2,3,4]`，Explicit 点选择 `[1,2]` 也可用 | `entity_dim: int | None = None`（留空=自动取几何维度），显式 `0` 表示点；校验范围 `0..gdim`；更新说明、README、CHEATSHEET、HELP |
| 4 | `comsol_eval` / `comsol_export` 按 label 指定数据集失败（默认 label 含 `/`，如 `std1/解 1`） | 真实 COMSOL：`未知数据集 std1/解 1，可用标签：['dset1']`；根因是 `evaluate_options` 用 `model.datasets()`（返回转义后的 `name()`，`/`→`//`）匹配后又把 raw label 交给 MPh 按路径解析 | `results.evaluate_options` 从 `(model / "datasets").children()` 用 `tag()`/转义还原的 label 解析成 **MPh 数据集节点**；重复 label 报歧义错误；`eval`/`export` 响应与 `NO_SOLUTION_DATA` 使用解析后的 tag；`_resolve_dataset_tag` 同步支持歧义检测 |
| 5 | `comsol_physics` 的 `named_selection` 未在创建特征前校验：命名选择不存在时抛原始 `FlException`（无 `error_code`）并留下空壳特征；同时传 `selection` 与 `named_selection` 时静默采用后者 | 真实 COMSOL：失败调用后特征列表多出 `q_bad`、`q_both`；返回无 `error_code` 的 FlException | 与 `comsol_material` 一致：`add_feature`/`update_feature` 在创建/查找前校验二选一与命名选择存在性，报 `INVALID_ARGUMENT`；真实 COMSOL 验证失败后特征列表不变，有效命名选择正常绑定 |
| 6 | `_MATERIAL_KEYS` 缺少 `mur`：`comsol_material list` 不显示磁导率，`comsol_diagnose` 对 `magnetic_fields` 总是误报 `material_properties_not_detected` | 真实 COMSOL：`propertyGroup("def").getString("mur")` 可读（`"1000"`）；规则 `_PHYSICS_RULES["magnetic_fields"]["material_props"]=("mur",)` 却永远读不到 | `_MATERIAL_KEYS` 增加 `mur`；`VALIDATION.md` 补磁场物性；单测覆盖有/无 `mur` 的诊断结果 |
| 7 | `comsol_mesh` 的 `level`/`size` 未校验 1–9 | 真实 COMSOL：`size(level=99)` 被接受，`build` 后只剩 2 个单元，无报错 | 非 0 值必须在 1–9，否则 `INVALID_ARGUMENT`（`size` 与 `build` 均校验） |
| 8 | `comsol_geometry(dimension=5)` 进入 Worker 后才由 COMSOL 报 `空间维度无效`（无 `error_code`，且已尝试创建组件） | 真实 COMSOL 探测 | 入口处校验 `dimension ∈ {0,1,2,3}`，不碰 Worker/JVM；真实 COMSOL 验证报 `INVALID_ARGUMENT` 且组件列表不变 |
| 9 | 连接状态不一致：`_connect_or_start` ping 失败时只设 `connection_state="disconnected"`，`connected` 仍可能为 `True`；`_refresh_state` 成功刷新后不清 `last_refresh_error` | 代码走查 + 离线复现 | ping 失败同时 `connected=False`；成功刷新清空 `last_refresh_error`；`STABILITY.md` 的 `connected=false` 过时条目改为 `unverified` 语义 |
| 10 | 后台求解的 worker 任务 `operation` 为 `"solve"`，与前台 `"comsol_solve"` 及其他工具不一致（README 声称统一为 `comsol_*`） | 代码走查（`WORKER.submit(..., operation="solve")`） | 改为 `"comsol_solve"`；真实 COMSOL 后台求解验证 `recent_tasks[].operation == "comsol_solve"` |
| 11 | `comsol_study` 的 `create`/`add_step` 在创建后失败（如无效步骤类型/属性）会留下半成品研究或空步骤 | 代码走查 | 失败时回滚删除刚创建的研究/步骤（best-effort），保留原异常；离线单测覆盖 |
| 12 | `_desktop_screenshot` 的 `EnumWindows` 在 try 之外，异常会直接抛给 MCP 层 | 代码走查 | 包进 try/except 并返回结构化错误 |

## 环境问题（非代码）

- 开始时 `.venv` 缺少运行时依赖 `annotated_types` / `anyio` / `attrs` / `click`（`pip` 也不可用），导致离线单测 import 失败。已用本地 `uv` 缓存离线补装（`uv pip install --offline ...`），未联网、未改项目依赖声明。`uv pip check` 仍提示 `matplotlib` 缺 `contourpy`（本服务不导入 matplotlib，不影响）；建议之后重新创建完整 venv。

## 验证结果

- 离线：`python -B -m unittest discover -s tests -p "test_*.py"` → **87 tests OK**（原 65 + 新增 `tests/test_selfcheck_082.py` 的 22 个）；`ruff check comsol_mcp tests examples` → All checks passed；`compileall` → exit 0。
- 真实 COMSOL 6.4：`live_verify_082.py` **33 项检查全部通过**（geometry dimension 拒绝且不建组件、mesh list/stats 不建 mesh1、fresh `build(level=5)` 312 单元、已有网格 `build(level=3)` 312→950 且 `hauto=3`、`level=99` 拒绝、点 Box/Explicit 选择、省略 entity_dim 自动取域、left/right 边界选择、`mur` 创建/更新/list、physics 缺命名选择/同时传两参数被拒且不留空特征、有效命名选择绑定、study 创建、求解、含 `/` 的 label 用于 eval/export、后台求解 operation=`comsol_solve`）。
- MCP 协议级冒烟（stdio 真实 `Client`）：27 工具 `list_tools`、`comsol_status`/`comsol_help`/`comsol_open`（缺参 `INVALID_ARGUMENT`）/`comsol_start`/`comsol_open(new)`/`comsol_python`/`comsol_stop` 与 4 个 resources 均正常，stdout 未被 COMSOL/MPh 日志污染。
- 远端 GitHub Actions 回看：0.8.1 代码提交（`26977e1`）的 `lint` workflow 在 `windows-latest` 与 `ubuntu-latest` 两个 job 均 `success`（run 52955796823），0.8.1 发布说明中“GitHub Actions 新矩阵尚未实际运行”已闭环；本轮 0.8.2 改动尚未推送，CI 未运行。
- 全量回归（最终候选，11/11 PASS，exit=0）：offline unittest 87 tests（3.1s）、ruff（1.3s）、smoke_test（46.8s）、modeling_test（44.7s）、full_test（49.8s）、edge_test（34.3s）、mesh_test（35.2s）、boolean_test（33.5s）、stability_test（45.0s）、validate_test（57.3s）、example `plate_with_holes.py`（44.4s）。日志：本目录 `suite.txt`、`live_verify_082.txt`。

## 未修复 / 已知边界

- 多步修改仍非事务：`comsol_geometry`/`comsol_material`/`comsol_mesh` 在创建节点后若设置属性或绑定失败仍可能留下半成品（本轮只补了 `comsol_physics` 的创建前校验与 `comsol_study` 的回滚）。
- `comsol_selection.entity_dim` 默认值变化与 0.8.1 的 `comsol_physics.dimension` 同属不兼容变更，已在 README 兼容性提示中说明。
- `comsol_screenshot` 的窗口枚举异常处理仅代码走查，未在真实桌面窗口上触发。
- 0.8.1 遗留的后续方向（统一长任务生命周期、模型引用解析、更多协议/故障注入测试、后处理数据语义、桌面状态同步）不在本轮范围。
- 真实 Desktop 锁冲突（`SAVE_LOCKED`）仍未复现。
