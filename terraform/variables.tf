# 모든 변수는 여기 둔다. description 끝의 [ ] 안은 "누가 주는지 · 인프라_값_목록.md 항목".
# 다른 스택이 가진 값(VPC, 서브넷, GitLab 주소·SG, EKS 클러스터, 알람 SNS, 40-edge의 KVS·배포·connection group·템플릿 버킷)은
# 변수가 아니라 remote_state.tf에서 읽는다. GitLab 봇 토큰 금고는 secrets.tf에서 이름으로 조회한다.

# ---------- 환경 ----------

variable "env" {
  description = "환경 이름. 리소스 이름 tetra-{env}-…와 ASL 자리표시자 env [배포 설정 · 인프라_값_목록 $${env}]"
  type        = string
  default     = "dev"
}

variable "region" {
  description = "배포 리전 [인프라 답변 10-19 · 리전]"
  type        = string
  default     = "ap-northeast-2"
}

variable "platform_domain" {
  description = "이벤트 도메인 루트. ASL 자리표시자 platform_domain, 공개 호스티드 존 조회 이름 [설계 결정 10-17 · $${platform_domain}]"
  type        = string
  default     = "tetraops.cloud"
}

# ---------- GitOps ----------

variable "gitlab_project" {
  description = "ops-values 프로젝트 경로 또는 ID. gitops Lambda 환경 변수 GITLAB_PROJECT [인프라(GitLab) · GITLAB_PROJECT]"
  type        = string
  default     = "tetra/ops/ops-values"
}

variable "gitlab_branch" {
  description = "ops-values 커밋·조회 브랜치. gitops Lambda 환경 변수 GITLAB_BRANCH. TODO: 실제 기본 브랜치 확인 [인프라(GitLab) · GITLAB_BRANCH]"
  type        = string
  default     = "main"
}

# ---------- Lambda ----------

variable "lambda_architecture" {
  description = "Lambda 함수·레이어 아키텍처. scripts/build_layers.sh의 LAMBDA_ARCHITECTURE와 같게 [우리]"
  type        = string
  default     = "x86_64"

  validation {
    condition     = contains(["x86_64", "arm64"], var.lambda_architecture)
    error_message = "lambda_architecture는 x86_64 또는 arm64."
  }
}

variable "python_runtime" {
  description = "Lambda Python 런타임. 단위 테스트·레이어 빌드(PYTHON_VERSION)와 같은 버전 [우리]"
  type        = string
  default     = "python3.13"
}

variable "log_retention_days" {
  description = "Lambda·상태 머신 로그 그룹 보존 기간(일) [우리]"
  type        = number
  default     = 14
}

# ---------- 결과 큐 (③ queues.tf에서 사용) ----------

variable "result_queue_max_receive_count" {
  description = "결과 큐에서 Console 리스너가 처리에 실패한 메시지를 DLQ로 보내기까지 받는 횟수(maxReceiveCount). TODO: 값 확정 [우리 · 결과 큐]"
  type        = number
  default     = 5
}

variable "result_queue_visibility_timeout_seconds" {
  description = "결과 큐 가시성 타임아웃. Console 리스너 처리 시간보다 길게. TODO: 값 확정 [우리 · 결과 큐]"
  type        = number
  default     = 60
}

variable "result_queue_retention_seconds" {
  description = "결과 큐 메시지 보존 기간. TODO: 값 확정 [우리 · 결과 큐]"
  type        = number
  default     = 345600 # 4일(SQS 기본값)
}
