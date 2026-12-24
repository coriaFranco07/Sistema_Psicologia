"""Links de Google Meet automaticos para los turnos virtuales.

Cada psicologo conecta SU cuenta de Google por OAuth. Por cada turno virtual
confirmado se crea un evento con Meet en su calendario (solo con las iniciales
del paciente y sin invitados) y el link queda guardado en el turno. Si el
psicologo cargo una sala propia o un link para ese turno, no se genera nada.

Configuracion (variables de entorno): GOOGLE_CLIENT_ID y GOOGLE_CLIENT_SECRET,
de un cliente OAuth "Aplicacion web" con la Google Calendar API habilitada. La
URI de redireccionamiento es <sitio>/agenda/google/callback/.

Un fallo de Google nunca impide reservar, cambiar o cancelar un turno.
"""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import MODALIDAD_VIRTUAL, ConfiguracionAgenda, Turno

logger = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
# Permiso minimo: eventos de los calendarios propios.
SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"
# Tope de links que se generan de una vez (al conectar la cuenta).
MAXIMO_POR_TANDA = 30


class GoogleError(Exception):
    def __init__(self, mensaje, *, codigo=None, detalle=""):
        super().__init__(mensaje)
        self.codigo = codigo
        self.detalle = detalle


def esta_configurado():
    return bool(getattr(settings, "GOOGLE_CLIENT_ID", "") and getattr(settings, "GOOGLE_CLIENT_SECRET", ""))


def _request(method, url, *, token=None, payload=None, form=None, timeout=10):
    """Hace la llamada HTTP y devuelve el JSON. Punto unico para mockear en tests."""
    headers = {"Accept": "application/json"}
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        detalle = exc.read().decode("utf-8", errors="ignore")[:500]
        logger.warning("Google respondio %s en %s: %s", exc.code, url.split("?")[0], detalle)
        raise GoogleError(f"Google respondio {exc.code}", codigo=exc.code, detalle=detalle) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        logger.warning("No se pudo contactar a Google: %s", exc)
        raise GoogleError("No se pudo contactar a Google") from exc


# --- OAuth ---------------------------------------------------------------

def url_autorizacion(*, state, redirect_uri):
    params = urllib.parse.urlencode(
        {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )
    return f"{AUTH_URL}?{params}"


def _pedir_token(**datos):
    return _request(
        "POST",
        TOKEN_URL,
        form={"client_id": settings.GOOGLE_CLIENT_ID, "client_secret": settings.GOOGLE_CLIENT_SECRET, **datos},
    )


def conectar(config, *, code, redirect_uri):
    """Canjea el codigo y guarda los tokens. Lanza GoogleError si falta el permiso."""
    data = _pedir_token(grant_type="authorization_code", code=code, redirect_uri=redirect_uri)
    if SCOPE not in data.get("scope", "").split() or not data.get("refresh_token"):
        raise GoogleError("Falta el permiso de calendario")
    config.guardar_tokens_google(
        access_token=data["access_token"], refresh_token=data["refresh_token"], expires_in=data.get("expires_in")
    )
    config.save()


def desconectar(config):
    token = config.google_refresh_token
    config.desconectar_google()
    config.save()
    if token:
        try:
            _request("POST", REVOKE_URL, form={"token": token})
        except GoogleError:
            pass  # Ya borramos los tokens; el permiso tambien se puede quitar desde Google.


def _token_vigente(config):
    if config.google_token_expira and config.google_token_expira - timezone.now() > timedelta(minutes=2):
        return config.google_access_token
    try:
        data = _pedir_token(grant_type="refresh_token", refresh_token=config.google_refresh_token)
    except GoogleError as exc:
        if "invalid_grant" in exc.detalle:  # El permiso se revoco o vencio: hay que reconectar.
            config.desconectar_google()
            config.save()
        raise
    config.guardar_tokens_google(
        access_token=data["access_token"],
        refresh_token=config.google_refresh_token,
        expires_in=data.get("expires_in"),
    )
    config.save()
    return data["access_token"]


# --- Eventos ----------------------------------------------------------------

def _horario(turno):
    return {"start": {"dateTime": turno.inicio.isoformat()}, "end": {"dateTime": turno.fin.isoformat()}}


def _iniciales(turno):
    return "".join(f"{parte[0].upper()}." for parte in turno.paciente.nombres.split()[:3])


def _crear(token, turno):
    evento = _request(
        "POST",
        f"{EVENTS_URL}?conferenceDataVersion=1",
        token=token,
        payload={
            "summary": f"Sesión {_iniciales(turno)}",
            **_horario(turno),
            "conferenceData": {
                "createRequest": {"requestId": uuid.uuid4().hex, "conferenceSolutionKey": {"type": "hangoutsMeet"}}
            },
        },
    )
    link = evento.get("hangoutLink", "")
    if not link and evento.get("id"):  # A veces Meet tarda un instante en quedar listo.
        link = _request("GET", f"{EVENTS_URL}/{urllib.parse.quote(evento['id'])}", token=token).get("hangoutLink", "")
    return evento.get("id", ""), link


def _guardar(turno, event_id, link):
    turno.google_event_id, turno.meet_link = event_id, link
    Turno.objects.filter(pk=turno.pk).update(google_event_id=event_id, meet_link=link)


def sincronizar(turno):
    """Deja el evento de Google de acuerdo con el turno (crear, mover o borrar).

    Los turnos que ya pasaron no se tocan.
    """
    if turno.fin <= timezone.now():
        return
    config = ConfiguracionAgenda.para(turno.psicologo)
    if not config.google_conectado:
        return
    corresponde = (
        turno.estado == Turno.ESTADO_CONFIRMADO
        and turno.modalidad == MODALIDAD_VIRTUAL
        and not turno.link_videollamada
        and not config.link_videollamada
    )
    if not corresponde and not turno.google_event_id:
        return
    try:
        token = _token_vigente(config)
        if not turno.google_event_id:
            _guardar(turno, *_crear(token, turno))
            return
        url = f"{EVENTS_URL}/{urllib.parse.quote(turno.google_event_id)}"
        try:
            if corresponde:
                evento = _request("PATCH", url, token=token, payload=_horario(turno))
                _guardar(turno, turno.google_event_id, evento.get("hangoutLink") or turno.meet_link)
                return
            _request("DELETE", url, token=token)
        except GoogleError as exc:
            if exc.codigo not in (404, 410):
                raise
            if corresponde:  # Lo borraron a mano desde Google: se crea de nuevo.
                _guardar(turno, *_crear(token, turno))
                return
        _guardar(turno, "", "")
    except (GoogleError, KeyError):
        logger.warning("No se pudo actualizar el Meet del turno %s", turno.pk)


def sincronizar_pendientes(psicologo):
    """Genera los links de los proximos turnos virtuales que todavia no tienen."""
    turnos = Turno.objects.select_related("psicologo", "paciente").filter(
        psicologo=psicologo,
        estado=Turno.ESTADO_CONFIRMADO,
        modalidad=MODALIDAD_VIRTUAL,
        inicio__gt=timezone.now(),
        google_event_id="",
        link_videollamada="",
    ).order_by("inicio")[:MAXIMO_POR_TANDA]
    for turno in turnos:
        sincronizar(turno)
