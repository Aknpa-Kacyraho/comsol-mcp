# 第三轮评审：稳定性改造收尾，是否可发布 v0.4.4

你是独立架构评审者。请只基于下面的证据评审，不要执行代码，不要假设未提供的测试已经通过。用中文回答。

## 背景

第二轮你给 `CHANGES_REQUESTED`，P1 要求：

1. 修正保存失败的完整性语义，不得把 `target.exists()` 当成原文件完整；
2. 跑完全部旧测试；
3. 验证真实 Desktop 锁冲突，不能验证就标记未验证；
4. 发布文档写清 busy / 超时 / JVM / 保存边界；
5. P2：队列背压测试、`_refresh_state` 异常分类、`comsol_study` list 容错。

本轮逐项处理，未再扩大架构改造。

候选：`D:\Works\Codex\comsol-bridge`，工作区修改，版本号已改为 0.4.4（未提交、未 push）。

## 逐项处理

### P1-01 / P1-02 保存完整性语义

`comsol_save` 现在返回：

- `save_succeeded`：COMSOL save 调用是否成功；
- `backup_created` / `backup`：是否生成备份、路径；
- `original_integrity_verified`：**固定 false**，不再用文件存在冒充完整；
- `integrity_check: "size_only"`：只检查存在且非空；
- `error_code`：`SAVE_LOCKED` / `SAVE_PERMISSION_DENIED` / `SAVE_NO_SPACE` / `SAVE_FAILED` / `BACKUP_FAILED` / `SAVE_VERIFY_FAILED`；
- 失败时 `note` 明确写「目标可能存在部分写入；完整旧版在备份中」。

顺序：`copy2` 备份（失败则不保存）→ `model.java.save(target)` → 存在/非空校验。不宣称原子保存。

### P1-03 全量旧测试

命令（独立进程、随机端口）：

```powershell
$tests = @("smoke_test","modeling_test","full_test","edge_test","mesh_test","boolean_test","stability_test")
# 每个：.\.venv\Scripts\python.exe -u tests\<name>.py
```

结果：

```text
smoke_test      exit=0  elapsed=56.4s
modeling_test   exit=0  elapsed=54.3s
full_test       exit=0  elapsed=59.6s
edge_test       exit=0  elapsed=34.1s
mesh_test       exit=0  elapsed=37.8s
boolean_test    exit=0  elapsed=34.8s
stability_test  exit=0  elapsed=46.3s
```

7/7 退出码 0，每个日志末尾 `all checks passed`。日志：`logs/test_<name>.log`，摘要：`logs/test_all_summary.txt`。

stability_test 本轮新增：

- 队列背压：临时 `Worker(maxsize=2)` 提交任务，第 3 个抛 `WorkerOverloaded`；队列清空后继续接收（`queue backpressure rejects accepted=2`、`queue drains`、`queue recovers`）。
- 保存：`save_succeeded`、`backup_created`、`original_integrity_verified=false`；只读文件 `SAVE_PERMISSION_DENIED`；备份大小等于上一次目标大小。
- 后台求解 job 生命周期、busy 0.00s 拒绝、`MODEL_STALE`。

### P1-04 真实 Desktop 锁冲突

两种场景都实际执行（COMSOL 6.4）：

1. `comsol.exe <target>` 独立 Desktop 打开同一 `.mph`，25s 后 MCP `comsol_save`；
2. `comsolmphclient -server localhost -port 2036 -open <target>` 打开后，MCP 保存。

结果：**两次都保存成功，未复现 `SAVE_LOCKED`**。备份生成、目标文件存在且大小正常（2195089 bytes）。脚本只关闭本次启动的 pid。

处理：`SAVE_LOCKED` 分类保留为异常文本兜底；发布文档明确写「真实 Desktop 锁冲突未复现，`SAVE_LOCKED` 未验证」，不宣称已验证。记录：`docs/reviews/stability-2026-12/round-3-lock-probe.md`。

### P1-05 发布文档

- 新增 `docs/STABILITY.md`：线程模型、task_id/超时语义、busy 行为、保存保护边界、连接/模型状态、空闲退出、排查表。
- README 中英文新增「Stability and failure semantics / 稳定性与失败语义」，并列出 `comsol_study`。
- 保存字段、`error_code`、Desktop 锁未验证都写清。

### P2

- 队列背压：已有真实测试（见上）。
- `_refresh_state` 异常分类：新增 `connection_state`：成功 `connected`；`CLIENT.models()` 抛异常时保留旧 `connected`，标记 `unverified` 并记录 `disconnected_reason`；`_connect_or_start` 在非 connected 时先 ping，ping 失败才报 `CLIENT_DISCONNECTED`。
- `comsol_study list`：逐个 study `try/except`，单个失效返回 `{tag, error}`，不拖垮整个列表。

## 兼容性

- 24 个旧工具名称/参数未变；新增第 25 个 `comsol_study`。
- `comsol_save` 新增字段，旧字段 `saved`/`backup`/`size_bytes` 保留。
- `comsol_status` 新增 `connection_state`、`worker`、`job_status`、`last_solve` 等字段，旧字段保留。
- 行为变化：求解期间非 status 工具从「排队等待」改为「快速 MODEL_BUSY」；已在 README/STABILITY 文档说明。

## 未做（明确不在 v0.4.4）

- MCP resources；
- 子进程隔离 / stop 后同进程重连；
- 求解期间只读并发分级；
- 保存原子替换；
- Worker 永久阻塞强制恢复。

## 请输出严格结构

```text
DECISION: APPROVE | CHANGES_REQUESTED | REJECT | INSUFFICIENT_EVIDENCE

FINDINGS:
- ID:
  SEVERITY: P0 | P1 | P2 | P3
  FILE:
  LOCATION:
  DESCRIPTION:
  EVIDENCE:
  REQUIRED_CHANGE:

TEST_ASSESSMENT:
- 已通过的测试:
- 未通过的测试:
- 未执行的测试:
- 证据不足的项目:

ARCHITECTURE_ASSESSMENT:
- 契约一致性:
- 生命周期正确性:
- 兼容性:
- 回归风险:

FINAL_RATIONALE:
```

最后请明确回答：**按当前证据，是否可以把 v0.4.4 标记为“稳定性改造完成”并发布？** 如果还差必须项，只列 P0/P1，不要扩大范围。
