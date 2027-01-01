"""Offline evidence for a borrowed-browser export; never a completed task."""
import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from reflexmesh.runtime.browser_download import DownloadEvidenceError, inspect_download, run_inspect_download
from reflexmesh.runtime.browser_download_note import DownloadNoteProvider, download_summary


class DownloadNoteForDecision(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def add(self, name, data=b"x"):
        (self.folder / name).write_bytes(data)

    def test_nothing_to_report_adds_nothing(self):
        self.assertIsNone(download_summary(None))
        self.assertIsNone(download_summary(self.folder / "missing"))
        (self.folder / "directory").mkdir()
        self.add(".com.google.Chrome.a1b2c3")
        self.add("reserved.pdf", b"")
        self.assertIsNone(download_summary(self.folder))

    def test_counts_and_known_types_without_names(self):
        self.add("Ivanov 40817810.PDF")
        self.add("statement.40817810")
        self.add("J.Smith")
        self.add("noextension")
        summary = download_summary(self.folder)
        self.assertEqual((summary["saved"], summary["in_progress"]), (4, 0))
        self.assertEqual(summary["types"], ["other", "pdf"])
        for private in ("ivanov", "40817810", "smith"):
            self.assertNotIn(private, json.dumps(summary).lower())

    def test_unfinished_file_is_not_reported_as_saved(self):
        self.add("statement.pdf.crdownload")
        summary = download_summary(self.folder)
        self.assertEqual((summary["saved"], summary["in_progress"], summary["types"]), (0, 1, []))

    def test_only_the_request_carries_the_note_and_only_for_this_attempts_files(self):
        shown = []
        inner = SimpleNamespace(decide=lambda state, questions: shown.append(state), model="m")
        self.add("january.pdf")  # left by an earlier attempt of the same session
        provider = DownloadNoteProvider(inner, SimpleNamespace(download_dir=self.folder))
        state = {"goal": "g", "observation": {"summary": "page"}}
        provider.decide(state, {})
        self.assertIs(shown[0], state)
        self.add("february.csv")
        provider.decide(state, {})
        self.assertEqual(shown[1]["observation"]["downloads"]["saved"], 1)
        self.assertEqual(shown[1]["observation"]["downloads"]["types"], ["csv"])
        self.assertEqual(state, {"goal": "g", "observation": {"summary": "page"}})  # the harness's copy is untouched
        self.assertEqual(provider.model, "m")


class DownloadObservation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name).resolve() / "run"
        self.run.mkdir()
        self.folder = self.run / "downloads-fixture"
        self.folder.mkdir()
        self.file = self.folder / "statement.pdf"
        self.data = b"%PDF-1.7\nfixture-only\n%%EOF\n"
        self.file.write_bytes(self.data)
        self.result = {"schema_version": "browser-result/0.1", "attempt_id": "a" * 32,
                       "attempt_status": "incomplete", "components": {"session_mode": "attached"},
                       "cleanup": {"browser_owned": False, "status": "detached",
                                   "download_dir": str(self.folder)}}
        self.save()

    def save(self):
        (self.run / "result.json").write_text(json.dumps(self.result), encoding="utf-8")

    def inspect(self, name="statement.pdf", **kwargs):
        return inspect_download(self.run, name, wait_seconds=.3, **kwargs)

    def test_file_identity_never_changes_task_outcome(self):
        evidence = self.inspect(sha256=hashlib.sha256(self.data).hexdigest())
        self.assertEqual(evidence["file_status"], "observed_stable")
        self.assertEqual(evidence["size_bytes"], len(self.data))
        self.assertEqual(evidence["expected_sha256_match"], "pass")
        self.assertEqual(evidence["pdf_markers"], "present")
        self.assertEqual(evidence["document_identity"], "unknown")
        self.assertEqual(evidence["server_effect"], "unknown")
        self.assertEqual(evidence["attempt_status"], "incomplete")
        self.assertEqual(json.loads((self.run / "result.json").read_text()), self.result)
        self.assertEqual(self.inspect()["expected_sha256_match"], "unknown")

    def test_digest_mismatch_and_fake_pdf_do_not_pass(self):
        self.file.write_bytes(b"<html>Session expired</html>")
        evidence = self.inspect(sha256=hashlib.sha256(self.data).hexdigest())
        self.assertEqual(evidence["pdf_markers"], "missing")
        self.assertEqual(evidence["expected_sha256_match"], "fail")
        capture = io.StringIO()
        args = SimpleNamespace(run_dir=str(self.run), file=self.file.name, sha256=None, wait_seconds=.3)
        with contextlib.redirect_stdout(capture):
            self.assertEqual(run_inspect_download(args), 3)
        self.assertNotIn("Session expired", capture.getvalue())

    def test_missing_empty_partial_and_pending_not_accepted(self):
        self.file.unlink()
        with self.assertRaisesRegex(DownloadEvidenceError, "download_not_stable"):
            self.inspect()
        self.file.touch()
        with self.assertRaisesRegex(DownloadEvidenceError, "download_not_stable"):
            self.inspect()
        self.file.write_bytes(self.data)
        (self.folder / "another.pdf.crdownload").write_bytes(b"partial")
        with self.assertRaisesRegex(DownloadEvidenceError, "download_not_stable"):
            self.inspect()

    def test_filename_path_escape_and_windows_streams(self):
        for name in ("../other.pdf", "/etc/passwd", r"..\thing", "C:thing.pdf",
                     "statement.pdf:stream", "CON.pdf", "trailing.", "x.crdownload", "x\n.pdf"):
            with self.subTest(name=name), self.assertRaisesRegex(DownloadEvidenceError, "invalid_filename"):
                self.inspect(name)

    def test_different_run_and_unverified_cleanup_rejected(self):
        self.result["cleanup"]["download_dir"] = str(self.run.parent)
        self.save()
        with self.assertRaisesRegex(DownloadEvidenceError, "download_dir_outside_run"):
            self.inspect()
        self.result["cleanup"]["download_dir"] = str(self.folder)
        for status in ("unknown", "retained", "closed"):
            self.result["cleanup"]["status"] = status
            self.save()
            with self.assertRaisesRegex(DownloadEvidenceError, "not_detached"):
                self.inspect()

    def test_detached_handoff_uses_only_own_chain_downloads(self):
        chain, session = "b" * 32, "c" * 32
        parent = self.run.parent / ("chain-" + chain)
        parent.mkdir()
        attempt = parent / "attempt-2"
        attempt.mkdir()
        folder = parent / "downloads-chain"
        folder.mkdir()
        (folder / self.file.name).write_bytes(self.data)
        self.result.update(chain_id=chain, session_id=session)
        self.result["cleanup"].update(download_scope="chain", download_chain_id=chain,
                                      download_session_id=session, download_dir=str(folder))
        self.run = attempt
        self.save()
        self.assertEqual(self.inspect()["chain_id"], chain)
        for changes in ({"download_chain_id": "d" * 32}, {"download_session_id": "d" * 32},
                        {"download_dir": str(self.folder)}, {"status": "retained"}):
            old = dict(self.result["cleanup"])
            self.result["cleanup"].update(changes)
            self.save()
            with self.assertRaises(DownloadEvidenceError):
                self.inspect()
            self.result["cleanup"] = old

    def test_symlink_not_read(self):
        real = self.run / "unrelated.pdf"
        real.write_bytes(self.data)
        self.file.unlink()
        try:
            self.file.symlink_to(real)
        except (OSError, NotImplementedError):
            self.skipTest("symlink unavailable on host")
        with self.assertRaisesRegex(DownloadEvidenceError, "unsafe_path"):
            self.inspect()

    def test_bad_digest_and_wait(self):
        with self.assertRaisesRegex(DownloadEvidenceError, "invalid_sha256"):
            self.inspect(sha256="not-a-digest")
        for wait in (float("nan"), float("inf"), 0, 31, True):
            with self.subTest(wait=wait), self.assertRaisesRegex(DownloadEvidenceError, "invalid_wait_seconds"):
                inspect_download(self.run, self.file.name, wait_seconds=wait)

    def test_file_mutation_during_digest_is_not_evidence(self):
        from unittest.mock import patch
        from reflexmesh.runtime import browser_download
        original = browser_download._digest
        def change(path, identity, deadline):
            path.write_bytes(path.read_bytes() + b"changed")
            return original(path, identity, deadline)
        with patch.object(browser_download, "_digest", side_effect=change):
            with self.assertRaisesRegex(DownloadEvidenceError, "download_not_stable"):
                self.inspect()

    def test_cli_outputs_only_evidence_not_absolute_path(self):
        from reflexmesh.cli import main
        capture = io.StringIO()
        with contextlib.redirect_stdout(capture):
            code = main(["browser", "inspect-download", "--run-dir", str(self.run), "--file", self.file.name])
        self.assertEqual(code, 0)
        self.assertNotIn(str(self.run), capture.getvalue())
        self.assertEqual(json.loads(capture.getvalue())["document_identity"], "unknown")


if __name__ == "__main__":
    unittest.main()
