"""
Production Regression Repair, Phase 2: converter reliability (cloud/web converter).

Synthetic files and temporary folders only. Covers:
- every output of a multi-page PDF -> images and multi-slide PPTX -> PNG conversion is
  recorded, named page by page and downloadable (one by one and as one ZIP);
- mixed batches: unsupported uploads are refused one by one, unreadable files are
  skipped and reported, the rest convert;
- failure categories reach the user as safe messages (no paths, no exception text) and
  the logs as diagnostics (no file names); leftovers of a failed conversion are removed;
- finished jobs stop counting toward the active-job cap;
- inspection is cached per upload set, and never imports pdf2docx.
"""

from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from cloud import sandbox
from cloud.convert_child import classify_failure
from cloud.sandbox import SandboxError
from cloud.service import CONVERSION_ERROR_MESSAGES, safe_inspection_message
from test_cloud_phase3 import CloudPhase3Base, _png_bytes

BACKEND_DIR = Path(__file__).resolve().parent


def _pdf_bytes(pages: int) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=200, height=120)
        page.insert_text((20, 60), f"Synthetic page {i + 1}")
    data = doc.tobytes()
    doc.close()
    return data


def _pptx_bytes(slides: int) -> bytes:
    from pptx import Presentation

    prs = Presentation()
    for i in range(slides):
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = f"Synthetic slide {i + 1}"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


class ConverterPhase2Base(CloudPhase3Base):
    MAX_FILE = 2 * 1024 * 1024
    MAX_BATCH = 8 * 1024 * 1024

    def convert(self, user, jid: str, target: str, expect: int = 200):
        r = user["client"].post(f"/api/cloud/jobs/{jid}/convert", headers=self._h(user), json={"target_format": target})
        self.assertEqual(r.status_code, expect, r.text)
        return self.job(user, jid)


class MultiOutputTests(ConverterPhase2Base):
    def test_multi_page_pdf_to_png_records_every_page(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "report.pdf", _pdf_bytes(3))
        job = self.convert(a, jid, "PNG")
        self.assertEqual(job["status"], "COMPLETED", job)
        names = [o["name"] for o in job["outputs"]]
        self.assertEqual(sorted(names), ["report_page_1.png", "report_page_2.png", "report_page_3.png"])
        item = job["result"]["items"][0]
        self.assertEqual(len(item["output_file_ids"]), 3)
        self.assertEqual(item["output_file_id"], item["output_file_ids"][0])
        by_id = {o["file_id"]: o["name"] for o in job["outputs"]}
        self.assertEqual([by_id[i] for i in item["output_file_ids"]],
                         ["report_page_1.png", "report_page_2.png", "report_page_3.png"])  # page order
        for o in job["outputs"]:
            dl = a["client"].get(f"/api/cloud/jobs/{jid}/files/{o['file_id']}/download")
            self.assertEqual(dl.status_code, 200)
            self.assertTrue(dl.content.startswith(b"\x89PNG"))
        self.assert_no_server_path(job)

    def test_jpg_and_webp_pages_keep_their_extension(self) -> None:
        a = self.alice
        for target, ext, magic in (("JPG", ".jpg", b"\xff\xd8"), ("WEBP", ".webp", b"RIFF")):
            jid = self.create(a, "converter")["job_id"]
            self.upload(a, jid, "two.pdf", _pdf_bytes(2))
            job = self.convert(a, jid, target)
            self.assertEqual(sorted(o["name"] for o in job["outputs"]), [f"two_page_1{ext}", f"two_page_2{ext}"])
            first = job["outputs"][0]
            self.assertTrue(a["client"].get(f"/api/cloud/jobs/{jid}/files/{first['file_id']}/download").content.startswith(magic))

    def test_single_page_pdf_keeps_the_plain_name(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "one.pdf", _pdf_bytes(1))
        self.assertEqual([o["name"] for o in self.convert(a, jid, "PNG")["outputs"]], ["one.png"])

    def test_multi_slide_pptx_to_png_records_every_slide(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "deck.pptx", _pptx_bytes(3))
        targets = {t["target_format"] for t in a["client"].get(f"/api/cloud/jobs/{jid}/inspect").json()["compatible_targets"]}
        self.assertIn("PNG", targets)
        job = self.convert(a, jid, "PNG")
        self.assertEqual(job["status"], "COMPLETED", job)
        self.assertEqual(sorted(o["name"] for o in job["outputs"]),
                         ["deck_slide_1.png", "deck_slide_2.png", "deck_slide_3.png"])
        self.assertEqual(len(job["result"]["items"][0]["output_file_ids"]), 3)

    def test_two_files_in_one_batch_keep_separate_page_sets(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "a.pdf", _pdf_bytes(2))
        self.upload(a, jid, "b.pdf", _pdf_bytes(2))
        job = self.convert(a, jid, "PNG")
        self.assertEqual(job["result"]["completed_count"], 2)
        self.assertEqual(sorted(o["name"] for o in job["outputs"]),
                         ["a_page_1.png", "a_page_2.png", "b_page_1.png", "b_page_2.png"])
        ids = [set(i["output_file_ids"]) for i in job["result"]["items"]]
        self.assertFalse(ids[0] & ids[1])

    def test_download_all_as_zip(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "report.pdf", _pdf_bytes(3))
        self.convert(a, jid, "PNG")
        r = a["client"].get(f"/api/cloud/jobs/{jid}/outputs.zip")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["content-type"], "application/zip")
        self.assertIn("TaskPilot-converted.zip", r.headers["content-disposition"])
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            self.assertEqual(sorted(zf.namelist()), ["report_page_1.png", "report_page_2.png", "report_page_3.png"])
        # the temporary ZIP is removed after sending; nothing extra remains in storage
        work = self.svc.storage.job_dir(a["id"], jid) / "work"
        self.assertEqual([p.name for p in work.glob("outputs-*.zip")], [])
        # another user cannot fetch it; an unconverted job has nothing to zip
        self.assertEqual(self.bob["client"].get(f"/api/cloud/jobs/{jid}/outputs.zip").status_code, 404)
        empty = self.create(a, "converter")["job_id"]
        self.assertEqual(a["client"].get(f"/api/cloud/jobs/{empty}/outputs.zip").status_code, 404)

    def test_sandbox_returns_every_output(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="tp_p2_sbx_", dir=self.tmp))
        src = tmp / "in" / "doc.pdf"
        src.parent.mkdir()
        src.write_bytes(_pdf_bytes(2))
        out = tmp / "out"
        out.mkdir()
        res = sandbox.run_conversion({"op": "item", "source": str(src), "source_format": "PDF", "target": "PNG",
                                      "mode": None, "out_dir": str(out), "reserved": []}, work_dir=tmp / "work")
        self.assertEqual([Path(p).name for p in res["outputs"]], ["doc_page_1.png", "doc_page_2.png"])
        self.assertEqual(res["output"], res["outputs"][0])


class MixedBatchTests(ConverterPhase2Base):
    def test_unsupported_uploads_are_refused_one_by_one(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "one.png", _png_bytes())
        self.assertEqual(self.put(a, jid, "tool.exe", b"MZ").status_code, 415)
        self.assertEqual(self.put(a, jid, "archive.zip", b"PK").status_code, 415)
        self.upload(a, jid, "two.png", _png_bytes((10, 200, 10)))  # the job still takes files
        job = self.convert(a, jid, "JPG")
        self.assertEqual(sorted(o["name"] for o in job["outputs"]), ["one.jpg", "two.jpg"])

    def test_unreadable_file_is_skipped_and_reported(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "good.png", _png_bytes())
        self.upload(a, jid, "broken.png", b"not an image")
        insp = a["client"].get(f"/api/cloud/jobs/{jid}/inspect").json()
        bad = next(f for f in insp["files"] if f["name"] == "broken.png")
        self.assertFalse(bad["valid"])
        self.assertTrue(bad["error_message"].endswith("."))
        self.assertNotIn("(", bad["error_message"])  # no parser exception text
        self.assert_no_server_path(insp)
        job = self.convert(a, jid, "JPG")
        self.assertEqual(job["status"], "COMPLETED")
        self.assertEqual([o["name"] for o in job["outputs"]], ["good.jpg"])
        skipped = [i for i in job["result"]["items"] if i["status"] == "SKIPPED"]
        self.assertEqual([(i["name"], i["error_code"]) for i in skipped], [("broken.png", "invalid")])
        self.assertEqual(job["result"]["skipped_count"], 1)

    def test_limits_advertise_the_converter_extensions(self) -> None:
        from conversion.conversion_service import ALL_SUPPORTED_SOURCE_EXTS

        exts = self.alice["client"].get("/api/cloud/limits").json()["converter_extensions"]
        self.assertEqual(exts, list(ALL_SUPPORTED_SOURCE_EXTS))
        for ext in (".svg", ".xlsm", ".ppt", ".log", ".xml", ".pdf", ".pptx"):
            self.assertIn(ext, exts)


class FailureHandlingTests(ConverterPhase2Base):
    def _upload_pngs(self, user, names):
        jid = self.create(user, "converter")["job_id"]
        for n in names:
            self.upload(user, jid, n, _png_bytes())
        return jid

    def test_each_failure_category_has_a_safe_message(self) -> None:
        a = self.alice
        real = sandbox.run_conversion
        for kind in ("timeout", "memory", "too_large", "protected", "unsupported", "failed"):
            jid = self._upload_pngs(a, ["ok.png", "secret-name.png"])

            def fake(request, *, work_dir, limits=None, _kind=kind):
                if request.get("source", "").endswith("secret-name.png"):
                    raise SandboxError("conversion failed (X)", kind=_kind, error_class="SomeError", returncode=1)
                return real(request, work_dir=work_dir, limits=limits)

            with patch("cloud.sandbox.run_conversion", side_effect=fake), \
                    self.assertLogs("taskpilot.cloud", level="WARNING") as logs:
                job = self.convert(a, jid, "JPG")
            self.assertEqual(job["status"], "PARTIAL")
            failed = next(i for i in job["result"]["items"] if i["status"] == "FAILED")
            self.assertEqual(failed["error_code"], kind)
            self.assertEqual(failed["error_message"], CONVERSION_ERROR_MESSAGES[kind])
            self.assert_no_server_path(job)
            line = "\n".join(logs.output)
            self.assertIn(f"kind={kind}", line)
            self.assertIn("error=SomeError", line)
            self.assertNotIn("secret-name", line)
            self.assertNotIn(str(self.storage_root), line)

    def test_all_failed_with_one_cause_names_it(self) -> None:
        a = self.alice
        jid = self._upload_pngs(a, ["a.png", "b.png"])
        with patch("cloud.sandbox.run_conversion", side_effect=SandboxError("conversion timed out", kind="timeout")), \
                self.assertLogs("taskpilot.cloud", level="WARNING"):
            job = self.convert(a, jid, "JPG")
        self.assertEqual(job["status"], "FAILED")
        self.assertEqual(job["error_message"], CONVERSION_ERROR_MESSAGES["timeout"])
        self.assertEqual(job["outputs"], [])

    def test_unexpected_error_is_generic(self) -> None:
        a = self.alice
        jid = self._upload_pngs(a, ["a.png"])
        with patch("cloud.sandbox.run_conversion", side_effect=RuntimeError(f"boom at {self.storage_root}")), \
                self.assertLogs("taskpilot.cloud", level="WARNING") as logs:
            job = self.convert(a, jid, "JPG")
        self.assertEqual(job["status"], "FAILED")
        self.assertEqual(job["result"]["items"][0]["error_message"], CONVERSION_ERROR_MESSAGES["failed"])
        self.assert_no_server_path(job)
        self.assertNotIn(str(self.storage_root), "\n".join(logs.output))

    def test_leftovers_of_a_failed_conversion_are_removed(self) -> None:
        a = self.alice
        jid = self._upload_pngs(a, ["a.png"])
        out_dir = self.svc.storage.area(a["id"], jid, "output")

        def half_done(request, *, work_dir, limits=None):
            Path(request["out_dir"], "a_page_1.png").write_bytes(b"partial")  # e.g. killed mid-way
            raise SandboxError("conversion timed out", kind="timeout")

        with patch("cloud.sandbox.run_conversion", side_effect=half_done), self.assertLogs("taskpilot.cloud", level="WARNING"):
            self.convert(a, jid, "JPG")
        self.assertEqual(list(out_dir.iterdir()), [])

    def test_child_reports_category_not_message(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="tp_p2_child_", dir=self.tmp))
        script = tmp / "fake_child.py"
        script.write_text(textwrap.dedent("""
            import json, sys
            req = json.loads(open(sys.argv[1], encoding="utf-8").read())
            json.dump({"ok": False, "error": "MemoryError", "kind": "memory"}, open(req["result_path"], "w"))
        """), encoding="utf-8")
        with patch.object(sandbox, "CHILD_SCRIPT", script):
            with self.assertRaises(SandboxError) as ctx:
                sandbox.run_conversion({"op": "item"}, work_dir=tmp / "work")
        self.assertEqual((ctx.exception.kind, ctx.exception.error_class), ("memory", "MemoryError"))

    def test_timeout_is_categorized(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="tp_p2_to_", dir=self.tmp))
        script = tmp / "slow.py"
        script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        with patch.object(sandbox, "CHILD_SCRIPT", script):
            with self.assertRaises(SandboxError) as ctx:
                sandbox.run_conversion({"op": "item"}, work_dir=tmp / "work", limits=sandbox.SandboxLimits(timeout_seconds=2))
        self.assertEqual(ctx.exception.kind, "timeout")
        self.assertIn("timed out", str(ctx.exception))

    def test_classify_failure(self) -> None:
        self.assertEqual(classify_failure(MemoryError()), "memory")
        self.assertEqual(classify_failure(subprocess.TimeoutExpired("soffice", 5)), "timeout")
        self.assertEqual(classify_failure(ValueError("Password-protected PDFs cannot be converted.")), "protected")
        self.assertEqual(classify_failure(ValueError("Unsupported PDF target format: EXE")), "unsupported")
        self.assertEqual(classify_failure(RuntimeError("LibreOffice headless (soffice) is required for this conversion")),
                         "unsupported")
        import errno

        self.assertEqual(classify_failure(OSError(errno.EFBIG, "File too large")), "too_large")
        self.assertEqual(classify_failure(KeyError("x")), "failed")

    @unittest.skipUnless(os.name == "posix", "signals apply on Linux only")
    def test_exit_signals_are_categorized(self) -> None:
        import signal

        self.assertEqual(sandbox._kind_for_exit(-signal.SIGKILL), "memory")
        self.assertEqual(sandbox._kind_for_exit(-signal.SIGXCPU), "timeout")
        self.assertEqual(sandbox._kind_for_exit(-signal.SIGXFSZ), "too_large")
        self.assertEqual(sandbox._kind_for_exit(1), "failed")

    def test_safe_inspection_message(self) -> None:
        self.assertEqual(safe_inspection_message("PDF appears corrupted or unreadable (cannot open broken document)."),
                         "PDF appears corrupted or unreadable.")
        self.assertEqual(safe_inspection_message("Image file appears corrupted or unreadable (cannot identify image file 'a (1).png')."),
                         "Image file appears corrupted or unreadable.")
        self.assertEqual(safe_inspection_message("Format '.exe' is not supported for conversion."),
                         "Format '.exe' is not supported for conversion.")
        self.assertEqual(safe_inspection_message("cannot read /var/lib/taskpilot/jobs/u/j/input/a.png"),
                         "This file could not be read.")
        self.assertEqual(safe_inspection_message(r"bad C:\Users\x\a.png"), "This file could not be read.")
        self.assertIsNone(safe_inspection_message(None))


class JobLifecycleTests(ConverterPhase2Base):
    def test_finished_jobs_do_not_count_toward_the_active_cap(self) -> None:
        a = self.alice
        for i in range(5):
            jid = self.create(a, "converter")["job_id"]
            self.upload(a, jid, f"p{i}.png", _png_bytes())
            self.assertEqual(self.convert(a, jid, "JPG")["status"], "COMPLETED")
        # five finished conversions, files still downloadable, and new work is allowed
        self.assertEqual(sum(1 for j in a["client"].get("/api/cloud/jobs").json() if j["files_available"]), 5)
        open_jobs = [self.create(a, "converter")["job_id"] for _ in range(5)]
        self.create(a, "converter", expect=429)  # in-progress jobs still count
        a["client"].delete(f"/api/cloud/jobs/{open_jobs[0]}", headers=self._h(a))
        self.create(a, "converter")

    def test_failed_jobs_do_not_count_either(self) -> None:
        a = self.alice
        with patch("cloud.sandbox.run_conversion", side_effect=SandboxError("x", kind="failed")), \
                self.assertLogs("taskpilot.cloud", level="WARNING"):
            for i in range(5):
                jid = self.create(a, "converter")["job_id"]
                self.upload(a, jid, "p.png", _png_bytes())
                self.assertEqual(self.convert(a, jid, "JPG")["status"], "FAILED")
        self.create(a, "converter")

    def test_inspection_is_cached_per_upload_set(self) -> None:
        import conversion.conversion_service as cs

        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "one.png", _png_bytes())
        with patch.object(cs, "inspect_files_for_conversion", wraps=cs.inspect_files_for_conversion) as spy:
            first = a["client"].get(f"/api/cloud/jobs/{jid}/inspect").json()
            second = a["client"].get(f"/api/cloud/jobs/{jid}/inspect").json()
            self.assertEqual(first, second)
            self.assertEqual(spy.call_count, 1)
            self.upload(a, jid, "two.png", _png_bytes())  # a new upload changes the inspection
            self.assertEqual(len(a["client"].get(f"/api/cloud/jobs/{jid}/inspect").json()["files"]), 2)
            self.assertEqual(spy.call_count, 2)
            self.convert(a, jid, "JPG")  # reuses the inspection
            self.assertEqual(spy.call_count, 2)

    def test_second_convert_is_refused_without_reinspecting(self) -> None:
        a = self.alice
        jid = self.create(a, "converter")["job_id"]
        self.upload(a, jid, "one.png", _png_bytes())
        self.convert(a, jid, "JPG")
        self.convert(a, jid, "JPG", expect=409)


class InspectionMemoryTests(unittest.TestCase):
    def test_inspection_does_not_import_pdf2docx(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="tp_p2_insp_"))
        self.addCleanup(__import__("shutil").rmtree, tmp, True)
        pdf = tmp / "doc.pdf"
        pdf.write_bytes(_pdf_bytes(2))
        png = tmp / "pic.png"
        png.write_bytes(_png_bytes())
        probe = textwrap.dedent("""
            import json, sys
            sys.path.insert(0, sys.argv[1])
            from conversion.conversion_service import inspect_files_for_conversion
            r = inspect_files_for_conversion(sys.argv[3:], desktop_override=sys.argv[2])
            print(json.dumps({"valid": r.valid_count, "targets": [t.target_format for t in r.compatible_targets],
                              "loaded": sorted(m for m in ("pdf2docx", "cv2", "numpy") if m in sys.modules)}))
        """)
        out = subprocess.run([sys.executable, "-I", "-c", probe, str(BACKEND_DIR), str(tmp), str(pdf), str(png)],
                             capture_output=True, text=True, timeout=120, check=True, stdin=subprocess.DEVNULL)
        data = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(data["valid"], 2)
        self.assertEqual(data["loaded"], [])

    def test_library_presence_matches_detection(self) -> None:
        from conversion.conversion_service import _detect_libraries, _library_presence

        self.assertEqual(_library_presence(), _detect_libraries())


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    unittest.main()
