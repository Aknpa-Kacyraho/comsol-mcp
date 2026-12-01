# 评审请求：v0.4.4 之后的下一轮优化（功能与长期稳定性）

你是独立架构评审者。请只基于下面的证据评审，不要执行代码，不要假设未提供的测试已经通过。用中文回答。

## 现状

- 项目：`D:\Works\Codex\comsol-bridge`，v0.4.4 已发布（commit `1cb9cfb`，tag `v0.4.4`）。
- 稳定性改造已完成：Worker task_id/超时语义、watchdog、保存备份与错误码、模型重绑、busy 快速拒绝、job_id、队列背压、`comsol_study`。
- 全量 7 个测试套件通过（COMSOL 6.4 / Windows 11）。
- 当前 25 个聚合工具，单 `server.py` 约 2500 行。

## 本轮目标

v0.4.4 之后，下一轮最值得做什么？要求：优先实际使用价值与长期稳定，不为了“功能多”而加；不拆单文件、不做子进程隔离，除非证据强烈支持。

## 刚做的 API 探测（真实 COMSOL 6.4）

### 求解进度 / 日志

- `model.java` 上没有 progress/log/status/cancel 方法（只有 `file/getFilePath/save/savePoint`）。
- `study` 对象 `dir()` 里没有 progress/log/status/cancel。
- `study.feature('stat')` 只有 `exportData/loadFile/saveFile`。
- 结论：COMSOL Java API **不暴露真实求解进度**。只能记录阶段、开始/结束时间、耗时；不能做百分比进度条。参考项目 wjc9011 的“10% 几何、20% 网格、30% 求解”是硬编码，不建议照搬。

### 保存临时文件 + 原子替换

- 用临时空模型 `save(out/api_probe_tmp.mph)` 成功；
- 保存后 `model.java.getFilePath()` **变成临时路径**；
- 删除临时文件后，模型内部路径指向不存在的文件。
- 结论：`save(temp) → os.replace(temp, target)` 会留下模型内部路径指向 temp 的问题；要修正必须保存后再 `save(target)`（又直接写目标）或重新 `client.load(target)`（替换当前模型对象、丢失未保存状态）。原子保存**不是低成本改动**，本轮不建议做。

### 其他

- `logs/comsol-mcp.log` 当前约 34 KB，没有轮转；长期使用会增长。
- MCP 2.x `MCPServer` 支持 resources（`add_resource` / `resource` 装饰器）。
- 已有 `examples/heat_transfer_2d.py`（直接 MPh API），没有基于 MCP 工具层的带孔板/study/后台求解示例。

## 候选优化（请排序并筛选）

| ID | 候选 | 预估收益 | 风险/成本 |
|---|---|---|---|
| A | 日志轮转 + 诊断信息（RotatingFileHandler，保留最近 N MB/份） | 长期稳定，防止日志无限增长 | 低 |
| B | MCP resources：`comsol://status`、`comsol://model/tree`、`comsol://model/parameters` | 客户端可直接读取状态，少调用工具 | 低-中（客户端是否展示未知） |
| C | 版本化保存：`comsol_save(version=true)` 自动存 `<model>_<timestamp>.mph` + `_latest.mph` | 防覆盖，保留迭代历史 | 低 |
| D | 绘图增强：`comsol_plot(kind="line"/"contour")`；线图用导出数据 + matplotlib | 课程出图更实用 | 中（COMSOL 1D plot API 复杂，可绕开） |
| E | GitHub Actions：只跑 ruff + py_compile（不跑 COMSOL） | 提交门禁 | 低 |
| F | 新增 `examples/plate_with_holes.py`：MCP 工具层完整示例（几何/选择/study/后台求解/保存） | 可复用，展示新能力 | 低 |
| G | 材料库扩充（钛/玻璃/混凝土等） | 少查物性 | 低 |
| H | 求解阶段记录（不伪造百分比，只记录 prepare/mesh/solve 时间线） | 诊断更清晰 | 低 |
| I | 原子保存（临时文件+替换） | 保存更安全 | 高（探测已证明路径问题） |
| J | 子进程隔离 / stop 后重连 | 生命周期更完整 | 高 |

## 请输出

```text
DECISION: APPROVE | CHANGES_REQUESTED | REJECT | INSUFFICIENT_EVIDENCE

RECOMMENDED_SCOPE:
- 本轮做（按顺序，最多 3 项）:
- 本轮不做:
- 理由:

FINDINGS:
- ID:
  SEVERITY: P0 | P1 | P2 | P3
  DESCRIPTION:
  REQUIRED_CHANGE:

ACCEPTANCE:
- 每项的验收标准:

RISKS:
- 新引入的风险与回滚方式:

FINAL_RATIONALE:
```

最后回答：**如果本轮只能做 2 项，选哪两项？为什么？**
