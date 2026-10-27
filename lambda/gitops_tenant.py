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
import re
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
# appStatus present에서 완료로 보는 health. WF1-2는 ["Suspended", "Healthy"]를 넘긴다.
# scaledUp: false 이벤트 앱은 infra-k8s argocd-cm의 ScaledObject health 설정(10-27)으로 Healthy다.
# 그 전에는 KEDA 일시정지로 Suspended였고, 받는 값은 그대로 둔다
DEFAULT_ACCEPT_HEALTH = ["Healthy"]
NUMBER_PATTERN = re.compile(r"[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?")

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
            return app_status(
                event["appName"], event.get("expectValues", {}), event.get("acceptHealth", DEFAULT_ACCEPT_HEALTH),
                event.get("expectAutoSync"),
            )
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


def app_status(app_name, expect_values, accept_health, expect_auto_sync=None):
    if expect_auto_sync is not None and not isinstance(expect_auto_sync, bool):
        raise ValueError("expectAutoSync must be a boolean")
    if not isinstance(expect_values, dict):
        raise ValueError("expectValues must be an object")
    if not isinstance(accept_health, list) or not accept_health or not all(isinstance(h, str) for h in accept_health):
        raise ValueError("acceptHealth must be a non-empty list of strings")
    api = custom_objects_api()
    try:
        app = api.get_namespaced_custom_object(ARGO_GROUP, ARGO_VERSION, ARGOCD_NAMESPACE, "applications", app_name)
    except ApiException as e:
        if e.status == 404:
            return {"state": "WAITING", "detail": "app not found"}
        raise

    state, detail = judge_app(app, expect_values, accept_health, expect_auto_sync)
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


def judge_app(app, expect_values, accept_health, expect_auto_sync=None):
    """Application 상태로 READY / WAITING / DEGRADED를 정한다.

    READY = sync Synced + health가 accept_health 중 하나 + comparedTo의 valuesObject(compared_values)가
    expect_values의 키·값을 모두 포함(normalize로 "1"과 1, "true"와 true를 같게 본다).
    ApplicationSet이 ops-values 파일을 읽어 앱의 valuesObject로 넣고 차트는 ECR에서 받으므로(10-21 확인),
    sync.revision은 차트 버전("0.1.0")이라 ops-values 커밋 SHA로는 판정할 수 없다. comparedTo는 ArgoCD가
    마지막으로 비교한 원하는 상태이고, Synced는 실제 리소스가 그것과 같다는 뜻이다.
    단일 소스(tenant 앱)·다중 소스(event 앱) 모두 compared_values가 비교할 valuesObject를 고른다.
    expect_auto_sync를 주면 spec.syncPolicy.automated가 있는지(True)/없는지(False)도 맞아야 READY다.
    frozen은 values가 아니라 ApplicationSet이 이 필드를 빼는 것으로 적용되므로(인수인계 JYP 3-3) 동결 확인(WF2-2)에 쓴다.
    """
    status = app.get("status", {})
    sync = status.get("sync", {})
    sync_status = sync.get("status", "Unknown")
    health = status.get("health", {}).get("status", "Unknown")
    values = compared_values(sync)
    detail = f"sync={sync_status}, health={health}, values={describe_values(values, expect_values)}"
    auto_sync = bool(((app.get("spec") or {}).get("syncPolicy") or {}).get("automated"))
    if expect_auto_sync is not None:
        detail += f", autoSync={'on' if auto_sync else 'off'}"

    # Degraded는 기다려도 바뀌지 않으므로 다른 조건보다 먼저 본다
    if health == "Degraded":
        return "DEGRADED", detail
    if sync_status != "Synced" or health not in accept_health:
        return "WAITING", detail
    if expect_values and values is None:
        return "WAITING", detail
    mismatched = [k for k in expect_values if k not in values or normalize(values[k]) != normalize(expect_values[k])]
    if mismatched:
        return "WAITING", detail + f", mismatch={','.join(mismatched)}"
    if expect_auto_sync is not None and auto_sync != expect_auto_sync:
        return "WAITING", detail
    return "READY", detail


def compared_values(sync):
    """비교할 valuesObject. 없으면 None.

    단일 소스(tenant 앱)는 comparedTo.source.helm.valuesObject. 다중 소스(event 앱: 차트 + infra-k8s ref)는
    comparedTo.source가 {"repoURL": ""}처럼 비어 있고 값은 comparedTo.sources[]에 있다(10-22 확인). 그때는
    helm.valuesObject가 있는 소스 중 chart가 있는 첫 소스를 쓴다(chart가 있는 것이 없으면 첫 소스). 여러 소스를 합치지 않는다.
    """
    compared_to = sync.get("comparedTo") or {}
    values = helm_values(compared_to.get("source"))
    if values is not None:
        return values
    sources = [s for s in compared_to.get("sources") or [] if helm_values(s) is not None]
    if not sources:
        return None
    return helm_values(next((s for s in sources if s.get("chart")), sources[0]))


def helm_values(source):
    values = ((source or {}).get("helm") or {}).get("valuesObject") if isinstance(source, dict) else None
    return values if isinstance(values, dict) else None


def describe_values(values, expect_values):
    # 기대한 키만 보여 준다(값 전체를 Fail Cause에 싣지 않게)
    if values is None:
        return "-" if not expect_values else "no comparedTo valuesObject"
    if not expect_values:
        return "{}"
    shown = {k: values[k] if k in values else "(missing)" for k in expect_values}
    return json.dumps(shown, separators=(",", ":"), ensure_ascii=False)


def normalize(value):
    """값 비교용 정규화. ApplicationSet이 파일 값을 문자열이나 실수로 바꿔 넣을 수 있어(eventId 1e+06 등) 타입을 맞춘다.
    bool·"true"/"false" → "true"/"false", 숫자·숫자 문자열 → 정수면 "1043"(실수 1043.0 포함), 그 밖 문자열은 그대로.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return number_text(value)
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in ("true", "false"):
            return text.lower()
        if NUMBER_PATTERN.fullmatch(text):
            return number_text(float(text)) if any(c in text for c in ".eE") else str(int(text))
        return value
    if isinstance(value, dict):
        return {k: normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    return value


def number_text(f):
    return str(int(f)) if f.is_integer() else repr(f)
