"""打开模型到 COMSOL Desktop：确保 server 在跑，再拉起客户端。

用法：
    python examples/open_model.py out/作业_挖孔.mph
    python examples/open_model.py out/作业_挖孔.mph 2037
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from comsol_mcp.session import DEFAULT_PORT, ensure_server, open_desktop

if len(sys.argv) < 2:
    raise SystemExit("用法: python examples/open_model.py <模型.mph> [端口]")

model = Path(sys.argv[1]).resolve()
port = int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_PORT
if not model.exists():
    raise SystemExit(f"找不到模型：{model}")

started = ensure_server(port)
print("server started" if started else "server already running")
proc = open_desktop(port, model)
print(f"desktop launching (pid {proc.pid}) -> {model}")
time.sleep(2)
