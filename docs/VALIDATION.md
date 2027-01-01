# 求解前验证（comsol_diagnose）

## 为什么需要它

MCP 调用成功、模型能求解，都不代表配置正确：

- 热传导只有热流边界、没有温度参考，绝对温度可能欠定；
- 固体力学没有约束，解出的是刚体位移；
- 流动只有入口没有出口/压力参考；
- 材料属性缺失，但 COMSOL 仍可能给出一个“看起来正常”的解；
- 求解的是旧解，结果和当前几何/参数不对应。

`comsol_diagnose` 是**求解前预检**：把模型事实、物理规则、结果求值分开报告，让 AI/用户先修配置再求解。

## 输出结构

```json
{
  "ok": true,
  "valid": true,
  "physics_type": "heat_transfer",
  "issues": [],
  "warnings": [],
  "sections": {
    "geometry": {"issues": [], "warnings": []},
    "materials": {"issues": [], "warnings": []},
    "physics": {"issues": [], "warnings": []},
    "boundaries": {"issues": [], "warnings": []},
    "mesh": {"issues": [], "warnings": []},
    "study": {"issues": [], "warnings": []},
    "results": {"issues": [], "warnings": [], "values": {}}
  },
  "recommendations": [],
  "next_steps": [{"step": "solve", "tool": "comsol_solve", "hint": "..."}],
  "model_summary": {}
}
```

- `ok`：没有 COMSOL problems，且没有 `issues`。`warnings` 不阻塞求解。
- `issues`：会阻止“配置完成”判断的问题。
- `warnings`：可能有问题，但元数据不足以确认，或物理上允许但值得检查。
- `next_steps`：按缺失环节给出下一步工具，直接照着做即可。
- `sections.*.warnings` 是结构化对象，带 `code`/`hint`；顶层 `warnings` 是消息字符串，兼容旧调用。

参数：

- `physics_type`：可选，`heat_transfer` / `solid_mechanics` / `fluid_flow` / `electrostatics` / `electric_currents` / `darcy_flow` / `magnetic_fields` / `general`。为空时按物理场接口自动推断；`general` 表示不要求特定物理场类型，按识别出的实际物理场做通用检查（不会报 `physics_mismatch`）。
- `include_results`：默认 `false`；`true` 时实际求值该物理场的标准表达式（如 `T`、`solid.mises`），检查 NaN/Inf 并返回 min/max/mean。

## 检查规则

### 几何

- 有组件；
- 有几何序列；
- 域数量 > 0（没 run 的几何会被发现）；
- 边界数量 > 0。

### 材料

- 至少一个材料；
- 按物理场检查关键物性是否能从 `propertyGroup` 读到：
  - 传热：`thermalconductivity`
  - 固体：`youngsmodulus`、`poissonsratio`
  - 流动：`density`、`dynamicviscosity`
  - 静电：`relpermittivity`
  - 电流：`electricconductivity`
  - Darcy：`permeability`/`porosity`/`dynamicviscosity`
  - 磁场：`mur`
- 读不到只给 warning，不误判为缺失（COMSOL 元数据不一定完整）。

> 材料属性必须用 `propertyGroup(...).getString()` / `getDouble()` 读取，**没有 `get()`**；v0.4.6 修复了 `comsol_material list` 因此读不到物性的问题。

### 物理场 / 边界

| 物理场 | issue（硬检查） | warning |
|---|---|---|
| 传热 | 没有温度/热流/对流/热源 | 只有热流/热源，没有温度/对流参考 |
| 固体 | 没有 Fixed/Roller/PrescribedDisplacement | 没有载荷 |
| 流动 | 没有入口；没有出口/压力参考 | — |
| 静电 | 没有 Terminal/ElectricPotential | 没有 Ground |
| 电流 | 没有 Terminal/ElectricPotential/电流激励 | 没有 Ground |
| Darcy | 没有压力/质量通量驱动 | — |
| 磁场 | — | 未检测到 Coil/ExternalCurrentDensity |

另外检查：用户添加的关键边界特征选择为空（`empty_selection`），提示绑定编号或命名选择；空选择不算有效驱动/约束。

### 网格

- 有网格序列；
- 网格已 build（单元数 > 0）；
- `min_quality < 0.1` 或 `mean_quality < 0.3` 给 warning。

### 研究 / 结果

- 有 study，且每个 study 至少一个 step；
- 有 study 但无解 → warning `not_solved`；
- `include_results=true` 且无解 → issue `no_solution_for_results`；
- 求值含 NaN/Inf → warning；求值异常 → warning，不硬失败。

## 典型用法

```text
comsol_diagnose
→ next_steps: geometry
comsol_geometry ...
comsol_diagnose
→ next_steps: materials
...
comsol_diagnose
→ next_steps: boundaries
...
comsol_mesh build
comsol_study create ...
comsol_solve
comsol_diagnose include_results=true
```

## 配套工具

- `comsol_properties`：列出物理场特征/几何特征/材料属性组/网格特征/研究步骤的可设置属性名和当前值；写 `properties` 前先查。
- `comsol_save(version=True)`：生成 `<name>_<timestamp>.mph`，保留迭代历史；保存后模型的当前文件路径会指向这个新文件。
- MCP resources：`comsol://status`、`comsol://model/tree`、`comsol://model/parameters`、`comsol://model/validation`，客户端可直接读取。
- `comsol_report`：生成 Markdown 报告（参数/几何/材料/物理/网格/验证/结果统计）+ 结果 PNG，适合课程报告和存档。

## 已知边界

- 规则是**启发式**，不是物理正确性证明；它不能验证控制方程、边界值是否物理合理、网格是否收敛。
- 材料物性、边界特征元数据可能因 COMSOL 版本/模块不同而读不到；这类情况降级为 warning。
- 选择编号依赖几何；改几何后要重新确认边界编号。
- `include_results` 只求值标准表达式，不代表结果已网格独立。
- 真实 Desktop 锁冲突仍未复现（见 `docs/reviews/stability-2026-12/round-3-lock-probe.md`）。

## 回归

`tests/validate_test.py` 覆盖：

- 空模型：无组件/几何/材料/物理/网格/研究；
- 有几何/材料/物理但没有驱动边界；
- 补齐温度边界、网格、研究后 setup valid；
- 求解前 `include_results=true` 报 `no_solution_for_results`；
- 求解后 `T` 有限、`ok=true`；
- 删除两个温度边界后重新报 `heat_no_driving_condition`；
- 选择为空的温度边界不算有效驱动；
- 材料物性可读；
- `comsol_properties` 查询 physics/geometry/material/mesh/study 属性；
- 四个 MCP resources 直接读取和注册；
- `comsol_save(version=True)` 生成带时间戳文件。
