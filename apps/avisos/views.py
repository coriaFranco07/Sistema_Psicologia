import json

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponse, JsonResponse
from django.views import View

from . import webpush
from .models import Suscripcion

MAXIMO_POR_USUARIO = 10


def _datos(request):
    try:
        datos = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return {}
    return datos if isinstance(datos, dict) else {}


class ClaveView(LoginRequiredMixin, View):
    def get(self, request):
        return JsonResponse({"clave": webpush.clave_publica()})


class SuscribirView(LoginRequiredMixin, View):
    def post(self, request):
        datos = _datos(request)
        claves = datos.get("keys") if isinstance(datos.get("keys"), dict) else {}
        endpoint = str(datos.get("endpoint") or "")
        p256dh, auth = str(claves.get("p256dh") or ""), str(claves.get("auth") or "")
        try:
            validas = len(webpush.desde_b64(p256dh)) == 65 and len(webpush.desde_b64(auth)) == 16
        except ValueError:
            validas = False
        if not validas or len(endpoint) > 1000 or not webpush.endpoint_permitido(endpoint):
            return HttpResponse(status=400)
        if request.session.session_key is None:
            request.session.save()
        # El mismo navegador pasa a ser de quien tiene la sesion abierta ahora.
        Suscripcion.objects.update_or_create(
            endpoint=endpoint,
            defaults={
                "usuario": request.user,
                "p256dh": p256dh,
                "auth": auth,
                "session_key": request.session.session_key,
            },
        )
        sobrantes = request.user.suscripciones_push.order_by("-creada", "-pk")[MAXIMO_POR_USUARIO:]
        Suscripcion.objects.filter(pk__in=[s.pk for s in sobrantes]).delete()
        return HttpResponse(status=204)


class BajaView(LoginRequiredMixin, View):
    def post(self, request):
        request.user.suscripciones_push.filter(endpoint=str(_datos(request).get("endpoint") or "")).delete()
        return HttpResponse(status=204)
