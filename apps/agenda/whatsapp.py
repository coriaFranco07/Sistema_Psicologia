"""Recordatorio por WhatsApp.

A mano: arma el link wa.me y el psicologo lo manda desde su telefono.
Automatico: lo manda el sistema con la cuenta de WhatsApp Business (ver mas abajo).
"""

import hashlib
import hmac
import json
import logging
import re
import urllib.error
import urllib.request
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.utils import timezone

from apps.avisos.models import Suscripcion

from .models import BajaWhatsApp, MensajeWhatsApp, Turno

logger = logging.getLogger(__name__)

DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def normalizar_telefono(telefono):
    """Celular argentino -> 549 + area + numero. Devuelve "" si no se entiende."""
    numero = re.sub(r"\D", "", str(telefono or "")).lstrip("0")
    if numero.startswith("54"):
        numero = numero[2:].removeprefix("9").lstrip("0")
    if len(numero) == 12:
        # 0261 15 555 1234: el 15 va despues del codigo de area (2 a 4 numeros).
        for corte in (2, 3, 4):
            if numero[corte:corte + 2] == "15":
                numero = numero[:corte] + numero[corte + 2:]
                break
    return f"549{numero}" if len(numero) == 10 else ""


def link_recordatorio(turno, persona=None):
    persona = persona or turno.paciente
    numero = normalizar_telefono(persona.telefono_contacto)
    if not numero or not turno.es_activo:
        return ""
    inicio = timezone.localtime(turno.inicio)
    nombre = (persona.nombres.split() or [""])[0].title()
    texto = f"Hola {nombre}! Te recuerdo nuestro encuentro del {inicio:%d/%m} a las {inicio:%H:%M} h."
    if turno.lugar:
        texto += f" Te espero en {turno.lugar}."
    if turno.link_sala:
        texto += f" Nos conectamos acá: {turno.link_sala}"
    texto += " Si no podés, avisame. ¡Gracias!"
    return f"https://wa.me/{numero}?text={quote(texto)}"


# --- Envio automatico (WhatsApp Cloud API de Meta) ----------------------------
#
# Un solo mensaje por turno y telefono, el dia antes, y solo si el paciente no tiene las
# notificaciones activadas. Meta cobra cada mensaje, por eso hay un cupo por mes y
# por psicologo. Nunca lleva nada clinico: solo con quien, que dia y a que hora.

API_BASE = "https://graph.facebook.com"
HORAS_ANTES = 24
HORA_DESDE, HORA_HASTA = 8, 21  # no se despierta a nadie
MAX_INTENTOS = 3


class WhatsAppError(Exception):
    """`rechazado`: Meta respondio que no, asi que el mensaje seguro no salio."""

    def __init__(self, mensaje, rechazado=False):
        super().__init__(mensaje)
        self.rechazado = rechazado


def esta_configurado():
    return bool(settings.WHATSAPP_TOKEN and settings.WHATSAPP_PHONE_ID)


def _request(payload, timeout=15):
    """Punto unico de salida a Meta, para mockear en los tests."""
    url = f"{API_BASE}/{settings.WHATSAPP_API_VERSION}/{settings.WHATSAPP_PHONE_ID}/messages"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {settings.WHATSAPP_TOKEN}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            codigo = json.loads(exc.read().decode("utf-8"))["error"]["code"]
        except (ValueError, KeyError, TypeError):
            codigo = ""
        raise WhatsAppError(f"Meta respondio {exc.code} (codigo {codigo})", rechazado=True) from exc
    except (OSError, ValueError) as exc:
        raise WhatsAppError("No se pudo contactar a Meta") from exc


def _enviar_plantilla(turno, telefono, persona):
    inicio = timezone.localtime(turno.inicio)
    datos = {
        "paciente": (persona.nombres.split() or [""])[0].title(),
        "profesional": turno.psicologo.nombres,
        "dia": f"{DIAS[inicio.weekday()]} {inicio:%d/%m}",
        "hora": f"{inicio:%H:%M}",
    }
    respuesta = _request(
        {
            "messaging_product": "whatsapp",
            "to": telefono,
            "type": "template",
            "template": {
                "name": settings.WHATSAPP_PLANTILLA,
                "language": {"code": settings.WHATSAPP_IDIOMA},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "parameter_name": nombre, "text": valor} for nombre, valor in datos.items()
                        ],
                    }
                ],
            },
        }
    )
    try:
        return respuesta["messages"][0]["id"]
    except (KeyError, IndexError, TypeError) as exc:
        raise WhatsAppError("Meta no devolvio el numero de mensaje") from exc


def usados_este_mes(psicologo, ahora=None):
    """Los que fallaron no se cobran, asi que no gastan cupo."""
    inicio_mes = timezone.localtime(ahora).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (
        MensajeWhatsApp.objects.filter(psicologo=psicologo, creado_en__gte=inicio_mes)
        .exclude(estado=MensajeWhatsApp.FALLO)
        .count()
    )


def _tiene_notificaciones(paciente):
    return paciente.dni is not None and Suscripcion.objects.filter(
        usuario__username=str(paciente.dni), usuario__is_active=True
    ).exists()


def enviar_recordatorios(ahora=None):
    """Lo llama `procesar_agenda` cada 10 minutos. Devuelve cuantos salieron."""
    ahora = ahora or timezone.now()
    if not esta_configurado() or not HORA_DESDE <= timezone.localtime(ahora).hour < HORA_HASTA:
        return 0
    turnos = Turno.objects.select_related("psicologo", "paciente", "grupo").filter(
        estado=Turno.ESTADO_CONFIRMADO,
        psicologo__config_agenda__whatsapp_automatico=True,
        inicio__gt=ahora + timedelta(hours=1),
        inicio__lte=ahora + timedelta(hours=HORAS_ANTES),
    )
    enviados = 0
    for turno in turnos.order_by("inicio"):
        vistos = set()  # dos personas con el mismo celular reciben uno solo
        for parte in turno.partes:
            telefono = normalizar_telefono(parte.paciente.telefono_contacto)
            if parte.es_parte and (parte.aviso_no_va_en or telefono in vistos):
                continue
            vistos.add(telefono)
            enviados += _recordar(turno, parte.paciente, telefono, ahora)
    return enviados


def _recordar(turno, persona, telefono, ahora):
    if not telefono or _tiene_notificaciones(persona) or BajaWhatsApp.objects.filter(telefono=telefono).exists():
        return False
    anteriores = MensajeWhatsApp.objects.filter(turno=turno, inicio=turno.inicio)
    if turno.grupo_id:
        anteriores = anteriores.filter(telefono=telefono)
    anterior = anteriores.first()
    if anterior and (anterior.estado != MensajeWhatsApp.FALLO or not 0 < anterior.intentos < MAX_INTENTOS):
        return False
    if usados_este_mes(turno.psicologo, ahora) >= settings.WHATSAPP_CUPO_MENSUAL:
        return False
    return _enviar_uno(turno, persona, telefono, anterior, ahora)


def _enviar_uno(turno, persona, telefono, mensaje, ahora):
    # Se anota antes de mandar: si el proceso se corta, no se manda dos veces.
    if mensaje is None:
        mensaje, nuevo = MensajeWhatsApp.objects.get_or_create(
            turno=turno,
            inicio=turno.inicio,
            telefono=telefono,
            defaults={"psicologo": turno.psicologo, "intentos": 1, "creado_en": ahora},
        )
        if not nuevo:
            return False
    else:
        tomado = MensajeWhatsApp.objects.filter(pk=mensaje.pk, intentos=mensaje.intentos, estado=MensajeWhatsApp.FALLO)
        if not tomado.update(intentos=mensaje.intentos + 1, estado=MensajeWhatsApp.ENVIADO, telefono=telefono):
            return False
        mensaje.refresh_from_db()
    try:
        mensaje.wamid = _enviar_plantilla(turno, telefono, persona)
    except WhatsAppError as exc:
        logger.warning("No salio el WhatsApp del turno %s: %s", turno.pk, exc)
        if exc.rechazado:  # si no hubo respuesta pudo haber salido: no se reintenta
            mensaje.estado = MensajeWhatsApp.FALLO
            mensaje.save(update_fields=["estado"])
        return False
    mensaje.save(update_fields=["wamid"])
    return True


# --- Avisos de Meta (webhook) ---------------------------------------------------

def firma_valida(cuerpo, firma):
    if not settings.WHATSAPP_APP_SECRET:
        return False
    esperada = hmac.new(settings.WHATSAPP_APP_SECRET.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={esperada}".encode(), firma.encode())


def procesar_aviso(datos):
    """Entregado, leido o fallo; y los pacientes que respondieron BAJA."""
    for entrada in datos.get("entry") or []:
        for cambio in entrada.get("changes") or []:
            valor = cambio.get("value") or {}
            for estado in valor.get("statuses") or []:
                _actualizar_estado(estado.get("id"), estado.get("status"))
            for mensaje in valor.get("messages") or []:
                texto = (mensaje.get("text") or {}).get("body") or (mensaje.get("button") or {}).get("text") or ""
                telefono = normalizar_telefono(mensaje.get("from"))
                # Solo la palabra: lo que escriba el paciente no se guarda ni se lee.
                if telefono and re.sub(r"\W", "", texto).upper() == "BAJA":
                    BajaWhatsApp.objects.get_or_create(telefono=telefono)


def _actualizar_estado(wamid, estado):
    # Meta puede mandar los avisos desordenados: un leido no vuelve a entregado.
    anteriores = {
        "delivered": (MensajeWhatsApp.ENTREGADO, [MensajeWhatsApp.ENVIADO]),
        "read": (MensajeWhatsApp.LEIDO, [MensajeWhatsApp.ENVIADO, MensajeWhatsApp.ENTREGADO]),
        "failed": (MensajeWhatsApp.FALLO, [MensajeWhatsApp.ENVIADO]),
    }
    if not wamid or estado not in anteriores:
        return
    nuevo, desde = anteriores[estado]
    cambios = {"estado": nuevo}
    if nuevo == MensajeWhatsApp.FALLO:
        cambios["intentos"] = MAX_INTENTOS  # el numero no recibe WhatsApp: insistir no sirve
    MensajeWhatsApp.objects.filter(wamid=wamid, estado__in=desde).update(**cambios)
