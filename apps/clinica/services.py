"""Reglas de la historia clinica, sin vistas."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.agenda.models import Turno
from apps.agenda.services import absolute, vinculo_activo
from apps.core.notifications import send_branded_email

from . import consentimiento
from .models import (
    AccesoHistoria,
    AutorizacionCopia,
    Consentimiento,
    Evaluacion,
    HistoriaClinica,
    HistoriaVersion,
    NotaSesion,
    NotaVersion,
    SolicitudCopia,
)

DIAS_NOTAS_PENDIENTES = 60


# --- Historia y notas ---------------------------------------------------------

def historia_para(psicologo, paciente=None, grupo=None):
    """La historia del psicologo con ese paciente o, aparte, la conjunta de una pareja o familia.
    Se abre sola si se siguen atendiendo; si no, solo se encuentra la que ya existia."""
    if grupo is not None:
        historia = HistoriaClinica.objects.filter(psicologo=psicologo, grupo=grupo).first()
        if historia is None and grupo.activo and grupo.psicologo_id == psicologo.pk:
            historia, _ = HistoriaClinica.objects.get_or_create(psicologo=psicologo, grupo=grupo)
        return historia
    historia = HistoriaClinica.objects.filter(psicologo=psicologo, paciente=paciente).first()
    if historia is None and vinculo_activo(psicologo, paciente) is not None:
        historia, _ = HistoriaClinica.objects.get_or_create(psicologo=psicologo, paciente=paciente)
    return historia


@transaction.atomic
def unir_historias(origen, destino):
    """Pasa las historias de una ficha sin cuenta a la cuenta del paciente. Si con ese
    psicologo ya habia una, se juntan: no se pierde ninguna nota ni version."""
    for vieja in HistoriaClinica.objects.filter(paciente=origen):
        historia = HistoriaClinica.objects.filter(psicologo=vieja.psicologo, paciente=destino).first()
        if historia is None:
            HistoriaClinica.objects.filter(pk=vieja.pk).update(paciente=destino)
            continue
        vieja.notas.update(historia=historia)
        vieja.accesos.update(historia=historia)
        base = historia.versiones.count()
        for version in vieja.versiones.order_by("numero"):
            base += 1
            HistoriaVersion.objects.filter(pk=version.pk).update(historia=historia, numero=base)
        for campo in historia.CAMPOS:
            textos = [t for t in (getattr(historia, campo), getattr(vieja, campo)) if t]
            setattr(historia, campo, "\n\n".join(dict.fromkeys(textos)))
        historia.abierta_en = min(historia.abierta_en, vieja.abierta_en)
        historia.alta_en = vieja.alta_en
        historia.save()
        if vieja.secciones:
            HistoriaVersion.objects.create(
                historia=historia, numero=base + 1, **{campo: getattr(historia, campo) for campo in historia.CAMPOS}
            )
        vieja.delete()


def registrar_acceso(historia, usuario, accion):
    """Guarda quien entro. Recargar la misma pantalla no llena el registro."""
    if accion == AccesoHistoria.VER:
        reciente = AccesoHistoria.objects.filter(
            historia=historia, autor=usuario, accion=accion, creado_en__gte=timezone.now() - timedelta(minutes=10)
        ).exists()
        if reciente:
            return
    AccesoHistoria.objects.create(historia=historia, autor=usuario, accion=accion)


def con_autor(historia, registros):
    """Agrega a cada registro el nombre de quien lo hizo (el usuario solo guarda el DNI)."""
    nombres = {str(p.dni): p.nombres for p in (historia.psicologo, *historia.personas)}
    registros = list(registros)
    for registro in registros:
        usuario = registro.autor
        registro.autor_nombre = nombres.get(usuario.username, usuario.username) if usuario else "Usuario eliminado"
    return registros


@transaction.atomic
def guardar_ficha(historia, valores, usuario):
    """Actualiza la ficha y agrega una version. Devuelve False si no cambio nada."""
    historia = HistoriaClinica.objects.select_for_update().get(pk=historia.pk)
    if all(getattr(historia, campo) == valores[campo] for campo in historia.CAMPOS):
        return False
    for campo in historia.CAMPOS:
        setattr(historia, campo, valores[campo])
    historia.save(update_fields=list(historia.CAMPOS))
    HistoriaVersion.objects.create(
        historia=historia,
        numero=historia.versiones.count() + 1,
        autor=usuario,
        **{campo: valores[campo] for campo in historia.CAMPOS},
    )
    registrar_acceso(historia, usuario, AccesoHistoria.EDITAR)
    return True


@transaction.atomic
def crear_nota(historia, *, fecha, modalidad, texto, usuario, turno=None):
    if turno is not None and (turno.psicologo_id, turno.paciente_id, turno.grupo_id) != (
        historia.psicologo_id, historia.paciente_id, historia.grupo_id
    ):
        raise ValidationError("Ese turno no es de esta historia.")
    if fecha > timezone.now() + timedelta(hours=1):
        raise ValidationError("La fecha de la sesión no puede ser futura.")
    try:
        with transaction.atomic():
            nota = NotaSesion.objects.create(historia=historia, fecha=fecha, modalidad=modalidad, turno=turno)
    except IntegrityError as exc:
        raise ValidationError("Ese turno ya tiene su nota.") from exc
    NotaVersion.objects.create(nota=nota, numero=1, texto=texto, autor=usuario)
    registrar_acceso(historia, usuario, AccesoHistoria.EDITAR)
    return nota


@transaction.atomic
def corregir_nota(nota, *, texto, motivo, usuario):
    nota = NotaSesion.objects.select_for_update().get(pk=nota.pk)
    actual = nota.actual
    if actual is not None and actual.texto == texto:
        raise ValidationError("No cambiaste nada en la nota.")
    if not motivo.strip():
        raise ValidationError("Contá brevemente por qué corregís la nota.")
    version = NotaVersion.objects.create(
        nota=nota, numero=(actual.numero if actual else 0) + 1, texto=texto, motivo_cambio=motivo.strip(), autor=usuario
    )
    registrar_acceso(nota.historia, usuario, AccesoHistoria.EDITAR)
    return version


def sesiones_sin_nota(psicologo, historia=None):
    """Sesiones realizadas en los ultimos dias que todavia no tienen nota."""
    turnos = Turno.objects.con_personas().filter(
        psicologo=psicologo,
        estado=Turno.ESTADO_REALIZADO,
        nota_clinica__isnull=True,
        inicio__gte=timezone.now() - timedelta(days=DIAS_NOTAS_PENDIENTES),
    )
    if historia is not None:
        turnos = turnos.filter(paciente=historia.paciente_id, grupo=historia.grupo_id)
    return turnos.order_by("-inicio")


# --- Copia de la historia para el paciente -----------------------------------------

def pedir_copia(historia, paciente):
    """Si es la conjunta, antes de entregarla tienen que autorizar todos los que participaron."""
    try:
        with transaction.atomic():
            solicitud = SolicitudCopia.objects.create(historia=historia, pedida_por=paciente)
    except IntegrityError as exc:
        raise ValidationError("Ya pediste la copia. Te avisamos por mail cuando esté lista.") from exc
    for persona in solicitud.faltan_autorizar:
        if persona.sin_cuenta:
            continue  # el psicologo le pide que autorice por escrito
        send_branded_email(
            to_email=persona.email,
            subject="Necesitamos tu autorización",
            heading="Te piden una autorización",
            intro=f"Hola {persona.nombres}, hay un pedido que necesita tu autorización.",
            body_lines=["Entrá a Mi salud para ver de qué se trata y decidir."],
            footer_note="Si no estás de acuerdo, no hace falta que hagas nada.",
            cta_label="Ir a Mi salud",
            cta_url=absolute(reverse("clinica:mi_salud")),
        )
    send_branded_email(
        to_email=historia.psicologo.email,
        subject="Un paciente pidió la copia de su historia clínica",
        heading="Pedido de copia de historia clínica",
        intro=f"Hola {historia.psicologo.nombres}, un paciente pidió la copia de su historia clínica.",
        body_lines=[
            f"Tenés que entregarla antes del {timezone.localtime(solicitud.vence_en):%d/%m a las %H:%M} h (48 horas, Ley 26.529).",
            "Es la historia de sesiones conjuntas: antes tienen que autorizar los demás que participaron."
            if historia.grupo_id
            else "Entrá a Historias clínicas, revisala y tocá Entregar copia.",
        ],
        footer_note="Por privacidad no ponemos el nombre del paciente en este mail.",
        cta_label="Ver el pedido",
        cta_url=absolute(reverse("clinica:inicio")),
    )
    return solicitud


def autorizar_copia(solicitud, paciente, por=AutorizacionCopia.PACIENTE):
    if solicitud.entregada_en or paciente not in solicitud.faltan_autorizar:
        raise ValidationError("Ese pedido ya no necesita esta autorización.")
    AutorizacionCopia.objects.get_or_create(solicitud=solicitud, paciente=paciente, defaults={"por": por})
    if por == AutorizacionCopia.PACIENTE and not SolicitudCopia.objects.get(pk=solicitud.pk).faltan_autorizar:
        send_branded_email(
            to_email=solicitud.historia.psicologo.email,
            subject="Ya podés entregar una copia",
            heading="Autorizaron todos",
            intro=f"Hola {solicitud.historia.psicologo.nombres}, ya están las autorizaciones que faltaban.",
            body_lines=["Entrá a Historias clínicas, revisala y tocá Entregar copia."],
            footer_note="Por privacidad no ponemos nombres en este mail.",
            cta_label="Ver el pedido",
            cta_url=absolute(reverse("clinica:inicio")),
        )


def entregar_copia(solicitud, usuario):
    faltan = solicitud.faltan_autorizar
    if faltan:
        raise ValidationError(f"Falta que autorice: {', '.join(p.nombres for p in faltan)}.")
    if solicitud.entregada_en is None:
        solicitud.entregada_en = timezone.now()
        solicitud.save(update_fields=["entregada_en"])
        registrar_acceso(solicitud.historia, usuario, AccesoHistoria.ENTREGAR)
        send_branded_email(
            to_email=solicitud.pedida_por.email,
            subject="Ya podés descargar tu copia",
            heading="Tu copia está lista",
            intro=f"Hola {solicitud.pedida_por.nombres}, la copia que pediste ya se puede descargar.",
            body_lines=["La encontrás en Mi salud, dentro de MenteClara."],
            footer_note="Es un documento confidencial: guardalo en un lugar seguro.",
            cta_label="Ir a Mi salud",
            cta_url=absolute(reverse("clinica:mi_salud")),
        )
    return solicitud


# --- Consentimiento -----------------------------------------------------------------

def aceptar_consentimiento(psicologo, paciente, *, nombre, dni, relacion="", grupo=None):
    if vinculo_activo(psicologo, paciente) is None:
        raise ValidationError("No tenés un vínculo activo con este psicólogo.")
    try:
        with transaction.atomic():
            return Consentimiento.objects.create(
                psicologo=psicologo,
                paciente=paciente,
                grupo=grupo,
                version=consentimiento.VERSION_CONJUNTO if grupo else consentimiento.VERSION,
                texto=consentimiento.texto_para(psicologo, grupo),
                firmante_nombre=nombre,
                firmante_dni=dni,
                responsable_relacion=relacion,
            )
    except IntegrityError as exc:
        raise ValidationError("Ya habías aceptado este consentimiento.") from exc


def revocar_consentimiento(registro):
    registro.revocado_en = timezone.now()
    registro.save(update_fields=["revocado_en"])
    send_branded_email(
        to_email=registro.psicologo.email,
        subject="Un paciente revocó su consentimiento",
        heading="Consentimiento revocado",
        intro=f"Hola {registro.psicologo.nombres}, un paciente revocó el consentimiento informado"
        f"{' de las sesiones conjuntas' if registro.grupo_id else ''}.",
        body_lines=["Ponete en contacto para conversar cómo seguir. No cancelamos ningún turno."],
        footer_note="Lo ves en la historia clínica del paciente.",
        cta_label="Ver historias clínicas",
        cta_url=absolute(reverse("clinica:inicio")),
    )


# --- Evaluaciones ---------------------------------------------------------------------

def pedir_evaluacion(psicologo, paciente, tipo):
    if vinculo_activo(psicologo, paciente) is None:
        raise ValidationError("El vínculo con este paciente ya no está activo.")
    if paciente.sin_cuenta:
        raise ValidationError("Para responder cuestionarios el paciente necesita su cuenta: mandale la invitación.")
    if Evaluacion.objects.filter(
        psicologo=psicologo, paciente=paciente, tipo=tipo, completada_en__isnull=True
    ).exists():
        raise ValidationError("Ese cuestionario ya está pedido y el paciente todavía no lo respondió.")
    evaluacion = Evaluacion.objects.create(psicologo=psicologo, paciente=paciente, tipo=tipo)
    send_branded_email(
        to_email=paciente.email,
        subject="Tenés un cuestionario para completar",
        heading="Un cuestionario corto para vos",
        intro=f"Hola {paciente.nombres}, tu psicólogo te dejó un cuestionario para completar antes de la próxima sesión.",
        body_lines=["Te lleva menos de 5 minutos."],
        footer_note="Las respuestas las ve solo tu psicólogo.",
        cta_label="Completar",
        cta_url=absolute(reverse("clinica:mi_salud")),
    )
    return evaluacion


def responder_evaluacion(evaluacion, respuestas):
    if len(respuestas) != len(evaluacion.cuestionario.preguntas) or any(r not in (0, 1, 2, 3) for r in respuestas):
        raise ValidationError("Respondé todas las preguntas.")
    evaluacion.respuestas = respuestas
    actualizadas = Evaluacion.objects.filter(pk=evaluacion.pk, completada_en__isnull=True).update(
        respuestas_json=evaluacion.respuestas_json, completada_en=timezone.now()
    )
    if not actualizadas:
        raise ValidationError("Este cuestionario ya estaba respondido.")
    evaluacion.refresh_from_db()
    cierre = (
        "Hay una respuesta que conviene que revises hoy mismo."
        if evaluacion.alerta
        else "Podés ver el resultado en la historia clínica."
    )
    send_branded_email(
        to_email=evaluacion.psicologo.email,
        subject="Un paciente respondió un cuestionario" + (": revisalo hoy" if evaluacion.alerta else ""),
        heading="Cuestionario respondido",
        intro=f"Hola {evaluacion.psicologo.nombres}, un paciente respondió el cuestionario que le pediste.",
        body_lines=[cierre],
        footer_note="Por privacidad no ponemos datos del paciente ni resultados en este mail.",
        cta_label="Ver el resultado",
        cta_url=absolute(reverse("clinica:evaluacion_detalle", args=[evaluacion.pk])),
    )
    return evaluacion


# --- Avisos para los paneles --------------------------------------------------------------

def pendientes_del_psicologo(psicologo):
    sin_ver = list(
        Evaluacion.objects.select_related("paciente")
        .filter(psicologo=psicologo, completada_en__isnull=False, vista_en__isnull=True)
        .order_by("-completada_en")
    )
    return {
        "copias": list(
            SolicitudCopia.objects.select_related("historia__paciente", "historia__grupo", "pedida_por")
            .filter(historia__psicologo=psicologo, entregada_en__isnull=True)
            .order_by("pedida_en")
        ),
        "evaluaciones": sorted(sin_ver, key=lambda e: not e.alerta),
        "sin_nota": list(sesiones_sin_nota(psicologo)[:50]),
    }
