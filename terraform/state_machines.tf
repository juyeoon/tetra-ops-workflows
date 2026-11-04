# Step Functions 상태 머신 5개 + 역할 5개 (terraform/CLAUDE.md 1·3·6장).
# 각 폴더의 ASL을 그대로 읽어 templatefile로 자리표시자를 치환한다(사본 없음). 자리표시자와 templatefile 변수는 1:1이다.
# WF1-2 정의가 WF2-1·2-2·4 상태 머신 ARN을 참조하므로 for_each 하나로 묶지 않는다(자기 참조 순환). 수명 주기 3개 / 이벤트 등록 / 테넌트 준비로 나눈다.
# 권한은 ../dev-docs/의 각 흐름 IAM_권한_목록.md와 공통_IAM_권한_목록.md를 그대로 옮겼다. 이름은 tetra-{env}-<이름>, 역할 이름 = 상태 머신 이름.

locals {
  state_machine_names = {
    tenant-provision = "WF5 테넌트 환경 준비 (../wf5/TenantProvision.asl.json)"
    event-register   = "WF1-2 승인 후 이벤트 등록 (../wf1-2/EventRegister.asl.json)"
    hosting-start    = "WF2-1 호스팅 시작 (../wf2-1/HostingStart.asl.json)"
    event-open       = "WF2-2 이벤트 준비 (../wf2-2/EventOpen.asl.json)"
    event-end        = "WF4 이벤트 종료 (../wf4/EventEnd.asl.json)"
  }

  lifecycle_state_machines = {
    hosting-start = "wf2-1/HostingStart.asl.json"
    event-open    = "wf2-2/EventOpen.asl.json"
    event-end     = "wf4/EventEnd.asl.json"
  }

  lambda_arn = { for k, f in aws_lambda_function.this : k => f.arn }

  # 상태 머신마다 부르는 Lambda(IAM lambda:InvokeFunction 대상)
  state_machine_lambdas = {
    tenant-provision = ["certificate", "gitops", "endpoint-check"]
    event-register   = ["copy-template", "event-json", "kvs", "gitops"]
    hosting-start    = ["kvs", "event-check"]
    event-open       = ["gitops", "kvs", "event-check"]
    event-end        = ["kvs", "event-check", "gitops"]
  }

  # ASL 자리표시자 ↔ templatefile 변수. WF2-1은 env를 쓰지 않는다(templatefile은 남는 변수를 허용하지만 1:1로 둔다)
  lifecycle_template_vars = {
    hosting-start = {
      platform_domain        = var.platform_domain
      kvs_lambda_arn         = local.lambda_arn["kvs"]
      event_check_lambda_arn = local.lambda_arn["event-check"]
    }
    event-open = {
      env                    = var.env
      platform_domain        = var.platform_domain
      kvs_lambda_arn         = local.lambda_arn["kvs"]
      gitops_lambda_arn      = local.lambda_arn["gitops"]
      event_check_lambda_arn = local.lambda_arn["event-check"]
    }
    event-end = {
      env                    = var.env
      platform_domain        = var.platform_domain
      kvs_lambda_arn         = local.lambda_arn["kvs"]
      gitops_lambda_arn      = local.lambda_arn["gitops"]
      event_check_lambda_arn = local.lambda_arn["event-check"]
    }
  }
}

# 실행 로그 그룹(ERROR, 실행 데이터 포함)은 logs.tf

# ---------- 역할 ----------

data "aws_iam_policy_document" "states_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "state_machine" {
  for_each = local.state_machine_names

  name               = "${local.name_prefix}-${each.key}"
  description        = "Execution role of state machine ${local.name_prefix}-${each.key}" # IAM description은 Latin-1만 허용
  assume_role_policy = data.aws_iam_policy_document.states_assume.json
}

# 공통: 부르는 Lambda 호출 + 실행 로그 전달(로그 전달 API는 리소스 단위로 좁힐 수 없어 *)
data "aws_iam_policy_document" "state_machine_common" {
  for_each = local.state_machine_names

  statement {
    sid     = "InvokeLambdas"
    actions = ["lambda:InvokeFunction"]
    resources = flatten([
      for k in local.state_machine_lambdas[each.key] : [local.lambda_arn[k], "${local.lambda_arn[k]}:*"]
    ])
  }

  statement {
    sid = "LogDelivery"
    actions = [
      "logs:CreateLogDelivery",
      "logs:GetLogDelivery",
      "logs:UpdateLogDelivery",
      "logs:DeleteLogDelivery",
      "logs:ListLogDeliveries",
      "logs:PutResourcePolicy",
      "logs:DescribeResourcePolicies",
      "logs:DescribeLogGroups",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "state_machine_common" {
  for_each = local.state_machine_names

  name   = "common"
  role   = aws_iam_role.state_machine[each.key].id
  policy = data.aws_iam_policy_document.state_machine_common[each.key].json
}

# WF5: 버킷 2개 생성·차단·암호화·정책, 로그 버킷 버전 관리·수명 주기, distribution tenant 생성·조회, 와일드카드 레코드 (../IAM_권한_목록.md)
# distribution tenant에 us-east-1 인증서를 붙일 때 CloudFront가 호출자 권한으로 인증서를 확인하므로 acm:DescribeCertificate를 둔다(10-19).
# TODO(첫 실행 확인): 첫 실행 때 더 필요한 권한이 있는지 확인(connection group 등). AccessDenied가 나면 Cause의 Action을 여기 더한다
data "aws_iam_policy_document" "tenant_provision" {
  statement {
    sid     = "TenantBuckets"
    actions = ["s3:CreateBucket", "s3:PutBucketPublicAccessBlock", "s3:PutEncryptionConfiguration"]
    resources = [
      local.content_bucket_arn_pattern,
      "arn:aws:s3:::tetra-audit-logs-${var.env}-*",
    ]
  }
  # 로그 버킷만: 발급 이력 5년·리포트 2년 보관, Object Lock 대비 버전 관리(11-02). putBucketLifecycleConfiguration의 IAM 이름은 s3:PutLifecycleConfiguration
  statement {
    sid       = "AuditBucketRetention"
    actions   = ["s3:PutBucketVersioning", "s3:PutLifecycleConfiguration"]
    resources = ["arn:aws:s3:::tetra-audit-logs-${var.env}-*"]
  }
  statement {
    sid       = "ContentBucketPolicy"
    actions   = ["s3:PutBucketPolicy"]
    resources = [local.content_bucket_arn_pattern]
  }
  statement {
    sid       = "CreateDistributionTenant"
    actions   = ["cloudfront:CreateDistributionTenant"]
    resources = ["arn:aws:cloudfront::${local.account_id}:distribution-tenant/*", local.distribution_arn]
  }
  statement {
    sid       = "DistributionTenant"
    actions   = ["cloudfront:TagResource", "cloudfront:GetDistributionTenant"]
    resources = ["arn:aws:cloudfront::${local.account_id}:distribution-tenant/*"]
  }
  statement {
    sid       = "TenantCertificate"
    actions   = ["acm:DescribeCertificate"]
    resources = ["arn:aws:acm:us-east-1:${local.account_id}:certificate/*"]
  }
  statement {
    sid       = "WildcardRecord"
    actions   = ["route53:ChangeResourceRecordSets"]
    resources = [local.hosted_zone_arn]
  }
}

resource "aws_iam_role_policy" "tenant_provision" {
  name   = "tenant-provision"
  role   = aws_iam_role.state_machine["tenant-provision"].id
  policy = data.aws_iam_policy_document.tenant_provision.json
}

# WF1-2: 배너 복사(copyObject, 태그 포함), 스케줄 생성, 스케줄러 역할 넘기기 (../dev-docs/wf1-2/IAM_권한_목록.md)
data "aws_iam_policy_document" "event_register" {
  statement {
    sid       = "ReadBanner"
    actions   = ["s3:GetObject", "s3:GetObjectTagging"]
    resources = ["${local.content_bucket_arn_pattern}/assets/banners/*"]
  }
  statement {
    sid       = "WriteLiveBanner"
    actions   = ["s3:PutObject", "s3:PutObjectTagging"]
    resources = ["${local.content_bucket_arn_pattern}/events/live/*"]
  }
  statement {
    sid       = "CreateSchedules"
    actions   = ["scheduler:CreateSchedule"]
    resources = ["arn:aws:scheduler:${var.region}:${local.account_id}:schedule/${aws_scheduler_schedule_group.events.name}/*"]
  }
  statement {
    sid       = "PassSchedulerRole"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.scheduler.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "event_register" {
  name   = "event-register"
  role   = aws_iam_role.state_machine["event-register"].id
  policy = data.aws_iam_policy_document.event_register.json
}

# WF2-1·2-2·4: Lambda 호출과 로그 전달뿐(공통 정책). SDK 통합 Task가 없다 (../dev-docs/wf2-1·wf2-2·wf4/IAM_권한_목록.md, 공용 Lambda는 ../dev-docs/공통_IAM_권한_목록.md)

# ---------- 상태 머신 ----------

resource "aws_sfn_state_machine" "lifecycle" {
  for_each = local.lifecycle_state_machines

  name       = "${local.name_prefix}-${each.key}"
  type       = "STANDARD"
  role_arn   = aws_iam_role.state_machine[each.key].arn
  definition = templatefile("${local.repo_root}/${each.value}", local.lifecycle_template_vars[each.key])

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.state_machine[each.key].arn}:*"
    include_execution_data = true
    level                  = "ERROR"
  }

  depends_on = [aws_iam_role_policy.state_machine_common]
}

# TEST-LEAD: 시험용으로 wf1-2/EventRegister.asl.json Init의 리드타임을 줄였다. 시험 뒤 원래 값으로 되돌린다.
# TEST-LEAD:   inputErrors hosting_start_at ≤ start_at − 90분: 5400000 (지금 1500000 = 25분)
# TEST-LEAD:   eventOpenScheduleAt start_at − 90분: 5400000 (지금 1500000 = 25분)
# TEST-LEAD:   entryOpenAt start_at − 60분: 3600000 (지금 900000 = 15분. 900000은 이제 준비가 아니라 입장 값)
resource "aws_sfn_state_machine" "event_register" {
  name     = "${local.name_prefix}-event-register"
  type     = "STANDARD"
  role_arn = aws_iam_role.state_machine["event-register"].arn
  definition = templatefile("${local.repo_root}/wf1-2/EventRegister.asl.json", {
    env                      = var.env
    template_bucket          = local.template_bucket
    copy_template_lambda_arn = local.lambda_arn["copy-template"]
    event_json_lambda_arn    = local.lambda_arn["event-json"]
    kvs_lambda_arn           = local.lambda_arn["kvs"]
    gitops_lambda_arn        = local.lambda_arn["gitops"]
    hosting_start_sfn_arn    = aws_sfn_state_machine.lifecycle["hosting-start"].arn
    event_open_sfn_arn       = aws_sfn_state_machine.lifecycle["event-open"].arn
    event_end_sfn_arn        = aws_sfn_state_machine.lifecycle["event-end"].arn
    scheduler_role_arn       = aws_iam_role.scheduler.arn
    scheduler_dlq_arn        = aws_sqs_queue.scheduler_dlq.arn
    schedule_group           = aws_scheduler_schedule_group.events.name
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.state_machine["event-register"].arn}:*"
    include_execution_data = true
    level                  = "ERROR"
  }

  depends_on = [aws_iam_role_policy.state_machine_common, aws_iam_role_policy.event_register]
}

resource "aws_sfn_state_machine" "tenant_provision" {
  name     = "${local.name_prefix}-tenant-provision"
  type     = "STANDARD"
  role_arn = aws_iam_role.state_machine["tenant-provision"].arn
  definition = templatefile("${local.repo_root}/wf5/TenantProvision.asl.json", {
    env                               = var.env
    platform_domain                   = var.platform_domain
    distribution_id                   = local.distribution_id
    distribution_arn                  = local.distribution_arn
    connection_group_id               = local.connection_group_id
    connection_group_routing_endpoint = local.connection_group_routing_endpoint
    hosted_zone_id                    = data.aws_route53_zone.platform.zone_id
    certificate_lambda_arn            = local.lambda_arn["certificate"]
    gitops_lambda_arn                 = local.lambda_arn["gitops"]
    check_lambda_arn                  = local.lambda_arn["endpoint-check"]
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.state_machine["tenant-provision"].arn}:*"
    include_execution_data = true
    level                  = "ERROR"
  }

  depends_on = [aws_iam_role_policy.state_machine_common, aws_iam_role_policy.tenant_provision]
}

locals {
  # 이름 → ARN (규칙·outputs에서 쓴다)
  state_machine_arn = merge(
    { for k, sm in aws_sfn_state_machine.lifecycle : k => sm.arn },
    {
      event-register   = aws_sfn_state_machine.event_register.arn
      tenant-provision = aws_sfn_state_machine.tenant_provision.arn
    },
  )
}
