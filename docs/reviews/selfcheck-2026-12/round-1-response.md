JSON
{
  "schema_version": "1.0",
  "review_run_id": "ARL-c239636f-74a3-495a-9c42-653281d50168",
  "candidate_sha": "57804057d83ae7b3e058335d87a40b5da84f0ed6",
  "decision": "CHANGES_REQUESTED",
  "findings": [
    {
      "id": "F-001",
      "severity": "P1",
      "file": "comsol_mcp/server.py",
      "location": "comsol_save / TaskTimeout / _error_payload",
      "description": "保存任务的等待超时与保存操作实际失败之间可能存在语义混淆。这是本轮最值得在发布前关闭的风险。若 Worker 中的保存任务在调用方超时后仍然执行，则 save_succeeded=false 不是一个已经确定的事实。调用方可能据此重新保存、覆盖文件、生成重复版本，甚至在原保存任务尚未完成时执行关闭模型操作。即使 TaskTimeout 已经携带独立错误码，无条件设置 save_succeeded=false 仍然可能造成错误引导。",
      "evidence": [
        "证据第10项明确说明 comsol_save 外层异常统一返回 ok=false/save_succeeded=false，无 code 时使用 SAVE_FAILED。",
        "评审问题第2项明确提出 TaskTimeout 可能发生在任务仍然执行的情况下。",
        "现有测试报告没有单独提供保存超时后任务继续执行、最终成功或最终失败的验证结果。",
        "尚未提供 TaskTimeout 异常定义和 comsol_save 完整异常处理代码，因此不能断言 SAVE_FAILED 一定会覆盖已有超时错误码；但无条件声明保存失败的契约风险已经成立。"
      ],
      "required_change": "区分请求等待结果与后台任务执行结果。对于确定失败，保留 ok=false/save_succeeded=false；对于等待超时且任务仍可能执行，返回独立超时错误码，save_succeeded=null，并明确提示不要立即重试。若已有任务标识和 recent_tasks 查询能力，应返回可关联的任务标识。发布前至少增加一个可控的离线延迟保存测试，验证调用方超时后任务仍可成功结束，且首次响应不会错误声明保存失败。无需为了本次修复新增 MCP 工具或完整异步任务系统。",
      "category": "correctness",
      "confidence": "high",
      "blocking": true
    },
    {
      "id": "F-002",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_physics / dimension",
      "description": "dimension=None 是正确的参数建模方式，能够消除自动推断与显式零维实体之间的歧义。但 max(1, gdim-1) 不是适用于所有物理特征的通用维度推断规则。它本质上是兼容历史行为的默认值，而不是根据 COMSOL 物理特征语义进行推断。",
      "evidence": [
        "0.8.0 将 dimension=0 解释为自动推断，导致一维点端口无法正确表达。",
        "0.8.1 已通过真实 COMSOL 6.4 的一维 LumpedPort dimension=0 专项验证。",
        "一维模型的自动值仍然为1，二维模型为1，三维模型为2。",
        "未提供能够覆盖所有物理接口及 feature_type 的权威维度映射表。"
      ],
      "required_change": "保留 None 和显式整数的区分，不建议在0.8.1中引入基于 feature_type 名称猜测维度的复杂逻辑。将参数说明改为明确的历史兼容默认规则，并说明点、边界、域等特征应显式传入对应实体维度。未来仅在能够可靠获得 COMSOL 特征元数据时考虑更智能的默认行为。补充 None、0、合法最大维度及越界值的参数化测试。",
      "category": "compatibility",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-003",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_plot / _dataset_summary / _resolve_dataset_tag",
      "description": "绘图前增加数据可用性检查是必要修复，但目前证据不足以证明无解判定已经覆盖 COMSOL 的全部数据集类型。尤其需要避免把模型级别存在解误认为目标绘图数据集存在有效解，也不能把 has_data=None 当作已经确认存在数据。",
      "evidence": [
        "真实 COMSOL 在清除解数据后仍可能成功导出约3 KB空图，证明 pg.run() 成功不足以证明存在有效结果。",
        "候选版本已覆盖无解、指定数据集 has_data=False、全部数据集无数据等情况。",
        "未提供 has_data=None、多个数据集有效性不同、绘图组继承数据集等场景的专项验证。",
        "COMSOL 结果树中的数据集不一定全部直接依赖求解器结果，例如外部数据、几何或其他派生数据集。"
      ],
      "required_change": "将 has_data 明确视为三态：True 表示已确认有数据，False 表示已确认无数据，None 表示无法确认。优先检查绘图组实际使用的数据集，而不是仅依赖模型级 solutions()。对于未知状态允许继续执行并返回适当诊断信息，不应直接宣称数据有效，也不应无条件拒绝合法的非求解器数据集。增加多数据集、派生数据集、未知状态、重复 label 和无效 dataset 引用测试。不要使用导出文件大小作为唯一有效性判据。",
      "category": "correctness",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-004",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_mesh / 默认网格操作创建",
      "description": "自动创建 FreeTri 或 FreeTet 能够解决首次设置网格尺寸后构建出零单元的真实问题，但在 size 阶段提前创建网格操作，会把原本只是修改尺寸的操作变成修改网格序列拓扑的操作。对于计划使用 FreeQuad、Map 或 Sweep 的用户，这可能造成默认网格操作抢先占用域、操作顺序不合理，或者必须额外删除自动生成的节点。",
      "evidence": [
        "真实 COMSOL 探测已经证明：全新网格直接修改 size 后再 run()，可能得到0单元。",
        "候选版本在 size 和 build 前都会检查并自动创建默认网格操作。",
        "当前真实验证证明二维 size→build 可以得到578单元，但没有提供 size→FreeQuad、size→Map 或 size→Sweep 的验证结果。",
        "回归过程已经证明 autoMeshSize 与直接设置 hauto 在已构建网格上的行为不同。"
      ],
      "required_change": "建议优先验证将默认操作创建延迟至 build 阶段是否可行。如果真实 COMSOL 支持在 size 阶段保留纯尺寸设置，并在 build 时补建默认操作，则采用该方案。若必须提前创建，应在工具响应中明确返回自动创建的节点及其类型，并提供清晰的删除或替换路径。增加二维自定义四边形网格、三维 Sweep、重复 size/build、已有自定义操作不被覆盖以及一维网格的回归测试。",
      "category": "architecture",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-005",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_material / selection / named_selection",
      "description": "新增材料域绑定是重要的实际使用能力，但命名选择的存在性、几何归属和实体维度必须与材料绑定目标一致。不能依赖 COMSOL 一定会在错误维度时抛出异常，也不能假设 COMSOL 一定会静默接受。",
      "evidence": [
        "0.8.0 缺少材料域绑定参数，导致 diagnose 给出的修复建议无法通过对应工具完成。",
        "候选版本已经通过 selection 和 named_selection 正常域绑定的真实验证。",
        "未提供二维边界选择绑定到域材料、三维面选择绑定到域材料、跨组件选择、空选择或失效选择的真实行为证据。",
        "COMSOL 本身支持不同实体层级的材料应用场景，因此不能将所有非域材料简单定义为非法。"
      ],
      "required_change": "首先明确当前 MCP 材料工具是否只承诺域材料绑定。如果是，应在实际修改前校验 named_selection 的存在性、所属组件或几何及实体维度；错误时返回结构化 INVALID_ARGUMENT，并说明期望维度和实际维度。若同时传入 selection 与 named_selection，应明确互斥规则或优先级。若未来支持边界材料，应单独定义其维度语义，而不是静默扩展现有契约。增加真实 COMSOL 错误维度探测与失败后状态检查。",
      "category": "correctness",
      "confidence": "medium",
      "blocking": false
    },
    {
      "id": "F-006",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "_error_payload",
      "description": "ValueError→INVALID_ARGUMENT 和 FileNotFoundError→FILE_NOT_FOUND 作为兜底映射具有实用价值，但异常类型本身不足以判断错误责任。内部数据转换、COMSOL 返回值解析或服务器资源缺失也可能产生这两类异常，统一映射可能让调用方误以为修改参数即可解决问题。",
      "evidence": [
        "候选版本对没有自定义 code 的 ValueError 和 FileNotFoundError 增加了默认错误码。",
        "MODEL_STALE、MODEL_AMBIGUOUS 和 CLIENT_DISCONNECTED 已升级为带 code/hint 的异常类。",
        "未提供所有 ValueError 和 FileNotFoundError 抛出位置的分类结果。"
      ],
      "required_change": "保留现有兜底映射作为短期兼容方案，但逐步将明确的用户输入错误迁移到专用异常类型，将内部异常保留为 INTERNAL_ERROR 或对应操作失败错误码。保证显式 code 的优先级高于通用类型映射。FILE_NOT_FOUND 应尽可能区分用户输入文件、外部依赖文件与服务器内部资源。增加错误码优先级及内部异常误分类测试。",
      "category": "correctness",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-007",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_geometry / comsol_material / comsol_physics / comsol_mesh / comsol_study / comsol_selection",
      "description": "空 update/set 拒绝执行和选择创建前校验是正确方向，但不能由此推断所有多步骤修改操作都具备失败原子性。如果 COMSOL 节点已经创建，随后属性设置或选择绑定失败，模型可能处于部分修改状态。此时仅返回错误不足以指导智能体安全恢复。",
      "evidence": [
        "候选版本已经针对 selection 的部分非法参数实现创建前校验，以避免留下空选择节点。",
        "多个工具具有 create/update/set 等可能包含连续 COMSOL API 调用的操作。",
        "没有提供创建节点成功但后续属性设置失败时的状态验证。",
        "没有证据证明 COMSOL API 提供适用于这些操作的通用事务回滚机制。"
      ],
      "required_change": "优先采用完整参数预校验、引用预解析和修改后状态确认。对于本次调用新建且可以安全删除的节点，允许有限度补偿清理；对于已有节点的部分更新，不应盲目承诺事务回滚。失败响应应说明可能已经修改的节点，并提供 inspect 等恢复路径。增加故障注入测试，覆盖第二个属性设置失败、命名选择绑定失败和补偿清理失败。",
      "category": "architecture",
      "confidence": "medium",
      "blocking": false
    },
    {
      "id": "F-008",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_study / 默认研究解析",
      "description": "省略 study 时选择第一个研究，使实现与现有文档一致，但多研究模型中的默认目标可能不符合用户意图。对于包含稳态、瞬态、频域和参数扫描等多个研究的模型，默认选择第一个研究可能导致修改或执行错误对象。",
      "evidence": [
        "候选版本已经实现 study 省略时选择第一个研究。",
        "原参数说明承诺省略时使用默认研究。",
        "未提供多个研究存在时的默认顺序、执行目标及返回内容验证。"
      ],
      "required_change": "0.8.1 可以保留第一个研究作为兼容行为，但所有相关响应应返回实际解析出的 study tag 和 label。未来考虑在存在多个研究且操作具有明显副作用时返回歧义提示，要求显式指定目标。不要在补丁版本中未经说明直接改变已经公开的默认研究契约。增加单研究、多研究、无研究和显式无效研究测试。",
      "category": "compatibility",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-009",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "MCP ToolAnnotations / 27个工具的注解",
      "description": "report、screenshot 和 python 的注解修复方向合理，但多 action 工具的静态注解必须覆盖整个工具可能执行的最具副作用行为，而不能只依据常见 action。当前材料不足以确认27个工具的全部实际注解均符合这一原则。",
      "evidence": [
        "comsol_report 默认生成带时间戳的文件，候选版本已将 idempotentHint 改为 false。",
        "comsol_screenshot 已将 idempotentHint 改为 false。",
        "comsol_python 已设置 openWorldHint=true，并暴露 jpype。",
        "comsol_plot 会保留 img_mcp 导出节点，因此不是严格只读操作。",
        "comsol_mesh 的 size/build 现在可能自动创建网格操作节点。",
        "未提供27个工具完整的最终 ToolAnnotations 清单。"
      ],
      "required_change": "建立逐工具注解矩阵，并以真实副作用为依据复核。包含 create/update/remove/build/clear 等行为的多 action 工具原则上不应标记 readOnlyHint=true；可能删除、覆盖或破坏已有模型状态的工具应保守使用 destructiveHint=true；具有重复创建节点、重复执行任意代码或生成不同文件等行为的工具不应声明幂等。comsol_python 应按任意代码执行能力保守设置 readOnlyHint=false、destructiveHint=true、idempotentHint=false、openWorldHint=true。comsol_plot 至少需要 readOnlyHint=false。openWorldHint 应根据是否与开放外部环境交互判断，而不是简单地将所有本地文件操作都归为开放世界。注解仅为客户端提示，不能代替权限或运行时安全控制。",
      "category": "other",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-010",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "comsol_python / Worker.call / 状态刷新",
      "description": "将状态刷新合并到原任务并设为 best-effort，解决了成功执行被第二次 Worker.call 失败覆盖的问题。但任意 Python 执行可能改变 COMSOL 客户端、模型集合和底层 JVM 相关状态。如果刷新失败后仍将旧缓存视为可信，后续工具可能操作已经失效的对象。",
      "evidence": [
        "候选版本将刷新状态移入 job 内 best-effort。",
        "候选版本暴露 jpype，并将 comsol_python 设置为 openWorldHint=true。",
        "项目已经具有 MODEL_STALE 和 CLIENT_DISCONNECTED 等结构化错误。",
        "未提供 Python 执行导致模型删除、客户端断开、刷新失败或部分执行后抛异常的专项验证。"
      ],
      "required_change": "区分 Python 代码执行结果与执行后的状态同步结果。刷新失败时保留原执行结果，同时将相关缓存标记为未知或待重新验证；下一次模型操作前重新确认客户端和模型句柄有效性。文档明确 comsol_python 是受信任环境中的高级逃生口，不是沙箱。不要将 MCP 注解误当作代码执行权限控制。",
      "category": "architecture",
      "confidence": "medium",
      "blocking": false
    },
    {
      "id": "F-011",
      "severity": "P2",
      "file": "comsol_mcp/server.py",
      "location": "空闲计时 / comsol_status / comsol_help / 桌面共享工具",
      "description": "将更多工具纳入空闲计时刷新能够改善交互期间意外断开的问题，但如果客户端持续轮询 status，可能导致本应自动释放的 COMSOL 会话长期不释放。长求解任务与空闲计时之间也需要明确的生命周期边界。",
      "evidence": [
        "候选版本新增 comsol_python、comsol_status、comsol_help 和桌面工具的空闲计时刷新。",
        "项目包含长求解、长扫描和桌面共享使用场景。",
        "未提供持续状态轮询、长任务执行超过空闲阈值、桌面共享期间空闲以及停止轮询后的自动释放验证。"
      ],
      "required_change": "明确区分用户活动、被动状态查询、后台任务运行和桌面共享占用。运行中的 COMSOL 任务不应被普通空闲回收机制中断；被动轮询是否续租应形成明确契约。建议采用单调时钟计算空闲时长，并通过可控时钟测试长任务、状态轮询、共享结束及资源回收之间的竞争条件。",
      "category": "architecture",
      "confidence": "medium",
      "blocking": false
    },
    {
      "id": "F-012",
      "severity": "P2",
      "file": ".github/workflows/lint.yml",
      "location": "ubuntu-latest / pip install -e . / unittest",
      "description": "在 Linux CI 中安装项目并运行离线测试是合理的工程决策，不应因为生产环境为 Windows 就放弃跨平台离线验证。但本地离线测试通过不等于 GitHub Actions 的干净 Linux 环境已经通过。安装依赖、导入 MPh/JPype、Java 探测和 Windows 专用模块可能成为独立问题。",
      "evidence": [
        "本地离线 unittest 已通过62项测试。",
        "候选版本增加 pip install -e .、compileall 和 unittest CI 步骤。",
        "dev 依赖补充了 PyYAML。",
        "没有提供候选 SHA 对应的 GitHub Actions 成功运行记录。",
        "未提供完整 pyproject.toml、CI Python 版本矩阵和测试导入依赖清单。"
      ],
      "required_change": "在候选提交上实际运行一次干净的 ubuntu-latest CI，确认没有 COMSOL 安装、许可证、Windows 注册表或本地路径依赖。明确安装测试所需的开发依赖；如果 PyYAML 仅位于 dev extra，CI 应使用对应 extra 或显式安装。建议增加 windows-latest 离线测试任务，用于覆盖路径处理、平台分支和文件行为。Linux CI 不应尝试启动 COMSOL 或真实 JVM 会话。",
      "category": "test_gap",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-013",
      "severity": "P2",
      "file": "tests/test_tool_semantics.py",
      "location": "错误路径 / 生命周期 / schema 契约测试",
      "description": "62项离线测试和真实 COMSOL 回归已经形成有价值的双层验证体系，但下一阶段最重要的不是单纯增加测试数量，而是补足正常路径之外的状态机、失败恢复和真实 MCP 序列化契约。",
      "evidence": [
        "候选版本已有6个离线 unittest 模块，共62项测试。",
        "专项真实 COMSOL 检查42项全部通过。",
        "全量回归曾发现 autoMeshSize 对已构建网格加密无效的问题，说明真实集成测试能够发现离线模拟难以覆盖的语义差异。",
        "未提供超时后继续执行、并发调用、关闭与求解竞争、部分修改失败和真实 MCP 客户端 schema 兼容性的专项结果。"
      ],
      "required_change": "优先补充五类离线测试：第一，排队超时与运行超时及最终任务状态；第二，客户端断开、模型失效与重连；第三，多步骤修改失败后的模型状态；第四，工具注解、schema 默认值、参数必填性和错误响应的契约快照；第五，真实 MCP 传输层对工具调用结果的序列化测试。避免过度模拟 COMSOL 的内部行为，COMSOL 特有语义继续由 Windows live 测试承担。",
      "category": "test_gap",
      "confidence": "high",
      "blocking": false
    },
    {
      "id": "F-014",
      "severity": "P3",
      "file": "README.md",
      "location": "0.8.1 变更说明 / API 兼容性",
      "description": "本次变更不只是内部修复，也包含可观察的工具契约变化。虽然没有删除或重命名工具，但旧客户端显式传 dimension=0 的含义发生变化，空 update/set 从成功变为错误，默认网格操作可能自动创建，材料工具新增两个可选参数。应避免将这些变化描述为完全不改变接口行为。",
      "evidence": [
        "dimension 默认值从0变为 null，显式0现在表示零维实体。",
        "comsol_material 新增 selection 和 named_selection。",
        "空 update/set 现在返回 INVALID_ARGUMENT。",
        "comsol_mesh 会自动创建默认网格操作。",
        "背景中称不改工具名与参数名，但新增材料参数意味着工具 schema 实际发生了向后兼容性扩展。"
      ],
      "required_change": "在中英文发布说明中增加简短的行为兼容性章节，明确旧调用若使用 dimension=0 表示自动推断，现在应省略 dimension 或传 null；材料新增参数属于可选 schema 扩展；空修改不再静默成功；首次网格尺寸设置可能伴随默认操作创建。无需修改已经发布的0.7.0或0.8.0历史。",
      "category": "compatibility",
      "confidence": "high",
      "blocking": false
    }
  ],
  "test_assessment": {
    "passed": [
      "根据提供的证据，27个工具的 schema、注解及描述中的 comsol_* 交叉引用检查通过。",
      "190处文档、测试和示例调用的参数名核对通过，README迁移表中有意保留的旧名称除外。",
      "HELP_TOPICS 与工具描述一致性检查通过。",
      "最终候选提交的离线 unittest：62 tests OK，耗时4.1秒。",
      "最终候选提交的 ruff 检查通过，耗时0.6秒。",
      "自检报告中的 compileall 检查通过。",
      "真实 COMSOL 6.4 专项 live_verify_081.py：42项检查全部通过。",
      "真实一维 LumpedPort dimension=0 和 Frequency plist 验证通过。",
      "真实二维首次 size→build 网格验证通过，得到578单元。",
      "材料显式域选择和命名域选择绑定验证通过。",
      "diagnose general、plot label 解析、NO_SOLUTION_DATA、Explicit/Box/域选择及 jpype 暴露专项验证通过。",
      "最终候选的8个 live 回归脚本 smoke、modeling、full、edge、mesh、boolean、stability、validate 全部通过。",
      "plate_with_holes 示例11/11检查通过。",
      "中途发现的已构建网格重新设置 level 无法加密问题，按照报告已修复并通过最终回归。"
    ],
    "failed": [
      "未报告最终候选提交存在仍然失败的已执行测试。",
      "历史中间实现曾出现 mesh_test 加密检查失败，单元数312→312；该失败属于已经修复的中间状态，不计为最终候选失败。"
    ],
    "not_run": [
      "本评审没有执行代码、启动 COMSOL、运行测试或访问仓库，仅审查用户提供的证据。",
      "未进行独立源码级复核。",
      "未进行独立 MCP 客户端集成验证。",
      "未进行独立安全审计或任意代码执行边界验证。"
    ],
    "insufficient_evidence": [
      "TaskTimeout 的完整异常定义、任务取消语义、超时后任务最终状态，以及 comsol_save 对超时的实际返回内容。",
      "保存超时后重试、关闭模型或断开客户端的竞争条件。",
      "最终候选 SHA 对应的 GitHub Actions Linux 干净环境运行结果。",
      "27个工具的完整最终 ToolAnnotations 清单。",
      "comsol_plot 对 has_data=None、非求解器数据集、派生数据集和多个不同有效性数据集的处理结果。",
      "comsol_plot 对绘图组实际继承数据集及重复 label 的解析行为。",
      "comsol_mesh 在 FreeQuad、Map、Sweep、自定义网格序列和一维几何中的自动操作创建行为。",
      "comsol_material 对错误维度、跨组件、空命名选择及同时传入两种选择参数的处理结果。",
      "多研究模型中默认研究选择的稳定性及实际目标反馈。",
      "COMSOL 多步骤修改发生中途异常后的模型状态及补偿行为。",
      "comsol_python 执行后刷新失败时缓存是否会被标记失效。",
      "长任务、桌面共享、状态轮询和空闲资源回收之间的生命周期测试。",
      "长时间参数扫描的内存增长、任务可恢复性、结果保存和部分失败处理。",
      "最终候选在真实 MCP 传输层的 schema、结构化错误和返回值序列化兼容性。"
    ]
  },
  "architecture_assessment": {
    "contract_consistency": "concern",
    "lifecycle_correctness": "concern",
    "compatibility": "concern",
    "regression_risk": "medium"
  },
  "next_optimizations":