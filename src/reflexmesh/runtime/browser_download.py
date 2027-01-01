"""Local, post-attempt evidence for a single file in an attached browser's download directory.

This never controls the browser, resumes a task, reads the document into an
agent prompt, or changes the attempt/verification result. A stable file and its
digest are evidence of local bytes, not of the correct account, server effect,
authenticity, or successful task completion.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
import time
from pathlib import Path, PureWindowsPath

from reflexmesh.contracts.browser import loads_strict
from reflexmesh.contracts.task import ValidationError

MAX_RESULT_BYTES = 16 * 1024 * 1024
FINALIZATION_NAME = "chain-finalization.json"
FINALIZATION_SCHEMA = "browser-chain-finalization/0.1"
MAX_FILE_BYTES = 128 * 1024 * 1024
PENDING_SUFFIXES = (".crdownload", ".part", ".tmp", ".download")


class DownloadEvidenceError(ValueError):
    """A small, non-sensitive reason code rather than a path or file content."""


def _regular(path: Path, *, directory: bool = False):
    info = path.lstat()
    # Reject symlinks, special files and Windows junctions/reparse points.
    if (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))):
        raise DownloadEvidenceError("unsafe_path")
    return info


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _same_file(by_path, by_handle) -> bool:
    # On Windows, CPython reports creation time as st_ctime for a path and change time for
    # an open handle, so ctime is comparable only between two identities read the same way.
    fields = 4 if os.name == "nt" else 5
    return by_path[:fields] == by_handle[:fields]


def _open_regular(path: Path):
    before = _regular(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        inside = os.fstat(fd)
        if not stat.S_ISREG(inside.st_mode) or not _same_file(_identity(before), _identity(inside)):
            raise DownloadEvidenceError("file_changed")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _filename(name: str) -> str:
    # One literal portable leaf name. Also reject Windows alternate streams,
    # drive-qualified names, reserved devices, trailing dots/spaces, and partials.
    if (type(name) is not str or not name or len(name) > 240
            or any(ord(c) < 32 or c in '/\\:*?"<>|' for c in name)
            or name in (".", "..") or name.endswith((".", " "))
            or PureWindowsPath(name).is_reserved() or name.lower().endswith(PENDING_SUFFIXES)):
        raise DownloadEvidenceError("invalid_filename")
    return name


def _id(value) -> bool:
    return type(value) is str and bool(re.fullmatch(r"[a-fA-F0-9]{32}", value))


def _read_record(path: Path) -> dict:
    with _open_regular(path) as stream:
        raw = stream.read(MAX_RESULT_BYTES + 1)
    if len(raw) > MAX_RESULT_BYTES:
        raise DownloadEvidenceError("result_too_large")
    try:
        record = loads_strict(raw, max_bytes=MAX_RESULT_BYTES)
    except ValidationError:
        raise DownloadEvidenceError("invalid_result") from None
    if type(record) is not dict:
        raise DownloadEvidenceError("invalid_result")
    return record


def _check_download_folder(folder: Path, parent: Path) -> None:
    if (not folder.is_absolute() or folder.parent != parent or
            not folder.name.startswith("downloads-") or folder.name == "downloads-"):
        raise DownloadEvidenceError("download_dir_outside_run")
    _regular(folder, directory=True)
    if folder.resolve(strict=True) != folder:
        raise DownloadEvidenceError("unsafe_path")


def write_chain_finalization(chain_dir: Path, chain: str, session: str, folder: Path,
                             retained_attempts: tuple[str, ...], closing_attempt: str, reason: str) -> None:
    """Atomic, separate, immutable detach evidence. Only the chain owner may call this
    after positively verified detachment from a quiescent session. Not a task result.
    """
    _regular(chain_dir, directory=True)
    root = chain_dir.resolve(strict=True)
    if (not _id(chain) or not _id(session) or root.name != f"chain-{chain}" or not _id(closing_attempt) or
            not retained_attempts or any(not _id(a) for a in retained_attempts) or
            len(set(retained_attempts)) != len(retained_attempts)):
        raise DownloadEvidenceError("invalid_finalization")
    _check_download_folder(folder, root)
    path = root / FINALIZATION_NAME
    if path.exists() or path.is_symlink():
        raise DownloadEvidenceError("finalization_exists")
    receipt = {"schema_version": FINALIZATION_SCHEMA, "chain_id": chain, "session_id": session,
               "status": "detached", "browser_owned": False, "download_scope": "chain",
               "download_dir": str(folder), "retained_attempt_ids": list(retained_attempts),
               "closing_attempt_id": closing_attempt, "reason": reason}
    # The chain lock serializes writers. A reader must never see a partially
    # written JSON receipt, even if the service dies during cleanup.
    fd, partial = tempfile.mkstemp(prefix=".finalization-", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(receipt, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(partial, path)
    finally:
        if os.path.exists(partial):
            os.unlink(partial)


def _require_finalization(parent: Path, result: dict, folder: Path) -> None:
    try:
        receipt = _read_record(parent / FINALIZATION_NAME)
    except FileNotFoundError:
        raise DownloadEvidenceError("not_detached") from None
    attempts = receipt.get("retained_attempt_ids")
    if (receipt.get("schema_version") != FINALIZATION_SCHEMA or receipt.get("status") != "detached" or
            receipt.get("browser_owned") is not False or receipt.get("download_scope") != "chain" or
            receipt.get("chain_id") != result["chain_id"] or receipt.get("session_id") != result["session_id"] or
            receipt.get("download_dir") != str(folder) or not _id(receipt.get("closing_attempt_id")) or
            type(attempts) is not list or any(not _id(a) for a in attempts) or
            len(set(attempts)) != len(attempts) or result["attempt_id"] not in attempts):
        raise DownloadEvidenceError("not_detached")


def _run_download_dir(run_dir: Path):
    _regular(run_dir, directory=True)
    root = run_dir.resolve(strict=True)
    result = _read_record(root / "result.json")
    try:
        cleanup = result["cleanup"]
        recorded = cleanup["download_dir"]
        attempt = result["attempt_id"]
        if (result["schema_version"] != "browser-result/0.1" or
                result["components"]["session_mode"] != "attached" or not _id(attempt) or
                type(recorded) is not str):
            raise DownloadEvidenceError("not_attached_result")
        status = cleanup.get("status")
        if (cleanup.get("browser_owned") is not False or status not in ("detached", "retained") or
                cleanup.get("connection_quarantined") is True or
                (result.get("watchdog") or {}).get("worker_stopped") is False):
            raise DownloadEvidenceError("not_detached")
        folder = Path(recorded)
        # A detached service attempt may point only to its own chain's direct
        # child. One-shot results retain their stricter attempt-local rule.
        parent = root
        if cleanup.get("download_scope") == "chain":
            chain = result.get("chain_id")
            session = cleanup.get("download_session_id")
            if (not _id(chain) or cleanup.get("download_chain_id") != chain or not _id(session) or
                    result.get("session_id") != session or root.parent.name != f"chain-{chain}" or
                    not re.fullmatch(r"attempt-[1-9][0-9]*", root.name)):
                raise DownloadEvidenceError("download_dir_outside_run")
            parent = root.parent
            _regular(parent, directory=True)
        elif cleanup.get("download_scope") is not None:
            raise DownloadEvidenceError("download_dir_outside_run")
        _check_download_folder(folder, parent)
        if status == "retained":
            if cleanup.get("download_scope") != "chain" or result.get("attempt_status") != "incomplete":
                raise DownloadEvidenceError("not_detached")
            _require_finalization(parent, result, folder)
        return folder, result
    except (KeyError, TypeError, AttributeError, RecursionError):
        raise DownloadEvidenceError("invalid_result") from None


def _pending(folder: Path) -> bool:
    # A dedicated, single-tab, single-export run: refuse evidence while any
    # browser temporary download is present (even for another suggested name).
    # A completed-looking file alone does not settle an in-progress download.
    return any(p.name.lower().endswith(PENDING_SUFFIXES) for p in folder.iterdir())


def _digest(path: Path, expected_identity, deadline: float):
    sha = hashlib.sha256()
    total = 0
    prefix = b""
    tail = b""
    with _open_regular(path) as stream:
        opened = _identity(os.fstat(stream.fileno()))
        if not _same_file(expected_identity, opened):
            raise DownloadEvidenceError("file_changed")
        while True:
            if time.monotonic() >= deadline:
                raise DownloadEvidenceError("observation_timeout")
            chunk = stream.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                raise DownloadEvidenceError("file_too_large")
            if not prefix:
                prefix = chunk[:8]
            tail = (tail + chunk)[-1024:]
            sha.update(chunk)
        if _identity(os.fstat(stream.fileno())) != opened:
            raise DownloadEvidenceError("file_changed")
    if _identity(_regular(path)) != expected_identity or total != expected_identity[2]:
        raise DownloadEvidenceError("file_changed")
    return total, sha.hexdigest(), prefix.startswith(b"%PDF-") and tail.rstrip().endswith(b"%%EOF")


def inspect_download(run_dir: Path, filename: str, *, sha256: str | None = None,
                     wait_seconds: float = 10.0) -> dict:
    """Inspect one explicitly named file; only a supplied trusted digest is a byte-level content match.

    This is a bounded local observation after a verified detach, not proof that
    the browser's download event completed. Do not modify or relocate run files
    concurrently. No account/document semantics, PDF signature verification or
    exclusivity guarantee is inferred from a matching name or digest.
    """
    filename = _filename(filename)
    if sha256 is not None and (type(sha256) is not str or not re.fullmatch(r"[a-fA-F0-9]{64}", sha256)):
        raise DownloadEvidenceError("invalid_sha256")
    if (type(wait_seconds) not in (float, int) or not math.isfinite(wait_seconds)
            or not 0.2 <= wait_seconds <= 30):
        raise DownloadEvidenceError("invalid_wait_seconds")
    try:
        folder, result = _run_download_dir(Path(run_dir))
        target = folder / filename
        deadline = time.monotonic() + wait_seconds
        previous = None
        while time.monotonic() < deadline:
            try:
                info = _regular(target)
                if info.st_size > MAX_FILE_BYTES:
                    raise DownloadEvidenceError("file_too_large")
                identity = _identity(info)
                if info.st_size and not _pending(folder):
                    if identity == previous:
                        try:
                            size, actual_sha, pdf_markers = _digest(target, identity, deadline)
                            if not _pending(folder):
                                match = "unknown" if sha256 is None else (
                                    "pass" if actual_sha == sha256.lower() else "fail")
                                return {"schema_version": "browser-download-observation/0.1",
                                        "attempt_id": result["attempt_id"],
                                        **({"chain_id": result["chain_id"], "download_scope": "chain"}
                                           if result["cleanup"].get("download_scope") == "chain" else {}),
                                        "attempt_status": result.get("attempt_status"),
                                        "detach_evidence": ("chain_finalization" if result["cleanup"]["status"] == "retained"
                                                            else "attempt_cleanup"),
                                        "file_status": "observed_stable", "file": filename,
                                        "size_bytes": size, "sha256": actual_sha,
                                        "pdf_markers": ("present" if pdf_markers else "missing")
                                        if filename.lower().endswith(".pdf") else None,
                                        "expected_sha256_match": match,
                                        "document_identity": "unknown", "server_effect": "unknown"}
                        except (FileNotFoundError, DownloadEvidenceError) as exc:
                            if isinstance(exc, DownloadEvidenceError) and str(exc) != "file_changed":
                                raise
                    previous = identity
                else:
                    previous = None
            except FileNotFoundError:
                previous = None
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        raise DownloadEvidenceError("download_not_stable")
    except OSError:
        raise DownloadEvidenceError("download_unavailable") from None


def run_inspect_download(args) -> int:
    try:
        evidence = inspect_download(Path(args.run_dir), args.file, sha256=args.sha256,
                                    wait_seconds=args.wait_seconds)
    except DownloadEvidenceError as exc:
        print(json.dumps({"error": {"code": str(exc)}}))
        return 2
    print(json.dumps(evidence, ensure_ascii=False))
    # A PDF missing even its envelope markers or a digest mismatch is not a
    # useful artifact. Exit 0 otherwise means local observation only.
    return 3 if evidence["expected_sha256_match"] == "fail" or evidence["pdf_markers"] == "missing" else 0
