#!/usr/bin/env bash
# sauvegarde_genesis_ui.sh — enregistre chaque nuit l'interface Mass Email (genesis-ui) et la
# pousse sur GitHub (Ikkicream/genesis-ui, privé). Créé le 14/12/2026 : jusque-là l'interface
# n'avait aucune copie hors serveur et 113 modifications jamais enregistrées depuis le 31/08.
# Cron autoblog, 22:10. Un échec de poussée laisse un drapeau ET envoie une alerte Gotify
# (et Telegram) : au 14/12/2026, aucun script ne lisait le drapeau de sauvegarde_hors_machine.sh.
set -uo pipefail
UI=/home/autoblog/genesis-ui
DRAPEAU=/home/autoblog/genesis/logs/ECHEC_sauvegarde_genesis_ui
cd "$UI" || exit 1
horo() { date -u '+%F %T'; }
git add -A
if ! git diff --cached --quiet; then
  git commit -q -m "auto: sauvegarde quotidienne $(date -u +%F)" && echo "[$(horo)] commit $(git rev-parse --short HEAD)"
fi
if git push -q origin main 2>/tmp/push_genesis_ui.err; then
  rm -f "$DRAPEAU"; echo "[$(horo)] poussé ($(git rev-parse --short HEAD))"
else
  cp /tmp/push_genesis_ui.err "$DRAPEAU"
  /usr/local/bin/alerte-gotify "Sauvegarde de l'interface Mass Email en échec" "Poussée vers GitHub (Ikkicream/genesis-ui) refusée : $(head -c 300 /tmp/push_genesis_ui.err). Drapeau : $DRAPEAU" 8
  T=$(grep -E '^TELEGRAM_BOT_TOKEN=' /home/autoblog/genesis/.env | cut -d= -f2- | tr -d "'\""); C=$(grep -E '^TELEGRAM_CHAT_ID=' /home/autoblog/genesis/.env | cut -d= -f2- | tr -d "'\"")
  [ -n "$T" ] && [ -n "$C" ] && curl -s -m 10 -o /dev/null "https://api.telegram.org/bot$T/sendMessage" --data-urlencode "chat_id=$C" --data-urlencode "text=⚠️ Sauvegarde de l'interface Mass Email vers GitHub en échec : $(head -c 200 /tmp/push_genesis_ui.err)"
  echo "[$(horo)] ÉCHEC de la poussée : $(head -c 300 /tmp/push_genesis_ui.err)"; exit 1
fi
