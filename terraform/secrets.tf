# GitLab 봇 토큰: 인프라(drs)가 이미 만들어 값을 넣어 둔 금고 tetra/{env}/gitlab/ops-bot을 읽기만 한다(인수인계 10-19·10-20).
# 값은 JSON {"token", "username", "expires_at", "project"}이고 gitops_tenant.py는 token 키만 쓴다(평문 토큰도 받음).
# ops-values 프로젝트 액세스 토큰(Maintainer, api·write_repository), 만료 2027-10-18. gitops Lambda 역할만 읽는다(lambda.tf).

data "aws_secretsmanager_secret" "gitlab_bot_token" {
  name = "tetra/${var.env}/gitlab/ops-bot"
}

# 예전에 이 구성이 만들던 빈 금고(tetra/{env}/ops/gitlab-bot-token)는 state에서만 뺀다. AWS에서는 지우지 않는다.
# 필요 없음이 확인되면 사람이 지운다(dev-docs/terraform/README.md). apply 전이었다면 이 블록은 아무것도 하지 않는다
removed {
  from = aws_secretsmanager_secret.gitlab_bot_token

  lifecycle {
    destroy = false
  }
}

# 금고가 고객 관리 KMS 키로 암호화돼 있으면 kms:Decrypt도 있어야 읽힌다. 기본 키(aws/secretsmanager)면 kms_key_id가 비어 있고 권한이 필요 없다.
# 키 ID·별칭으로 적혀 있을 수 있어 aws_kms_key로 키 ARN을 얻는다(IAM Resource는 키 ARN이어야 함).
# TODO(첫 plan 확인): 금고의 실제 KMS 키(drs에게 확인 중). 키 정책이 계정 IAM 위임을 허용하지 않으면 키 정책에도 gitops 역할이 필요하다
locals {
  gitlab_token_kms_key_id = try(trimspace(data.aws_secretsmanager_secret.gitlab_bot_token.kms_key_id), "")
}

data "aws_kms_key" "gitlab_bot_token" {
  count  = local.gitlab_token_kms_key_id == "" ? 0 : 1
  key_id = local.gitlab_token_kms_key_id
}
