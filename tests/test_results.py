import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from comsol_mcp import server
from comsol_mcp.results import summarize


class ResultsTest(unittest.TestCase):
    def test_complex_and_missing(self):
        result = summarize(3 - 4j)
        self.assertEqual(result["value"], {"real": 3, "imag": -4})
        self.assertEqual(result["mean"], 5)
        mixed = summarize([3j, 3 + 4j, np.inf, np.nan])
        self.assertEqual(mixed["mean"], 4)
        self.assertEqual(mixed["nonfinite_count"], 2)
        missing = summarize([np.nan, -np.inf])
        self.assertIsNone(missing["max"])
        json.dumps([result, mixed, missing], allow_nan=False)
        with self.assertRaises(ValueError):
            summarize([])

    def test_csv_alignment(self):
        model = Mock()
        fields = {"V": [3+4j, 1-2j], "x": [1], "y": [2, 3]}
        model.evaluate.side_effect = lambda expr, **kw: fields[expr]
        with tempfile.TemporaryDirectory(dir=server.OUT_DIR) as folder, patch.object(
            server, "_need_model", return_value=model
        ):
            path = Path(folder) / "result.csv"
            info = json.loads(server.comsol_results(action="export", expression="V", file=str(path)))
            self.assertEqual(info["skipped_axes"], ["x", "z"])
            with path.open(encoding="utf-8-sig") as file:
                rows = list(csv.reader(file))
            self.assertEqual(rows[0], ["index", "y", "real(V)", "imag(V)"])
            self.assertEqual(rows[2], ["1", "3.0", "1.0", "-2.0"])
            before = path.read_bytes()
            error = json.loads(server.comsol_results(action="export", expression="V", file=str(path), axis_expression="x"))
            self.assertIn("error", error)
            self.assertEqual(before, path.read_bytes())
