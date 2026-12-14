#!/usr/bin/env bash
# sauvegarde_mass_email_api.sh — veille de nuit de Mass Email (cron autoblog, 22:20).
# Depuis la bascule du 14/12/2026 (phase 1), genesis/mass_mailing est une copie de travail de
# Ikkicream/mass-email-api : le code ne va plus de la production vers GitHub, il va de `main`
# vers la production par scripts/deployer_mass_email.sh. Ce script ne copie donc plus rien, il :
#  1. alerte si quelqu'un a modifié la production à la main (le déploiement refuserait) ;
#  2. signale un `main` fusionné mais pas encore déployé ;
#  3. passe la recette sur `main` et lance son test de fumée.
set -uo pipefail
PROD=/home/autoblog/genesis/mass_mailing
RECETTE=/home/autoblog/recette-mass-email
DEPOT=$RECETTE/mass_mailing
horo() { date -u '+%F %T'; }
alerte() { /usr/local/bin/alerte-gotify "Mass Email : veille de nuit" "$1" "${2:-8}"; echo "[$(horo)] ALERTE : $1"; }

cd "$PROD" || { alerte "dossier $PROD absent"; exit 1; }
SALE=$(git status --porcelain | head -c 300)
[ -z "$SALE" ] || alerte "modifications faites à la main en production (à passer par une PR, sinon le déploiement refuse) : $SALE"
git fetch -q origin main 2>/dev/null || alerte "git fetch impossible depuis la production"
EN_RETARD=$(git rev-list --count HEAD..origin/main 2>/dev/null || echo 0)
[ "$EN_RETARD" = 0 ] || alerte "$EN_RETARD commit(s) fusionné(s) sur main pas encore en production : bash scripts/deployer_mass_email.sh api" 5

# Isolement des clients en production (14/12/2026) : chaque client qui doit avoir son rôle
# (clients.role_auto) est sondé par une VRAIE lecture sous le compte partagé, qui doit être refusée.
PG_PROD=$(sed -n 's/^PG_DSN=//p' /home/autoblog/genesis/.env | tr -d "\"'")
for S in $(psql "$PG_PROD" -Atc "SELECT schema_pg FROM mass_mailing.clients WHERE role_auto ORDER BY id"); do
  [[ "$S" =~ ^mmc_[a-z][a-z0-9_]{1,40}$ ]] || continue
  if psql "$PG_PROD" -Atc "SELECT 1 FROM $S.campaigns LIMIT 1" >/dev/null 2>/tmp/mea_sonde.err; then
    alerte "ISOLEMENT PERDU : le compte partagé lit $S alors que ce client doit avoir son rôle. Réactiver par activer_role_client.sh" 9
  elif ! grep -q "permission denied" /tmp/mea_sonde.err; then
    alerte "sonde d'isolement de $S impossible : $(head -c 200 /tmp/mea_sonde.err)" 7
  else
    echo "[$(horo)] $S isolé (lecture du compte partagé refusée)"
  fi
done

cd "$DEPOT" || { alerte "dossier $DEPOT absent"; exit 1; }
if [ "$(git rev-parse --abbrev-ref HEAD)" = main ]; then
  git pull -q --ff-only origin main 2>/tmp/mea_pull.err || alerte "recette : git pull $(head -c 200 /tmp/mea_pull.err)"
else
  echo "[$(horo)] recette laissée sur la branche $(git rev-parse --abbrev-ref HEAD) (essai en cours)"
fi
pm2 restart mass-mailing-api-recette mass-mailing-worker-recette >/dev/null 2>&1; sleep 6
cd "$RECETTE" && python3 mass_mailing/recette/fumee.py >/tmp/mea_fumee.log 2>&1 \
  || { alerte "test de fumée de la recette en échec : $(grep ÉCHEC /tmp/mea_fumee.log | head -c 300)"; exit 1; }
# Phase 1, étape 5 : intrusion et cloisonnement chaque nuit, worker de recette arrêté pendant le test.
pm2 stop mass-mailing-worker-recette >/dev/null 2>&1
python3 mass_mailing/recette/intrusion.py >/tmp/mea_cloison.log 2>&1 \
  && python3 mass_mailing/recette/cloisonnement.py --json /tmp/mea_cloison.json >>/tmp/mea_cloison.log 2>&1
RC=$?
pm2 start mass-mailing-worker-recette >/dev/null 2>&1
[ $RC = 0 ] || { alerte "CLOISONNEMENT de la recette en échec : $(grep -E 'ÉCHEC|FUITE|ÉCRIT|ROMPU' /tmp/mea_cloison.log | head -c 300)" 9; exit 1; }
# La date affichée au client ne vaut que pour le code qui tourne en production.
[ "$(git -C "$PROD" rev-parse HEAD)" = "$(git -C "$DEPOT" rev-parse HEAD)" ] \
  && cp /tmp/mea_cloison.json /home/autoblog/genesis/data/mass_mailing/cloisonnement.json
# Phase 6 (15/12/2026) : banc d'envoi complet (1, 10, 100, 1 000 destinataires) vers le routeur simulé.
python3 mass_mailing/recette/banc.py 1 10 100 1000 --json /tmp/mea_banc.json >/tmp/mea_banc.log 2>&1 \
  || { alerte "BANC D'ENVOI de la recette en échec : $(grep 'ÉCHEC' /tmp/mea_banc.log | head -c 300)" 8; exit 1; }
cp /tmp/mea_banc.json /home/autoblog/genesis/data/mass_mailing/banc.json
echo "[$(horo)] production $(git -C "$PROD" rev-parse --short HEAD), recette verte et cloisonnée ($(git -C "$DEPOT" rev-parse --short HEAD))"
