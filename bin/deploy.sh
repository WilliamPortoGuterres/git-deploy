#!/usr/bin/env bash
# deploy.sh — orquestra o deploy usando um perfil cadastrado (ver profile.sh).
#
# Uso (rodar de dentro do repositório de trabalho que você quer publicar):
#   deploy.sh                 -> mostra menu para escolher o perfil
#   deploy.sh <nome-perfil>   -> faz deploy direto usando esse perfil
#   deploy.sh rollback [nome] -> abre o rollback interativo do perfil (escolha do usuário)
#
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROFILES_DIR="$SCRIPT_DIR/../profiles"

is_remote() { [[ "$1" =~ ^[^@[:space:]]+@[^:[:space:]]+:.+$ ]]; }
remote_host() { echo "${1%%:*}"; }
remote_path() { echo "${1#*:}"; }

select_profile() {
  shopt -s nullglob
  local files=("$PROFILES_DIR"/*.conf)
  shopt -u nullglob
  if [[ ${#files[@]} -eq 0 ]]; then
    echo "Nenhum perfil cadastrado. Crie um com: bin/profile.sh create" >&2
    exit 1
  fi

  if [[ ${#files[@]} -eq 1 ]]; then
    basename "${files[0]}" .conf
    return
  fi

  echo "Selecione o perfil de deploy:" >&2
  local i=1
  local names=()
  for f in "${files[@]}"; do
    local n
    n="$(basename "$f" .conf)"
    names+=("$n")
    echo "  [$i] $n" >&2
    i=$((i + 1))
  done
  local choice
  read -rp "Número do perfil: " choice
  if ! [[ "$choice" =~ ^[0-9]+$ ]] || (( choice < 1 || choice > ${#names[@]} )); then
    echo "Escolha inválida." >&2
    exit 1
  fi
  echo "${names[$((choice - 1))]}"
}

load_profile() {
  local name="$1"
  local f="$PROFILES_DIR/$name.conf"
  if [[ ! -f "$f" ]]; then
    echo "ERRO: perfil '$name' não existe." >&2
    exit 1
  fi
  # shellcheck disable=SC1090
  source "$f"
}

read_status_file() {
  # imprime o conteúdo de last_deploy.status (local ou remoto)
  if is_remote "$BARE_REPO"; then
    ssh "$(remote_host "$BARE_REPO")" "cat '$(remote_path "$BARE_REPO")/last_deploy.status' 2>/dev/null"
  else
    cat "$BARE_REPO/last_deploy.status" 2>/dev/null
  fi
}

run_rollback_remote_capable() {
  # roda hooks/rollback.sh do perfil, interativo, local ou via ssh -t
  local extra_args=("$@")
  if is_remote "$BARE_REPO"; then
    local host path
    host="$(remote_host "$BARE_REPO")"
    path="$(remote_path "$BARE_REPO")"
    ssh -t "$host" "'$path/hooks/rollback.sh' ${extra_args[*]}"
  else
    bash "$BARE_REPO/hooks/rollback.sh" "${extra_args[@]}"
  fi
}

cmd_deploy() {
  local profile_name="${1:-}"
  if [[ -z "$profile_name" ]]; then
    profile_name="$(select_profile)"
  fi
  load_profile "$profile_name"

  echo "==> Perfil: $profile_name"
  echo "==> Repositório bare: $BARE_REPO"
  echo "==> Branch: $BRANCH"
  echo ""

  if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "ERRO: rode este comando de dentro do repositório git que você quer publicar." >&2
    exit 1
  fi

  local remote_name="deploy-$profile_name"
  if git remote get-url "$remote_name" >/dev/null 2>&1; then
    git remote set-url "$remote_name" "$BARE_REPO"
  else
    git remote add "$remote_name" "$BARE_REPO"
  fi

  local deployer
  deployer="$(git config user.name 2>/dev/null)"
  [[ -z "$deployer" ]] && deployer="${USER:-${USERNAME:-desconhecido}}"

  echo "==> Enviando para '$remote_name' ($BARE_REPO) como '$deployer'..."
  echo ""
  # A saída do hook (com [PROGRESS x%]) aparece aqui em tempo real como "remote: ..."
  if ! git push -o "deployer=$deployer" "$remote_name" "HEAD:refs/heads/$BRANCH"; then
    echo ""
    echo "Aviso: 'git push' retornou erro de transporte (rede/permissão), não necessariamente falha do deploy." >&2
  fi

  echo ""
  echo "==> Verificando resultado do deploy..."
  local status_raw
  status_raw="$(read_status_file)"

  if [[ -z "$status_raw" ]]; then
    echo "Não foi possível ler o status do deploy (last_deploy.status ausente). Verifique o log no servidor." >&2
    exit 1
  fi

  local STATUS="" BACKUP="" RB_MODE="" AUTO_ROLLED_BACK="" AUTHOR="" MERGED_BY="" DEPLOYER="" COMMIT=""
  eval "$status_raw" 2>/dev/null
  STATUS="${STATUS:-}"; BACKUP="${BACKUP:-}"; RB_MODE="${ROLLBACK_MODE:-}"; AUTO_ROLLED_BACK="${AUTO_ROLLED_BACK:-}"

  if [[ -n "$AUTHOR" || -n "$DEPLOYER" ]]; then
    echo "   commit ${COMMIT:-?} · autor: ${AUTHOR:-?} · merge por: ${MERGED_BY:-?} · deploy por: ${DEPLOYER:-?}"
  fi

  if [[ "$STATUS" == "ok" ]]; then
    echo "✔ Deploy concluído com sucesso (perfil: $profile_name)."
    return 0
  fi

  echo "✘ Deploy FALHOU (perfil: $profile_name)."

  if [[ "$AUTO_ROLLED_BACK" == "yes" ]]; then
    echo "  O sistema já restaurou automaticamente o backup anterior (modo: auto)."
    return 1
  fi

  if [[ -z "$BACKUP" ]]; then
    echo "  Não havia backup anterior disponível para restaurar (provavelmente era o primeiro deploy)."
    return 1
  fi

  if [[ "$RB_MODE" == "ask" ]]; then
    echo "  Backup disponível: $(basename "$BACKUP")"
    read -rp "  Deseja reverter para esse backup agora? (s/N): " confirm
    if [[ "$confirm" =~ ^[sS]$ ]]; then
      run_rollback_remote_capable "$(basename "$BACKUP")" -y
    else
      echo "  Ok, mantendo o estado atual (com falha). Rode 'bin/deploy.sh rollback $profile_name' quando quiser reverter."
    fi
  else
    echo "  Modo de rollback é 'manual'. Quando quiser reverter, rode:"
    echo "    bin/deploy.sh rollback $profile_name"
  fi

  return 1
}

cmd_rollback() {
  local profile_name="${1:-}"
  if [[ -z "$profile_name" ]]; then
    profile_name="$(select_profile)"
  fi
  load_profile "$profile_name"
  echo "==> Rollback interativo — perfil: $profile_name"
  run_rollback_remote_capable
}

case "${1:-}" in
  rollback) shift; cmd_rollback "${1:-}" ;;
  "" ) cmd_deploy "" ;;
  * ) cmd_deploy "$1" ;;
esac
