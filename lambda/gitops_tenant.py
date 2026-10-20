"""tetra-{env}-wf-gitops: ops-values 커밋·삭제·부분 수정, ArgoCD ApplicationSet refresh, Application 반영 상태 조회.

워크플로우는 쿠버네티스 리소스를 직접 만들지 않고 ops-values 파일만 고친 뒤 ArgoCD가 반영했는지 본다.
테넌트 전용이 아니다. 파일 경로·내용·앱 이름은 호출하는 상태 머신(WF5, WF1-2, WF2-2·WF4)이 채워 넘긴다.
WF2-2·WF4는 파일 전체를 쓰는 commit 대신 read·patch로 필요한 필드만 바꾼다(단계가 엇갈려도 서로의 값을 지우지 않게).
VPC 안에서 돈다(EKS API는 private 엔드포인트만 연다).

TODO(미정): 패키징 방식(zip에 의존성 포함 / Lambda Layer / 컨테이너 이미지). requirements.txt 참고
"""
import base64
import json
import os
import tempfile
import time
from urllib.parse import quote

import boto3
import requests
import yaml
from botocore.signers import RequestSigner
from kubernetes import client as k8s
from kubernetes.client.rest import ApiException

GITLAB_URL = os.environ["GITLAB_URL"].rstrip("/")
# 경로(tetra/ops/ops-values)든 숫자 ID든 URL 인코딩하면 그대로 쓸 수 있다
GITLAB_PROJECT = quote(os.environ["GITLAB_PROJECT"], safe="")
GITLAB_BRANCH = os.environ["GITLAB_BRANCH"]
GITLAB_TOKEN_SECRET_ARN = os.environ["GITLAB_TOKEN_SECRET_ARN"]
EKS_CLUSTER_NAME = os.environ["EKS_CLUSTER_NAME"]
# 둘 다 있으면 DescribeCluster를 건너뛴다(VPC에서 EKS API 경로가 필요 없어진다)
EKS_ENDPOINT = os.environ.get("EKS_ENDPOINT")
EKS_CA_DATA = os.environ.get("EKS_CA_DATA")

ARGOCD_NAMESPACE = "argocd"
ARGO_GROUP = "argoproj.io"
ARGO_VERSION = "v1alpha1"
GITLAB_TIMEOUT = 10
# 일시 오류(5xx·409·429, 연결 오류·타임아웃)만 함수 안에서 짧게 다시 시도한다. 긴 대기는 상태 머신 루프로
GITLAB_RETRIES = 2
GITLAB_RETRY_SECONDS = 1

secretsmanager = boto3.client("secretsmanager")
eks = boto3.client("eks")


def handler(event, context):
    action = event["action"]
    if action == "commit":
        content = event["content"] if "content" in event else to_yaml(event["fields"])
        return commit(event["filePath"], content, event["commitMessage"])
    if action == "delete":
        return delete(event["filePath"], event["commitMessage"])
    if action == "read":
        return read(event["filePath"])
    if action == "patch":
        return patch(event["filePath"], event["set"], event["commitMessage"])
    if action == "refreshAppSet":
        return refresh_app_set(event["appSetName"])
    if action == "appStatus":
        expect = event.get("expect", "present")
        if expect == "present":
            return app_status(event["appName"], event["commitSha"])
        if expect == "absent":
            return app_absence(event["appName"])
        raise ValueError(f"unknown expect: {expect}")
    raise ValueError(f"unknown action: {action}")


def to_yaml(fields):
    # 키 순서는 입력 그대로. 숫자만 있는 문자열은 따옴표가 붙어 문자열로 남는다
    return yaml.safe_dump(fields, default_flow_style=False, sort_keys=False, allow_unicode=True)


# ---------- GitLab ----------

def gitlab_session():
    secret = secretsmanager.get_secret_value(SecretId=GITLAB_TOKEN_SECRET_ARN)["SecretString"]
    # TODO(미정): secret 형식(평문 토큰 / {"token": ...}). 지금은 둘 다 받는다
    token = secret
    if secret.lstrip().startswith("{"):
        token = json.loads(secret)["token"]
    session = requests.Session()
    session.headers["PRIVATE-TOKEN"] = token
    return session


def project_url(path):
    return f"{GITLAB_URL}/api/v4/projects/{GITLAB_PROJECT}{path}"


class GitLabTransientError(Exception):
    pass


def raise_if_transient(resp):
    # 409는 같은 브랜치에 동시에 커밋할 때 생긴다. 메시지에 응답 본문을 넣지 않는다
    if resp.status_code in (409, 429) or resp.status_code >= 500:
        raise GitLabTransientError(f"GitLab {resp.status_code}")


def with_gitlab_retry(fn):
    for attempt in range(GITLAB_RETRIES + 1):
        try:
            return fn()
        except (GitLabTransientError, requests.ConnectionError, requests.Timeout):
            if attempt == GITLAB_RETRIES:
                raise
            time.sleep(GITLAB_RETRY_SECONDS)


def commit(file_path, content, message):
    """파일이 없으면 create, 내용이 다르면 update, 같으면 커밋하지 않고 그 파일의 마지막 커밋 SHA를 돌려준다.

    재시도는 POST만이 아니라 조회부터 다시 한다. 앞 시도의 POST가 서버에서는 반영됐는데 5xx로 응답했다면,
    다시 조회했을 때 내용이 같아 커밋 없이 끝나므로 중복 커밋이 생기지 않는다.
    """
    session = gitlab_session()
    return with_gitlab_retry(lambda: commit_once(session, file_path, content, message))


def commit_once(session, file_path, content, message):
    current = get_file(session, file_path)
    if current is None:
        action = "create"
    elif base64.b64decode(current["content"]).decode("utf-8") == content:
        return {"commitSha": current["last_commit_id"]}
    else:
        action = "update"
    sha = post_commit(session, message, {"action": action, "file_path": file_path, "content": content})
    return {"commitSha": sha}


def delete(file_path, message):
    """파일을 지운다. 이미 없으면 커밋 없이 성공(deleted=False, commitSha=None).

    commit과 같이 재시도는 조회부터 다시 한다. 앞 시도의 삭제가 서버에 반영됐다면 다시 조회했을 때 파일이 없어
    커밋 없이 끝난다(이때 deleted는 False). WF4 이벤트 파일 삭제에도 쓴다.
    """
    session = gitlab_session()
    return with_gitlab_retry(lambda: delete_once(session, file_path, message))


def delete_once(session, file_path, message):
    if get_file(session, file_path) is None:
        return {"deleted": False, "commitSha": None}
    sha = post_commit(session, message, {"action": "delete", "file_path": file_path})
    return {"deleted": True, "commitSha": sha}


class EventFileNotFound(Exception):
    """patch할 파일이 없다. WF1-2가 만들지 않았거나 WF4가 이미 지웠다."""


def read(file_path):
    """파일을 YAML로 읽는다. 없으면 exists=False. ref는 커밋과 같은 GITLAB_BRANCH."""
    session = gitlab_session()
    current = with_gitlab_retry(lambda: get_file(session, file_path))
    if current is None:
        return {"exists": False, "fields": None}
    return {"exists": True, "fields": parse_fields(current, file_path)}


def patch(file_path, changes, message):
    """파일을 읽어 changes의 키만 바꾼다. 나머지 키·순서는 그대로, 새 키는 뒤에 붙는다.

    update에 읽을 때의 last_commit_id를 넣어, 그 사이 이 파일이 바뀌었으면 GitLab이 거부하게 한다.
    거부는 GitLab 일시 오류와 같은 재시도 루프로 처리해(매번 다시 읽음) 총 시도 횟수와 최악 시간이 commit과 같다.
    """
    if not isinstance(changes, dict) or not changes:
        raise ValueError("set must be a non-empty object")
    session = gitlab_session()
    return with_gitlab_retry(lambda: patch_once(session, file_path, changes, message))


def patch_once(session, file_path, changes, message):
    current = get_file(session, file_path)
    if current is None:
        raise EventFileNotFound(f"file not found: {file_path}")
    fields = parse_fields(current, file_path)
    merged = {**fields, **changes}
    # 텍스트가 아니라 읽은 값끼리 비교한다. 같은 함수로 직렬화해 비교하므로 True와 1처럼 타입이 다르면 다르다고 본다
    if to_yaml(merged) == to_yaml(fields):
        return {"commitSha": current["last_commit_id"], "changed": False, "fields": fields}
    file_action = {
        "action": "update",
        "file_path": file_path,
        "content": to_yaml(merged),
        "last_commit_id": current["last_commit_id"],
    }
    try:
        sha = post_commit(session, message, file_action)
    except requests.HTTPError as e:
        if is_stale_file_error(e.response):
            raise GitLabTransientError("GitLab file changed since read") from None
        raise
    return {"commitSha": sha, "changed": True, "fields": merged}


def is_stale_file_error(resp):
    # TODO(첫 실행 확인): last_commit_id 불일치 응답이 400 + "...has changed since you started editing it"인지
    if resp is None or resp.status_code != 400:
        return False
    try:
        text = str(resp.json().get("message", ""))
    except ValueError:
        text = resp.text or ""
    return "changed since" in text


def parse_fields(current, file_path):
    fields = yaml.safe_load(base64.b64decode(current["content"]).decode("utf-8"))
    if fields is None:
        return {}
    if not isinstance(fields, dict):
        raise ValueError(f"not a YAML mapping: {file_path}")
    return fields


def get_file(session, file_path):
    """브랜치의 파일 정보(content, last_commit_id 등). 없으면 None."""
    resp = session.get(
        project_url(f"/repository/files/{quote(file_path, safe='')}"),
        params={"ref": GITLAB_BRANCH},
        timeout=GITLAB_TIMEOUT,
    )
    if resp.status_code == 404:
        return None
    raise_if_transient(resp)
    resp.raise_for_status()
    return resp.json()


def post_commit(session, message, file_action):
    resp = session.post(
        project_url("/repository/commits"),
        json={"branch": GITLAB_BRANCH, "commit_message": message, "actions": [file_action]},
        timeout=GITLAB_TIMEOUT,
    )
    raise_if_transient(resp)
    resp.raise_for_status()
    return resp.json()["id"]


def is_ancestor(session, commit_sha, revision):
    """commit_sha가 revision의 조상(또는 같은 커밋)이면 True. revision을 GitLab이 모르면 False."""
    return with_gitlab_retry(lambda: is_ancestor_once(session, commit_sha, revision))


def is_ancestor_once(session, commit_sha, revision):
    resp = session.get(
        project_url("/repository/merge_base"),
        params=[("refs[]", commit_sha), ("refs[]", revision)],
        timeout=GITLAB_TIMEOUT,
    )
    if resp.status_code in (400, 404):
        return False
    raise_if_transient(resp)
    resp.raise_for_status()
    return resp.json()["id"] == commit_sha


# ---------- EKS / ArgoCD ----------

def custom_objects_api():
    """엔드포인트·CA(환경 변수 또는 eks:DescribeCluster) + STS presigned URL 토큰으로 클라이언트를 만든다.
    kubeconfig·CLI에 의존하지 않는다."""
    endpoint, ca_data = cluster_endpoint_and_ca()
    ca_file = os.path.join(tempfile.gettempdir(), f"{EKS_CLUSTER_NAME}-ca.crt")
    with open(ca_file, "wb") as f:
        f.write(base64.b64decode(ca_data))

    config = k8s.Configuration()
    config.host = endpoint
    config.ssl_ca_cert = ca_file
    config.api_key = {"authorization": eks_token()}
    config.api_key_prefix = {"authorization": "Bearer"}
    return k8s.CustomObjectsApi(k8s.ApiClient(config))


def cluster_endpoint_and_ca():
    if EKS_ENDPOINT and EKS_CA_DATA:
        return EKS_ENDPOINT, EKS_CA_DATA
    cluster = eks.describe_cluster(name=EKS_CLUSTER_NAME)["cluster"]
    return cluster["endpoint"], cluster["certificateAuthority"]["data"]


def eks_token():
    # 서명만 로컬에서 한다. STS를 실제로 부르는 것은 EKS API 서버라 Lambda에서 STS 경로는 필요 없다
    session = boto3.session.Session()
    region = session.region_name
    sts = session.client("sts", region_name=region)
    signer = RequestSigner(
        sts.meta.service_model.service_id, region, "sts", "v4", session.get_credentials(), sts.meta.events
    )
    url = signer.generate_presigned_url(
        {
            "method": "GET",
            "url": f"https://sts.{region}.amazonaws.com/?Action=GetCallerIdentity&Version=2011-06-15",
            "body": {},
            "headers": {"x-k8s-aws-id": EKS_CLUSTER_NAME},
            "context": {},
        },
        region_name=region,
        expires_in=60,
        operation_name="",
    )
    return "k8s-aws-v1." + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


def patch_annotation(api, plural, name, key, value):
    api.patch_namespaced_custom_object(
        ARGO_GROUP, ARGO_VERSION, ARGOCD_NAMESPACE, plural, name,
        {"metadata": {"annotations": {key: value}}},
        _content_type="application/merge-patch+json",
    )


def refresh_app_set(app_set_name):
    """webhook 대신 refresh 어노테이션으로 ApplicationSet이 generator를 바로 다시 보게 한다."""
    patch_annotation(
        custom_objects_api(), "applicationsets", app_set_name,
        "argocd.argoproj.io/application-set-refresh", "true",
    )
    return {}


def app_status(app_name, commit_sha):
    api = custom_objects_api()
    try:
        app = api.get_namespaced_custom_object(ARGO_GROUP, ARGO_VERSION, ARGOCD_NAMESPACE, "applications", app_name)
    except ApiException as e:
        if e.status == 404:
            return {"state": "WAITING", "detail": "app not found"}
        raise

    state, detail = judge_app(app, commit_sha, lambda revision: is_ancestor(gitlab_session(), commit_sha, revision))
    if state == "WAITING":
        patch_annotation(api, "applications", app_name, "argocd.argoproj.io/refresh", "normal")
    return {"state": state, "detail": detail}


def app_absence(app_name):
    """appStatus expect=absent: 앱이 없으면(404) READY, 있으면 WAITING(삭제 진행 중).

    파일 삭제 뒤 앱이 사라졌는지 볼 때 쓴다. 삭제 중인 앱과 엇갈리지 않게 refresh 어노테이션은 붙이지 않는다.
    """
    api = custom_objects_api()
    try:
        app = api.get_namespaced_custom_object(ARGO_GROUP, ARGO_VERSION, ARGOCD_NAMESPACE, "applications", app_name)
    except ApiException as e:
        if e.status == 404:
            return {"state": "READY", "detail": "app not found"}
        raise
    deleting = bool(app.get("metadata", {}).get("deletionTimestamp"))
    return {"state": "WAITING", "detail": "app deleting" if deleting else "app still exists"}


def judge_app(app, commit_sha, ancestor_check):
    """Application 상태로 READY / WAITING / DEGRADED를 정한다.

    READY = Synced + Healthy + 반영 커밋이 commit_sha를 포함(같거나, commit_sha가 그 조상).
    다른 테넌트·이벤트 커밋이 뒤따르면 revision이 앞서 나가므로 조상까지 본다.
    TODO(미정): 인프라 합의 문구는 "revision = 커밋 SHA". 조상 판정으로 넓히는 것 인프라 확인 필요
    """
    status = app.get("status", {})
    sync = status.get("sync", {})
    sync_status = sync.get("status", "Unknown")
    health = status.get("health", {}).get("status", "Unknown")
    # 단일 소스는 revision, 다중 소스는 revisions. 다중 소스는 하나라도 commit_sha를 포함하면 READY.
    # ops-values가 아닌 소스의 SHA는 GitLab이 몰라 ancestor_check가 False를 돌려 건너뛴다
    # TODO(미정): ApplicationSet tenants가 어느 쪽인지 첫 실행 때 확인
    revisions = [sync["revision"]] if sync.get("revision") else list(sync.get("revisions") or [])
    detail = f"sync={sync_status}, health={health}, revision={','.join(revisions) or '-'}"

    if health == "Degraded":
        return "DEGRADED", detail
    if sync_status != "Synced" or health != "Healthy" or not revisions:
        return "WAITING", detail
    if commit_sha in revisions:
        return "READY", detail
    if any(ancestor_check(r) for r in revisions):
        return "READY", detail + " (commitSha is ancestor)"
    return "WAITING", detail
