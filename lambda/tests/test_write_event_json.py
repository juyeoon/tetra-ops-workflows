"""write_event_json 변환·검증 단위 테스트. S3는 부르지 않는다(botocore Stubber)."""
import json
import os
import sys
import unittest
from unittest import mock

import botocore.session
from botocore.stub import ANY, Stubber

os.environ.setdefault("AWS_DEFAULT_REGION", "ap-northeast-2")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import write_event_json as w  # noqa: E402

BUCKET = "tetra-storage-dev-k7f2m9qx4b1t"
KEY = "events/live/1043/event.json"
LAYOUT = {
    "title": {"h": "CENTER", "v": "TOP"},
    "banner": {"h": "CENTER", "v": "TOP"},
    "couponList": {"h": "CENTER", "v": "MIDDLE"},
    "issueButton": {"h": "CENTER", "v": "BOTTOM"},
    "theme": "WHITE",
}
# wf1-2/CLAUDE.md 3장 예시 입력 그대로(layout_config는 문자열)
LAYOUT_STRING = ('{"title":{"h":"CENTER","v":"TOP"},"banner":{"h":"CENTER","v":"TOP"},'
                 '"couponList":{"h":"CENTER","v":"MIDDLE"},"issueButton":{"h":"CENTER","v":"BOTTOM"},"theme":"WHITE"}')
# dev-docs/event_json_생성_구현_가이드_MVP.md 예시 출력
EXPECTED = {
    "eventId": 1043,
    "name": "추석맞이 전상품 쿠폰 발급",
    # "entryOpenAt": "2026-11-01T09:00:00+09:00",  # TEST-LEAD 원래 값
    "entryOpenAt": "2026-11-01T09:45:00+09:00",  # TEST-LEAD 시험용 15분
    "startAt": "2026-11-01T10:00:00+09:00",
    "endAt": "2026-11-01T12:00:00+09:00",
    "bannerUrl": "/banner.png",
    "returnUrl": "https://www.a-corp.com/event",
    "layout": LAYOUT,
}


def payload(**overrides):
    p = {
        "action": "write",
        "bucket": BUCKET,
        "key": KEY,
        "eventId": 1043,
        "name": "추석맞이 전상품 쿠폰 발급",
        "startAt": "2026-11-01T10:00:00",
        "endAt": "2026-11-01T12:00:00",
        "bannerImagePath": "assets/banners/1043/banner.png",
        "endpointUrl": "https://www.a-corp.com/event",
        "layoutConfig": LAYOUT_STRING,
        # WF1-2 Init이 계산해 넘긴다(MR B). Lambda는 형식과 startAt − 60분만 검사한다
        # "entryOpenAt": "2026-11-01T09:00:00+09:00",  # TEST-LEAD 원래 값
        "entryOpenAt": "2026-11-01T09:45:00+09:00",  # TEST-LEAD 시험용 15분
    }
    p.update(overrides)
    return p


def build(**overrides):
    p = payload(**overrides)
    return w.build_event_json(p["eventId"], p["name"], p["startAt"], p["endAt"], p["bannerImagePath"],
                              p["endpointUrl"], p["layoutConfig"], p["entryOpenAt"])


class WriteTest(unittest.TestCase):
    def setUp(self):
        client = botocore.session.get_session().create_client(
            "s3", region_name="ap-northeast-2", aws_access_key_id="test", aws_secret_access_key="test",
        )
        self.stub = Stubber(client)
        self.stub.activate()
        patcher = mock.patch.object(w, "s3", client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.stub.assert_no_pending_responses()
        self.stub.deactivate()

    def test_uploads_guide_example_with_metadata(self):
        self.stub.add_response("put_object", {"ETag": '"x"'}, {
            "Bucket": BUCKET, "Key": KEY, "Body": ANY,
            "ContentType": "application/json; charset=utf-8",
            "CacheControl": "public, max-age=0, s-maxage=60",
        })
        with mock.patch.object(w.s3, "put_object", wraps=w.s3.put_object) as put:
            result = w.handler(payload(), None)
        self.assertEqual(result, {"key": KEY, "bannerUrl": "/banner.png"})

        body = put.call_args.kwargs["Body"]
        self.assertIsInstance(body, bytes)
        self.assertFalse(body.startswith(b"\xef\xbb\xbf"), "BOM 없음")
        text = body.decode("utf-8")
        self.assertIn("추석맞이", text, "한글을 \\u로 이스케이프하지 않음")
        doc = json.loads(text)
        self.assertEqual(doc, EXPECTED)
        self.assertEqual(list(doc), list(EXPECTED), "필드 8개, 가이드 예시 순서")
        self.assertIsInstance(doc["layout"], dict)

    def test_invalid_input_does_not_upload(self):
        # put_object 응답을 넣지 않았으므로 불리면 Stubber가 다른 예외를 낸다
        with self.assertRaises(w.InvalidEventData):
            w.handler(payload(bannerImagePath=""), None)

    def test_unknown_action(self):
        with self.assertRaises(ValueError):
            w.handler(payload(action="put"), None)


class BuildTest(unittest.TestCase):
    def test_layout_object_input(self):
        self.assertEqual(build(layoutConfig=dict(LAYOUT)), EXPECTED)

    def test_time_prefix_kept_verbatim(self):
        # doc = build(startAt="2026-11-01T10:07:09", endAt="2026-11-01T23:59:59", entryOpenAt="2026-11-01T09:07:09+09:00")  # TEST-LEAD 원래 값
        doc = build(startAt="2026-11-01T10:07:09", endAt="2026-11-01T23:59:59", entryOpenAt="2026-11-01T09:52:09+09:00")  # TEST-LEAD 시험용 15분
        self.assertEqual(doc["startAt"], "2026-11-01T10:07:09+09:00")
        self.assertEqual(doc["endAt"], "2026-11-01T23:59:59+09:00")
        # self.assertEqual(doc["entryOpenAt"], "2026-11-01T09:07:09+09:00")  # TEST-LEAD 원래 값
        self.assertEqual(doc["entryOpenAt"], "2026-11-01T09:52:09+09:00")  # TEST-LEAD 시험용 15분

    def test_entry_open_crosses_midnight_and_month(self):
        # doc = build(startAt="2026-11-01T00:30:00", entryOpenAt="2026-10-31T23:30:00+09:00")  # TEST-LEAD 원래 값
        doc = build(startAt="2026-11-01T00:03:00", entryOpenAt="2026-10-31T23:48:00+09:00")  # TEST-LEAD 시험용 15분
        # self.assertEqual(doc["entryOpenAt"], "2026-10-31T23:30:00+09:00")  # TEST-LEAD 원래 값
        self.assertEqual(doc["entryOpenAt"], "2026-10-31T23:48:00+09:00")  # TEST-LEAD 시험용 15분

    def test_rejects_bad_entry_open_format(self):
        # 오프셋 자릿수가 틀린 값, 오프셋 없음, UTC 등은 event.json에 쓰지 않는다
        # for bad in ("2026-11-01T09:00:00+009:00", "2026-11-01T09:00:00", "2026-11-01T09:00:00Z",  # TEST-LEAD 원래 값
        for bad in ("2026-11-01T09:45:00+009:00", "2026-11-01T09:45:00", "2026-11-01T09:45:00Z",  # TEST-LEAD 시험용 15분
                    # "2026-11-01T00:00:00+00:00", "2026-11-01T09:00+09:00", "", None):  # TEST-LEAD 원래 값
                    "2026-11-01T00:45:00+00:00", "2026-11-01T09:45+09:00", "", None):  # TEST-LEAD 시험용 15분
            with self.assertRaises(w.InvalidEventData, msg=repr(bad)):
                build(entryOpenAt=bad)

    def test_rejects_entry_open_not_60_minutes_before(self):
        # for bad in ("2026-11-01T09:00:01+09:00", "2026-11-01T08:59:59+09:00", "2026-11-01T10:00:00+09:00"):  # TEST-LEAD 원래 값
        for bad in ("2026-11-01T09:45:01+09:00", "2026-11-01T09:44:59+09:00", "2026-11-01T10:00:00+09:00"):  # TEST-LEAD 시험용 15분
            with self.assertRaises(w.InvalidEventData, msg=bad):
                build(entryOpenAt=bad)

    def test_handler_requires_entry_open_at(self):
        p = payload()
        del p["entryOpenAt"]
        with self.assertRaises(KeyError):
            w.handler(p, None)

    def test_rejects_bad_time_format(self):
        for bad in ("2026-11-01T10:00:00+09:00", "2026-11-01T10:00", "2026-11-01T10:00:00.000",
                    "2026-11-01 10:00:00", "2026-02-30T10:00:00", "", None):
            with self.assertRaises(w.InvalidEventData, msg=repr(bad)):
                build(startAt=bad)

    def test_rejects_end_not_after_start(self):
        for end in ("2026-11-01T10:00:00", "2026-11-01T09:59:59"):
            with self.assertRaises(w.InvalidEventData, msg=end):
                build(endAt=end)

    def test_banner_extension(self):
        self.assertEqual(build(bannerImagePath="assets/banners/1043/banner.JPEG")["bannerUrl"], "/banner.JPEG")
        self.assertEqual(build(bannerImagePath="assets/banners/1043/banner.tar.webp")["bannerUrl"], "/banner.webp")

    def test_rejects_banner_without_extension(self):
        for bad in ("", None, "assets/banners/1043/banner", "assets/banners/1043/banner.",
                    "assets/banners/1043/.png", "assets.v2/banners/1043/banner", "assets/banners/1043/"):
            with self.assertRaises(w.InvalidEventData, msg=repr(bad)):
                build(bannerImagePath=bad)

    def test_rejects_bad_event_id(self):
        for bad in ("1043", True, 0, -5, 1043.0, None):
            with self.assertRaises(w.InvalidEventData, msg=repr(bad)):
                build(eventId=bad)

    def test_rejects_non_string_name_or_url(self):
        with self.assertRaises(w.InvalidEventData):
            build(name=None)
        with self.assertRaises(w.InvalidEventData):
            build(endpointUrl=123)

    def test_name_with_quotes_is_serialized_safely(self):
        name = '"따옴표" \\ 역슬래시'
        self.assertEqual(json.loads(json.dumps(build(name=name), ensure_ascii=False))["name"], name)


class LayoutTest(unittest.TestCase):
    def bad(self, layout_config):
        with self.assertRaises(w.InvalidEventData):
            w.parse_layout(layout_config)

    def variant(self, **changes):
        layout = json.loads(json.dumps(LAYOUT))
        layout.update(changes)
        return layout

    def test_string_and_object_give_same_object(self):
        self.assertEqual(w.parse_layout(LAYOUT_STRING), LAYOUT)
        self.assertEqual(w.parse_layout(LAYOUT), LAYOUT)

    def test_rejects_invalid_json(self):
        self.bad("{title:")

    def test_rejects_double_encoded(self):
        self.bad(json.dumps(LAYOUT_STRING))

    def test_rejects_non_object(self):
        self.bad([LAYOUT])
        self.bad(None)

    def test_rejects_missing_or_extra_key(self):
        missing = dict(LAYOUT)
        del missing["theme"]
        self.bad(missing)
        self.bad(self.variant(footer={"h": "LEFT", "v": "TOP"}))

    def test_rejects_bad_theme(self):
        self.bad(self.variant(theme="BLACK"))
        self.bad(self.variant(theme="white"))

    def test_rejects_bad_position(self):
        self.bad(self.variant(title={"h": "MIDDLE", "v": "TOP"}))
        self.bad(self.variant(banner={"h": "LEFT", "v": "CENTER"}))
        self.bad(self.variant(couponList={"h": "LEFT"}))
        self.bad(self.variant(issueButton={"h": "LEFT", "v": "TOP", "z": 1}))
        self.bad(self.variant(title="CENTER"))

    def test_all_allowed_values_pass(self):
        for h in w.H_VALUES:
            for v in w.V_VALUES:
                for theme in w.THEMES:
                    w.parse_layout(self.variant(title={"h": h, "v": v}, theme=theme))


if __name__ == "__main__":
    unittest.main()
