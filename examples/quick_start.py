"""一键示例：确保 server 在跑、连接、列出模型。

用法：
    python examples/quick_start.py            # 默认 2036
    python examples/quick_start.py 2037
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from comsol_mcp.session import DEFAULT_PORT, connect, ensure_server

port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
started = ensure_server(port)
print("server started" if started else "server already running")
client = connect(port)
print("version", client.version)
print("models", client.names())
