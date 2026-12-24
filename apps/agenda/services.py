"""Logica de negocio de la agenda (sin vistas), para poder testearla y
reutilizarla desde las vistas, el webhook y el comando programado."""

import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.usuario.models import PsicologoOficina, PsicologoPaciente

from . import ausencias, google_meet
from . import mercadopago as mp
from .cobranza import registrar_pago_externo, registrar_pago_online  # noqa: F401
from .precios import precio_para, precio_para_grupo, repartir
from .models import (
    MODALIDAD_PRESENCIAL,
    BloqueoAgenda,
    ConfiguracionAgenda,
    FranjaHoraria,
    ParticipanteTurno,
    Turno,
)
from .notificaciones import (
    enviar_cambio_no_va,
    enviar_pocas_sesiones,
    enviar_recordatorio,
    enviar_serie_cancelada,
    enviar_serie_confirmada,
    enviar_turno_cancelado,
    enviar_turno_confirmado,
    enviar_turno_reprogramado,
)

logger = logging.getLogger(__name__)

POCAS_SESIONES = 2  # autorizadas por la obra social: desde aca se avisa
MAX_SESIONES_PASADAS = 110  # dos anios de sesiones semanales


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


def pocas_sesiones(psicologo):
    """Vinculos activos a los que les quedan POCAS_SESIONES autorizadas o menos, con
    `restantes` y `agendadas` (los turnos que ya tienen dados). Primero los mas urgentes."""
    vinculos = PsicologoPaciente.objects.select_related("id_paciente", "obra_social").filter(
        id_psicologo=psicologo,
        modalidad_pago=PsicologoPaciente.MODALIDAD_OBRA_SOCIAL,
        sesiones_autorizadas__gt=0,
        id_estado__dsc_estado__iexact="ACTIVO",
        id_estado__flg_activo=True,
    )
    avisos = []
    for vinculo in vinculos:
        vinculo.restantes = sesiones_restantes(vinculo)
        if vinculo.restantes <= POCAS_SESIONES:
            vinculo.agendadas = Turno.objects.filter(
                psicologo=psicologo, paciente=vinculo.id_paciente, estado__in=Turno.ESTADOS_ACTIVOS,
                inicio__gt=timezone.now(),
            ).count()
            avisos.append(vinculo)
    return sorted(avisos, key=lambda v: (v.restantes, -v.agendadas))


def _avisar_pocas_sesiones(turno):
    """Un mail al psicologo cuando quedan POCAS_SESIONES y otro cuando se terminan."""
    # Las sesiones conjuntas son siempre particulares.
    vinculo = vinculo_activo(turno.psicologo, turno.paciente) if turno.grupo_id is None else None
    if vinculo is None:
        return
    restantes = sesiones_restantes(vinculo)
    desde = vinculo.sesiones_desde or timezone.localtime(vinculo.fecha_inicio).date()
    if restantes in (0, POCAS_SESIONES) and timezone.localtime(turno.inicio).date() >= desde:
        transaction.on_commit(lambda: enviar_pocas_sesiones(vinculo, restantes))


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


def _ocupados(psicologo, desde, hasta, excluir=None):
    turnos = Turno.objects.filter(
        psicologo=psicologo,
        estado__in=Turno.ESTADOS_ACTIVOS,
        inicio__lt=hasta,
        fin__gt=desde,
    )
    if excluir is not None:
        turnos = turnos.exclude(pk=excluir.pk)
    return list(turnos.values_list("inicio", "fin"))


def _bloqueados(psicologo, desde, hasta):
    return list(
        BloqueoAgenda.objects.filter(psicologo=psicologo, desde__lt=hasta, hasta__gt=desde).values_list("desde", "hasta")
    )


def _se_superpone(inicio, fin, ocupados):
    return any(inicio < o_fin and fin > o_inicio for o_inicio, o_fin in ocupados)


def horarios_disponibles(psicologo, *, desde=None, dias=7, ahora=None, respetar_anticipacion=True, excluir=None):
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

    # Una franja presencial en una sede dada de baja no se ofrece.
    franjas = list(
        FranjaHoraria.objects.filter(psicologo=psicologo, activa=True).exclude(
            modalidad=MODALIDAD_PRESENCIAL, sede__id_estado__dsc_estado__iexact="INACTIVO"
        )
    )
    if not franjas:
        return []

    rango_inicio = timezone.make_aware(datetime.combine(desde, datetime.min.time()), tz)
    rango_fin = rango_inicio + timedelta(days=dias + 1)
    ocupados = _ocupados(psicologo, rango_inicio, rango_fin, excluir) + _bloqueados(psicologo, rango_inicio, rango_fin)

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


def es_horario_disponible(psicologo, inicio, ahora=None, excluir=None):
    fecha = timezone.localtime(inicio).date()
    for _, slots in horarios_disponibles(psicologo, desde=fecha, dias=1, ahora=ahora, excluir=excluir):
        for slot_inicio, modalidad in slots:
            if slot_inicio == inicio:
                return modalidad
    return None


def sede_para(psicologo, inicio, modalidad, elegida=None):
    """Sede de una sesion presencial: la elegida; si no, la de la franja de ese
    horario; si no, la unica que tenga. Las virtuales no llevan sede."""
    if modalidad != MODALIDAD_PRESENCIAL:
        return None
    if elegida is not None:
        if elegida.id_psicologo_id != psicologo.pk or not elegida.activa:
            raise ValidationError("Esa oficina no está disponible.")
        return elegida
    local = timezone.localtime(inicio)
    franja = (
        FranjaHoraria.objects.select_related("sede__id_estado", "sede__id_localidad")
        .filter(
            psicologo=psicologo, activa=True, modalidad=MODALIDAD_PRESENCIAL, dia_semana=local.weekday(),
            hora_inicio__lte=local.time(), hora_fin__gt=local.time(),
        )
        .first()
    )
    if franja and franja.sede and franja.sede.activa:
        return franja.sede
    sedes = list(PsicologoOficina.activas_de(psicologo)[:2])
    return sedes[0] if len(sedes) == 1 else None


def horarios_con_sede(psicologo, dias):
    """Agrega a cada horario libre su sede: [(fecha, [(inicio, modalidad, sede)])]."""
    vistas, resultado = {}, []
    for fecha, slots in dias:
        fila = []
        for inicio, modalidad in slots:
            local = timezone.localtime(inicio)
            clave = (local.weekday(), local.time(), modalidad)
            if clave not in vistas:
                vistas[clave] = sede_para(psicologo, inicio, modalidad)
            fila.append((inicio, modalidad, vistas[clave]))
        resultado.append((fecha, fila))
    return resultado


# --- Reservas ---------------------------------------------------------------

def _validar_horario_del_psicologo(psicologo, inicio, fin, ahora, excluir=None):
    """El psicologo puede agendar fuera de sus franjas, pero no pisar turnos ni bloqueos."""
    if inicio <= ahora:
        raise ValidationError("El turno tiene que ser en el futuro.")
    liberar_reservas_vencidas(ahora)
    if _se_superpone(inicio, fin, _ocupados(psicologo, inicio, fin, excluir)):
        raise ValidationError("Ya tenés un turno en ese horario.")
    if _bloqueados(psicologo, inicio, fin):
        raise ValidationError("Tenés ese horario bloqueado. Sacá el bloqueo desde Horarios o elegí otro.")


def _validar_grupo(psicologo, grupo):
    if grupo.psicologo_id != psicologo.pk or not grupo.activo:
        raise ValidationError("Esta pareja o familia ya no está activa.")
    for persona in grupo.personas:
        if vinculo_activo(psicologo, persona) is None:
            raise ValidationError(f"{persona.nombres} ya no es tu paciente. Revisá quiénes la integran.")


def _guardar_conjunto(turno):
    """Guarda el turno y, si es de pareja o familia, la parte de cada persona."""
    with transaction.atomic():
        turno.save()
        if turno.grupo_id:
            for persona in turno.grupo.personas:
                ParticipanteTurno.objects.create(turno=turno, paciente=persona)
            repartir(turno)


def reservar_turno(
    *, psicologo, inicio, reservado_por, paciente=None, grupo=None, modalidad=None, ahora=None, serie=None,
    notificar=True, sede=None,
):
    """Crea el turno de un paciente o de un grupo. Lanza ValidationError si no se puede."""
    ahora = ahora or timezone.now()
    config = ConfiguracionAgenda.para(psicologo)
    dia = timezone.localtime(inicio).date()
    if grupo is not None:
        if reservado_por != Turno.POR_PSICOLOGO:
            raise ValidationError("Las sesiones conjuntas las agenda el psicólogo.")
        _validar_grupo(psicologo, grupo)
        minutos, precio = grupo.duracion_minutos, precio_para_grupo(grupo, dia)
    else:
        vinculo = vinculo_activo(psicologo, paciente)
        if vinculo is None:
            raise ValidationError("Solo podés reservar turnos con un psicólogo con el que tengas un vínculo activo.")
        minutos, precio = config.duracion_minutos, precio_para(psicologo, vinculo, dia)
    fin = inicio + timedelta(minutes=minutos)

    if reservado_por == Turno.POR_PACIENTE:
        modalidad_slot = es_horario_disponible(psicologo, inicio, ahora=ahora)
        if modalidad_slot is None:
            raise ValidationError("Ese horario ya no está disponible. Elegí otro.")
        modalidad, sede = modalidad_slot, None
    else:
        _validar_horario_del_psicologo(psicologo, inicio, fin, ahora)
        modalidad = modalidad or Turno._meta.get_field("modalidad").default

    monto_online = config.monto_a_cobrar(precio) if reservado_por == Turno.POR_PACIENTE else None

    turno = Turno(
        psicologo=psicologo,
        paciente=paciente,
        grupo=grupo,
        inicio=inicio,
        fin=fin,
        modalidad=modalidad,
        sede=sede_para(psicologo, inicio, modalidad, sede),
        monto_sesion=precio,
        reservado_por=reservado_por,
        serie=serie,
    )
    if monto_online:
        turno.estado = Turno.ESTADO_PENDIENTE_PAGO
        turno.pago_estado = Turno.PAGO_PENDIENTE
        turno.monto_online = monto_online
        turno.vence_pago_en = ahora + timedelta(minutes=Turno.MINUTOS_PARA_PAGAR)
    else:
        turno.estado = Turno.ESTADO_CONFIRMADO

    try:
        _guardar_conjunto(turno)
    except IntegrityError as exc:
        raise ValidationError("Ese horario ya no está disponible. Elegí otro.") from exc

    google_meet.sincronizar(turno)
    if notificar and turno.estado == Turno.ESTADO_CONFIRMADO:
        enviar_turno_confirmado(turno)
    return turno


def reservar_serie(*, psicologo, inicio, modalidad, cada_semanas, cantidad, paciente=None, grupo=None, sede=None):
    """Turnos fijos. Las fechas ocupadas o bloqueadas se saltean y se informan.

    Devuelve (turnos creados, [(fecha, motivo), ...] salteadas).
    """
    serie = uuid.uuid4()
    tz = timezone.get_current_timezone()
    local = timezone.localtime(inicio).replace(tzinfo=None)
    turnos, salteadas = [], []
    for i in range(cantidad):
        fecha = timezone.make_aware(local + timedelta(weeks=i * cada_semanas), tz)
        try:
            turnos.append(
                reservar_turno(
                    psicologo=psicologo,
                    paciente=paciente,
                    grupo=grupo,
                    inicio=fecha,
                    reservado_por=Turno.POR_PSICOLOGO,
                    modalidad=modalidad,
                    sede=sede,
                    serie=serie,
                    notificar=False,
                )
            )
        except ValidationError as exc:
            salteadas.append((fecha, " ".join(exc.messages)))
    if not turnos:
        raise ValidationError(f"No se pudo agendar ninguna fecha. {salteadas[0][1]}")
    enviar_serie_confirmada(turnos)
    return turnos, salteadas


@transaction.atomic
def registrar_sesiones_pasadas(
    *, psicologo, inicio, estado, modalidad, paciente=None, grupo=None, sede=None, monto=None, medio="", cada_semanas=0,
    hasta=None, ahora=None,
):
    """Sesiones que ya se hicieron. No manda mails, avisos ni crea eventos de Google.

    Con `cada_semanas` carga una por fecha hasta `hasta` (incluido) o hasta hoy.
    Devuelve (turnos creados, fechas salteadas porque ya habia un turno).
    """
    ahora = ahora or timezone.now()
    if grupo is not None:
        _validar_grupo(psicologo, grupo)
        minutos, precio = grupo.duracion_minutos, precio_para_grupo(grupo)
    else:
        vinculo = vinculo_activo(psicologo, paciente)
        if vinculo is None:
            raise ValidationError("Solo podés cargar sesiones de tus pacientes activos.")
        minutos, precio = ConfiguracionAgenda.para(psicologo).duracion_minutos, precio_para(psicologo, vinculo)
    if estado not in (Turno.ESTADO_REALIZADO, Turno.ESTADO_AUSENTE):
        raise ValidationError("Indicá si la sesión se hizo o si el paciente faltó.")
    duracion = timedelta(minutes=minutos)
    if inicio + duracion > ahora:
        raise ValidationError("Esta sesión todavía no terminó. Agendala desde Nuevo turno.")
    if monto is None:
        monto = precio
    tz = timezone.get_current_timezone()
    local = timezone.localtime(inicio).replace(tzinfo=None)
    fechas = [inicio]
    while cada_semanas:
        siguiente = timezone.make_aware(local + timedelta(weeks=cada_semanas * len(fechas)), tz)
        if siguiente + duracion > ahora or (hasta and timezone.localtime(siguiente).date() > hasta):
            break
        if len(fechas) == MAX_SESIONES_PASADAS:
            raise ValidationError(f"Podés cargar hasta {MAX_SESIONES_PASADAS} sesiones por vez.")
        fechas.append(siguiente)
    turnos, salteadas = [], []
    for fecha in fechas:
        ocupado = Turno.objects.filter(psicologo=psicologo, inicio__lt=fecha + duracion, fin__gt=fecha)
        if ocupado.exclude(estado=Turno.ESTADO_CANCELADO).exists():
            salteadas.append(fecha)
            continue
        turno = Turno(
            psicologo=psicologo, paciente=paciente, grupo=grupo, inicio=fecha, fin=fecha + duracion, modalidad=modalidad,
            sede=sede_para(psicologo, fecha, modalidad, sede), monto_sesion=monto, estado=estado,
            reservado_por=Turno.POR_PSICOLOGO,
        )
        _guardar_conjunto(turno)
        if grupo is not None:
            turno.participantes.update(asistio=estado == Turno.ESTADO_REALIZADO)
        if estado == Turno.ESTADO_AUSENTE:
            _anotar_ausencia(turno)
        if medio and monto:
            for cuenta in turno.partes:
                if cuenta.a_cobrar:
                    registrar_pago_externo(cuenta, medio=medio, fecha=timezone.localtime(fecha).date())
        turnos.append(turno)
    if not turnos:
        raise ValidationError("Ya tenés un turno cargado en ese horario.")
    return turnos, salteadas


def reprogramar_turno(turno, *, inicio, por, modalidad=None, ahora=None, sede=None):
    """Mueve el turno sin perder el pago. El paciente tiene el mismo plazo que para cancelar."""
    ahora = ahora or timezone.now()
    if turno.estado != Turno.ESTADO_CONFIRMADO:
        raise ValidationError("Solo se puede cambiar un turno confirmado.")
    if turno.inicio <= ahora:
        raise ValidationError("Este turno ya pasó.")
    config = ConfiguracionAgenda.para(turno.psicologo)
    # Una sesion conjunta conserva lo que dura.
    fin = inicio + (turno.fin - turno.inicio if turno.grupo_id else timedelta(minutes=config.duracion_minutos))
    if por == Turno.POR_PACIENTE:
        if not turno.puede_cancelar_paciente(ahora):
            raise ValidationError(
                f"Solo podés cambiarlo hasta {config.cancelacion_horas} horas antes. Escribile a tu psicólogo por el chat."
            )
        modalidad = es_horario_disponible(turno.psicologo, inicio, ahora=ahora, excluir=turno)
        if modalidad is None:
            raise ValidationError("Ese horario ya no está disponible. Elegí otro.")
    else:
        _validar_horario_del_psicologo(turno.psicologo, inicio, fin, ahora, excluir=turno)

    anterior = turno.inicio
    turno.inicio, turno.fin = inicio, fin
    turno.modalidad = modalidad or turno.modalidad
    if por == Turno.POR_PACIENTE:
        sede = None
    elif sede is None and turno.modalidad == MODALIDAD_PRESENCIAL:
        sede = turno.sede
    turno.sede = sede_para(turno.psicologo, inicio, turno.modalidad, sede)
    turno.recordatorio_enviado_en = None
    try:
        with transaction.atomic():
            turno.save(update_fields=["inicio", "fin", "modalidad", "sede", "recordatorio_enviado_en", "actualizado_en"])
            turno.participantes.update(aviso_no_va_en=None, recordatorio_enviado_en=None)
    except IntegrityError as exc:
        raise ValidationError("Ese horario ya no está disponible. Elegí otro.") from exc
    google_meet.sincronizar(turno)
    enviar_turno_reprogramado(turno, anterior=anterior, por=por)
    return turno


def cancelar_serie_desde(turno, *, motivo=""):
    """Cancela este turno y los siguientes de la misma serie, con un solo mail."""
    if turno.serie is None:
        return [cancelar_turno(turno, por=Turno.POR_PSICOLOGO, motivo=motivo)]
    turnos = list(
        Turno.objects.select_related("psicologo", "paciente", "grupo").filter(
            serie=turno.serie,
            psicologo=turno.psicologo,
            estado__in=Turno.ESTADOS_ACTIVOS,
            inicio__gte=max(turno.inicio, timezone.now()),
        )
    )
    if not turnos:
        raise ValidationError("No quedan turnos de esta serie para cancelar.")
    Turno.objects.filter(pk__in=[t.pk for t in turnos]).update(
        estado=Turno.ESTADO_CANCELADO,
        cancelado_por=Turno.POR_PSICOLOGO,
        motivo_cancelacion=(motivo or "")[:200],
        actualizado_en=timezone.now(),
    )
    for cancelado in turnos:
        cancelado.estado = Turno.ESTADO_CANCELADO
        google_meet.sincronizar(cancelado)
    enviar_serie_cancelada(turnos)
    return turnos


def _anotar_ausencia(turno):
    if turno.grupo_id:
        return ausencias.cobrar_a(turno, ausencias.no_avisaron_a_tiempo(turno))
    turno.cargo_ausencia = ausencias.cargo_por_faltar(turno)
    turno.save(update_fields=["cargo_ausencia", "actualizado_en"])


def cancelar_por_aviso_tarde(turno, quienes=()):
    """El paciente le aviso tarde al psicologo: se cancela a su nombre y se cobra la ausencia.
    En las sesiones conjuntas, `quienes` son los pk de los pacientes que avisaron tarde."""
    if not turno.es_futuro or ausencias.cargo_por_cancelar(turno) is None:
        raise ValidationError("A este turno no le corresponde el cobro por ausencia.")
    tarde = [p for p in turno.partes if p.paciente_id in quienes] if turno.grupo_id else ()
    if turno.grupo_id and not tarde:
        raise ValidationError("Marcá quién avisó tarde.")
    return _cancelar(turno, por=Turno.POR_PACIENTE, motivo="Avisó tarde.", tarde=tarde)


def cancelar_turno(turno, *, por, motivo=""):
    if not turno.es_activo:
        raise ValidationError("Este turno ya no se puede cancelar.")
    if por == Turno.POR_PACIENTE and turno.grupo_id:
        raise ValidationError("Una sesión conjunta la cancela el psicólogo.")
    if por == Turno.POR_PACIENTE and not turno.puede_cancelar_paciente():
        config = ConfiguracionAgenda.para(turno.psicologo)
        raise ValidationError(
            f"Solo podés cancelar hasta {config.cancelacion_horas} horas antes. Escribile a tu psicólogo por el chat."
        )
    return _cancelar(turno, por=por, motivo=motivo)


def _cancelar(turno, *, por, motivo, tarde=()):
    estaba_confirmado = turno.estado == Turno.ESTADO_CONFIRMADO
    if turno.grupo_id:
        ausencias.cobrar_a(turno, tarde)
    else:
        turno.cargo_ausencia = ausencias.cargo_por_cancelar(turno) if por == Turno.POR_PACIENTE else None
    turno.estado = Turno.ESTADO_CANCELADO
    turno.cancelado_por = por
    turno.motivo_cancelacion = (motivo or "")[:200]
    turno.save(update_fields=["estado", "cancelado_por", "motivo_cancelacion", "cargo_ausencia", "actualizado_en"])
    google_meet.sincronizar(turno)
    if estaba_confirmado:
        enviar_turno_cancelado(turno)
    return turno


def _parte_bloqueada(parte):
    """La participacion y su turno, si todavia se puede avisar."""
    turno = Turno.objects.select_for_update().select_related("psicologo", "grupo").get(pk=parte.turno_id)
    if turno.estado != Turno.ESTADO_CONFIRMADO or not turno.es_futuro:
        raise ValidationError("Este turno ya no se puede cambiar.")
    return next(p for p in turno.partes if p.pk == parte.pk)


def avisar_no_va(parte):
    """Un participante no puede ir. Se entera solo el psicologo, que decide si la sesion se hace
    igual. Si avisaron todos, se cancela. Devuelve el turno."""
    with transaction.atomic():
        parte = _parte_bloqueada(parte)
        turno = parte.turno
        if parte.aviso_no_va_en is not None:
            return turno
        parte.aviso_no_va_en = timezone.now()
        parte.save(update_fields=["aviso_no_va_en", "actualizado_en"])
        avisaron_todos = all(p.aviso_no_va_en for p in turno.partes)
    if avisaron_todos:
        return _cancelar(turno, por=Turno.POR_PACIENTE, motivo="", tarde=ausencias.avisaron_tarde(turno))
    enviar_cambio_no_va(parte)
    return turno


def deshacer_no_va(parte):
    with transaction.atomic():
        parte = _parte_bloqueada(parte)
        if parte.aviso_no_va_en is None:
            return parte.turno
        parte.aviso_no_va_en = None
        parte.save(update_fields=["aviso_no_va_en", "actualizado_en"])
    enviar_cambio_no_va(parte)
    return parte.turno


def cancelar_futuros(turnos, *, motivo=""):
    """Cancela los que faltan de esos turnos, con un solo mail por cada turno fijo.
    Devuelve (cancelados, pagados)."""
    turnos = list(
        turnos.select_related("psicologo", "paciente", "grupo")
        .filter(estado__in=Turno.ESTADOS_ACTIVOS, inicio__gt=timezone.now())
        .order_by("inicio")
    )
    series = set()
    for turno in turnos:
        if turno.serie is None:
            cancelar_turno(turno, por=Turno.POR_PSICOLOGO, motivo=motivo)
        elif turno.serie not in series:
            series.add(turno.serie)
            cancelar_serie_desde(turno, motivo=motivo)
    return len(turnos), sum(1 for turno in turnos if turno.tiene_pagos)


def cancelar_turnos_del_vinculo(psicologo, paciente):
    """Al terminar el vinculo no quedan turnos futuros, tampoco los que compartia con su pareja
    o familia. Devuelve (cancelados, pagados)."""
    from .grupos import sacar_de_todos

    propios = cancelar_futuros(
        Turno.objects.filter(psicologo=psicologo, paciente=paciente), motivo="Se canceló el vínculo."
    )
    conjuntos = sacar_de_todos(psicologo, paciente)
    return propios[0] + conjuntos[0], propios[1] + conjuntos[1]


def marcar_asistencia(turno, *, estado=None, vinieron=None):
    """`vinieron`: en las sesiones conjuntas, los pk de los pacientes que fueron. Si fue al menos
    uno, la sesion se hizo."""
    if turno.grupo_id and vinieron is not None:
        estado = Turno.ESTADO_REALIZADO if vinieron else Turno.ESTADO_AUSENTE
    if estado not in (Turno.ESTADO_REALIZADO, Turno.ESTADO_AUSENTE):
        raise ValidationError("Estado inválido.")
    if turno.estado not in (Turno.ESTADO_CONFIRMADO, Turno.ESTADO_REALIZADO, Turno.ESTADO_AUSENTE):
        raise ValidationError("Solo se puede marcar la asistencia de un turno confirmado.")
    if turno.inicio > timezone.now():
        raise ValidationError("Todavía no llegó la hora de este turno.")
    if turno.grupo_id:
        return _asistencia_conjunta(turno, estado, vinieron)
    if turno.estado == estado:
        return turno
    cargo = ausencias.cargo_por_faltar(turno) if estado == Turno.ESTADO_AUSENTE else None
    if cargo != turno.cargo_ausencia and turno.facturado:
        raise ValidationError("Esta sesión ya tiene factura y cambia lo que se cobra. Primero anulala en Facturas.")
    turno.estado, turno.cargo_ausencia = estado, cargo
    turno.save(update_fields=["estado", "cargo_ausencia", "actualizado_en"])
    if estado == Turno.ESTADO_REALIZADO:
        _avisar_pocas_sesiones(turno)
    return turno


@transaction.atomic
def _asistencia_conjunta(turno, estado, vinieron):
    if turno.estado != estado and Turno.ESTADO_AUSENTE in (estado, turno.estado) and turno.facturado:
        raise ValidationError("Esta sesión ya tiene factura y cambia lo que se cobra. Primero anulala en Facturas.")
    se_hizo, partes = estado == Turno.ESTADO_REALIZADO, turno.partes
    if vinieron is None:
        vinieron = [p.paciente_id for p in partes] if se_hizo else []
    for parte in partes:
        parte.asistio = parte.paciente_id in vinieron
        parte.save(update_fields=["asistio", "actualizado_en"])
    ausencias.cobrar_a(turno, [] if se_hizo else ausencias.no_avisaron_a_tiempo(turno))
    turno.estado = estado
    turno.save(update_fields=["estado", "actualizado_en"])
    return turno


# --- Bloqueos -----------------------------------------------------------------

def _pascua(anio):
    """Domingo de Pascua (algoritmo de Butcher)."""
    a, b, c = anio % 19, anio // 100, anio % 100
    d, e = divmod(b, 4)
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    mes, dia = divmod(h + m - 7 * n + 114, 31)
    return date(anio, mes, dia + 1)


def feriados_inamovibles(anio):
    """Feriados nacionales que no se trasladan. Los trasladables y los puentes los
    fija el Gobierno cada año: se cargan a mano."""
    pascua = _pascua(anio)
    return [
        (date(anio, 1, 1), "Año Nuevo"),
        (pascua - timedelta(days=48), "Carnaval"),
        (pascua - timedelta(days=47), "Carnaval"),
        (date(anio, 3, 24), "Día de la Memoria"),
        (date(anio, 4, 2), "Día del Veterano"),
        (pascua - timedelta(days=2), "Viernes Santo"),
        (date(anio, 5, 1), "Día del Trabajador"),
        (date(anio, 5, 25), "Revolución de Mayo"),
        (date(anio, 6, 20), "Día de la Bandera"),
        (date(anio, 7, 9), "Día de la Independencia"),
        (date(anio, 12, 8), "Inmaculada Concepción"),
        (date(anio, 12, 25), "Navidad"),
    ]


def bloquear_feriados(psicologo, hoy=None):
    """Bloquea los feriados inamovibles de los proximos 12 meses. No repite los ya cargados."""
    hoy = hoy or timezone.localdate()
    limite = hoy + timedelta(days=365)
    tz = timezone.get_current_timezone()
    creados = 0
    for fecha, nombre in feriados_inamovibles(hoy.year) + feriados_inamovibles(hoy.year + 1):
        if not hoy <= fecha < limite:
            continue
        desde = timezone.make_aware(datetime.combine(fecha, datetime.min.time()), tz)
        hasta = desde + timedelta(days=1)
        if BloqueoAgenda.objects.filter(psicologo=psicologo, desde__lte=desde, hasta__gte=hasta).exists():
            continue
        BloqueoAgenda.objects.create(psicologo=psicologo, desde=desde, hasta=hasta, motivo=nombre)
        creados += 1
    return creados


def turnos_en_bloqueo(bloqueo):
    return Turno.objects.filter(
        psicologo=bloqueo.psicologo,
        estado__in=Turno.ESTADOS_ACTIVOS,
        inicio__lt=bloqueo.hasta,
        fin__gt=bloqueo.desde,
    )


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
        registrar_pago_online(turno, payment_id=payment_id, monto=Decimal(str(monto or turno.monto_online)))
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
        google_meet.sincronizar(turno)
        enviar_turno_confirmado(turno)
    return turno


# --- Recordatorios ----------------------------------------------------------

def enviar_recordatorios(ahora=None):
    """Envia el recordatorio de los turnos confirmados que entran en la ventana de cada psicologo."""
    ahora = ahora or timezone.now()
    enviados = 0
    candidatos = Turno.objects.select_related("psicologo", "paciente", "grupo").filter(
        estado=Turno.ESTADO_CONFIRMADO,
        recordatorio_enviado_en__isnull=True,
        inicio__gt=ahora,
        inicio__lte=ahora + timedelta(hours=72),
    )
    for turno in candidatos:
        config = ConfiguracionAgenda.para(turno.psicologo)
        if turno.inicio - ahora > timedelta(hours=config.recordatorio_horas):
            continue
        if not turno.link_sala:
            google_meet.sincronizar(turno)
        # El que ya aviso que no va no necesita que se lo recuerden.
        pendientes = turno.partes if turno.grupo_id is None else [
            p for p in turno.partes if not (p.recordatorio_enviado_en or p.aviso_no_va_en)
        ]
        for cuenta in pendientes:
            if enviar_recordatorio(turno, cuenta.paciente):
                cuenta.recordatorio_enviado_en = ahora
                cuenta.save(update_fields=["recordatorio_enviado_en"])
                enviados += 1
    return enviados
