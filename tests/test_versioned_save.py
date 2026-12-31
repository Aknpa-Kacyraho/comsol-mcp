import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from comsol_mcp import server


class SaveTest(unittest.TestCase):
    def test_same_second_saves(self):
        with (
            tempfile.TemporaryDirectory(dir=server.OUT_DIR) as folder,
            patch.object(server, "_need_model") as need_model,
            patch.object(server, "_refresh_state"),
            patch.object(server, "time") as clock,
            patch.object(server.WORKER, "call", side_effect=lambda job, **kw: job()),
        ):
            clock.strftime.return_value = "20261207-140000"
            target = Path(folder) / "模型.v1.mph"
            target.write_bytes(b"original")
            for version, marker, contents in [
                (True, "_", [b"1", b"2", b"3"]),
                (False, ".bak-", [b"original", b"1", b"2"]),
            ]:
                paths = []
                for i, suffix in enumerate(["", "-2", "-3"], 1):
                    need_model.return_value.java.save.side_effect = (
                        lambda path, value=i: Path(path).write_bytes(str(value).encode())
                    )
                    result = json.loads(
                        server.comsol_model(action="save", path=str(target), version=version, backup=not version)
                    )
                    self.assertTrue(result["ok"], result)
                    path = target.with_name(f"模型.v1{marker}20261207-140000{suffix}.mph")
                    self.assertEqual(result["saved" if version else "backup"], str(path))
                    paths.append(path)
                self.assertEqual([path.read_bytes() for path in paths], contents)
                self.assertEqual(target.read_bytes(), b"original" if version else b"3")
