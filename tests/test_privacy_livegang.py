"""
Livegang fase 3: de privacyverklaring van Den Haag noemt alleen partijen die echt gastgegevens krijgen.
Reserveren via een bericht staat uit (fase 2), dus n8n en Anthropic staan er niet meer in. KvK is optioneel.
"""
import unittest
from pathlib import Path

from app import create_app
from app.config import Config
from app.privacy import laad_privacy

PROJECTMAP = Path(__file__).resolve().parent.parent
BERICHT_ZIN = "Reserveer je via een bericht"


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    API_KEY = "test-key"
    WEBHOOK_API_KEY = "test-key"
    DATABASE_URL = "sqlite:///:memory:"
    SESSION_COOKIE_SECURE = False
    TRUSTED_PROXY_COUNT = 0
    RESTAURANT_CONFIG = "restaurants/wpl.toml"
    AI_RESERVERING_AAN = False


def pagina(config, taal="nl"):
    client = create_app(config).test_client()
    return client.get("/privacy", headers={"Accept-Language": taal}).get_data(as_text=True)


class PrivacyLivegangTests(unittest.TestCase):
    def test_wpl_zonder_n8n_en_anthropic(self):
        namen = [v.naam for v in laad_privacy(PROJECTMAP / "restaurants" / "wpl.toml").verwerkers]
        self.assertEqual(namen, ["Render", "Neon", "Resend"])

    def test_pagina_noemt_ze_in_geen_enkele_taal(self):
        for taal in ("nl", "en", "id"):
            with self.subTest(taal=taal):
                html = pagina(TestConfig, taal)
                self.assertNotIn("n8n", html)
                self.assertNotIn("Anthropic", html)

    def test_berichtzin_alleen_als_ai_route_open(self):
        self.assertNotIn(BERICHT_ZIN, pagina(TestConfig))

        class Open(TestConfig):
            AI_RESERVERING_AAN = True

        self.assertIn(BERICHT_ZIN, pagina(Open))

    def test_den_haag_zonder_kvk_start_in_productie(self):
        class Productie(TestConfig):
            APP_ENV = "production"
            DATABASE_URL_IS_DEFAULT = False
            RESTAURANT_CONFIG_IS_DEFAULT = False

        app = create_app(Productie)
        self.assertIsNone(app.config["PRIVACY"].kvk)
        html = app.test_client().get("/privacy", headers={"Accept-Language": "nl"}).get_data(as_text=True)
        self.assertNotIn("KvK", html)


if __name__ == "__main__":
    unittest.main()
