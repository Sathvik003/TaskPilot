"""
Phase 3 — cloud file processing and web isolation.

Everything runs against in-memory databases and a throw-away storage folder under the
system temp directory, with synthetic files generated in memory. No real user file, real
database, signing key or network service is touched (email sending is blocked).
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import tempfile
import unittest
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient

import main
from auth.config import AuthSettings, load_auth_settings
from auth.crypto import EdDSAKeyManager
from auth.db import SQLiteAuthRepository
from auth.dependencies import set_auth_service_for_testing
from auth.email_service import MockEmailProvider
from auth.service import AuthService
from cloud import service as cloud_service
from cloud.config import CloudSettings
from cloud.repository import CloudJobRepository
from cloud.service import CloudService, relativize, unique_arc
from cloud.storage import JobStorage, UploadRejected, sanitize_rel_path

ORIGIN = "http://localhost:5174"
KB = 1024


class _Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: Any) -> None:
        self.now += timedelta(**kw)


class _NoGoogle:
    def verify_id_token(self, *a: Any, **k: Any) -> Any:  # pragma: no cover - never reached
        raise AssertionError("Google is not used in these tests")


def _auth_settings(**overrides: Any) -> AuthSettings:
    base = load_auth_settings()
    data = {f: getattr(base, f) for f in base.__dataclass_fields__}
    data.update({
        "env": "test", "runtime_mode": "cloud", "database_url": None, "email_mode": "mock",
        "resend_api_key": None, "resend_from_email": None, "gmail_smtp_user": None, "gmail_app_password": None,
        "google_client_id": "test-google-client-id.apps.googleusercontent.com",
        "google_client_secret": "test-google-client-secret",
        "google_redirect_uri": "http://127.0.0.1:8000/api/auth/google/callback",
        "otp_pepper": "test-otp-pepper-32bytes-0123456789abcdef",
        "csrf_secret": "test-csrf-secret-32bytes-0123456789abcdef",
        "oauth_state_secret": "test-oauth-state-secret-32bytes-0123456",
        "cookie_secure": False, "cookie_domain": None, "test_ephemeral_secrets": False,
    })
    data.update(overrides)
    return AuthSettings(**data)


def _png_bytes(color=(200, 30, 30), size=(8, 8)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class CloudPhase3Base(unittest.TestCase):
    MAX_FILE = 100 * KB
    MAX_BATCH = 250 * KB

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tp_cloud_p3_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.storage_root = self.tmp / "jobs"

        # auth (cloud mode, in-memory, mock email, network blocked)
        self.auth_clock = _Clock(datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc))
        self.auth_repo = SQLiteAuthRepository(":memory:")
        self.auth_repo.apply_migrations()
        self.email = MockEmailProvider()
        self.settings = _auth_settings()
        self.auth = AuthService(settings=self.settings, repo=self.auth_repo, email_provider=self.email,
                                key_manager=EdDSAKeyManager(self.settings), google_verifier=_NoGoogle(),
                                now_fn=self.auth_clock)
        set_auth_service_for_testing(self.auth)
        self.addCleanup(set_auth_service_for_testing, None)
        for target in ("auth.email_service.requests.post", "auth.email_service.smtplib.SMTP"):
            p = patch(target, side_effect=requests.ConnectionError("network blocked in tests"))
            p.start()
            self.addCleanup(p.stop)

        # cloud job service (in-memory job store, temp storage, workers inline)
        self.cloud_clock = _Clock(datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc))
        self.svc = self._make_service()
        cloud_service.set_cloud_service_for_testing(self.svc)
        self.addCleanup(cloud_service.set_cloud_service_for_testing, None)

        self.app = main.build_app(self.settings)
        self.alice = self._sign_in("alice.cloud@example.com")
        self.bob = self._sign_in("bob.cloud@example.com")

    def _make_service(self, **overrides: Any) -> CloudService:
        cfg = dict(storage_root=self.storage_root, job_ttl_seconds=3600, sweep_interval_seconds=600,
                   max_file_bytes=self.MAX_FILE, max_batch_bytes=self.MAX_BATCH, max_files_per_job=50,
                   max_active_jobs_per_user=5, sqlite_path=":memory:", database_url=None)
        cfg.update(overrides)
        repo = CloudJobRepository(sqlite_path=":memory:")
        repo.apply_migrations()
        self.addCleanup(repo.close)
        return CloudService(settings=CloudSettings(**cfg), repo=repo, now_fn=self.cloud_clock, run_inline=True)

    def _sign_in(self, email: str) -> Dict[str, Any]:
        client = TestClient(self.app)
        self.auth_clock.advance(seconds=self.settings.otp_cooldown_seconds + 1)
        start = client.post("/api/auth/register/start", json={"full_name": "Cloud Tester", "email": email,
                                                               "accepted_terms": True, "accepted_privacy": True})
        self.assertEqual(start.status_code, 200)
        code = [m for m in self.email.sent_messages if m.kind == "otp" and m.to_email.lower() == email][-1].otp_code
        verify = client.post("/api/auth/otp/verify", json={"email": email, "otp": code, "purpose": "register"})
        self.assertEqual(verify.status_code, 200)
        me = client.get("/api/auth/me").json()["user"]
        return {"client": client, "csrf": verify.json()["csrf_token"], "id": me["id"]}

    # ── request helpers ──
    @staticmethod
    def _h(user: Dict[str, Any]) -> Dict[str, str]:
        return {"X-CSRF-Token": user["csrf"], "Origin": ORIGIN}

    def create(self, user, kind: str, expect: int = 200) -> Dict[str, Any]:
        r = user["client"].post("/api/cloud/jobs", json={"kind": kind}, headers=self._h(user))
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    def put(self, user, job_id: str, name: str, data: bytes):
        return user["client"].put(f"/api/cloud/jobs/{job_id}/files", params={"name": name}, content=data,
                                  headers={**self._h(user), "Content-Type": "application/octet-stream"})

    def upload(self, user, job_id: str, name: str, data: bytes) -> Dict[str, Any]:
        r = self.put(user, job_id, name, data)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def job(self, user, job_id: str) -> Dict[str, Any]:
        r = user["client"].get(f"/api/cloud/jobs/{job_id}")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def assert_no_server_path(self, payload: Any) -> None:
        blob = json.dumps(payload)
        for needle in (str(self.storage_root), str(self.storage_root.resolve()), str(self.tmp.resolve()),
                       str(self.storage_root).replace("\\", "\\\\"), str(self.storage_root.resolve()).replace("\\", "\\\\")):
            self.assertNotIn(needle, blob)


class CloudOrganizerTests(CloudPhase3Base):
    def _organizer_batch(self, user) -> str:
        job = self.create(user, "organizer")
        dup = b"same bytes in two places\n" * 20
        self.upload(user, job["job_id"], "notes.txt", b"meeting notes\n" * 10)
        self.upload(user, job["job_id"], "photo.png", _png_bytes())
        self.upload(user, job["job_id"], "data.csv", b"a,b\n1,2\n")
        self.upload(user, job["job_id"], "report copy.txt", dup)
        self.upload(user, job["job_id"], "old/report copy.txt", dup)
        self.upload(user, job["job_id"], "empty.txt", b"")
        return job["job_id"]

    def test_analysis_then_organized_zip_export(self) -> None:
        a = self.alice
        jid = self._organizer_batch(a)
        r = a["client"].post(f"/api/cloud/jobs/{jid}/analyze", headers=self._h(a))
        self.assertEqual(r.status_code, 200, r.text)
        job = self.job(a, jid)
        self.assertEqual(job["status"], "READY")
        self.assertEqual(job["file_count"], 6)
        analysis = job["result"]["analysis"]
        self.assert_no_server_path(job)

        groups = analysis["duplicates"]["groups"]
        self.assertEqual(len(groups), 1)
        dup_paths = [f["path"] for f in groups[0]["files"] if not f.get("is_suggested_retained")
                     and f["path"] != groups[0]["suggested_retained_path"]]
        self.assertEqual(len(dup_paths), 1)
        empties = [e["path"] for e in analysis["empty_items"]["empty_files"]]
        self.assertEqual(empties, ["empty.txt"])
        moves = [e["original_path"] for e in analysis["organization_plan"]["entries"]
                 if e["proposed_action"] == "MOVE" and e["original_path"] not in dup_paths + empties]
        self.assertIn("photo.png", moves)

        # an approval that the analysis does not support is refused
        bad = a["client"].post(f"/api/cloud/jobs/{jid}/export", headers=self._h(a),
                               json={"approved_moves": ["../../etc/passwd"]})
        self.assertEqual(bad.status_code, 400)
        twice = a["client"].post(f"/api/cloud/jobs/{jid}/export", headers=self._h(a),
                                 json={"approved_moves": ["empty.txt"], "approved_empty_files": ["empty.txt"]})
        self.assertEqual(twice.status_code, 400)

        r = a["client"].post(f"/api/cloud/jobs/{jid}/export", headers=self._h(a), json={
            "approved_moves": moves, "approved_duplicates": dup_paths, "approved_empty_files": empties})
        self.assertEqual(r.status_code, 200, r.text)
        job = self.job(a, jid)
        self.assertEqual(job["status"], "COMPLETED", job)
        self.assertEqual(len(job["outputs"]), 1)
        out = job["outputs"][0]
        dl = a["client"].get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/download")
        self.assertEqual(dl.status_code, 200)
        self.assertIn("attachment", dl.headers["content-disposition"])
        self.assertEqual(dl.headers["x-content-type-options"], "nosniff")
        self.assertEqual(dl.headers["content-security-policy"], "sandbox")
        self.assertEqual(dl.headers["cache-control"], "no-store")

        names = zipfile.ZipFile(io.BytesIO(dl.content)).namelist()
        self.assertEqual(len(names), 6)  # every uploaded file is in the ZIP exactly once
        self.assertIn("Empty Section/Empty Files/empty.txt", names)
        self.assertTrue(any(n.startswith("Duplicates/") for n in names))
        self.assertFalse(any(n.startswith("/") or ".." in n.split("/") for n in names))
        self.assertEqual(job["result"]["export"]["empty_files"], 1)
        self.assertEqual(job["result"]["export"]["duplicates"], 1)
        # inputs are untouched by the export
        self.assertEqual(len(job["inputs"]), 6)

        # Re-export (different approvals) replaces the ZIP; nothing approved = all unchanged
        r = a["client"].post(f"/api/cloud/jobs/{jid}/export", headers=self._h(a), json={})
        self.assertEqual(r.status_code, 200)
        job = self.job(a, jid)
        dl = a["client"].get(f"/api/cloud/jobs/{jid}/files/{job['outputs'][0]['file_id']}/download")
        names = sorted(zipfile.ZipFile(io.BytesIO(dl.content)).namelist())
        self.assertEqual(names, sorted(["notes.txt", "photo.png", "data.csv", "report copy.txt",
                                        "old/report copy.txt", "empty.txt"]))

    def test_analysis_requires_files_and_runs_once(self) -> None:
        a = self.alice
        job = self.create(a, "organizer")
        r = a["client"].post(f"/api/cloud/jobs/{job['job_id']}/analyze", headers=self._h(a))
        self.assertEqual(r.status_code, 400)
        self.upload(a, job["job_id"], "x.txt", b"x")
        self.assertEqual(a["client"].post(f"/api/cloud/jobs/{job['job_id']}/analyze", headers=self._h(a)).status_code, 200)
        self.assertEqual(a["client"].post(f"/api/cloud/jobs/{job['job_id']}/analyze", headers=self._h(a)).status_code, 409)
        # uploads are closed once analysis started
        self.assertEqual(self.put(a, job["job_id"], "late.txt", b"late").status_code, 409)
        # export before analysis on a fresh job
        fresh = self.create(a, "organizer")
        self.assertEqual(a["client"].post(f"/api/cloud/jobs/{fresh['job_id']}/export", headers=self._h(a), json={}).status_code, 409)

    def test_background_worker_thread_completes(self) -> None:
        self.svc._run_inline = False
        a = self.alice
        job = self.create(a, "organizer")
        self.upload(a, job["job_id"], "a.txt", b"alpha")
        a["client"].post(f"/api/cloud/jobs/{job['job_id']}/analyze", headers=self._h(a))
        import time

        deadline = time.monotonic() + 20
        status = None
        while time.monotonic() < deadline:
            status = self.job(a, job["job_id"])["status"]
            if status in ("READY", "FAILED"):
                break
            time.sleep(0.05)
        self.assertEqual(status, "READY")


class CloudUploadTests(CloudPhase3Base):
    def test_per_file_and_batch_limits(self) -> None:
        a = self.alice
        job = self.create(a, "organizer")
        jid = job["job_id"]
        too_big = self.put(a, jid, "big.bin", b"x" * (self.MAX_FILE + 1))
        self.assertEqual(too_big.status_code, 413)
        self.upload(a, jid, "one.bin", b"1" * self.MAX_FILE)
        self.upload(a, jid, "two.bin", b"2" * self.MAX_FILE)
        over = self.put(a, jid, "three.bin", b"3" * (self.MAX_BATCH - 2 * self.MAX_FILE + 1))
        self.assertEqual(over.status_code, 413)
        exact = self.put(a, jid, "three.bin", b"3" * (self.MAX_BATCH - 2 * self.MAX_FILE))
        self.assertEqual(exact.status_code, 200)
        self.assertEqual(self.put(a, jid, "four.bin", b"4").status_code, 413)
        j = self.job(a, jid)
        self.assertEqual(j["total_bytes"], self.MAX_BATCH)
        self.assertEqual(j["file_count"], 3)
        # rejected uploads left nothing behind
        inputs = sorted(p.name for p in self.svc.storage.area(a["id"], jid, "input").iterdir())
        self.assertEqual(inputs, ["one.bin", "three.bin", "two.bin"])

    def test_body_larger_than_declared_is_stopped_while_streaming(self) -> None:
        a = self.alice
        jid = self.create(a, "organizer")["job_id"]

        async def chunks():
            for _ in range(50):
                yield b"z" * 4096  # 200 KB, far beyond the declared 10 bytes and the 100 KB limit

        with self.assertRaises(UploadRejected) as ctx:
            asyncio.run(self.svc.upload(user_id=a["id"], job_id=jid, raw_name="liar.bin", content_length=10, chunks=chunks()))
        self.assertEqual(ctx.exception.status, 413)
        self.assertEqual(list(self.svc.storage.area(a["id"], jid, "input").iterdir()), [])

        async def short():
            yield b"abc"

        with self.assertRaises(UploadRejected) as ctx:
            asyncio.run(self.svc.upload(user_id=a["id"], job_id=jid, raw_name="short.bin", content_length=10, chunks=short()))
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(list(self.svc.storage.area(a["id"], jid, "input").iterdir()), [])

    def test_missing_content_length_is_refused(self) -> None:
        a = self.alice
        jid = self.create(a, "organizer")["job_id"]
        r = a["client"].put(f"/api/cloud/jobs/{jid}/files", params={"name": "chunked.bin"},
                            content=iter([b"abc", b"def"]), headers=self._h(a))
        self.assertEqual(r.status_code, 411)

    def test_file_name_validation(self) -> None:
        a = self.alice
        jid = self.create(a, "organizer")["job_id"]
        for bad in ("../evil.txt", "a/../../evil.txt", "C:\\Windows\\evil.txt", "/etc/passwd", "\\\\server\\share\\x.txt",
                    "CON.txt", "folder/nul", "bad\x00name.txt", "what?.txt", ".", "a/" * 20 + "deep.txt"):
            r = self.put(a, jid, bad, b"x")
            self.assertEqual(r.status_code, 400, bad)
        self.upload(a, jid, "sub/ok.txt", b"ok")
        self.assertEqual(self.put(a, jid, "sub/ok.txt", b"again").status_code, 409)
        # nothing escaped the job's input folder
        root = self.storage_root.resolve()
        for p in self.storage_root.rglob("*"):
            self.assertIn(root, p.resolve().parents)

    def test_converter_rejects_unsupported_types_and_flattens_names(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.assertEqual(self.put(a, jid, "tool.exe", b"MZ").status_code, 415)
        self.assertEqual(self.put(a, jid, "noext", b"x").status_code, 415)
        f = self.upload(a, jid, "nested/dir/pic.png", _png_bytes())
        self.assertEqual(f["rel_path"], "pic.png")

    def test_limits_and_active_job_cap(self) -> None:
        a = self.alice
        r = a["client"].get("/api/cloud/limits")
        self.assertEqual(r.json()["max_file_bytes"], self.MAX_FILE)
        self.assertEqual(r.json()["max_batch_bytes"], self.MAX_BATCH)
        for _ in range(5):
            self.create(a, "organizer")
        self.create(a, "organizer", expect=429)
        self.create(self.bob, "organizer")  # per user, not global
        self.create(a, "spreadsheet", expect=422)

    def test_production_limits_are_the_phase1b_values(self) -> None:
        s = load_auth_settings()
        if os.getenv("WEB_MAX_FILE_BYTES") or os.getenv("WEB_MAX_BATCH_BYTES"):
            self.skipTest("limits overridden in this environment")
        self.assertEqual(s.web_max_file_bytes, 100 * 1024 * 1024)
        self.assertEqual(s.web_max_batch_bytes, 250 * 1024 * 1024)


class CloudConverterTests(CloudPhase3Base):
    def test_png_to_jpg_conversion_preview_and_download(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "red.png", _png_bytes((220, 20, 20)))
        self.upload(a, jid, "blue.png", _png_bytes((20, 20, 220)))
        insp = a["client"].get(f"/api/cloud/jobs/{jid}/inspect")
        self.assertEqual(insp.status_code, 200, insp.text)
        data = insp.json()
        self.assert_no_server_path(data)
        self.assertTrue(all(f["valid"] and f["file_id"] for f in data["files"]))
        self.assertIn("JPG", {t["target_format"] for t in data["compatible_targets"]})

        self.assertEqual(a["client"].post(f"/api/cloud/jobs/{jid}/convert", headers=self._h(a),
                                          json={"target_format": "EXE"}).status_code, 400)
        r = a["client"].post(f"/api/cloud/jobs/{jid}/convert", headers=self._h(a), json={"target_format": "JPG"})
        self.assertEqual(r.status_code, 200, r.text)
        job = self.job(a, jid)
        self.assertEqual(job["status"], "COMPLETED", job)
        self.assertEqual(job["result"]["completed_count"], 2)
        self.assertEqual(sorted(o["name"] for o in job["outputs"]), ["blue.jpg", "red.jpg"])
        self.assert_no_server_path(job)
        out = job["outputs"][0]
        dl = a["client"].get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/download")
        self.assertEqual(dl.status_code, 200)
        self.assertTrue(dl.content.startswith(b"\xff\xd8"))
        inline = a["client"].get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/content")
        self.assertEqual(inline.headers["content-type"], "image/jpeg")
        self.assertEqual(inline.headers["content-security-policy"], "sandbox")
        prev = a["client"].get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/preview")
        self.assertEqual(prev.status_code, 200, prev.text)
        self.assert_no_server_path(prev.json())
        # converting twice is refused
        self.assertEqual(a["client"].post(f"/api/cloud/jobs/{jid}/convert", headers=self._h(a),
                                          json={"target_format": "JPG"}).status_code, 409)
        # outputs stayed inside the job's own output folder
        out_dir = self.svc.storage.area(a["id"], jid, "output")
        self.assertEqual(sorted(p.name for p in out_dir.iterdir()), ["blue.jpg", "red.jpg"])

    def test_text_to_markdown_and_fake_image_is_invalid(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "fake.png", b"this is not a png at all")
        data = a["client"].get(f"/api/cloud/jobs/{jid}/inspect").json()
        self.assertFalse(data["files"][0]["valid"])
        self.assert_no_server_path(data)
        self.assertEqual(a["client"].post(f"/api/cloud/jobs/{jid}/convert", headers=self._h(a),
                                          json={"target_format": "JPG"}).status_code, 400)

        jid2 = self.create(a, "converter")["job_id"]
        self.upload(a, jid2, "readme.txt", b"Hello cloud\nSecond line\n")
        targets = {t["target_format"] for t in a["client"].get(f"/api/cloud/jobs/{jid2}/inspect").json()["compatible_targets"]}
        target = "MD" if "MD" in targets else sorted(targets)[0]
        r = a["client"].post(f"/api/cloud/jobs/{jid2}/convert", headers=self._h(a), json={"target_format": target})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.job(a, jid2)["status"], "COMPLETED")

    def test_html_output_is_never_served_as_html(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "page.md", b"# Title\n\n<script>alert(1)</script>\n")
        targets = {t["target_format"] for t in a["client"].get(f"/api/cloud/jobs/{jid}/inspect").json()["compatible_targets"]}
        if "HTML" not in targets:
            self.skipTest("HTML target not offered for markdown in this build")
        a["client"].post(f"/api/cloud/jobs/{jid}/convert", headers=self._h(a), json={"target_format": "HTML"})
        out = self.job(a, jid)["outputs"][0]
        r = a["client"].get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/content")
        self.assertEqual(r.headers["content-type"], "application/octet-stream")
        self.assertEqual(r.headers["content-security-policy"], "sandbox")

    def test_wrong_kind_is_refused(self) -> None:
        a = self.alice
        conv = self.create(a, "converter")["job_id"]
        org = self.create(a, "organizer")["job_id"]
        self.assertEqual(a["client"].post(f"/api/cloud/jobs/{conv}/analyze", headers=self._h(a)).status_code, 409)
        self.assertEqual(a["client"].get(f"/api/cloud/jobs/{org}/inspect").status_code, 409)


class CloudIsolationTests(CloudPhase3Base):
    def test_two_users_cannot_reach_each_others_jobs_or_files(self) -> None:
        a, b = self.alice, self.bob
        jid = self.create(a, "converter")["job_id"]
        inp = self.upload(a, jid, "secret.png", _png_bytes())
        a["client"].post(f"/api/cloud/jobs/{jid}/convert", headers=self._h(a), json={"target_format": "JPG"})
        out = self.job(a, jid)["outputs"][0]
        bjid = self.create(b, "converter")["job_id"]

        bc, bh = b["client"], self._h(b)
        checks = [
            bc.get(f"/api/cloud/jobs/{jid}"),
            bc.get(f"/api/cloud/jobs/{jid}/inspect"),
            bc.post(f"/api/cloud/jobs/{jid}/convert", headers=bh, json={"target_format": "PNG"}),
            bc.post(f"/api/cloud/jobs/{jid}/analyze", headers=bh),
            bc.post(f"/api/cloud/jobs/{jid}/export", headers=bh, json={}),
            bc.put(f"/api/cloud/jobs/{jid}/files", params={"name": "x.png"}, content=b"x", headers=bh),
            bc.get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/download"),
            bc.get(f"/api/cloud/jobs/{jid}/files/{inp['file_id']}/download"),
            bc.get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/content"),
            bc.get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/preview"),
            bc.get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/pdf-page"),
            # Alice's file id under Bob's own job
            bc.get(f"/api/cloud/jobs/{bjid}/files/{out['file_id']}/download"),
            bc.delete(f"/api/cloud/jobs/{jid}", headers=bh),
        ]
        for r in checks:
            self.assertEqual(r.status_code, 404, (r.request.method, r.request.url.path, r.text))
        # the response for another user's job is identical to a job that never existed
        never = bc.get(f"/api/cloud/jobs/{uuid.uuid4()}")
        self.assertEqual(never.status_code, 404)
        self.assertEqual(never.json(), checks[0].json())
        self.assertEqual([j["job_id"] for j in bc.get("/api/cloud/jobs").json()], [bjid])
        # Alice's job is intact
        self.assertEqual(self.job(a, jid)["status"], "COMPLETED")
        self.assertEqual(a["client"].get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/download").status_code, 200)

    def test_storage_is_separated_per_user_and_job(self) -> None:
        a, b = self.alice, self.bob
        ja = self.create(a, "organizer")["job_id"]
        jb = self.create(b, "organizer")["job_id"]
        self.upload(a, ja, "same.txt", b"alice")
        self.upload(b, jb, "same.txt", b"bob")
        self.assertEqual((self.storage_root / a["id"] / ja / "input" / "same.txt").read_bytes(), b"alice")
        self.assertEqual((self.storage_root / b["id"] / jb / "input" / "same.txt").read_bytes(), b"bob")

    def test_authentication_and_csrf_are_required(self) -> None:
        anon = TestClient(self.app)
        self.assertEqual(anon.get("/api/cloud/jobs").status_code, 401)
        self.assertEqual(anon.post("/api/cloud/jobs", json={"kind": "organizer"}).status_code, 401)
        a = self.alice
        self.assertEqual(a["client"].post("/api/cloud/jobs", json={"kind": "organizer"}).status_code, 403)
        self.assertEqual(a["client"].post("/api/cloud/jobs", json={"kind": "organizer"},
                                          headers={"X-CSRF-Token": a["csrf"], "Origin": "https://evil.example.com"}).status_code, 403)
        # Bob's CSRF token does not work with Alice's session
        self.assertEqual(a["client"].post("/api/cloud/jobs", json={"kind": "organizer"},
                                          headers={"X-CSRF-Token": self.bob["csrf"], "Origin": ORIGIN}).status_code, 403)
        jid = self.create(a, "organizer")["job_id"]
        self.assertEqual(a["client"].put(f"/api/cloud/jobs/{jid}/files", params={"name": "x.txt"}, content=b"x").status_code, 403)
        # after logout the session cannot read jobs any more
        self.assertEqual(a["client"].post("/api/auth/logout", headers=self._h(a)).status_code, 200)
        self.assertEqual(a["client"].get(f"/api/cloud/jobs/{jid}").status_code, 401)

    def test_malformed_ids_are_404(self) -> None:
        a = self.alice
        for jid in ("not-a-uuid", "..", "%2e%2e"):
            self.assertEqual(a["client"].get(f"/api/cloud/jobs/{jid}").status_code, 404)
        jid = self.create(a, "organizer")["job_id"]
        self.assertEqual(a["client"].get(f"/api/cloud/jobs/{jid}/files/nope/download").status_code, 404)


class CloudCleanupTests(CloudPhase3Base):
    def test_delete_removes_files_and_keeps_record(self) -> None:
        a = self.alice
        jid = self.create(a, "organizer")["job_id"]
        f = self.upload(a, jid, "a.txt", b"a")
        r = a["client"].delete(f"/api/cloud/jobs/{jid}", headers=self._h(a))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "DELETED")
        self.assertFalse(r.json()["files_available"])
        self.assertFalse((self.storage_root / a["id"] / jid).exists())
        self.assertEqual(a["client"].get(f"/api/cloud/jobs/{jid}/files/{f['file_id']}/download").status_code, 410)
        self.assertEqual(self.put(a, jid, "b.txt", b"b").status_code, 410)
        # a deleted job no longer counts toward the active cap
        for _ in range(5):
            self.create(a, "organizer")

    def test_expiry_sweep_and_orphan_cleanup(self) -> None:
        a, b = self.alice, self.bob
        old = self.create(a, "organizer")["job_id"]
        f = self.upload(a, old, "a.txt", b"a")
        self.cloud_clock.advance(minutes=30)
        fresh = self.create(b, "organizer")["job_id"]
        self.upload(b, fresh, "b.txt", b"b")
        orphan = self.storage_root / str(uuid.uuid4()) / str(uuid.uuid4()) / "input"
        orphan.mkdir(parents=True)
        (orphan / "left.txt").write_bytes(b"left over")

        self.cloud_clock.advance(minutes=31)  # old job is past its 1 h TTL, fresh is not
        purged = self.svc.sweep()
        self.assertGreaterEqual(purged, 2)
        self.assertFalse((self.storage_root / a["id"] / old).exists())
        self.assertFalse(orphan.exists())
        self.assertTrue((self.storage_root / b["id"] / fresh / "input" / "b.txt").exists())
        j = self.job(a, old)
        self.assertEqual(j["status"], "EXPIRED")
        self.assertEqual(j["inputs"], [])
        self.assertEqual(a["client"].get(f"/api/cloud/jobs/{old}/files/{f['file_id']}/download").status_code, 410)

    def test_expired_job_is_purged_on_access_without_waiting_for_sweep(self) -> None:
        a = self.alice
        jid = self.create(a, "organizer")["job_id"]
        self.upload(a, jid, "a.txt", b"a")
        self.cloud_clock.advance(hours=2)
        self.assertEqual(self.job(a, jid)["status"], "EXPIRED")
        self.assertFalse((self.storage_root / a["id"] / jid).exists())

    def test_storage_refuses_ids_and_keys_that_escape(self) -> None:
        st = JobStorage(self.storage_root)
        uid, jid = str(uuid.uuid4()), str(uuid.uuid4())
        with self.assertRaises(ValueError):
            st.job_dir("..", jid)
        with self.assertRaises(ValueError):
            st.resolve_key(uid, jid, "../../other/file")
        self.assertEqual(sanitize_rel_path("a\\b/c.txt"), "a/b/c.txt")
        self.assertEqual(unique_arc("a/b.txt", {"a/b.txt"}), "a/b (1).txt")
        root = str(self.tmp / "root")
        self.assertEqual(relativize({"p": os.path.join(root, "x", "y.txt"), "m": f"cannot read '{os.path.join(root, 'z')}'"}, root),
                         {"p": "x/y.txt", "m": "cannot read 'z'"})


class RuntimeModeSplitTests(CloudPhase3Base):
    @staticmethod
    def _paths(app) -> set:
        out = set()
        for r in app.router.routes:
            out.add(getattr(r, "path", ""))
            for sub in getattr(getattr(r, "router", None), "routes", []) or []:
                out.add(getattr(sub, "path", ""))
        return out

    def test_cloud_mode_exposes_no_local_filesystem_routes(self) -> None:
        client = self.alice["client"]
        for path in ("/organizer/auth-token", "/organizer/history/sessions", "/conversion/capabilities", "/optimize",
                     "/local-data/legacy"):
            self.assertEqual(client.get(path).status_code, 404, path)
        self.assertEqual(client.post("/organizer/scan", json={"folder_path": "C:\\"}).status_code, 404)
        caps = client.get("/api/auth/capabilities").json()
        self.assertEqual(caps["runtime_mode"], "cloud")

    def test_desktop_mode_is_unchanged(self) -> None:
        desktop = main.build_app(_auth_settings(runtime_mode="desktop"))
        client = TestClient(desktop)
        self.assertEqual(client.get("/organizer/auth-token").status_code, 200)
        self.assertEqual(client.get("/api/cloud/jobs").status_code, 404)
        self.assertEqual(client.post("/api/optimize", json={"code": "x"}).status_code, 404)
        # the module-level app (TASKPILOT_RUNTIME_MODE unset) is the desktop app with the same routes
        self.assertEqual(self._paths(main.app), self._paths(desktop))
        self.assertNotIn("/api/cloud/jobs", self._paths(main.app))

    def test_optimizer_in_cloud_mode_needs_a_session(self) -> None:
        anon = TestClient(self.app)
        self.assertEqual(anon.post("/api/optimize", json={"code": "print(1)"}).status_code, 401)
        a = self.alice
        fake = {"optimized_code": "print(1)\n", "changes": ["none"], "warnings": [], "summary": "ok"}
        with patch("main.run_optimizer", return_value=fake) as run:
            r = a["client"].post("/api/optimize", json={"code": "print(1)", "language": "Python"}, headers=self._h(a))
            self.assertEqual(a["client"].post("/api/optimize", json={"code": "print(1)"}).status_code, 403)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["optimized_code"], "print(1)\n")
        run.assert_called_once()

    def test_cloud_app_startup_uses_the_shared_service(self) -> None:
        with TestClient(self.app) as client:  # runs the lifespan: migrations already applied, sweeper start
            self.assertEqual(client.get("/health").json(), {"status": "healthy"})
        self.assertTrue(self.svc._stop.is_set())


if __name__ == "__main__":
    unittest.main()
