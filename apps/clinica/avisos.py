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
        paciente=paciente, psicologo__in=vinculados, revocado_en__isnull=True, grupo__isnull=True
    ).count()
    # Los de pareja o familia se firman aparte, y a veces otro necesita su autorizacion.
    conjuntas = paciente.grupos.filter(hasta__isnull=True).exclude(
        grupo__in=Consentimiento.objects.filter(
            paciente=paciente, grupo__isnull=False, revocado_en__isnull=True
        ).values("grupo")
    )
    por_autorizar = (
        SolicitudCopia.objects.filter(historia__grupo__in=paciente.grupos.values("grupo"), entregada_en__isnull=True)
        .exclude(pedida_por=paciente)
        .exclude(autorizaciones__paciente=paciente)
    )
    return (
        max(vinculados.distinct().count() - firmados, 0)
        + conjuntas.count()
        + por_autorizar.count()
        + Evaluacion.objects.filter(paciente=paciente, completada_en__isnull=True).count()
    )
