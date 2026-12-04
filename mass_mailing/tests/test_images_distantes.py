"""02/12/2026 : images hébergées ailleurs (Beefree / S3) copiées chez Mass Email avant l'envoi."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from infra import images  # noqa: E402

BEE = "https://bemages.s3.amazonaws.com/2026/11/12/logo.png"


class ImagesDistantes(unittest.TestCase):
    def setUp(self):
        self.appels = []
        def fake(u):
            self.appels.append(u)
            return None if "panne" in u else (b"PNG" + u.encode(), "png")
        self.fake = fake
        self.dep = mock.patch.object(images.stockage, "deposer", lambda c, g: {"sha256": "a" * 64})
        self.dep.start()

    def tearDown(self):
        self.dep.stop()

    def test_rapatriee_une_seule_fois(self):
        h = f'<img src="{BEE}" alt="x"><img alt="y" src="{BEE}">'
        out, n, echecs = images.heberger_distantes(h, self.fake)
        self.assertEqual((n, echecs, len(self.appels)), (1, [], 1))
        self.assertNotIn("bemages", out)
        self.assertEqual(out.count(images.CHEMIN), 2)
        self.assertIn('alt="x"', out)

    def test_nos_images_et_les_pannes_restent(self):
        nous = images.url("b" * 64, "png")
        h = f'<img src="{nous}"><img src="https://ex.com/panne.png">'
        out, n, echecs = images.heberger_distantes(h, self.fake)
        self.assertEqual(out, h)
        self.assertEqual((n, echecs), (0, ["https://ex.com/panne.png"]))


if __name__ == "__main__":
    unittest.main()
