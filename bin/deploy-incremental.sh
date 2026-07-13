#!/usr/bin/env bash
# deploy-incremental.sh — deploy RÁPIDO que mexe SÓ nos arquivos alterados desde
# o último deploy (compara o commit publicado com o topo da branch escolhida).
#
# Ideal para sites grandes (milhares de arquivos) onde o checkout completo é lento.
# Faz backup só das versões atuais dos arquivos afetados e aplica só o delta.
# Em caso de falha do DEPLOY_CMD (modo auto), reverte com precisão.
#
#   Uso:  deploy-incremental.sh <branch> [deployer]
#
# Instalado em <bare-repo>/hooks/deploy-incremental.sh
set -uo pipefail

BARE_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONF="$BARE_REPO/deploy.conf"
REVFILE="$BARE_REPO/deployed.rev"

BRANCH_CHOSEN="${1:?uso: deploy-incremental.sh <branch> [deployer]}"
DEPLOYER="${2:-${USER:-${USERNAME:-desconhecido}}}"

[[ -f "$CONF" ]] || { echo "[deploy] ERRO: deploy.conf não encontrado." >&2; exit 1; }
# shellcheck disable=SC1090
source "$CONF"
WORK_TREE="${WORK_TREE:?WORK_TREE não definido em deploy.conf}"
KEEP="${KEEP:-10}"
BUILD_CMD="${BUILD_CMD:-}"
PUBLISH_DIR="${PUBLISH_DIR:-}"
DEPLOY_CMD="${DEPLOY_CMD:-}"
ROLLBACK_MODE="${ROLLBACK_MODE:-auto}"

# Projetos COM compilação (ou que publicam só uma subpasta gerada pelo build) NÃO
# podem ser publicados por diff de fonte: o que muda no fonte não é o que vai pro ar.
# Nesses casos, o deploy completo (checkout -> build -> swap por rename) já é o ideal.
if [[ -n "$BUILD_CMD" || -n "$PUBLISH_DIR" ]]; then
  mkdir -p "$(dirname "${LOG_FILE:=$BARE_REPO/deploy.log}")" 2>/dev/null || true
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Perfil tem build/subpasta de publicação: incremental não se aplica. Fazendo deploy COMPLETO." | tee -a "$BARE_REPO/deploy.log"
  exec bash "$BARE_REPO/hooks/deploy-now.sh" "$BRANCH_CHOSEN" "$DEPLOYER"
fi
BACKUP_DIR="$BARE_REPO/backups"
LOG_FILE="$BARE_REPO/deploy.log"
STATUS_FILE="$BARE_REPO/last_deploy.status"
HISTORY_FILE="$BARE_REPO/deploy-history.log"
LOCK_DIR="$BARE_REPO/deploy.lock"
mkdir -p "$BACKUP_DIR"

log()      { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"; }
progress() { log "[PROGRESS ${1}%] $2"; }

g() { git --git-dir="$BARE_REPO" "$@"; }
gw() { git --git-dir="$BARE_REPO" --work-tree="$WORK_TREE" "$@"; }

# ------------------------------------------------------------ validações
if ! g rev-parse --verify --quiet "refs/heads/$BRANCH_CHOSEN" >/dev/null; then
  echo "[deploy] ERRO: branch '$BRANCH_CHOSEN' não existe." >&2; exit 1
fi
NEW="$(g rev-parse "refs/heads/$BRANCH_CHOSEN")"

# Sem baseline (primeiro deploy) -> não dá para calcular delta: cai no deploy completo.
if [[ ! -s "$REVFILE" ]]; then
  log "Sem deploy anterior registrado (deployed.rev ausente). Fazendo deploy COMPLETO."
  exec bash "$BARE_REPO/hooks/deploy-now.sh" "$BRANCH_CHOSEN" "$DEPLOYER"
fi
OLD="$(tr -d ' \t\r\n' < "$REVFILE")"
if ! g rev-parse --verify --quiet "${OLD}^{commit}" >/dev/null; then
  log "Baseline '$OLD' inválido. Fazendo deploy COMPLETO."
  exec bash "$BARE_REPO/hooks/deploy-now.sh" "$BRANCH_CHOSEN" "$DEPLOYER"
fi
if [[ "$OLD" == "$NEW" ]]; then
  log "Nada novo: a branch '$BRANCH_CHOSEN' já está publicada ($OLD)."
  SHORT_SHA="$(g log -1 --format='%h' "$NEW")"
  cat > "$STATUS_FILE" <<EOF
TIMESTAMP=$(date '+%Y-%m-%dT%H:%M:%S')
BRANCH=$BRANCH_CHOSEN
STATUS=ok
BACKUP=
ROLLBACK_MODE=$ROLLBACK_MODE
AUTO_ROLLED_BACK=no
LIVE_OK=yes
MODE=incremental
CHANGED=0
COMMIT=$SHORT_SHA
DEPLOYER=$DEPLOYER
EOF
  progress 100 "Nada a publicar (já atualizado)."
  exit 0
fi

# ------------------------------------------------------------ LOCK
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  echo "[deploy] Deploy concorrente bloqueado pelo lock." >&2; exit 1
fi
echo "$$" > "$LOCK_DIR/pid"
trap 'rm -rf "$LOCK_DIR" 2>/dev/null || true' EXIT

# ------------------------------------------------------------ diff (delta)
progress 0 "Deploy incremental: $BRANCH_CHOSEN ($OLD -> $NEW)"
AUTHOR_NAME="$(g log -1 --format='%an' "$NEW")"
AUTHOR_EMAIL="$(g log -1 --format='%ae' "$NEW")"
COMMITTER_NAME="$(g log -1 --format='%cn' "$NEW")"
COMMIT_SUBJECT="$(g log -1 --format='%s' "$NEW")"
SHORT_SHA="$(g log -1 --format='%h' "$NEW")"
log "Autor: ${AUTHOR_NAME:-?} <${AUTHOR_EMAIL:-?}> · deploy por: $DEPLOYER"

# Lê o diff em modo -z (seguro para nomes com espaço). Monta duas listas:
#   APPLY  = arquivos a (re)escrever no work-tree (A, M, C-dst, R-dst)
#   REMOVE = arquivos a apagar do work-tree (D, R-src)
progress 15 "Calculando arquivos alterados..."
APPLY=(); REMOVE=(); declare -A LABEL=()
while IFS= read -r -d '' status; do
  case "$status" in
    R*) IFS= read -r -d '' src; IFS= read -r -d '' dst; REMOVE+=("$src"); APPLY+=("$dst"); LABEL["$dst"]="renomeado (de $src)" ;;
    C*) IFS= read -r -d '' src; IFS= read -r -d '' dst; APPLY+=("$dst"); LABEL["$dst"]="copiado" ;;
    D*) IFS= read -r -d '' path; REMOVE+=("$path") ;;
    A*) IFS= read -r -d '' path; APPLY+=("$path"); LABEL["$path"]="adicionado" ;;
    *)  IFS= read -r -d '' path; APPLY+=("$path"); LABEL["$path"]="modificado" ;;   # M, T
  esac
done < <(g diff --name-status -z "$OLD" "$NEW")

# Remove das listas os caminhos marcados como "preservar" (runtime: uploads, config...),
# para o deploy nunca sobrescrever nem apagar esses dados do site atual.
PRESERVE="${PRESERVE:-}"
if [[ -n "$PRESERVE" ]]; then
  IFS=', ' read -ra _pres <<< "$PRESERVE"
  is_preserved() {
    local p="$1" it
    for it in "${_pres[@]}"; do
      it="${it#/}"; it="${it%/}"; [[ -z "$it" ]] && continue
      [[ "$p" == "$it" || "$p" == "$it"/* ]] && return 0
    done
    return 1
  }
  _na=(); for f in "${APPLY[@]}";  do is_preserved "$f" || _na+=("$f"); done; APPLY=("${_na[@]}")
  _nr=(); for f in "${REMOVE[@]}"; do is_preserved "$f" || _nr+=("$f"); done; REMOVE=("${_nr[@]}")
fi

CHANGED=$(( ${#APPLY[@]} + ${#REMOVE[@]} ))
log "Alterados: ${#APPLY[@]} a escrever, ${#REMOVE[@]} a remover (total $CHANGED)."

# lista os arquivos alterados no log (aparece na tela). Limita para não inundar.
_LIST_MAX=500; _shown=0
for f in "${APPLY[@]}"; do
  (( _shown >= _LIST_MAX )) && break
  log "   [${LABEL[$f]:-alterado}] $f"; _shown=$(( _shown + 1 ))
done
for f in "${REMOVE[@]}"; do
  (( _shown >= _LIST_MAX )) && break
  log "   [removido] $f"; _shown=$(( _shown + 1 ))
done
(( CHANGED > _LIST_MAX )) && log "   ... e mais $(( CHANGED - _LIST_MAX )) arquivo(s)."

# ------------------------------------------------------------ backup do delta
TS="$(date '+%Y%m%d-%H%M%S')"
BACKUP_FILE="$BACKUP_DIR/backup-$TS.tar.gz"
progress 40 "Backup dos arquivos afetados: $(basename "$BACKUP_FILE")"
# lista dos arquivos que existem HOJE no work-tree (versões a preservar)
BK_LIST="$(mktemp)"
for f in "${APPLY[@]}" "${REMOVE[@]}"; do
  [[ -e "$WORK_TREE/$f" ]] && printf '%s\0' "$f"
done > "$BK_LIST"
BACKUP_MADE=""
if [[ -s "$BK_LIST" ]]; then
  if ! tar -czf "$BACKUP_FILE" -C "$WORK_TREE" --null -T "$BK_LIST" 2>>"$LOG_FILE"; then
    log "ERRO: falha ao criar backup do delta. Abortando (produção intacta)."
    rm -f "$BACKUP_FILE" "$BK_LIST"; exit 1
  fi
  BACKUP_MADE="$BACKUP_FILE"
  # registra os arquivos ADICIONADOS por este deploy (não existiam antes) para que
  # o rollback deste backup incremental possa removê-los ao desfazer.
  : > "${BACKUP_FILE%.tar.gz}.added"
  for f in "${APPLY[@]}"; do
    g cat-file -e "${OLD}:$f" 2>/dev/null || printf '%s\n' "$f" >> "${BACKUP_FILE%.tar.gz}.added"
  done
  cat > "${BACKUP_FILE%.tar.gz}.meta" <<META
PROFILE=${NAME:-}
BRANCH=$BRANCH_CHOSEN
COMMIT=$SHORT_SHA
DEPLOYER=$DEPLOYER
CREATED=$(date '+%Y-%m-%dT%H:%M:%S')
MODE=incremental
CHANGED=$CHANGED
LABEL=incremental: $CHANGED arquivo(s) antes de '$BRANCH_CHOSEN' (${SHORT_SHA})
META
fi
rm -f "$BK_LIST"

write_status() { # <status> <auto_rolled_back>
  cat > "$STATUS_FILE" <<EOF
TIMESTAMP=$(date '+%Y-%m-%dT%H:%M:%S')
BRANCH=$BRANCH_CHOSEN
STATUS=$1
BACKUP=$BACKUP_MADE
ROLLBACK_MODE=$ROLLBACK_MODE
AUTO_ROLLED_BACK=$2
LIVE_OK=yes
MODE=incremental
CHANGED=$CHANGED
COMMIT=$SHORT_SHA
COMMIT_SUBJECT=$COMMIT_SUBJECT
AUTHOR=$AUTHOR_NAME
AUTHOR_EMAIL=$AUTHOR_EMAIL
MERGED_BY=$COMMITTER_NAME
DEPLOYER=$DEPLOYER
EOF
  echo "$(date '+%Y-%m-%dT%H:%M:%S') | ACTION=deploy | mode=incremental | STATUS=$1 | branch=$BRANCH_CHOSEN" \
       "| changed=$CHANGED | commit=$SHORT_SHA | author=${AUTHOR_NAME:-?} <${AUTHOR_EMAIL:-?}>" \
       "| merged_by=${COMMITTER_NAME:-?} | deployer=$DEPLOYER | subject=${COMMIT_SUBJECT:-}" >> "$HISTORY_FILE"
}

# ------------------------------------------------------------ aplica o delta
progress 65 "Aplicando ${#APPLY[@]} arquivo(s) alterado(s)..."
if (( ${#APPLY[@]} > 0 )); then
  if ! printf '%s\0' "${APPLY[@]}" | gw checkout "$NEW" --pathspec-from-file=- --pathspec-file-nul 2>>"$LOG_FILE"; then
    log "ERRO ao escrever arquivos novos. Tentando reverter o delta já aplicado."
    printf '%s\0' "${APPLY[@]}" | gw checkout "$OLD" --pathspec-from-file=- --pathspec-file-nul 2>>"$LOG_FILE" || true
    write_status "failed" "no"
    progress 100 "Falha ao aplicar. Revertido para o estado anterior."
    exit 1
  fi
fi
progress 80 "Removendo ${#REMOVE[@]} arquivo(s) apagado(s)..."
for f in "${REMOVE[@]}"; do
  rm -f "$WORK_TREE/$f"
done

# ------------------------------------------------------------ pós-deploy
deploy_failed=0
if [[ -n "$DEPLOY_CMD" ]]; then
  progress 90 "Comando pós-deploy: $DEPLOY_CMD"
  if ! ( cd "$WORK_TREE" && eval "$DEPLOY_CMD" >>"$LOG_FILE" 2>&1 ); then
    log "ERRO: DEPLOY_CMD falhou."
    deploy_failed=1
  fi
fi

if (( deploy_failed )); then
  if [[ "$ROLLBACK_MODE" == "auto" ]]; then
    log "Rollback automático preciso do delta..."
    # restaura ao estado OLD os que existiam antes; remove os que eram novos
    RESTORE=(); DROP=()
    for f in "${APPLY[@]}"; do
      if g cat-file -e "${OLD}:$f" 2>/dev/null; then RESTORE+=("$f"); else DROP+=("$f"); fi
    done
    RESTORE+=("${REMOVE[@]}")   # os removidos existiam em OLD
    if (( ${#RESTORE[@]} > 0 )); then
      printf '%s\0' "${RESTORE[@]}" | gw checkout "$OLD" --pathspec-from-file=- --pathspec-file-nul 2>>"$LOG_FILE" || true
    fi
    for f in "${DROP[@]}"; do rm -f "$WORK_TREE/$f"; done
    write_status "failed" "yes"
    progress 100 "Pós-deploy falhou. Delta revertido automaticamente."
    exit 1
  fi
  write_status "failed" "no"
  progress 100 "Pós-deploy falhou. Backup do delta disponível para reverter."
  exit 1
fi

# ------------------------------------------------------------ sucesso
echo "$NEW" > "$REVFILE"
write_status "ok" "no"
progress 100 "Deploy incremental concluído: $CHANGED arquivo(s) atualizado(s)."

# poda de backups antigos
mapfile -t old_backups < <(ls -1t "$BACKUP_DIR"/backup-*.tar.gz 2>/dev/null | tail -n +$((KEEP + 1)))
(( ${#old_backups[@]} > 0 )) && rm -f "${old_backups[@]}"
exit 0
