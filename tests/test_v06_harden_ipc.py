"""Transport-independent tests of the exact request parser used by both IPC paths."""
import json
import unittest
from unittest.mock import Mock

from reflexmesh.contracts.browser import BrowserTask, MAX_INPUT_BYTES
from reflexmesh.contracts.task import ValidationError
from reflexmesh.runtime.browser_service import MAX_REQUEST, SessionService
from v06_samples import task_dict


class StrictRequests(unittest.TestCase):
    def setUp(self):
        self.core = Mock()
        self.core.execute.return_value = {"accepted": True}
        self.core.resume.return_value = {"accepted": True}
        self.service = SessionService(self.core, "unused")

    def send(self, raw):
        if isinstance(raw, str):
            raw = raw.encode()
        return json.loads(self.service.respond(raw))

    def reject(self, raw, code="invalid_request"):
        response = self.send(raw)
        self.assertEqual(response["error"]["code"], code)
        self.core.execute.assert_not_called()
        self.core.resume.assert_not_called()

    def test_duplicates_at_any_depth_and_nonfinite_numbers(self):
        task = json.dumps(task_dict())
        envelope = '{"op":"execute","task":' + task + '}'
        for bad in (
            envelope.replace('"revision": 1', '"revision": 1, "revision": 2'),
            envelope.replace('"wall_seconds": 120', '"wall_seconds": NaN'),
            envelope.replace('"wall_seconds": 120', '"wall_seconds": Infinity'),
            envelope.replace('"wall_seconds": 120', '"wall_seconds": 1e999'),
            '{"op":"status","op":"execute","task":' + task + '}',
            '{"op":"resume","continuation":{"token":"one","token":"two"}}',
            '{"op":"resume","continuation":{"proposal":{"id":1,"id":2}}}',
            b'\xff\xfe',
            b'[' * 5000 + b']' * 5000,
        ):
            with self.subTest(case=str(bad)[:70]):
                self.reject(bad)

    def test_canonical_payload_limit_cannot_be_bypassed_through_decoded_task(self):
        data = task_dict()
        for i in range(7):
            data["text_slots"].append({"id": f"extra-{i}", "version": 1,
                                       "value": "a" * 10000, "sensitivity": "normal"})
        with self.assertRaises(ValidationError):
            BrowserTask.from_dict(data)
        self.reject(json.dumps({"op": "execute", "task": data}), "invalid_task")
        self.reject(json.dumps({"op": "resume", "continuation": {"token": "t", "task": data}}),
                    "invalid_continuation")

    def test_continuation_payload_and_transport_are_independently_bounded(self):
        self.reject(json.dumps({"op": "resume", "continuation": {"token": "t",
                    "proposal": {"value": "x" * MAX_INPUT_BYTES}}}), "invalid_continuation")
        self.reject(b" " * (MAX_REQUEST + 1), "request_too_large")

    def test_valid_unicode_payload_not_rejected_for_transport_escaping(self):
        data = task_dict(goal="Привет" * 1000)
        data["text_slots"].append({"id": "extra", "version": 1,
                                   "value": "Ж" * 6000, "sensitivity": "normal"})
        wire = json.dumps({"op": "execute", "task": data}, ensure_ascii=True)
        self.assertGreater(len(wire), MAX_INPUT_BYTES)
        self.assertTrue(self.send(wire)["accepted"])
        self.assertEqual(self.core.execute.call_args.args[0], BrowserTask.from_dict(data))

    def test_bad_unicode_and_overflow_in_unknown_predicate_args(self):
        for value in ('"\\ud800"', '1e999'):
            data = task_dict(criteria=[{"id": "x", "predicate": "unknown", "args": {"value": "replace-me"}}])
            raw = json.dumps(data).replace('"replace-me"', value)
            with self.assertRaises(ValidationError):
                BrowserTask.from_json(raw)
            self.reject('{"op":"execute","task":' + raw + '}',
                        "invalid_task" if value.startswith('"') else "invalid_request")
