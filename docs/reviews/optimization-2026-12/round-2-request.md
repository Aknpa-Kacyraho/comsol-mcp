# 第二轮评审：v0.4.5 A/F/E 验收

你是独立架构评审者。请只基于下面的证据评审，不要执行代码，不要假设未提供的测试已经通过。用中文回答。

## 范围（按你上一轮的建议）

- A：日志轮转 + 诊断信息；
- F：`examples/plate_with_holes.py`，走 MCP 工具层完整流程；
- E：GitHub Actions 静态检查（ruff + py_compile，不跑 COMSOL）。

没有做 resources / 版本化保存 / 绘图增强 / 材料库 / 原子保存 / 子进程隔离。

候选：`D:\Works\Codex\comsol-bridge`，版本 0.4.5（未提交）。

## 实现

### A 日志

```python
LOG_FILE = LOG_DIR / "comsol-mcp.log"
LOG_MAX_BYTES = max(1024, int(os.environ.get("COMSOL_MCP_LOG_MAX_BYTES", str(5 * 1024 * 1024))))
LOG_BACKUPS = max(1, int(os.environ.get("COMSOL_MCP_LOG_BACKUPS", "3")))

def _install_log_handler() -> RotatingFileHandler:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    target = os.path.normcase(os.path.abspath(str(LOG_FILE)))
    for handler in root.handlers:
        if isinstance(handler, RotatingFileHandler) and _log_target(handler) == target:
            return handler
    handler = RotatingFileHandler(LOG_FILE, maxBytes=LOG_MAX_BYTES,
                                  backupCount=LOG_BACKUPS, encoding="utf-8")
    handler.setFormatter(_LOG_FORMAT)
    root.addHandler(handler)
    return handler
```

记录事件：启动、Worker 任务失败、调用超时（任务仍在跑）、队列满、保存失败（error_code/target/截断异常）、模型重绑/歧义/stale、stop。不记录模型内容、参数值、完整异常上下文。

日志只挂在 `comsol-mcp` logger 上（`propagate=False`），不把 mph/MCP SDK 的第三方日志写进同一文件。`RotatingFileHandler` 构造失败时回退 `NullHandler`；日志/输出目录创建失败也不阻塞 server 启动（工具会返回具体写入错误）。

### F 示例

`examples/plate_with_holes.py`：

- 只用 `comsol_mcp.server` 的工具函数，不直接调 MPh/Java；
- `comsol_start(port=0, cores=2)` 独立随机端口，不碰 2036；
- 几何（矩形 + 双孔）、铜材料、HeatTransfer、Box 命名选择、`comsol_study`、网格；
- `comsol_solve(background=True)` → 打印 `job_id`/`task_id` → `comsol_status` 轮询，300s 超时；
- `comsol_eval`、`comsol_plot`、`comsol_save`（检查 `ok`，打印 `original_integrity_verified` 语义）；
- 失败抛异常并以非零码退出；`finally` 中 best-effort `comsol_stop`。

实际运行结果（COMSOL 6.4 / Windows 11）：

```text
port 49663, model plate_with_holes
domains 1, boundaries 12
mesh 1018 elements, minQ 0.73, meanQ 0.9289
job_id solve-20261201-133339, task_id t0016
busy true -> false, job_status completed
T range 20.00 .. 100.00 degC
saved out/plate_with_holes.mph 2193529 bytes
```

### E CI

`.github/workflows/lint.yml`：

```yaml
name: lint
on:
  push:
    branches: [main]
  pull_request:
jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: python -m pip install "ruff==0.17.6"
      - run: ruff check comsol_mcp tests examples
      - run: python -m py_compile comsol_mcp/server.py examples/plate_with_holes.py
```

## 测试证据

- `stability_test.py`：最新代码 `all checks passed`，43.5s。新增：
  - `log failure falls back`（`LOG_FILE` 指向不可写路径时返回 `NullHandler`）
  - `rotating log handler installed`
  - `log rotation config maxBytes=1024 backups=2`
  - `log rotation produced backup ['comsol-mcp.log', 'comsol-mcp.log.1', 'comsol-mcp.log.2']`
  - 原有 Worker 超时、队列背压、后台求解、busy、保存、MODEL_STALE 用例全过。
- `smoke_test.py`：`all checks passed`，38.9s（日志 handler 改动后）。
- 全量 7 个套件：**7/7 exit=0**
  - smoke 47.2s
  - modeling 44.1s
  - full 48.6s
  - edge 33.5s
  - mesh 36.4s
  - boolean 34.9s
  - stability 48.4s（该轮加载的是旧测试；随后用最新 logger/fallback 代码单独重跑 stability，43.5s，全过）
- `examples/plate_with_holes.py`：最新代码实际运行成功，`job_status=completed`，`saved 2193456 bytes`，T 20–100°C。
- `ruff check comsol_mcp tests examples`：All checks passed
- `py_compile`：ok

## 未验证 / 风险

1. CI workflow 只在本地检查了 YAML 结构，**没有在 GitHub Actions 上实际跑过**（提交后才会首次触发）。
2. 日志轮转只在测试里用 1 KB 上限验证；没有在 5 MB 生产默认值下触发过轮转。
3. `root.setLevel(INFO)` 会让 MCP SDK/第三方库的 INFO 日志也写入文件；可能比之前更吵，但 stdout 不变。
4. 示例使用 `comsol_start(port=0)` standalone；不覆盖 client-server/Desktop 场景。
5. 本轮没有改 Worker/任务状态/保存语义，风险集中在日志初始化和示例。

## 请输出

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

FINAL_RATIONALE:
```

最后回答：**按当前证据，v0.4.5 可以提交并发布吗？** 如果不可以，只列 P0/P1，不要扩大范围。
