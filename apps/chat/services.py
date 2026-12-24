import os
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Prefetch
from django.urls import reverse
from django.utils import timezone

from apps.avisos.services import avisar_persona
from apps.core.notifications import send_unread_message_email
from principal.auth_utils import get_panel_role_for_user

from apps.usuario.models import Paciente, Psicologo, PsicologoPaciente

from .models import ChatConversation, ChatMessage


ADJUNTO_MAX_MB = 10
# Extension -> primeros bytes que tiene que tener el archivo de verdad.
ADJUNTO_FIRMAS = {
    ".pdf": b"%PDF-",
    ".jpg": b"\xff\xd8\xff",
    ".jpeg": b"\xff\xd8\xff",
    ".png": b"\x89PNG\r\n\x1a\n",
}


def validar_adjunto(archivo):
    """Devuelve el nombre limpio del archivo o levanta ValidationError."""
    nombre = os.path.basename((archivo.name or "").replace("\\", "/")).strip()[:150]
    firma = ADJUNTO_FIRMAS.get(os.path.splitext(nombre)[1].lower())
    if firma is None:
        raise ValidationError("Solo se pueden enviar archivos PDF, JPG o PNG.")
    if archivo.size > ADJUNTO_MAX_MB * 1024 * 1024:
        raise ValidationError(f"El archivo supera los {ADJUNTO_MAX_MB} MB.")
    archivo.seek(0)
    inicio = archivo.read(len(firma))
    archivo.seek(0)
    if inicio != firma:
        raise ValidationError("El archivo está dañado o no es del tipo que dice ser.")
    return nombre


def get_logged_psicologo(user):
    # En este proyecto el username autenticado coincide con el DNI del perfil.
    if not user or not user.is_authenticated:
        return None
    username = str(getattr(user, "username", "") or "").strip()
    if not username.isdigit():
        return None
    return Psicologo.objects.filter(dni=int(username)).first()


def get_logged_paciente(user):
    # Reutilizamos la misma convención de login para resolver el paciente logueado.
    if not user or not user.is_authenticated:
        return None
    username = str(getattr(user, "username", "") or "").strip()
    if not username.isdigit():
        return None
    return Paciente.objects.filter(dni=int(username)).first()


def get_chat_role_context(user):
    # El chat sólo trabaja con dos roles de negocio: psicologo y paciente.
    role = get_panel_role_for_user(user)
    if role == "psicologo":
        return role, get_logged_psicologo(user)
    if role == "paciente":
        return role, get_logged_paciente(user)
    return "", None


def get_active_relationships_for_user(user):
    # Sólo habilitamos chats cuando existe un vinculo PsicologoPaciente en ACTIVO.
    role, profile = get_chat_role_context(user)
    if profile is None:
        return [], role, None

    queryset = (
        PsicologoPaciente.objects.select_related(
            "id_psicologo",
            "id_paciente",
            "id_estado",
        )
        .filter(
            id_estado__dsc_estado__iexact="ACTIVO",
            id_estado__flg_activo=True,
            id_paciente__dni__isnull=False,  # sin cuenta no hay con quien chatear
        )
        .order_by("-fecha_inicio", "id_paciente__nombres", "id_psicologo__nombres")
    )
    if role == "psicologo":
        queryset = queryset.filter(id_psicologo=profile)
    elif role == "paciente":
        queryset = queryset.filter(id_paciente=profile)
    else:
        queryset = queryset.none()

    return list(queryset), role, profile


def build_chat_conversations_for_user(user):
    # Cada vinculo activo debe tener una unica conversacion persistente.
    relaciones, role, profile = get_active_relationships_for_user(user)
    if profile is None:
        return [], role, None

    conversation_ids = []
    for relacion in relaciones:
        conversation = ChatConversation.ensure_for_pair(
            psicologo=relacion.id_psicologo,
            paciente=relacion.id_paciente,
        )
        conversation_ids.append(conversation.pk)

    conversations = list(
        ChatConversation.objects.filter(pk__in=conversation_ids)
        .select_related("id_psicologo", "id_paciente", "id_estado")
        .prefetch_related(
            Prefetch(
                "messages",
                queryset=ChatMessage.objects.select_related("sender_user").order_by(
                    "-enviado_en",
                    "-id_chat_message",
                ),
                to_attr="messages_desc",
            )
        )
        .order_by("-ultima_interaccion", "-id_chat_conversation")
    )

    for conversation in conversations:
        # Estos atributos se agregan en memoria para simplificar la plantilla.
        conversation.current_role = role
        conversation.counterpart = conversation.get_counterpart_for_role(role)
        conversation.last_message = (
            conversation.messages_desc[0] if getattr(conversation, "messages_desc", None) else None
        )
    return conversations, role, profile


def get_accessible_conversation_for_user(user, conversation_id):
    # Helper util cuando hace falta validar que la conversacion pertenece al usuario.
    conversations, role, profile = build_chat_conversations_for_user(user)
    if profile is None:
        return None, [], role, None
    conversation = next(
        (item for item in conversations if item.pk == conversation_id),
        None,
    )
    return conversation, conversations, role, profile


def get_unread_messages_queryset_for_role(role, profile):
    if profile is None:
        return ChatMessage.objects.none()

    queryset = ChatMessage.objects.select_related(
        "id_conversation",
        "id_conversation__id_psicologo",
        "id_conversation__id_paciente",
        "sender_user",
    )
    if role == "psicologo":
        return queryset.filter(
            id_conversation__id_psicologo=profile,
            leido_por_psicologo=False,
        ).exclude(sender_user__username=str(profile.dni))
    if role == "paciente":
        return queryset.filter(
            id_conversation__id_paciente=profile,
            leido_por_paciente=False,
        ).exclude(sender_user__username=str(profile.dni))
    return ChatMessage.objects.none()


def get_unread_messages_count_for_user(user):
    role, profile = get_chat_role_context(user)
    return get_unread_messages_queryset_for_role(role, profile).count()


def get_unread_message_notifications_for_user(user, limit=5):
    role, profile = get_chat_role_context(user)
    if profile is None:
        return []

    mensajes = list(
        get_unread_messages_queryset_for_role(role, profile)
        .order_by("-enviado_en", "-id_chat_message")[:limit]
    )

    for mensaje in mensajes:
        mensaje.counterpart = mensaje.id_conversation.get_counterpart_for_role(role)
    return mensajes


def mark_conversation_as_read_for_user(conversation, user):
    role, profile = get_chat_role_context(user)
    if profile is None or conversation is None:
        return 0

    if role == "psicologo":
        queryset = conversation.messages.filter(leido_por_psicologo=False).exclude(
            sender_user__username=str(profile.dni)
        )
        return queryset.update(leido_por_psicologo=True)

    if role == "paciente":
        queryset = conversation.messages.filter(leido_por_paciente=False).exclude(
            sender_user__username=str(profile.dni)
        )
        return queryset.update(leido_por_paciente=True)

    return 0


AVISO_MENSAJE_MINUTOS = 30


def notify_recipient_of_new_message(conversation_id, sender_user_id):
    """Avisa por email (sin el contenido) al destinatario que no esta conectado.

    Se envia como maximo un aviso cada AVISO_MENSAJE_MINUTOS por conversacion y
    destinatario. Devuelve True si se mando un email.
    """
    conversation = (
        ChatConversation.objects.select_related("id_psicologo", "id_paciente")
        .filter(pk=conversation_id)
        .first()
    )
    if conversation is None:
        return False

    from django.contrib.auth import get_user_model

    sender = get_user_model().objects.filter(pk=sender_user_id).first()
    if sender is None:
        return False

    sender_is_psicologo = str(sender.username) == str(conversation.id_psicologo.dni)
    if sender_is_psicologo:
        recipient, sender_profile = conversation.id_paciente, conversation.id_psicologo
        field = "ultimo_aviso_paciente"
    else:
        recipient, sender_profile = conversation.id_psicologo, conversation.id_paciente
        field = "ultimo_aviso_psicologo"

    avisar_persona(
        recipient,
        f"Mensaje nuevo de {sender_profile.nombres}",
        reverse("chat:conversation_detail", args=[conversation.pk]),
        cuerpo="Tocá para abrir el chat.",
        etiqueta=f"chat-{conversation.pk}",
    )

    now = timezone.now()
    last = getattr(conversation, field)
    if last is not None and now - last < timedelta(minutes=AVISO_MENSAJE_MINUTOS):
        return False

    # Reservamos el aviso de forma atomica: si otro mensaje lo tomo antes, no enviamos.
    claimed = ChatConversation.objects.filter(pk=conversation.pk).filter(
        **({f"{field}__isnull": True} if last is None else {field: last})
    ).update(**{field: now})
    if not claimed:
        return False

    chat_url = f"{settings.SITE_URL}{reverse('chat:conversation_list')}" if settings.SITE_URL else None
    return send_unread_message_email(
        to_email=recipient.email,
        recipient_name=recipient.nombres,
        sender_name=sender_profile.nombres,
        chat_url=chat_url,
    )
