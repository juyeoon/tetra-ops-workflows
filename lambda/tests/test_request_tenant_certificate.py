"""request_tenant_certificate 검증 레코드 대기 단위 테스트. ACM·Route 53은 부르지 않는다(botocore Stubber, 실제 API 모델로 파라미터·응답 모양 검증)."""
import datetime
import os
import sys
import unittest
from unittest import mock

import botocore.session
from botocore.exceptions import ClientError
from botocore.stub import Stubber

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("HOSTED_ZONE_ID", "ZTEST")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import request_tenant_certificate as c  # noqa: E402

ARN = "arn:aws:acm:us-east-1:000000000000:certificate/00000000-0000-0000-0000-000000000000"
TENANT = "k7f2m9qx4b1t"
DOMAIN = f"*.{TENANT}.tetraops.cloud"
RECORD = {"Name": f"_abc.{TENANT}.tetraops.cloud.", "Type": "CNAME", "Value": "_def.acm-validations.aws."}

# 요청 직후 DescribeCertificate가 돌려줄 수 있는 모양 (11-03 tenant-loadtest1111은 ①에서 KeyError)
NO_DVO = {"CertificateArn": ARN, "DomainName": DOMAIN, "Status": "PENDING_VALIDATION"}  # ① 키 없음
# ② 빈 목록은 ACM 모델이 막는다(DomainValidationList min 1) → Stubber 대신 MagicMock으로 따로 본다
NO_RECORD = {**NO_DVO, "DomainValidationOptions": [{"DomainName": DOMAIN, "ValidationStatus": "PENDING_VALIDATION"}]}  # ③
WITH_RECORD = {**NO_DVO, "DomainValidationOptions": [
    {"DomainName": DOMAIN, "ValidationStatus": "PENDING_VALIDATION", "ResourceRecord": RECORD}]}  # ④


def client(name):
    # 다른 테스트가 boto3를 가짜 모듈로 바꿔 둘 수 있어 botocore로 직접 만든다
    return botocore.session.get_session().create_client(
        name, region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")


class CertificateTestCase(unittest.TestCase):
    def setUp(self):
        self.acm, self.route53 = client("acm"), client("route53")
        self.acm_stub, self.r53_stub = Stubber(self.acm), Stubber(self.route53)
        for stub in (self.acm_stub, self.r53_stub):
            stub.activate()
            self.addCleanup(stub.deactivate)
        for name, value in (("acm", self.acm), ("route53", self.route53)):
            patcher = mock.patch.object(c, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        sleep = mock.patch.object(c.time, "sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        # 준비 로그(print)는 모듈 안에서만 가로챈다
        printer = mock.patch.object(c, "print", create=True)
        self.print = printer.start()
        self.addCleanup(printer.stop)

    def tearDown(self):
        self.acm_stub.assert_no_pending_responses()
        self.r53_stub.assert_no_pending_responses()

    def expect_describe(self, *certs):
        for cert in certs:
            self.acm_stub.add_response("describe_certificate", {"Certificate": cert}, {"CertificateArn": ARN})

    def expect_describe_error(self, code):
        self.acm_stub.add_client_error("describe_certificate", service_error_code=code, service_message=code,
                                       http_status_code=400, expected_params={"CertificateArn": ARN})

    def expect_list(self, summaries):
        self.acm_stub.add_response("list_certificates", {"CertificateSummaryList": summaries},
                                   {"CertificateStatuses": ["PENDING_VALIDATION", "ISSUED"]})

    def expect_upsert(self):
        self.r53_stub.add_response(
            "change_resource_record_sets",
            {"ChangeInfo": {"Id": "/change/C1", "Status": "PENDING", "SubmittedAt": datetime.datetime(2026, 11, 3)}},
            {"HostedZoneId": c.HOSTED_ZONE_ID, "ChangeBatch": {
                "Comment": f"ACM DNS validation for {DOMAIN}",
                "Changes": [{"Action": "UPSERT", "ResourceRecordSet": {
                    "Name": RECORD["Name"], "Type": "CNAME", "TTL": 300,
                    "ResourceRecords": [{"Value": RECORD["Value"]}]}}]}})


class WaitValidationRecordTest(CertificateTestCase):
    def test_waits_through_missing_and_recordless_dvo(self):
        self.expect_describe(NO_DVO, NO_RECORD, WITH_RECORD)
        self.assertEqual(c.wait_validation_record(ARN), RECORD)
        self.assertEqual(self.sleep.call_args_list, [mock.call(2)] * 2)

    def test_empty_dvo_list_is_not_ready(self):
        fake = mock.MagicMock()
        fake.describe_certificate.side_effect = [{"Certificate": {"DomainValidationOptions": []}},
                                                 {"Certificate": WITH_RECORD}]
        with mock.patch.object(c, "acm", fake):
            self.assertEqual(c.wait_validation_record(ARN), RECORD)

    def test_resource_not_found_is_not_ready(self):
        # 요청 직후 인증서를 아직 못 찾는 경우(문서의 몇 초 지연. 관측된 적은 없음)
        self.expect_describe_error("ResourceNotFoundException")
        self.expect_describe(WITH_RECORD)
        self.assertEqual(c.wait_validation_record(ARN), RECORD)
        self.assertEqual(self.sleep.call_count, 1)

    def test_other_error_is_raised_without_waiting(self):
        self.expect_describe_error("AccessDeniedException")
        with self.assertRaises(ClientError) as ctx:
            c.wait_validation_record(ARN)
        self.assertEqual(ctx.exception.response["Error"]["Code"], "AccessDeniedException")
        self.assertEqual(self.sleep.call_count, 0)

    def test_times_out_after_30_describes_without_record(self):
        for _ in range(10):
            self.expect_describe_error("ResourceNotFoundException")
        self.expect_describe(*([NO_DVO] * 10 + [NO_RECORD] * 10))
        with self.assertRaisesRegex(TimeoutError, "validation record not ready"):
            c.wait_validation_record(ARN)
        self.assertEqual(self.sleep.call_count, 30)
        self.print.assert_not_called()

    def test_logs_describe_count_when_ready(self):
        self.expect_describe(NO_DVO, NO_RECORD, WITH_RECORD)
        c.wait_validation_record(ARN)
        self.print.assert_called_once_with("validation record ready after 3 describe(s)")


class RequestTest(CertificateTestCase):
    def test_new_certificate_waits_then_upserts(self):
        self.expect_list([])
        self.acm_stub.add_response("request_certificate", {"CertificateArn": ARN}, {
            "DomainName": DOMAIN, "ValidationMethod": "DNS", "IdempotencyToken": TENANT,
            "Tags": [{"Key": "tenant_id", "Value": TENANT}]})
        self.expect_describe(NO_DVO, NO_RECORD, WITH_RECORD)
        self.expect_upsert()
        out = c.handler({"action": "request", "tenantId": TENANT, "domainName": DOMAIN}, None)
        self.assertEqual(out, {"certificateArn": ARN})

    def test_reused_pending_certificate_upserts_record_again(self):
        # 실패한 실행이 남긴 PENDING_VALIDATION 인증서(검증 레코드 없음)를 재실행이 재사용하는 경우(11-03 -r2)
        self.expect_list([{"CertificateArn": ARN, "DomainName": DOMAIN}])
        self.expect_describe(WITH_RECORD)
        self.expect_upsert()
        out = c.handler({"action": "request", "tenantId": TENANT, "domainName": DOMAIN}, None)
        self.assertEqual(out, {"certificateArn": ARN})


if __name__ == "__main__":
    unittest.main()
