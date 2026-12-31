# 建模操作速查

基于 COMSOL 6.4 实测，配套 `comsol_*` 工具。作业时按这个顺序走。

## 0. 标准流程

```
参数 → 几何 → 选择 → 材料 → 物理场 → 边界条件 → 网格 → 研究 → 求解 → 结果
```

每一步都可以随时 `comsol_inspect` 确认标签，`comsol_diagnose` 检查缺什么。

## 1. 参数

```
comsol_params(values={
    "L": "0.1[m]",
    "R": "0.02[m]",
    "T_hot": "373.15[K]"
})
```

- 值必须带单位或纯数字；带单位的参数在后续引用时直接写 `L`。
- 参数改名后所有引用都会断，改名前先 `comsol_inspect` 看引用位置。

## 2. 几何

### 2D

| 形状 | feature_type | 关键属性 |
|---|---|---|
| 矩形 | `Rectangle` | `size=[w,h]`, `pos=[x,y]` |
| 圆 | `Circle` | `r`, `pos` |
| 多边形 | `Polygon` | `x=[...]`, `y=[...]`（自动闭合） |

### 3D

| 形状 | feature_type | 关键属性 |
|---|---|---|
| 长方体 | `Block` | `size=[x,y,z]`, `pos` |
| 圆柱 | `Cylinder` | `r`, `h`, `pos`, `axis` |
| 球 | `Sphere` | `r`, `pos` |

### 布尔运算

```
# A - B（打孔）
comsol_geometry(action="create", feature_type="Difference", tag="dif1",
                properties={"input": ["blk1"], "input2": ["cyl1"]})

# A ∪ B（合并）
comsol_geometry(action="create", feature_type="Union", tag="uni1",
                properties={"input": ["blk1", "blk2"]})

# 交集
comsol_geometry(action="create", feature_type="Intersection", tag="int1",
                properties={"input": ["blk1"], "input2": ["blk2"]})
```

`input` 是被操作对象，`input2` 是减去的对象（仅 Difference/Intersection）。
工具会自动把这两个键写到 selection，不会当成普通属性。

### 构建

```
comsol_geometry(action="run")
```

返回 `domains` / `boundaries`，边界编号从这里开始数。

## 3. 选择

### 按坐标（适合初建）

```
comsol_geometry(action="create_selection", tag="sel_top", selection_type="Box",
                 entity_dim=2,
                 box=[xmin,xmax,ymin,ymax,zmin,zmax])
```

- 2D 可只给 4 个数，工具自动补 z。
- 域选择 `entity_dim=3`，面 `2`，边 `1`。
- 默认 `condition` 按维度自动选：域用 `intersects`，面/边用 `inside`。

### 按编号（适合参数化）

```
comsol_physics(action="update_feature", physics="ht", tag="temp_hot",
               selection=[3])
```

**重要**：改了几何尺寸后，按坐标的选择会失效（entities 变成空），求解直接失败。
参数化模型要么用边界编号，要么每次改尺寸后重建选择。

## 4. 材料

```
comsol_material(action="create", preset="copper", tag="mat1")
comsol_material(action="create", properties={"thermalconductivity": "0.6[W/(m*K)]",
                                             "density": "1000[kg/m^3]"})
```

预设：`copper` / `aluminum` / `steel` / `silicon` / `water` / `air`。
自定义属性直接写 COMSOL 的属性名，带单位。

## 5. 物理场

```
comsol_physics(action="add_interface", physics_type="HeatTransfer", tag="ht")
```

常用类型：

| 物理场 | physics_type |
|---|---|
| 传热 | `HeatTransfer` |
| 固体力学 | `SolidMechanics` |
| 层流 | `LaminarFlow` |
| 静电 | `Electrostatics` |
| 压力声学 | `PressureAcoustics` |

### 边界/域条件

```
comsol_physics(action="add_feature", physics="ht",
               feature_type="TemperatureBoundary", tag="temp1",
               named_selection="sel_top",
               properties={"T0": "373.15[K]"})
```

| 物理场 | 条件 | 属性 |
|---|---|---|
| 传热 | `TemperatureBoundary` | `T0` |
| 传热 | `HeatFluxBoundary` | `q0` |
| 传热 | `ConvectiveHeatFlux` | `h`, `Text` |
| 传热 | `HeatSource`（域） | `Q0` |
| 结构 | `Fixed` | 无 |
| 结构 | `BoundaryLoad` | `Fx/Fy/Fz` 或 `perarea` |
| 流动 | `InletBoundary` | `U0` |
| 流动 | `OutletBoundary` | `p0` |
| 静电 | `Ground` | 无 |
| 静电 | `Terminal` | `V0` 或 `Q0` |

特征维度自动推断：3D 边界=2，2D 边界=1。

## 6. 网格

```
comsol_mesh(action="size", level=5)
comsol_mesh(action="build")
```

- level 1–9（1 最细，5 正常）。
- 局部细化、边界层、FreeQuad/Map 见 [MESH-GUIDE.md](MESH-GUIDE.md)。

## 7. 研究

```
comsol_python(code="java.study().create('std1').create('stat', 'Stationary')\n'ok'")
```

| 类型 | 创建方式 |
|---|---|
| 稳态 | `create('stat', 'Stationary')` |
| 瞬态 | `create('time', 'Transient')` + `set('tlist', '0 1 2 5')` |
| 特征频率 | `create('eig', 'Eigenfrequency')` |
| 参数扫描 | `comsol_study(action="sweep_add", parameters=["T_hot"], values=["350 365 380"])` |

## 8. 求解与结果

```
comsol_solve()                       # 前台，长任务用 background=true
comsol_results(action="eval", expression="T", unit="degC")   # min/max/mean
comsol_results(action="plot", expression="T", unit="degC")   # 导出 PNG
comsol_results(action="export", expression="T", file="out/T.csv")  # 带 x/y/z 坐标
```

## 9. 常见失败与处理

| 现象 | 原因 | 处理 |
|---|---|---|
| 求解报"未定义材料属性 k" | 没加材料 | `comsol_material` |
| 求解报"找不到解/不收敛" | 边界选择空了 | `comsol_geometry(action="list_selections")` 检查 entities |
| 温度全场等于初值 | 没有有效边界条件 | 同上 |
| 改参数后结果没变 | 几何/网格没重建 | `comsol_geometry(action="run")` + `comsol_mesh(action="build")` |
| 布尔报"必须提供输入对象" | 用了 `properties.input` 直接 set | 工具已修复，用 `input`/`input2` 键 |
| 网格生成 0 单元 | 几何没 run | `comsol_geometry(action="run")` |
