"""Mails de la agenda (confirmacion, cancelacion y recordatorio)."""

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from apps.core.notifications import send_branded_email


def _absolute(path):
    return (getattr(settings, "SITE_URL", "") or "http://localhost:8000").rstrip("/") + path


def _cuando(turno):
    inicio = timezone.localtime(turno.inicio)
    dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    return f"{dias[inicio.weekday()]} {inicio:%d/%m} a las {inicio:%H:%M} h"


def _detalle(turno):
    lineas = [f"Cuándo: {_cuando(turno)}", f"Modalidad: {turno.get_modalidad_display()}"]
    if turno.pago_estado == turno.PAGO_ONLINE and turno.monto_online:
        lineas.append(f"Pagado por Mercado Pago: ${turno.monto_online:,.0f}".replace(",", "."))
    return lineas


def enviar_turno_confirmado(turno):
    ok_paciente = send_branded_email(
        to_email=turno.paciente.email,
        subject="Tu turno está confirmado",
        heading="Turno confirmado",
        intro=f"Hola {turno.paciente.nombres}, tu turno con {turno.psicologo.nombres} quedó confirmado.",
        body_lines=_detalle(turno),
        footer_note="Si no podés asistir, cancelalo desde Mis turnos con anticipación.",
        cta_label="Ver mis turnos",
        cta_url=_absolute(reverse("agenda:mis_turnos")),
    )
    send_branded_email(
        to_email=turno.psicologo.email,
        subject=f"Nuevo turno: {turno.paciente.nombres}",
        heading="Nuevo turno en tu agenda",
        intro=f"{turno.paciente.nombres} tiene un turno con vos.",
        body_lines=_detalle(turno),
        footer_note="Lo ves en tu agenda de MenteClara.",
        cta_label="Ver agenda",
        cta_url=_absolute(reverse("agenda:agenda")),
    )
    return ok_paciente


def enviar_turno_cancelado(turno):
    quien = {"PACIENTE": turno.paciente.nombres, "PSICOLOGO": turno.psicologo.nombres}.get(
        turno.cancelado_por, "el sistema"
    )
    lineas = [f"Era el {_cuando(turno)}.", f"Lo canceló: {quien}."]
    if turno.motivo_cancelacion:
        lineas.append(f"Motivo: {turno.motivo_cancelacion}")
    if turno.pago_estado == turno.PAGO_ONLINE:
        lineas.append("Había un pago por Mercado Pago: coordiná la devolución o el uso en otro turno.")
    for email, nombre in ((turno.paciente.email, turno.paciente.nombres), (turno.psicologo.email, turno.psicologo.nombres)):
        send_branded_email(
            to_email=email,
            subject="Turno cancelado",
            heading="Turno cancelado",
            intro=f"Hola {nombre}, se canceló el turno entre {turno.paciente.nombres} y {turno.psicologo.nombres}.",
            body_lines=lineas,
            footer_note="Podés coordinar un nuevo horario desde MenteClara.",
        )


def enviar_recordatorio(turno):
    lineas = _detalle(turno)
    if turno.modalidad == "VIRTUAL":
        lineas.append("Tu psicólogo te va a pasar el link de la videollamada por el chat.")
    return send_branded_email(
        to_email=turno.paciente.email,
        subject=f"Recordatorio: turno con {turno.psicologo.nombres}",
        heading="Te recordamos tu turno",
        intro=f"Hola {turno.paciente.nombres}, te esperamos el {_cuando(turno)}.",
        body_lines=lineas,
        footer_note="Si no podés asistir, avisá lo antes posible desde Mis turnos o por el chat.",
        cta_label="Ver mis turnos",
        cta_url=_absolute(reverse("agenda:mis_turnos")),
    )
