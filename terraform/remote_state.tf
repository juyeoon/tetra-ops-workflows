# 다른 스택의 output을 읽는다(인프라 안내 10-19). 같은 state 버킷, 스택별 키.
# 여기서 읽는 값은 변수로 두지 않는다(값이 바뀌면 그대로 따라가게).

locals {
  state_bucket = "tetra-tfstate-261806339876"
}

data "terraform_remote_state" "network" {
  backend = "s3"
  config = {
    bucket = local.state_bucket
    key    = "tetra/${var.env}/network.tfstate"
    region = var.region
  }
}

data "terraform_remote_state" "gitlab" {
  backend = "s3"
  config = {
    bucket = local.state_bucket
    key    = "tetra/${var.env}/gitlab.tfstate"
    region = var.region
  }
}

data "terraform_remote_state" "platform" {
  backend = "s3"
  config = {
    bucket = local.state_bucket
    key    = "tetra/${var.env}/platform.tfstate"
    region = var.region
  }
}

data "terraform_remote_state" "eks" {
  backend = "s3"
  config = {
    bucket = local.state_bucket
    key    = "tetra/${var.env}/eks.tfstate"
    region = var.region
  }
}

data "terraform_remote_state" "web" {
  backend = "s3"
  config = {
    bucket = local.state_bucket
    key    = "tetra/${var.env}/web.tfstate"
    region = var.region
  }
}

data "terraform_remote_state" "edge" {
  backend = "s3"
  config = {
    bucket = local.state_bucket
    key    = "tetra/${var.env}/edge.tfstate"
    region = var.region
  }
}

locals {
  # 10-network
  vpc_id                   = data.terraform_remote_state.network.outputs.vpc_id
  gitops_lambda_subnet_ids = data.terraform_remote_state.network.outputs.subnet_ids_by_tier["tools"]

  # 15-gitlab
  gitlab_url       = data.terraform_remote_state.gitlab.outputs.gitlab_url
  gitlab_ec2_sg_id = data.terraform_remote_state.gitlab.outputs.security_group_ids["gitlab-ec2"]

  # 20-platform: 경보 토픽 {critical, warning, email} 중 critical(AWS Chatbot → Slack urgent 채널)
  alarm_critical_topic_arn = data.terraform_remote_state.platform.outputs.alarm_topic_arns["critical"]

  # 30-eks
  eks_cluster_name     = data.terraform_remote_state.eks.outputs.cluster_name
  eks_cluster_endpoint = data.terraform_remote_state.eks.outputs.cluster_endpoint
  eks_cluster_sg_id    = data.terraform_remote_state.eks.outputs.cluster_security_group_id

  # 35-web: Console 태스크 역할(우리 상태 머신 시작·큐 수신 권한 확인용. output·README에만 쓴다)
  console_task_role_arn = data.terraform_remote_state.web.outputs.task_role_arns["console"]

  # 40-edge (인수인계 2차 10-20 1절)
  template_bucket                   = data.terraform_remote_state.edge.outputs.template_bucket                   # WF1-2 복사 원본, copy-template IAM
  distribution_id                   = data.terraform_remote_state.edge.outputs.distribution_id                   # WF5 distribution tenant 부모
  distribution_arn                  = data.terraform_remote_state.edge.outputs.distribution_arn                  # WF5 버킷 정책 AWS:SourceArn, WF5 역할 IAM
  connection_group_id               = data.terraform_remote_state.edge.outputs.connection_group_id               # WF5 distribution tenant
  connection_group_routing_endpoint = data.terraform_remote_state.edge.outputs.connection_group_routing_endpoint # WF5 와일드카드 CNAME 값
  kvs_arn                           = data.terraform_remote_state.edge.outputs.kvs_arn                           # KVS Lambda KVS_ARN, IAM
}
