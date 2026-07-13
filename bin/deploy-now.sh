#!/usr/bin/env bash
# deploy-now.sh — dispara o deploy de uma branch LENDO DIRETO do repositório bare,
# sem precisar de push nem de uma cópia de trabalho.
#
# Reaproveita toda a "máquina" do hook post-receive (staging -> build -> backup ->
# swap atômico -> rollback), apenas alimentando-a como se um push daquela branch
# tivesse acontecido.
#
#   Uso:  deploy-now.sh <branch> [deployer]
#
# Instalado em <bare-repo>/hooks/deploy-now.sh
set -uo pipefail

BARE_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONF="$BARE_REPO/deploy.conf"
HOOK="$BARE_REPO/hooks/post-receive"

BRANCH_CHOSEN="${1:?uso: deploy-now.sh <branch> [deployer]}"
DEPLOYER_ARG="${2:-${USER:-${USERNAME:-desconhecido}}}"

if [[ ! -x "$HOOK" && ! -f "$HOOK" ]]; then
  echo "ERRO: hook post-receive não encontrado em $HOOK" >&2
  exit 1
fi

# A branch escolhida precisa existir no bare.
if ! git --git-dir="$BARE_REPO" rev-parse --verify --quiet "refs/heads/$BRANCH_CHOSEN" >/dev/null; then
  echo "ERRO: branch '$BRANCH_CHOSEN' não existe no repositório." >&2
  exit 1
fi

NEWREV="$(git --git-dir="$BARE_REPO" rev-parse "refs/heads/$BRANCH_CHOSEN")"
OLDREV="0000000000000000000000000000000000000000"

# O post-receive só age na branch definida em deploy.conf (compara refname com BRANCH).
# Como aqui o usuário escolhe a branch, sincronizamos o deploy.conf com a escolha
# para que o checkout e o status registrem a branch certa.
if [[ -f "$CONF" ]]; then
  if grep -q '^BRANCH=' "$CONF"; then
    sed -i "s|^BRANCH=.*|BRANCH=\"$BRANCH_CHOSEN\"|" "$CONF"
  else
    printf 'BRANCH="%s"\n' "$BRANCH_CHOSEN" >> "$CONF"
  fi
fi

# Alimenta o hook como se fosse um push desta branch (oldrev newrev refname via stdin),
# passando quem disparou o deploy pelas mesmas variáveis de push option.
GIT_PUSH_OPTION_COUNT=1 GIT_PUSH_OPTION_0="deployer=$DEPLOYER_ARG" \
  bash "$HOOK" <<< "$OLDREV $NEWREV refs/heads/$BRANCH_CHOSEN"
