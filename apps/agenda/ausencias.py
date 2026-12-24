"""Cobro de ausencias: la regla la pone el psicologo y vale solo si el paciente la acepto.

Lo que se cobra queda en `Turno.cargo_ausencia`: None si no corresponde y 0 si el
psicologo decidio no cobrarla. Si la regla cambia, hay que aceptarla de nuevo.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import AceptacionAusencias, ConfiguracionAgenda, Turno


def texto_regla(config):
    porcentaje = config.ausencia_porcentaje
    cuanto = "la sesión completa" if porcentaje == 100 else f"el {porcentaje}% del valor de la sesión"
    horas = config.ausencia_horas
    return f"Si faltás sin avisar, o cancelás con menos de {horas} hora{'' if horas == 1 else 's'} de anticipación, se cobra {cuanto}."


def aceptacion(psicologo, paciente, config=None):
    """La aceptacion de la regla de hoy, si la hay."""
    config = config or ConfiguracionAgenda.para(psicologo)
    if not config.ausencia_porcentaje:
        return None
    return AceptacionAusencias.objects.filter(
        psicologo=psicologo, paciente=paciente, horas=config.ausencia_horas, porcentaje=config.ausencia_porcentaje
    ).first()


def falta_aceptar(psicologo, paciente):
    config = ConfiguracionAgenda.para(psicologo)
    return bool(config.ausencia_porcentaje) and aceptacion(psicologo, paciente, config) is None


def aceptar(psicologo, paciente, *, por=Turno.POR_PACIENTE):
    """`por` psicologo: lo acordaron en persona, para quien no tiene cuenta."""
    config = ConfiguracionAgenda.para(psicologo)
    if not config.ausencia_porcentaje:
        raise ValidationError("Hoy no hay una regla para aceptar.")
    if por == Turno.POR_PSICOLOGO and not paciente.sin_cuenta:
        raise ValidationError("Este paciente tiene cuenta: la acepta desde Mis turnos.")
    registro, _ = AceptacionAusencias.objects.get_or_create(
        psicologo=psicologo,
        paciente=paciente,
        horas=config.ausencia_horas,
        porcentaje=config.ausencia_porcentaje,
        defaults={"texto": texto_regla(config), "aceptado_por": por},
    )
    return registro


def cargo_por_faltar(turno):
    """Lo que corresponde cobrar si no vino. None si no hay regla aceptada antes de la sesion."""
    acepto = aceptacion(turno.psicologo, turno.paciente)
    if acepto is None or acepto.aceptado_en >= turno.inicio or not turno.monto_sesion:
        return None
    return (turno.monto_sesion * acepto.porcentaje / 100).quantize(Decimal("0.01"))


def cargo_por_cancelar(turno, ahora=None):
    """Lo mismo, si el paciente cancela ahora. None si avisa a tiempo."""
    if turno.estado != Turno.ESTADO_CONFIRMADO:
        return None
    config = getattr(turno.psicologo, "config_agenda", None)
    if config is None or not config.ausencia_porcentaje:
        return None
    if turno.inicio - (ahora or timezone.now()) >= timedelta(hours=config.ausencia_horas):
        return None
    return cargo_por_faltar(turno)


@transaction.atomic
def no_cobrar(turno):
    turno = Turno.objects.select_for_update().get(pk=turno.pk)
    if not turno.cargo_ausencia:
        raise ValidationError("Esta sesión no tiene un cobro por ausencia.")
    if turno.facturado:
        raise ValidationError("Esta sesión ya tiene factura. Primero anulala en Facturas.")
    turno.cargo_ausencia = Decimal("0")
    turno.save(update_fields=["cargo_ausencia", "actualizado_en"])
    return turno
