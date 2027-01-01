"""COMSOL Multiphysics MCP server.

通过 mph (MPh) + JPype 驱动本机 COMSOL 6.4，把建模、求解、出图、
结果导出暴露成 MCP 工具，供 opencode 之类的 MCP 客户端调用。

设计要点
--------
* COMSOL 的 Java API 只能在一个线程里使用，所有调用都排队进同一个
  worker 线程，避免 JPype/COMSOL 的线程问题。
* 后台求解不阻塞状态查询：求解作业提交给 worker，状态从共享状态读取。
* 默认连接 2036 端口（COMSOL 默认端口），这样 COMSOL Desktop 也能
  通过 File > COMSOL Multiphysics Server > Connect to Server 连上同一个
  server，看到并操作同一个模型。
"""

from __future__ import annotations

import ast
import csv
import json
import logging
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
import traceback
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field

from comsol_mcp import __version__
from comsol_mcp.results import evaluate_options, summarize

BASE = Path(os.environ.get("COMSOL_MCP_HOME", Path.cwd())).resolve()
LOG_DIR = BASE / "logs"
OUT_DIR = BASE / "out"
for _directory in (LOG_DIR, OUT_DIR):
    try:
        _directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        # 目录不可写时仍允许 MCP server 启动；具体工具会返回明确的写入错误
        pass

LOG_FILE = LOG_DIR / "comsol-mcp.log"
LOG_MAX_BYTES = max(
    1024, int(os.environ.get("COMSOL_MCP_LOG_MAX_BYTES", str(5 * 1024 * 1024)))
)
LOG_BACKUPS = max(1, int(os.environ.get("COMSOL_MCP_LOG_BACKUPS", "3")))
_LOG_FORMAT = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("comsol-mcp")
log.setLevel(logging.INFO)
log.propagate = False


def _log_target(handler) -> str:
    return os.path.normcase(os.path.abspath(getattr(handler, "baseFilename", "")))


def _install_log_handler() -> logging.Handler:
    """安装轮转日志；只作用于 comsol-mcp logger，失败时不阻塞服务启动。"""
    target = os.path.normcase(os.path.abspath(str(LOG_FILE)))
    for handler in log.handlers:
        if isinstance(handler, RotatingFileHandler) and _log_target(handler) == target:
            return handler
    try:
        handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUPS,
            encoding="utf-8",
        )
        handler.setFormatter(_LOG_FORMAT)
        log.addHandler(handler)
        return handler
    except Exception:
        # 日志文件不可写时，业务继续运行；不要让日志初始化拖垮 MCP server
        fallback = logging.NullHandler()
        log.addHandler(fallback)
        return fallback


LOG_HANDLER = _install_log_handler()
log.info("COMSOL MCP starting; base=%s; log=%s", BASE, LOG_FILE)

# COMSOL 安装根目录：优先环境变量，其次通过 mph 自动发现注册表里的安装
def _comsol_root() -> Path | None:
    env = os.environ.get("COMSOL_ROOT")
    if env:
        return Path(env)
    try:
        from mph import discovery

        return Path(discovery.backend()["root"])
    except Exception:
        return None


COMSOL_ROOT = _comsol_root()
DEFAULT_PORT = int(os.environ.get("COMSOL_PORT", "2036"))
# 空闲多久后自动退出（秒）。0 表示禁用。避免客户端遗弃后进程堆积。
IDLE_TIMEOUT = int(os.environ.get("COMSOL_MCP_IDLE_TIMEOUT", "1800"))
# Worker 队列上限：求解期间客户端若疯狂重试，快速拒绝而不是无限堆积。
MAX_PENDING = max(1, int(os.environ.get("COMSOL_MCP_MAX_PENDING", "32")))
RECENT_TASKS = 20


def _comsol_exe(name: str = "comsol.exe") -> Path:
    root = COMSOL_ROOT or Path(".")
    return root / "bin" / "win64" / name

import mph

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

mcp = MCPServer(
    "comsol",
    version=__version__,
    instructions=(
        "驱动本机 COMSOL Multiphysics。工具按资源划分：comsol_status/comsol_start/comsol_stop（会话）、"
        "comsol_open/comsol_save/comsol_model（打开/保存/切换/清理模型）、comsol_inspect/comsol_datasets/comsol_properties（只读查看）、"
        "comsol_geometry/comsol_selection/comsol_material/comsol_physics/comsol_mesh/comsol_study/comsol_sweep/comsol_params（建模与参数）、"
        "comsol_solve（求解）、comsol_diagnose（预检）、comsol_eval/comsol_export/comsol_plot/comsol_report（后处理）、"
        "comsol_help（离线速查）、comsol_python（Java API 逃生舱）、"
        "comsol_desktop/comsol_screenshot（桌面）。典型流程：comsol_start → comsol_open "
        "→ comsol_inspect → comsol_params/comsol_python 改模型 → comsol_mesh → comsol_solve → "
        "comsol_eval。"
    ),
)


def _tool(
    name: str,
    title: str,
    description: str,
    *,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
    open_world: bool = False,
):
    """统一的 @mcp.tool 包装：注册 name/title/description 与 MCP 行为注解（readOnlyHint 等）。"""
    return mcp.tool(
        name=name,
        title=title,
        description=description,
        annotations=ToolAnnotations(
            title=title,
            readOnlyHint=read_only,
            destructiveHint=destructive,
            idempotentHint=idempotent,
            openWorldHint=open_world,
        ),
    )


# --------------------------------------------------------------------------
# 共享状态
# --------------------------------------------------------------------------

STATE: dict[str, Any] = {
    "connected": False,
    "connection_state": "disconnected",
    "host": None,
    "port": None,
    "backend_reachable": None,
    "backend_checked": None,
    "version": None,
    "models": [],
    "current": None,
    "busy": False,
    "job": None,
    "job_status": "idle",
    "job_started": None,
    "last_error": None,
    "last_solve": None,
    "started_by_us": False,
    "stopped": False,
    "disconnected_reason": None,
    "last_refresh": None,
}
STATE_LOCK = threading.Lock()


def _snapshot() -> dict[str, Any]:
    with STATE_LOCK:
        return dict(STATE)


def _set(**kwargs: Any) -> None:
    with STATE_LOCK:
        STATE.update(kwargs)


# --------------------------------------------------------------------------
# Worker 线程：所有 COMSOL 调用都在这条线程上串行执行
# --------------------------------------------------------------------------


_OP_ALIASES = {
    "_session_start": "comsol_start",
    "_session_stop": "comsol_stop",
    "_model_open": "comsol_open",
    "_model_save": "comsol_save",
    "_model_use": "comsol_model",
    "_clear_model_data": "comsol_model",
    "_selection_job": "comsol_selection",
    "_sweep_job": "comsol_sweep",
    "_properties_job": "comsol_properties",
    "_diagnose_model": "comsol_diagnose",
    "_results_eval": "comsol_eval",
    "_results_plot": "comsol_plot",
    "_results_export": "comsol_export",
    "_results_report": "comsol_report",
}


def _op_name(fn) -> str:
    """从闭包函数的 __qualname__ 取出外层工具名，状态里比 'job' 可读。"""
    qualname = getattr(fn, "__qualname__", "") or ""
    head = qualname.split(".")[0]
    if head and not head.startswith("<") and head not in ("Worker", "_loop"):
        return _OP_ALIASES.get(head, head)
    return getattr(fn, "__name__", "job")


class TaskTimeout(TimeoutError):
    """调用方等待超时，但任务仍在 Worker 里执行。"""

    code = "TASK_TIMEOUT"

    def __init__(self, task_id: str, operation: str, seconds: float) -> None:
        self.task_id = task_id
        self.operation = operation
        self.hint = (
            "任务仍在执行，不是执行失败；用 comsol_status 查看 worker.current/recent_tasks，"
            "不要重复提交同一个操作。"
        )
        super().__init__(
            f"任务 {task_id}（{operation}）等待 {seconds:.0f}s 超时；{self.hint}"
        )


class ModelBusy(RuntimeError):
    """有求解/长任务占用 Worker，修改类调用快速失败。"""

    code = "MODEL_BUSY"

    def __init__(self, job: str, elapsed: float) -> None:
        self.job = job
        self.retry_after_s = 30
        self.hint = (
            "请等 comsol_status 显示 worker.current 为空且 pending=0 后再提交求解。"
            if job == "worker"
            else "求解进行中；等 comsol_status 显示 busy=false 后再调用。"
        )
        super().__init__(
            f"模型正忙（{job}，已运行 {elapsed:.0f}s）；{self.hint}"
        )


class WorkerOverloaded(RuntimeError):
    """队列已满，拒绝新任务，避免超时重试把队列越堆越长。"""

    code = "WORKER_OVERLOADED"

    def __init__(self, pending: int) -> None:
        self.pending = pending
        super().__init__(
            f"Worker 队列已满（{pending} 个待执行任务）；先等当前任务结束，"
            "不要继续重试。"
        )


class WorkerDead(RuntimeError):
    """Worker 线程已退出，JVM 无法在本进程恢复。"""

    code = "WORKER_FATAL"

    def __init__(self, detail: str = "") -> None:
        self.hint = "COMSOL 调用线程已停止，本 MCP 进程无法恢复；请重启 comsol MCP 服务。"
        super().__init__(f"COMSOL Worker 已停止{('：' + detail) if detail else ''}；{self.hint}")


class BackendLost(RuntimeError):
    """COMSOL server 进程已退出（端口不再监听），本进程无法重建连接。"""

    code = "BACKEND_LOST"

    def __init__(self, port: int | None = None, detail: str = "") -> None:
        self.port = port
        self.hint = (
            "COMSOL 后端进程可能已崩溃（最常见原因是内存不足）或被外部关闭；"
            "模型文件在磁盘上不受影响。本 MCP 进程无法重建 JVM：请重启 comsol MCP 服务，"
            "再 comsol_start。扫描点很多时用 comsol_model(action='clear_data') 释放求解数据，"
            "或给 comsol_start 限定 cores（如 2~4）。"
        )
        where = f"（端口 {port}）" if port else ""
        why = f"：{detail}" if detail else ""
        super().__init__(f"COMSOL 后端已失去响应{where}{why}；{self.hint}")


class NoSolutionData(RuntimeError):
    """数据集存在，但解没有被计算（或求解数据已被清除）。"""

    code = "NO_SOLUTION_DATA"

    def __init__(self, dataset: str = "", expression: str = "") -> None:
        self.dataset = dataset or None
        self.expression = expression or None
        self.hint = (
            "该数据集没有可用的求解数据：可能尚未求解，或文件被保存/清理时清除了数据。"
            "先用 comsol_solve 重算对应研究；用 comsol_datasets 查看哪些数据集有数据。"
        )
        which = dataset or "(默认)"
        expr = f"，表达式 {expression}" if expression else ""
        super().__init__(
            f"数据集 {which} 尚未计算或求解数据已被清除{expr}；{self.hint}"
        )


class ModelAmbiguous(RuntimeError):
    """当前模型对象失效，且会话里有多个同名模型可匹配。"""

    code = "MODEL_AMBIGUOUS"

    def __init__(self, name: str, tags: list[str | None]) -> None:
        self.hint = "先用 comsol_model(action='use', name=...) 指定其中一个模型。"
        super().__init__(
            f"MODEL_AMBIGUOUS：会话里有多个同名模型 {name}（tag={tags}）；{self.hint}"
        )


class ModelStale(RuntimeError):
    """当前模型对象已不在 COMSOL 会话中，且无法重新绑定。"""

    code = "MODEL_STALE"

    def __init__(self, name: str) -> None:
        self.hint = (
            "可能被 Desktop 关闭或卸载了；用 comsol_open 重新打开，"
            "或用 comsol_model(action='list') / comsol_model(action='use') 切换。"
        )
        super().__init__(f"MODEL_STALE：当前模型 {name} 已不在 COMSOL 会话中；{self.hint}")


class ClientDisconnected(RuntimeError):
    """客户端存在但连接已断开，本进程无法重建 Client。"""

    code = "CLIENT_DISCONNECTED"

    def __init__(self, detail: str = "") -> None:
        self.hint = "请重启 comsol MCP 服务后再连接。"
        why = f"（{detail}）" if detail else ""
        super().__init__(
            f"CLIENT_DISCONNECTED：COMSOL 连接已断开，本进程无法重新创建 Client；{self.hint}{why}"
        )


class Worker:
    """单线程执行所有 COMSOL 调用，并提供可观测的任务状态。"""

    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue(maxsize=MAX_PENDING)
        self._lock = threading.Lock()
        self._seq = 0
        self._pending = 0
        self._current: dict[str, Any] | None = None
        self._recent: list[dict[str, Any]] = []
        self._fatal: str | None = None
        self._lost = threading.Event()
        self._lost_port: int | None = None
        self._lost_reason: str | None = None
        self._thread = threading.Thread(
            target=self._loop, name="comsol-worker", daemon=True
        )
        self._thread.start()

    def mark_backend_lost(self, port: int | None = None, detail: str = "") -> None:
        """后端进程已死：在途调用立即返回错误，后续调用不再排队。"""
        if self._lost.is_set():
            return
        self._lost_port = port
        self._lost_reason = detail
        self._lost.set()

    def backend_lost(self) -> bool:
        return self._lost.is_set()

    def lost_error(self) -> BackendLost:
        return BackendLost(self._lost_port, self._lost_reason or "")

    def _new_task(self, operation: str) -> tuple[str, dict[str, Any]]:
        with self._lock:
            self._seq += 1
            task_id = f"t{self._seq:04d}"
            task = {
                "id": task_id,
                "operation": operation or "job",
                "submitted_at": time.time(),
            }
        return task_id, task

    def _loop(self) -> None:
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    return
                task_id, operation, fn, box, done, _submitted = item
                started = time.time()
                with self._lock:
                    self._pending = max(0, self._pending - 1)
                    self._current = {
                        "task_id": task_id,
                        "operation": operation,
                        "started_at": started,
                    }
                status = "succeeded"
                error_text = None
                try:
                    box["result"] = fn()
                except BaseException as exc:  # 记录所有失败，不能杀死 Worker
                    status = "failed"
                    error_text = f"{type(exc).__name__}: {exc}"
                    box["error"] = exc
                    box["traceback"] = traceback.format_exc()
                    log.warning("Worker task %s (%s) failed: %s", task_id, operation, error_text)
                finally:
                    finished = time.time()
                    result = box.get("result")
                    if result is not None and not isinstance(
                        result, (dict, list, str, int, float, bool)
                    ):
                        result_brief = type(result).__name__
                    else:
                        result_brief = str(result)[:300] if result is not None else None
                    with self._lock:
                        self._current = None
                        self._recent.append(
                            {
                                "task_id": task_id,
                                "operation": operation,
                                "status": status,
                                "started_at": started,
                                "finished_at": finished,
                                "elapsed_s": round(finished - started, 2),
                                "result": result_brief,
                                "error": error_text[:500] if error_text else None,
                            }
                        )
                        self._recent = self._recent[-RECENT_TASKS:]
                    done.set()
        except BaseException as exc:  # 线程死亡必须留下证据
            self._fatal = f"{type(exc).__name__}: {exc}"
            with self._lock:
                self._current = None
            log.exception("COMSOL worker thread died")

    def _enqueue(self, fn, operation, box, done, solve_id):
        _touch()
        if self._lost.is_set():
            raise self.lost_error()
        if self._fatal or not self._thread.is_alive():
            raise WorkerDead(self._fatal or "线程已退出")
        task_id, task = self._new_task(operation or _op_name(fn))
        with STATE_LOCK:
            if STATE.get("busy"):
                started = STATE.get("job_started") or time.time()
                raise ModelBusy(str(STATE.get("job") or "solve"), time.time() - started)
            with self._lock:
                if solve_id and (self._current or self._pending):
                    raise ModelBusy("worker", 0)
                try:
                    self._queue.put_nowait(
                        (task_id, task["operation"], fn, box, done, task["submitted_at"])
                    )
                except queue.Full:
                    raise WorkerOverloaded(self._pending) from None
                self._pending += 1
                if solve_id:
                    STATE.update(
                        busy=True,
                        job=solve_id,
                        job_status="running",
                        job_started=time.time(),
                        last_error=None,
                        last_solve=None,
                    )
        return task_id, task

    def call(self, fn, timeout: float | None = None, operation: str = "", *, solve_id=None):
        if threading.current_thread() is self._thread:
            if solve_id:
                raise RuntimeError("无法在 Worker 任务内嵌套求解。")
            return fn()
        box: dict[str, Any] = {}
        done = threading.Event()
        task_id, task = self._enqueue(fn, operation, box, done, solve_id)

        deadline = None if timeout is None else time.monotonic() + timeout
        while not done.is_set():
            if self._lost.is_set():
                # 后端进程已死：不要等 JNI 调用自己返回（它可能永远不返回）
                raise self.lost_error()
            if not self._thread.is_alive():
                raise WorkerDead(self._fatal or "线程已退出")
            wait = 0.5
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    log.warning(
                        "Task %s (%s) timed out after %ss; still running",
                        task_id,
                        task["operation"],
                        timeout,
                    )
                    raise TaskTimeout(task_id, task["operation"], timeout or 0)
                wait = min(wait, remaining)
            done.wait(wait)
        if "error" in box:
            raise box["error"]
        return box["result"]

    def submit(self, fn, operation: str = "", *, solve_id=None) -> str:
        task_id, _ = self._enqueue(fn, operation, {}, threading.Event(), solve_id)
        return task_id

    def active(self) -> bool:
        with self._lock:
            return self._current is not None or self._pending > 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            current = dict(self._current) if self._current else None
            if current:
                current["elapsed_s"] = round(time.time() - current["started_at"], 2)
            recent = list(reversed(self._recent[-5:]))
            return {
                "alive": self._thread.is_alive(),
                "fatal": self._fatal,
                "pending": self._pending,
                "current": current,
                "recent_tasks": recent,
            }


WORKER = Worker()

# 最后一次工具调用时间：用于空闲退出，防止客户端断开后进程堆积
LAST_ACTIVITY = [time.time()]


def _touch() -> None:
    LAST_ACTIVITY[0] = time.time()


def _should_exit(now: float) -> bool:
    """纯函数，便于测试：只有真正没有任务时才允许空闲退出。"""
    if IDLE_TIMEOUT <= 0:
        return False
    if _snapshot().get("busy") or WORKER.active():
        # 求解或任何 Worker 任务期间绝不退出
        LAST_ACTIVITY[0] = now
        return False
    return now - LAST_ACTIVITY[0] > IDLE_TIMEOUT


def _idle_watchdog() -> None:
    interval = 30 if IDLE_TIMEOUT <= 0 else max(1, min(30, IDLE_TIMEOUT))
    while True:
        time.sleep(interval)
        if _should_exit(time.time()):
            log.info("Idle for %ss, exiting to avoid a stale process.", IDLE_TIMEOUT)
            os._exit(0)


threading.Thread(target=_idle_watchdog, name="idle-watchdog", daemon=True).start()

# worker 线程里持有的真实对象
CLIENT = None
MODEL = None


# --------------------------------------------------------------------------
# 辅助函数
# --------------------------------------------------------------------------


def _json(data: Any, indent: int = 2) -> str:
    return json.dumps(data, ensure_ascii=False, indent=indent, default=_default)


def _error_payload(exc: BaseException) -> dict[str, Any]:
    """统一错误结构：保留 error_code/task_id/hint，别让客户端只看到一段字符串。"""
    data: dict[str, Any] = {"error": str(exc)}
    code = getattr(exc, "code", None)
    if code is None:
        if isinstance(exc, FileNotFoundError):
            code = "FILE_NOT_FOUND"
        elif isinstance(exc, ValueError):
            code = "INVALID_ARGUMENT"
    if code is not None:
        data["error_code"] = code
    for attr in ("task_id", "operation", "hint", "retry_after_s", "pending", "job", "dataset", "expression"):
        value = getattr(exc, attr, None)
        if value is not None:
            data[attr] = value
    return data


def _default(obj: Any) -> Any:
    try:
        if np is not None and isinstance(obj, np.generic):
            return obj.item()
        if np is not None and isinstance(obj, np.ndarray):
            return obj.tolist()
        return str(obj)
    except Exception:
        return repr(obj)


def _resolve(path: str) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(str(path))))
    if not p.is_absolute():
        p = (BASE / p).resolve()
    return p


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    # COMSOL 有时只监听 IPv6（::），两种都试一遍
    for family, address in (
        (socket.AF_INET, (host, port)),
        (socket.AF_INET6, ("::1", port)),
    ):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(0.6)
                if s.connect_ex(address) == 0:
                    return True
        except OSError:
            continue
    return False


def _need_client():
    if CLIENT is None:
        raise RuntimeError(
            "尚未连接 COMSOL。先调用 comsol_start（或 comsol_open，会自动启动）。"
        )
    return CLIENT


def _model_tag(model) -> str | None:
    try:
        return str(model.java.tag())
    except Exception:
        return None


def _rebind_model(stale):
    """当前模型对象失效后，按 tag/名字在 Client 里重新绑定；歧义时报错而不是乱选。"""
    client = _need_client()
    stale_tag = _model_tag(stale)
    stale_name = _safe(lambda: stale.name()) or (
        (_snapshot().get("current") or {}).get("name")
    )
    candidates = list(client.models())
    matches = [
        m for m in candidates if stale_tag and _model_tag(m) == stale_tag
    ]
    if not matches and stale_name:
        matches = [
            m for m in candidates
            if _safe(lambda m=m: m.name()) == stale_name
        ]
    if len(matches) == 1:
        log.warning("Model %s was stale; rebound to tag %s", stale_name, _model_tag(matches[0]))
        return matches[0]
    if len(matches) > 1:
        tags = [_model_tag(m) for m in matches]
        log.warning("Model %s is ambiguous; candidates=%s", stale_name, tags)
        raise ModelAmbiguous(stale_name or stale_tag or "?", tags)
    log.warning("Model %s is stale and could not be rebound", stale_name or stale_tag or "?")
    raise ModelStale(stale_name or stale_tag or "?")


def _need_model():
    global MODEL
    _need_client()
    if MODEL is None:
        raise RuntimeError("没有打开的模型。先调用 comsol_open（new=true 新建，或 path=... 打开）。")
    if _model_tag(MODEL) is None:
        MODEL = _rebind_model(MODEL)
        _refresh_state()
    return MODEL


def _java():
    return _need_model().java


def _tags(node) -> list[str]:
    try:
        return [str(t) for t in node.tags()]
    except Exception:
        return []


def _label(node) -> str:
    try:
        return str(node.label())
    except Exception:
        return ""


def _safe(fn, **kwargs):
    """执行并忽略异常，用于取属性。"""
    try:
        return fn()
    except Exception:
        if kwargs.get("raise"):
            raise
        return None


def _status_dict() -> dict[str, Any]:
    # 只读共享缓存，不碰 JVM：status 可能在任何线程被调用
    with STATE_LOCK:
        data = dict(STATE)
        data["models"] = [dict(m) for m in STATE["models"]]
        if STATE.get("current"):
            data["current"] = dict(STATE["current"])
    return data


def _refresh_state() -> None:
    """刷新模型缓存。必须在 worker 线程里调用。"""
    models: list[dict[str, Any]] = []
    current = None
    if CLIENT is not None:
        try:
            models = [
                {"name": m.name(), "tag": str(m.java.tag())} for m in CLIENT.models()
            ]
        except Exception as exc:
            log.warning("Could not refresh model list: %s", exc)
            # 不确定是临时 Java 异常还是真的断线：保留旧 connected，标记 unverified
            _set(
                connection_state="unverified",
                disconnected_reason=str(exc),
                last_refresh_error=str(exc),
            )
            return
        if MODEL is not None:
            try:
                current = {
                    "name": MODEL.name(),
                    "tag": str(MODEL.java.tag()),
                    "file": str(MODEL.file()) if _has_file(MODEL) else None,
                }
            except Exception:
                current = None
    _set(
        models=models,
        current=current,
        connected=CLIENT is not None,
        connection_state="connected" if CLIENT is not None else "disconnected",
        disconnected_reason=None,
        last_refresh=time.time(),
        last_refresh_error=None,
    )


def _has_file(model) -> bool:
    try:
        text = str(model.java.getFilePath())
        return bool(text) and text not in ("", "null")
    except Exception:
        return False


def _solution_states(j) -> dict[str, bool | None]:
    """solver tag -> 是否保存有求解数据（clearSolutionData 后 isEmpty 为 True）。"""
    states: dict[str, bool | None] = {}
    for tag in _tags(j.sol()):
        empty = _safe(lambda tag=tag: j.sol(tag).isEmpty())
        states[tag] = None if empty is None else not bool(empty)
    return states


def _dataset_summary(j) -> list[dict[str, Any]]:
    """数据集清单：tag / label / 对应 solver / has_data。比 model.datasets() 的标签列表更有用。"""
    states = _solution_states(j)
    datasets: list[dict[str, Any]] = []
    for tag in _tags(j.result().dataset()):
        node = j.result().dataset(tag)
        solution = _safe(lambda node=node: str(node.getString("solution")))
        if solution in ("", "None", "none", "null"):
            solution = None
        datasets.append(
            {
                "tag": tag,
                "label": _label(node),
                "solution": solution,
                "has_data": states.get(solution) if solution else None,
            }
        )
    return datasets


# --------------------------------------------------------------------------
# 连接管理
# --------------------------------------------------------------------------


def _connect_or_start(port: int, cores: int | None, version: str | None):
    global CLIENT
    if WORKER.backend_lost():
        raise WORKER.lost_error()
    if CLIENT is not None:
        if _snapshot().get("connection_state") != "connected":
            # 缓存说连接未验证，先 ping 一次；同进程不能重建 Client，失败只能重启 MCP
            try:
                CLIENT.models()
            except Exception as exc:
                _set(
                    connected=False,
                    connection_state="disconnected",
                    disconnected_reason=str(exc),
                )
                raise ClientDisconnected(str(exc)) from exc
            _set(connected=True, connection_state="connected", disconnected_reason=None)
        return CLIENT

    if _snapshot().get("stopped"):
        raise RuntimeError(
            "本次 MCP 进程的 COMSOL 连接已停止，JVM 无法重启。"
            "请重启 opencode 中的 comsol MCP 服务（或重启 opencode）后再连接。"
        )

    if _port_open(port):
        log.info("Connecting to existing COMSOL server on port %s", port)
        CLIENT = mph.Client(port=port)
        _set(started_by_us=False, host="localhost", port=port)
    else:
        log.info("Starting COMSOL server on port %s", port)
        CLIENT = mph.start(cores=cores, port=port, version=version)
        _set(started_by_us=True, host="localhost", port=port)

    _set(
        connected=True,
        connection_state="connected",
        disconnected_reason=None,
        version=CLIENT.version,
        port=getattr(CLIENT, "port", None) or port,
        models=[],
    )
    return CLIENT


# --------------------------------------------------------------------------
# 后端存活探测：COMSOL server 崩溃（常见于内存不足）后快速失败
# --------------------------------------------------------------------------

BACKEND_CHECK_INTERVAL = float(os.environ.get("COMSOL_MCP_BACKEND_CHECK", "2"))
BACKEND_CHECK_FAILS = 2


def _mark_backend_lost(port: int | None = None, detail: str = "") -> None:
    reason = detail or (f"端口 {port} 不再监听" if port else "COMSOL 后端无响应")
    state = _snapshot()
    if state.get("connection_state") != "backend_lost":
        log.warning("COMSOL backend lost: %s", reason)
    running = bool(state.get("busy") or state.get("job"))
    _set(
        connected=False,
        connection_state="backend_lost",
        backend_reachable=False,
        backend_checked=time.time(),
        disconnected_reason=reason,
        models=[],
        current=None,
        busy=False,
        job=None,
        job_status="failed" if running else state.get("job_status"),
        last_error=reason,
    )
    WORKER.mark_backend_lost(port, reason)


def _backend_watch() -> None:
    """定时探测 server 端口。连续失败才判定退出，避免偶发丢包误伤在途求解。"""
    if BACKEND_CHECK_INTERVAL <= 0:
        return
    interval = max(0.5, BACKEND_CHECK_INTERVAL)
    misses = 0
    while True:
        time.sleep(interval)
        state = _snapshot()
        if (
            CLIENT is None
            or not state.get("connected")
            or state.get("connection_state") != "connected"
        ):
            misses = 0
            continue
        port = state.get("port")
        if not port:
            continue
        if _port_open(int(port)):
            misses = 0
            _set(backend_reachable=True, backend_checked=time.time())
            continue
        misses += 1
        _set(backend_checked=time.time())
        if misses >= BACKEND_CHECK_FAILS:
            _mark_backend_lost(
                int(port),
                f"端口 {port} 连续 {misses} 次探测无响应（COMSOL server 可能已崩溃或内存不足）",
            )
            misses = 0


threading.Thread(target=_backend_watch, name="backend-watch", daemon=True).start()


def _session_status() -> str:
    """只读：连接/后端/模型列表/后台任务状态。不碰 Worker，可在求解期间调用。"""
    _touch()
    data = _status_dict()
    data["mcp_version"] = __version__
    data["worker"] = WORKER.status()
    if data.get("connection_state") == "backend_lost":
        data["hint"] = (
            "COMSOL 后端进程已退出（端口不再监听，常见于内存不足崩溃或被外部关闭）。"
            "模型文件在磁盘上不受影响。本进程无法重建连接：重启 comsol MCP 服务后再 "
            "comsol_start。"
        )
    elif not data.get("connected"):
        reason = data.get("disconnected_reason")
        data["hint"] = (
            "COMSOL 连接不可用"
            + (f"：{reason}" if reason else "")
            + "。运行 comsol_start 重试；若提示 JVM 已停止，需要重启 comsol MCP 服务。"
        )
    elif data.get("connection_state") == "unverified":
        data["hint"] = (
            "上次连接检查失败，连接状态未知（可能是临时 Java 异常）。"
            "运行 comsol_start 会先 ping 再决定；不要直接假设还能用。"
        )
    elif data.get("busy"):
        started = data.get("job_started")
        elapsed = round(time.time() - started, 1) if started else None
        data["hint"] = (
            f"求解进行中（{data.get('job')}，{elapsed}s）；"
            "用 comsol_status 轮询；不要重复提交修改类操作。"
        )
    return _json(data)


def _session_start(port: int = DEFAULT_PORT, cores: int = 0, version: str = "") -> str:
    def job():
        client = _connect_or_start(port, cores or None, version or None)
        _refresh_state()
        return {
            "connected": True,
            "port": _snapshot().get("port") or port,
            "version": client.version,
            "started_by_us": _snapshot().get("started_by_us"),
            "models": [m["name"] for m in _snapshot().get("models", [])],
        }

    try:
        return _json(WORKER.call(job, timeout=180))
    except Exception as exc:
        _set(last_error=str(exc))
        return _json(_error_payload(exc))


def _session_stop(stop_server: bool = True) -> str:
    def job():
        global CLIENT, MODEL
        log.info("COMSOL stop requested; stop_server=%s", stop_server)
        info: dict[str, Any] = {}
        if CLIENT is not None:
            try:
                CLIENT.disconnect()
            except Exception as exc:
                info["disconnect_error"] = str(exc)
            CLIENT = None
            MODEL = None
        if stop_server:
            try:
                from mph import session

                server = getattr(session, "server", None)
                if server is not None:
                    server.stop()
                    session.server = None
                    info["server_stopped"] = True
                else:
                    info["server_stopped"] = False
                # 清掉 mph 模块里的 client，避免后续误判为“还连着”
                session.client = None
            except Exception as exc:
                info["server_error"] = str(exc)
        _set(
            connected=False,
            connection_state="disconnected",
            host=None,
            port=None,
            models=[],
            current=None,
            busy=False,
            job=None,
            job_status="stopped",
            job_started=None,
            stopped=True,
            disconnected_reason="已手动停止",
        )
        info["hint"] = (
            "COMSOL 连接已释放；本 MCP 进程的 JVM 无法重启，"
            "需要重新连接请重启 comsol MCP 服务。"
        )
        log.info("COMSOL client released; stop_server_info=%s", info)
        return info

    try:
        return _json(WORKER.call(job, timeout=60))
    except Exception as exc:
        return _json(_error_payload(exc))


@_tool(
    "comsol_status",
    "COMSOL 会话状态",
    (
        "只读查看 COMSOL 后端会话状态：连接、端口、后端可达性、COMSOL 版本、已加载/当前模型、后台求解进度、"
        "worker 任务与上次错误；不启动任何东西，求解期间也可调用。"
        "判断“现在连着没、能不能算、求解到哪了”时用它；要连接或启动后端用 comsol_start，要断开/关闭用 comsol_stop；"
        "要看模型结构与数据集用 comsol_inspect；要列/切换模型用 comsol_model，保存用 comsol_save。"
        "返回 JSON：connected、connection_state（disconnected/connected/unverified/backend_lost）、backend_reachable、"
        "models、current、busy/job/job_status/job_started、last_solve、last_error、worker（alive/current/recent_tasks）、mcp_version；"
        "按状态附带 hint（未连接提示 comsol_start；求解中提示轮询；backend_lost 说明后端已崩溃、需重启 MCP 服务再 comsol_start）。"
    ),
    read_only=True,
    idempotent=True,
)
def comsol_status() -> str:
    return _session_status()


@_tool(
    "comsol_start",
    "连接或启动 COMSOL 后端",
    (
        "连接或启动 COMSOL 后端 server：端口已有 server（比如 Desktop 连着的）就直接连上，否则启动一个新的 server；"
        "首次启动约 10–20 秒。"
        "开始会话时用它；已连接时直接复用当前连接（忽略 port/cores/version）；会话中查状态用 comsol_status，结束用 comsol_stop，打开模型用 comsol_open；要换端口需先 comsol_stop 或重启 MCP 服务。"
        "cores=0 用全部物理核心；内存紧张或扫描点很多时用 2–4，导出后用 comsol_model(action='clear_data') 释放求解数据"
        "（否则 server 可能因内存不足崩溃，之后调用返回 BACKEND_LOST）。"
        "成功返回 connected/port/version/started_by_us/models；失败返回 error/error_code/hint；"
        "若已手动 stop 或后端 BACKEND_LOST，本进程无法重建连接，需重启 MCP 服务后再调用。"
    ),
)
def comsol_start(
    port: Annotated[
        int, Field(description="COMSOL server 端口，默认 2036；该端口已有 server 时直接连接它，否则用它启动新 server。")
    ] = DEFAULT_PORT,
    cores: Annotated[
        int, Field(description="新启动 server 时的求解线程数；0=全部物理核心，内存紧张或扫描点很多时用 2–4。")
    ] = 0,
    version: Annotated[str, Field(description="COMSOL 版本（如 '6.4'）；留空自动发现。")] = "",
) -> str:
    if not 0 <= int(port) <= 65535:
        return _json(_error_payload(ValueError(f"port 必须在 0–65535 之间，收到 {port}。")))
    return _session_start(port, cores, version)


@_tool(
    "comsol_stop",
    "断开或关闭 COMSOL 后端",
    (
        "断开当前 COMSOL 客户端；stop_server=true（默认）时同时关闭由本 MCP 启动的 server 进程。"
        "会话结束或需要释放 COMSOL 进程时用它；只查状态用 comsol_status，继续工作用 comsol_start。"
        "stop_server=true 会终止 server 并断开 Desktop，未保存的内存改动会丢失；stop_server=false 只断开客户端。"
        "之后本 MCP 进程的 JVM 无法重建连接，要重新连接必须重启 MCP 服务。"
        "返回 JSON：server_stopped（是否关掉了 server）、disconnect_error/server_error（若失败）、hint。"
    ),
    destructive=True,
    idempotent=True,
)
def comsol_stop(
    stop_server: Annotated[
        bool, Field(description="是否同时关闭由本 MCP 启动的 server 进程；false 只断开当前客户端（server 与 Desktop 保持运行）。")
    ] = True,
) -> str:
    return _session_stop(stop_server)


# --------------------------------------------------------------------------
# 模型
# --------------------------------------------------------------------------


def _model_open(path: str = "", new: bool = False, name: str = "") -> str:
    def job():
        global MODEL
        client = _need_client() if CLIENT is not None else _connect_or_start(
            DEFAULT_PORT, None, None
        )
        reused = False
        if new:
            MODEL = client.create(name or "Model")
            source = None
        else:
            if not path:
                raise ValueError("new=false 时必须提供 path。")
            target = _resolve(path)
            if not target.exists():
                raise FileNotFoundError(f"找不到模型文件：{target}")
            # 同一个文件已经加载过就复用，避免堆出 model2/model3 副本
            for candidate in client.models():
                try:
                    if Path(str(candidate.file())).resolve() == target:
                        MODEL = candidate
                        reused = True
                        break
                except Exception:
                    continue
            if MODEL is None or not reused:
                MODEL = client.load(str(target))
            source = str(target)

        _refresh_state()
        info = {
            "name": MODEL.name(),
            "tag": str(MODEL.java.tag()),
            "file": source,
            "components": MODEL.components(),
            "reused": reused,
        }
        return info

    try:
        return _json(WORKER.call(job, timeout=600))
    except Exception as exc:
        _set(last_error=str(exc))
        return _json(_error_payload(exc))


def _model_use(model: str) -> str:
    def job():
        global MODEL
        client = _need_client()
        target = None
        for item in client.models():
            if model in (item.name(), str(item.java.tag())):
                target = item
                break
        if target is None:
            names = [f"{m.name()}({m.java.tag()})" for m in client.models()]
            raise ValueError(f"找不到模型 {model}，现有：{names}")
        MODEL = target
        _refresh_state()
        return {
            "current": MODEL.name(),
            "tag": str(MODEL.java.tag()),
            "file": str(MODEL.file()) if _has_file(MODEL) else None,
        }

    try:
        return _json(WORKER.call(job, timeout=60))
    except Exception as exc:
        return _json(_error_payload(exc))


def _save_error_code(exc: BaseException) -> str:
    text = (str(exc) or "").lower()
    if any(k in text for k in ("锁定", "locked", "in use", "另一个模型", "being used")):
        return "SAVE_LOCKED"
    if any(
        k in text
        for k in (
            "拒绝访问",
            "permission",
            "access is denied",
            "read-only",
            "只读",
            "写保护",
            "write-protected",
        )
    ):
        return "SAVE_PERMISSION_DENIED"
    if any(k in text for k in ("磁盘", "no space", "disk full", "空间不足")):
        return "SAVE_NO_SPACE"
    return "SAVE_FAILED"


def _save_hint(code: str) -> str:
    return {
        "SAVE_LOCKED": (
            "目标 .mph 可能正在 COMSOL Desktop 中打开并被锁定。"
            "先关闭 Desktop 里的该模型，或用 path 另存为新文件；原文件没有被删除。"
        ),
        "SAVE_PERMISSION_DENIED": "检查文件只读属性、目录权限或是否被其他程序占用。",
        "SAVE_NO_SPACE": "清理目标磁盘空间后重试。",
        "BACKUP_FAILED": "备份失败，未执行保存；检查备份目录权限和磁盘空间。",
        "SAVE_VERIFY_FAILED": "保存后文件不存在或为空；原文件和备份都保留，请检查磁盘/权限。",
        "SAVE_FAILED": "保存失败；原文件和备份都保留，可查看 error 详情。",
    }.get(code, "保存失败；原文件和备份都保留。")


def _model_save(path: str = "", backup: bool = True, version: bool = False) -> str:
    def unique_path(path: Path, marker: str) -> Path:
        stem = f"{path.stem}{marker}{time.strftime('%Y%m%d-%H%M%S')}"
        candidate = path.with_name(f"{stem}{path.suffix}")
        index = 2
        while candidate.exists() or candidate.is_symlink():
            candidate = path.with_name(f"{stem}-{index}{path.suffix}")
            index += 1
        return candidate

    def job():
        model = _need_model()
        target = _resolve(path) if path else None
        if target is None:
            if _has_file(model):
                target = Path(str(model.file()))
            elif version:
                name = _slug(_safe(lambda: model.name()) or "model")
                target = OUT_DIR / f"{name}.mph"
            else:
                raise ValueError("模型尚未保存过，请提供 path；或 version=true 让工具生成路径。")
        if version:
            target = unique_path(target, "_")
        target.parent.mkdir(parents=True, exist_ok=True)
        backup_path = None
        if backup and target.exists():
            backup_path = unique_path(target, ".bak-")
            try:
                shutil.copy2(target, backup_path)
            except Exception as exc:
                code = "BACKUP_FAILED"
                log.warning("Save backup failed: target=%s error=%s", target, str(exc)[:300])
                return {
                    "ok": False,
                    "error_code": code,
                    "error": str(exc),
                    "target": str(target),
                    "backup": None,
                    "backup_created": False,
                    "save_succeeded": False,
                    "original_integrity_verified": False,
                    "note": "备份失败，未执行保存；原文件未被本工具修改。",
                    "hint": _save_hint(code),
                }
        try:
            model.java.save(str(target))
        except Exception as exc:
            code = _save_error_code(exc)
            log.warning(
                "Save failed: code=%s target=%s error=%s", code, target, str(exc)[:300]
            )
            return {
                "ok": False,
                "error_code": code,
                "error": str(exc),
                "target": str(target),
                "backup": str(backup_path) if backup_path else None,
                "backup_created": backup_path is not None,
                "save_succeeded": False,
                "original_integrity_verified": False,
                "note": (
                    "保存失败；目标文件可能存在部分写入，不能仅凭文件存在判断原内容完整。"
                    "完整旧版在备份中（若 backup_created=true）。"
                ),
                "hint": _save_hint(code),
            }
        if not target.exists() or target.stat().st_size <= 0:
            code = "SAVE_VERIFY_FAILED"
            log.warning("Save verify failed: target=%s", target)
            return {
                "ok": False,
                "error_code": code,
                "error": "保存后目标文件不存在或为空。",
                "target": str(target),
                "backup": str(backup_path) if backup_path else None,
                "backup_created": backup_path is not None,
                "save_succeeded": True,
                "original_integrity_verified": False,
                "note": "COMSOL 报告保存成功，但落盘校验失败；请用备份恢复或另存。",
                "hint": _save_hint(code),
            }
        _refresh_state()
        log.info(
            "Saved model to %s (%s bytes, backup=%s)",
            target,
            target.stat().st_size,
            backup_path,
        )
        return {
            "ok": True,
            "saved": str(target),
            "versioned": version,
            "backup": str(backup_path) if backup_path else None,
            "backup_created": backup_path is not None,
            "save_succeeded": True,
            "integrity_check": "size_only",
            "original_integrity_verified": False,
            "size_bytes": target.stat().st_size,
            "note": (
                "完整性只校验了文件存在且非空；没有重新打开 .mph 验证内容。"
                "需要内容级保证时请保留备份并另行打开验证。"
            ),
        }

    try:
        return _json(WORKER.call(job, timeout=300, operation="comsol_save"))
    except TaskTimeout as exc:
        # 等待超时 ≠ 保存失败：任务可能仍在 Worker 中执行，不能宣称保存失败或让调用方立即重试
        _set(last_error=str(exc))
        payload = _error_payload(exc)
        payload["ok"] = None
        payload["save_succeeded"] = None
        payload["note"] = (
            "等待保存结果超时，保存任务可能仍在 Worker 中执行；不要立即重试、覆盖或关闭模型。"
            "先用 comsol_status 查看 worker.current/recent_tasks 与文件状态，再决定下一步。"
        )
        return _json(payload)
    except Exception as exc:
        _set(last_error=str(exc))
        payload = _error_payload(exc)
        if "error_code" not in payload:
            payload["error_code"] = "SAVE_FAILED"
            payload["hint"] = _save_hint("SAVE_FAILED")
        payload["ok"] = False
        payload["save_succeeded"] = False
        return _json(payload)


@_tool(
    "comsol_inspect",
    "查看模型结构",
    (
        "只读查看当前模型的完整档案：参数、组件与维度、几何特征、物理场及其边界条件、材料、命名选择、网格、研究、"
        "解标签、数据集状态、结果图组与导出节点。改模型前用它确认 tag 与实体编号。"
        "找结果数据集用 comsol_datasets（本工具返回的 datasets 字段同它）；"
        "查某节点可设置哪些属性用 comsol_properties，离线建模速查用 comsol_help。"
        "不修改模型，也不查询后端连接或任务状态（用 comsol_status）；模型未打开时返回 error。"
        "返回 JSON：name/tag/version/file/parameters/components/studies/solutions/datasets/problems/results/exports。"
    ),
    read_only=True,
    idempotent=True,
)
def comsol_inspect() -> str:
    def job():
        model = _need_model()
        j = model.java
        data: dict[str, Any] = {
            "name": model.name(),
            "tag": str(j.tag()),
            "version": _safe(model.version),
            "file": str(model.file()) if _has_file(model) else None,
            "parameters": _safe(lambda: model.parameters()) or {},
            "components": [],
            "studies": [],
            "solutions": _safe(model.solutions) or [],
            "datasets": _dataset_summary(j),
            "problems": _safe(model.problems) or [],
            "results": [],
            "exports": [],
        }

        for ctag in _tags(j.modelNode()):
            comp_node = j.modelNode(ctag)
            comp: dict[str, Any] = {"tag": ctag, "label": _label(comp_node)}
            geoms = []
            for gtag in _tags(comp_node.geom()):
                g = comp_node.geom(gtag)
                geoms.append(
                    {
                        "tag": gtag,
                        "label": _label(g),
                        "dim": _safe(g.getSDim),
                        "domains": _safe(g.getNDomains),
                        "boundaries": _safe(g.getNBoundaries),
                        "features": [
                            {"tag": t, "type": _safe(lambda t=t, g=g: str(g.feature(t).getType()))}
                            for t in _tags(g.feature())
                        ],
                    }
                )
            comp["geometry"] = geoms

            physics = []
            for ptag in _tags(comp_node.physics()):
                p = comp_node.physics(ptag)
                feats = []
                for ftag in _tags(p.feature()):
                    f = p.feature(ftag)
                    ent = _safe(lambda f=f: [int(x) for x in f.selection().entities()])
                    feats.append(
                        {
                            "tag": ftag,
                            "type": _safe(lambda f=f: str(f.getType())),
                            "selection": ent,
                        }
                    )
                physics.append(
                    {
                        "tag": ptag,
                        "type": _safe(lambda p=p: str(p.getType())),
                        "label": _label(p),
                        "selection": _safe(
                            lambda p=p: [int(x) for x in p.selection().entities()]
                        ),
                        "features": feats,
                    }
                )
            comp["physics"] = physics

            comp["materials"] = [
                {"tag": t, "label": _label(comp_node.material(t))}
                for t in _tags(comp_node.material())
            ]
            comp["selections"] = [
                {
                    "tag": t,
                    "type": _safe(lambda t=t, c=comp_node: str(c.selection(t).getType())),
                    "entities": _safe(
                        lambda t=t, c=comp_node: [
                            int(x) for x in c.selection(t).entities()
                        ]
                    ),
                }
                for t in _tags(comp_node.selection())
            ]
            comp["meshes"] = []
            for mtag in _tags(comp_node.mesh()):
                m = comp_node.mesh(mtag)
                comp["meshes"].append(
                    {
                        "tag": mtag,
                        "elements": _safe(m.getNumElem),
                        "vertices": _safe(m.getNumVertex),
                    }
                )
            data["components"].append(comp)

        for stag in _tags(j.study()):
            s = j.study(stag)
            data["studies"].append(
                {
                    "tag": stag,
                    "label": _label(s),
                    "features": [
                        {"tag": t, "type": _safe(lambda t=t, s=s: str(s.feature(t).getType()))}
                        for t in _tags(s.feature())
                    ],
                }
            )

        for rtag in _tags(j.result()):
            r = j.result(rtag)
            data["results"].append(
                {
                    "tag": rtag,
                    "label": _label(r),
                    "type": _safe(lambda r=r: str(r.getType())),
                }
            )
        for etag in _tags(j.result().export()):
            e = j.result().export(etag)
            data["exports"].append(
                {
                    "tag": etag,
                    "type": _safe(lambda e=e: str(e.getType())),
                }
            )

        return data

    try:
        return _json(WORKER.call(job, timeout=120))
    except Exception as exc:
        return _json(_error_payload(exc))


@_tool(
    "comsol_datasets",
    "数据集与求解数据状态",
    (
        "只读列出当前模型的数据集及其求解数据状态：tag（dsetN）、label（所属研究/解）、solution、has_data。"
        "求解后要找“结果存在哪个数据集”，或打开交付/清理过的 .mph 想确认哪些数据集还有数据时用它；"
        "看模型整体结构用 comsol_inspect，求值/导出/出图用 comsol_eval / comsol_export / comsol_plot（dataset 可传 tag 或 label），"
        "释放数据用 comsol_model(action='clear_data')。"
        "has_data=false 表示该数据集尚未求解或求解数据已被清除（打开交付的 .mph 常见），需先 comsol_solve 重算对应研究。"
        "不修改模型；返回 JSON：{datasets:[{tag,label,solution,has_data}]}；模型未打开时返回 error。"
    ),
    read_only=True,
    idempotent=True,
)
def comsol_datasets() -> str:
    def job():
        model = _need_model()
        return {"datasets": _dataset_summary(model.java)}

    try:
        return _json(WORKER.call(job, timeout=60, operation="comsol_datasets"))
    except Exception as exc:
        return _json(_error_payload(exc))


# --------------------------------------------------------------------------
# 通用建模：几何 / 物理场 / 选择
# --------------------------------------------------------------------------


def _set_props(node, properties: dict | None) -> list[str]:
    """把 Python 字典写进 COMSOL 节点，返回成功设置的键。"""
    keys = []
    for key, value in (properties or {}).items():
        if isinstance(value, bool):
            node.set(key, _jboolean(value))
        elif isinstance(value, int):
            node.set(key, _jint(value))
        elif isinstance(value, float):
            node.set(key, float(value))
        elif isinstance(value, (list, tuple)):
            node.set(key, [str(x) for x in value])
        else:
            node.set(key, str(value))
        keys.append(key)
    return keys


def _jint(value: int):
    import jpype

    return jpype.JInt(int(value))


def _jboolean(value: bool):
    import jpype

    return jpype.JBoolean(bool(value))


def _first_component(j) -> str:
    tags = _tags(j.modelNode())
    if not tags:
        raise RuntimeError("模型里没有组件，先创建组件（comsol_geometry 会自动建）。")
    return tags[0]


def _ensure_component(j, component: str = "", dimension: int = 3) -> str:
    tags = _tags(j.modelNode())
    if component:
        if component in tags:
            return component
        # 明确指定了不存在的组件：创建它，而不是静默用第一个
        j.modelNode().create(component)
        j.modelNode(component).geom().create("geom1", int(dimension or 3))
        return component
    if tags:
        return tags[0]
    j.modelNode().create("comp1")
    j.modelNode("comp1").geom().create("geom1", int(dimension or 3))
    return "comp1"


def _ensure_geometry(j, component: str, geometry: str = "", dimension: int = 3) -> str:
    comp = j.modelNode(component)
    tags = _tags(comp.geom())
    if geometry:
        if geometry in tags:
            return geometry
        # 明确指定了不存在的几何：按指定 tag 创建，而不是静默用第一个
        comp.geom().create(geometry, int(dimension or 3))
        return geometry
    if tags:
        return tags[0]
    comp.geom().create("geom1", int(dimension or 3))
    return "geom1"


def _geometry_dim(j, component: str, geometry: str) -> int:
    try:
        return int(j.modelNode(component).geom(geometry).getSDim())
    except Exception:
        return 3


def _set_geometry_props(feat, properties: dict | None) -> list[str]:
    """几何属性写入；布尔运算的 input/input2 走 selection，不能直接 set。"""
    props = dict(properties or {})
    changed: list[str] = []
    for key in ("input", "input2"):
        if key in props:
            values = props.pop(key)
            if isinstance(values, str) or not isinstance(values, (list, tuple)):
                values = [values]
            feat.selection(key).set([str(v) for v in values])
            changed.append(key)
    changed.extend(_set_props(feat, props))
    return changed


@_tool(
    "comsol_geometry",
    "几何特征建模",
    (
        "构建和编辑几何特征树：action=list 列出几何与特征，create 新建特征（feature_type 如 "
        "Block/Cylinder/Sphere/Rectangle/Circle/Import/Union/Difference），update 改属性，delete 删除特征，run 重建几何。"
        "用 create+feature_type 建几何体与布尔运算，update 改尺寸/位置，delete 删特征，run 重建几何让改动生效；"
        "命名选区用 comsol_selection，物理场用 comsol_physics，材料用 comsol_material，网格用 comsol_mesh。"
        "本工具不改物理场/材料/网格/全局参数；要确认 tag 或结构用 comsol_inspect；"
        "模型没有组件或几何时 create/run 会自动创建（dimension 2 或 3）。"
        "properties 写特征属性（如 {'size':['0.1','0.1','0.12'],'pos':['0','0','0']}；布尔运算用 input/input2 传对象 tag 列表或单个 tag）；"
        "tag 省略时自动生成；update 需要 properties；delete 是破坏性操作，会移除特征。"
        "返回 JSON（updated 带 properties_set）；出错返回 error/error_code/hint。"
    ),
    destructive=True,
)
def comsol_geometry(
    action: Annotated[str, Field(description="list（默认）| create 新建 | update 改属性 | delete 删除 | run 重建几何。")] = "list",
    component: Annotated[str, Field(description="组件 tag；留空=第一个组件（不存在时自动创建）。")] = "",
    geometry: Annotated[str, Field(description="几何 tag；留空=第一个几何（不存在时自动创建）。")] = "",
    tag: Annotated[str, Field(description="特征 tag：update/delete 必填；create 可指定（省略自动生成）。")] = "",
    feature_type: Annotated[
        str, Field(description="create 的特征类型：Block/Cylinder/Sphere/Rectangle/Circle/Import/Union/Difference 等。")
    ] = "",
    properties: Annotated[
        dict | None,
        Field(description="特征属性字典，键为 COMSOL 属性名（如 size、pos、r、h、input、input2），值为字符串/数字/列表。"),
    ] = None,
    dimension: Annotated[int, Field(description="自动创建组件/几何时的空间维度 1、2 或 3；0=使用已有组件（若需新建则按 3）。")] = 0,
) -> str:
    if dimension not in (0, 1, 2, 3):
        return _json(
            _error_payload(ValueError(f"dimension 必须是 0（沿用/自动）、1、2 或 3，收到 {dimension}。"))
        )

    def job():
        model = _need_model()
        j = model.java
        action_lower = action.lower()

        if action_lower == "list":
            out = []
            for ctag in _tags(j.modelNode()):
                comp = j.modelNode(ctag)
                for gtag in _tags(comp.geom()):
                    g = comp.geom(gtag)
                    out.append(
                        {
                            "component": ctag,
                            "geometry": gtag,
                            "dim": _safe(g.getSDim),
                            "domains": _safe(g.getNDomains),
                            "boundaries": _safe(g.getNBoundaries),
                            "features": [
                                {
                                    "tag": t,
                                    "type": _safe(lambda t=t, g=g: str(g.feature(t).getType())),
                                }
                                for t in _tags(g.feature())
                            ],
                        }
                    )
            return {"geometries": out}

        ctag = _ensure_component(j, component, dimension or 3)
        gtag = _ensure_geometry(j, ctag, geometry, dimension or 3)
        g = j.modelNode(ctag).geom(gtag)

        if action_lower in ("create", "add"):
            if not feature_type:
                raise ValueError("create 需要 feature_type，例如 Block。")
            feature_tag = tag or f"{feature_type.lower()}_{len(_tags(g.feature())) + 1}"
            feat = g.create(feature_tag, feature_type)
            changed = _set_geometry_props(feat, properties)
            return {
                "created": feature_tag,
                "feature_type": feature_type,
                "component": ctag,
                "geometry": gtag,
                "properties_set": changed,
            }

        if action_lower in ("update", "set"):
            if not tag:
                raise ValueError("update 需要 tag。")
            if not properties:
                raise ValueError("update 需要 properties（要修改的属性字典）。")
            feat = g.feature(tag)
            changed = _set_geometry_props(feat, properties)
            return {"updated": tag, "properties_set": changed}

        if action_lower in ("delete", "remove"):
            if not tag:
                raise ValueError("delete 需要 tag。")
            g.feature().remove(tag)
            return {"removed": tag}

        if action_lower == "run":
            t0 = time.time()
            g.run()
            return {
                "geometry": gtag,
                "domains": _safe(g.getNDomains),
                "boundaries": _safe(g.getNBoundaries),
                "elapsed_s": round(time.time() - t0, 2),
            }

        raise ValueError(f"未知 action：{action}，可用：list/create/update/delete/run")

    try:
        return _json(WORKER.call(job, timeout=600))
    except Exception as exc:
        return _json(_error_payload(exc))


def _selection_job(
    action: str,
    component: str = "",
    tag: str = "",
    selection_type: str = "Box",
    entity_dim: int | None = None,
    box: list[float] | None = None,
    center: list[float] | None = None,
    radius: float = 0.0,
    entities: list[int] | None = None,
    condition: str = "",
) -> dict[str, Any]:
    """命名选择（Box/Ball/Explicit）的实现；由 comsol_selection 调用（在 worker 线程内）。"""
    model = _need_model()
    j = model.java
    ctag = component or _first_component(j)
    comp = j.modelNode(ctag)
    action_lower = action.lower()

    if action_lower == "list":
        out = []
        for stag in _tags(comp.selection()):
            sel = comp.selection(stag)
            out.append(
                {
                    "tag": stag,
                    "type": _safe(lambda sel=sel: str(sel.getType())),
                    "entities": _safe(lambda sel=sel: [int(x) for x in sel.entities()]),
                }
            )
        return {"component": ctag, "selections": out}

    if action_lower == "remove":
        if not tag:
            raise ValueError("remove 需要 tag。")
        comp.selection().remove(tag)
        return {"removed": tag}

    if action_lower != "create":
        raise ValueError(f"未知选择 action：{action}，可用：list/create/remove")

    type_map = {"box": "Box", "ball": "Ball", "explicit": "Explicit"}
    sel_type = type_map.get(str(selection_type or "Box").strip().lower())
    if not sel_type:
        raise ValueError(f"不支持的 selection_type：{selection_type}，可用：Box/Ball/Explicit")
    if box is not None and len(box) not in (4, 6):
        raise ValueError(f"Box 选择 box 需要 4 个数（2D）或 6 个数（3D），收到 {len(box)} 个。")
    cond = (condition or "").strip().lower()
    if cond not in ("", "intersects", "inside"):
        raise ValueError(f"未知 condition：{condition}，可用：intersects/inside")
    if sel_type == "Box" and not box:
        raise ValueError("Box 选择需要 box 坐标。")
    if sel_type == "Ball" and (not center or len(center) < 2):
        raise ValueError("Ball 选择需要 center（[x,y] 或 [x,y,z]）。")
    if sel_type == "Explicit" and not entities:
        raise ValueError("Explicit 选择需要 entities。")

    sel_tag = tag or f"sel_{len(_tags(comp.selection())) + 1}"
    geom_tag = _tags(comp.geom())[0] if _tags(comp.geom()) else ""
    gdim = _geometry_dim(j, ctag, geom_tag) if geom_tag else 3
    dim = gdim if entity_dim is None else int(entity_dim)
    if dim < 0 or dim > gdim:
        raise ValueError(
            f"entity_dim={entity_dim} 不适用于 {gdim}D 几何；可用 0..{gdim}"
            f"（0=点实体；留空=自动取几何维度 {gdim}）。"
        )
    # 域选择用 intersects（避免边界重合判定失败），面/边用 inside（避免误选相邻实体）
    cond = cond or ("intersects" if dim >= gdim else "inside")

    sel = comp.selection().create(sel_tag, sel_type)
    try:
        sel.set("entitydim", _jint(dim))
    except Exception:
        pass

    if sel_type == "Box":
        coords = list(box)
        if len(coords) == 4:
            coords = coords + [-0.01, 0.01]
        names = ["xmin", "xmax", "ymin", "ymax", "zmin", "zmax"]
        for name, value in zip(names, coords):
            sel.set(name, float(value))
        sel.set("condition", cond)
    elif sel_type == "Ball":
        sel.set("posx", float(center[0]))
        sel.set("posy", float(center[1]))
        sel.set("posz", float(center[2]) if len(center) > 2 else 0.0)
        sel.set("r", float(radius or 0.01))
        sel.set("condition", cond)
    else:  # Explicit
        # COMSOL 6.4：Explicit 选择没有 entitydim 属性，要先 geom(tag, 维度)，再用 sel.set(Java int[]) 写入实体
        if geom_tag:
            try:
                sel.geom(geom_tag, int(dim))
            except Exception:
                pass
        import jpype

        sel.set(jpype.JArray(jpype.JInt)([int(x) for x in entities]))

    return {
        "selection": sel_tag,
        "type": sel_type,
        "entity_dim": dim,
        "entities": _safe(lambda: [int(x) for x in sel.entities()]),
    }


@_tool(
    "comsol_selection",
    "命名选择",
    (
        "管理命名选择（COMSOL 的 Box / Ball / Explicit Selection）：action=list 列出选择及其实体，create 新建，remove 删除。"
        "用坐标框、球或实体编号圈出域/面/边/点并命名，之后在 comsol_physics（named_selection 参数）或 comsol_material"
        "（named_selection 参数）中按 tag 引用；边界条件没生效时可先 action='list' 看选择是否为空。"
        "selection_type=Box 用 box=[xmin,xmax,ymin,ymax]（2D 可只给 4 个数，3D 给 6 个），Ball 用 center+radius，Explicit 用 entities=[编号]；"
        "entity_dim 是 COMSOL 实体维度（随几何维度变化）：2D 域=2、边界=1、点=0；3D 域=3、面=2、边=1、点=0；"
        "留空=自动取几何维度（旧调用传 0 表示自动的请改为省略；显式 0 现在表示点选择）；"
        "Explicit 按它指定实体层（如 2D 边界传 1、点传 0）；"
        "condition 留空自动（域用 intersects，其余用 inside），需要完全包含时传 inside；tag 省略时自动生成 sel_<N>；"
        "remove 是破坏性操作。返回 JSON（selections / selection / entities / removed）；出错返回 error/error_code/hint。"
    ),
    destructive=True,
)
def comsol_selection(
    action: Annotated[str, Field(description="list（默认）列出选择 | create 新建选择 | remove 删除选择。")] = "list",
    component: Annotated[str, Field(description="组件 tag；留空=第一个组件。")] = "",
    tag: Annotated[str, Field(description="选择 tag：create 省略自动生成 sel_<N>；remove 必填。")] = "",
    selection_type: Annotated[str, Field(description="create 的选择类型：Box（默认）/Ball/Explicit。")] = "Box",
    entity_dim: Annotated[
        int | None,
        Field(
            description="选择实体维度（COMSOL 实体维度）：2D 域=2、边界=1、点=0；3D 域=3、面=2、边=1、点=0；留空=自动取几何维度（显式 0 表示点选择）。"
        ),
    ] = None,
    box: Annotated[
        list[float] | None,
        Field(description="Box 选择区域 [xmin,xmax,ymin,ymax]（2D）或 [xmin,xmax,ymin,ymax,zmin,zmax]（3D）。"),
    ] = None,
    center: Annotated[list[float] | None, Field(description="Ball 选择中心 [x,y] 或 [x,y,z]。")] = None,
    radius: Annotated[float, Field(description="Ball 选择半径。")] = 0.0,
    entities: Annotated[list[int] | None, Field(description="Explicit 选择的实体编号列表。")] = None,
    condition: Annotated[
        str, Field(description="选择判定：intersects 或 inside；留空自动（域用 intersects，面/边/点用 inside）。")
    ] = "",
) -> str:
    def job():
        return _selection_job(
            action,
            component,
            tag,
            selection_type,
            entity_dim,
            box,
            center,
            radius,
            entities,
            condition,
        )

    try:
        return _json(WORKER.call(job, timeout=120))
    except Exception as exc:
        return _json(_error_payload(exc))


@_tool(
    "comsol_physics",
    "物理场接口与特征",
    (
        "管理当前模型的物理场接口与特征：action=list 列出接口/特征，add_interface 新建接口（physics_type 如 "
        "HeatTransfer/SolidMechanics/LaminarFlow/Electrostatics），add_feature 加边界/域特征（feature_type 如 "
        "TemperatureBoundary/HeatFluxBoundary/InletBoundary），update_feature 设置选择或属性，remove_feature/remove_interface 删除。"
        "用它配置物理场；几何与命名选择用 comsol_geometry，材料物性用 comsol_material，网格用 comsol_mesh，求解用 comsol_solve。"
        "各特征有哪些属性、默认值和单位，先查 comsol_properties(kind='physics_feature', physics=..., feature=...) 或 comsol_help(topic=...)（离线速查）；selection 与 named_selection 二选一"
        "（命名选择须已存在，否则在创建特征前报 INVALID_ARGUMENT），都留空则沿用特征默认选择。"
        "update_feature 只改传了的字段（properties/selection/named_selection 至少给一个）；remove_* 是破坏性操作会删除特征/接口；"
        "dimension 是 COMSOL 实体维度：点=0、1D 域=1、2D 边界=1、2D 域=2、3D 面=2、3D 域=3；留空按几何自动推断（gdim-1，1D 为 1；1D 点特征与域特征请显式传 dimension）。"
        "返回 JSON（physics/interface/feature/selection/properties_set/removed 等）；出错返回 error/error_code/hint。"
    ),
    destructive=True,
)
def comsol_physics(
    action: Annotated[
        str, Field(description="list | add_interface | add_feature | update_feature | remove_feature | remove_interface。")
    ] = "list",
    component: Annotated[str, Field(description="组件 tag；留空=第一个组件。")] = "",
    physics: Annotated[str, Field(description="物理场接口 tag（如 'ht'）；除 list/add_interface 外必填。")] = "",
    physics_type: Annotated[
        str, Field(description="add_interface 用的 COMSOL 物理场类型名，如 HeatTransfer、SolidMechanics、LaminarFlow、Electrostatics。")
    ] = "",
    tag: Annotated[str, Field(description="特征 tag：add_feature 省略时自动生成；update_feature/remove_feature 必填。")] = "",
    feature_type: Annotated[
        str, Field(description="add_feature 的特征类型名，如 TemperatureBoundary、HeatFluxBoundary、InletBoundary、Fixed。")
    ] = "",
    selection: Annotated[list[int] | None, Field(description="实体编号列表（域/边界/边）；与 named_selection 二选一。")] = None,
    named_selection: Annotated[
        str, Field(description="命名选择 tag（由 comsol_selection(action='create') 生成）；与 selection 二选一。")
    ] = "",
    properties: Annotated[
        dict | None,
        Field(description="特征属性字典，键为 COMSOL 属性名，值可带单位，如 {'T0':'373.15[K]'}、{'q0':'1e4[W/m^2]'}。"),
    ] = None,
    dimension: Annotated[
        int | None,
        Field(
            description="特征维度（COMSOL 实体维度）：点=0、1D 域=1、2D 边界=1、2D 域=2、3D 面=2、3D 域=3；留空=按几何自动推断（gdim-1，1D 为 1）。"
        ),
    ] = None,
) -> str:
    def job():
        model = _need_model()
        j = model.java
        action_lower = action.lower()
        ctag = component or _first_component(j)

        if action_lower == "list":
            out = []
            for ptag in _tags(j.modelNode(ctag).physics()):
                p = j.modelNode(ctag).physics(ptag)
                out.append(
                    {
                        "tag": ptag,
                        "type": _safe(lambda p=p: str(p.getType())),
                        "label": _label(p),
                        "features": [
                            {
                                "tag": ft,
                                "type": _safe(lambda ft=ft, p=p: str(p.feature(ft).getType())),
                                "selection": _safe(
                                    lambda ft=ft, p=p: [
                                        int(x) for x in p.feature(ft).selection().entities()
                                    ]
                                ),
                            }
                            for ft in _tags(p.feature())
                        ],
                    }
                )
            return {"component": ctag, "physics": out}

        def check_binding() -> None:
            if selection is not None and named_selection:
                raise ValueError("selection 与 named_selection 只能传一个（二选一）。")
            if named_selection:
                existing = _tags(j.modelNode(ctag).selection())
                if named_selection not in existing:
                    raise ValueError(
                        f"找不到命名选择 {named_selection}，现有：{existing}。"
                        "先用 comsol_selection(action='create') 创建，或检查 component。"
                    )

        if action_lower == "add_interface":
            if not physics_type:
                raise ValueError("add_interface 需要 physics_type。")
            gtag = _ensure_geometry(j, ctag, "", 3)
            ptag = tag or physics_type.lower()[:8]
            p = j.modelNode(ctag).physics().create(ptag, physics_type, gtag)
            return {
                "interface": ptag,
                "type": physics_type,
                "geometry": gtag,
            }

        if action_lower == "remove_interface":
            if not physics:
                raise ValueError("remove_interface 需要 physics。")
            j.modelNode(ctag).physics().remove(physics)
            return {"removed": physics}

        if not physics:
            raise ValueError("该操作需要 physics（接口 tag）。")
        p = j.modelNode(ctag).physics(physics)

        if action_lower == "add_feature":
            if not feature_type:
                raise ValueError("add_feature 需要 feature_type。")
            check_binding()
            geoms = _tags(j.modelNode(ctag).geom())
            if not geoms:
                raise RuntimeError("组件没有几何，先用 comsol_geometry 创建。")
            gdim = _geometry_dim(j, ctag, geoms[0])
            dim = int(dimension) if dimension is not None else max(1, gdim - 1)
            if dim < 0 or dim > gdim:
                raise ValueError(
                    f"dimension={dimension} 不适用于 {gdim}D 几何；可用 0..{gdim}。"
                )
            ftag = tag or f"{feature_type.lower()[:8]}_{len(_tags(p.feature())) + 1}"
            feat = p.create(ftag, feature_type, int(dim))
            if named_selection:
                feat.selection().named(named_selection)
            elif selection:
                feat.selection().set([int(x) for x in selection])
            changed = _set_props(feat, properties)
            return {
                "feature": ftag,
                "type": feature_type,
                "dimension": int(dim),
                "selection": _safe(lambda: [int(x) for x in feat.selection().entities()]),
                "properties_set": changed,
            }

        if action_lower in ("update_feature", "set_feature"):
            if not tag:
                raise ValueError("update_feature 需要 tag。")
            if properties is None and selection is None and not named_selection:
                raise ValueError("update_feature 需要 properties、selection 或 named_selection 至少一个。")
            check_binding()
            feat = p.feature(tag)
            if named_selection:
                feat.selection().named(named_selection)
            elif selection is not None:
                feat.selection().set([int(x) for x in selection])
            changed = _set_props(feat, properties)
            return {
                "feature": tag,
                "selection": _safe(lambda: [int(x) for x in feat.selection().entities()]),
                "properties_set": changed,
            }

        if action_lower == "remove_feature":
            if not tag:
                raise ValueError("remove_feature 需要 tag。")
            p.feature().remove(tag)
            return {"removed": tag}

        raise ValueError(
            f"未知 action：{action}，可用：list/add_interface/remove_interface/"
            "add_feature/update_feature/remove_feature"
        )

    try:
        return _json(WORKER.call(job, timeout=600))
    except Exception as exc:
        return _json(_error_payload(exc))


_MATERIAL_KEYS = (
    "thermalconductivity",
    "density",
    "heatcapacity",
    "youngsmodulus",
    "poissonsratio",
    "relpermittivity",
    "mur",
    "electricconductivity",
    "dynamicviscosity",
    "permeability",
    "porosity",
)


def _material_value(pg, key: str) -> str | None:
    """Material property groups expose getString/getDouble, not get. Try them in order."""
    for method in ("getString", "getDouble", "getInt", "getBoolean"):
        fn = getattr(pg, method, None)
        if fn is None:
            continue
        try:
            value = fn(key)
        except Exception:
            continue
        if value is not None and str(value).strip():
            return str(value)
    return None

# 物理场对应的最小配置规则。只做“有没有关键驱动/约束”的硬检查，
# 物性等无法可靠读取的项一律降级为 warning，避免误报。
_PHYSICS_RULES: dict[str, dict[str, Any]] = {
    "heat_transfer": {
        "labels": ("heattransfer", "heat transfer"),
        "material_props": ("thermalconductivity",),
        "driving": (
            "temperatureboundary",
            "heatfluxboundary",
            "convectiveheatflux",
            "heatsource",
            "boundaryheatsource",
            "domainheatsource",
            "lineheatsource",
            "pointheatsource",
        ),
        "reference": ("temperatureboundary", "convectiveheatflux"),
        "results": ("T",),
    },
    "solid_mechanics": {
        "labels": ("solidmechanics", "solid mechanics"),
        "material_props": ("youngsmodulus", "poissonsratio"),
        "constraints": ("fixed", "roller", "prescribeddisplacement"),
        "loads": ("boundaryload", "edgeload", "pointload", "bodyload", "gravity"),
        "results": ("solid.mises", "solid.disp"),
    },
    "fluid_flow": {
        "labels": ("laminarflow", "laminar flow", "turbulentflow", "creepingflow"),
        "material_props": ("density", "dynamicviscosity"),
        "inlet": ("inletboundary", "inlet"),
        "outlet": ("outletboundary", "outlet", "pressure", "openboundary"),
        "results": ("spf.U", "p"),
    },
    "electrostatics": {
        "labels": ("electrostatics",),
        "material_props": ("relpermittivity",),
        "ground": ("ground",),
        "excitation": ("terminal", "electricpotential", "floatingpotential"),
        "results": ("es.normE", "es.V"),
    },
    "electric_currents": {
        "labels": ("electriccurrents", "conductivemedia"),
        "material_props": ("electricconductivity",),
        "ground": ("ground",),
        "excitation": ("terminal", "electricpotential", "currentdensity"),
        "results": ("ec.normJ", "ec.V"),
    },
    "darcy_flow": {
        "labels": ("darcyslaw", "darcy"),
        "material_props": ("permeability", "porosity", "dynamicviscosity"),
        "driving": ("pressure", "massflux"),
        "results": ("dl.p", "dl.U"),
    },
    "magnetic_fields": {
        "labels": ("magneticfields", "inductioncurrents"),
        "material_props": ("mur",),
        "driving": ("coil", "externalcurrentdensity"),
        "results": ("mf.normB", "mf.intWm"),
    },
}


def _normalize(text: str) -> str:
    return (text or "").lower().replace(" ", "")


def _physics_kind(type_name: str) -> str:
    text = _normalize(type_name)
    for key, rule in _PHYSICS_RULES.items():
        if any(_normalize(label) in text for label in rule["labels"]):
            return key
    return ""


def _feature_facts(physics) -> list[dict[str, Any]]:
    out = []
    for ft in _tags(physics.feature()):
        feat = physics.feature(ft)
        out.append(
            {
                "tag": ft,
                "type": str(_safe(lambda feat=feat: feat.getType()) or ""),
                "selection": _safe(
                    lambda feat=feat: [int(x) for x in feat.selection().entities()]
                ),
            }
        )
    return out


def _collect_facts(j, model) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "components": [],
        "geometry": [],
        "materials": [],
        "physics": [],
        "meshes": [],
        "studies": [],
        "solutions": _safe(model.solutions) or [],
        "problems": _safe(model.problems) or [],
    }
    for ctag in _tags(j.modelNode()):
        comp = j.modelNode(ctag)
        facts["components"].append(ctag)
        for gtag in _tags(comp.geom()):
            g = comp.geom(gtag)
            facts["geometry"].append(
                {
                    "tag": gtag,
                    "domains": _safe(g.getNDomains),
                    "boundaries": _safe(g.getNBoundaries),
                }
            )
        for mtag in _tags(comp.material()):
            mat = comp.material(mtag)
            props: dict[str, str] = {}
            for gname in _tags(mat.propertyGroup()):
                pg = mat.propertyGroup(gname)
                for key in _MATERIAL_KEYS:
                    value = _material_value(pg, key)
                    if value is not None:
                        props[key] = value
            facts["materials"].append(
                {
                    "tag": mtag,
                    "properties": props,
                    "domains": _safe(
                        lambda mat=mat: [int(x) for x in mat.selection().entities()]
                    ),
                }
            )
        for ptag in _tags(comp.physics()):
            p = comp.physics(ptag)
            facts["physics"].append(
                {
                    "tag": ptag,
                    "type": str(_safe(lambda p=p: p.getType()) or ""),
                    "features": _feature_facts(p),
                }
            )
        for mtag in _tags(comp.mesh()):
            facts["meshes"].append(
                {"tag": mtag, "stats": _mesh_stats(comp.mesh(mtag))}
            )
    for stag in _tags(j.study()):
        st = j.study(stag)
        steps = []
        for ft in _tags(st.feature()):
            steps.append(
                {
                    "tag": ft,
                    "type": str(
                        _safe(lambda ft=ft, st=st: st.feature(ft).getType()) or ""
                    ),
                }
            )
        facts["studies"].append({"tag": stag, "steps": steps})
    return facts


def _infer_physics_type(facts: dict[str, Any]) -> str:
    for item in facts["physics"]:
        kind = _physics_kind(item["type"])
        if kind:
            return kind
    return "general"


def _diagnose_model(model, requested_type: str = "", include_results: bool = False):
    j = model.java
    facts = _collect_facts(j, model)
    known = set(_PHYSICS_RULES)
    if requested_type and requested_type != "general" and requested_type not in known:
        raise ValueError(
            f"未知 physics_type：{requested_type}，可用：{sorted(known)} 或 general"
        )
    inferred = (
        _infer_physics_type(facts)
        if requested_type in ("", "general")
        else requested_type
    )
    sections: dict[str, dict[str, Any]] = {
        name: {"issues": [], "warnings": []}
        for name in ("geometry", "materials", "physics", "boundaries", "mesh", "study", "results")
    }
    sections["results"]["values"] = {}
    issues: list[dict[str, Any]] = []
    warnings: list[str] = []

    def add(
        section: str,
        level: str,
        code: str,
        message: str,
        hint: str | None = None,
        details: Any = None,
    ) -> None:
        item: dict[str, Any] = {
            "code": code,
            "section": section,
            "message": message,
        }
        if hint:
            item["hint"] = hint
        if details is not None:
            item["details"] = details
        sections[section][level].append(item)
        if level == "issues":
            issues.append(item)
        else:
            warnings.append(message)

    # 几何
    if not facts["components"]:
        add("geometry", "issues", "missing_component", "模型没有组件。", "先用 comsol_geometry 创建几何。")
    if not facts["geometry"]:
        add("geometry", "issues", "missing_geometry", "没有几何序列。", "用 comsol_geometry create 后 action=run。")
    else:
        domains = sum(int(g.get("domains") or 0) for g in facts["geometry"])
        boundaries = sum(int(g.get("boundaries") or 0) for g in facts["geometry"])
        if domains == 0:
            add("geometry", "issues", "geometry_not_built", "几何没有域，可能还没 run。", "运行 comsol_geometry action=run。")
        if boundaries == 0:
            add("geometry", "issues", "no_boundaries", "几何没有边界。")

    # 材料
    if not facts["materials"]:
        add("materials", "issues", "missing_material", "没有材料。", "用 comsol_material create preset=... 或 properties。")
    else:
        rule = _PHYSICS_RULES.get(inferred)
        if rule and rule.get("material_props"):
            missing = [
                prop
                for prop in rule["material_props"]
                if not any(prop in m["properties"] for m in facts["materials"])
            ]
            if missing:
                add(
                    "materials",
                    "warnings",
                    "material_properties_not_detected",
                    f"未从材料属性组读到 {missing}；COMSOL 可能仍已设置，建议检查。",
                    "用 comsol_material action=list 或 comsol_inspect 确认。",
                )
        if not any(m.get("domains") for m in facts["materials"]):
            add(
                "materials",
                "warnings",
                "material_selection_empty",
                "材料没有选择域。",
                "用 comsol_material action=update tag=... selection=[域编号]（或 named_selection）绑定域。",
            )

    # 物理场
    if not facts["physics"]:
        add("physics", "issues", "missing_physics", "没有物理场接口。", "用 comsol_physics add_interface。")
    else:
        kinds = [_physics_kind(p["type"]) for p in facts["physics"]]
        if requested_type and requested_type != "general" and requested_type not in kinds:
            add(
                "physics",
                "issues",
                "physics_mismatch",
                f"请求 {requested_type}，实际物理场：{[p['type'] for p in facts['physics']]}",
            )
        for p in facts["physics"]:
            kind = _physics_kind(p["type"])
            rule = _PHYSICS_RULES.get(kind)
            # 选择为空的边界特征不算生效；None 表示元数据不可读，保留为“不确定”
            active_types = {
                _normalize(f["type"])
                for f in p["features"]
                if f["type"]
                and (f["selection"] is None or len(f["selection"]) > 0)
            }
            relevant: set[str] = set()
            if rule:
                for key in (
                    "driving",
                    "reference",
                    "constraints",
                    "loads",
                    "inlet",
                    "outlet",
                    "ground",
                    "excitation",
                ):
                    relevant.update(_normalize(v) for v in rule.get(key, ()))
            for f in p["features"]:
                if f["type"] and _normalize(f["type"]) in relevant and not f["selection"]:
                    add(
                        "boundaries",
                        "warnings",
                        "empty_selection",
                        f"特征 {p['tag']}/{f['tag']}（{f['type']}）选择为空。",
                        "用 comsol_physics update_feature 绑定边界编号或命名选择。",
                    )

            if kind == "heat_transfer":
                if not active_types & {_normalize(v) for v in rule["driving"]}:
                    add(
                        "boundaries",
                        "issues",
                        "heat_no_driving_condition",
                        "热传导没有温度/热流/对流/热源等驱动条件。",
                        "用 comsol_physics add_feature 加 TemperatureBoundary 或 HeatFluxBoundary。",
                    )
                elif not active_types & {_normalize(v) for v in rule["reference"]}:
                    add(
                        "boundaries",
                        "warnings",
                        "heat_no_temperature_reference",
                        "只有热流/热源，没有温度或对流参考，绝对温度可能不确定。",
                    )
            elif kind == "solid_mechanics":
                if not active_types & {_normalize(v) for v in rule["constraints"]}:
                    add(
                        "boundaries",
                        "issues",
                        "solid_missing_constraint",
                        "固体力学没有 Fixed/Roller/PrescribedDisplacement 约束，可能出现刚体位移。",
                    )
                if not active_types & {_normalize(v) for v in rule["loads"]}:
                    add(
                        "boundaries",
                        "warnings",
                        "solid_no_load",
                        "没有检测到载荷；解出的应力可能是平凡解。",
                    )
            elif kind == "fluid_flow":
                if not active_types & {_normalize(v) for v in rule["inlet"]}:
                    add("boundaries", "issues", "flow_missing_inlet", "流动没有入口边界。")
                if not active_types & {_normalize(v) for v in rule["outlet"]}:
                    add("boundaries", "issues", "flow_missing_outlet", "流动没有出口/压力参考。")
            elif kind in ("electrostatics", "electric_currents"):
                if not active_types & {_normalize(v) for v in rule["ground"]}:
                    add("boundaries", "warnings", "missing_ground", "没有 Ground/参考电位，电位可能欠定。")
                if not active_types & {_normalize(v) for v in rule["excitation"]}:
                    add("boundaries", "issues", "missing_excitation", "没有 Terminal/ElectricPotential/电流激励。")
            elif kind == "darcy_flow":
                if not active_types & {_normalize(v) for v in rule["driving"]}:
                    add("boundaries", "issues", "darcy_no_driving", "Darcy 流动没有压力/质量通量驱动。")
            elif kind == "magnetic_fields" and not active_types & {
                _normalize(v) for v in rule["driving"]
            }:
                add(
                    "boundaries",
                    "warnings",
                    "magnetic_excitation_not_detected",
                    "未检测到 Coil/ExternalCurrentDensity；若模型已求解，需人工确认激励。",
                )

    # 网格
    built = [
        m for m in facts["meshes"] if int(m["stats"].get("elements") or 0) > 0
    ]
    if not facts["meshes"]:
        add("mesh", "issues", "missing_mesh", "没有网格序列。", "用 comsol_mesh action=build。")
    elif not built:
        add("mesh", "issues", "mesh_not_built", "网格存在但没有单元，可能还没 build。", "运行 comsol_mesh action=build。")
    for m in built:
        minq = m["stats"].get("min_quality")
        meanq = m["stats"].get("mean_quality")
        if minq is not None and minq < 0.1:
            add("mesh", "warnings", "low_min_quality", f"网格 {m['tag']} 最小质量 {minq}，局部可能畸变。")
        if meanq is not None and meanq < 0.3:
            add("mesh", "warnings", "low_mean_quality", f"网格 {m['tag']} 平均质量 {meanq}。")

    # 研究
    if not facts["studies"]:
        add("study", "issues", "missing_study", "没有研究（study）。", "用 comsol_study action=create。")
    else:
        for s in facts["studies"]:
            if not s["steps"]:
                add("study", "issues", "study_without_step", f"研究 {s['tag']} 没有求解步骤。")
        if not facts["solutions"]:
            add("study", "warnings", "not_solved", "研究存在但还没有解。", "运行 comsol_solve。")

    # 结果（可选求值）
    if include_results:
        rule = _PHYSICS_RULES.get(inferred)
        expressions = list(rule["results"]) if rule else []
        values: dict[str, Any] = {}
        if not facts["solutions"]:
            add("results", "issues", "no_solution_for_results", "没有解，无法验证结果表达式。")
        elif not expressions:
            add("results", "warnings", "no_result_expression", "没有该物理场的标准结果表达式。")
        else:
            for expression in expressions:
                try:
                    data = model.evaluate(expression)
                    if not np.size(data):
                        add("results", "warnings", "empty_result", f"{expression} 求值为空。")
                        continue
                    values[expression] = summarize(data)
                    if not values[expression]["finite"]:
                        add("results", "warnings", "non_finite_result", f"{expression} 含 NaN/Inf。")
                except Exception as exc:
                    add("results", "warnings", "result_eval_failed", f"{expression} 求值失败：{exc}")
        sections["results"]["values"] = values

    # 推荐与下一步
    recommendations: list[dict[str, Any]] = []
    if built:
        recommendations.append(
            {"code": "mesh_convergence", "message": "定量结果前做一次网格独立性检查。"}
        )
    if facts["materials"]:
        recommendations.append(
            {"code": "unit_check", "message": "检查材料值是否带单位，尤其是 mm/cm 与 Pa/GPa。"}
        )
    if facts["solutions"] and inferred in _PHYSICS_RULES:
        recommendations.append(
            {
                "code": "result_expressions",
                "message": "评估该物理场的标准结果表达式。",
                "expressions": list(_PHYSICS_RULES[inferred]["results"]),
            }
        )

    next_steps: list[dict[str, str]] = []
    if not facts["components"] or not facts["geometry"] or not any(
        int(g.get("domains") or 0) > 0 for g in facts["geometry"]
    ):
        next_steps.append(
            {"step": "geometry", "tool": "comsol_geometry", "hint": "创建几何并 action=run。"}
        )
    elif not facts["materials"]:
        next_steps.append(
            {"step": "materials", "tool": "comsol_material", "hint": "创建材料并绑定域。"}
        )
    elif not facts["physics"]:
        next_steps.append(
            {"step": "physics", "tool": "comsol_physics", "hint": "添加与目标匹配的物理场。"}
        )
    elif any(item["section"] == "physics" for item in issues):
        next_steps.append(
            {"step": "physics", "tool": "comsol_physics", "hint": "修正物理场接口或类型。"}
        )
    elif any(item["section"] == "boundaries" for item in issues):
        next_steps.append(
            {"step": "boundaries", "tool": "comsol_physics", "hint": "补齐边界/域条件并绑定选择。"}
        )
    elif not built:
        next_steps.append(
            {"step": "mesh", "tool": "comsol_mesh", "hint": "构建网格并检查质量。"}
        )
    elif not facts["studies"]:
        next_steps.append(
            {"step": "study", "tool": "comsol_study", "hint": "创建稳态/瞬态研究。"}
        )
    elif any(item["section"] == "study" for item in issues):
        next_steps.append(
            {"step": "study", "tool": "comsol_study", "hint": "给研究补求解步骤。"}
        )
    elif facts["problems"]:
        next_steps.append(
            {"step": "problems", "tool": "comsol_inspect", "hint": "先处理 COMSOL 报告的问题，再求解。"}
        )
    elif not facts["solutions"]:
        next_steps.append(
            {"step": "solve", "tool": "comsol_solve", "hint": "运行研究；长任务用 background=true。"}
        )
    else:
        next_steps.append(
            {"step": "results", "tool": "comsol_eval", "hint": "用 comsol_eval / comsol_plot 求值或出图；必要时 include_results=true 再体检。"}
        )

    summary = {
        "components": facts["components"],
        "geometry": facts["geometry"],
        "materials": [
            {"tag": m["tag"], "properties": sorted(m["properties"])}
            for m in facts["materials"]
        ],
        "physics": [{"tag": p["tag"], "type": p["type"]} for p in facts["physics"]],
        "meshes": facts["meshes"],
        "studies": facts["studies"],
        "solutions": facts["solutions"],
        "problems": facts["problems"],
    }
    return {
        "model": model.name(),
        "physics_type": inferred,
        "ok": not facts["problems"] and not issues,
        "valid": not facts["problems"] and not issues,
        "problems": facts["problems"],
        "components": facts["components"],
        "solutions": facts["solutions"],
        "checks": [item["message"] for item in issues],
        "issues": issues,
        "warnings": warnings,
        "sections": sections,
        "recommendations": recommendations,
        "next_steps": next_steps,
        "model_summary": summary,
    }


@_tool(
    "comsol_diagnose",
    "求解前体检",
    (
        "对当前模型做求解前体检（只读）：检查几何、材料、物理场边界条件、网格、研究与结果状态，"
        "返回 sections/issues/warnings/recommendations/next_steps。"
        "求解失败，或出图/导出前想确认模型没缺东西时用它；它只诊断不修复，具体修改用 comsol_geometry / "
        "comsol_physics / comsol_material / comsol_mesh / comsol_study，改完可再诊断。"
        "不替代 comsol_inspect（后者给完整结构与数据集清单）；也不求解（用 comsol_solve）。"
        "physics_type 留空自动识别，也可指定 heat_transfer/solid_mechanics/fluid_flow/electrostatics/"
        "electric_currents/darcy_flow/magnetic_fields 或 general（不要求特定类型，按实际物理场检查）；"
        "include_results=true 会试算该物理场的标准结果表达式（需要已有解）。"
        "不修改模型，返回 JSON；出错返回 error/error_code/hint。"
    ),
    read_only=True,
    idempotent=True,
)
def comsol_diagnose(
    physics_type: Annotated[
        str,
        Field(description="物理场类别；留空自动识别。可选 heat_transfer/solid_mechanics/fluid_flow/electrostatics/electric_currents/darcy_flow/magnetic_fields，或 general（不要求特定类型）。"),
    ] = "",
    include_results: Annotated[
        bool, Field(description="true 时试算该物理场的标准结果表达式并报告非有限值；需要模型已求解。")
    ] = False,
) -> str:
    def job():
        model = _need_model()
        return _diagnose_model(model, (physics_type or "").strip().lower(), include_results)

    try:
        return _json(WORKER.call(job, timeout=300, operation="comsol_diagnose"))
    except Exception as exc:
        _set(last_error=str(exc))
        return _json(_error_payload(exc))


MATERIAL_PRESETS: dict[str, dict[str, str]] = {
    "copper": {
        "thermalconductivity": "400[W/(m*K)]",
        "density": "8960[kg/m^3]",
        "heatcapacity": "385[J/(kg*K)]",
        "youngsmodulus": "110e9[Pa]",
        "poissonsratio": "0.35",
        "electricconductivity": "5.998e7[S/m]",
        "relpermittivity": "1",
    },
    "aluminum": {
        "thermalconductivity": "237[W/(m*K)]",
        "density": "2700[kg/m^3]",
        "heatcapacity": "900[J/(kg*K)]",
        "youngsmodulus": "70e9[Pa]",
        "poissonsratio": "0.33",
        "electricconductivity": "3.77e7[S/m]",
        "relpermittivity": "1",
    },
    "steel": {
        "thermalconductivity": "44.5[W/(m*K)]",
        "density": "7850[kg/m^3]",
        "heatcapacity": "475[J/(kg*K)]",
        "youngsmodulus": "200e9[Pa]",
        "poissonsratio": "0.30",
        "electricconductivity": "4.032e6[S/m]",
        "relpermittivity": "1",
    },
    "silicon": {
        "thermalconductivity": "130[W/(m*K)]",
        "density": "2329[kg/m^3]",
        "heatcapacity": "700[J/(kg*K)]",
        "youngsmodulus": "170e9[Pa]",
        "poissonsratio": "0.28",
        "relpermittivity": "11.7",
        "electricconductivity": "1e-12[S/m]",
    },
    "water": {
        "thermalconductivity": "0.6[W/(m*K)]",
        "density": "1000[kg/m^3]",
        "heatcapacity": "4180[J/(kg*K)]",
        "dynamicviscosity": "1e-3[Pa*s]",
        "relpermittivity": "80",
        "electricconductivity": "5.5e-6[S/m]",
    },
    "air": {
        "thermalconductivity": "0.026[W/(m*K)]",
        "density": "1.2[kg/m^3]",
        "heatcapacity": "1005[J/(kg*K)]",
        "dynamicviscosity": "1.8e-5[Pa*s]",
        "relpermittivity": "1",
    },
}

HELP_TOPICS: dict[str, str] = {
    "geometry": (
        "3D: Block(size=[x,y,z], pos=[x,y,z]) / Cylinder(r, h, pos, axis) / "
        "Sphere(r, pos) / Import(filename). 2D: Rectangle(size=[w,h], pos) / "
        "Circle(r, pos). 布尔: Union/Difference/Intersection，用 input=[tag1,tag2]。"
        "创建后调用 action=run 才会生效。"
    ),
    "heat": (
        "接口 HeatTransfer。边界特征：TemperatureBoundary(T0，如 '373.15[K]')、"
        "HeatFluxBoundary(q0，如 '1e4[W/m^2]')、ConvectiveHeatFlux(h, Text)、"
        "ThermalInsulation(无属性)。域特征：HeatSource(Q0)。"
        "材料属性组 def：thermalconductivity、density、heatcapacity。"
    ),
    "solid": (
        "接口 SolidMechanics。边界：Fixed(无属性)、BoundaryLoad(Fx/Fy/Fz 或 perarea)、"
        "Roller。域：LinearElasticMaterial(E, nu, rho)。"
        "材料 def：youngsmodulus、poissonsratio、density。"
    ),
    "flow": (
        "接口 LaminarFlow。边界：InletBoundary(U0 或 Uavf)、OutletBoundary(p0)、Wall。"
        "材料 def：density、dynamicviscosity。"
    ),
    "electrostatics": (
        "接口 Electrostatics。边界：Ground(无属性)、Terminal(V0 或 Q0)。"
        "材料 def：relpermittivity、electricconductivity。"
    ),
    "selection": (
        "Box: box=[xmin,xmax,ymin,ymax,zmin,zmax]；2D 可只给 4 个数。"
        "entity_dim 是 COMSOL 实体维度：2D 域=2、边界=1、点=0；3D 域=3、面=2、边=1、点=0；"
        "留空=自动取几何维度（显式 0 = 点选择；2D 边界传 1、域传 2）。"
        "Ball: center=[x,y,z], radius。Explicit: entities=[编号]（2D 边界传 entity_dim=1，点传 0）。"
        "绑定到物理场：comsol_physics 的 named_selection 参数；绑定到材料：comsol_material 的 named_selection 参数。"
    ),
    "mesh": (
        "全局尺寸：comsol_mesh action=size level=1..9（1 最细、5 正常、9 最粗），"
        "或用 properties={hmax:0.005,hmin:0.0005,hgrad:1.3,hcurve:0.4}（会自动开 custom）。"
        "2D 类型：FreeTri（三角）、FreeQuad（四边形）、Map（结构化，质量通常 1.0）。"
        "3D：FreeTet、Sweep（扫掠，适合拉伸体）、Map。"
        "局部细化：action=add feature_type=Size selection=[边/面编号] entity_dim=1/2，"
        "再 properties={custom:'on',hmax:0.002}，工具会自动排到网格操作之前。"
        "边界层：add BndLayer，再 add BndLayerProp parent=bl1 "
        "properties={blnlayers:5,blstretch:1.2,inittype:'blhmin',blhmin:0.001}。"
        "边分布：Distribution（numelem/elemratio/method=arithmetic|geometric）。"
        "质量看 stats 的 min_quality/mean_quality：>0.3 好，0.1-0.3 一般，<0.01 要查原因。"
        "做网格独立性时逐级加密（level 8/6/5/4），对比目标量变化。"
    ),
    "transmission_line": (
        "1D：comsol_geometry dimension=1，Interval 用 properties={'specify':'coord','coord':['0','d1','d1+d2']} "
        "一次生成两段域；comsol_physics add_interface physics_type=TransmissionLine。"
        "两个 TransmissionLineEquation 分别选 domain 1/2，属性 L/C；集总端口 1 选 point 1，"
        "PortName=1/PortExcitation=on/Zref=Z1；集总端口 2 选 point 3，PortName=2/PortExcitation=off/Zref=ZL。"
        "S21 需要端口扫描：PortSweepSettings.useSweep=true，PortName=1 2 做 Parametric，"
        "扫频解在最后一个 dataset（如 dset4）里才有 tl.S11dB/tl.S21dB；S11/S21-vs-freq 用 Global 图，不是 LineGraph。"
        "Frequency study 用 properties={'plist':'f0'}（不是 freq）。1D 网格必须加 Edge 特征（selection=[1,2], entity_dim=1），"
        "否则单元数为 0。1D 线图用 comsol_plot(expression='abs(V)', dataset='dset2')，x 轴自动用 x。"
        "S11 变量是 tl.S11 / tl.S11dB（裸 S11 未定义）；画 S11-vs-d2 时 Global 图设 xdata='expr'、xdataexpr='d2'。"
        "Smith 图（用 comsol_python）：result().create('pg_smith','SmithGroup')，子特征 ReflectionGraph，expr='tl.S11'，data='dset2'。"
    ),
    "study": (
        "用 comsol_study 建研究：action=create study_type=Stationary/Transient/"
        "Eigenfrequency/Frequency，properties 写 step 属性（瞬态 tlist='range(0,1,10)'，"
        "频域 plist='range(1,1,10)'）。action=add_step 给已有研究加步骤，"
        "action=set 改属性，action=remove 删除。求解统一用 comsol_solve。"
    ),
    "sweep": (
        "参数扫描用 comsol_sweep(action='add', parameters=['V0'], values=['1 2 3'])，单位从参数定义自动推断。"
        "多个参数时 values 长度必须与 parameters 一致；全因子组合会自动展开；action='list' 查看、action='remove' 删除。"
    ),
    "datasets": (
        "求解后用 comsol_datasets（或 comsol_solve 返回的 datasets）看数据集：tag=dsetN、label=研究/解、"
        "has_data=是否保存有求解数据。comsol_eval / comsol_export / comsol_plot 的 dataset 可传 tag 或 label；"
        "参数化/扫频结果在“参数化解”数据集里（含所有参数点），单参数扫描导出时 axis_expression 填参数名"
        "（如 la、freq），轴值是 SI 单位。"
        "打开别人的 .mph 后 has_data=false 表示求解数据已被清除：先 comsol_solve 重算。"
        "求解会保留每个扫描点的数据，解/扫描点很多时内存会涨：导出完用 "
        "comsol_model(action='clear_data', scope='solutions') 释放（保留设置、研究、图组、数据集节点，"
        "重算即可恢复）。COMSOL server 崩溃（常见于内存不足）后需要 Worker 的工具都返回 BACKEND_LOST"
        "（comsol_status、comsol_help 等只读/离线工具仍可用），重启 MCP 服务再 comsol_start；"
        "内存 16GB 以下建议 comsol_start(cores=2~4) 并少留解。"
    ),
}


@_tool(
    "comsol_help",
    "COMSOL 离线速查",
    (
        "离线速查手册，不访问 COMSOL、不需要打开的模型：按 topic 返回建模要点、属性名、单位与常见坑。"
        "第一次用某物理场/网格/传输线/参数扫描，或不确定属性名和单位时先查；topic 不在列表里时返回全部 topic。"
        "它是通用知识，不读当前模型：要查当前模型某节点实际可设置的属性名/当前值/允许值用 comsol_properties，"
        "要看当前模型结构/数据集用 comsol_inspect。"
        "可用 topic：geometry、heat、solid、flow、electrostatics、selection、mesh、transmission_line、study、sweep、datasets"
        "（datasets 讲求解后数据集、清除数据、内存与后端崩溃处理）。"
        "返回 JSON：{topic, cheatsheet} 或 {topics:[...]}。"
    ),
    read_only=True,
    idempotent=True,
)
def comsol_help(
    topic: Annotated[
        str,
        Field(description="速查主题：geometry/heat/solid/flow/electrostatics/selection/mesh/transmission_line/study/sweep/datasets；不在列表则返回全部主题。"),
    ] = "geometry",
) -> str:
    _touch()
    key = topic.lower().strip()
    if key in HELP_TOPICS:
        return _json({"topic": key, "cheatsheet": HELP_TOPICS[key]})
    return _json({"topics": list(HELP_TOPICS)})


@_tool(
    "comsol_properties",
    "节点属性目录",
    (
        "只读查询某个 COMSOL 节点可设置哪些属性：属性名、当前值、允许值（枚举）；写 properties 前用它避免猜属性名。"
        "kind=physics_feature 需 physics+feature；geometry_feature/mesh_feature 需 tag；material 需 tag（group 默认 def）；"
        "study_step 需 tag+feature。"
        "这是实时属性目录，需要已打开模型且不修改模型；它不返回模型整体结构或数据集（用 comsol_inspect），"
        "也不做离线通用速查（用 comsol_help）。"
        "返回 JSON：type/properties/count，每项含 name、value（超 300 字符截断）与 allowed（若有）；节点或属性不存在时返回 error。"
    ),
    read_only=True,
    idempotent=True,
)
def comsol_properties(
    kind: Annotated[
        str,
        Field(
            description="查询对象：physics_feature（默认，需 physics+feature）| geometry_feature（需 tag）| material（需 tag，可选 group）| mesh_feature（需 tag）| study_step（需 tag+feature）。"
        ),
    ] = "physics_feature",
    component: Annotated[str, Field(description="组件 tag；留空=第一个组件。")] = "",
    physics: Annotated[str, Field(description="物理场接口 tag（kind=physics_feature 时必填）。")] = "",
    tag: Annotated[str, Field(description="对象 tag：geometry_feature/material/mesh_feature 用特征/材料/网格特征 tag；study_step 用研究 tag。")] = "",
    feature: Annotated[str, Field(description="特征 tag（kind=physics_feature 或 study_step 时必填）。")] = "",
    group: Annotated[str, Field(description="材料属性组（kind=material 时用），默认 'def'。")] = "def",
) -> str:
    def job():
        return _properties_job(kind, component, physics, tag, feature, group)

    try:
        return _json(WORKER.call(job, timeout=120, operation="comsol_properties"))
    except Exception as exc:
        return _json(_error_payload(exc))


@_tool(
    "comsol_material",
    "材料与物性",
    (
        "管理当前模型的材料：action=list 列出材料和当前物性（含作用域 selection），create 新建材料，update 改属性或作用域，remove 删除。"
        "用它给域定义材料物性并绑定到域（selection 域编号或 named_selection 命名选择；都不给时沿用 COMSOL 默认域选择）；"
        "几何用 comsol_geometry，物理场用 comsol_physics，不确定物性属性名时先查 "
        "comsol_properties(kind='material', tag=...)。"
        "create 可用 preset（copper/aluminum/steel/silicon/water/air）填默认物性，或用 properties 自定义"
        "（thermalconductivity、density、heatcapacity、youngsmodulus、poissonsratio、electricconductivity、"
        "relpermittivity、dynamicviscosity 等，值可带单位如 '400[W/(m*K)]'）；preset 与 properties 同时给时 properties 覆盖 preset。"
        "update 需要 properties、selection 或 named_selection 至少一个；selection 与 named_selection 二选一（命名选择须已存在）。"
        "remove 是破坏性操作，会删除材料及其物性。"
        "返回 JSON（materials/material/selection/properties_set/removed 等）；出错返回 error/error_code/hint。"
    ),
    destructive=True,
)
def comsol_material(
    action: Annotated[str, Field(description="list 列出材料（默认）| create 新建 | update 改属性或作用域 | remove 删除。")] = "list",
    component: Annotated[str, Field(description="组件 tag；留空=第一个组件。")] = "",
    tag: Annotated[str, Field(description="材料 tag；create 省略自动生成，update/remove 必填。")] = "",
    preset: Annotated[
        str, Field(description="create 用的内置物性预设：copper/aluminum/steel/silicon/water/air；也可留空只用 properties。")
    ] = "",
    properties: Annotated[
        dict | None,
        Field(description="物性属性字典，键为 COMSOL 物性名（如 thermalconductivity、density），值可带单位。"),
    ] = None,
    selection: Annotated[
        list[int] | None,
        Field(description="材料作用的域编号列表（如 [1] 或 [1,2]）；与 named_selection 二选一，都不给则沿用 COMSOL 默认域选择。"),
    ] = None,
    named_selection: Annotated[
        str,
        Field(description="命名选择 tag（由 comsol_selection(action='create') 生成）；与 selection 二选一。"),
    ] = "",
) -> str:
    def job():
        model = _need_model()
        j = model.java
        ctag = component or _first_component(j)
        comp = j.modelNode(ctag)
        action_lower = action.lower()

        if action_lower == "list":
            out = []
            for mtag in _tags(comp.material()):
                m = comp.material(mtag)
                props = {}
                for key in _MATERIAL_KEYS:
                    value = _safe(
                        lambda key=key, m=m: _material_value(m.propertyGroup("def"), key)
                    )
                    if value not in (None, "", "0.0"):
                        props[key] = value
                out.append(
                    {
                        "tag": mtag,
                        "label": _label(m),
                        "properties": props,
                        "domains": _safe(lambda m=m: [int(x) for x in m.selection().entities()]),
                    }
                )
            return {
                "component": ctag,
                "materials": out,
                "presets": sorted(MATERIAL_PRESETS),
            }

        def check_scope() -> None:
            if selection is not None and named_selection:
                raise ValueError("selection 与 named_selection 只能传一个（二选一）。")
            if named_selection and named_selection not in _tags(comp.selection()):
                raise ValueError(
                    f"找不到命名选择 {named_selection}，现有：{_tags(comp.selection())}。"
                    "先用 comsol_selection(action='create') 创建，或检查 component。"
                )

        if action_lower == "create":
            values = dict(MATERIAL_PRESETS.get(preset.lower(), {}))
            if preset and not values:
                raise ValueError(f"未知预设 {preset}，可用：{sorted(MATERIAL_PRESETS)}")
            values.update(properties or {})
            if not values:
                raise ValueError("create 需要 preset 或 properties。")
            check_scope()
            mtag = tag or f"mat{len(_tags(comp.material())) + 1}"
            mat = comp.material().create(mtag, "Common")
            changed = _set_props(mat.propertyGroup("def"), values)
            scope = _bind_domains(mat, selection, named_selection)
            return {
                "material": mtag,
                "preset": preset or None,
                "properties_set": changed,
                "selection": scope,
            }

        if action_lower == "update":
            if not tag:
                raise ValueError("update 需要 tag。")
            if properties is None and selection is None and not named_selection:
                raise ValueError("update 需要 properties、selection 或 named_selection 至少一个。")
            check_scope()
            mat = comp.material(tag)
            changed = _set_props(mat.propertyGroup("def"), properties or {})
            scope = _bind_domains(mat, selection, named_selection)
            return {"material": tag, "properties_set": changed, "selection": scope}

        if action_lower in ("remove", "delete"):
            if not tag:
                raise ValueError("remove 需要 tag。")
            comp.material().remove(tag)
            return {"removed": tag}

        raise ValueError(f"未知 action：{action}，可用：list/create/update/remove")

    try:
        return _json(WORKER.call(job, timeout=300))
    except Exception as exc:
        return _json(_error_payload(exc))


def _bind_domains(node, selection: list[int] | None, named_selection: str) -> list[int] | None:
    """把材料等节点绑定到域：优先命名选择，其次域编号列表；都不给则不动。"""
    if named_selection:
        node.selection().named(named_selection)
    elif selection is not None:
        node.selection().set([int(x) for x in selection])
    else:
        return None
    return _safe(lambda: [int(x) for x in node.selection().entities()])


def _node_value(node, key: str) -> Any:
    """读取 COMSOL 节点的属性值；不假设存在 get()。"""
    for method in ("getString", "getDouble", "getInt", "getBoolean", "getStringArray"):
        fn = getattr(node, method, None)
        if fn is None:
            continue
        try:
            value = fn(key)
        except Exception:
            continue
        if value is None:
            continue
        if method == "getStringArray":
            try:
                return [str(x) for x in value]
            except Exception:
                return str(value)
        text = str(value)
        return text if len(text) <= 300 else text[:300] + "..."
    return None


def _properties_job(
    kind: str,
    component: str = "",
    physics: str = "",
    tag: str = "",
    feature: str = "",
    group: str = "def",
) -> dict[str, Any]:
    """节点属性目录（worker 线程内）：返回可设置属性、当前值与允许值；由 comsol_properties 调用。"""
    kind_lower = (kind or "physics_feature").strip().lower()
    model = _need_model()
    j = model.java
    ctag = component or _first_component(j)
    comp = j.modelNode(ctag)
    context: dict[str, Any] = {}

    if kind_lower == "physics_feature":
        if not physics or not feature:
            raise ValueError("physics_feature 需要 physics 和 feature。")
        node = comp.physics(physics).feature(feature)
        context = {"physics": physics, "feature": feature}
    elif kind_lower == "geometry_feature":
        if not tag:
            raise ValueError("geometry_feature 需要 tag。")
        geoms = _tags(comp.geom())
        if not geoms:
            raise RuntimeError("组件没有几何。")
        node = comp.geom(geoms[0]).feature(tag)
        context = {"geometry": geoms[0], "feature": tag}
    elif kind_lower == "material":
        if not tag:
            raise ValueError("material 需要 tag。")
        node = comp.material(tag).propertyGroup(group)
        context = {"material": tag, "group": group}
    elif kind_lower == "mesh_feature":
        if not tag:
            raise ValueError("mesh_feature 需要 tag。")
        meshes = _tags(comp.mesh())
        if not meshes:
            raise RuntimeError("组件没有网格。")
        node = comp.mesh(meshes[0]).feature(tag)
        context = {"mesh": meshes[0], "feature": tag}
    elif kind_lower == "study_step":
        if not tag or not feature:
            raise ValueError("study_step 需要 tag（研究）和 feature（步骤）。")
        node = j.study(tag).feature(feature)
        context = {"study": tag, "feature": feature}
    else:
        raise ValueError(
            "未知 kind：可用 physics_feature/geometry_feature/material/"
            "mesh_feature/study_step"
        )

    names = [str(x) for x in node.properties()]
    properties = []
    for name in names[:200]:
        item: dict[str, Any] = {"name": name}
        value = _node_value(node, name)
        if value is not None:
            item["value"] = value
        try:
            allowed = node.getAllowedPropertyValues(name)
            if allowed is not None:
                values = [str(x) for x in allowed][:30]
                if values:
                    item["allowed"] = values
        except Exception:
            pass
        properties.append(item)

    return {
        "kind": kind_lower,
        "component": ctag,
        "type": _safe(lambda: str(node.getType())),
        "properties": properties,
        "count": len(properties),
        **context,
    }


def _parameter_unit(j, name: str) -> str:
    """从参数定义里取单位，例如 '373.15[K]' -> 'K'。"""
    try:
        value = str(j.param().get(name))
    except Exception:
        return ""
    match = re.search(r"\[([^\]]+)\]", value)
    return match.group(1) if match else ""


def _sweep_job(
    action: str,
    study: str = "",
    parameters: list[str] | None = None,
    values: list[str] | None = None,
) -> dict[str, Any]:
    """参数扫描（添加/列出/删除 Parametric 特征）；由 comsol_sweep 调用（在 worker 线程内）。"""
    model = _need_model()
    j = model.java
    action_lower = action.lower()

    if action_lower == "list":
        out = []
        for stag in _tags(j.study()):
            s = j.study(stag)
            feats = []
            for ft in _tags(s.feature()):
                f = s.feature(ft)
                item: dict[str, Any] = {
                    "tag": ft,
                    "type": _safe(lambda f=f: str(f.getType())),
                }
                if item["type"] == "Parametric":
                    item["parameters"] = [
                        str(x) for x in _safe(lambda f=f: f.getStringArray("pname")) or []
                    ]
                    item["values"] = [
                        str(x)
                        for x in _safe(lambda f=f: f.getStringArray("plistarr")) or []
                    ]
                feats.append(item)
            out.append({"study": stag, "features": feats})
        return {"studies": out}

    studies = _tags(j.study())
    study_tag = study or (studies[0] if studies else "")
    if not study_tag:
        raise RuntimeError("没有研究（study），先创建研究和求解特征。")
    s = j.study(study_tag)

    if action_lower == "add":
        if not parameters or not values:
            raise ValueError("add 需要 parameters 和 values。")
        if len(parameters) != len(values):
            raise ValueError("parameters 和 values 长度必须一致。")
        if "param" in _tags(s.feature()):
            p = s.feature("param")
        else:
            p = s.create("param", "Parametric")
        p.set("pname", [str(x) for x in parameters])
        p.set("plistarr", [str(x) for x in values])
        p.set("punit", [_parameter_unit(j, str(x)) for x in parameters])
        moved = False
        try:
            s.feature().move("param", 0)
            moved = True
        except Exception:
            pass
        return {
            "study": study_tag,
            "parameters": list(parameters),
            "values": list(values),
            "moved_first": moved,
        }

    if action_lower in ("remove", "delete"):
        if "param" in _tags(s.feature()):
            s.feature().remove("param")
            return {"study": study_tag, "removed": "param"}
        return {"study": study_tag, "removed": None}

    raise ValueError(f"未知 action：{action}，可用：list/add/remove")


@_tool(
    "comsol_open",
    "打开或新建模型",
    (
        "打开 .mph 模型（给 path）或新建空模型（new=true，name 为新模型名）；打开后该模型成为当前操作对象。"
        "开始处理某个模型文件或新建模型时用它；已有模型之间切换用 comsol_model(action='use')，保存用 comsol_save，"
        "查看结构用 comsol_inspect，列模型用 comsol_model(action='list')。"
        "path 支持相对项目目录的路径与中文；同一个文件已经加载过会直接复用；大模型（数十 MB）加载可能需要数十秒；"
        "未连接后端时会在默认端口自动调用 comsol_start。"
        "返回 JSON：name、tag、file、components、reused（复用已加载模型时为 true）；文件不存在或未给 path 时返回 error/error_code/hint。"
    ),
)
def comsol_open(
    path: Annotated[
        str, Field(description="要打开的 .mph 路径（new=false 时必填；相对项目目录或绝对路径，支持中文）；new=true 时忽略。")
    ] = "",
    new: Annotated[bool, Field(description="true=新建空模型（名字见 name，默认 'Model'）；false（默认）=打开 path。")] = False,
    name: Annotated[str, Field(description="new=true 时新模型的名字（默认 'Model'）；open 时忽略。")] = "",
) -> str:
    if not new and not path:
        return _json(_error_payload(ValueError("open 需要 path，或 new=true 新建模型。")))
    return _model_open(path, new, name)


@_tool(
    "comsol_save",
    "保存模型",
    (
        "把当前模型保存到磁盘：省略 path 存回原文件，给 path 另存为；可自动备份与版本化。"
        "建模/求解成果落盘或另存快照时用它；打开/新建用 comsol_open，卸载模型用 comsol_model(action='remove')，"
        "释放内存用 comsol_model(action='clear_data')。"
        "version=true 在文件名后加时间戳（如 model_20261207-140000.mph；同秒重名追加 -2、-3）；backup=true 且目标已存在时"
        "先把旧文件复制为 .bak-时间戳（不移动原文件），备份失败则取消保存；保存后模型的当前文件路径指向该文件。"
        "返回 JSON：ok、saved、backup、backup_created、versioned、size_bytes、integrity_check=size_only（只校验存在且非空，"
        "未重新打开验证）；失败返回 ok=false 与 error_code：SAVE_LOCKED（文件可能被 Desktop 打开）、SAVE_PERMISSION_DENIED、"
        "SAVE_NO_SPACE、BACKUP_FAILED、SAVE_VERIFY_FAILED、SAVE_FAILED，不删除原文件。"
    ),
    destructive=True,
)
def comsol_save(
    path: Annotated[
        str,
        Field(description="目标 .mph 路径（相对项目目录或绝对路径）；留空=存回模型当前文件；version=true 且留空时写到 out/。"),
    ] = "",
    backup: Annotated[
        bool, Field(description="目标文件已存在时，保存前先复制为 .bak-时间戳 备份；备份失败则取消保存（默认 true）。")
    ] = True,
    version: Annotated[bool, Field(description="true=在文件名后加 _<时间戳> 保留迭代历史（默认 false）。")] = False,
) -> str:
    return _model_save(path, backup, version)


@_tool(
    "comsol_model",
    "模型列表与管理",
    (
        "管理后端已加载的模型：action=list 列出所有模型（name/tag/file），use 切换当前模型，rename 改显示名，"
        "remove 从内存卸载（不删文件），clear_data 清除计算数据而保留设置。"
        "一个后端加载了多个模型需要切换/改名/卸载，或要释放内存时用它；打开/新建用 comsol_open，保存用 comsol_save，"
        "查看模型结构/数据集用 comsol_inspect，结束连接用 comsol_stop。"
        "use 的 name 传模型名或 tag；rename/remove/clear_data 的 name 省略时作用于当前模型；remove 只卸载内存中的模型"
        "（未保存改动会丢失），移除当前模型后自动切到剩余第一个；clear_data 的 scope 可选 solutions（求解数据，默认）、"
        "plots（绘图数据）、mesh（网格）、all（全部，solutions+plots+mesh）；清除后求值返回 NO_SOLUTION_DATA，重新 comsol_solve 可恢复，不删除研究/图组/数据集节点。"
        "返回 JSON（models/current/renamed/removed/solutions_cleared/datasets 等）；出错返回 error/error_code/hint。"
    ),
    destructive=True,
)
def comsol_model(
    action: Annotated[
        str, Field(description="list（默认）| use 切换当前模型 | rename 改显示名 | remove 从内存卸载 | clear_data 清计算数据。")
    ] = "list",
    name: Annotated[
        str, Field(description="模型名或 tag：use 必填；rename/remove/clear_data 省略=当前模型。")
    ] = "",
    new_name: Annotated[str, Field(description="rename 的新显示名（rename 必填）。")] = "",
    scope: Annotated[
        str, Field(description="clear_data 的范围：solutions 求解数据（默认）| plots 绘图数据 | mesh 网格 | all 全部（solutions+plots+mesh）。")
    ] = "solutions",
) -> str:
    key = (action or "list").strip().lower()
    if key == "use":
        if not name:
            return _json(_error_payload(ValueError("use 需要 name（模型名或 tag）。")))
        return _model_use(name)

    def job():
        global MODEL
        client = _need_client()
        action_lower = key

        if action_lower == "list":
            return {
                "models": [
                    {
                        "name": m.name(),
                        "tag": str(m.java.tag()),
                        "file": str(m.file()) if _has_file(m) else None,
                    }
                    for m in client.models()
                ]
            }

        if action_lower not in ("clear_data", "clear", "remove", "rename"):
            raise ValueError(
                f"未知 action：{action}，可用：list/use/rename/remove/clear_data"
            )

        target = MODEL
        if name:
            target = None
            for m in client.models():
                if name in (m.name(), str(m.java.tag())):
                    target = m
                    break
        if target is None:
            if name:
                raise ValueError(f"找不到模型 {name}。")
            raise ValueError("没有当前模型：请先 comsol_open，或用 name 指定模型。")

        if action_lower in ("clear_data", "clear"):
            return _clear_model_data(target, scope)

        if action_lower == "remove":
            target_tag = str(target.java.tag())
            current_tag = None
            if MODEL is not None:
                try:
                    current_tag = str(MODEL.java.tag())
                except Exception:
                    current_tag = None
            was_current = current_tag == target_tag
            removed_name = target.name()
            client.remove(target)
            if was_current:
                MODEL = None
            _refresh_state()
            if was_current:
                remaining = client.models()
                if remaining:
                    MODEL = remaining[0]
                    _refresh_state()
            return {"removed": removed_name, "current": None if MODEL is None else MODEL.name()}

        if not new_name:
            raise ValueError("rename 需要 new_name。")
        renamed = target.name()
        target.rename(new_name)
        _refresh_state()
        return {"renamed": new_name, "previous": renamed}

    try:
        return _json(WORKER.call(job, timeout=120))
    except Exception as exc:
        return _json(_error_payload(exc))


def _clear_model_data(target, scope: str = "solutions") -> dict[str, Any]:
    """清除计算数据、保留模型设置。必须在 worker 线程里调用。"""
    scope_lower = (scope or "solutions").lower()
    if scope_lower not in ("solutions", "plots", "mesh", "all"):
        raise ValueError(f"未知 scope：{scope}，可用：solutions/plots/mesh/all")
    j = target.java
    info: dict[str, Any] = {"action": "clear_data", "model": target.name(), "scope": scope_lower}
    errors: list[str] = []
    if scope_lower in ("solutions", "all"):
        tags = _tags(j.sol())
        cleared = 0
        for tag in tags:
            try:
                j.sol(tag).clearSolutionData()
                cleared += 1
            except Exception as exc:
                errors.append(f"sol {tag}: {exc}")
        info["solutions_cleared"] = cleared
    if scope_lower in ("plots", "all"):
        try:
            j.result().clearStoredPlotData()
            info["plots_cleared"] = True
        except Exception as exc:
            info["plots_cleared"] = False
            errors.append(f"plots: {exc}")
    if scope_lower in ("mesh", "all"):
        cleared = 0
        for ctag in _tags(j.modelNode()):
            comp = j.modelNode(ctag)
            for mtag in _tags(comp.mesh()):
                try:
                    comp.mesh(mtag).clearMesh()
                    cleared += 1
                except Exception as exc:
                    errors.append(f"mesh {ctag}/{mtag}: {exc}")
        info["meshes_cleared"] = cleared
    if errors:
        info["errors"] = errors[:5]
    try:
        info["datasets"] = _dataset_summary(j)
    except Exception:
        info["datasets"] = []
    info["hint"] = "计算数据已清除，模型设置保留；继续求值前需重新 comsol_solve。"
    return info


# --------------------------------------------------------------------------
# 参数
# --------------------------------------------------------------------------


@_tool(
    "comsol_params",
    "全局参数",
    (
        "读取或设置当前模型的全局参数：values 为 {名称: 值} 时设置这些参数并返回全部参数；values 为空时只读。"
        "定义尺寸/频率等符号量或求解前改参数时用它；几何、物理场、材料本体用各自工具，参数化扫描用 "
        "comsol_sweep。"
        "值可以是带单位的 COMSOL 表达式（如 '200[A]'、'1.5[mm]'、'sqrt(2)*50[ohm]'），设置后引用这些参数的"
        "物理场/材料会按新值更新，几何和网格需再 comsol_geometry(action='run') / comsol_mesh(action='build') 才重建；"
        "evaluate=true 时把每个参数换算成 SI 数值返回。"
        "返回 JSON：{parameters, changed}；设置失败返回 error/error_code/hint。"
    ),
)
def comsol_params(
    values: Annotated[
        dict[str, str] | None,
        Field(description="要设置的参数 {名称: 值}，如 {'f0':'1[GHz]','d1':'12[mm]'}；None 或 {} 只读取。"),
    ] = None,
    evaluate: Annotated[
        bool, Field(description="true 时返回参数求值后的 SI 数值（不能求值的保持原字符串）。")
    ] = False,
) -> str:
    def job():
        model = _need_model()
        j = model.java
        if values:
            for k, v in values.items():
                j.param().set(str(k), _to_java_value(v))
        out = {}
        for name in j.param().varnames():
            key = str(name)
            try:
                out[key] = str(j.param().get(key))
            except Exception:
                out[key] = None
        if evaluate:
            evaluated = {}
            for key in list(out):
                try:
                    evaluated[key] = float(j.param().evaluate(key))
                except Exception:
                    evaluated[key] = out[key]
            out = evaluated
        return {"parameters": out, "changed": list(values or {})}

    try:
        return _json(WORKER.call(job, timeout=120))
    except Exception as exc:
        return _json(_error_payload(exc))


def _to_java_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return str(value)


# --------------------------------------------------------------------------
# 网格 / 求解
# --------------------------------------------------------------------------


_MESH_OP_TYPES = {
    "FreeTri",
    "FreeQuad",
    "FreeTet",
    "FreeHex",
    "Map",
    "Sweep",
    "Edge",
    "BndLayer",
}


def _mesh_stats(m) -> dict[str, Any]:
    def as_int(fn):
        value = _safe(fn)
        try:
            return int(value)
        except Exception:
            return None

    def as_float(fn):
        value = _safe(fn)
        try:
            return round(float(value), 4)
        except Exception:
            return None

    return {
        "elements": as_int(m.getNumElem),
        "vertices": as_int(m.getNumVertex),
        "min_quality": as_float(m.getMinQuality),
        "mean_quality": as_float(m.getMeanQuality),
        "max_growth": as_float(m.getMaxGrowthRate),
    }


def _mesh_feature_list(m) -> list[dict[str, Any]]:
    out = []
    for t in _tags(m.feature()):
        f = m.feature(t)
        selection = None
        try:
            selection = [int(x) for x in f.selection().entities()]
        except Exception:
            pass
        out.append(
            {
                "tag": t,
                "type": _safe(lambda f=f: str(f.getType())),
                "selection": selection,
            }
        )
    return out


@_tool(
    "comsol_mesh",
    "网格",
    (
        "管理当前模型的网格序列：action=list 看特征树与统计，build（默认）生成网格，size 设全局尺寸，add 添加网格特征，"
        "update 改属性/选择，remove 删除，stats 只看统计与质量。"
        "求解前用它建网格；几何/物理场/研究分别用 comsol_geometry/comsol_physics/comsol_study，"
        "模型缺什么可先跑 comsol_diagnose。"
        "size 用 level 1–9（1 最细、5 正常、9 最粗）或 properties 自定义 hmax/hmin/hgrad/hcurve（新建模型首次 size 会自动建默认 Size 特征）；add 的 feature_type 可用 "
        "FreeTri/FreeQuad/FreeTet/Map/Sweep/Edge/BndLayer/BndLayerProp/Size/Distribution/Refine/Import/CornerRefinement 等（也接受 COMSOL 其他网格特征类型）。局部细化：add feature_type=Size + "
        "selection + entity_dim；边界层：先 add BndLayer，再 add BndLayerProp 且 parent=BndLayer 的 tag；Sweep 源面传 "
        "selection_name='sourceface'、entity_dim=2（3D），层数用 parent=swe 的 Distribution 设 numelem；Size/Distribution 自动排到网格操作之前。"
        "没有网格时 build/size/add 会自动创建 mesh1（list/stats 只读且不创建）；remove 是破坏性操作；"
        "build 会重新剖分并覆盖现有网格，且可带 level/size 更新全局尺寸等级后再剖分，响应包含 features 与 stats。"
        "返回 JSON（features/stats：elements、vertices、min_quality、mean_quality 等）；出错返回 error/error_code/hint。"
    ),
    destructive=True,
)
def comsol_mesh(
    action: Annotated[
        str, Field(description="list 查看特征树 | build 生成网格（默认）| size 全局尺寸 | add/update/remove 特征 | stats 统计与质量。")
    ] = "build",
    component: Annotated[str, Field(description="组件 tag；留空=第一个组件。")] = "",
    mesh: Annotated[str, Field(description="网格 tag；留空=第一个网格（build/size/add 在不存在时自动创建 mesh1）。")] = "",
    size: Annotated[int, Field(description="全局尺寸等级 1–9（1 最细、5 正常、9 最粗），与 level 同义；0=未指定。")] = 0,
    level: Annotated[int, Field(description="全局尺寸等级 1–9；与 size 同时给时优先用 level。")] = 0,
    tag: Annotated[str, Field(description="网格特征 tag：add 省略时自动生成；update/remove 必填。")] = "",
    feature_type: Annotated[
        str,
        Field(
            description="add 的网格特征类型，如 FreeTri/FreeQuad/FreeTet/Map/Sweep/Edge/BndLayer/BndLayerProp/Size/Distribution/Refine/Import/CornerRefinement（也接受 COMSOL 其他类型）。"
        ),
    ] = "",
    properties: Annotated[
        dict | None,
        Field(description="特征属性字典，如 {'hmax':0.002,'hmin':0.0002,'hgrad':1.3} 或 {'numelem':10}。"),
    ] = None,
    selection: Annotated[list[int] | None, Field(description="特征作用的实体编号列表（配合 entity_dim）。")] = None,
    entity_dim: Annotated[int, Field(description="selection 的实体维度：3=域、2=面、1=边、0=自动。")] = 0,
    parent: Annotated[str, Field(description="子特征的父特征 tag（如 BndLayerProp 的 parent=bl1、Distribution 的 parent=swe1）。")] = "",
    selection_name: Annotated[str, Field(description="选择名；Sweep 源面用 'sourceface'。")] = "",
) -> str:
    def job():
        model = _need_model()
        j = model.java
        ctag = component or _first_component(j)
        comp = j.modelNode(ctag)
        action_lower = action.lower()
        if action_lower not in (
            "list", "stats", "size", "add", "update", "delete", "remove", "build",
        ):
            raise ValueError(
                f"未知 action：{action}，可用：list/build/size/add/update/remove/stats"
            )
        level_value = int(level or size or 0)
        if level_value and not 1 <= level_value <= 9:
            raise ValueError(f"level/size 必须在 1–9 之间（或 0 表示不指定），收到 {level_value}。")
        geom_tag = _tags(comp.geom())[0] if _tags(comp.geom()) else "geom1"

        existing = _tags(comp.mesh())
        if not existing:
            if action_lower in ("list", "stats"):
                if mesh:
                    raise ValueError(
                        f"找不到网格 {mesh}：组件还没有网格；先 comsol_mesh(action='build')。"
                    )
                empty = {
                    "elements": 0,
                    "vertices": 0,
                    "min_quality": None,
                    "mean_quality": None,
                    "max_growth": None,
                }
                if action_lower == "stats":
                    return {"component": ctag, "mesh": None, "stats": empty}
                return {
                    "component": ctag,
                    "mesh": None,
                    "features": [],
                    "stats": empty,
                    "hint": "组件还没有网格；comsol_mesh(action='build') 会创建 mesh1。",
                }
            if action_lower in ("update", "remove", "delete"):
                raise ValueError("组件还没有网格；先 comsol_mesh(action='build') 创建。")
            comp.mesh().create("mesh1")
            existing = _tags(comp.mesh())
        if mesh and mesh not in existing:
            raise ValueError(f"找不到网格 {mesh}，现有：{existing}。")
        mtag = mesh or existing[0]
        m = comp.mesh(mtag)

        def ensure_default_mesh_op() -> None:
            """build 时若网格序列里还没有网格操作节点，按几何维度补建默认 FreeTri/FreeTet。"""
            present = {
                str(_safe(lambda t=t: m.feature(t).getType()))
                for t in _tags(m.feature())
            }
            if present & _MESH_OP_TYPES:
                return
            gdim = _geometry_dim(j, ctag, geom_tag) if _tags(comp.geom()) else 3
            if gdim == 2:
                m.create("ftri1", "FreeTri")
            elif gdim == 3:
                m.create("ftet1", "FreeTet")

        if action_lower == "list":
            return {
                "component": ctag,
                "mesh": mtag,
                "features": _mesh_feature_list(m),
                "stats": _mesh_stats(m),
            }

        if action_lower == "stats":
            return {"component": ctag, "mesh": mtag, "stats": _mesh_stats(m)}

        if action_lower == "size":
            if "size" not in _tags(m.feature()):
                raise RuntimeError("找不到默认尺寸特征 size，先 comsol_mesh(action='build') 建立网格序列。")
            # 这里只改尺寸，不创建网格操作节点（避免抢先用 FreeTri/FreeTet）；build 时再按需补默认操作
            feat = m.feature("size")
            if level_value:
                feat.set("hauto", _jint(level_value))
            if properties:
                if any(k in properties for k in ("hmax", "hmin", "hgrad", "hcurve", "hnarrow")):
                    feat.set("custom", "on")
                _set_props(feat, properties)
            return {
                "mesh": mtag,
                "level": level_value or None,
                "properties_set": list(properties or {}),
                "hint": "改完用 action=build 重新生成。",
            }

        if action_lower == "add":
            if not feature_type:
                raise ValueError(
                    "add 需要 feature_type，例如 FreeTri/FreeQuad/Map/Sweep/BndLayer/Size/Distribution。"
                )
            ftype = feature_type
            new_tag = tag or f"{ftype.lower()[:6]}_{len(_tags(m.feature())) + 1}"
            if parent:
                feat = m.feature(parent).create(new_tag, ftype)
            else:
                feat = m.create(new_tag, ftype)

            if selection:
                dim = int(entity_dim) if entity_dim else 0
                if not dim:
                    gdim = _geometry_dim(j, ctag, geom_tag) if _tags(comp.geom()) else 3
                    dim = gdim
                sel = feat.selection(selection_name) if selection_name else feat.selection()
                sel.geom(geom_tag, _jint(dim))
                sel.set([int(x) for x in selection])

            _set_props(feat, properties)

            moved = False
            if not parent and ftype in ("Size", "Distribution", "CornerRefinement"):
                try:
                    idx = len(_tags(m.feature()))
                    for i, t in enumerate(_tags(m.feature())):
                        if str(m.feature(t).getType()) in _MESH_OP_TYPES:
                            idx = i
                            break
                    m.feature().move(new_tag, idx)
                    moved = True
                except Exception:
                    pass

            return {
                "mesh": mtag,
                "feature": new_tag,
                "type": ftype,
                "moved_before_grid": moved,
                "features": _mesh_feature_list(m),
            }

        if action_lower == "update":
            if not tag:
                raise ValueError("update 需要 tag。")
            if properties is None and selection is None:
                raise ValueError("update 需要 properties 或 selection 至少一个。")
            feat = m.feature(parent).feature(tag) if parent else m.feature(tag)
            if selection is not None:
                dim = int(entity_dim) if entity_dim else 0
                if not dim:
                    gdim = _geometry_dim(j, ctag, geom_tag) if _tags(comp.geom()) else 3
                    dim = gdim
                sel = feat.selection(selection_name) if selection_name else feat.selection()
                sel.geom(geom_tag, _jint(dim))
                sel.set([int(x) for x in selection])
            _set_props(feat, properties)
            return {
                "mesh": mtag,
                "feature": tag,
                "properties_set": list(properties or {}),
                "selection": _safe(lambda: [int(x) for x in feat.selection().entities()]),
            }

        if action_lower in ("remove", "delete"):
            if not tag:
                raise ValueError("remove 需要 tag。")
            if parent:
                m.feature(parent).feature().remove(tag)
            else:
                m.feature().remove(tag)
            return {"mesh": mtag, "removed": tag, "features": _mesh_feature_list(m)}

        if action_lower == "build":
            if level_value:
                if "size" in _tags(m.feature()):
                    m.feature("size").set("hauto", _jint(level_value))
                else:
                    m.autoMeshSize(level_value)
            ensure_default_mesh_op()
            t0 = time.time()
            m.run()
            return {
                "component": ctag,
                "mesh": mtag,
                "level": level_value or None,
                "features": _mesh_feature_list(m),
                "stats": _mesh_stats(m),
                "elapsed_s": round(time.time() - t0, 2),
            }

        raise ValueError(
            f"未知 action：{action}，可用：list/build/size/add/update/remove/stats"
        )

    try:
        return _json(WORKER.call(job, timeout=1800))
    except Exception as exc:
        _set(last_error=str(exc))
        return _json(_error_payload(exc))


def _finish_job(job_id: str, ok: bool, result: Any = None, error: str | None = None) -> None:
    with STATE_LOCK:
        if STATE.get("job") != job_id:
            return
        STATE.update(
            busy=False,
            job=None,
            job_status="completed" if ok else "failed",
            last_solve={
                "job_id": job_id,
                "ok": ok,
                "result": result,
                "error": error,
                "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
            },
            last_error=None if ok else error,
        )


# --------------------------------------------------------------------------
# 研究（study）
# --------------------------------------------------------------------------

_STUDY_STEP_TYPES = {
    "stationary": "Stationary",
    "stat": "Stationary",
    "transient": "Transient",
    "timedependent": "Transient",
    "time": "Transient",
    "eigenfrequency": "Eigenfrequency",
    "eig": "Eigenfrequency",
    "frequency": "Frequency",
    "freq": "Frequency",
}

_STUDY_STEP_TAGS = {
    "Stationary": "stat",
    "Transient": "time",
    "Eigenfrequency": "eig",
    "Frequency": "freq",
}


def _resolve_step_type(study_type: str) -> str:
    key = (study_type or "Stationary").strip()
    return _STUDY_STEP_TYPES.get(key.lower(), key)


def _study_step(tag: str) -> str:
    return _STUDY_STEP_TAGS.get(tag, tag.lower()[:4])


def _study_info(j, tag: str) -> dict[str, Any]:
    st = j.study(tag)
    steps = []
    for ft in _tags(st.feature()):
        feat = st.feature(ft)
        props = {}
        for key in ("tlist", "plist", "freq", "pulse"):
            value = _safe(lambda key=key, feat=feat: str(feat.getString(key)))
            if value:
                props[key] = value
        steps.append(
            {
                "tag": ft,
                "type": _safe(lambda ft=ft, feat=feat: str(feat.getType())),
                "properties": props,
            }
        )
    return {"tag": tag, "label": _label(st), "steps": steps}


@_tool(
    "comsol_study",
    "研究设置",
    (
        "管理当前模型的研究（study）：action=list 列出研究与求解步骤，create 新建研究"
        "（study_type=Stationary/Transient/Eigenfrequency/Frequency），add_step 加求解步骤，set 改 study/step 属性，"
        "remove 删除研究。"
        "用它定义求解类型与步骤属性，创建后用 comsol_solve 求解；参数扫描用 comsol_sweep，网格用 comsol_mesh，"
        "几何/物理场用各自工具。步骤可设属性先用 comsol_properties(kind='study_step', tag=<study>, feature=<step>) 查。"
        "create 的 properties 写步骤属性（瞬态 {'tlist':'range(0,1,10)'}，频域 {'plist':'range(0.9,0.002,1.1)'}），"
        "step 可指定步骤 tag（默认 stat/time/eig/freq）；set 不带 step 改研究本身（需要 properties）；remove 是破坏性操作。"
        "返回 JSON（studies/created/step/properties_set 等）；出错返回 error/error_code/hint。"
    ),
    destructive=True,
)
def comsol_study(
    action: Annotated[str, Field(description="list（默认）| create 新建研究 | add_step 加步骤 | set 改属性 | remove 删除研究。")] = "list",
    study: Annotated[str, Field(description="研究 tag；create 省略时自动生成 std<N>，其余 action 留空=默认研究。")] = "",
    study_type: Annotated[
        str, Field(description="create/add_step 的步骤类型：Stationary（默认）/Transient/Eigenfrequency/Frequency。")
    ] = "Stationary",
    step: Annotated[str, Field(description="步骤 tag；create/add_step 省略自动取 stat/time/eig/freq，set 时留空改研究本身。")] = "",
    properties: Annotated[
        dict | None,
        Field(description="步骤/研究属性字典，如 {'tlist':'range(0,1,10)'}、{'plist':'range(0.9,0.002,1.1)'}。"),
    ] = None,
) -> str:
    def job():
        model = _need_model()
        j = model.java
        action_lower = action.lower()

        if action_lower == "list":
            studies = []
            for tag in _tags(j.study()):
                try:
                    studies.append(_study_info(j, tag))
                except Exception as exc:
                    studies.append({"tag": tag, "error": str(exc)})
            return {"studies": studies}

        if action_lower == "create":
            tag = study or f"std{len(_tags(j.study())) + 1}"
            if tag in _tags(j.study()):
                raise ValueError(f"研究 {tag} 已存在。")
            step_type = _resolve_step_type(study_type)
            step_tag = step or _study_step(step_type)
            st = j.study().create(tag)
            try:
                st.label(tag)
                feat = st.create(step_tag, step_type)
                _set_props(feat, properties)
            except Exception:
                try:
                    j.study().remove(tag)
                except Exception:
                    pass
                raise
            return {
                "created": tag,
                "step": step_tag,
                "step_type": step_type,
                "properties_set": list(properties or {}),
                "study": _study_info(j, tag),
            }

        def resolve_study() -> str:
            if study:
                return study
            studies = _tags(j.study())
            if not studies:
                raise ValueError("还没有研究，先 comsol_study(action='create')。")
            return studies[0]

        if action_lower == "add_step":
            target_study = resolve_study()
            step_type = _resolve_step_type(study_type)
            step_tag = step or _study_step(step_type)
            if step_tag in _tags(j.study(target_study).feature()):
                raise ValueError(f"研究 {target_study} 已有步骤 {step_tag}。")
            feat = j.study(target_study).create(step_tag, step_type)
            try:
                _set_props(feat, properties)
            except Exception:
                try:
                    j.study(target_study).feature().remove(step_tag)
                except Exception:
                    pass
                raise
            return {
                "study": target_study,
                "study_label": _label(j.study(target_study)),
                "step": step_tag,
                "step_type": step_type,
            }

        if action_lower in ("set", "update"):
            target_study = resolve_study()
            if not properties:
                raise ValueError("set 需要 properties（要修改的研究/步骤属性字典）。")
            node = j.study(target_study).feature(step) if step else j.study(target_study)
            _set_props(node, properties)
            return {
                "study": target_study,
                "study_label": _label(j.study(target_study)),
                "step": step or None,
                "properties_set": list(properties or {}),
                "study_info": _study_info(j, target_study),
            }

        if action_lower in ("remove", "delete"):
            target_study = resolve_study()
            label = _label(j.study(target_study))
            j.study().remove(target_study)
            return {"removed": target_study, "study_label": label}

        raise ValueError(
            f"未知 action：{action}，可用：list/create/add_step/set/remove"
        )

    try:
        return _json(WORKER.call(job, timeout=300, operation="comsol_study"))
    except Exception as exc:
        _set(last_error=str(exc))
        return _json(_error_payload(exc))


@_tool(
    "comsol_sweep",
    "参数扫描",
    (
        "给研究加/查/删 Parametric 参数扫描：action=list 查看各研究的扫描配置，add 添加或更新扫描特征 param"
        "（parameters 为参数名列表，values 为对应的取值串列表），remove 删除扫描。"
        "需要让研究按某些参数的多组取值逐点求解时用它；研究与步骤本身用 comsol_study，求解用 comsol_solve（会展开全因子组合）；"
        "参数名须已在 comsol_params 定义。"
        "values 每项是空格分隔的取值串（也可用 range(...) 表达式），长度与 parameters 一致，单位从参数定义自动推断；"
        "add 会把扫描特征移到求解步骤最前，重复 add 覆盖已有扫描；remove 在没有扫描时返回 removed=null；"
        "还没有研究时先用 comsol_study(action='create')。"
        "返回 JSON（studies 配置，或 study/parameters/values/moved_first、removed）；出错返回 error/error_code/hint。"
    ),
    destructive=True,
)
def comsol_sweep(
    action: Annotated[str, Field(description="list（默认）查看扫描配置 | add 添加/更新参数扫描 | remove 删除扫描。")] = "list",
    study: Annotated[str, Field(description="研究 tag；add/remove 留空=第一个研究；list 不需要。")] = "",
    parameters: Annotated[
        list[str] | None, Field(description="add 的参数名列表（须已在 comsol_params 定义），如 ['la','lb']。")
    ] = None,
    values: Annotated[
        list[str] | None,
        Field(description="add 的取值串列表，与 parameters 一一对应、长度一致，空格分隔，如 ['48.911 48.912','10.985 10.986']。"),
    ] = None,
) -> str:
    def job():
        return _sweep_job(action, study, parameters, values)

    try:
        return _json(WORKER.call(job, timeout=300, operation="comsol_sweep"))
    except Exception as exc:
        return _json(_error_payload(exc))


@_tool(
    "comsol_solve",
    "求解研究",
    (
        "运行一个研究（求解）并报告结果所在的数据集：study 为空时用第一个研究。"
        "网格与物理场就绪后用它求解（可先 comsol_diagnose 预检）；求解后用 comsol_eval / comsol_export / comsol_plot "
        "取结果，dataset 用返回的 datasets 里的 tag，或先 comsol_datasets 查。"
        "默认前台阻塞到完成，返回 study/elapsed_s/solutions_count/datasets（tag、label、solution、has_data）与 hint；"
        "background=true 立即返回 job_id 转后台，之后用 comsol_status 轮询 job_status 与 last_solve；"
        "后台求解期间只有 comsol_status 与离线的 comsol_help 可用，其他需要 COMSOL 的工具快速返回 MODEL_BUSY。"
        "求解会为每个扫描点保存解数据（内存随之增长，内存不足会使 COMSOL server 崩溃并返回 BACKEND_LOST；"
        "导出后可用 comsol_model(action='clear_data') 释放，之后可重算恢复）；失败返回 error/error_code/hint，后台失败见 last_solve.error。"
    ),
)
def comsol_solve(
    study: Annotated[str, Field(description="研究 tag（如 'std1'）；留空=第一个研究。")] = "",
    background: Annotated[
        bool, Field(description="true=后台求解并立即返回 job_id；false（默认）=前台等待完成并返回结果统计。")
    ] = False,
) -> str:
    def prepare():
        model = _need_model()
        j = model.java
        tags = _tags(j.study())
        if not tags:
            raise RuntimeError("模型里没有研究（study），请先用 comsol_study 创建。")
        tag = study or tags[0]
        if tag not in tags:
            raise ValueError(f"没有研究 {tag}，现有：{tags}")
        return model, tag

    job_id = f"solve-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:12]}"

    def run_solve():
        try:
            model, tag = prepare()
            started = time.monotonic()
            model.java.study(tag).run()
            result = {
                "job_id": job_id,
                "study": tag,
                "elapsed_s": round(time.monotonic() - started, 2),
                "solutions_count": len(_tags(model.java.sol())),
                "datasets": _dataset_summary(model.java),
                "hint": (
                    "结果在 datasets 里：用 tag（如 dset3）或 label 作为 comsol_eval / comsol_export / comsol_plot 的 dataset；"
                    "has_data=false 的数据集需要重算。"
                ),
            }
        except BaseException as exc:
            _finish_job(job_id, False, error=str(exc))
            raise
        _finish_job(job_id, True, result=result)
        return result

    try:
        if not background:
            return _json(
                WORKER.call(
                    run_solve, timeout=7200, operation="comsol_solve", solve_id=job_id
                )
            )
        task_id = WORKER.submit(run_solve, operation="comsol_solve", solve_id=job_id)
        return _json(
            {
                "submitted": True,
                "job_id": job_id,
                "task_id": task_id,
                "study": study or "auto",
                "background": True,
                "hint": "用 comsol_status 轮询 job_status；不要重复提交。",
            }
        )
    except Exception as exc:
        return _json(_error_payload(exc))


# --------------------------------------------------------------------------
# 结果
# --------------------------------------------------------------------------


def _evaluate(model, expression: str, dataset_label: str = "", **options):
    """model.evaluate 的包装：把 COMSOL 的 'has not been computed' 变成可操作的错误。

    options 里的 dataset 是 MPh 节点，所以这里的标签参数叫 dataset_label，避免重名。
    """
    try:
        return model.evaluate(expression, **options)
    except Exception as exc:
        if "has not been computed" in str(exc).lower():
            raise NoSolutionData(dataset_label, expression) from exc
        raise


def _resolved_dataset_tag(options: dict[str, Any], dataset: str = "") -> str | None:
    node = options.get("dataset")
    if node is not None:
        try:
            return str(node.tag())
        except Exception:
            pass
    return dataset or None


def _results_eval(expression: str = "", unit: str = "", dataset: str = "") -> str:
    def job():
        model = _need_model()
        if not (_safe(model.solutions) or []):
            raise RuntimeError("模型还没有求解结果，先运行 comsol_solve。")
        options = evaluate_options(model, dataset, unit)
        dataset_tag = _resolved_dataset_tag(options, dataset)
        data = _evaluate(model, expression, dataset_tag or "", **options)
        return {
            "expression": expression,
            "unit": unit or None,
            "dataset": dataset_tag,
            **summarize(data),
        }

    try:
        return _json(WORKER.call(job, timeout=300, operation="comsol_eval"))
    except Exception as exc:
        return _json(_error_payload(exc))


def _resolve_dataset_tag(j, dataset: str) -> str:
    """把数据集 tag 或 label 规范成 COMSOL 结果节点用的 tag（comsol_plot 用）。"""
    dsets = _dataset_summary(j)
    tags = [d["tag"] for d in dsets]
    if dataset in tags:
        return dataset
    matches = [d["tag"] for d in dsets if d.get("label") == dataset]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ValueError(
            f"多个数据集使用相同 label {dataset!r}：{matches}；请改用数据集 tag。"
        )
    labels = sorted({d["label"] for d in dsets if d.get("label")})
    raise ValueError(f"未知数据集 {dataset}，可用 tag：{tags}；label：{labels}")


def _plot_dataset_missing(model, summary: list[dict[str, Any]], dataset_tag: str) -> bool:
    """判断目标数据集是否确定没有可绘制的求解数据。

    has_data 是三态：True=有数据，False=确定无数据，None=无法确认（如外部/派生数据集）。
    None 不在这里拦截，交给 COMSOL 尝试，避免误杀非求解器数据集。
    """
    solutions = _safe(model.solutions) or []
    if dataset_tag:
        entry = next((d for d in summary if d["tag"] == dataset_tag), None)
        if entry is not None and entry.get("has_data") is False:
            return True
        # 关联了求解器的数据集在模型还没解时确定无数据；solution 为空的外部/派生数据集放行
        return bool((entry is None or entry.get("solution")) and not solutions)
    if not solutions:
        return not any(d.get("solution") is None for d in summary)
    return bool(summary) and all(d.get("has_data") is False for d in summary)


def _results_plot(
    expression: str,
    unit: str = "",
    title: str = "",
    file: str = "",
    width: int = 900,
    height: int = 650,
    dataset: str = "",
) -> str:
    def job():
        model = _need_model()
        j = model.java
        dataset_tag = _resolve_dataset_tag(j, dataset) if dataset else ""
        summary = _dataset_summary(j)
        if _plot_dataset_missing(model, summary, dataset_tag):
            raise NoSolutionData(dataset_tag, expression)
        dim = _model_dim(j)
        plot_type = "PlotGroup3D" if dim == 3 else ("PlotGroup1D" if dim == 1 else "PlotGroup2D")
        pg_tag = "pg_mcp"
        if pg_tag in _tags(j.result()):
            j.result().remove(pg_tag)
        pg = j.result().create(pg_tag, plot_type)
        try:
            pg.label(title or expression)
        except Exception:  # 标签重名时忽略，不影响导出的图
            pass

        curves = None
        if dim == 1:
            # 1D 模型不能用 Surface；LineGraph 需要显式 x 轴和域选择
            line = pg.create("lngr1", "LineGraph")
            line.set("expr", expression)
            if unit:
                line.set("unit", unit)
            line.set("xdata", "expr")
            line.set("xdataexpr", "x")
            comps = _tags(j.modelNode())
            if comps:
                comp = j.modelNode(comps[0])
                geoms = _tags(comp.geom())
                if geoms:
                    geom_tag = geoms[0]
                    domains = int(_safe(comp.geom(geom_tag).getNDomains) or 0)
                    if domains:
                        line.selection().geom(geom_tag, _jint(1))
                        line.selection().set(list(range(1, domains + 1)))
                else:
                    raise RuntimeError("1D 模型没有几何。")
            if dataset_tag:
                pg.set("data", dataset_tag)
            pg.run()
            curves = _safe(lambda: int(line.getInt("linecount")))
        else:
            surf = pg.create("surf1", "Surface")
            surf.set("expr", expression)
            if unit:
                surf.set("unit", unit)
            if dataset_tag:
                pg.set("data", dataset_tag)
            pg.run()

        target = _resolve(file) if file else OUT_DIR / f"plot_{_slug(expression)}.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        img_tag = "img_mcp"
        if img_tag in _tags(j.result().export()):
            j.result().export().remove(img_tag)
        img = j.result().export().create(img_tag, "Image")
        img.set("plotgroup", pg_tag)
        img.set("pngfilename", str(target))
        img.set("width", str(width))
        img.set("height", str(height))
        img.run()
        return {
            "expression": expression,
            "unit": unit or None,
            "dimension": dim,
            "curves": curves,
            "dataset": dataset_tag or None,
            "plot_group": pg_tag,
            "image": str(target),
            "exists": target.exists(),
            "size_bytes": target.stat().st_size if target.exists() else None,
        }

    try:
        return _json(WORKER.call(job, timeout=600, operation="comsol_plot"))
    except Exception as exc:
        if "has not been computed" in str(exc).lower():
            exc = NoSolutionData(dataset, expression)
        return _json(_error_payload(exc))


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    def cell(value: Any) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ")

    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(cell(value) for value in row) + " |")
    return "\n".join(lines)


def _results_report(
    expressions: list[str] | None = None,
    file: str = "",
    unit: str = "",
    include_plot: bool = True,
    image_width: int = 900,
    image_height: int = 650,
) -> str:
    def job():
        model = _need_model()
        j = model.java
        facts = _collect_facts(j, model)
        diag = _diagnose_model(model)
        inferred = diag.get("physics_type") or "general"
        exprs = [str(item) for item in (expressions or [])]
        if not exprs:
            exprs = list(_PHYSICS_RULES.get(inferred, {}).get("results", []))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = (
            _resolve(file)
            if file
            else OUT_DIR / f"report_{_slug(model.name())}_{stamp}.md"
        )
        target.parent.mkdir(parents=True, exist_ok=True)

        params = {}
        for name in j.param().varnames():
            key = str(name)
            params[key] = _safe(lambda key=key: j.param().get(key))

        result_rows: list[list[Any]] = []
        if facts["solutions"]:
            for expression in exprs:
                try:
                    kwargs = {"unit": unit} if unit else {}
                    data = model.evaluate(expression, **kwargs)
                    stats = summarize(data)
                    status = "ok" if stats["finite"] else f"非有限值 {stats['nonfinite_count']} 个"
                    if stats.get("statistic") == "magnitude":
                        status += "（按模统计）"
                    result_rows.append([
                        expression, stats["size"],
                        *(f"{stats[k]:.6g}" if stats[k] is not None else "-"
                          for k in ("min", "max", "mean")),
                        status,
                    ])
                except Exception as exc:
                    result_rows.append([expression, "-", "-", "-", "-", f"error: {str(exc)[:120]}"])

        image_path = None
        if include_plot and exprs and facts["solutions"]:
            image_target = OUT_DIR / f"report_{_slug(model.name())}_{stamp}.png"
            try:
                plot = json.loads(
                    _results_plot(
                        expression=exprs[0],
                        unit=unit,
                        title=f"{model.name()} — {exprs[0]}",
                        file=str(image_target),
                        width=image_width,
                        height=image_height,
                    )
                )
                if plot.get("exists"):
                    image_path = plot.get("image")
            except Exception:
                image_path = None

        issue_lines = [
            f"- `{item.get('code', '?')}`: {item.get('message', '')}"
            for item in diag.get("issues", [])
        ] or ["- 无"]
        warning_lines = [f"- {item}" for item in diag.get("warnings", [])] or ["- 无"]
        next_lines = [
            f"- **{item.get('step')}** → `{item.get('tool')}`：{item.get('hint', '')}"
            for item in diag.get("next_steps", [])
        ] or ["- 无"]

        geometry_rows = [
            [item.get("tag"), item.get("domains"), item.get("boundaries")]
            for item in facts["geometry"]
        ]
        material_rows = [
            [
                item["tag"],
                ", ".join(f"{key}={value}" for key, value in sorted(item["properties"].items()))
                or "未读到物性",
            ]
            for item in facts["materials"]
        ]
        physics_rows = [
            [item["tag"], item["type"], len(item["features"])]
            for item in facts["physics"]
        ]
        mesh_rows = [
            [
                item["tag"],
                item["stats"].get("elements"),
                item["stats"].get("min_quality"),
                item["stats"].get("mean_quality"),
            ]
            for item in facts["meshes"]
        ]
        study_rows = [
            [
                item["tag"],
                ", ".join(f"{step['tag']}:{step['type']}" for step in item["steps"]),
            ]
            for item in facts["studies"]
        ]
        param_rows = [[key, value] for key, value in sorted(params.items())]

        validation_status = (
            "通过"
            if diag.get("ok") and not diag.get("warnings")
            else ("通过（有警告）" if diag.get("ok") else "需检查")
        )
        lines = [
            f"# COMSOL 模型报告：{model.name()}",
            "",
            f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 文件：`{model.file() if _has_file(model) else '未保存'}`",
            f"- 物理场类型：`{inferred}`",
            f"- 验证状态：{validation_status}",
            "",
            "## 参数",
            "",
            _md_table(["名称", "值"], param_rows) if param_rows else "无全局参数。",
            "",
            "## 几何",
            "",
            _md_table(["tag", "domains", "boundaries"], geometry_rows)
            if geometry_rows
            else "无几何。",
            "",
            "## 材料",
            "",
            _md_table(["tag", "属性"], material_rows) if material_rows else "无材料。",
            "",
            "## 物理场",
            "",
            _md_table(["tag", "type", "feature 数"], physics_rows)
            if physics_rows
            else "无物理场。",
            "",
            "## 网格",
            "",
            _md_table(["tag", "单元", "minQ", "meanQ"], mesh_rows)
            if mesh_rows
            else "无网格。",
            "",
            "## 研究",
            "",
            _md_table(["tag", "步骤"], study_rows) if study_rows else "无研究。",
            "",
            "## 验证",
            "",
            "### Issues",
            "",
            "\n".join(issue_lines),
            "",
            "### Warnings",
            "",
            "\n".join(warning_lines),
            "",
            "### Next steps",
            "",
            "\n".join(next_lines),
            "",
            "## 结果",
            "",
            f"解：{', '.join(str(item) for item in facts['solutions']) or '尚未求解'}",
            "",
            _md_table(["expression", "size", "min", "max", "mean", "status"], result_rows)
            if result_rows
            else "没有可求值的结果表达式。",
        ]
        if image_path:
            try:
                link = Path(image_path).relative_to(target.parent).as_posix()
            except ValueError:
                link = Path(image_path).as_posix()
            lines += ["", f"![{exprs[0]}]({link})"]
        lines += [
            "",
            "> 报告由 comsol-mcp 生成；验证是启发式预检，不代替物理正确性、网格独立性检查。",
            "",
        ]
        target.write_text("\n".join(lines), encoding="utf-8")
        return {
            "report": str(target),
            "image": image_path,
            "expressions": exprs,
            "physics_type": inferred,
            "validation_ok": bool(diag.get("ok")),
            "size_bytes": target.stat().st_size,
        }

    try:
        return _json(WORKER.call(job, timeout=600, operation="comsol_report"))
    except Exception as exc:
        return _json(_error_payload(exc))


def _model_dim(j) -> int:
    for ctag in _tags(j.modelNode()):
        for gtag in _tags(j.modelNode(ctag).geom()):
            d = _safe(j.modelNode(ctag).geom(gtag).getSDim)
            if d:
                return int(d)
    return 3


def _slug(text: str) -> str:
    keep = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in text)
    return keep[:60] or "plot"


def _results_export(
    expression: str, file: str, unit: str = "", dataset: str = "", axis_expression: str = ""
) -> str:
    def job():
        model = _need_model()
        options = evaluate_options(model, dataset, unit)
        dataset_tag = _resolved_dataset_tag(options, dataset)
        data = np.asarray(_evaluate(model, expression, dataset_tag or "", **options))
        if not data.size:
            raise ValueError("表达式求值为空，未导出。")
        options.pop("unit", None)
        coords = {}
        skipped = []
        for axis in ([axis_expression] if axis_expression else ["x", "y", "z"]):
            try:
                values = np.real_if_close(
                    np.asarray(_evaluate(model, axis, dataset_tag or "", **options))
                )
                if values.shape != data.shape or np.iscomplexobj(values):
                    raise ValueError(f"轴 {axis} 必须是与结果形状 {data.shape} 一致的实数数组。")
                coords[axis] = values.ravel()
            except NoSolutionData:
                raise
            except Exception:
                if axis_expression:
                    raise
                skipped.append(axis)
        arr = data.ravel()
        complex_data = np.iscomplexobj(data)
        target = _resolve(file)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            columns = [f"real({expression})", f"imag({expression})"] if complex_data else [expression]
            header = ["index", *coords, *columns]
            writer.writerow(header)
            for i, value in enumerate(arr):
                parts = [float(value.real), float(value.imag)] if complex_data else [float(value)]
                writer.writerow([i, *(float(axis[i]) for axis in coords.values()), *parts])
        return {
            "dataset": dataset_tag,
            "skipped_axes": skipped,
            "expression": expression,
            "unit": unit or None,
            "rows": len(arr),
            "columns": header,
            "file": str(target),
            "size_bytes": target.stat().st_size,
        }

    try:
        return _json(WORKER.call(job, timeout=600))
    except Exception as exc:
        return _json(_error_payload(exc))


@_tool(
    "comsol_eval",
    "结果求值",
    (
        "对求解结果表达式求值并给出统计量（min/max/mean/size；复数按模统计，复数标量保留 real/imag 与模）：只读，不写文件。"
        "求解后想快速看数值范围（如温度、S 参数幅度）或检查结果是否合理时用它；要原始数据表用 comsol_export，"
        "要图用 comsol_plot，要整份报告用 comsol_report，求解用 comsol_solve。"
        "dataset 可传数据集 tag（dsetN）或 label，留空用默认数据集，先用 comsol_datasets 或 comsol_solve 的返回确认；"
        "数据集未求解或数据被清除时返回 NO_SOLUTION_DATA，需先 comsol_solve 重算。"
        "expression 是 COMSOL 表达式（如 'T'、'tl.S11'、'es.normE'、'solid.mises'）；unit 做单位换算。"
        "返回 JSON：expression/unit/dataset/size/finite/nonfinite_count/min/max/mean/statistic/value；出错返回 error/error_code/hint。"
    ),
    read_only=True,
    idempotent=True,
)
def comsol_eval(
    expression: Annotated[
        str, Field(description="要计算的表达式，如 'T'、'tl.S11'、'es.normE'、'solid.mises'。")
    ] = "",
    unit: Annotated[str, Field(description="单位，如 'degC'；留空使用表达式的默认单位。")] = "",
    dataset: Annotated[
        str, Field(description="数据集 tag（dsetN，如 'dset3'）或 label；留空=默认数据集；可先用 comsol_datasets 查。")
    ] = "",
) -> str:
    if not (expression or "").strip():
        return _json(_error_payload(ValueError("eval 需要 expression。")))
    return _results_eval(expression, unit, dataset)


@_tool(
    "comsol_export",
    "导出 CSV",
    (
        "把表达式结果导出为 CSV 文件：复数拆成 real(...)/imag(...) 两列，并写出坐标或扫描轴列。"
        "需要原始数据表（作图、写报告、交给其他工具）时用它；只要统计量用 comsol_eval，要图片用 comsol_plot，"
        "要 Markdown 报告用 comsol_report。"
        "dataset 可传数据集 tag 或 label，留空用默认数据集；数据集未计算或数据被清除时返回 NO_SOLUTION_DATA，先 comsol_solve。"
        "axis_expression 留空时只写与结果形状一致的空间坐标（省略的轴见 skipped_axes）；扫频填 freq，单参数扫描填参数名（如 la），"
        "轴值用 SI 单位且形状必须匹配；file 必填（相对路径相对项目目录），同名文件会被覆盖。"
        "返回 JSON：dataset/expression/unit/rows/columns/skipped_axes/file/size_bytes；出错返回 error/error_code/hint。"
    ),
    destructive=True,
    idempotent=True,
)
def comsol_export(
    expression: Annotated[
        str, Field(description="要导出的表达式，如 'T'、'tl.S11'、'es.normE'、'solid.mises'。")
    ] = "",
    file: Annotated[str, Field(description="输出 CSV 路径（必填；相对项目目录或绝对路径；同名文件会被覆盖）。")] = "",
    unit: Annotated[str, Field(description="单位，如 'degC'；留空使用表达式的默认单位。")] = "",
    dataset: Annotated[
        str, Field(description="数据集 tag（dsetN，如 'dset3'）或 label；留空=默认数据集；可先用 comsol_datasets 查。")
    ] = "",
    axis_expression: Annotated[
        str,
        Field(description="横轴表达式：扫频填 freq、单参数扫描填参数名（如 la）；留空尝试空间坐标 x/y/z。"),
    ] = "",
) -> str:
    if not (expression or "").strip() or not (file or "").strip():
        return _json(_error_payload(ValueError("export 需要 expression 和 file。")))
    return _results_export(expression, file, unit, dataset, axis_expression)


@_tool(
    "comsol_plot",
    "结果出图 PNG",
    (
        "把表达式的求解结果画成图并导出 PNG：按模型维度自动创建 1D 线图或 2D/3D 表面图。"
        "要看场分布、曲线或做报告插图时用它；只要数值用 comsol_eval，要数据表用 comsol_export，要整份 Markdown 报告用 comsol_report。"
        "expression 如 'T'、'abs(V)'；unit 如 'degC'；title 为图标题；1D 模型的 x 轴用 x 坐标，参数化扫描传 dataset"
        "（tag 或 label）可叠多条曲线；dataset 留空用默认数据集，未求解或被清除返回 NO_SOLUTION_DATA（带 error_code/hint/dataset）。"
        "file 为空写到 out/ 自动命名，同名文件会被覆盖；会在模型里创建/覆盖绘图组 pg_mcp 与导出节点 img_mcp"
        "（保留在结果树中直到下次覆盖，不改动你的其他图组）。"
        "返回 JSON：expression/unit/dimension/curves/dataset/plot_group/image/exists/size_bytes；出错返回 error/error_code/hint。"
    ),
    destructive=True,
    idempotent=True,
)
def comsol_plot(
    expression: Annotated[str, Field(description="要画图的表达式，如 'T'、'abs(V)'、'es.normE'。")] = "",
    unit: Annotated[str, Field(description="单位，如 'degC'；留空使用表达式的默认单位。")] = "",
    title: Annotated[str, Field(description="图标题；留空用表达式文本。")] = "",
    file: Annotated[str, Field(description="输出 PNG 路径；留空写到 out/ 自动命名；同名文件会被覆盖。")] = "",
    width: Annotated[int, Field(description="图像宽度（像素），默认 900。")] = 900,
    height: Annotated[int, Field(description="图像高度（像素），默认 650。")] = 650,
    dataset: Annotated[
        str, Field(description="数据集 tag（dsetN）或 label；留空=默认数据集；参数化扫描传它可叠多条曲线。")
    ] = "",
) -> str:
    if not (expression or "").strip():
        return _json(_error_payload(ValueError("plot 需要 expression。")))
    return _results_plot(expression, unit, title, file, width, height, dataset)


@_tool(
    "comsol_report",
    "生成模型报告",
    (
        "生成当前模型的 Markdown 报告，可选配一张结果图 PNG，适合课程报告与存档：汇总参数、几何、材料、物理场、网格、研究、"
        "验证 issues/warnings/next_steps 以及各表达式的 min/max/mean 统计。"
        "需要整份模型说明与结果摘要时用它；只要数值用 comsol_eval，只要数据表用 comsol_export，只要图用 comsol_plot，"
        "只想查缺什么用 comsol_diagnose。"
        "expressions 留空时按物理场自动选标准表达式；include_plot=true（默认）时另存结果图；file 为空时把 .md 写到 "
        "out/report_<模型>_<时间>.md，同名文件会被覆盖；模型未求解时结果统计为空，先 comsol_solve。"
        "返回 JSON：report（Markdown 路径）、image（PNG 路径或 null）、expressions、physics_type、validation_ok、size_bytes；"
        "出错返回 error/error_code/hint。"
    ),
    destructive=True,
    idempotent=False,
)
def comsol_report(
    expressions: Annotated[
        list[str] | None, Field(description="要统计的表达式列表；留空按物理场自动选标准表达式。")
    ] = None,
    file: Annotated[str, Field(description="输出 Markdown 路径；留空写到 out/report_<模型>_<时间>.md；同名文件会被覆盖。")] = "",
    unit: Annotated[str, Field(description="结果统计用的单位，如 'degC'；留空用表达式默认单位。")] = "",
    include_plot: Annotated[bool, Field(description="是否同时在 out/ 生成结果图 PNG，默认 true。")] = True,
    image_width: Annotated[int, Field(description="结果图宽度（像素），默认 900。")] = 900,
    image_height: Annotated[int, Field(description="结果图高度（像素），默认 650。")] = 650,
) -> str:
    return _results_report(expressions, file, unit, include_plot, image_width, image_height)


# --------------------------------------------------------------------------
# Python / Java API 逃生舱
# --------------------------------------------------------------------------


@_tool(
    "comsol_python",
    "Python/Java API 逃生舱",
    (
        "在当前 COMSOL 会话里直接执行 Python 代码（COMSOL Java API 逃生舱），最后一行若是表达式则作为 result 返回。"
        "现有工具的 action/参数覆盖不到某个操作时用它；能用专门工具时优先用专门工具（comsol_geometry、comsol_physics、comsol_selection、"
        "comsol_mesh、comsol_study、comsol_eval、comsol_export 等），它们带参数校验与结构化错误。"
        "可用变量：model（MPh Model）、java（COMSOL 模型 Java 对象，如 java.modelNode('comp1').physics('ht')）、client、"
        "mph、np、jpype、json、Path、BASE；代码在 worker 线程执行，与模型共用同一 JVM 和当前模型。"
        "任意代码拥有完全权限（受信任环境的高级逃生口，不是沙箱）：可以修改/删除模型、写文件、访问网络、长时间运行；出错返回 error 与 traceback；"
        "没有打开模型时 java 为 None，先用 comsol_open。"
        "返回 JSON：{result: 序列化后的返回值}（不返回 print 输出）。"
    ),
    destructive=True,
    open_world=True,
)
def comsol_python(
    code: Annotated[
        str,
        Field(
            description="要执行的 Python 源码；最后一行表达式会求值并作为 result 返回，如 java.modelNode('comp1').physics().create('ht','HeatTransfer','geom1')。"
        ),
    ],
) -> str:
    def job():
        j = MODEL.java if MODEL is not None else None
        env = {
            "model": MODEL,
            "java": j,
            "client": CLIENT,
            "mph": mph,
            "np": np,
            "json": json,
            "Path": Path,
            "BASE": BASE,
        }
        try:
            import jpype

            env["jpype"] = jpype
        except Exception:
            pass
        tree = ast.parse(code)
        last = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last = ast.Expression(tree.body.pop().value)
        exec(compile(tree, "<comsol_python>", "exec"), env)  # noqa: S102
        if last is not None:
            value = eval(compile(last, "<comsol_python>", "eval"), env)
            result = {"result": _serialize(value)}
        else:
            result = {"result": None}
        # 模型可能被用户代码改过：刷新状态失败不影响已成功的执行，但把缓存标记为未知
        try:
            _refresh_state()
        except Exception as exc:
            _set(connection_state="unverified", disconnected_reason=str(exc))
        return result

    try:
        return _json(WORKER.call(job, timeout=3600, operation="comsol_python"))
    except Exception as exc:
        _set(last_error=str(exc))
        payload = _error_payload(exc)
        payload["traceback"] = traceback.format_exc()
        return _json(payload)


def _serialize(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if np is not None:
        if isinstance(value, np.ndarray):
            return value.tolist()
        if isinstance(value, np.generic):
            return value.item()
    if isinstance(value, (list, tuple)):
        return [_serialize(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _serialize(v) for k, v in value.items()}
    try:
        return str(value)
    except Exception:
        return repr(value)


# --------------------------------------------------------------------------
# 桌面联动
# --------------------------------------------------------------------------


def _desktop_launch(open_file: str = "") -> str:
    state = _snapshot()
    if not state.get("connected"):
        return _json({"error": "还没有连接后端，先运行 comsol_start。"})
    port = state.get("port") or DEFAULT_PORT
    client_exe = _comsol_exe("comsolmphclient.exe")
    if client_exe.exists():
        args = [str(client_exe), "-server", "localhost", "-port", str(port)]
    else:
        args = [
            str(_comsol_exe("comsol.exe")),
            "mphclient",
            "-server",
            "localhost",
            "-port",
            str(port),
        ]
    if open_file:
        args += ["-open", str(_resolve(open_file))]
    try:
        proc = subprocess.Popen(args, close_fds=True)
        return _json(
            {
                "launched": True,
                "pid": proc.pid,
                "port": port,
                "command": " ".join(args),
                "hint": "在弹窗里点 Connect；之后 Desktop 与 MCP 共享同一个模型。",
            }
        )
    except Exception as exc:
        return _json(_error_payload(exc))


def _desktop_screenshot(file: str = "") -> str:
    try:
        import win32gui
        from PIL import ImageGrab
    except Exception as exc:
        return _json({"error": f"缺少截图依赖：{exc}"})

    handles: list[tuple[int, str]] = []

    def callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd)
        if "COMSOL" in title:
            handles.append((hwnd, title))
        return True

    try:
        win32gui.EnumWindows(callback, None)
    except Exception as exc:
        return _json(_error_payload(exc))
    if not handles:
        return _json({"error": "没有找到 COMSOL 主窗口。"})

    # 优先选非最小化、且标题里带 .mph 的窗口
    def score(item):
        hwnd, title = item
        minimized = 1 if win32gui.IsIconic(hwnd) else 0
        return (minimized, 0 if ".mph" in title else 1, -int(hwnd))

    hwnd, title = min(handles, key=score)
    restored = False
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
            restored = True
            time.sleep(0.8)
        try:
            win32gui.SetForegroundWindow(hwnd)
            time.sleep(0.3)
        except Exception:
            pass
        rect = win32gui.GetWindowRect(hwnd)
        img = ImageGrab.grab(bbox=rect, all_screens=True)
        target = _resolve(file) if file else OUT_DIR / f"desktop_{time.strftime('%H%M%S')}.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        img.save(target)
        return _json(
            {
                "window": title,
                "image": str(target),
                "width": img.width,
                "height": img.height,
                "was_minimized": restored,
            }
        )
    except Exception as exc:
        return _json(_error_payload(exc))
    finally:
        if restored:
            try:
                win32gui.ShowWindow(hwnd, 6)  # SW_MINIMIZE，恢复用户原来的状态
            except Exception:
                pass


@_tool(
    "comsol_desktop",
    "启动 COMSOL Desktop",
    (
        "启动 COMSOL Desktop 并以 client 模式连接当前后端 server，让用户能在图形界面里实时看到同一模型；"
        "open_file 可选，启动后打开该 .mph。"
        "需要用户在 GUI 里查看或操作同一模型时用它；只是要看当前界面用 comsol_screenshot；只做建模/求解/取数不需要启动 Desktop。"
        "需后端已连接（先 comsol_start），否则返回 error；会启动一个新的本地进程（仅 Windows）并弹出 Connect to Server 窗口，"
        "需用户点 Connect；返回 JSON：launched、pid、port、command、hint；启动失败返回 error。"
    ),
)
def comsol_desktop(
    open_file: Annotated[str, Field(description="启动后要打开的 .mph 路径；留空只连接 server。")] = "",
) -> str:
    _touch()
    return _desktop_launch(open_file)


@_tool(
    "comsol_screenshot",
    "截取 COMSOL 窗口",
    (
        "截取 COMSOL Desktop 窗口为 PNG，让 AI 看到用户当前的界面和模型。"
        "需要看用户桌面上 COMSOL 的实际界面（如对话框、报错、当前模型）时用它；启动 Desktop 用 comsol_desktop。"
        "只找可见的 COMSOL 窗口，找不到返回 error；截图前会短暂把窗口置前（若原来最小化，截完恢复最小化）；仅 Windows，需要 pywin32 与 Pillow。"
        "file 为空时写到 out/desktop_<时间>.png；返回 JSON：window、image、width、height、was_minimized；出错返回 error。"
    ),
    destructive=False,
    idempotent=False,
)
def comsol_screenshot(
    file: Annotated[str, Field(description="PNG 输出路径；留空写到 out/desktop_<时间>.png。")] = "",
) -> str:
    _touch()
    return _desktop_screenshot(file)


# --------------------------------------------------------------------------
# MCP resources（只读，适合客户端直接读取，不占工具列表）
# --------------------------------------------------------------------------


@mcp.resource(
    "comsol://status",
    name="COMSOL status",
    description="COMSOL 连接、当前模型、busy/job、Worker 最近任务。",
    mime_type="application/json",
)
def resource_status() -> str:
    return _session_status()


@mcp.resource(
    "comsol://model/tree",
    name="COMSOL model tree",
    description="当前模型结构：参数、几何、物理场、材料、网格、研究、结果。",
    mime_type="application/json",
)
def resource_model_tree() -> str:
    return comsol_inspect()


@mcp.resource(
    "comsol://model/parameters",
    name="COMSOL parameters",
    description="当前模型的全局参数。",
    mime_type="application/json",
)
def resource_model_parameters() -> str:
    return comsol_params()


@mcp.resource(
    "comsol://model/validation",
    name="COMSOL validation",
    description="当前模型的求解前验证报告（sections/issues/warnings/next_steps）。",
    mime_type="application/json",
)
def resource_model_validation() -> str:
    return comsol_diagnose()


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------


def main() -> None:
    log.info("Starting COMSOL MCP server (base=%s)", BASE)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
