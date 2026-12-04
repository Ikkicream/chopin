"""Tests des corrections du routage du 02/12/2026 (analyse de MOJO B) — fonctions pures, aucune écriture.
Lancer depuis genesis/mass_mailing :  python3 -m unittest tests.test_routage_20261202 -v"""
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from infra import ouvertures as o  # noqa: E402
from jobs import placement  # noqa: E402
from jobs.capacite import decider  # noqa: E402
from jobs.pilote import VERT, ROUGE, juger  # noqa: E402

M0 = {"tentes": 0, "acceptes": 0, "differes": 0, "rebonds": 0, "limites": 0, "critiques": 0, "plaintes": 0}
AUJ = date(2026, 12, 2)
T = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
E = {"debit_heure": 40, "plafond_jour": 200, "derniere_hausse": None, "jour_chauffe": 5, "groupe": "yahoo", "etat": "warming"}


def m(**k):
    return {**M0, **k}


class UnSeulRebond(unittest.TestCase):
    def test_un_rebond_ne_freine_pas_la_capacite(self):
        # Yahoo, 01/12 : 1 rebond sur 27 tentatives = 3,7 % → réduit à tort.
        d = decider(E, m(tentes=5, acceptes=5), m(tentes=27, acceptes=26, rebonds=1), AUJ, T)
        self.assertNotEqual(d["decision"], "reduire")

    def test_trois_rebonds_freinent(self):
        d = decider(E, m(tentes=5, acceptes=5), m(tentes=60, acceptes=57, rebonds=3), AUJ, T)
        self.assertEqual(d["decision"], "reduire")

    def test_pilote_pas_rouge_sur_un_rebond(self):
        self.assertEqual(juger(placement.BOITE, 33, 1, 0, False)[0], VERT)

    def test_pilote_rouge_sur_trois_rebonds(self):
        self.assertEqual(juger(placement.BOITE, 60, 3, 0, False)[0], ROUGE)


class Plaintes(unittest.TestCase):
    def test_plainte_isolee_ralentit_sans_couper(self):
        # Orange, 26/11 : 1 plainte sur 8 acceptés → pause de ~72 h.
        d = decider({**E, "groupe": "orange"}, m(), m(tentes=8, acceptes=8, plaintes=1), AUJ, T)
        self.assertEqual(d["decision"], "reduire")

    def test_deux_plaintes_suspendent(self):
        d = decider({**E, "groupe": "orange"}, m(), m(tentes=30, acceptes=30, plaintes=2), AUJ, T)
        self.assertEqual(d["decision"], "suspendre")

    def test_meme_plainte_ne_rallonge_pas_la_pause(self):
        e = {**E, "groupe": "orange", "etat": "paused", "derniere_suspension": T - timedelta(hours=3)}
        d = decider(e, m(), m(tentes=30, acceptes=30, plaintes=2), AUJ, T)
        self.assertEqual((d["decision"], d["etat"]), ("maintenir", "paused"))


class Mesure(unittest.TestCase):
    def test_prechargement_apple_compte_pour_microsoft(self):
        # MOJO : 260 livrés Microsoft, 1 humain, 32 préchargements Apple → « spam » à tort.
        self.assertEqual(placement.verdict_placement("microsoft", 260, 1, 32, 0.05)[0], placement.BOITE)

    def test_gmail_sans_signal_reste_spam(self):
        self.assertEqual(placement.verdict_placement("gmail", 151, 0, 0, 0.05)[0], placement.SPAM)

    def test_proxy_yahoo_est_une_lecture(self):
        self.assertEqual(o.classer("Yahoo", "YahooMailProxy; https://help.yahoo.com/kb/yahoo-mail-proxy-SLN28749.html", 300)[0], o.HUMAIN)



class SpiraleDomaine(unittest.TestCase):
    """02/12/2026, MOJO B : hotmail.fr = 60 % des Outlook restants, plafond 35 % par domaine."""

    def test_domaine_majoritaire_prend_sa_part_de_reserve(self):
        from jobs.routage import choisir
        cand = {"microsoft": [(i, "hotmail.fr") for i in range(300)]}
        sondes = {"gmail": [(1000 + i, "gmail.com") for i in range(50)]}
        cand.update(sondes)
        vol = {"microsoft": 76, "gmail": 6}
        avant = choisir(cand, vol, vol, ["microsoft", "gmail"], None, None, 0.35, {"gmail"})
        self.assertLess(len(avant["microsoft"]), 20)          # la spirale d'avant
        apres = choisir(cand, vol, vol, ["microsoft", "gmail"], None, None, 0.35, {"gmail"}, {"hotmail.fr": 1.0})
        self.assertEqual(len(apres["microsoft"]), 76)

    def test_part_de_reserve_ne_depasse_pas_la_reserve(self):
        from jobs.routage import choisir
        cand = {"microsoft": [(i, "hotmail.fr") for i in range(60)] + [(100 + i, f"d{i}.fr") for i in range(40)]}
        vol = {"microsoft": 50}
        pris = choisir(cand, vol, vol, ["microsoft"], None, None, 0.35, None, {"hotmail.fr": 0.6})["microsoft"]
        self.assertEqual(len(pris), 50)
        self.assertLessEqual(sum(1 for i in pris if i < 100), 30)   # 60 % de 50

    def test_equilibre_plancher_au_depart(self):
        from jobs.routage import plafonds_equilibre
        cap = plafonds_equilibre({"orange": 23, "microsoft": 1375}, 19)
        self.assertEqual(cap["orange"], 5)
        self.assertEqual(plafonds_equilibre({"orange": 2, "microsoft": 1375}, 19)["orange"], 2)


if __name__ == "__main__":
    unittest.main()
