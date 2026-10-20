data "aws_caller_identity" "current" {}

# 공개 호스티드 존 tetraops.cloud(0단계 수동, Terraform 밖). 다른 스택과 같은 방식으로 조회한다
data "aws_route53_zone" "platform" {
  name         = var.platform_domain
  private_zone = false
}

# EKS_CA_DATA는 30-eks output에 없어 클러스터를 직접 조회한다. 그러면 gitops Lambda가 DescribeCluster를 부르지 않는다
data "aws_eks_cluster" "this" {
  name = local.eks_cluster_name
}
