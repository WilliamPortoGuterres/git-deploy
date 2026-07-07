#!/usr/bin/env bash
# setup-deploy.sh — cria (ou configura) um repositório git --bare como destino
# de deploy via "git push", instalando o hook post-receive com backup/rollback.
#
# Uso:
#   ./setup-deploy.sh --bare-repo /caminho/repo.git --work-tree /caminho/app \
#                      [--branch main] [--keep 10] [--cmd "npm ci && npm run build"]
#
# Depois disso, basta:
#   git remote add deploy ssh://user@host/caminho/repo.git   (ou caminho local)
#   git push deploy main
#
set -euo pipefail

BRANCH="main"
KEEP=10
DEPLOY_CMD=""

usage() {
  echo "Uso: $0 --bare-repo <path> --work-tree <path> [--branch main] [--keep 10] [--cmd \"comando de build\"]"
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bare-repo) BARE_REPO="$2"; shift 2 ;;
    --work-tree) WORK_TREE="$2"; shift 2 ;;
    --branch) BRANCH="$2"; shift 2 ;;
    --keep) KEEP="$2"; shift 2 ;;
    --cmd) DEPLOY_CMD="$2"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "Opção desconhecida: $1"; usage ;;
  esac
done

[[ -z "${BARE_REPO:-}" || -z "${WORK_TREE:-}" ]] && usage

BARE_REPO="$(cd "$(dirname "$BARE_REPO")" 2>/dev/null && pwd)/$(basename "$BARE_REPO")" 2>/dev/null || true

echo "==> Bare repo: $BARE_REPO"
echo "==> Work tree: $WORK_TREE"
echo "==> Branch monitorada: $BRANCH"
echo "==> Backups mantidos: $KEEP"

mkdir -p "$BARE_REPO"
if [[ ! -d "$BARE_REPO/refs" ]]; then
  git init --bare "$BARE_REPO"
  echo "Repositório bare criado em $BARE_REPO"
else
  echo "Repositório bare já existe, reaproveitando."
fi

mkdir -p "$WORK_TREE"
mkdir -p "$BARE_REPO/backups"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Copia o hook genérico para dentro do bare repo
cp "$SCRIPT_DIR/post-receive" "$BARE_REPO/hooks/post-receive"
chmod +x "$BARE_REPO/hooks/post-receive"

cp "$SCRIPT_DIR/rollback.sh" "$BARE_REPO/hooks/rollback.sh"
chmod +x "$BARE_REPO/hooks/rollback.sh"

# Salva a configuração do deploy dentro do bare repo (lida pelo hook)
cat > "$BARE_REPO/deploy.conf" <<EOF
WORK_TREE="$WORK_TREE"
BRANCH="$BRANCH"
KEEP="$KEEP"
DEPLOY_CMD="$DEPLOY_CMD"
EOF

echo "==> Configuração gravada em $BARE_REPO/deploy.conf"
echo "==> Setup concluído."
echo ""
echo "Para fazer deploy, no seu repositório de trabalho:"
echo "  git remote add deploy \"$BARE_REPO\""
echo "  git push deploy $BRANCH"
echo ""
echo "Para rollback manual:"
echo "  \"$BARE_REPO/hooks/rollback.sh\""
