from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.views import View
from django.views.generic import TemplateView
from django.urls import reverse

from principal.auth_utils import get_panel_role_for_user

from .models import ChatMessage
from .services import (
    build_chat_conversations_for_user,
    get_accessible_conversation_for_user,
    get_unread_messages_count_for_user,
    mark_conversation_as_read_for_user,
    validar_adjunto,
)


class ChatParticipantRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    # El workspace solo tiene sentido para pacientes y psicologos autenticados.
    def test_func(self):
        return get_panel_role_for_user(self.request.user) in {"psicologo", "paciente"}


class ChatWorkspaceView(ChatParticipantRequiredMixin, TemplateView):
    template_name = "chat/chat_workspace.html"

    def get_selected_conversation(self, conversations):
        # Sin PK seleccionamos la primera conversacion disponible.
        selected_pk = self.kwargs.get("pk")
        if selected_pk is None:
            return conversations[0] if conversations else None
        for conversation in conversations:
            if conversation.pk == selected_pk:
                return conversation
        raise Http404("No tienes acceso a esta conversacion.")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # El servicio ya filtra por vinculos activos y construye cada sidebar item.
        conversations, role, profile = build_chat_conversations_for_user(self.request.user)
        selected_conversation = self.get_selected_conversation(conversations)

        if selected_conversation is not None:
            # El historial se carga por HTTP y los nuevos mensajes llegan por WebSocket.
            mark_conversation_as_read_for_user(selected_conversation, self.request.user)
            selected_messages = list(
                ChatMessage.objects.select_related("sender_user")
                .filter(id_conversation=selected_conversation)
                .order_by("enviado_en", "id_chat_message")
            )
            selected_conversation.current_role = role
            selected_conversation.counterpart = selected_conversation.get_counterpart_for_role(role)
        else:
            selected_messages = []

        context.update(
            {
                "chat_role": role,
                "chat_profile": profile,
                "conversations": conversations,
                "selected_conversation": selected_conversation,
                "selected_messages": selected_messages,
                "current_username": str(self.request.user.username),
                "websocket_path": (
                    f"/ws/chat/conversations/{selected_conversation.pk}/"
                    if selected_conversation is not None
                    else ""
                ),
                "mark_read_url": (
                    reverse("chat:conversation_mark_read", args=[selected_conversation.pk])
                    if selected_conversation is not None
                    else ""
                ),
            }
        )
        return context


class ChatMarkReadView(ChatParticipantRequiredMixin, View):
    def post(self, request, pk):
        conversation, _, _, _ = get_accessible_conversation_for_user(request.user, pk)
        if conversation is None:
            raise Http404("No tienes acceso a esta conversacion.")

        mark_conversation_as_read_for_user(conversation, request.user)
        return JsonResponse(
            {
                "ok": True,
                "unread_count": get_unread_messages_count_for_user(request.user),
            }
        )


class ChatAdjuntoView(ChatParticipantRequiredMixin, View):
    """Guarda un archivo como mensaje. El navegador avisa despues por WebSocket
    con el id, para que lo vea la otra persona en el momento."""

    def post(self, request, pk):
        conversation, _, _, _ = get_accessible_conversation_for_user(request.user, pk)
        if conversation is None:
            raise Http404("No tienes acceso a esta conversacion.")
        archivo = request.FILES.get("archivo")
        if archivo is None:
            return JsonResponse({"error": "Elegí un archivo para enviar."}, status=400)
        try:
            nombre = validar_adjunto(archivo)
        except ValidationError as exc:
            return JsonResponse({"error": exc.messages[0]}, status=400)
        message = ChatMessage(
            id_conversation=conversation, sender_user=request.user, contenido=nombre, adjunto=archivo
        )
        message.save()
        return JsonResponse({"message": message.build_payload()}, status=201)
