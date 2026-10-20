"""check_tenant_endpoint 외부 확인 판정 단위 테스트. 네트워크는 부르지 않는다."""
import os
import socket
import ssl
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import check_tenant_endpoint as c  # noqa: E402

URL = "https://check.k7f2m9qx4b1t.tetraops.cloud/"


def http_error(code):
    return urllib.error.HTTPError(URL, code, "x", {}, None)


class CheckTest(unittest.TestCase):
    def run_with(self, side_effect=None, status=None):
        with mock.patch.object(c.OPENER, "open") as op:
            if side_effect is not None:
                op.side_effect = side_effect
            else:
                op.return_value.__enter__.return_value = mock.Mock(status=status)
            return c.check(URL)

    def test_404_with_tls_passes(self):
        self.assertEqual(self.run_with(http_error(404)), {"passed": True, "detail": "404"})

    def test_200_not_passed(self):
        self.assertEqual(self.run_with(status=200), {"passed": False, "detail": "200"})

    def test_403_not_passed(self):
        self.assertEqual(self.run_with(http_error(403)), {"passed": False, "detail": "403"})

    def test_redirect_not_followed(self):
        self.assertEqual(self.run_with(http_error(301))["passed"], False)

    def test_tls_verify_failed(self):
        err = urllib.error.URLError(ssl.SSLCertVerificationError("bad cert"))
        self.assertEqual(self.run_with(err), {"passed": False, "detail": "TLS_VERIFY_FAILED"})

    def test_dns_error(self):
        err = urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
        self.assertEqual(self.run_with(err), {"passed": False, "detail": "DNS_ERROR"})

    def test_connection_refused(self):
        err = urllib.error.URLError(ConnectionRefusedError())
        self.assertEqual(self.run_with(err), {"passed": False, "detail": "CONNECTION_ERROR"})

    def test_timeout(self):
        self.assertEqual(self.run_with(TimeoutError()), {"passed": False, "detail": "TIMEOUT"})

    def test_http_only_rejected(self):
        with self.assertRaises(ValueError):
            c.check("http://check.x.tetraops.cloud/")

    def test_unknown_action(self):
        with self.assertRaises(ValueError):
            c.handler({"action": "nope"}, None)

    def test_no_redirect_handler_returns_none(self):
        self.assertIsNone(c.NoRedirect().redirect_request(None, None, 301, "", {}, URL))


if __name__ == "__main__":
    unittest.main()
