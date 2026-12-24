"""Mails de la agenda (confirmacion, cancelacion y recordatorio).

En las sesiones de pareja o familia cada persona recibe el suyo, con sus datos: nunca dice
quien cancelo, quien aviso que no va ni cuanto paga otro.
"""

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from apps.core.notifications import send_branded_email

from .cobranza import pesos


def _absolute(path):
    return (getattr(settings, "SITE_URL", "") or "http://localhost:8000").rstrip("/") + path


def _cuando(turno):
    inicio = timezone.localtime(turno.inicio)
    dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    return f"{dias[inicio.weekday()]} {inicio:%d/%m} a las {inicio:%H:%M} h"


def _detalle(turno, persona=None):
    lineas = [f"Cuándo: {_cuando(turno)}", f"Modalidad: {turno.get_modalidad_display()}"]
    if turno.grupo_id and persona is not None:
        lineas.append(f"Con: {', '.join(p.nombres for p in turno.personas if p != persona)}")
    if turno.pago_estado == turno.PAGO_ONLINE and turno.monto_online:
        lineas.append(f"Pagado por Mercado Pago: ${turno.monto_online:,.0f}".replace(",", "."))
    if turno.lugar:
        lineas.append(f"Lugar: {turno.lugar} (tel. {turno.sede.telefono})")
    if turno.link_sala:
        lineas.append(f"Videollamada: {turno.link_sala}")
    return lineas


def _pie_paciente(turno, persona, pie, ruta="agenda:mis_turnos"):
    """Sin cuenta no hay "Mis turnos" ni chat: que le avise directo a su psicologo."""
    if persona.sin_cuenta:
        return {"footer_note": f"Si no podés asistir, avisale a {turno.psicologo.nombres} lo antes posible."}
    return {"footer_note": pie, "cta_label": "Ver mis turnos", "cta_url": _absolute(reverse(ruta))}


def enviar_turno_confirmado(turno):
    que = "tu turno" if turno.grupo_id is None else f"tu {turno.tipo_sesion}"
    accion = "cancelalo" if turno.grupo_id is None else "avisá"
    ok_paciente = False
    for persona in turno.personas:
        ok_paciente |= bool(send_branded_email(
            to_email=persona.email_contacto,
            subject="Tu turno está confirmado",
            heading="Turno confirmado",
            intro=f"Hola {persona.nombres}, {que} con {turno.psicologo.nombres} quedó confirmad{'o' if turno.grupo_id is None else 'a'}.",
            body_lines=_detalle(turno, persona),
            **_pie_paciente(turno, persona, f"Si no podés asistir, {accion} desde Mis turnos con anticipación."),
        ))
    send_branded_email(
        to_email=turno.psicologo.email,
        subject=f"Nuevo turno: {turno.nombre_visible}",
        heading="Nuevo turno en tu agenda",
        intro=f"{turno.nombre_visible}: nueva {turno.tipo_sesion} con vos." if turno.grupo_id else f"{turno.nombre_visible} tiene un turno con vos.",
        body_lines=_detalle(turno),
        footer_note="Lo ves en tu agenda de MenteClara.",
        cta_label="Ver agenda",
        cta_url=_absolute(reverse("agenda:agenda")),
    )
    return ok_paciente


def _enviar_conjunta_cancelada(turno):
    cuando = f"Era el {_cuando(turno)}."
    cargos = [(p.paciente, p.cargo_ausencia) for p in turno.partes if p.cargo_ausencia]
    for persona in turno.personas:
        propio = next((monto for quien, monto in cargos if quien == persona), None)
        regla = f"Según la regla de ausencias que aceptaste, te corresponde pagar {pesos(propio)}." if propio else ""
        send_branded_email(
            to_email=persona.email_contacto,
            subject="Turno cancelado",
            heading="Turno cancelado",
            intro=f"Hola {persona.nombres}, se canceló tu {turno.tipo_sesion} con {turno.psicologo.nombres}.",
            body_lines=[cuando, regla] if regla else [cuando],
            footer_note="Tu psicólogo va a coordinar un nuevo horario.",
        )
    lineas = [cuando]
    if turno.cancelado_por == "PACIENTE" and not turno.motivo_cancelacion:
        lineas.append("Avisaron todos que no pueden ir.")
    lineas += [f"A {quien.nombres} se le cobran {pesos(monto)} por la ausencia." for quien, monto in cargos]
    send_branded_email(
        to_email=turno.psicologo.email,
        subject="Turno cancelado",
        heading="Turno cancelado",
        intro=f"Hola {turno.psicologo.nombres}, se canceló la {turno.tipo_sesion} de {turno.nombre_visible}.",
        body_lines=lineas,
        footer_note="Podés agendar otro horario desde tu agenda.",
        cta_label="Ver agenda",
        cta_url=_absolute(reverse("agenda:agenda")),
    )


def enviar_cambio_no_va(parte):
    """Solo al psicologo: los demas no se enteran."""
    turno, nombre = parte.turno, parte.paciente.nombres
    va = parte.aviso_no_va_en is None
    return send_branded_email(
        to_email=turno.psicologo.email,
        subject=f"{nombre} al final puede ir" if va else f"{nombre} avisó que no puede ir",
        heading="Al final puede ir" if va else "Avisó que no puede ir",
        intro=f"Hola {turno.psicologo.nombres}, es por la {turno.tipo_sesion} de {turno.nombre_visible}.",
        body_lines=[f"Es el {_cuando(turno)}."] + ([] if va else ["El turno sigue en pie: vos decidís si se hace, se cambia o se cancela."]),
        footer_note="A los demás no les avisamos.",
        cta_label="Ver agenda",
        cta_url=_absolute(reverse("agenda:agenda")),
    )


def enviar_turno_cancelado(turno):
    if turno.grupo_id:
        return _enviar_conjunta_cancelada(turno)
    quien = {"PACIENTE": turno.paciente.nombres, "PSICOLOGO": turno.psicologo.nombres}.get(
        turno.cancelado_por, "el sistema"
    )
    lineas = [f"Era el {_cuando(turno)}.", f"Lo canceló: {quien}."]
    if turno.motivo_cancelacion:
        lineas.append(f"Motivo: {turno.motivo_cancelacion}")
    if turno.cargo_ausencia:
        lineas.append(f"Se avisó fuera de término: se cobran {pesos(turno.cargo_ausencia)}, según la regla aceptada.")
    if turno.pago_estado == turno.PAGO_ONLINE:
        lineas.append("Había un pago por Mercado Pago: coordiná la devolución o el uso en otro turno.")
    for email, nombre in ((turno.paciente.email_contacto, turno.paciente.nombres), (turno.psicologo.email, turno.psicologo.nombres)):
        send_branded_email(
            to_email=email,
            subject="Turno cancelado",
            heading="Turno cancelado",
            intro=f"Hola {nombre}, se canceló el turno entre {turno.paciente.nombres} y {turno.psicologo.nombres}.",
            body_lines=lineas,
            footer_note="Podés coordinar un nuevo horario desde MenteClara.",
        )


def _a_todos(turno, **mail):
    """El mismo aviso a cada paciente y al psicologo, cada uno con su link."""
    psicologo = turno.psicologo
    agenda = {"cta_label": "Ver agenda", "cta_url": _absolute(reverse("agenda:agenda"))}
    destinos = (
        *((p.nombres, p.email_contacto, _pie_paciente(turno, p, mail["footer_note"])) for p in turno.personas),
        (psicologo.nombres, psicologo.email, agenda),
    )
    for nombre, email, propio in destinos:
        send_branded_email(to_email=email, **{**mail, "intro": f"Hola {nombre}, {mail['intro']}", **propio})


def enviar_turno_reprogramado(turno, *, anterior, por):
    quien = turno.paciente.nombres if por == "PACIENTE" else turno.psicologo.nombres
    era = timezone.localtime(anterior)
    _a_todos(
        turno,
        subject="Cambió el horario de un turno",
        heading="Turno reprogramado",
        intro=(
            f"{quien} cambió la {turno.tipo_sesion} de {turno.quienes}."
            if turno.grupo_id
            else f"{quien} cambió el turno entre {turno.paciente.nombres} y {turno.psicologo.nombres}."
        ),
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
    _a_todos(
        primero,
        subject="Quedaron agendados tus turnos fijos",
        heading="Turnos fijos agendados",
        intro=f"quedaron agendados {len(turnos)} turnos de {primero.quienes} con {primero.psicologo.nombres}.",
        body_lines=lineas,
        footer_note="Vas a recibir un recordatorio antes de cada sesión.",
    )


def enviar_serie_cancelada(turnos):
    primero, ultimo = turnos[0], turnos[-1]
    _a_todos(
        primero,
        subject="Se cancelaron turnos fijos",
        heading="Turnos cancelados",
        intro=f"{primero.psicologo.nombres} canceló {len(turnos)} turno{'s' if len(turnos) > 1 else ''} con {primero.quienes}.",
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


def enviar_cambio_transferencia(config):
    """Aviso de seguridad: si no fue el psicologo, alguien quiere desviar sus cobros."""
    destino = config.transferencia_destino
    return send_branded_email(
        to_email=config.psicologo.email,
        subject="Cambió la cuenta donde cobrás por transferencia",
        heading="Cambió tu cuenta para transferencias",
        intro=f"Hola {config.psicologo.nombres}, se cambiaron los datos que ven tus pacientes para transferirte.",
        body_lines=[
            f"Ahora es {destino}, a nombre de {config.transferencia_titular}." if destino else "Ya no se muestra ninguna cuenta.",
            "Si no fuiste vos, corregilo ahora en Cobros y cambiá tu contraseña.",
        ],
        footer_note="Te avisamos cada vez que cambian estos datos.",
        cta_label="Ver Cobros",
        cta_url=_absolute(reverse("agenda:cobros")),
    )


def enviar_transferencia_avisada(aviso):
    lineas = ["Fijate en tu cuenta si llegó antes de confirmar. Hasta entonces no cuenta como pagado."]
    if aviso.comprobante:
        lineas.append("Adjuntó un comprobante.")
    return send_branded_email(
        to_email=aviso.psicologo.email,
        subject=f"{aviso.paciente.nombres} avisó una transferencia",
        heading="Te avisaron una transferencia",
        intro=f"Hola {aviso.psicologo.nombres}, {aviso.paciente.nombres} dice que te transfirió {pesos(aviso.monto)}.",
        body_lines=lineas,
        footer_note="Lo confirmás o lo descartás en Quién me debe.",
        cta_label="Ver y confirmar",
        cta_url=_absolute(reverse("agenda:cuentas")),
    )


def enviar_transferencia_resuelta(aviso):
    confirmada = aviso.estado == aviso.CONFIRMADA
    titulo = "Tu transferencia está confirmada" if confirmada else "Tu transferencia no fue confirmada"
    return send_branded_email(
        to_email=aviso.paciente.email_contacto,
        subject=titulo,
        heading=titulo,
        intro=f"Hola {aviso.paciente.nombres}, es por el pago de {pesos(aviso.monto)} a {aviso.psicologo.nombres}.",
        body_lines=["Ya lo descontamos de lo que debés." if confirmada else "Si ya hiciste la transferencia, escribile por el chat para revisarlo."],
        footer_note="Lo ves en Mis turnos.",
        cta_label="Ver mis turnos",
        cta_url=_absolute(reverse("agenda:mis_turnos")),
    )


def enviar_pocas_sesiones(vinculo, restantes):
    """Al psicologo, para que pida la renovacion a tiempo."""
    paciente, obra = vinculo.id_paciente.nombres, vinculo.obra_social or "su obra social"
    titulo = f"Quedan {restantes} sesiones autorizadas" if restantes else "Se terminaron las sesiones autorizadas"
    return send_branded_email(
        to_email=vinculo.id_psicologo.email,
        subject=titulo,
        heading=titulo,
        intro=f"Hola {vinculo.id_psicologo.nombres}, es por las sesiones de {paciente} con {obra}.",
        body_lines=[
            f"Autorizadas: {vinculo.sesiones_autorizadas}. Usadas: {vinculo.sesiones_autorizadas - restantes}.",
            "Pedí una autorización nueva para que la obra social cubra las próximas.",
        ],
        footer_note="Cuando la tengas, cargá la cantidad y desde qué fecha vale.",
        cta_label="Cargar la autorización",
        cta_url=_absolute(reverse("usuario:vinculo_cobertura_update", args=[vinculo.pk])),
    )


def enviar_recordatorio(turno, persona):
    lineas = _detalle(turno, persona)
    if turno.modalidad == "VIRTUAL" and not turno.link_sala:
        lineas.append(
            "Tu psicólogo te va a pasar el link de la videollamada"
            + ("." if persona.sin_cuenta else " por el chat.")
        )
    return send_branded_email(
        to_email=persona.email_contacto,
        subject=f"Recordatorio: turno con {turno.psicologo.nombres}",
        heading="Te recordamos tu turno",
        intro=f"Hola {persona.nombres}, te esperamos el {_cuando(turno)}.",
        body_lines=lineas,
        **_pie_paciente(turno, persona, "Si no podés asistir, avisá lo antes posible desde Mis turnos o por el chat."),
    )
