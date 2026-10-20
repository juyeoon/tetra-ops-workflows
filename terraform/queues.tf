# 결과 큐 3개 + 각 DLQ(Console 리스너가 처리에 실패한 메시지), 규칙 DLQ 1개(EventBridge가 큐에 넣지 못한 이벤트).
# 이름은 tetra-{env}-로 시작해야 Console 태스크 역할의 SQS 권한(이름 패턴)에 걸린다. 모두 SSE-SQS(EventBridge가 바로 넣을 수 있음).
# 큐 정책은 우리 EventBridge 규칙만 sqs:SendMessage 허용. Console 쪽 수신 권한은 35-web 담당.

locals {
  # key = 큐 이름 tetra-{env}-<key>, 규칙 이름 tetra-{env}-wf-<key>. state_machines = 이 큐로 결과를 보내는 상태 머신
  result_queues = {
    tenant-result = {
      state_machines = ["tenant-provision"]
      console_env    = "SQS_TENANT_RESULT_QUEUE"
    }
    approve-result = {
      state_machines = ["event-register"]
      console_env    = "SQS_APPROVE_RESULT_QUEUE"
    }
    event-lifecycle-result = {
      state_machines = ["hosting-start", "event-open", "event-end"]
      console_env    = "SQS_EVENT_LIFECYCLE_RESULT_QUEUE (제안)"
    }
  }
}

resource "aws_sqs_queue" "result_dlq" {
  for_each = local.result_queues

  name                      = "${local.name_prefix}-${each.key}-dlq"
  message_retention_seconds = 1209600 # 14일(최대)
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "result" {
  for_each = local.result_queues

  name                       = "${local.name_prefix}-${each.key}"
  visibility_timeout_seconds = var.result_queue_visibility_timeout_seconds
  message_retention_seconds  = var.result_queue_retention_seconds
  sqs_managed_sse_enabled    = true

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.result_dlq[each.key].arn
    maxReceiveCount     = var.result_queue_max_receive_count
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "result_dlq" {
  for_each = local.result_queues

  queue_url = aws_sqs_queue.result_dlq[each.key].id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.result[each.key].arn]
  })
}

data "aws_iam_policy_document" "result_queue" {
  for_each = local.result_queues

  statement {
    sid       = "AllowOurEventBridgeRule"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.result[each.key].arn]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.result[each.key].arn]
    }
  }
}

resource "aws_sqs_queue_policy" "result" {
  for_each = local.result_queues

  queue_url = aws_sqs_queue.result[each.key].id
  policy    = data.aws_iam_policy_document.result_queue[each.key].json
}

# 규칙 3개가 함께 쓰는 대상 DLQ. 대상 전달 재시도(기본 24시간·185회)를 다 쓰면 결과 이벤트가 여기 남는다(없으면 버려짐)
resource "aws_sqs_queue" "events_dlq" {
  name                      = "${local.wf_prefix}-events-dlq"
  message_retention_seconds = 1209600 # 14일(최대)
  sqs_managed_sse_enabled   = true
}

data "aws_iam_policy_document" "events_dlq" {
  statement {
    sid       = "AllowOurEventBridgeRules"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.events_dlq.arn]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [for r in aws_cloudwatch_event_rule.result : r.arn]
    }
  }
}

resource "aws_sqs_queue_policy" "events_dlq" {
  queue_url = aws_sqs_queue.events_dlq.id
  policy    = data.aws_iam_policy_document.events_dlq.json
}
