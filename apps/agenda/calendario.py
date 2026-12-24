"""Calendario en formato iCalendar (RFC 5545) con los turnos del psicologo.

Sale del sistema hacia Google o el telefono, asi que lleva solo las iniciales
del paciente y ningun dato clinico.
"""

from datetime import timedelta, timezone as tz_utc

from django.utils import timezone

from .models import Turno


def _escapar(texto):
    return str(texto).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _plegar(linea):
    """Las lineas de mas de 75 bytes se parten y siguen con un espacio adelante."""
    partes, actual = [], b""
    for letra in linea:
        codificada = letra.encode("utf-8")
        if len(actual) + len(codificada) > (75 if not partes else 74):
            partes.append(actual)
            actual = b""
        actual += codificada
    partes.append(actual)
    return "\r\n ".join(parte.decode("utf-8") for parte in partes)


def _utc(fecha):
    return fecha.astimezone(tz_utc.utc).strftime("%Y%m%dT%H%M%SZ")


def generar(psicologo):
    ahora = timezone.now()
    turnos = (
        Turno.objects.select_related("paciente", "psicologo__config_agenda", "sede__id_localidad")
        .filter(psicologo=psicologo, inicio__gte=ahora - timedelta(days=30), inicio__lt=ahora + timedelta(days=365))
        .exclude(estado__in=(Turno.ESTADO_CANCELADO, Turno.ESTADO_PENDIENTE_PAGO))
        .order_by("inicio")
    )
    lineas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//MenteClara//Agenda//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Turnos MenteClara",
        "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
    ]
    for turno in turnos:
        iniciales = "".join(f"{parte[0].upper()}." for parte in turno.paciente.nombres.split()[:3])
        lineas += [
            "BEGIN:VEVENT",
            f"UID:turno-{turno.pk}@menteclara",
            f"DTSTAMP:{_utc(turno.actualizado_en)}",
            f"DTSTART:{_utc(turno.inicio)}",
            f"DTEND:{_utc(turno.fin)}",
            f"SUMMARY:{_escapar(f'Turno {iniciales} ({turno.get_modalidad_display().lower()})')}",
        ]
        lugar = turno.link_sala or turno.lugar
        if lugar:
            lineas.append(f"LOCATION:{_escapar(lugar)}")
        lineas.append("END:VEVENT")
    lineas.append("END:VCALENDAR")
    return "\r\n".join(_plegar(linea) for linea in lineas) + "\r\n"
