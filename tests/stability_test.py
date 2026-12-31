"""稳定性回归：worker 超时/背压、watchdog、busy 拒绝、保存安全、模型失效。

独立进程、随机端口，不影响正在运行的 COMSOL 会话。

    python tests/stability_test.py
"""

import json
import logging
import os
import sys
import tempfile
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HOME = Path(tempfile.mkdtemp(prefix="comsol-mcp-stability-"))
os.environ["COMSOL_MCP_HOME"] = str(HOME)
os.environ.setdefault("COMSOL_MCP_IDLE_TIMEOUT", "0")
os.environ.setdefault("COMSOL_MCP_LOG_MAX_BYTES", "1024")
os.environ.setdefault("COMSOL_MCP_LOG_BACKUPS", "2")

import comsol_mcp.server as s

FAILED = []


def call(tool, **kwargs):
    fn = getattr(s, tool)
    raw = fn(**kwargs)
    data = json.loads(raw)
    print(f"[{tool}] {json.dumps(data, ensure_ascii=False)[:400]}")
    return data


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"  {status}  {label} {detail}")
    if not condition:
        FAILED.append(label)


def test_pure_logic():
    print("\n== pure logic ==")
    # 日志文件不可写时应回退，而不是让 server 启动失败
    old_file = s.LOG_FILE
    for handler in list(s.log.handlers):
        s.log.removeHandler(handler)
        handler.close()
    s.LOG_FILE = Path("Z:/missing/comsol-mcp.log")
    try:
        fallback = s._install_log_handler()
        check("log failure falls back", isinstance(fallback, logging.NullHandler))
    finally:
        for handler in list(s.log.handlers):
            s.log.removeHandler(handler)
            handler.close()
        s.LOG_FILE = old_file
        s.LOG_HANDLER = s._install_log_handler()

    handlers = [
        h for h in s.log.handlers if isinstance(h, RotatingFileHandler)
    ]
    check("rotating log handler installed", len(handlers) == 1, str(handlers))
    if handlers:
        check(
            "log rotation config",
            handlers[0].maxBytes == s.LOG_MAX_BYTES
            and handlers[0].backupCount == s.LOG_BACKUPS,
            f"maxBytes={handlers[0].maxBytes} backups={handlers[0].backupCount}",
        )
    for _ in range(20):
        s.log.info("rotation probe %s", "x" * 200)
    rotated = sorted(p.name for p in s.LOG_DIR.glob("comsol-mcp.log*"))
    check("log rotation produced backup", len(rotated) >= 2, str(rotated))

    check("save code: locked", s._save_error_code(Exception("文件已被其他模型锁定")) == "SAVE_LOCKED")
    check(
        "save code: permission",
        s._save_error_code(PermissionError("Access is denied")) == "SAVE_PERMISSION_DENIED",
    )
    check("save code: disk", s._save_error_code(Exception("No space left")) == "SAVE_NO_SPACE")
    check("save code: fallback", s._save_error_code(RuntimeError("boom")) == "SAVE_FAILED")

    old_timeout = s.IDLE_TIMEOUT
    old_activity = s.LAST_ACTIVITY[0]
    try:
        s.IDLE_TIMEOUT = 10
        s.LAST_ACTIVITY[0] = time.time() - 100
        s.STATE["busy"] = False
        check("watchdog: idle exits", s._should_exit(time.time()) is True)
        s.STATE["busy"] = True
        check("watchdog: busy blocks exit", s._should_exit(time.time()) is False)
        s.STATE["busy"] = False
        s.LAST_ACTIVITY[0] = time.time()
        check("watchdog: recent activity blocks exit", s._should_exit(time.time()) is False)
    finally:
        s.IDLE_TIMEOUT = old_timeout
        s.LAST_ACTIVITY[0] = old_activity
        s.STATE["busy"] = False

    try:
        s.WORKER.call(lambda: time.sleep(1.2), timeout=0.2, operation="slow-probe")
    except s.TaskTimeout as exc:
        check("worker timeout has task id", bool(exc.task_id), exc.task_id)
    else:
        check("worker timeout raised", False)
    time.sleep(1.4)
    recent = s.WORKER.status()["recent_tasks"]
    finished = [t for t in recent if t["operation"] == "slow-probe"]
    check(
        "timed-out task still completes",
        bool(finished) and finished[0]["status"] == "succeeded",
        str(finished[:1]),
    )
    check(
        "error payload is structured",
        s._error_payload(s.TaskTimeout("t0001", "x", 1)).get("error_code") == "TASK_TIMEOUT",
    )

    # 队列背压：临时 Worker + 小容量，验证拒绝和恢复
    old_max = s.MAX_PENDING
    try:
        s.MAX_PENDING = 2
        probe = s.Worker()
        accepted = 0
        overloaded = False
        for _ in range(8):
            try:
                probe.submit(lambda: time.sleep(0.4), operation="queue-probe")
                accepted += 1
            except s.WorkerOverloaded:
                overloaded = True
                break
        check("queue backpressure rejects", overloaded, f"accepted={accepted}")
        deadline = time.time() + 10
        while probe.active() and time.time() < deadline:
            time.sleep(0.2)
        check("queue drains", probe.active() is False)
        after = probe.submit(lambda: None, operation="after-drain")
        check("queue recovers", bool(after), str(after))
    finally:
        s.MAX_PENDING = old_max


def test_comsol():
    print("\n== COMSOL lifecycle ==")
    st = call("comsol_session", action="status")
    check("status before start", st["connected"] is False)
    check("worker visible in status", "worker" in st)

    started = call("comsol_session", action="start", port=0, cores=2)
    check("server started", started.get("connected") is True, f"port={started.get('port')}")

    created = call("comsol_model", action="new", name="stability")
    check("model created", created.get("name") == "stability")

    geo = call(
        "comsol_geometry",
        action="create",
        dimension=2,
        tag="r1",
        feature_type="Rectangle",
        properties={"size": ["0.10", "0.06"], "pos": ["0", "0"]},
    )
    check("rectangle created", geo.get("created") == "r1")

    hole = call(
        "comsol_geometry",
        action="create",
        dimension=2,
        tag="c1",
        feature_type="Circle",
        properties={"r": "0.012", "pos": ["0.05", "0.03"]},
    )
    check("circle created", hole.get("created") == "c1")

    diff = call(
        "comsol_geometry",
        action="create",
        dimension=2,
        tag="dif1",
        feature_type="Difference",
        properties={"input": ["r1"], "input2": ["c1"]},
    )
    check("difference created", diff.get("created") == "dif1")
    run = call("comsol_geometry", action="run", dimension=2)
    check("geometry built", run.get("domains") == 1, str(run))

    mat = call("comsol_material", action="create", preset="copper")
    check("material created", mat.get("material") == "mat1")

    ht = call("comsol_physics", action="add_interface", physics_type="HeatTransfer", tag="ht")
    check("heat transfer added", ht.get("interface") == "ht")
    call(
        "comsol_physics",
        action="add_feature",
        physics="ht",
        feature_type="TemperatureBoundary",
        tag="temp1",
        selection=[1],
        properties={"T0": "373.15[K]"},
    )
    call(
        "comsol_physics",
        action="add_feature",
        physics="ht",
        feature_type="TemperatureBoundary",
        tag="temp2",
        selection=[2],
        properties={"T0": "293.15[K]"},
    )

    study = call("comsol_study", action="create", study="std1", study_type="Stationary")
    check("study created", study.get("created") == "std1", str(study.get("study")))
    listed = call("comsol_study", action="list")
    check("study listed", len(listed.get("studies", [])) == 1)

    mesh = call("comsol_mesh", action="build", level=5)
    check("mesh generated", (mesh.get("stats") or {}).get("elements", 0) > 0, str(mesh.get("stats")))

    bg = call("comsol_solve", background=True)
    check("background solve submitted", bg.get("submitted") is True, str(bg))
    job_id = bg.get("job_id")
    check("job id returned", bool(job_id), str(job_id))

    deadline = time.time() + 120
    status = call("comsol_session", action="status")
    while status.get("busy") and time.time() < deadline:
        time.sleep(1.0)
        status = call("comsol_session", action="status")
    check("solve finished", status.get("busy") is False, str(status.get("job_status")))
    check(
        "solve recorded",
        (status.get("last_solve") or {}).get("ok") is True,
        str(status.get("last_solve"))[:200],
    )

    # busy 拒绝：直接占用槽位，验证修改类调用在 2 秒内返回 MODEL_BUSY
    s.STATE["busy"] = True
    s.STATE["job"] = "manual-busy"
    s.STATE["job_started"] = time.time()
    try:
        t0 = time.time()
        blocked = call("comsol_mesh", action="stats")
        check("busy rejects quickly", blocked.get("error_code") == "MODEL_BUSY", f"{time.time()-t0:.2f}s")
        check("busy rejection is fast", time.time() - t0 < 2.0, f"{time.time()-t0:.2f}s")
    finally:
        s.STATE["busy"] = False
        s.STATE["job"] = None
        s.STATE["job_started"] = None

    ev = call("comsol_results", action="eval", expression="T", unit="degC")
    check("eval range", ev.get("max", 0) > ev.get("min", 0), f"{ev.get('min')}..{ev.get('max')}")

    target = HOME / "stable.mph"
    saved = call("comsol_model", action="save", path=str(target))
    check("saved", saved.get("ok") is True and target.exists(), str(saved))
    check("save_succeeded flag", saved.get("save_succeeded") is True)
    first_size = target.stat().st_size
    saved2 = call("comsol_model", action="save", path=str(target))
    check("second save ok", saved2.get("ok") is True)
    check("backup created", bool(saved2.get("backup")) and Path(saved2["backup"]).exists())
    check("backup flag", saved2.get("backup_created") is True)
    check("target still exists", target.exists() and target.stat().st_size > 0)
    check("backup size matches previous", Path(saved2["backup"]).stat().st_size == first_size)

    # 只读文件：无论 COMSOL 是否允许覆盖，都不能丢原文件或报假成功
    os.chmod(target, 0o444)
    locked = call("comsol_model", action="save", path=str(target), backup=False)
    check("readonly save keeps target", target.exists() and target.stat().st_size > 0)
    check(
        "readonly save reports structured result",
        locked.get("ok") is True or locked.get("error_code"),
        str(locked.get("error_code")),
    )
    check(
        "readonly classified",
        locked.get("ok") is True or locked.get("error_code") == "SAVE_PERMISSION_DENIED",
        str(locked.get("error_code")),
    )
    if locked.get("ok") is False:
        check("failed save marks integrity unverified", locked.get("original_integrity_verified") is False)
    os.chmod(target, 0o666)

    # 直接移除当前模型，模拟 Desktop 关闭模型；_need_model 应给出 MODEL_STALE
    try:
        s.CLIENT.remove(s.MODEL)
    except Exception as exc:
        print("  skip direct remove:", exc)
    stale = call("comsol_params")
    check(
        "stale model detected",
        "MODEL_STALE" in str(stale.get("error", "")),
        str(stale.get("error"))[:200],
    )

    print(f"\nwork dir: {HOME}")


def main():
    t0 = time.time()
    test_pure_logic()
    test_comsol()
    print(f"\nfinished in {time.time()-t0:.1f}s")
    if FAILED:
        print(f"\n{len(FAILED)} check(s) failed: {FAILED}")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        try:
            s.comsol_session(action="stop", stop_server=True)
        except Exception:
            pass
