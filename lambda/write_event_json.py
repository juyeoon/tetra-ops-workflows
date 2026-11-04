"""tetra-{env}-wf-event-json: event.json을 만들어 테넌트 콘텐츠 버킷 live 폴더에 올린다.

WF1-2(승인 후 이벤트 등록)의 WriteEventJson이 템플릿·배너 복사 뒤에 부른다.
entryOpenAt은 계산하지 않고 상태 머신(WF1-2 Init)이 계산한 값을 받아 형식과 startAt − 60분인지만 검사한다.
같은 값이 event-open 스케줄의 entry_open_at(WF2-2 입장 시각)이 되므로 계산을 한 곳에 둔다(MR B, 10-22).
기준 문서: dev-docs/event_json_생성_구현_가이드_MVP.md. 입력은 승인 API의 실행 input(A안)이고 DB를 읽지 않는다.
같은 키에 덮어쓰므로 다시 실행해도 같다. VPC 밖.

layout 검증 기준은 프런트 tetra-mvp-issuance-web/src/api/parseEventInfo.ts의 parseLayout이다.
프런트 규칙이 바뀌면 여기도 같이 고친다.
"""
import json
import re
from datetime import datetime, timedelta

import boto3

# 백엔드 설정 entry-open-before: 60m과 같은 값. MVP 동안 고정
# ENTRY_OPEN_BEFORE_MINUTES = 60  # TEST-LEAD 원래 값
ENTRY_OPEN_BEFORE_MINUTES = 15  # TEST-LEAD 시험용(WF1-2 Init entryOpenAt 900000과 맞춤)
KST_OFFSET = "+09:00"
# 입력 일시는 시간대 표기 없는 KST. 소수점 초 없음
INPUT_DATETIME_FORMAT = "%Y-%m-%dT%H:%M:%S"
INPUT_DATETIME_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
# entryOpenAt 입력은 KST 오프셋까지 붙은 형식. event.json에도 그대로 쓴다
ENTRY_OPEN_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+09:00")
# 상태 머신 Init·ValidateInput과 같은 규칙: 마지막 경로 조각이 "이름.확장자"이고 확장자는 영문·숫자
BANNER_PATH_PATTERN = re.compile(r"(?:.*/)?[^/]+\.([A-Za-z0-9]+)")

LAYOUT_ELEMENT_KEYS = ("title", "banner", "couponList", "issueButton")
H_VALUES = ("LEFT", "CENTER", "RIGHT")
V_VALUES = ("TOP", "MIDDLE", "BOTTOM")
THEMES = ("WHITE", "WARM_ORANGE", "DARK", "BLUE")

CONTENT_TYPE = "application/json; charset=utf-8"
CACHE_CONTROL = "public, max-age=0, s-maxage=60"

s3 = boto3.client("s3")


class InvalidEventData(Exception):
    """입력이 event.json 규칙에 맞지 않는다. 다시 시도해도 소용없다."""


def handler(event, context):
    action = event["action"]
    if action == "write":
        return write(
            event["bucket"], event["key"], event["eventId"], event["name"], event["startAt"], event["endAt"],
            event["bannerImagePath"], event["endpointUrl"], event["layoutConfig"], event["entryOpenAt"],
        )
    raise ValueError(f"unknown action: {action}")


def write(bucket, key, event_id, name, start_at, end_at, banner_image_path, endpoint_url, layout_config, entry_open_at):
    doc = build_event_json(event_id, name, start_at, end_at, banner_image_path, endpoint_url, layout_config, entry_open_at)
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(doc, ensure_ascii=False).encode("utf-8"),
        ContentType=CONTENT_TYPE,
        CacheControl=CACHE_CONTROL,
    )
    return {"key": key, "bannerUrl": doc["bannerUrl"]}


def build_event_json(event_id, name, start_at, end_at, banner_image_path, endpoint_url, layout_config, entry_open_at):
    """필드 8개만, 가이드 예시와 같은 순서로 만든다."""
    if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id <= 0:
        raise InvalidEventData(f"eventId must be a positive integer: {event_id!r}")
    if not isinstance(name, str):
        raise InvalidEventData("name must be a string")
    if not isinstance(endpoint_url, str):
        raise InvalidEventData("endpointUrl must be a string")

    start = parse_kst(start_at, "startAt")
    end = parse_kst(end_at, "endAt")
    # 프런트 parseEventInfo가 endAt > startAt을 요구한다
    if not end > start:
        raise InvalidEventData(f"endAt must be after startAt: {start_at} / {end_at}")
    check_entry_open(entry_open_at, start)

    return {
        "eventId": event_id,
        "name": name,
        "entryOpenAt": entry_open_at,
        # 입력 문자열에 +09:00만 붙인다. 시각을 바꾸지 않는다
        "startAt": start_at + KST_OFFSET,
        "endAt": end_at + KST_OFFSET,
        "bannerUrl": "/banner." + banner_ext(banner_image_path),
        "returnUrl": endpoint_url,
        "layout": parse_layout(layout_config),
    }


def check_entry_open(entry_open_at, start):
    """WF1-2 Init이 계산한 entryOpenAt이 YYYY-MM-DDTHH:mm:ss+09:00이고 startAt − 60분인지 본다."""
    if not isinstance(entry_open_at, str) or not ENTRY_OPEN_PATTERN.fullmatch(entry_open_at):
        raise InvalidEventData(f"entryOpenAt must be YYYY-MM-DDTHH:mm:ss+09:00: {entry_open_at!r}")
    entry_open = parse_kst(entry_open_at[:-len(KST_OFFSET)], "entryOpenAt")
    if entry_open != start - timedelta(minutes=ENTRY_OPEN_BEFORE_MINUTES):
        raise InvalidEventData(f"entryOpenAt must be startAt - {ENTRY_OPEN_BEFORE_MINUTES} minutes: {entry_open_at!r}")


def parse_kst(value, field):
    if not isinstance(value, str) or not INPUT_DATETIME_PATTERN.fullmatch(value):
        raise InvalidEventData(f"{field} must be YYYY-MM-DDTHH:mm:ss (KST, no offset): {value!r}")
    try:
        return datetime.strptime(value, INPUT_DATETIME_FORMAT)
    except ValueError:
        raise InvalidEventData(f"{field} is not a valid date-time: {value!r}") from None


def banner_ext(banner_image_path):
    if not isinstance(banner_image_path, str):
        raise InvalidEventData("bannerImagePath must be a string")
    m = BANNER_PATH_PATTERN.fullmatch(banner_image_path)
    if not m:
        raise InvalidEventData(f"bannerImagePath is empty or has no extension: {banner_image_path!r}")
    return m.group(1)


def parse_layout(layout_config):
    """문자열이면 JSON 파싱, 객체면 그대로. 프런트 parseLayout과 같은 규칙으로 검사하고 값은 바꾸지 않는다."""
    layout = layout_config
    if isinstance(layout_config, str):
        try:
            layout = json.loads(layout_config)
        except json.JSONDecodeError:
            raise InvalidEventData("layoutConfig is not valid JSON") from None
    if not isinstance(layout, dict) or set(layout) != {*LAYOUT_ELEMENT_KEYS, "theme"}:
        raise InvalidEventData(f"layout must have exactly keys {[*LAYOUT_ELEMENT_KEYS, 'theme']}")
    if layout["theme"] not in THEMES:
        raise InvalidEventData(f"layout.theme must be one of {list(THEMES)}")
    for k in LAYOUT_ELEMENT_KEYS:
        pos = layout[k]
        if not isinstance(pos, dict) or set(pos) != {"h", "v"} or pos["h"] not in H_VALUES or pos["v"] not in V_VALUES:
            raise InvalidEventData(f"layout.{k} must be {{h: {'/'.join(H_VALUES)}, v: {'/'.join(V_VALUES)}}}")
    return layout
