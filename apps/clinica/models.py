"""Historia clinica digital.

- Una historia por par psicologo-paciente, y otra aparte por cada pareja o familia
  para lo que se trabaja en conjunto. Solo la lee el psicologo que la escribe; el
  paciente recibe una copia en PDF cuando la pide (Ley 26.529).
- Todo el contenido clinico se guarda cifrado (ver crypto.py).
- Nada se pisa ni se borra: cada cambio agrega una version con autor y fecha.
- Cada acceso queda en AccesoHistoria.
"""

import json
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

from apps.agenda.models import MODALIDAD_CHOICES, MODALIDAD_VIRTUAL, Turno
from apps.usuario.models import Grupo, Paciente, Psicologo

from . import evaluaciones
from .crypto import TextoCifradoField


class SoloAgregar(models.Model):
    """Registro que se crea una vez y no se modifica ni se borra."""

    autor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    creado_en = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError("Este registro de la historia clínica no se puede modificar.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Este registro de la historia clínica no se puede borrar.")


class FichaClinica(models.Model):
    """Campos de la ficha: los comparten la historia (valor actual) y sus versiones."""

    motivo_consulta = TextoCifradoField(blank=True, default="", verbose_name="Motivo de consulta")
    antecedentes = TextoCifradoField(
        blank=True,
        default="",
        verbose_name="Antecedentes",
        help_text="Personales, familiares, tratamientos anteriores, medicación.",
    )
    diagnostico = TextoCifradoField(
        blank=True, default="", verbose_name="Impresión diagnóstica", help_text="Podés usar los códigos CIE o DSM."
    )
    plan = TextoCifradoField(blank=True, default="", verbose_name="Objetivos y plan de tratamiento")

    CAMPOS = ("motivo_consulta", "antecedentes", "diagnostico", "plan")

    class Meta:
        abstract = True

    @property
    def secciones(self):
        return [(self._meta.get_field(c).verbose_name, getattr(self, c)) for c in self.CAMPOS if getattr(self, c)]


class HistoriaClinica(FichaClinica):
    psicologo = models.ForeignKey(Psicologo, on_delete=models.PROTECT, related_name="historias_clinicas")
    paciente = models.ForeignKey(
        Paciente, on_delete=models.PROTECT, null=True, blank=True, related_name="historias_clinicas"
    )
    grupo = models.OneToOneField(Grupo, on_delete=models.PROTECT, null=True, blank=True, related_name="historia")
    abierta_en = models.DateTimeField(default=timezone.now, editable=False)
    alta_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "historia clínica"
        verbose_name_plural = "historias clínicas"
        constraints = [
            models.UniqueConstraint(fields=("psicologo", "paciente"), name="uniq_historia_por_vinculo"),
            models.CheckConstraint(
                condition=models.Q(paciente__isnull=False, grupo__isnull=True)
                | models.Q(paciente__isnull=True, grupo__isnull=False),
                name="historia_de_paciente_o_grupo",
            ),
        ]

    def __str__(self):
        return f"Historia clínica {self.pk}"

    def url(self, nombre="historia"):
        if self.grupo_id:
            return reverse(f"clinica:{nombre}_conjunta", args=[self.grupo_id])
        return reverse(f"clinica:{nombre}", args=[self.paciente_id])

    @property
    def personas(self):
        """De quienes habla: en una conjunta, todos los que participaron, aunque ya no vengan."""
        if self.grupo_id is None:
            return [self.paciente]
        miembros = self.grupo.miembros.select_related("paciente").order_by("pk")
        return list(dict.fromkeys(m.paciente for m in miembros))

    @property
    def titular(self):
        """De quien es, para los titulos."""
        return self.grupo.nombre_visible if self.grupo_id else self.paciente.nombres


class HistoriaVersion(SoloAgregar, FichaClinica):
    historia = models.ForeignKey(HistoriaClinica, on_delete=models.PROTECT, related_name="versiones")
    numero = models.PositiveIntegerField()

    class Meta:
        ordering = ("-numero",)
        constraints = [models.UniqueConstraint(fields=("historia", "numero"), name="uniq_historia_version")]


class NotaSesion(models.Model):
    historia = models.ForeignKey(HistoriaClinica, on_delete=models.PROTECT, related_name="notas")
    turno = models.OneToOneField(
        Turno, on_delete=models.SET_NULL, null=True, blank=True, related_name="nota_clinica"
    )
    fecha = models.DateTimeField(verbose_name="Fecha de la sesión")
    modalidad = models.CharField(max_length=10, choices=MODALIDAD_CHOICES, default=MODALIDAD_VIRTUAL)
    creado_en = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ("-fecha", "-pk")
        verbose_name = "nota de sesión"
        verbose_name_plural = "notas de sesión"

    @property
    def lista_versiones(self):
        """De la mas nueva a la mas vieja (usa el prefetch si esta)."""
        return sorted(self.versiones.all(), key=lambda v: -v.numero)

    @property
    def actual(self):
        versiones = self.lista_versiones
        return versiones[0] if versiones else None


class NotaVersion(SoloAgregar):
    nota = models.ForeignKey(NotaSesion, on_delete=models.PROTECT, related_name="versiones")
    numero = models.PositiveIntegerField()
    texto = TextoCifradoField()
    motivo_cambio = TextoCifradoField(blank=True, default="")

    class Meta:
        ordering = ("-numero",)
        constraints = [models.UniqueConstraint(fields=("nota", "numero"), name="uniq_nota_version")]


class AccesoHistoria(SoloAgregar):
    VER, EDITAR, DESCARGAR, ENTREGAR = "VER", "EDITAR", "DESCARGAR", "ENTREGAR"
    ACCION_CHOICES = (
        (VER, "Vio la historia"),
        (EDITAR, "Escribió en la historia"),
        (DESCARGAR, "Descargó el PDF"),
        (ENTREGAR, "Entregó una copia al paciente"),
    )

    historia = models.ForeignKey(HistoriaClinica, on_delete=models.PROTECT, related_name="accesos")
    accion = models.CharField(max_length=10, choices=ACCION_CHOICES)

    class Meta:
        ordering = ("-creado_en", "-pk")


class SolicitudCopia(models.Model):
    HORAS = 48

    historia = models.ForeignKey(HistoriaClinica, on_delete=models.PROTECT, related_name="solicitudes_copia")
    pedida_por = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="copias_pedidas")
    pedida_en = models.DateTimeField(default=timezone.now, editable=False)
    entregada_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-pedida_en",)
        constraints = [
            models.UniqueConstraint(
                fields=("historia", "pedida_por"),
                condition=models.Q(entregada_en__isnull=True),
                name="uniq_copia_pendiente",
            )
        ]

    @property
    def vence_en(self):
        return self.pedida_en + timedelta(hours=self.HORAS)

    @property
    def faltan_autorizar(self):
        """En la historia conjunta tienen que autorizar todos los demas (nadie, si es individual)."""
        autorizaron = {a.paciente_id for a in self.autorizaciones.all()}
        return [p for p in self.historia.personas if p.pk != self.pedida_por_id and p.pk not in autorizaron]

    @property
    def vencida(self):
        return self.entregada_en is None and timezone.now() > self.vence_en


class AutorizacionCopia(models.Model):
    """Otro integrante autoriza a entregar la copia de la historia conjunta."""

    PACIENTE, PSICOLOGO = "PACIENTE", "PSICOLOGO"

    solicitud = models.ForeignKey(SolicitudCopia, on_delete=models.CASCADE, related_name="autorizaciones")
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="copias_autorizadas")
    autorizada_en = models.DateTimeField(default=timezone.now, editable=False)
    # PSICOLOGO: no tiene cuenta y autorizo por escrito.
    por = models.CharField(max_length=10, choices=((PACIENTE, "Desde su cuenta"), (PSICOLOGO, "Por escrito")), default=PACIENTE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("solicitud", "paciente"), name="uniq_autorizacion_copia")]


class Consentimiento(models.Model):
    psicologo = models.ForeignKey(Psicologo, on_delete=models.PROTECT, related_name="consentimientos")
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="consentimientos")
    # El de las sesiones conjuntas es otro documento: cada integrante firma el suyo.
    grupo = models.ForeignKey(Grupo, on_delete=models.PROTECT, null=True, blank=True, related_name="consentimientos")
    version = models.CharField(max_length=20)
    texto = TextoCifradoField()
    firmante_nombre = models.CharField(max_length=100, verbose_name="Nombre y apellido")
    firmante_dni = models.PositiveBigIntegerField(verbose_name="DNI")
    responsable_relacion = models.CharField(
        max_length=40, blank=True, default="", verbose_name="Relación con el paciente",
        help_text="Solo si firma un adulto responsable. Ej: madre, padre, tutor.",
    )
    aceptado_en = models.DateTimeField(default=timezone.now, editable=False)
    revocado_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-aceptado_en", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("psicologo", "paciente"),
                condition=models.Q(revocado_en__isnull=True, grupo__isnull=True),
                name="uniq_consentimiento_vigente",
            ),
            models.UniqueConstraint(
                fields=("grupo", "paciente"),
                condition=models.Q(revocado_en__isnull=True, grupo__isnull=False),
                name="uniq_consentimiento_conjunto",
            ),
        ]

    @classmethod
    def vigente(cls, psicologo, paciente, grupo=None):
        """El individual o, con `grupo`, el de esas sesiones conjuntas."""
        return cls.objects.filter(
            psicologo=psicologo, paciente=paciente, grupo=grupo, revocado_en__isnull=True
        ).first()


class Evaluacion(models.Model):
    psicologo = models.ForeignKey(Psicologo, on_delete=models.PROTECT, related_name="evaluaciones")
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="evaluaciones")
    tipo = models.CharField(max_length=10, choices=evaluaciones.CHOICES)
    pedida_en = models.DateTimeField(default=timezone.now, editable=False)
    completada_en = models.DateTimeField(null=True, blank=True)
    vista_en = models.DateTimeField(null=True, blank=True)
    respuestas_json = TextoCifradoField(blank=True, default="")

    class Meta:
        ordering = ("-pedida_en", "-pk")
        verbose_name = "evaluación"
        verbose_name_plural = "evaluaciones"

    @property
    def cuestionario(self):
        return evaluaciones.CUESTIONARIOS[self.tipo]

    @property
    def respuestas(self):
        return json.loads(self.respuestas_json) if self.respuestas_json else []

    @respuestas.setter
    def respuestas(self, valores):
        self.respuestas_json = json.dumps(valores)

    @property
    def puntaje(self):
        return sum(self.respuestas)

    @property
    def interpretacion(self):
        return self.cuestionario.interpretar(self.puntaje)

    @property
    def alerta(self):
        """Marco algo distinto de "Ningún día" en la pregunta sobre lastimarse."""
        indice = self.cuestionario.pregunta_riesgo
        respuestas = self.respuestas
        return bool(indice is not None and respuestas and respuestas[indice] > 0)

    @property
    def detalle(self):
        textos = dict(evaluaciones.OPCIONES)
        return [(p, textos[r], r) for p, r in zip(self.cuestionario.preguntas, self.respuestas)]
