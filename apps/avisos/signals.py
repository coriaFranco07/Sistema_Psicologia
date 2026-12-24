from django.contrib.auth.signals import user_logged_out
from django.dispatch import receiver

from .models import Suscripcion


@receiver(user_logged_out)
def olvidar_dispositivo(sender, request, user, **kwargs):
    # Al cerrar sesion, ese navegador deja de recibir avisos de esta cuenta.
    session = getattr(request, "session", None)
    if session is not None and session.session_key:
        Suscripcion.objects.filter(session_key=session.session_key).delete()
