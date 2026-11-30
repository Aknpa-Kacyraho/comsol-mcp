# COMSOL 网格指南

面向课程学习和作业，配套 `comsol_mesh` 工具。所有结论都在 COMSOL 6.4 上实测过。

## 1. 网格是怎么组织的

一个组件下可以有多个网格序列（`mesh1`、`mesh2`），每个序列是一串**特征**：

```
mesh1
├── size        全局尺寸（默认存在，tag 固定为 size）
├── size1       局部尺寸（可选，按边/面/域）
├── bl1         边界层（可选）
│   └── blp1    边界层属性（层数、拉伸、首层厚度）
├── ftri1       自由三角形（2D）或 ftet1 自由四面体（3D）
└── map1        映射网格（结构化）
```

顺序很重要：**尺寸和分布特征必须在网格操作之前**，否则不生效。
工具会自动把新加的 `Size` / `Distribution` 移到第一个网格操作前面。

## 2. 尺寸设置

### 预定义尺寸（最常用）

`level` 取 1–9，1 最细、5 正常、9 最粗：

| level | 名称 | 相对单元数 |
|---|---|---|
| 1 | Extremely fine | 最多 |
| 3 | Fine | 约 3 倍于 5 |
| 5 | Normal | 基准 |
| 7 | Coarse | 约 1/3 |
| 9 | Extremely coarse | 最少 |

```
comsol_mesh(action="size", level=3)
comsol_mesh(action="build")
```

实测 0.1×0.2 的 2D 矩形：level 5 → 312 单元，level 3 → 950 单元。

### 自定义参数

```
comsol_mesh(action="size", properties={
    "hmax": 0.005,     # 最大单元尺寸
    "hmin": 0.0005,    # 最小单元尺寸
    "hgrad": 1.3,      # 最大增长率（越小越均匀，默认 1.5）
    "hcurve": 0.4      # 曲率分辨率（越小越贴合曲面，默认 0.6）
})
```

设了这些参数会自动把 `custom` 打开，覆盖预定义尺寸。

## 3. 网格类型

### 2D

| 类型 | 适用场景 | 质量特点 |
|---|---|---|
| `FreeTri` | 任意形状，默认 | 灵活，质量 0.7–0.9 常见 |
| `FreeQuad` | 希望四边形单元 | 质量算法不同，0.3–0.9 |
| `Map` | 规则矩形/可映射区域 | 结构化，质量通常 1.0 |

### 3D

| 类型 | 适用场景 |
|---|---|
| `FreeTet` | 任意形状，默认 |
| `Sweep` | 拉伸体、管、柱（先划源面再扫掠） |
| `Map` | 规则六面体区域 |

切换类型要删掉旧的网格操作：

```
comsol_mesh(action="remove", tag="ftri1")
comsol_mesh(action="add", feature_type="FreeQuad", tag="fq1")
comsol_mesh(action="build")
```

## 4. 局部细化

给某条边、某个面加密：

```
comsol_mesh(
    action="add",
    feature_type="Size",
    tag="size_edge",
    selection=[1],          # 边编号
    entity_dim=1,           # 1=边，2=面，3=域
    properties={"custom": "on", "hmax": 0.002}
)
comsol_mesh(action="build")
```

实测：全局 950 单元，边 1 局部细化后 1957 单元，边界附近明显变密。

想按坐标找边/面，先用 `comsol_selection` 建 Box 选择，再把选择绑到 Size 上
（Size 的 selection 目前支持编号；命名选择需要用 `comsol_python` 绑定）。

## 5. 边界层

流体、传热、电磁的壁面附近通常要边界层网格：

```
comsol_mesh(action="add", feature_type="BndLayer", tag="bl1")
comsol_mesh(
    action="add",
    feature_type="BndLayerProp",
    tag="blp1",
    parent="bl1",            # 挂在 BndLayer 下
    selection=[1, 2, 3, 4],  # 哪些边界
    entity_dim=1,            # 2D 边界=1，3D 边界=2
    properties={
        "blnlayers": 5,      # 层数
        "blstretch": 1.2,    # 每层厚度增长因子
        "inittype": "blhmin",# 用首层厚度控制
        "blhmin": 0.001      # 首层厚度
    }
)
comsol_mesh(action="build")
```

注意：首层太薄会产生极低质量单元（实测 `blhmin=0.002` 时最小质量 0.0014），
但边界层单元本来就是细长的，质量低不一定代表算不准。看平均质量和求解结果更可靠。

## 6. 质量与统计

```
comsol_mesh(action="stats")
```

返回：

```json
{
  "elements": 1957,
  "vertices": 1059,
  "min_quality": 0.7571,
  "mean_quality": 0.9679,
  "max_growth": 2.019
}
```

判断标准（经验）：

| 指标 | 好 | 一般 | 需要检查 |
|---|---|---|---|
| 最小质量 | > 0.3 | 0.1–0.3 | < 0.01 |
| 平均质量 | > 0.8 | 0.6–0.8 | < 0.5 |
| 最大增长率 | < 2 | 2–5 | > 10 |

质量差常见原因：几何尖角、过小的 `hmin`、边界层首层太薄、局部尺寸突变。

## 7. 网格独立性

作业常要求证明"网格足够密，结果不再变"。流程：

1. 用 level 8、6、5、4 各划一次网格；
2. 每次求解同一个目标量（如最高温度、最大应力）；
3. 记录目标量，算相邻两级的相对变化；
4. 变化小于 1–2% 时可认为收敛。

工具层面就是循环：

```
comsol_mesh(action="size", level=8) → comsol_mesh(action="build") → comsol_solve() → comsol_eval("T")
... 换 level 6/5/4 重复
```

## 8. 常见问题

**改了尺寸但单元数没变**
：只改了 `size` 特征没重新 `build`；或者尺寸特征被放在了网格操作之后。

**Map 网格报错**
：区域不是可映射的四边形/六面体，或者角点选择不对。Map 只适合规则区域。

**边界层网格把域吃掉了**
：`blhmin × 层数` 超过了局部几何厚度，减小首层厚度或层数。

**质量分布很宽**
：用 `hgrad` 限制增长率（如 1.2），或在突变处加局部 Size。

**3D 扫掠找不到源面**
：源面和目标面必须是一对一映射的；先在一个端面划网格，再 Sweep。

## 9. 工具速查

| 操作 | 调用 |
|---|---|
| 看特征树和统计 | `comsol_mesh(action="list")` |
| 生成网格 | `comsol_mesh(action="build")` |
| 全局细化 | `comsol_mesh(action="size", level=3)` |
| 自定义尺寸 | `comsol_mesh(action="size", properties={...})` |
| 加网格类型 | `comsol_mesh(action="add", feature_type="FreeQuad")` |
| 局部细化 | `comsol_mesh(action="add", feature_type="Size", selection=[1], entity_dim=1)` |
| 边界层 | `comsol_mesh(action="add", feature_type="BndLayer")` + `BndLayerProp` |
| 删除特征 | `comsol_mesh(action="remove", tag="ftri1")` |
| 只看统计 | `comsol_mesh(action="stats")` |
