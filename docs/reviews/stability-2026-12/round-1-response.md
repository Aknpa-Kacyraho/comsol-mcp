独立架构评审：COMSOL MCP 稳定性改造
纯文本
DECISION: CHANGES_REQUESTED

总体判断：改造方向正确，问题识别基本准确，但第一轮方案还不能直接进入实现冻结。

我认为当前最重要的不是增加工具数量、引入 resources 或重构单文件，而是建立三个可靠性基础：

任务生命周期可追踪：任何进入 Worker 的任务，都必须能够判断其排队、执行、完成、失败或超时状态。

文件操作具备失败安全性：任何保存失败都不能破坏已有模型文件。

JVM / Client / Model 生命周期明确：断线、模型失效、停止和重连必须有可区分的状态与恢复契约。

第一轮拟改动中的 1、2、4、5、7 应优先实施，但第 3、6 项存在需要修正的设计假设。

尤其需要强调：

inflight 不能只服务 watchdog，还必须成为 Worker 的任务状态事实来源。

shutil.copy2 解决了原文件被提前移走的问题，但不自动保证备份一致性。

MODEL 是否存在于 CLIENT.models()，不能单独证明 Java 模型对象仍然有效。

busy 不是 Worker 是否正在执行任务的充分判断条件。

connected=False 也不等于 JVM 可以重新初始化。

以下评审严格区分已提供证据、架构推断和待验证事项，不把方案描述当成测试通过。

FINDINGS
F-001：Watchdog 对 Worker 执行状态感知不完整
P0

ID: A

SEVERITY: P0

FILE: comsol_mcp/server.py

LOCATION: Worker.call()、WORKER.submit()、_idle_watchdog()

DESCRIPTION:

现有 watchdog 只检查 STATE["busy"]。

但 busy 目前主要由后台求解流程维护，同步长任务没有统一置位。

因此以下情况都可能发生：

comsol_open 正在加载大型模型。

同步 comsol_solve 正在求解。

comsol_save 正在执行耗时保存。

其他耗时 Java API 正在 Worker 中运行。

这些任务期间，watchdog 可能错误判断 MCP 空闲，执行 os._exit(0)。

拟增加 inflight 是正确方向，但还不够。

REQUIRED_CHANGE:

将 Worker 状态作为 watchdog 的唯一任务活动判断依据：

纯文本
WorkerState:
    inflight:
        task_id
        task_name
        started_at

    pending:
        count

    last_completed_at
    last_activity_at

watchdog 退出条件至少应该是：

纯文本
pending == 0
AND inflight == None
AND no_active_background_job
AND idle_timeout_exceeded

还应考虑以下情况：

任务提交后，Worker 尚未开始执行。

Worker 正在执行任务，但调用方已经超时。

Worker 执行异常退出。

Worker 线程意外终止。

额外建议：

不要让 watchdog 直接承担业务生命周期管理。

建议改为：

纯文本
ACTIVE
  ↓ idle timeout
SHUTDOWN_REQUESTED
  ↓
确认无任务
  ↓
优雅关闭资源
  ↓
退出进程

os._exit(0) 应作为最后兜底，而不是正常关闭路径。

F-002：保存备份策略仍缺乏事务安全性
P0

ID: B

SEVERITY: P0

FILE: comsol_mcp/server.py

LOCATION: comsol_save()

DESCRIPTION:

现有实现先移动原文件，再保存新文件，属于危险的非原子替换流程。

拟改为：

Python
运行
shutil.copy2(source, backup)
model.java.save(target)

比现有实现安全，但仍然存在几个问题：

copy2 期间源文件可能被 Desktop 或其他程序修改。

备份操作本身可能因为权限、磁盘空间不足而失败。

保存操作可能只完成部分写入。

Desktop 锁定不一定表现为可识别的统一锁异常。

文件存在不代表文件内容完整。

备份成功不代表备份对应的是当前内存模型的最新状态。

特别是第 6 点：备份原磁盘文件和备份当前内存模型，是两个不同概念。

REQUIRED_CHANGE:

建议明确区分三种操作：

操作

	

目的

	

安全要求




原文件备份

	

保留磁盘旧版本

	

不修改原文件




模型保存

	

将当前内存模型写入目标

	

失败不得主动删除旧文件




保存后验证

	

检查新文件是否可用

	

验证失败不得宣称保存成功

推荐策略：

纯文本
检查目标文件
    ↓
生成唯一备份名
    ↓
复制原文件
    ↓
验证备份大小及必要元数据
    ↓
执行 COMSOL 保存
    ↓
检查保存结果
    ↓
记录保存审计信息

这里有一个重要限制：

如果 COMSOL Java API 只能直接保存到指定目标，而不能可靠地先保存临时文件再原子替换，那么不能声称整个保存过程具备原子性。

需要区分：

备份安全性。

保存过程安全性。

最终文件完整性。

三者不能混为一谈。

另外，不建议把所有保存异常都转换成：

Python
运行
{"error": "...", "locked": True}

因为磁盘满、权限不足、路径非法、Java 异常和文件锁冲突并不是同一种故障。

应该返回明确的 error_code，只有证据足够时才设置 locked=true。

F-003：_require_live_model() 的存活判断依据不足
P1

ID: D

SEVERITY: P1

FILE: comsol_mcp/server.py

LOCATION: MODEL 缓存、_need_model()、拟新增 _require_live_model()

DESCRIPTION:

检查：

Python
运行
MODEL in CLIENT.models()

可以作为模型注册状态的检查，但不一定能证明 Python 侧缓存的 Java 对象仍然有效。

可能出现：

Desktop 已经关闭原模型。

Desktop 已经重新加载同名模型。

Java 侧对象已经失效。

Python 仍然保留旧 Java proxy。

Client 返回的模型列表与本地缓存不同步。

因此，按名字重新绑定有价值，但必须考虑同名模型和对象身份问题。

REQUIRED_CHANGE:

建议模型状态采用：

纯文本
ModelHandle:
    model_name
    model_reference
    client_generation
    last_validated_at

其中 client_generation 在 Client 重建时递增。

重绑定必须满足：

Client 当前有效。

模型列表中存在目标模型。

目标模型身份没有歧义。

重绑定后执行轻量、非破坏性的 API 检查。

如果同名模型存在多个候选，不能静默选择第一个。

应返回：

纯文本
MODEL_STALE
MODEL_NOT_FOUND
MODEL_AMBIGUOUS
CLIENT_DISCONNECTED

此外，不能把所有 Java 异常都解释为模型失效。

F-004：连接失效后的恢复状态机不完整
P1

ID: E

SEVERITY: P1

FILE: comsol_mcp/server.py

LOCATION: _refresh_state()、CLIENT、comsol_start()

DESCRIPTION:

拟增加：

Python
运行
connected = False
disconnected_reason = ...

是正确的。

但方案仍然没有完整区分：

Client 对象存在，但远端 Server 不可达。

Desktop 已经关闭 Server。

COMSOL Server 仍然运行，但当前 Client 连接失效。

JVM 已经进入不可恢复状态。

JVM 正常，但 Client 对象需要重新创建。

COMSOL Java API 返回业务错误，而不是连接错误。

这些情况不能使用同一套恢复策略。

REQUIRED_CHANGE:

建议至少建立以下状态：

纯文本
JVM_NOT_STARTED
JVM_READY
CLIENT_DISCONNECTED
CLIENT_CONNECTED
MODEL_READY
MODEL_STALE
SHUTTING_DOWN
FATAL

其中：

CLIENT_DISCONNECTED：允许尝试重建 Client。

MODEL_STALE：允许重新绑定模型。

FATAL：不再尝试自动恢复。

SHUTTING_DOWN：拒绝新的业务请求。

需要注意：这些状态不一定互斥。例如 JVM_READY 和 MODEL_STALE 可以同时成立。实现时更适合拆成 JVM、Client、Model 三个独立状态维度，而不是简单堆叠一个枚举。

F-005：Worker 超时后缺少任务身份和结果查询能力
P1

ID: C

SEVERITY: P1

FILE: comsol_mcp/server.py

LOCATION: Worker.call()

DESCRIPTION:

现有实现：

Python
运行
if not done.wait(timeout):
    raise TimeoutError(...)

只表示调用方停止等待，不代表 Worker 停止执行。

这一点是整个架构中非常重要的契约问题。

当前可能发生：

纯文本
客户端提交任务 A
    ↓
Worker 执行 A
    ↓
调用方超时
    ↓
客户端认为 A 失败
    ↓
再次提交 A
    ↓
Worker 实际执行 A + A'

如果 A 是保存、修改参数、删除对象或求解，这就可能导致重复操作。

拟增加 inflight 只能改善观测，不能解决调用方无法确认结果的问题。

REQUIRED_CHANGE:

为所有可能长时间运行的 Worker 任务引入统一任务记录：

纯文本
Task:
    task_id
    operation
    status
    submitted_at
    started_at
    finished_at
    result
    error

任务状态至少包含：

纯文本
QUEUED
RUNNING
SUCCEEDED
FAILED
TIMED_OUT

但需要特别注意：

TIMED_OUT 不应直接代表任务执行失败。

建议拆成两个维度：

纯文本
execution_status:
    QUEUED
    RUNNING
    SUCCEEDED
    FAILED

wait_status:
    WAITING
    DEADLINE_EXCEEDED

这样，调用方等待超时后，底层任务仍然可以是 RUNNING。

F-006：后台 Job 和 Worker 任务状态没有统一
P1

ID: F

SEVERITY: P1

FILE: comsol_mcp/server.py

LOCATION: comsol_solve(background=True)、comsol_status

DESCRIPTION:

目前后台求解状态主要依赖：

纯文本
busy
开始时间

不足以支持可靠的长期任务管理。

拟增加结果摘要是正确的，但需要防止把 Worker 任务与业务 Job 混成一个对象。

建议分两层：

纯文本
Worker Task
    └── 执行一次 Java API 调用

Solve Job
    ├── job_id
    ├── model
    ├── submitted_at
    ├── started_at
    ├── finished_at
    ├── status
    ├── result_summary
    └── error

例如，一个求解 Job 可以包含多个 Worker Task，但仍然只有一个业务 Job ID。

REQUIRED_CHANGE:

至少支持：

job_id

当前状态

开始时间

完成时间

最后更新时间

失败信息

求解结果是否可用

另外，必须考虑 MCP 客户端断开后 Job 仍然运行的情况。

任务状态不应只存在于某个工具调用的局部变量里。

F-007：busy 时快速拒绝修改操作的策略不够精确
P2

ID: H

SEVERITY: P2

FILE: comsol_mcp/server.py

LOCATION: 工具入口、Worker 调度层

DESCRIPTION:

方向合理，但不建议简单按照工具名称判断：

纯文本
busy = true
    ↓
拒绝修改类工具

因为：

某些只读工具也可能访问正在求解的 Java 对象。

某些看似只读的 API 可能触发 COMSOL 内部计算。

eval 的行为可能高度依赖传入表达式。

Worker 本身已经串行，拒绝策略与线程安全是两个不同问题。

REQUIRED_CHANGE:

采用工具能力分类，而不是只读/修改二分法：

类别

	

求解期间策略




纯缓存查询

	

放行




Java 只读查询

	

默认拒绝或经过验证后放行




模型修改

	

快速拒绝




文件操作

	

默认拒绝，明确允许的查询除外




求解控制

	

根据 COMSOL API 能力单独设计




任意 eval

	

默认拒绝

特别是 comsol_inspect：如果它实际访问正在变化的模型树，不应直接认定安全。

拒绝信息应包含：

纯文本
error_code: MODEL_BUSY
active_job_id: ...
retry_after_s: ...

retry_after_s 应是估算值或建议值，而不是伪装成准确预测的完成时间。

F-008：保存锁冲突测试设计不能证明真实锁行为
P2

ID: J

SEVERITY: P2

FILE: stability_test.py

LOCATION: 保存锁冲突测试

DESCRIPTION:

拟采用两个模型打开同一文件模拟 Desktop 锁定。

这个测试存在一个证据问题：

两个模型打开同一个文件，不一定等价于 Desktop 对目标文件施加了操作系统级文件锁。

COMSOL 可能在加载后将模型内容保存在内存中，后续保存行为与文件打开行为不同。

因此，测试失败不能直接证明 COMSOL 锁机制存在问题；测试成功也不能证明所有 Desktop 锁冲突均已覆盖。

REQUIRED_CHANGE:

将测试分为三个层次：

文件系统层：模拟目标文件不可写、目录无权限、磁盘空间不足等情况。

COMSOL 层：通过真实 Desktop 与 MCP 同时操作同一个模型文件，验证实际保存行为。

异常恢复层：保存失败后，检查原文件、备份文件和 MCP 状态。

需要记录：

原文件是否仍然存在。

原文件大小和哈希是否改变。

备份是否完整。

保存异常的原始 Java 异常信息。

下一次保存是否可以成功。

不要只检查 MCP 是否返回了 locked=true。

F-009：Worker 队列缺少背压与任务提交保护
P1

ID: 新增

SEVERITY: P1

FILE: comsol_mcp/server.py

LOCATION: Worker.call()、WORKER.submit()、_queue

DESCRIPTION:

现有代码使用：

Python
运行
self._queue.put(...)

没有提供队列容量、提交限流或过载处理的证据。

在 COMSOL 长时间求解期间，如果 MCP 客户端持续发起工具调用，可能产生大量排队任务。

即使所有调用最终都会串行执行，也不代表系统能够承受无限制的排队。

尤其是调用方超时后，原任务依然存在于队列或执行中，后续重复提交会进一步增加压力。

REQUIRED_CHANGE:

增加：

最大待执行任务数。

队列满时快速返回 WORKER_OVERLOADED。

每个任务的提交时间。

队列等待时间。

任务提交者或请求关联 ID。

对重复提交的防护机制。

不要简单地丢弃队列中的任务。

已接收任务必须有明确的生命周期。

另外，队列容量应可配置，初期不必追求复杂调度。

F-010：Worker 线程异常死亡与永久阻塞没有恢复策略
P1

ID: 新增

SEVERITY: P1

FILE: comsol_mcp/server.py

LOCATION: Worker 线程主循环

DESCRIPTION:

当前提供的代码只展示了任务等待和结果传递，没有提供 Worker 主循环、线程退出检测或异常恢复机制。

需要考虑两种完全不同的故障：

情况一：Worker 线程异常退出。

后续调用可能一直进入队列，却永远没有线程处理。

情况二：Worker 线程被 COMSOL Java API 永久阻塞。

此时线程仍然存活，但所有后续任务都无法执行。

这两种情况不能通过简单的 inflight 检查解决。

尤其不能在原 Worker 仍然执行 Java API 时，直接启动第二个 Worker 线程接管同一个 JVM。

这会破坏 COMSOL Java API 单线程约束。

REQUIRED_CHANGE:

增加：

纯文本
worker_alive
worker_state
last_heartbeat
current_task_id
last_worker_error

对 Worker 故障进行区分：

线程正常。

线程异常退出。

任务执行超时。

JVM 调用疑似永久阻塞。

线程死亡后，允许标记 FATAL，但不能假装通过重新创建线程就恢复了 COMSOL。

如果 Java 调用不可恢复，必须明确要求重启 MCP 进程。

F-011：comsol_stop() 的资源关闭顺序和状态清理不明确
P2

ID: 新增

SEVERITY: P2

FILE: comsol_mcp/server.py

LOCATION: comsol_stop()

DESCRIPTION:

当前：

Python
运行
CLIENT.disconnect()
CLIENT = None
MODEL = None

没有提供以下情况的处理证据：

Worker 中仍有任务。

队列中仍有等待任务。

后台求解正在执行。

Client.disconnect() 本身失败。

Desktop 仍然连接着同一个 COMSOL Server。

特别需要避免一种错误：

停止 MCP Client，不应默认意味着可以停止 COMSOL Server。

默认 Server 连接可能还被 Desktop 或其他客户端使用。

REQUIRED_CHANGE:

明确区分：

纯文本
disconnect_client
stop_owned_server
shutdown_mcp

三种操作。

只有 MCP 明确拥有并负责生命周期的 Server，才允许由它主动停止。

comsol_stop() 应明确规定：

是否允许有任务时停止。

是否拒绝新的任务。

是否等待当前任务结束。

断开 Client 失败如何记录。

是否保留未完成 Job 的状态。

如果 JVM 无法重启，状态应明确说明这是进程级限制，而不是笼统返回连接失败。

F-012：状态缓存与并发访问的一致性没有得到证明
P2

ID: 新增

SEVERITY: P2

FILE: comsol_mcp/server.py

LOCATION: STATE、_snapshot()、_set()、comsol_status

DESCRIPTION:

现有架构使用共享状态缓存，comsol_status 不访问 JVM，这是合理的设计。

但新增多个字段后，需要防止：

busy=False，但 Worker 实际仍在运行。

pending=0，但新任务刚刚提交。

connected=True，但 Client 已经断开。

Job 已完成，但结果摘要尚未写入。

状态字段来自不同时间点，拼接出不可能同时成立的状态。

REQUIRED_CHANGE:

使用统一锁保护状态快照更新。

建议：

纯文本
Worker 内部状态
    ↓
原子生成状态快照
    ↓
写入共享缓存
    ↓
comsol_status 只读取缓存

不要让 comsol_status 为了获取更准确的状态，反过来调用 Java API。

建议为快照增加：

纯文本
updated_at
state_version

方便识别状态是否过期。

TEST_ASSESSMENT

已通过的测试:

当前材料没有提供可核验的测试报告、CI 结果或测试日志。

因此，不能认定任何稳定性测试已经通过。

可以确认的只有架构设计事实：同步 MCP 工具通过 anyio.to_thread.run_sync 执行，COMSOL Java API 调用集中进入 Worker，comsol_status 使用共享缓存。

这些是提供的架构描述，不是本次评审独立验证的运行结果。

未通过的测试:

没有提供失败测试报告。

因此应写为：没有已证实未通过的测试，而不是所有测试均通过。

未执行的测试:

以下均没有提供执行证据：

| 测试 | 目的 | 优先级 |
|---|---|---|
| 同步长任务期间 watchdog | 验证不会误退出 | P0 |
| 后台求解期间 watchdog | 验证后台任务不会被杀死 | P0 |
| 保存锁冲突 | 验证原文件和备份安全 | P0 |
| 磁盘空间不足 | 验证保存失败恢复 | P1 |
| Worker.call 超时 | 验证任务仍在执行时状态准确 | P1 |
| 超时后重复提交 | 验证幂等性和重复执行风险 | P1 |
| Worker 线程异常退出 | 验证不会无限等待 | P1 |
| Client 断线 | 验证断线状态和恢复路径 | P1 |
| Desktop 关闭模型 | 验证模型失效检测 | P1 |
| Desktop 重载同名模型 | 验证模型重新绑定 | P1 |
| 多客户端同时调用 | 验证串行执行和状态一致性 | P1 |
| 重复 start / stop | 验证生命周期边界 | P1 |
| MCP 客户端断开 | 验证后台任务生命周期 | P2 |
| Worker 队列过载 | 验证背压 | P2 |
| 优雅关闭 | 验证退出前任务处理 | P2 |

证据不足的项目:

COMSOL 6.4 的 Java API 是否允许在当前场景下安全重新绑定 Desktop 重载后的模型。

MPh 的 Client.disconnect() 是否能够在所有连接状态下可靠清理资源。

COMSOL Desktop 与 MCP 对同一文件进行保存时的具体锁定机制。

JPype 在 JVM 初始化、异常连接和重复连接过程中的实际行为。

MCP 2.x 对客户端取消、请求超时与工具执行线程之间的具体生命周期保证。

eval 是否会访问或修改正在求解的模型。

COMSOL 保存 API 是否支持临时文件保存，以及是否存在可靠的原子提交机制。

当前 Worker 是否已经具有线程异常捕获、任务结果传递和关闭机制。未提供完整代码，无法判断。

测试评审结论：当前没有证据支持将稳定性改造标记为已验证。

建议把 stability_test.py 作为第一轮改造的验收门禁，而不是普通辅助测试脚本。

ARCHITECTURE_ASSESSMENT
- 契约一致性
总体方向正确

当前架构最有价值的设计是：

纯文本
MCP Tool
    ↓
anyio.to_thread.run_sync
    ↓
Worker.call / Worker.submit
    ↓
单一 COMSOL Worker
    ↓
COMSOL Java API

这个结构应该保留。

尤其不建议为了让后台求解看起来更异步，就让第二条线程直接调用 model.solve()。

MCP 工具的异步体验和 COMSOL Java API 的线程安全，是两个不同层次的问题。

需要进一步明确五项契约：

契约

	

必须明确的行为




提交契约

	

任务何时算被系统接受




等待契约

	

调用方超时是否影响任务




执行契约

	

Java API 始终由哪个线程执行




结果契约

	

超时后如何查询最终结果




关闭契约

	

关闭时如何处理已接受任务

当前方案主要改善了状态观测，但尚未完全建立这五项契约。

- 生命周期正确性
需要修改

我建议将生命周期拆成四层，而不是继续由 CLIENT、MODEL、busy 几个全局变量共同承担。

建议的四层生命周期

L1：MCP Process

进程启动、空闲、关闭、致命错误。

L2：JVM Runtime

JVM 未启动、运行中、不可恢复。

L3：COMSOL Client / Model

Client 连接、断线、Model 有效、Model 失效。

L4：Task / Job

排队、执行、成功、失败、等待超时。

这样可以避免几个常见误判：

Model 失效不等于 Client 断线。

Client 断线不等于 JVM 死亡。

JVM 仍然运行不代表 COMSOL Server 可访问。

MCP 工具等待超时不代表 Job 失败。

- 兼容性

建议保留现有外部接口，内部逐步增强。

特别是：

保留现有 24 个聚合工具的名称和参数。

新增状态字段，不轻易删除现有 comsol_status 字段。

comsol_save 的旧调用方式应继续有效。

comsol_solve(background=True) 应保留，但增加可查询的 Job ID。

comsol_stop() 的语义需要明确，避免改变用户对 Server 所有权的理解。

对于保存返回结构，建议使用明确的结构化结果，而不是把异常伪装成成功响应。

例如：

JSON
{
  "ok": false,
  "error_code": "SAVE_PERMISSION_DENIED",
  "message": "Target file cannot be written",
  "backup_path": "...",
  "original_preserved": true
}

这里仅为接口设计示例，不代表已经验证了相应错误分类。

- 回归风险

改动

	

风险

	

评审意见




Worker inflight/pending

	

中

	

必须保证状态更新原子性




安全备份

	

中

	

需要处理备份失败和部分写入




Model 重绑定

	

高

	

可能错误绑定同名模型




连接状态机

	

高

	

可能改变原有 start/stop 行为




Job 状态记录

	

中

	

需要区分 Task 和 Job




busy 快速拒绝

	

中

	

必须按工具能力分类




故障注入测试

	

低

	

应优先实施




MCP resources

	

低至中

	

不应影响现有工具契约




子进程隔离

	

高

	

应单独立项

建议的实施优先级

我不建议完全按照拟改动的 1→8 顺序机械实施。

应该先建立 Worker 任务生命周期，再改 watchdog 和保存流程。

P0：必须先解决

阻断发布

Worker 统一任务状态。

Watchdog 基于真实任务活动判断。

保存流程失败安全改造。

同步长任务、后台求解期间的 watchdog 测试。

保存失败后原文件完整性测试。

P1：稳定性基础

紧随其后

Task ID 与超时后结果查询。

Solve Job 独立状态记录。

Worker 队列背压。

Client / Model 生命周期状态机。

模型失效检测及重绑定。

Worker 异常死亡检测。

P2：使用体验和可维护性

后续

busy 时按能力分类拒绝。

MCP resources。

审计记录。

更完整的诊断信息。

P3：架构演进

独立立项

COMSOL 子进程隔离。

MCP 与 COMSOL Runtime 解耦。

进程级恢复和监督机制。

我特别建议不要在第一轮同时做单文件拆分、工具重构和子进程隔离。

这三件事叠加会显著扩大回归范围，而且不利于判断故障究竟来自哪一项改造。

FINAL_RATIONALE

最终判断：CHANGES_REQUESTED，而不是 REJECT。

现有架构的核心方向没有问题：COMSOL Java API 单线程串行调用、MCP 同步工具放入线程池、状态查询使用缓存，这些都值得保留。

真正的问题是任务生命周期与资源生命周期尚未形成完整契约。

我认为第一轮最值得投入的不是新增功能，而是解决以下三个根本问题：

第一，任务不能因为调用方不再等待就失去身份。

每个任务都应有稳定 ID，超时后仍可查询，不能让调用方把等待超时误判为执行失败。

第二，任何失败都不能让原有工作变得更危险。

保存失败不能丢失原文件，断线不能让用户无法判断当前模型状态，MCP 关闭不能随意杀死正在求解的 JVM。

第三，系统必须能区分自己究竟坏在哪里。

MCP、Worker、JVM、Client、Model、Job 应当各自有明确状态。

在这三个问题得到解决并通过故障注入测试之前，不建议将 v0.4.4 标记为稳定性改造完成。

额外问题
1. 子进程隔离（G）：是否值得为 stop 后可重连付出架构代价？

我的判断：值得作为长期架构方向，但不值得仅仅为了 comsol_stop() 后可重连而立即实施。

需要区分两个价值：

重新创建 COMSOL Client：解决连接生命周期问题。

重新创建 JVM：解决 JVM 不可恢复问题。

如果只是 Client 断开，而 JVM 仍然正常，未必需要子进程隔离。

如果 JVM 已经进入不可恢复状态，进程级隔离才真正体现价值。

我建议使用以下判断标准：

判断条件

	

是否支持子进程隔离