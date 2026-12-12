"""
Phase 3 — cloud job store on a DISPOSABLE PostgreSQL 18 cluster.

A throw-away cluster is created in a temporary directory, migration 001 (auth) and 002
(cloud jobs) are applied, the repository and the full CloudService are exercised against
it (owner-scoped reads, cascade on user deletion, expiry, an organizer and a converter
job end to end), then 002's rollback is checked and the cluster is destroyed.

NEVER connects to any other PostgreSQL database.
"""

from __future__ import annotations

import asyncio
import io
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

from auth.db import PostgresAuthRepository
from cloud.config import CloudSettings
from cloud.repository import CloudJobRepository
from cloud.service import CloudService

# Windows: the local PostgreSQL 18 install; Linux (Docker test image): TASKPILOT_PG_BIN.
PG18_BIN = Path(os.environ.get("TASKPILOT_PG_BIN") or r"C:\Program Files\PostgreSQL\18\bin")
_EXE = ".exe" if os.name == "nt" else ""
# Linux: keep the server's Unix socket inside the throw-away cluster folder.
def _socket_opt(pg_dir: str) -> str:
    return "" if os.name == "nt" else f" -k {pg_dir}"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


async def _chunks(data: bytes):
    yield data


class CloudPostgresPhase3Tests(unittest.TestCase):
    _pg_dir = None
    _dsn = None

    @classmethod
    def setUpClass(cls) -> None:
        initdb, pg_ctl = PG18_BIN / f"initdb{_EXE}", PG18_BIN / f"pg_ctl{_EXE}"
        if not initdb.is_file() or not pg_ctl.is_file():
            raise unittest.SkipTest("PostgreSQL 18 binaries not installed")
        cls._pg_dir = tempfile.mkdtemp(prefix="tp_phase3_pg_")
        port = _free_port()
        subprocess.run([str(initdb), "-D", cls._pg_dir, "-U", "postgres", "-A", "trust", "--encoding=UTF8"],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            # (Windows) never PIPE pg_ctl start output: the server inherits the handle
            subprocess.run([str(pg_ctl), "-D", cls._pg_dir, "-l", str(Path(cls._pg_dir) / "pg.log"),
                            "-o", f"-p {port} -h 127.0.0.1" + _socket_opt(cls._pg_dir), "-w", "-t", "60", "start"],
                           check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=90)
            with psycopg.connect(f"postgresql://postgres@127.0.0.1:{port}/postgres", autocommit=True,
                                 connect_timeout=10) as conn:
                conn.execute("CREATE DATABASE taskpilot_cloud_test")
            cls._dsn = f"postgresql://postgres@127.0.0.1:{port}/taskpilot_cloud_test"
            auth_repo = PostgresAuthRepository(cls._dsn, min_size=1, max_size=2)
            auth_repo.apply_migrations()
            auth_repo.close()
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        pg_ctl = PG18_BIN / f"pg_ctl{_EXE}"
        if cls._pg_dir and pg_ctl.is_file():
            subprocess.run([str(pg_ctl), "-D", cls._pg_dir, "stop", "-m", "immediate"], check=False,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            shutil.rmtree(cls._pg_dir, ignore_errors=True)

    def setUp(self) -> None:
        self.assertIn("127.0.0.1", self._dsn)
        self.repo = CloudJobRepository(database_url=self._dsn)
        self.addCleanup(self.repo.close)
        self.repo.run_rollback_002_for_testing()
        self.assertEqual(self.repo.apply_migrations(), ["002_cloud_jobs"])
        self.assertEqual(self.repo.apply_migrations(), [])  # idempotent
        self.tmp = Path(tempfile.mkdtemp(prefix="tp_phase3_pgjobs_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.clock = _Clock()
        self.svc = CloudService(settings=CloudSettings(
            storage_root=self.tmp, job_ttl_seconds=3600, sweep_interval_seconds=600, max_file_bytes=100 * 1024,
            max_batch_bytes=250 * 1024, max_files_per_job=50, max_active_jobs_per_user=5, sqlite_path=None,
            database_url=self._dsn), repo=self.repo, now_fn=self.clock, run_inline=True)
        self.alice, self.bob = self._user("alice"), self._user("bob")

    def _user(self, name: str) -> str:
        uid = str(uuid.uuid4())
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO users (id, email, email_normalized, full_name, email_verified_at, terms_version, "
                "terms_accepted_at, privacy_version, privacy_accepted_at) VALUES (%s, %s, %s, %s, NOW(), 'v1', NOW(), 'v1', NOW())",
                (uid, f"{name}-{uid[:8]}@example.com", f"{name}-{uid[:8]}@example.com", name))
        return uid

    def _upload(self, user: str, job_id: str, name: str, data: bytes):
        return asyncio.run(self.svc.upload(user_id=user, job_id=job_id, raw_name=name, content_length=len(data),
                                           chunks=_chunks(data)))

    def test_organizer_job_end_to_end_and_owner_scoping(self) -> None:
        job = self.svc.create_job(user_id=self.alice, kind="organizer")
        jid = job["job_id"]
        self._upload(self.alice, jid, "a.txt", b"alpha")
        self._upload(self.alice, jid, "sub/a.txt", b"alpha")
        self._upload(self.alice, jid, "empty.txt", b"")
        self.svc.start_analysis(user_id=self.alice, job_id=jid)
        done = self.svc.get_job(user_id=self.alice, job_id=jid)
        self.assertEqual(done["status"], "READY")
        self.assertIsInstance(done["result"]["analysis"], dict)
        self.svc.start_export(user_id=self.alice, job_id=jid, approved_moves=[], approved_duplicates=[],
                              approved_empty_files=["empty.txt"])
        out = self.svc.public_job(self.svc.get_job(user_id=self.alice, job_id=jid))
        self.assertEqual(out["status"], "COMPLETED")
        self.assertEqual(len(out["outputs"]), 1)

        # Bob sees nothing of Alice's, by id or in lists
        self.assertIsNone(self.repo.get_job(job_id=jid, user_id=self.bob))
        self.assertEqual(self.repo.list_jobs(user_id=self.bob), [])
        self.assertIsNone(self.repo.get_file(file_id=out["outputs"][0]["file_id"], job_id=jid, user_id=self.bob))
        self.assertEqual(self.repo.update_job(job_id=jid, user_id=self.bob, now=self.clock(), status="DELETED"), 0)
        self.assertEqual(self.repo.delete_files(job_id=jid, user_id=self.bob), 0)
        self.assertEqual(self.svc.get_job(user_id=self.alice, job_id=jid)["status"], "COMPLETED")

    def test_converter_job_and_expiry(self) -> None:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (0, 128, 0)).save(buf, format="PNG")
        jid = self.svc.create_job(user_id=self.alice, kind="converter")["job_id"]
        self._upload(self.alice, jid, "green.png", buf.getvalue())
        self.svc.start_conversion(user_id=self.alice, job_id=jid, target_format="JPG", conversion_mode=None)
        job = self.svc.public_job(self.svc.get_job(user_id=self.alice, job_id=jid))
        self.assertEqual(job["status"], "COMPLETED")
        self.assertEqual([o["name"] for o in job["outputs"]], ["green.jpg"])

        self.clock.now += timedelta(hours=2)
        self.assertGreaterEqual(self.svc.sweep(), 1)
        gone = self.svc.get_job(user_id=self.alice, job_id=jid)
        self.assertEqual(gone["status"], "EXPIRED")
        self.assertIsNotNone(gone["purged_at"])
        self.assertEqual(self.repo.list_files(job_id=jid, user_id=self.alice), [])
        self.assertFalse((self.tmp / self.alice / jid).exists())

    def test_constraints_and_cascade(self) -> None:
        now = self.clock()
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.repo.create_job(job_id=str(uuid.uuid4()), user_id=self.alice, kind="shell", status="UPLOADING",
                                 phase_label="", params={}, expires_at=now, now=now)
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.repo.create_job(job_id=str(uuid.uuid4()), user_id=str(uuid.uuid4()), kind="organizer",
                                 status="UPLOADING", phase_label="", params={}, expires_at=now, now=now)
        jid = self.svc.create_job(user_id=self.bob, kind="organizer")["job_id"]
        self._upload(self.bob, jid, "b.txt", b"b")
        with self.assertRaises(psycopg.errors.UniqueViolation):
            self.repo.add_file(file_id=str(uuid.uuid4()), job_id=jid, user_id=self.bob, role="input",
                               display_name="b.txt", rel_path="b.txt", storage_key="input/b.txt", size_bytes=1,
                               sha256="0" * 64, now=now)
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            conn.execute("DELETE FROM users WHERE id = %s", (self.bob,))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cloud_jobs WHERE job_id = %s", (jid,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cloud_files WHERE job_id = %s", (jid,)).fetchone()[0], 0)

    def test_rollback_removes_only_the_cloud_tables(self) -> None:
        self.repo.run_rollback_002_for_testing()
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            tables = {r[0] for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'").fetchall()}
            versions = {r[0] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        self.assertNotIn("cloud_jobs", tables)
        self.assertNotIn("cloud_files", tables)
        self.assertIn("users", tables)
        self.assertEqual(versions, {"001_initial_auth"})
        self.assertEqual(self.repo.apply_migrations(), ["002_cloud_jobs"])


if __name__ == "__main__":
    unittest.main()
