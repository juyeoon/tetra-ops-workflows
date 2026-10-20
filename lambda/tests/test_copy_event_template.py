"""copy_event_template 복사 단위 테스트. S3는 부르지 않는다(botocore Stubber)."""
import os
import sys
import unittest
from unittest import mock

import botocore.session
from botocore.stub import Stubber

os.environ.setdefault("AWS_DEFAULT_REGION", "ap-northeast-2")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import copy_event_template as c  # noqa: E402

SRC = "tetra-templates-dev"
DEST = "tetra-storage-dev-k7f2m9qx4b1t"


def obj(key, size=10):
    return {"Key": key, "Size": size}


class CopyTest(unittest.TestCase):
    def setUp(self):
        client = botocore.session.get_session().create_client(
            "s3", region_name="ap-northeast-2", aws_access_key_id="test", aws_secret_access_key="test",
        )
        self.stub = Stubber(client)
        self.stub.activate()
        patcher = mock.patch.object(c, "s3", client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.stub.assert_no_pending_responses()
        self.stub.deactivate()

    def expect_list(self, contents, token=None, next_token=None):
        params = {"Bucket": SRC, "Prefix": "apps/coupon/"}
        if token:
            params["ContinuationToken"] = token
        resp = {"IsTruncated": bool(next_token), "Contents": contents}
        if next_token:
            resp["NextContinuationToken"] = next_token
        self.stub.add_response("list_objects_v2", resp, params)

    def expect_copy(self, src_key, dest_key):
        self.stub.add_response("copy_object", {}, {
            "Bucket": DEST, "Key": dest_key,
            "CopySource": {"Bucket": SRC, "Key": src_key},
            "MetadataDirective": "COPY",
        })

    def test_copies_all_pages_with_relative_paths(self):
        self.expect_list([obj("apps/coupon/"), obj("apps/coupon/index.html")], next_token="t1")
        self.expect_copy("apps/coupon/index.html", "events/live/1043/index.html")
        self.expect_list([obj("apps/coupon/app-assets/index-abc.js")], token="t1")
        self.expect_copy("apps/coupon/app-assets/index-abc.js", "events/live/1043/app-assets/index-abc.js")
        result = c.handler({
            "action": "copy", "sourceBucket": SRC, "sourcePrefix": "apps/coupon/",
            "destBucket": DEST, "destPrefix": "events/live/1043/",
        }, None)
        self.assertEqual(result, {"copiedCount": 2})

    def test_empty_template_raises(self):
        self.expect_list([])
        with self.assertRaises(c.TemplateEmpty):
            c.copy(SRC, "apps/coupon/", DEST, "events/live/1043/")

    def test_only_folder_marker_is_empty(self):
        self.expect_list([obj("apps/coupon/", size=0)])
        with self.assertRaises(c.TemplateEmpty):
            c.copy(SRC, "apps/coupon/", DEST, "events/live/1043/")

    def test_prefix_must_be_folder(self):
        for src, dest in (("apps/coupon", "events/live/1043/"), ("apps/coupon/", "events/live/1043"),
                          ("", "events/live/1043/"), ("/", "events/live/1043/"),
                          ("/apps/coupon/", "events/live/1043/"), (None, "events/live/1043/")):
            with self.assertRaises(ValueError, msg=f"{src!r} {dest!r}"):
                c.copy(SRC, src, DEST, dest)

    def test_unknown_action(self):
        with self.assertRaises(ValueError):
            c.handler({"action": "sync"}, None)


if __name__ == "__main__":
    unittest.main()
