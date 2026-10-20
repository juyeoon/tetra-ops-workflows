"""gitops_tenant 반영 판정 단위 테스트. GitLab·EKS·AWS는 부르지 않는다(boto3·kubernetes는 가짜 모듈)."""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class FakeApiException(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


def install_fakes():
    sys.modules["boto3"] = mock.MagicMock()
    k8s_pkg = types.ModuleType("kubernetes")
    k8s_pkg.client = mock.MagicMock()
    rest = types.ModuleType("kubernetes.client.rest")
    rest.ApiException = FakeApiException
    sys.modules["kubernetes"] = k8s_pkg
    sys.modules["kubernetes.client"] = k8s_pkg.client
    sys.modules["kubernetes.client.rest"] = rest
    os.environ.update({
        "GITLAB_URL": "https://gitlab.example",
        "GITLAB_PROJECT": "tetra/ops/ops-values",
        "GITLAB_BRANCH": "main",
        "GITLAB_TOKEN_SECRET_ARN": "arn:aws:secretsmanager:ap-northeast-2:000000000000:secret:x",
        "EKS_CLUSTER_NAME": "tetra-dev",
    })


install_fakes()
import gitops_tenant as g  # noqa: E402

SHA = "a" * 40
NEWER = "b" * 40


def app(sync="Synced", health="Healthy", revision=SHA, revisions=None):
    s = {"status": sync}
    if revision:
        s["revision"] = revision
    if revisions:
        s["revisions"] = revisions
    return {"status": {"sync": s, "health": {"status": health}}}


class JudgeAppTest(unittest.TestCase):
    def judge(self, a, ancestor=False):
        check = mock.Mock(return_value=ancestor)
        state, detail = g.judge_app(a, SHA, check)
        return state, detail, check

    def test_ready_when_revision_matches_without_merge_base(self):
        state, _, check = self.judge(app())
        self.assertEqual(state, "READY")
        check.assert_not_called()

    def test_ready_when_commit_is_ancestor(self):
        state, detail, check = self.judge(app(revision=NEWER), ancestor=True)
        self.assertEqual(state, "READY")
        check.assert_called_once_with(NEWER)
        self.assertIn("ancestor", detail)

    def test_waiting_when_revision_differs_and_not_ancestor(self):
        state, _, check = self.judge(app(revision=NEWER), ancestor=False)
        self.assertEqual(state, "WAITING")
        check.assert_called_once_with(NEWER)

    def test_degraded(self):
        state, _, check = self.judge(app(sync="OutOfSync", health="Degraded"))
        self.assertEqual(state, "DEGRADED")
        check.assert_not_called()

    def test_degraded_even_if_synced_with_sha(self):
        self.assertEqual(self.judge(app(health="Degraded"))[0], "DEGRADED")

    def test_waiting_when_progressing(self):
        state, _, check = self.judge(app(health="Progressing"))
        self.assertEqual(state, "WAITING")
        check.assert_not_called()

    def test_waiting_when_out_of_sync(self):
        self.assertEqual(self.judge(app(sync="OutOfSync"))[0], "WAITING")

    def test_waiting_when_status_empty(self):
        self.assertEqual(self.judge({})[0], "WAITING")

    def test_multi_source_revisions(self):
        self.assertEqual(self.judge(app(revision=None, revisions=["c" * 40, SHA]))[0], "READY")


class AppStatusTest(unittest.TestCase):
    def setUp(self):
        self.api = mock.Mock()
        p = mock.patch.object(g, "custom_objects_api", return_value=self.api)
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch.object(g, "gitlab_session")
        p2.start()
        self.addCleanup(p2.stop)

    def test_app_not_found_is_waiting_without_patch(self):
        self.api.get_namespaced_custom_object.side_effect = FakeApiException(404)
        self.assertEqual(g.app_status("tenant-x", SHA)["state"], "WAITING")
        self.api.patch_namespaced_custom_object.assert_not_called()

    def test_other_api_error_raises(self):
        self.api.get_namespaced_custom_object.side_effect = FakeApiException(403)
        with self.assertRaises(FakeApiException):
            g.app_status("tenant-x", SHA)

    def test_waiting_patches_refresh(self):
        self.api.get_namespaced_custom_object.return_value = app(health="Progressing")
        self.assertEqual(g.app_status("tenant-x", SHA)["state"], "WAITING")
        body = self.api.patch_namespaced_custom_object.call_args.args[-1]
        self.assertEqual(body, {"metadata": {"annotations": {"argocd.argoproj.io/refresh": "normal"}}})

    def test_ready_does_not_patch(self):
        self.api.get_namespaced_custom_object.return_value = app()
        self.assertEqual(g.app_status("tenant-x", SHA)["state"], "READY")
        self.api.patch_namespaced_custom_object.assert_not_called()

    def test_patch_uses_merge_patch_content_type(self):
        self.api.get_namespaced_custom_object.return_value = app(health="Progressing")
        g.app_status("tenant-x", SHA)
        kwargs = self.api.patch_namespaced_custom_object.call_args.kwargs
        self.assertEqual(kwargs["_content_type"], "application/merge-patch+json")

    def test_multi_source_skips_unknown_sha_and_finds_ancestor(self):
        # 차트 저장소 SHA는 GitLab이 몰라 404, ops-values SHA는 commitSha의 후손
        chart_sha = "c" * 40
        self.api.get_namespaced_custom_object.return_value = app(revision=None, revisions=[chart_sha, NEWER])
        session = mock.Mock()
        session.get.side_effect = [
            mock.Mock(status_code=404),
            mock.Mock(status_code=200, json=mock.Mock(return_value={"id": SHA})),
        ]
        g.gitlab_session.return_value = session
        result = g.app_status("tenant-x", SHA)
        self.assertEqual(result["state"], "READY")
        refs = [c.kwargs["params"][1][1] for c in session.get.call_args_list]
        self.assertEqual(refs, [chart_sha, NEWER])

    def test_multi_source_all_unknown_is_waiting(self):
        self.api.get_namespaced_custom_object.return_value = app(revision=None, revisions=["c" * 40, "d" * 40])
        session = mock.Mock()
        session.get.return_value = mock.Mock(status_code=404)
        g.gitlab_session.return_value = session
        self.assertEqual(g.app_status("tenant-x", SHA)["state"], "WAITING")


class ClusterInfoTest(unittest.TestCase):
    def test_env_values_skip_describe_cluster(self):
        with mock.patch.multiple(g, EKS_ENDPOINT="https://eks.example", EKS_CA_DATA="Q0E="), \
                mock.patch.object(g, "eks") as eks:
            self.assertEqual(g.cluster_endpoint_and_ca(), ("https://eks.example", "Q0E="))
            eks.describe_cluster.assert_not_called()

    def test_describe_cluster_when_env_missing(self):
        with mock.patch.multiple(g, EKS_ENDPOINT=None, EKS_CA_DATA=None), \
                mock.patch.object(g, "eks") as eks:
            eks.describe_cluster.return_value = {
                "cluster": {"endpoint": "https://d.example", "certificateAuthority": {"data": "Q0E="}}}
            self.assertEqual(g.cluster_endpoint_and_ca(), ("https://d.example", "Q0E="))
            eks.describe_cluster.assert_called_once_with(name="tetra-dev")


class MergeBaseTest(unittest.TestCase):
    def session(self, status, body=None):
        s = mock.Mock()
        s.get.return_value = mock.Mock(status_code=status, json=mock.Mock(return_value=body))
        return s

    def test_ancestor(self):
        self.assertTrue(g.is_ancestor(self.session(200, {"id": SHA}), SHA, NEWER))

    def test_not_ancestor(self):
        self.assertFalse(g.is_ancestor(self.session(200, {"id": "c" * 40}), SHA, NEWER))

    def test_unknown_revision(self):
        self.assertFalse(g.is_ancestor(self.session(404), SHA, NEWER))


class CommitTest(unittest.TestCase):
    def setUp(self):
        self.s = mock.Mock()
        p = mock.patch.object(g, "gitlab_session", return_value=self.s)
        p.start()
        self.addCleanup(p.stop)

    def test_same_content_returns_last_commit_without_commit(self):
        import base64
        self.s.get.return_value = mock.Mock(status_code=200, json=mock.Mock(return_value={
            "content": base64.b64encode(b"tenantId: k7f2m9qx4b1t\n").decode(), "last_commit_id": SHA}))
        self.assertEqual(g.commit("tenants/dev/k7f2m9qx4b1t.yaml", "tenantId: k7f2m9qx4b1t\n", "m"), {"commitSha": SHA})
        self.s.post.assert_not_called()

    def test_missing_file_creates(self):
        self.s.get.return_value = mock.Mock(status_code=404)
        self.s.post.return_value = mock.Mock(status_code=201, json=mock.Mock(return_value={"id": NEWER}))
        self.assertEqual(g.commit("tenants/dev/x.yaml", "c", "m"), {"commitSha": NEWER})
        self.assertEqual(self.s.post.call_args.kwargs["json"]["actions"][0]["action"], "create")

    def test_fields_to_yaml(self):
        self.assertEqual(g.to_yaml({"tenantId": "k7f2m9qx4b1t"}), "tenantId: k7f2m9qx4b1t\n")


class DeleteTest(unittest.TestCase):
    def setUp(self):
        self.s = mock.Mock()
        p = mock.patch.object(g, "gitlab_session", return_value=self.s)
        p.start()
        self.addCleanup(p.stop)

    def test_existing_file_is_deleted(self):
        self.s.get.return_value = file_resp("tenantId: x\n")
        self.s.post.return_value = mock.Mock(status_code=201, json=mock.Mock(return_value={"id": NEWER}))
        result = g.handler({"action": "delete", "filePath": "tenants/dev/x.yaml", "commitMessage": "m"}, None)
        self.assertEqual(result, {"deleted": True, "commitSha": NEWER})
        body = self.s.post.call_args.kwargs["json"]
        self.assertEqual(body["actions"], [{"action": "delete", "file_path": "tenants/dev/x.yaml"}])
        self.assertEqual(body["commit_message"], "m")

    def test_missing_file_succeeds_without_commit(self):
        self.s.get.return_value = mock.Mock(status_code=404)
        self.assertEqual(g.delete("tenants/dev/x.yaml", "m"), {"deleted": False, "commitSha": None})
        self.s.post.assert_not_called()

    def test_forbidden_is_not_swallowed(self):
        resp = mock.Mock(status_code=403)
        resp.raise_for_status.side_effect = RuntimeError("403 Forbidden")
        self.s.get.return_value = resp
        with self.assertRaises(RuntimeError):
            g.delete("tenants/dev/x.yaml", "m")
        self.s.post.assert_not_called()


def file_resp(content, last_commit=SHA):
    import base64
    return mock.Mock(status_code=200, json=mock.Mock(return_value={
        "content": base64.b64encode(content.encode()).decode(), "last_commit_id": last_commit}))


class GitLabRetryTest(unittest.TestCase):
    def setUp(self):
        self.s = mock.Mock()
        for target, kwargs in (("gitlab_session", {"return_value": self.s}), ("time", {})):
            p = mock.patch.object(g, target, **kwargs)
            self.mocks = getattr(self, "mocks", {})
            self.mocks[target] = p.start()
            self.addCleanup(p.stop)
        self.sleep = self.mocks["time"].sleep

    def test_post_5xx_retries_from_lookup_without_duplicate_commit(self):
        # 첫 POST는 서버에서 반영됐지만 502로 응답 → 다시 조회하면 내용이 같아 커밋 없이 끝난다
        self.s.get.side_effect = [mock.Mock(status_code=404), file_resp("c", NEWER)]
        self.s.post.return_value = mock.Mock(status_code=502)
        self.assertEqual(g.commit("tenants/dev/x.yaml", "c", "m"), {"commitSha": NEWER})
        self.assertEqual(self.s.post.call_count, 1)
        self.sleep.assert_called_once_with(1)

    def test_409_then_success(self):
        self.s.get.return_value = mock.Mock(status_code=404)
        self.s.post.side_effect = [
            mock.Mock(status_code=409),
            mock.Mock(status_code=201, json=mock.Mock(return_value={"id": NEWER})),
        ]
        self.assertEqual(g.commit("tenants/dev/x.yaml", "c", "m"), {"commitSha": NEWER})
        self.assertEqual(self.sleep.call_count, 1)

    def test_gives_up_after_two_retries(self):
        self.s.get.return_value = mock.Mock(status_code=503)
        with self.assertRaises(g.GitLabTransientError):
            g.commit("tenants/dev/x.yaml", "c", "m")
        self.assertEqual(self.s.get.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)

    def test_connection_error_is_retried(self):
        import requests
        self.s.get.side_effect = [requests.ConnectionError("down"), file_resp("c")]
        self.assertEqual(g.commit("tenants/dev/x.yaml", "c", "m"), {"commitSha": SHA})
        self.sleep.assert_called_once_with(1)

    def test_4xx_is_not_retried(self):
        resp = mock.Mock(status_code=403)
        resp.raise_for_status.side_effect = RuntimeError("403 Forbidden")
        self.s.get.return_value = resp
        with self.assertRaises(RuntimeError):
            g.commit("tenants/dev/x.yaml", "c", "m")
        self.assertEqual(self.s.get.call_count, 1)
        self.sleep.assert_not_called()

    def test_delete_retry_after_5xx_finds_file_gone(self):
        # 첫 삭제 POST는 서버에 반영됐지만 502 → 다시 조회하면 없어서 커밋 없이 끝난다
        self.s.get.side_effect = [file_resp("c"), mock.Mock(status_code=404)]
        self.s.post.return_value = mock.Mock(status_code=502)
        self.assertEqual(g.delete("tenants/dev/x.yaml", "m"), {"deleted": False, "commitSha": None})
        self.assertEqual(self.s.post.call_count, 1)
        self.sleep.assert_called_once_with(1)

    def test_merge_base_5xx_then_ancestor(self):
        self.s.get.side_effect = [
            mock.Mock(status_code=500),
            mock.Mock(status_code=200, json=mock.Mock(return_value={"id": SHA})),
        ]
        self.assertTrue(g.is_ancestor(self.s, SHA, NEWER))
        self.sleep.assert_called_once_with(1)


if __name__ == "__main__":
    unittest.main()
