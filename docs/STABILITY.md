# 稳定性与失败语义

这份文档说明 COMSOL MCP 在异常情况下「会做什么、不会做什么」。它比 README 更细，目的是避免把「文件还在」误当成「内容完整」，或把「等待超时」误当成「任务失败」。

## 1. 线程模型

```text
MCP 工具调用
  └─ anyio 线程池
       └─ WORKER.call(fn)          # 分配 task_id，排队
            └─ comsol-worker       # 唯一接触 COMSOL Java API 的线程
                 └─ mph / JPype / JVM
```

- 所有 JVM 调用都在 `comsol-worker` 上串行执行。
- `comsol_status` 只读共享缓存，不碰 JVM，因此求解期间也能响应。
- 不要用 `comsol_python` 从别的线程直接调 Java；它本身也走 Worker。

## 2. 任务生命周期

每个进入 Worker 的调用都有 `task_id`（`t0001` 递增）。`comsol_status` 返回：

```json
{
  "worker": {
    "alive": true,
    "fatal": null,
    "pending": 0,
    "current": {"task_id": "t0012", "operation": "comsol_mesh", "elapsed_s": 1.2},
    "recent_tasks": [
      {"task_id": "t0011", "operation": "comsol_solve", "status": "succeeded",
       "elapsed_s": 4.6, "error": null}
    ]
  }
}
```

### 等待超时

`TaskTimeout` 只表示**调用方不再等待**，不表示任务被取消：

- 任务继续在 Worker 里执行；
- 完成后写入 `recent_tasks`，`status` 为 `succeeded` 或 `failed`；
- 错误结构包含 `error_code: TASK_TIMEOUT`、`task_id`、`hint`；
- **不要因为超时重复提交同一个修改/保存/求解操作**，先查 `comsol_status`。

### 队列上限

`COMSOL_MCP_MAX_PENDING`（默认 32）限制待执行任务数。队列满时返回 `WORKER_OVERLOADED`，不会无限堆积。

### Worker 死亡

Worker 线程异常退出时：

- 记录 `worker.fatal`；
- 后续 `WORKER.call` 立即返回 `WORKER_FATAL`；
- JVM 无法在本进程恢复，必须重启 MCP 服务。

Java 调用**永久阻塞**时线程仍然 alive，只能从 `worker.current.elapsed_s` 看出来；当前版本不会强杀（会破坏 JVM 单线程约束）。

## 3. 求解期间的 busy 语义

求解（前台或后台）开始时原子占用槽位：

```json
{"busy": true, "job": "solve-20261201-125307", "job_status": "running"}
```

求解期间：

- `comsol_status` 可读；
- 其他所有经过 Worker 的工具（`comsol_inspect`、`comsol_eval`、`comsol_export`、`comsol_params`、`comsol_mesh`、`comsol_model`、`comsol_save`……）快速返回：

```json
{
  "error": "模型正忙（solve-...，已运行 42s）……",
  "error_code": "MODEL_BUSY",
  "retry_after_s": 30,
  "job": "solve-..."
}
```

这是**有意为之**：COMSOL Java API 的单线程约束下，排队等待只会让客户端挂几分钟；实时只读诊断也无法保证安全。未来的版本可以按工具能力分级，但 v0.4.4 不做。

后台求解完成后：

```json
{"busy": false, "job_status": "completed",
 "last_solve": {"ok": true, "result": {"job_id": "...", "study": "std1", "elapsed_s": 4.6}}}
```

## 4. 保存保护边界

`comsol_save` 的顺序：

1. 目标存在且 `backup=true`：`shutil.copy2` 复制到 `.bak-时间戳`（重名自动加序号）；
2. 备份失败：**不执行保存**，返回 `BACKUP_FAILED`；
3. 执行 `model.java.save(target)`；
4. 校验目标存在且 `size > 0`。

返回字段：

| 字段 | 含义 |
|---|---|
| `ok` | 整体是否成功 |
| `save_succeeded` | COMSOL save 调用是否返回成功 |
| `backup_created` | 是否已生成备份 |
| `backup` | 备份路径 |
| `original_integrity_verified` | 旧文件内容是否被验证完整；当前**总是 false** |
| `integrity_check` | `size_only`：只检查存在和非空 |
| `error_code` | `SAVE_LOCKED` / `SAVE_PERMISSION_DENIED` / `SAVE_NO_SPACE` / `SAVE_FAILED` / `BACKUP_FAILED` / `SAVE_VERIFY_FAILED` |

**边界说明：**

- 本工具**不承诺原子保存**。COMSOL 直接写目标文件，写入中途失败可能留下部分内容。
- 失败时 `original_integrity_verified=false` 是准确的：文件存在不代表旧内容完整。
- 备份是保存前的完整旧版；失败后应保留备份，必要时用它恢复。
- `backup=false` 会失去这层保护，只在明确知道目标可丢弃时使用。
- 没有重新打开 `.mph` 做内容级验证；`size_only` 只排除空文件。

### 真实锁冲突

`SAVE_LOCKED` 的分类来自 COMSOL 异常文本（「已被其他模型锁定」等）。只读文件测试验证的是 `SAVE_PERMISSION_DENIED`，两者不是同一条件。

2026-12-01 实际探测了两种场景：

1. 独立 `comsol.exe` 打开 `out\热传导_带孔板.mph`，MCP 保存同一文件；
2. `comsolmphclient -server localhost -port 2036 -open <同一文件>` 打开后，MCP 保存。

两种场景下 COMSOL 6.4 **都允许保存**，未复现 `SAVE_LOCKED`。因此：

- `SAVE_LOCKED` 的错误分类逻辑保留（异常文本匹配），但**不宣称已在真实 Desktop 场景验证**；
- 曾观察到「文件已被其他模型锁定」的历史场景（Desktop 直接打开模型并编辑）可能依赖具体操作顺序/文件占用，当前没有稳定复现脚本；
- 发布说明按「未验证」标注，避免夸大。

记录：`docs/reviews/stability-2026-12/round-3-lock-probe.md`。

## 5. 连接 / 模型生命周期

| 状态 | 触发 | 行为 |
|---|---|---|
| `MODEL_STALE` | Desktop 关闭/卸载当前模型 | `_need_model` 按 tag→name 重新绑定；找不到则报错，提示 `comsol_open` |
| `MODEL_AMBIGUOUS` | 会话里有多个同名模型 | 不静默选第一个，提示 `comsol_model(action="use")` |
| `CLIENT_DISCONNECTED` | 缓存断线且 ping 失败 | 明确要求重启 MCP；同进程不能重建 Client |
| `WORKER_FATAL` | Worker 线程退出 | 后续调用立即失败；重启 MCP |
| `BACKEND_LOST` | 后台探测连续 2 次连不上 COMSOL server 端口（崩溃/被杀） | 状态 `connection_state="backend_lost"`；在途调用最多再等 0.5 秒即报错，后续调用不再排队；重启 MCP 再 `comsol_start` |
| `NO_SOLUTION_DATA` | 数据集没有求解数据（未求解或数据被清除） | `comsol_eval` / `comsol_export` / `comsol_plot` 返回 `error_code` 与 `hint`（含 `dataset`）；先 `comsol_solve` 或 `comsol_datasets` 查看 |
| `stopped` | 手动 `comsol_stop` | 本进程不能再连；重启 MCP |
| `connection_state="unverified"` | `_refresh_state` 里 `CLIENT.models()` 抛异常 | 保留旧缓存与 `connected` 标记，记录 `disconnected_reason` 与 `last_refresh_error`；可能是临时异常，`comsol_start` 会先 ping 再决定（ping 失败则置 `connected=false`、`connection_state="disconnected"` 并返回 `CLIENT_DISCONNECTED`） |

`connection_state="unverified"` 是**保守标记**，不等于已经确认 Client 死亡；成功刷新后清空 `last_refresh_error` 并回到 `connected`。`comsol_status` 会同时给出 `disconnected_reason`。

### 后端进程崩溃（`BACKEND_LOST`）

COMSOL server 是独立进程；一次 24 分钟、含 85 个解的扫描会话中，它曾因 native 内存不足（`-Xmx2g`，主机 15 GB）崩溃并留下 `hs_err_pid*.log`。此前 MCP 会在 JNI 调用里一直等待，客户端只能等到请求超时。

现在的行为：

```text
backend-watch 线程（默认每 2 s，COMSOL_MCP_BACKEND_CHECK 可调）
  └─ _port_open(port) 连续 2 次失败
       ├─ STATE.connection_state = "backend_lost"，connected=false，backend_reachable=false
       ├─ WORKER.mark_backend_lost(port, reason)
       │     ├─ 正在等待的 call() 在 ≤0.5 s 内抛 BackendLost
       │     └─ 之后任何 call()/submit() 立即抛 BackendLost（不排队）
       └─ comsol_status 仍可用（不碰 Worker），hint 提示重启 MCP
```

- 只探测端口，不发 Java 调用，不会干扰正在求解的 server。
- 判定后 WORKER 被永久标记为失联（同进程 JVM 无法重建），需要重启 MCP 服务；单个在途任务可能仍卡在 JVM 里，但其结果不会再被使用。
- 模型改动只存在于内存时随崩溃丢失；已保存的 `.mph` 不受影响。

### 释放内存（`clear_data`）

`comsol_model(action="clear_data", scope="solutions")` 对每个 solver 调 `clearSolutionData()`；`scope=plots` 调 `result().clearStoredPlotData()`；`mesh` 调各 `mesh().clearMesh()`；`all` 依次执行三者。返回 `solutions_cleared` 等计数和 `datasets`（仅清除解数据后 `has_data` 变为 false；`scope=plots`/`mesh` 时解数据仍在，`has_data` 保持 true）。研究、图组、数据集节点、参数全部保留，重新 `comsol_solve` 即可恢复。

## 6. 空闲退出

默认 30 分钟（`COMSOL_MCP_IDLE_TIMEOUT`，0 表示禁用）。任何工具调用——包括只读的 `comsol_status`、`comsol_help`、`comsol_screenshot` 和桌面工具——都会刷新 `LAST_ACTIVITY`；因此客户端持续轮询 `comsol_status` 会续租 MCP 进程（这是有意契约：有调用方在等待/观察时不退出）。退出条件：

```text
IDLE_TIMEOUT > 0
and busy == false
and WORKER.active() == false      # 无当前任务、无排队任务
and 空闲时间 > IDLE_TIMEOUT
```

满足后用 `os._exit(0)` 退出，避免客户端遗弃后进程堆积。求解、建模、保存、排队任务期间都不会触发。

## 7. 日志

- 使用 `RotatingFileHandler` 写 `logs/comsol-mcp.log`；默认单文件 5 MB、保留 3 份。
- 只挂在 `comsol-mcp` logger 上（`propagate=False`），不把 mph/MCP SDK 的第三方日志混进来。
- 环境变量：`COMSOL_MCP_LOG_MAX_BYTES`、`COMSOL_MCP_LOG_BACKUPS`。
- 记录启动/停止、Worker 任务失败、超时、队列满、保存失败、模型重绑等事件。
- 不记录模型内容、参数值或完整异常上下文；异常只保留截断摘要。
- 日志文件不可写时回退到 `NullHandler`，不阻塞 MCP server 启动。
- 测试可把上限设小（如 1024）来验证轮转。

## 8. 测试

```powershell
cd D:\Works\Codex\comsol-bridge
$env:PYTHONUTF8="1"; $env:PYTHONIOENCODING="utf-8"
.\.venv\Scripts\python.exe -u tests\smoke_test.py
.\.venv\Scripts\python.exe -u tests\stability_test.py
```

`stability_test.py` 覆盖：

- watchdog 空闲/busy/近期活动；
- Worker 超时后任务仍完成；
- 结构化错误；
- 2D 带孔板完整建模 + `comsol_study` + 后台求解；
- busy 快速拒绝；
- 保存备份、只读文件失败、原文件保留；
- 模型失效 `MODEL_STALE`。

## 9. 排查表

| 现象 | 先看 | 处理 |
|---|---|---|
| 求解很久没返回 | `comsol_status` 的 `worker.current.elapsed_s` | 等待；不要重复提交 |
| 调用超时 | `error_code=TASK_TIMEOUT` + `recent_tasks` | 任务可能仍在跑，查状态 |
| 所有工具都 `MODEL_BUSY` | `busy/job/job_started` | 等求解结束；只有 status 可用 |
| 保存失败 | `error_code` + `backup_created` | 关掉 Desktop 里的模型，或另存新文件 |
| 原文件疑似损坏 | `backup` 路径 | 用备份恢复；不要继续覆盖 |
| `MODEL_STALE` | `comsol_status` 的 `models` | `comsol_open` 重新打开 |
| `WORKER_FATAL` / `CLIENT_DISCONNECTED` | `worker.fatal` / `disconnected_reason` | 重启 comsol MCP 服务 |
| `BACKEND_LOST` | `connection_state=backend_lost`、`backend_reachable=false` | 重启 comsol MCP 服务再 `comsol_start`；查 `hs_err_pid*.log`、减小 `cores`、用 `clear_data` 释放内存 |
| `NO_SOLUTION_DATA` | `comsol_datasets` 的 `has_data` | `comsol_solve` 重算；交付模型的数据集节点可能只是空壳 |
| 进程突然消失 | `logs/comsol-mcp.log` | 检查是否被空闲退出或崩溃 |

## 工具注解矩阵（0.8.3）

`destructiveHint=true` 只保留给可能造成不可逆数据丢失或任意操作的工具：`comsol_model`（`remove` 卸载模型、`clear_data` 清除计算数据）、`comsol_stop`（关闭 server，未保存改动丢失）、`comsol_python`（任意代码执行）。其余多 action 建模/导出工具即使带 `remove`/`delete` 或覆盖同名输出文件的 action，也标 `destructiveHint=false`：它们只修改当前内存里的模型（磁盘上的 `.mph` 未保存不受影响，节点可重建、结果可重算），或只写显式指定的输出文件，且各工具说明与返回里逐 action 注明了 `remove` 与“同名文件会被覆盖”。这样客户端不会因为工具带清理动作就把整个建模流程标成 Destructive（0.8.1/0.8.2 曾按“任一 action 破坏即 true”的保守规则标记，导致 OpenCode 工具列表里 14 个工具显示红色 Destructive）。`idempotentHint=true` 仅表示“相同调用重复执行得到相同有效状态”（只读工具、覆盖同名文件的 export/plot、重复 stop）；`comsol_report`/`comsol_screenshot` 默认文件名带时间戳，每次产生新文件，因此不标幂等；`comsol_python` 是任意代码执行逃生口，`openWorldHint=true`（可访问网络/文件系统）。

| 工具 | readOnly | destructive | idempotent | openWorld |
|---|---|---|---|---|
| `comsol_status` | ✓ | — | ✓ | — |
| `comsol_start` | — | — | — | — |
| `comsol_stop` | — | ✓ | ✓ | — |
| `comsol_inspect` | ✓ | — | ✓ | — |
| `comsol_datasets` | ✓ | — | ✓ | — |
| `comsol_geometry` | — | — | — | — |
| `comsol_selection` | — | — | — | — |
| `comsol_physics` | — | — | — | — |
| `comsol_diagnose` | ✓ | — | ✓ | — |
| `comsol_help` | ✓ | — | ✓ | — |
| `comsol_properties` | ✓ | — | ✓ | — |
| `comsol_material` | — | — | — | — |
| `comsol_open` | — | — | — | — |
| `comsol_save` | — | — | — | — |
| `comsol_model` | — | ✓ | — | — |
| `comsol_params` | — | — | — | — |
| `comsol_mesh` | — | — | — | — |
| `comsol_study` | — | — | — | — |
| `comsol_sweep` | — | — | — | — |
| `comsol_solve` | — | — | — | — |
| `comsol_eval` | ✓ | — | ✓ | — |
| `comsol_export` | — | — | ✓ | — |
| `comsol_plot` | — | — | ✓ | — |
| `comsol_report` | — | — | — | — |
| `comsol_python` | — | ✓ | — | ✓ |
| `comsol_desktop` | — | — | — | — |
| `comsol_screenshot` | — | — | — | — |

注解只是给客户端的提示，不代替权限或运行时安全控制；`comsol_python` 不是沙箱。若客户端需要 Delete/Remove/Clear 操作的额外确认，请按工具名单独配置权限（例如 `comsol_model`、`comsol_stop`、`comsol_python` 以及带 `remove` action 的建模工具）。
