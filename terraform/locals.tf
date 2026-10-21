locals {
  # 이름 규칙(terraform/CLAUDE.md 6장). 상태 머신·큐 이름은 tetra-{env}-로 시작해야 Console 태스크 역할 권한(이름 패턴)에 걸린다
  name_prefix = "tetra-${var.env}"    # 상태 머신·큐·스케줄 그룹
  wf_prefix   = "tetra-${var.env}-wf" # Lambda·워크플로우 전용 역할·SG

  account_id = data.aws_caller_identity.current.account_id

  repo_root = "${path.module}/.."
  build_dir = "${path.module}/../build"

  # 외부 리소스 ARN (40-edge 값은 remote_state.tf)
  content_bucket_arn_pattern = "arn:aws:s3:::tetra-storage-${var.env}-*"
  template_bucket_arn        = "arn:aws:s3:::${local.template_bucket}"
  hosted_zone_arn            = "arn:aws:route53:::hostedzone/${data.aws_route53_zone.platform.zone_id}"
}
