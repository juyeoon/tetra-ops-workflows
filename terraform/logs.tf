# 로그 그룹. Lambda·상태 머신이 처음 실행될 때 스스로 만들기 전에 Terraform이 만들어 보존 기간을 정한다.

resource "aws_cloudwatch_log_group" "lambda" {
  for_each = local.lambda_functions

  name              = "/aws/lambda/${local.wf_prefix}-${each.key}"
  retention_in_days = var.log_retention_days
}

# 상태 머신 실행 로그: level ERROR, include_execution_data true(입력에 비밀값 없음, 실패 분석용).
# 상태 머신 역할에 로그 전달 권한(logs:*LogDelivery 등)이 있어야 한다(state_machines.tf 공통 정책)
resource "aws_cloudwatch_log_group" "state_machine" {
  for_each = local.state_machine_names

  name              = "/aws/vendedlogs/states/${local.name_prefix}-${each.key}"
  retention_in_days = var.log_retention_days
}
