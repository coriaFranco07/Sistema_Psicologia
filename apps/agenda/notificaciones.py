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
    if turno.lugar:
        lineas.append(f"Lugar: {turno.lugar} (tel. {turno.sede.telefono})")
    if turno.link_sala:
        lineas.append(f"Videollamada: {turno.link_sala}")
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


def _a_los_dos(turno, **mail):
    """El mismo aviso al paciente y al psicologo, cada uno con su link."""
    destinos = (
        (turno.paciente, "Ver mis turnos", "agenda:mis_turnos"),
        (turno.psicologo, "Ver agenda", "agenda:agenda"),
    )
    for persona, boton, ruta in destinos:
        send_branded_email(
            to_email=persona.email,
            intro=f"Hola {persona.nombres}, {mail['intro']}",
            cta_label=boton,
            cta_url=_absolute(reverse(ruta)),
            **{clave: valor for clave, valor in mail.items() if clave != "intro"},
        )


def enviar_turno_reprogramado(turno, *, anterior, por):
    quien = turno.paciente.nombres if por == "PACIENTE" else turno.psicologo.nombres
    era = timezone.localtime(anterior)
    _a_los_dos(
        turno,
        subject="Cambió el horario de un turno",
        heading="Turno reprogramado",
        intro=f"{quien} cambió el turno entre {turno.paciente.nombres} y {turno.psicologo.nombres}.",
        body_lines=[f"Antes: {era:%d/%m} a las {era:%H:%M} h", *_detalle(turno)],
        footer_note="Si el nuevo horario no te sirve, avisá por el chat.",
    )


def enviar_serie_confirmada(turnos):
    primero = turnos[0]
    lineas = [f"{_cuando(turno)}" for turno in turnos[:12]]
    if len(turnos) > 12:
        lineas.append(f"Y {len(turnos) - 12} fechas más, hasta el {timezone.localtime(turnos[-1].inicio):%d/%m/%Y}.")
    if primero.link_sala:
        lineas.append(f"Videollamada: {primero.link_sala}")
    _a_los_dos(
        primero,
        subject="Quedaron agendados tus turnos fijos",
        heading="Turnos fijos agendados",
        intro=f"quedaron agendados {len(turnos)} turnos entre {primero.paciente.nombres} y {primero.psicologo.nombres}.",
        body_lines=lineas,
        footer_note="Vas a recibir un recordatorio antes de cada sesión.",
    )


def enviar_serie_cancelada(turnos):
    primero, ultimo = turnos[0], turnos[-1]
    _a_los_dos(
        primero,
        subject="Se cancelaron turnos fijos",
        heading="Turnos cancelados",
        intro=f"{primero.psicologo.nombres} canceló {len(turnos)} turno{'s' if len(turnos) > 1 else ''} con {primero.paciente.nombres}.",
        body_lines=[
            f"Del {timezone.localtime(primero.inicio):%d/%m/%Y} al {timezone.localtime(ultimo.inicio):%d/%m/%Y}, a las {timezone.localtime(primero.inicio):%H:%M} h."
        ]
        + (
            ["Había pagos por Mercado Pago: coordinen la devolución o el uso en otro turno."]
            if any(t.pago_estado == t.PAGO_ONLINE for t in turnos)
            else []
        ),
        footer_note="Podés coordinar un nuevo horario desde MenteClara.",
    )


def enviar_recordatorio(turno):
    lineas = _detalle(turno)
    if turno.modalidad == "VIRTUAL" and not turno.link_sala:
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
