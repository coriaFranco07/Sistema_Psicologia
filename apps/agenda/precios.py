"""Cuanto vale cada sesion.

Orden: coseguro si va por obra social, el precio propio del paciente si tiene uno, y si
no el valor general. Un aumento con fecha vale para las sesiones de ese dia en adelante,
incluidas las que ya estan agendadas, y recien ese dia cambia el valor del perfil.
"""

from contextlib import contextmanager
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.usuario.models import Psicologo, PsicologoPaciente

from .models import AumentoPrecio, Turno


def redondear(monto):
    """A $100, para que no queden precios como $32.187 (a $1 si es menos de $1.000)."""
    paso = Decimal(100 if monto >= 1000 else 1)
    return (monto / paso).quantize(Decimal(1), rounding=ROUND_HALF_UP) * paso


def aumento_pendiente(psicologo):
    return AumentoPrecio.objects.filter(psicologo=psicologo, aplicado_en__isnull=True).first()


def _precio(base, vinculo, aumento, dia):
    if vinculo is not None and vinculo.es_obra_social:
        return vinculo.coseguro
    propio = vinculo.precio_sesion if vinculo is not None else None
    if aumento is None or dia < aumento.desde:
        return base if propio is None else propio
    if propio is None:
        return aumento.valor
    return redondear(propio * (1 + aumento.porcentaje / 100)) if aumento.incluye_propios else propio


def precio_para(psicologo, vinculo, dia=None):
    """Precio de la sesion de ese paciente en ese dia (hoy, si no se indica)."""
    return _precio(psicologo.valor_sesion_base, vinculo, aumento_pendiente(psicologo), dia or timezone.localdate())


def _precios_agendados(psicologo_id):
    """{turno: precio que le corresponde} de los turnos futuros sin ningun pago."""
    base = Psicologo.objects.values_list("valor_sesion_base", flat=True).get(pk=psicologo_id)
    aumento = AumentoPrecio.objects.filter(psicologo=psicologo_id, aplicado_en__isnull=True).first()
    vinculos = {v.id_paciente_id: v for v in PsicologoPaciente.objects.filter(id_psicologo=psicologo_id)}
    turnos = Turno.objects.filter(
        psicologo=psicologo_id, estado=Turno.ESTADO_CONFIRMADO, inicio__gt=timezone.now(),
        pago_estado=Turno.PAGO_NO_APLICA, cobros__isnull=True,
    )
    return {
        t: _precio(base, vinculos.get(t.paciente_id), aumento, timezone.localtime(t.inicio).date()) for t in turnos
    }


@contextmanager
def ajustando_agendados(psicologo_id):
    """Lo que cambie de precio adentro se pasa a los turnos ya agendados. No toca los que
    tienen un pago ni los que el psicologo dejo con otro monto a mano. Deja `cantidad`."""
    resultado = SimpleNamespace(cantidad=0)
    with transaction.atomic():
        antes = _precios_agendados(psicologo_id)
        yield resultado
        for turno, precio in _precios_agendados(psicologo_id).items():
            if turno in antes and turno.monto_sesion == antes[turno] != precio:
                turno.monto_sesion = precio
                turno.save(update_fields=["monto_sesion", "actualizado_en"])
                resultado.cantidad += 1


def programar_aumento(psicologo, *, desde, valor=None, porcentaje=None, incluye_propios=True):
    """Devuelve (aumento, turnos agendados que cambiaron de precio)."""
    base = psicologo.valor_sesion_base
    if not base:
        raise ValidationError("Primero cargá el valor de tu sesión.")
    if aumento_pendiente(psicologo):
        raise ValidationError("Ya tenés un cambio de precio programado. Cancelalo para cargar otro.")
    if desde < timezone.localdate():
        raise ValidationError("La fecha no puede ser anterior a hoy.")
    if valor is None:
        valor = redondear(base * (1 + porcentaje / 100))
    else:
        porcentaje = ((valor / base - 1) * 100).quantize(Decimal("0.01"))
    if valor <= 0:
        raise ValidationError("El precio nuevo tiene que ser mayor a cero.")
    with ajustando_agendados(psicologo.pk) as ajuste:
        aumento = AumentoPrecio.objects.create(
            psicologo=psicologo, desde=desde, valor=valor, porcentaje=porcentaje, incluye_propios=incluye_propios
        )
    aplicar_aumentos(psicologo)
    return aumento, ajuste.cantidad


def cancelar_aumento(psicologo):
    """Los turnos agendados vuelven al precio que tenian. Devuelve cuantos."""
    with ajustando_agendados(psicologo.pk) as ajuste:
        AumentoPrecio.objects.filter(psicologo=psicologo, aplicado_en__isnull=True).delete()
    return ajuste.cantidad


def aplicar_aumentos(psicologo=None):
    """Pasa al perfil los aumentos cuya fecha ya llego (los turnos ya tienen su precio)."""
    pendientes = AumentoPrecio.objects.filter(aplicado_en__isnull=True, desde__lte=timezone.localdate())
    if psicologo is not None:
        pendientes = pendientes.filter(psicologo=psicologo)
    aplicados = 0
    for pk in pendientes.values_list("pk", flat=True):
        with transaction.atomic():
            aumento = AumentoPrecio.objects.select_for_update().get(pk=pk)
            if aumento.aplicado_en:
                continue
            if aumento.incluye_propios:
                for vinculo in PsicologoPaciente.objects.filter(
                    id_psicologo=aumento.psicologo_id, precio_sesion__isnull=False
                ):
                    nuevo = redondear(vinculo.precio_sesion * (1 + aumento.porcentaje / 100))
                    PsicologoPaciente.objects.filter(pk=vinculo.pk).update(precio_sesion=nuevo)
            Psicologo.objects.filter(pk=aumento.psicologo_id).update(valor_sesion_base=aumento.valor)
            aumento.aplicado_en = timezone.now()
            aumento.save(update_fields=["aplicado_en"])
            aplicados += 1
    if psicologo is not None and aplicados:
        psicologo.refresh_from_db(fields=["valor_sesion_base"])
    return aplicados


@transaction.atomic
def cambiar_monto(turno, monto):
    """El precio de una sesion puntual (una bonificacion, un error de carga)."""
    turno = Turno.objects.select_for_update().get(pk=turno.pk)
    if turno.estado in (Turno.ESTADO_CANCELADO, Turno.ESTADO_PENDIENTE_PAGO):
        raise ValidationError("No se puede cambiar el monto de un turno cancelado o que está esperando el pago.")
    if turno.facturado:
        raise ValidationError("Esta sesión ya tiene factura. Para cambiar el precio, primero anulala en Facturas.")
    if turno.estado == Turno.ESTADO_AUSENTE and turno.cargo_ausencia is not None:
        raise ValidationError("En una ausencia se cobra lo que dice tu regla. Si no querés cobrarla, elegí No cobrar.")
    if monto < turno.monto_pagado:
        raise ValidationError("El monto no puede ser menor a lo que ya pagó.")
    turno.monto_sesion = monto
    turno.save(update_fields=["monto_sesion", "actualizado_en"])
    return turno
