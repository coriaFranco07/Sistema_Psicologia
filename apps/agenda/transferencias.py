"""Pago por transferencia al alias o CBU del psicologo.

El paciente avisa que transfirio, pero eso no paga nada: un comprobante se puede falsificar.
Recien se descuenta de lo que debe cuando el psicologo ve la plata en su cuenta y confirma.
"""

import re

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import cobranza
from .models import AvisoTransferencia, ConfiguracionAgenda, Turno
from .notificaciones import enviar_transferencia_avisada, enviar_transferencia_resuelta

_ALIAS = re.compile(r"[A-Za-z0-9.-]{6,20}")


def cbu_valido(numero):
    """Digitos verificadores de un CBU o CVU."""
    if len(numero) != 22 or not (numero.isascii() and numero.isdigit()):
        return False
    for bloque in (numero[:8], numero[8:]):
        suma = sum(int(n) * (3, 1, 7, 9)[i % 4] for i, n in enumerate(reversed(bloque[:-1])))
        if (10 - suma % 10) % 10 != int(bloque[-1]):
            return False
    return True


def limpiar_destino(texto):
    """El alias o el CBU/CVU, sin espacios. Vacio si no quiere cobrar por transferencia."""
    texto = re.sub(r"\s", "", texto or "")
    if not texto:
        return ""
    if texto.replace("-", "").isdigit():
        texto = texto.replace("-", "")
        if not cbu_valido(texto):
            raise ValidationError("Ese CBU o CVU no es válido: revisá los 22 números.")
        return texto
    if not _ALIAS.fullmatch(texto):
        raise ValidationError("El alias tiene entre 6 y 20 letras, números, puntos o guiones.")
    return texto


def configuraciones_para(paciente):
    """Los psicologos con los que tuvo o tiene turnos y que cobran por transferencia."""
    return (
        ConfiguracionAgenda.objects.select_related("psicologo")
        .filter(psicologo__turnos__in=Turno.objects.de_paciente(paciente))
        .exclude(transferencia_destino="")
        .distinct()
    )


def pendientes(psicologo):
    return AvisoTransferencia.objects.select_related("paciente").filter(
        psicologo=psicologo, estado=AvisoTransferencia.PENDIENTE
    )


def avisar(psicologo, paciente, *, monto, comprobante=None):
    maximo = cobranza.maximo_a_pagar(psicologo, paciente)
    if not maximo:
        raise ValidationError("No tenés sesiones para pagar.")
    if monto > maximo:
        raise ValidationError(
            f"Entre lo que debés y tus próximos turnos hay {cobranza.pesos(maximo)}: el pago no puede ser mayor."
        )
    try:
        with transaction.atomic():
            aviso = AvisoTransferencia.objects.create(
                psicologo=psicologo, paciente=paciente, monto=monto, comprobante=comprobante or ""
            )
    except IntegrityError as exc:
        raise ValidationError("Ya avisaste una transferencia: falta que tu psicólogo la confirme.") from exc
    enviar_transferencia_avisada(aviso)
    return aviso


def _resolver(aviso, estado, monto=None):
    with transaction.atomic():
        aviso = AvisoTransferencia.objects.select_for_update().select_related("psicologo", "paciente").get(pk=aviso.pk)
        if aviso.estado != AvisoTransferencia.PENDIENTE:
            raise ValidationError("Esta transferencia ya estaba resuelta.")
        if estado == AvisoTransferencia.CONFIRMADA:
            aviso.monto = monto or aviso.monto
            cobranza.registrar_pago_del_paciente(
                aviso.psicologo, aviso.paciente, medio="TRANSFERENCIA", monto=aviso.monto
            )
        aviso.estado, aviso.resuelto_en = estado, timezone.now()
        aviso.save(update_fields=["estado", "monto", "resuelto_en"])
    enviar_transferencia_resuelta(aviso)
    return aviso


def confirmar(aviso, monto=None):
    """`monto`: lo que llego de verdad, si no es lo que aviso."""
    return _resolver(aviso, AvisoTransferencia.CONFIRMADA, monto)


def descartar(aviso):
    return _resolver(aviso, AvisoTransferencia.DESCARTADA)
