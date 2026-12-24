import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from django.core.exceptions import ImproperlyConfigured


BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env_file(env_path):
    values = {}
    if not env_path.exists():
        return values

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


ENV_VALUES = _load_env_file(BASE_DIR / ".env")


def env(name, default=""):
    return os.getenv(name, ENV_VALUES.get(name, default))



def env_bool(name, default=False):
    return env(name, "true" if default else "false").strip().lower() in {"1", "true", "yes", "on"}


def env_list(name, default=""):
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


# --- Seguridad -------------------------------------------------------------
# DEBUG es False salvo que se active explicitamente (DJANGO_DEBUG=true en .env
# para desarrollo local). Nunca dejar DEBUG activo en produccion.
DEBUG = env_bool("DJANGO_DEBUG", False)
RUNNING_TESTS = "test" in sys.argv

SECRET_KEY = env("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if DEBUG or RUNNING_TESTS:
        # Clave solo para desarrollo local y tests; no sirve para produccion.
        SECRET_KEY = "dev-only-insecure-key-do-not-use-in-production"
    else:
        raise ImproperlyConfigured(
            "Falta DJANGO_SECRET_KEY. Definila como variable de entorno o en .env "
            "(ver .env.example)."
        )

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
# Origenes permitidos para el WebSocket del chat (ademas de ALLOWED_HOSTS).
WEBSOCKET_ALLOWED_ORIGINS = env_list("WEBSOCKET_ALLOWED_ORIGINS")

if not DEBUG and not RUNNING_TESTS:
    # Cookies solo por HTTPS, HSTS y redireccion a HTTPS. Si el sitio esta detras
    # de un proxy que termina TLS, definir DJANGO_BEHIND_PROXY=true.
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
    SECURE_HSTS_SECONDS = int(env("DJANGO_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = False
    if env_bool("DJANGO_BEHIND_PROXY", False):
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "apps.parametro.apps.ParametroConfig",
    "apps.usuario.apps.UsuarioConfig",
    "apps.datos_personales.apps.DatosPersonalesConfig",
    "apps.chat.apps.ChatConfig",
    "apps.agenda.apps.AgendaConfig",
    "apps.clinica.apps.ClinicaConfig",
    "apps.avisos.apps.AvisosConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "principal.urls"
ASGI_APPLICATION = "principal.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "principal.context_processors.panel_context",
            ],
        },
    },
]

WSGI_APPLICATION = "principal.wsgi.application"


def _database_from_url(url):
    """Parsea DATABASE_URL (postgres://user:pass@host:5432/db) sin dependencias extra."""
    parsed = urlparse(url)
    if parsed.scheme in {"postgres", "postgresql"}:
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": parsed.path.lstrip("/"),
            "USER": unquote(parsed.username or ""),
            "PASSWORD": unquote(parsed.password or ""),
            "HOST": parsed.hostname or "",
            "PORT": str(parsed.port or ""),
            "CONN_MAX_AGE": int(env("DB_CONN_MAX_AGE", "60")),
        }
    raise ImproperlyConfigured(
        "DATABASE_URL no soportada: usa postgres://usuario:clave@host:5432/base"
    )


_DATABASE_URL = env("DATABASE_URL", "")
DATABASES = {
    "default": _database_from_url(_DATABASE_URL)
    if _DATABASE_URL
    else {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}


AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


LANGUAGE_CODE = "es-ar"
TIME_ZONE = "America/Argentina/Buenos_Aires"
USE_I18N = True
USE_TZ = True


STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = Path(env("DJANGO_MEDIA_ROOT", str(BASE_DIR / "media")))
# En produccion con nginx: "/protected-media/" (location internal; ver deploy/nginx.conf).
MEDIA_X_ACCEL_PREFIX = env("MEDIA_X_ACCEL_PREFIX", "")
STATIC_ROOT = Path(env("DJANGO_STATIC_ROOT", str(STATIC_ROOT)))


DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTHENTICATION_BACKENDS = [
    "principal.auth_backends.ActiveProfileModelBackend",
]

# El enlace de recuperacion de contrasena vence a las 2 horas.
PASSWORD_RESET_TIMEOUT = 60 * 60 * 2

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "usuario:psicologo_list"
LOGOUT_REDIRECT_URL = "login"


# URL publica del sitio (para enlaces en emails fuera de un request, ej. avisos del chat).
SITE_URL = env("SITE_URL", "").rstrip("/")

# Mercado Pago: cada psicologo conecta su cuenta por OAuth (ver apps/agenda/mercadopago.py).
MP_CLIENT_ID = env("MP_CLIENT_ID", "")
MP_CLIENT_SECRET = env("MP_CLIENT_SECRET", "")
MP_WEBHOOK_SECRET = env("MP_WEBHOOK_SECRET", "")
MP_AUTH_URL = env("MP_AUTH_URL", "https://auth.mercadopago.com.ar/authorization")
# Google Meet automatico: cada psicologo conecta su cuenta (ver apps/agenda/google_meet.py).
GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = env("GOOGLE_CLIENT_SECRET", "")
# Recordatorio automatico por WhatsApp (ver apps/agenda/whatsapp.py). Sin token no manda nada.
WHATSAPP_TOKEN = env("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_ID = env("WHATSAPP_PHONE_ID", "")
WHATSAPP_APP_SECRET = env("WHATSAPP_APP_SECRET", "")
WHATSAPP_VERIFY_TOKEN = env("WHATSAPP_VERIFY_TOKEN", "")
WHATSAPP_API_VERSION = env("WHATSAPP_API_VERSION", "v27.0")
WHATSAPP_PLANTILLA = env("WHATSAPP_PLANTILLA", "recordatorio_turno")
WHATSAPP_IDIOMA = env("WHATSAPP_IDIOMA", "es_AR")
WHATSAPP_CUPO_MENSUAL = int(env("WHATSAPP_CUPO_MENSUAL", "100"))  # por psicologo
# Factura electronica de ARCA (ver apps/agenda/arca.py). Sin certificado no se ofrece.
ARCA_CUIT = env("ARCA_CUIT", "")
ARCA_CERT = env("ARCA_CERT", "")
ARCA_KEY = env("ARCA_KEY", "")
ARCA_PRODUCCION = env_bool("ARCA_PRODUCCION", False)
# Clave Fernet para cifrar los tokens de Mercado Pago (si falta, se deriva de SECRET_KEY).
AGENDA_ENCRYPTION_KEY = env("AGENDA_ENCRYPTION_KEY", "")
# Clave Fernet de las historias clinicas. Si se pierde, NO se pueden recuperar.
CLINICA_ENCRYPTION_KEY = env("CLINICA_ENCRYPTION_KEY", "")
if not CLINICA_ENCRYPTION_KEY and not DEBUG and not RUNNING_TESTS:
    raise ImproperlyConfigured(
        "Falta CLINICA_ENCRYPTION_KEY: cifra las historias clínicas. Generala una vez, "
        "guardá una copia fuera del servidor y definila en .env (ver .env.example)."
    )

CORREO_OFICIAL = env("CORREO_OFICIAL", "no-reply@menteclara.local")
PASSWORD_CORREO = env("PASSWORD_CORREO", "")


def _infer_email_host(address):
    domain = address.split("@", 1)[1].lower() if "@" in address else ""
    if domain in {"gmail.com", "googlemail.com"}:
        return "smtp.gmail.com"
    if domain in {"outlook.com", "hotmail.com", "live.com", "office365.com"}:
        return "smtp.office365.com"
    if domain:
        return f"smtp.{domain}"
    return "localhost"


def _normalize_email_password(host, password):
    if host == "smtp.gmail.com":
        return "".join(password.split())
    return password


EMAIL_BACKEND = env(
    "EMAIL_BACKEND",
    "django.core.mail.backends.smtp.EmailBackend" if PASSWORD_CORREO else "django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = env("EMAIL_HOST", _infer_email_host(CORREO_OFICIAL))
EMAIL_PORT = int(env("EMAIL_PORT", "587"))
EMAIL_HOST_USER = env("EMAIL_HOST_USER", CORREO_OFICIAL)
EMAIL_HOST_PASSWORD = _normalize_email_password(EMAIL_HOST, env("EMAIL_HOST_PASSWORD", PASSWORD_CORREO))
EMAIL_USE_TLS = env("EMAIL_USE_TLS", "true").lower() in {"1", "true", "yes", "on"}
EMAIL_USE_SSL = env("EMAIL_USE_SSL", "false").lower() in {"1", "true", "yes", "on"}
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", CORREO_OFICIAL)
SERVER_EMAIL = CORREO_OFICIAL


# --- Logs ------------------------------------------------------------------
# A la consola (journalctl / logs de la plataforma). Los errores 500 tambien se
# mandan por mail a ADMINS si DJANGO_ADMINS esta definido ("Nombre:mail,...").
ADMINS = [tuple(item.split(":", 1)) for item in env_list("DJANGO_ADMINS") if ":" in item]
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"simple": {"format": "{asctime} {levelname} {name}: {message}", "style": "{"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "simple"},
        "mail_admins": {"class": "django.utils.log.AdminEmailHandler", "level": "ERROR", "filters": ["require_debug_false"]},
    },
    "filters": {"require_debug_false": {"()": "django.utils.log.RequireDebugFalse"}},
    "root": {"handlers": ["console"], "level": env("DJANGO_LOG_LEVEL", "INFO")},
    "loggers": {
        "django.request": {"handlers": ["console", "mail_admins"], "level": "ERROR", "propagate": False},
    },
}
