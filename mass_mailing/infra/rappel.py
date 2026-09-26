#!/usr/bin/env python3
"""mass_mailing/infra/rappel.py — la page de rappel (consentement) d'une campagne.

Demande de Camille (2026-09-26), sur le modèle de la page de consentement SMS de
LeClientRoi (app.leclientroi.com/sms/c/…) :

    lien du mail → page « Souhaitez-vous être recontacté ? » (logo de la newsletter,
    téléphone, case de consentement) → Oui : demande horodatée + email au responsable
    du call center → dans tous les cas, redirection vers le lien d'origine.

Ce qui fait preuve pour la CNIL :
- chaque version du formulaire est FIGÉE (table `formulaires_rappel`) et reste
  consultable publiquement, même après modification des réglages ;
- chaque réponse (table `rappels`) garde la version lue, le texte exact de la case
  cochée, l'heure du serveur, l'IP et le navigateur.

Le lien du mail porte un jeton signé (campagne, destinataire, lien d'origine) : on ne
peut ni fabriquer un faux lien, ni rediriger vers un site choisi par un tiers.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html as _h
import json
import re
from urllib.parse import urlparse

from . import desinscription

CHEMIN = "/api/public/mass-mailing/rappel"
CHEMIN_FORMULAIRE = "/api/public/mass-mailing/rappel/formulaire"

TEXTE_CONSENTEMENT = ("J'accepte d'être recontacté(e) par téléphone et que mes informations "
                      "soient transmises à {annonceur}.")


# ── Réglages ─────────────────────────────────────────────────────────────────

def extraire_logo(html_str: str) -> str | None:
    """Le logo principal de la newsletter : la première image hébergée en ligne, hors
    pixels de suivi (1×1) et hors bandeau « voir la version en ligne »."""
    for m in re.finditer(r'(?is)<img\b[^>]*>', html_str or ""):
        balise = m.group(0)
        src = re.search(r'(?is)\bsrc=["\']([^"\']+)["\']', balise)
        if not src or not src.group(1).lower().startswith(("http://", "https://")):
            continue
        if re.search(r'(?is)\b(width|height)=["\']?1(px)?["\'\s>]', balise):
            continue
        return src.group(1)
    return None


def premier_lien(html_str: str) -> str | None:
    """Le premier lien de contenu : la redirection par défaut quand un lien n'en a pas."""
    for u in re.findall(r'(?is)<a\b[^>]*\bhref=["\']([^"\']+)["\']', html_str or ""):
        if _a_envelopper(u, ""):
            return u
    return None


def config_par_defaut(c: dict, html_str: str) -> dict:
    annonceur = (c.get("from_name") or "").strip()
    return {
        "actif": False,
        "annonceur": annonceur,
        "logo": extraire_logo(html_str),
        "question": "Souhaitez-vous être recontacté ?",
        "message": f"Un conseiller vous rappelle pour confirmer votre téléphone et réserver un essai ou une démonstration.",
        "bouton_oui": "Oui, être rappelé(e)",
        "bouton_non": "Non, accéder au site",
        "redirection": premier_lien(html_str) or "",
        "email_responsable": "",
        "politique_url": "https://leclientroi.com/legal/confidentialite",
        "cgu_url": "https://leclientroi.com/legal/cgu",
        "contact_rgpd": (c.get("reply_to") or "").strip() or "contact@leclientroi.com",
        "conservation": "3 ans à compter de votre demande",
    }


CHAMPS_TEXTE = ("annonceur", "logo", "question", "message", "bouton_oui", "bouton_non",
                "redirection", "email_responsable", "politique_url", "cgu_url",
                "contact_rgpd", "conservation")


def nettoyer_config(brut: dict, base: dict) -> dict:
    """Garde les seuls champs connus ; les URL doivent être http(s)."""
    out = dict(base)
    out["actif"] = bool(brut.get("actif", base.get("actif")))
    for k in CHAMPS_TEXTE:
        if k in brut:
            out[k] = str(brut.get(k) or "").strip()[:1000]
    for k in ("logo", "redirection", "politique_url", "cgu_url"):
        if out.get(k) and not out[k].lower().startswith(("http://", "https://")):
            raise ValueError(f"{k} : une adresse http(s) est attendue")
    if out.get("email_responsable") and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", out["email_responsable"]):
        raise ValueError("email du responsable invalide")
    if out["actif"]:
        manque = [k for k in ("annonceur", "redirection", "email_responsable") if not out.get(k)]
        if manque:
            raise ValueError("pour activer la page, renseignez : " + ", ".join(manque))
    return out


def texte_consentement(config: dict) -> str:
    return TEXTE_CONSENTEMENT.format(annonceur=config.get("annonceur") or "l'annonceur")


def empreinte(config: dict) -> str:
    utile = {k: config.get(k) for k in CHAMPS_TEXTE if k != "email_responsable"}
    return hashlib.sha256(json.dumps(utile, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


# ── Jetons et liens ──────────────────────────────────────────────────────────

def _signe(charge: str) -> str:
    mac = hmac.new(desinscription._secret(), f"mm-rappel:{charge}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:16]).decode().rstrip("=")


def jeton(campaign_id: str, recipient_id: int, destination: str) -> str:
    charge = base64.urlsafe_b64encode(json.dumps([str(campaign_id), int(recipient_id), destination],
                                                 separators=(",", ":")).encode()).decode().rstrip("=")
    return f"{charge}.{_signe(charge)}"


def lire_jeton(t: str) -> tuple[str, int, str] | None:
    try:
        charge, sig = (t or "").rsplit(".", 1)
        if not hmac.compare_digest(sig, _signe(charge)):
            return None
        cid, rid, dest = json.loads(base64.urlsafe_b64decode(charge + "=" * (-len(charge) % 4)))
        return str(cid), int(rid), str(dest)
    except Exception:  # noqa: BLE001 — jeton abîmé = lien invalide
        return None


def url(campaign_id: str, recipient_id: int, destination: str) -> str:
    return f"{desinscription.BASE_PUBLIQUE}{CHEMIN}?t={jeton(campaign_id, recipient_id, destination)}"


def _a_envelopper(href: str, balise: str) -> bool:
    h = (href or "").strip()
    if not h.lower().startswith(("http://", "https://")):
        return False                      # mailto:, tel:, #, vide
    if h.startswith(desinscription.BASE_PUBLIQUE):
        return False                      # désinscription, miroir, piège : nos propres liens
    if re.search(r'(?i)data-url-type=["\']unsub', balise):
        return False
    return True


def envelopper_liens(html_str: str, campaign_id: str, recipient_id: int, defaut: str = "") -> str:
    """Chaque lien de contenu passe par la page de rappel, qui renvoie ensuite vers lui.
    Les liens vides (« # », sans adresse) — les boutons « Réservez un essai » laissés
    sans cible dans la newsletter — mènent aussi à la page, puis vers `defaut`."""
    def remplacer(m: re.Match) -> str:
        balise = m.group(0)
        href = re.search(r'(?is)\bhref=(["\'])(.*?)\1', balise)
        if not href:
            return balise
        cible = _h.unescape(href.group(2)).strip()
        if defaut and cible in ("", "#") and not re.search(r'(?i)data-url-type=["\']unsub', balise):
            cible = defaut
        elif not _a_envelopper(cible, balise):
            return balise
        nouveau = _h.escape(url(campaign_id, recipient_id, cible), quote=True)
        return balise[:href.start(2)] + nouveau + balise[href.end(2):]
    return re.sub(r'(?is)<a\b[^>]*>', remplacer, html_str or "")


# ── Téléphone ────────────────────────────────────────────────────────────────

def normaliser_telephone(brut: str) -> str | None:
    """Numéro français (06…, +33 6…) ou international (+XX…, 8 à 15 chiffres)."""
    s = re.sub(r"[\s.\-()]", "", brut or "")
    if re.fullmatch(r"0[1-9]\d{8}", s):
        return "+33" + s[1:]
    if re.fullmatch(r"(\+|00)33[1-9]\d{8}", s):
        return "+33" + s[-9:]
    if re.fullmatch(r"(\+|00)[1-9]\d{7,14}", s):
        return "+" + s.lstrip("+").removeprefix("00")
    return None


# ── La page ──────────────────────────────────────────────────────────────────

_CSS = """
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:#7629BC;font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#111}
.cadre{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:32px 16px}
.carte{width:100%;max-width:576px}
.haut{background:#fff;border-radius:24px 24px 0 0;padding:16px 32px;text-align:center}
.haut img{height:70px;max-width:100%;object-fit:contain}
.milieu{position:relative;overflow:hidden;background:#0C134F;color:#fff;padding:32px 24px;text-align:center}
.rond1,.rond2{position:absolute;border:2px solid #fff;border-radius:50%;opacity:.1;pointer-events:none}
.rond1{top:-128px;right:-128px;width:256px;height:256px}.rond2{bottom:-96px;left:-96px;width:192px;height:192px}
.dedans{position:relative;z-index:1}
h1{font-size:24px;margin:0 0 8px}.sous{color:#d1d5db;font-size:14px;margin:0 0 24px}
.bloc{text-align:left;font-size:14px;color:#e5e7eb;border:1px solid rgba(255,255,255,.2);background:rgba(255,255,255,.1);border-radius:16px;padding:16px;margin-bottom:24px}
.bloc ul{margin:12px 0 0;padding:0;list-style:none}.bloc li{margin:8px 0}.oui{color:#6ee7b7;font-weight:600}
.dest{display:inline-block;max-width:100%;overflow-wrap:anywhere;margin-top:8px;padding:8px 12px;border-radius:8px;background:rgba(196,181,253,.16);color:#e9d5ff;font-weight:600}
form{text-align:left}label.champ{display:block;font-size:13px;color:#e5e7eb;margin:0 0 6px}
input[type=tel],input[type=email]{width:100%;padding:12px 14px;border-radius:12px;border:1px solid rgba(255,255,255,.3);background:#fff;color:#111;font-size:16px}
input:focus-visible,button:focus-visible,a:focus-visible{outline:3px solid #F9DB3F;outline-offset:2px}
.groupe{margin-bottom:16px}.lu{font-size:14px;color:#fff;overflow-wrap:anywhere}
.case{display:flex;gap:12px;align-items:flex-start;font-size:13px;color:#d1d5db;cursor:pointer}.case input{margin-top:2px;width:18px;height:18px;flex:none}
details{border-top:1px solid rgba(255,255,255,.2);margin-top:16px;padding-top:12px;font-size:12px;color:#d1d5db}summary{cursor:pointer;text-decoration:underline}
details p{margin:8px 0}details a{color:#e9d5ff}
.boutons{display:flex;flex-direction:column;gap:12px;padding-top:16px}@media(min-width:640px){.boutons{flex-direction:row}.boutons>*{flex:1}}
.b{display:block;width:100%;padding:12px 16px;border-radius:12px;font-weight:600;font-size:14px;text-align:center;text-decoration:none;cursor:pointer;border:0}
.b-oui{background:#F6136E;color:#fff;box-shadow:0 10px 15px -3px rgba(0,0,0,.2)}.b-non{background:rgba(255,255,255,.1);border:1px solid rgba(255,255,255,.3);color:#fff}
.erreur{background:#fee2e2;color:#991b1b;border-radius:12px;padding:10px 12px;font-size:13px;margin-bottom:16px;text-align:left}
.bas{background:#fff;border-radius:0 0 24px 24px;padding:20px 32px;text-align:center;border-top:1px solid #f3f4f6}
.bas p{margin:0}.bas .n{font-weight:600;font-size:14px;color:#1f2937}.bas .l{font-size:12px;color:#9ca3af;margin-top:4px}.bas a{color:#9ca3af}
.archive{background:#F9DB3F;color:#111;font-size:13px;padding:10px 16px;text-align:center;border-radius:12px;margin-bottom:12px}
"""


def rendre_page(config: dict, *, t: str = "", email: str = "", destination: str = "",
                erreur: str = "", telephone: str = "", archive: str = "") -> str:
    """La page, en HTML autonome (aucune ressource externe hormis le logo)."""
    e = lambda x: _h.escape(str(x or ""), quote=True)  # noqa: E731
    annonceur = e(config.get("annonceur"))
    dest = destination or config.get("redirection") or ""
    logo = f'<img src="{e(config.get("logo"))}" alt="Logo de {annonceur}">' if config.get("logo") else f'<p class="n">{annonceur}</p>'
    lecture = bool(archive)
    champ_email = (f'<div class="groupe"><span class="champ" style="font-size:13px;color:#e5e7eb">Votre email</span>'
                   f'<div class="lu">{e(email)}</div><input type="hidden" name="email" value="{e(email)}"></div>') if email else (
        '<div class="groupe"><label class="champ" for="email">Votre email</label>'
        f'<input id="email" name="email" type="email" autocomplete="email" required {"disabled" if lecture else ""}></div>')
    return f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<title>Consentement de contact — {annonceur}</title><style>{_CSS}</style></head><body>
<div class="cadre"><div class="carte">
{f'<div class="archive">{e(archive)}</div>' if archive else ''}
<div class="haut">{logo}</div>
<div class="milieu"><div class="rond1"></div><div class="rond2"></div><div class="dedans">
<h1>{e(config.get("question"))}</h1>
<p class="sous"><strong style="color:#fff">{annonceur}</strong> — {e(config.get("message"))}</p>
<div class="bloc"><p style="margin:0;font-weight:600;color:#fff">Que se passe-t-il selon votre choix ?</p><ul>
<li><span class="oui">Oui :</span> votre email et votre téléphone sont transmis à <strong style="color:#fff">{annonceur}</strong>, qui vous rappellera.</li>
<li><span style="font-weight:600;color:#fff">Non :</span> aucune transmission n'est effectuée et vous accédez directement au site.</li></ul>
<div style="margin-top:16px;border-top:1px solid rgba(255,255,255,.2);padding-top:12px">
<p style="margin:8px 0 0;font-weight:600;color:#fff">Dans les deux cas, vous serez redirigé vers :</p>
<span class="dest">{e(dest)}</span></div></div>
{f'<div class="erreur" role="alert">{e(erreur)}</div>' if erreur else ''}
<form method="post" action="{desinscription.BASE_PUBLIQUE}{CHEMIN}">
<input type="hidden" name="t" value="{e(t)}">
{champ_email}
<div class="groupe"><label class="champ" for="tel">Votre téléphone</label>
<input id="tel" name="telephone" type="tel" autocomplete="tel" inputmode="tel" placeholder="06 12 34 56 78" value="{e(telephone)}" {"disabled" if lecture else ""}></div>
<label class="case"><input type="checkbox" name="consent" value="1" {"disabled" if lecture else ""}>
<span>{e(texte_consentement(config))}</span></label>
<details><summary>Plus d'info sur vos données</summary>
<p><b>Responsable du traitement :</b> {annonceur}, avec LeClientRoi pour la collecte.</p>
<p><b>Finalité :</b> vous rappeler par téléphone au sujet de cette offre (essai, démonstration, rendez-vous). Base légale : votre consentement.</p>
<p><b>Données collectées :</b> email, téléphone, date et heure de votre réponse, adresse IP.</p>
<p><b>Destinataire :</b> {annonceur} uniquement. Aucune revente.</p>
<p><b>Conservation :</b> {e(config.get("conservation"))}.</p>
<p><b>Vos droits :</b> accès, rectification, effacement, opposition et retrait du consentement à tout moment en écrivant à <a href="mailto:{e(config.get("contact_rgpd"))}">{e(config.get("contact_rgpd"))}</a>. Vous pouvez aussi adresser une réclamation à la CNIL (cnil.fr).</p>
</details>
<div class="boutons">
<button class="b b-oui" type="submit" name="action" value="accepte" {"disabled" if lecture else ""}>{e(config.get("bouton_oui"))}</button>
<button class="b b-non" type="submit" name="action" value="refuse" formnovalidate {"disabled" if lecture else ""}>{e(config.get("bouton_non"))}</button>
</div></form></div></div>
<div class="bas"><p class="n">LeClientRoi.com</p>
<p class="l"><a href="{e(config.get("cgu_url"))}" target="_blank" rel="noopener">CGU</a> · <a href="{e(config.get("politique_url"))}" target="_blank" rel="noopener">Politique RGPD</a></p>
<p class="l">© LeClientRoi — Consentement RGPD horodaté</p></div>
</div></div></body></html>"""


def url_formulaire(formulaire_id: str) -> str:
    return f"{desinscription.BASE_PUBLIQUE}{CHEMIN_FORMULAIRE}/{formulaire_id}"


# ── Notification au responsable du call center ──────────────────────────────

def notification(config: dict, campagne: str, email: str, telephone: str, quand: str, preuve: str) -> tuple[str, str, str]:
    """(objet, html, texte) de l'email envoyé au responsable pour chaque « Oui »."""
    e = lambda x: _h.escape(str(x or ""))  # noqa: E731
    objet = f"Demande de rappel — {telephone} — {campagne}"[:200]
    lignes = [("Téléphone", telephone), ("Email", email), ("Campagne", campagne),
              ("Demande faite le", quand), ("Consentement", "oui, case cochée par le prospect")]
    html = ("<!doctype html><html><body style=\"font-family:Arial,sans-serif;color:#111;font-size:14px\">"
            f"<p>Bonjour,</p><p>Un prospect demande à être rappelé par téléphone pour <b>{e(config.get('annonceur'))}</b>. "
            "Merci de le rappeler pour confirmer son numéro et lui proposer un essai ou une démonstration.</p>"
            "<table cellpadding=\"6\" style=\"border-collapse:collapse\">"
            + "".join(f"<tr><td style=\"color:#666\">{e(k)}</td><td><b>{e(v)}</b></td></tr>" for k, v in lignes)
            + f"</table><p style=\"color:#666;font-size:12px\">Formulaire lu par le prospect (preuve CNIL) : "
              f"<a href=\"{e(preuve)}\">{e(preuve)}</a></p></body></html>")
    texte = ("Bonjour,\n\nUn prospect demande à être rappelé par téléphone pour "
             f"{config.get('annonceur')}.\n\n" + "\n".join(f"{k} : {v}" for k, v in lignes)
             + f"\n\nFormulaire lu par le prospect (preuve CNIL) : {preuve}\n")
    return objet, html, texte


def domaine(u: str) -> str:
    try:
        return urlparse(u).netloc
    except Exception:  # noqa: BLE001
        return ""
