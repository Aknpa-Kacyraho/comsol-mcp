# 稳定性改造评审记录（2026-12）

外部评审者：ChatGPT 网页（ai-review-loop）。每轮新对话，评审包与回复原文保存在本目录。

## 轮次 1：方案评审

- 请求：`round-1-request.md`
- 回复：`round-1-response.md`
- 结论：`CHANGES_REQUESTED`

关键要求：

- 先建立 Worker 任务生命周期（task_id、排队/执行/完成/失败/等待超时），再谈 resources 和子进程隔离。
- 保存失败不能破坏原文件；不能用 `target.exists()` 证明原文件完整。
- 区分 JVM / Client / Model / Job 生命周期，不要把所有异常都当成断线。
- 超时 ≠ 失败；调用方必须能查询仍在执行的任务。
- 增加队列背压、Worker 死亡检测、状态快照一致性。

## 轮次 2：实现评审

- 请求：`round-2-request.md`
- 回复：`round-2-response.md`
- 结论：`CHANGES_REQUESTED`（已进入发布收尾阶段，不需再扩大架构改造）

关键要求：

- P1：修正保存失败的完整性语义（`save_succeeded` / `backup_created` / `original_integrity_verified`）。
- P1：跑完全部旧测试（modeling/full/edge/mesh/boolean）。
- P1：验证真实 Desktop 锁冲突；不能验证就标记未验证。
- P1：发布文档写清 busy 行为、超时语义、JVM 限制、保存保护边界。
- P2：队列背压测试、`_refresh_state` 异常分类、`comsol_study` list 容错。

## 轮次 3：最终发布评审

- 请求：`round-3-request.md`
- 回复：`round-3-review-response.md`
- 结论：`APPROVE`

评审确认：P1 全部闭合；7/7 测试通过；保存完整性语义准确；Desktop 锁冲突未复现已如实披露；文档边界清晰。批准 v0.4.4 发布（不代表原子保存/任意故障自动恢复）。

## 执行结果

| 项 | 状态 |
|---|---|
| Worker task_id / timeout / recent_tasks | 已实现，stability_test 覆盖 |
| watchdog 基于 busy + Worker.active | 已实现并测试 |
| 保存备份 + 结构化错误 | 已实现 |
| 保存完整性语义修正 | 已实现：`original_integrity_verified` 明确为 false，`integrity_check=size_only` |
| 模型 stale / ambiguous 重绑 | 已实现并测试 |
| 连接状态 `unverified` | 已实现 |
| 求解 job_id / job_status / last_solve | 已实现并测试 |
| busy 快速拒绝 | 已实现并测试 |
| `comsol_study` 工具 | 已实现并测试 |
| 队列背压测试 | 已实现并测试 |
| `comsol_study` list 容错 | 已实现 |
| 全量旧测试 | 见 `logs/test_all_summary.txt` |
| 真实 Desktop 锁冲突 | 两种打开方式均未复现；`SAVE_LOCKED` 保留为未验证兜底，见 `round-3-lock-probe.md` |
| 发布文档 | `docs/STABILITY.md`、README 中英文 |

## 未做（明确留给后续）

- MCP resources（`comsol://...`）。
- COMSOL Client 子进程隔离 / stop 后同进程重连。
- 求解期间的只读并发访问分级。
- 保存的原子替换（COMSOL save 直接写目标，未验证临时文件+替换工作流）。
