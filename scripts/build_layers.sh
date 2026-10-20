#!/usr/bin/env bash
# Lambda 레이어 2개를 Linux용 휠로 만든다: build/layers/gitops-deps.zip, build/layers/kvs-deps.zip
#
# CI의 python Docker 이미지(Linux)에서 실행한다. --platform·--only-binary로 대상 아키텍처의 휠만 받으므로
# 어느 OS에서 돌려도 결과는 Lambda(Amazon Linux)용이다. Terraform은 이 zip만 읽는다(Terraform 안에서 pip를 돌리지 않음).
#
# 환경 변수
#   LAMBDA_ARCHITECTURE  x86_64(기본) | arm64 — Terraform 변수 lambda_architecture와 같게
#   PYTHON_VERSION       3.13(기본)          — Terraform 변수 python_runtime(python3.13)과 같게
#   OUT_DIR              결과 폴더(기본 <저장소>/build/layers)
set -euo pipefail

ARCH="${LAMBDA_ARCHITECTURE:-x86_64}"
PYVER="${PYTHON_VERSION:-3.13}"
case "$ARCH" in
  x86_64) PLATFORM="manylinux2014_x86_64" ;;
  arm64) PLATFORM="manylinux2014_aarch64" ;;
  *) echo "LAMBDA_ARCHITECTURE는 x86_64 또는 arm64: $ARCH" >&2; exit 1 ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${OUT_DIR:-$ROOT/build/layers}"
PYTHON="${PYTHON:-python}"
mkdir -p "$OUT_DIR"

build_layer() {
  local name="$1" requirements="$2"
  local work
  work="$(mktemp -d)"
  # 레이어의 Python 패키지는 zip 안 python/ 폴더에 있어야 /opt/python으로 풀려 import된다
  "$PYTHON" -m pip install --quiet --no-cache-dir --no-compile \
    --platform "$PLATFORM" --implementation cp --python-version "$PYVER" --only-binary=:all: \
    --target "$work/python" -r "$requirements"
  rm -f "$OUT_DIR/$name.zip"
  (cd "$work" && "$PYTHON" -m zipfile -c "$OUT_DIR/$name.zip" python)
  rm -rf "$work"
  echo "built $OUT_DIR/$name.zip ($(du -h "$OUT_DIR/$name.zip" | cut -f1)) for $PLATFORM cp$PYVER"
}

build_layer gitops-deps "$ROOT/lambda/layers/gitops-deps.txt"
build_layer kvs-deps "$ROOT/lambda/layers/kvs-deps.txt"
