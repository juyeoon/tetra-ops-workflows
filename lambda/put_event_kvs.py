"""tetra-{env}-wf-kvs: CloudFront KeyValueStore의 이벤트 키 {slug}.{tenant_id}를 쓴다.

WF1-2(init), WF2-1(patch active: true), WF2-2(patch entryOpen: true), WF4(patch active·entryOpen: false → delete)가 같이 쓴다.
값은 {"eventId": N, "active": bool, "entryOpen": bool}이고 PutKey는 부분 수정이 없어 세 필드를 항상 다 쓴다.

통째로 쓰는 put action은 두지 않는다. 스케줄 순서가 뒤바뀌면(WF2-1이 WF2-2보다 늦게 실행) 덮어쓰기가
다른 단계의 값(entryOpen: true)을 지운다. patch는 자기 필드만 바꾼다.

PutKey의 IfMatch는 키가 아니라 스토어 전체 ETag(DescribeKeyValueStore)다. 다른 이벤트가 어떤 키를 써도
ETag가 바뀌어 충돌하므로, init·patch 모두 충돌하면 짧게 쉬고 다시 읽어서 최대 MAX_ATTEMPTS번 쓴다.
TODO(첫 실행 확인): ETag 불일치 때 실제 에러 이름이 ConflictException인지

KVS API는 SigV4A 서명이 필요해 botocore[crt](awscrt)가 있어야 한다(requirements.txt). VPC 밖.
"""
import json
import os
import random
import time

import boto3

KVS_ARN = os.environ["KVS_ARN"]
MAX_ATTEMPTS = 3
RETRY_SLEEP_SECONDS = (0.1, 0.5)

kvs = boto3.client("cloudfront-keyvaluestore")


class KvsKeyConflict(Exception):
    """키가 다른 eventId를 가리킨다(slug 충돌 등). 덮어쓰면 다른 이벤트가 깨진다."""


class KvsKeyNotFound(Exception):
    """patch할 키가 없다. init(WF1-2)이 먼저 돼 있어야 한다."""


def handler(event, context):
    action = event["action"]
    if action == "init":
        return init(event["key"], event["eventId"])
    if action == "patch":
        fields = {f: event[f] for f in ("active", "entryOpen") if f in event}
        return patch(event["key"], event["eventId"], fields)
    if action == "delete":
        return delete(event["key"], event["eventId"])
    if action == "get":
        # DescribeKeyValueStore를 먼저 불러, KVS_ARN이 틀린 것을 "키 없음"(null)으로 착각하지 않게 한다
        return {"key": event["key"], "value": read_with_etag(event["key"])[1]}
    raise ValueError(f"unknown action: {action}")


def init(key, event_id):
    """키가 없으면 닫힌 값으로 만든다. 있고 eventId가 같으면 아무것도 바꾸지 않는다(재실행이 열린 이벤트를 닫지 않게)."""
    check_event_id(event_id)

    def attempt():
        etag, current = read_with_etag(key)
        if current is not None:
            check_same_event(key, current, event_id)
            return {"key": key, "value": current, "created": False}
        value = {"eventId": event_id, "active": False, "entryOpen": False}
        put(key, value, etag)
        return {"key": key, "value": value, "created": True}

    return with_conflict_retry(attempt)


def patch(key, event_id, fields):
    """넘긴 필드만 바꾸고 세 필드를 다 다시 쓴다."""
    check_event_id(event_id)
    if not fields or any(not isinstance(v, bool) for v in fields.values()):
        raise ValueError(f"patch needs active and/or entryOpen as boolean: {fields!r}")

    def attempt():
        etag, current = read_with_etag(key)
        if current is None:
            raise KvsKeyNotFound(f"key not found: {key}")
        check_same_event(key, current, event_id)
        value = {
            "eventId": event_id,
            "active": fields.get("active", current.get("active", False)),
            "entryOpen": fields.get("entryOpen", current.get("entryOpen", False)),
        }
        put(key, value, etag)
        return {"key": key, "value": value}

    return with_conflict_retry(attempt)


def delete(key, event_id):
    """WF4 정리: 키를 지운다. 없으면 지운 것과 같으므로 성공(deleted=False). 다른 eventId면 지우지 않고 KvsKeyConflict."""
    check_event_id(event_id)

    def attempt():
        etag, current = read_with_etag(key)
        if current is None:
            return {"key": key, "deleted": False}
        check_same_event(key, current, event_id)
        try:
            kvs.delete_key(KvsARN=KVS_ARN, Key=key, IfMatch=etag)
        except kvs.exceptions.ResourceNotFoundException:
            # 읽은 뒤 다른 실행이 먼저 지웠다(스케줄러 중복 실행)
            return {"key": key, "deleted": False}
        return {"key": key, "deleted": True}

    return with_conflict_retry(attempt)


def with_conflict_retry(attempt):
    for n in range(1, MAX_ATTEMPTS + 1):
        try:
            return attempt()
        except kvs.exceptions.ConflictException:
            if n == MAX_ATTEMPTS:
                raise
            # 같은 순간에 충돌한 쓰기끼리 다시 부딪히지 않게 흩는다
            time.sleep(random.uniform(*RETRY_SLEEP_SECONDS))


def check_event_id(event_id):
    if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id <= 0:
        raise ValueError(f"eventId must be a positive integer: {event_id!r}")


def check_same_event(key, current, event_id):
    if current.get("eventId") != event_id:
        raise KvsKeyConflict(f"key {key} belongs to eventId {current.get('eventId')!r}, not {event_id}")


def read_with_etag(key):
    """(스토어 ETag, 현재 값 또는 None). ETag를 먼저 읽어야 값이 그 ETag보다 오래되지 않는다."""
    etag = kvs.describe_key_value_store(KvsARN=KVS_ARN)["ETag"]
    return etag, get_value(key)


def get_value(key):
    try:
        resp = kvs.get_key(KvsARN=KVS_ARN, Key=key)
    except kvs.exceptions.ResourceNotFoundException:
        return None
    return json.loads(resp["Value"])


def put(key, value, etag):
    # router·api-gate Function이 파싱하므로 공백 없이 쓴다
    kvs.put_key(KvsARN=KVS_ARN, Key=key, Value=json.dumps(value, separators=(",", ":")), IfMatch=etag)
