from django.db.models import OuterRef, Subquery

from .models import PsicologoPacientePendiente


def get_patient_notification_session_key(paciente):
    return f"paciente_notificaciones_vistas_{paciente.pk}"


def get_seen_patient_notification_ids(session, paciente):
    values = session.get(get_patient_notification_session_key(paciente), [])
    return {int(value) for value in values if str(value).isdigit()}


def get_patient_answer_notifications_queryset(*, paciente):
    latest_status_subquery = (
        PsicologoPacientePendiente.objects.filter(
            id_paciente=paciente,
            id_psicologo=OuterRef("id_psicologo"),
        )
        .order_by("-fecha_hora", "-id_psicologo_paciente_pendiente")
        .values("id_psicologo_paciente_pendiente")[:1]
    )

    return (
        PsicologoPacientePendiente.objects.select_related(
            "id_psicologo",
            "id_estado",
        )
        .filter(
            id_paciente=paciente,
            id_psicologo_paciente_pendiente=Subquery(latest_status_subquery),
            id_estado__dsc_estado__in=[
                PsicologoPacientePendiente.ESTADO_APROBADO,
                PsicologoPacientePendiente.ESTADO_RECHAZADO,
            ],
            id_estado__flg_activo=True,
        )
        .order_by("-fecha_hora", "id_psicologo__nombres")
    )
