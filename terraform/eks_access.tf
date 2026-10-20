# gitops Lambda 역할 → EKS 클러스터 접근. 쿠버네티스 그룹 tetra-workflow에만 넣고 access policy는 연결하지 않는다.
# ArgoCD 권한은 infra-k8s의 Role argocd/tetra-workflow(Application·ApplicationSet get/list/watch/patch, delete 없음)가
# Group tetra-workflow에 이미 묶여 있다(10-19). 30-eks는 이 access entry를 만들지 않는다.

resource "aws_eks_access_entry" "gitops_lambda" {
  cluster_name      = local.eks_cluster_name
  principal_arn     = aws_iam_role.lambda["gitops"].arn
  type              = "STANDARD"
  kubernetes_groups = ["tetra-workflow"]
}
