# 1D 传输线与四分之一波长变换器

记录用 COMSOL `Transmission Line` 接口建 1D 四分之一波长变换器时踩过的坑，以及对应的 MCP 用法。

## 最终模型结构（对齐老师）

- 1D 几何，两段传输线：`d1` 和 `d2 = lda2/4`
- `Transmission Line (tl)` 接口
  - `Transmission Line Equation 1`：域 1，`L1` / `C1`
  - `Transmission Line Equation 2`：域 2，`L2` / `C2`
  - `Lumped Port 1`：point 1，`PortName=1`，`Zref=Z1`，`PortExcitation=on`
  - `Lumped Port 2`：point 3，`PortName=2`，`Zref=ZL`，`PortExcitation=off`
  - 默认 `Open Circuit` 保留；两个显式端口覆盖两端
- `单频点研究 std1`：Frequency + `d2` 参数扫描
- `扫频研究 std2`：Frequency `range(f0-df,fstep,f0+df)` + `PortName` 参数扫描
- 结果：`一维绘图组 1 (pg1)` 的 `全局 1 (glob1)` 画 `tl.S11dB` / `tl.S21dB` vs freq
- 模型里没有额外物理场/研究/自定义图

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

1D `Interval` 的 `specify` 用 `coord`，坐标列表一次生成两段：

```text
comsol_geometry(
  action="create", dimension=1, tag="i1", feature_type="Interval",
  properties={"specify": "coord", "coord": ["0", "d1", "d1+d2"]},
)
comsol_geometry(action="run", dimension=1)
```

结果：2 个域、3 个点。1D 几何没有可手动创建的 `FormUnion`。

### 物理场

```text
comsol_physics(action="add_interface", physics_type="TransmissionLine", tag="tl")
```

默认 `tle1` 会自动落在域 1；不要手动改它的选择（不可编辑）。添加 `tle2` 选域 2：

```text
comsol_physics(action="add_feature", physics="tl",
  feature_type="TransmissionLineEquation", tag="tle2",
  dimension=1, selection=[2], properties={"L": "L2", "C": "C2"})
```

端口是 **point** 特征（`dimension=0`）：

```text
comsol_physics(action="add_feature", physics="tl", feature_type="LumpedPort",
  tag="port1", dimension=0, selection=[1],
  properties={"PortName": "1", "PortExcitation": "on", "Zref": "Z1"})

comsol_physics(action="add_feature", physics="tl", feature_type="LumpedPort",
  tag="port2", dimension=0, selection=[3],
  properties={"PortName": "2", "PortExcitation": "off", "Zref": "ZL"})
```

### 网格

1D 网格必须加 `Edge` 特征，否则单元数为 0：

```text
comsol_mesh(action="build")
comsol_mesh(action="add", feature_type="Edge", tag="edg1",
  selection=[1, 2], entity_dim=1)
comsol_mesh(action="build")
```

### 研究

Frequency 步频率属性是 `plist`，不是 `freq`：

```text
comsol_study(action="create", study="std1", study_type="Frequency",
  properties={"plist": "f0"})
comsol_study(action="sweep_add", parameters=["d2"], values=["0.02 0.022222 0.025 0.033333"])
comsol_solve()
```

扫频研究用第二个 Frequency 步：

```text
comsol_study(action="create", study="std2", study_type="Frequency",
  properties={"plist": "range(f0-df,fstep,f0+df)"})
```

### 端口扫描（S21 必须）

两个 Lumped Port 还不足以得到 S21；要打开端口扫描，并用 `PortName` 参数逐个激发：

```python
q = java.modelNode("comp1").physics("tl").prop("PortSweepSettings")
q.set("useSweep", True)          # 需要 jpype.JBoolean
q.set("PortParamName", "PortName")
java.param().set("PortName", "1")  # 值由 Parametric 覆盖

# std2 下加 Parametric：pname=["PortName"], plistarr=["1 2"]
```

没有端口扫描时 `tl.S11` 有值，但 `tl.S21` 未定义。

### S11/S21 vs 频率

用 `Global` 图（不是 `LineGraph`），绑定端口扫描产生的最新 dataset（如 `dset4`）：

```text
结果 > 1D 绘图组 > 全局（Global）
  y 轴表达式：tl.S11dB, tl.S21dB
  data：dset4（端口扫描解）
  x 轴：solution（frequency）
```

模型里已建好 `pg1`，图例手动设为 `S11` / `S21`。

### 1D 场量线图

`comsol_results(action="plot")` 支持 1D 线图（`PlotGroup1D` + `LineGraph`，x 轴用 `x`）：

```text
comsol_results(action="plot", expression="abs(V)", dataset="dset2")
```

它用于场量；S11/S21 是全局量，要用上面的 `Global` 图。

## 已踩的坑

1. `Interval` 的 `specify` 只能是 `coord` 或 `len`；写 `length` 会报“属性值无效”。
2. `left` + `len` 只能建一段；两段要用 `coord` 列表。
3. 1D 几何没有可手动创建的 `FormUnion`。
4. 默认 `tle1` 选择不可编辑；加 `tle2` 选域 2 后它会保留域 1。
5. 1D 网格缺 `Edge` 时 `mesh.run()` 不报错但单元数为 0。
6. Frequency 步用 `plist`；写 `freq` 会报未知属性。
7. `LineGraph` 默认 `xdata=arc`、`xdataexpr=V`，会空图；必须 `xdata=expr`、`xdataexpr=x` 并绑定域。
8. 两个端口时 S21 仍需 `PortSweepSettings.useSweep` + `PortName` 参数扫描；否则 `tl.S21` 未定义。
9. 端口扫描结果在最后一个 dataset（如 `dset4`），S11/S21 图绑错 dataset 会没有曲线。
10. 同一个 `.mph` 被加载两次时保存会报“文件已被其他模型锁定”；另存新文件名。

## 结果

- 90 个 1D 单元
- 4 个 d2 参数解 + 2 个端口扫描解
- S11 在 1 GHz 附近 dips 到约 -123 dB；S21 接近 0 dB
- 模型/图片在 `out/` 和 `D:\BaiduNetdiskDownload\`
