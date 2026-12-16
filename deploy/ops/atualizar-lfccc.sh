#!/usr/bin/env bash
# Atualiza o LFCCC no servidor do cliente, com backup antes e volta automática se algo falhar.
#
# Uso (no Ubuntu do servidor):
#   sudo bash /opt/lfccc/atualizar-lfccc.sh <TAG_BACK> <TAG_FRONT>   atualiza para essas versões
#   sudo bash /opt/lfccc/atualizar-lfccc.sh --voltar                  volta para a versão anterior
#   sudo bash /opt/lfccc/atualizar-lfccc.sh --status                  mostra versões e containers
#
# As tags são os 7 primeiros caracteres do commit publicado pelo CI (ex.: aa7b174).
set -euo pipefail

BASE=/opt/lfccc
REPO="$BASE/TM-LFCCC-BACK"
DEPLOY="$REPO/deploy"
BRANCH="${BRANCH:-chore/prod-readiness}"
LOG="$BASE/versoes-instaladas.log"
BKDIR="$BASE/backups-atualizacao"
GHCR_USER="${GHCR_USER:-JulinhoHGR}"
BACK_IMG=ghcr.io/tm-the-monkeys/tm-lfccc-back
FRONT_IMG=ghcr.io/tm-the-monkeys/tm-lfccc-front

verde() { printf '\033[1;32m%s\033[0m\n' "$*"; }
amarelo() { printf '\033[1;33m%s\033[0m\n' "$*"; }
erro() { printf '\033[1;31mERRO: %s\033[0m\n' "$*" >&2; }
passo() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

[[ $EUID -eq 0 ]] || { erro "rode com sudo: sudo bash $0 $*"; exit 1; }
[[ -f "$DEPLOY/.env" ]] || { erro "não achei $DEPLOY/.env. O LFCCC foi instalado com instalar-lfccc.sh?"; exit 1; }
cd "$DEPLOY"

dc() { docker compose -f docker-compose.yml "$@"; }

saude() { docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$1" 2>/dev/null || echo ausente; }

esperar_saudavel() {
  local limite=$((SECONDS + 240))
  while (( SECONDS < limite )); do
    local api front migrate
    api=$(saude lfccc-api-1); front=$(saude lfccc-front-1)
    migrate=$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' lfccc-migrate-1 2>/dev/null || echo "?")
    if [[ "$migrate" == "exited "* && "$migrate" != "exited 0" ]]; then
      erro "a migração do banco falhou ($migrate)."; return 1
    fi
    if [[ "$api" == healthy && "$front" == healthy ]]; then return 0; fi
    printf '   aguardando... api=%s front=%s\r' "$api" "$front"; sleep 5
  done
  echo; erro "o sistema não ficou saudável em 4 minutos."; return 1
}

subir() {
  grep -q '^APP_TAG=' .env && sed -i 's/^APP_TAG=.*/APP_TAG=prod/' .env || echo 'APP_TAG=prod' >> .env
  dc up -d --remove-orphans --pull never
}

status() {
  passo "Versões instaladas (últimas 5)"
  tail -n 5 "$LOG" 2>/dev/null || echo "(sem histórico)"
  passo "Containers"
  dc ps --format 'table {{.Service}}\t{{.Status}}'
}

voltar() {
  for img in "$BACK_IMG" "$FRONT_IMG"; do
    docker image inspect "$img:anterior" >/dev/null 2>&1 || { erro "não existe versão anterior guardada de $img."; exit 1; }
    docker tag "$img:anterior" "$img:prod"
  done
  subir
  esperar_saudavel || { erro "mesmo a versão anterior não subiu. Veja: sudo docker compose -f $DEPLOY/docker-compose.yml logs --tail 100"; exit 1; }
  echo "$(date '+%F %T') VOLTOU para a versão anterior" >> "$LOG"
  verde "Voltou para a versão anterior e está funcionando."
  amarelo "Se a atualização mudou o banco, a versão antiga pode estranhar. O backup feito antes está em $BKDIR."
}

case "${1:-}" in
  --status) status; exit 0 ;;
  --voltar) voltar; exit 0 ;;
  ""|-h|--help) sed -n '2,10p' "$0"; exit 0 ;;
esac
TAG_BACK="$1"; TAG_FRONT="${2:-}"
[[ -n "$TAG_FRONT" ]] || { erro "informe as duas tags: sudo bash $0 <TAG_BACK> <TAG_FRONT>"; exit 1; }

passo "1/6 Backup antes de atualizar"
[[ "$(saude lfccc-db-1)" == healthy ]] || { erro "o banco não está rodando. Suba o sistema antes de atualizar."; exit 1; }
bash scripts/backup-now.sh
mkdir -p "$BKDIR"
TS=$(date +%Y%m%d-%H%M%S)
ULTIMO=$(docker run --rm -v lfccc_db_backups:/b alpine sh -c 'ls -1t /b/vitrine_*.sql.gz | head -1')
docker run --rm -v lfccc_db_backups:/b -v "$BKDIR":/d alpine cp "$ULTIMO" "/d/banco-$TS.sql.gz"
docker run --rm -v lfccc_uploads_data:/u -v "$BKDIR":/d alpine tar czf "/d/fotos-$TS.tar.gz" -C /u .
cp .env "$BKDIR/env-$TS"; chmod 600 "$BKDIR/env-$TS"
# guarda só os 10 backups de atualização mais recentes de cada tipo
for p in banco fotos env; do ls -1t "$BKDIR"/$p-* 2>/dev/null | tail -n +11 | xargs -r rm -f; done
verde "Backup salvo em $BKDIR (banco-$TS.sql.gz e fotos-$TS.tar.gz)."

passo "2/6 Atualizando os arquivos de implantação (git, branch $BRANCH)"
if ! git -C "$REPO" diff --quiet; then
  git -C "$REPO" diff > "$BKDIR/alteracoes-locais-$TS.patch"
  amarelo "Havia alterações locais no repositório. Guardei em $BKDIR/alteracoes-locais-$TS.patch."
fi
git -C "$REPO" fetch --quiet origin "$BRANCH"
git -C "$REPO" checkout --quiet -B "$BRANCH" "origin/$BRANCH"
git -C "$REPO" reset --quiet --hard "origin/$BRANCH"
# proteção para versões antigas do compose com '(ex.: ' que quebra o YAML
sed -i 's/(ex\.: /(ex. /' docker-compose.yml
dc config --quiet
verde "Arquivos em $(git -C "$REPO" rev-parse --short HEAD)."

passo "3/6 Baixando as imagens novas (back $TAG_BACK, front $TAG_FRONT)"
baixar() { docker pull -q "$BACK_IMG:$TAG_BACK" && docker pull -q "$FRONT_IMG:$TAG_FRONT"; }
if ! baixar; then
  amarelo "O GitHub pediu login (ou a tag não existe). Cole um token do GitHub com permissão read:packages."
  read -rsp "Token: " TOKEN; echo
  echo "$TOKEN" | docker login ghcr.io -u "$GHCR_USER" --password-stdin >/dev/null
  unset TOKEN
  baixar || { erro "não consegui baixar as imagens. Confira se as tags $TAG_BACK e $TAG_FRONT existem no GHCR."; exit 1; }
fi

passo "4/6 Guardando a versão atual para poder voltar"
for img in "$BACK_IMG" "$FRONT_IMG"; do
  docker image inspect "$img:prod" >/dev/null 2>&1 && docker tag "$img:prod" "$img:anterior"
done
docker tag "$BACK_IMG:$TAG_BACK" "$BACK_IMG:prod"
docker tag "$FRONT_IMG:$TAG_FRONT" "$FRONT_IMG:prod"

passo "5/6 Subindo a versão nova (migração do banco roda sozinha)"
subir
if ! esperar_saudavel; then
  dc logs --tail 40 migrate api || true
  amarelo "Voltando automaticamente para a versão anterior..."
  echo "$(date '+%F %T') FALHOU back=$TAG_BACK front=$TAG_FRONT" >> "$LOG"
  voltar
  exit 1
fi

passo "6/6 Conferindo"
curl -fsS -o /dev/null http://127.0.0.1/ && verde "Página inicial respondendo."
echo "$(date '+%F %T') back=$TAG_BACK front=$TAG_FRONT repo=$(git -C "$REPO" rev-parse --short HEAD) backup=$TS" >> "$LOG"
docker image prune -f >/dev/null || true
status
verde "Atualizado. Se algo estiver estranho: sudo bash $0 --voltar"
