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
from typing import Any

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

mcp = MCPServer(
    "comsol",
    version=__version__,
    instructions=(
        "驱动本机 COMSOL Multiphysics。典型流程：comsol_start -> comsol_open "
        "-> comsol_inspect -> comsol_params/comsol_python 改模型 -> comsol_mesh "
        "-> comsol_solve -> comsol_eval/comsol_plot。"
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


def _op_name(fn) -> str:
    """从闭包函数的 __qualname__ 取出外层工具名，状态里比 'job' 可读。"""
    qualname = getattr(fn, "__qualname__", "") or ""
    head = qualname.split(".")[0]
    if head and not head.startswith("<") and head not in ("Worker", "_loop"):
        return head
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
        raise RuntimeError(
            f"MODEL_AMBIGUOUS：会话里有多个同名模型 {stale_name}（tag={tags}）。"
            "先用 comsol_use 指定其中一个。"
        )
    log.warning("Model %s is stale and could not be rebound", stale_name or stale_tag or "?")
    raise RuntimeError(
        f"MODEL_STALE：当前模型 {stale_name or stale_tag or '?'} 已不在 COMSOL 会话中。"
        "可能被 Desktop 关闭或卸载了；用 comsol_open 重新打开。"
    )


def _need_model():
    global MODEL
    _need_client()
    if MODEL is None:
        raise RuntimeError("没有打开的模型。先调用 comsol_open 或 comsol_python 新建。")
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
                _set(connection_state="disconnected", disconnected_reason=str(exc))
                raise RuntimeError(
                    "CLIENT_DISCONNECTED：COMSOL 连接已断开，本进程无法重新创建 Client。"
                    "请重启 comsol MCP 服务后再连接。"
                    f"（{exc}）"
                ) from exc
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


@mcp.tool(
    description=(
        "查看 COMSOL 连接状态：是否已连接、端口、COMSOL 版本、已加载模型、"
        "当前模型、是否正在后台求解、上次错误。不会启动任何东西。"
    )
)
def comsol_status() -> str:
    data = _status_dict()
    data["mcp_version"] = __version__
    data["worker"] = WORKER.status()
    if data.get("connection_state") == "backend_lost":
        data["hint"] = (
            "COMSOL 后端进程已退出（端口不再监听，常见于内存不足崩溃或被外部关闭）。"
            "模型文件在磁盘上不受影响。本进程无法重建连接：重启 comsol MCP 服务后再 comsol_start。"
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


@mcp.tool(
    description=(
        "连接或启动 COMSOL 后端。默认端口 2036：如果该端口已有 server 就连接它"
        "（例如 Desktop 已连上的 server），否则启动一个新的 server。"
        "cores 为 0 表示使用全部核心；内存较紧或扫描点很多时建议 cores=2~4，并在导出后用 "
        "comsol_model(action='clear_data') 释放求解数据（否则 COMSOL server 可能内存不足崩溃，"
        "工具会返回 BACKEND_LOST）。首次启动约 10-20 秒。"
    )
)
def comsol_start(port: int = DEFAULT_PORT, cores: int = 0, version: str = "") -> str:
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


@mcp.tool(
    description=(
        "断开并停止 COMSOL 后端。默认只断开当前客户端；stop_server=true 时"
        "同时关闭由本工具启动的 server 进程。Desktop 若正连着该 server 会被断开。"
    )
)
def comsol_stop(stop_server: bool = True) -> str:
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


# --------------------------------------------------------------------------
# 模型
# --------------------------------------------------------------------------


@mcp.tool(
    description=(
        "打开一个 .mph 模型，或新建空模型（new=true）。path 支持中文和相对路径"
        "（相对 comsol-bridge 目录）。打开后该模型成为当前操作对象。"
        "对于大模型（>50MB）加载可能需要几十秒。"
    )
)
def comsol_open(path: str = "", new: bool = False, name: str = "") -> str:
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


@mcp.tool(
    description=(
        "切换当前操作的模型。model 传模型名或 tag（见 comsol_status 的 models 列表）。"
        "一个后端可以同时加载多个 .mph，用这个工具指定后续操作作用于哪一个。"
    )
)
def comsol_use(model: str) -> str:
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


@mcp.tool(
    description=(
        "保存当前模型。path 为空时存回原文件；提供 path 时另存为。"
        "version=true 时在文件名后加时间戳（如 model_20261207-140000.mph），保留迭代历史。"
        "同秒重名时在扩展名前追加 -2、-3 等序号。"
        "backup=true 时先把旧文件复制为 .bak-时间戳（不移动原文件），备份失败则取消保存。"
        "返回 ok/error_code；SAVE_LOCKED 表示文件可能被 Desktop 打开。"
    )
)
def comsol_save(path: str = "", backup: bool = True, version: bool = False) -> str:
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
                name = _safe(lambda: model.name()) or "model"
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
        return _json(WORKER.call(job, timeout=300, operation="save"))
    except Exception as exc:
        _set(last_error=str(exc))
        return _json(_error_payload(exc))


@mcp.tool(
    description=(
        "查看当前模型的完整结构：参数、组件与维度、几何特征、物理场及其边界条件、"
        "材料、网格、研究、求解结果与数据集。做任何修改前先用它确认标签。"
    )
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
            "datasets": _safe(model.datasets) or [],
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


@mcp.tool(
    description=(
        "列出模型的数据集与求解数据状态：tag（dsetN）、label（所属研究/解）、solution、"
        "has_data。comsol_eval/comsol_export/comsol_plot 的 dataset 参数可传 tag 或 label。"
        "has_data=false 表示该数据集尚未求解或求解数据已被清除（打开交付的 .mph 常见），"
        "需先 comsol_solve 重算对应研究。"
    )
)
def comsol_datasets() -> str:
    def job():
        model = _need_model()
        return {"datasets": _dataset_summary(model.java)}

    try:
        return _json(WORKER.call(job, timeout=60, operation="datasets"))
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
    if geometry and geometry in tags:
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
            feat.selection(key).set([str(v) for v in values])
            changed.append(key)
    changed.extend(_set_props(feat, props))
    return changed


@mcp.tool(
    description=(
        "通用几何工具。action=list 列出现有几何和特征；create 新建特征"
        "（feature_type 如 Block/Cylinder/Sphere/Rectangle/Circle/Import/Union/Difference）；"
        "update 改属性；delete 删除特征；run 重建几何。"
        "properties 是属性字典，如 {\"size\": [\"0.1\",\"0.1\",\"0.1\"], \"pos\": [\"0\",\"0\",\"0\"]}。"
        "模型没有组件/几何时会自动创建（dimension 指定 2 或 3）。"
    )
)
def comsol_geometry(
    action: str = "list",
    component: str = "",
    geometry: str = "",
    tag: str = "",
    feature_type: str = "",
    properties: dict | None = None,
    dimension: int = 0,
) -> str:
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


@mcp.tool(
    description=(
        "通用物理场工具。action=list 列出接口和特征；add_interface 新建接口"
        "（physics_type 如 HeatTransfer/SolidMechanics/LaminarFlow/Electrostatics）；"
        "add_feature 给接口加特征（feature_type 如 TemperatureBoundary/HeatFluxBoundary/InletBoundary）；"
        "update_feature 设置选择或属性；remove_feature/remove_interface 删除。"
        "selection 传实体编号列表，或 named_selection 传命名选择的 tag。"
        "dimension 为特征维度，0 表示按几何自动推断（3D 边界=2，2D 边界=1）。"
    )
)
def comsol_physics(
    action: str = "list",
    component: str = "",
    physics: str = "",
    physics_type: str = "",
    tag: str = "",
    feature_type: str = "",
    selection: list[int] | None = None,
    named_selection: str = "",
    properties: dict | None = None,
    dimension: int = 0,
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
            geoms = _tags(j.modelNode(ctag).geom())
            if not geoms:
                raise RuntimeError("组件没有几何，先用 comsol_geometry 创建。")
            gdim = _geometry_dim(j, ctag, geoms[0])
            dim = int(dimension) if dimension else max(1, gdim - 1)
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


@mcp.tool(
    description=(
        "命名选择工具（对应 COMSOL 的 Box/Ball/Explicit Selection）。"
        "action=list 列出选择及其实体；create 创建选择；remove 删除。"
        "selection_type=Box 时用 box=[xmin,xmax,ymin,ymax,zmin,zmax]（2D 可只给 4 个数）；"
        "Ball 时用 center=[x,y,z] + radius；Explicit 时用 entities=[...]。"
        "entity_dim 为选择的实体维度：3=域、2=面（3D 边界）、1=边、0=自动取几何维度。"
        "condition 默认 intersects（与选择区域相交即选中），需要完全包含时传 inside。"
        "创建后可在 comsol_physics 里用 named_selection 把选择绑到边界条件上。"
    )
)
def comsol_selection(
    action: str = "list",
    component: str = "",
    tag: str = "",
    selection_type: str = "Box",
    entity_dim: int = 0,
    box: list[float] | None = None,
    center: list[float] | None = None,
    radius: float = 0.0,
    entities: list[int] | None = None,
    condition: str = "",
) -> str:
    def job():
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
            raise ValueError(f"未知 action：{action}，可用：list/create/remove")

        sel_tag = tag or f"sel_{len(_tags(comp.selection())) + 1}"

        geom_tag = _tags(comp.geom())[0] if _tags(comp.geom()) else ""
        gdim = _geometry_dim(j, ctag, geom_tag) if geom_tag else 3
        dim = int(entity_dim) if entity_dim else gdim
        # 域选择用 intersects（避免边界重合判定失败），面/边用 inside（避免误选相邻实体）
        cond = condition or ("intersects" if dim >= gdim else "inside")

        sel = comp.selection().create(sel_tag, selection_type)
        try:
            sel.set("entitydim", _jint(dim))
        except Exception:
            pass

        if selection_type == "Box":
            if not box:
                raise ValueError("Box 选择需要 box 坐标。")
            coords = list(box)
            if len(coords) == 4:
                coords = coords + [-0.01, 0.01]
            names = ["xmin", "xmax", "ymin", "ymax", "zmin", "zmax"]
            for name, value in zip(names, coords):
                sel.set(name, float(value))
            sel.set("condition", cond)
        elif selection_type == "Ball":
            if not center or len(center) < 2:
                raise ValueError("Ball 选择需要 center。")
            sel.set("posx", float(center[0]))
            sel.set("posy", float(center[1]))
            sel.set("posz", float(center[2]) if len(center) > 2 else 0.0)
            sel.set("r", float(radius or 0.01))
            sel.set("condition", cond)
        elif selection_type == "Explicit":
            if not entities:
                raise ValueError("Explicit 选择需要 entities。")
            sel.selection().set([int(x) for x in entities])
        else:
            raise ValueError(f"不支持的 selection_type：{selection_type}")

        return {
            "selection": sel_tag,
            "type": selection_type,
            "entity_dim": dim,
            "entities": _safe(lambda: [int(x) for x in sel.entities()]),
        }

    try:
        return _json(WORKER.call(job, timeout=120))
    except Exception as exc:
        return _json(_error_payload(exc))


_MATERIAL_KEYS = (
    "thermalconductivity",
    "density",
    "heatcapacity",
    "youngsmodulus",
    "poissonsratio",
    "relpermittivity",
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
    inferred = requested_type or _infer_physics_type(facts)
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
            add("materials", "warnings", "material_selection_empty", "材料没有选择域。")

    # 物理场
    if not facts["physics"]:
        add("physics", "issues", "missing_physics", "没有物理场接口。", "用 comsol_physics add_interface。")
    else:
        kinds = [_physics_kind(p["type"]) for p in facts["physics"]]
        if requested_type and requested_type not in kinds:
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
            {"step": "results", "tool": "comsol_eval", "hint": "求值并出图；必要时 include_results=true 再体检。"}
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


@mcp.tool(
    description=(
        "模型体检/求解前预检。检查几何、材料、物理场、边界条件、网格、研究和结果，"
        "返回 sections/issues/warnings/recommendations/next_steps。"
        "physics_type 可指定 heat_transfer/solid_mechanics/fluid_flow/electrostatics/"
        "electric_currents/darcy_flow/magnetic_fields；include_results=true 会试算标准结果表达式。"
        "求解失败或出图前先跑这个。"
    )
)
def comsol_diagnose(physics_type: str = "", include_results: bool = False) -> str:
    def job():
        model = _need_model()
        return _diagnose_model(model, physics_type, include_results)

    try:
        return _json(WORKER.call(job, timeout=300, operation="diagnose"))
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
        "Box: box=[xmin,xmax,ymin,ymax,zmin,zmax], entity_dim 3=域/2=面/1=边。"
        "Ball: center=[x,y,z], radius。Explicit: entities=[编号]。"
        "绑定到物理场：comsol_physics 的 named_selection 参数。"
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
        "Smith 图：result().create('pg_smith','SmithGroup')，子特征 ReflectionGraph，expr='tl.S11'，data='dset2'。"
    ),
    "study": (
        "用 comsol_study 建研究：action=create study_type=Stationary/Transient/"
        "Eigenfrequency/Frequency，properties 写 step 属性（瞬态 tlist='range(0,1,10)'，"
        "频域 freq='range(1,1,10)'）。action=add_step 给已有研究加步骤，"
        "action=set 改属性，action=remove 删除。求解统一用 comsol_solve。"
    ),
    "sweep": (
        "参数扫描用 comsol_sweep：parameters=['V0']，values=['1 2 3']，单位从参数定义自动推断。"
        "多个参数时 values 长度必须与 parameters 一致；全因子组合会自动展开。"
    ),
    "datasets": (
        "求解后用 comsol_datasets（或 comsol_solve 返回的 datasets）看数据集：tag=dsetN、label=研究/解、"
        "has_data=是否保存有求解数据。comsol_eval/comsol_export/comsol_plot 的 dataset 可传 tag 或 label；"
        "参数化/扫频结果在“参数化解”数据集里（含所有参数点），单参数扫描导出时 axis_expression 填参数名"
        "（如 la、freq），轴值是 SI 单位。"
        "打开别人的 .mph 后 has_data=false 表示求解数据已被清除：先 comsol_solve 重算。"
        "求解会保留每个扫描点的数据，解/扫描点很多时内存会涨：导出完用 "
        "comsol_model(action='clear_data', scope='solutions') 释放（保留设置、研究、图组、数据集节点，"
        "重算即可恢复）。COMSOL server 崩溃（常见于内存不足）后所有工具返回 BACKEND_LOST，"
        "重启 MCP 服务再 comsol_start；内存 16GB 以下建议 comsol_start(cores=2~4) 并少留解。"
    ),
}


@mcp.tool(
    description=(
        "COMSOL 建模速查，不访问 COMSOL。topic 可选 geometry/heat/solid/flow/"
        "electrostatics/selection/mesh/transmission_line/study/sweep/datasets。写模型前先查，能少踩属性名和单位的坑；"
        "datasets 讲求解后数据集、清除数据与内存/后端崩溃处理。"
    )
)
def comsol_help(topic: str = "geometry") -> str:
    key = topic.lower().strip()
    if key in HELP_TOPICS:
        return _json({"topic": key, "cheatsheet": HELP_TOPICS[key]})
    return _json({"topics": list(HELP_TOPICS)})


@mcp.tool(
    description=(
        "材料工具。action=list 列出材料和当前物性；create 新建材料，preset 可选 "
        "copper/aluminum/steel/silicon/water/air，或用 properties 传自定义物性；"
        "update 改属性；remove 删除。属性名如 thermalconductivity、density、"
        "heatcapacity、youngsmodulus、poissonsratio、electricconductivity、"
        "relpermittivity、dynamicviscosity，值可带单位。"
    )
)
def comsol_material(
    action: str = "list",
    component: str = "",
    tag: str = "",
    preset: str = "",
    properties: dict | None = None,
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
                for key in (
                    "thermalconductivity",
                    "density",
                    "heatcapacity",
                    "youngsmodulus",
                    "poissonsratio",
                    "electricconductivity",
                    "relpermittivity",
                    "dynamicviscosity",
                ):
                    value = _safe(
                        lambda key=key, m=m: _material_value(m.propertyGroup("def"), key)
                    )
                    if value not in (None, "", "0.0"):
                        props[key] = value
                out.append({"tag": mtag, "label": _label(m), "properties": props})
            return {
                "component": ctag,
                "materials": out,
                "presets": sorted(MATERIAL_PRESETS),
            }

        if action_lower == "create":
            values = dict(MATERIAL_PRESETS.get(preset.lower(), {}))
            if preset and not values:
                raise ValueError(f"未知预设 {preset}，可用：{sorted(MATERIAL_PRESETS)}")
            values.update(properties or {})
            if not values:
                raise ValueError("create 需要 preset 或 properties。")
            mtag = tag or f"mat{len(_tags(comp.material())) + 1}"
            mat = comp.material().create(mtag, "Common")
            changed = _set_props(mat.propertyGroup("def"), values)
            return {
                "material": mtag,
                "preset": preset or None,
                "properties_set": changed,
            }

        if action_lower == "update":
            if not tag:
                raise ValueError("update 需要 tag。")
            mat = comp.material(tag)
            changed = _set_props(mat.propertyGroup("def"), properties)
            return {"material": tag, "properties_set": changed}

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


@mcp.tool(
    description=(
        "列出 COMSOL 节点的可设置属性名和当前值，写 properties 前先查，避免猜属性名。"
        "kind=physics_feature 需要 physics+feature；geometry_feature/mesh_feature 需要 tag；"
        "material 需要 tag（可选 group，默认 def）；study_step 需要 tag+feature。"
        "返回 type/properties/count，属性值超长会截断。"
    )
)
def comsol_properties(
    kind: str = "physics_feature",
    component: str = "",
    physics: str = "",
    tag: str = "",
    feature: str = "",
    group: str = "def",
) -> str:
    def job():
        model = _need_model()
        j = model.java
        ctag = component or _first_component(j)
        comp = j.modelNode(ctag)
        kind_lower = kind.lower()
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

    try:
        return _json(WORKER.call(job, timeout=120, operation="properties"))
    except Exception as exc:
        return _json(_error_payload(exc))


def _parameter_unit(j, name: str) -> str:
    """从参数定义里取单位，例如 '373.15[K]' -> 'K'。"""
    try:
        value = str(j.param().get(name))
    except Exception:
        return ""
    match = re.search(r"\[([^\]]+)\]", value)
    return match.group(1) if match else ""


@mcp.tool(
    description=(
        "参数扫描工具。action=list 查看现有研究及扫描配置；add 给研究加 Parametric "
        "特征（parameters 是参数名列表，values 是每个参数的取值串，空格分隔，长度需与 "
        "parameters 一致）；remove 删除扫描。加完后正常 comsol_solve 就会对所有组合求解。"
    )
)
def comsol_sweep(
    action: str = "list",
    study: str = "",
    parameters: list[str] | None = None,
    values: list[str] | None = None,
) -> str:
    def job():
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

    try:
        return _json(WORKER.call(job, timeout=300))
    except Exception as exc:
        return _json(_error_payload(exc))


@mcp.tool(
    description=(
        "模型管理。action=list 列出当前后端所有模型；remove 把模型从内存卸载（不删文件）；"
        "rename 改模型显示名；clear_data 清除计算数据而保留设置（scope: solutions=求解数据、"
        "plots=存储的绘图数据、mesh=网格、all=三者；同名参数 name 省略时作用于当前模型）。"
        "clear_data 用于释放内存（扫描点/解很多时 COMSOL server 可能因内存不足崩溃），"
        "清除后求值会返回 NO_SOLUTION_DATA，重新 comsol_solve 即可恢复；不会删除研究、图组、数据集节点。"
        "切换当前模型用 comsol_use。"
    )
)
def comsol_model(
    action: str = "list",
    name: str = "",
    new_name: str = "",
    scope: str = "solutions",
) -> str:
    def job():
        global MODEL
        client = _need_client()
        action_lower = action.lower()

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

        if action_lower in ("clear_data", "clear"):
            target = MODEL
            if name:
                for m in client.models():
                    if name in (m.name(), str(m.java.tag())):
                        target = m
                        break
                else:
                    raise ValueError(f"找不到模型 {name}。")
            if target is None:
                raise ValueError("没有当前模型：请先 comsol_open，或用 name 指定模型。")
            return _clear_model_data(target, scope)

        target = None
        for m in client.models():
            if name in (m.name(), str(m.java.tag())):
                target = m
                break
        if target is None:
            raise ValueError(f"找不到模型 {name}。")

        if action_lower == "remove":
            target_tag = str(target.java.tag())
            current_tag = None
            if MODEL is not None:
                try:
                    current_tag = str(MODEL.java.tag())
                except Exception:
                    current_tag = None
            was_current = current_tag == target_tag
            client.remove(target)
            if was_current:
                MODEL = None
            _refresh_state()
            if was_current:
                remaining = client.models()
                if remaining:
                    MODEL = remaining[0]
                    _refresh_state()
            return {"removed": name, "current": None if MODEL is None else MODEL.name()}

        if action_lower == "rename":
            if not new_name:
                raise ValueError("rename 需要 new_name。")
            target.rename(new_name)
            _refresh_state()
            return {"renamed": new_name}

        raise ValueError(f"未知 action：{action}，可用：list/remove/rename/clear_data")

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


@mcp.tool(
    description=(
        "读取或设置全局参数。values 为 {名称: 值} 字典时设置参数（值可带单位，"
        "如 '200[A]'、'1.5[mm]'），并返回设置后的全部参数；values 为空时只读取。"
        "evaluate=true 时返回数值（带单位换算到 SI）。"
    )
)
def comsol_params(values: dict[str, str] | None = None, evaluate: bool = False) -> str:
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


@mcp.tool(
    description=(
        "网格工具。action=list 查看特征树和统计；build 生成网格；size 设置全局尺寸"
        "（level 1-9，1 最细 9 最粗；或用 properties 自定义 hmax/hmin/hgrad/hcurve）；"
        "add 添加网格特征（FreeTri/FreeQuad/Map/Sweep/BndLayer/Size/Distribution/Refine/Import）；"
        "update 改属性或选择；remove 删除；stats 只看统计和质量。"
        "局部细化：add feature_type=Size，selection 传实体编号，entity_dim 传维度；"
        "边界层：先 add BndLayer，再 add BndLayerProp 且 parent 指向 BndLayer 的 tag。"
        "Sweep 的源面要传 selection_name='sourceface' 和 entity_dim=2（3D），"
        "层数用 parent=swe 的 Distribution 特征设置 numelem。"
        "Size/Distribution 会自动排到网格操作之前。结果含单元数、顶点数、最小/平均质量。"
    )
)
def comsol_mesh(
    action: str = "build",
    component: str = "",
    mesh: str = "",
    size: int = 0,
    level: int = 0,
    tag: str = "",
    feature_type: str = "",
    properties: dict | None = None,
    selection: list[int] | None = None,
    entity_dim: int = 0,
    parent: str = "",
    selection_name: str = "",
) -> str:
    def job():
        model = _need_model()
        j = model.java
        ctag = component or _first_component(j)
        comp = j.modelNode(ctag)
        if not _tags(comp.mesh()):
            comp.mesh().create("mesh1")
        mtag = mesh or _tags(comp.mesh())[0]
        m = comp.mesh(mtag)
        action_lower = action.lower()
        geom_tag = _tags(comp.geom())[0] if _tags(comp.geom()) else "geom1"
        level_value = int(level or size or 0)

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
            feats = _tags(m.feature())
            if "size" not in feats:
                raise RuntimeError("找不到默认尺寸特征 size，先 build 一次。")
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
                    grid_types = {"FreeTri", "FreeQuad", "FreeTet", "FreeHex", "Map", "Sweep", "BndLayer"}
                    idx = len(_tags(m.feature()))
                    for i, t in enumerate(_tags(m.feature())):
                        if str(m.feature(t).getType()) in grid_types:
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
                m.autoMeshSize(level_value)
            t0 = time.time()
            m.run()
            return {
                "component": ctag,
                "mesh": mtag,
                "level": level_value or None,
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


@mcp.tool(
    description=(
        "研究（study）工具。action=list 列出研究和求解步骤；create 新建研究"
        "（study_type: Stationary/Transient/Eigenfrequency/Frequency，properties 写 step 属性，"
        "如 {'tlist':'range(0,1,10)'}）；add_step 给已有研究加步骤；"
        "set 修改 study 或 step 属性；remove 删除研究。"
        "创建后用 comsol_solve 运行。"
    )
)
def comsol_study(
    action: str = "list",
    study: str = "",
    study_type: str = "Stationary",
    step: str = "",
    properties: dict | None = None,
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
            st.label(tag)
            feat = st.create(step_tag, step_type)
            _set_props(feat, properties)
            return {
                "created": tag,
                "step": step_tag,
                "step_type": step_type,
                "properties_set": list(properties or {}),
                "study": _study_info(j, tag),
            }

        if action_lower == "add_step":
            if not study:
                raise ValueError("add_step 需要 study。")
            step_type = _resolve_step_type(study_type)
            step_tag = step or _study_step(step_type)
            if step_tag in _tags(j.study(study).feature()):
                raise ValueError(f"研究 {study} 已有步骤 {step_tag}。")
            feat = j.study(study).create(step_tag, step_type)
            _set_props(feat, properties)
            return {"study": study, "step": step_tag, "step_type": step_type}

        if action_lower in ("set", "update"):
            if not study:
                raise ValueError("set 需要 study。")
            node = j.study(study).feature(step) if step else j.study(study)
            _set_props(node, properties)
            return {
                "study": study,
                "step": step or None,
                "properties_set": list(properties or {}),
                "study_info": _study_info(j, study),
            }

        if action_lower in ("remove", "delete"):
            if not study:
                raise ValueError("remove 需要 study。")
            j.study().remove(study)
            return {"removed": study}

        raise ValueError(
            f"未知 action：{action}，可用：list/create/add_step/set/remove"
        )

    try:
        return _json(WORKER.call(job, timeout=300, operation="study"))
    except Exception as exc:
        _set(last_error=str(exc))
        return _json(_error_payload(exc))


@mcp.tool(
    description=(
        "运行研究（求解）。study 为空时用第一个研究。返回 study/elapsed_s/solutions_count/datasets"
        "（每个数据集的 tag、label、has_data，直接用作 comsol_eval/comsol_export 的 dataset）。"
        "background=true 时立即返回 job_id，求解在后台进行，之后用 comsol_status 查看 "
        "job_status/耗时/结果；只有 status 可以在求解期间调用，其他修改类工具会快速返回 MODEL_BUSY。"
    )
)
def comsol_solve(study: str = "", background: bool = False) -> str:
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
                    "结果在 datasets 里：用 tag（如 dset3）或 label 作为 comsol_eval / "
                    "comsol_export / comsol_plot 的 dataset；has_data=false 的数据集需要重算。"
                ),
            }
        except BaseException as exc:
            _finish_job(job_id, False, error=str(exc))
            raise
        _finish_job(job_id, True, result=result)
        return result

    try:
        if not background:
            return _json(WORKER.call(run_solve, timeout=7200, operation="solve", solve_id=job_id))
        task_id = WORKER.submit(run_solve, operation="solve", solve_id=job_id)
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


@mcp.tool(
    description=(
        "对表达式求值并给出统计量（min/max/mean/size）。expression 例如 'T'、"
        "'es.normE'、'solid.mises'；unit 可选，如 'degC'。dataset 支持标签或名称（dset3 等，"
        "见 comsol_datasets 或 comsol_solve 的 datasets），留空用默认。数据集未计算或数据被清除时"
        "返回 NO_SOLUTION_DATA。复数按模统计，标量保留实部和虚部。"
    )
)
def comsol_eval(expression: str, unit: str = "", dataset: str = "") -> str:
    def job():
        model = _need_model()
        if not (_safe(model.solutions) or []):
            raise RuntimeError("模型还没有求解结果，先运行 comsol_solve。")
        options = evaluate_options(model, dataset, unit)
        data = _evaluate(model, expression, dataset, **options)
        return {
            "expression": expression,
            "unit": unit or None,
            "dataset": dataset or None,
            **summarize(data),
        }

    try:
        return _json(WORKER.call(job, timeout=300, operation="eval"))
    except Exception as exc:
        return _json(_error_payload(exc))


@mcp.tool(
    description=(
        "画结果图并导出 PNG。expression 例如 'T'；unit 如 'degC'；title 为图标题。"
        "自动按模型维度创建 1D 线图或 2D/3D 表面图；1D 的 x 轴用 x 坐标，"
        "参数化扫描可传 dataset='dset2' 显示多条曲线；file 为空时输出到 out/。"
    )
)
def comsol_plot(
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
            if dataset:
                pg.set("data", dataset)
            pg.run()
            curves = _safe(lambda: int(line.getInt("linecount")))
        else:
            surf = pg.create("surf1", "Surface")
            surf.set("expr", expression)
            if unit:
                surf.set("unit", unit)
            if dataset:
                pg.set("data", dataset)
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
            "dataset": dataset or None,
            "plot_group": pg_tag,
            "image": str(target),
            "exists": target.exists(),
            "size_bytes": target.stat().st_size if target.exists() else None,
        }

    try:
        return _json(WORKER.call(job, timeout=600))
    except Exception as exc:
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


@mcp.tool(
    description=(
        "生成当前模型的 Markdown 报告 + 结果图，适合课程报告/存档。"
        "包含参数、几何、材料、物理场、网格、研究、验证 issues/warnings/next_steps，"
        "以及指定表达式的 min/max/mean；expressions 为空时按物理场选标准表达式。"
        "file 为空时写到 out/report_<model>_<timestamp>.md。"
    )
)
def comsol_report(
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
                    comsol_plot(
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
        return _json(WORKER.call(job, timeout=600, operation="report"))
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


@mcp.tool(
    description=(
        "导出 CSV。dataset 可填标签或名称（dset3 等，见 comsol_datasets / comsol_solve 的 datasets）。"
        "复数拆为实部和虚部。axis_expression 留空时尝试空间坐标；扫频填 freq、单参数扫描填参数名"
        "（如 la），轴值用 SI 单位，形状必须匹配。数据集未计算/数据被清除时返回 NO_SOLUTION_DATA。"
    )
)
def comsol_export(
    expression: str, file: str, unit: str = "", dataset: str = "", axis_expression: str = ""
) -> str:
    def job():
        model = _need_model()
        options = evaluate_options(model, dataset, unit)
        data = np.asarray(_evaluate(model, expression, dataset, **options))
        if not data.size:
            raise ValueError("表达式求值为空，未导出。")
        options.pop("unit", None)
        coords = {}
        skipped = []
        for axis in ([axis_expression] if axis_expression else ["x", "y", "z"]):
            try:
                values = np.real_if_close(
                    np.asarray(_evaluate(model, axis, dataset, **options))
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
            "dataset": dataset or None,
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


# --------------------------------------------------------------------------
# Python / Java API 逃生舱
# --------------------------------------------------------------------------


@mcp.tool(
    description=(
        "在当前 COMSOL 会话里执行 Python 代码（COMSOL Java API 逃生舱）。"
        "可用变量：model(mph Model)、java(model.java，com.comsol.model.Model)、"
        "client、mph、np、json。最后一行若是表达式会作为返回值。"
        "示例：java.modelNode('comp1').physics().create('ht','HeatTransfer','geom1')"
    )
)
def comsol_python(code: str) -> str:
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
        tree = ast.parse(code)
        last = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last = ast.Expression(tree.body.pop().value)
        exec(compile(tree, "<comsol_python>", "exec"), env)  # noqa: S102
        if last is not None:
            value = eval(compile(last, "<comsol_python>", "eval"), env)
            return {"result": _serialize(value)}
        return {"result": None}

    try:
        result = WORKER.call(job, timeout=3600)
        WORKER.call(_refresh_state, timeout=60)
        return _json(result)
    except Exception as exc:
        _set(last_error=str(exc))
        return _json({"error": str(exc), "traceback": traceback.format_exc()})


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


@mcp.tool(
    description=(
        "启动 COMSOL Desktop 并连接当前后端 server（client-server 模式），"
        "让用户能在图形界面里实时看到同一模型。open_file 可选，启动后打开该 .mph。"
        "注意：会弹出 Connect to Server 窗口，需要用户点一下 Connect。"
    )
)
def comsol_desktop(open_file: str = "") -> str:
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


@mcp.tool(
    description=(
        "截取 COMSOL Desktop 窗口为 PNG，让 AI 看到用户当前的界面和模型。"
        "file 为空时输出到 out/ 目录。窗口未找到时返回错误。"
    )
)
def comsol_screenshot(file: str = "") -> str:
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

    win32gui.EnumWindows(callback, None)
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
    return comsol_status()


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
