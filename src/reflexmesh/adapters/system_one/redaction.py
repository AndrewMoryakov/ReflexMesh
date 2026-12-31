"""Known secret representations at the browser/model boundary.

This is not generic PII detection or prevention of a website transforming a
credential into arbitrary other data. Keep raw values in the local driver only.
"""
from __future__ import annotations

import html
import json
import re
from urllib.parse import quote, quote_plus

from reflexmesh.runtime.runner import RuntimeStop


class SecretRedactor:
    def __init__(self, values=()):
        self._values: set[str] = set()
        self._pattern: re.Pattern | None = None
        self.max_length = 0
        self._replacement = "█"
        self.update(values)

    def update(self, values) -> None:
        new = {value for value in values if type(value) is str and value}
        if new <= self._values:
            return
        self._values.update(new)
        variants = set()
        for value in self._values:
            variants.update((value, quote(value, safe=""), quote_plus(value, safe=""),
                             quote(value), repr(value)[1:-1],
                             json.dumps(value, ensure_ascii=True)[1:-1],
                             json.dumps(value, ensure_ascii=False)[1:-1],
                             html.escape(value), html.escape(value, quote=False)))
        # URL hex digits are case-insensitive, but the unencoded parts are not.
        def pattern(value):
            if "%" not in value:
                return re.escape(value)
            parts = re.split(r"(%[0-9A-Fa-f]{2})", value)
            return "".join(f"(?i:{re.escape(part)})" if re.fullmatch(r"%[0-9A-Fa-f]{2}", part)
                           else re.escape(part) for part in parts)
        self.max_length = max(map(len, variants))
        self._pattern = re.compile("|".join(pattern(value) for value in sorted(variants, key=lambda x: (-len(x), x))))
        # Pick a marker character absent even as a substring from every
        # known representation. It cannot form another secret across the
        # splice boundary, including contexts with overlapping slot values.
        used = set().union(*(set(value) for value in variants))
        self._replacement = "█" if "█" not in used else next(
            (chr(code) for code in range(0xE000, 0xF900) if chr(code) not in used), "")

    def contains(self, value) -> bool:
        return bool(type(value) is str and self._pattern is not None and self._pattern.search(value))

    def text(self, value):
        if type(value) is str and self._pattern is not None:
            result = self._pattern.sub(lambda _: self._replacement, value)
            # If no safe single marker was available, deletion might join
            # two fragments into another secret. Withhold the whole field.
            return "" if self._pattern.search(result) else result
        return value

    def prefix(self, value: str, limit: int) -> str:
        """Redact matches intersecting a raw prefix, with caller lookahead of
        at least max_length. A secret cut at the prefix boundary is masked in
        full, never emitted as a partially clipped secret."""
        if self._pattern is None:
            return value[:limit]
        chunks = []
        cursor = 0
        for match in self._pattern.finditer(value):
            if match.start() >= limit:
                break
            chunks.append(value[cursor:match.start()])
            chunks.append(self._replacement)
            cursor = match.end()
        if cursor < limit:
            chunks.append(value[cursor:limit])
        result = "".join(chunks)
        return "" if self._pattern.search(result) else result

    def data(self, value, *, reject_keys=False, redact_keys=False):
        """Redact string leaves recursively. Never silently change protocol keys.

        reject_keys is used at the provider boundary. redact_keys is only for
        non-authoritative diagnostics (and never collapses different keys).
        """
        if type(value) is dict:
            out = {}
            for key, item in value.items():
                if reject_keys and self.contains(key):
                    raise RuntimeStop("policy_denied")
                safe_key = self.text(key) if redact_keys else key
                if safe_key in out:
                    raise RuntimeStop("policy_denied")
                out[safe_key] = self.data(item, reject_keys=reject_keys, redact_keys=redact_keys)
            return out
        if type(value) in (list, tuple):
            return [self.data(item, reject_keys=reject_keys, redact_keys=redact_keys) for item in value]
        return self.text(value)
