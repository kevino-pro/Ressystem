"""
Livegang fase 2: de ongebruikte AI-route (/api/v1/ai-reservering) staat standaard dicht.
Dicht = 404 zonder sleutel of AI aan te raken, en de app start dan ook zonder API_KEY.
"""
import unittest
from unittest import mock

from app import create_app
from app.config import Config
from app.routes import api as api_module
from app.security import reset_rate_limits


class DichtConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    API_KEY = None
    WEBHOOK_API_KEY = None
    DATABASE_URL = "sqlite:///:memory:"
    ADMIN_INITIAL_PASSWORD = "test-admin-pw"
    SESSION_COOKIE_SECURE = False
    TRUSTED_PROXY_COUNT = 0
    RESTAURANT_CONFIG = "tests/fixtures/restaurant_test.toml"
    AI_RESERVERING_AAN = False


class AIRouteDichtTests(unittest.TestCase):
    def setUp(self):
        reset_rate_limits()

    def test_standaard_dicht(self):
        self.assertFalse(Config.AI_RESERVERING_AAN)

    def test_app_start_zonder_api_key_als_route_dicht(self):
        app = create_app(DichtConfig)
        self.assertFalse(app.config["AI_RESERVERING_AAN"])

    def test_dichte_route_geeft_404_en_roept_ai_niet_aan(self):
        class MetSleutel(DichtConfig):
            API_KEY = "test-key"
            WEBHOOK_API_KEY = "test-key"

        client = create_app(MetSleutel).test_client()
        with mock.patch.object(api_module, "verwerk_tekst_met_anthropic") as ai:
            antwoord = client.post("/api/v1/ai-reservering", headers={"X-API-Key": "test-key"},
                                   json={"klant_tekst": "Tafel voor twee morgen om 18:00"})
        self.assertEqual(antwoord.status_code, 404)
        ai.assert_not_called()

    def test_open_route_zonder_api_key_start_niet(self):
        class OpenZonderSleutel(DichtConfig):
            AI_RESERVERING_AAN = True

        with self.assertRaisesRegex(RuntimeError, "API_KEY"):
            create_app(OpenZonderSleutel)


if __name__ == "__main__":
    unittest.main()
