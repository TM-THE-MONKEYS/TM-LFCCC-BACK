#!/usr/bin/env bash
# Instalação do LFCCC (Vitrine) numa VM Ubuntu 24.04 limpa.
# Uso (na VM, como usuário com sudo):
#   bash instalar-lfccc.sh
# O script pergunta o que precisa. Pode ser rodado de novo sem estragar nada:
# ele não sobrescreve o .env existente nem apaga dados.
set -euo pipefail

# ── Versões (confirmar antes de rodar) ─────────────────────────────────────
BACK_TAG="${BACK_TAG:-aa7b174}"      # imagem ghcr.io/tm-the-monkeys/tm-lfccc-back
FRONT_TAG="${FRONT_TAG:-1559a38}"    # imagem ghcr.io/tm-the-monkeys/tm-lfccc-front
BACK_REPO="https://github.com/TM-THE-MONKEYS/TM-LFCCC-BACK.git"
BACK_BRANCH="chore/prod-readiness"
BASE=/opt/lfccc
DEPLOY="$BASE/TM-LFCCC-BACK/deploy"
REG=ghcr.io/tm-the-monkeys

passo() { echo; echo "==> $*"; }

[[ "$(id -u)" -eq 0 ]] && { echo "Rode como usuário normal (com sudo), não como root."; exit 1; }
grep -qi ubuntu /etc/os-release || { echo "Este script é para Ubuntu."; exit 1; }

passo "1/8 Pacotes do sistema e Docker"
sudo apt-get update -y
sudo apt-get install -y docker.io docker-compose-v2 git curl openssl
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
DOCKER="sudo docker"   # evita precisar relogar nesta execução

passo "2/8 Fuso horário e firewall"
sudo timedatectl set-timezone America/Sao_Paulo
if grep -qi microsoft /proc/version; then
  echo "WSL detectado: o firewall é o do Windows (configurado pelo preparar-host-wsl.ps1)."
else
  sudo ufw allow OpenSSH >/dev/null
  sudo ufw allow 80/tcp >/dev/null
  sudo ufw --force enable >/dev/null
  sudo ufw status | head -5
fi

passo "3/8 Código do pacote de deploy"
sudo mkdir -p "$BASE" && sudo chown "$USER":"$USER" "$BASE"
if [[ ! -d "$BASE/TM-LFCCC-BACK/.git" ]]; then
  git clone "$BACK_REPO" "$BASE/TM-LFCCC-BACK"
fi
git -C "$BASE/TM-LFCCC-BACK" fetch origin "$BACK_BRANCH"
git -C "$BASE/TM-LFCCC-BACK" checkout "$BACK_BRANCH"
git -C "$BASE/TM-LFCCC-BACK" pull --ff-only
chmod +x "$DEPLOY"/scripts/*.sh

passo "4/8 Arquivo .env"
IP_SUGERIDO="$(hostname -I | awk '{print $1}')"
if [[ ! -f "$DEPLOY/.env" ]]; then
  read -rp "IP fixo desta VM na rede do cliente [$IP_SUGERIDO]: " IP
  IP="${IP:-$IP_SUGERIDO}"
  read -rp "Hostname extra para acessar (ex.: bazar.local) ou Enter para nenhum: " HOSTX
  read -rp "E-mail do admin inicial [admin@vitrine.local]: " ADMIN_EMAIL
  ADMIN_EMAIL="${ADMIN_EMAIL:-admin@vitrine.local}"
  PG_PASS="$(openssl rand -hex 24)"
  JWT="$(openssl rand -hex 48)"
  ADMIN_PASS="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-16)"
  HOSTS="$IP,127.0.0.1"; ORIGINS="http://$IP"
  if [[ -n "${HOSTX:-}" ]]; then HOSTS="$IP,$HOSTX,127.0.0.1"; ORIGINS="http://$IP,http://$HOSTX"; fi
  cp "$DEPLOY/.env.prod.example" "$DEPLOY/.env"
  sed -i \
    -e "s|^APP_TAG=.*|APP_TAG=prod|" \
    -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$PG_PASS|" \
    -e "s|^JWT_SECRET=.*|JWT_SECRET=$JWT|" \
    -e "s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=$ADMIN_PASS|" \
    -e "s|^ADMIN_EMAIL=.*|ADMIN_EMAIL=$ADMIN_EMAIL|" \
    -e "s|^ALLOWED_HOSTS=.*|ALLOWED_HOSTS=$HOSTS|" \
    -e "s|^CORS_ORIGINS=.*|CORS_ORIGINS=$ORIGINS|" \
    "$DEPLOY/.env"
  MEM_MB=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
  if (( MEM_MB < 3000 )); then
    sed -i -e "s|^WEB_CONCURRENCY=.*|WEB_CONCURRENCY=1|" "$DEPLOY/.env"
    echo "  Pouca memória (${MEM_MB} MB): API com 1 worker."
  fi
  chmod 600 "$DEPLOY/.env"
  echo
  echo "  Senha do admin ($ADMIN_EMAIL): $ADMIN_PASS"
  echo "  ANOTE AGORA no gerenciador de senhas. Ela também fica em $DEPLOY/.env"
  read -rp "  Enter para continuar..." _
else
  echo ".env já existe — mantido."
fi

passo "5/8 Imagens (GHCR)"
echo "Se as imagens forem privadas, informe um usuário GitHub e um token só com read:packages."
read -rp "Usuário GitHub (Enter para pular o login): " GHU
if [[ -n "$GHU" ]]; then
  read -rsp "Token (não aparece na tela): " GHT; echo
  echo "$GHT" | $DOCKER login ghcr.io -u "$GHU" --password-stdin
  unset GHT
fi
$DOCKER pull postgres:16.16-alpine
$DOCKER pull alpine:latest
$DOCKER pull "$REG/tm-lfccc-back:$BACK_TAG"
$DOCKER pull "$REG/tm-lfccc-front:$FRONT_TAG"
# O compose usa um único APP_TAG para back e front; as tags reais são diferentes.
# Marcamos as duas imagens localmente como :prod e usamos APP_TAG=prod.
$DOCKER tag "$REG/tm-lfccc-back:$BACK_TAG"  "$REG/tm-lfccc-back:prod"
$DOCKER tag "$REG/tm-lfccc-front:$FRONT_TAG" "$REG/tm-lfccc-front:prod"
echo "$BACK_TAG $FRONT_TAG $(date -Iseconds)" >> "$BASE/versoes-instaladas.log"

passo "6/8 Subindo (migrations + api + front + backup do banco)"
cd "$DEPLOY"
$DOCKER compose -f docker-compose.yml up -d --remove-orphans --pull never
echo "Aguardando a API ficar saudável..."
for i in $(seq 1 40); do
  st="$($DOCKER inspect -f '{{.State.Health.Status}}' lfccc-api-1 2>/dev/null || true)"
  [[ "$st" == "healthy" ]] && break
  sleep 5
done
$DOCKER compose -f docker-compose.yml ps

passo "7/8 Admin inicial"
set -a; source "$DEPLOY/.env"; set +a
$DOCKER compose -f docker-compose.yml exec -T api python -m app.cli create-admin \
  --email "$ADMIN_EMAIL" --password "$ADMIN_PASSWORD" || echo "(admin já existia ou falhou — ver logs)"

passo "8/8 Backup externo (opcional)"
cat > "$BASE/backup-externo.sh" <<'BKP'
#!/usr/bin/env bash
# Copia o último dump do banco, as fotos dos produtos e o .env para $DEST.
set -euo pipefail
DEST="${DEST:-/mnt/backup-lfccc}"
mountpoint -q "$DEST" || [[ -d "$DEST" ]] || { echo "DEST $DEST indisponível"; exit 1; }
DIA=$(date +%F)
cd /opt/lfccc/TM-LFCCC-BACK/deploy
docker compose -f docker-compose.yml run --rm --entrypoint /bin/sh db-backup -c '
  ts=$(date -u +%Y%m%dT%H%M%SZ); f=/backups/vitrine_${ts}.sql.gz
  pg_dump -h db -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl | gzip -c > "$f.tmp" && mv "$f.tmp" "$f"'
mkdir -p "$DEST/$DIA"
docker run --rm -v lfccc_db_backups:/b:ro -v "$DEST/$DIA":/out alpine \
  sh -c 'cp "$(ls -t /b/vitrine_*.sql.gz | head -1)" /out/'
docker run --rm -v lfccc_uploads_data:/u:ro -v "$DEST/$DIA":/out alpine tar czf /out/uploads.tar.gz -C /u .
cp .env "$DEST/$DIA/env.bak"; chmod 600 "$DEST/$DIA/env.bak"
find "$DEST" -maxdepth 1 -type d -name '20*' -mtime +30 ! -name '*-01' -exec rm -rf {} +
find "$DEST" -maxdepth 1 -type d -name '20*-01' -mtime +365 -exec rm -rf {} +
echo "backup ok em $DEST/$DIA"
BKP
chmod +x "$BASE/backup-externo.sh"
echo "Script criado: $BASE/backup-externo.sh"
echo "Quando a pasta externa estiver montada em /mnt/backup-lfccc, agende com:"
echo "  (crontab -l 2>/dev/null; echo '0 23 * * * /opt/lfccc/backup-externo.sh >> /opt/lfccc/backup.log 2>&1') | crontab -"

echo
echo "Pronto. Abra http://$(grep ^CORS_ORIGINS "$DEPLOY/.env" | cut -d= -f2 | cut -d, -f1 | sed 's|http://||')/ de outro computador da rede."
echo "Teste final: sudo reboot e confirme que tudo volta sozinho."
