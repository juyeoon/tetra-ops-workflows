import os
import time

import boto3

# CloudFront 뷰어 인증서는 us-east-1에만 둘 수 있다
acm = boto3.client("acm", region_name="us-east-1")
route53 = boto3.client("route53")

# tetraops.cloud 호스팅 영역 ID
HOSTED_ZONE_ID = os.environ["HOSTED_ZONE_ID"]


def handler(event, context):
    if event["action"] == "request":
        return request(event["tenantId"], event["domainName"])
    if event["action"] == "status":
        return status(event["certificateArn"])
    raise ValueError(f"unknown action: {event['action']}")


def request(tenant_id, domain_name):
    """인증서를 요청하고 DNS 검증 CNAME을 Route 53에 등록한다. 재실행해도 결과가 같다."""
    # 멱등 토큰은 1시간만 유효하므로, 같은 도메인의 쓸 수 있는 인증서가 있으면 먼저 재사용한다
    arn = find_existing_certificate(domain_name) or acm.request_certificate(
        DomainName=domain_name,
        ValidationMethod="DNS",
        # 1시간 안의 재시도는 같은 인증서를 돌려받는다 (토큰은 영숫자 32자 이하, tenant_id는 12자)
        IdempotencyToken=tenant_id,
        Tags=[{"Key": "tenant_id", "Value": tenant_id}],
    )["CertificateArn"]

    record = wait_validation_record(arn)
    route53.change_resource_record_sets(
        HostedZoneId=HOSTED_ZONE_ID,
        ChangeBatch={
            "Comment": f"ACM DNS validation for {domain_name}",
            "Changes": [{
                "Action": "UPSERT",
                "ResourceRecordSet": {
                    "Name": record["Name"],
                    "Type": record["Type"],
                    "TTL": 300,
                    "ResourceRecords": [{"Value": record["Value"]}],
                },
            }],
        },
    )
    return {"certificateArn": arn}


def find_existing_certificate(domain_name):
    # 검증 실패·만료 등 못 쓰는 인증서는 제외한다
    paginator = acm.get_paginator("list_certificates")
    for page in paginator.paginate(CertificateStatuses=["PENDING_VALIDATION", "ISSUED"]):
        for cert in page["CertificateSummaryList"]:
            if cert["DomainName"] == domain_name:
                return cert["CertificateArn"]
    return None


def wait_validation_record(arn):
    # 요청 직후 몇 초는 DomainValidationOptions가 아예 없거나(11-03 KeyError) ResourceRecord가 비어 있고,
    # 인증서를 아직 못 찾을 수도 있다(ACM 문서: 두 필드 모두 Required No, 요청 직후 몇 초 지연).
    # 셋 다 "아직"으로 보고 기다린다. 인증서 도메인이 하나라 DVO도 하나다
    for attempt in range(1, 31):
        try:
            cert = acm.describe_certificate(CertificateArn=arn)["Certificate"]
        except acm.exceptions.ResourceNotFoundException:
            cert = {}
        record = (cert.get("DomainValidationOptions") or [{}])[0].get("ResourceRecord")
        if record:
            print(f"validation record ready after {attempt} describe(s)")
            return record
        time.sleep(2)
    raise TimeoutError(f"validation record not ready: {arn}")


def status(arn):
    cert = acm.describe_certificate(CertificateArn=arn)["Certificate"]
    return {"certificateArn": arn, "status": cert["Status"]}
