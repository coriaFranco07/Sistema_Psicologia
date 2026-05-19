from django.contrib import admin

from .models import ChatConversation, ChatMessage


# Conversaciones agrupadas por psicologo/paciente para seguir el historial completo.
@admin.register(ChatConversation)
class ChatConversationAdmin(admin.ModelAdmin):
    list_display = (
        "id_chat_conversation",
        "id_psicologo",
        "id_paciente",
        "id_estado",
        "ultima_interaccion",
    )
    search_fields = (
        "id_psicologo__nombres",
        "id_psicologo__dni",
        "id_paciente__nombres",
        "id_paciente__dni",
    )
    list_filter = ("id_estado",)
    ordering = ("-ultima_interaccion", "-id_chat_conversation")


# Mensajes individuales persistidos para cada conversacion.
@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = (
        "id_chat_message",
        "id_conversation",
        "sender_user",
        "enviado_en",
    )
    search_fields = (
        "contenido",
        "sender_user__username",
        "id_conversation__id_psicologo__nombres",
        "id_conversation__id_paciente__nombres",
    )
    ordering = ("-enviado_en", "-id_chat_message")
