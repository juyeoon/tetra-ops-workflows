"""put_event_kvs init·patch·get 단위 테스트. KVS는 부르지 않는다(botocore Stubber, 실제 API 모델로 파라미터 검증)."""
import json
import os
import sys
import unittest
from unittest import mock

import botocore.session
from botocore.stub import Stubber

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ["KVS_ARN"] = "arn:aws:cloudfront::000000000000:key-value-store/00000000-0000-0000-0000-000000000000"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import put_event_kvs as k  # noqa: E402

ARN = os.environ["KVS_ARN"]
KEY = "a8k2m9x3.k7f2m9qx4b1t"


def kvs_value(event_id=1043, active=False, entry_open=False):
    return json.dumps({"eventId": event_id, "active": active, "entryOpen": entry_open}, separators=(",", ":"))


class KvsTestCase(unittest.TestCase):
    def setUp(self):
        # 다른 테스트가 boto3를 가짜 모듈로 바꿔 둘 수 있어 botocore로 직접 만든다
        client = botocore.session.get_session().create_client(
            "cloudfront-keyvaluestore", region_name="us-east-1",
            aws_access_key_id="test", aws_secret_access_key="test",
        )
        self.stub = Stubber(client)
        self.stub.activate()
        patcher = mock.patch.object(k, "kvs", client)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = mock.patch.object(k.time, "sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def tearDown(self):
        self.stub.assert_no_pending_responses()
        self.stub.deactivate()

    def expect_describe(self, etag):
        self.stub.add_response(
            "describe_key_value_store",
            {"ItemCount": 1, "TotalSizeInBytes": 1, "KvsARN": ARN, "Created": "2026-10-19T00:00:00Z", "ETag": etag},
            {"KvsARN": ARN},
        )

    def expect_get(self, value):
        if value is None:
            self.stub.add_client_error("get_key", "ResourceNotFoundException", http_status_code=404,
                                       expected_params={"KvsARN": ARN, "Key": KEY})
        else:
            self.stub.add_response("get_key", {"Key": KEY, "Value": value, "ItemCount": 1, "TotalSizeInBytes": 1},
                                   {"KvsARN": ARN, "Key": KEY})

    def expect_put(self, value, etag, conflict=False):
        params = {"KvsARN": ARN, "Key": KEY, "Value": value, "IfMatch": etag}
        if conflict:
            self.stub.add_client_error("put_key", "ConflictException", http_status_code=409, expected_params=params)
        else:
            self.stub.add_response("put_key", {"ItemCount": 1, "TotalSizeInBytes": 1, "ETag": etag + "-next"}, params)


class InitTest(KvsTestCase):
    def test_creates_closed_value_when_key_missing(self):
        self.expect_describe("e1")
        self.expect_get(None)
        self.expect_put('{"eventId":1043,"active":false,"entryOpen":false}', "e1")
        result = k.handler({"action": "init", "key": KEY, "eventId": 1043}, None)
        self.assertEqual(result, {"key": KEY, "value": {"eventId": 1043, "active": False, "entryOpen": False},
                                  "created": True})

    def test_same_event_changes_nothing_even_if_open(self):
        # 재실행이 이미 열린 이벤트(active·entryOpen true)를 닫으면 안 된다. put_key가 불리면 Stubber가 실패시킨다
        self.expect_describe("e1")
        self.expect_get(kvs_value(active=True, entry_open=True))
        result = k.init(KEY, 1043)
        self.assertEqual(result, {"key": KEY, "value": {"eventId": 1043, "active": True, "entryOpen": True},
                                  "created": False})

    def test_other_event_raises_conflict(self):
        self.expect_describe("e1")
        self.expect_get(kvs_value(event_id=999))
        with self.assertRaises(k.KvsKeyConflict):
            k.init(KEY, 1043)

    def test_etag_conflict_rereads_and_retries_with_jitter(self):
        self.expect_describe("e1")
        self.expect_get(None)
        self.expect_put(kvs_value(), "e1", conflict=True)
        self.expect_describe("e2")
        self.expect_get(None)
        self.expect_put(kvs_value(), "e2")
        self.assertTrue(k.init(KEY, 1043)["created"])
        self.sleep.assert_called_once()
        self.assertTrue(0.1 <= self.sleep.call_args.args[0] <= 0.5)

    def test_conflict_then_key_appears_with_same_event(self):
        # 같은 실행의 앞선 시도가 실제로는 써졌거나 동시 실행이 먼저 썼다
        self.expect_describe("e1")
        self.expect_get(None)
        self.expect_put(kvs_value(), "e1", conflict=True)
        self.expect_describe("e2")
        self.expect_get(kvs_value())
        self.assertFalse(k.init(KEY, 1043)["created"])

    def test_gives_up_after_three_conflicts(self):
        for etag in ("e1", "e2", "e3"):
            self.expect_describe(etag)
            self.expect_get(None)
            self.expect_put(kvs_value(), etag, conflict=True)
        with self.assertRaises(k.kvs.exceptions.ConflictException):
            k.init(KEY, 1043)
        self.assertEqual(self.sleep.call_count, 2)

    def test_rejects_non_integer_event_id(self):
        for bad in ("1043", True, 0, -1, 1043.5):
            with self.assertRaises(ValueError, msg=repr(bad)):
                k.init(KEY, bad)


class PatchTest(KvsTestCase):
    def test_active_keeps_entry_open(self):
        # WF2-1이 WF2-2보다 늦게 실행돼도 entryOpen: true가 지워지지 않는다
        self.expect_describe("e1")
        self.expect_get(kvs_value(active=False, entry_open=True))
        self.expect_put('{"eventId":1043,"active":true,"entryOpen":true}', "e1")
        result = k.handler({"action": "patch", "key": KEY, "eventId": 1043, "active": True}, None)
        self.assertEqual(result, {"key": KEY, "value": {"eventId": 1043, "active": True, "entryOpen": True}})

    def test_entry_open_only(self):
        self.expect_describe("e1")
        self.expect_get(kvs_value(active=True))
        self.expect_put(kvs_value(active=True, entry_open=True), "e1")
        k.handler({"action": "patch", "key": KEY, "eventId": 1043, "entryOpen": True}, None)

    def test_both_fields(self):
        self.expect_describe("e1")
        self.expect_get(kvs_value(active=True, entry_open=True))
        self.expect_put(kvs_value(), "e1")
        k.patch(KEY, 1043, {"active": False, "entryOpen": False})

    def test_conflict_rereads_current_value(self):
        # 충돌 사이에 다른 단계가 entryOpen을 열었다면 다시 읽은 값을 기준으로 쓴다
        self.expect_describe("e1")
        self.expect_get(kvs_value())
        self.expect_put(kvs_value(active=True), "e1", conflict=True)
        self.expect_describe("e2")
        self.expect_get(kvs_value(entry_open=True))
        self.expect_put(kvs_value(active=True, entry_open=True), "e2")
        self.assertEqual(k.patch(KEY, 1043, {"active": True})["value"],
                         {"eventId": 1043, "active": True, "entryOpen": True})
        self.sleep.assert_called_once()

    def test_missing_key_raises(self):
        self.expect_describe("e1")
        self.expect_get(None)
        with self.assertRaises(k.KvsKeyNotFound):
            k.patch(KEY, 1043, {"active": True})

    def test_other_event_raises_conflict(self):
        self.expect_describe("e1")
        self.expect_get(kvs_value(event_id=999))
        with self.assertRaises(k.KvsKeyConflict):
            k.patch(KEY, 1043, {"active": True})

    def test_requires_boolean_fields(self):
        for bad in ({}, {"active": "true"}, {"entryOpen": 1}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                k.patch(KEY, 1043, bad)

    def test_handler_without_patch_fields_raises(self):
        with self.assertRaises(ValueError):
            k.handler({"action": "patch", "key": KEY, "eventId": 1043, "eventIdx": 1}, None)


class GetTest(KvsTestCase):
    def test_existing(self):
        self.expect_describe("e1")
        self.expect_get(kvs_value(active=True))
        self.assertEqual(k.handler({"action": "get", "key": KEY}, None),
                         {"key": KEY, "value": {"eventId": 1043, "active": True, "entryOpen": False}})

    def test_missing_is_null(self):
        self.expect_describe("e1")
        self.expect_get(None)
        self.assertEqual(k.handler({"action": "get", "key": KEY}, None), {"key": KEY, "value": None})

    def test_unknown_action(self):
        with self.assertRaises(ValueError):
            k.handler({"action": "put", "key": KEY}, None)


class DeleteTest(KvsTestCase):
    """WF4 정리 단계(MR B): ETag는 매번 새로, 키가 없으면 성공, 다른 eventId면 지우지 않고 실패."""

    def expect_delete(self, etag, error=None):
        params = {"KvsARN": ARN, "Key": KEY, "IfMatch": etag}
        if error:
            self.stub.add_client_error("delete_key", error, http_status_code=409 if error == "ConflictException" else 404,
                                       expected_params=params)
        else:
            self.stub.add_response("delete_key", {"ItemCount": 0, "TotalSizeInBytes": 0, "ETag": etag + "-next"}, params)

    def call(self, event_id=1043):
        return k.handler({"action": "delete", "key": KEY, "eventId": event_id}, None)

    def test_deletes_closed_key(self):
        self.expect_describe("e1")
        self.expect_get(kvs_value())
        self.expect_delete("e1")
        self.assertEqual(self.call(), {"key": KEY, "deleted": True})

    def test_missing_key_is_success_without_delete(self):
        self.expect_describe("e1")
        self.expect_get(None)
        self.assertEqual(self.call(), {"key": KEY, "deleted": False})

    def test_other_event_is_not_deleted(self):
        self.expect_describe("e1")
        self.expect_get(kvs_value(event_id=999))
        with self.assertRaises(k.KvsKeyConflict):
            self.call()

    def test_conflict_rereads_with_new_etag(self):
        self.expect_describe("e1")
        self.expect_get(kvs_value())
        self.expect_delete("e1", error="ConflictException")
        self.expect_describe("e2")
        self.expect_get(kvs_value())
        self.expect_delete("e2")
        self.assertEqual(self.call(), {"key": KEY, "deleted": True})
        self.sleep.assert_called_once()

    def test_deleted_by_another_run_between_read_and_delete(self):
        self.expect_describe("e1")
        self.expect_get(kvs_value())
        self.expect_delete("e1", error="ResourceNotFoundException")
        self.assertEqual(self.call(), {"key": KEY, "deleted": False})

    def test_rejects_non_integer_event_id(self):
        with self.assertRaises(ValueError):
            self.call(event_id="1043")


if __name__ == "__main__":
    unittest.main()
