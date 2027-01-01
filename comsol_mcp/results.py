"""求值、诊断、报告和 CSV 共用的数值处理。"""

import numpy as np


def _dataset_label(node) -> str:
    """读取数据集节点的原始 label（MPh Node 用 name() 返回转义后的 label）。"""
    name = getattr(node, "name", None)
    if callable(name):
        try:
            return str(name()).replace("//", "/")
        except Exception:
            pass
    label = getattr(node, "label", None)
    if callable(label):
        try:
            return str(label())
        except Exception:
            pass
    return ""


def evaluate_options(model, dataset, unit=""):
    """解析求值/导出的 dataset 参数（tag 或 label），返回传给 model.evaluate 的选项。

    直接传 MPh 数据集节点而不是 label 字符串：COMSOL 默认 label 常含 "/"（如
    "研究 1/解 1"），MPh 的节点路径会把 "/" 当成层级分隔符，导致按 label 查找失败。
    """
    options = {"unit": unit} if unit else {}
    if dataset:
        nodes = (model / "datasets").children()
        by_tag = {str(node.tag()): node for node in nodes}
        if dataset in by_tag:
            options["dataset"] = by_tag[dataset]
            return options
        matches = [node for node in nodes if _dataset_label(node) == dataset]
        if len(matches) == 1:
            options["dataset"] = matches[0]
            return options
        if matches:
            tags = [str(node.tag()) for node in matches]
            raise ValueError(
                f"多个数据集使用相同 label {dataset!r}：{tags}；请改用数据集 tag。"
            )
        labels = sorted({_dataset_label(node) for node in nodes if _dataset_label(node)})
        raise ValueError(
            f"未知数据集 {dataset}，可用 tag：{list(by_tag)}；可用 label：{labels}"
        )
    return options


def summarize(data):
    arr = np.asarray(data)
    if not arr.size:
        raise ValueError("求值结果为空，请检查数据集和表达式。")
    complex_data = np.iscomplexobj(arr)
    values = np.abs(arr) if complex_data else arr
    valid = np.isfinite(values)
    finite = values[valid] if not valid.all() else values
    summary = {
        "size": int(arr.size),
        "finite": bool(valid.all()),
        "nonfinite_count": int(arr.size - finite.size),
        "min": float(finite.min()) if finite.size else None,
        "max": float(finite.max()) if finite.size else None,
        "mean": None,
    }
    if finite.size:
        with np.errstate(over="ignore", invalid="ignore"):
            mean = finite.mean(dtype=np.float64)
            if not np.isfinite(mean):
                mean = (finite / finite.size).sum(dtype=np.float64)
        summary["mean"] = float(mean) if np.isfinite(mean) else None
    if complex_data:
        summary["statistic"] = "magnitude"
    if arr.size == 1:
        v = arr.item()
        if complex_data:
            summary["value"] = {
                "real": float(v.real) if np.isfinite(v.real) else None,
                "imag": float(v.imag) if np.isfinite(v.imag) else None,
            }
        else:
            summary["value"] = summary["min"]
    return summary
