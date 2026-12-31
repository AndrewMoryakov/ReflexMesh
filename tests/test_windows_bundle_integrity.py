"""Portable inventory and installed payload tampering checks (no native UI)."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reflexmesh.workbench import bundle_integrity as integrity


COMMIT = "a" * 40
MANIFEST = {
    "source_commit": COMMIT,
    "platform": "windows-x64",
    "python": "3.13.4",
    "systemone_harness_commit": "b" * 40,
    "browser_use_commit": "c" * 40,
    "bundled_browser": True,
    "packages": [{"name": "sample", "version": "1.0.0"}],
}


def write_metadata(path, value):
    path.write_text(json.dumps(value, ensure_ascii=True), encoding="utf-8")


class BundleIntegrity(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / "installed preview"
        self.payload = self.make_payload(self.bundle)
        self.identity = integrity.create_bundle_metadata(self.bundle, MANIFEST)

    @staticmethod
    def make_payload(bundle, data=b"runtime"):
        (bundle / "python").mkdir(parents=True)
        (bundle / "browsers" / "empty").mkdir(parents=True)
        (bundle / "acceptance" / "tests").mkdir(parents=True)
        payload = bundle / "python" / "python.exe"
        payload.write_bytes(data)
        (bundle / "browsers" / "chromium.exe").write_bytes(b"browser")
        (bundle / "acceptance" / "tests" / "test_demo.py").write_bytes(b"test")
        return payload

    def verify(self, **kwargs):
        return integrity.verify_bundle(self.bundle, expected_commit=COMMIT, **kwargs)

    def test_exact_payload_and_identity_include_all_assets(self):
        self.assertEqual(self.verify(installed=False), self.identity)
        self.assertEqual(self.verify(expected_manifest_sha256=self.identity["manifest_sha256"]),
                         self.identity)
        self.assertEqual(self.identity["inventory_files"], 3)
        self.assertEqual(self.identity["inventory_bytes"], len(b"runtimebrowsertest"))
        with self.assertRaises(integrity.BundleIntegrityError):
            integrity.verify_bundle(self.bundle, expected_commit="d" * 40)
        with self.assertRaises(integrity.BundleIntegrityError):
            self.verify(expected_manifest_sha256="0" * 64)
        with self.assertRaises(integrity.BundleIntegrityError):
            integrity.create_bundle_metadata(self.bundle, MANIFEST)

    def test_identical_payload_deterministic_same_commit_change_is_new_identity(self):
        identical = self.root / "identical"
        self.make_payload(identical)
        self.assertEqual(integrity.create_bundle_metadata(identical, MANIFEST), self.identity)
        changed = self.root / "changed"
        self.make_payload(changed, b"Runtime")
        new = integrity.create_bundle_metadata(changed, MANIFEST)
        self.assertEqual(new["source_commit"], self.identity["source_commit"])
        self.assertNotEqual(new["inventory_sha256"], self.identity["inventory_sha256"])
        self.assertNotEqual(new["manifest_sha256"], self.identity["manifest_sha256"])

    def test_tamper_same_size_and_mtime_is_detected(self):
        original = self.payload.stat()
        self.payload.write_bytes(b"Runtime")
        os.utime(self.payload, ns=(original.st_atime_ns, original.st_mtime_ns))
        with self.assertRaisesRegex(integrity.BundleIntegrityError, "hash/size mismatch"):
            self.verify()

    def test_missing_and_untracked_files_directories_and_cache_refused(self):
        self.payload.unlink()
        with self.assertRaisesRegex(integrity.BundleIntegrityError, "Missing payload file"):
            self.verify()
        self.payload.write_bytes(b"runtime")
        extra = self.bundle / "python" / "evil.pyd"
        extra.write_bytes(b"payload")
        with self.assertRaisesRegex(integrity.BundleIntegrityError, "Unexpected payload file"):
            self.verify()
        extra.unlink()
        cache = self.bundle / "python" / "__pycache__"
        cache.mkdir()
        (cache / "fake.cpython-313.pyc").write_bytes(b"bytecode")
        with self.assertRaisesRegex(integrity.BundleIntegrityError, "Generated Python cache"):
            self.verify()
        (cache / "fake.cpython-313.pyc").unlink()
        cache.rmdir()
        (self.bundle / "browsers" / "empty").rmdir()
        with self.assertRaisesRegex(integrity.BundleIntegrityError, "Missing payload directory"):
            self.verify()

    def test_only_exact_fresh_inno_uninstall_files_are_exempt(self):
        for name in sorted(integrity.INSTALLER_FILES):
            (self.bundle / name).write_bytes(b"generated")
        self.assertEqual(self.verify(installed=True), self.identity)
        with self.assertRaises(integrity.BundleIntegrityError):
            self.verify(installed=False)
        extra = self.bundle / "unins001.exe"
        extra.write_bytes(b"unexpected")
        with self.assertRaises(integrity.BundleIntegrityError):
            self.verify()
        extra.unlink()
        nested = self.bundle / "python" / "unins000.exe"
        nested.write_bytes(b"unexpected")
        with self.assertRaises(integrity.BundleIntegrityError):
            self.verify()
        nested.unlink()
        (self.bundle / "unins000.exe").unlink()
        (self.bundle / "unins000.EXE").write_bytes(b"alias")
        with self.assertRaises(integrity.BundleIntegrityError):
            self.verify()

    def test_inventory_and_manifest_exact_bytes_are_bound(self):
        inventory_path = self.bundle / integrity.INVENTORY_NAME
        inventory_path.write_bytes(inventory_path.read_bytes() + b"\n")
        with self.assertRaisesRegex(integrity.BundleIntegrityError, "Inventory SHA-256"):
            self.verify()
        manifest_path = self.bundle / integrity.MANIFEST_NAME
        manifest_path.write_bytes(manifest_path.read_bytes() + b"\n")
        with self.assertRaisesRegex(integrity.BundleIntegrityError, "Manifest SHA-256"):
            self.verify(expected_manifest_sha256=self.identity["manifest_sha256"])

    def replace_inventory(self, doc):
        path = self.bundle / integrity.INVENTORY_NAME
        write_metadata(path, doc)
        manifest_path = self.bundle / integrity.MANIFEST_NAME
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["inventory_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest["inventory_files"] = len(doc["files"])
        manifest["inventory_bytes"] = sum(row["size"] for row in doc["files"])
        write_metadata(manifest_path, manifest)

    def test_metadata_rejects_traversal_aliases_and_reserved_devices(self):
        original = json.loads((self.bundle / integrity.INVENTORY_NAME).read_text(encoding="utf-8"))
        for path in ("../outside", "/absolute", "C:/file", "python/../file",
                     "python\\file", "python/file:stream", "python/name.", "python/name ",
                     "python/NUL.txt", "python/COM¹.txt", "python/aux .txt",
                     "python/invalid?name", "python/\x00bad", "python/\ud800",
                     "python//file", "python/__PYCACHE__/f.pyc", "python/module.pyc",
                     "manifest.json", "Inventory.JSON", "unins000.exe"):
            with self.subTest(path=repr(path)):
                doc = json.loads(json.dumps(original))
                doc["files"][0]["path"] = path
                doc["files"].sort(key=lambda row: row["path"])
                self.replace_inventory(doc)
                with self.assertRaises(integrity.BundleIntegrityError):
                    self.verify()

    def test_metadata_rejects_case_collision_missing_parent_and_file_dir_alias(self):
        original = json.loads((self.bundle / integrity.INVENTORY_NAME).read_text(encoding="utf-8"))
        for path in ("PYTHON/python.exe", "python", "unknown/subfile", "python/python.exe"):
            with self.subTest(path=path):
                doc = json.loads(json.dumps(original))
                doc["files"].append({"path": path, "size": 0, "sha256": "0"*64})
                doc["files"].sort(key=lambda row: row["path"])
                self.replace_inventory(doc)
                with self.assertRaises(integrity.BundleIntegrityError):
                    self.verify()

    def test_duplicate_json_keys_and_invalid_totals_refused(self):
        path = self.bundle / integrity.MANIFEST_NAME
        original = path.read_bytes()
        path.write_bytes(b'{"source_commit":"aa",' + original[1:])
        with self.assertRaisesRegex(integrity.BundleIntegrityError, "Duplicate"):
            self.verify()
        for value in (True, -1, 0, 3.0):
            with self.subTest(value=value):
                manifest = json.loads(original)
                manifest["inventory_files"] = value
                write_metadata(path, manifest)
                with self.assertRaises(integrity.BundleIntegrityError):
                    self.verify()

    def test_payload_links_and_reparse_points_refused(self):
        # Hardlinks are non-reparse aliases and need separate rejection.
        alias = self.root / "hardlink"
        os.link(self.payload, alias)
        with self.assertRaisesRegex(integrity.BundleIntegrityError, "Link or special"):
            self.verify()
        alias.unlink()
        # Symlink creation on non-admin Windows can require Developer Mode;
        # use a synthetic Windows reparse attribute everywhere and perform
        # an additional real symlink check on POSIX rather than skipping.
        normal_lstat = Path.lstat
        def reparse(path, *args, **kwargs):
            st = normal_lstat(path, *args, **kwargs)
            if path == self.payload:
                return mock.Mock(st_mode=st.st_mode, st_nlink=st.st_nlink,
                                 st_file_attributes=getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
            return st
        with mock.patch.object(Path, "lstat", reparse):
            with self.assertRaisesRegex(integrity.BundleIntegrityError, "Link or special"):
                self.verify()
        if os.name != "nt":
            self.payload.unlink()
            target = self.root / "outside"
            target.write_bytes(b"runtime")
            self.payload.symlink_to(target)
            with self.assertRaisesRegex(integrity.BundleIntegrityError, "Link or special"):
                self.verify()

    def test_root_directory_and_metadata_are_not_allowed_to_be_links(self):
        normal_lstat = Path.lstat
        for flagged in (self.bundle, self.bundle / integrity.MANIFEST_NAME,
                        self.bundle / integrity.INVENTORY_NAME, self.bundle / "python"):
            def reparse(path, *args, **kwargs):
                st = normal_lstat(path, *args, **kwargs)
                if path == flagged:
                    return mock.Mock(st_mode=st.st_mode, st_nlink=st.st_nlink,
                                     st_file_attributes=getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
                return st
            with self.subTest(path=flagged), mock.patch.object(Path, "lstat", reparse):
                with self.assertRaises(integrity.BundleIntegrityError):
                    self.verify()

    def test_trusted_host_standalone_cli_valid_and_tamper_exit(self):
        argv = [sys.executable, "-I", "-B", str(Path(integrity.__file__)), str(self.bundle),
                "--expected-commit", COMMIT, "--expected-manifest-sha256",
                self.identity["manifest_sha256"], "--installed"]
        result = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), self.identity)
        self.payload.write_bytes(b"corruption")
        result = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Payload file hash/size mismatch", result.stderr)


if __name__ == "__main__":
    unittest.main()
