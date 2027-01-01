"""在项目根目录运行 python -B -m unittest discover -s tests -p test_solve_jobs.py。"""

import json
import threading
import time
import unittest
from unittest.mock import Mock, patch

import comsol_mcp.server as s


class SolveJobs(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(s, "STATE", dict(s.STATE, busy=False, job=None)))
        self.model = Mock()
        self.model.java.study.return_value.tags.return_value = ["std1"]
        self.model.solutions.return_value = ["sol1"]
        self.enterContext(patch.object(s, "_need_model", return_value=self.model))
        self.release = threading.Event()
        self.addCleanup(self.wait_idle)
        self.addCleanup(self.release.set)

    def wait_idle(self):
        deadline = time.monotonic() + 3
        while s.WORKER.active():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)

    def test_background_errors_match_worker(self):
        self.model.java.study.return_value.run.side_effect = RuntimeError("failed run")
        ids = set()
        for tag, reason in [("bad", "bad"), ("std1", "failed run")]:
            reply = json.loads(s.comsol_solve(study=tag, background=True))
            self.wait_idle()
            ids.add(reply["job_id"])
            last = s.STATE["last_solve"]
            self.assertFalse(s.STATE["busy"])
            self.assertEqual(last["job_id"], reply["job_id"])
            self.assertIn(reason, last["error"])
            recent = s.WORKER.status()["recent_tasks"][0]
            self.assertEqual(recent["task_id"], reply["task_id"])
            self.assertEqual(recent["status"], "failed")
            self.assertEqual(recent["operation"], "comsol_solve")
        self.assertEqual(len(ids), 2)

    def test_busy_until_completion(self):
        self.model.java.study.return_value.run.side_effect = lambda: self.release.wait(3)
        reply = json.loads(s.comsol_solve(background=True))
        s._finish_job("stale", False, error="old")
        self.assertEqual(s.STATE["job"], reply["job_id"])
        self.assertEqual(json.loads(s.comsol_solve())["error_code"], "MODEL_BUSY")
        self.assertEqual(json.loads(s.comsol_stop(stop_server=False))["error_code"], "MODEL_BUSY")
        self.release.set()
        self.wait_idle()
        self.assertEqual(s.STATE["job_status"], "completed")
        result = json.loads(s.comsol_solve())
        self.assertEqual(result["study"], "std1")
        self.assertEqual(s.STATE["last_solve"]["result"], result)

    def test_pending_work_blocks_reservation(self):
        s.WORKER.submit(lambda: self.release.wait(3))
        self.assertEqual(json.loads(s.comsol_solve(background=True))["error_code"], "MODEL_BUSY")
        self.assertFalse(s.STATE["busy"])
        self.model.java.study.assert_not_called()

    def test_timeout_keeps_reservation(self):
        def delayed():
            self.release.wait(3)
            s._finish_job("delayed", True)

        with self.assertRaises(s.TaskTimeout):
            s.WORKER.call(delayed, timeout=0.01, solve_id="delayed")
        self.assertTrue(s.STATE["busy"])
        self.release.set()
        self.wait_idle()
        self.assertFalse(s.STATE["busy"])
