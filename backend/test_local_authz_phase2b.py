"""
Phase 2B tests: per-user authorization and data isolation on the local desktop API.

Two real desktop users (in-memory auth service, mock email, network blocked) use the
real FastAPI app. Every database is a temporary file; every file operation happens on
synthetic files inside a temporary folder. No native dialog or Explorer endpoint is
ever executed (their protection is verified structurally and by rejected requests that
stop before the handler runs).
"""

from __future__ import annotations

import os
import sqlite3
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import re

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import conversion.conversion_service as conv_mod  # noqa: E402
import organizer.history as history_mod  # noqa: E402
import main  # noqa: E402
import organizer.execution_jobs as exec_jobs_mod  # noqa: E402
from conversion.conversion_routes import router as conversion_router  # noqa: E402
from local_data.authz import ENFORCE_ENV, UNSCOPED, OwnerScope  # noqa: E402
from local_data.identity import ACCESS, LocalIdentity, local_identity_override  # noqa: E402
from organizer.auth import get_auth_token  # noqa: E402
from organizer.history import find_existing_job_by_fingerprint  # noqa: E402
from organizer.router import router as organizer_router  # noqa: E402
from organizer.schemas import ApproveMoveItem, NormalOrganizationExecuteRequest  # noqa: E402
from test_local_data_phase2a import (  # noqa: E402
    NOW,
    _AuthMixin,
    _TempDbMixin,
    make_old_conversions,
    make_old_history,
    query,
)

EXEMPT = {"/organizer/auth-token"}


class _IsolationBase(_AuthMixin, _TempDbMixin, unittest.TestCase):
    enforce = True

    def setUp(self) -> None:
        self._setup_dbs()
        self._setup_auth()
        env = patch.dict(os.environ, {ENFORCE_ENV: "enforce"} if self.enforce else {})
        env.start()
        self.addCleanup(env.stop)
        if not self.enforce:
            os.environ.pop(ENFORCE_ENV, None)
        make_old_history(self.history_db, sessions=2, records_per_session=2, jobs=1)
        make_old_conversions(self.conv_db, jobs=1, history=1)
        history_mod.init_db(self.history_db)  # Phase 2A migration (as the app does on first use)
        conv_mod._get_conv_db(self.conv_db).close()
        self.root = os.path.join(self.base, "work")
        os.makedirs(self.root)
        self.alice = self.desktop_session("alice@example.com")
        self.bob = self.desktop_session("bob@example.com")
        self.token = get_auth_token()

    # ── helpers ──
    def h(self, who: dict | None = None, *, lease: bool = False, token: bool = True) -> dict:
        headers = {"X-TaskPilot-Token": self.token} if token else {}
        if who is not None:
            headers["Authorization"] = f"Bearer {who['desktop_offline_lease' if lease else 'access_jwt']}"
        return headers

    def uid(self, who: dict) -> str:
        return who["user"]["id"]

    def make_file(self, name: str, data: bytes = b"%PDF-1.4 synthetic") -> str:
        p = os.path.join(self.root, name)
        Path(p).write_bytes(data)
        return p

    def execute(self, who: dict, name: str) -> tuple:
        p = self.make_file(f"{name}.pdf", f"%PDF-1.4 {name}".encode())
        r = self.client.post("/organizer/execute", headers=self.h(who), json={
            "folder_path": self.root,
            "approved_moves": [{"original_path": p, "category": "PDFs", "expected_size_bytes": os.path.getsize(p)}],
        })
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "COMPLETED")
        return r.json()["session_id"], p

    def wait_job(self, who: dict, job_id: str) -> dict:
        deadline = time.time() + 20
        while time.time() < deadline:
            r = self.client.get(f"/organizer/execute-jobs/{job_id}", headers=self.h(who))
            self.assertEqual(r.status_code, 200, r.text)
            if r.json()["status"] != "RUNNING":
                return r.json()
            time.sleep(0.05)
        self.fail("job did not finish")

    def owner_of_session(self, sid: str):
        return query(self.history_db, "SELECT user_id FROM organization_sessions WHERE session_id = ?", (sid,))[0][0]


# ── 1. Every protected route needs a verified desktop identity ───────────────
class RouteCoverageTests(unittest.TestCase):
    def test_every_organizer_and_converter_route_answers_401_without_an_identity(self) -> None:
        """Every route of both routers, called the way the app serves it, with the local
        API token but no desktop identity. The dependency runs before any handler, so
        no dialog, scan or file operation can start."""
        client = TestClient(main.app)
        token = {"X-TaskPilot-Token": get_auth_token()}
        checked = []
        with patch.dict(os.environ, {ENFORCE_ENV: "enforce"}):
            for prefix, router in (("/organizer", organizer_router), ("", conversion_router)):
                for route in router.routes:
                    if not isinstance(route, APIRoute):
                        continue
                    path = re.sub(r"\{[^}]+\}", "x", prefix + route.path)
                    for method in route.methods:
                        r = client.request(method, path, headers=token, params={"path": "x"}, json={})
                        expected = 200 if path in EXEMPT else 401
                        self.assertEqual(r.status_code, expected, f"{method} {path}")
                        checked.append(path)
        self.assertGreaterEqual(len(set(checked)), 30)


class EnforcementTests(_IsolationBase):
    READS = [
        "/organizer/sessions", "/organizer/execute-jobs", "/organizer/quick-folders",
        "/organizer/sessions/legacy-session-0", "/organizer/execute-jobs/legacy-job-0",
        "/organizer/scan-jobs/scan-unknown", "/conversion/history", "/conversion/capabilities",
        "/conversion/jobs/legacy-conv-0",
    ]

    def test_no_identity_means_401_even_with_the_local_api_token(self) -> None:
        for path in self.READS:
            for headers in ({}, self.h(None)):
                r = self.client.get(path, headers=headers)
                self.assertEqual(r.status_code, 401, path)
        for path, body in (
            ("/organizer/rollback", {"session_id": "legacy-session-0"}),
            ("/organizer/rollback-jobs", {"session_id": "legacy-session-0"}),
            ("/organizer/execute-jobs/legacy-job-0/resume", None),
            ("/organizer/scan", {"folder_path": self.root}),
            ("/organizer/scan-jobs", {"folder_path": self.root}),
            ("/conversion/jobs/legacy-conv-0/cancel", None),
            # Native dialog and Explorer routes: rejected before the handler could run
            ("/organizer/select-folder", None),
            ("/conversion/select-files", None),
            ("/conversion/select-destination", None),
            ("/conversion/clipboard-files", None),
            ("/conversion/open-folder", {"folder_or_file_path": self.root}),
        ):
            r = self.client.post(path, headers=self.h(None), json=body)
            self.assertEqual(r.status_code, 401, path)
        self.assertEqual(self.owner_of_session("legacy-session-0"), None)

    def test_invalid_expired_or_revoked_credentials_are_rejected(self) -> None:
        for bad in ("garbage", self.alice["access_jwt"] + "x", self.alice["refresh_token"]):
            r = self.client.get("/organizer/sessions", headers={"Authorization": f"Bearer {bad}"})
            self.assertEqual(r.status_code, 401)
        self.client.post("/api/auth/desktop/logout", json={"refresh_token": self.alice["refresh_token"]})
        self.assertEqual(self.client.get("/organizer/sessions", headers=self.h(self.alice)).status_code, 401)

    def test_token_bootstrap_stays_open_and_mutations_still_need_the_local_api_token(self) -> None:
        self.assertEqual(self.client.get("/organizer/auth-token").status_code, 200)
        sid, _ = self.execute(self.alice, "a1")
        r = self.client.post("/organizer/rollback", headers=self.h(self.alice, token=False), json={"session_id": sid})
        self.assertEqual(r.status_code, 401)  # X-TaskPilot-Token is still required

    def test_offline_lease_is_a_valid_identity_for_the_same_user(self) -> None:
        sid, _ = self.execute(self.alice, "a1")
        r = self.client.get("/organizer/sessions", headers=self.h(self.alice, lease=True))
        self.assertEqual(r.status_code, 200)
        self.assertEqual([s["session_id"] for s in r.json()["sessions"]], [sid])

    def test_user_id_in_the_request_is_never_trusted(self) -> None:
        sid, _ = self.execute(self.alice, "a1")
        for path in (f"/organizer/sessions?user_id={self.uid(self.alice)}",
                     f"/organizer/sessions/{sid}?user_id={self.uid(self.alice)}"):
            r = self.client.get(path, headers={**self.h(self.bob), "X-TaskPilot-User": self.uid(self.alice)})
            if r.status_code == 200:
                self.assertEqual(r.json()["sessions"], [])
            else:
                self.assertEqual(r.status_code, 404)


# ── 2. Sessions, history and rollback ─────────────────────────────────────────
class SessionIsolationTests(_IsolationBase):
    def test_each_user_sees_only_their_own_sessions(self) -> None:
        a_sid, _ = self.execute(self.alice, "a1")
        b_sid, _ = self.execute(self.bob, "b1")
        self.assertEqual(self.owner_of_session(a_sid), self.uid(self.alice))
        self.assertEqual(self.owner_of_session(b_sid), self.uid(self.bob))
        a = self.client.get("/organizer/sessions", headers=self.h(self.alice)).json()["sessions"]
        b = self.client.get("/organizer/sessions", headers=self.h(self.bob)).json()["sessions"]
        self.assertEqual([s["session_id"] for s in a], [a_sid])  # legacy sessions hidden too
        self.assertEqual([s["session_id"] for s in b], [b_sid])

    def test_another_users_session_looks_exactly_like_a_missing_one(self) -> None:
        a_sid, _ = self.execute(self.alice, "a1")
        theirs = self.client.get(f"/organizer/sessions/{a_sid}", headers=self.h(self.bob))
        missing = self.client.get("/organizer/sessions/session-does-not-exist", headers=self.h(self.bob))
        legacy = self.client.get("/organizer/sessions/legacy-session-0", headers=self.h(self.bob))
        self.assertEqual((theirs.status_code, missing.status_code, legacy.status_code), (404, 404, 404))
        self.assertEqual(theirs.json(), missing.json())
        self.assertEqual(theirs.json(), legacy.json())
        self.assertNotIn(self.root, theirs.text)
        mine = self.client.get(f"/organizer/sessions/{a_sid}", headers=self.h(self.alice))
        self.assertEqual(mine.status_code, 200)
        self.assertEqual(len(mine.json()["records"]), 1)

    def test_rollback_of_another_users_session_is_refused_and_changes_nothing(self) -> None:
        a_sid, a_path = self.execute(self.alice, "a1")
        moved_to = query(self.history_db, "SELECT destination_path FROM operation_records WHERE session_id = ?", (a_sid,))[0][0]
        for path in ("/organizer/rollback", "/organizer/rollback-jobs", "/organizer/quarantine-recovery/preview"):
            r = self.client.post(path, headers=self.h(self.bob), json={"session_id": a_sid})
            self.assertEqual(r.status_code, 404, path)
        self.assertFalse(os.path.exists(a_path))
        self.assertTrue(os.path.exists(moved_to))
        self.assertEqual(query(self.history_db, "SELECT status FROM organization_sessions WHERE session_id = ?", (a_sid,))[0][0], "COMPLETED")
        # The owner can still roll back, with the usual integrity checks
        r = self.client.post("/organizer/rollback", headers=self.h(self.alice), json={"session_id": a_sid})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "ROLLED_BACK")
        self.assertTrue(os.path.exists(a_path))
        self.assertEqual(self.owner_of_session(a_sid), self.uid(self.alice))

    def test_legacy_records_are_hidden_until_explicitly_claimed(self) -> None:
        for who in (self.alice, self.bob):
            self.assertEqual(self.client.get("/organizer/sessions", headers=self.h(who)).json()["sessions"], [])
            self.assertEqual(self.client.post("/organizer/rollback", headers=self.h(who),
                                              json={"session_id": "legacy-session-0"}).status_code, 404)
        summary = self.client.get("/local-data/legacy", headers=self.h(self.alice)).json()
        expected = {k: summary["unclaimed"][k] for k in ("sessions", "execution_jobs", "conversion_jobs", "conversion_history")}
        r = self.client.post("/local-data/legacy/claim", headers=self.h(self.alice), json={"confirm": True, "expected": expected})
        self.assertEqual(r.status_code, 200, r.text)
        a = self.client.get("/organizer/sessions", headers=self.h(self.alice)).json()["sessions"]
        self.assertEqual(sorted(s["session_id"] for s in a), ["legacy-session-0", "legacy-session-1"])
        self.assertEqual(self.client.get("/organizer/sessions/legacy-session-0", headers=self.h(self.alice)).status_code, 200)
        self.assertEqual(self.client.get("/organizer/sessions", headers=self.h(self.bob)).json()["sessions"], [])
        self.assertEqual(self.client.get("/organizer/sessions/legacy-session-0", headers=self.h(self.bob)).status_code, 404)
        jobs = self.client.get("/organizer/execute-jobs", headers=self.h(self.alice)).json()
        self.assertEqual([j["job_id"] for j in jobs], ["legacy-job-0"])
        self.assertEqual(self.client.get("/organizer/execute-jobs", headers=self.h(self.bob)).json(), [])

    def test_stale_session_reconciliation_only_touches_the_callers_records(self) -> None:
        c = sqlite3.connect(self.history_db)
        try:
            c.execute("INSERT INTO organization_sessions (session_id, root_path, created_at, status, total_requested, "
                      "completed_count, skipped_count, failed_count, rolled_back_count, summary_json, user_id) "
                      "VALUES ('stale-bob', 'C:/x', ?, 'IN_PROGRESS', 1, 0, 0, 0, 0, '{}', ?)", (NOW, self.uid(self.bob)))
            c.commit()
        finally:
            c.close()
        self.client.get("/organizer/sessions", headers=self.h(self.alice))
        self.assertEqual(query(self.history_db, "SELECT status FROM organization_sessions WHERE session_id='stale-bob'")[0][0], "IN_PROGRESS")
        self.client.get("/organizer/sessions", headers=self.h(self.bob))
        self.assertNotEqual(query(self.history_db, "SELECT status FROM organization_sessions WHERE session_id='stale-bob'")[0][0], "IN_PROGRESS")


# ── 3. Background jobs ─────────────────────────────────────────────────────────
class JobIsolationTests(_IsolationBase):
    def start_org_job(self, who: dict, name: str) -> tuple:
        p = self.make_file(f"{name}.pdf", f"%PDF-1.4 {name}".encode())
        r = self.client.post("/organizer/execute-jobs/organization", headers=self.h(who), json={
            "folder_path": self.root,
            "approved_moves": [{"original_path": p, "category": "PDFs", "expected_size_bytes": os.path.getsize(p)}],
        })
        self.assertEqual(r.status_code, 200, r.text)
        return r.json(), p

    def test_execution_jobs_keep_their_owner_and_are_private(self) -> None:
        job, _ = self.start_org_job(self.alice, "a1")
        done = self.wait_job(self.alice, job["job_id"])
        self.assertEqual(done["status"], "COMPLETED")
        # The worker thread ran without a request context; ownership was kept anyway
        self.assertEqual(query(self.history_db, "SELECT user_id FROM execution_jobs WHERE job_id = ?", (job["job_id"],))[0][0], self.uid(self.alice))
        self.assertEqual(self.owner_of_session(job["session_id"]), self.uid(self.alice))
        self.assertEqual(exec_jobs_mod._EXEC_JOBS[job["job_id"]]["user_id"], self.uid(self.alice))

        theirs = self.client.get(f"/organizer/execute-jobs/{job['job_id']}", headers=self.h(self.bob))
        missing = self.client.get("/organizer/execute-jobs/exec-missing", headers=self.h(self.bob))
        self.assertEqual((theirs.status_code, missing.status_code), (404, 404))
        self.assertEqual(theirs.json(), missing.json())
        self.assertEqual(self.client.post(f"/organizer/execute-jobs/{job['job_id']}/resume", headers=self.h(self.bob)).status_code, 404)
        self.assertEqual(self.client.get("/organizer/execute-jobs", headers=self.h(self.bob)).json(), [])
        self.assertEqual([j["job_id"] for j in self.client.get("/organizer/execute-jobs", headers=self.h(self.alice)).json()], [job["job_id"]])

    def test_rollback_job_is_owned_by_the_session_owner_and_private(self) -> None:
        job, path = self.start_org_job(self.alice, "a1")
        self.wait_job(self.alice, job["job_id"])
        self.assertEqual(self.client.post("/organizer/rollback-jobs", headers=self.h(self.bob), json={"session_id": job["session_id"]}).status_code, 404)
        r = self.client.post("/organizer/rollback-jobs", headers=self.h(self.alice), json={"session_id": job["session_id"]})
        self.assertEqual(r.status_code, 200, r.text)
        rb = r.json()["job_id"]
        self.assertEqual(self.wait_job(self.alice, rb)["status"], "ROLLED_BACK")
        self.assertTrue(os.path.exists(path))
        self.assertEqual(query(self.history_db, "SELECT user_id FROM execution_jobs WHERE job_id = ?", (rb,))[0][0], self.uid(self.alice))
        self.assertEqual(self.client.get(f"/organizer/execute-jobs/{rb}", headers=self.h(self.bob)).status_code, 404)

    def test_duplicate_submission_check_never_returns_another_users_job(self) -> None:
        alice_scope = OwnerScope(True, self.uid(self.alice))
        bob_scope = OwnerScope(True, self.uid(self.bob))
        job, _ = self.start_org_job(self.alice, "a1")
        self.wait_job(self.alice, job["job_id"])
        fp = query(self.history_db, "SELECT request_fingerprint FROM execution_jobs WHERE job_id = ?", (job["job_id"],))[0][0]
        self.assertEqual(find_existing_job_by_fingerprint(fp, owner=alice_scope)["job_id"], job["job_id"])
        self.assertIsNone(find_existing_job_by_fingerprint(fp, owner=bob_scope))
        self.assertEqual(find_existing_job_by_fingerprint(fp, owner=UNSCOPED)["job_id"], job["job_id"])  # web mode unchanged

    def test_a_running_batch_of_another_user_is_not_handed_out(self) -> None:
        p = self.make_file("shared.pdf")
        req = NormalOrganizationExecuteRequest(folder_path=self.root, approved_moves=[
            ApproveMoveItem(original_path=p, category="PDFs", expected_size_bytes=os.path.getsize(p))])
        fp = exec_jobs_mod.compute_request_fingerprint(
            "NORMAL_ORGANIZATION", str(Path(self.root).resolve()),
            [f"{os.path.normcase(os.path.abspath(p))}::PDFs"])
        fake = {"job_id": "exec-alice-running", "job_type": "NORMAL_ORGANIZATION", "request_fingerprint": fp,
                "session_id": "s-alice", "user_id": self.uid(self.alice), "folder_path": self.root, "status": "RUNNING"}
        with exec_jobs_mod._EXEC_LOCK:
            exec_jobs_mod._EXEC_JOBS["exec-alice-running"] = fake
        self.addCleanup(exec_jobs_mod._EXEC_JOBS.pop, "exec-alice-running", None)
        with local_identity_override(LocalIdentity(self.uid(self.bob), ACCESS)):
            with self.assertRaises(ValueError) as ctx:
                exec_jobs_mod.start_normal_organization_job(req)
        self.assertNotIn("exec-alice-running", str(ctx.exception))
        with local_identity_override(LocalIdentity(self.uid(self.alice), ACCESS)):
            again = exec_jobs_mod.start_normal_organization_job(req)
        self.assertEqual((again.job_id, again.already_exists), ("exec-alice-running", True))
        self.assertTrue(os.path.exists(p))  # nothing ran

    def test_scan_jobs_are_private(self) -> None:
        self.make_file("s.pdf")
        r = self.client.post("/organizer/scan-jobs", headers=self.h(self.alice), json={"folder_path": self.root})
        self.assertEqual(r.status_code, 200, r.text)
        jid = r.json()["job_id"]
        self.assertEqual(self.client.get(f"/organizer/scan-jobs/{jid}", headers=self.h(self.alice)).status_code, 200)
        theirs = self.client.get(f"/organizer/scan-jobs/{jid}", headers=self.h(self.bob))
        self.assertEqual(theirs.status_code, 404)
        self.assertNotIn(self.root, theirs.text)


# ── 4. Converter ──────────────────────────────────────────────────────────────
class ConversionIsolationTests(_IsolationBase):
    def setUp(self) -> None:
        super().setUp()
        conv_mod._get_conv_db(self.conv_db).close()
        self.out_dir = os.path.join(self.base, "converted")
        os.makedirs(self.out_dir)
        self.a_out = os.path.join(self.out_dir, "alice.txt")
        self.b_out = os.path.join(self.out_dir, "bob.txt")
        self.other = os.path.join(self.base, "not_an_output.txt")
        for p, text in ((self.a_out, "alice output"), (self.b_out, "bob output"), (self.other, "private")):
            Path(p).write_text(text, encoding="utf-8")
        c = sqlite3.connect(self.conv_db)
        for job, owner, out in (("conv-a", self.uid(self.alice), self.a_out), ("conv-b", self.uid(self.bob), self.b_out)):
            c.execute("INSERT INTO conversion_jobs (job_id, status, target_format, destination_dir, total_files, "
                      "completed_count, failed_count, cancelled_count, progress_pct, phase_label, created_at, updated_at, "
                      "items_json, error_message, user_id) VALUES (?, 'COMPLETED', 'TXT', ?, 1, 1, 0, 0, 100, 'done', ?, ?, '[]', NULL, ?)",
                      (job, self.out_dir, NOW, NOW, owner))
            c.execute("INSERT INTO conversion_history (job_id, original_filename, original_path, source_format, target_format, "
                      "converted_at, status, output_path, output_dir, error_message, user_id) "
                      "VALUES (?, 'x.md', 'C:/x.md', 'MD', 'TXT', ?, 'COMPLETED', ?, ?, NULL, ?)",
                      (job, NOW, out, self.out_dir, owner))
        c.commit()
        c.close()

    def test_history_and_job_status_are_private(self) -> None:
        a = self.client.get("/conversion/history", headers=self.h(self.alice)).json()
        self.assertEqual([e["job_id"] for e in a], ["conv-a"])  # neither bob's nor legacy
        self.assertEqual(self.client.get("/conversion/jobs/conv-a", headers=self.h(self.alice)).status_code, 200)
        theirs = self.client.get("/conversion/jobs/conv-a", headers=self.h(self.bob))
        missing = self.client.get("/conversion/jobs/conv-missing", headers=self.h(self.bob))
        legacy = self.client.get("/conversion/jobs/legacy-conv-0", headers=self.h(self.bob))
        self.assertEqual((theirs.status_code, missing.status_code, legacy.status_code), (404, 404, 404))
        self.assertEqual(theirs.json(), missing.json())

    def test_cancel_of_another_users_running_job_is_refused(self) -> None:
        job = {"job_id": "conv-live", "user_id": self.uid(self.alice), "status": "PROCESSING", "cancel_requested": False,
               "target_format": "PDF", "destination_dir": self.out_dir, "total_files": 1, "completed_count": 0,
               "failed_count": 0, "cancelled_count": 0, "progress_pct": 10, "phase_label": "x",
               "created_at": NOW, "updated_at": NOW, "items": [], "error_message": None}
        with conv_mod._JOB_LOCK:
            conv_mod._CONVERSION_JOBS["conv-live"] = job
        self.addCleanup(conv_mod._CONVERSION_JOBS.pop, "conv-live", None)
        self.assertEqual(self.client.post("/conversion/jobs/conv-live/cancel", headers=self.h(self.bob)).status_code, 404)
        self.assertFalse(job["cancel_requested"])
        self.assertEqual(self.client.get("/conversion/jobs/conv-live", headers=self.h(self.bob)).status_code, 404)
        r = self.client.post("/conversion/jobs/conv-live/cancel", headers=self.h(self.alice))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(job["cancel_requested"])

    def test_output_files_are_served_only_to_their_owner(self) -> None:
        q = {"path": self.a_out}
        ok = self.client.get("/conversion/file", params=q, headers=self.h(self.alice))
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.content, b"alice output")
        self.assertEqual(self.client.get("/conversion/preview", params=q, headers=self.h(self.alice)).status_code, 200)
        for path in ("/conversion/file", "/conversion/preview", "/conversion/pdf-page"):
            theirs = self.client.get(path, params=q, headers=self.h(self.bob))
            self.assertEqual(theirs.status_code, 404, path)
            self.assertNotIn("alice output", theirs.text)
        # Any other file on disk is not served through the converter at all
        for who in (self.alice, self.bob):
            self.assertEqual(self.client.get("/conversion/file", params={"path": self.other}, headers=self.h(who)).status_code, 404)
        # Save As and Open folder: refused for someone else's output before anything runs
        r = self.client.post("/conversion/save-as", headers=self.h(self.bob),
                             json={"source_output_path": self.a_out, "destination_path": os.path.join(self.base, "copy.txt")})
        self.assertEqual(r.status_code, 404)
        self.assertFalse(os.path.exists(os.path.join(self.base, "copy.txt")))
        with patch.object(os, "startfile", create=True) as started:
            r = self.client.post("/conversion/open-folder", headers=self.h(self.bob), json={"folder_or_file_path": self.base})
            self.assertEqual(r.status_code, 404)
            started.assert_not_called()

    def test_owner_can_save_a_copy_of_their_output(self) -> None:
        dest = os.path.join(self.base, "copy.txt")
        r = self.client.post("/conversion/save-as", headers=self.h(self.alice),
                             json={"source_output_path": self.a_out, "destination_path": dest})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(Path(dest).read_text(encoding="utf-8"), "alice output")
        self.assertTrue(os.path.exists(self.a_out))


# ── 5. Web / development backend: unchanged ──────────────────────────────────
class NotEnforcedTests(_IsolationBase):
    enforce = False

    def test_without_the_launcher_flag_behaviour_is_unchanged(self) -> None:
        self.assertNotIn(ENFORCE_ENV, os.environ)
        r = self.client.get("/organizer/sessions")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sorted(s["session_id"] for s in r.json()["sessions"]), ["legacy-session-0", "legacy-session-1"])
        self.assertEqual(self.client.get("/organizer/sessions/legacy-session-0").status_code, 200)
        self.assertEqual(len(self.client.get("/conversion/history").json()), 1)
        # Records are still attributed when a desktop identity is present (Phase 2A)
        sid, _ = self.execute(self.alice, "a1")
        self.assertEqual(self.owner_of_session(sid), self.uid(self.alice))
        sid2, _ = self.execute(None, "anon")
        self.assertIsNone(self.owner_of_session(sid2))

    def test_other_values_of_the_flag_do_not_enforce(self) -> None:
        for value in ("", "off", "1", "true", "ENFORCE "):
            with patch.dict(os.environ, {ENFORCE_ENV: value}):
                expected = 401 if value.strip().lower() == "enforce" else 200
                self.assertEqual(self.client.get("/organizer/sessions").status_code, expected, value)


if __name__ == "__main__":
    unittest.main()
