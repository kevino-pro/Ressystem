"""Licht scherm voor het personeel: per apparaat te kiezen met een knop in het menu, tegen spiegeling bij de kassa."""
import re
import unittest
from pathlib import Path

from app import create_app
from app.security import reset_rate_limits
from tests.hulp import log_in, scripts
from tests.test_toegang import TestConfig

CSS = Path(__file__).resolve().parent.parent / "static" / "css" / "huisstijl.css"
KOP = "/* Licht scherm voor het personeel"
TELEFOON = "/* Personeel op een telefoon, tijdens de service"


def body_klasse(html):
    return re.search(r'<body class="([^"]*)">', html).group(1)


class LichtSchermTests(unittest.TestCase):
    def setUp(self):
        reset_rate_limits()
        self.app = create_app(TestConfig)
        self.client = self.app.test_client()
        log_in(self.app, self.client, naam="anna", rol="medewerker")

    def pagina(self, pad="/overzicht"):
        return self.client.get(pad).get_data(as_text=True)

    def test_1_standaard_donker_met_de_knop_licht_scherm(self):
        html = self.pagina()
        self.assertEqual(body_klasse(html), "personeel")
        self.assertIn('id="weergaveknop" aria-pressed="false"', html)
        self.assertIn(">Licht scherm</button>", html)

    def test_2_met_de_cookie_is_het_scherm_licht(self):
        self.client.set_cookie("weergave", "licht")
        for pad in ("/overzicht", "/plattegrond", "/meldingen", "/account"):
            html = self.pagina(pad)
            self.assertEqual(body_klasse(html), "personeel licht", pad)
            self.assertIn('aria-pressed="true"', html)
            self.assertIn(">Donker scherm</button>", html)

    def test_3_een_andere_waarde_in_de_cookie_geeft_gewoon_donker(self):
        for waarde in ("donker", "LICHT", "licht x", '"><script>'):
            self.client.set_cookie("weergave", waarde)
            self.assertEqual(body_klasse(self.pagina()), "personeel", waarde)

    def test_4_gastpaginas_blijven_zoals_ze_zijn(self):
        self.client.set_cookie("weergave", "licht")
        self.assertEqual(body_klasse(self.pagina("/")), "gast")

    def test_5_het_script_zet_de_cookie_voor_een_jaar_op_dit_apparaat(self):
        script = "\n".join(scripts(self.pagina()))
        self.assertIn("getElementById('weergaveknop')", script)
        self.assertIn("'weergave=' + (licht ? 'licht' : 'donker') + '; path=/; max-age=31536000; SameSite=Lax'", script)

    def test_6_de_lichte_kleuren_staan_voor_de_telefoonregels(self):
        tekst = CSS.read_text(encoding="utf-8")
        self.assertLess(tekst.index(KOP), tekst.index(TELEFOON))
        blok = tekst[tekst.index(KOP):tekst.index(TELEFOON)]
        self.assertIn("body.personeel.licht {", blok)
        for token in ("--kaart: #ffffff", "--tekst: #1d1712", "--accent: #8a5a0b", "--accent-tekst: #ffffff"):
            self.assertIn(token, blok)
        self.assertIn("body.licht .vloer {", blok)  # de plattegrond houdt een donkere vloer


if __name__ == "__main__":
    unittest.main()
