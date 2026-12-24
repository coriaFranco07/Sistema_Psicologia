"""Cuentas: que pago cada paciente, que falta y cuanto se cobro en el mes.

Cada pago es un Cobro, asi una sesion puede tener varios (la sena por Mercado Pago y el
resto en efectivo). Lo que se debe sale de las sesiones realizadas que no estan cubiertas.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, DecimalField, F, OuterRef, Prefetch, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import Cobro, Turno

CERO = Decimal("0")
_PLATA = DecimalField(max_digits=12, decimal_places=2)


def pesos(monto):
    texto = f"{monto:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return "$" + texto.removesuffix(",00")


def con_cobrado(turnos):
    """Agrega `cobrado`, lo pagado sin contar lo devuelto, y `total`, como `Turno.a_cobrar`."""
    suma = (
        Cobro.objects.filter(turno=OuterRef("pk"), devuelto_en__isnull=True)
        .order_by()
        .values("turno")
        .annotate(total=Sum("monto"))
        .values("total")
    )
    total = Case(
        When(estado=Turno.ESTADO_CANCELADO, then=Coalesce("cargo_ausencia", Value(CERO), output_field=_PLATA)),
        When(estado=Turno.ESTADO_AUSENTE, cargo_ausencia__isnull=False, then=F("cargo_ausencia")),
        default=F("monto_sesion"),
        output_field=_PLATA,
    )
    return turnos.annotate(
        cobrado=Coalesce(Subquery(suma, output_field=_PLATA), Value(CERO), output_field=_PLATA), total=total
    )


def turnos_con_deuda(psicologo, paciente=None):
    """Sesiones realizadas y ausencias que se cobran, sin pagar del todo, de la mas vieja a la mas nueva."""
    ausencia = Q(estado__in=(Turno.ESTADO_AUSENTE, Turno.ESTADO_CANCELADO), cargo_ausencia__gt=0)
    turnos = con_cobrado(
        Turno.objects.filter(Q(estado=Turno.ESTADO_REALIZADO) | ausencia, psicologo=psicologo)
    ).filter(total__gt=F("cobrado"))
    if paciente is not None:
        turnos = turnos.filter(paciente=paciente)
    return turnos.order_by("inicio")


def deudores(psicologo):
    """[{paciente, deuda, sesiones, desde}], primero el que mas debe."""
    filas = {}
    for turno in turnos_con_deuda(psicologo).select_related("paciente__datos_personales"):
        fila = filas.setdefault(
            turno.paciente_id, {"paciente": turno.paciente, "deuda": CERO, "sesiones": 0, "desde": turno.inicio}
        )
        fila["deuda"] += turno.total - turno.cobrado
        fila["sesiones"] += 1
    return sorted(filas.values(), key=lambda f: (-f["deuda"], f["paciente"].nombres.lower()))


def deuda_de(psicologo, paciente):
    return sum((t.total - t.cobrado for t in turnos_con_deuda(psicologo, paciente)), CERO)


def cobros_del_periodo(psicologo, desde, hasta):
    """Pagos con fecha en [desde, hasta), sin los devueltos."""
    return (
        Cobro.objects.select_related("turno__paciente")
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
    """Un pago por fuera del sistema. Sin `monto`, es todo lo que falta de esa sesion."""
    _validar_medio(medio)
    fecha = _validar_fecha(fecha)
    bloqueado = Turno.objects.select_for_update().get(pk=turno.pk)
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
    cobro = Cobro.objects.create(turno=bloqueado, monto=monto, medio=medio, fecha=fecha)
    _actualizar_estado(bloqueado)
    turno.refresh_from_db()
    return cobro


def _proximos_sin_pagar(psicologo, paciente):
    return con_cobrado(
        Turno.objects.filter(
            psicologo=psicologo, paciente=paciente, estado=Turno.ESTADO_CONFIRMADO, inicio__gt=timezone.now()
        )
    ).filter(total__gt=F("cobrado")).order_by("inicio")


def maximo_a_pagar(psicologo, paciente):
    """Lo que debe mas lo que podria adelantar de sus proximos turnos."""
    proximos = sum((t.total - t.cobrado for t in _proximos_sin_pagar(psicologo, paciente)), CERO)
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
    proximos = _proximos_sin_pagar(psicologo, paciente)
    resto, cobros = Decimal(monto), []
    for turno in [*turnos_con_deuda(psicologo, paciente), *proximos]:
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
    for cobro in turno.cobros.filter(devuelto_en__isnull=True).order_by("fecha", "pk"):
        if cobro.monto <= queda and queda:
            queda -= cobro.monto
            continue
        if queda:
            Cobro.objects.create(
                turno=turno, monto=cobro.monto - queda, medio=cobro.medio, fecha=cobro.fecha, devuelto_en=ahora
            )
            cobro.monto, queda = queda, CERO
        else:
            cobro.devuelto_en = ahora
        cobro.save(update_fields=["monto", "devuelto_en"])
    _actualizar_estado(turno)


def pagos_a_devolver(psicologo):
    cobros = Cobro.objects.filter(devuelto_en__isnull=True)
    no_se_hizo = Q(estado=Turno.ESTADO_CANCELADO) | Q(estado=Turno.ESTADO_AUSENTE, cargo_ausencia__isnull=False)
    return (
        con_cobrado(Turno.objects.select_related("paciente"))
        .filter(no_se_hizo, psicologo=psicologo, cobros__in=cobros)
        .filter(Q(cobrado__gt=F("total")) | Q(cobrado=0))
        .prefetch_related(Prefetch("cobros"))
        .distinct()
    )
