"""Het overzicht op de kassa, een tablet of een laptop (breder dan 700 px): grotere letters en knoppen, vaste kolommen."""
import re
import unittest
from pathlib import Path

from sqlalchemy import delete, insert

from app import create_app
from app.database import get_db, metadata, reserveringen, tafeltoewijzingen
from app.security import reset_rate_limits
from tests.hulp import log_in
from tests.test_toegang import TestConfig

CSS = Path(__file__).resolve().parent.parent / "static" / "css" / "huisstijl.css"
KOP = "/* Kassa, tablet en laptop"
TELEFOON = "/* Personeel op een telefoon, tijdens de service"
DAG = "2030-01-01"  # een dinsdag


def kassablok():
    """Het stuk van huisstijl.css met de regels van deze fase: van de kopregel tot de telefoonregels erna."""
    tekst = CSS.read_text(encoding="utf-8")
    return tekst[tekst.index(KOP):tekst.index(TELEFOON)]


def regel(blok, kiezer):
    """De declaraties van de eerste regel met precies deze kiezer."""
    gevonden = re.search(r"(?m)^\s*" + re.escape(kiezer) + r"\s*\{([^}]*)\}", blok)
    if not gevonden:
        raise AssertionError(f"geen regel voor {kiezer}")
    return gevonden.group(1)


class KassaBreedTests(unittest.TestCase):
    def setUp(self):
        reset_rate_limits()
        self.app = create_app(TestConfig)
        with self.app.app_context():
            conn = get_db()
            metadata.create_all(conn)
            conn.commit()
            with conn.begin():
                conn.execute(delete(tafeltoewijzingen))
                conn.execute(delete(reserveringen))
                conn.execute(insert(reserveringen).values(
                    id="een", naam="Roger", email="", telefoon="0609876543", datum=DAG, tijd="16:00", aantal=2,
                    bron="telefoon", ingevoerd_door="kevin"))
                conn.execute(insert(reserveringen).values(
                    id="twee", naam="Eva", email="eva@example.com", telefoon="0611111111", datum=DAG, tijd="17:00",
                    aantal=2))
        self.client = self.app.test_client()
        log_in(self.app, self.client, naam="kevin", rol="beheerder")

    def test_1_de_regels_gelden_alleen_breder_dan_700px_en_staan_voor_de_telefoonregels(self):
        blok = kassablok()
        self.assertIn("@media (min-width: 701px) {", blok)
        self.assertIn("@media (min-width: 701px) and (max-width: 1180px) {", blok)
        self.assertNotIn("max-width: 700px", blok)  # de telefoon houdt zijn eigen opmaak

    def test_2_de_kolommen_hebben_een_vaste_breedte_zodat_koprij_en_rijen_gelijk_staan(self):
        for kolommen in re.findall(r"--kolommen: ([^;]+);", kassablok()):
            delen = re.findall(r"minmax\([^)]*\)|\S+", kolommen)
            self.assertNotIn("auto", delen, kolommen)
            self.assertEqual(sum(1 for deel in delen if "1fr" in deel), 1, kolommen)  # alleen de naam rekt mee

    def test_3_knoppen_zijn_groot_genoeg_voor_een_vinger(self):
        blok = kassablok()
        self.assertIn("min-height: 48px", regel(blok, ".acties > a, .acties summary, .acties .status button"))
        self.assertIn("min-height: 44px", regel(blok, "form.accepteren button"))
        self.assertIn("min-height: 44px", regel(blok, "details.wijzigen > summary"))
        self.assertIn("font-size: 19px", regel(blok, ".res:not(.zoek) > .kol-naam > b"))
        self.assertIn("font-size: 19px", regel(blok, ".lijst .rijtijd, .lijst .kol-tijd"))

    def test_4_bel_en_mail_staan_niet_op_de_rij(self):
        self.assertIn("display: none", regel(kassablok(), ".res:not(.zoek) > .acties .bel, .res:not(.zoek) > .acties .mail"))
        html = self.client.get(f"/overzicht?datum={DAG}").get_data(as_text=True)
        self.assertIn('class="tel" href="tel:0609876543"', html)  # het nummer zelf blijft een link

    def test_5_wie_de_reservering_invoerde_is_gewone_tekst_en_geen_label(self):
        html = self.client.get(f"/overzicht?datum={DAG}").get_data(as_text=True)
        self.assertIn('<span class="notitie bron">Telefonisch · kevin</span>', html)
        self.assertEqual(html.count("notitie bron"), 1)  # de online reservering heeft er geen
        self.assertIn("background: none", regel(kassablok(), ".notitie.bron"))


if __name__ == "__main__":
    unittest.main()
