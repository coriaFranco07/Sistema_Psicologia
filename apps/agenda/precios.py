"""Cuanto vale cada sesion.

Orden: coseguro si va por obra social, el precio propio del paciente si tiene uno, y si
no el valor general. Un aumento con fecha vale para las sesiones de ese dia en adelante,
incluidas las que ya estan agendadas, y recien ese dia cambia el valor del perfil.

Las sesiones de pareja y familia tienen su precio propio, que se reparte entre los que pagan.
"""

from contextlib import contextmanager
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.usuario.models import Grupo, Psicologo, PsicologoPaciente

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


# --- Sesiones conjuntas ---------------------------------------------------------

def _precio_grupo(grupo, aumento, dia):
    if aumento is None or not aumento.incluye_propios or dia < aumento.desde:
        return grupo.precio_sesion
    return redondear(grupo.precio_sesion * (1 + aumento.porcentaje / 100))


def precio_para_grupo(grupo, dia=None):
    return _precio_grupo(grupo, aumento_pendiente(grupo.psicologo), dia or timezone.localdate())


def reparto(grupo, total, pacientes):
    """{paciente_id: lo que paga}. Siempre suma el total: los centavos que sobran van al primero."""
    pacientes = list(pacientes)
    if grupo.forma_pago == Grupo.UNO and grupo.pagador_id in pacientes:
        return {p: total if p == grupo.pagador_id else Decimal("0") for p in pacientes}
    parte = (total / len(pacientes)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    montos = dict.fromkeys(pacientes, parte)
    montos[pacientes[0]] += total - parte * len(pacientes)
    return montos


def _escribir_partes(turno, montos):
    for parte in turno.partes:
        if parte.monto != montos[parte.paciente_id]:
            parte.monto = montos[parte.paciente_id]
            parte.save(update_fields=["monto", "actualizado_en"])


def repartir(turno):
    """Escribe cuanto paga cada uno, segun el precio de la sesion y la forma de pago de hoy."""
    _escribir_partes(turno, reparto(turno.grupo, turno.monto_sesion, [p.paciente_id for p in turno.partes]))


# --- Cambios de precio ------------------------------------------------------------

def _precio_actual(turno):
    if turno.grupo_id is None:
        return turno.monto_sesion
    return turno.monto_sesion, {p.paciente_id: p.monto for p in turno.partes}


def _precios_agendados(psicologo_id):
    """{turno: precio que le corresponde} de los turnos futuros sin ningun pago. En las
    sesiones conjuntas el precio es (total, reparto)."""
    base = Psicologo.objects.values_list("valor_sesion_base", flat=True).get(pk=psicologo_id)
    aumento = AumentoPrecio.objects.filter(psicologo=psicologo_id, aplicado_en__isnull=True).first()
    vinculos = {v.id_paciente_id: v for v in PsicologoPaciente.objects.filter(id_psicologo=psicologo_id)}
    turnos = Turno.objects.filter(
        psicologo=psicologo_id, estado=Turno.ESTADO_CONFIRMADO, inicio__gt=timezone.now(),
        pago_estado=Turno.PAGO_NO_APLICA, cobros__isnull=True,
    ).select_related("grupo").prefetch_related("participantes")
    precios = {}
    for t in turnos:
        dia = timezone.localtime(t.inicio).date()
        if t.grupo_id is None:
            precios[t] = _precio(base, vinculos.get(t.paciente_id), aumento, dia)
        else:
            total = _precio_grupo(t.grupo, aumento, dia)
            precios[t] = total, reparto(t.grupo, total, [p.paciente_id for p in t.partes])
    return precios


@contextmanager
def ajustando_agendados(psicologo_id):
    """Lo que cambie de precio adentro se pasa a los turnos ya agendados. No toca los que
    tienen un pago ni los que el psicologo dejo con otro monto a mano. Deja `cantidad`."""
    resultado = SimpleNamespace(cantidad=0)
    with transaction.atomic():
        antes = _precios_agendados(psicologo_id)
        yield resultado
        for turno, precio in _precios_agendados(psicologo_id).items():
            if turno in antes and _precio_actual(turno) == antes[turno] != precio:
                if turno.grupo_id is None:
                    turno.monto_sesion = precio
                else:
                    turno.monto_sesion, montos = precio
                    _escribir_partes(turno, montos)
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
                for grupo in Grupo.objects.filter(psicologo=aumento.psicologo_id, cerrado_en__isnull=True):
                    nuevo = redondear(grupo.precio_sesion * (1 + aumento.porcentaje / 100))
                    Grupo.objects.filter(pk=grupo.pk).update(precio_sesion=nuevo)
            Psicologo.objects.filter(pk=aumento.psicologo_id).update(valor_sesion_base=aumento.valor)
            aumento.aplicado_en = timezone.now()
            aumento.save(update_fields=["aplicado_en"])
            aplicados += 1
    if psicologo is not None and aplicados:
        psicologo.refresh_from_db(fields=["valor_sesion_base"])
    return aplicados


def _para_cambiar_monto(turno):
    turno = Turno.objects.select_for_update().get(pk=turno.pk)
    if turno.estado in (Turno.ESTADO_CANCELADO, Turno.ESTADO_PENDIENTE_PAGO):
        raise ValidationError("No se puede cambiar el monto de un turno cancelado o que está esperando el pago.")
    if turno.facturado:
        raise ValidationError("Esta sesión ya tiene factura. Para cambiar el precio, primero anulala en Facturas.")
    if turno.estado == Turno.ESTADO_AUSENTE and any(p.cargo_ausencia is not None for p in turno.partes):
        raise ValidationError("En una ausencia se cobra lo que dice tu regla. Si no querés cobrarla, elegí No cobrar.")
    return turno


@transaction.atomic
def cambiar_monto(turno, monto):
    """El precio de una sesion puntual (una bonificacion, un error de carga)."""
    turno = _para_cambiar_monto(turno)
    if monto < turno.monto_pagado:
        raise ValidationError("El monto no puede ser menor a lo que ya pagó.")
    turno.monto_sesion = monto
    turno.save(update_fields=["monto_sesion", "actualizado_en"])
    return turno


@transaction.atomic
def cambiar_partes(turno, montos):
    """Lo mismo en una sesion conjunta: {paciente_id: lo que paga}. El precio es la suma."""
    turno = _para_cambiar_monto(turno)
    for parte in turno.partes:
        if montos[parte.paciente_id] < parte.monto_pagado:
            raise ValidationError(f"{parte.paciente.nombres} ya pagó más que eso.")
    _escribir_partes(turno, montos)
    turno.monto_sesion = sum(montos.values(), Decimal("0"))
    turno.save(update_fields=["monto_sesion", "actualizado_en"])
    return turno
