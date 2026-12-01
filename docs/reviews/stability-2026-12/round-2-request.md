# 第二轮评审：COMSOL MCP 稳定性改造（实现 + 测试证据）

你是独立架构评审者。请只基于下面的证据评审，不要执行代码，不要假设未提供的测试已经通过。用中文回答。

## 第一轮结论与执行情况

第一轮你给出 `CHANGES_REQUESTED`，要求先建立任务生命周期、保存失败安全、JVM/Client/Model 状态契约，再谈 resources / 子进程隔离。本轮按 P0→P1 实施，未做 resources、未做子进程隔离、未拆单文件。

候选：`D:\Works\Codex\comsol-bridge`，`comsol_mcp/server.py`（工作区修改，尚未提交）。变更统计：+666 / -95。

## 已实现

### 1. Worker 任务生命周期（F-001/F-005/F-009/F-010）

- `Worker` 维护 `_pending`、`_current`（task_id/operation/started_at）、`_recent`（最近 20 条，保留状态/耗时/错误摘要）、`_fatal`。
- `call()` 分配 `task_id=t0001`，同步等待时每 0.5s 检查线程存活；超时抛 `TaskTimeout(task_id, operation, seconds)`，任务继续在 Worker 执行，完成后写入 `_recent`。
- `comsol_status` 增加 `worker: {alive, fatal, pending, current, recent_tasks}`。
- 队列 `maxsize=COMSOL_MCP_MAX_PENDING`（默认 32）；满时抛 `WorkerOverloaded`。
- Worker 线程顶层捕获 `BaseException`，记录 `_fatal`，后续 `call()` 立即抛 `WorkerDead`，不再无限等待。
- 错误统一 `_error_payload`：`{error, error_code, task_id, hint, ...}`。

### 2. Watchdog（F-001）

`_should_exit(now)` 纯函数：只有 `busy == False && WORKER.active() == False && 空闲超时` 才退出。同步长任务、后台求解、排队任务期间都不会 `os._exit`。

### 3. 保存失败安全（F-002）

- 原文件不再 `replace` 移走；改为 `shutil.copy2(target, backup)` 生成 `.bak-时间戳`（重名自动加序号）。
- 备份失败 → 不保存，返回 `BACKUP_FAILED`。
- 保存失败 → 返回 `{ok:false, error_code, target, backup, original_preserved, hint}`；原文件保留。
- 保存后验证文件存在且 size>0，否则 `SAVE_VERIFY_FAILED`。
- 错误分类：`SAVE_LOCKED` / `SAVE_PERMISSION_DENIED` / `SAVE_NO_SPACE` / `SAVE_FAILED` / `BACKUP_FAILED` / `SAVE_VERIFY_FAILED`。

### 4. 模型/连接状态（F-003/F-004）

- `_need_model()` 每次先验证 `MODEL.java.tag()`；失效时按 tag→name 在 `CLIENT.models()` 重新绑定。
- 同名多候选返回 `MODEL_AMBIGUOUS`；找不到返回 `MODEL_STALE`，不再让底层 Java 异常直接冒出来。
- `_refresh_state()` 在 `CLIENT.models()` 失败时保留旧缓存，但置 `connected=False, disconnected_reason=...`。
- `_connect_or_start()` 在缓存显示断线时先 ping；ping 失败明确报 `CLIENT_DISCONNECTED`，要求重启 MCP（同进程不能重建 Client）。
- `comsol_stop` 明确清理 `mph.session.client`，返回 `hint`：JVM 不能重启。

### 5. 求解 Job（F-006）

- `_begin_job` 原子占位（busy/job_id/job_started/job_status），`_finish_job` 记录 `last_solve={ok, result, error, finished}`。
- 同步求解：`prepare` 在 Worker 内解析 study，`run_solve` 内 `_begin_job`，避免自己拒绝自己。
- 后台求解：MCP 线程先占位，`WORKER.submit` 返回 `task_id`；完成/失败都写 `job_status`。
- 求解期间 `WORKER.call` 对所有非 Worker 线程快速抛 `ModelBusy`（约 0ms），不再排队几分钟。

### 6. 新功能：`comsol_study`

之前只能靠 `comsol_python` 创建 study。新增工具：`list/create/add_step/set/remove`，支持 `Stationary/Transient/Eigenfrequency/Frequency` 和 step 属性（`tlist`/`freq` 等）。

## 关键代码

```python
def _should_exit(now: float) -> bool:
    if IDLE_TIMEOUT <= 0:
        return False
    if _snapshot().get("busy") or WORKER.active():
        LAST_ACTIVITY[0] = now
        return False
    return now - LAST_ACTIVITY[0] > IDLE_TIMEOUT
```

```python
def call(self, fn, timeout=None, operation=""):
    _touch()
    if threading.current_thread() is self._thread:
        return fn()
    if self._fatal: raise WorkerDead(self._fatal)
    if not self._thread.is_alive(): raise WorkerDead("线程已退出")
    busy, job, elapsed = self._busy_info()
    if busy: raise ModelBusy(job, elapsed)
    task_id, task = self._new_task(operation or _op_name(fn))
    ...
    deadline = None if timeout is None else time.monotonic() + timeout
    while not done.is_set():
        if not self._thread.is_alive(): raise WorkerDead(...)
        wait = 0.5
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0: raise TaskTimeout(task_id, task["operation"], timeout or 0)
            wait = min(wait, remaining)
        done.wait(wait)
    if "error" in box: raise box["error"]
    return box["result"]
```

```python
def _begin_job(kind, operation=""):
    job_id = f"{kind}-{time.strftime('%Y%m%d-%H%M%S')}"
    with STATE_LOCK:
        if STATE.get("busy"):
            started = STATE.get("job_started") or time.time()
            raise ModelBusy(str(STATE.get("job") or "solve"), time.time() - started)
        STATE.update(busy=True, job=job_id, job_status="running",
                     job_started=time.time(), last_error=None, last_solve=None)
    return job_id
```

```python
def _need_model():
    global MODEL
    _need_client()
    if MODEL is None: raise RuntimeError("没有打开的模型……")
    if _model_tag(MODEL) is None:
        MODEL = _rebind_model(MODEL)
        _refresh_state()
    return MODEL
```

```python
# comsol_save 核心
if backup and target.exists():
    try:
        shutil.copy2(target, backup_path)
    except Exception as exc:
        return {"ok": False, "error_code": "BACKUP_FAILED", ...}
try:
    model.java.save(str(target))
except Exception as exc:
    code = _save_error_code(exc)
    return {"ok": False, "error_code": code, "original_preserved": target.exists(), ...}
if not target.exists() or target.stat().st_size <= 0:
    return {"ok": False, "error_code": "SAVE_VERIFY_FAILED", ...}
```

## 测试证据

环境：Windows 11，COMSOL 6.4，Python `.venv`，随机端口独立 server。

### smoke_test（完整流程：几何→材料→物理→网格→求解→求值→出图→CSV→保存）

命令：`.\.venv\Scripts\python.exe -u tests\smoke_test.py`
结果：`all checks passed`，44.1s；7/7 PASS。求解 4.56s；T 范围 15.2–104.8 °C；CSV 4016 行；保存 1.75 MB。

### stability_test（新增）

命令：`.\.venv\Scripts\python.exe -u tests\stability_test.py`
结果：`all checks passed`，45.9s。覆盖：

- `_should_exit`：空闲退出、busy 阻止、近期活动阻止。
- Worker 超时：`TaskTimeout` 带 task_id；1.2s 任务在 0.2s 超时后仍完成，`recent_tasks` 记录 `succeeded`。
- 结构错误：`error_code=TASK_TIMEOUT`。
- 真实 COMSOL：2D 带孔板（10×6 cm，R=1.2 cm 孔），几何 1 域/8 边界，铜材料，HeatTransfer，`comsol_study` 建站定研究，506 单元（minQ 0.709，meanQ 0.937）。
- 后台求解：返回 job_id/task_id；轮询 `job_status=running→completed`；`last_solve.ok=true`；4.64s。
- busy 拒绝：手动占位后 `comsol_mesh` 在 0.00s 返回 `MODEL_BUSY`。
- 保存：首次保存；第二次生成备份且原文件仍在；备份大小等于第一次保存大小。
- 只读文件：返回 `SAVE_PERMISSION_DENIED`，原文件存在且大小不变。
- 模型失效：直接 `CLIENT.remove(MODEL)` 后 `comsol_params` 返回 `MODEL_STALE`（含模型名 stable）。

### 已运行的静态检查

`ruff check comsol_mcp tests` 通过；`py_compile` 通过。

## 未验证 / 已知风险

1. **没有真实 Desktop 锁冲突测试**：只读文件只能证明写保护路径，不能证明 COMSOL“文件已被其他模型锁定”的路径。第一轮已指出这个证据缺口。
2. **保存不是原子替换**：COMSOL `model.java.save(target)` 直接写目标；失败时理论上可能留下部分写入。当前只保证“有备份、原文件不会被主动删除、失败有结构化错误”，不宣称原子性。
3. **Worker 永久阻塞无法恢复**：若 Java 调用永久卡住，线程仍 alive，只能通过 `status.worker.current.elapsed_s` 看到；没有强杀/重启（会破坏 JVM 单线程约束）。
4. **busy 拒绝是全局的**：同步/后台求解期间，所有经过 Worker 的工具（包括 `comsol_inspect`、`comsol_eval`、`comsol_stop`）都返回 `MODEL_BUSY`；只有 `comsol_status` 可读。没有按工具能力分级。
5. **`comsol_stop` 后仍不能重连**：保留 JVM 限制，未做子进程隔离。
6. **队列背压没有真实压测**：只验证了 `maxsize` 和异常类，没有塞满 32 个任务。
7. **`_refresh_state` 断线判定可能过严**：任何 `CLIENT.models()` 异常都会把 `connected` 置 False，即使只是临时 Java 异常。
8. **`_need_model` 每次多一次 `java.tag()` 调用**：未测大模型下的开销（预计可忽略）。
9. **`comsol_study` 的 list 对失效 study 没有逐项容错**：list 内某个 study 失效会让整个 list 失败。
10. **未跑全量旧测试**（modeling/full/edge/mesh/boolean）；本轮只跑了 smoke + stability。旧测试计划在提交前跑。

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

额外请回答：

1. 第 4 条“busy 全局拒绝”是否会误伤必须能用的诊断场景？如果只放行 `comsol_status`，是否足够？
2. 保存失败路径还有没有会导致“原文件丢失/被部分覆盖”的具体漏洞？
3. 当前实现离“可以提交并发布 v0.4.4”还差哪些**必须**项？请按 P0/P1 列出，不要扩大到重构。
