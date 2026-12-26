"""
Production Regression Repair, Phase 3: web File Organizer, Duplicate Review and Empty
Folders (cloud organizer jobs). Synthetic files and temporary folders only.

Covers each page's own export (scope): only that page's approvals are in the ZIP, other
workflows' approvals are refused, the preview matches the ZIP exactly and changes
nothing; empty folders reported by the browser are detected by the existing scanner and
exported as folders; folder reports are validated; users stay isolated; the original
combined export is unchanged (test_cloud_phase3).
"""

from __future__ import annotations

import csv
import io
import zipfile
from unittest.mock import patch

from cloud import service as cloud_service
from test_cloud_phase3 import CloudPhase3Base, _png_bytes

MANIFEST = "TaskPilot-export-manifest.csv"


class WebOrganizerBase(CloudPhase3Base):
    def batch(self, user, *, folders=None) -> str:
        jid = self.create(user, "organizer")["job_id"]
        dup = b"same bytes in two places\n" * 20
        self.upload(user, jid, "notes.txt", b"meeting notes\n" * 10)
        self.upload(user, jid, "photo.png", _png_bytes())
        self.upload(user, jid, "data.csv", b"a,b\n1,2\n")
        self.upload(user, jid, "report copy.txt", dup)
        self.upload(user, jid, "old/report copy.txt", dup)
        self.upload(user, jid, "empty.txt", b"")
        if folders is not None:
            r = self.folders(user, jid, folders)
            self.assertEqual(r.status_code, 200, r.text)
        r = user["client"].post(f"/api/cloud/jobs/{jid}/analyze", headers=self._h(user))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.job(user, jid)["status"], "READY")
        return jid

    def folders(self, user, jid, paths):
        return user["client"].post(f"/api/cloud/jobs/{jid}/folders", headers=self._h(user), json={"paths": paths})

    def analysis(self, user, jid):
        return self.job(user, jid)["result"]["analysis"]

    def body(self, scope, moves=(), dups=(), empties=(), folders=()):
        return {"scope": scope, "approved_moves": list(moves), "approved_duplicates": list(dups),
                "approved_empty_files": list(empties), "approved_empty_folders": list(folders)}

    def preview(self, user, jid, body, expect=200):
        r = user["client"].post(f"/api/cloud/jobs/{jid}/export-preview", headers=self._h(user), json=body)
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    def export(self, user, jid, body, expect=200):
        r = user["client"].post(f"/api/cloud/jobs/{jid}/export", headers=self._h(user), json=body)
        self.assertEqual(r.status_code, expect, r.text)
        return r

    def zip_of(self, user, jid, scope=None):
        job = self.job(user, jid)
        self.assertEqual(job["status"], "COMPLETED", job)
        if scope is None:
            self.assertEqual(len(job["outputs"]), 1)
            out = job["outputs"][0]
        else:
            fid = job["result"]["exports"][scope]["file_id"]
            out = next(o for o in job["outputs"] if o["file_id"] == fid)
        data = user["client"].get(f"/api/cloud/jobs/{jid}/files/{out['file_id']}/download").content
        return job, out, zipfile.ZipFile(io.BytesIO(data))

    @staticmethod
    def manifest(zf):
        return list(csv.DictReader(io.StringIO(zf.read(MANIFEST).decode("utf-8"))))

    def dup_copy(self, analysis):
        g = analysis["duplicates"]["groups"][0]
        return [f["path"] for f in g["files"] if not f["is_suggested_retained"] and f["path"] != g["suggested_retained_path"]][0], \
            g["suggested_retained_path"]


class OrganizeScopeTests(WebOrganizerBase):
    def test_zip_holds_only_the_approved_moves(self) -> None:
        a = self.alice
        jid = self.batch(a)
        plan = self.analysis(a, jid)["organization_plan"]["entries"]
        dest = {e["original_path"]: e["destination_folder"] for e in plan if e["proposed_action"] == "MOVE"}
        self.assertIn("photo.png", dest)
        self.assertIn("notes.txt", dest)

        prev = self.preview(a, jid, self.body("organize", moves=["photo.png"]))
        self.assertEqual([e["original_path"] for e in prev["entries"]], ["photo.png"])
        self.assertEqual(prev["zip_name"], "TaskPilot-organized.zip")
        self.assertFalse(prev["includes_unselected_files"])
        self.assert_no_server_path(prev)
        self.assertEqual(self.job(a, jid)["status"], "READY")  # the preview changes nothing

        self.export(a, jid, self.body("organize", moves=["photo.png"]))
        job, out, zf = self.zip_of(a, jid)
        files = sorted(n for n in zf.namelist() if n != MANIFEST)
        self.assertEqual(files, [prev["entries"][0]["zip_path"]])
        self.assertTrue(files[0].endswith("/photo.png"))
        self.assertEqual(out["name"], "TaskPilot-organized.zip")
        self.assertEqual([(r["action"], r["original_path"]) for r in self.manifest(zf)], [("organize", "photo.png")])
        self.assertEqual(job["result"]["export"]["scope"], "organize")
        self.assertEqual(job["result"]["export"]["unchanged"], 0)

    def test_other_workflows_and_empty_selections_are_refused(self) -> None:
        a = self.alice
        jid = self.batch(a)
        copy, _ = self.dup_copy(self.analysis(a, jid))
        for body in (self.body("organize", moves=["photo.png"], dups=[copy]),
                     self.body("organize", moves=["photo.png"], empties=["empty.txt"]),
                     self.body("organize"),
                     self.body("organize", moves=["../../etc/passwd"]),
                     {**self.body("organize", moves=["photo.png"]), "scope": "everything"}):
            expect = 422 if body["scope"] == "everything" else 400
            self.preview(a, jid, body, expect=expect)
            self.export(a, jid, body, expect=expect)
        self.assertEqual(self.job(a, jid)["status"], "READY")


class DuplicateScopeTests(WebOrganizerBase):
    def test_zip_holds_only_the_selected_copies(self) -> None:
        a = self.alice
        jid = self.batch(a)
        copy, retained = self.dup_copy(self.analysis(a, jid))
        prev = self.preview(a, jid, self.body("duplicates", dups=[copy]))
        self.assertEqual(prev["entries"][0]["note"], f"Duplicate of {retained}")
        self.export(a, jid, self.body("duplicates", dups=[copy]))
        _, out, zf = self.zip_of(a, jid)
        self.assertEqual(sorted(zf.namelist()), sorted([MANIFEST, "Duplicates/report copy.txt"]))
        self.assertEqual(out["name"], "TaskPilot-duplicates.zip")
        row = self.manifest(zf)[0]
        self.assertEqual((row["action"], row["original_path"], row["note"]), ("duplicate", copy, f"Duplicate of {retained}"))

    def test_retained_original_and_other_workflows_are_refused(self) -> None:
        a = self.alice
        jid = self.batch(a)
        _, retained = self.dup_copy(self.analysis(a, jid))
        self.preview(a, jid, self.body("duplicates", dups=[retained]), expect=400)
        self.preview(a, jid, self.body("duplicates", moves=["photo.png"]), expect=400)
        self.preview(a, jid, self.body("duplicates", folders=["x"]), expect=400)


class EmptyScopeTests(WebOrganizerBase):
    def test_reported_folders_are_detected_and_exported_as_folders(self) -> None:
        a = self.alice
        jid = self.batch(a, folders=["Archive/2023", "Archive/2024/Q1", "Blank", "old"])
        empty = self.analysis(a, jid)["empty_items"]
        found = sorted(e["path"] for e in empty["empty_folders"])
        # "old" holds an uploaded file; Archive holds only empty folders, so it is empty too
        self.assertEqual(found, ["Archive", "Archive/2023", "Archive/2024", "Archive/2024/Q1", "Blank"])
        self.assertEqual([e["path"] for e in empty["empty_files"]], ["empty.txt"])

        body = self.body("empty", empties=["empty.txt"], folders=["Blank", "Archive/2024/Q1"])
        prev = self.preview(a, jid, body)
        self.assertEqual(prev["folder_count"], 2)
        self.export(a, jid, body)
        _, out, zf = self.zip_of(a, jid)
        self.assertEqual(out["name"], "TaskPilot-empty-items.zip")
        names = sorted(zf.namelist())
        self.assertEqual(names, sorted([MANIFEST, "Empty Section/Empty Files/empty.txt",
                                        "Empty Section/Empty Folders/Archive/2024/Q1/",
                                        "Empty Section/Empty Folders/Blank/"]))
        self.assertTrue(zf.getinfo("Empty Section/Empty Folders/Blank/").is_dir())
        self.assertEqual(sorted(n["zip_path"] for n in prev["entries"] + prev["folders"]),
                         sorted(n for n in names if n != MANIFEST))

    def test_a_folder_of_only_empty_folders_can_be_checked(self) -> None:
        a = self.alice
        jid = self.create(a, "organizer")["job_id"]
        r = a["client"].post(f"/api/cloud/jobs/{jid}/analyze", headers=self._h(a))
        self.assertEqual(r.status_code, 400, r.text)  # nothing uploaded, nothing declared
        self.assertEqual(self.folders(a, jid, ["Empty A", "Empty B/inner"]).status_code, 200)
        r = a["client"].post(f"/api/cloud/jobs/{jid}/analyze", headers=self._h(a))
        self.assertEqual(r.status_code, 200, r.text)
        found = sorted(e["path"] for e in self.analysis(a, jid)["empty_items"]["empty_folders"])
        self.assertEqual(found, ["Empty A", "Empty B", "Empty B/inner"])
        body = self.body("empty", folders=["Empty B"])
        self.export(a, jid, body)
        _, _, zf = self.zip_of(a, jid)
        self.assertEqual(sorted(zf.namelist()), sorted([MANIFEST, "Empty Section/Empty Folders/Empty B/"]))

    def test_plain_uploads_report_no_empty_folders(self) -> None:
        a = self.alice
        jid = self.batch(a)
        self.assertEqual(self.analysis(a, jid)["empty_items"]["empty_folders"], [])
        self.preview(a, jid, self.body("empty", folders=["Blank"]), expect=400)

    def test_folder_reports_are_validated(self) -> None:
        a = self.alice
        jid = self.create(a, "organizer")["job_id"]
        self.upload(a, jid, "a.txt", b"x")
        for bad in (["../escape"], ["/abs"], ["C:/win"], ["a\x00b"], ["CON"], [123]):
            self.assertIn(self.folders(a, jid, bad).status_code, (400, 422), bad)
        r = self.folders(a, jid, ["a.txt", "a.txt/inside", "ok"])  # cannot replace an uploaded file
        self.assertEqual(r.json(), {"declared": 1, "refused": 2})
        with patch.object(cloud_service, "MAX_FOLDERS_PER_JOB", 3):
            self.assertEqual(self.folders(a, jid, ["p", "q", "r"]).status_code, 413)
        self.assertEqual(self.folders(a, jid, ["x"] * 5001).status_code, 422)
        a["client"].post(f"/api/cloud/jobs/{jid}/analyze", headers=self._h(a))
        self.assertEqual(self.folders(a, jid, ["late"]).status_code, 409)
        conv = self.create(a, "converter")["job_id"]
        self.assertEqual(self.folders(a, conv, ["x"]).status_code, 409)
        # nothing escaped the job's input folder
        root = self.svc.storage.area(a["id"], jid, "input")
        self.assertFalse((root.parent.parent / "escape").exists())


class IsolationAndCompatibilityTests(WebOrganizerBase):
    def test_another_user_cannot_preview_export_or_add_folders(self) -> None:
        a, b = self.alice, self.bob
        jid = self.batch(a)
        self.preview(b, jid, self.body("organize", moves=["photo.png"]), expect=404)
        self.export(b, jid, self.body("organize", moves=["photo.png"]), expect=404)
        self.assertEqual(self.folders(b, jid, ["x"]).status_code, 404)
        r = b["client"].post(f"/api/cloud/jobs/{jid}/export-preview", json=self.body("organize", moves=["photo.png"]))
        self.assertIn(r.status_code, (401, 403, 404))  # no CSRF token: refused before anything else

    def test_preview_requires_analysis(self) -> None:
        a = self.alice
        jid = self.create(a, "organizer")["job_id"]
        self.preview(a, jid, self.body("organize", moves=["x"]), expect=409)

    def test_default_export_is_the_original_combined_zip(self) -> None:
        a = self.alice
        jid = self.batch(a)
        self.export(a, jid, {})
        job, out, zf = self.zip_of(a, jid)
        self.assertEqual(len(zf.namelist()), 6)
        self.assertNotIn(MANIFEST, zf.namelist())
        self.assertEqual(out["name"], "TaskPilot-organized.zip")
        self.assertEqual(job["phase_label"], "Organized ZIP is ready to download.")

    def test_re_export_replaces_the_previous_zip(self) -> None:
        a = self.alice
        jid = self.batch(a)
        self.export(a, jid, self.body("organize", moves=["photo.png"]))
        self.export(a, jid, self.body("organize", moves=["notes.txt"]))
        _, _, zf = self.zip_of(a, jid)
        self.assertEqual([r["original_path"] for r in self.manifest(zf)], ["notes.txt"])

    def test_each_page_keeps_its_own_zip_on_a_shared_batch(self) -> None:
        a = self.alice
        jid = self.batch(a, folders=["Blank"])
        copy, _ = self.dup_copy(self.analysis(a, jid))
        self.export(a, jid, self.body("organize", moves=["photo.png"]))
        self.export(a, jid, self.body("duplicates", dups=[copy]))
        self.export(a, jid, self.body("empty", folders=["Blank"]))
        job = self.job(a, jid)
        self.assertEqual(sorted(o["name"] for o in job["outputs"]),
                         ["TaskPilot-duplicates.zip", "TaskPilot-empty-items.zip", "TaskPilot-organized.zip"])
        self.assertEqual(sorted(job["result"]["exports"]), ["duplicates", "empty", "organize"])
        _, _, org = self.zip_of(a, jid, "organize")
        _, _, dup = self.zip_of(a, jid, "duplicates")
        _, _, emp = self.zip_of(a, jid, "empty")
        self.assertEqual([r["action"] for r in self.manifest(org)], ["organize"])
        self.assertEqual([r["action"] for r in self.manifest(dup)], ["duplicate"])
        self.assertEqual([r["action"] for r in self.manifest(emp)], ["empty_folder"])
        # re-exporting one page replaces only that page's ZIP
        self.export(a, jid, self.body("organize", moves=["notes.txt"]))
        job = self.job(a, jid)
        self.assertEqual(len(job["outputs"]), 3)
        _, _, org = self.zip_of(a, jid, "organize")
        self.assertEqual([r["original_path"] for r in self.manifest(org)], ["notes.txt"])
        _, _, dup = self.zip_of(a, jid, "duplicates")
        self.assertEqual([r["action"] for r in self.manifest(dup)], ["duplicate"])
        out_dir = self.svc.storage.area(a["id"], jid, "output")
        self.assertEqual(sorted(p.name for p in out_dir.iterdir()),
                         ["export-duplicates.zip", "export-empty.zip", "export-organize.zip"])

    def test_manifest_cells_cannot_run_as_formulas(self) -> None:
        a = self.alice
        jid = self.create(a, "organizer")["job_id"]
        self.upload(a, jid, "=HYPERLINK(1).txt", b"same\n")
        self.upload(a, jid, "copy/=HYPERLINK(1).txt", b"same\n")
        a["client"].post(f"/api/cloud/jobs/{jid}/analyze", headers=self._h(a))
        copy, _ = self.dup_copy(self.analysis(a, jid))
        self.export(a, jid, self.body("duplicates", dups=[copy]))
        _, _, zf = self.zip_of(a, jid)
        text = zf.read(MANIFEST).decode("utf-8")
        for line in text.splitlines()[1:]:
            for value in next(csv.reader([line])):
                self.assertFalse(value[:1] in ("=", "+", "-", "@"), value)
