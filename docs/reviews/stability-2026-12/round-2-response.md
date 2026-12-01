DECISION: CHANGES_REQUESTED

FINDINGS

- ID: STAB-001
SEVERITY: P1
FILE: comsol_mcp/server.py
LOCATION: comsol_save 保存核心，model.java.save(str(target))
DESCRIPTION:

当前保存实现仍然存在一个实质性的原文件损坏风险。

shutil.copy2() 只负责创建备份，并没有让目标文件具备事务性保护。后续 model.java.save(target) 仍然直接写入原目标。

如果 COMSOL 在写入过程中发生异常，可能出现：

原文件被截断。

原文件只写入部分内容。

目标文件仍然存在且 size>0，但已经不是有效模型文件。

尤其需要注意：

original_preserved=target.exists() 只能证明文件存在，不能证明原始内容没有改变。

EVIDENCE:

提供的代码明确显示保存直接写入目标文件，失败时没有恢复备份的逻辑。

同时，当前验证只检查文件存在和 size>0。

REQUIRED_CHANGE:

这项不要求本轮实现完整的原子保存，但必须做到：

保存前记录原文件是否存在。

如果原文件存在且启用备份，备份成功后记录备份文件大小。

保存失败时，不得把 target.exists() 当成原文件完整性的证明。

返回明确的 original_preserved 状态，无法证明时使用 unknown 或 false。

明确区分 backup_created、save_succeeded 和 original_integrity_verified。

确保保存失败时备份不会被自动删除。

如果希望继续宣称失败时原文件受到保护，则必须增加失败恢复机制或采用临时文件保存后再替换的方案。

不要求现在就实现完整事务系统，但必须修正当前不准确的安全承诺。

- ID: STAB-002
SEVERITY: P1
FILE: tests/
LOCATION: 旧测试套件
DESCRIPTION:

本轮只运行了 smoke_test 和 stability_test。

这两项测试通过是积极证据，但不足以证明原有建模功能没有回归。

本轮修改涉及 Worker 调用路径、模型绑定、保存行为、求解状态和全局 busy 拦截。这些改动可能影响原有工具，即使新测试全部通过也不能替代旧测试。

EVIDENCE:

明确记录：

smoke_test：通过。

stability_test：通过。

modeling/full/edge/mesh/boolean：未运行。

REQUIRED_CHANGE:

提交前运行全部旧测试，记录：

测试名称。

PASS/FAIL。

执行时间。

失败原因（如有）。

不要求扩大测试范围，只要求原有测试回归通过。

- ID: STAB-003
SEVERITY: P1
FILE: tests/stability_test.py
LOCATION: 保存失败测试
DESCRIPTION:

当前只读文件测试不能证明 COMSOL Desktop 文件锁冲突时的实际行为。

只读文件和 COMSOL 模型文件锁是两种不同的失败条件。

目前不能确认：

COMSOL 锁定目标文件时具体抛出什么异常。

_save_error_code() 是否能够识别该异常。

是否会出现部分覆盖。

返回的备份信息是否准确。

EVIDENCE:

已明确说明没有执行真实 Desktop 锁冲突测试。

REQUIRED_CHANGE:

在发布前补充一次真实锁冲突验证：

使用 Desktop 打开一个测试模型。

MCP 尝试保存到受锁定的目标文件。

检查返回的 error_code。

检查目标文件是否仍然可用。

检查备份是否存在且完整。

如果无法建立稳定复现环境，可以将锁冲突分类标记为未验证，并避免宣称该错误分类已经得到真实验证。

不需要构造复杂的自动化 Desktop 测试框架。

- ID: STAB-004
SEVERITY: P2
FILE: comsol_mcp/server.py
LOCATION: Worker.call()
DESCRIPTION:

求解期间全局拒绝所有 Worker 调用，虽然保护了 COMSOL 单线程访问约束，但也牺牲了部分诊断能力。

特别是 comsol_inspect、comsol_eval 等工具，其部分用途可能是读取当前模型状态。

目前没有证据证明这些操作在求解期间一定不安全，也没有证据证明它们一定安全。

EVIDENCE:

已提供的实现说明：所有非 Worker 线程的 WORKER.call() 在 busy 时直接返回 ModelBusy。

REQUIRED_CHANGE:

本轮不要求实现读写分级。

但应当明确将当前行为定义为：

COMSOL 求解期间，除状态查询外，所有需要访问 COMSOL Client/Model 的工具均不可用。

同时保证 comsol_status 能提供足够的运行诊断信息。

- ID: STAB-005
SEVERITY: P2
FILE: tests/stability_test.py
LOCATION: Worker 队列背压测试
DESCRIPTION:

队列容量限制尚未经过真实并发压力验证。

当前只证明了配置和异常类存在，不能证明任务数量接近上限时：

不会超过容量。

不会发生任务丢失。

不会出现错误的 pending 统计。

队列满后仍能正常恢复。

EVIDENCE:

已明确说明没有塞满 32 个任务进行测试。

REQUIRED_CHANGE:

建议增加一次小规模队列容量边界测试，验证：

达到容量后拒绝新任务。

任务完成后能够继续接收新任务。

pending/current/recent 状态一致。

不要求本轮进行长时间压力测试。

- ID: STAB-006
SEVERITY: P2
FILE: comsol_mcp/server.py
LOCATION: _refresh_state()
DESCRIPTION:

当前任何 CLIENT.models() 异常都会导致：

connected=False

这可能把临时 Java 异常误判为 Client 断线。

进而影响 _connect_or_start() 后续行为，使本来可以恢复的操作直接返回 CLIENT_DISCONNECTED。

EVIDENCE:

已明确记录该风险，但没有提供异常分类或重试证据。

REQUIRED_CHANGE:

暂时不要求重构连接管理。

至少应当在状态信息中保留原始异常摘要，并明确区分：

Client 明确不可用。

Client 状态检查失败。

模型列表读取失败。

避免把所有异常都解释成已经确认的断线。

TEST_ASSESSMENT
已通过的测试

PASS smoke_test

完整建模流程通过。

几何、材料、物理场、网格、求解正常。

求值、绘图、CSV 导出正常。

模型保存正常。

耗时 44.1 秒。

7/7 PASS。

PASS stability_test

_should_exit 空闲退出判断通过。

Worker 超时与任务继续执行通过。

recent_tasks 记录通过。

结构化错误返回通过。

真实 COMSOL 2D 模型建模通过。

comsol_study 建立 Stationary study 通过。

后台求解生命周期通过。

busy 快速拒绝通过。

保存与备份基本流程通过。

只读文件错误分类通过。

模型失效检测通过。

耗时 45.9 秒。

PASS 静态检查

ruff check comsol_mcp tests

py_compile

均通过。

未通过的测试

没有报告已执行但失败的测试。

注意：这不代表所有测试均通过。

未执行的测试

测试项目

	

状态




modeling

	

未运行




full

	

未运行




edge

	

未运行




mesh

	

未运行




boolean

	

未运行




COMSOL Desktop 真实文件锁冲突

	

未运行




Worker 队列满载并发测试

	

未运行

证据不足的项目

项目

	

当前证据

	

评估




原文件失败保护

	

备份存在

	

不足以证明原文件未被破坏




原子保存

	

无

	

未实现




永久阻塞恢复

	

能检测仍存活的线程

	

无恢复能力




Desktop 锁冲突

	

只读文件测试

	

不等价




Worker 背压

	

配置及异常类

	

缺少边界验证




连接断线判定

	

异常即 disconnected

	

可能过严




旧功能兼容性

	

新 smoke/stability

	

缺少旧测试回归

ARCHITECTURE_ASSESSMENT
契约一致性
整体改善明显

第一轮提出的三个基础契约，本轮基本已经建立。

1. Worker 生命周期

从原来单纯的同步调用，转变成了有任务身份、有执行状态、有超时语义、有历史记录的任务系统。

尤其值得肯定的是：

TaskTimeout 不再意味着任务被取消。

这一点非常重要。Java 调用已经进入执行阶段后，Python 侧停止等待，不代表底层 COMSOL 操作停止。

现在通过 task_id 和 recent_tasks 追踪任务结果，方向正确。

2. 保存安全

备份先于保存，备份失败时拒绝保存，这是合理的保护策略。

但目前还不能将其描述为原文件安全保存机制。

核心原因是备份和原文件写入仍然是两个独立步骤，没有事务性保证。

3. JVM/Client/Model 状态

模型失效重新绑定、同名模型歧义处理、Client 断线显式报告，均比第一轮更加明确。

不过需要注意：

connected=False 目前不完全等于 Client 确认断线。

建议保留这一语义边界。

生命周期正确性
基本通过设计审查

目前的生命周期设计有几个重要优点：

Worker 不会因为调用超时而错误地认为任务已经结束。

Worker 致命退出能够被上层发现。

求解任务有独立的 job_id。

后台任务与 Worker task_id 建立关联。

求解期间不再让普通工具在队列里等待数分钟。

Watchdog 不会主动终止正在运行的任务。

特别是 Watchdog 修改值得肯定。

第一轮的核心问题之一，是进程空闲判断与 COMSOL 实际工作状态不一致。

现在通过：

Python
运行
if _snapshot().get("busy") or WORKER.active():
    LAST_ACTIVITY[0] = now
    return False

把业务状态与执行状态共同纳入退出判断。

这是合理的保守策略。

但还有一个架构边界：

Worker 永久阻塞仍然没有恢复能力。

当前方案只能检测，不能恢复。

考虑到 COMSOL Java Client 的单线程约束，本轮不建议为了恢复能力而强行重启 Worker。这可能破坏 JVM 状态一致性。

现阶段可以接受这一限制。

兼容性
新流程有积极证据

新增的 comsol_study 工具是有价值的。

它让 study 创建和配置不再必须依赖通用 Python 执行入口，工具接口更加明确。

但目前无法确认旧工具的完整兼容性，因为旧测试套件尚未执行。

另外，busy 全局拒绝属于行为兼容性变化：

以前可能允许某些工具排队，现在会立即返回 MODEL_BUSY。

如果调用方依赖求解期间继续读取模型信息，就可能受到影响。

因此建议在工具说明和错误提示中明确这一行为。

回归风险

当前回归风险主要集中在四个方面：

Worker 调用入口变化，可能影响所有既有工具。

全局 busy 拦截，可能改变原有调用行为。

_need_model() 重新绑定，可能影响多模型场景。

comsol_save 保存策略变化，可能影响已有文件操作流程。

其中第 1、2 项尤其需要旧测试验证。

没有必要因为这些风险重新设计整个架构。

额外问题
1. busy 全局拒绝是否会误伤诊断场景？只放行 comsol_status 是否足够？

会误伤，但现阶段只放行 comsol_status 是可以接受的。

这里需要区分三类操作：

操作

	

求解期间是否应该允许

	

原因




comsol_status

	

允许

	

读取 MCP 自身缓存状态




comsol_inspect

	

暂不允许

	

需要访问 COMSOL Model




comsol_eval

	

暂不允许

	

可能访问正在求解的数据




comsol_params

	

暂不允许

	

需要访问模型对象




comsol_mesh

	

禁止

	

修改模型




comsol_study

	

禁止

	

修改模型




comsol_save

	

禁止

	

修改文件




comsol_stop

	

禁止

	

可能破坏正在使用的 JVM/Client

这里有一个容易忽略的问题：

只读操作不等于可以安全并发执行。

COMSOL 的 Java Client 访问存在单线程约束。即使 comsol_inspect 只是读取，也不意味着它可以在后台求解期间从另一个线程安全访问模型。

而且，即使将只读操作重新放入 Worker 队列，它们也只能等求解结束后执行，并不能实现真正的实时诊断。

所以我的建议是：

当前版本继续维持全局 busy 拒绝，只放行 comsol_status。

但必须确保 comsol_status 包含：

当前 job_id。

当前 job_status。

求解开始时间。

已运行时间。

Worker 是否存活。

Worker 当前 task_id。

Worker 当前 operation。

Worker 是否 fatal。

最近任务执行结果。

最近一次求解结果。

如果这些信息齐全，求解期间的运行诊断基本足够。

未来可以考虑增加 Worker 内部的状态快照，但这不是 v0.4.4 的必要工作。

2. 保存失败路径还有没有导致原文件丢失或部分覆盖的具体漏洞？

有，而且这是当前最需要修正的地方。

具体分三种情况。

情况 A：备份成功，COMSOL 保存失败。

假设：

纯文本
model.mph       原文件
model.mph.bak   完整备份

COMSOL 开始直接写入 model.mph。

写入过程中失败。

最终可能变成：

纯文本
model.mph       部分写入文件
model.mph.bak   完整备份

这时：

Python
运行
target.exists() == True

但是原文件已经不再完整。

因此，当前 original_preserved=True 可能给出错误结论。

情况 B：备份成功，保存成功，但文件内容不完整。

当前检查：

Python
运行
if not target.exists() or target.stat().st_size <= 0:

只能排除不存在和零字节文件。

不能排除：

非零长度的损坏文件。

COMSOL 写入不完整的文件。

旧内容残留但无法正常打开的文件。

情况 C：没有启用备份。

如果 backup=False，保存失败时直接写入目标文件，就没有可用于恢复的备份。

这会使当前保护机制完全失去原文件恢复能力。

我的建议是：

对于 v0.4.4，至少做到：

如果目标文件已存在，默认启用备份。

备份失败时禁止覆盖。

保存失败时明确报告原文件完整性未经验证。

不得使用 target.exists() 代表原文件保留成功。

保留完整备份，不自动清理。

如果要进一步保证失败后原文件内容不变，就需要临时文件保存、验证后替换。

不过，这需要先确认 COMSOL 是否允许通过 model.java.save(temp_path) 完成这种工作流，不能直接假设。

3. 距离提交并发布 v0.4.4 还差哪些必须项？

我将必须项控制在最小范围内。

P0：没有发现已被现有证据证明的 P0 问题。

目前没有证据表明基础任务生命周期设计存在必须推倒重来的缺陷。

P1：发布前必须完成

编号

	

必须事项

	

验收条件




P1-01

	

修正保存失败的完整性语义

	

不再将文件存在等同于原文件完整




P1-02

	

明确保存失败后的备份保护

	

备份保留，失败结果准确




P1-03

	

执行全部旧测试

	

modeling/full/edge/mesh/boolean 全部通过




P1-04

	

验证真实 Desktop 锁冲突

	

确认实际错误分类和文件状态




P1-05

	

核对发布文档

	

busy 行为、超时语义、JVM 限制、保存保护边界明确

其中 P1-04 可以有一个合理的例外：

如果实际环境无法稳定复现 Desktop 锁冲突，可以将该错误分类明确标记为未经验证，而不是把它作为已验证能力发布。

P2：建议完成，但不阻止 v0.4.4

编号

	

建议事项




P2-01

	

Worker 队列满载边界测试




P2-02

	

_refresh_state() 连接异常分类




P2-03

	

comsol_study list 失效 study 容错




P2-04

	

求解期间诊断信息完善




P2-05

	

大模型下 java.tag() 开销测试

FINAL_RATIONALE

我的第二轮判断是：

本轮核心架构改造基本达到预期，暂时没有必要继续扩大改造范围。

与第一轮相比，最重要的进展是：

Worker 已经具备可追踪的任务生命周期。

超时与任务实际结束被正确区分。

Watchdog 不再轻易终止正在工作的进程。

保存前备份成为明确的保护步骤。

Model、Client、JVM 的状态边界更加清晰。

同步和后台求解都有了统一的 job 生命周期。

真实 COMSOL 环境下的新流程已经通过两组测试。

但目前仍有一个不能忽略的问题：

保存失败时，当前实现能够保留备份，不等于能够保证原文件没有被部分覆盖。

这是我不建议直接批准发布的主要原因。

另外，旧测试没有执行完毕，意味着兼容性仍然缺少必要证据。

最终发布建议

当前状态

CHANGES_REQUESTED
可以进入发布收尾阶段

不建议再增加新的架构功能，也不建议现在进行大规模重构。

下一步只做三件事：

修正保存失败时的完整性判断。

跑完旧测试并补充 Desktop 锁冲突验证。

更新发布说明，明确已知限制。

完成 P1 后，我认为就可以重新进行最终发布评审。

不需要为了 v0.4.4 再做 resources、子进程隔离、Worker 强制恢复、单文件拆分，也不需要实现求解期间的并发只读访问。

这些都应该留给后续版本。

当前最重要的是把已经实现的稳定性能力变成有准确边界、有完整回归证据、不会夸大安全承诺的正式版本。