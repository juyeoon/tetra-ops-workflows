"""tetra-{env}-wf-copy-template: 템플릿 버킷의 앱 빌드를 테넌트 콘텐츠 버킷 live 폴더로 복사한다.

WF1-2(승인 후 이벤트 등록)의 PrepareEventAssets [0] 브랜치가 부른다. 원본 아래 객체를 상대 경로 그대로
대상 아래로 copy_object 한다(MetadataDirective=COPY라 CI가 붙인 Content-Type·Cache-Control이 유지된다).
대상에 이미 있는 객체는 덮어쓰고, 원본에 없는 대상 객체는 지우지 않는다. 그래서 다시 실행해도 같다.
VPC 밖.
"""
import boto3

s3 = boto3.client("s3")


class TemplateEmpty(Exception):
    """원본 prefix 아래 객체가 없다. 템플릿 경로가 틀린 것이라 다시 시도해도 소용없다."""


def handler(event, context):
    action = event["action"]
    if action == "copy":
        return copy(event["sourceBucket"], event["sourcePrefix"], event["destBucket"], event["destPrefix"])
    raise ValueError(f"unknown action: {action}")


def check_prefix(name, prefix):
    # "/"로 끝나야 폴더 단위가 된다. 빈 값·"/"로 시작하는 값은 버킷 전체나 엉뚱한 경로를 가리킨다
    if not isinstance(prefix, str) or not prefix.endswith("/") or prefix.startswith("/") or prefix == "/":
        raise ValueError(f"{name} must be a folder path ending with '/': {prefix!r}")


def copy(source_bucket, source_prefix, dest_bucket, dest_prefix):
    check_prefix("sourcePrefix", source_prefix)
    check_prefix("destPrefix", dest_prefix)

    copied = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=source_bucket, Prefix=source_prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            # 콘솔이 만드는 폴더 표시 객체(크기 0, "/"로 끝남)는 복사하지 않는다
            if key.endswith("/"):
                continue
            s3.copy_object(
                Bucket=dest_bucket,
                Key=dest_prefix + key[len(source_prefix):],
                CopySource={"Bucket": source_bucket, "Key": key},
                MetadataDirective="COPY",
            )
            copied += 1

    if copied == 0:
        raise TemplateEmpty(f"no objects under s3://{source_bucket}/{source_prefix}")
    return {"copiedCount": copied}
