# 1D 传输线与四分之一波长变换器

这份笔记记录用 COMSOL `Transmission Line` 接口建 1D 四分之一波长变换器时踩过的坑，以及对应的 MCP 用法。

## 模型结构

- 1D 几何，两段传输线：`d1` 和 `d2 = lda2/4`
- `Transmission Line (tl)` 接口
  - `Transmission Line Equation 1`：域 1，`L1` / `C1`
  - `Transmission Line Equation 2`：域 2，`L2` / `C2`
  - `Lumped Port 1`：point 1，`Zref = Z1`
  - `Terminating Impedance 1`：point 3，`ZL = ZL`
  - 默认 `Open Circuit` 可保留，显式端口/终端会覆盖两端
- 频域研究 + `d2` 参数扫描：`0.02, 0.022222, 0.025, 0.033333 m`
- 1D 线图：`abs(V)` vs `x`，四条 d2 曲线

## 参数

```text
f0   1[GHz]
L1   250[nH/m]
C1   100[pF/m]
Z1   sqrt(L1/C1)
lda1 1/f0/sqrt(L1*C1)
d1   lda1
ZL   4*Z1
Z2   sqrt(Z1*ZL)
C2   C1
L2   C2*Z2^2
lda2 1/f0/sqrt(L2*C2)
d2   lda2/4
hmax d2/10
df   500[MHz]
fstep 10[MHz]
```

## MCP 建法

### 几何

1D `Interval` 不是 `left/right`，而是 `left` + `len`；要一次生成两段域，用坐标列表：

```text
comsol_geometry(
  action="create", dimension=1, tag="i1", feature_type="Interval",
  properties={"specify": "coord", "coord": ["0", "d1", "d1+d2"]},
)
comsol_geometry(action="run", dimension=1)
```

结果：2 个域、3 个点/边界。1D 几何不需要 `Form Union`（也不支持手动创建）。

### 物理场

```text
comsol_physics(action="add_interface", physics_type="TransmissionLine", tag="tl")
```

默认已有 `tle1`、`oc1`、`init1`、`dcont1`。建 `tle2` 时选域 2；默认 `tle1` 会自动落到域 1（不要手动改它的选择，默认选择不可编辑）：

```text
comsol_physics(action="add_feature", physics="tl",
  feature_type="TransmissionLineEquation", tag="tle2",
  dimension=1, selection=[2], properties={"L": "L2", "C": "C2"})
```

端口/终端是 **point** 特征（`dimension=0`）：

```text
comsol_physics(action="add_feature", physics="tl", feature_type="LumpedPort",
  tag="port1", dimension=0, selection=[1],
  properties={"PortName": "1", "PortExcitation": "on", "Zref": "Z1"})

comsol_physics(action="add_feature", physics="tl", feature_type="TerminatingImpedance",
  tag="tl1", dimension=0, selection=[3], properties={"ZL": "ZL"})
```

### 网格

1D 网格必须有 **Edge** 特征，否则 `getNumElem()` 为 0：

```text
comsol_mesh(action="build")
comsol_mesh(action="add", feature_type="Edge", tag="edg1",
  selection=[1, 2], entity_dim=1)
comsol_mesh(action="build")
```

全局 `Size` 的 `hmax` 用 `hmax = d2/10`。

### 研究

Frequency 步的频率属性是 **`plist`**，不是 `freq`：

```text
comsol_study(action="create", study="std1", study_type="Frequency",
  properties={"plist": "f0"})
comsol_sweep(parameters=["d2"], values=["0.02 0.022222 0.025 0.033333"])
comsol_solve()
```

`d2` 参数扫描会生成多个参数化解（`d2=...`）。

### 1D 线图

`comsol_plot` 现在自动识别 1D，创建 `PlotGroup1D` + `LineGraph`，x 轴用 `x`：

```text
comsol_plot(expression="abs(V)", dataset="dset2",
  file="out/四分之一波长变换器_结果.png")
```

- `dataset="dset2"` 显示所有 d2 参数解；默认 `dset1` 通常只有一条。
- 返回 `curves` 表示曲线数量（这次是 4）。
- 线图必须绑定域选择，工具会自动选全部 1D 域。

### S11 曲线

S 参数变量是 **`tl.S11` / `tl.S11dB`**（裸 `S11` 未定义）。要画 S11 随 d2 变化：

```text
结果 > 1D 绘图组 > 全局（Global）
  y 轴表达式：tl.S11dB
  x 轴数据：表达式，表达式填 d2
```

模型里已建好 `S11 vs d2`，d2=0.025 m 时约 -124 dB。

### Smith 圆图

用 `SmithGroup` + `ReflectionGraph`：

```text
pg = result.create("pg_smith", "SmithGroup")
ref = pg.create("ref1", "ReflectionGraph")
ref.set("expr", "tl.S11")
pg.set("data", "dset2")
pg.run()
```

当前模型是 1 GHz 下 4 个 d2 点的反射系数；老师那种“按频率着色”的 Smith 图还需要额外做频率扫描（`plist=range(f0-df,fstep,f0+df)`）。

## 已踩的坑

1. `Interval` 的 `specify` 只能是 `coord` 或 `len`；写 `length` 会报“属性值无效”。
2. `left` + `len` 只能建一段；两段要用 `coord` 坐标列表。
3. 1D 几何没有可手动创建的 `FormUnion`。
4. 默认 `tle1` 的选择不可编辑；添加 `tle2` 选域 2 后，`tle1` 会自动保留域 1。
5. 1D 网格缺 `Edge` 特征时，`mesh.run()` 不报错但单元数为 0。
6. Frequency 步用 `plist`；写 `freq` 会报未知属性。
7. `LineGraph` 默认 `xdata=arc`、`xdataexpr=V`，会画出空图；必须设为 `xdata=expr`、`xdataexpr=x`，并绑定域。
8. 参数化解要选 `dset2`；默认 `dset1` 只有一条曲线。
9. `S11` 不是裸变量；用 `tl.S11` / `tl.S11dB`。Global 图默认 X 轴是频率（x=1），画 S11-vs-d2 要设 `xdata=expr`、`xdataexpr=d2`。
10. 同一个 `.mph` 被加载两次时保存会报“文件已被其他模型锁定”；另存新文件名。

## 结果

- 90 个 1D 单元
- 4 个 d2 参数解
- 4 条 `abs(V)` 曲线
- 模型/图片在 `out/` 和 `D:\BaiduNetdiskDownload\`
