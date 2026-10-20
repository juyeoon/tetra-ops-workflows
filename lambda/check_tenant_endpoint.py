"""tetra-{env}-wf-endpoint-check: 테넌트 도메인 외부 확인.

TLS 검증 성공 + 404면 통과(KVS에 키가 없어 router Function이 404를 준다).
DNS·연결·TLS 오류, 그 밖의 상태 코드는 예외가 아니라 passed=false로 돌려주고 상태 머신 루프가 다시 부른다.
표준 라이브러리만 쓴다. VPC 밖.
"""
import socket
import ssl
import urllib.error
import urllib.request

TIMEOUT_SECONDS = 5


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # None을 돌려주면 urllib이 3xx를 HTTPError로 올린다
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(
    NoRedirect,
    urllib.request.HTTPSHandler(context=ssl.create_default_context()),
)


def handler(event, context):
    if event["action"] == "check":
        return check(event["url"])
    raise ValueError(f"unknown action: {event['action']}")


def check(url):
    if not url.startswith("https://"):
        raise ValueError(f"https URL only: {url}")
    try:
        with OPENER.open(urllib.request.Request(url, method="GET"), timeout=TIMEOUT_SECONDS) as resp:
            code = resp.status
    except urllib.error.HTTPError as e:
        # 응답을 받았다 = TLS 검증은 통과했다
        code = e.code
    except urllib.error.URLError as e:
        return {"passed": False, "detail": error_kind(e.reason)}
    except (TimeoutError, socket.timeout):
        return {"passed": False, "detail": "TIMEOUT"}
    except (ssl.SSLError, ConnectionError, OSError) as e:
        return {"passed": False, "detail": error_kind(e)}
    return {"passed": code == 404, "detail": str(code)}


def error_kind(reason):
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "TLS_VERIFY_FAILED"
    if isinstance(reason, ssl.SSLError):
        return "TLS_ERROR"
    if isinstance(reason, socket.gaierror):
        return "DNS_ERROR"
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "TIMEOUT"
    return "CONNECTION_ERROR"
