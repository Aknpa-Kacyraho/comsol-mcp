# 0.8.0 全面自检与 0.8.1 修复评审记录（2026-12）

外部评审者：ChatGPT 网页（ai-review-loop，`6.2 Instant` 即时模型，未切换付费模型）。
第一轮新建对话：<https://chatgpt.com/c/6b36367e-2994-83ec-bfc5-ddd2bface3c7>；第二轮复用同一对话。
评审包、回复原文与执行记录保存在本目录。

- 0.8.0 基准提交：`26c4bf1698d380ca49ee5565869499e9b4fea896`（已发布）
- 0.8.1 候选提交：`2db0d18abfc64f2dd4e3f0433cd7bc13fcefcc62`（本目录记录之外的最后一个代码提交；27 个工具不增不删、不改名）

## 自检范围与结论

两路独立只读审计 + 脚本核对 + 真实 COMSOL 6.4 实测：

- 代码/工具面：27 个 `@_tool` 实现与描述/注解/返回值/错误路径、`HELP_TOPICS`、安全与健壮性。
- 文档/测试/CI：README 与 docs 示例参数对照真实签名（190 处调用，除迁移表旧名外无不匹配）、`test_*.py` 覆盖、CI、版本与入口一致性。
- 发现并修复的主要问题（0.8.1）：
  1. `comsol_physics(dimension=0)` 被当成自动推断，1D 点特征（如传输线 `LumpedPort`）无法表达；改为 `int | None = None`，显式 `0` 原样传递，越界报 `INVALID_ARGUMENT`。
  2. `comsol_diagnose(physics_type="general")` 误报 `physics_mismatch`；按识别出的实际物理场做通用检查。
  3. `comsol_help(topic="study")` 频域写成 `freq`（应为 `plist`）。
  4. `comsol_plot` 未实现 `NO_SOLUTION_DATA` 承诺（清数据后 COMSOL 仍“成功”导出空图）、`dataset` 不支持 label；新增 `_plot_dataset_missing` 三态判定、`_resolve_dataset_tag`、异常映射与 `img_mcp` 说明。
  5. `comsol_material` 无法绑定域（diagnose 却提示用它修）；新增 `selection` / `named_selection`（create/update、互斥、命名选择须已存在），`list` 返回 `domains` 并复用 10 个 `_MATERIAL_KEYS`。
  6. `entity_dim` 文档 2D/3D 混淆；改为随几何维度变化的准确说明，并在 `create` 前校验 box 长度/类型/condition/维度，失败不留空选择节点。
  7. 全新网格直接改 size 后 `build` 出 0 单元（COMSOL 不自动建默认操作）；`size` 只改尺寸，`build` 时若无网格操作按维度补建 `FreeTri`/`FreeTet`。
  8. `comsol_study` 省略 `study` 时取第一个研究并返回 `study_label`；`update/set` 漏传属性报 `INVALID_ARGUMENT`。
  9. 结构化错误补齐：`MODEL_STALE` / `MODEL_AMBIGUOUS` / `CLIENT_DISCONNECTED` 异常类；`ValueError→INVALID_ARGUMENT`、`FileNotFoundError→FILE_NOT_FOUND` 兜底；`comsol_save` 超时返回 `TASK_TIMEOUT/ok=null/save_succeeded=null`；`comsol_python` 保留 traceback、暴露 `jpype`、刷新状态 best-effort（失败标记 `unverified`）；`comsol_inspect` 返回 `problems`。
  10. 其它：`comsol_geometry` 显式新几何 tag 会创建、布尔 `input/input2` 接受单个 tag 字符串；`comsol_start` 端口校验；`version=true` 自动文件名 slug；非 Worker 工具刷新空闲计时并写入契约；`recent_tasks.operation` 统一 `comsol_*`；注解修正（report/screenshot 非幂等、python open-world）并给出 27 工具完整矩阵（`docs/STABILITY.md`）。
  11. 文档/CI：README 中英 0.8.1 说明与兼容性提示；STABILITY/VALIDATION/MESH-GUIDE/MODELING-CHEATSHEET/SELF-CHECK 同步；`dev` 补 `PyYAML`；CI 改为 ubuntu-latest + windows-latest 矩阵，`pip install -e .` + ruff + compileall + 离线 unittest。

## 轮次记录

### 第一轮：`round-1-request.md` → `round-1-response.md` / `round-1-run.json`

- 运行 ID：`ARL-c239636f-74a3-495a-9c42-653281d50168`，候选 `5780405`（第一轮时的 0.8.1 候选）。
- 结论：**CHANGES_REQUESTED**：P1 F-001（`comsol_save` 超时应区分“任务可能仍在执行”与确定失败）；P2 F-002..F-013（dimension 文案、plot 三态、mesh 默认操作时机、material 作用域校验、错误码兜底、部分修改原子性、study 默认目标、注解矩阵、python 刷新失败、空闲计时契约、CI 未实跑、测试优先级）；P3 F-014（README 兼容性提示）。
- 说明：该回复在 `next_optimizations` 处被截断（`validate-review.cjs` 报 `SCHEMA_ERROR`），原始回复完整保留；findings 与 verdict 完整可读，人工按 findings 处理。

### 第二轮：`round-2-request.md` → `round-2-response.md` / `round-2-run.json`

- 运行 ID：`ARL-4a928e9c-c81a-4d31-9ce2-f98475d0ea0e`，候选 `2db0d18`。
- `validate-review.cjs`：`VALID_REVIEW`，`exit=0`，`decision=APPROVE`。
- 关闭情况：
  - **F-001 已关闭**：`TaskTimeout` 返回 `TASK_TIMEOUT/ok=null/save_succeeded=null`，新增真实 Worker 延迟保存测试（超时后任务继续并成功写文件，`recent_tasks=succeeded`）。
  - F-003/F-004/F-005/F-002/F-008/F-010/F-011/F-014 达到本轮验收标准（F-004 采用“size 不创建操作、build 按需补默认操作”，经真实 COMSOL 验证 2D/3D/FreeQuad）。
  - F-006/F-007/F-013 部分采纳或延期为后续（兜底错误码迁移专用异常、多步修改补偿、协议层/故障注入测试），不作为 0.8.1 阻断。
  - F-012：双平台 CI 配置合理但 **GitHub Actions 尚未实际运行**，发布记录不得声称 CI 已通过。
- 非阻断遗留（P2/P3）：export/plot 幂等语义复核、`comsol_eval` 是否修改结果树、`unverified` 状态的后续强制复验、dataset 省略时绘图组实际数据来源、多数据集混合有效性、错误维度材料绑定、单调时钟等。

## 验证证据

- 离线：`python -B -m unittest discover -s tests -p "test_*.py"` → **65 tests OK**；`ruff check comsol_mcp tests examples` 通过；`compileall` 通过。
- 真实 COMSOL 6.4 专项：
  - `live_verify_081.py`：42 项全部通过（1D point `dimension=0`、Frequency `plist`、plot label/`NO_SOLUTION_DATA`、diagnose general、material selection/named_selection、selection 校验、`jpype` 等）。
  - `live_verify_round2.py`：12 项全部通过（`size` 不建操作、`size+properties→build` 68 单元、`size→FreeQuad→build` 100 单元且无 FreeTri、3D `FreeTet` 2423 单元、material 互斥/存在性校验）。
- 最终候选全量回归（11/11 PASS，exit=0，脚本尾部 `all checks passed`）：
  - offline unittest 2.5s、ruff 0.2s、smoke_test 45.4s、modeling_test 45.6s、full_test 54.3s、edge_test 35.9s、mesh_test 37.2s、boolean_test 35.3s、stability_test 49.8s、validate_test 65.7s、example `plate_with_holes.py` 49.3s。
- 回归插曲：第一轮修复中曾把 mesh `level` 改为 `autoMeshSize`，全量回归 `mesh_test` 发现“已 build 网格再改 level 不生效（312→312）”；改回 `feat.set('hauto', JInt)` 并保留 build 默认操作后通过。

## GPT 建议的下一步优化（按优先级，均未在 0.8.1 实施）

1. 统一长任务生命周期与结果确认：把保存超时语义推广到 solve/sweep/mesh build/export/report，统一 queued/running/succeeded/failed 与安全重试条件（medium）。
2. 统一模型引用解析与修改后确认：组件/几何/研究/数据集 tag·label 解析、重复 label/错误维度/失效引用/歧义，响应明确实际作用对象（medium）。
3. 补齐 MCP 协议级测试与真实工作流回归矩阵：双平台 CI 实际运行、真实 MCP 客户端 schema/注解/结构化响应测试、多材料热传导/自定义网格/瞬态/频域扫描/清数据重算等流程（low）。
4. 统一后处理数据语义与长扫描交付：datasets/eval/plot/export/report 对数据集、解编号、扫描点、单位的解析一致；大扫描输出文件与摘要而非全部数值（medium）。
5. 完善桌面共享与自动化状态同步：人工 GUI 操作导致引用/缓存失效时的限制与重验、共享结束恢复流程，结合 `unverified` 状态（medium）。

## 未验证 / 限制

- GitHub Actions（ubuntu-latest / windows-latest）配置尚未实际运行；推送后应检查首次 CI 结果。
- 真实 Desktop 锁冲突未复现（沿用 `stability-2026-12` 的未验证声明）；`SAVE_LOCKED` 仍是分类兜底。
- 未做真实 MCP 客户端传输层验证；未做多步修改中途失败的补偿清理；未实测错误维度材料命名选择在 COMSOL 中的行为。
- 本轮未推送远端、未创建 `v0.8.1` tag 或 release；发布需另行授权。
