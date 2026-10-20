provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = "tetra"
      Env       = var.env
      ManagedBy = "terraform"
      Stack     = "workflows"
      Repo      = "tetra/ops/ops-workflows"
    }
  }
}
