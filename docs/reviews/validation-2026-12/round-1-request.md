# 评审请求：验证优先的 comsol_diagnose（v0.4.6）

你是独立架构评审者。请只基于下面的证据评审，不要执行代码，不要假设未提供的测试已经通过。用中文回答。

## 背景

- 项目：`D:\Works\Codex\comsol-bridge`，v0.4.5 已发布，25 个工具。
- 本轮调研了同类项目，决定借鉴两点：
  1. **Suzy-Sa/COMSOL-Multiphysics-MCP**：`sections/issues/warnings/recommendations` 输出模型、physics-specific 边界检查、`next_steps` 工作流；
  2. **yushi-zhou/COMSOL-MCP-verifier**：验证优先——“MCP 调用成功 ≠ 求解成功 ≠ 模型配置正确 ≠ 结果新鲜/物理有效”；`include_results` 式的结果证据。
- 没有照搬代码，只采用设计模式；保持单文件、25 个工具、Worker 架构不变。

## 本轮改动

### 1. 升级 `comsol_diagnose`（原工具，不新增工具）

参数：

- `physics_type=""`：`heat_transfer/solid_mechanics/fluid_flow/electrostatics/electric_currents/darcy_flow/magnetic_fields/general`，空则自动推断；
- `include_results=false`：true 时实际求值该物理场标准表达式（`T`、`solid.mises`、`spf.U`、`es.normE`、`ec.normJ`、`dl.p`、`mf.normB`），返回 min/max/mean/finite。

输出：

```json
{
  "ok": true, "valid": true, "physics_type": "heat_transfer",
  "issues": [], "warnings": [],
  "sections": {
    "geometry": {"issues": [], "warnings": []},
    "materials": {"issues": [], "warnings": []},
    "physics": {"issues": [], "warnings": []},
    "boundaries": {"issues": [], "warnings": []},
    "mesh": {"issues": [], "warnings": []},
    "study": {"issues": [], "warnings": []},
    "results": {"issues": [], "warnings": [], "values": {}}
  },
  "recommendations": [], "next_steps": [{"step": "solve", "tool": "comsol_solve"}],
  "model_summary": {}
}
```

规则（节选）：

- 传热：没有温度/热流/对流/热源 → issue；只有热流/热源、无温度/对流参考 → warning。
- 固体：没有 Fixed/Roller/PrescribedDisplacement → issue；没有载荷 → warning。
- 流动：没有入口 → issue；没有出口/压力参考 → issue。
- 静电/电流：没有 Terminal/ElectricPotential/电流激励 → issue；没有 Ground → warning。
- Darcy：没有压力/质量通量 → issue。
- 磁场：没有 Coil/ExternalCurrentDensity → warning（元数据可能缺失）。
- 材料：按物理场检查关键物性；读不到只 warning，不误判。
- 网格：无网格/未 build → issue；minQ<0.1 或 meanQ<0.3 → warning。
- 研究：无 study/无 step → issue；有 study 无解 → warning；`include_results` 且无解 → issue。
- 关键边界特征选择为空 → warning。
- `ok = 无 COMSOL problems 且无 issues`；warnings 不阻塞。

### 2. 修复 `comsol_material list` 读不到物性

真实 bug：COMSOL 的 property group 没有 `get()`，只有 `getString()/getDouble()/getInt()/getBoolean()`。之前 `comsol_material list` 一直返回 `properties: {}`。

新增 `_material_value()` 依次尝试 `getString/getDouble/getInt/getBoolean`，validator 和 `comsol_material list` 共用。

### 3. `next_steps`

按缺失环节输出下一步工具：geometry → materials → physics → boundaries → mesh → study → solve → results。这是 Suzy-Sa workflow 的轻量替代，不引入有状态的 workflow manager。

## 测试证据

新增 `tests/validate_test.py`，独立随机端口，实际 COMSOL 6.4：

- 空模型：`ok=false`，缺 geometry/material/physics/mesh/study，`next_steps=geometry`；
- 建带孔板 + 材料 + HeatTransfer，但无驱动边界：`heat_no_driving_condition`，`next_steps=boundaries`；
- 补两个 TemperatureBoundary + 网格 + Stationary：
  - `comsol_diagnose` → `ok=true`，`study` 只有 `not_solved` warning；
  - `include_results=true` → `no_solution_for_results` issue（阻止把“未求解”当有效结果）；
- 求解后 `include_results=true`：`ok=true`，`T` min 293.15 / max 373.15 / finite；
- 删除两个温度边界 → 重新报 `heat_no_driving_condition`；
- 材料物性可读（`thermalconductivity` 非空）。

结果：`validate_test.py` 60.7s，`all checks passed`；`ruff`/`py_compile` 通过。

全量 8 个套件（smoke/modeling/full/edge/mesh/boolean/stability/validate）：**8/8 exit=0**

```text
smoke_test      55.8s
modeling_test   55.3s
full_test       62.0s
edge_test       38.7s
mesh_test       39.4s
boolean_test    37.5s
stability_test  55.4s
validate_test   60.7s
```

## 请重点评审

1. 这些物理规则有没有高风险误报/漏报？（尤其 2D/3D、默认 feature、多个 physics 接口、材料属性读不到的情况）
2. `ok` 的语义是否合理：warnings 不阻塞、`include_results` 无解算 issue？
3. 是否应该把 `comsol_diagnose` 做成求解前强制门禁（例如 `comsol_solve` 自动调用），还是保持显式？
4. 输出结构是否过度设计？有没有应该删掉的 section/字段？
5. 有没有必要再搬 Suzy-Sa 的 workflow manager / RAG，还是当前 `next_steps` 足够？

## 输出

```text
DECISION: APPROVE | CHANGES_REQUESTED | REJECT | INSUFFICIENT_EVIDENCE

FINDINGS:
- ID:
  SEVERITY: P0 | P1 | P2 | P3
  DESCRIPTION:
  REQUIRED_CHANGE:

TEST_ASSESSMENT:
- 已通过:
- 未通过:
- 未执行:
- 证据不足:

SCOPE_ASSESSMENT:
- 该做的:
- 不该做的:
- 遗漏的高价值项:

FINAL_RATIONALE:
```
