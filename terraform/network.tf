# gitops Lambda만 VPC 안에서 돈다(GitLab 사설 DNS http://gitlab.tetra, EKS private 엔드포인트).
# Secrets Manager·EKS API는 VPC 엔드포인트가 없어 NAT로, STS·logs 등은 Interface 엔드포인트(SG 443 ← VPC CIDR)로 나간다(인프라 답변 10-19).

resource "aws_security_group" "gitops_lambda" {
  name        = "${local.wf_prefix}-gitops-lambda"
  description = "tetra-${var.env}-wf-gitops Lambda. No inbound"
  vpc_id      = local.vpc_id

  tags = {
    Name = "${local.wf_prefix}-gitops-lambda"
  }
}

resource "aws_vpc_security_group_egress_rule" "gitops_lambda_all" {
  security_group_id = aws_security_group.gitops_lambda.id
  description       = "All outbound (GitLab 80, EKS API 443, NAT to Secrets Manager)"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

# 남의 SG에 붙는 인바운드 규칙 2개. 두 SG 모두 인라인 규칙 없이 개별 규칙 리소스로만 관리되므로 충돌하지 않는다(확인 10-19)
resource "aws_vpc_security_group_ingress_rule" "gitlab_from_gitops_lambda" {
  security_group_id            = local.gitlab_ec2_sg_id
  description                  = "GitLab HTTP from ${local.wf_prefix}-gitops Lambda (ops-workflows)"
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
  referenced_security_group_id = aws_security_group.gitops_lambda.id
}

resource "aws_vpc_security_group_ingress_rule" "eks_from_gitops_lambda" {
  security_group_id            = local.eks_cluster_sg_id
  description                  = "EKS API from ${local.wf_prefix}-gitops Lambda (ops-workflows)"
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
  referenced_security_group_id = aws_security_group.gitops_lambda.id
}
