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

### 3D 实测：R=0.03 m、H=0.1 m 的圆柱

| 网格 | 单元数 | 最小质量 | 平均质量 |
|---|---|---|---|
| FreeTet level 6 | 1343 | 0.288 | 0.725 |
| FreeTet level 5 | 4524 | 0.220 | 0.703 |
| FreeTet level 4 | 9165 | 0.260 | 0.694 |
| FreeTet level 3 | 27808 | 0.253 | 0.681 |
| Sweep hex 5 层 | 225 | 0.343 | 0.511 |
| **Sweep hex 10 层** | 450 | **0.589** | **0.866** |
| Sweep hex 20 层 | 900 | 0.523 | 0.767 |
| Sweep hex 40 层 | 1800 | 0.315 | 0.462 |
| Sweep hex level 6、10 层 | 210 | 0.623 | 0.791 |
| Sweep hex level 4、10 层 | 600 | 0.509 | 0.820 |
| **Sweep prism 10 层** | 880 | **0.693** | **0.866** |

结论：

- **六面体质量最高**，但层数要和源面单元尺寸匹配。H=0.1、底面边长约 0.01 时，10 层（层高 0.01）最佳；5 层单元太扁、40 层太薄，质量都下降。
- **棱柱（prism）质量最好**，圆形截面天然适合「三角形源面 + 扫掠」。
- 四面体最灵活，但圆柱曲面上最小质量只有 0.22–0.29，加密改善有限。
- `FreeHex` 在纯 CAD 实体上不可用（报「在这个情景中不能创建本操作」），需要导入网格或改用 Sweep。

用工具调用：

```
comsol_mesh(action="add", feature_type="Sweep", tag="swe1",
            selection=[3], entity_dim=2, selection_name="sourceface",
            properties={"element": "hex"})      # 或 "prism"
comsol_mesh(action="add", feature_type="Distribution", tag="dis1",
            parent="swe1", properties={"numelem": 10})
comsol_mesh(action="build")
```

源面选一个端面（圆柱底面是边界 3），扫掠方向自动指向对面。

用 `comsol_python` 时的两个坑：选择名是 `sourceface`（不是 `face`），
单元类型属性是 `element`（不是 `elemtype`）：

```python
swe.selection('sourceface').set([3])
swe.set('element', 'hex')
d = swe.create('dis1', 'Distribution')
d.set('numelem', jpype.JInt(10))
```

### 2D 映射网格与边组（EdgeGroup）

映射网格要求域是**四边拓扑**。5 边域（如矩形挖 1/4 圆）必须把两条物理边合并成一条逻辑边，
不同的合并方式会生成完全不同的网格。

实测：10×6 矩形，左下挖 R=3 的 1/4 圆。边编号：左 1、上 2、下 3、右 4、弧 5。

| 边组（4 条逻辑边） | 单元 | 最小质量 | 平均质量 | 形态 |
|---|---|---|---|---|
| 弧 \| 下 \| 左 \| 上+右（默认） | 264 | 0.073 | 0.479 | 左下向右上放射 |
| 弧+左 \| 上 \| 右 \| 下 | 195 | 0.0014 | 0.700 | 左侧针状扭曲 |
| 弧+下 \| 左 \| 上 \| 右 | 171 | 0.0086 | 0.750 | 右下细长拉伸 |
| 弧 \| 下+左 \| 上 \| 右 | 失败 | — | — | 几何拓扑无效 |

结论：

- **边组决定映射拓扑**：只改「弧和谁合并」，单元数从 264 变成 195/171，走向完全变样。
- **圆弧不要和直边合并**：弧+左最小质量只有 0.0014，单元被压成针状。
- **不是任意分组都合法**：下+左合并直接报「几何拓扑无效」。
- 这种 5 边带圆弧的域，映射网格质量都很差（0.0014–0.073）。正确做法是先用
  `Partition Domains` 切成四边形块再映射，或改用 `FreeQuad`/`FreeTri`。

API：

```python
mapf = mm.create('map1', 'Map')
mapf.selection().geom('geom1', jpype.JInt(2))
mapf.selection().set([1])
eg = mapf.create('eg1', 'EdgeGroup')    # 四条逻辑边，属性 edge1..edge4
eg.selection('edge1').set([5])          # 弧
eg.selection('edge2').set([3])          # 下
eg.selection('edge3').set([1])          # 左
eg.selection('edge4').set([2, 4])       # 上+右合并
mm.run()
```

注意：`Map` 没有命名选择（`selection('domain')` 会报未知属性），必须用
`selection().geom(...)` + `set(...)`。`EdgeGroup` 的四个选择名是 `edge1`–`edge4`。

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

想按坐标找边/面，先用 `comsol_geometry(action="create_selection")` 建 Box 选择，再把选择绑到 Size 上
（Size 的 selection 目前支持编号；命名选择需要用 `comsol_python` 绑定）。

### 案例：矩形中心圆加密

0.1×0.1 的矩形，中心 R=0.02 的圆，要求圆内细、远离圆逐渐变粗。

1. 画矩形和圆（圆在矩形内会自动分成 2 个域）；
2. 全局尺寸设粗：`comsol_mesh(action="size", level=6)`；
3. 用 Box 选择圆心域，给它单独加 Size：

```
comsol_geometry(action="create_selection", tag="sel_core", selection_type="Box",
                 entity_dim=2, box=[0.04, 0.06, 0.04, 0.06])
comsol_mesh(action="add", feature_type="Size", tag="size_core",
            selection=[2], entity_dim=2,
            properties={"custom": "on", "hmax": 0.002,
                        "hmin": 0.0005, "hgrad": 1.2})
comsol_mesh(action="build")
```

Box 选择域时 `condition` 用 `intersects`（默认），用 `inside` 会选不到跨出框的圆。

实测（`hgrad=1.2`，平均三角形最长边）：

| 圆内 hmax | 总单元 | 圆内边长 | 3R 外边长 | 最小质量 | 平均质量 |
|---|---|---|---|---|---|
| 0.004 | 644 | 0.0037 | 0.0097 | 0.785 | 0.959 |
| 0.002 | 1880 | 0.0018 | 0.0091 | 0.652 | 0.952 |
| 0.001 | 5642 | 0.0009 | 0.0092 | 0.538 | 0.964 |

圆内尺寸缩小 4 倍，总单元从 644 涨到 5642，远处尺寸几乎不变（约 0.009），
说明局部细化不会把整个模型一起拖慢。

只希望在圆周附近加密、圆内中心不必那么细时，把 Size 选到圆边界
（`entity_dim=1`）而不是圆域，靠 `hgrad` 向外扩散即可。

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
comsol_mesh(action="size", level=8) → comsol_mesh(action="build") → comsol_solve() → comsol_results(action="eval", expression="T")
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
