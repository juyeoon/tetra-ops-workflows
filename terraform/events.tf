# 결과 전달: 상태 머신 종료 이벤트(EventBridge 기본 버스) → 결과 큐. 상태 머신은 API를 부르지 않는다.
# 규칙마다 해당 상태 머신 ARN만 받는다. 실패한 대상 전달은 규칙 DLQ로 간다.

resource "aws_cloudwatch_event_rule" "result" {
  for_each = local.result_queues

  name        = "${local.wf_prefix}-${each.key}"
  description = "Step Functions execution status of ${join(", ", [for k in each.value.state_machines : "${local.name_prefix}-${k}"])} to ${local.name_prefix}-${each.key}"

  event_pattern = jsonencode({
    source      = ["aws.states"]
    detail-type = ["Step Functions Execution Status Change"]
    detail = {
      status          = ["SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"]
      stateMachineArn = [for k in each.value.state_machines : local.state_machine_arn[k]]
    }
  })
}

resource "aws_cloudwatch_event_target" "result" {
  for_each = local.result_queues

  rule      = aws_cloudwatch_event_rule.result[each.key].name
  target_id = "result-queue"
  arn       = aws_sqs_queue.result[each.key].arn

  dead_letter_config {
    arn = aws_sqs_queue.events_dlq.arn
  }
}
