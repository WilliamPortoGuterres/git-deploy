#!/usr/bin/env bash
# rollback.sh — restaura manualmente o work-tree para um backup escolhido pelo usuário.
# Fica instalado em <bare-repo>/hooks/rollback.sh
#
# Uso:
#   ./rollback.sh                       -> lista backups e pede para escolher
#   ./rollback.sh --list                -> só lista os backups disponíveis
#   ./rollback.sh <arquivo.tar.gz>      -> restaura o backup informado (ainda pede confirmação)
#   ./rollback.sh <arquivo.tar.gz> -y   -> restaura sem perguntar (usado pelo deploy.sh em modo "ask")
#
set -uo pipefail

BARE_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONF="$BARE_REPO/deploy.conf"
BACKUP_DIR="$BARE_REPO/backups"
LOG_FILE="$BARE_REPO/deploy.log"

if [[ ! -f "$CONF" ]]; then
  echo "ERRO: deploy.conf não encontrado em $BARE_REPO" >&2
  exit 1
fi
# shellcheck disable=SC1090
source "$CONF"
WORK_TREE="${WORK_TREE:?WORK_TREE não definido em deploy.conf}"

log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"
}

# Extrai a flag -y/--yes de qualquer posição nos argumentos
AUTO_YES=0
args=()
for a in "$@"; do
  if [[ "$a" == "-y" || "$a" == "--yes" ]]; then
    AUTO_YES=1
  else
    args+=("$a")
  fi
done
set -- "${args[@]:-}"
[[ "${1:-}" == "" ]] && set --

mapfile -t backups < <(ls -1t "$BACKUP_DIR"/backup-*.tar.gz 2>/dev/null)

if [[ ${#backups[@]} -eq 0 ]]; then
  echo "Nenhum backup encontrado em $BACKUP_DIR"
  exit 1
fi

if [[ "${1:-}" == "--list" ]]; then
  echo "Backups disponíveis (do mais recente para o mais antigo):"
  for i in "${!backups[@]}"; do
    f="${backups[$i]}"
    size="$(du -h "$f" 2>/dev/null | cut -f1)"
    printf "  [%2d] %s  (%s)\n" "$((i + 1))" "$(basename "$f")" "$size"
  done
  exit 0
fi

# Restauração direta por nome de arquivo passado como argumento
if [[ -n "${1:-}" ]]; then
  selected="$BACKUP_DIR/$(basename "$1")"
  if [[ ! -f "$selected" ]]; then
    echo "ERRO: backup '$1' não encontrado em $BACKUP_DIR" >&2
    exit 1
  fi
else
  if [[ $AUTO_YES -eq 1 ]]; then
    echo "ERRO: -y exige que um backup seja informado explicitamente." >&2
    exit 1
  fi
  echo "Backups disponíveis (do mais recente para o mais antigo):"
  for i in "${!backups[@]}"; do
    f="${backups[$i]}"
    size="$(du -h "$f" 2>/dev/null | cut -f1)"
    printf "  [%2d] %s  (%s)\n" "$((i + 1))" "$(basename "$f")" "$size"
  done
  echo ""
  read -rp "Escolha o número do backup a restaurar (ou 'q' para cancelar): " choice

  if [[ "$choice" == "q" || -z "$choice" ]]; then
    echo "Cancelado."
    exit 0
  fi

  if ! [[ "$choice" =~ ^[0-9]+$ ]] || (( choice < 1 || choice > ${#backups[@]} )); then
    echo "Escolha inválida." >&2
    exit 1
  fi

  selected="${backups[$((choice - 1))]}"
fi

echo ""
echo "Restaurando:"
echo "  $selected"
echo "  -> sobrescrevendo: $WORK_TREE"

if [[ $AUTO_YES -ne 1 ]]; then
  read -rp "Confirma? (s/N): " confirm
  if [[ ! "$confirm" =~ ^[sS]$ ]]; then
    echo "Cancelado."
    exit 0
  fi
fi

# Backup de segurança do estado atual antes de sobrescrever (rollback do rollback)
SAFETY_TS="$(date '+%Y%m%d-%H%M%S')"
SAFETY_FILE="$BACKUP_DIR/pre-rollback-$SAFETY_TS.tar.gz"
if [[ -d "$WORK_TREE" && -n "$(ls -A "$WORK_TREE" 2>/dev/null)" ]]; then
  log "Criando backup de segurança do estado atual antes do rollback: $SAFETY_FILE"
  tar -czf "$SAFETY_FILE" -C "$WORK_TREE" . || log "Aviso: não foi possível criar backup de segurança."
fi

# ROLLBACK ATÔMICO: extrai para uma área nova e só então faz o swap.
# Se a extração falhar, a produção atual permanece intacta.
STAGING="${WORK_TREE}.rollback.$SAFETY_TS.$$"
OLD_DIR="${WORK_TREE}.old.$SAFETY_TS.$$"
rm -rf "$STAGING"; mkdir -p "$STAGING"

log "Extraindo backup escolhido em área isolada: $(basename "$selected")"
if ! tar -xzf "$selected" -C "$STAGING"; then
  log "ERRO: falha ao extrair backup selecionado. Produção intacta."
  rm -rf "$STAGING"
  echo "ERRO: falha ao restaurar o backup. Veja $LOG_FILE" >&2
  exit 1
fi

log "Trocando (swap) para o release restaurado ..."
if [[ -d "$WORK_TREE" ]]; then
  if ! mv "$WORK_TREE" "$OLD_DIR"; then
    log "ERRO: não foi possível mover a produção atual. Abortando (produção intacta)."
    rm -rf "$STAGING"
    exit 1
  fi
fi
if ! mv "$STAGING" "$WORK_TREE"; then
  log "ERRO CRÍTICO: swap falhou. Tentando restaurar produção anterior."
  [[ -d "$OLD_DIR" ]] && mv "$OLD_DIR" "$WORK_TREE"
  rm -rf "$STAGING"
  echo "ERRO: falha no swap do rollback. Veja $LOG_FILE" >&2
  exit 1
fi
rm -rf "$OLD_DIR"
log "Rollback manual concluído com sucesso usando $(basename "$selected")."
echo "Rollback concluído."
