"""Tells the decision model that the attempt has saved a file.

A download leaves the page as it was, so nothing the model is shown says that its click produced a file: it hesitates
below the confidence threshold and the attempt ends in a handoff. The note goes into the request to the provider
only, never into the observation: the repeat and no-progress checks, of SystemOneHarness and of the runtime, hash the
observation and must keep seeing the page as it is. Only an attached run has a download folder of its own.
"""
from __future__ import annotations

import os

from reflexmesh.runtime.browser_download import PENDING_SUFFIXES

# A fixed list: an unknown "extension" is whatever follows the last dot of a site-chosen name, and that can be an
# account number or a person's name.
KNOWN_TYPES = frozenset({"pdf", "csv", "txt", "xls", "xlsx", "doc", "docx", "rtf", "odt", "ods", "xml", "json",
                         "html", "zip", "png", "jpg", "jpeg", "ofx", "qif", "sig"})
NOTE = "Files the browser saved during this attempt. A download does not change the page."


def _files(folder) -> dict[str, int]:
    """Name and size of each regular file in the run's download folder. Dot files are Chromium's working files."""
    if folder is None:
        return {}
    try:
        with os.scandir(folder) as entries:
            return {entry.name: entry.stat(follow_symlinks=False).st_size for entry in entries
                    if not entry.name.startswith(".") and entry.is_file(follow_symlinks=False)}
    except OSError:
        return {}


def download_summary(folder, earlier=frozenset()) -> dict | None:
    """Counts and known file types of what appeared in the folder since `earlier`; no names. None when there is
    nothing to report."""
    saved, pending, types = 0, 0, set()
    for name, size in _files(folder).items():
        if name in earlier:
            continue
        lower = name.lower()
        if lower.endswith(PENDING_SUFFIXES):
            pending += 1
        elif size:  # the browser may reserve the final name with an empty file while it is still downloading
            saved += 1
            kind = lower.rpartition(".")[2] if "." in lower else ""
            types.add(kind if kind in KNOWN_TYPES else "other")
    if not saved and not pending:
        return None
    return {"note": NOTE, "saved": saved, "types": sorted(types)[:5], "in_progress": pending}


class DownloadNoteProvider:
    """Adds the note to the state of one request. What was in the folder before this attempt (a continued session
    keeps it) is not this attempt's."""

    def __init__(self, inner, adapter):
        self.inner, self.adapter = inner, adapter
        self.earlier = frozenset(_files(getattr(adapter, "download_dir", None)))

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def decide(self, state, questions: dict):
        note = download_summary(getattr(self.adapter, "download_dir", None), self.earlier)
        if note and type(state) is dict and type(state.get("observation")) is dict:
            state = {**state, "observation": {**state["observation"], "downloads": note}}
        return self.inner.decide(state, questions)

    def close(self):
        if hasattr(self.inner, "close"):
            self.inner.close()
