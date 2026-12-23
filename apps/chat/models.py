import os
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.parametro.models import Estado
from apps.usuario.models import Paciente, Psicologo


def get_chat_estado_activo():
    # Las conversaciones quedan vivas con el estado ACTIVO del catalogo general.
    return (
        Estado.objects.filter(dsc_estado__iexact="ACTIVO", flg_activo=True)
        .order_by("id_estado")
        .first()
    )


class ChatConversation(models.Model):
    # Una conversacion representa el canal estable entre un psicologo y un paciente.
    id_chat_conversation = models.AutoField(
        primary_key=True,
        db_column="id_chat_conversation",
    )
    id_psicologo = models.ForeignKey(
        Psicologo,
        on_delete=models.CASCADE,
        related_name="chat_conversations",
        verbose_name="Psicologo",
    )
    id_paciente = models.ForeignKey(
        Paciente,
        on_delete=models.CASCADE,
        related_name="chat_conversations",
        verbose_name="Paciente",
    )
    id_estado = models.ForeignKey(
        Estado,
        on_delete=models.RESTRICT,
        related_name="chat_conversations",
        verbose_name="Estado",
    )
    ultima_interaccion = models.DateTimeField(
        default=timezone.now,
        verbose_name="Ultima interaccion",
    )
    # Ultimo aviso por email de mensajes sin leer (para no enviar uno por mensaje).
    ultimo_aviso_psicologo = models.DateTimeField(null=True, blank=True)
    ultimo_aviso_paciente = models.DateTimeField(null=True, blank=True)
    fch_creacion = models.DateTimeField(auto_now_add=True)
    fch_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-ultima_interaccion", "-id_chat_conversation")
        verbose_name = "Conversacion"
        verbose_name_plural = "Conversaciones"
        constraints = [
            models.UniqueConstraint(
                fields=("id_psicologo", "id_paciente"),
                name="uniq_chat_conversation_psicologo_paciente",
            )
        ]

    def save(self, *args, **kwargs):
        # Si no se define estado manualmente, se toma ACTIVO por default.
        if self.id_estado_id is None:
            estado_activo = get_chat_estado_activo()
            if estado_activo is None:
                raise ValidationError(
                    "No existe un estado ACTIVO configurado para crear conversaciones."
                )
            self.id_estado = estado_activo
        if self.ultima_interaccion is None:
            self.ultima_interaccion = timezone.now()
        return super().save(*args, **kwargs)

    @classmethod
    def ensure_for_pair(cls, *, psicologo, paciente):
        # Crea la conversacion una sola vez y la reutiliza para todo el historial.
        estado_activo = get_chat_estado_activo()
        if estado_activo is None:
            raise ValidationError(
                "No existe un estado ACTIVO configurado para crear conversaciones."
            )
        conversation, created = cls.objects.get_or_create(
            id_psicologo=psicologo,
            id_paciente=paciente,
            defaults={
                "id_estado": estado_activo,
                "ultima_interaccion": timezone.now(),
            },
        )
        if created:
            return conversation
        update_fields = []
        if conversation.id_estado_id != estado_activo.pk:
            conversation.id_estado = estado_activo
            update_fields.append("id_estado")
        if update_fields:
            conversation.save(update_fields=update_fields)
        return conversation

    @property
    def participant_usernames(self):
        # El websocket autoriza por username porque hoy el login del sistema usa DNI.
        return {
            str(self.id_psicologo.dni),
            str(self.id_paciente.dni),
        }

    def get_sender_role(self, sender_user):
        username = str(getattr(sender_user, "username", "") or "")
        if username == str(self.id_psicologo.dni):
            return "psicologo"
        if username == str(self.id_paciente.dni):
            return "paciente"
        return ""

    def get_sender_display_name(self, sender_user):
        role = self.get_sender_role(sender_user)
        if role == "psicologo":
            return self.id_psicologo.nombres
        if role == "paciente":
            return self.id_paciente.nombres
        return str(getattr(sender_user, "username", "") or "")

    def get_counterpart_for_role(self, role):
        # Devuelve "la otra persona" para simplificar listados y header del chat.
        return self.id_paciente if role == "psicologo" else self.id_psicologo

    def __str__(self):
        return f"{self.id_psicologo.nombres} / {self.id_paciente.nombres}"


def ruta_adjunto(message, filename):
    """Nombre al azar: el original puede tener datos del paciente."""
    return f"chat/{message.id_conversation_id}/{uuid.uuid4().hex}{os.path.splitext(filename)[1].lower()}"


class ChatMessage(models.Model):
    # Cada mensaje queda persistido y apunta a la conversacion madre.
    id_chat_message = models.AutoField(
        primary_key=True,
        db_column="id_chat_message",
    )
    id_conversation = models.ForeignKey(
        ChatConversation,
        on_delete=models.CASCADE,
        related_name="messages",
        verbose_name="Conversacion",
    )
    sender_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="chat_messages",
        verbose_name="Usuario emisor",
    )
    # En un mensaje con archivo, el contenido es el nombre original del archivo.
    contenido = models.TextField(max_length=4000, verbose_name="Mensaje")
    adjunto = models.FileField(upload_to=ruta_adjunto, blank=True, max_length=200, verbose_name="Archivo adjunto")
    enviado_en = models.DateTimeField(auto_now_add=True, verbose_name="Enviado en")
    leido_por_psicologo = models.BooleanField(default=False, verbose_name="Leido por psicologo")
    leido_por_paciente = models.BooleanField(default=False, verbose_name="Leido por paciente")

    class Meta:
        ordering = ("enviado_en", "id_chat_message")
        verbose_name = "Mensaje"
        verbose_name_plural = "Mensajes"

    def clean(self):
        super().clean()
        # Normalizamos y validamos antes de guardar para no persistir mensajes vacios.
        contenido = (self.contenido or "").strip()
        if not contenido:
            raise ValidationError({"contenido": "El mensaje no puede estar vacio."})
        self.contenido = contenido
        if self.id_conversation_id and self.sender_user_id:
            username = str(getattr(self.sender_user, "username", "") or "")
            if username not in self.id_conversation.participant_usernames:
                raise ValidationError(
                    {"sender_user": "El emisor no pertenece a esta conversacion."}
                )

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        updating_read_flags_only = update_fields and set(update_fields).issubset(
            {"leido_por_psicologo", "leido_por_paciente"}
        )

        if self.sender_user_id and self.id_conversation_id and not updating_read_flags_only:
            sender_role = self.id_conversation.get_sender_role(self.sender_user)
            if sender_role == "psicologo":
                self.leido_por_psicologo = True
                self.leido_por_paciente = False
            elif sender_role == "paciente":
                self.leido_por_paciente = True
                self.leido_por_psicologo = False
        self.full_clean()
        result = super().save(*args, **kwargs)
        if updating_read_flags_only:
            return result
        # El listado de conversaciones se ordena por ultima actividad.
        self.id_conversation.ultima_interaccion = self.enviado_en or timezone.now()
        self.id_conversation.save(update_fields=["ultima_interaccion", "fch_actualizacion"])
        return result

    def mark_as_read_for_role(self, role):
        if role == "psicologo" and not self.leido_por_psicologo:
            self.leido_por_psicologo = True
            self.save(update_fields=["leido_por_psicologo"])
        elif role == "paciente" and not self.leido_por_paciente:
            self.leido_por_paciente = True
            self.save(update_fields=["leido_por_paciente"])

    @property
    def sender_role(self):
        return self.id_conversation.get_sender_role(self.sender_user)

    @property
    def sender_display_name(self):
        return self.id_conversation.get_sender_display_name(self.sender_user)

    def build_payload(self):
        # Payload listo para el cliente JS del websocket.
        return {
            "id": self.pk,
            "conversation_id": self.id_conversation_id,
            "content": self.contenido,
            "adjunto_url": self.adjunto.url if self.adjunto else "",
            "sent_at": timezone.localtime(self.enviado_en).isoformat(),
            "sent_at_display": timezone.localtime(self.enviado_en).strftime("%d/%m/%Y %H:%M"),
            "sender_username": str(self.sender_user.username),
            "sender_role": self.sender_role,
            "sender_name": self.sender_display_name,
        }

    def __str__(self):
        return f"{self.sender_display_name}: {self.contenido[:40]}"
