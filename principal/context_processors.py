from apps.usuario.models import Paciente, Psicologo, PsicologoPacientePendiente
from apps.usuario.notification_utils import (
    get_patient_answer_notifications_queryset,
    get_seen_patient_notification_ids,
)
from apps.chat.services import (
    get_unread_message_notifications_for_user,
    get_unread_messages_count_for_user,
)

from apps.clinica.avisos import total_pendientes_paciente, total_pendientes_psicologo

from .auth_utils import get_panel_role_for_user


def panel_context(request):
    user = getattr(request, "user", None)
    panel_role = get_panel_role_for_user(user)
    fallback_name = ""
    if user is not None and getattr(user, "is_authenticated", False):
        fallback_name = user.get_full_name() or user.first_name or user.username

    context = {
        "panel_role": panel_role,
        "panel_profile": None,
        "panel_profile_name": fallback_name,
        "panel_profile_first_name": (fallback_name.split() or [""])[0],
        "total_pacientes_pendientes": 0,
        "notificaciones_pendientes": [],
        "total_notificaciones_paciente": 0,
        "notificaciones_paciente": [],
        "total_chat_no_leidos": 0,
        "total_pendientes_clinica": 0,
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
        context["panel_profile"] = psicologo
        context["panel_profile_name"] = psicologo.nombres
        context["panel_profile_first_name"] = (psicologo.nombres.split() or [psicologo.nombres])[0]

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
        context["total_pendientes_clinica"] = total_pendientes_psicologo(psicologo)
        context["total_chat_no_leidos"] = get_unread_messages_count_for_user(user)
        context["chat_notificaciones"] = get_unread_message_notifications_for_user(user)
        return context

    paciente = Paciente.objects.filter(dni=int(username)).first()
    if paciente is None:
        return context
    context["panel_profile"] = paciente
    context["panel_profile_name"] = paciente.nombres
    context["panel_profile_first_name"] = (paciente.nombres.split() or [paciente.nombres])[0]

    notificaciones_paciente = get_patient_answer_notifications_queryset(paciente=paciente)
    notificaciones_paciente_lista = list(notificaciones_paciente[:5])
    seen_ids = get_seen_patient_notification_ids(request.session, paciente)
    unread_count = notificaciones_paciente.exclude(
        id_psicologo_paciente_pendiente__in=seen_ids
    ).count()

    context["total_notificaciones_paciente"] = unread_count
    context["notificaciones_paciente"] = notificaciones_paciente_lista
    context["total_pendientes_clinica"] = total_pendientes_paciente(paciente)
    context["total_chat_no_leidos"] = get_unread_messages_count_for_user(user)
    context["chat_notificaciones"] = get_unread_message_notifications_for_user(user)
    return context
