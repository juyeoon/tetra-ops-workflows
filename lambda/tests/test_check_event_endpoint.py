"""check_event_endpoint page·health·closed 판정 단위 테스트. 네트워크는 부르지 않는다."""
import io
import json
import os
import socket
import ssl
import sys
import unittest
import urllib.error
from email.message import Message
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import check_event_endpoint as c  # noqa: E402

BASE = "https://a8k2m9x3.k7f2m9qx4b1t.tetraops.cloud"
PAGE = BASE + "/event.json"
HEALTH = BASE + "/api/issuance/health"


def headers(gate=None):
    h = Message()
    if gate is not None:
        h["x-tetra-gate"] = gate
    return h


def ok(body, status=200):
    resp = mock.MagicMock(status=status, headers=headers())
    resp.read.return_value = body if isinstance(body, bytes) else json.dumps(body).encode()
    return resp


def http_error(code, gate=None, body=b""):
    return urllib.error.HTTPError(PAGE, code, "x", headers(gate), io.BytesIO(body))


class CheckTestCase(unittest.TestCase):
    def run_with(self, mode, url, event_id=1043, response=None, error=None):
        with mock.patch.object(c.OPENER, "open") as op:
            if error is not None:
                op.side_effect = error
            else:
                op.return_value.__enter__.return_value = response
            out = c.handler({"action": "check", "mode": mode, "url": url, "eventId": event_id}, None)
            self.opened_url = op.call_args.args[0].full_url if op.call_args else None
            return out


class PageTest(CheckTestCase):
    def test_ready_when_event_id_matches(self):
        out = self.run_with("page", PAGE, response=ok({"eventId": 1043, "name": "x"}))
        self.assertEqual(out["state"], "READY")
        self.assertEqual(out["status"], 200)

    def test_404_is_waiting(self):
        self.assertEqual(self.run_with("page", PAGE, error=http_error(404))["state"], "WAITING")

    def test_other_event_is_failed(self):
        out = self.run_with("page", PAGE, response=ok({"eventId": 999}))
        self.assertEqual(out["state"], "FAILED")
        self.assertIn("999", out["detail"])

    def test_string_event_id_is_failed(self):
        self.assertEqual(self.run_with("page", PAGE, response=ok({"eventId": "1043"}))["state"], "FAILED")

    def test_not_json_is_waiting(self):
        self.assertEqual(self.run_with("page", PAGE, response=ok(b"<html>error</html>"))["state"], "WAITING")

    def test_other_status_is_waiting(self):
        for code in (403, 500, 502):
            self.assertEqual(self.run_with("page", PAGE, error=http_error(code))["state"], "WAITING", code)


class HealthTest(CheckTestCase):
    def test_ready(self):
        out = self.run_with("health", HEALTH, response=ok({"data": {"eventId": 1043, "status": "UP"}}))
        self.assertEqual(out["state"], "READY")

    def test_gate_entry_closed_is_waiting(self):
        self.assertEqual(self.run_with("health", HEALTH, error=http_error(503, "entry-closed"))["state"], "WAITING")

    def test_gate_header_is_case_insensitive(self):
        self.assertEqual(self.run_with("health", HEALTH, error=http_error(503, " Entry-Closed "))["state"], "WAITING")

    def test_503_and_502_without_gate_are_waiting(self):
        for code in (502, 503):
            self.assertEqual(self.run_with("health", HEALTH, error=http_error(code))["state"], "WAITING", code)

    def test_other_event_is_failed(self):
        self.assertEqual(self.run_with("health", HEALTH, response=ok({"data": {"eventId": 7}}))["state"], "FAILED")

    def test_missing_data_is_failed(self):
        self.assertEqual(self.run_with("health", HEALTH, response=ok({"eventId": 1043}))["state"], "FAILED")

    def test_gate_closed_is_failed(self):
        out = self.run_with("health", HEALTH, error=http_error(404, "closed"))
        self.assertEqual(out["state"], "FAILED")
        self.assertIn("closed", out["detail"])

    def test_other_responses_are_failed(self):
        for err in (http_error(404), http_error(500), http_error(504), http_error(502, "closed")):
            self.assertEqual(self.run_with("health", HEALTH, error=err)["state"], "FAILED", err.code)

    def test_200_not_json_is_waiting(self):
        self.assertEqual(self.run_with("health", HEALTH, response=ok(b"ok"))["state"], "WAITING")


class ClosedTest(CheckTestCase):
    def test_gate_closed_is_ready(self):
        out = self.run_with("closed", HEALTH, event_id=None, error=http_error(404, "closed"))
        self.assertEqual(out, {"state": "READY", "status": 404, "detail": "gate closed"})

    def test_anything_else_is_waiting(self):
        for err in (http_error(503, "entry-closed"), http_error(404), http_error(502)):
            self.assertEqual(self.run_with("closed", HEALTH, event_id=None, error=err)["state"], "WAITING")
        self.assertEqual(self.run_with("closed", HEALTH, response=ok({"data": {"eventId": 1043}}))["state"], "WAITING")


class NetworkAndInputTest(CheckTestCase):
    def test_network_errors_are_waiting_not_exceptions(self):
        cases = {
            "DNS_ERROR": urllib.error.URLError(socket.gaierror(-2, "Name or service not known")),
            "TLS_VERIFY_FAILED": urllib.error.URLError(ssl.SSLCertVerificationError("bad cert")),
            "TIMEOUT": socket.timeout("timed out"),
            "CONNECTION_ERROR": ConnectionResetError("reset"),
        }
        for detail, err in cases.items():
            out = self.run_with("health", HEALTH, error=err)
            self.assertEqual(out, {"state": "WAITING", "status": None, "detail": detail})

    def test_cache_bust_query_added(self):
        self.run_with("page", PAGE, response=ok({"eventId": 1043}))
        self.assertRegex(self.opened_url, r"^https://a8k2m9x3\.k7f2m9qx4b1t\.tetraops\.cloud/event\.json\?_t=\d{13}$")
        self.run_with("page", PAGE + "?a=1", response=ok({"eventId": 1043}))
        self.assertRegex(self.opened_url, r"/event\.json\?a=1&_t=\d{13}$")

    def test_body_read_is_limited(self):
        resp = ok({"eventId": 1043})
        self.run_with("page", PAGE, response=resp)
        resp.read.assert_called_once_with(64 * 1024)

    def test_input_errors_raise(self):
        bad = [
            {"mode": "ping", "url": PAGE, "eventId": 1},
            {"mode": "page", "url": "http://x/event.json", "eventId": 1},
            {"mode": "page", "url": PAGE, "eventId": "1043"},
            {"mode": "health", "url": HEALTH, "eventId": None},
            {"mode": "health", "url": HEALTH, "eventId": True},
        ]
        for e in bad:
            with self.assertRaises(ValueError, msg=repr(e)):
                c.handler({"action": "check", **e}, None)
        with self.assertRaises(ValueError):
            c.handler({"action": "probe"}, None)


if __name__ == "__main__":
    unittest.main()
