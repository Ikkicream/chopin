# Genesis — Outil interne d'automatisation multi-sites (LCR + MKD + futurs)

> **🏷️ Noms produit (Camille) :** ce dépôt `genesis` (backend) = **BigMatch** · le dépôt `genesis-ui` (UI cold email, `api.cheffer.email`) = **Cheffer**. Les noms `genesis`/`genesis-ui` ne sont QUE des noms de code historiques — **NE PAS renommer les dossiers** (chemins câblés en dur : crontab, PM2, .env, nginx, ~/.ssh). Parler de BigMatch / Cheffer.

> **Pas un SaaS** : outil INTERNE pour les marques de Camille (LCR, MKD…), pas un service vendu à des clients. L'architecture est *SaaS-ready* (multi-tenant, onboarding, auth/rôles) mais n'est pas commercialisée. 1 seul user en base : Camille (superadmin).

> **⚠️ AVANT TOUTE CHOSE : lire `STATE.md` à la racine du projet.**
> Source de vérité "où on en est". À mettre à jour AVANT chaque fin de session.
> Ne jamais répondre à un 'on reprend' / 'salut' / 'hello' sans l'avoir lu d'abord.

> **Doc archi complète** : `ARCHITECTURE.md` à la racine. Pool contacts mutualisé, dual-write, sectors centralisés, sécu AES — tout y est.

---

## Ce projet
Outil interne d'automatisation **multi-canal** (cold email B2B + masse) pour les marques de Camille (LCR, MKD, futurs). Pipeline complet : Serper → email_validator → Mailnjoy → DeepSeek qualifier → canaux d'envoi (Emelia warmup, Sweego masse, Maildoso à venir) + webhooks retours → CRM (pool mutualisé). Agent de délivrabilité contrôlant la cadence + hub de campagnes unifié.

Stack : FastAPI + DuckDB côté serveur, Next.js 16 + shadcn v4 + Tailwind v4 côté UI.

---

## Les 2 sites actuels
- **LCR** — leclientroi.com (Emdash CMS) — SMS marketing local
- **MKD** — mkdgroupe.com (WordPress) — B2B data marketing, RGPD, RCS

Onboarding 16 steps prêt pour ajouter d'autres sites (`/onboarding`).

---

## Architecture data — POOL MUTUALISÉ

**Source de vérité contacts** : `data/contacts.duckdb` (2 tables) :
- `contacts` (master, PK email unique). Champs identité/contact + `sectors` (JSON), `postal_code`/`dept_code`/`region_code`, `email_score`, `job_title`/`civility`/`job_function` (ajoutés 2026-05-25 pour l'import CSV)
- `contact_site_history` (relation N-N par site, état + history)

**Entrées dans le pool** : scrape Serper · formulaires Tally · webhook Emelia · **import CSV** (`/site/[code]/acquisition`, source `manual`). Import = 2 phases `analyze` (détection séparateur/charset + mapping colonnes + matching secteur DeepSeek + dédup) → `commit` (SSE, upsert batché). Détails : `scripts/csv_import_backend.py`, ARCHITECTURE.md.

**Cooldowns** : 30j cross-site / 7j re-push même site. Blacklist globale (UNSUBSCRIBE/BOUNCE depuis n'importe quel site = bloqué partout).

**Dual-write actif** sur 5 maillons (toute écriture alimente pool + legacy en parallèle) : webhook Emelia + push Emelia + Tally sync + emelia_to_crm cron + scrape Serper.

DBs annexes :
- `data/god_mode.duckdb` : scrappe_pending, email_senders, emelia_events, god_mode_settings/state/logs/templates, accounts, site_credentials (AES Fernet), `sectors` (source de vérité dynamique des secteurs, plafond 30)
- `data/auth.duckdb` : users, sessions, login_logs
- `data/contacts.duckdb` : pool mutualisé
- `data/crm/{lcr,mkd}.duckdb` : LEGACY, RO 30j puis drop

---

## Sécurité credentials

Clés API site-specific chiffrées AES Fernet dans `site_credentials`. Master key : `data/.master_key` (chmod 600 autoblog).

Disaster recovery : copie locale Mac à `~/.ssh/genesis-master-key` + README. Backup cron quotidien dans `backups/.master_key.bak`.

---

## Pages UI (sidebar Genesis)

| Section | Page | URL |
|---|---|---|
| Stratégie | Analyse SEO, Stratégie SEO, Agents IA | /site/[code]/seo /seo-strategy /agents |
| Contenu | Articles | /site/[code]/articles |
| **Commercial** | Vision (KPI+funnel+warmup) | /site/[code]/vision |
| | Scrapper (Serper multi-sect+région→ville) | /site/[code]/scrapper |
| | Acquisition (pool, Source+Secteur, **import CSV** drag&drop) | /site/[code]/acquisition |
| | Templates (vars Emelia natives) | /site/[code]/templates |
| | Campagnes (wizard 4 steps) | /site/[code]/campaigns |
| Admin | Setup & API | /site/[code]/setup |
| Global admin | Vue, Coûts, Logs système, Sécurité | /view /costs /admin/logs /security |
| | Onboarding 16 steps | /onboarding |

---

## Listes centralisées (1 source de vérité)

**Secteurs (dynamiques, DB-backed, plafond 30)** :
- Source de vérité runtime : table `sectors` dans `data/god_mode.duckdb` (seed 16 + `autre`, + secteurs créés à l'import CSV). API : `GET /api/sectors`. Helpers : `god_mode_backend.list_sectors()`/`add_sector()`.
- `scripts/god_mode_backend.py:SECTORS_GOD_MODE` = sous-liste **scrapable** (Serper) uniquement (les secteurs importés ne sont pas scrapés).
- UI : seed/fallback `genesis-ui/src/lib/sectors.ts` + hook dynamique `lib/use-sectors.ts` (merge avec `/api/sectors`).
- → seed à ajouter : modifier `SECTOR_SEED` (backend) + `SECTORS` (UI). Les secteurs d'import se créent seuls (cap 30).

**Honeypot RGPD/legal** : `scripts/email_validator.py:HONEYPOT_TERMS` (drop avant scrappe_pending). +21 substrings RGPD/CNIL/legal/compliance.

**Variables templates Emelia** (utiliser ces vars natives, JAMAIS les vieilles versions snake_case) :
- `{{firstName}}`, `{{lastName}}` (pas `{{first_name}}`/`{{last_name}}`)
- `{{field1}}` = société (pas `{{company}}`)
- `{{field2}}` = ville (pas `{{city}}`)
- `{{field3}}` = dept, `{{field4}}` = website
- `{{UNSUBSCRIBE_LINK}}` injecté auto par Emelia

---

## Crons actifs

```
30 6 * * 1-5    workflow_runner.py            # scrape + push prospects
 0 6 * * *      ahrefs_daily.py               # metrics
 0 6 1 * *      ahrefs_monthly_audit.py       # audit complet
 0 7 * * 1      seo_strategy_agent.py
 0 8 * * 1,4    brief_agent.py
 0 10 * * 3     content_agent.py --site lcr
 0 10 * * 4     content_agent.py --site mkd
 0 10 * * *     linkedin_agent.py
 0 19 * * *     emelia_to_crm.py
 0 6 * * 1      weekly_report.py
10 * * * *      tally_to_prm.py
 0 21 * * *     backup.sh
```

---

## Règles dev

- **Toujours** mettre à jour STATE.md en fin de session
- **Toujours** logger les coûts via `cost_tracker.track()`
- **Budget Ahrefs** : gate dans `ahrefs_daily.py` (warn 70%, block 90%, reserve 500u)
- **Warmup sender** obligatoire : config dans `email_senders`, garde-fou dans `push_prospect()`. Plan A par défaut (10→100/30j conservateur)
- **Templates** : éditer via UI `/site/[code]/templates` (lecture seule depuis Emelia côté API)
- **Cooldowns** respectés automatiquement par `pick_for_campaign()`
- **Aucun code SQL direct** dans api.py — passer par les backends (acquisition_backend, contacts_pool_backend, etc.)
- **Tailwind 4** : utiliser les selectors `data-[attribute=value]` (PAS `data-attribute`)
- **API Emelia** : lire `docs/emelia-api.md` AVANT tout appel Emelia (endpoints verifies ✅/❌, pieges : trim firstName, PATCH settings inexistant, fenetre reelle 8h-17h, GraphQL pour settings/contacts/remove)

---

## Spécifications (`specs/`)

- `contacts-model.md` — schéma pool mutualisé + règles métier
- `onboarding-checklist.md` — 16 steps détaillés
- `campaigns-spec.md` — wizard 4 steps + algo pioche SQL
- `warmup-plan.md` — Plan A conservateur (10→100) vs Plan B agressif (36→10000)
- `workflow-prospection.md` — pipeline Serper→Mailnjoy→Emelia
- `seo-playbook.md` — Ahrefs tiers + budget gate

---

## Commandes utiles

```bash
# Services PM2
sudo -u autoblog pm2 list
sudo -u autoblog pm2 restart genesis-dashboard genesis-ui

# Backup manuel
sudo -u autoblog bash /home/autoblog/genesis/scripts/backup.sh

# Pool stats live
duckdb data/contacts.duckdb "SELECT primary_source, COUNT(*) FROM contacts GROUP BY 1"

# Logs scrapes
duckdb data/god_mode.duckdb "SELECT created_at, action, resource_id, success FROM god_mode_logs ORDER BY created_at DESC LIMIT 20"

# Master key disaster recovery
scp ~/.ssh/genesis-master-key genesis:/home/autoblog/genesis/data/.master_key
```

---

## Domaines / endpoints

- UI production : https://api.cheffer.email/
- API FastAPI : port 8080 (PM2 `genesis-dashboard`)
- UI Next.js : port 3100 (PM2 `genesis-ui`)
- Webhook Emelia : `https://api.cheffer.email/api/emelia/webhook?token=...`
- SSH : `ssh genesis` (alias dans `~/.ssh/config`)

---

## Budgets opérationnels

- Anthropic (Claude) : ~$10/semaine max
- Ahrefs : 10k unités/mois (audit complet ~700u/site, daily ~100u total)
- Serper : illimité tant que crédits restent (vérif live via UI Scrapper)
- Mailnjoy : 1 crédit/check, à recharger via UI
- DeepSeek : usage rédaction articles + qualifier sectoriel

## Mass Email (depuis le 14/12/2026)

`mass_mailing/` n'est plus suivi par ce dépôt : c'est une copie de `Ikkicream/mass-email-api`. On n'y
modifie rien à la main, on passe par une PR puis `scripts/deployer_mass_email.sh api`.
Voir `mass_mailing/CLAUDE.md`.
