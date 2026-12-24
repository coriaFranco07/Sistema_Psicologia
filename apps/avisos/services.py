"""Quien recibe cada notificacion. Ningun error de aqui puede frenar la accion del usuario."""

import logging
import threading
from urllib.parse import urlparse

from django.contrib.auth import get_user_model
from django.db import connection

from . import webpush
from .models import Suscripcion

logger = logging.getLogger(__name__)

# La pantalla de bloqueo la puede ver cualquiera: el aviso no lleva detalles clinicos.
CUERPO = "Tocá para verlo en MenteClara."


def _en_segundo_plano(funcion, *args):
    threading.Thread(target=funcion, args=args, daemon=True).start()


def _mandar(suscripciones, datos):
    vencidas = []
    for pk, endpoint, p256dh, auth in suscripciones:
        try:
            if not webpush.enviar(endpoint, p256dh, auth, datos):
                vencidas.append(pk)
        except Exception:
            logger.warning("No se pudo mandar una notificacion", exc_info=True)
    if vencidas:
        try:
            Suscripcion.objects.filter(pk__in=vencidas).delete()
        finally:
            connection.close()


def avisar_usuarios(usuarios, titulo, url="", cuerpo=CUERPO, etiqueta=""):
    try:
        suscripciones = list(
            Suscripcion.objects.filter(usuario__in=usuarios, usuario__is_active=True)
            .values_list("pk", "endpoint", "p256dh", "auth")
        )
        if not suscripciones:
            return
        partes = urlparse(url or "")
        destino = (partes.path or "/app/") + (f"?{partes.query}" if partes.query else "")
        datos = {"titulo": titulo, "cuerpo": cuerpo, "url": destino, "etiqueta": etiqueta}
        _en_segundo_plano(_mandar, suscripciones, datos)
    except Exception:
        logger.exception("No se pudo preparar la notificacion")


def avisar_persona(persona, titulo, url="", **extra):
    """Avisa a un Paciente o Psicologo (su usuario es el DNI)."""
    if persona.dni is None:  # paciente sin cuenta
        return
    avisar_usuarios(get_user_model().objects.filter(username=str(persona.dni)), titulo, url, **extra)


def avisar_email(email, titulo, url=""):
    """Para los avisos que ya salen por mail: busca de quien es esa direccion."""
    from apps.usuario.models import Paciente, Psicologo

    if not email:
        return
    dnis = [
        str(dni)
        for modelo in (Paciente, Psicologo)
        for dni in modelo.objects.filter(email__iexact=email).values_list("dni", flat=True)
    ]
    if dnis:
        avisar_usuarios(get_user_model().objects.filter(username__in=dnis), titulo, url)


def avisar_admins(titulo, url=""):
    avisar_usuarios(get_user_model().objects.filter(is_staff=True), titulo, url)
