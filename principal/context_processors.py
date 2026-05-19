from apps.usuario.models import Paciente, Psicologo, PsicologoPacientePendiente
from apps.usuario.notification_utils import (
    get_patient_answer_notifications_queryset,
    get_seen_patient_notification_ids,
)
from apps.chat.services import (
    get_unread_message_notifications_for_user,
    get_unread_messages_count_for_user,
)

from .auth_utils import get_panel_role_for_user


def panel_context(request):
    user = getattr(request, "user", None)
    panel_role = get_panel_role_for_user(user)
    context = {
        "panel_role": panel_role,
        "total_pacientes_pendientes": 0,
        "notificaciones_pendientes": [],
        "total_notificaciones_paciente": 0,
        "notificaciones_paciente": [],
        "total_chat_no_leidos": 0,
        "chat_notificaciones": [],
    }

    if panel_role not in {"psicologo", "paciente"}:
        return context

    username = str(getattr(user, "username", "") or "").strip()
    if not username.isdigit():
        return context

    if panel_role == "psicologo":
        psicologo = Psicologo.objects.filter(dni=int(username)).first()
        if psicologo is None:
            return context

        solicitudes_pendientes = (
            PsicologoPacientePendiente.objects.select_related(
                "id_paciente",
                "id_estado",
            )
            .filter(
                id_psicologo=psicologo,
                id_estado__dsc_estado__iexact=PsicologoPacientePendiente.ESTADO_PENDIENTE,
                id_estado__flg_activo=True,
            )
            .order_by("-fecha_hora", "id_paciente__nombres")
        )

        context["total_pacientes_pendientes"] = solicitudes_pendientes.count()
        context["notificaciones_pendientes"] = list(solicitudes_pendientes[:5])
        context["total_chat_no_leidos"] = get_unread_messages_count_for_user(user)
        context["chat_notificaciones"] = get_unread_message_notifications_for_user(user)
        return context

    paciente = Paciente.objects.filter(dni=int(username)).first()
    if paciente is None:
        return context

    notificaciones_paciente = get_patient_answer_notifications_queryset(paciente=paciente)
    notificaciones_paciente_lista = list(notificaciones_paciente[:5])
    seen_ids = get_seen_patient_notification_ids(request.session, paciente)
    unread_count = notificaciones_paciente.exclude(
        id_psicologo_paciente_pendiente__in=seen_ids
    ).count()

    context["total_notificaciones_paciente"] = unread_count
    context["notificaciones_paciente"] = notificaciones_paciente_lista
    context["total_chat_no_leidos"] = get_unread_messages_count_for_user(user)
    context["chat_notificaciones"] = get_unread_message_notifications_for_user(user)
    return context
