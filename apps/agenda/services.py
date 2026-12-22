"""Logica de negocio de la agenda (sin vistas), para poder testearla y
reutilizarla desde las vistas, el webhook y el comando programado."""

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.usuario.models import PsicologoPaciente

from . import mercadopago as mp
from .models import ConfiguracionAgenda, FranjaHoraria, Turno
from .notificaciones import (
    enviar_recordatorio,
    enviar_turno_cancelado,
    enviar_turno_confirmado,
)

logger = logging.getLogger(__name__)


def site_url():
    return (getattr(settings, "SITE_URL", "") or "http://localhost:8000").rstrip("/")


def absolute(path):
    return site_url() + path


# --- Vinculos y cobertura ---------------------------------------------------

def vinculo_activo(psicologo, paciente):
    return (
        PsicologoPaciente.objects.select_related("obra_social")
        .filter(
            id_psicologo=psicologo,
            id_paciente=paciente,
            id_estado__dsc_estado__iexact="ACTIVO",
            id_estado__flg_activo=True,
        )
        .first()
    )


def sesiones_usadas(vinculo):
    """Sesiones realizadas dentro del periodo autorizado por la obra social."""
    desde = vinculo.sesiones_desde or timezone.localtime(vinculo.fecha_inicio).date()
    return Turno.objects.filter(
        psicologo_id=vinculo.id_psicologo_id,
        paciente_id=vinculo.id_paciente_id,
        estado=Turno.ESTADO_REALIZADO,
        inicio__date__gte=desde,
    ).count()


def sesiones_restantes(vinculo):
    if not vinculo.es_obra_social or not vinculo.sesiones_autorizadas:
        return None
    return max(vinculo.sesiones_autorizadas - sesiones_usadas(vinculo), 0)


def precio_para(psicologo, vinculo):
    """Precio de la sesion para ese paciente: coseguro si es de obra social."""
    if vinculo is not None and vinculo.es_obra_social:
        return vinculo.coseguro
    return psicologo.valor_sesion_base


# --- Disponibilidad --------------------------------------------------------

def liberar_reservas_vencidas(ahora=None):
    """Cancela los turnos que quedaron esperando un pago que nunca llego."""
    ahora = ahora or timezone.now()
    return Turno.objects.filter(
        estado=Turno.ESTADO_PENDIENTE_PAGO,
        vence_pago_en__lt=ahora,
    ).update(
        estado=Turno.ESTADO_CANCELADO,
        cancelado_por=Turno.POR_SISTEMA,
        motivo_cancelacion="No se completó el pago a tiempo.",
        actualizado_en=ahora,
    )


def _ocupados(psicologo, desde, hasta):
    return list(
        Turno.objects.filter(
            psicologo=psicologo,
            estado__in=Turno.ESTADOS_ACTIVOS,
            inicio__lt=hasta,
            fin__gt=desde,
        ).values_list("inicio", "fin")
    )


def _se_superpone(inicio, fin, ocupados):
    return any(inicio < o_fin and fin > o_inicio for o_inicio, o_fin in ocupados)


def horarios_disponibles(psicologo, *, desde=None, dias=7, ahora=None, respetar_anticipacion=True):
    """Devuelve [(fecha, [(inicio, modalidad), ...]), ...] con los turnos libres."""
    ahora = ahora or timezone.now()
    liberar_reservas_vencidas(ahora)
    config = ConfiguracionAgenda.para(psicologo)
    duracion = timedelta(minutes=config.duracion_minutos)
    tz = timezone.get_current_timezone()

    hoy = timezone.localtime(ahora).date()
    desde = max(desde or hoy, hoy)
    limite_fecha = hoy + timedelta(days=config.dias_a_futuro)
    minimo = ahora + timedelta(hours=config.anticipacion_horas) if respetar_anticipacion else ahora

    franjas = list(FranjaHoraria.objects.filter(psicologo=psicologo, activa=True))
    if not franjas:
        return []

    rango_inicio = timezone.make_aware(datetime.combine(desde, datetime.min.time()), tz)
    rango_fin = rango_inicio + timedelta(days=dias + 1)
    ocupados = _ocupados(psicologo, rango_inicio, rango_fin)

    resultado = []
    for offset in range(dias):
        fecha = desde + timedelta(days=offset)
        if fecha > limite_fecha:
            break
        slots = []
        for franja in franjas:
            if franja.dia_semana != fecha.weekday():
                continue
            inicio = timezone.make_aware(datetime.combine(fecha, franja.hora_inicio), tz)
            fin_franja = timezone.make_aware(datetime.combine(fecha, franja.hora_fin), tz)
            while inicio + duracion <= fin_franja:
                fin = inicio + duracion
                if inicio >= minimo and not _se_superpone(inicio, fin, ocupados):
                    slots.append((inicio, franja.modalidad))
                inicio = fin
        if slots:
            slots.sort(key=lambda item: item[0])
            resultado.append((fecha, slots))
    return resultado


def es_horario_disponible(psicologo, inicio, ahora=None):
    fecha = timezone.localtime(inicio).date()
    for _, slots in horarios_disponibles(psicologo, desde=fecha, dias=1, ahora=ahora):
        for slot_inicio, modalidad in slots:
            if slot_inicio == inicio:
                return modalidad
    return None


# --- Reservas ---------------------------------------------------------------

def reservar_turno(*, psicologo, paciente, inicio, reservado_por, modalidad=None, ahora=None):
    """Crea el turno. Devuelve el Turno; lanza ValidationError si no se puede."""
    ahora = ahora or timezone.now()
    vinculo = vinculo_activo(psicologo, paciente)
    if vinculo is None:
        raise ValidationError("Solo podés reservar turnos con un psicólogo con el que tengas un vínculo activo.")

    config = ConfiguracionAgenda.para(psicologo)
    duracion = timedelta(minutes=config.duracion_minutos)
    fin = inicio + duracion

    if reservado_por == Turno.POR_PACIENTE:
        modalidad_slot = es_horario_disponible(psicologo, inicio, ahora=ahora)
        if modalidad_slot is None:
            raise ValidationError("Ese horario ya no está disponible. Elegí otro.")
        modalidad = modalidad_slot
    else:
        if inicio <= ahora:
            raise ValidationError("El turno tiene que ser en el futuro.")
        liberar_reservas_vencidas(ahora)
        if _se_superpone(inicio, fin, _ocupados(psicologo, inicio, fin)):
            raise ValidationError("Ya tenés un turno en ese horario.")
        modalidad = modalidad or Turno._meta.get_field("modalidad").default

    precio = precio_para(psicologo, vinculo)
    monto_online = config.monto_a_cobrar(precio) if reservado_por == Turno.POR_PACIENTE else None

    turno = Turno(
        psicologo=psicologo,
        paciente=paciente,
        inicio=inicio,
        fin=fin,
        modalidad=modalidad,
        monto_sesion=precio,
        reservado_por=reservado_por,
    )
    if monto_online:
        turno.estado = Turno.ESTADO_PENDIENTE_PAGO
        turno.pago_estado = Turno.PAGO_PENDIENTE
        turno.monto_online = monto_online
        turno.vence_pago_en = ahora + timedelta(minutes=Turno.MINUTOS_PARA_PAGAR)
    else:
        turno.estado = Turno.ESTADO_CONFIRMADO

    try:
        with transaction.atomic():
            turno.save()
    except IntegrityError as exc:
        raise ValidationError("Ese horario ya no está disponible. Elegí otro.") from exc

    if turno.estado == Turno.ESTADO_CONFIRMADO:
        enviar_turno_confirmado(turno)
    return turno


def cancelar_turno(turno, *, por, motivo=""):
    if not turno.es_activo:
        raise ValidationError("Este turno ya no se puede cancelar.")
    if por == Turno.POR_PACIENTE and not turno.puede_cancelar_paciente():
        config = ConfiguracionAgenda.para(turno.psicologo)
        raise ValidationError(
            f"Solo podés cancelar hasta {config.cancelacion_horas} horas antes. Escribile a tu psicólogo por el chat."
        )
    estaba_confirmado = turno.estado == Turno.ESTADO_CONFIRMADO
    turno.estado = Turno.ESTADO_CANCELADO
    turno.cancelado_por = por
    turno.motivo_cancelacion = (motivo or "")[:200]
    turno.save(update_fields=["estado", "cancelado_por", "motivo_cancelacion", "actualizado_en"])
    if estaba_confirmado:
        enviar_turno_cancelado(turno)
    return turno


def marcar_asistencia(turno, *, estado):
    if estado not in (Turno.ESTADO_REALIZADO, Turno.ESTADO_AUSENTE):
        raise ValidationError("Estado inválido.")
    if turno.estado not in (Turno.ESTADO_CONFIRMADO, Turno.ESTADO_REALIZADO, Turno.ESTADO_AUSENTE):
        raise ValidationError("Solo se puede marcar la asistencia de un turno confirmado.")
    if turno.inicio > timezone.now():
        raise ValidationError("Todavía no llegó la hora de este turno.")
    turno.estado = estado
    turno.save(update_fields=["estado", "actualizado_en"])
    return turno


def registrar_pago_externo(turno, *, medio):
    medios = dict(Turno.MEDIO_CHOICES)
    if medio not in medios:
        raise ValidationError("Medio de pago inválido.")
    if turno.estado == Turno.ESTADO_CANCELADO:
        raise ValidationError("El turno está cancelado.")
    turno.pago_estado = Turno.PAGO_EXTERNO
    turno.medio_pago_externo = medio
    turno.save(update_fields=["pago_estado", "medio_pago_externo", "actualizado_en"])
    return turno


# --- Mercado Pago -----------------------------------------------------------

def token_vigente(config):
    """Access token del psicologo, renovandolo si esta por vencer."""
    if not config.mp_conectado:
        return ""
    if config.mp_token_expira and config.mp_token_expira - timezone.now() < timedelta(days=7) and config.mp_refresh_token:
        try:
            data = mp.renovar_token(config.mp_refresh_token)
            config.guardar_tokens_mp(
                access_token=data["access_token"],
                refresh_token=data.get("refresh_token") or config.mp_refresh_token,
                user_id=data.get("user_id") or config.mp_user_id,
                expires_in=data.get("expires_in"),
            )
            config.save()
        except (mp.MercadoPagoError, KeyError):
            logger.warning("No se pudo renovar el token de Mercado Pago del psicologo %s", config.psicologo_id)
    return config.mp_access_token


def link_de_pago(turno):
    """Crea (o reutiliza) la preferencia de pago y devuelve la URL de Mercado Pago."""
    if not turno.pago_pendiente_vigente:
        raise ValidationError("Este turno no tiene un pago pendiente.")
    if turno.mp_init_point:
        return turno.mp_init_point
    config = ConfiguracionAgenda.para(turno.psicologo)
    token = token_vigente(config)
    if not token:
        raise ValidationError("El psicólogo no tiene Mercado Pago conectado.")

    concepto = "Seña" if config.modo_cobro == ConfiguracionAgenda.COBRO_SENA else "Sesión"
    inicio_local = timezone.localtime(turno.inicio)
    data = mp.crear_preferencia(
        access_token=token,
        titulo=f"{concepto} con {turno.psicologo.nombres} - {inicio_local:%d/%m %H:%M}",
        monto=turno.monto_online,
        referencia=f"turno-{turno.pk}",
        email_pagador=turno.paciente.email,
        back_url=absolute(reverse("agenda:pago_retorno")) + f"?turno={turno.pk}",
        notification_url=absolute(reverse("agenda:mp_webhook")) + f"?turno={turno.pk}",
        vence_en=turno.vence_pago_en,
    )
    turno.mp_preference_id = str(data.get("id", ""))
    turno.mp_init_point = data.get("init_point") or data.get("sandbox_init_point") or ""
    turno.save(update_fields=["mp_preference_id", "mp_init_point", "actualizado_en"])
    if not turno.mp_init_point:
        raise ValidationError("Mercado Pago no devolvió un link de pago.")
    return turno.mp_init_point


def verificar_pago(turno, payment_id):
    """Consulta el pago en Mercado Pago (con el token del psicologo) y actualiza el turno.

    Nunca se confia en los parametros de la URL ni en el cuerpo del webhook:
    siempre se pregunta a la API.
    """
    if not payment_id:
        return turno
    config = ConfiguracionAgenda.para(turno.psicologo)
    token = token_vigente(config)
    if not token:
        return turno
    pago = mp.obtener_pago(access_token=token, payment_id=payment_id)
    if pago.get("external_reference") != f"turno-{turno.pk}":
        logger.warning("Pago %s no corresponde al turno %s", payment_id, turno.pk)
        return turno
    if pago.get("status") != "approved":
        return turno
    monto = pago.get("transaction_amount")
    if turno.monto_online is not None and monto is not None and float(monto) + 0.01 < float(turno.monto_online):
        logger.warning("Pago %s con monto menor al esperado para el turno %s", payment_id, turno.pk)
        return turno

    with transaction.atomic():
        turno = Turno.objects.select_for_update().get(pk=turno.pk)
        if turno.pago_estado == Turno.PAGO_ONLINE:
            return turno
        turno.pago_estado = Turno.PAGO_ONLINE
        turno.mp_payment_id = str(payment_id)
        confirmar = turno.estado in (Turno.ESTADO_PENDIENTE_PAGO, Turno.ESTADO_CANCELADO)
        if turno.estado == Turno.ESTADO_CANCELADO and turno.cancelado_por == Turno.POR_SISTEMA:
            # Pago tardio: si el horario sigue libre se confirma; si no, queda para devolver.
            ocupado = Turno.objects.filter(
                psicologo=turno.psicologo, inicio=turno.inicio, estado__in=Turno.ESTADOS_ACTIVOS
            ).exclude(pk=turno.pk).exists()
            confirmar = not ocupado
            if ocupado:
                turno.motivo_cancelacion = "Pago recibido tarde y el horario ya estaba tomado: hay que devolverlo."
        elif turno.estado == Turno.ESTADO_CANCELADO:
            confirmar = False
        if confirmar:
            turno.estado = Turno.ESTADO_CONFIRMADO
            turno.cancelado_por = ""
            turno.motivo_cancelacion = ""
        turno.save()
    if confirmar:
        enviar_turno_confirmado(turno)
    return turno


# --- Recordatorios ----------------------------------------------------------

def enviar_recordatorios(ahora=None):
    """Envia el recordatorio de los turnos confirmados que entran en la ventana de cada psicologo."""
    ahora = ahora or timezone.now()
    enviados = 0
    candidatos = Turno.objects.select_related("psicologo", "paciente").filter(
        estado=Turno.ESTADO_CONFIRMADO,
        recordatorio_enviado_en__isnull=True,
        inicio__gt=ahora,
        inicio__lte=ahora + timedelta(hours=72),
    )
    for turno in candidatos:
        config = ConfiguracionAgenda.para(turno.psicologo)
        if turno.inicio - ahora > timedelta(hours=config.recordatorio_horas):
            continue
        if enviar_recordatorio(turno):
            turno.recordatorio_enviado_en = ahora
            turno.save(update_fields=["recordatorio_enviado_en"])
            enviados += 1
    return enviados
