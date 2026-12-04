#!/usr/bin/env python3
"""mass_mailing/infra/images.py — héberger les images intégrées en base64 (13/10/2026).

Une image collée dans le HTML (« data:image/…;base64,… ») alourdit le mail, est bloquée par
Outlook et mal vue par les filtres. L'éditeur visuel en produit dès qu'on y glisse une image
de l'ordinateur. Ici : chaque image intégrée est déposée dans le stockage (adressée par son
empreinte : impossible à deviner, jamais réécrite) et remplacée par une URL https publique.
"""
from __future__ import annotations

import base64
import binascii
import re

from . import desinscription, stockage

TYPES = {"png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
RE_DATA = re.compile(r"data:image/(png|jpe?g|gif|webp);base64,([A-Za-z0-9+/=\s]+)", re.I)
MAX_OCTETS = 5 * 1024 * 1024
CHEMIN = "/api/public/mass-mailing/img/"


def url(sha: str, genre: str) -> str:
    return f"{desinscription.BASE_PUBLIQUE}{CHEMIN}{sha}.{'jpg' if genre in ('jpeg', 'jpg') else genre}"


def heberger(html: str) -> tuple[str, int]:
    """(HTML avec des URL à la place des images intégrées, nombre d'images hébergées)."""
    n = 0

    def remplacer(m: re.Match) -> str:
        nonlocal n
        genre = m.group(1).lower()
        try:
            contenu = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=True)
        except (binascii.Error, ValueError):
            return m.group(0)
        if not contenu or len(contenu) > MAX_OCTETS:
            return m.group(0)
        d = stockage.deposer(contenu, "img")
        n += 1
        return url(d["sha256"], genre)

    return RE_DATA.sub(remplacer, html or ""), n


RE_IMG_DISTANTE = re.compile(r"""(<img\b[^>]*?\bsrc\s*=\s*["'])(https?://[^"'\s]+)(["'])""", re.I)
GENRES_HTTP = {"image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg", "image/gif": "gif", "image/webp": "webp"}


def _telecharger(url_image: str) -> tuple[bytes, str] | None:
    import requests
    try:
        r = requests.get(url_image, timeout=10, headers={"User-Agent": "Mozilla/5.0"}, stream=True)
        genre = GENRES_HTTP.get((r.headers.get("Content-Type") or "").split(";")[0].strip().lower())
        if r.status_code != 200 or not genre:
            return None
        contenu = r.raw.read(MAX_OCTETS + 1, decode_content=True)
        return (contenu, genre) if contenu and len(contenu) <= MAX_OCTETS else None
    except Exception:  # noqa: BLE001 — une image injoignable reste où elle est
        return None


def heberger_distantes(html: str, telecharger=None) -> tuple[str, int, list[str]]:
    """Images hébergées AILLEURS (<img src="https://…">) → copiées chez nous (02/12/2026, MOJO B :
    8 images sur bemages.s3.amazonaws.com, le stockage partagé de l'éditeur Beefree, utilisé par des
    milliers d'expéditeurs dont des spammeurs). Les filtres jugent aussi les domaines des images ;
    les nôtres sont servies par Mass Email, adresse = empreinte, contenu identique au pixel près.
    Renvoie (html, nombre d'images rapatriées, adresses restées dehors faute de téléchargement)."""
    from urllib.parse import urlsplit
    chez_nous = urlsplit(desinscription.BASE_PUBLIQUE).netloc.lower()
    telecharger = telecharger or _telecharger
    faites: dict[str, str | None] = {}
    echecs: list[str] = []

    def remplacer(m: re.Match) -> str:
        src = m.group(2).replace("&amp;", "&")
        if urlsplit(src).netloc.lower() == chez_nous:
            return m.group(0)
        if src not in faites:
            r = telecharger(src)
            if r:
                d = stockage.deposer(r[0], "img")
                faites[src] = url(d["sha256"], r[1])
            else:
                faites[src] = None
                echecs.append(src)
        return m.group(0) if faites[src] is None else m.group(1) + faites[src] + m.group(3)

    h = RE_IMG_DISTANTE.sub(remplacer, html or "")
    return h, sum(1 for v in faites.values() if v), echecs


def lire(nom: str) -> tuple[bytes, str] | None:
    m = re.fullmatch(r"([0-9a-f]{64})\.(png|jpg|jpeg|gif|webp)", nom or "")
    if not m:
        return None
    try:
        return stockage.lire(f"img/{m.group(1)[:2]}/{m.group(1)}.img"), TYPES[m.group(2)]
    except stockage.StockageErreur:
        return None


def reparer_corps(html: str) -> tuple[str, bool]:
    """Un seul </body> (13/10/2026 : l'éditeur visuel ajoutait ses styles APRÈS la fin du corps,
    d'où un second </body>). Les <style> égarés entre les deux sont retirés : l'en-tête d'origine
    porte déjà les styles du mail."""
    fins = [m.start() for m in re.finditer(r"(?i)</body\s*>", html or "")]
    if len(fins) < 2:
        return html, False
    premier = fins[0]
    fin_balise = html.index(">", premier) + 1
    entre = re.sub(r"(?is)<style\b[^>]*>.*?</style\s*>", "", html[fin_balise:fins[-1]])
    return html[:premier] + entre.strip() + html[fins[-1]:], True
