"""Parejas y familias que se atienden juntas.

Cada persona conserva su ficha, su cuenta y su historia: el grupo solo las relaciona para agendar
una sesion de todos, repartir lo que se paga y llevar una historia conjunta. En pantalla se dice
"pareja" o "familia", nunca "grupo". Nada se borra: al que se va se le pone `hasta`.
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.usuario.models import Grupo, GrupoMiembro

from .models import ParticipanteTurno, Turno
from .precios import ajustando_agendados, repartir
from .services import cancelar_futuros, vinculo_activo

MAXIMO_FAMILIA = 8


def de(psicologo):
    return Grupo.objects.filter(psicologo=psicologo).prefetch_related("miembros__paciente__datos_personales")


def validar_integrantes(tipo, personas):
    if tipo == Grupo.PAREJA and len(personas) != 2:
        raise ValidationError("Una pareja son dos personas.")
    if not 2 <= len(personas) <= MAXIMO_FAMILIA:
        raise ValidationError(f"Una familia tiene entre 2 y {MAXIMO_FAMILIA} personas.")


def _validar_pago(grupo, personas):
    if grupo.forma_pago != Grupo.UNO:
        grupo.pagador = None
    elif grupo.pagador not in personas:
        raise ValidationError("Elegí cuál de ellos paga.")


@transaction.atomic
def crear(grupo, personas):
    personas = list(personas)
    validar_integrantes(grupo.tipo, personas)
    _validar_pago(grupo, personas)
    for persona in personas:
        if vinculo_activo(grupo.psicologo, persona) is None:
            raise ValidationError(f"{persona.nombres} no es tu paciente.")
    grupo.save()
    GrupoMiembro.objects.bulk_create(GrupoMiembro(grupo=grupo, paciente=persona) for persona in personas)
    return grupo


def guardar(grupo):
    """Pasa el precio y la forma de pago nuevos a los turnos agendados que no tienen pagos ni un
    precio puesto a mano. Devuelve cuantos cambiaron."""
    if not grupo.activo:
        raise ValidationError("Ya no se atienden juntos.")
    _validar_pago(grupo, grupo.personas)
    with ajustando_agendados(grupo.psicologo_id) as ajuste:
        grupo.save()
    return ajuste.cantidad


def cerrar(grupo):
    """Dejan de atenderse juntos: se cancelan los turnos que faltan. La historia y las deudas
    quedan. Devuelve (cancelados, pagados)."""
    resultado = cancelar_futuros(Turno.objects.filter(grupo=grupo))
    ahora = timezone.now()
    with transaction.atomic():
        grupo.miembros.filter(hasta__isnull=True).update(hasta=ahora)
        grupo.cerrado_en = ahora
        grupo.save(update_fields=["cerrado_en"])
    return resultado


def _se_cierra_sin(grupo, paciente):
    return len([p for p in grupo.personas if p != paciente]) < 2


def _validar_salida(grupo, paciente):
    """Si los demas siguen, sus turnos continuan: no puede quedar nada pendiente de esta persona."""
    if _se_cierra_sin(grupo, paciente):
        return
    if grupo.forma_pago == Grupo.UNO and grupo.pagador_id == paciente.pk:
        raise ValidationError(
            f"{paciente.nombres} es quien paga las sesiones de {grupo.nombre_visible}. Primero elegí quién paga ahora."
        )
    for parte in _futuras(grupo, paciente):
        if parte.pagos or parte.facturas.exists():
            raise ValidationError(
                f"{paciente.nombres} ya pagó una sesión que todavía no se hizo. Devolvele el dinero y borrá ese pago "
                "desde su cuenta (si tiene factura, anulala)."
            )


def _futuras(grupo, paciente):
    return ParticipanteTurno.objects.select_related("turno__grupo").filter(
        paciente=paciente, turno__grupo=grupo, turno__estado__in=Turno.ESTADOS_ACTIVOS, turno__inicio__gt=timezone.now()
    )


def sacar(grupo, paciente):
    """Deja de participar. Los turnos que faltan siguen con los demas y se reparten de nuevo; si
    queda uno solo, se cierra. Devuelve (cancelados, pagados)."""
    _validar_salida(grupo, paciente)
    if _se_cierra_sin(grupo, paciente):
        return cerrar(grupo)
    with transaction.atomic():
        for parte in _futuras(grupo, paciente):
            turno = parte.turno
            parte.delete()
            repartir(turno)
        grupo.miembros.filter(paciente=paciente, hasta__isnull=True).update(hasta=timezone.now())
    return 0, 0


def _de_paciente(psicologo, paciente):
    return list(de(psicologo).filter(
        pk__in=GrupoMiembro.objects.filter(paciente=paciente, hasta__isnull=True).values("grupo")
    ))


def validar_fin_del_vinculo(psicologo, paciente):
    for grupo in _de_paciente(psicologo, paciente):
        _validar_salida(grupo, paciente)


def sacar_de_todos(psicologo, paciente):
    """Al terminar el vinculo. Devuelve (cancelados, pagados)."""
    resultados = [sacar(grupo, paciente) for grupo in _de_paciente(psicologo, paciente)]
    return sum(r[0] for r in resultados), sum(r[1] for r in resultados)
