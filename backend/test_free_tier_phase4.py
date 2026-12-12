"""
Phase 4 — zero-cost deployment (Render Free: 512 MB RAM, 0.1 CPU, ephemeral disk; Neon Free).

  * restart recovery: after a restart on an empty disk, jobs whose files are gone are closed
    (no dangling downloads, storage quota released); interrupted work is marked as such;
  * one global limit on concurrently running heavy jobs (analysis, ZIP export, conversion);
  * database pool sizing from the environment (min 0 lets Neon scale to zero);
  * conversion children run native libraries single-threaded (a container that reports many
    CPUs otherwise exhausts the address-space cap), and LibreOffice may use the whole sandbox
    time limit on a slow CPU instead of a fixed 120 s.

In-memory databases and a throw-away storage folder only (see test_cloud_phase3).
"""

from __future__ import annotations

import os
import shutil
import threading
import time
import unittest
from unittest.mock import patch

from pathlib import Path

from auth.db import pool_sizes
from cloud import sandbox
from conversion import conversion_service
from cloud.config import load_cloud_settings
from test_cloud_phase3 import CloudPhase3Base


class RestartRecoveryTests(CloudPhase3Base):
    def test_jobs_are_closed_or_marked_after_a_restart_on_an_empty_disk(self) -> None:
        a, uid = self.alice, self.alice["id"]
        kept = self.create(a, "organizer")["job_id"]
        self.upload(a, kept, "a.txt", b"a" * 100)
        lost = self.create(a, "organizer")["job_id"]
        self.upload(a, lost, "b.txt", b"b" * 5000)
        converting = self.create(a, "converter")["job_id"]
        self.upload(a, converting, "c.txt", b"c")
        exporting = self.create(a, "organizer")["job_id"]
        self.upload(a, exporting, "d.txt", b"d")
        repo, now = self.svc.repo, self.cloud_clock()
        repo.update_job(job_id=converting, user_id=uid, now=now, status="PROCESSING")
        repo.update_job(job_id=exporting, user_id=uid, now=now, status="EXPORTING")
        bytes_before = repo.stored_bytes()

        # The instance restarted on a fresh disk: this job's folder no longer exists.
        shutil.rmtree(self.svc.storage.job_dir(uid, lost))
        self.assertEqual(self.svc.recover_after_restart(), 3)

        j = self.job(a, lost)
        self.assertEqual((j["status"], j["files_available"]), ("EXPIRED", False))
        self.assertIn("server restarted", j["phase_label"])
        self.assertEqual(j["inputs"], [])
        self.assertEqual(repo.stored_bytes(), bytes_before - 5000)  # quota released
        self.assertEqual(self.put(a, lost, "again.txt", b"x").status_code, 410)

        j = self.job(a, converting)
        self.assertEqual(j["status"], "FAILED")
        self.assertIn("restarted", j["error_message"])
        j = self.job(a, exporting)
        self.assertEqual(j["status"], "READY")  # its analysis is still valid; export can be retried
        self.assertIn("restarted", j["error_message"])
        j = self.job(a, kept)
        self.assertEqual((j["status"], j["file_count"]), ("UPLOADING", 1))  # untouched

        # Nothing left to do on the next start; other users' jobs are never touched by name.
        self.assertEqual(self.svc.recover_after_restart(), 0)

    def test_other_users_jobs_stay_isolated(self) -> None:
        b1 = self.create(self.bob, "organizer")["job_id"]
        self.upload(self.bob, b1, "bob.txt", b"bob")
        self.svc.recover_after_restart()
        self.assertEqual(self.job(self.bob, b1)["file_count"], 1)
        self.assertEqual(self.alice["client"].get(f"/api/cloud/jobs/{b1}").status_code, 404)


class ConcurrencyLimitTests(CloudPhase3Base):
    def test_heavy_jobs_run_one_at_a_time(self) -> None:
        svc = self._make_service(max_concurrent_jobs=1)
        svc._run_inline = False
        running, peak, lock = [0], [0], threading.Lock()
        release = threading.Event()
        done = []

        def work() -> None:
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            release.wait(5)
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            done.append(1)

        for i in range(3):
            svc._spawn(f"w{i}", work)
        time.sleep(0.3)
        self.assertEqual(running[0], 1)  # the other two wait for the slot
        release.set()
        deadline = time.time() + 10
        while len(done) < 3 and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(done), 3)
        self.assertEqual(peak[0], 1)

    def test_setting(self) -> None:
        with patch.dict(os.environ, {"TASKPILOT_CLOUD_MAX_CONCURRENT_JOBS": "1"}):
            cfg = load_cloud_settings(max_file_bytes=1, max_batch_bytes=1, database_url=None, auth_sqlite_path=None)
        self.assertEqual(cfg.max_concurrent_jobs, 1)
        with patch.dict(os.environ, {"TASKPILOT_CLOUD_MAX_CONCURRENT_JOBS": ""}):
            cfg = load_cloud_settings(max_file_bytes=1, max_batch_bytes=1, database_url=None, auth_sqlite_path=None)
        self.assertEqual(cfg.max_concurrent_jobs, 2)


class PoolSizeTests(unittest.TestCase):
    def test_defaults_and_free_tier_values(self) -> None:
        with patch.dict(os.environ, {"TASKPILOT_DB_POOL_MIN_SIZE": "", "TASKPILOT_DB_POOL_MAX_SIZE": ""}):
            self.assertEqual(pool_sizes(), (1, 8))
        with patch.dict(os.environ, {"TASKPILOT_DB_POOL_MIN_SIZE": "0", "TASKPILOT_DB_POOL_MAX_SIZE": "4"}):
            self.assertEqual(pool_sizes(), (0, 4))
        with patch.dict(os.environ, {"TASKPILOT_DB_POOL_MIN_SIZE": "-3", "TASKPILOT_DB_POOL_MAX_SIZE": "x"}):
            self.assertEqual(pool_sizes(), (0, 8))
        with patch.dict(os.environ, {"TASKPILOT_DB_POOL_MIN_SIZE": "6", "TASKPILOT_DB_POOL_MAX_SIZE": "2"}):
            self.assertEqual(pool_sizes(), (6, 6))  # never below the minimum


class ConversionChildTests(unittest.TestCase):
    def test_native_thread_pools_are_single_threaded(self) -> None:
        dirs = {name: Path("unused") / name for name in ("home", "tmp", "lo-profile")}
        hostile = {name: "64" for name in sandbox._SINGLE_THREAD_ENV}
        with patch.dict(os.environ, hostile):
            env = sandbox.child_environment(dirs, sandbox.SandboxLimits(timeout_seconds=300, max_memory_mb=2048))
        for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OPENCV_FOR_THREADS_NUM"):
            self.assertEqual(env[name], "1", name)
        # The existing limits are unchanged.
        self.assertEqual(env["TASKPILOT_SANDBOX_MAX_MEMORY_MB"], "2048")
        self.assertEqual(env["TASKPILOT_SANDBOX_CPU_SECONDS"], "305")

    def test_libreoffice_timeout_follows_the_sandbox(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TASKPILOT_SANDBOX_CPU_SECONDS", None)
            self.assertEqual(conversion_service._soffice_timeout(), 120)   # desktop default
        for value, expected in (("305", 305), ("60", 120), ("junk", 120), ("", 120)):
            with patch.dict(os.environ, {"TASKPILOT_SANDBOX_CPU_SECONDS": value}):
                self.assertEqual(conversion_service._soffice_timeout(), expected, value)


if __name__ == "__main__":
    unittest.main()
