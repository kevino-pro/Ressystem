"""Het telefoonnummer in het overzicht in groepjes, zodat het makkelijk te lezen en over te nemen is."""
import unittest

from sqlalchemy import delete, insert

from app import create_app
from app.database import get_db, metadata, reserveringen, tafeltoewijzingen
from app.security import reset_rate_limits
from app.weergave import telefoon_groepjes
from tests.hulp import log_in
from tests.test_toegang import TestConfig

DAG = "2030-01-01"  # een dinsdag


class TelefoonGroepjesTests(unittest.TestCase):
    def test_mobiel_in_paren(self):
        self.assertEqual(telefoon_groepjes("0612345678"), "06 12 34 56 78")

    def test_vast_nummer_met_netnummer(self):
        self.assertEqual(telefoon_groepjes("0704062928"), "070 406 2928")

    def test_spaties_en_streepjes_tellen_niet_mee(self):
        self.assertEqual(telefoon_groepjes("06-1234 5678"), "06 12 34 56 78")

    def test_een_ander_formaat_blijft_zoals_het_is(self):
        for nummer in ("+31612345678", "061234567", "0032 2 123 45 67", "", None):
            self.assertEqual(telefoon_groepjes(nummer), (nummer or "").strip())

    def test_in_het_overzicht_blijft_de_link_het_opgeslagen_nummer(self):
        reset_rate_limits()
        app = create_app(TestConfig)
        with app.app_context():
            conn = get_db()
            metadata.create_all(conn)
            conn.commit()
            with conn.begin():
                conn.execute(delete(tafeltoewijzingen))
                conn.execute(delete(reserveringen))
                conn.execute(insert(reserveringen).values(
                    id="een", naam="Roger", email="", telefoon="0609876543", datum=DAG, tijd="16:00", aantal=2))
        client = app.test_client()
        log_in(app, client, naam="anna", rol="medewerker")
        html = client.get(f"/overzicht?datum={DAG}").get_data(as_text=True)
        self.assertIn('<a class="tel" href="tel:0609876543">06 09 87 65 43</a>', html)


if __name__ == "__main__":
    unittest.main()
