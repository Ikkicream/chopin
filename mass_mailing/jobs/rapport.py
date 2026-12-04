#!/usr/bin/env python3
"""mass_mailing/jobs/rapport.py — rapport final d'une campagne (02/12/2026).

Camille : « à la fin de la campagne les statistiques doivent indiquer Partis / pas partis,
avec un rapport final à envoyer au client en page publique, avec le rapport de synthèse de
la campagne et toutes les informations ».

- `calculer(cid)` : chaque adresse fournie est rangée dans UNE case — partie, ou pas partie
  avec sa raison (écartée à la vérification, restée en file quand l'offre a expiré…). Les
  chiffres d'engagement viennent de `bilan_campagnes.mesurer` (ouvertures HUMAINES, clics
  sans les robots), pour que le client lise les mêmes chiffres que nous.
- `page(r)` : la page publique, autonome (CSS en ligne, aucun script externe), imprimable.
  Uniquement des totaux : aucune adresse email n'y figure.
- Lien signé par espace (même clé que la désinscription), préfixe propre « mm-rapport » :
  le lien « version en ligne » d'une campagne n'ouvre pas son rapport, et inversement.

Lecture seule.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html as h
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from infra import clients, desinscription, pg  # noqa: E402
from jobs import bilan_campagnes, envoi  # noqa: E402

PARIS = ZoneInfo("Europe/Paris")
CHEMIN = "/api/public/mass-mailing/rapport"

# Raison d'exclusion (eligibility_reason, sinon validation_status) → libellé client.
RAISONS = {
    "invalid": "Adresse invalide (la boîte n'existe pas)",
    "risky": "Adresse jugée risquée à la vérification",
    "disposable": "Adresse jetable",
    "unknown": "Adresse impossible à vérifier",
    "role": "Adresse générique (contact@, info@…)",
    "hors_cible_b2c": "Adresse professionnelle, hors cible d'une campagne grand public",
    "hors_cible_b2b": "Adresse personnelle, hors cible d'une campagne professionnelle",
    "suppressed": "Déjà désinscrite, ou en échec lors d'un envoi précédent",
    "envoye_en_test": "Déjà reçu lors de l'envoi test",
    "duplicate": "Doublon dans la liste",
}
WEBMAILS = {"gmail": "Gmail", "microsoft": "Outlook / Hotmail", "microsoft_pro": "Microsoft 365 (pro)",
            "orange": "Orange", "yahoo": "Yahoo", "sfr": "SFR", "laposte": "La Poste", "free": "Free",
            "icloud": "iCloud", "bouygues": "Bouygues", "gmx": "GMX", "google_pro": "Google Workspace (pro)",
            "ovh": "OVH", "passerelle": "Filtres de sécurité d'entreprise", "autres": "Autres"}


# ── Lien public signé ────────────────────────────────────────────────────────
def _signe(campaign_id: str) -> str:
    mac = hmac.new(desinscription._secret(), f"mm-rapport:{campaign_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:12]).decode().rstrip("=")


def url_publique(campaign_id: str) -> str:
    return (f"{desinscription.BASE_PUBLIQUE}{CHEMIN}?c={campaign_id}.{_signe(str(campaign_id))}"
            f"{desinscription.param_espace()}")


def lire_jeton(c: str) -> str | None:
    try:
        cid, sig = (c or "").rsplit(".", 1)
    except ValueError:
        return None
    return cid if hmac.compare_digest(sig, _signe(cid)) else None


# ── Calcul ───────────────────────────────────────────────────────────────────
def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def _jour(t) -> str | None:
    return t.astimezone(PARIS).strftime("%d/%m/%Y") if t else None


def _fin(c: dict) -> dict:
    """Comment la campagne s'est arrêtée — c'est aussi la raison des adresses restées en file."""
    st, motif = c["status"], (c.get("cancellation_reason") or "")
    if st == "cancelled" and motif.startswith("offre expirée"):
        return {"code": "offre_expiree", "libelle": "Arrêtée : fin de l'offre",
                "file": f"Offre terminée le {c['offre_fin']:%d/%m/%Y} avant leur tour d'envoi"}
    if st == "cancelled":
        return {"code": "stoppee", "libelle": "Stoppée avant la fin",
                "file": f"Campagne stoppée le {_jour(c.get('stoppee_le')) or '—'} avant leur tour d'envoi"}
    if st in ("completed", "completed_with_warnings"):
        return {"code": "terminee", "libelle": "Terminée", "file": "Restées en attente à la fin de l'envoi"}
    if st == "archived":
        return {"code": "archivee", "libelle": "Archivée", "file": "Restées en attente à l'archivage"}
    return {"code": "en_cours", "libelle": "En cours", "file": "En attente d'envoi (campagne en cours)"}


def calculer(campaign_id: str) -> dict:
    """Le rapport complet, dans l'espace COURANT (pg.espace posé par l'appelant)."""
    c = pg.ligne("SELECT * FROM campaigns WHERE id = %(c)s", {"c": campaign_id})
    if not c:
        raise LookupError("campagne introuvable")
    fin = _fin(c)

    filtre = "AND (target_version_id = %(t)s OR submitted_at IS NOT NULL)" if c["target_version_id"] else ""
    lignes = pg.lignes(f"""
        SELECT (submitted_at IS NOT NULL OR send_status IN ('submitted','delivered','bounced')) AS parti,
               import_status, validation_status, eligibility_status, eligibility_reason, send_status,
               count(*) AS n
          FROM recipients WHERE campaign_id = %(c)s {filtre}
         GROUP BY 1, 2, 3, 4, 5, 6""", {"c": campaign_id, "t": c["target_version_id"]})

    partis, pas_partis = 0, {}
    for x in lignes:
        n = int(x["n"])
        if x["parti"]:
            partis += n
            continue
        if x["import_status"] and x["import_status"] != "imported":
            cle, lib = f"import:{x['import_status']}", "Ligne rejetée à l'import (adresse mal formée ou doublon)"
        elif x["eligibility_status"] == "excluded":
            r = x["eligibility_reason"] or x["validation_status"] or "autre"
            cle, lib = r, RAISONS.get(r, f"Écartée à la vérification ({r})")
        elif x["send_status"] == "queued":
            cle, lib = "file", fin["file"]
        elif x["send_status"] == "failed":
            cle, lib = "failed", "Refusée par le service d'envoi"
        elif x["send_status"] == "skipped":
            cle, lib = "skipped", "Écartée au moment de l'envoi"
        else:
            cle, lib = "attente", "Vérification non terminée"
        a = pas_partis.setdefault(cle, {"cle": cle, "libelle": lib, "n": 0})
        a["n"] += n
    pas = sorted(pas_partis.values(), key=lambda a: -a["n"])
    n_pas = sum(a["n"] for a in pas)
    fournies = partis + n_pas

    m = bilan_campagnes.mesurer(campaign_id)
    livres = int(m.get("livres") or 0)
    # `clics_humains` de mesurer compte aussi le lien de désinscription : ici, seuls les clics
    # vers le CONTENU (ce que le client appelle un clic) — vu sur Zylio Syndics, 4 « clics » dont 2 désinscriptions.
    clics_contenu = int(pg.valeur("""SELECT count(DISTINCT recipient_id) FROM clicks
                                      WHERE campaign_id = %(c)s AND verdict = 'humain'
                                        AND url NOT LIKE '%%/mass-mailing/desinscription%%'
                                        AND url NOT LIKE '%%/mass-mailing/vue%%'""", {"c": campaign_id}) or 0)
    liens = []
    for k in pg.lignes("""SELECT url, count(DISTINCT recipient_id) AS n FROM clicks
                           WHERE campaign_id = %(c)s AND verdict = 'humain'
                             AND url NOT LIKE '%%/mass-mailing/desinscription%%'
                             AND url NOT LIKE '%%/mass-mailing/vue%%'
                           GROUP BY 1 ORDER BY 2 DESC""", {"c": campaign_id}):
        u = urlsplit(k["url"])
        propre = f"{u.netloc}{u.path}".rstrip("/") or k["url"]
        deja = next((l for l in liens if l["lien"] == propre), None)
        if deja:
            deja["n"] += int(k["n"])
        else:
            liens.append({"lien": propre, "n": int(k["n"])})
    liens.sort(key=lambda l: -l["n"])

    profil = pg.ligne("""SELECT * FROM sender_profiles WHERE id = COALESCE(%(p)s,
                           (SELECT id FROM sender_profiles WHERE is_default AND active LIMIT 1))""",
                      {"p": c["sender_profile_id"]})
    exp = envoi.expediteur(c, profil) if profil or c.get("from_local") else None
    client = None
    if pg.schema_courant() != pg.SCHEMA:
        client = next((x["nom"] for x in clients.lister() if x["schema_pg"] == pg.schema_courant()), None)

    debut = c.get("started_at")
    arret = c.get("completed_at") or c.get("stoppee_le")
    r = {
        "campagne": {"id": str(c["id"]), "nom": c["internal_name"], "objet": c["subject"],
                     "preheader": c.get("preheader"), "statut": c["status"], "fin": fin,
                     "offre_fin": c["offre_fin"].isoformat() if c.get("offre_fin") else None,
                     "debut": debut.isoformat() if debut else None, "arret": arret.isoformat() if arret else None,
                     "duree_jours": (arret - debut).days + 1 if debut and arret else None,
                     "expediteur": ({"nom": exp.get("from_name"), "email": m.get("expediteur") or exp.get("from_email")}
                                    if exp else {"nom": None, "email": m.get("expediteur")}),
                     "client": client},
        "fournies": fournies, "partis": partis, "pas_partis": n_pas, "pas_partis_detail": pas,
        "resultats": {
            "livres": livres, "rebonds_definitifs": int(m.get("hard") or 0), "rebonds_temporaires": int(m.get("soft") or 0),
            "ouverts_humains": int(m.get("ouverts_humains") or 0), "ouverts_surs": int(m.get("ouverts_surs") or 0),
            "ouverts_apple": int(m.get("ouverts_apple") or 0), "ouverts_brut": int(m.get("ouverts_brut") or 0),
            "clics_humains": clics_contenu, "desinscrits": int(m.get("desinscrits") or 0),
            "plaintes": int(m.get("plaintes") or 0),
        },
        "liens": liens[:15],
        "par_messagerie": [{"groupe": g, "libelle": WEBMAILS.get(g, g), **a} for g, a in (m.get("par_webmail") or {}).items()],
        "genere_le": datetime.now(timezone.utc).isoformat(),
    }
    r["taux"] = {"partis": _pct(partis, fournies), "livres": _pct(livres, partis),
                 "ouverts": _pct(r["resultats"]["ouverts_humains"], livres),
                 "clics": _pct(r["resultats"]["clics_humains"], livres),
                 "clics_par_ouverture": _pct(r["resultats"]["clics_humains"], r["resultats"]["ouverts_humains"]),
                 "desinscrits": _pct(r["resultats"]["desinscrits"], livres),
                 "plaintes": _pct(r["resultats"]["plaintes"], livres)}
    r["synthese"] = _synthese(r)
    return r


def _nf(n) -> str:
    return f"{int(n):,}".replace(",", " ")


def _p(x) -> str:
    return "—" if x is None else f"{x:.1f}".replace(".", ",") + " %"


def _pl(n: int, un: str, plusieurs: str | None = None) -> str:
    return f"{_nf(n)} {un if int(n) <= 1 else (plusieurs or un + 's')}"


def _synthese(r: dict) -> list[str]:
    c, res, t = r["campagne"], r["resultats"], r["taux"]
    s = [f"Sur {_pl(r['fournies'], 'adresse fournie', 'adresses fournies')}, {_nf(r['partis'])} "
         f"{'a' if r['partis'] <= 1 else 'ont'} reçu l'email ({_p(t['partis'])}) et {_nf(r['pas_partis'])} "
         f"{'ne l’a' if r['pas_partis'] <= 1 else 'ne l’ont'} pas reçu."]
    if r["pas_partis_detail"]:
        a = r["pas_partis_detail"][0]
        s.append(f"Première raison des non-envois : {a['libelle'][0].lower() + a['libelle'][1:]} ({_pl(a['n'], 'adresse')}).")
    if r["partis"]:
        s.append(f"{_pl(res['livres'], 'email livré', 'emails livrés')} ({_p(t['livres'])} des envois), avec "
                 f"{_pl(res['rebonds_definitifs'], 'rebond définitif', 'rebonds définitifs')} et "
                 f"{_pl(res['plaintes'], 'plainte', 'plaintes')} pour spam.")
        s.append(f"{_pl(res['ouverts_humains'], 'personne a', 'personnes ont')} réellement ouvert le message "
                 f"({_p(t['ouverts'])} des emails livrés) et {_pl(res['clics_humains'], 'a cliqué', 'ont cliqué')} "
                 f"sur un lien ({_p(t['clics'])}).")
    if r["liens"]:
        s.append(f"Lien le plus cliqué : {r['liens'][0]['lien']} ({_pl(r['liens'][0]['n'], 'personne')}).")
    if c["fin"]["code"] == "offre_expiree":
        s.append(f"La campagne s'est arrêtée à la fin de l'offre ({c['offre_fin'][8:10]}/{c['offre_fin'][5:7]}/{c['offre_fin'][:4]}) : "
                 "aucun email n'est parti après cette date.")
    elif c["fin"]["code"] == "en_cours":
        s.append("La campagne est encore en cours : ces chiffres évolueront.")
    return s


# ── Page publique ────────────────────────────────────────────────────────────
_CSS = """
:root{--fond:#f6f7f9;--carte:#fff;--texte:#14171c;--doux:#5d6673;--trait:#e3e6eb;--accent:#4f46e5;--ok:#0f8a5f;--non:#b4452c;--barre-non:#e9b8aa}
@media (prefers-color-scheme:dark){:root{--fond:#0f1115;--carte:#171a21;--texte:#eceff4;--doux:#9aa3b2;--trait:#272b35;--accent:#8b85ff;--ok:#3ccf91;--non:#f08b70;--barre-non:#6b3528}}
*{box-sizing:border-box}body{margin:0;background:var(--fond);color:var(--texte);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif}
main{max-width:920px;margin:0 auto;padding:32px 16px 48px}
.sur{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--doux);margin:0 0 6px}
h1{font-size:26px;line-height:1.25;margin:0 0 6px}h2{font-size:17px;margin:0 0 12px}
.meta{color:var(--doux);font-size:14px;margin:0}.meta b{color:var(--texte);font-weight:600}
.badge{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600;background:var(--trait);color:var(--texte);vertical-align:middle;margin-left:6px}
.carte{background:var(--carte);border:1px solid var(--trait);border-radius:12px;padding:20px;margin-top:16px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;margin-top:20px}
.kpi{background:var(--carte);border:1px solid var(--trait);border-radius:12px;padding:14px}
.kpi span{display:block;font-size:12px;color:var(--doux)}.kpi b{display:block;font-size:24px;font-variant-numeric:tabular-nums;margin-top:2px}
.kpi small{color:var(--doux);font-size:12px}.kpi.ok b{color:var(--ok)}.kpi.non b{color:var(--non)}
ul.syn{margin:0;padding-left:18px}ul.syn li{margin:4px 0}
.barre{display:flex;height:14px;border-radius:7px;overflow:hidden;background:var(--barre-non);margin:6px 0 10px}
.barre i{display:block;background:var(--ok)}
.leg{display:flex;gap:18px;flex-wrap:wrap;font-size:13px;color:var(--doux)}.leg b{color:var(--texte)}
table{width:100%;border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
th{text-align:left;font-weight:600;color:var(--doux);font-size:12px;border-bottom:1px solid var(--trait);padding:6px 8px}
td{border-bottom:1px solid var(--trait);padding:8px}td.n,th.n{text-align:right;white-space:nowrap}
tr:last-child td{border-bottom:0}.lien{word-break:break-all}
.note{font-size:12px;color:var(--doux);margin-top:10px}
.pied{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:24px;font-size:12px;color:var(--doux)}
button{font:inherit;font-size:13px;border:1px solid var(--trait);background:var(--carte);color:var(--texte);border-radius:8px;padding:6px 12px;cursor:pointer}
@media print{body{background:#fff}button{display:none}.carte,.kpi{break-inside:avoid}}
"""


def page(r: dict) -> str:
    c, res, t = r["campagne"], r["resultats"], r["taux"]
    e = lambda x: h.escape(str(x)) if x is not None else "—"  # noqa: E731
    jour = lambda iso: (datetime.fromisoformat(iso).astimezone(PARIS).strftime("%d/%m/%Y") if iso else "—")  # noqa: E731
    exp = c["expediteur"] or {}
    periode = f"du {jour(c['debut'])} au {jour(c['arret'])}" if c["arret"] else (f"depuis le {jour(c['debut'])}" if c["debut"] else "pas encore partie")
    part = (100 * r["partis"] / r["fournies"]) if r["fournies"] else 0

    kpis = [("Adresses fournies", _nf(r["fournies"]), "", ""),
            ("Parties", _nf(r["partis"]), _p(t["partis"]), "ok"),
            ("Pas parties", _nf(r["pas_partis"]), _p(None if t["partis"] is None else 100 - t["partis"]), "non"),
            ("Livrées", _nf(res["livres"]), _p(t["livres"]) + " des envois", ""),
            ("Ouvertures réelles", _nf(res["ouverts_humains"]), _p(t["ouverts"]) + " des livrés", ""),
            ("Clics réels", _nf(res["clics_humains"]), _p(t["clics"]) + " des livrés", "")]
    html_kpis = "".join(f'<div class="kpi {cl}"><span>{e(a)}</span><b>{v}</b><small>{e(s)}</small></div>' for a, v, s, cl in kpis)

    lignes_pas = "".join(f'<tr><td>{e(a["libelle"])}</td><td class="n">{_nf(a["n"])}</td>'
                         f'<td class="n">{_p(_pct(a["n"], r["fournies"]))}</td></tr>' for a in r["pas_partis_detail"]) \
        or '<tr><td colspan="3">Toutes les adresses sont parties.</td></tr>'

    resultats = [("Emails livrés", res["livres"], t["livres"], "des envois"),
                 ("Rebonds définitifs (adresse inexistante)", res["rebonds_definitifs"], _pct(res["rebonds_definitifs"], r["partis"]), "des envois"),
                 ("Rebonds temporaires (boîte pleine, serveur indisponible)", res["rebonds_temporaires"], _pct(res["rebonds_temporaires"], r["partis"]), "des envois"),
                 ("Ouvertures réelles", res["ouverts_humains"], t["ouverts"], "des livrés"),
                 ("Clics réels", res["clics_humains"], t["clics"], "des livrés"),
                 ("Désinscriptions", res["desinscrits"], t["desinscrits"], "des livrés"),
                 ("Plaintes pour spam", res["plaintes"], t["plaintes"], "des livrés")]
    lignes_res = "".join(f'<tr><td>{e(a)}</td><td class="n">{_nf(n)}</td><td class="n">{_p(p)} <span style="color:var(--doux)">{e(s)}</span></td></tr>'
                         for a, n, p, s in resultats)

    bloc_liens = ""
    if r["liens"]:
        bloc_liens = ('<section class="carte"><h2>Liens cliqués</h2><table><tr><th>Lien</th><th class="n">Personnes</th></tr>'
                      + "".join(f'<tr><td class="lien">{e(l["lien"])}</td><td class="n">{_nf(l["n"])}</td></tr>' for l in r["liens"])
                      + '</table><p class="note">Une personne qui clique plusieurs fois sur le même lien compte une fois. Les clics automatiques des filtres de sécurité sont exclus.</p></section>')
    bloc_mess = ""
    if r["par_messagerie"]:
        bloc_mess = ('<section class="carte"><h2>Par messagerie</h2><table><tr><th>Messagerie</th><th class="n">Envoyés</th>'
                     '<th class="n">Livrés</th><th class="n">Ouvertures réelles</th></tr>'
                     + "".join(f'<tr><td>{e(x["libelle"])}</td><td class="n">{_nf(x["envoyes"])}</td><td class="n">{_nf(x["livres"])}</td>'
                               f'<td class="n">{_nf(x["ouverts_humains"])} <span style="color:var(--doux)">({_p(x.get("taux_humain"))})</span></td></tr>'
                               for x in r["par_messagerie"])
                     + "</table></section>")

    offre = (f' · offre valable jusqu\'au <b>{c["offre_fin"][8:10]}/{c["offre_fin"][5:7]}/{c["offre_fin"][:4]}</b>' if c["offre_fin"] else "")
    pour = f'<p class="sur">Rapport de campagne{" · " + e(c["client"]) if c["client"] else ""}</p>'
    return f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>Rapport · {e(c["nom"])}</title><style>{_CSS}</style></head><body><main>
{pour}
<h1>{e(c["nom"])} <span class="badge">{e(c["fin"]["libelle"])}</span></h1>
<p class="meta">Objet : <b>« {e(c["objet"])} »</b></p>
<p class="meta">Expéditeur : <b>{e(exp.get("nom") or "")}</b> {e(exp.get("email") or "")} · Envoi {e(periode)}{offre}</p>

<div class="kpis">{html_kpis}</div>

<section class="carte"><h2>Synthèse</h2><ul class="syn">{"".join(f"<li>{e(x)}</li>" for x in r["synthese"])}</ul></section>

<section class="carte"><h2>Parties / pas parties</h2>
<div class="barre" role="img" aria-label="{part:.0f} % des adresses sont parties"><i style="width:{part:.2f}%"></i></div>
<div class="leg"><span>Parties : <b>{_nf(r["partis"])}</b></span><span>Pas parties : <b>{_nf(r["pas_partis"])}</b></span></div>
<table style="margin-top:14px"><tr><th>Pourquoi ces adresses ne sont pas parties</th><th class="n">Adresses</th><th class="n">Part</th></tr>{lignes_pas}</table>
<p class="note">Avant l'envoi, chaque adresse est vérifiée : celles qui n'existent pas ou risquent de nuire à la réputation de l'expéditeur sont écartées.</p></section>

<section class="carte"><h2>Résultats des emails partis</h2>
<table><tr><th>Indicateur</th><th class="n">Nombre</th><th class="n">Taux</th></tr>{lignes_res}</table>
<p class="note">Ouvertures réelles : ouvertures au moins 60 secondes après la livraison, sans celles des antivirus qui ouvrent les messages automatiquement.
Elles comprennent {_nf(res["ouverts_apple"])} ouverture(s) depuis Apple Mail, qui précharge parfois les messages ; {_nf(res["ouverts_surs"])} sont certaines.
Ouvertures brutes, robots compris : {_nf(res["ouverts_brut"])}.</p></section>
{bloc_liens}
{bloc_mess}
<div class="pied"><span>Rapport établi le {datetime.now(PARIS).strftime("%d/%m/%Y à %H:%M")} · Mass Email</span>
<button type="button" onclick="window.print()">Imprimer / PDF</button></div>
</main></body></html>"""
