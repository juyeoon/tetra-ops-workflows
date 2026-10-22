# Lambda 7개 + 실행 역할 7개 + 레이어 2개 (terraform/CLAUDE.md 1·5장).
# 함수 zip은 코드 파일 하나(archive_file), 의존성은 scripts/build_layers.sh가 만든 레이어 zip(build/layers/*.zip).
# 권한은 ../dev-docs/의 IAM 문서(공용 Lambda: 공통_IAM_권한_목록.md, 흐름 전용: wf5/·wf1-2/·wf2-1/·wf2-2/·wf4/)를 그대로 옮겼다.

locals {
  # key = 함수 이름 tetra-{env}-wf-<key> = 역할 이름. timeout은 IAM 문서 "인프라 요청 사항"의 권장값
  lambda_functions = {
    certificate = {
      source  = "request_tenant_certificate" # WF5 us-east-1 ACM 요청·검증 레코드·상태
      timeout = 90                           # 검증 레코드 대기 2초 × 최대 30회
      memory  = 128
      layer   = null
      vpc     = false
    }
    gitops = {
      source  = "gitops_tenant" # WF5·WF1-2·WF2-2·WF4 ops-values 커밋·ArgoCD 확인
      timeout = 90              # GitLab 요청 10초 × 조회·커밋 × 최대 3번 + 대기, 최악 약 62초
      memory  = 256             # kubernetes 클라이언트 import
      layer   = "gitops-deps"
      vpc     = true # GitLab(사설 DNS)과 EKS private 엔드포인트
    }
    endpoint-check = {
      source  = "check_tenant_endpoint" # WF5 외부 확인
      timeout = 15                      # HTTPS 요청 5초
      memory  = 128
      layer   = null
      vpc     = false
    }
    copy-template = {
      source  = "copy_event_template" # WF1-2 템플릿 버킷 → live 폴더 복사
      timeout = 120                   # TODO(미정): 앱 빌드 객체 수에 따라 조정
      memory  = 128
      layer   = null
      vpc     = false
    }
    event-json = {
      source  = "write_event_json" # WF1-2 event.json
      timeout = 15
      memory  = 128
      layer   = null
      vpc     = false
    }
    kvs = {
      source  = "put_event_kvs" # WF1-2 init, WF2-1·2-2·4 patch
      timeout = 15
      memory  = 128
      layer   = "kvs-deps" # botocore[crt](SigV4A)
      vpc     = false
    }
    event-check = {
      source  = "check_event_endpoint" # WF2-1 page, WF2-2 health, WF4 closed
      timeout = 15
      memory  = 128
      layer   = null
      vpc     = false
    }
  }

  lambda_layers = {
    gitops-deps = "requests, PyYAML, kubernetes (lambda/layers/gitops-deps.txt)"
    kvs-deps    = "boto3, botocore[crt] (lambda/layers/kvs-deps.txt)"
  }

  # 함수별 환경 변수. 없는 함수는 environment 블록을 두지 않는다
  lambda_environment = {
    certificate = {
      HOSTED_ZONE_ID = data.aws_route53_zone.platform.zone_id
    }
    gitops = {
      GITLAB_URL              = local.gitlab_url
      GITLAB_PROJECT          = var.gitlab_project
      GITLAB_BRANCH           = var.gitlab_branch
      GITLAB_TOKEN_SECRET_ARN = data.aws_secretsmanager_secret.gitlab_bot_token.arn
      EKS_CLUSTER_NAME        = local.eks_cluster_name
      # 둘 다 주면 Lambda가 eks:DescribeCluster를 부르지 않는다(역할에도 그 권한을 주지 않음)
      EKS_ENDPOINT = local.eks_cluster_endpoint
      EKS_CA_DATA  = data.aws_eks_cluster.this.certificate_authority[0].data
    }
    kvs = {
      KVS_ARN = local.kvs_arn
    }
  }
}

# ---------- 패키지 ----------

data "archive_file" "lambda" {
  for_each = local.lambda_functions

  type        = "zip"
  source_file = "${local.repo_root}/lambda/${each.value.source}.py"
  output_path = "${local.build_dir}/functions/${each.key}.zip"
}

# 레이어는 빌드 입력(requirements, 빌드 스크립트, 아키텍처, 런타임)이 바뀔 때만 교체한다.
# zip은 파이프라인마다 새로 빌드되고 하위 의존성 버전도 고정돼 있지 않아 바이트가 매번 달라지므로 zip 해시로는 판단하지 않는다.
# source_code_hash는 provider에서 Optional+Computed라 직접 넣지 않고, 입력 해시가 바뀌면 replace_triggered_by로 교체한다.
resource "terraform_data" "layer_inputs" {
  for_each = local.lambda_layers

  input = sha256(join("\n", [
    filesha256("${local.repo_root}/lambda/layers/${each.key}.txt"),
    filesha256("${local.repo_root}/scripts/build_layers.sh"),
    var.lambda_architecture,
    var.python_runtime,
  ]))
}

resource "aws_lambda_layer_version" "deps" {
  for_each = local.lambda_layers

  layer_name               = "${local.wf_prefix}-${each.key}"
  description              = each.value
  filename                 = "${local.build_dir}/layers/${each.key}.zip"
  compatible_runtimes      = [var.python_runtime]
  compatible_architectures = [var.lambda_architecture]

  lifecycle {
    replace_triggered_by = [terraform_data.layer_inputs[each.key]]
  }
}

# ---------- 역할 ----------

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  for_each = local.lambda_functions

  name               = "${local.wf_prefix}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

# 로그 3개. VPC 안(gitops)은 ENI 권한이 포함된 정책
resource "aws_iam_role_policy_attachment" "lambda_base" {
  for_each = local.lambda_functions

  role = aws_iam_role.lambda[each.key].name
  policy_arn = (each.value.vpc
    ? "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
  : "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole")
}

# certificate: ACM(us-east-1) 요청·조회·목록, 검증 CNAME (../IAM_권한_목록.md)
data "aws_iam_policy_document" "certificate" {
  statement {
    sid       = "AcmAccountLevel"
    actions   = ["acm:ListCertificates", "acm:RequestCertificate"]
    resources = ["*"] # 리소스로 좁힐 수 없음
  }
  statement {
    sid       = "AcmCertificate"
    actions   = ["acm:AddTagsToCertificate", "acm:DescribeCertificate"]
    resources = ["arn:aws:acm:us-east-1:${local.account_id}:certificate/*"]
  }
  statement {
    sid       = "ValidationRecord"
    actions   = ["route53:ChangeResourceRecordSets"]
    resources = [local.hosted_zone_arn]
  }
}

resource "aws_iam_role_policy" "certificate" {
  name   = "certificate"
  role   = aws_iam_role.lambda["certificate"].id
  policy = data.aws_iam_policy_document.certificate.json
}

# gitops: GitLab 토큰 비밀 읽기만(금고가 고객 관리 KMS 키를 쓰면 그 키의 Decrypt도, secrets.tf). EKS 엔드포인트·CA를 환경 변수로 주므로
# eks:DescribeCluster는 주지 않는다. EKS 접근은 eks_access.tf(access entry, 그룹 tetra-workflow), STS 권한은 필요 없다(토큰은 서명만)
data "aws_iam_policy_document" "gitops" {
  statement {
    sid       = "GitLabToken"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [data.aws_secretsmanager_secret.gitlab_bot_token.arn]
  }

  dynamic "statement" {
    for_each = data.aws_kms_key.gitlab_bot_token
    content {
      sid       = "GitLabTokenKms"
      actions   = ["kms:Decrypt"]
      resources = [statement.value.arn]
      condition {
        test     = "StringEquals"
        variable = "kms:ViaService"
        values   = ["secretsmanager.${var.region}.amazonaws.com"]
      }
    }
  }
}

resource "aws_iam_role_policy" "gitops" {
  name   = "gitops"
  role   = aws_iam_role.lambda["gitops"].id
  policy = data.aws_iam_policy_document.gitops.json
}

# copy-template: 템플릿 버킷 apps/* 읽기(40-edge 버킷 정책에도 이 역할의 apps/* 읽기가 있지만 같은 계정이라 역할 정책도 필요, 10-20), live 폴더 쓰기 (../dev-docs/wf1-2/IAM_권한_목록.md)
data "aws_iam_policy_document" "copy_template" {
  statement {
    sid       = "ListTemplateApps"
    actions   = ["s3:ListBucket"]
    resources = [local.template_bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["apps/*"]
    }
  }
  statement {
    sid       = "ReadTemplateApps"
    actions   = ["s3:GetObject", "s3:GetObjectTagging"]
    resources = ["${local.template_bucket_arn}/apps/*"]
  }
  statement {
    sid       = "WriteLiveFolder"
    actions   = ["s3:PutObject", "s3:PutObjectTagging"]
    resources = ["${local.content_bucket_arn_pattern}/events/live/*"]
  }
}

resource "aws_iam_role_policy" "copy_template" {
  name   = "copy-template"
  role   = aws_iam_role.lambda["copy-template"].id
  policy = data.aws_iam_policy_document.copy_template.json
}

# event-json: live 폴더의 event.json만 쓰기
data "aws_iam_policy_document" "event_json" {
  statement {
    sid       = "WriteEventJson"
    actions   = ["s3:PutObject"]
    resources = ["${local.content_bucket_arn_pattern}/events/live/*/event.json"]
  }
}

resource "aws_iam_role_policy" "event_json" {
  name   = "event-json"
  role   = aws_iam_role.lambda["event-json"].id
  policy = data.aws_iam_policy_document.event_json.json
}

# kvs: 공유 KVS(40-edge) 하나의 Describe·Get·Put·Delete(WF4 정리 단계 delete, 인수인계 2차 4-6절)
data "aws_iam_policy_document" "kvs" {
  statement {
    sid = "EventKeys"
    actions = [
      "cloudfront-keyvaluestore:DescribeKeyValueStore",
      "cloudfront-keyvaluestore:GetKey",
      "cloudfront-keyvaluestore:PutKey",
      "cloudfront-keyvaluestore:DeleteKey",
    ]
    resources = [local.kvs_arn]
  }
}

resource "aws_iam_role_policy" "kvs" {
  name   = "kvs"
  role   = aws_iam_role.lambda["kvs"].id
  policy = data.aws_iam_policy_document.kvs.json
}

# endpoint-check, event-check: AWS 권한 없음(기본 로그 권한만)

# ---------- 함수 ----------

resource "aws_lambda_function" "this" {
  for_each = local.lambda_functions

  function_name    = "${local.wf_prefix}-${each.key}"
  role             = aws_iam_role.lambda[each.key].arn
  runtime          = var.python_runtime
  architectures    = [var.lambda_architecture]
  handler          = "${each.value.source}.handler"
  filename         = data.archive_file.lambda[each.key].output_path
  source_code_hash = data.archive_file.lambda[each.key].output_base64sha256
  timeout          = each.value.timeout
  memory_size      = each.value.memory
  layers           = each.value.layer == null ? [] : [aws_lambda_layer_version.deps[each.value.layer].arn]

  dynamic "environment" {
    for_each = contains(keys(local.lambda_environment), each.key) ? [local.lambda_environment[each.key]] : []
    content {
      variables = environment.value
    }
  }

  dynamic "vpc_config" {
    for_each = each.value.vpc ? [1] : []
    content {
      subnet_ids         = local.gitops_lambda_subnet_ids
      security_group_ids = [aws_security_group.gitops_lambda.id]
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.lambda[each.key].name
  }

  # 역할 정책이 붙기 전에 함수가 만들어지면 첫 호출이 권한 오류가 날 수 있다
  depends_on = [
    aws_iam_role_policy_attachment.lambda_base,
    aws_iam_role_policy.certificate,
    aws_iam_role_policy.gitops,
    aws_iam_role_policy.copy_template,
    aws_iam_role_policy.event_json,
    aws_iam_role_policy.kvs,
  ]
}
