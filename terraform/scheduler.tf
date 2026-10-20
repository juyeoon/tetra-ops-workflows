# EventBridge Scheduler: WF1-2가 이벤트마다 만드는 스케줄 3개(hosting-start·event-open·event-end)가 들어갈 그룹,
# 그 스케줄이 WF2-1·2-2·4를 시작할 때 쓰는 실행 역할, 끝내 시작하지 못한 기록을 받는 DLQ.
# 스케줄 자체는 WF1-2 상태 머신이 실행 중에 만든다(여기서 만들지 않음). Target RetryPolicy 1시간·20회, DeadLetterConfig는 WF1-2 ASL에 있다.

resource "aws_scheduler_schedule_group" "events" {
  name = "${local.name_prefix}-events"

  # 그룹을 지우면 그 안의 스케줄(승인된 이벤트마다 hosting-start·event-open·event-end)이 전부 함께 사라지고,
  # WF1-2가 다시 만들지 않으므로 이후 호스팅 시작·이벤트 준비·종료가 조용히 빠진다. 지워야 하면 이 블록을 먼저 빼고 따로 apply한다
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_sqs_queue" "scheduler_dlq" {
  name                      = "${local.name_prefix}-scheduler-dlq"
  message_retention_seconds = 1209600 # 14일(최대)
  sqs_managed_sse_enabled   = true
}

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "${local.wf_prefix}-scheduler"
  description        = "EventBridge Scheduler starts WF2-1, WF2-2, WF4 and writes to the scheduler DLQ"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

data "aws_iam_policy_document" "scheduler" {
  statement {
    sid       = "StartLifecycleStateMachines"
    actions   = ["states:StartExecution"]
    resources = [for sm in aws_sfn_state_machine.lifecycle : sm.arn]
  }
  # RetryPolicy를 다 써도 시작하지 못하면 Scheduler가 이 역할로 DLQ에 보낸다(SSE-SQS라 KMS 권한은 필요 없음)
  statement {
    sid       = "WriteSchedulerDlq"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.scheduler_dlq.arn]
  }
}

resource "aws_iam_role_policy" "scheduler" {
  name   = "scheduler"
  role   = aws_iam_role.scheduler.id
  policy = data.aws_iam_policy_document.scheduler.json
}
