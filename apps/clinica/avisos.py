"""Numero del menu lateral: lo que espera una respuesta. Son conteos, no descifran nada."""

from apps.usuario.models import PsicologoPaciente

from .models import Consentimiento, Evaluacion, SolicitudCopia


def total_pendientes_psicologo(psicologo):
    return (
        SolicitudCopia.objects.filter(historia__psicologo=psicologo, entregada_en__isnull=True).count()
        + Evaluacion.objects.filter(psicologo=psicologo, completada_en__isnull=False, vista_en__isnull=True).count()
    )


def total_pendientes_paciente(paciente):
    vinculados = PsicologoPaciente.objects.filter(
        id_paciente=paciente, id_estado__dsc_estado__iexact="ACTIVO", id_estado__flg_activo=True
    ).values("id_psicologo_id")
    firmados = Consentimiento.objects.filter(
        paciente=paciente, psicologo__in=vinculados, revocado_en__isnull=True
    ).count()
    return (
        max(vinculados.distinct().count() - firmados, 0)
        + Evaluacion.objects.filter(paciente=paciente, completada_en__isnull=True).count()
    )
