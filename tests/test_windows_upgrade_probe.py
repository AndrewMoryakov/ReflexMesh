"""Portable semantics test for the native acceptance data-preservation probe."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reflexmesh.workbench import core

SOURCE = Path(__file__).resolve().parents[1] / "packaging/windows/upgrade_probe.py"
SPEC = importlib.util.spec_from_file_location("upgrade_probe", SOURCE)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class UpgradeProbe(unittest.TestCase):
    def test_seed_reopen_duplicate_admission_and_refuse_existing_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            chrome = str(Path(tmp) / "chrome.exe")
            # This exercises the real settings and SQLite logic. Native DPAPI
            # is a separate required test on the disposable Windows machine.
            with patch.object(core, "data_root", return_value=root), patch.object(
                    core, "_dpapi", side_effect=lambda value, decrypt=False: value[::-1]):
                probe.probe(root, chrome, seed=True)
                settings = (root / "settings.json").read_bytes()
                self.assertNotIn(probe.KEY.encode(), settings)
                before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
                probe.probe(root, chrome, seed=False)
                with self.assertRaises(FileExistsError):
                    probe.probe(root, chrome, seed=True)
                self.assertEqual(before, {p.relative_to(root): p.read_bytes()
                                          for p in root.rglob("*") if p.is_file()})
                with self.assertRaises(ValueError):
                    probe.probe(Path(tmp) / "unrelated", chrome, seed=True)
                self.assertFalse((Path(tmp) / "unrelated").exists())

    def test_damaged_download_does_not_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            chrome = str(Path(tmp) / "chrome.exe")
            with patch.object(core, "data_root", return_value=root), patch.object(
                    core, "_dpapi", side_effect=lambda value, decrypt=False: value[::-1]):
                probe.probe(root, chrome, seed=True)
                (root / "sessions/example/downloads/statement.txt").write_bytes(b"wrong")
                with self.assertRaisesRegex(RuntimeError, "operator data"):
                    probe.probe(root, chrome, seed=False)


if __name__ == "__main__":
    unittest.main()
