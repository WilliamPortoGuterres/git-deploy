#!/usr/bin/env bash
# Roda a suíte de testes do git-deploy.
# Uso: bash tests/run-tests.sh
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python "$DIR/test_core.py"
