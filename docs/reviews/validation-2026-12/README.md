# 验证优先改造记录（v0.4.6）

## 调研

本轮比较了多个 COMSOL MCP / AI 自动化项目，重点借鉴两个：

- **[Suzy-Sa/COMSOL-Multiphysics-MCP](https://github.com/Suzy-Sa/COMSOL-Multiphysics-MCP)**：
  - `sections/issues/warnings/recommendations` 输出模型；
  - 按物理场（传热/固体/流动/静电/磁场/Darcy）检查关键边界；
  - `next_steps` 引导式工作流；
  - 材料/网格/研究/结果分段校验。
- **[yushi-zhou/COMSOL-MCP-verifier](https://github.com/yushi-zhou/COMSOL-MCP-verifier)**：
  - 验证优先：MCP 调用成功 ≠ 求解成功 ≠ 模型配置正确 ≠ 结果新鲜/物理有效；
  - 显式结果证据、确定性 preflight、结果绑定；
  - 不把“能求解”当成“配置正确”。

没有复制代码；采用其设计模式，保持我们的单文件、25 工具、单 Worker 架构。

## 实现

- `comsol_diagnose` 升级为求解前验证器：
  - 几何/材料/物理场/边界/网格/研究/结果 sections；
  - `issues`（硬检查）/ `warnings`（元数据不足或风险）；
  - `recommendations` 和 `next_steps`；
  - `physics_type` 可指定；
  - `include_results=true` 实际求值标准表达式，返回 min/max/mean/finite。
- 物理规则：传热驱动/参考、固体约束/载荷、流动入口/出口、静电/电流 Ground/激励、Darcy 压力/质量通量、磁场激励。
- 修复 `comsol_material list`：COMSOL property group 没有 `get()`，改用 `getString/getDouble/getInt/getBoolean`；这是实际 bug，之前物性一直显示为空。
- 回归：`tests/validate_test.py` 覆盖空模型、缺驱动、补齐后 valid、求解前 include_results 阻止、求解后 T 有限、删边界重新报错、材料物性可读。

## 测试

- `validate_test.py`：57.9s（最终含空选择用例），`all checks passed`。
- 全量 8 个套件：**8/8 exit=0**
  - smoke 55.8s
  - modeling 55.3s
  - full 62s
  - edge 38.7s
  - mesh 39.4s
  - boolean 37.5s
  - stability 55.4s
  - validate 60.7s
- 空选择修复后额外重跑 modeling / full / validate：全部 `all checks passed`。
- `ruff` / `py_compile`：通过。

## 外部评审

2026-12-07 计划提交 ChatGPT 网页评审，但 browse 扩展处于 `paired-offline`（浏览器未连接），本轮**没有执行 GPT 评审**。因此本记录只声明本地测试证据，不声称获得外部 APPROVE。

## 未做

- 有状态的 workflow manager（用 `next_steps` 轻量替代）；
- RAG / 向量知识库；
- 原子保存 / 子进程隔离；
- 结果新鲜度的强 provenance（COMSOL API 没有可靠的模型修改时间/解绑定信息）。
