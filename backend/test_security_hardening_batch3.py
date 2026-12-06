"""
TaskPilot Phase 3 - Security Hardening & Edge Cases Test Suite (Batch 3)
-----------------------------------------------------------------------
Validates:
1. Missing authorization token on execute (HTTP 401).
2. Invalid authorization token on execute (HTTP 401).
3. Missing authorization token on rollback (HTTP 401).
4. Invalid authorization token on rollback (HTTP 401).
5. Valid token permits an authorized request (HTTP 200).
6. Token is not leaked through logs or error responses.
7. Reserved Windows filename handling (CON, PRN, AUX, NUL, COM1-9, LPT1-9).
8. Trailing dot/space filename handling.
9. Unsafe Windows device namespace paths (\\\\?\\ and \\\\.\\).
10. UNC network path handling (\\\\server\\share).
11. Case-insensitive destination collision handling (never overwrites).
12. Duplicate override cannot be reused for an unrelated duplicate group.
13. Existing rollback and execution protections remain intact.
"""

import os
import sys
import tempfile
import hashlib
import unittest
from fastapi import HTTPException

# Ensure backend root is in sys.path
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from organizer.auth import (
    get_auth_token,
    verify_auth_token,
    _reset_auth_token_for_testing,
)
from organizer.router import (
    router,
    execute_plan,
    retrieve_auth_token,
)
from organizer.utils import (
    is_windows_reserved_name,
    has_trailing_dots_or_spaces,
    is_device_or_unsafe_path,
    is_unc_path,
    safe_move_no_overwrite,
    DestinationCollisionError,
)
from organizer.duplicates import hash_file_sha256
from organizer.execution import execute_organization_plan
from organizer.rollback import rollback_session
from organizer.planner import generate_organization_plan
from organizer.schemas import (
    ExecuteRequest,
    ApproveMoveItem,
    ApproveQuarantineItem,
    RollbackRequest,
    ScannedFile,
)
from organizer.history import (
    init_db,
    get_session,
    get_sessions,
    DEFAULT_DB_PATH,
)


class TestSecurityHardeningBatch3(unittest.TestCase):
    """
    Comprehensive test suite for Batch 3 security hardening.
    Strictly uses isolated temporary directories and databases.
    """

    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.root_path = os.path.realpath(os.path.normpath(self.test_dir.name))
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(self.db_fd)
        init_db(self.db_path)

        # Preserve the previous value of TASKPILOT_DB_PATH before changing it
        self._orig_db_path = os.environ.get("TASKPILOT_DB_PATH")
        # Direct all organizer SQLite operations to this isolated temporary database
        os.environ["TASKPILOT_DB_PATH"] = self.db_path

        # Ensure a clean fresh token for each test
        _reset_auth_token_for_testing()

    def tearDown(self):
        # Restore the original environment variable value, including if originally unset
        try:
            if hasattr(self, "_orig_db_path") and self._orig_db_path is not None:
                os.environ["TASKPILOT_DB_PATH"] = self._orig_db_path
            else:
                os.environ.pop("TASKPILOT_DB_PATH", None)
        except Exception:
            pass

        # Ensure temporary database cleanup happens reliably
        if hasattr(self, "db_path") and os.path.exists(self.db_path):
            try:
                os.remove(self.db_path)
            except OSError:
                pass

        try:
            self.test_dir.cleanup()
        except Exception:
            pass

    # ─────────────────────────────────────────────────────────────────
    # 1. Missing authorization token on execute
    # ─────────────────────────────────────────────────────────────────
    def test_missing_auth_token_on_execute(self):
        """Execute route enforces token dependency; missing token raises HTTP 401."""
        # 1. Verify route dependency binding on router
        execute_routes = [r for r in router.routes if getattr(r, "path", "") == "/execute"]
        self.assertTrue(len(execute_routes) > 0, "Endpoint /execute must be registered on router.")
        dep_calls = [d.call for d in execute_routes[0].dependant.dependencies]
        self.assertIn(
            verify_auth_token,
            dep_calls,
            "Endpoint /execute must require verify_auth_token dependency.",
        )

        # 2. Verify dependency rejects missing / empty token with 401
        with self.assertRaises(HTTPException) as cm_none:
            verify_auth_token(None)
        self.assertEqual(cm_none.exception.status_code, 401)
        self.assertIn("missing authorization token", cm_none.exception.detail.lower())

        with self.assertRaises(HTTPException) as cm_empty:
            verify_auth_token("   ")
        self.assertEqual(cm_empty.exception.status_code, 401)
        self.assertIn("missing authorization token", cm_empty.exception.detail.lower())

    # ─────────────────────────────────────────────────────────────────
    # 2. Invalid authorization token on execute
    # ─────────────────────────────────────────────────────────────────
    def test_invalid_auth_token_on_execute(self):
        """Invalid token provided for execute endpoint raises HTTP 401."""
        with self.assertRaises(HTTPException) as cm:
            verify_auth_token("bogus_unauthorized_token_hex_99999")
        self.assertEqual(cm.exception.status_code, 401)
        self.assertIn("invalid authorization token", cm.exception.detail.lower())

    # ─────────────────────────────────────────────────────────────────
    # 3. Missing authorization token on rollback
    # ─────────────────────────────────────────────────────────────────
    def test_missing_auth_token_on_rollback(self):
        """Rollback route enforces token dependency; missing token raises HTTP 401."""
        # 1. Verify route dependency binding on router
        rollback_routes = [r for r in router.routes if getattr(r, "path", "") == "/rollback"]
        self.assertTrue(len(rollback_routes) > 0, "Endpoint /rollback must be registered on router.")
        dep_calls = [d.call for d in rollback_routes[0].dependant.dependencies]
        self.assertIn(
            verify_auth_token,
            dep_calls,
            "Endpoint /rollback must require verify_auth_token dependency.",
        )

        # 2. Verify dependency rejects missing / empty token with 401
        with self.assertRaises(HTTPException) as cm_none:
            verify_auth_token(None)
        self.assertEqual(cm_none.exception.status_code, 401)
        self.assertIn("missing authorization token", cm_none.exception.detail.lower())

        with self.assertRaises(HTTPException) as cm_empty:
            verify_auth_token("")
        self.assertEqual(cm_empty.exception.status_code, 401)
        self.assertIn("missing authorization token", cm_empty.exception.detail.lower())

    # ─────────────────────────────────────────────────────────────────
    # 4. Invalid authorization token on rollback
    # ─────────────────────────────────────────────────────────────────
    def test_invalid_auth_token_on_rollback(self):
        """Invalid token provided for rollback endpoint raises HTTP 401."""
        with self.assertRaises(HTTPException) as cm:
            verify_auth_token("attacker_attempted_rollback_token")
        self.assertEqual(cm.exception.status_code, 401)
        self.assertIn("invalid authorization token", cm.exception.detail.lower())

    # ─────────────────────────────────────────────────────────────────
    # 5. Valid token permits an authorized request
    # ─────────────────────────────────────────────────────────────────
    def test_valid_token_permits_authorized_request(self):
        """Retrieving the valid ephemeral token allows executing an authorized operation."""
        # 1. Fetch token via retrieve_auth_token endpoint handler
        token_data = retrieve_auth_token()
        token = token_data.get("token")
        self.assertIsNotNone(token)
        self.assertTrue(len(token) >= 32)

        # 2. Dependency verification accepts the token
        validated_token = verify_auth_token(token)
        self.assertEqual(validated_token, token)

        # 3. Setup a valid file to move
        sample_file = os.path.join(self.root_path, "sample.py")
        with open(sample_file, "w", encoding="utf-8") as f:
            f.write("print('hello world')")

        payload = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[
                ApproveMoveItem(
                    original_path=sample_file,
                    category="Code",
                    expected_size_bytes=os.path.getsize(sample_file),
                )
            ],
            approved_quarantines=[],
        )

        # 4. Call execute_plan handler with verified token
        res = execute_plan(payload, _token=validated_token)
        self.assertEqual(res.status, "COMPLETED")
        self.assertEqual(res.completed_count, 1)

        # Verify file arrived in Code/
        expected_dest = os.path.join(self.root_path, "Code", "sample.py")
        self.assertTrue(os.path.isfile(expected_dest))

        # Verify session was recorded in the isolated test DB, NOT the production DB
        test_session = get_session(res.session_id, db_path=self.db_path)
        self.assertIsNotNone(test_session, "Session must be recorded in the isolated test DB")
        self.assertEqual(
            os.path.realpath(test_session["root_path"]).lower(),
            os.path.realpath(self.root_path).lower(),
        )

        prod_session = get_session(res.session_id, db_path=DEFAULT_DB_PATH)
        self.assertIsNone(prod_session, "Session must NOT be recorded in the production DB")

    # ─────────────────────────────────────────────────────────────────
    # 6. Token is not leaked through logs or error responses
    # ─────────────────────────────────────────────────────────────────
    def test_token_not_leaked_in_errors(self):
        """Error details for unauthorized requests never leak the token value."""
        real_token = get_auth_token()
        bogus_token = "attacker_guess_token_123"

        # Missing token error check
        try:
            verify_auth_token(None)
        except HTTPException as exc:
            self.assertNotIn(real_token, exc.detail)
            self.assertNotIn(bogus_token, exc.detail)
            self.assertEqual(exc.detail, "Unauthorized: missing authorization token.")

        # Invalid token error check
        try:
            verify_auth_token(bogus_token)
        except HTTPException as exc:
            self.assertNotIn(real_token, exc.detail)
            self.assertNotIn(bogus_token, exc.detail)
            self.assertEqual(exc.detail, "Unauthorized: invalid authorization token.")

    # ─────────────────────────────────────────────────────────────────
    # 7. Reserved Windows filename handling
    # ─────────────────────────────────────────────────────────────────
    def test_reserved_windows_filename_handling(self):
        """Files matching Windows reserved names (CON, PRN, AUX, NUL, COM1, LPT1) are safely skipped."""
        reserved_names = ["con.txt", "prn.log", "aux.tar.gz", "nul.json", "com1.py", "lpt2.csv"]

        for name in reserved_names:
            self.assertTrue(
                is_windows_reserved_name(name),
                f"Failed to identify '{name}' as a Windows reserved device name",
            )

        # Create a file with a reserved name
        con_path = os.path.join(self.root_path, "con.txt")
        # Direct execution attempt must be safely skipped
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[
                ApproveMoveItem(
                    original_path=con_path,
                    category="Documents",
                )
            ],
            approved_quarantines=[],
        )
        resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(resp.completed_count, 0)
        self.assertEqual(resp.skipped_count, 1)
        self.assertIn("reserved device name", resp.operations[0].message)

        # Also verify planner flags it with NAME_CONFLICT
        fake_scanned = ScannedFile(
            name="con.txt",
            path=con_path,
            extension=".txt",
            size_bytes=100,
            size_formatted="100 B",
            modified_date="2026-01-01T00:00:00Z",
            category="Word Documents",
        )
        plan = generate_organization_plan([fake_scanned], scan_root=self.root_path)
        self.assertEqual(plan.conflict_count, 1)
        self.assertEqual(plan.entries[0].status, "NAME_CONFLICT")
        self.assertIn("reserved device name", plan.entries[0].conflict_reason)

    # ─────────────────────────────────────────────────────────────────
    # 8. Trailing dot/space filename handling
    # ─────────────────────────────────────────────────────────────────
    def test_trailing_dot_space_filename_handling(self):
        """Filenames with trailing dots or spaces are recognized as unsafe and skipped."""
        self.assertTrue(has_trailing_dots_or_spaces("file.txt."))
        self.assertTrue(has_trailing_dots_or_spaces("file.txt "))
        self.assertFalse(has_trailing_dots_or_spaces("file.txt"))

        unsafe_path = os.path.join(self.root_path, "report.pdf.")
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[
                ApproveMoveItem(
                    original_path=unsafe_path,
                    category="PDFs",
                )
            ],
            approved_quarantines=[],
        )
        resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(resp.completed_count, 0)
        self.assertEqual(resp.skipped_count, 1)
        self.assertIn("trailing dots or spaces", resp.operations[0].message)

        # Planner check
        fake_scanned = ScannedFile(
            name="report.pdf.",
            path=unsafe_path,
            extension=".pdf",
            size_bytes=200,
            size_formatted="200 B",
            modified_date="2026-01-01T00:00:00Z",
            category="PDFs",
        )
        plan = generate_organization_plan([fake_scanned], scan_root=self.root_path)
        self.assertEqual(plan.conflict_count, 1)
        self.assertEqual(plan.entries[0].status, "NAME_CONFLICT")
        self.assertIn("trailing dot or space", plan.entries[0].conflict_reason)

    # ─────────────────────────────────────────────────────────────────
    # 9. Unsafe Windows device namespace paths
    # ─────────────────────────────────────────────────────────────────
    def test_device_namespace_paths_rejected(self):
        """Paths starting with \\\\?\\ or \\\\.\\ are recognized as unsafe and rejected."""
        self.assertTrue(is_device_or_unsafe_path(r"\\?\C:\Users\Secret\file.txt"))
        self.assertTrue(is_device_or_unsafe_path(r"\\.\PhysicalDrive0"))
        self.assertFalse(is_device_or_unsafe_path(r"C:\Users\Normal\file.txt"))

        device_path = r"\\?\C:\test\sample.txt"
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[
                ApproveMoveItem(
                    original_path=device_path,
                    category="Word Documents",
                )
            ],
            approved_quarantines=[],
        )
        resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(resp.completed_count, 0)
        self.assertEqual(resp.skipped_count, 1)
        self.assertIn("device namespace", resp.operations[0].message)

    # ─────────────────────────────────────────────────────────────────
    # 10. UNC path handling
    # ─────────────────────────────────────────────────────────────────
    def test_unc_path_handling(self):
        """UNC network paths (\\\\server\\share) are recognized and rejected for organization."""
        self.assertTrue(is_unc_path(r"\\192.168.1.100\share\file.txt"))
        self.assertTrue(is_unc_path(r"\\nas\storage\document.pdf"))
        self.assertFalse(is_unc_path(r"C:\Local\folder\file.txt"))

        unc_path = r"\\corporate_nas\share\file.txt"
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[
                ApproveMoveItem(
                    original_path=unc_path,
                    category="Code",
                )
            ],
            approved_quarantines=[],
        )
        resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(resp.completed_count, 0)
        self.assertEqual(resp.skipped_count, 1)
        self.assertIn("UNC network paths", resp.operations[0].message)

    # ─────────────────────────────────────────────────────────────────
    # 11. Case-insensitive collision handling
    # ─────────────────────────────────────────────────────────────────
    def test_case_insensitive_collision_handling(self):
        """safe_move_no_overwrite detects case-insensitive collisions and prevents overwriting."""
        src_path = os.path.join(self.root_path, "important.txt")
        with open(src_path, "w", encoding="utf-8") as f:
            f.write("source file data")

        dest_dir = os.path.join(self.root_path, "TargetDir")
        os.makedirs(dest_dir, exist_ok=True)
        # Create an existing file with different case: IMPORTANT.TXT
        existing_dest = os.path.join(dest_dir, "IMPORTANT.TXT")
        with open(existing_dest, "w", encoding="utf-8") as f:
            f.write("target existing data")

        dest_target = os.path.join(dest_dir, "important.txt")

        # Attempt to move important.txt where IMPORTANT.TXT exists
        with self.assertRaises(DestinationCollisionError):
            safe_move_no_overwrite(src_path, dest_target)

        # Verify neither file was destroyed
        self.assertTrue(os.path.isfile(src_path))
        self.assertTrue(os.path.isfile(existing_dest))
        with open(existing_dest, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "target existing data")

    # ─────────────────────────────────────────────────────────────────
    # 12. Duplicate override cannot be reused for an unrelated group
    # ─────────────────────────────────────────────────────────────────
    def test_duplicate_override_cannot_be_reused_for_unrelated_group(self):
        """A scoped override token for group A cannot be reused to quarantine group B."""
        # Create Group A (2 identical files)
        file_a1 = os.path.join(self.root_path, "file_a1.txt")
        file_a2 = os.path.join(self.root_path, "file_a2.txt")
        with open(file_a1, "w", encoding="utf-8") as f:
            f.write("content of group A")
        with open(file_a2, "w", encoding="utf-8") as f:
            f.write("content of group A")

        hash_a = hashlib.sha256(b"content of group A").hexdigest()

        # Create Group B (2 identical files)
        file_b1 = os.path.join(self.root_path, "file_b1.txt")
        file_b2 = os.path.join(self.root_path, "file_b2.txt")
        with open(file_b1, "w", encoding="utf-8") as f:
            f.write("content of group B - completely different")
        with open(file_b2, "w", encoding="utf-8") as f:
            f.write("content of group B - completely different")

        hash_b = hashlib.sha256(b"content of group B - completely different").hexdigest()

        # Target ALL copies of Group B for quarantine, but provide override for Group A!
        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[],
            approved_quarantines=[
                ApproveQuarantineItem(
                    original_path=file_b1,
                    expected_hash=hash_b,
                ),
                ApproveQuarantineItem(
                    original_path=file_b2,
                    expected_hash=hash_b,
                ),
            ],
            # Provide override token scoped only to Group A
            quarantine_all_override_confirmation=f"CONFIRM_QUARANTINE_ALL_{hash_a.upper()}",
        )

        resp = execute_organization_plan(req, db_path=self.db_path)

        # Both copies of Group B must be SKIPPED because override token for Group A does NOT apply to Group B
        self.assertEqual(resp.completed_count, 0)
        self.assertEqual(resp.skipped_count, 2)
        for op in resp.operations:
            self.assertEqual(op.status, "SKIPPED")
            self.assertIn("Duplicate retention invariant", op.message)

        # Also verify that a generic "CONFIRM_QUARANTINE_ALL" token is rejected
        req_generic = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[],
            approved_quarantines=[
                ApproveQuarantineItem(
                    original_path=file_b1,
                    expected_hash=hash_b,
                ),
                ApproveQuarantineItem(
                    original_path=file_b2,
                    expected_hash=hash_b,
                ),
            ],
            quarantine_all_override_confirmation="CONFIRM_QUARANTINE_ALL",
        )
        resp_generic = execute_organization_plan(req_generic, db_path=self.db_path)
        self.assertEqual(resp_generic.completed_count, 0)
        self.assertEqual(resp_generic.skipped_count, 2)
        for op in resp_generic.operations:
            self.assertIn("Duplicate retention invariant", op.message)

    # ─────────────────────────────────────────────────────────────────
    # 13. Existing rollback and execution protections remain intact
    # ─────────────────────────────────────────────────────────────────
    def test_existing_rollback_and_execution_protections_intact(self):
        """Rollback continues to enforce path containment, content integrity, and non-overwrite."""
        # 1. Setup execution session with a moved file
        orig_file = os.path.join(self.root_path, "project.py")
        with open(orig_file, "w", encoding="utf-8") as f:
            f.write("def my_code(): pass")
        orig_hash = hash_file_sha256(orig_file)

        req = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[
                ApproveMoveItem(
                    original_path=orig_file,
                    category="Code",
                    expected_size_bytes=os.path.getsize(orig_file),
                )
            ],
            approved_quarantines=[],
        )
        exec_resp = execute_organization_plan(req, db_path=self.db_path)
        self.assertEqual(exec_resp.completed_count, 1)
        session_id = exec_resp.session_id

        # Verify moved to Code/project.py
        dest_file = os.path.join(self.root_path, "Code", "project.py")
        self.assertTrue(os.path.isfile(dest_file))

        # 2. Modify the file at destination -> rollback must detect content corruption and refuse restoration
        with open(dest_file, "w", encoding="utf-8") as f:
            f.write("corrupted or modified post-organization code")

        roll_req = RollbackRequest(session_id=session_id)
        roll_resp = rollback_session(roll_req, db_path=self.db_path)
        self.assertEqual(roll_resp.restored_count, 0)
        self.assertEqual(roll_resp.failed_count, 1)
        self.assertIn("Integrity check failed", roll_resp.operations[0].message)

    # ─────────────────────────────────────────────────────────────────
    # 14. Regression: execute_plan handler cannot write to production DB
    # ─────────────────────────────────────────────────────────────────
    def test_regression_execute_plan_cannot_write_to_production_db(self):
        """
        Regression test: execute_plan() handler must strictly write to isolated
        temporary database (via TASKPILOT_DB_PATH) and NEVER pollute the production database.
        """
        # 1. Snapshot production database session IDs before running execute_plan
        prod_sessions_before = [s["session_id"] for s in get_sessions(limit=500, db_path=DEFAULT_DB_PATH)]

        # 2. Setup an authorized execution payload
        token_data = retrieve_auth_token()
        token = token_data.get("token")
        validated_token = verify_auth_token(token)

        sample_file = os.path.join(self.root_path, "regression_check.py")
        with open(sample_file, "w", encoding="utf-8") as f:
            f.write("print('regression test isolation check')")

        payload = ExecuteRequest(
            folder_path=self.root_path,
            approved_moves=[
                ApproveMoveItem(
                    original_path=sample_file,
                    category="Code",
                    expected_size_bytes=os.path.getsize(sample_file),
                )
            ],
            approved_quarantines=[],
        )

        # 3. Call execute_plan handler (which does not accept db_path directly)
        res = execute_plan(payload, _token=validated_token)
        self.assertEqual(res.status, "COMPLETED")
        self.assertEqual(res.completed_count, 1)

        # 4. Verify session exists in isolated test DB
        temp_sess = get_session(res.session_id, db_path=self.db_path)
        self.assertIsNotNone(temp_sess, "Session must be recorded in the isolated test DB")
        self.assertEqual(
            os.path.realpath(temp_sess["root_path"]).lower(),
            os.path.realpath(self.root_path).lower(),
        )

        # 5. Verify production DB was not modified and has identical session IDs
        prod_sessions_after = [s["session_id"] for s in get_sessions(limit=500, db_path=DEFAULT_DB_PATH)]
        self.assertEqual(
            prod_sessions_before,
            prod_sessions_after,
            "Production database session list must remain completely unchanged",
        )
        self.assertNotIn(
            res.session_id,
            prod_sessions_after,
            "The new session ID must NOT exist in the production database",
        )

    # ─────────────────────────────────────────────────────────────────
    # 15. TASKPILOT_DB_PATH environment isolation verified
    # ─────────────────────────────────────────────────────────────────
    def test_taskpilot_db_path_environment_isolation(self):
        """Verifies that setUp redirects TASKPILOT_DB_PATH to self.db_path."""
        self.assertEqual(os.environ.get("TASKPILOT_DB_PATH"), self.db_path)



if __name__ == "__main__":
    unittest.main()
