"""gitops_tenant의 WF2-2·WF4용 추가분(read, patch, appStatus expect=absent) 단위 테스트.

GitLab·EKS·AWS는 부르지 않는다. 기존 test_gitops_tenant.py는 고치지 않고 이 파일에 더한다.
"""
import base64
import os
import sys
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(__file__))
# 가짜 boto3·kubernetes 모듈은 기존 테스트가 설치한 것을 그대로 쓴다. 따로 만들면 import 순서에 따라
# gitops_tenant가 다른 ApiException 클래스를 잡게 되어 기존 테스트가 깨진다
import test_gitops_tenant  # noqa: E402

g = test_gitops_tenant.g

SHA = "a" * 40
NEWER = "b" * 40
PATH = "events/dev/1043.yaml"
# WF1-2 CommitEventValues가 만드는 파일과 같은 내용·순서
INITIAL = (
    "eventId: 1043\ntenantId: k7f2m9qx4b1t\nslug: a8k2m9x3\ntrafficPlan: L\n"
    "scaledUp: false\nstockLoad: false\naggregate: false\nfrozen: false\n"
)


def file_resp(content, last_commit=SHA):
    return mock.Mock(status_code=200, json=mock.Mock(return_value={
        "content": base64.b64encode(content.encode()).decode(), "last_commit_id": last_commit}))


def commit_resp(sha=NEWER):
    return mock.Mock(status_code=201, json=mock.Mock(return_value={"id": sha}))


def stale_resp():
    resp = mock.Mock(status_code=400, json=mock.Mock(return_value={
        "message": "You are attempting to update a file that has changed since you started editing it."}))
    resp.raise_for_status.side_effect = requests.HTTPError("400", response=resp)
    return resp


class GitLabTestCase(unittest.TestCase):
    def setUp(self):
        self.s = mock.Mock()
        p = mock.patch.object(g, "gitlab_session", return_value=self.s)
        p.start()
        self.addCleanup(p.stop)
        t = mock.patch.object(g, "time")
        self.sleep = t.start().sleep
        self.addCleanup(t.stop)

    def posted(self, i=-1):
        return self.s.post.call_args_list[i].kwargs["json"]


class ReadTest(GitLabTestCase):
    def test_reads_fields_with_types(self):
        self.s.get.return_value = file_resp(INITIAL)
        out = g.handler({"action": "read", "filePath": PATH}, None)
        self.assertTrue(out["exists"])
        self.assertEqual(out["fields"]["eventId"], 1043)
        self.assertIs(out["fields"]["scaledUp"], False)
        self.assertEqual(list(out["fields"]), ["eventId", "tenantId", "slug", "trafficPlan",
                                               "scaledUp", "stockLoad", "aggregate", "frozen"])

    def test_uses_branch_ref(self):
        self.s.get.return_value = file_resp(INITIAL)
        g.read(PATH)
        self.assertEqual(self.s.get.call_args.kwargs["params"], {"ref": "main"})
        self.assertIn("/repository/files/events%2Fdev%2F1043.yaml", self.s.get.call_args.args[0])

    def test_missing_file(self):
        self.s.get.return_value = mock.Mock(status_code=404)
        self.assertEqual(g.read(PATH), {"exists": False, "fields": None})

    def test_transient_error_retried(self):
        self.s.get.side_effect = [mock.Mock(status_code=502), file_resp(INITIAL)]
        self.assertTrue(g.read(PATH)["exists"])
        self.sleep.assert_called_once_with(1)

    def test_non_mapping_is_error(self):
        self.s.get.return_value = file_resp("- a\n- b\n")
        with self.assertRaises(ValueError):
            g.read(PATH)


class PatchTest(GitLabTestCase):
    def test_changes_only_given_keys_keeping_order(self):
        self.s.get.return_value = file_resp(INITIAL)
        self.s.post.return_value = commit_resp()
        out = g.handler({"action": "patch", "filePath": PATH, "commitMessage": "wf2-2: open event 1043",
                         "set": {"scaledUp": True, "stockLoad": True, "frozen": False}}, None)
        self.assertEqual(out["commitSha"], NEWER)
        self.assertTrue(out["changed"])
        body = self.posted()
        self.assertEqual(body["commit_message"], "wf2-2: open event 1043")
        self.assertEqual(body["branch"], "main")
        action = body["actions"][0]
        self.assertEqual(action["action"], "update")
        self.assertEqual(action["last_commit_id"], SHA)
        self.assertEqual(action["content"], INITIAL.replace("scaledUp: false", "scaledUp: true")
                         .replace("stockLoad: false", "stockLoad: true"))

    def test_new_key_is_appended(self):
        self.s.get.return_value = file_resp(INITIAL)
        self.s.post.return_value = commit_resp()
        out = g.patch(PATH, {"stockLoadRun": 2}, "m")
        self.assertTrue(self.posted()["actions"][0]["content"].endswith("frozen: false\nstockLoadRun: 2\n"))
        self.assertEqual(list(out["fields"])[-1], "stockLoadRun")

    def test_same_values_do_not_commit(self):
        self.s.get.return_value = file_resp(INITIAL, last_commit=SHA)
        out = g.patch(PATH, {"scaledUp": False, "frozen": False}, "m")
        self.assertEqual(out, {"commitSha": SHA, "changed": False, "fields": out["fields"]})
        self.s.post.assert_not_called()

    def test_same_values_with_different_formatting_do_not_commit(self):
        # 사람이 따옴표·공백만 바꾼 파일이어도 값이 같으면 커밋하지 않는다
        self.s.get.return_value = file_resp(INITIAL.replace("slug: a8k2m9x3", "slug:   'a8k2m9x3'"))
        self.assertFalse(g.patch(PATH, {"frozen": False}, "m")["changed"])
        self.s.post.assert_not_called()

    def test_bool_and_int_are_different(self):
        self.s.get.return_value = file_resp("eventId: 1043\nstockLoadRun: 1\n")
        self.s.post.return_value = commit_resp()
        self.assertTrue(g.patch(PATH, {"stockLoadRun": True}, "m")["changed"])

    def test_missing_file_raises(self):
        self.s.get.return_value = mock.Mock(status_code=404)
        with self.assertRaises(g.EventFileNotFound):
            g.patch(PATH, {"frozen": True}, "m")
        self.s.post.assert_not_called()

    def test_stale_file_rereads_and_retries(self):
        # 읽은 뒤 다른 실행이 frozen: true를 커밋 → GitLab 거부 → 다시 읽은 값 위에 바꾼다
        self.s.get.side_effect = [file_resp(INITIAL, SHA), file_resp(INITIAL.replace("frozen: false", "frozen: true"), NEWER)]
        self.s.post.side_effect = [stale_resp(), commit_resp("c" * 40)]
        out = g.patch(PATH, {"aggregate": True}, "m")
        self.assertEqual(out["commitSha"], "c" * 40)
        second = self.posted(1)["actions"][0]
        self.assertEqual(second["last_commit_id"], NEWER)
        self.assertIn("frozen: true", second["content"])
        self.assertIn("aggregate: true", second["content"])
        self.sleep.assert_called_once_with(1)

    def test_stale_file_and_transient_share_three_attempts(self):
        self.s.get.return_value = file_resp(INITIAL)
        self.s.post.side_effect = [stale_resp(), mock.Mock(status_code=502), stale_resp()]
        with self.assertRaises(g.GitLabTransientError):
            g.patch(PATH, {"aggregate": True}, "m")
        self.assertEqual(self.s.get.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)

    def test_other_400_is_not_retried(self):
        resp = mock.Mock(status_code=400, json=mock.Mock(return_value={"message": "branch is protected"}))
        resp.raise_for_status.side_effect = requests.HTTPError("400", response=resp)
        self.s.get.return_value = file_resp(INITIAL)
        self.s.post.return_value = resp
        with self.assertRaises(requests.HTTPError):
            g.patch(PATH, {"aggregate": True}, "m")
        self.assertEqual(self.s.post.call_count, 1)
        self.sleep.assert_not_called()

    def test_empty_set_is_rejected(self):
        for bad in ({}, None, ["frozen"]):
            with self.assertRaises(ValueError):
                g.patch(PATH, bad, "m")
        self.s.get.assert_not_called()


class AppAbsenceTest(unittest.TestCase):
    def setUp(self):
        self.api = mock.Mock()
        p = mock.patch.object(g, "custom_objects_api", return_value=self.api)
        p.start()
        self.addCleanup(p.stop)

    def call(self, **extra):
        return g.handler({"action": "appStatus", "appName": "event-1043", "expect": "absent", **extra}, None)

    def test_missing_app_is_ready_without_commit_sha(self):
        self.api.get_namespaced_custom_object.side_effect = g.ApiException(404)
        self.assertEqual(self.call(), {"state": "READY", "detail": "app not found"})

    def test_existing_app_is_waiting_without_refresh_patch(self):
        self.api.get_namespaced_custom_object.return_value = {"metadata": {"deletionTimestamp": "2026-11-02T01:00:00Z"}}
        self.assertEqual(self.call(commitSha=SHA), {"state": "WAITING", "detail": "app deleting"})
        self.api.patch_namespaced_custom_object.assert_not_called()

    def test_existing_app_not_yet_deleting(self):
        self.api.get_namespaced_custom_object.return_value = {"metadata": {}, "status": {"health": {"status": "Degraded"}}}
        self.assertEqual(self.call()["detail"], "app still exists")

    def test_other_api_error_raises(self):
        self.api.get_namespaced_custom_object.side_effect = g.ApiException(403)
        with self.assertRaises(g.ApiException):
            self.call()

    def test_default_and_present_use_values(self):
        values = {"scaledUp": True}
        with mock.patch.object(g, "app_status", return_value={"state": "READY"}) as st:
            g.handler({"action": "appStatus", "appName": "event-1043", "expectValues": values}, None)
            g.handler({"action": "appStatus", "appName": "event-1043", "expectValues": values, "expect": "present",
                       "acceptHealth": ["Suspended"]}, None)
        self.assertEqual(st.call_args_list, [mock.call("event-1043", values, ["Healthy"], None),
                                             mock.call("event-1043", values, ["Suspended"], None)])

    def test_present_ignores_old_commit_sha(self):
        # 예전 입력(commitSha)이 와도 쓰지 않는다. expectValues가 없으면 sync·health만 본다
        with mock.patch.object(g, "app_status", return_value={"state": "READY"}) as st:
            g.handler({"action": "appStatus", "appName": "event-1043", "commitSha": SHA}, None)
        st.assert_called_once_with("event-1043", {}, ["Healthy"], None)

    def test_unknown_expect(self):
        with self.assertRaises(ValueError):
            self.call(expect="gone")


if __name__ == "__main__":
    unittest.main()
