#!/usr/bin/env python3
"""mass_mailing/jobs/pilote.py — pilote de chauffe des campagnes routées (Camille, 26/11/2026).

« Je ne peux pas surveiller chaque campagne à la main. La croissance doit être exponentielle tant
que c'est sain, et c'est le système qui décide où envoyer. » Hall U Need A (23-26/11) : 10 mails
par vague pendant deux jours, parce que :
  1. les ouvertures Sweego n'étaient jamais classées (ni IP ni logiciel lus) : chaque grosse
     messagerie finissait en SONDE dès 50 livrés et n'en sortait jamais (corrigé dans placement) ;
  2. l'équilibre bornait les messageries saines sur une réserve gonflée par celles en sonde
     (corrigé dans routage.vague) ;
  3. rien ne faisait monter le volume d'une vague à l'autre : seul le débit appris bougeait, une
     fois par jour.

Deux rôles, appelés par routage.vague AVANT chaque vague, pour chaque messagerie :

  CONTRÔLEUR  juger()          fonction PURE — ce qui s'est passé depuis la dernière décision :
              VERT   sain                         → on accélère
              ORANGE alerte faible (freinage du fournisseur, rebonds 2-3 %) → on tient
              ROUGE  plainte nouvelle, rebonds > 3 % → on recule
              SONDE  spam probable (jobs/placement) → 2 mails par vague pour mesurer
              STOP   spam persistant (SONDE_MAX livrés en sonde sans un seul signal)
                     → messagerie retirée de la campagne, alerte ; seul un humain la réintègre.
  PRODUCTEUR  palier_suivant() fonction PURE — mails par vague pour cette messagerie :
              VERT ×CROISSANCE (à partir de ce qui est vraiment parti), ORANGE =, ROUGE ×RECUL,
              SONDE 2, STOP 0. Tant que la boîte de réception n'est pas PROUVÉE (placement
              « boîte probable »), le palier ne dépasse pas PALIER_SANS_PREUVE : on n'accélère
              franchement que quand de vraies personnes lisent.

Le volume final reste borné par la capacité (débit/h et plafond du jour de jobs/capacite, qui
montent d'un jour à l'autre) et par la part max par domaine (routage.plafond_domaine).
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from infra import pg  # noqa: E402
from jobs import capacite, placement  # noqa: E402

DEPART = 5                  # mails par messagerie à la première vague (ou en sortie de sonde)
CROISSANCE = 1.5            # ×1,5 par vague saine : 5, 8, 12, 18, 27, 41, 62, 93…
RECUL = 0.5
SONDE = 2
PALIER_SANS_PREUVE = 25     # plafond du palier tant que la boîte de réception n'est pas prouvée
SONDE_MAX = 60              # livrés en sonde sans aucun signal → STOP
REBONDS_ROUGE = 0.03
REBONDS_ORANGE = 0.02
MIN_POUR_TAUX = 20          # sous 20 envois, un taux de rebond ne veut rien dire
VERT, ORANGE, ROUGE, EN_SONDE, STOP = "vert", "orange", "rouge", "sonde", "stop"

SCHEMA = """
CREATE TABLE IF NOT EXISTS routage_paliers (
    campaign_id   UUID        NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    groupe        TEXT        NOT NULL,
    palier        INT         NOT NULL,
    verdict       TEXT        NOT NULL,
    motif         TEXT,
    plaintes_vues INT         NOT NULL DEFAULT 0,
    maj           TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (campaign_id, groupe)
)
"""


# ── Contrôleur ───────────────────────────────────────────────────────────────

def juger(placement_etat: str | None, envoyes: int, rebonds: int, nouvelles_plaintes: int, frein: bool,
          sonde_livres: int = 0, sonde_signaux: int = 0) -> tuple[str, str]:
    """Fonction PURE. envoyes / rebonds : messagerie, campagne, 48 dernières heures (rebonds DÉFINITIFS).
    nouvelles_plaintes : plaintes jamais encore jugées. frein : le fournisseur a freiné (4xx, report)
    depuis la dernière décision. sonde_* : livrés et signaux (ouverture humaine, Apple, clic) depuis
    l'entrée en spam probable."""
    taux = rebonds / envoyes if envoyes else 0.0
    if nouvelles_plaintes:
        return ROUGE, f"{nouvelles_plaintes} nouvelle(s) plainte(s)"
    if envoyes >= MIN_POUR_TAUX and taux > REBONDS_ROUGE:
        return ROUGE, f"rebonds définitifs {taux:.1%} sur {envoyes} envois (48 h)"
    if placement_etat == placement.SPAM:
        if sonde_livres >= SONDE_MAX and sonde_signaux == 0:
            return STOP, f"spam persistant : 0 signal sur {sonde_livres} mails livrés en sonde"
        return EN_SONDE, f"spam probable — sonde : {sonde_signaux} signal(aux) sur {sonde_livres} livrés"
    if frein:
        return ORANGE, "le fournisseur a freiné (réponses 4xx ou reports)"
    if envoyes >= MIN_POUR_TAUX and taux > REBONDS_ORANGE:
        return ORANGE, f"rebonds définitifs {taux:.1%} sur {envoyes} envois (48 h)"
    return VERT, f"sain : rebonds {taux:.1%} sur {envoyes} envois (48 h), aucune plainte, aucun freinage"


# ── Producteur ───────────────────────────────────────────────────────────────

def palier_suivant(palier: int | None, parti: int | None, verdict: str, avant: str | None,
                   boite_prouvee: bool) -> int:
    """Fonction PURE. palier : décision précédente (None = première vague) ; parti : mails vraiment
    partis à la dernière vague de cette messagerie ; avant : verdict précédent."""
    if verdict == STOP:
        return 0
    if verdict == EN_SONDE:
        return SONDE
    if verdict == ROUGE:
        return max(SONDE, int((palier or DEPART) * RECUL))
    if palier is None or avant in (EN_SONDE, STOP):
        return DEPART                      # première vague, ou sortie de sonde : on repart petit
    if verdict == ORANGE:
        return palier
    # VERT : on accélère à partir de ce qui est réellement parti (une vague bornée par la capacité ou
    # par la réserve ne doit pas faire grimper un palier fictif).
    base = palier if parti is None else max(min(palier, parti), DEPART)
    nouveau = max(base + 1, math.ceil(base * CROISSANCE))
    return nouveau if boite_prouvee else min(nouveau, max(PALIER_SANS_PREUVE, palier))


# ── Mesures (base) ───────────────────────────────────────────────────────────

def _mesures(campaign_id: str, identite: str) -> dict[str, dict]:
    """Par messagerie, pour CETTE campagne : envois et rebonds définitifs sur 48 h, plaintes au total,
    derniers partis, livrés et signaux depuis l'entrée en spam probable."""
    entree = {x["groupe"]: x["at"] for x in pg.lignes(
        "SELECT groupe, at FROM placement_etats WHERE identite = %(i)s AND etat = %(e)s", {"i": identite, "e": placement.SPAM})}
    signaux = placement.verdicts_ouverture(identite, min(entree.values()) if entree else None)
    out: dict[str, dict] = {}
    for x in pg.lignes("""
        SELECT r.id, split_part(r.email_normalized, '@', 2) AS d, r.submitted_at, r.delivered_at,
               r.submitted_at > now() - interval '48 hours' AS recent,
               r.send_status = 'bounced' AND COALESCE(r.bounce_type, '') !~* '^(transient|undetermined)' AS rebond,
               r.complained_at IS NOT NULL AS plainte,
               EXISTS (SELECT 1 FROM clicks k WHERE k.recipient_id = r.id AND k.verdict = 'humain' AND k.type_lien = 'contenu') AS clic
          FROM recipients r WHERE r.campaign_id = %(c)s AND r.submitted_at IS NOT NULL""", {"c": campaign_id}):
        g = capacite.groupe_de(x["d"])
        s = out.setdefault(g, {"envoyes": 0, "rebonds": 0, "plaintes": 0, "sonde_livres": 0, "sonde_signaux": 0})
        s["envoyes"] += int(x["recent"])
        s["rebonds"] += int(x["recent"] and x["rebond"])
        s["plaintes"] += int(x["plainte"])
        if g in entree and x["delivered_at"] and x["delivered_at"] >= entree[g]:
            s["sonde_livres"] += 1
            s["sonde_signaux"] += int(x["clic"] or signaux.get(x["id"]) in ("humain", "apple"))
    for x in pg.lignes("""SELECT DISTINCT ON (groupe) groupe, volume FROM routage_vagues
                           WHERE campaign_id = %(c)s ORDER BY groupe, numero DESC""", {"c": campaign_id}):
        out.setdefault(x["groupe"], {"envoyes": 0, "rebonds": 0, "plaintes": 0, "sonde_livres": 0, "sonde_signaux": 0})
        out[x["groupe"]]["parti"] = x["volume"]
    return out


def _freins(identite: str, depuis: dict[str, object]) -> set[str]:
    """Messageries que le fournisseur a freinées (jobs/capacite : réduire / suspendre) depuis la
    dernière décision du pilote (6 h si aucune)."""
    out = set()
    for x in pg.lignes("""SELECT cle, max(at) AS at FROM capacite_decisions
                           WHERE cle LIKE %(p)s AND decision IN ('reduire', 'suspendre') AND at > now() - interval '6 hours'
                           GROUP BY cle""", {"p": "%|" + identite + "|market|%"}):
        g = x["cle"].rsplit("|", 1)[-1]
        if depuis.get(g) is None or x["at"] > depuis[g]:
            out.add(g)
    return out


def piloter(campaign_id: str, identite: str, placements: dict[str, dict], groupes: list[str]) -> dict[str, dict]:
    """Contrôle puis production, pour chaque messagerie de la réserve. Écrit la décision, journalise
    chaque changement de verdict. Renvoie {groupe: {palier, verdict, motif}}."""
    from jobs import envoi
    pg.ecrire(SCHEMA)
    avant = {x["groupe"]: x for x in pg.lignes("SELECT * FROM routage_paliers WHERE campaign_id = %(c)s", {"c": campaign_id})}
    mes = _mesures(campaign_id, identite)
    freins = _freins(identite, {g: x["maj"] for g, x in avant.items()})
    out = {}
    for g in groupes:
        m = mes.get(g) or {"envoyes": 0, "rebonds": 0, "plaintes": 0, "sonde_livres": 0, "sonde_signaux": 0}
        a = avant.get(g) or {}
        etat_pl = (placements.get(g) or {}).get("etat")
        nouvelles = max(0, m["plaintes"] - int(a.get("plaintes_vues") or 0))
        verdict, motif = juger(etat_pl, m["envoyes"], m["rebonds"], nouvelles, g in freins, m["sonde_livres"], m["sonde_signaux"])
        palier = palier_suivant(a.get("palier"), m.get("parti"), verdict, a.get("verdict"), etat_pl == placement.BOITE)
        pg.ecrire("""INSERT INTO routage_paliers (campaign_id, groupe, palier, verdict, motif, plaintes_vues, maj)
                     VALUES (%(c)s, %(g)s, %(p)s, %(v)s, %(m)s, %(pl)s, now())
                     ON CONFLICT (campaign_id, groupe) DO UPDATE SET palier = EXCLUDED.palier, verdict = EXCLUDED.verdict,
                            motif = EXCLUDED.motif, plaintes_vues = EXCLUDED.plaintes_vues, maj = now()""",
                  {"c": campaign_id, "g": g, "p": palier, "v": verdict, "m": motif, "pl": m["plaintes"]})
        if verdict != a.get("verdict"):
            with pg.connexion() as cur:
                envoi._audit(cur, campaign_id, "worker", "routage", "routage.pilote",
                             f"{capacite.NOMS.get(g, g)} : {verdict.upper()} — {motif} → {palier} mail(s) par vague")
        out[g] = {"palier": palier, "verdict": verdict, "motif": motif}
    return out
