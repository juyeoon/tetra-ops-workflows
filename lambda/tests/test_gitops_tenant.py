"""gitops_tenant 반영 판정(appStatus present = 앱 valuesObject) 단위 테스트. GitLab·EKS·AWS는 부르지 않는다(boto3·kubernetes는 가짜 모듈)."""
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


TENANT_VALUES = {"tenantId": "wf5test00001"}


def app(sync="Synced", health="Healthy", values=TENANT_VALUES, revision="0.1.0"):
    """실제 tenant 앱 모양(10-21 kubectl 확인): 단일 소스, revision은 차트 버전, 값은 comparedTo valuesObject."""
    s = {"status": sync, "revision": revision}
    if values is not None:
        s["comparedTo"] = {"source": {"chart": "tetra/charts/tenant", "targetRevision": "0.1.0",
                                      "helm": {"releaseName": "tenant-wf5test00001", "valuesObject": values}}}
    return {"status": {"sync": s, "health": {"status": health}}}


class JudgeAppTest(unittest.TestCase):
    def judge(self, a, expect=TENANT_VALUES, accept=("Healthy",)):
        return g.judge_app(a, expect, list(accept))

    def test_ready_when_values_match(self):
        state, detail = self.judge(app())
        self.assertEqual(state, "READY")
        self.assertEqual(detail, 'sync=Synced, health=Healthy, values={"tenantId":"wf5test00001"}')

    def test_revision_is_not_compared(self):
        # revision은 차트 버전이라 커밋 SHA와 같을 일이 없다. 값이 맞으면 READY
        self.assertEqual(self.judge(app(revision="0.2.0"))[0], "READY")

    def test_waiting_when_value_differs(self):
        state, detail = self.judge(app(values={"tenantId": "other0000001"}))
        self.assertEqual(state, "WAITING")
        self.assertIn("mismatch=tenantId", detail)

    def test_waiting_when_key_missing(self):
        state, detail = self.judge(app(values={}))
        self.assertEqual(state, "WAITING")
        self.assertIn('"tenantId":"(missing)"', detail)

    def test_waiting_when_compared_to_missing(self):
        state, detail = self.judge(app(values=None))
        self.assertEqual(state, "WAITING")
        self.assertIn("no comparedTo valuesObject", detail)

    def test_extra_values_are_ignored(self):
        self.assertEqual(self.judge(app(values={"tenantId": "wf5test00001", "other": 1}))[0], "READY")

    def test_type_differences_are_normalized(self):
        values = {"eventId": "1043", "scaledUp": "true", "stockLoad": False, "big": "1e+06", "plan": "L"}
        expect = {"eventId": 1043, "scaledUp": True, "stockLoad": "false", "big": 1000000, "plan": "L"}
        self.assertEqual(self.judge(app(values=values), expect=expect)[0], "READY")

    def test_bool_and_string_are_still_compared(self):
        self.assertEqual(self.judge(app(values={"scaledUp": "false"}), expect={"scaledUp": True})[0], "WAITING")
        self.assertEqual(self.judge(app(values={"eventId": "1044"}), expect={"eventId": 1043})[0], "WAITING")
        self.assertEqual(self.judge(app(values={"plan": "l"}), expect={"plan": "L"})[0], "WAITING")

    def test_suspended_only_when_accepted(self):
        self.assertEqual(self.judge(app(health="Suspended"))[0], "WAITING")
        self.assertEqual(self.judge(app(health="Suspended"), accept=("Suspended",))[0], "READY")

    def test_healthy_not_accepted_when_only_suspended(self):
        self.assertEqual(self.judge(app(), accept=("Suspended",))[0], "WAITING")

    def test_wf12_accepts_suspended_and_healthy(self):
        # WF1-2 acceptHealth: scaledUp false라 Suspended, 차트가 바뀌어 Healthy가 돼도 완료
        for health in ("Suspended", "Healthy"):
            self.assertEqual(self.judge(app(health=health), accept=("Suspended", "Healthy"))[0], "READY", health)
        self.assertEqual(self.judge(app(health="Progressing"), accept=("Suspended", "Healthy"))[0], "WAITING")

    def test_degraded(self):
        self.assertEqual(self.judge(app(sync="OutOfSync", health="Degraded"))[0], "DEGRADED")

    def test_degraded_even_if_synced_with_values(self):
        self.assertEqual(self.judge(app(health="Degraded"))[0], "DEGRADED")

    def test_waiting_when_progressing(self):
        self.assertEqual(self.judge(app(health="Progressing"))[0], "WAITING")

    def test_waiting_when_out_of_sync(self):
        self.assertEqual(self.judge(app(sync="OutOfSync"))[0], "WAITING")

    def test_waiting_when_status_empty(self):
        self.assertEqual(self.judge({})[0], "WAITING")

    def test_no_expect_values_checks_sync_and_health_only(self):
        self.assertEqual(self.judge(app(values=None), expect={})[0], "READY")


class NormalizeTest(unittest.TestCase):
    def test_values(self):
        cases = [(1, "1"), ("1", "1"), (1.0, "1"), ("1043.0", "1043"), ("1e+06", "1000000"), (True, "true"),
                 ("True", "true"), (" false ", "false"), (1.5, "1.5"), ("L", "L"), ("k7f2m9qx4b1t", "k7f2m9qx4b1t")]
        for value, want in cases:
            self.assertEqual(g.normalize(value), want, value)


class AppStatusTest(unittest.TestCase):
    def setUp(self):
        self.api = mock.Mock()
        p = mock.patch.object(g, "custom_objects_api", return_value=self.api)
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch.object(g, "gitlab_session")
        self.gitlab = p2.start()
        self.addCleanup(p2.stop)

    def status(self, **kw):
        return g.app_status("tenant-wf5test00001", kw.get("expect", TENANT_VALUES), kw.get("accept", ["Healthy"]))

    def test_app_not_found_is_waiting_without_patch(self):
        self.api.get_namespaced_custom_object.side_effect = FakeApiException(404)
        self.assertEqual(self.status()["state"], "WAITING")
        self.api.patch_namespaced_custom_object.assert_not_called()

    def test_other_api_error_raises(self):
        self.api.get_namespaced_custom_object.side_effect = FakeApiException(403)
        with self.assertRaises(FakeApiException):
            self.status()

    def test_waiting_patches_refresh(self):
        self.api.get_namespaced_custom_object.return_value = app(health="Progressing")
        self.assertEqual(self.status()["state"], "WAITING")
        body = self.api.patch_namespaced_custom_object.call_args.args[-1]
        self.assertEqual(body, {"metadata": {"annotations": {"argocd.argoproj.io/refresh": "normal"}}})

    def test_ready_does_not_patch_or_call_gitlab(self):
        self.api.get_namespaced_custom_object.return_value = app()
        self.assertEqual(self.status()["state"], "READY")
        self.api.patch_namespaced_custom_object.assert_not_called()
        self.gitlab.assert_not_called()

    def test_patch_uses_merge_patch_content_type(self):
        self.api.get_namespaced_custom_object.return_value = app(health="Progressing")
        self.status()
        kwargs = self.api.patch_namespaced_custom_object.call_args.kwargs
        self.assertEqual(kwargs["_content_type"], "application/merge-patch+json")

    def test_bad_inputs(self):
        for kw in ({"expect": ["tenantId"]}, {"accept": []}, {"accept": "Healthy"}, {"accept": [1]}):
            with self.assertRaises(ValueError):
                self.status(**kw)
        self.api.get_namespaced_custom_object.assert_not_called()

    def test_handler_defaults(self):
        self.api.get_namespaced_custom_object.return_value = app(health="Suspended")
        out = g.handler({"action": "appStatus", "appName": "tenant-wf5test00001", "expectValues": TENANT_VALUES}, None)
        self.assertEqual(out["state"], "WAITING")  # 기본 acceptHealth는 Healthy만
        out = g.handler({"action": "appStatus", "appName": "tenant-wf5test00001", "expectValues": TENANT_VALUES,
                         "acceptHealth": ["Suspended"]}, None)
        self.assertEqual(out["state"], "READY")


ECR = "261806339876.dkr.ecr.ap-northeast-2.amazonaws.com"
EVENT3_VALUES = {"aggregate": False, "aggregateRun": 1, "eventId": "3", "image": {"tag": "4d242556"}, "scaledUp": False,
                 "slug": "opo280u2", "stockLoad": False, "stockLoadRun": 1, "tenantId": "89ju8m4v5187", "trafficPlan": "S"}
# WF1-2 CheckEventAppStatus가 넘기는 값(CommitEventValues − frozen). eventId는 숫자로 간다
EVENT3_EXPECT = {"eventId": 3, "tenantId": "89ju8m4v5187", "slug": "opo280u2", "trafficPlan": "S",
                 "scaledUp": False, "stockLoad": False, "aggregate": False}
WF12_ACCEPT = ["Suspended", "Healthy"]


def event3_app(values=EVENT3_VALUES, health="Suspended", sources=None):
    """2-14 첫 실행의 event-3 앱(다중 소스: ECR 차트 + infra-k8s ref). comparedTo.source는 빈 repoURL뿐이다."""
    if sources is None:
        sources = [
            {"chart": "tetra/charts/event", "repoURL": ECR, "targetRevision": "0.1.0",
             "helm": {"releaseName": "event-3", "valueFiles": ["$infra/envs/dev/plans.yaml"], "valuesObject": values}},
            {"ref": "infra", "repoURL": "http://gitlab.tetra/tetra/infra/infra-k8s.git", "targetRevision": "main"},
        ]
    return {"status": {
        "sync": {"status": "Synced", "revisions": ["0.1.0", "c" * 40],
                 "comparedTo": {"source": {"repoURL": ""}, "sources": sources}},
        "health": {"status": health},
    }}


class MultiSourceTest(unittest.TestCase):
    def judge(self, a, expect=EVENT3_EXPECT, accept=WF12_ACCEPT):
        return g.judge_app(a, expect, accept)

    def test_event3_is_ready(self):
        state, detail = self.judge(event3_app())
        self.assertEqual(state, "READY", detail)
        self.assertIn('"eventId":"3"', detail)
        self.assertIn("health=Suspended", detail)

    def test_event_id_number_or_string(self):
        for event_id in (3, "3", 3.0):
            self.assertEqual(self.judge(event3_app(), expect={**EVENT3_EXPECT, "eventId": event_id})[0], "READY", event_id)
        self.assertEqual(self.judge(event3_app(values={**EVENT3_VALUES, "eventId": 3}))[0], "READY")

    def test_different_value_is_waiting(self):
        state, detail = self.judge(event3_app(values={**EVENT3_VALUES, "scaledUp": True}))
        self.assertEqual(state, "WAITING")
        self.assertIn("mismatch=scaledUp", detail)
        self.assertEqual(self.judge(event3_app(values={**EVENT3_VALUES, "eventId": "4"}))[0], "WAITING")

    def test_missing_key_is_waiting(self):
        values = {k: v for k, v in EVENT3_VALUES.items() if k != "trafficPlan"}
        state, detail = self.judge(event3_app(values=values))
        self.assertEqual(state, "WAITING")
        self.assertIn('"trafficPlan":"(missing)"', detail)

    def test_nested_value(self):
        self.assertEqual(self.judge(event3_app(), expect={"image": {"tag": "4d242556"}})[0], "READY")
        self.assertEqual(self.judge(event3_app(), expect={"image": {"tag": "other"}})[0], "WAITING")

    def test_uses_first_source_with_chart_without_merging(self):
        sources = [
            {"repoURL": "x", "helm": {"valuesObject": {"eventId": "999"}}},  # chart 없는 소스는 건너뛴다
            {"chart": "tetra/charts/event", "repoURL": ECR, "helm": {"valuesObject": EVENT3_VALUES}},
            {"chart": "other", "repoURL": ECR, "helm": {"valuesObject": {"scaledUp": True}}},  # 합치지 않는다
        ]
        self.assertEqual(self.judge(event3_app(sources=sources))[0], "READY")

    def test_source_without_chart_used_when_only_one(self):
        sources = [{"repoURL": "x", "helm": {"valuesObject": EVENT3_VALUES}}, {"ref": "infra", "repoURL": "y"}]
        self.assertEqual(self.judge(event3_app(sources=sources))[0], "READY")

    def test_no_values_anywhere_is_waiting(self):
        state, detail = self.judge(event3_app(sources=[{"ref": "infra", "repoURL": "y"}]))
        self.assertEqual(state, "WAITING")
        self.assertIn("no comparedTo valuesObject", detail)

    def test_single_source_still_preferred(self):
        # 단일 소스(tenant 앱) 회귀: source에 값이 있으면 sources는 보지 않는다
        a = app()
        a["status"]["sync"]["comparedTo"]["sources"] = [{"chart": "c", "helm": {"valuesObject": {"tenantId": "other0000001"}}}]
        self.assertEqual(g.judge_app(a, TENANT_VALUES, ["Healthy"])[0], "READY")

    def test_handler_with_event3(self):
        api = mock.Mock()
        api.get_namespaced_custom_object.return_value = event3_app()
        with mock.patch.object(g, "custom_objects_api", return_value=api):
            out = g.handler({"action": "appStatus", "appName": "event-3", "expectValues": EVENT3_EXPECT,
                             "acceptHealth": WF12_ACCEPT}, None)
        self.assertEqual(out["state"], "READY")
        api.patch_namespaced_custom_object.assert_not_called()


class AutoSyncTest(unittest.TestCase):
    """WF2-2 동결 확인: frozen: true면 ApplicationSet이 앱 spec.syncPolicy.automated를 뺀다(values에는 안 보임)."""

    def frozen_app(self, automated):
        a = event3_app(values={**EVENT3_VALUES, "scaledUp": True, "stockLoad": True}, health="Healthy")
        a["spec"] = {"syncPolicy": {"automated": {"prune": True, "selfHeal": True}} if automated else {"syncOptions": []}}
        return a

    def judge(self, a, expect_auto_sync):
        return g.judge_app(a, {"scaledUp": True, "stockLoad": True}, ["Healthy"], expect_auto_sync)

    def test_frozen_when_automated_removed(self):
        state, detail = self.judge(self.frozen_app(False), False)
        self.assertEqual(state, "READY")
        self.assertIn("autoSync=off", detail)

    def test_waiting_while_automated_still_on(self):
        state, detail = self.judge(self.frozen_app(True), False)
        self.assertEqual(state, "WAITING")
        self.assertIn("autoSync=on", detail)

    def test_expect_on(self):
        self.assertEqual(self.judge(self.frozen_app(True), True)[0], "READY")
        self.assertEqual(self.judge(self.frozen_app(False), True)[0], "WAITING")

    def test_not_checked_by_default(self):
        state, detail = self.judge(self.frozen_app(True), None)
        self.assertEqual(state, "READY")
        self.assertNotIn("autoSync", detail)

    def test_missing_spec_counts_as_off(self):
        self.assertEqual(self.judge(event3_app(values={**EVENT3_VALUES, "scaledUp": True, "stockLoad": True},
                                               health="Healthy"), False)[0], "READY")

    def test_values_still_required(self):
        a = self.frozen_app(False)
        a["status"]["sync"]["comparedTo"]["sources"][0]["helm"]["valuesObject"]["scaledUp"] = False
        self.assertEqual(self.judge(a, False)[0], "WAITING")

    def test_handler_passes_option_and_rejects_non_bool(self):
        api = mock.Mock()
        api.get_namespaced_custom_object.return_value = self.frozen_app(False)
        with mock.patch.object(g, "custom_objects_api", return_value=api):
            out = g.handler({"action": "appStatus", "appName": "event-3", "expectValues": {"scaledUp": True},
                             "expectAutoSync": False}, None)
            self.assertEqual(out["state"], "READY")
            with self.assertRaises(ValueError):
                g.handler({"action": "appStatus", "appName": "event-3", "expectAutoSync": "false"}, None)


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


if __name__ == "__main__":
    unittest.main()
