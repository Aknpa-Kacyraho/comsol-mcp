"""2D 局部加密网格模板：矩形 + 圆孔 + 上方缺口 + 点加密。

改顶部参数即可复用。运行：
    python examples/mesh_graded.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import jpype  # noqa: E402

from comsol_mcp.session import DEFAULT_PORT, connect, ensure_server  # noqa: E402

# ---------------- 参数 ----------------
L, H = 10.0, 5.0                     # 矩形
HOLE_R, HOLE_X, HOLE_Y = 1.0, 1.9, 1.35       # 左下圆孔
NOTCH_R, NOTCH_X, NOTCH_Y = 5.1, 6.25, 9.1    # 上方缺口圆（圆心在矩形外）
POINT_X, POINT_Y = 7.8, 1.1          # 点加密位置
HMAX, HMIN = 0.5, 5e-4               # 全局最大/最小单元
HGRAD, HCURVE, HNARROW = 1.3, 0.4, 3  # 增长率、曲率因子、窄区分辨率
HOLE_HMAX = 0.08                     # 孔边加密
POINT_HMAX = 0.05                    # 点加密
OUT = Path(__file__).resolve().parent.parent / "out" / "mesh_graded.mph"

ensure_server(DEFAULT_PORT)
client = connect(DEFAULT_PORT)
model = client.create("mesh_graded")
j = model.java
j.param().set("L", f"{L}[m]")
j.param().set("H", f"{H}[m]")

j.modelNode().create("comp1")
j.modelNode("comp1").geom().create("geom1", 2)
g = j.modelNode("comp1").geom("geom1")
g.lengthUnit("m")

rect = g.create("r1", "Rectangle")
rect.set("size", ["L", "H"])
rect.set("pos", ["0", "0"])
hole = g.create("c1", "Circle")
hole.set("r", str(HOLE_R))
hole.set("pos", [str(HOLE_X), str(HOLE_Y)])
notch = g.create("c2", "Circle")
notch.set("r", str(NOTCH_R))
notch.set("pos", [str(NOTCH_X), str(NOTCH_Y)])
point = g.create("pt1", "Point")
point.set("p", [str(POINT_X), str(POINT_Y)])

dif = g.create("dif1", "Difference")
dif.selection("input").set(["r1"])
dif.selection("input2").set(["c1", "c2"])
g.run()

comp = j.modelNode("comp1")
comp.mesh().create("mesh1")
mm = comp.mesh("mesh1")
size = mm.feature("size")
size.set("custom", "on")
size.set("hmax", HMAX)
size.set("hmin", HMIN)
size.set("hgrad", HGRAD)
size.set("hcurve", HCURVE)
size.set("hnarrow", jpype.JInt(HNARROW))

# 孔边加密
box = comp.selection().create("sel_hole", "Box")
box.set("entitydim", jpype.JInt(1))
box.set("xmin", HOLE_X - HOLE_R - 0.1)
box.set("xmax", HOLE_X + HOLE_R + 0.1)
box.set("ymin", HOLE_Y - HOLE_R - 0.1)
box.set("ymax", HOLE_Y + HOLE_R + 0.1)
box.set("condition", "inside")
s_hole = mm.create("size_hole", "Size")
s_hole.selection().geom("geom1", jpype.JInt(1))
s_hole.selection().set([int(x) for x in box.entities()])
s_hole.set("custom", "on")
s_hole.set("hmax", HOLE_HMAX)
s_hole.set("hmin", HMIN)
s_hole.set("hgrad", 1.2)

# 点加密
s_pt = mm.create("size_pt", "Size")
s_pt.selection().geom("geom1", jpype.JInt(0))
s_pt.selection().set([1])
s_pt.set("custom", "on")
s_pt.set("hmax", POINT_HMAX)
s_pt.set("hmin", HMIN)

mm.create("ftri1", "FreeTri")
mm.run()
print("elements", int(mm.getNumElem()))
print("minq", round(float(mm.getMinQuality()), 4))
print("meanq", round(float(mm.getMeanQuality()), 4))
model.save(str(OUT))
print("saved", OUT)
