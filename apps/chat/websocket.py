import asyncio
import json
import logging
import re
from collections import defaultdict
from importlib import import_module
from urllib.parse import urlparse

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.http.cookie import parse_cookie
from django.http.request import validate_host

from apps.usuario.models import PsicologoPaciente

from .models import ChatConversation, ChatMessage
from .services import get_chat_role_context, notify_recipient_of_new_message


logger = logging.getLogger(__name__)

WEBSOCKET_PATH_RE = re.compile(r"^/ws/chat/conversations/(?P<conversation_id>\d+)/$")
SessionStore = import_module(settings.SESSION_ENGINE).SessionStore


class ConversationConnectionRegistry:
    # Registro en memoria de conexiones activas por conversacion.
    # Sirve perfecto para desarrollo o despliegues de un solo proceso.
    def __init__(self):
        self._rooms = defaultdict(set)
        self._lock = asyncio.Lock()

    async def add(self, conversation_id, connection):
        async with self._lock:
            self._rooms[conversation_id].add(connection)

    async def remove(self, conversation_id, connection):
        async with self._lock:
            room = self._rooms.get(conversation_id)
            if not room:
                return
            room.discard(connection)
            if not room:
                self._rooms.pop(conversation_id, None)

    async def has_other_user(self, conversation_id, user_pk):
        async with self._lock:
            connections = list(self._rooms.get(conversation_id, set()))
        return any(
            getattr(connection.user, "pk", None) != user_pk for connection in connections
        )

    async def broadcast(self, conversation_id, payload):
        async with self._lock:
            connections = list(self._rooms.get(conversation_id, set()))
        if not connections:
            return
        await asyncio.gather(
            *(connection.send_message_payload(payload) for connection in connections),
            return_exceptions=True,
        )


registry = ConversationConnectionRegistry()


def origin_is_allowed(scope):
    """Defensa contra Cross-Site WebSocket Hijacking.

    La autenticacion del chat usa la cookie de sesion, que el navegador envia
    desde cualquier sitio. Los navegadores siempre mandan el header Origin en
    el handshake, asi que exigimos que sea un host propio (ALLOWED_HOSTS) o uno
    listado en WEBSOCKET_ALLOWED_ORIGINS.
    """
    headers = dict(scope.get("headers", []))
    origin = headers.get(b"origin", b"").decode("latin-1").strip()
    if not origin:
        return False
    if origin in getattr(settings, "WEBSOCKET_ALLOWED_ORIGINS", []):
        return True
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    return validate_host(parsed.hostname, settings.ALLOWED_HOSTS)


@sync_to_async
def get_authenticated_user_from_scope(scope):
    # Resolvemos el usuario leyendo la cookie de sesion del request WebSocket.
    raw_headers = dict(scope.get("headers", []))
    cookie_header = raw_headers.get(b"cookie", b"").decode("utf-8", errors="ignore")
    if not cookie_header:
        return None

    cookies = parse_cookie(cookie_header)
    session_key = cookies.get(settings.SESSION_COOKIE_NAME)
    if not session_key:
        return None

    session = SessionStore(session_key=session_key)
    user_id = session.get(SESSION_KEY)
    if not user_id:
        return None

    try:
        return get_user_model().objects.get(pk=user_id)
    except get_user_model().DoesNotExist:
        return None


@sync_to_async
def get_authorized_conversation(user, conversation_id):
    # La conversacion solo abre si el usuario pertenece a ella y el vinculo sigue activo.
    if user is None or not user.is_authenticated:
        return None, ""

    role, profile = get_chat_role_context(user)
    if profile is None:
        return None, role

    try:
        conversation = ChatConversation.objects.select_related(
            "id_psicologo",
            "id_paciente",
            "id_estado",
        ).get(pk=conversation_id)
    except ChatConversation.DoesNotExist:
        return None, role

    active_relationship_exists = PsicologoPaciente.objects.filter(
        id_psicologo=conversation.id_psicologo,
        id_paciente=conversation.id_paciente,
        id_estado__dsc_estado__iexact="ACTIVO",
        id_estado__flg_activo=True,
    ).exists()
    if not active_relationship_exists:
        return None, role

    if role == "psicologo" and conversation.id_psicologo_id != profile.pk:
        return None, role
    if role == "paciente" and conversation.id_paciente_id != profile.pk:
        return None, role

    return conversation, role


@sync_to_async
def persist_message(conversation_id, user_id, content):
    # Persistimos primero en base y luego reutilizamos ese payload para el broadcast.
    conversation = ChatConversation.objects.select_related(
        "id_psicologo",
        "id_paciente",
    ).get(pk=conversation_id)
    sender_user = get_user_model().objects.get(pk=user_id)
    message = ChatMessage(
        id_conversation=conversation,
        sender_user=sender_user,
        contenido=content,
    )
    message.save()
    return message.build_payload()


@sync_to_async
def get_own_attachment_payload(conversation_id, user_id, message_id):
    """El archivo ya se guardo por HTTP: solo se reenvia si es de quien avisa."""
    message = (
        ChatMessage.objects.select_related("id_conversation__id_psicologo", "id_conversation__id_paciente", "sender_user")
        .filter(pk=message_id, id_conversation=conversation_id, sender_user=user_id)
        .exclude(adjunto="")
        .first()
    )
    return message.build_payload() if message else None


class ChatSocketConnection:
    # Conexion individual de un participante dentro de una conversacion.
    def __init__(self, scope, receive, send):
        self.scope = scope
        self.receive = receive
        self.send = send
        self.user = None
        self.role = ""
        self.conversation = None

    async def send_json(self, payload):
        await self.send(
            {
                "type": "websocket.send",
                "text": json.dumps(payload, ensure_ascii=False),
            }
        )

    async def close(self, code):
        await self.send({"type": "websocket.close", "code": code})

    async def send_message_payload(self, payload):
        # Marcamos si el mensaje lo envio el usuario actual para pintar la burbuja.
        outgoing = dict(payload)
        outgoing["is_current_user"] = outgoing.get("sender_username") == str(
            getattr(self.user, "username", "")
        )
        await self.send_json({"type": "chat.message", "message": outgoing})

    async def handle_receive(self, text_data):
        # El cliente envia {"message": "..."} y aqui lo validamos.
        try:
            payload = json.loads(text_data or "{}")
        except json.JSONDecodeError:
            await self.send_json(
                {"type": "chat.error", "message": "No se pudo interpretar el mensaje enviado."}
            )
            return

        if not isinstance(payload, dict):
            payload = {}

        if isinstance(payload.get("adjunto"), int):
            message_payload = await get_own_attachment_payload(self.conversation.pk, self.user.pk, payload["adjunto"])
            if message_payload is None:
                await self.send_json({"type": "chat.error", "message": "No se encontro el archivo enviado."})
                return
            await self.deliver(message_payload)
            return

        content = str(payload.get("message", "") or "").strip()
        if not content:
            await self.send_json(
                {"type": "chat.error", "message": "El mensaje no puede estar vacio."}
            )
            return

        if len(content) > 4000:
            await self.send_json(
                {"type": "chat.error", "message": "El mensaje supera el limite permitido."}
            )
            return

        message_payload = await persist_message(
            self.conversation.pk,
            self.user.pk,
            content,
        )
        await self.deliver(message_payload)

    async def deliver(self, message_payload):
        # Se reenvia a todos los sockets conectados a esta misma conversacion.
        await registry.broadcast(self.conversation.pk, message_payload)

        # Si la otra persona no esta conectada, le avisamos por email (limitado y sin contenido).
        try:
            if not await registry.has_other_user(self.conversation.pk, self.user.pk):
                await sync_to_async(notify_recipient_of_new_message)(
                    self.conversation.pk, self.user.pk
                )
        except Exception:
            logger.exception("No se pudo avisar por email del mensaje nuevo")

    async def run(self):
        # Handshake completo: validar URL, autenticar, autorizar y aceptar.
        match = WEBSOCKET_PATH_RE.match(self.scope.get("path", ""))
        if not match:
            await self.close(4404)
            return

        if not origin_is_allowed(self.scope):
            await self.close(4403)
            return

        self.user = await get_authenticated_user_from_scope(self.scope)
        if self.user is None:
            await self.close(4401)
            return

        conversation_id = int(match.group("conversation_id"))
        self.conversation, self.role = await get_authorized_conversation(
            self.user,
            conversation_id,
        )
        if self.conversation is None:
            await self.close(4403)
            return

        await self.send({"type": "websocket.accept"})
        await registry.add(self.conversation.pk, self)
        await self.send_json(
            {
                "type": "chat.ready",
                "conversation_id": self.conversation.pk,
                "role": self.role,
            }
        )

        try:
            while True:
                event = await self.receive()
                event_type = event.get("type")
                if event_type == "websocket.disconnect":
                    break
                if event_type == "websocket.receive":
                    text_data = event.get("text")
                    if text_data is not None:
                        await self.handle_receive(text_data)
        finally:
            await registry.remove(self.conversation.pk, self)


async def websocket_application(scope, receive, send):
    # Entrada ASGI simple para no depender de Channels.
    connection = ChatSocketConnection(scope, receive, send)
    await connection.run()
