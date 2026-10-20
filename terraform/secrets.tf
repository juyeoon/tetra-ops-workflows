# GitLab 봇 토큰(ops-values 프로젝트 액세스 토큰, 범위 api) 비밀의 껍데기만 만든다.
# 값은 만들지 않는다(aws_secretsmanager_secret_version 없음). 사람이 콘솔·CLI로 넣는다(README).
# 평문 토큰과 {"token": "..."} 둘 다 받는다(gitops_tenant.py). gitops Lambda 역할만 읽는다(lambda.tf).

resource "aws_secretsmanager_secret" "gitlab_bot_token" {
  name        = var.gitlab_token_secret_name
  description = "GitLab bot token for ops-values (project access token, scope api). Read by ${local.wf_prefix}-gitops. Value is set by hand"

  # 값은 Terraform 밖에서 사람이 넣는다. 지워지면 다시 만들어져도 값이 비어 gitops Lambda가 모두 실패하고, 토큰을 다시 발급·입력해야 한다.
  # 지워야 하면 이 블록을 먼저 빼고 따로 apply한다
  lifecycle {
    prevent_destroy = true
  }
}
