# 0.8.3 工具注解调整记录（2027-01-01）

## 现象

OpenCode 工具列表把 14 个 comsol 工具显示为红色 `Destructive`（`comsol_material`、`comsol_mesh`、`comsol_model`、`comsol_physics`、`comsol_plot`、`comsol_python`、`comsol_report`、`comsol_save`、`comsol_selection`、`comsol_stop`、`comsol_study`、`comsol_sweep`、`comsol_export`、`comsol_geometry`），另有 `Idempotent` / `Read-only` 标记。

## 原因

- 这些后缀来自 MCP `ToolAnnotations`：`destructiveHint` / `idempotentHint` / `readOnlyHint`（`openWorldHint` 该客户端未显示）。
- 0.8.1/0.8.2 采用保守规则：“多 action 工具只要有任一 action 会修改/删除/覆盖就标 `destructiveHint=true`”，于是带 `remove` / `delete` / 覆盖文件的建模与导出工具全部被标为 Destructive。
- MCP 规范中 `destructiveHint=true` 表示“可能对环境做破坏性更新”，`false` 表示“只做增量更新”；注解是整工具粒度的提示，客户端在工具列表直接展示。

## 调整（0.8.3）

- `destructiveHint=true` 只保留给可能造成不可逆数据丢失或任意操作的 3 个工具：
  - `comsol_model`（`remove` 卸载模型、`clear_data` 清除计算数据）
  - `comsol_stop`（关闭 server，未保存改动丢失）
  - `comsol_python`（任意代码执行，同时 `openWorldHint=true`）
- 以下 11 个工具的 `destructiveHint` 改为 `false`：`comsol_geometry`、`comsol_selection`、`comsol_physics`、`comsol_material`、`comsol_mesh`、`comsol_study`、`comsol_sweep`、`comsol_save`、`comsol_export`、`comsol_plot`、`comsol_report`。
  - 它们只修改当前内存模型（`.mph` 未保存不受影响，节点可重建/重算）或只写显式指定的输出文件。
  - 各工具说明与返回仍逐 action 标明 `remove` / `delete` / `clear` 是破坏性操作、同名输出文件会被覆盖。
- `readOnlyHint`、`idempotentHint`、`openWorldHint` 不变；工具名、schema、行为与返回不变。
- 同步更新 `docs/STABILITY.md` 矩阵、README 中英 0.8.3 说明、`tests/test_tool_surface.py` 断言（`destructiveHint=true` 集合精确等于上述 3 个工具）。

## 验证

- 离线 88 个 unittest 全部通过；`ruff check comsol_mcp tests examples` 通过；`compileall` 通过。
- 实测 `mcp.list_tools()` 注解输出：destructive 仅 `comsol_model`、`comsol_python`、`comsol_stop`；`comsol_plot`/`comsol_export` 仍为 idempotent；只读工具不变。
- 运行中的 OpenCode MCP 服务已通过 `POST /api/experimental/mcp/comsol/connect` 重连，状态 `connected`；此前它因 `.venv` 缺少 `annotated_types` 处于 failed（已在上轮补装依赖）。
