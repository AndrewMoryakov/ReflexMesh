"""Platform-independent checks for fresh candidate output directories."""
import importlib.util
import tempfile
import unittest
from pathlib import Path


BUILD = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "build.py"
spec = importlib.util.spec_from_file_location("windows_build", BUILD)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class WindowsPackaging(unittest.TestCase):
    def test_hardening_gates_are_shipped_in_the_installed_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            build.acceptance(stage)
            for name in ("test_v06_harden_ipc.py", "test_v06_harden_chain.py",
                         "test_v06_harden_browser_boundary.py", "test_windows_bundle_integrity.py"):
                self.assertEqual((stage / "acceptance" / "tests" / name).read_bytes(),
                                 (build.ROOT / "tests" / name).read_bytes())

    def test_strip_generated_bytecode_before_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            (stage / "mod.py").write_text("value = 1", encoding="utf-8")
            (stage / "mod.pyc").write_bytes(b"cache")
            cache = stage / "__pycache__"
            cache.mkdir()
            (cache / "mod.cpython-313.opt-1.pyc").write_bytes(b"cache")
            build.strip_bytecode(stage)
            self.assertEqual(list(stage.iterdir()), [stage / "mod.py"])
            self.assertEqual((stage / "mod.py").read_text(encoding="utf-8"), "value = 1")

    def test_bytecode_without_source_fails_build_not_silent_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            orphan = stage / "orphan.pyc"
            orphan.write_bytes(b"bytecode only")
            with self.assertRaises(RuntimeError):
                build.strip_bytecode(stage)
            self.assertTrue(orphan.is_file())

    def test_default_builds_cannot_reuse_previous_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "dist"
            first = build.create_output_directory(parent)
            artifact = first / "ReflexMesh-Setup-deadbeef0000-x64.exe"
            artifact.write_bytes(b"first build")
            second = build.create_output_directory(parent)
            self.assertNotEqual(first, second)
            self.assertEqual(artifact.read_bytes(), b"first build")
            self.assertEqual(list(second.iterdir()), [])

    def test_explicit_folder_exclusively_reserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "dist"
            explicit = parent / "candidate"
            self.assertEqual(build.create_output_directory(parent, explicit), explicit.resolve())
            for previous in (None, b"accepted"):
                if previous is not None:
                    (explicit / "receipt.json").write_bytes(previous)
                with self.assertRaises(FileExistsError):
                    build.create_output_directory(parent, explicit)
            self.assertEqual((explicit / "receipt.json").read_bytes(), b"accepted")
