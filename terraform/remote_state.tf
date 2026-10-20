# 다른 스택의 output을 읽는다(인프라 안내 10-19). 같은 state 버킷, 스택별 키.
# 여기서 읽는 값은 변수로 두지 않는다(값이 바뀌면 그대로 따라가게).
# TODO: 40-edge(tetra/dev/edge.tfstate 예상)가 생기면 kvs_arn·distribution_id·connection_group·템플릿 버킷을 변수에서 이리로 옮긴다.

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

locals {
  # 10-network
  vpc_id                   = data.terraform_remote_state.network.outputs.vpc_id
  gitops_lambda_subnet_ids = data.terraform_remote_state.network.outputs.subnet_ids_by_tier["tools"]

  # 15-gitlab
  gitlab_url       = data.terraform_remote_state.gitlab.outputs.gitlab_url
  gitlab_ec2_sg_id = data.terraform_remote_state.gitlab.outputs.security_group_ids["gitlab-ec2"]

  # 20-platform
  alarms_topic_arn = data.terraform_remote_state.platform.outputs.alarms_topic_arn

  # 30-eks
  eks_cluster_name     = data.terraform_remote_state.eks.outputs.cluster_name
  eks_cluster_endpoint = data.terraform_remote_state.eks.outputs.cluster_endpoint
  eks_cluster_sg_id    = data.terraform_remote_state.eks.outputs.cluster_security_group_id

  # 35-web: Console 태스크 역할(우리 상태 머신 시작·큐 수신 권한 확인용. output·README에만 쓴다)
  console_task_role_arn = data.terraform_remote_state.web.outputs.task_role_arns["console"]
}
