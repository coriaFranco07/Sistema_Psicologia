"""Cuentas: que pago cada paciente, que falta y cuanto se cobro en el mes.

Cada pago es un Cobro, asi una sesion puede tener varios (la sena por Mercado Pago y el
resto en efectivo). Lo que se debe sale de las sesiones realizadas que no estan cubiertas.

Una "cuenta" es lo que paga una persona por una sesion: el Turno, si es individual, o su
ParticipanteTurno, si es de pareja o familia. Las dos responden a lo mismo (ver models.Cuenta).
"""

from decimal import Decimal
from itertools import chain

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, DecimalField, F, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import Cobro, ParticipanteTurno, Turno

CERO = Decimal("0")
_PLATA = DecimalField(max_digits=12, decimal_places=2)


def pesos(monto):
    texto = f"{monto:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return "$" + texto.removesuffix(",00")


def _con_cobrado(cuentas):
    """Agrega `cobrado`, lo pagado sin contar lo devuelto, y `total`, como `Cuenta.a_cobrar`."""
    es_parte = cuentas.model is ParticipanteTurno
    dueno, de, precio = ("participacion", "turno__", "monto") if es_parte else ("turno", "", "monto_sesion")
    suma = (
        Cobro.objects.filter(**{dueno: OuterRef("pk")}, devuelto_en__isnull=True)
        .order_by()
        .values(dueno)
        .annotate(total=Sum("monto"))
        .values("total")
    )
    total = Case(
        When(
            Q(**{f"{de}estado": Turno.ESTADO_CANCELADO}),
            then=Coalesce("cargo_ausencia", Value(CERO), output_field=_PLATA),
        ),
        When(Q(**{f"{de}estado": Turno.ESTADO_AUSENTE}, cargo_ausencia__isnull=False), then=F("cargo_ausencia")),
        default=F(precio),
        output_field=_PLATA,
    )
    return cuentas.annotate(
        cobrado=Coalesce(Subquery(suma, output_field=_PLATA), Value(CERO), output_field=_PLATA), total=total
    )


def cuentas(psicologo, paciente=None, *, estados, ausencias=(), **turno):
    """Las individuales y las partes de sesiones conjuntas, juntas y por fecha. `estados` van
    todas; `ausencias` son estados que solo van si se cobra la ausencia; `turno` son filtros."""

    def condicion(de):
        return Q(**{f"{de}estado__in": estados}) | Q(**{f"{de}estado__in": ausencias}, cargo_ausencia__gt=0)

    individuales = Turno.objects.filter(condicion(""), psicologo=psicologo, grupo__isnull=True, **turno)
    partes = ParticipanteTurno.objects.select_related("turno__grupo", "turno__psicologo").filter(
        condicion("turno__"), turno__psicologo=psicologo, **{f"turno__{campo}": valor for campo, valor in turno.items()}
    )
    if paciente is not None:
        individuales, partes = individuales.filter(paciente=paciente), partes.filter(paciente=paciente)
    listas = (
        _con_cobrado(consulta).select_related("paciente__datos_personales").prefetch_related("cobros")
        for consulta in (individuales, partes)
    )
    return sorted(chain(*listas), key=lambda c: c.inicio)


def _falta_pagar(lista):
    return [c for c in lista if (c.total or CERO) > c.cobrado]


def cuentas_con_deuda(psicologo, paciente=None):
    """Sesiones realizadas y ausencias que se cobran, sin pagar del todo, de la mas vieja a la mas nueva."""
    return _falta_pagar(
        cuentas(
            psicologo, paciente, estados=[Turno.ESTADO_REALIZADO],
            ausencias=[Turno.ESTADO_AUSENTE, Turno.ESTADO_CANCELADO],
        )
    )


def deudores(psicologo):
    """[{paciente, deuda, sesiones, desde}], primero el que mas debe."""
    filas = {}
    for turno in cuentas_con_deuda(psicologo):
        fila = filas.setdefault(
            turno.paciente_id, {"paciente": turno.paciente, "deuda": CERO, "sesiones": 0, "desde": turno.inicio}
        )
        fila["deuda"] += turno.total - turno.cobrado
        fila["sesiones"] += 1
    return sorted(filas.values(), key=lambda f: (-f["deuda"], f["paciente"].nombres.lower()))


def deudas_del_grupo(grupo):
    """{paciente_id: lo que debe} solo de las sesiones de esa pareja o familia."""
    deudas = {}
    for cuenta in cuentas_con_deuda(grupo.psicologo):
        if cuenta.es_parte and cuenta.turno.grupo_id == grupo.pk:
            deudas[cuenta.paciente_id] = deudas.get(cuenta.paciente_id, CERO) + cuenta.total - cuenta.cobrado
    return deudas


def deuda_de(psicologo, paciente):
    return sum((t.total - t.cobrado for t in cuentas_con_deuda(psicologo, paciente)), CERO)


def cobros_del_periodo(psicologo, desde, hasta):
    """Pagos con fecha en [desde, hasta), sin los devueltos."""
    return (
        Cobro.objects.select_related("turno__paciente", "participacion__paciente")
        .filter(turno__psicologo=psicologo, devuelto_en__isnull=True, fecha__gte=desde, fecha__lt=hasta)
        .order_by("-fecha", "-pk")
    )


def _validar_medio(medio):
    if medio not in dict(Turno.MEDIO_CHOICES):
        raise ValidationError("Medio de pago inválido.")


def _validar_fecha(fecha):
    fecha = fecha or timezone.localdate()
    if fecha > timezone.localdate():
        raise ValidationError("La fecha del pago no puede ser futura.")
    return fecha


def _actualizar_estado(turno):
    """`pago_estado` resume los cobros: si hubo uno online, queda online."""
    medios = set(turno.cobros.filter(devuelto_en__isnull=True).values_list("medio", flat=True))
    if Cobro.MERCADO_PAGO in medios:
        turno.pago_estado = Turno.PAGO_ONLINE
    else:
        turno.pago_estado = Turno.PAGO_EXTERNO if medios else Turno.PAGO_NO_APLICA
    ultimo = (
        turno.cobros.filter(devuelto_en__isnull=True).exclude(medio=Cobro.MERCADO_PAGO).order_by("fecha", "pk").last()
    )
    turno.medio_pago_externo = ultimo.medio if ultimo else ""
    turno.save(update_fields=["pago_estado", "medio_pago_externo", "actualizado_en"])


@transaction.atomic
def registrar_pago_externo(turno, *, medio, monto=None, fecha=None):
    """Un pago por fuera del sistema. Sin `monto`, es todo lo que falta de esa cuenta."""
    _validar_medio(medio)
    fecha = _validar_fecha(fecha)
    if not turno.es_parte and turno.grupo_id:
        raise ValidationError("En una sesión conjunta, registrá el pago de cada persona.")
    sesion = Turno.objects.select_for_update().get(pk=turno.turno_id if turno.es_parte else turno.pk)
    bloqueado = sesion.participantes.get(pk=turno.pk) if turno.es_parte else sesion
    if bloqueado.estado == Turno.ESTADO_CANCELADO and not bloqueado.cargo_ausencia:
        raise ValidationError("El turno está cancelado.")
    if bloqueado.estado == Turno.ESTADO_PENDIENTE_PAGO:
        raise ValidationError("Este turno está esperando el pago por Mercado Pago.")
    if monto is None:
        monto = bloqueado.saldo
    if bloqueado.monto_sesion is None:
        if not monto:
            raise ValidationError("Esta sesión no tiene precio: escribí cuánto te pagó.")
        bloqueado.monto_sesion = monto
        bloqueado.save(update_fields=["monto_sesion", "actualizado_en"])
    if monto <= 0:
        raise ValidationError("Esta sesión ya está paga." if not bloqueado.saldo else "El monto tiene que ser mayor a cero.")
    if monto > bloqueado.saldo:
        raise ValidationError(f"De esta sesión faltan {pesos(bloqueado.saldo)}: el pago no puede ser mayor.")
    cobro = Cobro.objects.create(
        turno=sesion, participacion=bloqueado if turno.es_parte else None, monto=monto, medio=medio, fecha=fecha
    )
    _actualizar_estado(sesion)
    turno.refresh_from_db()
    return cobro


def proximas_sin_pagar(psicologo, paciente):
    return _falta_pagar(
        cuentas(psicologo, paciente, estados=[Turno.ESTADO_CONFIRMADO], inicio__gt=timezone.now())
    )


def maximo_a_pagar(psicologo, paciente):
    """Lo que debe mas lo que podria adelantar de sus proximos turnos."""
    proximos = sum((t.total - t.cobrado for t in proximas_sin_pagar(psicologo, paciente)), CERO)
    return deuda_de(psicologo, paciente) + proximos


@transaction.atomic
def registrar_pago_del_paciente(psicologo, paciente, *, medio, monto, fecha=None):
    """Reparte un pago entre las sesiones que debe, de la mas vieja a la mas nueva.
    Si sobra, adelanta los proximos turnos. Devuelve los cobros creados."""
    _validar_medio(medio)
    fecha = _validar_fecha(fecha)
    if not monto or monto <= 0:
        raise ValidationError("El monto tiene que ser mayor a cero.")
    Turno.objects.select_for_update().filter(psicologo=psicologo, paciente=paciente).exists()
    proximos = proximas_sin_pagar(psicologo, paciente)
    resto, cobros = Decimal(monto), []
    for turno in [*cuentas_con_deuda(psicologo, paciente), *proximos]:
        if resto <= 0:
            break
        parte = min(resto, turno.total - turno.cobrado)
        cobros.append(registrar_pago_externo(turno, medio=medio, monto=parte, fecha=fecha))
        resto -= parte
    if resto > 0:
        maximo = Decimal(monto) - resto
        raise ValidationError(
            f"Entre lo que debe y sus próximos turnos hay {pesos(maximo)}: el pago no puede ser mayor."
            if maximo
            else "No tiene sesiones para pagar."
        )
    return cobros


@transaction.atomic
def registrar_pago_online(turno, *, payment_id, monto):
    """El pago que confirmo Mercado Pago (ver services.verificar_pago)."""
    Cobro.objects.create(
        turno=turno, monto=monto, medio=Cobro.MERCADO_PAGO, fecha=timezone.localdate(), mp_payment_id=str(payment_id)
    )


@transaction.atomic
def borrar_cobro(cobro):
    """Para corregir un pago mal cargado. Los de Mercado Pago no se tocan."""
    if cobro.medio == Cobro.MERCADO_PAGO:
        raise ValidationError("Un pago de Mercado Pago no se puede borrar.")
    turno = cobro.turno
    cobro.delete()
    _actualizar_estado(turno)


@transaction.atomic
def marcar_devuelto(turno):
    """Ya se devolvio lo que sobraba de un turno que no se hizo: deja de contar como cobrado.
    Si se cobra la ausencia, esa parte queda."""
    if turno.estado != Turno.ESTADO_CANCELADO and not (
        turno.estado == Turno.ESTADO_AUSENTE and turno.cargo_ausencia is not None
    ):
        raise ValidationError("Solo se devuelven los pagos de turnos cancelados.")
    ahora, queda = timezone.now(), turno.a_cobrar
    sesion = turno.turno if turno.es_parte else turno
    for cobro in turno.cobros.filter(devuelto_en__isnull=True).order_by("fecha", "pk"):
        if cobro.monto <= queda and queda:
            queda -= cobro.monto
            continue
        if queda:
            Cobro.objects.create(
                turno=sesion, participacion=cobro.participacion, monto=cobro.monto - queda, medio=cobro.medio,
                fecha=cobro.fecha, devuelto_en=ahora,
            )
            cobro.monto, queda = queda, CERO
        else:
            cobro.devuelto_en = ahora
        cobro.save(update_fields=["monto", "devuelto_en"])
    _actualizar_estado(sesion)


def pagos_a_devolver(psicologo):
    """Cuentas de sesiones que no se hicieron y tienen pagado mas de lo que se cobra."""
    con_pagos = Cobro.objects.filter(turno__psicologo=psicologo, devuelto_en__isnull=True).values("turno")
    no_se_hizo = cuentas(psicologo, estados=[Turno.ESTADO_CANCELADO, Turno.ESTADO_AUSENTE], pk__in=con_pagos)
    return [
        c for c in no_se_hizo
        if c.pagos
        and (c.estado == Turno.ESTADO_CANCELADO or c.cargo_ausencia is not None)
        and (c.cobrado > (c.total or CERO) or not c.cobrado)
    ]
