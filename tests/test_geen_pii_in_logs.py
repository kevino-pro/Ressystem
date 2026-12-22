"""
Livegang fase 1: databasefouten mogen geen gastgegevens in de logs zetten.
De engine draait met hide_parameters=True, dus een traceback toont de SQL zonder de ingevulde waarden.
"""
import shutil
import tempfile
import unittest

from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

import app.database as database
from app import create_app
from app.config import Config
from app.database import get_db, metadata, reserveringen


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    API_KEY = "test-key"
    WEBHOOK_API_KEY = "test-key"
    ADMIN_INITIAL_PASSWORD = "test-admin-pw"
    SESSION_COOKIE_SECURE = False
    TRUSTED_PROXY_COUNT = 0
    RESTAURANT_CONFIG = "tests/fixtures/restaurant_test.toml"


class GeenGastgegevensInFoutenTests(unittest.TestCase):
    def setUp(self):
        self._vorige_engine = database._engine
        database._engine = None  # de engine is proces-breed; deze test wil een eigen engine
        self.map = tempfile.mkdtemp()

        class BestandConfig(TestConfig):
            DATABASE_URL = f"sqlite:///{self.map}/pii.db"

        self.app = create_app(BestandConfig)

    def tearDown(self):
        database._engine.dispose()
        database._engine = self._vorige_engine
        shutil.rmtree(self.map, ignore_errors=True)

    def test_engine_verbergt_parameters(self):
        self.assertTrue(database._engine.hide_parameters)

    def test_fout_bevat_geen_naam_of_email(self):
        rij = dict(id="vast-id", naam="Geheime Gast", email="geheim@voorbeeld.test", telefoon="0611122233",
                   datum="2030-01-01", tijd="18:00", aantal=2)
        with self.app.app_context():
            conn = get_db()
            metadata.create_all(conn)
            conn.commit()
            conn.execute(insert(reserveringen).values(**rij))
            conn.commit()
            with self.assertRaises(IntegrityError) as fout:
                conn.execute(insert(reserveringen).values(**rij))  # zelfde id: botsing op de primaire sleutel
            conn.rollback()
        tekst = str(fout.exception)
        for waarde in ("Geheime Gast", "geheim@voorbeeld.test", "0611122233"):
            self.assertNotIn(waarde, tekst)
        self.assertIn("hide_parameters", tekst)


if __name__ == "__main__":
    unittest.main()
