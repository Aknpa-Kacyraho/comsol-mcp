# 第二轮：comsol-mcp 0.8.1 自检修复复审（第一轮 CHANGES_REQUESTED 逐条处理）

你是独立架构与产品评审者。请只基于下面的证据评审与讨论，不要执行代码。用中文回答。上一轮你给出的回复在 `next_optimizations` 处被截断（原文已保留），但 decision（CHANGES_REQUESTED）、P1 F-001、P2 F-002..F-013、P3 F-014 均完整可读。本轮逐条处理，新候选为 **v0.8.1 commit `2db0d18abfc64f2dd4e3f0433cd7bc13fcefcc62`**（base `26c4bf1`，相对第一轮候选仅追加修复/文档/测试，工具集合仍为 27 个）。

## 逐条处理（对应上一轮 finding）

- **F-001（P1，保存超时语义）已修**：`comsol_save` 外层现在区分 `TaskTimeout` 与确定失败。等待超时返回 `error_code="TASK_TIMEOUT"`、`ok=null`、`save_succeeded=null`、带 `task_id` 与 `note="等待保存结果超时，保存任务可能仍在 Worker 中执行；不要立即重试、覆盖或关闭模型；先用 comsol_status 查看 worker.current/recent_tasks 与文件状态"`；确定失败才返回 `ok=false/save_succeeded=false`（无自定义 code 时为 `SAVE_FAILED`）。新增离线测试：用真实 `Worker` 执行会阻塞后写文件的保存任务、调用方 0.01s 超时 → 首次响应为 `TASK_TIMEOUT/ok=null/save_succeeded=null`，随后放行任务成功结束，`recent_tasks[0].status == "succeeded"` 且文件写出；不会把仍在执行的保存误报为失败。
- **F-002（P2，dimension 自动规则）已修**：保留 `None`/显式整数区分，不引入按 feature_type 猜维度；工具与参数描述明确“留空=兼容默认规则 `max(1, gdim-1)`（1D 为 1、2D 边界 1、3D 边界 2）；点/域等特征请显式传维度（点=0、1D 域=1、2D 域=2、3D 域=3）”。单测覆盖：1D 显式 0、2D/3D 自动 None.
- **F-003（P2，plot 无解判定）已修**：新增 `_plot_dataset_missing(model, summary, dataset_tag)`，`has_data` 按三态处理：指定 dataset 时以该数据集为准（`False` 确定无数据；`True`/`None` 放行交给 COMSOL）；未解决且 entry 关联求解器（有 solution）→ 无数据；`solution=None` 的外部/派生数据集不被模型级 `solutions()` 拒绝；dataset 省略时，无 solution 且没有外部数据集、或全部数据集 `has_data=False` 才拒绝；`has not been computed` 异常映射保留兜底。单测覆盖三态与外部数据集；真实 COMSOL 清数据后返回 `NO_SOLUTION_DATA`（dataset/expression/hint）。
- **F-004（P2，mesh 默认操作时机）已修**：`comsol_mesh(action="size")` 不再创建任何网格操作节点（只改 size 特征/尺寸）；默认 `FreeTri`/`FreeTet` 只在 `action="build"` 时若没有网格操作特征才补建，且返回的 `features` 可见。真实 COMSOL 6.4 验证（12 项全过）：2D `size(level=4, properties={'hmax':0.02})` 后 list 仍只有 `MeshSizeDefault` → build 得到 68 单元并新增 FreeTri；2D `size` → `add FreeQuad` → build 得到 100 单元且没有 ftri1；3D `size` → build 得到 2423 单元并新增 FreeTet；`mesh_test` 已构建网格再改 level 加密 312→1239 通过。
- **F-005（P2，材料作用域）已修（接受校验部分，维度校验暂不加）**：`comsol_material` 的 `selection` 与 `named_selection` 改为互斥（同时传 `INVALID_ARGUMENT`）；`named_selection` 必须已存在于当前组件的 `comp.selection()`（否则 `INVALID_ARGUMENT`，提示现有选择并指向 `comsol_selection(action='create')`）；真实 COMSOL 验证 both/missing 被拒、有效命名域选择成功绑定 domains `[1]`。未加“命名选择必须是域维度”的强制校验：COMSOL 支持非域材料应用场景，且当前脚手架无法可靠判定选择维度；文档已明确本工具用于域材料绑定。
- **F-006（P2，_error_payload 兜底映射）部分采纳**：明确 code 始终优先于类型兜底；`ValueError→INVALID_ARGUMENT`、`FileNotFoundError→FILE_NOT_FOUND` 保留为兼容兜底；把用户输入错误逐步迁移到专用异常类型、区分内部资源缺失列为后续项（P3）。
- **F-007（P2，多步修改原子性）本轮不做**：0.8.1 不承诺事务回滚；已做创建前参数/引用预校验（selection、material scope），多步失败补偿清理列为后续优化（P2 backlog），在评审记录中注明。
- **F-008（P2，study 默认目标）已修**：`add_step`/`set`/`remove` 省略 `study` 时仍取第一个研究（兼容），但响应新增实际解析出的 `study` tag 与 `study_label`（remove 在删除前取 label）；无研究时报错提示先 `create`。
- **F-009（P2，注解矩阵）已补**：27 工具最终注解矩阵写入 `docs/STABILITY.md`（见下）；规则：多 action 只要有任一修改/删除/覆盖行为→`destructiveHint=true`；幂等仅标只读工具、覆盖同名文件的 export/plot、重复 stop；report/screenshot 非幂等；python `openWorldHint=true`、`destructiveHint=true`、`readOnlyHint=false`、`idempotentHint=false`；plot `readOnlyHint=false`。
- **F-010（P2，python 刷新失败）已修**：`comsol_python` 执行后的状态刷新失败时保留执行结果，并将 `connection_state="unverified"` + `disconnected_reason` 以便后续状态可见；描述明确“受信任环境的高级逃生口，不是沙箱”，注解不作为权限控制。
- **F-011（P2，空闲计时契约）已明确并写入文档**：任何工具调用（包括只读 `comsol_status`/`comsol_help`/`comsol_screenshot`/桌面工具）都刷新 `LAST_ACTIVITY`；持续轮询 status 视为续租；`busy` 或 Worker 有任务时绝不退出；仅当无任务且无任何工具调用超过 `IDLE_TIMEOUT` 才退出。单调时钟列为后续小改。
- **F-012（P2，CI 干净环境）部分处理**：`.github/workflows/lint.yml` 改为 `ubuntu-latest` + `windows-latest` 矩阵，步骤：`pip install -e .` → ruff → `compileall` → `python -B -m unittest discover -s tests -p "test_*.py"`；本地等价命令通过。**尚未在 GitHub Actions 实际运行**（当前环境无法提交/触发 runner），已在评审记录标为未验证。PyYAML 仅在 dev extras，`check_dsh_yaml.py` 不被 unittest 收集（文件名不匹配 `test_*.py`），CI 离线测试不需要它。
- **F-013（P2，测试优先级）部分处理**：新增延迟保存超时/续跑、material 作用域互斥与不存在、plot 三态/外部数据集、mesh 默认操作延后（size 不创建、build 按需创建、已有 FreeQuad 不创建 FreeTri）、study_label 等测试；离线共 **65 个测试**。排队/运行超时分类、失败注入与补偿、真实 MCP 传输层序列化列为后续。
- **F-014（P3，兼容性说明）已修**：README 中英新增「0.8.1 兼容性提示 / Compatibility notes for 0.8.1」：dimension 默认值 0→null 语义变化；material 可选参数属于 schema 扩展；空 update/set 改为报错；mesh build 默认操作；save 超时返回；注解变化。

## 验证证据（最终候选 `2db0d18`）

- 离线：`python -B -m unittest discover -s tests -p "test_*.py"` → **65 tests OK**；`ruff check comsol_mcp tests examples` → All checks passed；`compileall` 通过。
- 真实 COMSOL 6.4：`live_verify_081.py` 42 项全过（1D point `dimension=0`、Frequency `plist`、plot label/NO_SOLUTION_DATA、diagnose general、material selection/named_selection、selection 校验等）；`live_verify_round2.py` 12 项全过（mesh size/build 延后默认操作、FreeQuad 不被 FreeTri 抢占、3D FreeTet、material 作用域校验与命名绑定）。
- 全量回归（最终候选）：`offline unittest` 65 tests OK（2.5s）、`ruff` 通过（0.2s）、8 个 live 脚本与示例全部 PASS（exit=0，`all checks passed`）：smoke 45.4s、modeling 45.6s、full 54.3s、edge 35.9s、mesh 37.2s、boolean 35.3s、stability 49.8s、validate 65.7s、example plate_with_holes 49.3s（11/11 PASS）。
- 差分：`26c4bf1..2db0d18` 15 files changed, 1154 insertions(+), 164 deletions(-)（server.py / tests / README 中英 / docs / CI / pyproject；27 工具集合与工具名不变）。

## 27 工具最终注解矩阵

| 工具 | readOnly | destructive | idempotent | openWorld |
|---|---|---|---|---|
| `comsol_status` | ✓ | — | ✓ | — |
| `comsol_start` | — | — | — | — |
| `comsol_stop` | — | ✓ | ✓ | — |
| `comsol_inspect` | ✓ | — | ✓ | — |
| `comsol_datasets` | ✓ | — | ✓ | — |
| `comsol_geometry` | — | ✓ | — | — |
| `comsol_selection` | — | ✓ | — | — |
| `comsol_physics` | — | ✓ | — | — |
| `comsol_diagnose` | ✓ | — | ✓ | — |
| `comsol_help` | ✓ | — | ✓ | — |
| `comsol_properties` | ✓ | — | ✓ | — |
| `comsol_material` | — | ✓ | — | — |
| `comsol_open` | — | — | — | — |
| `comsol_save` | — | ✓ | — | — |
| `comsol_model` | — | ✓ | — | — |
| `comsol_params` | — | — | — | — |
| `comsol_mesh` | — | ✓ | — | — |
| `comsol_study` | — | ✓ | — | — |
| `comsol_sweep` | — | ✓ | — | — |
| `comsol_solve` | — | — | — | — |
| `comsol_eval` | ✓ | — | ✓ | — |
| `comsol_export` | — | ✓ | ✓ | — |
| `comsol_plot` | — | ✓ | ✓ | — |
| `comsol_report` | — | ✓ | — | — |
| `comsol_python` | — | ✓ | — | ✓ |
| `comsol_desktop` | — | — | — | — |
| `comsol_screenshot` | — | — | — | — |

## 请重点核验与输出要求

1. F-001 的超时语义与测试是否足以关闭 P1？F-003/F-004/F-005 的处理是否足够、是否仍有阻断或明显回归？
2. 0.8.1 是否可以发布？若仍有 P0/P1 请 `CHANGES_REQUESTED`；没有阻断但仍有非阻断建议可 `APPROVE` 并把建议列为 P2/P3。
3. `next_optimizations` 给出最多 5 项（真实使用收益/成本排序）。
4. **请控制输出在约 6000 字以内并确保 JSON 完整**（上一轮在 `next_optimizations` 处被截断）；`test_assessment` 用短数组即可，不必重复贴长证据。

只输出一个 JSON 对象（可放 ```json 代码块）。`review_run_id` 必须等于消息顶部脚本附加的 `REVIEW_RUN_ID`；`candidate_sha` 必须为 `2db0d18abfc64f2dd4e3f0433cd7bc13fcefcc62`；不得为评分缩工具数。

```json
{
  "schema_version": "1.0",
  "review_run_id": "<复制消息顶部 REVIEW_RUN_ID>",
  "candidate_sha": "2db0d18abfc64f2dd4e3f0433cd7bc13fcefcc62",
  "decision": "APPROVE | CHANGES_REQUESTED | REJECT | INSUFFICIENT_EVIDENCE",
  "findings": [
    {
      "id": "F-101",
      "severity": "P0 | P1 | P2 | P3",
      "file": "comsol_mcp/server.py",
      "location": "symbol",
      "description": "问题",
      "evidence": ["证据"],
      "required_change": "修复或建议",
      "category": "correctness | security | architecture | compatibility | test_gap | other",
      "confidence": "high | medium | low",
      "blocking": false
    }
  ],
  "test_assessment": {"passed": [], "failed": [], "not_run": [], "insufficient_evidence": []},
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
