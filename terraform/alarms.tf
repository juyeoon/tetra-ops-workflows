# DLQ에 메시지가 1개라도 있으면 20-platform critical 토픽 tetra-{env}-alarms-critical(AWS Chatbot → Slack urgent 채널)로 알린다. 복구(OK)도 같은 곳. 메일 토픽은 쓰지 않는다. DLQ 5개 모두 같은 조건.
# 스케줄러 DLQ: 스케줄이 WF2-1·2-2·4를 끝내 시작하지 못함 → 운영자가 해당 흐름을 수동 시작.
# 규칙 DLQ: 결과 이벤트를 결과 큐에 넣지 못함 → Console이 결과를 모름(hosting_status·provisioning_status가 그대로).
# 결과 DLQ 3개: Console 리스너가 maxReceiveCount번 처리하지 못함 → DB 상태가 PENDING에 멈출 수 있음.

locals {
  dlq_alarms = merge({
    for k in keys(local.result_queues) : "${k}-dlq" => {
      queue_name  = aws_sqs_queue.result_dlq[k].name
      description = "Console 리스너가 결과를 처리하지 못함 → DB 상태가 PENDING에 멈출 수 있음 (${local.name_prefix}-${k}). Check the message and the Console listener log, then redrive"
    }
    }, {
    scheduler-dlq = {
      queue_name  = aws_sqs_queue.scheduler_dlq.name
      description = "EventBridge Scheduler could not start WF2-1/WF2-2/WF4 after retries (1h, 20 times). Check the message and start the state machine by hand"
    }
    events-dlq = {
      queue_name  = aws_sqs_queue.events_dlq.name
      description = "EventBridge could not deliver a Step Functions result event to a result queue. Console did not get the result"
    }
  })
}

resource "aws_cloudwatch_metric_alarm" "dlq_messages" {
  for_each = local.dlq_alarms

  alarm_name          = "${local.wf_prefix}-${each.key}-messages"
  alarm_description   = each.value.description
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = each.value.queue_name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [local.alarm_critical_topic_arn]
  ok_actions          = [local.alarm_critical_topic_arn]
}
