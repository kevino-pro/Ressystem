import os
import importlib
import logging

logger = logging.getLogger(__name__)

# Optionele dotenv lader voor lokale ontwikkeling
try:
    load_dotenv = importlib.import_module('dotenv').load_dotenv
    load_dotenv()
except (ImportError, AttributeError):
    pass

class Config:
    """
    Centrale configuratieklasse voor Whitelabel Agency Templates.
    Bij een nieuwe klant pas je alleen de waarden in .env aan.
    """

    # ==========================================
    # 1. BRANDING & RESTAURANT GEGEVENS
    # ==========================================
    # Naam, e-mail en telefoon staan in [restaurant] van het restaurantbestand (app/restaurant.py) en winnen
    # dan van deze drie. De omgeving geldt alleen als het bestand geen [restaurant] heeft (niet in productie).
    RESTAURANT_NAAM = os.getenv('RESTAURANT_NAAM', 'Mijn Restaurant')
    RESTAURANT_EMAIL = os.getenv('RESTAURANT_EMAIL', 'info@restaurant.nl')
    RESTAURANT_TELEFOON = os.getenv('RESTAURANT_TELEFOON', '0612345678')
    # Kleur, achtergrondfoto en ondertitel staan in [huisstijl] van het restaurantbestand (app/huisstijl.py).
    APP_BASE_URL = os.getenv('APP_BASE_URL', 'http://127.0.0.1:5000') # Voor links in e-mails (annuleren)

    # ==========================================
    # 2. CAPACITEIT & BUSINESS LOGIC
    # ==========================================
    RETENTIE_DAGEN_AVG = int(os.getenv('RETENTIE_DAGEN_AVG', 60))
    # Openingstijden, tijdsloten en zitduur per restaurant (zie restaurants/voorbeeld.toml).
    RESTAURANT_CONFIG = os.getenv('RESTAURANT_CONFIG') or 'restaurants/voorbeeld.toml'
    RESTAURANT_CONFIG_IS_DEFAULT = not os.getenv('RESTAURANT_CONFIG')

    # ==========================================
    # 2b. AI
    # ==========================================
    ANTHROPIC_MODEL = os.getenv('ANTHROPIC_MODEL', 'claude-haiku-4-5-20251001')
    # Reserveren via een bericht (n8n -> /api/v1/ai-reservering). Standaard dicht: de route geeft 404
    # en API_KEY is dan niet nodig. Alleen AI_RESERVERING=aan zet hem open.
    AI_RESERVERING_AAN = os.getenv('AI_RESERVERING', 'uit').strip().lower() == 'aan'

    # ==========================================
    # 3. BEVEILIGING & DATABASE
    # ==========================================
    SECRET_KEY = os.getenv('SECRET_KEY')

    # 'production' op Render: dan weigert de app te starten zonder echte DATABASE_URL.
    APP_ENV = os.getenv('APP_ENV', 'development').strip().lower()
    DATABASE_URL = os.getenv('DATABASE_URL')
    DATABASE_URL_IS_DEFAULT = not DATABASE_URL
    if not DATABASE_URL:
        DATABASE_URL = 'sqlite:///reserveringen.db'
        logger.warning("Geen DATABASE_URL ingesteld in .env, val terug op lokale default!")
    API_KEY = os.getenv('API_KEY') or os.getenv('WEBHOOK_API_KEY')
    WEBHOOK_API_KEY = API_KEY
    ADMIN_INITIAL_PASSWORD = os.getenv('ADMIN_INITIAL_PASSWORD')
    # Sleutel voor /beheer/opschonen (dagelijkse taak in GitHub Actions). Leeg = route uit.
    BEHEER_API_KEY = os.getenv('BEHEER_API_KEY', '').strip()

    # Sessiecookies en aanvalsbescherming
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = os.getenv('SESSION_COOKIE_SECURE', 'true').lower() == 'true'
    CSRF_ENABLED = True
    RATELIMIT_ENABLED = True
    # Aantal reverse proxies (Render = 1) waarvan X-Forwarded-For wordt vertrouwd voor het client-IP
    TRUSTED_PROXY_COUNT = int(os.getenv('TRUSTED_PROXY_COUNT', 1))

    # Automatisch uitloggen na een tijd niets doen, per rol (app/toegang.py)
    INACTIEF_MINUTEN_BEHEERDER = 30   # gedeelde kassa: een beheerder moet snel weer uitgelogd zijn
    INACTIEF_MINUTEN_MEDEWERKER = 720 # medewerkers op hun eigen telefoon: één dienst

    # ==========================================
    # 4. SMTP / E-MAIL SERVERS
    # ==========================================
    SMTP_SERVER = os.getenv('SMTP_SERVER', 'smtp.gmail.com')
    SMTP_PORT = int(os.getenv('SMTP_PORT', 587))
    VERZENDER_EMAIL = os.getenv('VERZENDER_EMAIL', 'jouw-restaurant@gmail.com')
    VERZENDER_WACHTWOORD = os.getenv('VERZENDER_WACHTWOORD', '')
    # Als deze gezet is, verstuurt de app via de Resend-API in plaats van SMTP.
    RESEND_API_KEY = os.getenv('RESEND_API_KEY', '')