"""tetra-{env}-wf-event-check: 이벤트 주소가 KVS 변경대로 열리고 닫혔는지 CloudFront로 확인한다.

mode page   (WF2-1): GET {이벤트 주소}/event.json — 200 + 본문 eventId 같음 READY, 404 WAITING, eventId 다름 FAILED
mode health (WF2-2): GET {이벤트 주소}/api/issuance/health — 200 + data.eventId 같음 READY,
                     503 entry-closed·헤더 없는 503/502 WAITING, 그 밖 FAILED
mode closed (WF4):   GET {이벤트 주소}/api/issuance/health — 404 + x-tetra-gate: closed READY, 그 밖 WAITING

네트워크 오류·JSON이 아닌 200은 예외가 아니라 WAITING으로 돌려주고 상태 머신 루프가 다시 부른다. 입력 형식 오류만 ValueError.
health는 api-gate가 붙이는 x-tetra-event-id 헤더로 라우팅되므로 반드시 CloudFront 주소로 확인한다.
WF5의 check_tenant_endpoint.py와 목적이 달라 따로 둔다. 표준 라이브러리만 쓴다. VPC 밖.
"""
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT_SECONDS = 5
MAX_BODY_BYTES = 64 * 1024
GATE_HEADER = "x-tetra-gate"
# 엣지 캐시를 피하려고 붙인다. TODO(미정): CloudFront 캐시 정책이 쿼리를 키에 넣지 않으면 효과 없음
CACHE_BUST_PARAM = "_t"
MODES = ("page", "health", "closed")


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
        return check(event["mode"], event["url"], event.get("eventId"))
    raise ValueError(f"unknown action: {event['action']}")


def check(mode, url, event_id):
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}: {mode!r}")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError(f"https URL only: {url!r}")
    if mode != "closed" and not is_event_id(event_id):
        raise ValueError(f"eventId must be a positive integer: {event_id!r}")
    try:
        status, headers, body = fetch(cache_busted(url))
    except urllib.error.URLError as e:
        return result("WAITING", None, error_kind(e.reason))
    except (TimeoutError, socket.timeout):
        return result("WAITING", None, "TIMEOUT")
    except (ssl.SSLError, ConnectionError, OSError) as e:
        return result("WAITING", None, error_kind(e))
    gate = (headers.get(GATE_HEADER) or "").strip().lower() if headers is not None else ""
    return JUDGES[mode](status, gate, body, event_id)


def fetch(url):
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with OPENER.open(req, timeout=TIMEOUT_SECONDS) as resp:
            return resp.status, resp.headers, resp.read(MAX_BODY_BYTES)
    except urllib.error.HTTPError as e:
        # 응답을 받았다 = TLS 검증은 통과했다. 본문이 없을 수 있다(게이트 응답은 본문 없음)
        try:
            body = e.read(MAX_BODY_BYTES) if e.fp is not None else b""
        except OSError:
            body = b""
        return e.code, e.headers, body


def cache_busted(url):
    parts = urllib.parse.urlsplit(url)
    extra = urllib.parse.urlencode({CACHE_BUST_PARAM: int(time.time() * 1000)})
    query = f"{parts.query}&{extra}" if parts.query else extra
    return urllib.parse.urlunsplit(parts._replace(query=query))


def judge_page(status, gate, body, event_id):
    if status == 200:
        doc = parse_json(body)
        if not isinstance(doc, dict):
            return result("WAITING", status, "200 but not JSON")
        if same_event(doc.get("eventId"), event_id):
            return result("READY", status, "eventId matches")
        return result("FAILED", status, f"eventId mismatch: {doc.get('eventId')!r}")
    if status == 404:
        return result("WAITING", status, "404 (edge not updated yet)")
    return result("WAITING", status, f"HTTP {status}")


def judge_health(status, gate, body, event_id):
    if status == 200:
        doc = parse_json(body)
        if not isinstance(doc, dict):
            return result("WAITING", status, "200 but not JSON")
        data = doc.get("data")
        found = data.get("eventId") if isinstance(data, dict) else None
        if same_event(found, event_id):
            return result("READY", status, "data.eventId matches")
        return result("FAILED", status, f"data.eventId mismatch: {found!r}")
    if status == 503 and gate == "entry-closed":
        return result("WAITING", status, "gate entry-closed (KVS not at edge yet)")
    if status in (502, 503) and not gate:
        return result("WAITING", status, f"{status} without gate header (pods starting)")
    if status == 404 and gate == "closed":
        return result("FAILED", status, "gate closed (active is not true)")
    return result("FAILED", status, f"HTTP {status}" + (f", gate {gate}" if gate else ""))


def judge_closed(status, gate, body, event_id):
    if status == 404 and gate == "closed":
        return result("READY", status, "gate closed")
    return result("WAITING", status, f"HTTP {status}" + (f", gate {gate}" if gate else ""))


JUDGES = {"page": judge_page, "health": judge_health, "closed": judge_closed}


def result(state, status, detail):
    return {"state": state, "status": status, "detail": detail}


def parse_json(body):
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def is_event_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def same_event(found, event_id):
    # "1043"(문자열)이나 true는 같은 이벤트로 보지 않는다
    return is_event_id(found) and found == event_id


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
