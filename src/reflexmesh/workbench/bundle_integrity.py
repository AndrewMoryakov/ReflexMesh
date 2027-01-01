"""Strict, unsigned inventory of an immutable Windows installer payload.

Runnable with a trusted host's Python, without importing installed packages.
The inventory proves consistency with a supplied manifest digest, not publisher
identity or protection against a process which can rewrite that trust anchor.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path


MANIFEST_SCHEMA = "reflexmesh-bundle-manifest/2"
INVENTORY_SCHEMA = "reflexmesh-bundle-inventory/1"
MANIFEST_NAME = "manifest.json"
INVENTORY_NAME = "inventory.json"
METADATA = frozenset({MANIFEST_NAME, INVENTORY_NAME})
# Inno creates these outside the input stage on a fresh install. No cache,
# user data, other uninstaller number or other extra file is exempt.
INSTALLER_FILES = frozenset({"unins000.exe", "unins000.dat", "unins000.msg"})
MANIFEST_FIELDS = frozenset({
    "schema", "source_commit", "platform", "python",
    "systemone_harness_commit", "browser_use_commit", "bundled_browser",
    "packages", "inventory_sha256", "inventory_files", "inventory_bytes",
})
BASE_FIELDS = MANIFEST_FIELDS - {
    "schema", "inventory_sha256", "inventory_files", "inventory_bytes",
}
MAX_MANIFEST = 4 * 1024 * 1024
MAX_INVENTORY = 64 * 1024 * 1024
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])\Z",
                    re.IGNORECASE)


class BundleIntegrityError(ValueError):
    """Payload differs from its manifest, is unsafe to scan or is malformed."""


def _fail(message):
    raise BundleIntegrityError(message)


def _require(condition, message):
    if not condition:
        _fail(message)


def _sha(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _nonnegative(value):
    return type(value) is int and value >= 0


def _path_parts(path):
    _require(isinstance(path, str) and bool(path), "Inventory path is not a string")
    try:
        path.encode("utf-8")
    except UnicodeError:
        _fail("Inventory path is not UTF-8")
    parts = path.split("/")
    for part in parts:
        # Windows path aliases: traversal, drive/ADS syntax, trailing spaces
        # and dots, and reserved devices even with an extension.
        _require(bool(part) and part not in {".", ".."} and not part.endswith((" ", "."))
                 and not any(ord(c) < 32 or ord(c) == 127 or c in '<>:"\\|?*'
                             for c in part)
                 and DEVICE.fullmatch(part.split(".", 1)[0].rstrip(" ")) is None,
                 f"Unsafe inventory path: {path!r}")
        _require(part.casefold() != "__pycache__", f"Generated Python cache: {path!r}")
    _require(not parts[-1].casefold().endswith((".pyc", ".pyo")),
             f"Generated Python bytecode: {path!r}")
    return parts


def _register_path(path, kind, paths):
    parts = _path_parts(path)
    for count in range(1, len(parts) + 1):
        prefix = "/".join(parts[:count])
        value = (prefix, kind if count == len(parts) else "directory")
        key = prefix.casefold()
        old = paths.setdefault(key, value)
        _require(old == value, f"Case/type collision: {old[0]!r}, {prefix!r}")


def _regular(st):
    return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1
            and not getattr(st, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _directory(st):
    return (stat.S_ISDIR(st.st_mode)
            and not getattr(st, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _same_file(first, last, *, path_to_handle=False):
    # On Windows, CPython reports creation time as st_ctime for a path and change time for
    # an open handle, so ctime is comparable only between two results read the same way.
    return (_regular(last) and first.st_dev == last.st_dev
            and first.st_ino == last.st_ino and first.st_size == last.st_size
            and first.st_mtime_ns == last.st_mtime_ns
            and ((path_to_handle and os.name == "nt") or first.st_ctime_ns == last.st_ctime_ns))


def _read_file(path, *, limit=None, digest_only=False):
    """Refuse links/special files and obvious changes during a read."""
    before = path.lstat()
    _require(_regular(before), f"Not a regular unlinked payload file: {path.name!r}")
    if limit is not None:
        _require(before.st_size <= limit, f"Metadata too large: {path.name!r}")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        _require(_same_file(before, opened, path_to_handle=True),
                 f"Payload file changed before reading: {path.name!r}")
        if digest_only:
            result = hashlib.file_digest(stream, "sha256").hexdigest()
        else:
            result = stream.read(limit + 1 if limit is not None else -1)
            if limit is not None:
                _require(len(result) <= limit, f"Metadata too large: {path.name!r}")
        _require(_same_file(opened, os.fstat(stream.fileno())),
                 f"Payload file changed during reading: {path.name!r}")
    _require(_same_file(before, path.lstat()),
             f"Payload file changed during reading: {path.name!r}")
    return result, before.st_size


def _strict_json(raw):
    def pairs(items):
        data = {}
        for key, value in items:
            _require(key not in data, f"Duplicate metadata key: {key!r}")
            data[key] = value
        return data

    def constant(_):
        _fail("Non-finite metadata number")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                          parse_constant=constant)
    except (UnicodeError, RecursionError, ValueError) as error:
        if isinstance(error, BundleIntegrityError):
            raise
        raise BundleIntegrityError("Invalid UTF-8 JSON bundle metadata") from error


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _reserved_root(path):
    return "/" not in path and path.casefold() in METADATA | INSTALLER_FILES


def _scan(root, *, metadata, installed):
    """All immutable files and directories, excluding exact metadata names."""
    root = Path(root)
    _require(_directory(root.lstat()), "Bundle root is not an ordinary directory")
    dirs, files, paths = [], [], {}
    excluded = set()
    allowed = (METADATA if metadata else frozenset()) | (
        INSTALLER_FILES if installed else frozenset())

    pending = [(root, "")]
    while pending:
        directory, relative = pending.pop()
        for item in sorted(directory.iterdir(), key=lambda p: p.name):
            path = relative + "/" + item.name if relative else item.name
            st = item.lstat()
            if _directory(st):
                _register_path(path, "directory", paths)
                _require(not _reserved_root(path),
                         f"Reserved metadata name is not a file: {path!r}")
                dirs.append(path)
                pending.append((item, path))
            else:
                _register_path(path, "file", paths)
                _require(_regular(st), f"Link or special payload file: {path!r}")
                if _reserved_root(path):
                    _require(path in allowed, f"Unexpected reserved payload name: {path!r}")
                    excluded.add(path)
                    continue
                digest, size = _read_file(item, digest_only=True)
                files.append({"path": path, "size": size, "sha256": digest})

    if metadata:
        _require(METADATA <= excluded, "Bundle metadata is missing")
    return {"schema": INVENTORY_SCHEMA, "directories": sorted(dirs),
            "files": sorted(files, key=lambda row: row["path"])}


def _validate_manifest(value):
    _require(isinstance(value, dict) and value.keys() == MANIFEST_FIELDS,
             "Unexpected bundle manifest fields")
    _require(value["schema"] == MANIFEST_SCHEMA and value["platform"] == "windows-x64",
             "Unsupported bundle manifest")
    _require(isinstance(value["python"], str) and
             re.fullmatch(r"3\.13\.\d+", value["python"]), "Unexpected Python runtime")
    _require(type(value["bundled_browser"]) is bool, "Invalid bundled_browser")
    for key in ("source_commit", "systemone_harness_commit", "browser_use_commit"):
        _require(_sha(value[key], HEX40), f"Invalid manifest {key}")
    _require(_sha(value["inventory_sha256"], HEX64), "Invalid inventory digest")
    _require(_nonnegative(value["inventory_files"]) and _nonnegative(value["inventory_bytes"]),
             "Invalid inventory totals")
    names = set()
    _require(isinstance(value["packages"], list), "Invalid package list")
    for package in value["packages"]:
        _require(isinstance(package, dict) and package.keys() == {"name", "version"}
                 and all(isinstance(v, str) and v for v in package.values()),
                 "Invalid package metadata")
        name = re.sub(r"[-_.]+", "-", package["name"]).lower()
        _require(name not in names, "Duplicate package metadata")
        names.add(name)


def _validate_inventory(value):
    _require(isinstance(value, dict) and value.keys() == {"schema", "directories", "files"} and
             value["schema"] == INVENTORY_SCHEMA, "Unsupported bundle inventory")
    dirs, files = value["directories"], value["files"]
    _require(isinstance(dirs, list) and all(isinstance(d, str) for d in dirs),
             "Invalid inventory directories")
    _require(isinstance(files, list), "Invalid inventory files")
    _require(dirs == sorted(set(dirs)), "Unsorted or duplicate inventory directory")
    paths = {}
    for path in dirs:
        _register_path(path, "directory", paths)
        _require(not _reserved_root(path), f"Reserved directory: {path!r}")
    file_paths = []
    for row in files:
        _require(isinstance(row, dict) and row.keys() == {"path", "size", "sha256"} and
                 isinstance(row["path"], str) and _nonnegative(row["size"]) and
                 _sha(row["sha256"], HEX64), "Invalid inventory file metadata")
        path = row["path"]
        _register_path(path, "file", paths)
        _require(not _reserved_root(path), f"Reserved inventory file: {path!r}")
        file_paths.append(path)
    _require(file_paths == sorted(set(file_paths)), "Unsorted or duplicate inventory file")
    _require(set(dirs) == {path for path, kind in paths.values() if kind == "directory"},
             "Missing inventory parent directory")


def create_bundle_metadata(bundle, base_manifest):
    """Write inventory and manifest in a fresh stage, verify and return identity."""
    root = Path(bundle)
    _require(isinstance(base_manifest, dict) and base_manifest.keys() == BASE_FIELDS,
             "Unexpected base manifest fields")
    inventory = _scan(root, metadata=False, installed=False)
    raw = _json_bytes(inventory)
    _require(len(raw) <= MAX_INVENTORY, "Inventory too large")
    manifest = dict(base_manifest, schema=MANIFEST_SCHEMA,
                    inventory_sha256=hashlib.sha256(raw).hexdigest(),
                    inventory_files=len(inventory["files"]),
                    inventory_bytes=sum(row["size"] for row in inventory["files"]))
    _validate_manifest(manifest)
    _validate_inventory(inventory)
    manifest_raw = _json_bytes(manifest)
    _require(len(manifest_raw) <= MAX_MANIFEST, "Manifest too large")
    # Exclusive creation: no replacement of metadata from an earlier build.
    with (root / INVENTORY_NAME).open("xb") as stream:
        stream.write(raw)
    with (root / MANIFEST_NAME).open("xb") as stream:
        stream.write(manifest_raw)
    return verify_bundle(root, expected_commit=manifest["source_commit"],
                         expected_manifest_sha256=hashlib.sha256(manifest_raw).hexdigest(),
                         installed=False)


def verify_bundle(bundle, *, expected_commit=None, expected_manifest_sha256=None, installed=True):
    """Return identity only after every payload file/directory matches."""
    root = Path(bundle)
    _require(_directory(root.lstat()), "Bundle root is not an ordinary directory")
    manifest_raw, _ = _read_file(root / MANIFEST_NAME, limit=MAX_MANIFEST)
    manifest_sha256 = hashlib.sha256(manifest_raw).hexdigest()
    if expected_manifest_sha256 is not None:
        _require(_sha(expected_manifest_sha256, HEX64) and
                 manifest_sha256 == expected_manifest_sha256,
                 "Manifest SHA-256 mismatch")
    manifest = _strict_json(manifest_raw)
    _validate_manifest(manifest)
    if expected_commit is not None:
        _require(_sha(expected_commit, HEX40) and manifest["source_commit"] == expected_commit,
                 "Source commit mismatch")
    raw, _ = _read_file(root / INVENTORY_NAME, limit=MAX_INVENTORY)
    _require(hashlib.sha256(raw).hexdigest() == manifest["inventory_sha256"],
             "Inventory SHA-256 mismatch")
    inventory = _strict_json(raw)
    _validate_inventory(inventory)
    _require(manifest["inventory_files"] == len(inventory["files"]) and
             manifest["inventory_bytes"] == sum(row["size"] for row in inventory["files"]),
             "Inventory totals mismatch")
    actual = _scan(root, metadata=True, installed=installed)
    expected_dirs, actual_dirs = set(inventory["directories"]), set(actual["directories"])
    expected_files = {row["path"]: row for row in inventory["files"]}
    actual_files = {row["path"]: row for row in actual["files"]}
    for expected, found, kind in ((expected_dirs, actual_dirs, "directory"),
                                  (expected_files.keys(), actual_files.keys(), "file")):
        difference = expected - found
        if difference:
            _fail(f"Missing payload {kind}: {min(difference)!r}")
        difference = found - expected
        if difference:
            _fail(f"Unexpected payload {kind}: {min(difference)!r}")
    for path, row in expected_files.items():
        _require(row == actual_files[path], f"Payload file hash/size mismatch: {path!r}")
    # Anchor still matches after the (potentially large) payload scan.
    _require(_read_file(root / MANIFEST_NAME, limit=MAX_MANIFEST)[0] == manifest_raw and
             _read_file(root / INVENTORY_NAME, limit=MAX_INVENTORY)[0] == raw,
             "Bundle metadata changed during verification")
    return {"source_commit": manifest["source_commit"], "manifest_sha256": manifest_sha256,
            "inventory_sha256": manifest["inventory_sha256"],
            "inventory_files": manifest["inventory_files"],
            "inventory_bytes": manifest["inventory_bytes"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-manifest-sha256")
    parser.add_argument("--installed", action="store_true", help="Allow known Inno uninstall metadata")
    args = parser.parse_args()
    try:
        identity = verify_bundle(args.bundle, expected_commit=args.expected_commit,
                                 expected_manifest_sha256=args.expected_manifest_sha256,
                                 installed=args.installed)
    except (OSError, ValueError, RecursionError) as error:
        print(f"Bundle verification failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(identity, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
