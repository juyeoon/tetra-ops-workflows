locals {
  # 이름 규칙(terraform/CLAUDE.md 6장). 상태 머신·큐 이름은 tetra-{env}-로 시작해야 Console 태스크 역할 권한(이름 패턴)에 걸린다
  name_prefix = "tetra-${var.env}"    # 상태 머신·큐·스케줄 그룹
  wf_prefix   = "tetra-${var.env}-wf" # Lambda·워크플로우 전용 역할·SG

  account_id = data.aws_caller_identity.current.account_id

  repo_root = "${path.module}/.."
  build_dir = "${path.module}/../build"

  # 외부 리소스 ARN
  content_bucket_arn_pattern = "arn:aws:s3:::tetra-storage-${var.env}-*"
  template_bucket_arn        = "arn:aws:s3:::${var.template_bucket_name}"
  hosted_zone_arn            = "arn:aws:route53:::hostedzone/${data.aws_route53_zone.platform.zone_id}"
  distribution_arn           = "arn:aws:cloudfront::${local.account_id}:distribution/${var.distribution_id}"

  # 아직 받지 못한 값(terraform.tfvars의 "TODO"). outputs.tf에서 목록으로 보여 준다
  pending_values = sort([
    for name, value in {
      kvs_arn                   = var.kvs_arn
      distribution_id           = var.distribution_id
      connection_group_id       = var.connection_group_id
      connection_group_endpoint = var.connection_group_endpoint
    } : name if value == "TODO"
  ])
}
