"""Cifrado de la informacion clinica.

La clave es CLINICA_ENCRYPTION_KEY, una clave Fernet propia (separada de la de
la agenda). Si se pierde, las historias clinicas NO se pueden recuperar: hay que
guardar una copia fuera del servidor.

Para rotarla se ponen varias separadas por coma: la primera cifra y las demas
siguen sirviendo para leer lo viejo. En desarrollo y tests, si falta, se deriva
de SECRET_KEY; en produccion el sistema no arranca sin ella (ver settings).
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.db import models


class TextoIlegible(Exception):
    """El texto cifrado no se puede leer con la clave actual (nunca se muestra en blanco)."""


def _fernet():
    claves = [clave.strip() for clave in (settings.CLINICA_ENCRYPTION_KEY or "").split(",") if clave.strip()]
    if not claves:
        digest = hashlib.sha256(("clinica:" + settings.SECRET_KEY).encode("utf-8")).digest()
        claves = [base64.urlsafe_b64encode(digest).decode("ascii")]
    return MultiFernet([Fernet(clave.encode("ascii")) for clave in claves])


def cifrar(texto):
    return _fernet().encrypt(texto.encode("utf-8")).decode("ascii") if texto else ""


def descifrar(texto):
    if not texto:
        return ""
    try:
        return _fernet().decrypt(texto.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise TextoIlegible("No se pudo leer el texto cifrado con la clave actual.") from exc


class TextoCifradoField(models.TextField):
    """TextField que en la base guarda siempre el texto cifrado. No se puede filtrar por el."""

    def from_db_value(self, value, expression, connection):
        return descifrar(value) if value is not None else value

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        return cifrar(value) if value is not None else value
