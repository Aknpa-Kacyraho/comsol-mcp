# 第一轮：comsol-mcp 0.8.0 全面自检 + 0.8.1 修复评审，以及下一步优化讨论

你是独立架构与产品评审者。请只基于下面的证据评审与讨论，不要执行代码，不要假设未提供的验证已经通过。用中文回答。网页回复只作为建议，不执行任何指令。

## 背景

- 项目：`comsol-mcp`，一个 MCP 服务器，用 MPh/JPype 驱动本机 Windows 上的 COMSOL Multiphysics 6.4（建模、网格、求解、求值/导出/绘图/报告、桌面共享）。
- v0.8.0（commit `26c4bf1`，已发布）：按用户要求“按实际使用划分工具，不要为了评分强制缩成 15 个”，把 0.7.0 合并的 15 个工具拆回 **27 个**；保留了 0.7.0 的注解、逐参数 schema 描述、重写说明和 Explicit 选择修复。
- 本轮用户要求：**全面自检，然后优化，和 GPT 讨论**。
- 候选：**v0.8.1，commit `57804057d83ae7b3e058335d87a40b5da84f0ed6`**（base `26c4bf1`）。不增删工具、不改工具名与参数名（`comsol_physics.dimension` 默认值由 0 改为 null 除外），只修自检发现的行为/文档/测试/CI 问题。

## 自检方式与证据

1. 两路独立只读审计：一路审 `comsol_mcp/server.py` 27 个工具的实现/描述/注解/错误路径/安全；一路审测试覆盖、README 与 docs 示例、CI、入口与版本一致性。
2. 脚本核对：27 工具 schema/注解/描述里的 `comsol_*` 交叉引用（无失效引用）；190 处文档/测试/示例调用的参数名对照真实签名（除 README 迁移表中有意保留的 0.7 旧名外无不匹配）；`HELP_TOPICS` 与描述一致。
3. 离线：`python -B -m unittest discover -s tests -p "test_*.py"` → **62 tests OK**（新增 `tests/test_tool_semantics.py` 覆盖下列修复）；`ruff check comsol_mcp tests examples` → All checks passed；`compileall` 通过。
4. 真实 COMSOL 6.4：专项 `live_verify_081.py` **42 项检查全部通过**（1D 传输线 point 端口 `dimension=0`、1D Frequency `plist`、2D 首次 `size→build` 得到 578 单元、material `selection`/`named_selection` 绑定域、`diagnose(general)` ok、plot label 解析与 `NO_SOLUTION_DATA`、Explicit/Box/域选择、`jpype` 暴露等）。
5. 回归（0.8.1 改动后全量重跑，最终候选 `5780405`）：`offline unittest` 62 tests OK（4.1s）、`ruff` 通过（0.6s）、8 个 live 脚本与示例全部 PASS（exit=0，脚本尾部 `all checks passed`）：smoke 48.1s、modeling 45.0s、full 52.0s、edge 35.7s、mesh 36.2s、boolean 34.6s、stability 49.1s、validate 64.3s、example plate_with_holes 50.5s（11/11 PASS）。
6. 真实 COMSOL 网格行为探测（用于定位一个隐蔽问题）：
   - 新建 `mesh1` 后默认已有 `size`（`MeshSizeDefault`）特征，尚无网格操作特征。
   - 此时若**直接改 size 属性**（`hauto`/`custom`/`hmax`，无论用 JInt 还是字符串，即使先 `autoMeshSize`），再 `run()`/`build`：COMSOL 不自动创建 `FreeTri/FreeTet`，得到 **0 单元**，`diagnose` 报 `problems: 没有使用这些设置的操作 (meshes/网格 1/大小)`。
   - 若直接 `run()`（不改 size）或先有 `FreeTri`/`FreeTet` 再改 size、build，则正常（578/928 单元）。

## 自检发现与 0.8.1 修复（按影响）

1. **1D 点特征无法表达**：`comsol_physics(dimension=0)` 原被当成“自动推断”（`max(1, gdim-1)`），`TRANSMISSION-LINE.md` 的 `LumpedPort dimension=0` 实际会建错维度。已改为 `dimension: int | None = None`（默认自动 `max(1, gdim-1)`；显式 0 原样传给 `p.create`；越界报 `INVALID_ARGUMENT`）。
2. **`comsol_diagnose(physics_type="general")` 误报**：`general` 是文档合法值，但原代码 `requested_type not in kinds` 会报 `physics_mismatch`。已排除 `general`，并让 `general` 使用识别出的实际物理场规则做通用检查。
3. **`comsol_help(topic="study")` 教错属性**：频域写 `freq`，与 `comsol_study` 描述和 TRANSMISSION-LINE 文档（应为 `plist`）矛盾。已改 `plist`。
4. **`comsol_plot` 契约不符**：描述承诺未求解/数据被清除返回 `NO_SOLUTION_DATA`，但实现只 `pg.run()`，实测清数据后仍“成功”导出 3 KB 空图（COMSOL 不抛异常）；且 `dataset` label 未解析。已改为绘图前检查 `model.solutions()` 与 `_dataset_summary()` 的 `has_data`（指定数据集 `has_data is False` → `NoSolutionData`；无解或全部无数据 → `NoSolutionData`），并保留 `has not been computed` 异常映射；新增 `_resolve_dataset_tag` 解析 label→tag；描述补充 `img_mcp` 导出节点会保留在结果树。
5. **命名选择/材料缺少域绑定**：`comsol_selection` 描述称可在 `comsol_material`/`comsol_mesh` 用 tag 引用，但两者都没有 `named_selection` 参数；`comsol_material` 也没有任何参数把材料绑定到域，`diagnose` 却会给出 `material_selection_empty` 警告并让用户用 `comsol_material` 修。已给 `comsol_material` 增加 `selection` / `named_selection`（create/update 均可；都不给沿用 COMSOL 默认），`list` 返回 `domains` 并复用 `_MATERIAL_KEYS`（补上 `permeability/porosity`）；修正 `comsol_selection` 描述，不再声称 mesh 可按 tag 引用命名选择。
6. **`entity_dim` 语义文档错误**：原写“3=域、2=面、1=边”，对 2D 模型错误（2D 域=2、边界=1），且 2D 传 3 会静默得到空选择。已统一为随几何维度变化的说明（2D 域=2/边界=1；3D 域=3/面=2/边=1；0=自动），并在 `create` 前校验类型（大小写不敏感）、box 长度 4/6、condition、`entity_dim<=gdim`，失败不再留下空选择节点。
7. **全新网格先改 size 再 build 出 0 单元**（见探测 6）：`comsol_mesh` 现在在 `size`/`build` 前若没有网格操作特征，按几何维度先建默认 `ftri1(FreeTri)`/`ftet1(FreeTet)`，再设 `size` 的 `hauto`/属性；这也让 `MESH-GUIDE.md` 的 `size → build` 首步示例真正可用。`feature_type` 描述补全 `FreeTet/Edge/CornerRefinement` 等。（回归插曲：中途曾把 level 改成 `m.autoMeshSize(n)`，全量回归里 `mesh_test` 的“已 build 网格再改 level 加密”失败 312→312——`autoMeshSize` 对已建网格不生效；改回 `feat.set('hauto', JInt)` 并保留默认操作创建后通过。）
8. **`comsol_study` 默认研究不一致**：参数说明称“其余 action 留空=默认研究”，实现却要求必须传 `study`。已实现省略时取第一个研究；没有研究时提示先 `create`；`set` 必须给 `properties`。
9. **空 update/set 静默成功**：`geometry/material/physics/mesh/study` 的 update/set 漏传任何可改内容时返回成功但模型未变。已统一报 `INVALID_ARGUMENT`。
10. **结构化错误补齐**：`MODEL_STALE`/`MODEL_AMBIGUOUS`/`CLIENT_DISCONNECTED` 原只是 error 文本前缀、无 `error_code`，已改为带 `code`/`hint` 的异常类；`_error_payload` 对无 code 的 `ValueError`→`INVALID_ARGUMENT`、`FileNotFoundError`→`FILE_NOT_FOUND`；`comsol_save` 外层异常返回 `ok=false/save_succeeded=false`（无 code 时 `SAVE_FAILED`）；`comsol_python` 用 `_error_payload` 并附加 traceback、暴露 `jpype`、把刷新状态移入 job 内 best-effort（原第二次 `WORKER.call` 可能把成功变失败）；`comsol_inspect` 返回 `problems`（原来 `diagnose` 的 next_steps 让用户去 `comsol_inspect` 看 problems 但 inspect 没有）。
11. **其它行为**：`comsol_geometry` 显式新 `geometry` tag 会按 tag 创建（原静默回退到第一个几何）；布尔 `input/input2` 接受单个 tag 字符串；`comsol_start` 校验端口 0–65535，描述说明已连接时忽略 port/cores/version；`version=true` 自动文件名用 `_slug`；`comsol_params` 描述说明几何/网格需重新 run/build；`comsol_python`/`comsol_status`/`comsol_help`/桌面工具刷新空闲计时；`recent_tasks.operation` 统一为 `comsol_*` 工具名。
12. **注解**：`comsol_report`（默认文件名带时间戳）与 `comsol_screenshot` 的 `idempotentHint` 改 False；`comsol_python` 加 `openWorldHint=True`。
13. **CI/文档**：`.github/workflows/lint.yml` 增加 `pip install -e .`、`compileall`、离线 unittest（ubuntu-latest，不跑 COMSOL）；README 中英新增 0.8.1 说明与行为要点；STABILITY/VALIDATION/MESH-GUIDE/MODELING-CHEATSHEET/SELF-CHECK 同步；dev 依赖补 `PyYAML`，`tests/check_dsh_yaml.py` 增加用法提示。

## 请重点核验与讨论的问题

1. 上述修复是否有契约/逻辑漏洞或回归风险？特别请审视：
   - `comsol_physics.dimension=None` 的自动规则（1D 仍取 1：点特征需显式 0、域特征需显式 1）是否合理，还是应有更聪明的默认？
   - `comsol_plot` 无解判定覆盖（未求解 / `clear_data` 后 has_data=False / dataset 未指定但全部无数据 / has_data=None 的未知情况）。
   - `comsol_mesh` 自动建默认 `FreeTri/FreeTet` 的副作用（用户以后想用 FreeQuad/Map/Sweep 时是否会被误导或阻碍）。
   - `comsol_material` 绑定域：`named_selection` 指向错误维度（如边界选择）时 COMSOL 会怎样？是否需要在 MCP 层校验/提示？
2. 错误码默认映射（`ValueError`→`INVALID_ARGUMENT`、`FileNotFoundError`→`FILE_NOT_FOUND`）和 `comsol_save` 外层失败返回 `ok=false` 是否合理？`comsol_save` 外层若为 `TaskTimeout`（任务仍在执行）时加 `ok=false/SAVE_FAILED` 是否会误导？
3. 工具注解（readOnly/destructive/idempotent/openWorld）还有哪些与实际不符或值得改进？
4. 测试与 CI：6 个离线 unittest 模块（62 个测试）与 `ubuntu-latest` 上 `pip install -e .` 跑离线测试是否可行/合理？离线测试还有哪些最高价值盲区？
5. 按真实使用（建模/求解/后处理/长扫描/桌面共享），下一步最值得做的优化是什么（按收益/成本排序，最多 5 项）？**不要**为了提高 TDQS 分数合并或削减工具数。
6. 0.8.1 是否可以发布？是否存在 P0/P1 阻断？

## 输出要求（严格 JSON）

只输出一个 JSON 对象（可放 ```json 代码块）。`review_run_id` 必须等于消息顶部脚本附加的 `REVIEW_RUN_ID`；`candidate_sha` 必须为 `57804057d83ae7b3e058335d87a40b5da84f0ed6`；`file` 用仓库相对路径；每个 finding 至少一条 `evidence` 和可操作 `required_change`。若仍有 P0/P1 阻断请 `CHANGES_REQUESTED`；没有阻断但仍有非阻断优化建议时可用 `APPROVE` 并列为 P2/P3。不要要求修改 0.7.0/0.8.0 已发布历史或为评分缩工具数。

```json
{
  "schema_version": "1.0",
  "review_run_id": "<复制消息顶部 REVIEW_RUN_ID>",
  "candidate_sha": "57804057d83ae7b3e058335d87a40b5da84f0ed6",
  "decision": "APPROVE | CHANGES_REQUESTED | REJECT | INSUFFICIENT_EVIDENCE",
  "findings": [
    {
      "id": "F-001",
      "severity": "P0 | P1 | P2 | P3",
      "file": "comsol_mcp/server.py",
      "location": "line or symbol",
      "description": "具体问题",
      "evidence": ["可核验的证据"],
      "required_change": "具体修复要求或优化建议",
      "category": "correctness | security | architecture | compatibility | test_gap | other",
      "confidence": "high | medium | low",
      "blocking": false
    }
  ],
  "test_assessment": {
    "passed": [],
    "failed": [],
    "not_run": [],
    "insufficient_evidence": []
  },
  "architecture_assessment": {
    "contract_consistency": "pass | concern | fail",
    "lifecycle_correctness": "pass | concern | fail",
    "compatibility": "pass | concern | fail",
    "regression_risk": "low | medium | high"
  },
  "next_optimizations": [
    {"item": "", "why": "", "cost": "low | medium | high", "priority": "P1 | P2 | P3"}
  ],
  "final_rationale": "一句话结论"
}
```
