"""Archivos subidos por los usuarios (fotos y titulos) con control de acceso.

Nunca se sirven como archivos publicos:
- Titulos (PDF): solo el staff y el propio psicologo (o quien lo subio en su
  solicitud).
- Fotos de DNI y de identidad de las solicitudes: solo staff.
- Fotos de perfil: cualquier usuario logueado.
- Archivos del chat: solo las dos personas de la conversacion, ni siquiera el
  staff, porque pueden ser estudios o informes de salud.
- Comprobantes de transferencia: solo el psicologo y el paciente de ese pago.
- Cualquier otro archivo: solo staff.

En produccion Django solo decide el permiso y le pide a nginx que entregue el
archivo con X-Accel-Redirect (MEDIA_X_ACCEL_PREFIX, ver deploy/nginx.conf).
"""

import mimetypes
import os

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import FileResponse, Http404, HttpResponse
from django.utils._os import safe_join

from apps.agenda.models import AvisoTransferencia
from apps.chat.models import ChatMessage
from apps.usuario.models import Psicologo, PsicologoPendiente


def _puede_ver(user, path):
    if path.startswith("chat/"):
        message = ChatMessage.objects.select_related("id_conversation").filter(adjunto=path).first()
        return bool(message) and str(user.username) in message.id_conversation.participant_usernames
    if path.startswith("transferencias/"):
        aviso = AvisoTransferencia.objects.select_related("psicologo", "paciente").filter(comprobante=path).first()
        return bool(aviso) and str(user.username) in (str(aviso.psicologo.dni), str(aviso.paciente.dni))
    if user.is_staff or user.is_superuser:
        return True
    if path.startswith("personas/fotos/"):
        return True
    if path.startswith("psicologos/titulos/"):
        username = str(user.username)
        if not username.isdigit():
            return False
        dni = int(username)
        return (
            Psicologo.objects.filter(titulo=path, dni=dni).exists()
            or PsicologoPendiente.objects.filter(titulo=path, dni=dni).exists()
        )
    return False


def media_protegida(request, path):
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    path = path.replace("\\", "/").lstrip("/")
    try:
        full_path = safe_join(settings.MEDIA_ROOT, path)
    except Exception:
        raise Http404
    if not _puede_ver(request.user, path):
        raise Http404

    prefix = getattr(settings, "MEDIA_X_ACCEL_PREFIX", "")
    content_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
    if prefix:
        response = HttpResponse(content_type=content_type)
        response["X-Accel-Redirect"] = prefix.rstrip("/") + "/" + path
    else:
        if not os.path.isfile(full_path):
            raise Http404
        response = FileResponse(open(full_path, "rb"), content_type=content_type)
    response["Cache-Control"] = "private, max-age=3600"
    response["X-Content-Type-Options"] = "nosniff"
    return response
