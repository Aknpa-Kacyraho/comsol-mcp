# 独立架构评审请求：COMSOL MCP 稳定性改造（方案阶段）

你是独立架构评审者。请只基于下面的证据评审，不要执行代码，不要假设未提供的测试已经通过。用中文回答。

## 任务

- 任务 ID：comsol-mcp-stability-2026-12
- 目标：让本机 COMSOL MCP 在长期使用、后台求解、异常断线、文件锁冲突下不丢工作、不假死、错误可诊断。
- 项目：`D:\Works\Codex\comsol-bridge`，v0.4.3，MIT，Windows 11 + COMSOL 6.4 + MPh + JPype。
- 当前不是候选实现阶段，而是**方案与优先级评审**：请指出方案中的错误假设、遗漏的故障模式，并给出取舍建议。

## 架构现状

单文件 `comsol_mcp/server.py`（约 2200 行），MCP 2.x `MCPServer`，24 个聚合工具。核心约束：

1. COMSOL Java API 只能在一个线程调用。所有调用经 `WORKER.call(fn)` 进入同一条 worker 线程串行执行。
2. MCP 同步工具由 SDK 放到 `anyio.to_thread.run_sync` 执行，因此工具等待 worker 时不会阻塞事件循环；`comsol_status` 只读共享缓存，不碰 JVM。
3. 默认连接/启动 2036 端口 COMSOL server；Desktop 可用 client-server 模式连同一个 server。
4. 连接是懒加载：第一次调用 `comsol_start` / `comsol_open` 时才创建 `mph.Client`。
5. `comsol_solve(background=True)` 用 `WORKER.submit` 排队，置 `STATE["busy"]=True`，`comsol_status` 轮询。
6. 空闲 30 分钟自动 `os._exit(0)`，避免客户端遗弃后进程堆积；`busy` 时跳过退出。

关键代码（现状）：

```python
class Worker:
    def call(self, fn, timeout=None):
        _touch()
        if threading.current_thread() is self._thread:
            return fn()
        box, done = {}, threading.Event()
        self._queue.put((fn, box, done))
        if not done.wait(timeout):
            raise TimeoutError("COMSOL 操作超时；任务可能仍在后台执行……")
        if "error" in box:
            raise box["error"]
        return box["result"]

def _idle_watchdog():
    while True:
        time.sleep(interval)
        if IDLE_TIMEOUT <= 0: continue
        if _snapshot().get("busy"):
            LAST_ACTIVITY[0] = time.time()
            continue
        if time.time() - LAST_ACTIVITY[0] > IDLE_TIMEOUT:
            os._exit(0)
```

```python
def comsol_save(path="", backup=True):
    def job():
        model = _need_model()
        target = _resolve(path) if path else Path(str(model.file()))
        target.parent.mkdir(parents=True, exist_ok=True)
        backup_path = None
        if backup and target.exists():
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup_path = target.with_name(f"{target.stem}.bak-{stamp}{target.suffix}")
            target.replace(backup_path)      # ← 先把原文件移走
        model.java.save(str(target))         # ← 可能因 Desktop 锁定而失败
        ...
```

```python
def comsol_stop(stop_server=True):
    CLIENT.disconnect(); CLIENT = None; MODEL = None
    _set(connected=False, ..., stopped=True)
# 之后任何连接尝试都报：JVM 无法重启，请重启 MCP 进程
```

## 同类项目调研（wjc9011/COMSOL_Multiphysics_MCP，约 960 stars，Neurocomputing 2026）

- FastMCP，按 session/model/geometry/physics/mesh/study/results/audit 拆成 100+ 个细粒度工具；内置 8 MB 物理场 schema 静态目录、PDF 知识库、MCP resources。
- 会话单例；`disconnect()` 只清 client，不支持同进程重连。
- 异步求解用**独立线程直接调 `model.solve()`**，违反 COMSOL 单线程约束；进度是硬编码阶段（0.1 几何、0.2 网格、0.3 求解），不是真实进度；取消只是置标志。
- 他们的注释：stdio 模式下 JPype `startJVM` 与 stdin 读取线程在 Windows + COMSOL 6.3 会死锁，所以必须在 `mcp.run()` 之前启动 JVM。
- 版本化保存到 `comsol_models/<name>/<name>_<timestamp>.mph` + `_latest.mph`。
- 结论：它的功能广度值得借鉴（resources、版本化、审计），但并发/线程模型不如本项目严谨，不照搬。

## 已识别的问题（待评审）

| ID | 严重度假设 | 问题 |
|---|---|---|
| A | P0 | 同步长任务（如 `comsol_solve` 非 background、`comsol_open` 大模型）期间 `busy` 未置位；空闲 watchdog 可能在 30 分钟后 `os._exit`，直接杀死求解中的进程。 |
| B | P0 | `comsol_save` 先把原文件 `replace` 成备份，再保存；保存失败（Desktop 锁定模型文件、磁盘满、权限）时原路径已不存在，用户可能只剩一个备份。 |
| C | P1 | `Worker.call` 超时后任务仍在 worker 执行；后续调用排队，客户端可能连续超时，状态里看不到“有任务在跑”。 |
| D | P1 | `MODEL` 是 Python 对象缓存。Desktop 关闭/重载模型后，`MODEL` 变陈旧，后续工具可能报难懂的 Java 异常。 |
| E | P1 | 连接失效（server 崩溃、Desktop 停 server）后 `CLIENT` 仍非空，所有工具持续报底层连接错误，没有统一“已断线，请 comsol_start”的恢复路径。 |
| F | P1 | `background=True` 求解只有 busy/时间，没有 job id、结束时间、结果摘要、失败日志；轮询信息不足。 |
| G | P2 | `comsol_stop` 后同进程永远不能重连（JVM 限制）。是否值得把 COMSOL client 放进可重启子进程，做进程级隔离？代价是架构复杂度、与 Desktop 共享 server 的方式变化。 |
| H | P2 | 求解期间任何修改类工具都会排队到 worker，调用方可能挂几分钟。是否应在 busy 时快速拒绝非只读工具？ |
| I | P2 | 无 MCP resources；模型树/参数只能通过 `comsol_inspect` 工具文本获取。 |
| J | P2 | 没有故障注入测试：重复 start、stop 后调用、保存锁冲突、worker 超时、模型失效、并发 status。 |

## 拟改动（第一轮，求评审取舍）

1. Worker 增加 `inflight`（当前任务名、开始时间）与 `pending` 计数；`call` 进入/退出时更新；watchdog 检查 `inflight`，不只 `busy`。
2. `comsol_save` 改为：先 `shutil.copy2` 备份（不移走原文件）→ 保存 → 失败时保留原文件和备份，返回 `{error, locked: true, backup, hint}`。
3. 工具入口统一 `_require_live_model()`：校验 `MODEL` 仍在 `CLIENT.models()` 中，失效则尝试按名字重绑，仍失败给出可操作错误。
4. `_refresh_state` 捕获连接错误时标记 `connected=False` 并记录 `disconnected_reason`；`comsol_status` 明确提示重新 `comsol_start`（若 JVM 已死则提示重启 MCP）。
5. `comsol_status` 增加 worker 队列/当前任务/后台 job 的开始时间、耗时、结果摘要。
6. busy 时修改类工具快速返回 `{error:"求解中", retry_after_s}`，只读工具（status/inspect/eval 未求解时）尽量放行；是否合理请评审。
7. 新增 `stability_test.py`：故障注入 + 并发 status + 保存锁冲突（用两个模型打开同一文件模拟）。
8. P2 再做 resources；P3 再评估子进程隔离。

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

额外请回答三个问题（放在 FINAL_RATIONALE 后）：

1. 子进程隔离（G）是否值得为“stop 后可重连”付出架构代价？给出判断标准和最小可行方案。
2. 同步工具超时后任务继续执行，应该怎样向上层表达，才不会被误判为失败并重复提交？
3. 除上表外，还有哪些高概率故障模式（Windows/COMSOL/JPype/MCP 生命周期）被遗漏？
