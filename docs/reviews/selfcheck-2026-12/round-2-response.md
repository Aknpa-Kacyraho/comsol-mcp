JSON
{
  "schema_version": "1.0",
  "review_run_id": "ARL-4a928e9c-c81a-4d31-9ce2-f98475d0ea0e",
  "candidate_sha": "2db0d18abfc64f2dd4e3f0433cd7bc13fcefcc62",
  "decision": "APPROVE",
  "findings": [
    {
      "id": "F-101",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_save / TaskTimeout / Worker",
      "description": "上一轮 F-001 的 P1 阻断正式关闭。新实现正确区分了调用方等待超时与保存任务实际失败，且使用真实 Worker 的延迟写入测试验证了超时后任务仍可成功完成。剩余问题属于通用任务生命周期优化，而不是本次保存修复的缺陷。",
      "evidence": [
        "等待超时返回 TASK_TIMEOUT、ok=null、save_succeeded=null，并提供 task_id。",
        "真实 Worker 离线测试证明首次调用超时后，任务仍能成功写出文件，recent_tasks 最终记录 succeeded。",
        "响应明确提示不要立即重试、覆盖或关闭模型，并提供状态查询路径。",
        "尚未提供排队超时、运行超时、任务最终失败及任务记录淘汰的完整验证。"
      ],
      "required_change": "本次发布无需继续修改保存超时处理。后续将相同的结果确认语义推广至 solve、sweep、mesh build、export 和 report 等长耗时操作；区分排队超时与执行等待超时，并确保任务最终状态能够通过 task_id 查询。客户端应以 error_code 和任务状态为准，不应仅通过 ok 的布尔转换判断任务是否实际失败。",
      "category": "architecture",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-102",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_plot / _plot_dataset_missing",
      "description": "F-003 的处理基本充分，三态数据判定和外部数据集兼容性均有实质改善。剩余风险主要集中在 dataset 省略时，模型级数据可用性与绘图组实际使用的数据集可能不一致。例如模型同时存在有效数据集和已清除数据的绘图组目标数据集，整体检查可能放行，但实际绘图仍然为空。",
      "evidence": [
        "指定 dataset 时以目标数据集状态为主要依据，has_data=False 拒绝，未知状态交由 COMSOL 处理。",
        "外部或派生数据集不再因缺少求解器关联而被直接拒绝。",
        "三态和外部数据集已有离线测试，真实 COMSOL 清数据后返回 NO_SOLUTION_DATA。",
        "未提供多数据集混合有效性、绘图组继承数据集及未知状态下空图导出的专项证据。"
      ],
      "required_change": "后续统一解析绘图组实际使用的数据集，包括显式指定、继承及默认引用；对无法确认数据有效性的情况返回诊断信息。补充一个模型同时包含有效和无效数据集的真实回归用例。不要将 has_data=None 强制解释为 True，也不要重新引入对外部数据集的全局无解拒绝。",
      "category": "correctness",
      "confidence": "medium",
      "blocking": false
    },
    {
      "id": "F-103",
      "severity": "P3",
      "file": "comsol_mcp/server.py",
      "location": "comsol_mesh / action=build",
      "description": "F-004 已得到充分处理。将默认网格操作创建延迟至 build 阶段，比在 size 阶段提前创建更符合 COMSOL 网格工作流，也避免了默认三角形网格抢占用户自定义网格序列。现有证据足以支持发布。",
      "evidence": [
        "二维 size 后仅保留 MeshSizeDefault，证明尺寸设置不再隐式创建网格操作。",
        "二维 size→build 成功生成68单元并新增 FreeTri。",
        "二维 size→FreeQuad→build 成功生成100单元，且没有额外 ftri1。",
        "三维默认 FreeTet 生成2423单元。",
        "已构建网格重新加密312→1239，证明上一轮发现的回归没有重新出现。"
      ],
      "required_change": "保留当前设计，不建议继续重构默认网格生成逻辑。后续补充一维网格、Map、Sweep、混合网格和重复 build 的代表性测试，并验证自动创建节点的 tag 冲突处理。可在 build 响应中额外标识本次自动创建的网格操作，方便智能体理解模型变化。",
      "category": "test_gap",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-104",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_material / selection / named_selection",
      "description": "F-005 的互斥校验和当前组件内引用校验已经解决最直接的调用错误。暂不强制校验实体维度是可以接受的工程取舍，但工具目前仍不能保证所有被接受的命名选择最终都形成正确的域材料绑定。",
      "evidence": [
        "同时传入 selection 与 named_selection 已返回 INVALID_ARGUMENT。",
        "不存在于当前组件的命名选择已被拒绝。",
        "有效命名域选择经过真实 COMSOL 验证，返回 domains=[1]。",
        "尚未验证边界选择、空选择、错误实体编号和几何重建后失效选择的实际行为。",
        "当前工具文档明确以域材料绑定为用途，但脚手架尚不能可靠识别所有选择的实体维度。"
      ],
      "required_change": "不要求本次发布加入未经验证的强制维度判断。后续优先通过真实 COMSOL 探测错误维度绑定行为，再决定是否进行前置拒绝。短期可采用修改后读回实际作用域的方式确认绑定结果，并在无法确认或域为空时返回明确警告。文档应区分命名选择存在与材料域绑定有效这两个条件。",
      "category": "correctness",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-105",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "MCP ToolAnnotations / comsol_export / comsol_plot / comsol_eval / comsol_params / comsol_solve",
      "description": "F-009 已完成注解矩阵建设，整体方向正确，但部分注解仍需根据真实副作用进一步核实。特别是 export 和 plot 覆盖同名文件，并不能单独证明整个工具具有幂等性；eval 是否严格只读，也取决于实现是否创建或保留结果树节点。",
      "evidence": [
        "最终矩阵包含全部27个工具，python 的四项注解符合任意代码执行能力的保守表达。",
        "plot 已标记 readOnly=false、destructive=true，符合其保留 img_mcp 节点的行为。",
        "export 和 plot 当前均标记 idempotent=true，给出的依据主要是覆盖同名文件。",
        "params 和 solve 当前标记 destructive=false，但参数修改和重新求解可能覆盖已有状态。",
        "未提供 eval、export、plot 重复调用前后的完整模型状态对照。"
      ],
      "required_change": "后续按重复调用是否产生额外副作用复核幂等性，而非仅检查输出文件名是否相同。如果 export 或 plot 会累积节点、生成新文件或产生其他额外副作用，应取消幂等标记。核实 eval 是否持久修改结果树，以及 params、solve 是否可能破坏已有参数或求解结果。destructiveHint 应依据实际破坏性判断，不必将所有普通修改一概视为破坏性操作。对于无法确认的能力，优先使用保守注解。",
      "category": "other",
      "confidence": "medium",
      "blocking": false
    },
    {
      "id": "F-106",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_python / connection_state",
      "description": "F-010 已解决状态刷新失败时掩盖 Python 执行结果的问题，并引入 unverified 状态。剩余关键点是 unverified 是否真正参与后续操作的状态判断，而不只是展示给用户。",
      "evidence": [
        "刷新失败时保留 Python 执行结果。",
        "新增 connection_state=unverified 和 disconnected_reason。",
        "文档明确 Python 工具不是沙箱。",
        "未提供后续模型操作遇到 unverified 时重新验证客户端及模型句柄的专项证据。"
      ],
      "required_change": "后续确保 unverified 是具有实际行为约束的状态：下一次依赖 COMSOL 客户端或模型句柄的操作，应重新确认连接及目标模型有效性，而不是继续信任旧缓存。增加刷新失败、Python 删除当前模型及 Python 断开客户端的故障注入测试。",
      "category": "architecture",
      "confidence": "medium",
      "blocking": false
    },
    {
      "id": "F-107",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "多步骤模型修改 / _error_payload",
      "description": "接受 F-006 和 F-007 的延期决定。通用异常映射与多步骤修改的部分成功问题确实值得优化，但不应为了补丁版本引入覆盖全部 COMSOL API 的事务框架。现有证据没有表明候选版本在这方面新增了必须阻断发布的缺陷。",
      "evidence": [
        "显式错误码优先于 ValueError 和 FileNotFoundError 类型兜底。",
        "selection 和 material 已增加部分创建前参数与引用校验。",
        "项目明确不承诺事务回滚。",
        "尚未验证属性设置中途失败后的节点残留及补偿行为。"
      ],
      "required_change": "后续优先实现修改前完整校验、实际目标反馈和失败后的状态确认。对于本次调用创建且能够安全删除的节点，可执行有限补偿；已有节点的部分更新应明确告知调用方可能存在状态变化。逐步使用专用输入异常替代宽泛的 ValueError 分类。不要在 COMSOL 不提供可靠事务能力的情况下伪造原子性保证。",
      "category": "architecture",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-108",
      "severity": "P3",
      "file": "comsol_mcp/server.py",
      "location": "LAST_ACTIVITY / IDLE_TIMEOUT / Worker",
      "description": "F-011 的续租契约已经明确。持续 status 轮询被视为用户主动维持会话，是合理的产品选择，而非必然需要修复的资源泄漏。剩余问题属于生命周期实现的健壮性验证。",
      "evidence": [
        "任何工具调用均刷新 LAST_ACTIVITY。",
        "持续状态轮询被明确规定为续租。",
        "busy 或 Worker 存在任务时禁止空闲退出。",
        "单调时钟及空闲回收竞争条件尚无专项测试证据。"
      ],
      "required_change": "后续将空闲时间计算迁移至单调时钟，并测试系统时间跳变、长求解超过空闲阈值、轮询停止后的资源释放以及任务入队与空闲退出同时发生的情况。保留当前已公开的续租契约，不必在本次发布中重新设计。",
      "category": "architecture",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-109",
      "severity": "P2",
      "file": ".github/workflows/lint.yml",
      "location": "ubuntu-latest / windows-latest",
      "description": "F-012 的双平台 CI 设计合理，PyYAML 不属于当前 unittest 收集范围的解释也成立。但 GitHub Actions 尚未实际运行，因此只能确认 CI 配置方向合理，不能确认干净环境已经通过。",
      "evidence": [
        "候选配置包含 Ubuntu 和 Windows 矩阵。",
        "本地等价安装、lint、compileall 和 unittest 命令已经通过。",
        "当前环境无法提交或触发 GitHub Actions runner。",
        "check_dsh_yaml.py 不匹配 test_*.py 收集规则。"
      ],
      "required_change": "候选提交推送后，检查两个平台的首次真实 CI 运行结果。确认 ruff 已被明确安装、Python 版本符合项目要求、离线测试不依赖 COMSOL 或本机许可证。建议将 CI 成功作为正式发布流程的常规门禁；当前评审不因 runner 不可用而判定源码存在 P1 缺陷，但不得在发布记录中声称 CI 已通过。",
      "category": "test_gap",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-110",
      "severity": "P2",
      "file": "tests/test_tool_semantics.py",
      "location": "MCP 协议契约 / 长任务 / 故障注入",
      "description": "F-013 已补充本次修复涉及的关键测试，尤其是使用真实 Worker 验证保存超时后的继续执行，比单纯 mock 异常更有价值。下一阶段最高价值的测试缺口是 MCP 协议层与任务生命周期，而非继续机械增加工具正常路径覆盖。",
      "evidence": [
        "离线测试从62项增加至65项。",
        "新增测试覆盖保存超时、材料作用域、绘图三态、默认网格创建及 study_label。",
        "真实 COMSOL 两轮专项验证共54项通过，全量回归通过。",
        "尚未提供真实 MCP 客户端对结构化错误、null 值、工具注解及 schema 的传输层验证。"
      ],
      "required_change": "后续增加无需 COMSOL 的真实 MCP 客户端集成测试，验证 tools/list、tools/call、dimension 默认 null、保存超时响应中的 null、结构化错误和全部工具注解能够正确传输。进一步覆盖任务排队、运行超时、任务最终失败、断开重连及部分修改失败。避免将测试数量本身作为质量指标。",
      "category": "test_gap",
      "confidence": "high",
      "blocking": false
    }
  ],
  "test_assessment": {
    "passed": [
      "最终候选本地离线 unittest：65项全部通过。",
      "ruff 与 compileall 通过。",
      "真实 Worker 保存超时后继续执行并成功写文件的测试通过，满足上一轮 F-001 的关闭要求。",
      "真实 COMSOL 6.4 第一轮专项验证42项全部通过。",
      "真实 COMSOL 6.4 第二轮专项验证12项全部通过。",
      "8个真实 COMSOL 回归脚本全部通过。",
      "plate_with_holes 示例11/11通过。",
      "已构建网格重新加密312→1239通过。",
      "二维 FreeQuad 自定义网格未被默认 FreeTri 抢占。"
    ],
    "failed": [],
    "not_run": [
      "GitHub Actions Ubuntu 和 Windows 干净环境 CI。",
      "本评审未执行代码、访问仓库或独立启动 COMSOL。"
    ],
    "insufficient_evidence": [
      "真实 MCP 协议传输层对 schema、null 和错误响应的兼容性。",
      "多数据集混合有效性及绘图组实际数据集解析。",
      "错误维度材料绑定及几何重建后的选择有效性。",
      "一维、Map、Sweep 和混合网格专项回归。",
      "任意 Python 执行后 unverified 状态的实际恢复行为。",
      "长任务排队、超时、最终失败及空闲退出竞争条件。",
      "多步骤修改失败后的状态残留与恢复。",
      "部分工具幂等性和破坏性注解的实际行为验证。"
    ]
  },
  "architecture_assessment": {
    "contract_consistency": "pass",
    "lifecycle_correctness": "concern",
    "compatibility": "pass",
    "regression_risk": "low"
  },
  "next_optimizations": [
    {
      "item": "统一长任务生命周期与结果确认机制",
      "why": "真实使用收益最高。复用现有 Worker、task_id、comsol_status 和 recent_tasks，将本次已经验证的保存超时语义推广至求解、参数扫描、网格构建及结果导出。统一 queued、running、succeeded、failed 等状态，区分等待超时与执行失败，明确任务最终结果和安全重试条件。优先解决智能体长时间等待后误判失败、重复提交昂贵计算的问题。不要求立即增加工具，也不要求实现底层无法保证安全性的强制取消。",
      "cost": "medium",
      "priority": "P2"
    },
    {
      "item": "建立统一的模型引用解析与修改后确认机制",
      "why": "建模效率的核心瓶颈通常不是缺少工具，而是智能体能否准确找到并修改正确的 COMSOL 对象。统一组件、几何、研究、数据集、物理场和命名选择的 tag/label 解析；处理重复 label、错误实体维度、失效引用及多目标歧义；在响应中明确实际操作对象和修改结果。优先覆盖 material、physics、mesh 和 study。采用渐进式共享辅助函数，不建议一次性重写 server.py。",
      "cost": "medium",
      "priority": "P2"
    },
    {
      "item": "补齐 MCP 协议级测试和真实工作流回归矩阵",
      "why": "成本相对较低，能够持续降低后续版本的回归风险。先让双平台离线 CI 真正运行，再加入真实 MCP 客户端的 schema、注解和结构化响应测试。真实 COMSOL 测试继续按工程任务组织，重点增加多材料热传导、自定义网格、瞬态求解、频域扫描和数据清除后重新求解等代表性流程。保持离线契约测试与真实 COMSOL 语义测试的职责分离。",
      "cost": "low",
      "priority": "P2"
    },
    {
      "item": "统一后处理数据语义与长扫描结果交付",
      "why": "用户最终需要的是可信的工程计算结果，而不只是成功调用工具。统一 datasets、eval、plot、export、report 对数据集、解编号、时间步、参数扫描点及单位的解析。响应应明确实际结果来源；大型扫描优先输出文件、统计摘要和必要元数据，避免把全部数值塞入 MCP 上下文。重点防止空结果被当成成功、不同扫描点结果混淆及报告引用错误数据集。",
      "cost": "medium",
      "priority": "P2"
    },
    {
      "item": "完善桌面共享与自动化操作的状态同步",
      "why": "桌面共享是具有实际产品价值的能力，但人工 GUI 操作可能使智能体持有的模型引用和缓存失效。建议明确共享期间的操作限制、模型所有权、状态失效条件、共享结束后的重新验证及断开恢复流程。优先采用保守的状态重新验证与必要互斥，而不是未经验证地支持复杂的人机并发编辑。结合 comsol_python 的 unverified 状态建立一致的恢复机制。",
      "cost": "medium",
      "priority": "P2"
    }
  ],
  "final_rationale": "批准 v0.8.1 候选提交 2db0d18abfc64f2dd4e3f0433cd7bc13fcefcc62 发布：上一轮唯一的 P1 阻断 F-001 已通过明确的超时契约和真实 Worker 测试充分关闭，F-003、F-004、F-005 的处理达到本次补丁版本合理的验收标准，F-002、F-008、F-014 已满足原评审要求，其余问题均可作为非阻断后续优化；65项离线测试、54项真实 COMSOL 专项验证及全量回归提供了充分的候选质量依据，未发现有证据支持的剩余 P0/P1 问题，不建议继续扩大0.8.1施工范围，也不建议为评分合并或削减27个工具；本次批准仅基于提交的证据而非独立源码审计，GitHub Actions 实际运行仍未验证，正式发布时应如实记录并执行常规 CI 门禁。"
}