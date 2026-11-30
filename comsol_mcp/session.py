"""COMSOL server 会话管理：独立启动 server、连接、打开 Desktop。

给脚本和命令行用，不依赖 MCP。核心区别：
- `ensure_server()` 用 subprocess 启动 server，Python 退出后 server 继续运行；
- `mph.start()` 启动的 server 会随脚本退出停止（mph 注册了 atexit）。

用法：

    from comsol_mcp.session import ensure_server, connect, open_desktop

    ensure_server(2036)          # 已运行则直接返回
    client = connect(2036)       # 每个 Python 进程只能调一次
    ...
    open_desktop(2036, "out/x.mph")
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_PORT = 2036


def find_comsol_root() -> Path | None:
    """按环境变量 -> 注册表 -> 常见路径找 COMSOL 安装目录（含 bin/win64）。"""
    env = os.environ.get("COMSOL_ROOT", "").strip()
    if env and (Path(env) / "bin" / "win64").exists():
        return Path(env)

    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Comsol") as key:
            names = []
            index = 0
            while True:
                try:
                    names.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
            for name in sorted(names, reverse=True):
                try:
                    with winreg.OpenKey(key, name) as sub:
                        root, _ = winreg.QueryValueEx(sub, "COMSOLROOT")
                        if root and (Path(root) / "bin" / "win64").exists():
                            return Path(root)
                except OSError:
                    continue
    except Exception:
        pass

    for candidate in (
        Path(r"D:\Soft\Comsol\COMSOL64\Multiphysics"),
        Path(r"C:\Program Files\COMSOL\COMSOL64\Multiphysics"),
    ):
        if (candidate / "bin" / "win64").exists():
            return candidate
    return None


def binary(name: str) -> Path:
    root = find_comsol_root()
    if root is None:
        raise RuntimeError("找不到 COMSOL 安装目录，设置 COMSOL_ROOT 或传路径。")
    exe = root / "bin" / "win64" / name
    if not exe.exists():
        raise FileNotFoundError(f"找不到 {exe}")
    return exe


def server_exe() -> Path:
    return binary("comsolmphserver.exe")


def client_exe() -> Path:
    return binary("comsolmphclient.exe")


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    with socket.socket() as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def wait_port(port: int, timeout: float = 120.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if port_open(port):
            return True
        time.sleep(0.5)
    return False


def ensure_server(port: int = DEFAULT_PORT, timeout: float = 120.0) -> bool:
    """确保 server 在监听。返回 True 表示本次新启动，False 表示已在运行。"""
    if port_open(port):
        return False
    # -multi on：客户端断开后 server 继续运行（默认会跟着退出）
    args = [
        str(server_exe()),
        "-login",
        "auto",
        "-graphics",
        "-autosave",
        "off",
        "-multi",
        "on",
        "-port",
        str(port),
    ]
    flags = 0
    if sys.platform == "win32":
        # 完全脱离父控制台，否则 Python 退出时 server 会被一起关掉
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
    if not wait_port(port, timeout):
        raise TimeoutError(f"COMSOL server 未在 {timeout:.0f}s 内监听 {port}")
    return True


def connect(port: int = DEFAULT_PORT):
    """连接 server。警告：一个 Python 进程只能创建一个 Client。"""
    import mph

    return mph.Client(port=port)


def open_desktop(
    port: int = DEFAULT_PORT, mph_file: str | Path | None = None
) -> subprocess.Popen:
    args = [str(client_exe()), "-server", "localhost", "-port", str(port)]
    if mph_file:
        args += ["-open", str(Path(mph_file).resolve())]
    return subprocess.Popen(args)
