"""Cifrado simetrico para secretos guardados en la base (tokens de Mercado Pago).

La clave sale de AGENDA_ENCRYPTION_KEY (recomendado en produccion, una clave
Fernet generada con `Fernet.generate_key()`) o, si no esta, se deriva de
SECRET_KEY. Si se cambia la clave, los psicologos tienen que volver a conectar
su Mercado Pago.
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet():
    key = getattr(settings, "AGENDA_ENCRYPTION_KEY", "") or ""
    if not key:
        digest = hashlib.sha256(("agenda-tokens:" + settings.SECRET_KEY).encode("utf-8")).digest()
        key = base64.urlsafe_b64encode(digest).decode("ascii")
    return Fernet(key.encode("ascii") if isinstance(key, str) else key)


def encrypt(value):
    if not value:
        return ""
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(value):
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""
