# 비밀이 없는 값만 둔다(ID·ARN·이름). 받은 값은 채우고, 모르는 값은 "TODO".
# 다른 스택이 가진 값(VPC·서브넷·GitLab·EKS·알람 SNS)은 remote_state.tf가 읽으므로 여기 없다.
# 이 파일의 값을 바꾸면 ../인프라_값_목록.md와 ../tools/sim/values.example.json도 같이 고친다.

env    = "dev"
region = "ap-northeast-2"

# 40-edge(infra-aws, drs 담당)가 만들면 채운다. 그 뒤 remote_state로 옮길 후보
kvs_arn                   = "TODO"
distribution_id           = "TODO"
connection_group_id       = "TODO"
connection_group_endpoint = "TODO"
template_bucket_name      = "tetra-templates-dev"

# GitOps
gitlab_project           = "tetra/ops/ops-values"
gitlab_branch            = "main"                           # TODO: 실제 기본 브랜치 확인
gitlab_token_secret_name = "tetra/dev/ops/gitlab-bot-token" # TODO: 이름 확정
