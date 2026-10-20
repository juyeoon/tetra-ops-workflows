terraform {
  required_version = "~> 1.15.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.69"
    }
    # Lambda 함수 zip(코드 파일 하나)을 만드는 data "archive_file"용
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.7"
    }
  }

  # 모든 스택 공통 규칙(인프라 답변 10-19). 비밀값이 아니라 파일에 직접 둔다
  backend "s3" {
    bucket       = "tetra-tfstate-261806339876"
    key          = "tetra/dev/workflows.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }
}
