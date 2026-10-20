# ---------- 상태 머신 ----------

output "state_machine_arns" {
  description = "상태 머신 5개 ARN(이름 → ARN)"
  value       = local.state_machine_arn
}

output "console_sfn_approve_state_machine_arn" {
  description = "Console 환경 변수 SFN_APPROVE_STATE_MACHINE_ARN에 넣을 값(WF1-2 tetra-{env}-event-register). 35-web 담당에게 전달"
  value       = aws_sfn_state_machine.event_register.arn
}

output "console_sfn_tenant_state_machine_arn" {
  description = "Console 환경 변수 SFN_TENANT_STATE_MACHINE_ARN에 넣을 값(WF5 tetra-{env}-tenant-provision). 35-web 담당에게 전달"
  value       = aws_sfn_state_machine.tenant_provision.arn
}

# ---------- 큐 ----------

output "result_queues" {
  description = "결과 큐(이름·ARN·DLQ·Console 환경 변수). Console 태스크 역할의 SQS 수신 권한은 이름 패턴 tetra-{env}-*로 35-web이 둔다"
  value = {
    for k, q in aws_sqs_queue.result : k => {
      name        = q.name
      arn         = q.arn
      url         = q.id
      dlq_name    = aws_sqs_queue.result_dlq[k].name
      dlq_arn     = aws_sqs_queue.result_dlq[k].arn
      console_env = local.result_queues[k].console_env
    }
  }
}

output "events_dlq" {
  description = "EventBridge 규칙 대상 DLQ(결과 이벤트 전달 실패)"
  value       = { name = aws_sqs_queue.events_dlq.name, arn = aws_sqs_queue.events_dlq.arn }
}

output "scheduler" {
  description = "스케줄 그룹·스케줄러 역할·스케줄러 DLQ(WF1-2 ASL의 schedule_group·scheduler_role_arn·scheduler_dlq_arn)"
  value = {
    schedule_group = aws_scheduler_schedule_group.events.name
    role_arn       = aws_iam_role.scheduler.arn
    dlq_name       = aws_sqs_queue.scheduler_dlq.name
    dlq_arn        = aws_sqs_queue.scheduler_dlq.arn
  }
}

# ---------- Lambda·역할 (인프라에 넘길 것) ----------

output "lambda_function_arns" {
  description = "Lambda 7개 ARN(키 → ARN)"
  value       = local.lambda_arn
}

output "gitops_lambda_role_arn" {
  description = "gitops Lambda 역할. EKS access entry(이 구성이 만듦)의 principal. infra-k8s Role argocd/tetra-workflow는 Group tetra-workflow에 묶여 있음"
  value       = aws_iam_role.lambda["gitops"].arn
}

output "copy_template_lambda_role_arn" {
  description = "copy-template Lambda 역할. 템플릿 버킷 정책에도 읽기를 명시하려면 40-edge 담당(drs)에게 전달(같은 계정이라 IAM만으로도 읽힘)"
  value       = aws_iam_role.lambda["copy-template"].arn
}

output "gitops_lambda_security_group_id" {
  description = "gitops Lambda SG. GitLab SG(80)·EKS 클러스터 SG(443) 인바운드 규칙의 출처"
  value       = aws_security_group.gitops_lambda.id
}

output "gitlab_token_secret_arn" {
  description = "GitLab 봇 토큰 비밀(값은 사람이 넣는다, README)"
  value       = aws_secretsmanager_secret.gitlab_bot_token.arn
}

output "console_task_role_arn" {
  description = "참고: Console 태스크 역할(35-web). 우리 상태 머신 StartExecution·결과 큐 수신 권한이 있는지 확인용"
  value       = local.console_task_role_arn
}

# ---------- 아직 받지 못한 값 ----------

output "pending_values" {
  description = "terraform.tfvars에서 아직 \"TODO\"인 변수(40-edge). 비어 있어야 WF5·WF1-2~WF4가 실제로 동작한다"
  value       = local.pending_values
}
