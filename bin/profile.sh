#!/usr/bin/env bash
# profile.sh — gerencia "perfis de deploy" (cada um = um destino: repo bare + work-tree).
#
# Um perfil guarda: nome, endereço do repositório bare (local ou user@host:/caminho),
# endereço do diretório de deploy (work-tree), branch monitorada, comando de build,
# quantos backups manter e o modo de rollback (auto | ask | manual).
#
# Uso:
#   profile.sh create              -> cria perfil novo (interativo)
#   profile.sh edit <nome>         -> edita perfil existente
#   profile.sh delete <nome>       -> remove perfil (pergunta se apaga o repo remoto também)
#   profile.sh list                -> lista perfis cadastrados
#   profile.sh show <nome>         -> mostra detalhes de um perfil
#
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROFILES_DIR="$SCRIPT_DIR/../profiles"
mkdir -p "$PROFILES_DIR"

is_remote() {
  # remoto se tiver o formato user@host:/caminho (precisa de '@' antes do ':')
  [[ "$1" =~ ^[^@[:space:]]+@[^:[:space:]]+:.+$ ]]
}

remote_host() { echo "${1%%:*}"; }
remote_path() { echo "${1#*:}"; }

profile_file() { echo "$PROFILES_DIR/$1.conf"; }

list_profiles() {
  shopt -s nullglob
  local files=("$PROFILES_DIR"/*.conf)
  shopt -u nullglob
  if [[ ${#files[@]} -eq 0 ]]; then
    echo "Nenhum perfil cadastrado ainda. Use: profile.sh create"
    return
  fi
  printf "%-15s %-35s %-10s %-10s\n" "NOME" "REPOSITÓRIO BARE" "BRANCH" "ROLLBACK"
  printf "%-15s %-35s %-10s %-10s\n" "----" "-----------------" "------" "--------"
  for f in "${files[@]}"; do
    # shellcheck disable=SC1090
    ( source "$f"; printf "%-15s %-35s %-10s %-10s\n" "$NAME" "$BARE_REPO" "$BRANCH" "$ROLLBACK_MODE" )
  done
}

show_profile() {
  local name="$1"
  local f
  f="$(profile_file "$name")"
  if [[ ! -f "$f" ]]; then
    echo "ERRO: perfil '$name' não existe." >&2
    exit 1
  fi
  echo "----- perfil: $name -----"
  cat "$f"
}

remote_setup() {
  local host="$1" path="$2" work_tree="$3"
  ssh "$host" "mkdir -p '$path' && (git init --bare '$path' 2>/dev/null || true) && git --git-dir='$path' config receive.advertisePushOptions true && mkdir -p '$path/backups' '$path/hooks' '$work_tree'"
  scp -q "$SCRIPT_DIR/post-receive" "$host:$path/hooks/post-receive"
  scp -q "$SCRIPT_DIR/rollback.sh" "$host:$path/hooks/rollback.sh"
  ssh "$host" "chmod +x '$path/hooks/post-receive' '$path/hooks/rollback.sh'"
}

local_setup() {
  local path="$1" work_tree="$2"
  mkdir -p "$path"
  if [[ ! -d "$path/refs" ]]; then
    git init --bare "$path" >/dev/null
  fi
  git --git-dir="$path" config receive.advertisePushOptions true
  mkdir -p "$path/backups" "$work_tree"
  cp "$SCRIPT_DIR/post-receive" "$path/hooks/post-receive"
  cp "$SCRIPT_DIR/rollback.sh" "$path/hooks/rollback.sh"
  chmod +x "$path/hooks/post-receive" "$path/hooks/rollback.sh"
}

write_remote_deploy_conf() {
  local host="$1" path="$2" work_tree="$3" branch="$4" keep="$5" build_cmd="$6" cmd="$7" publish_dir="$8" rollback_mode="$9"
  ssh "$host" "cat > '$path/deploy.conf'" <<EOF
WORK_TREE="$work_tree"
BRANCH="$branch"
KEEP="$keep"
BUILD_CMD="$build_cmd"
DEPLOY_CMD="$cmd"
PUBLISH_DIR="$publish_dir"
ROLLBACK_MODE="$rollback_mode"
EOF
}

write_local_deploy_conf() {
  local path="$1" work_tree="$2" branch="$3" keep="$4" build_cmd="$5" cmd="$6" publish_dir="$7" rollback_mode="$8"
  cat > "$path/deploy.conf" <<EOF
WORK_TREE="$work_tree"
BRANCH="$branch"
KEEP="$keep"
BUILD_CMD="$build_cmd"
DEPLOY_CMD="$cmd"
PUBLISH_DIR="$publish_dir"
ROLLBACK_MODE="$rollback_mode"
EOF
}

valid_name() {
  [[ "$1" =~ ^[A-Za-z0-9._-]+$ && "$1" != "." && "$1" != ".." ]]
}

ask() {
  # ask "pergunta" "valor_padrao" -> imprime resposta (ou padrão) em stdout
  local prompt="$1" default="${2:-}"
  local answer
  if [[ -n "$default" ]]; then
    read -rp "$prompt [$default]: " answer
    echo "${answer:-$default}"
  else
    read -rp "$prompt: " answer
    echo "$answer"
  fi
}

ask_rollback_mode() {
  local default="${1:-ask}"
  echo "Modo de rollback em caso de falha:" >&2
  echo "  1) auto   - restaura o backup automaticamente, sem perguntar" >&2
  echo "  2) ask    - pergunta antes de restaurar (recomendado)" >&2
  echo "  3) manual - nunca restaura sozinho; você decide rodar o rollback quando quiser" >&2
  local choice
  read -rp "Escolha [1/2/3] (padrão: ask): " choice
  case "$choice" in
    1) echo "auto" ;;
    3) echo "manual" ;;
    *) echo "ask" ;;
  esac
}

cmd_create() {
  echo "== Criar novo perfil de deploy =="
  local name bare_repo work_tree branch keep cmd rollback_mode

  name="$(ask "Nome do perfil (ex: producao, staging)")"
  if [[ -z "$name" ]]; then
    echo "ERRO: nome não pode ser vazio." >&2
    exit 1
  fi
  if ! valid_name "$name"; then
    echo "ERRO: nome inválido. Use apenas letras, números, ponto, hífen e sublinhado." >&2
    exit 1
  fi
  if [[ -f "$(profile_file "$name")" ]]; then
    echo "ERRO: já existe um perfil chamado '$name'. Use 'profile.sh edit $name'." >&2
    exit 1
  fi

  echo ""
  echo "Endereço do repositório bare (destino do 'git push'):"
  echo "  - local:  /caminho/para/app.git"
  echo "  - remoto: usuario@servidor:/caminho/para/app.git"
  bare_repo="$(ask "Endereço do repositório bare")"

  echo ""
  echo "Endereço do diretório de deploy (onde os arquivos vão ficar publicados):"
  work_tree="$(ask "Endereço do diretório de deploy (work-tree)")"

  branch="$(ask "Branch monitorada" "main")"
  keep="$(ask "Quantos backups manter" "10")"
  build_cmd="$(ask "Comando de BUILD (roda em staging, antes de publicar; Enter=nenhum)" "")"
  cmd="$(ask "Comando PÓS-DEPLOY (restart, roda já publicado; Enter=nenhum)" "")"
  publish_dir="$(ask "Subpasta a publicar gerada pelo build (ex: publish, dist; Enter=árvore inteira)" "")"
  rollback_mode="$(ask_rollback_mode)"

  echo ""
  echo "Configurando..."
  if is_remote "$bare_repo"; then
    local host path
    host="$(remote_host "$bare_repo")"
    path="$(remote_path "$bare_repo")"
    remote_setup "$host" "$path" "$work_tree"
    write_remote_deploy_conf "$host" "$path" "$work_tree" "$branch" "$keep" "$build_cmd" "$cmd" "$publish_dir" "$rollback_mode"
  else
    local_setup "$bare_repo" "$work_tree"
    write_local_deploy_conf "$bare_repo" "$work_tree" "$branch" "$keep" "$build_cmd" "$cmd" "$publish_dir" "$rollback_mode"
  fi

  cat > "$(profile_file "$name")" <<EOF
NAME="$name"
BARE_REPO="$bare_repo"
WORK_TREE="$work_tree"
BRANCH="$branch"
KEEP="$keep"
BUILD_CMD="$build_cmd"
DEPLOY_CMD="$cmd"
PUBLISH_DIR="$publish_dir"
ROLLBACK_MODE="$rollback_mode"
EOF

  echo ""
  echo "Perfil '$name' criado com sucesso."
  echo "Para fazer deploy: bin/deploy.sh $name"
}

cmd_edit() {
  local name="$1"
  local f
  f="$(profile_file "$name")"
  if [[ ! -f "$f" ]]; then
    echo "ERRO: perfil '$name' não existe." >&2
    exit 1
  fi
  # shellcheck disable=SC1090
  source "$f"

  echo "== Editar perfil '$name' (Enter mantém o valor atual) =="
  local bare_repo work_tree branch keep build_cmd cmd rollback_mode
  bare_repo="$(ask "Endereço do repositório bare" "$BARE_REPO")"
  work_tree="$(ask "Endereço do diretório de deploy (work-tree)" "$WORK_TREE")"
  branch="$(ask "Branch monitorada" "$BRANCH")"
  keep="$(ask "Quantos backups manter" "$KEEP")"
  build_cmd="$(ask "Comando de BUILD (staging, antes de publicar)" "${BUILD_CMD:-}")"
  cmd="$(ask "Comando PÓS-DEPLOY (restart, já publicado)" "$DEPLOY_CMD")"
  publish_dir="$(ask "Subpasta a publicar (ex: publish, dist; vazio=árvore inteira)" "${PUBLISH_DIR:-}")"
  rollback_mode="$(ask_rollback_mode "$ROLLBACK_MODE")"

  if is_remote "$bare_repo"; then
    local host path
    host="$(remote_host "$bare_repo")"
    path="$(remote_path "$bare_repo")"
    remote_setup "$host" "$path" "$work_tree"
    write_remote_deploy_conf "$host" "$path" "$work_tree" "$branch" "$keep" "$build_cmd" "$cmd" "$publish_dir" "$rollback_mode"
  else
    local_setup "$bare_repo" "$work_tree"
    write_local_deploy_conf "$bare_repo" "$work_tree" "$branch" "$keep" "$build_cmd" "$cmd" "$publish_dir" "$rollback_mode"
  fi

  cat > "$f" <<EOF
NAME="$name"
BARE_REPO="$bare_repo"
WORK_TREE="$work_tree"
BRANCH="$branch"
KEEP="$keep"
BUILD_CMD="$build_cmd"
DEPLOY_CMD="$cmd"
PUBLISH_DIR="$publish_dir"
ROLLBACK_MODE="$rollback_mode"
EOF
  echo "Perfil '$name' atualizado."
}

cmd_delete() {
  local name="$1"
  local f
  f="$(profile_file "$name")"
  if [[ ! -f "$f" ]]; then
    echo "ERRO: perfil '$name' não existe." >&2
    exit 1
  fi
  # shellcheck disable=SC1090
  source "$f"

  echo "Perfil: $name"
  echo "Repositório bare: $BARE_REPO"
  read -rp "Confirma exclusão deste perfil? (s/N): " confirm
  if [[ ! "$confirm" =~ ^[sS]$ ]]; then
    echo "Cancelado."
    return
  fi

  read -rp "Também apagar o repositório bare e os backups em '$BARE_REPO'? (s/N): " wipe
  if [[ "$wipe" =~ ^[sS]$ ]]; then
    if is_remote "$BARE_REPO"; then
      ssh "$(remote_host "$BARE_REPO")" "rm -rf '$(remote_path "$BARE_REPO")'"
    else
      rm -rf "$BARE_REPO"
    fi
    echo "Repositório removido."
  fi

  rm -f "$f"
  echo "Perfil '$name' excluído."
}

TEMPLATES_DIR="$SCRIPT_DIR/../templates"

list_templates() {
  if [[ ! -d "$TEMPLATES_DIR" ]]; then
    echo "Nenhum modelo disponível."
    return
  fi
  echo "Modelos disponíveis (stack × ambiente):"
  for f in "$TEMPLATES_DIR"/*.template; do
    [[ -e "$f" ]] || continue
    local id desc
    id="$(basename "$f" .template)"
    # shellcheck disable=SC1090
    desc="$(source "$f" 2>/dev/null; echo "${DESCRIPTION:-}")"
    printf "  %-28s %s\n" "$id" "$desc"
  done
}

cmd_from_template() {
  local tpl="$1" name="${2:-}"
  local tf="$TEMPLATES_DIR/$tpl.template"
  if [[ ! -f "$tf" ]]; then
    echo "ERRO: modelo '$tpl' não existe. Veja 'profile.sh template'." >&2
    exit 1
  fi
  [[ -z "$name" ]] && name="$(ask "Nome do novo perfil")"
  if ! valid_name "$name"; then
    echo "ERRO: nome inválido." >&2; exit 1
  fi
  if [[ -f "$(profile_file "$name")" ]]; then
    echo "ERRO: já existe um perfil '$name'." >&2; exit 1
  fi
  # shellcheck disable=SC1090
  source "$tf"
  echo "Modelo: $tpl — ${DESCRIPTION:-}"
  local bare_repo work_tree
  bare_repo="$(ask "Endereço do repositório bare (local ou user@host:/caminho)")"
  work_tree="$(ask "Diretório de deploy (work-tree)")"
  local branch="${BRANCH:-main}" keep="${KEEP:-10}" build_cmd="${BUILD_CMD:-}" \
        cmd="${DEPLOY_CMD:-}" publish_dir="${PUBLISH_DIR:-}" rollback_mode="${ROLLBACK_MODE:-ask}"

  echo "Configurando (branch=$branch, publish_dir='${publish_dir}', rollback=$rollback_mode)..."
  if is_remote "$bare_repo"; then
    local host path
    host="$(remote_host "$bare_repo")"; path="$(remote_path "$bare_repo")"
    remote_setup "$host" "$path" "$work_tree"
    write_remote_deploy_conf "$host" "$path" "$work_tree" "$branch" "$keep" "$build_cmd" "$cmd" "$publish_dir" "$rollback_mode"
  else
    local_setup "$bare_repo" "$work_tree"
    write_local_deploy_conf "$bare_repo" "$work_tree" "$branch" "$keep" "$build_cmd" "$cmd" "$publish_dir" "$rollback_mode"
  fi
  cat > "$(profile_file "$name")" <<EOF
NAME="$name"
BARE_REPO="$bare_repo"
WORK_TREE="$work_tree"
BRANCH="$branch"
KEEP="$keep"
BUILD_CMD="$build_cmd"
DEPLOY_CMD="$cmd"
PUBLISH_DIR="$publish_dir"
ROLLBACK_MODE="$rollback_mode"
EOF
  echo "Perfil '$name' criado a partir do modelo '$tpl'."
  echo "Revise/edite com: profile.sh edit $name"
}

case "${1:-}" in
  create) cmd_create ;;
  edit)
    [[ -z "${2:-}" ]] && { echo "Uso: profile.sh edit <nome>"; exit 1; }
    cmd_edit "$2"
    ;;
  delete)
    [[ -z "${2:-}" ]] && { echo "Uso: profile.sh delete <nome>"; exit 1; }
    cmd_delete "$2"
    ;;
  list) list_profiles ;;
  show)
    [[ -z "${2:-}" ]] && { echo "Uso: profile.sh show <nome>"; exit 1; }
    show_profile "$2"
    ;;
  template|templates) list_templates ;;
  from-template)
    [[ -z "${2:-}" ]] && { echo "Uso: profile.sh from-template <modelo> [nome]"; exit 1; }
    cmd_from_template "$2" "${3:-}"
    ;;
  *)
    echo "Uso: profile.sh {create|edit <nome>|delete <nome>|list|show <nome>|template|from-template <modelo> [nome]}"
    exit 1
    ;;
esac
