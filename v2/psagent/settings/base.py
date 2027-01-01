"""Gemeinsame Einstellungen für alle Umgebungen.

Werte, die sich je Umgebung unterscheiden oder geheim sind, kommen aus
Umgebungsvariablen. Geheimnisse stehen nie im Code (siehe CLAUDE.md).
"""

import os
from datetime import timedelta
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def env(name: str, default: str | None = None) -> str:
    """Liest eine Umgebungsvariable; ohne Standardwert ist sie Pflicht."""
    value = os.environ.get(name, default)
    if value is None:
        raise ImproperlyConfigured(f"Umgebungsvariable {name} fehlt.")
    return value


def env_list(name: str, default: str = "") -> list[str]:
    """Liest eine kommagetrennte Liste aus einer Umgebungsvariable."""
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


def env_flag(name: str) -> bool:
    """Liest einen Schalter: „1“ ist an, leer oder „0“ aus. Alles andere ist ein Fehler.

    Die Skripte in `deploy/` prüfen ebenfalls genau auf „1“; so sind sich beide immer einig.
    """
    value = env(name, "").strip()
    if value not in ("", "0", "1"):
        raise ImproperlyConfigured(f"{name} muss 1, 0 oder leer sein.")
    return value == "1"


def mailers(backend: str) -> dict[str, dict[str, Any]]:
    """Mailversand mit `backend`, auf der Übungsinstanz (#226) immer in die Ansicht dort."""
    if PSAGENT_TRAINING:
        backend = "training.mail.TrainingMailBackend"
    return {"default": {"BACKEND": backend}}


def postgres(password: str) -> dict[str, Any]:
    """Baut die Datenbankverbindung. Jede Umgebung bekommt ein eigenes Dict."""
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB", "psagent"),
        "USER": env("POSTGRES_USER", "psagent"),
        "PASSWORD": password,
        "HOST": env("POSTGRES_HOST", "localhost"),
        "PORT": env("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
    }


# Übungsinstanz mit erfundenen Daten (#226); nie auf dem echten Server.
# Einrichten: docs/runbooks/uebungsinstanz.md.
PSAGENT_TRAINING = env_flag("PSAGENT_TRAINING")

DEBUG = False
ALLOWED_HOSTS: list[str] = []

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "axes",
    "core",
    "accounts",
    "inventory",
    "inspections",
    "lending",
    "counter",
    "emergency",
    "stocktake",
    "legacy",
    "privacy",
    "mailer",
    "training",
]

# Eigenes Benutzermodell mit Rolle; muss vor der ersten Migration feststehen.
AUTH_USER_MODEL = "accounts.User"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Statische Dateien im Betrieb ohne eigenen Webserver (#22, `tailscale serve`).
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.ClubDeviceMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Muss zuletzt stehen: beantwortet Anmeldeversuche gesperrter Konten.
    "axes.middleware.AxesMiddleware",
]

# Anmeldung (#11): Passwort über Django, gegen Durchprobieren geschützt durch django-axes;
# Passkeys prüft accounts.webauthn mit py_webauthn.
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "accounts:login"

# Nach 5 Fehlversuchen für dieselbe Kombination aus Benutzername und IP 15 Minuten Sperre.
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = timedelta(minutes=15)
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_ON_SUCCESS = True
AXES_LOCKOUT_TEMPLATE = "accounts/locked.html"
AXES_CLIENT_IP_CALLABLE = "accounts.net.client_ip"
# Nur hinter diesen Proxys (auf dem Server `tailscale serve`) gilt X-Forwarded-For; sonst die
# Verbindungsadresse.
PSAGENT_TRUSTED_PROXIES = env_list("PSAGENT_TRUSTED_PROXIES")

# Passkeys: Relying Party = Hostname, unter dem die App läuft; Origins mit Schema und Port.
PSAGENT_WEBAUTHN_RP_ID = env("PSAGENT_WEBAUTHN_RP_ID", "localhost")
PSAGENT_WEBAUTHN_RP_NAME = "PSAgent"
PSAGENT_WEBAUTHN_ORIGINS = env_list("PSAGENT_WEBAUTHN_ORIGINS", "http://localhost:8000")

# Vereinsgerät: kurze Sitzung und Abmelden nach jedem Vorgang (Konzept, Abschnitt 5).
PSAGENT_CLUB_DEVICE_COOKIE = "psagent_vereinsgeraet"
PSAGENT_CLUB_DEVICE_IDLE_SECONDS = 3 * 60
PSAGENT_ENROLLMENT_HOURS = 24
# Verein als Besitzer auf der Einsatzdokumentation (Parität 5); leer: Platz für einen Stempel.
PSAGENT_CLUB_NAME = env("PSAGENT_CLUB_NAME", "")
# Adresse der App für die Links in QR-Etiketten (#14), z. B. https://psagent.<tailnet>.ts.net.
PSAGENT_BASE_URL = env("PSAGENT_BASE_URL", "http://localhost:8000")
# Anfang jeder EI im Verein; danach folgen Art-Kürzel, Nummer und ggf. Zusatz, z. B. DAV-HL-G-143.
# Die Theke (#127) erkennt daran die Art eines Teils und füllt das EI-Feld damit vor.
PSAGENT_EI_PREFIX = env("PSAGENT_EI_PREFIX", "DAV-HL-")
# Löschfrist für Personendaten der Entleiher in Jahren nach Ende des Jahres der letzten
# Aktivität (#63). Den Wert legt der Vorstand fest.
# E-Mail (#72): im Betrieb über Microsoft 365 (mailer.graph), sonst in die Konsole. Absender ist
# ein freigegebenes Postfach; Antworten gehen an PSAGENT_MAIL_REPLY_TO (z. B. Materialwart).
MAILERS = mailers(env("PSAGENT_MAIL_BACKEND", "django.core.mail.backends.console.EmailBackend"))
DEFAULT_FROM_EMAIL = env("PSAGENT_MAIL_FROM", "psagent@example.org")
PSAGENT_MAIL_REPLY_TO = env_list("PSAGENT_MAIL_REPLY_TO")
PSAGENT_GRAPH_TENANT_ID = env("PSAGENT_GRAPH_TENANT_ID", "")
PSAGENT_GRAPH_CLIENT_ID = env("PSAGENT_GRAPH_CLIENT_ID", "")
# Datei mit dem privaten Schlüssel (PEM), außerhalb des Repos; dazu der SHA-1-Fingerabdruck des
# Zertifikats, wie ihn Entra anzeigt.
PSAGENT_GRAPH_CERT_PATH = env("PSAGENT_GRAPH_CERT_PATH", "")
PSAGENT_GRAPH_CERT_THUMBPRINT = env("PSAGENT_GRAPH_CERT_THUMBPRINT", "")
# Zeuge der Hash-Kette (#16, #17): Zeitstempeldienst nach RFC 3161, seine Zertifizierungsstelle
# (PEM-Datei; nur ihr wird vertraut), Zeugen-Postfach des Vorstands und Ablageordner für Unraid.
PSAGENT_TSA_URL = env("PSAGENT_TSA_URL", "")
PSAGENT_TSA_CA_PATH = env("PSAGENT_TSA_CA_PATH", "")
PSAGENT_WITNESS_TO = env_list("PSAGENT_WITNESS_TO")
PSAGENT_WITNESS_DIR = env("PSAGENT_WITNESS_DIR", "")
# Zertifikatsliste (#18): Wurzelzertifikat(e) von Yubico für die PIV-Herstellerbescheinigung
# (PEM-Datei, von Yubico veröffentlicht) und die Seriennummern der zugelassenen YubiKeys.
PSAGENT_YUBICO_CA_PATH = env("PSAGENT_YUBICO_CA_PATH", "")
PSAGENT_YUBIKEY_SERIALS = env_list("PSAGENT_YUBIKEY_SERIALS")
# Wurzelzertifikat(e) der FIDO-Bescheinigung von Yubico (PEM): Nur damit bescheinigte Passkeys
# bestätigen Änderungen in der Nutzerverwaltung (#95).
PSAGENT_YUBICO_FIDO_CA_PATH = env("PSAGENT_YUBICO_FIDO_CA_PATH", "")
PSAGENT_RETENTION_YEARS = int(env("PSAGENT_RETENTION_YEARS", "3"))
if PSAGENT_RETENTION_YEARS < 1:
    raise ImproperlyConfigured("PSAGENT_RETENTION_YEARS muss mindestens 1 sein.")

ROOT_URLCONF = "psagent.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.csp",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "emergency.context.offline_binder",
                "privacy.context.retention",
                "psagent.menu.context",
                "training.context.training",
            ],
        },
    },
]

WSGI_APPLICATION = "psagent.wsgi.application"

DATABASES = {"default": postgres(env("POSTGRES_PASSWORD", ""))}

# Argon2 zuerst: aktueller Standard für Passwort-Hashes.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "de-de"
TIME_ZONE = "Europe/Berlin"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
# Im Betrieb (prod) und beim Image-Bau (collect): komprimiert, mit Prüfsumme im Dateinamen (#22).
WHITENOISE_STORAGES: dict[str, dict[str, Any]] = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Hochgeladene Dateien (GAL); liegen nie im Repo (.gitignore: v2/media/).
MEDIA_URL = "media/"
MEDIA_ROOT = Path(env("PSAGENT_MEDIA_ROOT", str(BASE_DIR / "media")))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Sitzungen laufen nach 8 Stunden ab; am Vereins-Tablet kommt später ein
# kürzeres Abmelden nach jedem Vorgang dazu (Konzept, Abschnitt 5).
SESSION_COOKIE_AGE = 60 * 60 * 8
# Wie Djangos Datenbank-Sitzungen, schreibt aber beim Verlängern nur das Ablaufdatum.
SESSION_ENGINE = "accounts.sessions"

# Grundschutz in allen Umgebungen
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CONTENT_TYPE_NOSNIFF = True

# Content-Security-Policy: nur eigene Quellen, Skripte und Styles mit Nonce.
SECURE_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF, CSP.NONCE],
    "style-src": [CSP.SELF, CSP.NONCE],
    "img-src": [CSP.SELF, "data:"],
    "object-src": [CSP.NONE],
    "base-uri": [CSP.SELF],
    "form-action": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    # Django nennt bei abgelehnten Anfragen den Pfad, bei Einrichtungslinks also samt Token.
    "formatters": {"private": {"()": "psagent.log_privacy.SetupLinkFormatter"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "private"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
