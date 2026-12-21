"""求值、诊断、报告和 CSV 共用的数值处理。"""

import numpy as np


def evaluate_options(model, dataset, unit=""):
    options = {"unit": unit} if unit else {}
    if dataset:
        nodes = (model / "datasets").children()
        by_tag = {str(node.tag()): node for node in nodes}
        if dataset in by_tag:
            options["dataset"] = by_tag[dataset]
        elif dataset in model.datasets():
            options["dataset"] = dataset
        else:
            raise ValueError(f"未知数据集 {dataset}，可用标签：{list(by_tag)}")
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
