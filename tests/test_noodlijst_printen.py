"""
Livegang fase 4: het overzicht van een dag (/overzicht?datum=) is af te drukken als noodlijst.
Een @media print-blok in huisstijl.css: zwart op wit, vijf kolommen, zonder menu, knoppen en tellers.
"""
import re
import unittest
from pathlib import Path

from sqlalchemy import delete, insert

from app import create_app
from app.database import get_db, metadata, reserveringen
from app.security import reset_rate_limits
from tests.hulp import log_in
from tests.test_toegang import TestConfig

CSS = Path(__file__).resolve().parent.parent / "static" / "css" / "huisstijl.css"
TELEFOONBLOK = "/* Personeel op een telefoon, tijdens de service"
DAG = "2030-01-01"


def printblok():
    """De inhoud van @media print { ... } in huisstijl.css (accolades geteld)."""
    tekst = CSS.read_text(encoding="utf-8")
    begin = tekst.index("@media print {")
    diepte = 0
    for i in range(begin, len(tekst)):
        if tekst[i] == "{":
            diepte += 1
        elif tekst[i] == "}":
            diepte -= 1
            if diepte == 0:
                return tekst[begin:i + 1]
    raise AssertionError("@media print is niet gesloten")


class NoodlijstPrintenTests(unittest.TestCase):
    def test_printblok_staat_voor_het_telefoonblok(self):
        tekst = CSS.read_text(encoding="utf-8")
        self.assertEqual(tekst.count("@media print"), 1)
        self.assertLess(tekst.index("@media print {"), tekst.index(TELEFOONBLOK))

    def test_menu_knoppen_en_tellers_niet_op_papier(self):
        blok = printblok()
        verborgen = re.search(r"([^{}]*)\{\s*display:\s*none !important;\s*\}", blok).group(1)
        for selector in ("nav.staf", ".dagnav > :not(h2)", ".tellers", ".acties", "form.accepteren", "details.wijzigen"):
            with self.subTest(selector=selector):
                self.assertIn(selector, verborgen)

    def test_zwart_op_wit_met_vijf_kolommen(self):
        blok = printblok()
        self.assertIn("background: #fff !important", blok)
        self.assertIn("color: #000 !important", blok)
        kolommen = re.search(r"--kolommen:\s*([^;]+);", blok).group(1).replace("minmax(0, 1fr)", "1fr").split()
        self.assertEqual(len(kolommen), 5, kolommen)  # tijd, naam, personen, tafel, telefoon

    def test_overzicht_heeft_alles_voor_de_noodlijst(self):
        reset_rate_limits()
        app = create_app(TestConfig)
        with app.app_context():
            conn = get_db()
            metadata.create_all(conn)
            conn.commit()
            with conn.begin():
                conn.execute(delete(reserveringen))
                conn.execute(insert(reserveringen).values(
                    id="print-1", naam="Papieren Gast", email="p@voorbeeld.test", telefoon="0612345678",
                    datum=DAG, tijd="18:00", aantal=4, allergieen="pinda"))
        client = app.test_client()
        log_in(app, client)
        html = client.get(f"/overzicht?datum={DAG}").get_data(as_text=True)
        self.assertIn("css/huisstijl.css", html)
        for stuk in ('class="kolomkoppen"', "Papieren Gast", "06 12 34 56 78", "pinda", 'class="aantal kol-personen"'):
            with self.subTest(stuk=stuk):
                self.assertIn(stuk, html)


if __name__ == "__main__":
    unittest.main()
